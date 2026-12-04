"""Scenarios built from data sets (InfoWater Pro's Scenario Manager, for SWMM).

A scenario is the base model plus named changes, each a data set: one attribute of a working
set (or of every element of a kind) set, multiplied or added to; a simulation option; the
rain scaled. A scenario can inherit another's changes (its parent), as InfoWater's child
scenarios do. Kept in ``<model> scenarios/scenarios.json``; each run writes the scenario's
own ``.inp``, ``.rpt`` and ``.out`` in that folder, so the panel, Compare and the profile
find them as they find a saved scenario.
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from . import engine, inptext, sets

BASE = "BASE"
WHAT = {"Links": "links", "Nodes": "nodes", "Subcatchments": "subcatchments", "Rain gages": "gages", "Options": "options"}


def folder(inp: Path) -> Path:
    return inp.parent / f"{inp.stem} scenarios"


def path_for(inp: Path) -> Path:
    return folder(inp) / "scenarios.json"


def load(inp: Path) -> dict[str, dict]:
    p = path_for(inp)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _write(inp: Path, data: dict[str, dict]) -> None:
    folder(inp).mkdir(exist_ok=True)
    path_for(inp).write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def clean_name(name: str) -> str:
    out = re.sub(r"\s+", " ", "".join(c for c in name if c.isalnum() or c in " -_")).strip()[:60]
    if not out or out.upper() == BASE:
        raise ValueError("Give the scenario a name (not BASE, which is the model itself)")
    return out


def add_change(inp: Path, scenario: str, change: dict, parent: str = BASE) -> dict:
    """Adds a data set to a scenario, making the scenario (child of ``parent``) if it's new."""
    name = clean_name(scenario)
    data = load(inp)
    if name not in data:
        parent = parent.strip() or BASE
        if parent != BASE and parent not in data:
            raise ValueError(f"No scenario called {parent} to inherit from. Scenarios: {', '.join(data) or 'none yet'}")
        data[name] = {"parent": parent, "changes": []}
    if change["what"] not in WHAT.values():
        raise ValueError(f"A change is to one of: {', '.join(WHAT)}")
    if change["what"] != "options" and change.get("how") not in sets.HOW:
        raise ValueError(f"How is one of {', '.join(sets.HOW)}")
    if not str(change.get("attribute") or "").strip():
        raise ValueError("Name the attribute (or option) to change")
    data[name]["changes"].append(change)
    _write(inp, data)
    return data[name]


def delete(inp: Path, scenario: str) -> None:
    data = load(inp)
    if scenario not in data:
        raise ValueError(f"No scenario called {scenario}")
    kids = [k for k, v in data.items() if v.get("parent") == scenario]
    if kids:
        raise ValueError(f"{scenario} has child scenarios ({', '.join(kids)}): delete them first")
    del data[scenario]
    _write(inp, data)
    for ext in (".inp", ".rpt", ".out"):
        (folder(inp) / f"{scenario}{ext}").unlink(missing_ok=True)


def lineage(data: dict[str, dict], name: str) -> list[str]:
    """The scenario and its ancestors, oldest first (BASE left out)."""
    chain: list[str] = []
    while name != BASE:
        if name in chain or name not in data:
            raise ValueError(f"Scenario {name} has a broken or circular parent")
        chain.append(name)
        name = str(data[name].get("parent") or BASE)
    return list(reversed(chain))


def changes_of(data: dict[str, dict], name: str) -> list[dict]:
    return [c for s in lineage(data, name) for c in data[s].get("changes", [])]


def describe(change: dict) -> str:
    if change["what"] == "options":
        return f"Option {change['attribute']} = {change['value']}"
    who = f"working set {change['set']}" if change.get("set") else f"all {change['what']}"
    return f"{change['attribute']} of {who}: {change['how'].lower()} {change['value']}"


def materialize(inp: Path, name: str) -> Path:
    """Writes the scenario's .inp: the base model with its (and its parents') changes, checked
    by the engine."""
    data = load(inp)
    if name not in data:
        raise ValueError(f"No scenario called {name}")
    target = folder(inp) / f"{name}.inp"
    folder(inp).mkdir(exist_ok=True)
    shutil.copy2(inp, target)
    working = sets.load(inp)
    for c in changes_of(data, name):
        if c["what"] == "options":
            _set_option(target, str(c["attribute"]).strip().upper(), str(c["value"]).strip())
            continue
        names = None
        if c.get("set"):
            entry = working.get(c["set"])
            if entry is None:
                raise ValueError(f"Scenario {name}: no working set called {c['set']}")
            names = entry.get(c["what"]) or []
            if not names:
                continue
        sets.group_edit(target, c["what"], names, str(c["attribute"]), c["how"], c["value"], backup=False)
    with engine.Model.open(target) as m:
        if m.errors:
            raise ValueError(f"Scenario {name}: the engine doesn't accept it: " + " | ".join(m.errors[:5]))
    return target


def _set_option(path: Path, key: str, value: str) -> None:
    d = inptext.Doc.read(path)
    found = [False]

    def change(r: list[str]) -> list[object] | None:
        if r and r[0].upper() == key:
            found[0] = True
            return [r[0], value]
        return None

    d.edit("OPTIONS", change)
    if not found[0]:
        d.add("OPTIONS", [key, value])
    d.write(path)


def run(inp: Path, name: str, progress=lambda _f: None) -> dict[str, Any]:
    """Writes the scenario's .inp and runs it; its summary."""
    target = materialize(inp, name)
    rpt, out = target.with_suffix(".rpt"), target.with_suffix(".out")
    with engine.Model.open(target, rpt, out) as m:
        m.run(progress)
        m.finish()
    return summary(out, rpt)


def summary(out: Path, rpt: Path | None = None) -> dict[str, Any]:
    """A run's system results, to set scenarios side by side: flooding, surcharge, peak
    outflows, continuity."""
    s: dict[str, Any] = {"out": str(out)}
    with engine.results(out) as r:
        times = engine.result_times(r)
        dt = (times[1] - times[0]).total_seconds() if len(times) > 1 else 0.0
        names, flood = engine.all_series(r, "node", "overflow")
        flood = np.nan_to_num(np.asarray(flood, dtype=float))
        vol = flood.sum(axis=0) * dt
        s["flooded_nodes"] = int((flood.max(axis=0) > 1e-6).sum()) if flood.size else 0
        s["flood_volume"] = float(vol.sum())
        s["peak_flooding"] = float(flood.max()) if flood.size else 0.0
        s["worst_nodes"] = [(names[i], float(vol[i])) for i in np.argsort(-vol)[:5] if vol[i] > 0]
        s["node_flood"] = {names[i]: float(vol[i]) for i in range(len(names)) if vol[i] > 0}
        try:
            lnames, cap = engine.all_series(r, "link", "capacity")
            cap = np.nan_to_num(np.asarray(cap, dtype=float))
            s["surcharged_links"] = int((cap.max(axis=0) >= 0.999).sum()) if cap.size else 0
        except Exception:  # noqa: BLE001
            s["surcharged_links"] = None
        try:
            tnames, inflow = engine.all_series(r, "node", "total_inflow")
            inflow = np.nan_to_num(np.asarray(inflow, dtype=float))
        except Exception:  # noqa: BLE001
            tnames, inflow = [], np.zeros((0, 0))
    s["outfalls"] = {}
    if rpt and rpt.is_file():
        text = rpt.read_text(encoding="utf-8", errors="replace")
        errs = re.findall(r"Continuity Error \(%\)\s*\.*\s*(-?[\d.]+)", text)
        s["continuity"] = [float(x) for x in errs]
        outs = _outfall_names(text)
        idx = {n: i for i, n in enumerate(tnames)}
        for o in outs:
            if o in idx and inflow.size:
                s["outfalls"][o] = float(inflow[:, idx[o]].max())
    s["when"] = datetime.fromtimestamp(out.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    return s


def _outfall_names(rpt_text: str) -> list[str]:
    m = re.search(r"Outfall Loading Summary.*?-{5,}.*?-{5,}\n(.*?)\n\s*-{5,}", rpt_text, re.S)
    if not m:
        return []
    return [ln.split()[0] for ln in m.group(1).splitlines() if ln.strip()]
