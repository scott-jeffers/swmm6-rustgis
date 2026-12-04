"""The drainage network as a graph: tracing, paths, lengths and checks.

Built from the model's GeoPackage tables (what's on the map, edits included): links run
from ``from_node`` to ``to_node``, which is the direction SWMM routes them.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pyproj import Geod

from . import store

GEOD = Geod(ellps="WGS84")
FT_PER_M = 1 / 0.3048


@dataclass
class Network:
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    node_geom: dict[str, dict] = field(default_factory=dict)
    links: dict[str, dict[str, Any]] = field(default_factory=dict)
    link_geom: dict[str, dict] = field(default_factory=dict)
    subcatchments: dict[str, dict[str, Any]] = field(default_factory=dict)
    out_links: dict[str, list[str]] = field(default_factory=dict)
    in_links: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def read(cls, gpkg: Path) -> Network:
        net = cls()
        for f in store.read_features(gpkg, "nodes"):
            p = f["properties"]
            net.nodes[str(p["name"])] = p
            net.node_geom[str(p["name"])] = f["geometry"]
        for f in store.read_features(gpkg, "links"):
            p = f["properties"]
            name = str(p["name"])
            net.links[name] = p
            net.link_geom[name] = f["geometry"]
            a, b = str(p.get("from_node") or ""), str(p.get("to_node") or "")
            net.out_links.setdefault(a, []).append(name)
            net.in_links.setdefault(b, []).append(name)
        for f in store.read_features(gpkg, "subcatchments"):
            net.subcatchments[str(f["properties"]["name"])] = f["properties"]
        return net

    # -- tracing ---------------------------------------------------------------------

    def trace(self, nodes: list[str], links: list[str], downstream: bool) -> tuple[set[str], set[str]]:
        """Everything downstream (or upstream) of some nodes and links, them included."""
        seen_nodes: set[str] = set()
        seen_links: set[str] = set(links)
        queue: deque[str] = deque(nodes)
        for name in links:
            p = self.links.get(name)
            if p:
                queue.append(str(p["to_node"] if downstream else p["from_node"]))
        while queue:
            n = queue.popleft()
            if n in seen_nodes:
                continue
            seen_nodes.add(n)
            for name in (self.out_links if downstream else self.in_links).get(n, []):
                seen_links.add(name)
                p = self.links[name]
                queue.append(str(p["to_node"] if downstream else p["from_node"]))
        return seen_nodes, seen_links

    def path(self, a: str, b: str | None) -> list[str]:
        """The links from node ``a`` to node ``b`` (or, without ``b``, on down to an outfall),
        following the flow; if no path runs that way, against it; else either way."""
        for directed in ("down", "up", "any"):
            route = self._bfs(a, b, directed)
            if route:
                return route
        return []

    def _bfs(self, a: str, b: str | None, mode: str) -> list[str]:
        prev: dict[str, tuple[str, str] | None] = {a: None}
        queue: deque[str] = deque([a])
        end = None
        while queue:
            n = queue.popleft()
            if (b is not None and n == b) or (b is None and n != a and not self.out_links.get(n)):
                end = n
                break
            steps: list[tuple[str, str]] = []
            if mode in ("down", "any"):
                steps += [(lk, str(self.links[lk]["to_node"])) for lk in self.out_links.get(n, [])]
            if mode in ("up", "any"):
                steps += [(lk, str(self.links[lk]["from_node"])) for lk in self.in_links.get(n, [])]
            for lk, nxt in steps:
                if nxt not in prev:
                    prev[nxt] = (n, lk)
                    queue.append(nxt)
        if end is None:
            return []
        route = []
        while prev[end] is not None:
            n, lk = prev[end]  # type: ignore[misc]
            route.append(lk)
            end = n
        return list(reversed(route))

    # -- geometry ----------------------------------------------------------------------

    def geometry_length(self, link: str, units: str) -> float | None:
        """A link's length along its drawn line, in feet (US) or metres (SI)."""
        g = self.link_geom.get(link)
        if not g or g.get("type") != "LineString" or len(g["coordinates"]) < 2:
            return None
        lons = [p[0] for p in g["coordinates"]]
        lats = [p[1] for p in g["coordinates"]]
        metres = GEOD.line_length(lons, lats)
        return metres * FT_PER_M if units == "US" else metres

    # -- checks ------------------------------------------------------------------------

    def check(self, unit_system: str) -> list[dict[str, Any]]:
        """Problems a modeller would want to know about before running: one row each with
        the element, what's wrong, a severity and where it is."""
        issues: list[dict[str, Any]] = []
        u = "ft" if unit_system == "US" else "m"

        def add(kind: str, name: str, severity: str, issue: str, detail: str = "") -> None:
            issues.append({"element_kind": kind, "element": name, "severity": severity, "issue": issue, "detail": detail})

        # Nodes
        connected = set(self.out_links) | set(self.in_links)
        outfalls = [n for n, p in self.nodes.items() if str(p.get("type", "")).upper() == "OUTFALL"]
        if not outfalls:
            add("model", "", "Error", "No outfall", "Every network needs at least one outfall.")
        for n, p in self.nodes.items():
            kind = str(p.get("type", "")).upper()
            if n not in connected:
                add("node", n, "Warning", "Orphan node", "No link connects to it.")
            if kind != "OUTFALL" and not self.out_links.get(n) and n in connected:
                add("node", n, "Error", "Dead end", "Water reaches this node and has no link to leave by (and it isn't an outfall).")
            if kind == "OUTFALL" and (self.out_links.get(n) or len(self.in_links.get(n, [])) > 1):
                add(
                    "node",
                    n,
                    "Error",
                    "Outfall with several links",
                    "An outfall takes one link, flowing in (the engine stops with ERROR 141): Fix Connectivity gives it its own outfall.",
                )
            if kind not in ("OUTFALL",) and (p.get("max_depth") in (None, 0, 0.0)):
                add("node", n, "Warning", "Zero depth", "Its maximum depth is 0: it floods as soon as water arrives (unless it is meant to).")
            if p.get("invert_elev") is None:
                add("node", n, "Error", "No invert elevation")
        # Links
        names_lower: dict[str, str] = {}
        for lk, p in self.links.items():
            key = lk.lower()
            if key in names_lower:
                add("link", lk, "Warning", "Duplicate name (ignoring case)", f"Also {names_lower[key]}.")
            names_lower[key] = lk
            a, b = str(p.get("from_node") or ""), str(p.get("to_node") or "")
            if a not in self.nodes or b not in self.nodes:
                add("link", lk, "Error", "Missing node", f"from {a or '?'} to {b or '?'}")
                continue
            if a == b:
                add("link", lk, "Error", "Loops onto itself", f"Both ends are {a}.")
            if str(p.get("type", "")).upper() != "CONDUIT":
                continue
            length = _num(p.get("length"))
            if not length or length <= 0:
                add("link", lk, "Error", "Zero length")
                continue
            drawn = self.geometry_length(lk, unit_system)
            if drawn and drawn > 0 and abs(drawn - length) / max(length, 1e-9) > 0.25 and abs(drawn - length) > 10:
                add("link", lk, "Info", "Length differs from the map", f"Model {length:.1f} {u}, drawn {drawn:.1f} {u}.")
            inv_a = _num(self.nodes[a].get("invert_elev"))
            inv_b = _num(self.nodes[b].get("invert_elev"))
            off_a, off_b = _num(p.get("offset_up")) or 0.0, _num(p.get("offset_dn")) or 0.0
            if inv_a is not None and inv_b is not None:
                up, dn = inv_a + off_a, inv_b + off_b
                slope = (up - dn) / length
                if slope < -1e-6:
                    add("link", lk, "Warning", "Adverse slope", f"Inverts {up:.2f} -> {dn:.2f} {u} ({100 * slope:.2f}%).")
                elif abs(slope) < 1e-5:
                    add("link", lk, "Info", "Flat", f"Inverts {up:.2f} and {dn:.2f} {u}.")
            d = _num(p.get("xsect_geom1"))
            if d is None or d <= 0:
                add("link", lk, "Error", "No cross-section size")
            else:
                for end, node, off in (("upstream", a, off_a), ("downstream", b, off_b)):
                    depth = _num(self.nodes[node].get("max_depth"))
                    if depth and off + d > depth + 1e-6 and str(self.nodes[node].get("type", "")).upper() != "OUTFALL":
                        add("link", lk, "Warning", f"Crown above the {end} node's rim", f"Offset {off:.2f} + depth {d:.2f} > {node}'s depth {depth:.2f} {u}.")
                if length < 3 * d:
                    add("link", lk, "Info", "Very short", f"{length:.1f} {u} for a {d:.2f} {u} pipe: short conduits make dynamic wave routing take tiny steps.")
            # Downstream pipe smaller than the one upstream of it
            for up_link in self.in_links.get(a, []):
                up_d = _num(self.links[up_link].get("xsect_geom1"))
                if up_d and d and str(self.links[up_link].get("type", "")).upper() == "CONDUIT" and d < up_d - 1e-6 and len(self.out_links.get(a, [])) == 1:
                    add("link", lk, "Info", "Smaller than the pipe upstream", f"{d:.2f} {u} after {up_link}'s {up_d:.2f} {u}.")
        # Subcatchments
        for s, p in self.subcatchments.items():
            if p.get("outlet_kind") == "node" and p.get("outlet") not in self.nodes:
                add("subcatchment", s, "Error", "Outlet isn't a node of the model", str(p.get("outlet")))
            if not p.get("outlet"):
                add("subcatchment", s, "Error", "No outlet")
            if (_num(p.get("area")) or 0) <= 0:
                add("subcatchment", s, "Error", "Zero area")
            if (_num(p.get("width")) or 0) <= 0:
                add("subcatchment", s, "Error", "Zero width")
        # Parts of the network that drain nowhere
        reach_outfall, _ = self.trace(outfalls, [], downstream=False)
        stranded = [n for n in self.nodes if n in connected and n not in reach_outfall]
        for n in stranded[:200]:
            add("node", n, "Error", "Doesn't drain to an outfall", "No path downstream from it reaches an outfall.")
        order = {"Error": 0, "Warning": 1, "Info": 2}
        issues.sort(key=lambda r: (order.get(r["severity"], 3), r["issue"], r["element"]))
        return issues

    def where(self, kind: str, name: str) -> dict | None:
        """A point for an issue: the node, the link's middle, nothing for others."""
        if kind == "node":
            return self.node_geom.get(name)
        if kind == "link":
            g = self.link_geom.get(name)
            if g and g.get("type") == "LineString" and g["coordinates"]:
                c = g["coordinates"]
                if len(c) == 2:
                    return {"type": "Point", "coordinates": [(c[0][0] + c[1][0]) / 2, (c[0][1] + c[1][1]) / 2]}
                return {"type": "Point", "coordinates": c[len(c) // 2]}
        return None


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None
