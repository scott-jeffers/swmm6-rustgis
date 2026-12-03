"""The live model: its GeoPackage, edits into the .inp, runs, results, network tools, profiles
and scenarios (swmm6/store.py, live.py, network.py, profile.py)."""

from __future__ import annotations

import shutil
import sqlite3

import pytest
from conftest import DATA
from swmm6 import live, network, profile, store


@pytest.fixture
def drexel(tmp_path):
    inp = tmp_path / "Drexel_Campus.inp"
    shutil.copy(DATA / "drexel" / "Drexel_Campus.inp", inp)
    return live.Model(inp)


def test_geometry_round_trips_through_geopackage_binary():
    for g in (
        {"type": "Point", "coordinates": [-75.19, 39.95]},
        {"type": "LineString", "coordinates": [[0.0, 1.0], [2.0, 3.0], [4.5, 5.5]]},
        {"type": "Polygon", "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 0.0]]]},
    ):
        assert store.decode(store.encode(g)) == g


def test_build_writes_a_geopackage_beside_the_model(drexel):
    out = live.build(drexel)
    assert drexel.gpkg.name == "Drexel_Campus.swmm6.gpkg" and drexel.gpkg.is_file()
    assert store.count(drexel.gpkg, "nodes") == 115 and store.count(drexel.gpkg, "links") == 114
    assert store.meta(drexel.gpkg)["code"] == "EPSG:2272"
    assert "115 nodes" in out.messages[0]
    with sqlite3.connect(drexel.gpkg) as con:  # a real GeoPackage
        assert con.execute("PRAGMA application_id").fetchone()[0] == 0x47504B47
        assert {r[0] for r in con.execute("SELECT table_name FROM gpkg_contents")} >= {"nodes", "links", "subcatchments"}
    assert not live.needs_rebuild(drexel)


def test_a_run_puts_results_in_the_same_rows(drexel):
    live.build(drexel)
    out = live.run(drexel)
    assert out.has_results and drexel.out.is_file()
    nodes = {f["properties"]["name"]: f["properties"] for f in store.read_features(drexel.gpkg, "nodes")}
    assert len(nodes) == 115
    assert {"status", "peak_depth", "depth_maximum_hgl"} <= set(nodes["MH055"])
    assert nodes["MH055"]["status"] == "Flooding"
    assert store.count(drexel.gpkg, "node_steps") == 115 * 360
    assert not drexel.backup.exists(), "nothing was edited, so the .inp is left alone"


def test_an_edit_on_the_map_goes_into_the_inp_and_the_run(drexel):
    live.build(drexel)
    live.run(drexel)
    with sqlite3.connect(drexel.gpkg) as con:
        con.execute("UPDATE links SET xsect_geom1 = xsect_geom1 * 2 WHERE status = 'Over capacity'")
    out = live.run(drexel)
    assert any(m.startswith("Saved the edits") for m in out.messages)
    assert drexel.backup.is_file() and drexel.backup.read_text() != drexel.inp.read_text()
    links = [f["properties"] for f in store.read_features(drexel.gpkg, "links")]
    assert sum(1 for p in links if p["status"] == "Over capacity") < 22


def test_load_results_from_an_out(drexel, tmp_path):
    live.build(drexel)
    live.run(drexel)
    other = tmp_path / "copy.out"
    shutil.copy(drexel.out, other)
    out = live.load_results(drexel, other)
    assert out.steps == 360
    subs = [f["properties"] for f in store.read_features(drexel.gpkg, "subcatchments")]
    assert all(0 < (p["runoff_coeff"] or 0) <= 1.01 for p in subs)


def test_compare_with_a_scenario(drexel, tmp_path):
    live.build(drexel)
    live.run(drexel)
    before = tmp_path / "before.out"
    shutil.copy(drexel.out, before)
    with sqlite3.connect(drexel.gpkg) as con:
        con.execute("UPDATE links SET xsect_geom1 = xsect_geom1 * 2")
    live.run(drexel)
    res = live.compare(drexel, before, "Existing")
    assert res["counts"]["node"]["Fixed"] >= 1 and res["counts"]["node"]["New"] == 0
    node = next(f["properties"] for f in store.read_features(drexel.gpkg, "nodes") if f["properties"]["name"] == "MH055")
    assert node["cmp_change"] == "Fixed" and node["cmp_with"] == "Existing"


def test_trace_and_paths(drexel):
    live.build(drexel)
    net = network.Network.read(drexel.gpkg)
    down_nodes, down_links = net.trace(["MH055"], [], downstream=True)
    assert "OF1" in down_nodes and len(down_links) == 21
    up_nodes, _ = net.trace(["OF1"], [], downstream=False)
    assert len(up_nodes) == 115
    route = net.path("MH055", None)
    assert len(route) == 21 and net.links[route[-1]]["to_node"] == "OF1"
    assert len(net.path("OF1", "MH055")) == 21  # against the flow when no path runs with it


def test_check_finds_an_adverse_slope_and_an_orphan(drexel):
    live.build(drexel)
    with sqlite3.connect(drexel.gpkg) as con:
        a, b = con.execute("SELECT from_node, to_node FROM links WHERE name = 'C001'").fetchone()
        con.execute("UPDATE nodes SET invert_elev = invert_elev + 50 WHERE name = ?", (b,))
        con.execute("INSERT INTO nodes(name, type, invert_elev, max_depth) VALUES('LONELY', 'JUNCTION', 10, 5)")
    issues = network.Network.read(drexel.gpkg).check("US")
    kinds = {(i["element"], i["issue"]) for i in issues}
    assert ("C001", "Adverse slope") in kinds
    assert ("LONELY", "Orphan node") in kinds


def test_an_hgl_profile_page(drexel, tmp_path):
    live.build(drexel)
    live.run(drexel)
    net = network.Network.read(drexel.gpkg)
    route = net.path("MH055", None)
    data = profile.build(net, "MH055", route, drexel.out, "US", "Profile")
    assert [s["name"] for s in data["stations"]][:1] == ["MH055"] and data["stations"][-1]["name"] == "OF1"
    assert len(data["heads"]) == 360 and len(data["heads"][0]) == len(data["stations"])
    assert data["stations"][0]["peak_hgl"] == pytest.approx(data["stations"][0]["ground"], abs=0.05)  # it floods
    page = profile.write(data, tmp_path / "p.html").read_text(encoding="utf-8")
    assert "<svg" in page and "MH055" in page and "</script>" in page
