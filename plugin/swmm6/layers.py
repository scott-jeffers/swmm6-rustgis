"""A SWMM model as map layers, and map layers back into a SWMM model.

Layers (GeoJSON FeatureCollections, longitude/latitude):

- Nodes: points; ``name``, ``type`` (JUNCTION, OUTFALL, STORAGE, DIVIDER) and the node
  attributes the engine lists (``invert_elev``, ``max_depth``, ``outfall_type``...).
- Links: lines from node to node through their vertices; ``name``, ``type``, ``from_node``,
  ``to_node``, the cross-section (``xsect_shape``, ``xsect_geom1``-``4``) and the link
  attributes (``length``, ``roughness``, ``weir_crest_height``...).
- Subcatchments: polygons; ``name``, ``gage``, ``outlet``, ``outlet_kind`` and attributes.
- Subcatchment outlets: a line from each subcatchment's centre to its outlet, as SWMM draws.
- Rain gages: points.

Field names are the engine's own attribute names, so a new engine attribute becomes a new
field. Results, when there are any, are added by ``results.attach``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import crs_detect, engine
from .geo import Placement, center_of

#: Fields every layer has before the engine's attributes, by kind.
IDENTITY = {
    "node": ["name", "type"],
    "link": ["name", "type", "from_node", "to_node"],
    "subcatchment": ["name", "gage", "outlet", "outlet_kind"],
    "gage": ["name"],
}


def feature(geometry: dict | None, props: dict) -> dict:
    return {"type": "Feature", "geometry": geometry, "properties": props}


def collection(features: list[dict]) -> dict:
    return {"type": "FeatureCollection", "features": features}


def model_points(m: engine.Model) -> list[tuple[float, float]]:
    """Every node's coordinates, for finding a model's middle."""
    pts = []
    for n in m.elements("node"):
        p = m.node_xy(n.index)
        if p:
            pts.append(p)
    return pts


def placement(m: engine.Model, crs_text: str, anchor: tuple[float, float], path: Path | None = None) -> Placement:
    """Where this model goes on the map (see geo.Placement). A model that doesn't say which
    coordinate system it's in, opened without one or an anchor, has it worked out from the
    files kept with it (see crs_detect)."""
    pts = model_points(m)
    guess = None
    needs = not (crs_text or "").strip() and not m.crs and m.map_units != "DEGREES" and anchor == (0.0, 0.0)
    if needs:
        units = {"FEET": "ft", "METERS": "m"}.get(m.map_units)
        dims = m.map_dimensions
        evidence = pts or ([(dims[0], dims[1]), (dims[2], dims[3])] if dims else [])
        guess = crs_detect.detect(path, evidence, units)
    return Placement.build(crs_text, m.crs, m.map_units, m.unit_system, center_of(pts, m.map_dimensions), anchor, guess)


class Network:
    """A model's layers."""

    def __init__(self) -> None:
        self.nodes: list[dict] = []
        self.links: list[dict] = []
        self.subcatchments: list[dict] = []
        self.outlets: list[dict] = []
        self.gages: list[dict] = []
        self.unplaced: dict[str, int] = {}
        # name -> the feature's properties, to add results to
        self.index: dict[str, dict[str, dict]] = {"node": {}, "link": {}, "subcatchment": {}, "gage": {}}

    def skipped(self, kind: str) -> None:
        self.unplaced[kind] = self.unplaced.get(kind, 0) + 1


def read_network(m: engine.Model, place: Placement) -> Network:
    """The model's elements as features.

    Elements without coordinates are counted in ``unplaced`` and left out: SWMM allows a
    model with no map, and there is nowhere to draw them.
    """
    net = Network()
    attrs = {k: engine.attributes(k) for k in engine.KINDS}

    node_lonlat: dict[str, list[float]] = {}
    for n in m.elements("node"):
        props = {"name": n.id, "type": m.type_name(n)}
        props.update({k: v for k, v in m.read(n, attrs["node"]).items() if k not in props})
        net.index["node"][n.id] = props
        xy = m.node_xy(n.index)
        if xy is None:
            net.skipped("nodes")
            continue
        lonlat = place.to_lonlat([xy])[0]
        node_lonlat[n.id] = lonlat
        net.nodes.append(feature({"type": "Point", "coordinates": lonlat}, props))

    for link in m.elements("link"):
        props = {"name": link.id, "type": m.type_name(link), "from_node": link.from_node.id, "to_node": link.to_node.id}
        props.update(m.xsect(link))
        props.update({k: v for k, v in m.read(link, attrs["link"]).items() if k not in props})
        net.index["link"][link.id] = props
        line = m.link_line(link)
        if line is None:
            net.skipped("links")
            continue
        net.links.append(feature({"type": "LineString", "coordinates": place.to_lonlat(line)}, props))

    for sub in m.elements("subcatchment"):
        outlet = m.outlet_of(sub)
        props = {
            "name": sub.id,
            "gage": _safe(lambda s=sub: s.gage.id),
            "outlet": outlet[1] if outlet else None,
            "outlet_kind": outlet[0] if outlet else None,
        }
        props.update({k: v for k, v in m.read(sub, attrs["subcatchment"]).items() if k not in props})
        net.index["subcatchment"][sub.id] = props
        ring = m.subcatchment_ring(sub)
        if ring is None:
            net.skipped("subcatchments")
            continue
        ring_ll = place.to_lonlat(ring)
        net.subcatchments.append(feature({"type": "Polygon", "coordinates": [ring_ll]}, props))

    # Outlet connectors, once every subcatchment is placed (one may drain to another).
    centres = {f["properties"]["name"]: _centroid(f["geometry"]["coordinates"][0]) for f in net.subcatchments}
    for f in net.subcatchments:
        p = f["properties"]
        kind, target_name = p.get("outlet_kind"), p.get("outlet")
        target = node_lonlat.get(target_name) if kind == "node" else centres.get(target_name)
        if target:
            net.outlets.append(
                feature(
                    {"type": "LineString", "coordinates": [centres[p["name"]], target]},
                    {"subcatchment": p["name"], "outlet": target_name, "outlet_kind": kind},
                )
            )

    for g in m.elements("gage"):
        props = {"name": g.id}
        props.update(m.read(g, attrs["gage"]))
        net.index["gage"][g.id] = props
        xy = m.gage_xy(g)
        if xy is None:
            net.skipped("rain gages")
            continue
        net.gages.append(feature({"type": "Point", "coordinates": place.to_lonlat([xy])[0]}, props))
    return net


def field_guide(m: engine.Model, extra: list[tuple[str, str, str, str]] | None = None) -> list[dict]:
    """A table of every field the layers can have: its layer, meaning, units and whether
    saving the layers back to the model writes it. Made from the engine's catalog, so it
    follows the engine."""
    rows = []
    layer_of = {"node": "Nodes", "link": "Links", "subcatchment": "Subcatchments", "gage": "Rain Gages"}
    fixed = {
        "node": [("name", "The node's name.", "", "key"), ("type", "JUNCTION, OUTFALL, STORAGE or DIVIDER.", "", "new nodes")],
        "link": [
            ("name", "The link's name.", "", "key"),
            ("type", "CONDUIT, PUMP, ORIFICE, WEIR or OUTLET.", "", "new links"),
            ("from_node", "The upstream node.", "", "yes"),
            ("to_node", "The downstream node.", "", "yes"),
            ("xsect_shape", "Cross-section shape (CIRCULAR, RECT_CLOSED, TRAPEZOIDAL...).", "", "yes"),
            ("xsect_geom1", "Cross-section depth or diameter.", engine.unit_label("length", m.unit_system, m.flow_units), "yes"),
            ("xsect_geom2", "Cross-section geometry 2 (by shape).", "", "yes"),
            ("xsect_geom3", "Cross-section geometry 3 (by shape).", "", "yes"),
            ("xsect_geom4", "Cross-section geometry 4 (by shape).", "", "yes"),
        ],
        "subcatchment": [
            ("name", "The subcatchment's name.", "", "key"),
            ("gage", "The rain gage it takes rainfall from.", "", "no"),
            ("outlet", "The node or subcatchment it drains to.", "", "no"),
            ("outlet_kind", "node or subcatchment.", "", "no"),
        ],
        "gage": [("name", "The rain gage's name.", "", "key")],
    }
    for kind, layer in layer_of.items():
        for name, doc, units, saved in fixed[kind]:
            rows.append({"layer": layer, "field": name, "meaning": doc, "units": units, "saved": saved, "engine_path": ""})
        for a in engine.attributes(kind):
            rows.append(
                {
                    "layer": layer,
                    "field": a.name,
                    "meaning": (a.doc or "").split("\n")[0],
                    "units": engine.unit_label(a.units, m.unit_system, m.flow_units),
                    "saved": "yes" if a.writable else "no",
                    "engine_path": a.path,
                }
            )
    for layer, name, doc, units in extra or []:
        rows.append({"layer": layer, "field": name, "meaning": doc, "units": units, "saved": "no (result)", "engine_path": ""})
    return rows


def options_rows(m: engine.Model) -> list[dict]:
    return [{"option": k, "value": v} for k, v in sorted(m.options().items())]


def _safe(fn: Any) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return None


def _centroid(ring: list[list[float]]) -> list[float]:
    """A polygon ring's area centroid (its vertex mean when it has no area)."""
    a = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(ring, ring[1:], strict=False):
        c = x0 * y1 - x1 * y0
        a += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    if abs(a) < 1e-18:
        pts = ring[:-1] or ring
        return [sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)]
    return [cx / (3 * a), cy / (3 * a)]
