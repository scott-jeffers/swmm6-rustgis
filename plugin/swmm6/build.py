"""A SWMM model built from GIS layers: manholes, pipes and catchments as most utilities keep them.

The counterpart of InfoWater Pro's GIS Gateway for SWMM. Each layer's fields are mapped to
SWMM's (a ``Recipe``); the features come in the model's coordinate system. Then:

1. Nodes take their names from an ID field (or J1, J2...), their invert and rim from fields
   (either one and a depth will do), and their kind from a type field (outfall, storage).
2. Conduits join the nodes their ends touch, within a snapping tolerance. An end with no node
   near it gets a new junction (Innovyze's Append Nodes), and ends that meet on no node share
   the one made for the first. Pipe inverts from fields become offsets above the node inverts,
   lowering a node whose pipes sit below it. Conduits are turned to run downhill when their end
   inverts say so (optional), and nodes that only receive flow become outfalls (optional).
3. Subcatchments drain to the node an outlet field names, or else the node nearest them.
4. The model gets SWMM's default parameters, a rain gage with a 24-hour SCS Type II design
   storm of the depth asked for, and dynamic-wave routing, so it runs at once. Every
   assumption is listed in the report, and Check Model and Fix Connectivity take it from there.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .inptext import Doc

#: TR-55 SCS Type II 24-hour rainfall: (hour, fraction of the day's depth fallen by then).
SCS_TYPE_II = [
    (0, 0.0), (1, 0.011), (2, 0.022), (3, 0.035), (4, 0.048), (5, 0.063), (6, 0.080), (7, 0.098),
    (8, 0.120), (9, 0.147), (10, 0.181), (11, 0.235), (11.5, 0.283), (11.75, 0.357), (12, 0.663),
    (12.5, 0.735), (13, 0.772), (13.5, 0.799), (14, 0.820), (15, 0.854), (16, 0.880), (17, 0.902),
    (18, 0.921), (19, 0.938), (20, 0.952), (21, 0.965), (22, 0.977), (23, 0.989), (24, 1.0),
]  # fmt: skip

#: Diameter units -> metres.
DIAMETER_UNITS = {"inches": 0.0254, "feet": 0.3048, "millimetres": 0.001, "metres": 1.0}


@dataclass
class Recipe:
    """How the layers' fields map to SWMM's. Field names are the layers' own; None: not given."""

    unit_system: str = "US"  # US (CFS, feet) or SI (CMS, metres)
    coord_to_model: float = 1.0  # one coordinate unit, in model length units (ft or m)
    node_id: str | None = None
    node_invert: str | None = None
    node_rim: str | None = None
    node_depth: str | None = None
    node_type: str | None = None
    outfall_id: str | None = None
    link_id: str | None = None
    link_diameter: str | None = None
    diameter_units: str = "inches"
    link_roughness: str | None = None
    link_up_invert: str | None = None
    link_down_invert: str | None = None
    sub_id: str | None = None
    sub_outlet: str | None = None
    sub_imperv: str | None = None
    sub_slope: str | None = None
    sub_width: str | None = None
    snap: float = 1.0  # tolerance, in coordinate units
    default_diameter: float = 0.0  # model length units; 0: 1 ft / 0.3 m
    default_roughness: float = 0.013
    default_depth: float = 0.0  # model length units; 0: 6 ft / 2 m
    orient_downhill: bool = True
    outfalls_at_ends: bool = True
    storm_depth: float = 0.0  # in or mm; 0: 2 in / 50 mm
    crs: str = ""  # written as [OPTIONS] CRS
    map_units: str = "Meters"  # the coordinates' units, for [MAP]


@dataclass
class Built:
    text: str
    nodes: int = 0
    conduits: int = 0
    subcatchments: int = 0
    notes: list[str] = field(default_factory=list)


def _num(props: dict, key: str | None) -> float | None:
    if not key:
        return None
    v = props.get(key)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _text(props: dict, key: str | None) -> str:
    if not key:
        return ""
    v = props.get(key)
    return "" if v is None else str(v).strip()


def _name(s: str) -> str:
    return "".join(c if (c.isalnum() or c in "-_.:") else "_" for c in s)[:60]


def _points(g: dict | None) -> list[tuple[float, float]]:
    if not g:
        return []
    t, c = g.get("type"), g.get("coordinates")
    if t == "Point":
        return [tuple(c[:2])]
    if t == "MultiPoint" and c:
        return [tuple(c[0][:2])]
    if t == "LineString":
        return [tuple(p[:2]) for p in c]
    if t == "MultiLineString" and c:
        return [tuple(p[:2]) for part in c for p in part]
    return []


def _ring(g: dict | None) -> list[tuple[float, float]]:
    if not g:
        return []
    t, c = g.get("type"), g.get("coordinates")
    if t == "Polygon" and c:
        return [tuple(p[:2]) for p in c[0]]
    if t == "MultiPolygon" and c:
        biggest = max(c, key=lambda poly: abs(_area(poly[0])))
        return [tuple(p[:2]) for p in biggest[0]]
    return []


def _area(ring: list) -> float:
    a = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=False):
        a += x1 * y2 - x2 * y1
    return a / 2


def _unique(name: str, taken: set[str], prefix: str) -> str:
    base = _name(name) or prefix
    out, k = base, 1
    while out in taken:
        k += 1
        out = f"{base}_{k}"
    taken.add(out)
    return out


class _Snapper:
    """Nearest node to a point, within a tolerance (a grid of buckets)."""

    def __init__(self, cell: float):
        self.cell = max(cell, 1e-9)
        self.grid: dict[tuple[int, int], list[tuple[str, float, float]]] = {}

    def add(self, name: str, x: float, y: float) -> None:
        self.grid.setdefault((int(x // self.cell), int(y // self.cell)), []).append((name, x, y))

    def nearest(self, x: float, y: float, tol: float) -> str | None:
        gx, gy = int(x // self.cell), int(y // self.cell)
        best, bd = None, tol
        for i in (gx - 1, gx, gx + 1):
            for j in (gy - 1, gy, gy + 1):
                for name, px, py in self.grid.get((i, j), ()):
                    d = math.hypot(px - x, py - y)
                    if d <= bd:
                        best, bd = name, d
        return best


def build(nodes: list[dict], links: list[dict], subs: list[dict], r: Recipe, title: str = "", outfalls: list[dict] | None = None) -> Built:
    """The model's .inp text from features (GeoJSON-like dicts in model coordinates); outfalls
    from a layer of their own, if given (named by ``outfall_id``)."""
    us = r.unit_system.upper() == "US"
    lu = "ft" if us else "m"
    k = r.coord_to_model
    out = Built("")
    default_depth = r.default_depth or (6.0 if us else 2.0)
    default_diam = r.default_diameter or (1.0 if us else 0.3)
    to_len = (1 / 0.3048) if us else 1.0  # metres -> model length

    # -- nodes
    taken: set[str] = set()
    node: dict[str, dict[str, Any]] = {}
    snapper = _Snapper(max(r.snap, 1e-6) * 2)
    n_auto = 0
    for f in nodes:
        pts = _points(f.get("geometry"))
        if not pts:
            continue
        p = f.get("properties") or {}
        raw = _text(p, r.node_id)
        if not raw:
            n_auto += 1
        name = _unique(raw or f"J{len(node) + 1}", taken, "J")
        inv, rim, depth = _num(p, r.node_invert), _num(p, r.node_rim), _num(p, r.node_depth)
        if inv is None and rim is not None:
            inv = rim - (depth if depth is not None else default_depth)
        if rim is None and inv is not None:
            rim = inv + (depth if depth is not None else default_depth)
        kind = _text(p, r.node_type).lower()
        t = (
            "OUTFALL"
            if ("outfall" in kind or "outlet" in kind or kind.startswith("out"))
            else ("STORAGE" if any(w in kind for w in ("stor", "pond", "basin", "tank")) else "JUNCTION")
        )
        x, y = pts[0]
        node[name] = {"x": x, "y": y, "invert": inv, "rim": rim, "type": t, "given": _num(p, r.node_invert) is not None}
        snapper.add(name, x, y)
    n_out = 0
    for f in outfalls or []:
        pts = _points(f.get("geometry"))
        if not pts:
            continue
        p = f.get("properties") or {}
        x, y = pts[0]
        near = snapper.nearest(x, y, r.snap)
        if near is not None:  # an outfall drawn on a manhole: that node is the outfall
            node[near]["type"] = "OUTFALL"
            n_out += 1
            continue
        name = _unique(_text(p, r.outfall_id) or f"O{n_out + 1}", taken, "O")
        inv = _num(p, r.node_invert)
        node[name] = {"x": x, "y": y, "invert": inv, "rim": None if inv is None else inv, "type": "OUTFALL", "given": inv is not None}
        snapper.add(name, x, y)
        n_out += 1
    if n_out:
        out.notes.append(f"{n_out} outfalls from the outfalls layer.")
    if n_auto:
        out.notes.append(f"{n_auto} nodes had no ID: named J1, J2...")

    # -- conduits
    conduits: list[dict[str, Any]] = []
    appended = 0
    skipped = 0
    ltaken: set[str] = set()
    for f in links:
        pts = _points(f.get("geometry"))
        if len(pts) < 2:
            skipped += 1
            continue
        p = f.get("properties") or {}
        ends = []
        for x, y in (pts[0], pts[-1]):
            hit = snapper.nearest(x, y, r.snap)
            if hit is None:
                appended += 1
                hit = _unique(f"J{len(node) + 1}", taken, "J")
                node[hit] = {"x": x, "y": y, "invert": None, "rim": None, "type": "JUNCTION", "given": False, "appended": True}
                snapper.add(hit, x, y)
            ends.append(hit)
        a, b = ends
        if a == b:
            skipped += 1
            continue
        length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)) * k
        d = _num(p, r.link_diameter)
        diam = d * DIAMETER_UNITS.get(r.diameter_units, 0.0254) * to_len if d else default_diam
        name = _unique(_text(p, r.link_id) or f"C{len(conduits) + 1}", ltaken, "C")
        conduits.append(
            {
                "name": name,
                "a": a,
                "b": b,
                "pts": pts,
                "length": max(length, 0.1),
                "diam": diam,
                "n": _num(p, r.link_roughness) or r.default_roughness,
                "up": _num(p, r.link_up_invert),
                "dn": _num(p, r.link_down_invert),
            }
        )
    if appended:
        out.notes.append(f"Added {appended} junctions where conduit ends met no node within {r.snap:g} (coordinate units).")
    if skipped:
        out.notes.append(f"Skipped {skipped} conduits: too short, or both ends on the same node.")

    # Node inverts unknown: from the pipes' inverts, else none yet (Elevations from Terrain).
    lowered: set[str] = set()
    for c in conduits:
        for end, inv in ((c["a"], c["up"]), (c["b"], c["dn"])):
            nd = node[end]
            if inv is not None and (nd["invert"] is None or inv < nd["invert"]):
                if nd["invert"] is not None and nd["given"]:
                    lowered.add(end)
                nd["invert"] = inv
                if nd["rim"] is None:
                    nd["rim"] = inv + default_depth
    if lowered:
        out.notes.append(
            f"Lowered the invert of {len(lowered)} nodes to meet the pipes below them "
            f"({', '.join(sorted(lowered)[:8])}{'…' if len(lowered) > 8 else ''}), in {lu}."
        )
    missing = [n for n, v in node.items() if v["invert"] is None]
    for n in missing:
        node[n]["invert"] = 0.0
        node[n]["rim"] = default_depth
    if missing:
        out.notes.append(f"{len(missing)} nodes have no elevation yet (set to 0): SWMM › Elevations from Terrain sets them from a DEM.")

    # Downhill: a conduit whose ends say it runs uphill is turned round.
    if r.orient_downhill:
        turned = 0
        for c in conduits:
            ua = c["up"] if c["up"] is not None else (node[c["a"]]["invert"] if node[c["a"]]["given"] else None)
            ub = c["dn"] if c["dn"] is not None else (node[c["b"]]["invert"] if node[c["b"]]["given"] else None)
            if ua is not None and ub is not None and ub > ua + 1e-6:
                c["a"], c["b"], c["up"], c["dn"] = c["b"], c["a"], c["dn"], c["up"]
                c["pts"] = c["pts"][::-1]
                turned += 1
        if turned:
            out.notes.append(f"Turned {turned} conduits to run downhill, by their inverts.")

    # Outfalls: given, else nodes that only receive flow.
    if r.outfalls_at_ends and not any(v["type"] == "OUTFALL" for v in node.values()):
        outgoing = {c["a"] for c in conduits}
        incoming = {c["b"] for c in conduits}
        ends = [n for n in incoming if n not in outgoing]
        for n in ends:
            node[n]["type"] = "OUTFALL"
        if ends:
            out.notes.append(f"Made {len(ends)} nodes that only receive flow into outfalls: {', '.join(sorted(ends)[:10])}{'…' if len(ends) > 10 else ''}.")
    # Every node's rim is at least its crown.
    for c in conduits:
        for end, inv in ((c["a"], c["up"]), (c["b"], c["dn"])):
            nd = node[end]
            base = inv if inv is not None else nd["invert"]
            if nd["rim"] < base + c["diam"]:
                nd["rim"] = base + c["diam"]

    # -- subcatchments
    sub_rows = []
    staken: set[str] = set()
    for f in subs:
        ring = _ring(f.get("geometry"))
        if len(ring) < 4:
            continue
        p = f.get("properties") or {}
        name = _unique(_text(p, r.sub_id) or f"S{len(sub_rows) + 1}", staken, "S")
        xs, ys = np.array([q[0] for q in ring]), np.array([q[1] for q in ring])
        a_coord = abs(_area(ring))
        area_len2 = a_coord * k * k  # model length squared
        area = area_len2 / 43560.0 if us else area_len2 / 10000.0  # acres or hectares
        cx, cy = float(xs.mean()), float(ys.mean())
        outlet = _name(_text(p, r.sub_outlet))
        if outlet not in node:
            outlet = min(node, key=lambda n: (node[n]["x"] - cx) ** 2 + (node[n]["y"] - cy) ** 2) if node else ""
        width = _num(p, r.sub_width) or math.sqrt(area_len2)
        sub_rows.append(
            {
                "name": name,
                "ring": ring,
                "outlet": outlet,
                "area": area,
                "imperv": min(max(_num(p, r.sub_imperv) if _num(p, r.sub_imperv) is not None else 50.0, 0.0), 100.0),
                "width": width,
                "slope": _num(p, r.sub_slope) or 0.5,
                "centre": (cx, cy),
            }
        )
    if subs and sub_rows:
        out.notes.append(
            "Subcatchments: width √area, slope 0.5 % and imperviousness 50 % where no field gave them; "
            "SWMM › Subcatchment Builder works them out from a DEM and land cover."
        )

    out.text = _write(node, conduits, sub_rows, r, us, title)
    out.nodes, out.conduits, out.subcatchments = len(node), len(conduits), len(sub_rows)
    return out


def storm(depth: float) -> list[tuple[str, float]]:
    """The SCS Type II 24-hour storm as cumulative depth every 30 minutes."""
    hours = [h for h, _ in SCS_TYPE_II]
    frac = [f for _, f in SCS_TYPE_II]
    rows = []
    for i in range(0, 49):
        h = i / 2
        rows.append((f"{int(h)}:{'30' if i % 2 else '00'}", round(float(np.interp(h, hours, frac)) * depth, 4)))
    return rows


def _write(node: dict, conduits: list, subs: list, r: Recipe, us: bool, title: str) -> str:
    d = Doc()
    d.add("TITLE", [title or "Built from GIS by SWMM 6 for RustGIS"])
    options = [
        ("FLOW_UNITS", "CFS" if us else "CMS"),
        ("INFILTRATION", "HORTON"),
        ("FLOW_ROUTING", "DYNWAVE"),
        ("LINK_OFFSETS", "DEPTH"),
        ("MIN_SLOPE", "0"),
        ("ALLOW_PONDING", "NO"),
        ("START_DATE", "01/01/2024"),
        ("START_TIME", "00:00:00"),
        ("REPORT_START_DATE", "01/01/2024"),
        ("REPORT_START_TIME", "00:00:00"),
        ("END_DATE", "01/02/2024"),
        ("END_TIME", "06:00:00"),
        ("DRY_DAYS", "0"),
        ("REPORT_STEP", "00:05:00"),
        ("WET_STEP", "00:01:00"),
        ("DRY_STEP", "01:00:00"),
        ("ROUTING_STEP", "0:00:05"),
        ("VARIABLE_STEP", "0.75"),
        ("INERTIAL_DAMPING", "PARTIAL"),
        ("NORMAL_FLOW_LIMITED", "BOTH"),
        ("MIN_SURFAREA", "0"),
    ]
    if r.crs:
        options.append(("CRS", r.crs))
    for k, v in options:
        d.add("OPTIONS", [k, v])
    d.add("EVAPORATION", ["CONSTANT", 0.0])
    depth = r.storm_depth or (2.0 if us else 50.0)
    d.add("RAINGAGES", ["RG1", "CUMULATIVE", "0:30", 1.0, "TIMESERIES", "SCS_II_24H"], ";;Name  Format  Interval  SCF  Source")
    for s in subs:
        name = s["name"]
        d.add(
            "SUBCATCHMENTS",
            [name, "RG1", s["outlet"], round(s["area"], 4), round(s["imperv"], 2), round(s["width"], 2), round(s["slope"], 3), 0],
            ";;Name  RainGage  Outlet  Area  %Imperv  Width  %Slope  CurbLen",
        )
        d.add(
            "SUBAREAS",
            [name, 0.012, 0.15, 0.05 if us else 1.27, 0.1 if us else 2.54, 25, "OUTLET"],
            ";;Subcatchment  N-Imperv  N-Perv  S-Imperv  S-Perv  PctZero  RouteTo",
        )
        d.add("INFILTRATION", [name, *([3.0, 0.5] if us else [76.2, 12.7]), 4, 7, 0], ";;Subcatchment  MaxRate  MinRate  Decay  DryTime  MaxInfil")
    for name, v in node.items():
        if v["type"] == "JUNCTION":
            d.add(
                "JUNCTIONS",
                [name, round(v["invert"], 3), round(max(v["rim"] - v["invert"], 0.0), 3), 0, 0, 0],
                ";;Name  Elevation  MaxDepth  InitDepth  SurDepth  Aponded",
            )
    for name, v in node.items():
        if v["type"] == "OUTFALL":
            d.add("OUTFALLS", [name, round(v["invert"], 3), "FREE", "", "NO"], ";;Name  Elevation  Type  StageData  Gated")
    for name, v in node.items():
        if v["type"] == "STORAGE":
            area = 1000.0 if us else 100.0
            d.add(
                "STORAGE",
                [name, round(v["invert"], 3), round(max(v["rim"] - v["invert"], 0.0), 3), 0, "FUNCTIONAL", 0, 0, area, 0, 0],
                ";;Name  Elev  MaxDepth  InitDepth  Shape  A1  A2  A0  SurDepth  Fevap",
            )
    for c in conduits:
        up = max(c["up"] - node[c["a"]]["invert"], 0.0) if c["up"] is not None else 0.0
        dn = max(c["dn"] - node[c["b"]]["invert"], 0.0) if c["dn"] is not None else 0.0
        d.add(
            "CONDUITS",
            [c["name"], c["a"], c["b"], round(c["length"], 3), c["n"], round(up, 3), round(dn, 3), 0, 0],
            ";;Name  FromNode  ToNode  Length  Roughness  InOffset  OutOffset  InitFlow  MaxFlow",
        )
        d.add("XSECTIONS", [c["name"], "CIRCULAR", round(c["diam"], 4), 0, 0, 0, 1], ";;Link  Shape  Geom1  Geom2  Geom3  Geom4  Barrels")
    d.sections["TIMESERIES"] = [f";;Design storm: SCS Type II, 24 hours, {depth:g} {'in' if us else 'mm'} (cumulative)"]
    d.titles["TIMESERIES"] = "[TIMESERIES]"
    for t, v in storm(depth):
        d.add("TIMESERIES", ["SCS_II_24H", t, v])
    d.add("REPORT", ["SUBCATCHMENTS", "ALL"])
    d.add("REPORT", ["NODES", "ALL"])
    d.add("REPORT", ["LINKS", "ALL"])
    d.add("MAP", ["UNITS", r.map_units])
    for name, v in node.items():
        d.add("COORDINATES", [name, round(v["x"], 4), round(v["y"], 4)], ";;Node  X-Coord  Y-Coord")
    for c in conduits:
        for x, y in c["pts"][1:-1]:
            d.add("VERTICES", [c["name"], round(x, 4), round(y, 4)], ";;Link  X-Coord  Y-Coord")
    for s in subs:
        for x, y in s["ring"]:
            d.add("POLYGONS", [s["name"], round(x, 4), round(y, 4)], ";;Subcatchment  X-Coord  Y-Coord")
    if subs:
        cx = float(np.mean([s["centre"][0] for s in subs]))
        cy = float(np.mean([s["centre"][1] for s in subs]))
    elif node:
        cx = float(np.mean([v["x"] for v in node.values()]))
        cy = float(np.mean([v["y"] for v in node.values()]))
    else:
        cx = cy = 0.0
    d.add("SYMBOLS", ["RG1", round(cx, 4), round(cy, 4)], ";;Gage  X-Coord  Y-Coord")
    d.titles["POLYGONS"] = "[Polygons]"
    return d.text()
