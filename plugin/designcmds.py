"""Calibrate, Size Pipes and Size Pond: long searches run in the background, one at a time
for a model, with their results applied to the model only when asked."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import livecmds as lc
from rustgis_plugin import Request, host
from swmm6 import charts, design, engine, live, msglog, sets

HERE = Path(__file__).resolve().parent
WAIT = 95
LABEL = {"calibrate": "Calibrate", "size-pipes": "Size Pipes", "size-pond": "Size Pond"}
KINDS = {"Subcatchments": "subcatchments", "Links": "links", "Nodes": "nodes", "Rain gages": "gages"}


def _status(model: live.Model) -> Path:
    return model.inp.with_name(f"{model.inp.stem}.swmm6-design.json")


def _work(model: live.Model) -> Path:
    return model.inp.with_name(f".{model.inp.stem}.design")


def _read(model: live.Model) -> dict:
    try:
        return json.loads(_status(model).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _start(req: Request, job: str, params: dict) -> dict:
    model = lc.active(req)
    st = _read(model)
    if st.get("state") == "running" and time.time() - float(st.get("updated", 0)) < 900:
        if st.get("job") == job:
            return {"state": "running", "report": f"{LABEL[job]} is still running: {st.get('progress', '')}"}
        raise ValueError(f"{LABEL.get(st.get('job'), 'A search')} is running on {model.inp.stem}: wait for it to finish")
    if st.get("job") == job and st.get("state") in ("done", "failed") and not st.get("shown") and not req.params.get("again"):
        return _show(model, st)
    lc.require_saved(model, LABEL[job])
    live.sync(model)
    _status(model).write_text(json.dumps({"state": "running", "job": job, "updated": time.time()}), encoding="utf-8")
    args = [sys.executable, str(HERE / "main.py"), "--worker", "design", job, str(model.inp), json.dumps(params)]
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(HERE)}
    if sys.platform.startswith("win"):
        subprocess.Popen(args, creationflags=0x08000000 | 0x00000200, **kw)
    else:
        subprocess.Popen(args, start_new_session=True, **kw)
    deadline = time.monotonic() + float(req.params.get("wait") or WAIT)
    while time.monotonic() < deadline:
        time.sleep(0.5)
        st = _read(model)
        if st.get("state") in ("done", "failed"):
            return _show(model, st)
    host.notify(f"{LABEL[job]} goes on in the background: click it again to see the result when it's done.")
    return {"state": "running", "report": f"{LABEL[job]}: {st.get('progress', 'running')}"}


def _show(model: live.Model, st: dict) -> dict:
    st["shown"] = True
    _status(model).write_text(json.dumps(st), encoding="utf-8")
    if st.get("state") == "failed":
        raise ValueError(f"{LABEL.get(st.get('job'), 'The search')} failed: {st.get('error')}")
    if st.get("applied"):
        live.build(model)
        lc.show(model, live.MODEL_LAYERS)
    host.notify(st["lines"][0])
    out: dict[str, Any] = {"state": "done", "report": "\n".join(st["lines"]), **st.get("result", {})}
    if st.get("page"):
        out["path"] = st["page"]
        lc._open(Path(st["page"]))
    return out


def _names(model_inp: Path, kind: str, set_name: str) -> list[str] | None:
    if not set_name:
        return None
    entry = sets.load(model_inp).get(set_name)
    if entry is None:
        raise ValueError(f"No working set called {set_name}")
    return entry.get(kind) or []


# ---------------------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------------------


def calibrate(req: Request) -> dict:
    """Calibrate: multipliers on up to four parameter groups searched for the best fit
    (mean Nash-Sutcliffe) to the observed data loaded."""
    model = lc.active(req)
    obs_path = str(req.params.get("observed") or "").strip()
    if not obs_path:
        saved = lc.settings().get("observed")
        obs_path = (saved.get(str(model.inp)) if isinstance(saved, dict) else None) or ""
    if not obs_path or not Path(obs_path).is_file():
        raise ValueError("Load the observed data first (Load Observed), or give its file")
    params = []
    for i in range(1, 5):
        attr = str(req.params.get(f"p{i}") or "").strip()
        if not attr:
            continue
        kind = KINDS.get(str(req.params.get(f"p{i}_kind") or "Subcatchments"), "subcatchments")
        rng = str(req.params.get(f"p{i}_range") or "0.5-2").replace("–", "-").split("-")
        try:
            low, high = float(rng[0]), float(rng[1])
        except (IndexError, ValueError):
            raise ValueError(f"Parameter {i}'s range is two multipliers, such as 0.5-2") from None
        params.append({"kind": kind, "attribute": attr, "low": low, "high": high, "set": str(req.params.get(f"p{i}_set") or "").strip()})
    if not params:
        raise ValueError("Name at least one parameter: width, imperv_pct, n_imperv, roughness...")
    budget = int(req.params.get("runs") or 40)
    return _start(req, "calibrate", {"observed": obs_path, "params": params, "runs": max(5, min(budget, 400)), "apply": req.params.get("apply") is True})


def size_pipes(req: Request) -> dict:
    """Size Pipes: circular conduits stepped up through commercial sizes until none runs fuller
    than the target or floods the node above it."""
    target = float(req.params.get("target") or 0.8)
    if not 0.1 <= target <= 1.0:
        raise ValueError("The target is a depth over full depth from 0.1 to 1")
    return _start(
        req,
        "size-pipes",
        {
            "set": str(req.params.get("set") or "").strip(),
            "target": target,
            "no_flooding": req.params.get("no_flooding") is not False,
            "runs": int(req.params.get("runs") or 25),
            "apply": req.params.get("apply") is True,
        },
    )


def size_pond(req: Request) -> dict:
    """Size Pond: a storage node's area scaled until its peak depth leaves the freeboard."""
    node = str(req.params.get("node") or "").strip()
    if not node:
        raise ValueError("Name the storage node to size")
    return _start(req, "size-pond", {"node": node, "freeboard": float(req.params.get("freeboard") or 0), "apply": req.params.get("apply") is True})


# ---------------------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------------------


def worker(job: str, inp: str, params_json: str) -> int:
    model = live.Model.of(Path(inp))
    p = json.loads(params_json)
    st: dict[str, Any] = {"state": "running", "job": job, "shown": False}

    def write(**more: Any) -> None:
        st.update(more, updated=time.time())
        tmp = _status(model).with_suffix(".tmp")
        tmp.write_text(json.dumps(st, default=str), encoding="utf-8")
        tmp.replace(_status(model))

    last = [0.0]

    def progress(text: str) -> None:
        if time.monotonic() - last[0] > 0.5:
            last[0] = time.monotonic()
            write(progress=text)

    work = _work(model)
    try:
        if job == "calibrate":
            lines, result, page, applied = _calibrate(model, p, work, progress)
        elif job == "size-pipes":
            lines, result, page, applied = _size_pipes(model, p, work, progress)
        else:
            lines, result, page, applied = _size_pond(model, p, work, progress)
        write(state="done", lines=lines, result=result, page=page, applied=applied, progress="")
        msglog.add(model.inp, LABEL[job], lines)
        return 0
    except Exception as e:  # noqa: BLE001 - reported to the command
        write(state="failed", error=str(e))
        return 1
    finally:
        design.cleanup(work)


def _us(model: live.Model) -> bool:
    with engine.Model.open(model.inp) as m:
        return m.unit_system == "US"


def _calibrate(model: live.Model, p: dict, work: Path, progress) -> tuple[list[str], dict, str | None, bool]:
    params = [design.Param(x["kind"], x["attribute"], x["low"], x["high"], x["set"], _names(model.inp, x["kind"], x["set"])) for x in p["params"]]
    for x in params:
        if x.attribute not in sets.writable(x.kind):
            raise ValueError(f"{x.attribute} isn't an attribute of {x.kind} that can be calibrated. It can be: {', '.join(sets.writable(x.kind))}")
    observed = charts.read_observed(Path(p["observed"]))
    cal = design.calibrate(model.inp, work, params, observed, p["runs"], progress=progress)
    lines = [f"Calibration: mean NSE {cal.before:.3f} → {cal.after:.3f} after {cal.runs} runs.", *design.describe_params(cal.params, cal.best)]
    for k, f in cal.fits_after.items():
        b = cal.fits_before.get(k, {})
        lines.append(f"  {k}: NSE {b.get('NSE', float('nan')):.3f} → {f['NSE']:.3f}, peak error {f.get('peak_error_pct', float('nan')):+.1f}%")
    applied = False
    if p.get("apply") and cal.after > cal.before and cal.best_inp and cal.best_inp != model.inp:
        design.apply_inp(model.inp, cal.best_inp, model.backup)
        applied = True
        lines.append(f"Applied to the model (the previous .inp is {model.backup.name}). Run to see it on the map.")
    elif cal.after > cal.before:
        lines.append("Not applied: Calibrate again with 'Apply the best' ticked, or set the multipliers with Group Edit.")
    else:
        lines.append("No trial fitted better than the model as it is.")
    page = _calibration_page(model, cal, observed)
    return lines, {"best": cal.best, "before": cal.before, "after": cal.after, "runs": cal.runs}, page, applied


def _calibration_page(model: live.Model, cal: design.Calibration, observed: dict) -> str | None:
    if cal.best_out is None or not cal.best_out.is_file():
        return None
    before_out = design.at(_work(model), "trial-0", ".out")
    targets = design.observed_targets(observed, model.inp)
    panels = []
    for kind, name, var, obs in targets:
        series = [{"name": f"{name} observed", "t": [t.isoformat() for t, _ in obs], "v": [v for _, v in obs], "observed": True}]
        for label, out in (("before", before_out), ("calibrated", cal.best_out)):
            if not out.is_file():
                continue
            with engine.results(out) as r:
                tt = [t.isoformat() for t in engine.result_times(r)]
                vv = [round(float(v), 5) for v in engine.series(r, kind, name, var)]
            series.append({"name": f"{name} {label}", "t": tt, "v": vv})
        panels.append({"title": f"{kind.title()} {name} {var}", "unit": "", "series": series, "fits": []})
    page = charts.series_page(f"{model.inp.stem}: calibration", panels, f"Mean NSE {cal.before:.3f} before, {cal.after:.3f} calibrated.")
    target = lc._writable_folder(model) / f"{model.inp.stem} calibration.html"
    target.write_text(page, encoding="utf-8")
    return str(target)


def _size_pipes(model: live.Model, p: dict, work: Path, progress) -> tuple[list[str], dict, str | None, bool]:
    us = _us(model)
    names = _names(model.inp, "links", p["set"])
    res = design.size_pipes(model.inp, work, names, us, p["target"], p["runs"], p["no_flooding"], progress)
    unit = "in" if us else "mm"
    k = 12 if us else 1000
    verdict = "; every one now meets the target." if not res.still_failing else f"; {len(res.still_failing)} still don't."
    lines = [f"Size Pipes: {len(res.changes)} conduits made bigger in {res.runs} runs{verdict}"]
    for n, (a, b) in sorted(res.changes.items(), key=lambda kv: -kv[1][1])[:25]:
        lines.append(f"  {n}: {a * k:.0f} → {b * k:.0f} {unit}")
    if len(res.changes) > 25:
        lines.append(f"  … and {len(res.changes) - 25} more")
    if res.still_failing:
        lines.append("Still over the target or flooding: " + ", ".join(res.still_failing[:12]) + (" (the largest size already)" if res.largest else ""))
    if res.skipped:
        lines.append(f"{len(res.skipped)} conduits aren't circular: left as they are.")
    applied = False
    if p.get("apply") and res.changes and res.final_inp:
        design.apply_inp(model.inp, res.final_inp, model.backup)
        applied = True
        lines.append(f"Applied to the model (the previous .inp is {model.backup.name}).")
    elif res.changes:
        lines.append("Not applied: Size Pipes again with 'Apply the sizes' ticked.")
    result = {"changed": len(res.changes), "still_failing": res.still_failing, "runs": res.runs, "sizes": {n: b for n, (_, b) in res.changes.items()}}
    return lines, result, None, applied


def _size_pond(model: live.Model, p: dict, work: Path, progress) -> tuple[list[str], dict, str | None, bool]:
    r = design.size_pond(model.inp, work, p["node"], p["freeboard"], progress=progress)
    u = "ft" if _us(model) else "m"
    if not r.met:
        lines = [
            f"Size Pond: even {r.factor:g}× {r.node}'s area doesn't keep its peak depth {p['freeboard']:g} {u} "
            f"below the top ({r.max_depth:g} {u}). Its outlet may be too small."
        ]
        return lines, {"factor": r.factor, "met": False}, None, False
    lines = [
        f"Size Pond: {r.node} {'needs' if r.factor > 1 else 'could do with'} {r.factor:.3g}× its area for a peak depth of {r.peak_depth:.3g} {u} "
        f"({p['freeboard']:g} {u} freeboard below its {r.max_depth:g} {u}), found in {r.runs} runs.",
        *(f"  {f:.3g}×: peak depth {d:.3g} {u}" for f, d in sorted(r.tried)),
    ]
    applied = False
    if p.get("apply") and r.final_inp and abs(r.factor - 1) > 1e-9:
        design.apply_inp(model.inp, r.final_inp, model.backup)
        applied = True
        lines.append(f"Applied to the model (the previous .inp is {model.backup.name}).")
    return lines, {"factor": r.factor, "met": True, "peak_depth": r.peak_depth}, None, applied
