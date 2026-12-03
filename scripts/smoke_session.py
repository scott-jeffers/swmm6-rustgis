#!/usr/bin/env python3
"""Runs the packaged plugin inside real RustGIS, end to end, through RustGIS's Python package.

    pip install rustgis
    python scripts/package.py && python scripts/smoke_session.py [--png dist/smoke-map.png]

It installs dist/<id>-<version>.rgplugin in an empty plugins folder, has RustGIS prepare its
Python environment (uv, Python and the requirements, as for a user), then on a copy of the
demo model: opens it, runs it, styles the results, charts a time series, takes a snapshot,
saves the layers back to a .inp, and draws the map to a PNG for a person to look at. Every
step checks what RustGIS made of the plugin's answer: layers with features, in the right
place.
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


def step(name: str):
    print(f"-- {name}", flush=True)
    return time.time()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--png", type=Path, default=ROOT / "dist" / "smoke-map.png")
    ap.add_argument("--package", type=Path, default=ROOT / "dist" / f"{MANIFEST['id']}-{MANIFEST['version']}.rgplugin")
    args = ap.parse_args()
    if not args.package.is_file():
        print(f"error: no {args.package}: run python scripts/package.py first", file=sys.stderr)
        return 1

    work = Path(tempfile.mkdtemp(prefix="swmm6-smoke-"))
    os.environ["RUSTGIS_PLUGINS_DIR"] = str(work / "plugins")
    import rustgis  # after RUSTGIS_PLUGINS_DIR is set

    pid = MANIFEST["id"]
    s = rustgis.Session()
    t = step("install")
    print(json.dumps(s.run("plugin.install", path=str(args.package)))[:300])
    t = step("prepare (Python and the requirements)")
    s.run("plugin.prepare", id=pid)
    print(f"   {time.time() - t:.0f} s")

    s = rustgis.Session(plugins=True)
    problems = rustgis.load_plugins() if hasattr(rustgis, "load_plugins") else []
    if problems:
        print("plugin problems:", problems)
    tools = {t["id"] if isinstance(t, dict) else t for t in s.tools()}
    want = {f"plugin:{pid}/{t['id']}" for t in MANIFEST["tools"]}
    assert want <= tools, f"RustGIS doesn't list {sorted(want - tools)}"

    model = work / "demo.inp"
    shutil.copy(ROOT / "plugin" / "data" / "demo.inp", model)

    def layer_names() -> list[str]:
        return [x["name"] for x in s.run("info.project")["layers"]]

    def extent(name: str) -> list[float]:
        return next(x["extent"] for x in s.run("info.project")["layers"] if x["name"] == name)

    step("open-demo on an empty map")
    print("  ", s.run(f"plugin:{pid}/open-demo").get("layers"))
    assert "demo Nodes" in layer_names(), layer_names()
    w, so, e, n = extent("demo Nodes")
    assert -75.01 < w < e < -74.99 and 40.64 < so < n < 40.66, (w, so, e, n)

    step("add-model with a path (no dialog), its coordinate system worked out")
    drexel = work / "Drexel_Campus.inp"
    shutil.copy(ROOT / "tests" / "data" / "drexel" / "Drexel_Campus.inp", drexel)
    s.run(f"plugin:{pid}/add-model", path=str(drexel))
    w, so, e, n = extent("Drexel_Campus Nodes")
    assert -75.21 < w < e < -75.17 and 39.94 < so < n < 39.97, (w, so, e, n)

    step("open-model, the tool")
    s.run_tool(f"plugin:{pid}/open-model", model=str(model))
    assert layer_names().count("demo Nodes") >= 1

    step("run-model")
    s.run_tool(f"plugin:{pid}/run-model", model=str(model))
    names = layer_names()
    assert "demo Results Nodes" in names and "demo Results Links" in names, names
    assert model.with_suffix(".out").is_file() and model.with_suffix(".rpt").is_file()
    info = s.run("info.project", includeFields=True)
    nodes = next(x for x in info["layers"] if x["name"] == "demo Results Nodes")
    assert any("status" in f for f in nodes["fields"]), nodes["fields"]
    assert nodes["features"] == 9

    step("style-results")
    print("  ", s.run(f"plugin:{pid}/style-results"))

    step("time-series")
    s.run_tool(f"plugin:{pid}/time-series", results=str(model.with_suffix(".out")), kind="link")
    step("snapshot")
    s.run_tool(f"plugin:{pid}/snapshot", model=str(model))

    step("save-model")
    out = work / "demo_saved.inp"
    s.run_tool(f"plugin:{pid}/save-model", template=str(model), nodes="demo Nodes", links="demo Links", subcatchments="demo Subcatchments", output=str(out))
    assert out.is_file()

    step("about")
    for part in ("Engine", "Compatibility"):
        print("  ", s.run(f"plugin:{pid}/about", part=part).get("report", "").replace("\n", " | ")[:300])

    step("draw the map")
    keep = {"demo Results Subcatchments", "demo Results Links", "demo Results Nodes", "demo Results Subcatchment Outlets"}
    others = [x for x in layer_names() if x not in keep]
    s.run("layer.visibility", layer=others, visible=False)
    s.run("layer.zoomTo", layer="demo Results Subcatchments")
    args.png.parent.mkdir(parents=True, exist_ok=True)
    s.run("share.exportMap", path=str(args.png), width=1200, height=900)
    print(f"   {args.png}")
    print("OK: every step passed")
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
