"""Map layers back into a SWMM model.

Edits are applied to a model the engine has open (a template: the .inp the layers came
from), then the engine writes the .inp. So every section the layers don't carry (time
series, curves, controls, pollutants, options...) is kept as it was.

Features are matched to model elements by ``name``:

- a known name: its geometry and every writable attribute present in the layer are set;
- a new name: a node is added (``type`` JUNCTION by default) or a link (``type`` CONDUIT by
  default, between its ``from_node`` and ``to_node``); subcatchments can't be added yet;
- a model element with no feature is left as it was (and reported).

Attribute fields are the engine's own (see the Field Guide table); result fields and
unknown fields are ignored. An empty value leaves an attribute as it was.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import engine
from .geo import Placement


@dataclass
class EditReport:
    updated: dict[str, int] = field(default_factory=lambda: {"node": 0, "link": 0, "subcatchment": 0, "gage": 0})
    added: dict[str, list[str]] = field(default_factory=lambda: {"node": [], "link": []})
    untouched: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any(self.updated.values()) or any(self.added.values())

    def lines(self) -> list[str]:
        out = []
        for kind, n in self.updated.items():
            if n:
                out.append(f"Updated {n} {kind}{'s' if n != 1 else ''}.")
        for kind, names in self.added.items():
            if names:
                out.append(f"Added {len(names)} {kind}{'s' if len(names) != 1 else ''}: {', '.join(names[:20])}{'…' if len(names) > 20 else ''}.")
        for kind, n in self.untouched.items():
            if n:
                out.append(f"{n} {kind}{'s' if n != 1 else ''} of the model had no feature in the layers and were kept as they were.")
        out += self.problems[:100]
        if len(self.problems) > 100:
            out.append(f"… and {len(self.problems) - 100} more problems.")
        return out


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _points(geometry: dict | None) -> list[list[float]]:
    """A geometry's positions: a point's, a line's, a polygon's outer ring (the first part
    of a multi-geometry)."""
    if not geometry:
        return []
    t = geometry.get("type")
    c = geometry.get("coordinates")
    if t == "Point":
        return [c[:2]]
    if t == "MultiPoint":
        return [c[0][:2]] if c else []
    if t == "LineString":
        return [p[:2] for p in c]
    if t == "MultiLineString":
        return [p[:2] for p in c[0]] if c else []
    if t == "Polygon":
        return [p[:2] for p in c[0]] if c else []
    if t == "MultiPolygon":
        return [p[:2] for p in c[0][0]] if c and c[0] else []
    return []


def apply(
    m: engine.Model, place: Placement, nodes: list[dict] | None, links: list[dict] | None, subcatchments: list[dict] | None, gages: list[dict] | None = None
) -> EditReport:
    """Applies layer features to the open model.

    Args:
        m: The model, open in the engine.
        place: How the layers' longitude/latitude map to the model's coordinates.
        nodes, links, subcatchments, gages: Each layer's features, or None to leave that kind
            of element alone.

    Returns:
        What changed.
    """
    rep = EditReport()
    attrs = {k: {a.name: a for a in engine.attributes(k) if a.writable} for k in engine.KINDS}

    if nodes is not None:
        seen = set()
        for f in nodes:
            p = f.get("properties") or {}
            name = str(p.get("name") or "").strip()
            if not name:
                rep.problems.append("A node feature has no name: skipped.")
                continue
            seen.add(name)
            try:
                new = not m.has("node", name)
                if not new:
                    node = m.element("node", name)
                else:
                    node = m.add_node(name, p.get("type") or "JUNCTION")
                    rep.added["node"].append(name)
                changed = False
                pts = _points(f.get("geometry"))
                if pts:
                    xy = place.to_model([pts[0]])[0]
                    if not _near([m.node_xy(name)], [xy]):
                        m.set_node_xy(name, *xy)
                        changed = True
                changed |= _set_attrs(m, node, p, attrs["node"], rep, f"node {name}")
                if changed and not new:
                    rep.updated["node"] += 1
            except Exception as e:  # noqa: BLE001 - report and go on
                rep.problems.append(f"Node {name}: {e}")
        rep.untouched["node"] = sum(1 for n in m.elements("node") if n.id not in seen)

    if links is not None:
        seen = set()
        for f in links:
            p = f.get("properties") or {}
            name = str(p.get("name") or "").strip()
            if not name:
                rep.problems.append("A link feature has no name: skipped.")
                continue
            seen.add(name)
            try:
                changed = False
                new = not m.has("link", name)
                if not new:
                    link = m.element("link", name)
                    a, b = p.get("from_node"), p.get("to_node")
                    if not _blank(a) and not _blank(b) and (a != link.from_node.id or b != link.to_node.id):
                        link.set_nodes(str(a), str(b))
                        changed = True
                else:
                    a, b = p.get("from_node"), p.get("to_node")
                    if _blank(a) or _blank(b):
                        rep.problems.append(f"Link {name} is new but has no from_node and to_node: skipped.")
                        continue
                    link = m.add_link(name, p.get("type") or "CONDUIT", str(a), str(b))
                    rep.added["link"].append(name)
                pts = _points(f.get("geometry"))
                if len(pts) >= 2:
                    # The ends are the nodes; the points between are the link's vertices.
                    inner = place.to_model(pts[1:-1])
                    current = m.link_line(link) or []
                    if not _near(current[1:-1], inner):
                        m.set_link_vertices(name, inner)
                        changed = True
                if not _blank(p.get("xsect_shape")):
                    now = m.xsect(link)
                    keys = ("xsect_shape", "xsect_geom1", "xsect_geom2", "xsect_geom3", "xsect_geom4")
                    if any(not _blank(p.get(k)) and not _same(now.get(k), p.get(k)) for k in keys):
                        m.set_xsect(link, *(p.get(k) for k in keys))
                        changed = True
                changed |= _set_attrs(m, link, p, attrs["link"], rep, f"link {name}")
                if changed and not new:
                    rep.updated["link"] += 1
            except Exception as e:  # noqa: BLE001
                rep.problems.append(f"Link {name}: {e}")
        rep.untouched["link"] = sum(1 for x in m.elements("link") if x.id not in seen)

    if subcatchments is not None:
        seen = set()
        for f in subcatchments:
            p = f.get("properties") or {}
            name = str(p.get("name") or "").strip()
            if not name:
                rep.problems.append("A subcatchment feature has no name: skipped.")
                continue
            seen.add(name)
            if not m.has("subcatchment", name):
                rep.problems.append(f"Subcatchment {name} isn't in the model: adding subcatchments isn't supported yet, so it was skipped.")
                continue
            try:
                sub = m.element("subcatchment", name)
                changed = False
                pts = _points(f.get("geometry"))
                if len(pts) >= 3:
                    ring = place.to_model(pts)
                    if not _near(m.subcatchment_ring(sub) or [], ring):
                        m.set_subcatchment_ring(name, ring)
                        changed = True
                changed |= _set_attrs(m, sub, p, attrs["subcatchment"], rep, f"subcatchment {name}")
                if changed:
                    rep.updated["subcatchment"] += 1
            except Exception as e:  # noqa: BLE001
                rep.problems.append(f"Subcatchment {name}: {e}")
        rep.untouched["subcatchment"] = sum(1 for x in m.elements("subcatchment") if x.id not in seen)

    if gages is not None:
        for f in gages:
            p = f.get("properties") or {}
            name = str(p.get("name") or "").strip()
            if not name or not m.has("gage", name):
                continue
            try:
                g = m.element("gage", name)
                changed = False
                pts = _points(f.get("geometry"))
                if pts:
                    xy = place.to_model([pts[0]])[0]
                    if not _near([m.gage_xy(g)], [xy]):
                        m.set_gage_xy(name, *xy)
                        changed = True
                changed |= _set_attrs(m, g, p, attrs["gage"], rep, f"rain gage {name}")
                if changed:
                    rep.updated["gage"] += 1
            except Exception as e:  # noqa: BLE001
                rep.problems.append(f"Rain gage {name}: {e}")
    return rep


def _set_attrs(m: engine.Model, element: Any, props: dict, writable: dict[str, engine.Attribute], rep: EditReport, what: str) -> bool:
    """Sets the writable attributes a feature carries, when they differ from the model's.
    Returns whether any did."""
    current = m.read(element, list(writable.values()))
    changed = False
    for name, v in props.items():
        a = writable.get(name)
        if a is None or _blank(v) or name not in current:
            continue
        if _same(current.get(name), v):
            continue
        try:
            m.write_attr(element, a, v)
            changed = True
        except Exception as e:  # noqa: BLE001
            rep.problems.append(f"Couldn't set {name} of {what} to {v!r}: {e}")
    return changed


#: Geometry that moved less than this (in model units) is left as it was, so a model saved
#: without edits keeps its coordinates exactly, whatever the round trip through
#: longitude/latitude rounds.
TOLERANCE = 1e-3


def _near(current: list, new: list) -> bool:
    """Whether new points are the current ones, within TOLERANCE."""
    if len(current) != len(new) or any(p is None for p in current):
        return False
    return all(abs(a[0] - b[0]) <= TOLERANCE and abs(a[1] - b[1]) <= TOLERANCE for a, b in zip(current, new, strict=True))


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(a)))
        except (TypeError, ValueError):
            return False
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().upper() == b.strip().upper()
    return a == b
