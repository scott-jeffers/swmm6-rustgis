#!/usr/bin/env python3
"""Runs the packaged plugin's 2D and explorer features in real RustGIS on a 2D model.

    python scripts/package.py && python scripts/smoke_2d.py MODEL_FOLDER [--run] [--png-dir DIR]

MODEL_FOLDER holds a 2D model (.inp, its .2dm mesh and rainfall files), such as the Bellinge
2D example in Saturday-SWMM (examples/Bellinge-2D). It is copied first. Without --run the
folder must already hold the model's results (.out, .rpt and the 2D results file), which saves
the simulation's minutes. It opens the model, maps the 2D results, animates them, draws the
3D view, walks the model explorer (the tree, an option, a curve), plots results and opens the
status report, drawing maps to PNGs for a person to look at.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))


def step(name: str) -> float:
    print(f"-- {name}", flush=True)
    return time.time()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--run", action="store_true", help="run the model (minutes) instead of using its results")
    ap.add_argument("--png-dir", type=Path, default=ROOT / "dist" / "smoke-2d")
    ap.add_argument("--package", type=Path, default=ROOT / "dist" / f"{MANIFEST['id']}-{MANIFEST['version']}.rgplugin")
    args = ap.parse_args()
    args.png_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="swmm6-smoke2d-"))
    model_dir = work / "model"
    shutil.copytree(args.folder, model_dir)
    inp = next(p for p in model_dir.glob("*.inp") if not p.name.startswith("."))
    os.environ["RUSTGIS_PLUGINS_DIR"] = str(work / "plugins")
    os.environ["SWMM6_NO_DIALOG"] = "1"  # no browser windows from the pages
    import rustgis

    pid = MANIFEST["id"]
    s = rustgis.Session()
    s.run("plugin.install", path=str(args.package))
    t = step("prepare")
    s.run("plugin.prepare", id=pid)
    print(f"   {time.time() - t:.0f} s")
    s = rustgis.Session(plugins=True)

    def run(cmd: str, **params):
        t0 = time.time()
        r = s.run(f"plugin:{pid}/{cmd}", **params)
        rep = (r.get("report") or "").replace("\n", " | ") if isinstance(r, dict) else ""
        print(f"   {cmd}: {time.time() - t0:.1f} s {rep[:400]}")
        return r

    def png(name: str) -> None:
        s.run("share.exportMap", path=str(args.png_dir / name), width=1400, height=900)

    step("open")
    run("add-model", path=str(inp))
    if args.run:
        step("run (background, then refresh)")
        r = run("run", wait=110)
        while r.get("state") == "running":
            time.sleep(15)
            r = run("refresh-results")
    step("2D flood map")
    run("flood-map")
    png("flood-map.png")
    step("animate 2D")
    r = run("animate-2d")
    assert r["steps"] > 10, r
    png("animate.png")
    s.run("time.set", off=True)
    step("3D")
    run("view-3d")
    s.run("map.camera", lon=10.335, lat=55.343, scale=12000)
    s.run("map.setBearing", bearing=-30)
    png("view-3d.png")
    run("view-3d", off=True)
    step("explorer")
    st = s.run(f"plugin:{pid}/explorer-state")
    tree = st["panel"]["items"]["objects"]["nodes"]
    print("   tree:", [(n["label"], n.get("count")) for n in tree])
    r = s.run(f"plugin:{pid}/explorer-choose", panel={"objects": "s|OPTIONS"})
    fields = r["panel"]["items"]["props"]["fields"]
    print("   options form:", len(fields), "fields;", [f["id"] for f in fields[:6]])
    curves = next(n for n in tree if n["id"] == "g|Curves")["children"][0]["children"]
    r = s.run(f"plugin:{pid}/explorer-choose", panel={"objects": curves[0]["id"]})
    print("   curve form:", r["panel"]["items"]["props"]["fields"][:2])
    # Change an option and save it, through the engine's check (choosing Options again
    # first: the form holds the fields of what was chosen last).
    s.run(f"plugin:{pid}/explorer-choose", panel={"objects": "s|OPTIONS"})
    form = {f["id"]: f.get("default") for f in fields}
    form["report_step"] = "0:10:00" if form.get("report_step") != "0:10:00" else "0:15:00"
    r = s.run(f"plugin:{pid}/explorer-save", panel={"objects": "s|OPTIONS", "props": form})
    print("   save:", r.get("report"))
    assert form["report_step"] in inp.read_text(encoding="utf-8"), "the option wasn't saved"
    step("results pages")
    s.run("select.byAttributes", layer=f"{inp.stem} Nodes", where="\"status\" = 'Flooding'", mode="new")
    run("plot-results")
    run("status-report")
    s.run("select.byAttributes", layer=f"{inp.stem} Flooded Cells", where='"max_depth" > 1.0', mode="new")
    run("cell-series")
    print("OK: every step passed;", args.png_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
