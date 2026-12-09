"""The core (plugin/swmm6) stands alone: the QGIS plugin installs it as swmm6-core."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent / "plugin" / "swmm6"
ALLOWED = set(sys.stdlib_module_names) | {"numpy", "pyproj", "shapely", "openswmm", "rasterio", "affine", "meshkit"}


def test_the_core_imports_nothing_of_the_rustgis_plugin():
    bad = []
    for f in sorted(CORE.glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            bad += [f"{f.name}: {n}" for n in names if n.split(".")[0] not in ALLOWED]
    assert not bad, bad
