"""Calibration and design sizing, through the plugin's background searches."""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest
from fake_rustgis import call_plugin
from swmm6 import design, engine, inptext, live, sets

DATA = Path(__file__).resolve().parent / "data"
DEMO = Path(__file__).resolve().parent.parent / "plugin" / "data" / "demo.inp"


@pytest.fixture
def drexel(tmp_path):
    inp = tmp_path / "Drexel_Campus.inp"
    shutil.copy(DATA / "drexel" / "Drexel_Campus.inp", inp)
    m = live.Model(inp)
    live.build(m)
    return m


def run(cmd, model, **params):
    return call_plugin({"kind": "command", "id": cmd, "params": {"model": str(model.inp), "wait": 110, **params}})[0]


def test_calibration_finds_the_width_that_made_the_observations(drexel, tmp_path, monkeypatch):
    monkeypatch.setenv("SWMM6_NO_DIALOG", "1")
    truth = tmp_path / "truth.inp"
    shutil.copy(drexel.inp, truth)
    sets.group_edit(truth, "subcatchments", None, "width", "Multiply by", 1.6, backup=False)
    out = design.run_copy(truth, tmp_path / "t", "truth")
    with engine.results(out) as r:
        times = engine.result_times(r)
        q = engine.series(r, "link", "C114", "flow")
    csv = tmp_path / "observed.csv"
    csv.write_text("datetime,C114\n" + "".join(f"{t:%Y-%m-%d %H:%M},{v:.6f}\n" for t, v in zip(times, q, strict=True)), encoding="utf-8")
    answer = run("calibrate", drexel, observed=str(csv), p1="width", p1_kind="Subcatchments", p1_range="0.5-2.5", runs=25, apply=True)
    assert answer["state"] == "done" and answer["after"] > answer["before"] and answer["after"] > 0.98
    assert answer["best"][0] == pytest.approx(1.6, rel=0.12)
    assert Path(answer["path"]).is_file() and drexel.backup.is_file()
    assert not list(tmp_path.glob(".Drexel_Campus.design-*"))  # trials cleaned up


def test_size_pipes_until_nothing_floods(drexel, monkeypatch):
    monkeypatch.setenv("SWMM6_NO_DIALOG", "1")
    sets.group_edit(drexel.inp, "gages", None, "scale_factor", "Multiply by", 1.6, backup=False)
    live.build(drexel)
    before = inptext.Doc.read(drexel.inp)
    answer = run("size-pipes", drexel, target=0.9, runs=25, apply=True)
    assert answer["state"] == "done" and answer["changed"] > 0 and not answer["still_failing"]
    after = inptext.Doc.read(drexel.inp)
    n, d = next(iter(answer["sizes"].items()))
    assert float(after.first("XSECTIONS", n)[2]) == pytest.approx(d)
    assert d > float(before.first("XSECTIONS", n)[2])
    out = design.run_copy(drexel.inp, drexel.inp.with_name("check"), "x")
    with engine.results(out) as r:
        _, fl = engine.all_series(r, "node", "overflow")
    assert float(np.nan_to_num(np.asarray(fl)).max()) < 1e-6


def test_size_pond_for_its_freeboard(tmp_path, monkeypatch):
    monkeypatch.setenv("SWMM6_NO_DIALOG", "1")
    inp = tmp_path / "demo.inp"
    shutil.copy(DEMO, inp)
    m = live.Model(inp)
    live.build(m)
    work = tmp_path / ".demo.design"
    as_is = design.size_pond(inp, work, "POND", 0.01)
    peak = [d for f, d in as_is.tried if f == 1.0][0]
    assert as_is.met and as_is.factor <= 1.0
    freeboard = 3.0 - 0.7 * peak  # needs a bigger pond
    r = design.size_pond(inp, work, "POND", freeboard)
    assert r.met and r.factor > 1 and r.peak_depth <= 3.0 - freeboard + 1e-6
    answer = run("size-pond", m, node="POND", freeboard=freeboard, apply=True)
    assert answer["met"] and float(inptext.Doc.read(inp).first("STORAGE", "POND")[7]) == pytest.approx(1800 * answer["factor"], rel=1e-3)
