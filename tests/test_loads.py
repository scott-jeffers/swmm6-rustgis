"""Loads: dry-weather flow allocation and RDII by RTK."""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fake_rustgis import call_plugin
from swmm6 import engine, inptext, live, loads, store

DATA = Path(__file__).resolve().parent / "data"


@pytest.fixture
def drexel(tmp_path):
    inp = tmp_path / "Drexel_Campus.inp"
    shutil.copy(DATA / "drexel" / "Drexel_Campus.inp", inp)
    m = live.Model(inp)
    live.build(m)
    live.run(m)
    return m


def test_allocation_nearest_and_inside():
    from shapely.geometry import Point, box

    nodes = {"A": (0, 0), "B": (100, 0), "C": (50, 50)}
    al = loads.allocate([(Point(10, 1), 2.0), (Point(90, 0), 3.0), (Point(500, 500), 1.0)], nodes, max_distance=100)
    assert al.loads == {"A": 2.0, "B": 3.0} and al.unassigned == 1
    al = loads.allocate([(box(-10, -10, 110, 10), 6.0), (box(40, 40, 45, 45), 1.0)], nodes, "inside")
    assert al.loads == pytest.approx({"A": 3.0, "B": 3.0, "C": 1.0}) and al.inside == 1 and al.nearest == 1


def test_per_capita_rates_in_model_units():
    assert loads.per_capita_to_model(100, 1e4, True, "MGD") == pytest.approx(1.0, rel=1e-3)
    assert loads.per_capita_to_model(380, 1000, False, "LPS") == pytest.approx(380 * 1000 / 86400, rel=1e-3)


def test_rtk_recovers_known_unit_hydrographs():
    dt = 0.25
    rain = np.zeros(400)
    rain[20:28] = 0.1  # in each 15 minutes
    rain[200:204] = 0.2
    per_depth = 50 * 1.0083
    true = np.zeros_like(rain)
    for r, t, k in zip((0.02, 0.03, 0.015), (1.0, 4.0, 12.0), loads.K_FIXED, strict=True):
        true += r * loads._basis(rain, t, k, dt) * per_depth / dt
    fit = loads.fit_rtk(rain, true, dt, per_depth)
    assert fit.r == pytest.approx((0.02, 0.03, 0.015), abs=2e-3) and fit.t == (1.0, 4.0, 12.0)
    assert fit.nse > 0.99 and fit.total_r == pytest.approx(0.065, abs=2e-3)


def test_dry_weather_from_the_dry_days():
    t0 = datetime(2024, 6, 3)
    times = [t0 + timedelta(hours=h) for h in range(24 * 6)]
    base = np.array([1 + 0.5 * np.sin(2 * np.pi * t.hour / 24) for t in times])
    rain = np.zeros(len(times))
    rain[100] = 1.0
    wet = base.copy()
    wet[100:110] += 2
    dwf = loads.dry_weather_pattern(times, wet, rain)
    assert np.allclose(dwf[100:110], base[100:110], atol=1e-6)


def test_allocate_dry_weather_flow_onto_the_model(drexel):
    nodes = store.read_features(drexel.gpkg, "nodes")
    junctions = [f for f in nodes if str(f["properties"].get("type", "")).upper() == "JUNCTION"][:5]
    feats = [{"type": "Feature", "geometry": f["geometry"], "properties": {"pop": 1000}} for f in junctions]
    answers = {"host.features": {"type": "FeatureCollection", "features": feats}}
    answer, _ = call_plugin({"kind": "command", "id": "allocate-dwf", "params": {"model": str(drexel.inp), "layer": "Buildings", "field": "pop"}}, answers)
    assert answer["nodes"] == 5 and answer["total"] == pytest.approx(5 * 1000 * 100 / 646316.88, rel=1e-3)
    d = inptext.Doc.read(drexel.inp)
    rows = list(d.rows("DWF"))
    assert len(rows) == 5 and rows[0][3].strip('"') == loads.DIURNAL_NAME and d.first("PATTERNS", loads.DIURNAL_NAME)
    with engine.Model.open(drexel.inp) as m:
        assert not m.errors


def test_fit_rdii_at_a_monitor_and_write_it(drexel, tmp_path, monkeypatch):
    monkeypatch.setenv("SWMM6_NO_DIALOG", "1")
    node = "MH055"
    with engine.results(drexel.out) as r:
        times = engine.result_times(r)
        flow = np.asarray(engine.series(r, "node", node, "total_inflow"), dtype=float)
        rain = np.asarray(engine.series(r, "system", None, "rainfall"), dtype=float)
    dt = (times[1] - times[0]).total_seconds() / 3600
    area = 30.0
    rtk = zip((0.03, 0.02, 0.01), (1.0, 4.0, 12.0), loads.K_FIXED, strict=True)
    rdii = sum(rr * loads._basis(rain * dt, t, k, dt) * area * 1.0083 / dt for rr, t, k in rtk)
    csv = tmp_path / "monitor.csv"
    csv.write_text("datetime," + node + "\n" + "".join(f"{t:%Y-%m-%d %H:%M},{q:.6f}\n" for t, q in zip(times, flow + rdii, strict=True)), encoding="utf-8")
    params = {"model": str(drexel.inp), "node": node, "observed": str(csv), "area": area, "dwf": "The model's run"}
    answer, _ = call_plugin({"kind": "command", "id": "rdii-fit", "params": params})
    assert answer["nse"] > 0.95 and sum(answer["r"]) == pytest.approx(0.06, abs=0.01)
    d = inptext.Doc.read(drexel.inp)
    assert d.first("RDII", node)[1] == f"RTK_{node}" and len([r for r in d.rows("HYDROGRAPHS") if r[0] == f"RTK_{node}"]) == 4
    with engine.Model.open(drexel.inp) as m:
        assert not m.errors
