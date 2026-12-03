"""Shared fixtures: copies of the test models in a temporary folder, so runs can write
their .rpt and .out beside them."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
DATA = Path(__file__).resolve().parent / "data"
sys.path.insert(0, str(PLUGIN))

#: The test models: the plugin's demo (SI, a CRS, a pond with an orifice and a weir, one
#: flooding junction) and EPA's site drainage example (US units, no CRS).
MODELS = {
    "demo": PLUGIN / "data" / "demo.inp",
    "example1": DATA / "Example1.inp",
    "site_drainage": DATA / "site_drainage_example.inp",
}


@pytest.fixture
def model(tmp_path):
    """A function giving a writable copy of a test model by name."""

    def copy(name: str) -> Path:
        dst = tmp_path / f"{name}.inp"
        shutil.copy(MODELS[name], dst)
        return dst

    return copy
