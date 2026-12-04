#!/usr/bin/env python3
"""Runs an example model that has no results in Saturday-SWMM and makes the files it ships with.

    python scripts/example_results.py SATURDAY_SWMM/examples/Bellinge-2D OUT_DIR

Saturday-SWMM's Bellinge 2D example has its model, mesh and rain but no results (the engine's
2D results file is 390 MB). This runs it with the engine this plugin pins and writes to
OUT_DIR the run's .out and .rpt and the compact copy of its 2D results (twod.write_compact, about
20 MB), named as the model. Commit them to this repository's example-results branch (the
catalog, scripts/examples_catalog.py, names the commit in RESULTS) and Example Models opens the example with
them, flood maps and all, instead of making everyone run it for several minutes.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugin"))

from swmm6 import engine, twod  # noqa: E402


def main() -> int:
    src, out_dir = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="example-run-"))
    for p in src.iterdir():
        if p.is_file():
            shutil.copy2(p, work / p.name)
    inp = next(p for p in work.glob("*.inp"))
    t = time.monotonic()
    with engine.Model.open(inp, inp.with_suffix(".rpt"), inp.with_suffix(".out")) as m:
        if m.errors:
            raise SystemExit(" | ".join(m.errors[:5]))
        m.run(progress=lambda f: print(f"\r{f:6.1%}", end="", flush=True))
        m.finish()
    print(f"\nRan {inp.name} in {time.monotonic() - t:.0f} s with openswmm {engine.version()}")
    f = twod.files(inp)
    res = twod.read_results(f.results, twod.read_mesh(f.mesh))
    compact = out_dir / twod.compact_path(f.results).name
    twod.write_compact(res, compact)
    for p in (inp.with_suffix(".out"), inp.with_suffix(".rpt")):
        shutil.copy2(p, out_dir / p.name)
    for p in sorted(out_dir.iterdir()):
        print(f"{p.stat().st_size / 1e6:8.1f} MB  {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
