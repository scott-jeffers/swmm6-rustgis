"""Running models and mapping their results."""

from __future__ import annotations

import pytest
from swmm6 import engine, layers, results


def run(path, out=True):
    rpt = path.with_suffix(".rpt")
    outf = path.with_suffix(".out") if out else ""
    with engine.Model.open(path, rpt, outf) as m:
        outcome = m.run()
        net = layers.read_network(m, layers.placement(m, "", (0, 0)))
        guide, system_rows = results.attach(m, net)
        summary = results.run_summary(m, outcome, net, system_rows, "test", "test")
        totals = m.mass_balance()
        sub_runoff = sum(s.stats.runoff_vol for s in m.elements("subcatchment"))
        m.finish()
    return net, summary, totals, sub_runoff, outcome


def test_demo_floods_where_it_should(model):
    net, summary, *_ = run(model("demo"))
    assert net.index["node"]["J4"]["status"] == "Flooding"
    assert net.index["link"]["C4"]["status"] == "Over capacity"
    assert net.index["node"]["OF1"]["status"] == "OK"
    findings = {r["item"]: r["value"] for r in summary if r["group"] == "Findings"}
    assert findings["Most flood volume at"] == "J4"


@pytest.mark.parametrize("name", ["demo", "example1", "site_drainage"])
def test_continuity_is_small(model, name):
    _, summary, *_ = run(model(name))
    c = {r["item"]: r["value"] for r in summary if r["group"] == "Continuity"}
    assert abs(c["Runoff continuity error"]) < 2.0
    assert abs(c["Flow routing continuity error"]) < 2.0


@pytest.mark.parametrize("name", ["demo", "example1"])
def test_mass_balance_totals_are_in_model_units(model, name):
    # The engine gives these totals in cubic feet whatever the unit system; the plugin
    # converts them. The subcatchments' runoff volumes are in model units: they must agree.
    _, _, totals, sub_runoff, _ = run(model(name))
    assert totals["Routing wet weather"] == pytest.approx(sub_runoff, rel=0.02)


def test_result_fields(model):
    net, *_ = run(model("demo"))
    j4 = net.index["node"]["J4"]
    for f in ("depth_maximum_depth", "depth_maximum_hgl", "flood_hours_flooded", "flood_total_flood_volume", "inflow_maximum_total_inflow"):
        assert isinstance(j4[f], float), f
    # Times of occurrence are date-times.
    assert j4["depth_time_of_max_occurrence"].startswith("2026-06-01 ")
    c4 = net.index["link"]["C4"]
    assert c4["max_full_flow"] > 1.0 and c4["flow_maximum_flow"] > 0


def test_system_series(model):
    path = model("demo")
    run(path)
    rows = results.system_series_rows(str(path.with_suffix(".out")))
    assert len(rows) == 72  # 6 hours at 5 minutes
    assert max(r["rainfall"] for r in rows) == pytest.approx(110, rel=0.01)
    assert max(r["flooding"] for r in rows) > 0


def test_element_series_picks_the_largest_peaks(model):
    path = model("demo")
    run(path)
    rows, names = results.element_series_rows(str(path.with_suffix(".out")), "link", [], "flow")
    assert len(names) == 5 and len(rows) == 72
    rows, names = results.element_series_rows(str(path.with_suffix(".out")), "node", ["J4", "J2"], "depth")
    assert names == ["J4", "J2"] and set(rows[0]) == {"time", "J4", "J2"}


def test_element_series_errors(model):
    path = model("demo")
    run(path)
    with pytest.raises(ValueError, match="choose one of"):
        results.element_series_rows(str(path.with_suffix(".out")), "node", [], "no_such_variable")
    with pytest.raises(ValueError, match="No node named"):
        results.element_series_rows(str(path.with_suffix(".out")), "node", ["NOPE"], "depth")


def test_snapshot_at_the_peak(model):
    path = model("demo")
    run(path)
    when, values, i = results.snapshot(str(path.with_suffix(".out")), "peak")
    assert when.startswith("2026-06-01 00:")
    assert values["node"]["J4"]["depth"] > 1.0
    when2, _, i2 = results.snapshot(str(path.with_suffix(".out")), "2026-06-01 03:00")
    assert when2 == "2026-06-01 03:00:00"
    with pytest.raises(ValueError):
        results.snapshot(str(path.with_suffix(".out")), "tomorrow-ish")
