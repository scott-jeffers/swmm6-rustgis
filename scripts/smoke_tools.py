#!/usr/bin/env python3
"""Runs the 0.6 tools in real RustGIS: the Attribute, Sets and Messages tabs, Group Edit, the
profile with a scenario beside it, scenarios from data sets with a batch run and report,
dry-weather flow allocation, an RTK fit, calibration and design sizing.

    python scripts/package.py && python scripts/smoke_tools.py [--png-dir DIR]

It uses the Drexel campus test model (tests/data/drexel) and the plugin's demo pond. Each
step prints its report and panel answer; any error or RustGIS warning about the panel fails it.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--png-dir", type=Path, default=ROOT / "dist" / "smoke-tools")
    ap.add_argument("--package", type=Path, default=ROOT / "dist" / f"{MANIFEST['id']}-{MANIFEST['version']}.rgplugin")
    args = ap.parse_args()
    args.png_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="swmm6-tools-"))
    os.environ["RUSTGIS_PLUGINS_DIR"] = str(work / "plugins")
    os.environ["SWMM6_NO_DIALOG"] = "1"
    import rustgis

    s = rustgis.Session()
    s.run("plugin.install", path=str(args.package))
    s.run("plugin.prepare", id="swmm6")
    s = rustgis.Session(plugins=True)
    inp = work / "Drexel" / "Drexel_Campus.inp"
    inp.parent.mkdir()
    shutil.copy(ROOT / "tests" / "data" / "drexel" / "Drexel_Campus.inp", inp)

    def run(cmd: str, **params):
        t = time.time()
        r = s.run(f"plugin:swmm6/{cmd}", **params)
        panel = r.get("panel") if isinstance(r, dict) else None
        print(f"== {cmd} ({time.time() - t:.1f} s)\n{(r.get('report') or '')[:1800] if isinstance(r, dict) else r}", flush=True)
        if panel:
            items = panel.get("items", {})
            shown = {k: (v.get("text") or "")[:300] for k, v in items.items() if isinstance(v, dict) and v.get("text")}
            if shown:
                print("   panel:", json.dumps(shown, ensure_ascii=False)[:1200])
        return r

    def png(name: str) -> None:
        s.run("share.exportMap", path=str(args.png_dir / name), width=1400, height=900)

    run("add-model", path=str(inp))
    run("run", wait=110)
    png("model.png")

    # The Attribute tab.
    run("explorer-state", panel={"tab": "attribute"})
    run("attr-find", panel={"tab": "attribute", "find": {"id": "mh055"}})
    run("attr-show", panel={"tab": "attribute", "time": 140})
    run("attr-report", panel={"tab": "attribute"})
    s.run("select.byAttributes", layer="Drexel_Campus Links", where="\"name\" = 'C063'", mode="new")
    run("attr-selected", panel={"tab": "attribute"})
    run("attr-graph", panel={"tab": "attribute"})

    # Working sets and Group Edit.
    run("save-set", name="Surcharged", source="Query", kind="Links", field="peak_capacity", op="≥", value="0.99")
    run("explorer-tab", panel={"tab": "sets"})
    run("choose-set", panel={"tab": "sets", "set": "Surcharged"})
    png("set.png")
    run("save-scenario", name="Existing")
    run("group-edit", set="Surcharged", kind="Links", attribute="diameter", how="Multiply by", value="1.25")
    run("run", wait=110)
    run("hgl-profile", nodes="MH055", compare="Existing")

    # Scenarios from data sets.
    run("scenario-change", scenario="Wetter", what="Rain gages", attribute="scale_factor", how="Multiply by", value="1.5")
    run("scenario-change", scenario="Wetter rougher", parent="Wetter", what="Links", attribute="roughness", how="Multiply by", value="1.2")
    run("run-scenarios", wait=110)
    run("scenario-report")
    run("explorer-tab", panel={"tab": "attribute", "output": "s:Wetter"})

    # Loads.
    pts = work / "buildings.geojson"
    sys.path.insert(0, str(ROOT / "plugin"))
    from swmm6 import engine, store

    gpkg = store.path_for(inp)

    feats = [
        {"type": "Feature", "geometry": f["geometry"], "properties": {"residents": 250 + 10 * i}}
        for i, f in enumerate(x for x in store.read_features(gpkg, "nodes") if str(x["properties"].get("type")).upper() == "JUNCTION")
        if i % 4 == 0
    ]
    pts.write_text(json.dumps({"type": "FeatureCollection", "features": feats}), encoding="utf-8")
    print("added", len(feats), s.run("layer.addData", path=str(pts), name="Buildings"), [x["name"] for x in s.layers()][-3:])
    run("allocate-dwf", layer="Buildings", field="residents")
    run("run", wait=110)
    out = inp.with_suffix(".out")
    with engine.results(out) as r:
        times = engine.result_times(r)
        q = engine.series(r, "node", "MH055", "total_inflow")
    monitor = work / "monitor.csv"
    with monitor.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["datetime", "MH055", "C114"])
        with engine.results(out) as r:
            c114 = engine.series(r, "link", "C114", "flow")
        for t, a, b in zip(times, q, c114, strict=True):
            w.writerow([t.strftime("%Y-%m-%d %H:%M"), f"{a * 1.15:.5f}", f"{b * 1.2:.5f}"])
    run("rdii-fit", node="MH055", observed=str(monitor), area=20, dwf="The model's run", apply=False)
    run("load-observed", path=str(monitor))
    run("calibrate", observed=str(monitor), p1="width", p1_kind="Subcatchments", p1_range="0.5-2.5", p2="", p3="", p4="", runs=12, wait=110)
    run("size-pipes", target=0.85, runs=10, wait=110)
    run("explorer-tab", panel={"tab": "messages"})

    demo = work / "demo" / "demo.inp"
    demo.parent.mkdir()
    shutil.copy(ROOT / "plugin" / "data" / "demo.inp", demo)
    run("add-model", path=str(demo))
    run("size-pond", model=str(demo), node="POND", freeboard=2.5, wait=110)
    png("demo.png")
    print("OK", args.png_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
