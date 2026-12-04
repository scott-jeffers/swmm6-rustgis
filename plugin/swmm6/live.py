"""The model on the map, kept in step with its .inp and its .out.

- ``build``: the model's layers into its GeoPackage (store.py), with the results of the .out
  beside it when that's from this version of the model.
- ``sync``: edits made on the map (saved into the GeoPackage) into the .inp, keeping a backup.
- ``run``: sync, simulate, and write the results into the same rows.
- ``load_results``: any .out (this plugin's, SWMM 5's, PCSWMM's) into the rows.

Results are columns of the model's own tables: the engine's summary tables after a run
(``depth_maximum_depth``, ``flood_hours_flooded``...), the peaks of every variable in the
.out (``peak_depth``, ``peak_flow``...), and a ``status``. Results over time go to
``node_steps`` and ``link_steps``, a row per element per reporting time, for the time slider.
"""

from __future__ import annotations

import math
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from . import edit, engine, flood, layers, results, store, twod
from .geo import Placement

#: Rows a table of results over time may have: more steps are thinned evenly.
MAX_STEP_ROWS = 150_000
#: How an .out variable becomes a peak column.
PEAK_KINDS = {
    "node": ["depth", "head", "volume", "lateral_inflow", "total_inflow", "overflow"],
    "link": ["flow", "depth", "velocity", "volume", "capacity"],
    "subcatchment": ["rainfall", "runoff", "infil"],
}
TABLE_OF = {"node": "nodes", "link": "links", "subcatchment": "subcatchments"}


@dataclass
class Model:
    """A model and where its files are."""

    inp: Path
    crs: str = ""
    anchor: tuple[float, float] = (0.0, 0.0)

    @property
    def gpkg(self) -> Path:
        return store.path_for(self.inp)

    @property
    def out(self) -> Path:
        return self.inp.with_suffix(".out")

    @property
    def rpt(self) -> Path:
        return self.inp.with_suffix(".rpt")

    @property
    def backup(self) -> Path:
        return self.inp.with_name(f"{self.inp.stem}.backup.inp")

    @classmethod
    def of(cls, inp: Path) -> Model:
        """A model with the coordinate settings it was last opened with."""
        meta = store.meta(store.path_for(inp))
        return cls(inp, meta.get("crs", ""), tuple(meta.get("anchor", (0.0, 0.0))))  # type: ignore[arg-type]


@dataclass
class Outcome:
    messages: list[str] = field(default_factory=list)
    summary: list[dict] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    placement: str = ""
    code: str = ""
    guessed: bool = False
    has_results: bool = False
    steps: int = 0


Progress = Callable[[str], None]


def _quiet(_: str) -> None:
    pass


# ---------------------------------------------------------------------------------------
# Building the layers
# ---------------------------------------------------------------------------------------


def build(model: Model, progress: Progress = _quiet, results_from: Path | None = None) -> Outcome:
    """Writes the model's layers into its GeoPackage, replacing what was there, with the
    results of ``results_from`` (default: the .out beside it, if it's newer than the .inp)."""
    out = Outcome()
    progress(f"Reading {model.inp.name}")
    with engine.Model.open(model.inp) as m:
        place = layers.placement(m, model.crs, model.anchor, model.inp)
        net = layers.read_network(m, place)
        _describe(out, m, net, place)
        store.create(model.gpkg)
        progress("Writing the layers")
        for table, feats in (
            ("subcatchments", net.subcatchments),
            ("outlets", net.outlets),
            ("links", net.links),
            ("nodes", net.nodes),
            ("gages", net.gages),
        ):
            store.write_table(model.gpkg, table, store.TABLES[table][0], feats)
        store.set_meta(
            model.gpkg,
            inp=str(model.inp),
            crs=model.crs,
            anchor=list(model.anchor),
            placement=place.description,
            code=place.code,
            inp_mtime=model.inp.stat().st_mtime,
            unit_system=m.unit_system,
            flow_units=m.flow_units_name,
            result_columns={},
        )
    source = results_from or (model.out if _fresh(model.out, model.inp) else None)
    if source is not None and source.is_file():
        try:
            load_results(model, source, progress, out)
        except Exception as e:  # noqa: BLE001 - the model is still worth having
            out.messages.append(f"Couldn't read the results in {source.name}: {e}")
        # The 2D surface's results, from the same run, mapped too.
        f = twod.files(model.inp)
        if f is not None and f.results is not None and _fresh(f.results, model.inp):
            try:
                out.messages += build_2d(model, place, progress)
            except Exception as e:  # noqa: BLE001 - the 1D results stand on their own
                out.messages.append(f"Couldn't map the 2D results: {e}")
    return out


def _describe(out: Outcome, m: engine.Model, net: layers.Network, place: Placement) -> None:
    out.counts = {"nodes": len(net.nodes), "links": len(net.links), "subcatchments": len(net.subcatchments), "gages": len(net.gages)}
    out.placement = place.description
    out.code = place.code
    out.guessed = place.guessed
    out.messages.append(f"{len(net.nodes)} nodes, {len(net.links)} links, {len(net.subcatchments)} subcatchments, {len(net.gages)} rain gages.")
    out.messages.append(f"Placed as {place.description}.")
    for kind, n in net.unplaced.items():
        out.messages.append(f"{n} {kind} have no coordinates in the model and aren't drawn.")
    pts = layers.model_points(m)
    if place.local and pts and max(max(abs(x), abs(y)) for x, y in pts) > 10000:
        out.messages.append(
            "Its coordinates look like a real map projection, but the model doesn't say which and none could be worked "
            "out from the files beside it. Use SWMM › Open With Options to give its EPSG code (a US state plane in feet "
            "such as EPSG:2272, or a UTM zone in metres), and tick Remember to have it opened that way from then on."
        )
    if m.errors:
        out.messages.append(f"The engine found {len(m.errors)} input errors: " + " | ".join(m.errors[:5]))


def needs_rebuild(model: Model) -> bool:
    """True when the GeoPackage is missing or older than the .inp (changed elsewhere)."""
    meta = store.meta(model.gpkg)
    if not meta or not model.gpkg.is_file():
        return True
    try:
        return model.inp.stat().st_mtime > float(meta.get("inp_mtime", 0)) + 1e-6
    except OSError:
        return True


def newer_results(model: Model) -> bool:
    """True when the .out beside the model is newer than the results its layers hold (a run
    made elsewhere, or results downloaded since): reopening it loads them."""
    if not _fresh(model.out, model.inp):
        return False
    meta = store.meta(model.gpkg)
    try:
        return meta.get("results") != str(model.out) or model.out.stat().st_mtime > float(meta.get("results_mtime") or 0) + 1e-6
    except OSError:
        return False


def _fresh(out: Path, inp: Path) -> bool:
    try:
        return out.is_file() and out.stat().st_mtime >= inp.stat().st_mtime - 1
    except OSError:
        return False


# ---------------------------------------------------------------------------------------
# Map edits into the .inp
# ---------------------------------------------------------------------------------------


def placement_of(model: Model) -> Placement:
    """Where the model sits on the map: model coordinates <-> longitude/latitude."""
    with engine.Model.open(model.inp) as m:
        return layers.placement(m, model.crs, model.anchor, model.inp)


def rewrite(model: Model, doc: Any, progress: Progress = _quiet) -> Outcome:
    """Replaces the .inp with an edited one (inptext.Doc) whose structure changed (nodes
    merged, conduits split...): the old one kept as the backup, the engine's check first, then
    the model's layers built again."""
    tmp = model.inp.with_name(f".{model.inp.stem}.swmm6-edit.inp")
    doc.write(tmp)
    try:
        with engine.Model.open(tmp) as m:
            if m.errors:
                raise ValueError("The engine doesn't accept the change: " + "; ".join(m.errors[:5]))
    except ValueError:
        tmp.unlink(missing_ok=True)
        raise
    shutil.copy2(model.inp, model.backup)
    tmp.replace(model.inp)
    return build(model, progress=progress)


def sync(model: Model, progress: Progress = _quiet) -> list[str]:
    """Writes edits made on the map (saved in the GeoPackage) into the .inp. The .inp as it
    was is kept as <model>.backup.inp. Returns the changes, empty when there were none."""
    if not model.gpkg.is_file():
        return []
    progress("Reading the edits made on the map")
    given = {t: store.read_features(model.gpkg, t) for t in ("nodes", "links", "subcatchments", "gages")}
    with engine.Model.open(model.inp) as m:
        place = layers.placement(m, model.crs, model.anchor, model.inp)
        report = edit.apply(m, place, given["nodes"] or None, given["links"] or None, given["subcatchments"] or None, given["gages"] or None)
        changes = report.lines()
        if not report.changed:
            return []
        progress(f"Saving {len(changes)} changes to {model.inp.name}")
        tmp = model.inp.with_name(f".{model.inp.stem}.swmm6-saving.inp")
        m.write(tmp)
    shutil.copy2(model.inp, model.backup)
    tmp.replace(model.inp)
    store.set_meta(model.gpkg, inp_mtime=model.inp.stat().st_mtime)
    return changes


# ---------------------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------------------


def run(model: Model, progress: Progress = _quiet, plugin_version: str = "") -> Outcome:
    """Saves the map's edits into the .inp, runs it, and writes the results into the
    GeoPackage's rows (and its tables of results over time)."""
    out = Outcome()
    if needs_rebuild(model):
        build(model, progress)
    changes = sync(model, progress)
    if changes:
        out.messages.append(f"Saved the edits made on the map to {model.inp.name} (the previous version is {model.backup.name}):")
        out.messages += changes[:10]
    started = time.monotonic()
    with engine.Model.open(model.inp, model.rpt, model.out) as m:
        if m.errors:
            raise ValueError(f"{model.inp.name} has input errors: " + " | ".join(m.errors[:10]))
        place = layers.placement(m, model.crs, model.anchor, model.inp)
        last = [-1]

        def tick(frac: float) -> None:
            pct = int(frac * 100)
            if pct != last[0]:
                last[0] = pct
                progress(f"Simulating {model.inp.name}: {pct}%")

        outcome = m.run(progress=tick)
        progress("Reading the results")
        net = layers.read_network(m, place)
        inputs = {k: set().union(*(p.keys() for p in net.index[k].values())) if net.index[k] else set() for k in ("node", "link", "subcatchment")}
        _, system_rows = results.attach(m, net)
        out.summary = results.run_summary(m, outcome, net, system_rows, plugin_version, place.description)
        summary_values = {
            kind: {name: {k: v for k, v in props.items() if k not in inputs[kind] or k in ("status", "kind")} for name, props in net.index[kind].items()}
            for kind in ("node", "link", "subcatchment")
        }
        m.finish()
    _write_results(model, summary_values, progress, out)
    findings = {r["item"]: r["value"] for r in out.summary if r["group"] in ("Findings", "Continuity")}
    out.messages.append(
        f"Simulated in {outcome.seconds:.1f} s ({outcome.steps} steps). Continuity error: runoff "
        f"{findings.get('Runoff continuity error', 0) or 0:.2f}%, routing {findings.get('Flow routing continuity error', 0) or 0:.2f}%."
    )
    out.messages.append(
        f"{_n(findings.get('Nodes flooding', 0) or 0, 'node')} flooding, {findings.get('Nodes surcharged (not flooding)', 0)} surcharged; "
        f"{_n(findings.get('Links over capacity', 0) or 0, 'link')} over capacity."
    )
    if outcome.warnings:
        out.messages.append(f"{len(outcome.warnings)} engine warnings: " + " | ".join(outcome.warnings[:3]))
    out.has_results = True
    store.set_meta(
        model.gpkg,
        last_run=time.time(),
        run_seconds=time.monotonic() - started,
        results=str(model.out),
        results_mtime=model.out.stat().st_mtime,
        summary=out.summary,
    )
    if twod.files(model.inp) is not None:
        try:
            out.messages += build_2d(model, place, progress)
        except Exception as e:  # noqa: BLE001 - the 1D results stand on their own
            out.messages.append(f"Couldn't map the 2D results: {e}")
    return out


def build_2d(model: Model, place: Placement | None = None, progress: Progress = _quiet) -> list[str]:
    """The 2D layers and rasters (flood.py), when the 2D results are newer than the last ones
    mapped. Returns what it found."""
    f = twod.files(model.inp)
    if f is None or f.results is None or not f.results.is_file():
        return []
    meta = store.meta(model.gpkg)
    stamp = f.results.stat().st_mtime
    if meta.get("twod_from") == stamp and "flood_max" in store.tables(model.gpkg):
        return list(meta.get("twod_messages") or [])
    if place is None:
        with engine.Model.open(model.inp) as m:
            place = layers.placement(m, model.crs, model.anchor, model.inp)
    built = flood.build(model.inp, model.gpkg, place, progress)
    store.set_meta(model.gpkg, twod_from=stamp, twod_messages=built.messages)
    return built.messages


def load_results(model: Model, out_path: Path, progress: Progress = _quiet, out: Outcome | None = None) -> Outcome:
    """Writes the results in ``out_path`` into the model's rows: the peak of every variable,
    a status, and the tables of results over time."""
    out = out or Outcome()
    _write_results(model, {"node": {}, "link": {}, "subcatchment": {}}, progress, out, out_path)
    out.has_results = True
    store.set_meta(model.gpkg, results=str(out_path), results_mtime=out_path.stat().st_mtime)
    out.messages.append(f"Results from {out_path.name}: {out.steps} reporting times.")
    return out


def _write_results(model: Model, extra: dict[str, dict[str, dict]], progress: Progress, out: Outcome, out_path: Path | None = None) -> None:
    out_path = out_path or model.out
    progress("Reading the results over time")
    peaks, steps = _from_out(out_path)
    meta = store.meta(model.gpkg)
    old_cols: dict[str, list[str]] = meta.get("result_columns") or {}
    new_cols: dict[str, list[str]] = {}
    depth_of = _node_depths(model)
    for kind, table in TABLE_OF.items():
        rows: dict[str, dict[str, Any]] = {}
        for name, props in peaks.get(kind, {}).items():
            rows.setdefault(name, {}).update(props)
        for name, props in extra.get(kind, {}).items():
            rows.setdefault(name, {}).update(props)
        if kind == "subcatchment":
            for name, c in _runoff_coefficients(model, steps).items():
                if rows.get(name, {}).get("runoff_coeff") is None:
                    rows.setdefault(name, {})["runoff_coeff"] = c
        for name, props in rows.items():
            props["status"] = status(kind, props, depth_of.get(name))
        cols = sorted({c for p in rows.values() for c in p})
        store.clear_columns(model.gpkg, table, old_cols.get(table, []))
        store.update_rows(model.gpkg, table, rows)
        new_cols[table] = cols
    store.set_meta(model.gpkg, result_columns=new_cols)
    progress("Writing the results over time")
    out.steps = _write_steps(model, steps)


def _runoff_coefficients(model: Model, steps: dict[str, Any]) -> dict[str, float]:
    """Runoff volume / rainfall volume for each subcatchment, from the .out's series (for
    results loaded without a run, which has the engine's own)."""
    names, arrays = steps.get("subcatchment", ([], {}))
    times = steps.get("times") or []
    if "rainfall" not in arrays or "runoff" not in arrays or len(times) < 2:
        return {}
    dt = (times[1] - times[0]).total_seconds()
    us = store.meta(model.gpkg).get("unit_system", "US") == "US"
    area = {}
    for f in store.read_features(model.gpkg, "subcatchments"):
        try:
            area[str(f["properties"]["name"])] = float(f["properties"].get("area") or 0)
        except (TypeError, ValueError):
            pass
    rain = np.nansum(arrays["rainfall"], axis=0) * dt / 3600.0  # in or mm
    runoff = np.nansum(arrays["runoff"], axis=0) * dt  # ft3 or m3
    out = {}
    for j, n in enumerate(names):
        a = area.get(n) or 0
        rain_vol = (rain[j] / 12.0) * a * 43560.0 if us else (rain[j] / 1000.0) * a * 10000.0
        if rain_vol > 0:
            out[n] = round(float(runoff[j] / rain_vol), 4)
    return out


def _node_depths(model: Model) -> dict[str, float]:
    out = {}
    for f in store.read_features(model.gpkg, "nodes"):
        p = f["properties"]
        try:
            out[str(p.get("name"))] = float(p.get("max_depth") or 0)
        except (TypeError, ValueError):
            pass
    return out


def status(kind: str, p: dict[str, Any], node_depth: float | None = None) -> str:
    """Flooding / Surcharged / OK for a node; Over capacity / Full / OK for a link; for a
    subcatchment, Runoff or Dry."""
    if kind == "node":
        if (p.get("flood_hours_flooded") or 0) > 0 or (p.get("flood_total_flood_volume") or 0) > 0 or (p.get("peak_overflow") or 0) > 1e-6:
            return "Flooding"
        if (p.get("surcharge_hours_surcharged") or 0) > 0:
            return "Surcharged"
        if node_depth and (p.get("peak_depth") or 0) >= node_depth - 1e-3 and "surcharge_hours_surcharged" not in p:
            return "Surcharged"
        return "OK"
    if kind == "link":
        qf = p.get("flow_max_full_flow")
        if qf is not None and qf > 1.0:
            return "Over capacity"
        df = p.get("flow_max_full_depth", p.get("peak_capacity"))
        if df is not None and df >= 0.999:
            return "Full"
        return "OK"
    return "Runoff" if (p.get("peak_runoff") or 0) > 0 else "Dry"


def _from_out(out_path: Path) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, Any]]:
    """Peaks and their times for every element, and the series for the time slider."""
    peaks: dict[str, dict[str, dict[str, Any]]] = {}
    steps: dict[str, Any] = {}
    with engine.results(out_path) as r:
        times = engine.result_times(r)
        steps["times"] = times
        for kind, wanted in PEAK_KINDS.items():
            have = engine.series_variables(r, kind)
            per: dict[str, dict[str, Any]] = {}
            keep: dict[str, np.ndarray] = {}
            names: list[str] = []
            for var in wanted:
                if var not in have:
                    continue
                try:
                    names, arr = engine.all_series(r, kind, var)
                except Exception:  # noqa: BLE001
                    continue
                if arr.size == 0:
                    continue
                mag = np.abs(arr) if var in ("flow", "velocity") else arr
                idx = np.nanargmax(mag, axis=0)
                for j, n in enumerate(names):
                    v = float(arr[idx[j], j])
                    d = per.setdefault(n, {})
                    d[f"peak_{var}"] = round(v, 6) if math.isfinite(v) else None
                    if var in ("depth", "flow", "overflow", "runoff", "total_inflow"):
                        d[f"peak_{var}_time"] = times[idx[j]].strftime("%Y-%m-%d %H:%M:%S") if times else None
                keep[var] = arr
            peaks[kind] = per
            steps[kind] = (names, keep)
    return peaks, steps


def _write_steps(model: Model, steps: dict[str, Any]) -> int:
    """node_steps and link_steps: every element at every (thinned) reporting time."""
    times: list[datetime] = steps.get("times") or []
    if not times:
        return 0
    geo = {
        "node": {f["properties"]["name"]: f["geometry"] for f in store.read_features(model.gpkg, "nodes")},
        "link": {f["properties"]["name"]: f["geometry"] for f in store.read_features(model.gpkg, "links")},
    }
    columns = {
        "node": {"name": "TEXT", "time": "DATETIME", "depth": "REAL", "head": "REAL", "total_inflow": "REAL", "overflow": "REAL", "pct_full": "REAL"},
        "link": {"name": "TEXT", "time": "DATETIME", "flow": "REAL", "depth": "REAL", "velocity": "REAL", "capacity": "REAL"},
    }
    node_depth = _node_depths(model)
    for kind, table in (("node", "node_steps"), ("link", "link_steps")):
        names, arrays = steps.get(kind, ([], {}))
        placed = [(j, n) for j, n in enumerate(names) if geo[kind].get(n)]
        if not placed:
            continue
        stride = max(1, math.ceil(len(times) * len(placed) / MAX_STEP_ROWS))
        idx = list(range(0, len(times), stride))
        stamps = [times[i].strftime("%Y-%m-%dT%H:%M:%S") for i in idx]
        cols = columns[kind]

        def rows(placed=placed, arrays=arrays, idx=idx, stamps=stamps, kind=kind, cols=cols):
            for k, i in enumerate(idx):
                for j, n in placed:
                    props: dict[str, Any] = {"name": n, "time": stamps[k]}
                    for var in cols:
                        if var in arrays:
                            v = float(arrays[var][i, j])
                            props[var] = round(v, 5) if math.isfinite(v) else None
                    if kind == "node":
                        d = node_depth.get(n) or 0
                        props["pct_full"] = round(100 * props.get("depth", 0) / d, 1) if d > 0 and props.get("depth") is not None else None
                    yield geo[kind][n], props

        store.write_rows(model.gpkg, table, store.STEP_TABLES[table][0], cols, rows())
    store.set_meta(model.gpkg, step_count=len(range(0, len(times), 1)), step_seconds=(times[1] - times[0]).total_seconds() if len(times) > 1 else 0)
    return len(times)


MODEL_LAYERS = list(store.MODEL_TABLES)


# ---------------------------------------------------------------------------------------
# Comparing two runs
# ---------------------------------------------------------------------------------------


def compare(model: Model, other_out: Path, name: str) -> dict[str, Any]:
    """Writes how this model's latest results differ from ``other_out``'s into its rows:
    ``cmp_change`` (Fixed, Better, Same, Worse, New), ``cmp_peak_depth_change``,
    ``cmp_peak_flow_change`` and ``cmp_with``. Returns a headline and report lines."""
    now, _ = _from_out(model.out)
    then, _ = _from_out(other_out)
    tol_depth = 0.01
    lines: list[str] = []
    counts: dict[str, dict[str, int]] = {}
    for kind, table in (("node", "nodes"), ("link", "links")):
        rows: dict[str, dict[str, Any]] = {}
        c = {"Fixed": 0, "Better": 0, "Same": 0, "Worse": 0, "New": 0}
        for el, p in now.get(kind, {}).items():
            q = then.get(kind, {}).get(el)
            if q is None:
                continue
            if kind == "node":
                bad_now, bad_then = (p.get("peak_overflow") or 0) > 1e-6, (q.get("peak_overflow") or 0) > 1e-6
                delta = (p.get("peak_depth") or 0) - (q.get("peak_depth") or 0)
                worse, better = delta > tol_depth, delta < -tol_depth
                rows[el] = {"cmp_peak_depth_change": round(delta, 4)}
            else:
                bad_now, bad_then = (p.get("peak_capacity") or 0) >= 0.999, (q.get("peak_capacity") or 0) >= 0.999
                qn, qt = abs(p.get("peak_flow") or 0), abs(q.get("peak_flow") or 0)
                delta = qn - qt
                rel = delta / max(qt, 1e-9)
                worse, better = rel > 0.02 and delta > 1e-3, rel < -0.02 and delta < -1e-3
                rows[el] = {"cmp_peak_flow_change": round(delta, 4), "cmp_peak_depth_change": round((p.get("peak_depth") or 0) - (q.get("peak_depth") or 0), 4)}
            change = "New" if bad_now and not bad_then else "Fixed" if bad_then and not bad_now else "Worse" if worse else "Better" if better else "Same"
            rows[el].update({"cmp_change": change, "cmp_with": name})
            c[change] += 1
        store.update_rows(model.gpkg, table, rows)
        counts[kind] = c
    n, lk = counts["node"], counts["link"]
    headline = f"Against '{name}': {n['Fixed']} nodes no longer flood, {n['New']} newly flood; {lk['Fixed']} links no longer surcharge, {lk['New']} newly do."
    lines.append(headline)
    lines.append(f"Nodes: {n['Better']} lower peaks, {n['Worse']} higher, {n['Same']} the same.")
    lines.append(f"Links: {lk['Better']} lower peak flows, {lk['Worse']} higher, {lk['Same']} the same.")
    lines.append("Green: fixed or better; orange: worse; red: new problems. The cmp_ fields hold the changes.")
    return {"headline": headline, "lines": lines, "counts": counts}


def _n(k: int, word: str) -> str:
    return f"{k} {word}{'' if k == 1 else 's'}"
