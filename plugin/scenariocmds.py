"""Scenario Manager: scenarios from data sets, batch runs, a side-by-side report, activation."""

from __future__ import annotations

import html
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import livecmds as lc
from rustgis_plugin import Request, host
from swmm6 import msglog, scenarios

HERE = Path(__file__).resolve().parent
BATCH_WAIT = 90


def add_change(req: Request) -> dict:
    """Add to Scenario: a data set (an attribute of a working set or of every element of a
    kind, an option, the rain) in a scenario, made as a child of ``parent`` when it's new."""
    model = lc.active(req)
    what = scenarios.WHAT.get(str(req.params.get("what") or "Links"), str(req.params.get("what") or "links"))
    change = {
        "what": what,
        "set": str(req.params.get("set") or "").strip(),
        "attribute": str(req.params.get("attribute") or "").strip(),
        "how": str(req.params.get("how") or "Set to"),
        "value": str(req.params.get("value") if req.params.get("value") is not None else "").strip(),
    }
    if what == "options":
        change.pop("set")
        change.pop("how")
    name = scenarios.clean_name(str(req.params.get("scenario") or ""))
    entry = scenarios.add_change(model.inp, name, change, str(req.params.get("parent") or scenarios.BASE))
    # Check it now, so a mistake shows here rather than in a batch run.
    try:
        scenarios.materialize(model.inp, name)
    except Exception:
        data = scenarios.load(model.inp)
        data[name]["changes"].pop()
        if not data[name]["changes"] and not any(v.get("parent") == name for v in data.values()):
            del data[name]
        scenarios._write(model.inp, data)
        raise
    lines = [f"Scenario {name} (from {entry['parent']}): {len(entry['changes'])} changes of its own."]
    lines += [f"  {scenarios.describe(c)}" for c in entry["changes"]]
    lines.append("Run Scenarios runs it; Scenario Report sets it beside the others.")
    host.notify(lines[0])
    return {"report": "\n".join(lines), "scenario": name}


def _status(model: Any) -> Path:
    return scenarios.folder(model.inp) / "batch-status.json"


def _read(model: Any) -> dict:
    try:
        return json.loads(_status(model).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_batch(req: Request) -> dict:
    """Run Scenarios: each scenario named (or all), one after another, in the background; the
    report when they're done (Run Scenarios again, or Scenario Report, shows them later)."""
    model = lc.active(req)
    lc.require_saved(model, "Run Scenarios")
    st = _read(model)
    if st.get("state") == "running" and time.time() - float(st.get("updated", 0)) < 600:
        return {"state": "running", "report": f"Still running: {st.get('progress', '')}"}
    if st.get("state") in ("done", "failed") and not req.params.get("scenarios") and req.params.get("again") is not True and st.get("shown") is False:
        return _done(model, st)
    data = scenarios.load(model.inp)
    wanted = [x.strip() for x in str(req.params.get("scenarios") or "").split(",") if x.strip()] or list(data)
    if not wanted:
        raise ValueError("No scenarios yet: Add to Scenario makes one")
    missing = [w for w in wanted if w not in data]
    if missing:
        raise ValueError(f"No scenario called {', '.join(missing)}. Scenarios: {', '.join(data)}")
    lc.live.sync(model)
    scenarios.folder(model.inp).mkdir(exist_ok=True)
    _status(model).write_text(json.dumps({"state": "running", "updated": time.time(), "names": wanted}), encoding="utf-8")
    args = [sys.executable, str(HERE / "main.py"), "--worker", "batch", str(model.inp), json.dumps(wanted)]
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(HERE)}
    if sys.platform.startswith("win"):
        subprocess.Popen(args, creationflags=0x08000000 | 0x00000200, **kw)
    else:
        subprocess.Popen(args, start_new_session=True, **kw)
    deadline = time.monotonic() + float(req.params.get("wait") or BATCH_WAIT)
    while time.monotonic() < deadline:
        time.sleep(0.5)
        st = _read(model)
        if st.get("state") in ("done", "failed"):
            return _done(model, st)
    host.notify(f"Running {len(wanted)} scenarios in the background. Run Scenarios again shows them when they're done.")
    return {"state": "running", "report": f"Running {len(wanted)} scenarios: {st.get('progress', '')}"}


def _done(model: Any, st: dict) -> dict:
    st["shown"] = True
    _status(model).write_text(json.dumps(st), encoding="utf-8")
    lines = [f"Ran {len(st.get('results', {}))} scenarios" + (f"; {len(st.get('failed', {}))} failed" if st.get("failed") else "") + "."]
    for name, s in st.get("results", {}).items():
        lines.append(f"  {name}: {_one_line(s)}")
    for name, err in st.get("failed", {}).items():
        lines.append(f"  {name} failed: {err}")
    lines.append("Scenario Report sets them side by side; Compare shows one on the map.")
    host.notify(lines[0])
    return {"state": "done", "report": "\n".join(lines), "results": st.get("results", {}), "failed": st.get("failed", {})}


def _one_line(s: dict) -> str:
    out = f"{s['flooded_nodes']} nodes flood ({s['flood_volume']:,.0f} volume)"
    if s.get("surcharged_links") is not None:
        out += f", {s['surcharged_links']} links full"
    if s.get("outfalls"):
        out += ", peak outflow " + ", ".join(f"{k} {v:.3g}" for k, v in list(s["outfalls"].items())[:3])
    return out


def worker(inp: str, names_json: str) -> int:
    """main.py --worker batch <inp> <names>: runs the scenarios, writing the status."""
    model = lc.live.Model.of(Path(inp))
    names = json.loads(names_json)
    st: dict[str, Any] = {"state": "running", "names": names, "results": {}, "failed": {}, "shown": False}

    def write(**more: Any) -> None:
        st.update(more, updated=time.time())
        tmp = _status(model).with_suffix(".tmp")
        tmp.write_text(json.dumps(st, default=str), encoding="utf-8")
        tmp.replace(_status(model))

    for i, name in enumerate(names):
        write(progress=f"{name} ({i + 1} of {len(names)})")
        try:
            s = scenarios.run(model.inp, name)
            s.pop("node_flood", None)
            st["results"][name] = s
        except Exception as e:  # noqa: BLE001 - say which and go on
            st["failed"][name] = str(e)
    write(state="done", progress="")
    lines = [f"{n}: {_one_line(s)}" for n, s in st["results"].items()] + [f"{n} failed: {e}" for n, e in st["failed"].items()]
    msglog.add(model.inp, "Batch Run", lines)
    return 0


# ---------------------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------------------


def report(req: Request) -> dict:
    """Scenario Report: BASE and every scenario with results, side by side, as a page."""
    model = lc.active(req)
    cols: list[tuple[str, dict, str]] = []
    if model.out.is_file():
        cols.append((scenarios.BASE, scenarios.summary(model.out, model.rpt), "The model as it is"))
    data = scenarios.load(model.inp)
    folder = scenarios.folder(model.inp)
    seen = set()
    for name in [*data, *sorted(p.stem for p in folder.glob("*.out"))] if folder.is_dir() else []:
        if name in seen:
            continue
        seen.add(name)
        out = folder / f"{name}.out"
        if not out.is_file():
            continue
        how = "; ".join(scenarios.describe(c) for c in scenarios.changes_of(data, name)) if name in data else "Saved as it was (Save Scenario)"
        if name in data and data[name].get("parent") not in (None, scenarios.BASE):
            how = f"Child of {data[name]['parent']}. " + how
        cols.append((name, scenarios.summary(out, out.with_suffix(".rpt")), how))
    if len(cols) < 2:
        raise ValueError("Run the model and at least one scenario first (Run, then Run Scenarios)")
    page = _page(model.inp.stem, cols)
    target = lc._writable_folder(model) / f"{model.inp.stem} scenario report.html"
    target.write_text(page, encoding="utf-8")
    opened = lc._open(target)
    lines = [f"Scenario report: {len(cols)} runs side by side. " + ("Opened in your browser." if opened else f"Saved as {target}.")]
    lines += [f"  {n}: {_one_line(s)}" for n, s, _ in cols]
    return {"path": str(target), "report": "\n".join(lines)}


def _page(title: str, cols: list[tuple[str, dict, str]]) -> str:
    esc = html.escape
    base = cols[0][1]
    rows = [
        ("Nodes that flood", "flooded_nodes", "{:,.0f}"),
        ("Flood volume", "flood_volume", "{:,.0f}"),
        ("Peak flooding rate", "peak_flooding", "{:.3g}"),
        ("Links running full", "surcharged_links", "{:,.0f}"),
    ]
    head = "".join(f"<th>{esc(n)}</th>" for n, _, _ in cols)
    body = []
    for label, key, f in rows:
        cells = []
        for i, (_, s, _) in enumerate(cols):
            v = s.get(key)
            txt = "" if v is None else f.format(v)
            if i and v is not None and base.get(key) is not None:
                d = v - base[key]
                cls = "worse" if d > 1e-9 else "better" if d < -1e-9 else ""
                txt += f' <span class="{cls}">({d:+,.3g})</span>' if d else ""
            cells.append(f"<td>{txt}</td>")
        body.append(f"<tr><th>{esc(label)}</th>{''.join(cells)}</tr>")
    outs = sorted({o for _, s, _ in cols for o in s.get("outfalls", {})})
    for o in outs:
        cells = "".join(f"<td>{s.get('outfalls', {}).get(o, float('nan')):.4g}</td>" for _, s, _ in cols)
        body.append(f"<tr><th>Peak inflow at {esc(o)}</th>{cells}</tr>")
    cont = "".join(f"<td>{', '.join(f'{x:+.2f}%' for x in s.get('continuity', []))}</td>" for _, s, _ in cols)
    body.append(f"<tr><th>Continuity errors (runoff, routing)</th>{cont}</tr>")
    how = "".join(f"<td class='how'>{esc(h)}</td>" for _, _, h in cols)
    body.append(f"<tr><th>Changes</th>{how}</tr>")
    nodes = sorted({n for _, s, _ in cols for n in s.get("node_flood", {})}, key=lambda n: -max(s.get("node_flood", {}).get(n, 0) for _, s, _ in cols))[:40]
    flood_rows = "".join(f"<tr><th>{esc(n)}</th>" + "".join(f"<td>{s.get('node_flood', {}).get(n, 0):,.0f}</td>" for _, s, _ in cols) + "</tr>" for n in nodes)
    NO_FLOOD = '<tr><td colspan="99">No node floods in any run.</td></tr>'  # noqa: N806
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}: scenarios</title><style>
:root{{--bg:#fbfaf7;--fg:#1d2430;--muted:#5d6675;--grid:#e3e1db;--card:#fff;--bad:#c62828;--good:#2e7d32}}
@media (prefers-color-scheme:dark){{:root{{--bg:#12161c;--fg:#e8eaed;--muted:#9aa3b0;--grid:#2a313b;--card:#1a2029;--bad:#ef5350;--good:#81c784}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
header{{padding:18px 20px 6px}}h1{{font-size:18px;margin:0}}h2{{font-size:14px;margin:4px 0 8px}}.sub{{color:var(--muted);font-size:13px}}
.card{{background:var(--card);margin:10px 16px;border-radius:12px;padding:10px 12px;box-shadow:0 1px 2px rgba(0,0,0,.06);overflow-x:auto}}
table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{padding:5px 9px;border-bottom:1px solid var(--grid);text-align:right;vertical-align:top}}
th:first-child{{text-align:left}}thead th{{position:sticky;top:0;background:var(--card)}}.worse{{color:var(--bad)}}.better{{color:var(--good)}}
td.how{{text-align:left;font-size:12px;color:var(--muted);max-width:260px}}@media print{{.card{{box-shadow:none}}}}
</style></head><body><header><h1>{esc(title)}: scenarios side by side</h1>
<div class="sub">{len(cols)} runs. Changes against BASE in brackets: red is worse, green better. Volumes and rates in the model's units.</div></header>
<div class="card"><h2>System</h2><table><thead><tr><th></th>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>
<div class="card"><h2>Flood volume by node</h2><table><thead><tr><th>Node</th>{head}</tr></thead><tbody>{flood_rows or NO_FLOOD}</tbody></table></div>
</body></html>"""


def activate(req: Request) -> dict:
    """Open Scenario: the scenario's own model (its .inp written afresh from its data sets),
    opened on the map to look at and edit, as InfoWater activates a scenario."""
    model = lc.active(req)
    name = str(req.params.get("scenario") or "").strip()
    data = scenarios.load(model.inp)
    target = scenarios.folder(model.inp) / f"{name}.inp"
    if name in data:
        target = scenarios.materialize(model.inp, name)
    elif not target.is_file():
        have = list(data) + ([p.stem for p in scenarios.folder(model.inp).glob("*.inp")] if scenarios.folder(model.inp).is_dir() else [])
        raise ValueError(f"No scenario called {name}. Scenarios: {', '.join(dict.fromkeys(have)) or 'none yet'}")
    if os.environ.get("SWMM6_SCENARIO_NO_OPEN"):
        return {"path": str(target)}
    return lc.open_model(req, target)


def remove(req: Request) -> dict:
    model = lc.active(req)
    name = str(req.params.get("scenario") or "").strip()
    scenarios.delete(model.inp, name)
    return {"report": f"Deleted scenario {name} and its run."}
