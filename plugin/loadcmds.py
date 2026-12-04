"""Loads: Allocate Dry-Weather Flow, and Fit RDII (RTK) from flow monitoring."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import livecmds as lc
import numpy as np
from rustgis_plugin import Request, host
from swmm6 import charts, engine, inptext, live, loads, sets, store


def _text(req: Request, key: str) -> str:
    return str(req.params.get(key) or "").strip()


def _num(req: Request, key: str, default: float) -> float:
    try:
        v = req.params.get(key)
        return default if v in (None, "") else float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number") from None


def _flow_units(model: live.Model) -> str:
    with engine.Model.open(model.inp) as m:
        return str(m.flow_units_name or "CFS").upper()


def _geoms(feats: list[dict], place: Any) -> list[tuple[dict, Any]]:
    from shapely.geometry import shape
    from shapely.ops import transform

    out = []
    for f in feats:
        g = f.get("geometry")
        if not g:
            continue
        try:
            geom = transform(_to_model(place), shape(g))
            if geom.geom_type in ("Polygon", "MultiPolygon") and not geom.is_valid:
                geom = geom.buffer(0)
        except Exception:  # noqa: BLE001 - a broken feature is skipped (and counted)
            continue
        out.append((f.get("properties") or {}, geom))
    return out


def _to_model(place: Any):
    def f(x, y, z=None):
        xy = place.to_model(list(zip(np.atleast_1d(x), np.atleast_1d(y), strict=True)))
        return tuple(zip(*xy, strict=True))

    return f


def allocate_dwf(req: Request) -> dict:
    """Allocate Dry-Weather Flow: population or flow on points or polygons onto the model's
    nodes, as [DWF] baselines with a diurnal pattern; checked by the engine before it's saved."""
    model = lc.active(req)
    lc.require_saved(model, "Allocate Dry-Weather Flow")
    layer, fname = _text(req, "layer"), _text(req, "field")
    if not layer or not fname:
        raise ValueError("Pick the layer of loads (meters, buildings, parcels or service areas) and its field")
    meta = store.meta(model.gpkg)
    us = meta.get("unit_system", "US") == "US"
    fu = _flow_units(model)
    is_pop = (_text(req, "field_is") or "Population").startswith("Population")
    rate = _num(req, "rate", 0) or (100.0 if us else 380.0)
    method = "inside" if _text(req, "method").startswith("Share") else "nearest"
    place = live.placement_of(model)
    feats = host.features(layer).get("features", [])
    items = []
    for props, g in _geoms(feats, place):
        try:
            v = float(props.get(fname))
        except (TypeError, ValueError):
            continue
        items.append((g, loads.per_capita_to_model(rate, v, us, fu) if is_pop else v))
    skipped = len(feats) - len(items)
    if not items:
        raise ValueError(f"No feature of {layer} has a number in {fname}")
    live.sync(model)
    d = inptext.Doc.read(model.inp)
    which = _text(req, "set")
    candidates = set(r[0] for r in d.rows("JUNCTIONS")) | set(r[0] for r in d.rows("STORAGE"))
    if which:
        entry = sets.load(model.inp).get(which)
        if entry is None:
            raise ValueError(f"No working set called {which}")
        candidates &= set(entry.get("nodes") or [])
    coords = {n: xy for n, xy in d.coords().items() if n in candidates}
    if not coords:
        raise ValueError("No junctions (in the working set) with coordinates to allocate to")
    maxd = _num(req, "max_distance", 0) or None
    al = loads.allocate(items, coords, method, maxd)
    replace = not _text(req, "mode").startswith("Add")
    pattern = req.params.get("pattern") is not False
    existing = {r[0]: float(r[2]) for r in d.rows("DWF") if len(r) > 2 and r[1].upper() == "FLOW"} if not replace else {}
    d.drop("DWF", lambda r: len(r) > 1 and r[1].upper() == "FLOW" and (replace or r[0] in al.loads))
    if pattern and d.first("PATTERNS", loads.DIURNAL_NAME) is None:
        mean = sum(loads.DIURNAL) / 24
        vals = [round(x / mean, 3) for x in loads.DIURNAL]
        d.add("PATTERNS", [loads.DIURNAL_NAME, "HOURLY", *vals[:6]], header=";;Name Type Multipliers")
        for i in range(6, 24, 6):
            d.add("PATTERNS", [loads.DIURNAL_NAME, *vals[i : i + 6]])
    for n, q in sorted(al.loads.items()):
        base = q + existing.get(n, 0.0)
        row: list[object] = [n, "FLOW", round(base, 6)]
        if pattern:
            row.append(f'"{loads.DIURNAL_NAME}"')
        d.add("DWF", row, header=";;Node Constituent Baseline Patterns")
    live.rewrite(model, d)
    total = sum(al.loads.values())
    lines = [
        f"Allocated {total:.4g} {fu} of dry-weather flow from {al.features} features of {layer} to {len(al.loads)} nodes"
        + (f" ({rate:g} {'gal' if us else 'L'} a person a day)" if is_pop else "")
        + ".",
        f"  {al.nearest} to the nearest node" + (f", {al.inside} shared among the nodes inside them" if method == "inside" else "") + ".",
    ]
    if al.unassigned:
        lines.append(f"  {al.unassigned} farther than {maxd:g} from any node: left out.")
    if skipped:
        lines.append(f"  {skipped} features had no number in {fname} or no usable shape: skipped.")
    top = sorted(al.loads.items(), key=lambda kv: -kv[1])[:5]
    lines.append("  Largest: " + ", ".join(f"{n} {q:.3g}" for n, q in top))
    with_pattern = f", with the {loads.DIURNAL_NAME} hourly pattern" if pattern else ""
    lines.append(f"[DWF] {'replaced' if replace else 'added to'}{with_pattern}. The previous .inp is {model.backup.name}.")
    host.notify(lines[0])
    lc.show(model, live.MODEL_LAYERS)
    return {"report": "\n".join(lines), "nodes": len(al.loads), "total": total}


# ---------------------------------------------------------------------------------------
# RDII
# ---------------------------------------------------------------------------------------


def _regular(obs: list[tuple[datetime, float]]) -> tuple[list[datetime], np.ndarray, float]:
    t = [a for a, _ in obs]
    v = np.array([b for _, b in obs], dtype=float)
    if len(t) < 10:
        raise ValueError("The flow record is too short: RTK needs at least a storm's worth of readings")
    secs = np.array([x.timestamp() for x in t])
    dt = float(np.median(np.diff(secs)))
    if dt <= 0:
        raise ValueError("The flow record's times don't increase")
    grid = np.arange(secs[0], secs[-1] + dt / 2, dt)
    vals = np.interp(grid, secs, v)
    return [datetime.fromtimestamp(s) for s in grid], vals, dt / 3600


def _model_series(out: Path, kind: str, name: str | None, var: str, at: list[datetime]) -> np.ndarray:
    with engine.results(out) as r:
        tt = np.array([x.timestamp() for x in engine.result_times(r)])
        v = np.asarray(engine.series(r, kind, name, var), dtype=float)
    return np.interp([x.timestamp() for x in at], tt, v, left=0.0, right=0.0)


def rdii_fit(req: Request) -> dict:
    """Fit RDII (RTK): the monitor's flow less its dry weather flow, fitted with three
    triangular unit hydrographs against the rain, written as the node's RDII."""
    model = lc.active(req)
    node = _text(req, "node")
    if not node:
        raise ValueError("Name the node the flow monitor is at")
    path = Path(_text(req, "observed")).expanduser() if _text(req, "observed") else None
    if path is None:
        saved = lc.settings().get("observed")
        p = saved.get(str(model.inp)) if isinstance(saved, dict) else None
        path = Path(p) if p else None
    if path is None or not path.is_file():
        raise ValueError("Give the flow monitoring file (a CSV: date-time, then a column named after the node), or Load Observed first")
    data = charts.read_observed(path)
    obs = data.get(node) or data.get(f"{node} flow") or data.get(f"{node}:flow")
    if not obs:
        raise ValueError(f"{path.name} has no column for {node}. It has: {', '.join(list(data)[:10])}")
    area = _num(req, "area", 0)
    if area <= 0:
        raise ValueError("Give the sewershed area that drains to the monitor (acres, or hectares for an SI model)")
    times, flow, dt_h = _regular(obs)
    meta = store.meta(model.gpkg)
    us = meta.get("unit_system", "US") == "US"
    fu = _flow_units(model)
    out = Path(meta["results"]) if meta.get("results") else model.out
    rain_col = _text(req, "rain_column")
    if rain_col:
        if rain_col not in data:
            raise ValueError(f"{path.name} has no column {rain_col}")
        rt = np.array([a.timestamp() for a, _ in data[rain_col]])
        rv = np.array([b for _, b in data[rain_col]], dtype=float)
        rain_rate = np.interp([x.timestamp() for x in times], rt, rv, left=0, right=0)
        rain_from = f"{rain_col} in {path.name}"
    else:
        if not out.is_file():
            raise ValueError("Run the model first (its rain is the storm's), or give the rain's column in the file")
        rain_rate = _model_series(out, "system", None, "rainfall", times)
        rain_from = "the model's rain"
    if (_text(req, "dwf") or "Dry days").startswith("The model"):
        if not out.is_file():
            raise ValueError("Run the model first: its flow at the node is the dry weather flow")
        dwf = _model_series(out, "node", node, "total_inflow", times)
        dwf_from = "the model's run"
    else:
        dwf = loads.dry_weather_pattern(times, flow, rain_rate)
        dwf_from = "the record's dry days, by hour"
    rdii = np.clip(flow - dwf, 0, None)
    per_depth = (1.0083 if us else 0.0027778 * 35.3147) / loads.CFS_PER.get(fu, 1.0)
    fit = loads.fit_rtk(rain_rate * dt_h, rdii, dt_h, area * per_depth)
    name = _text(req, "name") or f"RTK_{node}"[:30]
    lines = [
        f"RTK fit at {node}: R = {fit.total_r:.3f} of the rain on {area:g} {'acres' if us else 'ha'} "
        f"(NSE {fit.nse:.2f}, volume {fit.volume_ratio:.0%} of the observed RDII).",
        *(f"  {p}: R {r:.4f}, T {t:g} h, K {k:g}" for p, r, t, k in zip(("Short", "Medium", "Long"), fit.r, fit.t, fit.k, strict=True)),
        f"Dry weather flow from {dwf_from}; rain from {rain_from}.",
    ]
    if req.params.get("apply") is not False:
        live.sync(model)
        d = inptext.Doc.read(model.inp)
        gage = _text(req, "gage") or next((r[0] for r in d.rows("RAINGAGES")), "")
        if not gage:
            raise ValueError("The model has no rain gage for the unit hydrographs")
        d.drop("HYDROGRAPHS", lambda r: bool(r) and r[0] == name)
        d.add("HYDROGRAPHS", [name, gage], header=";;Name Month/Gage Response R T K")
        for row in fit.rows(name):
            d.add("HYDROGRAPHS", row)
        d.drop("RDII", lambda r: bool(r) and r[0] == node)
        d.add("RDII", [node, name, area], header=";;Node UnitHydrograph SewerArea")
        live.rewrite(model, d)
        lines.append(f"Written as unit hydrograph {name} (gage {gage}) and the RDII of {node}. Run to see it. The previous .inp is {model.backup.name}.")
    iso = [t.isoformat() for t in times]
    panels = [
        {
            "title": f"RDII at {node}",
            "unit": fu,
            "series": [
                {"name": "Observed RDII", "t": iso, "v": [round(float(x), 5) for x in rdii], "observed": True},
                {"name": "RTK fit", "t": iso, "v": [round(float(x), 5) for x in fit.fitted]},
            ],
            "fits": [],
        },
        {
            "title": f"Flow at {node}",
            "unit": fu,
            "series": [
                {"name": "Observed", "t": iso, "v": [round(float(x), 5) for x in flow], "observed": True},
                {"name": "Dry weather flow", "t": iso, "v": [round(float(x), 5) for x in dwf]},
                {"name": "Dry weather flow + RTK", "t": iso, "v": [round(float(x), 5) for x in dwf + fit.fitted]},
            ],
            "fits": [],
        },
        {"title": "Rain", "unit": "in/hr" if us else "mm/hr", "series": [{"name": "Rain", "t": iso, "v": [round(float(x), 4) for x in rain_rate]}], "fits": []},
    ]
    page = charts.series_page(f"{model.inp.stem}: RTK fit at {node}", panels, " ".join(lines[:1]))
    import resultcmds as rc

    shown = rc._show_page(model, page, f"{model.inp.stem} RTK {node}.html")
    host.notify(lines[0])
    return {
        "report": "\n".join(lines) + "\n" + shown["report"],
        "path": shown["path"],
        "r": list(fit.r),
        "t": list(fit.t),
        "k": list(fit.k),
        "nse": fit.nse,
    }
