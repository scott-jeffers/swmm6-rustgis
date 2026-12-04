#!/usr/bin/env python3
"""Builds a model from real GIS layers in real RustGIS, then fixes, elevates and runs it.

    python scripts/package.py && python scripts/smoke_build.py SATURDAY_SWMM DEM.tif [--png-dir DIR]

The layers are Chester County's published storm pipes, inlets and MS4 outfalls and NRCS soils
for downtown Exton (Saturday-SWMM's examples/Exton_Stormwater/gis/source), and DEM.tif a USGS
3DEP terrain raster over them (metres). It runs Build From GIS, Fix Connectivity (review, then
fix), Elevations from Terrain, Check Model and Run, printing each report and drawing PNGs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("saturday", type=Path)
    ap.add_argument("dem", type=Path)
    ap.add_argument("--drexel-dem", type=Path, help="a DEM over Drexel's campus, for the Subcatchment Builder")
    ap.add_argument("--png-dir", type=Path, default=ROOT / "dist" / "smoke-build")
    ap.add_argument("--package", type=Path, default=ROOT / "dist" / f"{MANIFEST['id']}-{MANIFEST['version']}.rgplugin")
    args = ap.parse_args()
    args.png_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="swmm6-build-"))
    os.environ["RUSTGIS_PLUGINS_DIR"] = str(work / "plugins")
    os.environ["SWMM6_NO_DIALOG"] = "1"
    import rustgis

    s = rustgis.Session()
    s.run("plugin.install", path=str(args.package))
    s.run("plugin.prepare", id="swmm6")
    s = rustgis.Session(plugins=True)
    src = args.saturday / "examples" / "Exton_Stormwater" / "gis" / "source"
    layers = {
        "Storm pipes": "vec_storm_pipes_as_published_chester_county_5f43cced.geojson",
        "Inlets": "vec_inlets_as_published_chester_county_f09ece64.geojson",
        "MS4 outfalls": "vec_ms4_outfalls_as_published_chester_county_6463e8b1.geojson",
        "Soils": "vec_soils_hydrologic_group_nrcs_ssurgo_a9040916.geojson",
    }
    for name, f in layers.items():
        s.run("layer.addData", path=str(src / f), name=name)
    s.run("layer.addData", path=str(args.dem), name="DEM")

    def run(cmd: str, **params):
        t = time.time()
        r = s.run(f"plugin:swmm6/{cmd}", **params)
        print(f"== {cmd} ({time.time() - t:.1f} s)\n{(r.get('report') or '')[:2500]}\n", flush=True)
        return r

    def png(name: str) -> None:
        s.run("share.exportMap", path=str(args.png_dir / name), width=1400, height=900)

    r = run(
        "build-from-gis",
        name="Exton storm sewers",
        nodes="Inlets",
        node_id="id",
        outfalls="MS4 outfalls",
        outfall_id="id",
        conduits="Storm pipes",
        link_id="id",
        units="US (CFS, feet)",
        crs="EPSG:2272",
        snap=15,
        save_as=str(work / "Exton storm sewers" / "Exton_storm_sewers.inp"),
    )
    assert r["conduits"] > 500, r
    png("built.png")
    run("fix-connectivity", tolerance=3, mode="Review")
    png("fixes.png")
    run("fix-connectivity", tolerance=3, mode="Fix", merge_close=True, split=True, remove_orphans=True)
    run("elevations-from-terrain", dem="DEM", dem_units="metres", set="Rims and inverts (invert = ground − depth)", depth=6, grade=0.5, lengths_3d=True)
    run("check-model")
    r = run("run", wait=110)
    while r.get("state") == "running":
        time.sleep(10)
        r = run("refresh-results")
    png("results.png")

    if args.drexel_dem:
        # The Subcatchment Builder on Drexel's campus: slopes from 3DEP, imperviousness from the
        # building footprints the example brings, outlets to the nearest node.
        os.environ["SWMM6_EXAMPLES"] = str(work / "examples")
        run("open-demo", example="drexel")
        s.run("layer.addData", path=str(args.drexel_dem), name="Drexel DEM")
        run("subcatchment-builder", width="Area ÷ flow length", dem="Drexel DEM", dem_units="metres", impervious="Building footprints", outlets=False)
        r = run("run", wait=110)
        png("drexel.png")
    print("OK", args.png_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
