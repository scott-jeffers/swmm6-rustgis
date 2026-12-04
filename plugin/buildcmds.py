"""Model building: a SWMM model from GIS layers, its connectivity fixed, elevations from a DEM,
and subcatchment parameters worked out from terrain and land cover.

The SWMM counterparts of InfoWater Pro's GIS Gateway, Network Review tools, Elevation Extractor
and InfoSWMM's Subcatchment Manager (docs/PARITY.md).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import livecmds as lc
from rustgis_plugin import Request, host
from swmm6 import build, live

#: Metres in one foot, and in one US survey foot.
FOOT = 0.3048
US_FOOT = 1200 / 3937


def _text(req: Request, key: str) -> str:
    v = req.params.get(key)
    return "" if v is None else str(v).strip()


def _flag(req: Request, key: str, default: bool) -> bool:
    v = req.params.get(key)
    if v is None or v == "":
        return default
    return v not in (False, "false", "False", 0, "0", "no")


def _number(req: Request, key: str, default: float) -> float:
    try:
        v = req.params.get(key)
        return float(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def layer_crs(name: str) -> str:
    """A map layer's coordinate system, as host.layers gives it ("EPSG:32618", or WKT)."""
    for x in host.layers():
        if str(x.get("name")) == name:
            return str(x.get("crs") or "EPSG:4326")
    raise ValueError(f"No layer called {name} on the map")


def choose_crs(given: str, layer: str) -> tuple[str, Any]:
    """The model's coordinate system: the one given, else the layer's own, else (a layer in
    longitude/latitude) the UTM zone it lies in. Returns (what host.features is asked for, CRS)."""
    from pyproj import CRS
    from pyproj.aoi import AreaOfInterest
    from pyproj.database import query_utm_crs_info

    text = given or layer_crs(layer)
    crs = CRS.from_user_input(f"EPSG:{text}" if text.isdigit() else text)
    if crs.is_geographic:
        fc = host.features(layer, limit=500)
        xs = [c for f in fc.get("features", []) for c in _xy(f.get("geometry"))]
        if not xs:
            raise ValueError(f"{layer} has no features")
        lon = sum(p[0] for p in xs) / len(xs)
        lat = sum(p[1] for p in xs) / len(xs)
        info = query_utm_crs_info(datum_name="WGS 84", area_of_interest=AreaOfInterest(lon, lat, lon, lat))
        crs = CRS.from_epsg(int(info[0].code))
    code = crs.to_epsg()
    return (f"EPSG:{code}" if code else "layer"), crs


def _xy(g: dict | None) -> list[tuple[float, float]]:
    if not g:
        return []
    c = g.get("coordinates")
    t = g.get("type")
    if t == "Point":
        return [tuple(c[:2])]
    if t in ("LineString", "MultiPoint"):
        return [tuple(p[:2]) for p in c]
    if t in ("Polygon", "MultiLineString"):
        return [tuple(p[:2]) for part in c for p in part]
    if t == "MultiPolygon":
        return [tuple(p[:2]) for poly in c for part in poly for p in part]
    return []


def metres_per_unit(crs: Any) -> float:
    try:
        return float(crs.axis_info[0].unit_conversion_factor)
    except Exception:  # noqa: BLE001
        return 1.0


def read_layer(name: str, crs: str, selected: bool) -> list[dict]:
    fc = host.call("host.features", {"layer": name, "selected": selected, "crs": crs})
    feats = fc.get("features", []) if isinstance(fc, dict) else []
    if selected and not feats:
        fc = host.call("host.features", {"layer": name, "crs": crs})
        feats = fc.get("features", [])
    return feats


def models_home() -> Path:
    docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "SWMM 6 Models"


def build_from_gis(req: Request) -> dict:
    """Build Model from GIS: a new SWMM model from layers of manholes, pipes and catchments."""
    nodes_layer, links_layer = _text(req, "nodes"), _text(req, "conduits")
    if not nodes_layer or not links_layer:
        raise ValueError("Pick the layer of manholes (points) and the layer of pipes (lines)")
    subs_layer = _text(req, "subcatchments")
    title = _text(req, "name") or Path(links_layer).stem or "New model"
    stem = "".join(c if (c.isalnum() or c in " -_") else "_" for c in title).strip() or "model"
    where = _text(req, "save_as")
    inp = Path(where).expanduser() if where else models_home() / stem / f"{stem.replace(' ', '_')}.inp"
    if inp.suffix.lower() != ".inp":
        inp = inp / f"{stem.replace(' ', '_')}.inp"
    if inp.is_file() and not _flag(req, "replace", False):
        raise ValueError(f"{inp} exists: tick 'Replace it' to build it again (the old one is kept as a backup), or give another name")

    ask, crs = choose_crs(_text(req, "crs"), nodes_layer)
    mpu = metres_per_unit(crs)
    units = _text(req, "units") or "Automatic"
    feet = abs(mpu - FOOT) < 1e-4 or abs(mpu - US_FOOT) < 1e-6
    us = units.startswith("US") or (units == "Automatic" and feet)
    to_model = mpu / (FOOT if us else 1.0)  # one coordinate unit, in model length units
    recipe = build.Recipe(
        unit_system="US" if us else "SI",
        coord_to_model=to_model,
        node_id=_text(req, "node_id") or None,
        node_invert=_text(req, "node_invert") or None,
        node_rim=_text(req, "node_rim") or None,
        node_depth=_text(req, "node_depth") or None,
        node_type=_text(req, "node_type") or None,
        outfall_id=_text(req, "outfall_id") or None,
        link_id=_text(req, "link_id") or None,
        link_diameter=_text(req, "link_diameter") or None,
        diameter_units=(_text(req, "diameter_units") or ("inches" if us else "millimetres")).lower(),
        link_roughness=_text(req, "link_roughness") or None,
        link_up_invert=_text(req, "link_up_invert") or None,
        link_down_invert=_text(req, "link_down_invert") or None,
        sub_id=_text(req, "sub_id") or None,
        sub_outlet=_text(req, "sub_outlet") or None,
        sub_imperv=_text(req, "sub_imperv") or None,
        sub_slope=_text(req, "sub_slope") or None,
        sub_width=_text(req, "sub_width") or None,
        snap=_number(req, "snap", 3.0 if us else 1.0) / to_model,  # given in ft or m
        orient_downhill=_flag(req, "orient_downhill", True),
        outfalls_at_ends=_flag(req, "outfalls_at_ends", True),
        storm_depth=_number(req, "storm_depth", 0.0),
        crs=f"EPSG:{crs.to_epsg()}" if crs.to_epsg() else "",
        map_units="Feet" if feet else ("Meters" if abs(mpu - 1) < 1e-9 else "None"),
    )
    selected = _flag(req, "selected_only", False)
    nodes = read_layer(nodes_layer, ask, selected)
    links = read_layer(links_layer, ask, selected)
    subs = read_layer(subs_layer, ask, selected) if subs_layer else []
    outfalls_layer = _text(req, "outfalls")
    outs = read_layer(outfalls_layer, ask, selected) if outfalls_layer else []
    if not nodes and not links:
        raise ValueError(f"{nodes_layer} and {links_layer} have no features")
    built = build.build(nodes, links, subs, recipe, title, outs)

    inp.parent.mkdir(parents=True, exist_ok=True)
    notes = []
    if inp.is_file():
        backup = inp.with_name(inp.stem + ".backup.inp")
        backup.write_bytes(inp.read_bytes())
        notes.append(f"The model that was there is kept as {backup.name}.")
        gpkg = live.Model.of(inp).gpkg
        if gpkg.is_file():
            for name in lc.layer_names(live.Model.of(inp)).values():
                if name in lc.on_map():
                    host.run("layer.remove", {"layer": name})
            gpkg.unlink()
    inp.write_text(built.text, encoding="utf-8")
    if not recipe.crs:
        inp.with_suffix(".prj").write_text(crs.to_wkt(), encoding="utf-8")
    recipe_path = inp.with_name(inp.stem + ".swmm6-build.json")
    recipe_path.write_text(json.dumps({k: v for k, v in req.params.items() if k not in ("panel",)}, indent=1, default=str), encoding="utf-8")

    opened = lc.open_model(Request({"params": {}}), inp)
    unit_words = "US units (CFS, feet)" if us else "SI units (CMS, metres)"
    head = (
        f"Built {inp.name}: {built.nodes} nodes, {built.conduits} conduits, {built.subcatchments} subcatchments, "
        f"in {recipe.crs or 'the layers’ coordinate system'} and {unit_words}."
    )
    lines = [
        head,
        *built.notes,
        *notes,
        f"The field mapping is saved as {recipe_path.name}: Build Model from GIS with the same choices rebuilds it.",
        "Next: Fix Connectivity, Elevations from Terrain, Subcatchment Builder, then Check Model and Run.",
        "",
        opened["report"],
    ]
    host.notify(head)
    return {"model": str(inp), "nodes": built.nodes, "conduits": built.conduits, "subcatchments": built.subcatchments, "report": "\n".join(lines)}


# ---------------------------------------------------------------------------------------
# Fix Connectivity
# ---------------------------------------------------------------------------------------

FIX_COLORS = {
    "flow direction": "#e66101",
    "no outfall": "#000000",
    "outfall connections": "#a6611a",
    "close nodes": "#d7191c",
    "split candidates": "#fdae61",
    "orphan nodes": "#984ea3",
    "parallel conduits": "#2c7bb6",
    "crossing conduits": "#4daf4a",
}


def fix_connectivity(req: Request) -> dict:
    """Fix Connectivity: close nodes, nodes on conduits, orphans, parallel and crossing
    conduits, on the map to review, and the fixes made when asked."""
    from swmm6 import fixes, inptext, store

    model = lc.active(req)
    lc.require_saved(model, "Fix Connectivity")
    unit = store.meta(model.gpkg).get("unit_system", "US")
    tol = _number(req, "tolerance", 1.0 if unit == "US" else 0.3)
    live.sync(model)
    doc = inptext.Doc.read(model.inp)
    rv = fixes.review(doc, tol)
    options = (
        ("close nodes", "merge_close", True),
        ("split candidates", "split", True),
        ("orphan nodes", "remove_orphans", False),
        ("flow direction", "direction", True),
        ("no outfall", "outfall_parts", True),
        ("outfall connections", "outfall_links", True),
    )
    chosen = {k for k, key, default in options if _flag(req, key, default)}
    mode = _text(req, "mode") or "Review"
    u = "ft" if unit == "US" else "m"
    counts = ", ".join(f"{rv.count(k)} {k}" for k in fixes.KINDS)
    lines = [f"Connectivity of {model.inp.name} within {tol:g} {u}: {counts}."]
    if mode.lower().startswith("fix") and any(f.kind in chosen for f in rv.findings):
        done = fixes.apply(doc, rv, chosen)
        outcome = live.rewrite(model, doc)
        lc.show(model, live.MODEL_LAYERS)
        lines += [f"Fixed ({model.backup.name} keeps the model as it was):", *done[:300]]
        if len(done) > 300:
            lines.append(f"… and {len(done) - 300} more.")
        lines += [m for m in outcome.messages[:2]]
        rv = fixes.review(inptext.Doc.read(model.inp), tol)
        left = [k for k in fixes.KINDS if rv.count(k)]
        lines.append("Left to review: " + (", ".join(f"{rv.count(k)} {k}" for k in left) if left else "nothing."))
    else:
        lines.append("Nothing changed: they're on the map as Model Fixes. Choose Fix to make the fixes ticked.")
        lines += [f"{f.kind}: {f.element} {f.detail}" for f in rv.findings[:300]]
    _show_findings(model, rv)
    host.notify(lines[0])
    return {"findings": len(rv.findings), "report": "\n".join(lines)}


def _show_findings(model: live.Model, rv: Any) -> None:
    from swmm6 import store

    name = f"{model.inp.stem} Model Fixes"
    if name in lc.on_map():
        host.run("layer.remove", {"layer": name})
    if not rv.findings:
        store.drop_table(model.gpkg, "fixes")
        return
    place = live.placement_of(model)
    pts = place.to_lonlat([f.at for f in rv.findings])
    feats = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": p},
            "properties": {"kind": f.kind, "element": f.element, "other": f.other, "detail": f.detail, "element_kind": f.element_kind},
        }
        for f, p in zip(rv.findings, pts, strict=True)
    ]
    store.write_table(model.gpkg, "fixes", "POINT", feats, key="element")
    host.run("gpkg.addLayer", {"path": str(model.gpkg), "table": "fixes", "name": name})
    expr = "CASE " + " ".join(f"WHEN \"kind\" = '{k}' THEN '{c}'" for k, c in FIX_COLORS.items()) + " ELSE '#9e9e9e' END"
    host.run("layer.symbolBy", {"layer": name, "fill": expr, "size": "11"})
    host.run("layer.marker", {"layer": name, "shape": "square"})


# ---------------------------------------------------------------------------------------
# Elevations from Terrain
# ---------------------------------------------------------------------------------------


def raster_path(layer: str) -> Path:
    """A raster layer as a GeoTIFF this plugin can read: RustGIS writes it out (it doesn't tell
    plugins where layers' files are), band 1, into a temporary folder."""
    import tempfile

    folder = Path(tempfile.gettempdir()) / "swmm6-rasters"
    folder.mkdir(exist_ok=True)
    safe = "".join(c if c.isalnum() else "_" for c in layer)[:60] or "raster"
    target = folder / f"{safe}.tif"
    target.unlink(missing_ok=True)
    try:
        host.run("share.exportRaster", {"layer": layer, "path": str(target), "band": 1})
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Couldn't read the raster {layer}: {e}") from e
    if not target.is_file():
        raise ValueError(f"Couldn't read the raster {layer}")
    return target


def elevations_from_terrain(req: Request) -> dict:
    """Elevations from Terrain: node rims (and inverts) from a DEM on the map."""
    import numpy as np
    from swmm6 import store, terrain

    model = lc.active(req)
    lc.require_saved(model, "Elevations from Terrain")
    layer = _text(req, "dem")
    if not layer:
        raise ValueError("Pick the terrain (DEM) layer")
    path = raster_path(layer)
    meta = store.meta(model.gpkg)
    us = meta.get("unit_system", "US") == "US"
    u = "ft" if us else "m"
    z_m = FOOT if (_text(req, "dem_units") or "metres").startswith("f") else 1.0
    to_model = z_m / (FOOT if us else 1.0)  # one DEM unit, in model length units
    mode = _text(req, "set") or "Rims (inverts kept)"
    default_depth = _number(req, "depth", 0.0) or (6.0 if us else 2.0)
    feats = store.read_features(model.gpkg, "nodes")
    chosen = set(lc._selected(model)[0]) if _flag(req, "selected_only", False) else set()
    feats = [f for f in feats if f.get("geometry") and (not chosen or f["properties"]["name"] in chosen)]
    if not feats:
        raise ValueError("No nodes to set")
    lon = np.array([f["geometry"]["coordinates"][0] for f in feats])
    lat = np.array([f["geometry"]["coordinates"][1] for f in feats])
    with terrain.Dem(path) as dem:
        ground = dem.sample(lon, lat, "EPSG:4326") * to_model
    changes: dict[str, dict[str, Any]] = {}
    off, negative = 0, []
    for f, g in zip(feats, ground, strict=True):
        p = f["properties"]
        name = p["name"]
        if not np.isfinite(g):
            off += 1
            continue
        inv = float(p.get("invert_elev") or 0.0)
        depth = float(p.get("max_depth") or 0.0)
        kind = str(p.get("type") or "").upper()
        blank = inv == 0.0 and depth in (0.0, default_depth)
        if mode.startswith("Only") and not blank:
            continue
        if mode.startswith("Rims (") and not blank:
            if kind == "OUTFALL":
                continue
            if g - inv <= 0:
                negative.append(name)
                continue
            changes[name] = {"max_depth": round(g - inv, 3)}
        else:
            d = depth if depth > 0 and not blank else default_depth
            changes[name] = {"invert_elev": round(g - d, 3), "max_depth": round(d, 3) if kind != "OUTFALL" else depth}
    graded = 0
    slope = _number(req, "grade", 0.0)
    if slope > 0 and not mode.startswith("Rims ("):
        ground_of = {f["properties"]["name"]: float(g) for f, g in zip(feats, ground, strict=True) if np.isfinite(g)}
        graded = _grade(model, changes, ground_of, slope / 100.0)
    store.update_rows(model.gpkg, "nodes", changes)
    lines = [f"Set {len(changes)} of {len(feats)} nodes from {layer} ({mode.lower()}), in {u}."]
    if graded:
        lines.append(
            f"Graded {graded} nodes deeper so every pipe falls at least {slope:g} % toward its outfall (pipes get deeper where the ground rises downstream)."
        )
    if off:
        lines.append(f"{off} nodes lie off the terrain or on cells with no data: left as they were.")
    if negative:
        lines.append(
            f"{len(negative)} nodes have their invert above the ground there, left as they were: {', '.join(negative[:10])}{'…' if len(negative) > 10 else ''}."
        )
    if _flag(req, "lengths_3d", False):
        lines.append(_lengths_3d(model, changes))
    lc.show(model, ["nodes", "links"])
    lines.append("SWMM › Run saves them to the .inp; the SWMM Model panel shows each node's.")
    host.notify(lines[0])
    return {"updated": len(changes), "report": "\n".join(lines)}


def _grade(model: live.Model, changes: dict[str, dict[str, Any]], ground: dict[str, float], slope: float) -> int:
    """Lowers inverts, from the top of the network down, so each conduit falls at least
    ``slope`` (m/m) along its length: a node's invert is at most each upstream invert less the
    fall over the pipe. Returns how many nodes it lowered."""
    from collections import deque

    from swmm6 import network

    net = network.Network.read(model.gpkg)
    inv = {n: float((changes.get(n) or {}).get("invert_elev", p.get("invert_elev") or 0.0)) for n, p in net.nodes.items()}
    links = [
        (str(p.get("from_node")), str(p.get("to_node")), float(p.get("length") or 0.0))
        for p in net.links.values()
        if str(p.get("type", "")).upper() == "CONDUIT"
    ]
    into: dict[str, list[tuple[str, float]]] = {}
    indeg = dict.fromkeys(net.nodes, 0)
    out: dict[str, list[str]] = {}
    for a, b, length in links:
        into.setdefault(b, []).append((a, length))
        out.setdefault(a, []).append(b)
        indeg[b] = indeg.get(b, 0) + 1
    q = deque(n for n, k in indeg.items() if k == 0)
    order = []
    while q:
        n = q.popleft()
        order.append(n)
        for m in out.get(n, ()):
            indeg[m] -= 1
            if indeg[m] == 0:
                q.append(m)
    order += [n for n in net.nodes if n not in set(order)]  # loops: once more, in any order
    lowered = 0
    for n in order:
        cap = min((inv[a] - slope * length for a, length in into.get(n, ())), default=None)
        if cap is not None and cap < inv[n] - 1e-6:
            inv[n] = cap
            c = changes.setdefault(n, {})
            c["invert_elev"] = round(cap, 3)
            if n in ground and str(net.nodes[n].get("type", "")).upper() != "OUTFALL":
                c["max_depth"] = round(ground[n] - cap, 3)
            lowered += 1
    return lowered


def _lengths_3d(model: live.Model, changed: dict[str, dict[str, Any]]) -> str:
    from swmm6 import network, store

    net = network.Network.read(model.gpkg)
    unit = store.meta(model.gpkg).get("unit_system", "US")
    inv = {n: float((changed.get(n) or {}).get("invert_elev", p.get("invert_elev") or 0.0)) for n, p in net.nodes.items()}
    upd = {}
    for lk, p in net.links.items():
        if str(p.get("type", "")).upper() != "CONDUIT":
            continue
        plan = net.geometry_length(lk, unit)
        if not plan:
            continue
        a, b = str(p.get("from_node")), str(p.get("to_node"))
        dz = (inv.get(a, 0) + float(p.get("offset_up") or 0)) - (inv.get(b, 0) + float(p.get("offset_dn") or 0))
        upd[lk] = {"length": round(math.hypot(plan, dz), 3)}
    store.update_rows(model.gpkg, "links", upd)
    return f"Conduit lengths set in 3D, from their lines on the map and their end inverts: {len(upd)} conduits."


# ---------------------------------------------------------------------------------------
# Subcatchment Builder
# ---------------------------------------------------------------------------------------

#: Infiltration by hydrologic soil group, in inches and in/hr (SWMM 5 manual, NRCS rates).
#: Horton: max rate, min rate, decay /hr, dry time days. Green-Ampt: suction, Ksat, IMD.
#: Curve number: pervious open space in good condition.
SOIL_GROUPS = {
    "A": {"horton": (5.0, 0.45, 4.0, 7.0), "green_ampt": (2.4, 0.45, 0.35), "cn": 39},
    "B": {"horton": (3.0, 0.22, 4.0, 7.0), "green_ampt": (4.3, 0.22, 0.30), "cn": 61},
    "C": {"horton": (2.0, 0.10, 4.0, 7.0), "green_ampt": (6.7, 0.10, 0.25), "cn": 74},
    "D": {"horton": (1.0, 0.03, 4.0, 7.0), "green_ampt": (9.4, 0.03, 0.20), "cn": 80},
}


def _model_polys(feats: list[dict], place: Any) -> list[tuple[dict, Any]]:
    """Features' polygons in model coordinates, as shapely geometries."""
    from shapely.geometry import Polygon, shape
    from shapely.ops import transform

    out = []
    for f in feats:
        g = f.get("geometry")
        if not g or g.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        try:
            geom = shape(g)
            geom = transform(lambda x, y, z=None: tuple(zip(*place.to_model(list(zip(x, y, strict=True))), strict=True)), geom)
            if not geom.is_valid:
                geom = geom.buffer(0)
        except Exception:  # noqa: BLE001 - a broken polygon is skipped
            continue
        if isinstance(geom, Polygon) or geom.geom_type == "MultiPolygon":
            out.append((f.get("properties") or {}, geom))
    return out


def _soil_group(v: Any) -> str:
    s = str(v or "").strip().upper()
    if "/" in s:  # dual groups (A/D): drained / undrained; undrained is safer
        s = s.split("/")[-1]
    return s[:1] if s[:1] in SOIL_GROUPS else ""


def subcatchment_builder(req: Request) -> dict:
    """Subcatchment Builder: area, width, slope, imperviousness, infiltration and outlets of the
    model's subcatchments from their shapes, a DEM, impervious surfaces and soils."""
    import numpy as np
    from shapely import STRtree
    from shapely.geometry import Point
    from swmm6 import inptext, network, store, terrain

    model = lc.active(req)
    lc.require_saved(model, "Subcatchment Builder")
    meta = store.meta(model.gpkg)
    us = meta.get("unit_system", "US") == "US"
    place = live.placement_of(model)
    feats = store.read_features(model.gpkg, "subcatchments")
    names = set(lc.layer_names(model))
    chosen: set[str] = set()
    if _flag(req, "selected_only", False) and lc.layer_names(model)["subcatchments"] in lc.on_map():
        fc = host.features(lc.layer_names(model)["subcatchments"], selected=True)
        chosen = {str((f.get("properties") or {}).get("name")) for f in fc.get("features", [])}
    del names
    subs = [(p, g) for p, g in _model_polys(feats, place) if not chosen or p.get("name") in chosen]
    if not subs:
        raise ValueError("The model has no subcatchments drawn as polygons (Build Model from GIS adds them from a layer)")
    sq_per = 43560.0 if us else 10000.0  # model length² per acre / hectare
    updates: dict[str, dict[str, Any]] = {}
    lines = []

    # Area and width.
    width_method = _text(req, "width") or "Area ÷ flow length"
    for p, g in subs:
        u = updates.setdefault(p["name"], {})
        u["area"] = round(g.area / sq_per, 4)
        if width_method.startswith("Area"):
            rect = g.minimum_rotated_rectangle
            xs, ys = rect.exterior.coords.xy
            sides = sorted({round(math.dist((xs[i], ys[i]), (xs[i + 1], ys[i + 1])), 6) for i in range(4)})
            flow = max(sides[-1] / 2, 1e-6)  # half the long axis: the flow path to a drain along the middle
            u["width"] = round(g.area / flow, 2)
        elif width_method.startswith("√"):
            u["width"] = round(math.sqrt(g.area), 2)
    lines.append(f"Area and width ({width_method.lower()}) of {len(subs)} subcatchments, from their polygons.")

    # Slope.
    dem_layer = _text(req, "dem")
    if dem_layer:
        z_m = FOOT if (_text(req, "dem_units") or "metres").startswith("f") else 1.0
        with terrain.Dem(raster_path(dem_layer)) as dem:
            rings = [
                np.array(place.to_lonlat(list(g.exterior.coords if g.geom_type == "Polygon" else max(g.geoms, key=lambda q: q.area).exterior.coords)))
                for _, g in subs
            ]
            slopes = dem.slope_pct(rings, "EPSG:4326", z_m)
        k = 0
        for (p, _), s in zip(subs, slopes, strict=True):
            if math.isfinite(s):
                updates[p["name"]]["slope"] = round(max(s, 0.05), 3)
                k += 1
        lines.append(f"Slope of {k} subcatchments: the mean slope of {dem_layer} over each.")

    # Imperviousness.
    imp_layer = _text(req, "impervious")
    if imp_layer:
        field_name = _text(req, "impervious_field")
        polys = _model_polys(host.features(imp_layer).get("features", []), place)
        geoms = [g for _, g in polys]
        fracs = []
        for p, _ in polys:
            v = p.get(field_name) if field_name else 100.0
            try:
                fracs.append(min(max(float(v), 0.0), 100.0) / 100.0)
            except (TypeError, ValueError):
                fracs.append(1.0)
        tree = STRtree(geoms) if geoms else None
        for p, g in subs:
            covered = 0.0
            if tree is not None:
                for k in tree.query(g):
                    inter = g.intersection(geoms[int(k)])
                    if not inter.is_empty:
                        covered += inter.area * fracs[int(k)]
            updates[p["name"]]["imperv_pct"] = round(min(covered / g.area * 100, 100.0), 2) if g.area else 0.0
        lines.append(
            f"Imperviousness from {imp_layer}"
            + (f" (its {field_name} as each polygon's percent)" if field_name else " (every polygon counted as impervious)")
            + "."
        )

    # Outlets (not an attribute the layers carry back: written into the .inp below).
    new_outlets: dict[str, str] = {}
    if _flag(req, "outlets", False):
        net = network.Network.read(model.gpkg)
        npts = {n: place.to_model([g["coordinates"]])[0] for n, g in ((n, net.where("node", n)) for n in net.nodes) if g}
        nn = list(npts)
        tree = STRtree([Point(npts[n]) for n in nn]) if nn else None
        moved = 0
        for p, g in subs:
            if tree is None:
                break
            k = int(tree.nearest(g.representative_point()))
            if p.get("outlet") != nn[k]:
                new_outlets[p["name"]] = nn[k]
                moved += 1
        lines.append(f"Outlets: each subcatchment drains to the node nearest it ({moved} changed).")

    store.update_rows(model.gpkg, "subcatchments", updates)

    # Infiltration from soils and new outlets: sections the layers don't carry, so into the .inp.
    soil_layer = _text(req, "soils")
    doc = None
    if soil_layer or new_outlets:
        live.sync(model)
        doc = inptext.Doc.read(model.inp)
        if new_outlets:
            doc.edit("SUBCATCHMENTS", lambda r: [*r[:2], new_outlets[r[0]], *r[3:]] if r and r[0] in new_outlets and len(r) > 2 else None)
    if soil_layer and doc is not None:
        group_field = _text(req, "soil_group")
        if not group_field:
            raise ValueError("Pick the soils layer's hydrologic soil group field (A, B, C, D)")
        method = next((r[1].upper() for r in doc.rows("OPTIONS") if len(r) > 1 and r[0].upper() == "INFILTRATION"), "HORTON")
        polys = _model_polys(host.features(soil_layer).get("features", []), place)
        geoms = [g for _, g in polys]
        groups = [_soil_group(p.get(group_field)) for p, _ in polys]
        tree = STRtree(geoms) if geoms else None
        params: dict[str, list[float]] = {}
        for p, g in subs:
            w: dict[str, float] = {}
            if tree is not None:
                for k in tree.query(g):
                    grp = groups[int(k)]
                    if grp:
                        a = g.intersection(geoms[int(k)]).area
                        w[grp] = w.get(grp, 0.0) + a
            if not w:
                continue
            tot = sum(w.values())
            if method.startswith("CURVE"):
                cn = sum(SOIL_GROUPS[k_]["cn"] * a for k_, a in w.items()) / tot
                params[p["name"]] = [round(cn, 1), 0.5 if us else 12.7, 7]
            elif method.startswith(("GREEN", "MODIFIED_GREEN")):
                s, ks, imd = (sum(SOIL_GROUPS[k_]["green_ampt"][i] * a for k_, a in w.items()) / tot for i in range(3))
                f = 1.0 if us else 25.4
                params[p["name"]] = [round(s * f, 3), round(ks * f, 4), round(imd, 3)]
            else:
                mx, mn, dec, dry = (sum(SOIL_GROUPS[k_]["horton"][i] * a for k_, a in w.items()) / tot for i in range(4))
                f = 1.0 if us else 25.4
                params[p["name"]] = [round(mx * f, 3), round(mn * f, 4), round(dec, 2), round(dry, 1), 0]

        def change(r: list[str]) -> list[object] | None:
            return [r[0], *params[r[0]]] if r and r[0] in params else None

        n = doc.edit("INFILTRATION", change)
        lines.append(f"Infiltration ({method.replace('_', ' ').title()}) of {n} subcatchments from the soil groups of {soil_layer}, area-weighted.")
    if doc is not None:
        live.rewrite(model, doc)
    lc.show(model, live.MODEL_LAYERS)
    lines.append("SWMM › Run saves the new values to the .inp and runs the model with them.")
    host.notify(lines[0])
    return {"subcatchments": len(subs), "report": "\n".join(lines)}
