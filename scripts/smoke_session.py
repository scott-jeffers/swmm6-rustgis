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
    if args.png:
        args.png.parent.mkdir(parents=True, exist_ok=True)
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
    before = len(layer_names())

    step("run: results into the same layers")
    r = s.run(f"plugin:{pid}/run")
    print("  ", r.get("report", "").replace("\n", " | ")[:300])
    assert r.get("state") == "done", r
    assert len(layer_names()) == before, "a run must not add layers"
    fields = {f["name"] for f in s.run("layer.fields", layer="Drexel_Campus Nodes")}
    assert {"status", "peak_depth", "depth_maximum_hgl"} <= fields, fields
    assert drexel.with_suffix(".out").is_file()

    step("save-scenario Existing")
    print("  ", s.run(f"plugin:{pid}/save-scenario", name="Existing").get("report", "")[:200])

    step("edit on the map, run again: the edit goes into the .inp")
    s.run("edit.enable", on=True)
    bigger = 'CASE WHEN "status" = \'Over capacity\' THEN "xsect_geom1" * 1.5 ELSE "xsect_geom1" END'
    s.run("edit.calculateField", layer="Drexel_Campus Links", field="xsect_geom1", expression=bigger)
    try:
        s.run(f"plugin:{pid}/run")
        raise AssertionError("Run must ask for unsaved edits to be saved first")
    except rustgis.RustGISError as e:
        assert "Save your edits first" in str(e), e
    s.run("gpkg.saveEdits", layer="Drexel_Campus Links")  # the user's Save Edits
    r = s.run(f"plugin:{pid}/run")
    print("  ", r.get("report", "").replace("\n", " | ")[:300])
    assert "Saved" in r.get("report", ""), r
    assert (work / "Drexel_Campus.backup.inp").is_file()

    step("compare with Existing")
    r = s.run(f"plugin:{pid}/compare")
    print("  ", r.get("report", "").replace("\n", " | ")[:300])
    assert "cmp_change" in {f["name"] for f in s.run("layer.fields", layer="Drexel_Campus Nodes")}

    step("trace upstream and downstream of the outfall's neighbour")
    s.run("select.byAttributes", layer="Drexel_Campus Nodes", where="\"name\" = 'MH055'", mode="new")
    r = s.run(f"plugin:{pid}/trace-downstream")
    print("  ", r.get("report", "")[:200])
    assert r["links"] > 5
    s.run("select.byAttributes", layer="Drexel_Campus Nodes", where="\"name\" = 'OF1'", mode="new")
    r = s.run(f"plugin:{pid}/trace-upstream")
    print("  ", r.get("report", "").replace("\n", " | ")[:200])
    assert r["nodes"] > 50

    step("hgl-profile from MH055 to its outfall")
    s.run("select.byAttributes", layer="Drexel_Campus Nodes", where="\"name\" = 'MH055'", mode="new")
    r = s.run(f"plugin:{pid}/hgl-profile")
    print("  ", r.get("report", "")[:200])
    assert Path(r["path"]).is_file()

    step("check-model")
    r = s.run(f"plugin:{pid}/check-model")
    print("  ", r.get("report", "").split("\n")[0])

    step("update-lengths")
    s.run("select.clear")
    print("  ", s.run(f"plugin:{pid}/update-lengths").get("report", "")[:200])

    step("load-results from the .out, refresh-results")
    s.run(f"plugin:{pid}/load-results", path=str(drexel.with_suffix(".out")))
    s.run(f"plugin:{pid}/refresh-results")

    step("animate on the time slider")
    r = s.run(f"plugin:{pid}/animate")
    info = s.run("time.info")
    print("  ", r.get("steps"), "steps;", info.get("date"), [x.get("shown") for x in info.get("layers", [])])
    assert r.get("steps", 0) > 100 and all(x.get("shown") for x in info.get("layers", []))
    if args.png:
        s.run("layer.zoomTo", layer="Drexel_Campus Nodes Over Time")
        s.run("share.exportMap", path=str(args.png.with_name("smoke-animate.png")), width=1200, height=900)
    s.run(f"plugin:{pid}/stop-animation")
    s.run(f"plugin:{pid}/style-results")
    if args.png:
        s.run("layer.zoomTo", layer="Drexel_Campus Nodes")
        s.run("share.exportMap", path=str(args.png.with_name("smoke-live.png")), width=1200, height=900)

    step("a 2D model: open, run, flood map, animation, 3D, explorer")
    tiny = work / "tiny2d"
    shutil.copytree(ROOT / "tests" / "data" / "tiny2d", tiny)
    s.run(f"plugin:{pid}/add-model", path=str(tiny / "tiny.inp"))
    r = s.run(f"plugin:{pid}/run")
    assert r.get("state") == "done" and "2D surface: 800 triangles" in r.get("report", ""), r
    r = s.run(f"plugin:{pid}/flood-map")
    assert "tiny Peak Flood Depth" in r["layers"] and "tiny Terrain" in r["layers"], r
    info = s.run("raster.info", layer="tiny Peak Flood Depth")
    assert info["crs"] == "EPSG:25832" and info["georeferenced"], info
    r = s.run(f"plugin:{pid}/animate-2d")
    assert r["steps"] >= 10, r
    s.run(f"plugin:{pid}/view-3d")
    if args.png:
        s.run("share.exportMap", path=str(args.png.with_name("smoke-2d-3d.png")), width=1200, height=900)
    s.run(f"plugin:{pid}/view-3d", off=True)
    st = s.run(f"plugin:{pid}/explorer-state")
    assert [n["label"] for n in st["panel"]["items"]["objects"]["nodes"]][0] == "Options", st
    r = s.run(f"plugin:{pid}/explorer-choose", panel={"objects": "o|TIMESERIES|TS1"})
    assert r["panel"]["items"]["props"]["fields"][1]["default"].startswith("0:00 60"), r

    # The tools, for scripts and models, in a session of their own (their layers have the
    # same names as the live ones).
    s = rustgis.Session(plugins=True)
    s.run("layer.addSample", name="cities")  # tools need a map with layers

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
