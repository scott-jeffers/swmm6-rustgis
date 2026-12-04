"""The SWMM Model panel's Attribute tab and Messages tab (InfoWater Pro's Attribute tab and
Message Board, for SWMM).

Attribute: one element at a time, the way an Innovyze modeller works. At the top, the
results source (this model's run, or a saved scenario's) and the reporting time; then the
element, found by ID or taken from the map's selection, with its inputs to edit (Save
Changes) and its results at that time and at their peak; Graph and Report for it.

Messages: what the tools did and found, newest first (swmm6/msglog.py).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import explorer as ex
import livecmds as lc
import numpy as np
from rustgis_plugin import Panel, Request, host
from swmm6 import engine, msglog, store

KIND_TABLE = {"node": "nodes", "link": "links", "subcatchment": "subcatchments"}
VARIABLES = {
    "node": [
        ("depth", "Depth"),
        ("head", "Head (HGL)"),
        ("volume", "Volume"),
        ("lateral_inflow", "Lateral inflow"),
        ("total_inflow", "Total inflow"),
        ("overflow", "Flooding"),
    ],
    "link": [("flow", "Flow"), ("depth", "Depth"), ("velocity", "Velocity"), ("volume", "Volume"), ("capacity", "Capacity (depth/full)")],
    "subcatchment": [("rainfall", "Rainfall"), ("runoff", "Runoff"), ("infil", "Infiltration"), ("evap", "Evaporation")],
}
LATEST = "latest"


def _current(model: Any) -> dict:
    a = lc.settings().get("attr") or {}
    return a if a.get("model") == str(model.inp) else {}


def _remember(model: Any, **values: Any) -> dict:
    a = {**_current(model), **values, "model": str(model.inp)}
    lc.settings({"attr": a})
    return a


def sources(model: Any) -> list[tuple[str, str, Path]]:
    """Where results can come from: (id, label, .out) for this model's run and each scenario."""
    meta = store.meta(model.gpkg)
    out = [(LATEST, f"This model's run ({model.out.name})", Path(meta["results"]) if meta.get("results") else model.out)]
    folder = lc.scenarios_folder(model)
    if folder.is_dir():
        for p in sorted(folder.glob("*.out"), key=lambda p: p.stat().st_mtime):
            out.append((f"s:{p.stem}"[:200], f"Scenario {p.stem}", p))
    return out


def _source(model: Any, req: Request) -> tuple[str, Path]:
    chosen = str(req.panel.get("output") or _current(model).get("output") or LATEST)
    for sid, _, p in sources(model):
        if sid == chosen:
            return sid, p
    return LATEST, sources(model)[0][2]


def _times(out: Path) -> list[str]:
    if not out.is_file():
        return []
    with engine.results(out) as r:
        return [t.strftime("%Y-%m-%d %H:%M") for t in engine.result_times(r)]


def view(model: Any, req: Request, p: Panel | None = None) -> Panel:
    """The Attribute tab for the remembered element at the chosen time."""
    p = p or Panel()
    sid, out = _source(model, req)
    p._item("output", options=[{"id": s, "label": label[:200]} for s, label, _ in sources(model)]).value("output", sid)
    times = _times(out)
    if times:
        step = max(len(times) // 2000 + 1, 1)
        labels = times[::step]
        t = req.panel.get("time")
        t = int(t) if isinstance(t, (int, float)) else int(_current(model).get("time") or 0)
        t = min(max(t, 0), len(labels) - 1)
        p.slider("time", 0, len(labels) - 1, labels).value("time", t)
    else:
        p.slider("time", 0, 0, ["no results yet"]).value("time", 0)
    cur = _current(model)
    kind, name = cur.get("kind"), cur.get("name")
    p._item("find", fields=[{"id": "id", "kind": "text", "label": "ID", "default": str(name or ""), "help": "A node, link or subcatchment ID; then Find"}])
    p.value("find", {"id": str(name or "")})  # type: ignore[arg-type]
    if not kind or not name:
        return p.label("props", "Element").text("attr-output", "Find an element by its ID, or select one on the map and click Use Map Selection.")
    table = KIND_TABLE[kind]
    ex.props(p.label("props", f"{name} ({kind})"), ex._map_fields(model, table, name))
    p.text("attr-output", _results_text(model, kind, name, out, times, int(p.values.get("time") or 0), step if times else 1))
    return p


def _results_text(model: Any, kind: str, name: str, out: Path, times: list[str], t_label: int, step: int) -> str:
    if not out.is_file():
        return "No results yet: SWMM › Run."
    meta = store.meta(model.gpkg)
    us = meta.get("unit_system", "US") == "US"
    lines = []
    with engine.results(out) as r:
        have = set(engine.series_variables(r, kind))
        i = min(t_label * step, len(times) - 1)
        lines.append(f"At {times[i]}:")
        peaks = []
        for var, label in VARIABLES[kind]:
            if var not in have:
                continue
            try:
                v = engine.series(r, kind, name, var)
            except Exception:  # noqa: BLE001 - not in this results file
                continue
            if not len(v):
                continue
            lines.append(f"  {label}: {_fmt(v[i])}")
            k = int(np.nanargmax(v)) if np.isfinite(v).any() else 0
            peaks.append(f"  {label}: {_fmt(v[k])}" + (f" at {times[min(k, len(times) - 1)]}" if float(v[k]) != 0 else ""))
    if peaks:
        lines += ["Peaks:", *peaks]
    row = next((f["properties"] for f in store.read_features(model.gpkg, KIND_TABLE[kind]) if str(f["properties"].get("name")) == name), {})
    if row.get("status"):
        lines.append(f"Status: {row['status']}")
    flow = str(meta.get("flow_units") or ("CFS" if us else "CMS")).split(".")[-1]
    lines.append(f"Units: flow {flow}, depth and head {'ft' if us else 'm'}, volume {'ft³' if us else 'm³'}, velocity {'ft/s' if us else 'm/s'}.")
    return "\n".join(lines)[:3900]


def _fmt(v: float) -> str:
    v = float(v)
    if not np.isfinite(v):
        return "—"
    return f"{v:.4g}" if abs(v) < 1e5 else f"{v:,.0f}"


# ---------------------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------------------


def show(req: Request) -> dict:
    """The output source or time changed: the element's results again."""
    model = lc.active(req)
    vals: dict[str, Any] = {}
    if req.panel.get("output") is not None:
        vals["output"] = str(req.panel.get("output"))
    if isinstance(req.panel.get("time"), (int, float)):
        vals["time"] = int(req.panel["time"])
        _move_map_time(model, req, int(req.panel["time"]))
    _remember(model, **vals)
    return view(model, req).answer({})


def _move_map_time(model: Any, req: Request, t: int) -> None:
    """When the results are animated on the map, the slider there follows this one."""
    names = lc.layer_names(model)
    if names["node_steps"] in lc.on_map() or names["link_steps"] in lc.on_map():
        try:
            host.run("time.goTo", {"step": t})
        except Exception:  # noqa: BLE001
            pass


def use_selection(req: Request) -> dict:
    """Use Map Selection: the first selected node, link or subcatchment of the model."""
    model = lc.active(req)
    names = lc.layer_names(model)
    there = lc.on_map()
    for kind, table in KIND_TABLE.items():
        if names[table] not in there:
            continue
        fc = host.features(names[table], selected=True)
        got = [str(f["properties"]["name"]) for f in fc.get("features", []) if (f.get("properties") or {}).get("name")]
        if got:
            _remember(model, kind=kind, name=got[0])
            msg = f"{got[0]} ({kind})" + (f"; {len(got) - 1} more selected" if len(got) > 1 else "")
            return view(model, req).text("info", msg).answer({})
    raise ValueError(f"Select a node, link or subcatchment of {model.inp.stem} on the map first")


def locate(req: Request) -> dict:
    """Find: the element with the ID typed, selected and zoomed to on the map."""
    model = lc.active(req)
    form = req.panel.get("find") or {}
    wanted = str((form.get("id") if isinstance(form, dict) else form) or "").strip()
    if not wanted:
        raise ValueError("Type an ID to find")
    for kind, table in KIND_TABLE.items():
        names = [str(f["properties"].get("name")) for f in store.read_features(model.gpkg, table)]
        exact = [n for n in names if n == wanted] or [n for n in names if n.lower() == wanted.lower()]
        if exact:
            _remember(model, kind=kind, name=exact[0])
            ex._show_on_map(model, table, exact[0])
            return view(model, req).text("info", f"{exact[0]} ({kind})").answer({})
    near = [
        n for t in KIND_TABLE.values() for n in (str(f["properties"].get("name")) for f in store.read_features(model.gpkg, t)) if wanted.lower() in n.lower()
    ][:8]
    raise ValueError(f"No node, link or subcatchment called {wanted}" + (f". Did you mean {', '.join(near)}?" if near else ""))


def graph(req: Request) -> dict:
    """Graph: the element's results over time (with any observed data), from the source chosen."""
    import resultcmds as rc

    model = lc.active(req)
    cur = _current(model)
    if not cur.get("name"):
        raise ValueError("Choose an element first: Find, or Use Map Selection")
    _, out = _source(model, req)
    req.params[f"{cur['kind']}s"] = cur["name"]
    req.params["results"] = str(out)
    req.params["only_given"] = True
    return rc.plot_results(req)


def report(req: Request) -> dict:
    """Report: every line of the status report about the element, by table."""
    model = lc.active(req)
    cur = _current(model)
    if not cur.get("name"):
        raise ValueError("Choose an element first: Find, or Use Map Selection")
    name = cur["name"]
    rpt = model.rpt
    if not rpt.is_file():
        raise ValueError("No status report yet: SWMM › Run")
    lines: list[str] = []
    section, after_stars = "", False
    for raw in rpt.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if s and set(s) <= {"*"}:
            after_stars = not after_stars  # a title sits between two lines of stars
            continue
        if after_stars and s:
            section = s
            continue
        toks = s.split()
        if toks and toks[0] == name:
            if section and f"{section}:" not in lines:
                lines.append(f"{section}:")
            lines.append("  " + s)
    text = "\n".join(lines) or f"The status report has no table rows for {name}."
    return view(model, req).text("attr-output", text[:3900]).answer({"report": text})


def messages(req: Request) -> dict:
    model = lc.active(req)
    return Panel().text("messages", msglog.text(model.inp)).answer({})


def clear_messages(req: Request) -> dict:
    model = lc.active(req)
    msglog.clear(model.inp)
    return Panel().text("messages", msglog.text(model.inp)).answer({})
