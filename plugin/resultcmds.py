"""The SWMM tab's results commands: the 2D surface (flood maps, animation, 3D, cell series),
result charts with observed data, and the status report.

They work on the active model (livecmds.active) and its GeoPackage and files.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import livecmds as lc
import numpy as np
from rustgis_plugin import Request, host
from swmm6 import charts, engine, live, store, twod

DEPTH_COLORS = "CASE WHEN \"min_depth\" >= 0.5 THEN '#08519c' WHEN \"min_depth\" >= 0.3 THEN '#3182bd' WHEN \"min_depth\" >= 0.1 THEN '#6baed6' WHEN \"min_depth\" >= 0.05 THEN '#9ecae1' ELSE '#c6dbef' END"
HAZARD_COLORS = "CASE " + " ".join(f"WHEN \"hazard\" = '{name}' THEN '{c}'" for _, _, name, c in twod.HAZARD_CLASSES) + " ELSE '#cccccc' END"


def names2d(model: live.Model) -> dict[str, str]:
    s = model.inp.stem
    return {
        "terrain": f"{s} Terrain",
        "max_depth": f"{s} Peak Flood Depth",
        "max_velocity": f"{s} Peak Flow Velocity",
        "hazard": f"{s} Flood Hazard",
        "max_wse": f"{s} Peak Water Level",
        "flood_max": f"{s} Flooded Cells",
        "flood_steps": f"{s} Flood Over Time",
        "velocity_steps": f"{s} Flow Arrows Over Time",
    }


def _require_2d(model: live.Model) -> twod.Files:
    f = twod.files(model.inp)
    if f is None:
        raise ValueError(f"{model.inp.name} has no 2D surface ([2D_MESH_FILE])")
    return f


def _ensure_built(model: live.Model) -> list[str]:
    f = _require_2d(model)
    if f.results is None or not f.results.is_file():
        raise ValueError(f"No 2D results for {model.inp.name} yet: SWMM › Run")
    return live.build_2d(model)


def _add_raster(path: Path, name: str, there: set[str]) -> bool:
    if name in there:
        host.run("layer.remove", {"layer": name})
    host.run("layer.addData", {"path": str(path), "name": name})
    return True


def _below_the_network(model: live.Model, group: str, mine: list[str]) -> None:
    """The 2D group under the network (the terrain would hide the pipes) and over the
    subcatchments (whose fill would hide the flood)."""
    names = lc.layer_names(model)
    network = {v for k, v in names.items() if k != "subcatchments"}
    others = [str(x.get("name")) for x in host.layers() if str(x.get("name")) not in mine]
    above = [i for i, name in enumerate(others) if name in network]
    if above:
        host.run("group.move", {"group": group, "to": max(above) + 1})


def flood_map(req: Request) -> dict:
    """2D Flood Map: the terrain in shaded relief, the peak flood depth over it, and the
    peak velocity, hazard and water level as layers to switch on."""
    model = lc.active(req)
    messages = _ensure_built(model)
    meta = store.meta(model.gpkg)
    rasters = {k: Path(v) for k, v in (meta.get("twod_rasters") or {}).items()}
    n = names2d(model)
    there = lc.on_map()
    added = []
    for key in ("terrain", "hazard", "max_velocity", "max_wse", "max_depth"):
        if key in rasters and rasters[key].is_file():
            _add_raster(rasters[key], n[key], there)
            added.append(n[key])
    if n["terrain"] in added:
        host.run("raster.symbology", {"layer": n["terrain"], "type": "shadedRelief", "ramp": "Terrain", "balanced": True, "zFactor": 3, "aerial": 0.3})
    if n["max_depth"] in added:
        top = max(0.3, float((meta.get("twod") or {}).get("max_depth") or 1.0))
        host.run("raster.mask", {"layer": n["max_depth"], "min": 0.03})
        host.run("raster.symbology", {"layer": n["max_depth"], "type": "stretch", "ramp": "Lagoon"})
        host.run("raster.stretch", {"layer": n["max_depth"], "type": "custom", "min": 0.0, "max": min(top, 1.5)})
    if n["max_velocity"] in added:
        host.run("raster.mask", {"layer": n["max_velocity"], "min": 0.05})
        host.run("raster.symbology", {"layer": n["max_velocity"], "type": "stretch", "ramp": "Ember"})
        host.run("layer.visibility", {"layer": n["max_velocity"], "visible": False})
    if n["hazard"] in added:
        host.run("raster.mask", {"layer": n["hazard"], "min": 0.75})
        host.run("raster.symbology", {"layer": n["hazard"], "type": "stretch", "ramp": "Ember"})
        host.run("raster.stretch", {"layer": n["hazard"], "type": "custom", "min": 0.75, "max": 2.0})
        host.run("layer.visibility", {"layer": n["hazard"], "visible": False})
    if n["max_wse"] in added:
        host.run("raster.symbology", {"layer": n["max_wse"], "type": "stretch", "ramp": "Deep"})
        host.run("layer.visibility", {"layer": n["max_wse"], "visible": False})
    # The flooded cells, for identifying and selecting (and the 3D view's water).
    cells = n["flood_max"]
    if cells in there:
        host.run("layer.reloadData", {"layer": cells})
    else:
        host.run("gpkg.addLayer", {"path": str(model.gpkg), "table": "flood_max", "name": cells, "limit": 100000})
        host.run("layer.symbolBy", {"layer": cells, "fill": HAZARD_COLORS, "stroke": HAZARD_COLORS, "strokeWidth": "0"})
        host.run("layer.visibility", {"layer": cells, "visible": False})
    added.append(cells)
    try:
        host.run("group.add", {"name": f"{model.inp.stem} 2D", "layers": added, "parent": model.inp.stem})
    except Exception:  # noqa: BLE001 - the model's group gone (its layers moved): a group of its own
        try:
            host.run("group.add", {"name": f"{model.inp.stem} 2D", "layers": added})
        except Exception:  # noqa: BLE001 - grouping is a nicety
            pass
    try:
        _below_the_network(model, f"{model.inp.stem} 2D", added)
    except Exception:  # noqa: BLE001
        pass
    if n["terrain"] in added:
        # The basemap's streets and places show through the shaded relief.
        host.run("layer.transparency", {"layer": n["terrain"], "value": 35})
    host.run("layer.zoomTo", {"layer": n["max_depth"] if n["max_depth"] in added else cells})
    host.notify(messages[0] if messages else "2D results on the map.")
    return {
        "layers": added,
        "report": "\n".join(
            messages
            + ["Switch on Peak Flow Velocity, Flood Hazard or Peak Water Level in the Layers pane; Flooded Cells carry every cell's peaks for Identify."]
        ),
    }


def animate_2d(req: Request) -> dict:
    """Animate 2D: the flood extent (in depth bands) and flow arrows on the time slider."""
    model = lc.active(req)
    _ensure_built(model)
    n = names2d(model)
    there = lc.on_map()
    shown = []
    for table in ("flood_steps", "velocity_steps"):
        if table not in store.tables(model.gpkg) or store.count(model.gpkg, table) == 0:
            continue
        name = n[table]
        if name in there:
            host.run("layer.reloadData", {"layer": name})
        else:
            host.run("gpkg.addLayer", {"path": str(model.gpkg), "table": table, "name": name, "limit": 100000})
        shown.append(name)
    if n["flood_steps"] in shown:
        host.run("layer.symbolBy", {"layer": n["flood_steps"], "fill": DEPTH_COLORS, "stroke": DEPTH_COLORS, "strokeWidth": "0"})
        # Rain on the mesh wets almost everything a little: show 5 cm and deeper unless asked.
        shallow = bool(req.params.get("shallow"))
        host.run("layer.definitionQuery", {"layer": n["flood_steps"], "where": "" if shallow else '"min_depth" >= 0.05'})
        host.run("time.bind", {"layer": n["flood_steps"], "field": "time"})
    if n["velocity_steps"] in shown:
        host.run("layer.marker", {"layer": n["velocity_steps"], "shape": "triangle"})
        host.run(
            "layer.symbolBy",
            {
                "layer": n["velocity_steps"],
                "angle": '"angle"',
                "size": '5 + 9 * min("speed", 1.0)',
                "fill": "CASE WHEN \"speed\" >= 0.5 THEN '#b30000' WHEN \"speed\" >= 0.2 THEN '#e34a33' ELSE '#444444' END",
            },
        )
        host.run("time.bind", {"layer": n["velocity_steps"], "field": "time"})
    with sqlite3.connect(str(model.gpkg)) as con:
        dates = [r[0] for r in con.execute("SELECT DISTINCT time FROM flood_steps ORDER BY time")]
        peak = con.execute("SELECT time FROM flood_steps GROUP BY time ORDER BY sum(cells) DESC LIMIT 1").fetchone()
    if dates:
        host.run("time.set", {"dates": dates, "show": "step", "format": "YYYY-MM-DD HH:mm", "speed": 250})
        host.run("time.goTo", {"step": dates.index(peak[0]) if peak else 0})
    for key in ("max_depth", "hazard", "max_velocity", "max_wse"):
        if n[key] in there:
            host.run("layer.visibility", {"layer": n[key], "visible": False})
    host.notify(f"The flood on the time slider: {len(dates)} reporting times, opened at its widest. Press Play, or Map › Time › Export for a GIF.")
    return {
        "layers": shown,
        "steps": len(dates),
        "report": "Blues: how deep (darker deeper, in bands 1-5, 5-10, 10-30, 30-50 cm and over 50 cm). Arrows: where the water flows, longer and redder faster.",
    }


def view_3d(req: Request) -> dict:
    """3D Flood View: the terrain in 3D (exaggerated) with the peak flood lying on it as
    water at its level."""
    model = lc.active(req)
    if req.params.get("off"):
        host.run("map.terrain", {"off": True})
        host.run("map.setPitch", {"pitch": 0})
        return {"report": "Back to the flat map."}
    n = names2d(model)
    there = lc.on_map()
    if n["terrain"] not in there or n["flood_max"] not in there:
        flood_map(req)
    for key in ("flood_steps", "velocity_steps"):  # the animation's layers would cover the water
        if n[key] in lc.on_map():
            host.run("layer.visibility", {"layer": n[key], "visible": False})
    host.run("layer.definitionQuery", {"layer": n["flood_max"], "where": '"max_depth" >= 0.1'})
    host.run("layer.symbolBy", {"layer": n["flood_max"], "fill": "'#1565c0'", "stroke": "'#1565c0'", "strokeWidth": "0"})
    host.run("layer.transparency", {"layer": n["flood_max"], "value": 25})
    host.run("layer.visibility", {"layer": n["flood_max"], "visible": True})
    if n["max_depth"] in there or n["max_depth"] in lc.on_map():
        host.run("layer.visibility", {"layer": n["max_depth"], "visible": False})
    ex = float(req.params.get("exaggeration") or 4)
    host.run("map.terrain", {"layer": n["terrain"], "exaggeration": ex, "water": {"layer": n["flood_max"], "level": "max_wse", "glint": 0.5}})
    host.run("map.setPitch", {"pitch": 60})
    host.notify(
        f"3D: the terrain at {ex:g}× height with the water deeper than 10 cm at its peak level. Drag with the right mouse button to turn and tilt; 3D Flood View with off=true (or Map › 2D) to go back."
    )
    return {"report": "3D view on."}


def cell_series(req: Request) -> dict:
    """2D Cell Series: depth, water level and velocity over time at the selected flooded
    cells (select them on the Flooded Cells layer first)."""
    model = lc.active(req)
    f = _require_2d(model)
    n = names2d(model)
    cells: list[int] = []
    if n["flood_max"] in lc.on_map():
        fc = host.features(n["flood_max"], selected=True)
        cells = [int(x["properties"]["cell"]) for x in fc.get("features", []) if x.get("properties", {}).get("cell") is not None]
    if not cells and req.params.get("cells"):
        cells = [int(c) for c in str(req.params["cells"]).replace(",", " ").split()]
    if not cells:
        raise ValueError("Select one or more cells on the Flooded Cells layer (2D Flood Map adds it) first")
    cells = cells[:12]
    res = twod.read_results(f.results, twod.read_mesh(f.mesh))
    t = [x.isoformat() for x in res.times]
    panels = []
    for title, unit, arr in (
        ("Depth", "m", res.depth),
        ("Water level", "m", res.wse()),
        ("Velocity", "m/s", res.speed),
    ):
        if arr is None:
            continue
        panels.append(
            {
                "title": title,
                "unit": unit,
                "series": [{"name": f"cell {c}", "t": t, "v": [None if not np.isfinite(v) else round(float(v), 4) for v in arr[:, c]]} for c in cells],
            }
        )
    page = charts.series_page(f"{model.inp.stem}: 2D cells {', '.join(map(str, cells))}", panels, "From the 2D results file, at each reporting time.")
    return _show_page(model, page, f"{model.inp.stem} 2D cells.html")


# ---------------------------------------------------------------------------------------
# 1D result charts, observed data, reports
# ---------------------------------------------------------------------------------------

VARIABLES = {
    "node": [("depth", "Depth"), ("head", "Head (HGL)"), ("total_inflow", "Total inflow"), ("overflow", "Flooding")],
    "link": [("flow", "Flow"), ("depth", "Depth"), ("velocity", "Velocity"), ("capacity", "Capacity (depth/full)")],
    "subcatchment": [("rainfall", "Rainfall"), ("runoff", "Runoff"), ("infil", "Infiltration")],
}


def plot_results(req: Request) -> dict:
    """Plot Results: time series of the selected nodes, links and subcatchments, with any
    observed data loaded (and how well the model fits it)."""
    model = lc.active(req)
    meta = store.meta(model.gpkg)
    out = Path(str(req.params["results"])) if req.params.get("results") else Path(meta["results"]) if meta.get("results") else model.out
    if not out.is_file():
        raise ValueError("No results yet: SWMM › Run")
    names = lc.layer_names(model)
    chosen: dict[str, list[str]] = {"node": [], "link": [], "subcatchment": []}
    for kind, table in (("node", "nodes"), ("link", "links"), ("subcatchment", "subcatchments")):
        if names[table] in lc.on_map() and not req.params.get("only_given"):
            fc = host.features(names[table], selected=True)
            chosen[kind] = [str(x["properties"]["name"]) for x in fc.get("features", []) if x.get("properties", {}).get("name")][:10]
    for kind in chosen:
        given = str(req.params.get(kind + "s") or "")
        chosen[kind] += [x.strip() for x in given.split(",") if x.strip()]
    if not any(chosen.values()):
        raise ValueError("Select nodes, links or subcatchments of the model on the map first")
    observed: dict[str, list] = {}
    obs_path = lc.settings().get("observed", {}).get(str(model.inp)) if isinstance(lc.settings().get("observed"), dict) else None
    if obs_path and Path(obs_path).is_file():
        observed = charts.read_observed(Path(obs_path))
    unit_system = meta.get("unit_system", "US")
    panels = []
    with engine.results(out) as r:
        times = engine.result_times(r)
        t = [x.isoformat() for x in times]
        for kind, els in chosen.items():
            if not els:
                continue
            for var, label in VARIABLES[kind]:
                if var not in engine.series_variables(r, kind):
                    continue
                series, fits = [], []
                for el in els:
                    try:
                        vals = np.asarray(engine.series(r, kind, el, var), dtype=float)
                    except Exception:  # noqa: BLE001 - not in the file
                        continue
                    series.append({"name": el, "t": t, "v": [round(float(v), 5) if np.isfinite(v) else None for v in vals]})
                    obs = observed.get(el) or observed.get(f"{el} {var}") or observed.get(f"{el}:{var}")
                    if obs and (var in ("depth", "flow") or f"{el} {var}" in observed or f"{el}:{var}" in observed):
                        series.append({"name": f"{el} observed", "t": [o[0].isoformat() for o in obs], "v": [o[1] for o in obs], "observed": True})
                        fit = charts.fit(times, vals, obs)
                        if fit:
                            fits.append({"name": el, **fit})
                if series and any(any(v for v in s["v"] if v) for s in series):
                    panels.append(
                        {"title": f"{kind.title()} {label}", "unit": _unit(var, unit_system, meta.get("flow_units", "")), "series": series, "fits": fits}
                    )
    note = f"From {out.name}." + (f" Observed data: {Path(obs_path).name}." if observed else " Load Observed adds measured data and goodness of fit.")
    page = charts.series_page(f"{model.inp.stem}: results", panels, note)
    return _show_page(model, page, f"{model.inp.stem} results.html")


def _unit(var: str, unit_system: str, flow_units: str) -> str:
    us = unit_system == "US"
    if var in ("depth", "head"):
        return "ft" if us else "m"
    if var == "velocity":
        return "ft/s" if us else "m/s"
    if var in ("flow", "total_inflow", "overflow", "runoff", "lateral_inflow"):
        return flow_units or ("CFS" if us else "CMS")
    if var in ("rainfall", "infil"):
        return "in/hr" if us else "mm/hr"
    return ""


def load_observed(req: Request) -> dict:
    """Load Observed: a CSV of measured depths or flows (a date-time column, then a column per
    node or link, named after it), shown in Plot Results with the goodness of fit."""
    model = lc.active(req)
    path = lc.chosen_file(req, "path", "Observed data (CSV)", ["csv", "tsv", "txt", "dat"])
    if path is None:
        return {"report": "No file chosen."}
    data = charts.read_observed(path)
    if not data:
        raise ValueError(f"Found no series in {path.name}: it needs a date-time column, then a column per element, named in the first row")
    saved = lc.settings().get("observed")
    saved = saved if isinstance(saved, dict) else {}
    saved[str(model.inp)] = str(path)
    lc.settings({"observed": saved})
    msg = f"Observed data from {path.name}: {', '.join(list(data)[:8])}{'…' if len(data) > 8 else ''}. Select those elements and click Plot Results."
    host.notify(msg)
    return {"series": list(data), "report": msg}


def status_report(req: Request) -> dict:
    """Status Report: the run's report (.rpt), with its sections listed and warnings marked."""
    model = lc.active(req)
    if not model.rpt.is_file():
        raise ValueError("No report yet: SWMM › Run")
    page = charts.report_page(f"{model.inp.stem}: status report", model.rpt.read_text(encoding="utf-8", errors="replace"))
    return _show_page(model, page, f"{model.inp.stem} report.html")


def _show_page(model: live.Model, page: str, filename: str) -> dict:
    target = lc._writable_folder(model) / filename
    target.write_text(page, encoding="utf-8")
    opened = lc._open(target)
    msg = ("Opened in your browser: " if opened else "Saved as ") + str(target)
    host.notify(msg)
    return {"path": str(target), "report": msg}
