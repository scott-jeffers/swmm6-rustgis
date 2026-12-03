"""The engine offers what the plugin relies on. These are the checks an engine update must
pass first (scripts/check_engine.py runs the same contract for the engine-watch workflow)."""

from __future__ import annotations

from swmm6 import engine


def test_contract_holds():
    report = engine.check_contract()
    assert report.compatible, f"missing from the engine: {report.missing}"


def test_catalog_revision_is_known():
    # A newer revision means paths were renamed or removed: the contract test above says
    # whether any of ours were; this one makes sure the plugin is told about it.
    assert engine.catalog().revision() >= engine.CATALOG_REVISION


def test_key_attributes_come_from_the_catalog():
    names = {k: {a.name for a in engine.attributes(k)} for k in engine.KINDS}
    assert {"invert_elev", "max_depth"} <= names["node"]
    assert {"length", "roughness", "offset_up", "offset_dn"} <= names["link"]
    assert {"area", "imperv_pct", "width", "slope"} <= names["subcatchment"]
    # Type-specific attributes are prefixed by their view.
    assert any(n.startswith("weir_") for n in names["link"])
    assert any(n.startswith("outfall_") for n in names["node"])


def test_simulation_state_is_not_an_attribute():
    names = {a.name for a in engine.attributes("node")}
    assert not names & {"depth", "head", "inflow", "overflow", "solver", "index"}


def test_writable_attributes_are_marked():
    node = {a.name: a for a in engine.attributes("node")}
    assert node["invert_elev"].writable
    assert not node["crown_elev"].writable
