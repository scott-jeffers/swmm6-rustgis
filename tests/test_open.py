"""Opening models as layers."""

from __future__ import annotations

import pytest
from swmm6 import engine, layers


def network(path, crs="", anchor=(0.0, 0.0)):
    with engine.Model.open(path) as m:
        place = layers.placement(m, crs, anchor)
        return m.count("node"), m.count("link"), m.count("subcatchment"), layers.read_network(m, place), place


@pytest.mark.parametrize("name", ["demo", "example1", "site_drainage"])
def test_every_element_is_a_feature(model, name):
    n, l_, s, net, _ = network(model(name))
    assert len(net.nodes) + net.unplaced.get("nodes", 0) == n
    assert len(net.links) + net.unplaced.get("links", 0) == l_
    assert len(net.subcatchments) + net.unplaced.get("subcatchments", 0) == s
    for f in net.nodes:
        assert f["geometry"]["type"] == "Point"
        lon, lat = f["geometry"]["coordinates"]
        assert -180 <= lon <= 180 and -90 <= lat <= 90
    for f in net.links:
        assert f["geometry"]["type"] == "LineString" and len(f["geometry"]["coordinates"]) >= 2
    for f in net.subcatchments:
        ring = f["geometry"]["coordinates"][0]
        assert ring[0] == ring[-1] and len(ring) >= 4


def test_the_demo_lands_where_its_crs_says(model):
    _, _, _, net, place = network(model("demo"))
    assert not place.local and "32618" in place.description
    for f in net.nodes:
        lon, lat = f["geometry"]["coordinates"]
        assert -75.01 < lon < -74.99 and 40.64 < lat < 40.66


def test_a_model_without_a_crs_is_placed_at_the_anchor(model):
    _, _, _, net, place = network(model("example1"), anchor=(-80.0, 35.0))
    assert place.local
    lons = [f["geometry"]["coordinates"][0] for f in net.nodes]
    lats = [f["geometry"]["coordinates"][1] for f in net.nodes]
    assert abs((min(lons) + max(lons)) / 2 + 80.0) < 0.01
    assert abs((min(lats) + max(lats)) / 2 - 35.0) < 0.01


def test_the_middle_of_a_model_in_feet_lands_on_the_anchor():
    # State-plane-sized coordinates in feet, no CRS: the middle must land on the anchor exactly.
    from swmm6.geo import Placement

    place = Placement.build("", "", "FEET", "US", (2685888.0, 237999.0), (-75.19, 39.956))
    lon, lat = place.to_lonlat([(2685888.0, 237999.0)])[0]
    assert lon == pytest.approx(-75.19, abs=1e-9) and lat == pytest.approx(39.956, abs=1e-9)
    # 1000 ft east is about 305 m east.
    lon2, _ = place.to_lonlat([(2686888.0, 237999.0)])[0]
    assert (lon2 - lon) * 111320 * 0.7663 == pytest.approx(304.8, rel=0.01)
    assert place.to_model([[lon, lat]])[0] == pytest.approx((2685888.0, 237999.0), abs=1e-6)


def test_a_crs_given_wins(model):
    _, _, _, net, place = network(model("example1"), crs="EPSG:2272")
    assert not place.local and "2272" in place.description


def test_a_bad_crs_says_so(model):
    with pytest.raises(ValueError, match="EPSG code"):
        network(model("example1"), crs="not a crs")


def test_link_lines_run_from_node_to_node(model):
    _, _, _, net, _ = network(model("demo"))
    nodes = {f["properties"]["name"]: f["geometry"]["coordinates"] for f in net.nodes}
    for f in net.links:
        p = f["properties"]
        line = f["geometry"]["coordinates"]
        assert line[0] == nodes[p["from_node"]] and line[-1] == nodes[p["to_node"]]
        # No repeated end points (engine versions differ on whether vertices include them).
        assert line[0] != line[1] and line[-1] != line[-2]


def test_attributes_are_read(model):
    _, _, _, net, _ = network(model("demo"))
    j4 = net.index["node"]["J4"]
    assert j4["type"] == "JUNCTION" and j4["invert_elev"] == pytest.approx(48.9) and j4["max_depth"] == pytest.approx(2.0)
    c4 = net.index["link"]["C4"]
    assert c4["xsect_shape"] == "CIRCULAR" and c4["xsect_geom1"] == pytest.approx(0.6) and c4["length"] == pytest.approx(120)
    w1 = net.index["link"]["W1"]
    assert w1["type"] == "WEIR" and w1["weir_crest_height"] == pytest.approx(0.6)
    assert "weir_crest_height" not in c4
    s1 = net.index["subcatchment"]["S1"]
    assert s1["outlet"] == "J1" and s1["outlet_kind"] == "node" and s1["gage"] == "RG1"
    assert s1["area"] == pytest.approx(2.4) and s1["imperv_pct"] == pytest.approx(65)


def test_outlets_and_gages(model):
    _, _, _, net, _ = network(model("demo"))
    assert len(net.outlets) == 6
    assert len(net.gages) == 1


def test_field_guide_covers_every_field(model):
    with engine.Model.open(model("demo")) as m:
        guide = layers.field_guide(m)
        net = layers.read_network(m, layers.placement(m, "", (0, 0)))
    documented = {(r["layer"], r["field"]) for r in guide}
    for layer, feats in (("Nodes", net.nodes), ("Links", net.links), ("Subcatchments", net.subcatchments)):
        for f in feats:
            for k in f["properties"]:
                assert (layer, k) in documented, f"{layer}.{k} isn't in the field guide"


def test_a_missing_file_says_so(tmp_path):
    with pytest.raises(FileNotFoundError):
        engine.Model.open(tmp_path / "nope.inp")
