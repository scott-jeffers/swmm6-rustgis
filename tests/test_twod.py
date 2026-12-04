"""2D surfaces, the .inp editor, charts and the model explorer.

The 2D model is tests/data/tiny2d: a 200 m square mesh of 800 triangles on a slope with a bowl
in it, rained on for half an hour, in UTM 32N (EPSG:25832). It runs in under a second.
"""

from __future__ import annotations

import shutil
import struct
from datetime import datetime, timedelta

import numpy as np
import pytest
from conftest import DATA
from fake_rustgis import call_plugin
from swmm6 import charts, inpfile, live, store, twod

TINY = DATA / "tiny2d"


@pytest.fixture
def tiny(tmp_path):
    for f in ("tiny.inp", "tiny.2dm"):
        shutil.copy(TINY / f, tmp_path / f)
    return live.Model(tmp_path / "tiny.inp")


def test_finds_the_mesh_and_reads_it():
    f = twod.files(TINY / "tiny.inp")
    assert f is not None and f.mesh.name == "tiny.2dm" and f.results.name == "tiny.2d.h5"
    mesh = twod.read_mesh(f.mesh)
    assert mesh.n_cells == 800 and len(mesh.xyz) == 441
    assert mesh.vertex_nodes == {220: "J1"}
    assert np.allclose(mesh.areas(), 50.0)
    assert twod.files(DATA / "Example1.inp") is None


def test_a_run_maps_the_2d_surface(tiny):
    live.build(tiny)
    out = live.run(tiny)
    assert any(m.startswith("2D surface: 800 triangles") for m in out.messages), out.messages
    tables = store.tables(tiny.gpkg)
    assert {"flood_max", "flood_steps", "velocity_steps"} <= set(tables)
    cells = [f["properties"] for f in store.read_features(tiny.gpkg, "flood_max")]
    assert cells and max(c["max_depth"] for c in cells) > 0.1  # the bowl ponds
    deepest = max(cells, key=lambda c: c["max_depth"])
    assert deepest["max_wse"] == pytest.approx(deepest["bed"] + deepest["max_depth"], abs=0.05)
    assert deepest["hazard"] in {name for _, _, name, _ in twod.HAZARD_CLASSES}
    steps = store.read_features(tiny.gpkg, "flood_steps")
    assert steps and steps[0]["geometry"]["type"] == "MultiPolygon"
    meta = store.meta(tiny.gpkg)
    assert set(meta["twod_rasters"]) >= {"terrain", "max_depth", "max_wse", "max_velocity", "hazard"}


def test_the_rasters_are_geotiffs_in_the_models_crs(tiny):
    live.build(tiny)
    live.run(tiny)
    path = tiny.inp.with_name("tiny 2D") / "terrain.tif"
    b = path.read_bytes()
    assert b[:4] == b"II*\0"
    # Find the GeoKey directory (tag 34735) and check it names EPSG:25832.
    ifd = struct.unpack_from("<I", b, 4)[0]
    n = struct.unpack_from("<H", b, ifd)[0]
    tags = {}
    for k in range(n):
        tag, typ, count, val = struct.unpack_from("<HHII", b, ifd + 2 + 12 * k)
        tags[tag] = (typ, count, val)
    typ, count, off = tags[34735]
    keys = struct.unpack_from(f"<{count}H", b, off)
    assert 3072 in keys and keys[keys.index(3072) + 3] == 25832
    assert tags[256][2] > 10 and tags[257][2] > 10  # width and height


def test_a_second_run_reuses_nothing_stale(tiny):
    live.build(tiny)
    live.run(tiny)
    first = store.meta(tiny.gpkg)["twod_from"]
    assert live.build_2d(tiny)  # unchanged results: the messages kept from the last mapping
    assert store.meta(tiny.gpkg)["twod_from"] == first


# -- the .inp editor -----------------------------------------------------------------


def test_the_inp_reads_and_writes_back_unchanged():
    for p in (DATA / "Example1.inp", DATA / "drexel" / "Drexel_Campus.inp", TINY / "tiny.inp"):
        f = inpfile.Inp.read(p)
        assert f.text().replace("\r\n", "\n") == p.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_editing_an_option_a_time_series_and_adding_one():
    f = inpfile.Inp.read(TINY / "tiny.inp")
    step = next(o for o in f.objects("OPTIONS") if o.name == "REPORT_STEP")
    f.set_values(step, {"Option": "REPORT_STEP", "Value": "00:10:00"})
    ts = f.objects("TIMESERIES")[0]
    assert f.values(ts)["Data"] == "0:00 60 ; 0:30 60 ; 0:35 0 ; 1:00 0"
    f.set_values(ts, {"Name": "TS1", "Data": "0:00 30 ; 0:45 30 ; 0:50 0"})
    f.add("TIMESERIES", {"Name": "TS2", "Data": "0:00 1 ; 1:00 1"})
    g = inpfile.Inp(f.text())
    assert next(o for o in g.objects("OPTIONS") if o.name == "REPORT_STEP") and "REPORT_STEP" in g.text() and "00:10:00" in g.text()
    assert [o.name for o in g.objects("TIMESERIES")] == ["TS1", "TS2"]
    assert g.values(g.objects("TIMESERIES")[0])["Data"] == "0:00 30 ; 0:45 30 ; 0:50 0"
    g.remove(g.objects("TIMESERIES")[1])
    assert [o.name for o in inpfile.Inp(g.text()).objects("TIMESERIES")] == ["TS1"]


def test_controls_are_one_object_per_rule():
    text = "[CONTROLS]\nRULE R1\nIF NODE J1 DEPTH > 1\nTHEN PUMP P1 STATUS = ON\n\nRULE R2\nIF NODE J1 DEPTH < 0.2\nTHEN PUMP P1 STATUS = OFF\n"
    f = inpfile.Inp(text)
    assert [o.name for o in f.objects("CONTROLS")] == ["R1", "R2"]
    assert f.values(f.objects("CONTROLS")[1])["Rule"] == "RULE R2 | IF NODE J1 DEPTH < 0.2 | THEN PUMP P1 STATUS = OFF"


# -- charts ----------------------------------------------------------------------------


def test_goodness_of_fit():
    t0 = datetime(2024, 1, 1)
    times = [t0 + timedelta(minutes=5 * k) for k in range(100)]
    sim = np.sin(np.linspace(0, 3, 100)) + 1
    perfect = charts.fit(times, sim, [(t, float(v)) for t, v in zip(times, sim, strict=True)])
    assert perfect["NSE"] == pytest.approx(1.0) and perfect["KGE"] == pytest.approx(1.0) and perfect["PBIAS"] == pytest.approx(0.0, abs=1e-9)
    biased = charts.fit(times, sim * 1.2, [(t, float(v)) for t, v in zip(times, sim, strict=True)])
    assert biased["PBIAS"] == pytest.approx(20.0) and biased["NSE"] < 1


def test_reading_observed_data(tmp_path):
    p = tmp_path / "obs.csv"
    p.write_text("datetime,J1,C1\n2024-01-01 00:05,0.1,0.02\n2024-01-01 00:10,0.3,0.05\n", encoding="utf-8")
    data = charts.read_observed(p)
    assert set(data) == {"J1", "C1"} and data["J1"][1] == (datetime(2024, 1, 1, 0, 10), 0.3)
    q = tmp_path / "cal.dat"
    q.write_text("J1\n01/01/2024 00:05 0.1\n01/01/2024 00:10 0.2\n", encoding="utf-8")
    assert charts.read_observed(q)["J1"][0][1] == 0.1


# -- the model explorer, through the plugin ----------------------------------------------


def test_the_explorer_tree_and_editing_an_option(tiny):
    call_plugin({"kind": "command", "id": "add-model", "params": {"path": str(tiny.inp)}})
    answer, _ = call_plugin({"kind": "command", "id": "explorer-state", "params": {"model": str(tiny.inp)}})
    tree = answer["panel"]["items"]["objects"]["nodes"]
    labels = [n["label"] for n in tree]
    assert labels[:1] == ["Options"] and "Time series" in labels and "2D surface" in labels
    answer, _ = call_plugin({"kind": "command", "id": "explorer-choose", "params": {"model": str(tiny.inp), "panel": {"objects": "s|OPTIONS"}}})
    fields = {f["id"]: f for f in answer["panel"]["items"]["props"]["fields"]}
    assert fields["flow_routing"]["kind"] == "select" and fields["flow_routing"]["default"] == "DYNWAVE"
    form = {k: f["default"] for k, f in fields.items()}
    form["report_step"] = "00:10:00"
    answer, calls = call_plugin(
        {"kind": "command", "id": "explorer-save", "params": {"model": str(tiny.inp), "panel": {"objects": "s|OPTIONS", "props": form}}}
    )
    assert "REPORT_STEP = 00:10:00" in answer["report"]
    assert "00:10:00" in tiny.inp.read_text(encoding="utf-8") and tiny.backup.is_file()


def test_the_explorer_refuses_what_the_engine_refuses(tiny):
    call_plugin({"kind": "command", "id": "add-model", "params": {"path": str(tiny.inp)}})
    answer, _ = call_plugin({"kind": "command", "id": "explorer-choose", "params": {"model": str(tiny.inp), "panel": {"objects": "o|CONDUITS|C1"}}})
    assert any(f["label"] == "length" for f in answer["panel"]["items"]["props"]["fields"])  # on the map: its layer's fields
    before = tiny.inp.read_text(encoding="utf-8")
    from fake_rustgis import PluginCallError

    answer, _ = call_plugin({"kind": "command", "id": "explorer-choose", "params": {"model": str(tiny.inp), "panel": {"objects": "s|OPTIONS"}}})
    form = {f["id"]: f["default"] for f in answer["panel"]["items"]["props"]["fields"]}
    form["flow_routing"] = "BANANA"
    with pytest.raises(PluginCallError, match="doesn't accept that: ERROR 205"):
        call_plugin({"kind": "command", "id": "explorer-save", "params": {"model": str(tiny.inp), "panel": {"objects": "s|OPTIONS", "props": form}}})
    assert tiny.inp.read_text(encoding="utf-8") == before


def test_a_compact_copy_of_the_results_maps_the_same(tiny):
    live.build(tiny)
    live.run(tiny)
    f = twod.files(tiny.inp)
    mesh = twod.read_mesh(f.mesh)
    full = twod.read_results(f.results, mesh)
    compact = twod.compact_path(f.results)
    twod.write_compact(full, compact)
    f.results.unlink()
    assert twod.files(tiny.inp).results == compact
    small = twod.read_results(compact, mesh)
    a, b = full.maxima(), small.maxima()
    assert np.allclose(a["max_depth"], b["max_depth"], atol=1e-4)
    assert np.array_equal(a["first_wet"], b["first_wet"]) and np.array_equal(a["wet_steps"], b["wet_steps"])
    assert small.times == full.times and small.balance == full.balance
    # Opened afresh (a downloaded example): the 1D results and the 2D surface, without a run.
    tiny.gpkg.unlink()
    out = live.build(tiny)
    assert any(m.startswith("2D surface: 800 triangles") for m in out.messages), out.messages
    assert "flood_max" in store.tables(tiny.gpkg)


def test_reopening_picks_up_results_made_since(tiny, tmp_path):
    # Opened before it had results (as an example downloaded by an earlier version was).
    live.build(tiny)
    other = tmp_path / "elsewhere"
    other.mkdir()
    for f in ("tiny.inp", "tiny.2dm"):
        shutil.copy(TINY / f, other / f)
    elsewhere = live.Model(other / "tiny.inp")
    live.build(elsewhere)
    live.run(elsewhere)
    for f in ("tiny.out", "tiny.2d.h5"):
        shutil.copy(other / f, tiny.inp.parent / f)
    assert live.newer_results(tiny)
    answer, _ = call_plugin({"kind": "command", "id": "add-model", "params": {"path": str(tiny.inp)}})
    assert "Results from tiny.out" in answer["report"] and "2D surface: 800 triangles" in answer["report"]
    assert not live.newer_results(tiny) and "flood_max" in store.tables(tiny.gpkg)
