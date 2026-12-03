"""Results against saved baselines.

Each test model's key results (peak depths, flood volumes, peak flows, continuity) are kept
in tests/baselines/<model>.json with the engine version that made them. A new engine that
changes results beyond tolerance fails here, so its update is held for a person to look at
(the engine-watch workflow labels the pull request "results changed"). When the change is
right (a fix upstream), refresh the baselines:

    SWMM6_UPDATE_BASELINES=1 pytest tests/test_baselines.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conftest import MODELS
from swmm6 import engine, layers, results

BASELINES = Path(__file__).resolve().parent / "baselines"
#: Relative tolerance, with an absolute floor for values near zero.
REL, ABS = 0.05, 1e-3

FIELDS = {
    "node": ["depth_maximum_depth", "inflow_maximum_total_inflow", "flood_total_flood_volume"],
    "link": ["flow_maximum_flow", "flow_maximum_veloc"],
    "subcatchment": [],
}


def key_results(path: Path) -> dict:
    with engine.Model.open(path, path.with_suffix(".rpt"), "") as m:
        m.run()
        net = layers.read_network(m, layers.placement(m, "", (0, 0)))
        results.attach(m, net)
        mb = m.mass_balance()
        subs = {s.id: s.stats.runoff_vol for s in m.elements("subcatchment")}
        m.finish()
    out: dict = {"engine": engine.version(), "values": {}}
    v = out["values"]
    for kind, fields in FIELDS.items():
        for name, props in sorted(net.index[kind].items()):
            for f in fields:
                if props.get(f) is not None:
                    v[f"{kind}:{name}:{f}"] = props[f]
    for name, vol in sorted(subs.items()):
        v[f"subcatchment:{name}:runoff_vol"] = float(vol)
    for k in ("Runoff continuity error", "Flow routing continuity error"):
        v[f"system:{k}"] = mb.get(k)
    v["system:Routing outflow"] = mb.get("Routing outflow")
    v["system:Routing flooding"] = mb.get("Routing flooding")
    return out


@pytest.mark.parametrize("name", sorted(MODELS))
def test_results_match_the_baseline(model, name):
    got = key_results(model(name))
    path = BASELINES / f"{name}.json"
    if os.environ.get("SWMM6_UPDATE_BASELINES") or not path.is_file():
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        if not os.environ.get("SWMM6_UPDATE_BASELINES"):
            pytest.skip(f"wrote a new baseline for {name}")
        return
    want = json.loads(path.read_text(encoding="utf-8"))
    diffs = []
    for k, w in want["values"].items():
        g = got["values"].get(k)
        if w is None and g is None:
            continue
        if g is None or w is None:
            diffs.append(f"{k}: {w} -> {g}")
        elif "continuity" in k:
            # Continuity errors are percentages near zero: compare them absolutely.
            if abs(g - w) > 0.5:
                diffs.append(f"{k}: {w:.4g} -> {g:.4g}")
        elif abs(g - w) > max(ABS, REL * abs(w)):
            diffs.append(f"{k}: {w:.6g} -> {g:.6g} ({(g - w) / w * 100 if w else float('inf'):+.1f}%)")
    missing = sorted(set(got["values"]) - set(want["values"]))
    assert not diffs, f"{name}: results changed from the baseline made with OpenSWMM {want['engine']} (now {got['engine']}):\n  " + "\n  ".join(diffs[:40])
    assert not missing, f"{name}: new results not in the baseline: {missing[:10]}"
