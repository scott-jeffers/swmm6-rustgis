#!/usr/bin/env python3
"""Builds swmm6-core, the plugin's GIS-free core, as a wheel other front ends can install.

    python scripts/build_core.py [--out dist]

The core is plugin/swmm6: the .inp model, the engine, results, checks and fixes, model
building, loads, scenarios, working sets, calibration, sizing, profiles and 2D results. It
imports nothing from RustGIS. The QGIS plugin (scott-jeffers/swmm6-qgis) installs this wheel
from the release it is attached to. Its version is the plugin's; its requirements are the
plugin's (plugin/requirements.txt), so both front ends run the same engine.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def requirements() -> list[str]:
    out = []
    for line in (ROOT / "plugin" / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def pyproject(version: str) -> str:
    deps = ",\n".join(f"    {json.dumps(r)}" for r in requirements())
    return f"""[build-system]
requires = ["setuptools>=69", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "swmm6-core"
version = "{version}"
description = "SWMM 6 models in a GIS: the .inp model, the OpenSWMM engine, results, checks, model building, scenarios, calibration and design, without a GIS."
readme = "README.md"
license = {{text = "MIT"}}
requires-python = ">=3.10"
authors = [{{name = "Scott Jeffers"}}]
dependencies = [
{deps}
]

[project.urls]
Homepage = "https://github.com/scott-jeffers/swmm6-rustgis"

[tool.setuptools]
packages = ["swmm6"]

[tool.setuptools.package-data]
swmm6 = ["*.json"]
"""


README = """# swmm6-core

The GIS-free core of the SWMM 6 plugins for [RustGIS](https://github.com/scott-jeffers/swmm6-rustgis)
and [QGIS](https://github.com/scott-jeffers/swmm6-qgis): SWMM .inp models, the OpenSWMM 6 engine,
results, Check Model and Fix Connectivity, model building from GIS features, loads, scenarios,
working sets, calibration, pipe and pond sizing, profiles and 2D results.

```python
from swmm6 import live
model = live.Model(Path("model.inp"))
live.build(model)   # the model as GeoPackage layers beside it
live.run(model)     # run it; results into the layers
```

Built from `plugin/swmm6` of swmm6-rustgis, with the same version. MIT licence.
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    args = ap.parse_args()
    version = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        shutil.copytree(ROOT / "plugin" / "swmm6", t / "swmm6", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy(ROOT / "LICENSE", t / "LICENSE")
        (t / "README.md").write_text(README, encoding="utf-8")
        (t / "pyproject.toml").write_text(pyproject(version), encoding="utf-8")
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-w", str(args.out), str(t)], check=True)
    wheel = args.out / f"swmm6_core-{version}-py3-none-any.whl"
    if not wheel.is_file():
        raise SystemExit(f"no wheel at {wheel}")
    print(wheel)
    return 0


if __name__ == "__main__":
    sys.exit(main())
