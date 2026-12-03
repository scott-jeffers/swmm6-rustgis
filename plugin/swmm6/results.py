"""Simulation results as layer fields and tables.

Per-element results come from the engine's own report summary tables (Node Depth Summary,
Link Flow Summary, Node Flooding Summary...): their titles, columns and units are the
engine's, so a table or column the engine adds shows up as new fields with no change here.
A column becomes a field named ``<table>_<column>``: ``depth_maximum_depth``,
``flood_hours_flooded``, ``flow_max_full_flow``. Times of occurrence (days since the start)
become date-time text.

Two plain-language fields sum each element up for styling and filtering:

- nodes: ``status`` = ``Flooding``, ``Surcharged`` or ``OK``;
- links: ``status`` = ``Over capacity`` (peak flow above full flow), ``Full`` (flowing full
  at its peak) or ``OK``; and ``max_full_flow`` and ``max_full_depth`` as plain ratios.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import numpy as np

from . import engine
from .layers import Network

#: Short field prefixes for the engine's summary tables; an unknown table gets its own name.
PREFIX = {
    "NODE_DEPTH": "depth",
    "NODE_INFLOW": "inflow",
    "NODE_SURCHARGE": "surcharge",
    "NODE_FLOODING": "flood",
    "STORAGE_VOLUME": "storage",
    "OUTFALL_LOADING": "outfall",
    "LINK_FLOW": "flow",
    "FLOW_CLASSIFICATION": "class",
    "CONDUIT_SURCHARGE": "surcharge",
    "PUMPING": "pump",
    "LID_PERFORMANCE": "lid",
}

#: The engine's summary-table object kinds, as this plugin's.
OBJECT_KIND = {"NODE": "node", "LINK": "link", "SUBCATCHMENT": "subcatchment"}

LAYER = {"node": "Nodes", "link": "Links", "subcatchment": "Subcatchments"}


def slug(text: str) -> str:
    """A column title as a field name: 'Max/Full Flow' -> 'max_full_flow'."""
    s = text.lower().replace("%", "pct").replace("/", " ").replace(".", " ")
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "value"


def is_time_column(name: str, units: str) -> bool:
    return units.strip().lower() == "days" and "time" in name.lower()


def attach(m: engine.Model, net: Network) -> tuple[list[tuple[str, str, str, str]], list[dict]]:
    """Adds the engine's summary results to the network's features.

    Returns:
        The result fields (layer, field, meaning, units) for the field guide, and the
        system-wide rows (outfall totals...) for the run summary.
    """
    start = m.start
    fields: dict[tuple[str, str], tuple[str, str]] = {}
    system_rows: list[dict] = []
    names = {kind: [e.id for e in m.elements(kind)] for kind in ("node", "link", "subcatchment")}

    for table in m.summary_tables():
        rows = list(table.rows)
        if not rows:
            continue
        tname = getattr(table.table, "name", str(table.table))
        prefix = PREFIX.get(tname, slug(tname))
        cols = [(slug(c.name), c.name, c.units or "") for c in table.columns]
        values = np.asarray(table.values, dtype=float).reshape(len(rows), len(cols))
        for row, vals in zip(rows, values, strict=True):
            okind = OBJECT_KIND.get(getattr(row.object_type, "name", ""))
            if okind is None:
                # A system-wide row: the totals line of a table.
                for (_, cname, units), v in zip(cols, vals, strict=True):
                    system_rows.append({"group": table.title, "item": cname, "value": engine.plain(v), "units": units})
                continue
            try:
                ename = names[okind][row.object_index]
            except IndexError:
                continue
            props = net.index[okind].get(ename)
            if props is None:
                continue
            if row.label and tname in ("NODE_DEPTH", "LINK_FLOW"):
                props.setdefault("kind", row.label)
            for (cslug, cname, units), v in zip(cols, vals, strict=True):
                fname = f"{prefix}_{cslug}"
                if is_time_column(cname, units):
                    props[fname] = engine.days_to_datetime(start, v)
                    fields[(okind, fname)] = (f"{table.title}: {cname}", "date-time")
                else:
                    props[fname] = engine.plain(v)
                    fields[(okind, fname)] = (f"{table.title}: {cname}", units)

    # Subcatchments have no summary table: their statistics come from the catalog's
    # subcatchment.stats view (precipitation, runoff volume, peak runoff), as stats_* fields.
    stats = [m_ for m_ in engine.catalog().members("subcatchment.stats") if m_.get("form") == "property" and m_.get("type") in ("float", "int")]
    for sub in m.elements("subcatchment"):
        props = net.index["subcatchment"].get(sub.id)
        if props is None:
            continue
        for st in stats:
            try:
                props[f"stats_{st['name']}"] = engine.plain(getattr(sub.stats, st["name"]))
            except Exception:  # noqa: BLE001
                continue
        precip, runoff = props.get("stats_precip"), props.get("stats_runoff_vol")
        props["runoff_coeff"] = round(runoff / precip, 4) if precip and runoff is not None else None
    for st in stats:
        fields[("subcatchment", f"stats_{st['name']}")] = (st.get("doc") or st["name"], engine.unit_label(st.get("units"), m.unit_system, m.flow_units))
    fields[("subcatchment", "runoff_coeff")] = ("Runoff volume / precipitation volume.", "ratio")

    _status(net)
    guide = [(LAYER[k], f, meaning, units) for (k, f), (meaning, units) in fields.items()]
    guide += [
        ("Nodes", "status", "Flooding, Surcharged or OK.", ""),
        ("Links", "status", "Over capacity (peak flow above full flow), Full (flowing full) or OK.", ""),
        ("Links", "max_full_flow", "Peak flow as a fraction of full-pipe flow.", "ratio"),
        ("Links", "max_full_depth", "Peak depth as a fraction of full depth.", "ratio"),
    ]
    return guide, system_rows


def _status(net: Network) -> None:
    """Plain-language status fields, for styling and filtering."""
    for props in net.index["node"].values():
        if (props.get("flood_hours_flooded") or 0) > 0 or (props.get("flood_total_flood_volume") or 0) > 0:
            props["status"] = "Flooding"
        elif (props.get("surcharge_hours_surcharged") or 0) > 0:
            props["status"] = "Surcharged"
        else:
            props["status"] = "OK"
    for props in net.index["link"].values():
        qf = props.get("flow_max_full_flow")
        df = props.get("flow_max_full_depth")
        props["max_full_flow"] = qf
        props["max_full_depth"] = df
        if qf is not None and qf > 1.0:
            props["status"] = "Over capacity"
        elif df is not None and df >= 0.999:
            props["status"] = "Full"
        else:
            props["status"] = "OK"


def run_summary(m: engine.Model, outcome: engine.RunOutcome, net: Network, system_rows: list[dict], plugin_version: str, placement: str) -> list[dict]:
    """The run at a glance: what ran, how long, continuity, and what flooded."""
    rows: list[dict] = []

    def add(group: str, item: str, v: Any, units: str = "") -> None:
        rows.append({"group": group, "item": item, "value": engine.plain(v), "units": units})

    add("Run", "Model", m.path)
    add("Run", "Engine", f"OpenSWMM {engine.version()}")
    add("Run", "Plugin", f"SWMM 6 for RustGIS {plugin_version}")
    add("Run", "Ran at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    add("Run", "Simulated from", m.start.strftime("%Y-%m-%d %H:%M") if m.start else None)
    add("Run", "Simulated to", m.end.strftime("%Y-%m-%d %H:%M") if m.end else None)
    add("Run", "Routing", m.options().get("FLOW_ROUTING"))
    add("Run", "Flow units", m.flow_units_name)
    add("Run", "Routing steps", outcome.steps)
    add("Run", "Run time", round(outcome.seconds, 3), "s")
    add("Run", "Report file", outcome.report_path)
    add("Run", "Results file", outcome.output_path)
    add("Run", "Placement", placement)
    for k, v in m.mass_balance().items():
        units = "%" if "continuity" in k else ("" if "Courant" in k else _volume_units(m, k))
        add("Continuity", k, v, units)

    nodes = net.index["node"].values()
    links = net.index["link"].values()
    flooding = [p for p in nodes if p.get("status") == "Flooding"]
    surcharged = [p for p in nodes if p.get("status") == "Surcharged"]
    over = [p for p in links if p.get("status") == "Over capacity"]
    full = [p for p in links if p.get("status") == "Full"]
    add("Findings", "Nodes flooding", len(flooding))
    add("Findings", "Nodes surcharged (not flooding)", len(surcharged))
    add("Findings", "Links over capacity", len(over))
    add("Findings", "Links flowing full", len(full))
    if flooding:
        worst = max(flooding, key=lambda p: p.get("flood_total_flood_volume") or 0)
        add("Findings", "Most flood volume at", worst["name"])
    if outcome.warnings:
        add("Findings", "Engine warnings", len(outcome.warnings))
    for w in outcome.warnings[:50]:
        add("Warnings", "Warning", w)
    for r in system_rows:
        rows.append({"group": r["group"], "item": r["item"], "value": r["value"], "units": r["units"]})
    return rows


def _volume_units(m: engine.Model, _item: str) -> str:
    # The engine reports mass-balance totals in model volume units.
    return "ft3" if m.unit_system == "US" else "m3"


def system_series_rows(out_path: str) -> list[dict]:
    """The system-wide time series (rainfall, runoff, flooding, outflow...), one row per
    reporting time."""
    with engine.results(out_path) as r:
        times = engine.result_times(r)
        variables = engine.series_variables(r, "system")
        cols = {v: engine.series(r, "system", None, v) for v in variables}
    rows = []
    for i, t in enumerate(times):
        row: dict[str, Any] = {"time": t.strftime("%Y-%m-%d %H:%M:%S")}
        for v, arr in cols.items():
            row[v] = engine.plain(arr[i]) if i < len(arr) else None
        rows.append(row)
    return rows


def element_series_rows(out_path: str, kind: str, names: list[str], variable: str) -> tuple[list[dict], list[str]]:
    """One variable for several elements over time: a row per time, a column per element.

    An empty ``names`` takes the five elements with the largest peak.

    Returns:
        The rows and the element names used.
    """
    with engine.results(out_path) as r:
        times = engine.result_times(r)
        available = engine.series_variables(r, kind)
        if variable not in available:
            raise ValueError(f"No '{variable}' for {kind}s in these results: choose one of {', '.join(available)}")
        if kind == "system":
            names = ["system"]
            data = {"system": engine.series(r, "system", None, variable)}
        else:
            all_names, arr = engine.all_series(r, kind, variable)
            if not names:
                peaks = np.nanmax(np.abs(arr), axis=0) if arr.size else np.array([])
                names = [all_names[i] for i in np.argsort(-peaks)[:5]]
            unknown = [n for n in names if n not in all_names]
            if unknown:
                raise ValueError(f"No {kind} named {', '.join(unknown)} in these results")
            data = {n: arr[:, all_names.index(n)] for n in names}
    rows = []
    for i, t in enumerate(times):
        row: dict[str, Any] = {"time": t.strftime("%Y-%m-%d %H:%M:%S")}
        for n in names:
            row[n] = engine.plain(data[n][i])
        rows.append(row)
    return rows, names


def snapshot(out_path: str, when: str) -> tuple[str, dict[str, dict[str, dict[str, Any]]], int]:
    """Every node's, link's and subcatchment's values at one reporting time.

    Args:
        out_path: The .out file.
        when: "peak" (the time of the largest system-wide flooding, else total inflow), an
            index into the reporting times, or a date-time.

    Returns:
        The time, {kind: {element: {variable: value}}}, and the index of the time.
    """
    with engine.results(out_path) as r:
        times = engine.result_times(r)
        if not times:
            raise ValueError("These results have no reporting times")
        i = _time_index(r, times, when)
        values: dict[str, dict[str, dict[str, Any]]] = {}
        for kind in ("node", "link", "subcatchment"):
            per: dict[str, dict[str, Any]] = {}
            for var in engine.series_variables(r, kind):
                try:
                    names, arr = engine.all_series(r, kind, var)
                except Exception:  # noqa: BLE001 - a variable the reader can't give in bulk
                    continue
                for j, n in enumerate(names):
                    per.setdefault(n, {})[var] = engine.plain(arr[i, j])
            values[kind] = per
    return times[i].strftime("%Y-%m-%d %H:%M:%S"), values, i


def _time_index(r: Any, times: list[datetime], when: str) -> int:
    w = (when or "peak").strip().lower()
    if w == "peak":
        for var in ("flooding", "total_inflow", "runoff"):
            if var in engine.series_variables(r, "system"):
                arr = engine.series(r, "system", None, var)
                if arr.size and np.nanmax(arr) > 0:
                    return int(np.nanargmax(arr))
        return 0
    if w.lstrip("-").isdigit():
        i = int(w)
        if not -len(times) <= i < len(times):
            raise ValueError(f"Time index {i} is out of range: the results have {len(times)} reporting times")
        return i % len(times)
    try:
        t = datetime.fromisoformat(when.strip().replace("/", "-"))
    except ValueError as e:
        raise ValueError(f"'{when}' isn't 'peak', a time index or a date-time like 2026-06-01 00:30") from e
    return int(np.argmin([abs((x - t).total_seconds()) for x in times]))
