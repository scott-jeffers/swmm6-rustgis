"""Working out the coordinate system of a model that doesn't give one (swmm6/crs_detect.py).

The Drexel model is drawn in Pennsylvania South state plane feet (EPSG:2272) and doesn't say
so; its coordinates alone fall inside the areas of over a hundred coordinate systems."""

from __future__ import annotations

import json
import shutil

import pytest
from conftest import DATA, PLUGIN
from swmm6 import crs_detect, engine, layers

DREXEL = DATA / "drexel" / "Drexel_Campus.inp"


def detect(path):
    with engine.Model.open(path) as m:
        return crs_detect.detect(path, layers.model_points(m), {"FEET": "ft", "METERS": "m"}.get(m.map_units))


def copy(tmp_path, folder="Models", title=None, name="site.inp"):
    d = tmp_path / folder
    d.mkdir(parents=True, exist_ok=True)
    text = DREXEL.read_text(encoding="utf-8")
    if title is not None:
        head, rest = text.split("[OPTIONS]", 1)
        text = f"[TITLE]\n{title}\n\n[OPTIONS]{rest}"
    p = d / name
    p.write_text(text, encoding="utf-8")
    return p


def test_a_place_named_in_the_title():
    g = detect(DREXEL)  # "Drexel University campus (University City, Philadelphia)"
    assert g is not None and g.crs.to_epsg() == 2272
    assert "Philadelphia" in g.reason


def test_a_place_named_in_the_folder(tmp_path):
    p = copy(tmp_path, folder="Philadelphia_Projects", title="Campus storm sewers")
    g = detect(p)
    assert g is not None and g.crs.to_epsg() == 2272
    assert "folder" in g.reason


def test_ordinary_words_are_not_places(tmp_path):
    # "green roofs" isn't Green County, Wisconsin; "Storm:" starting a line isn't a place.
    p = copy(tmp_path, title="Storm: 2-yr. With green roofs and permeable pavement.")
    assert detect(p) is None


def test_gis_layers_beside_the_model(tmp_path):
    p = copy(tmp_path, title="A campus")
    gis = p.parent / "gis"
    gis.mkdir()
    parcels = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [-75.1917 + i * 1e-4, 39.9540 + i * 1e-4]}} for i in range(20)
        ],
    }
    (gis / "parcels.geojson").write_text(json.dumps(parcels), encoding="utf-8")
    g = detect(p)
    assert g is not None and g.crs.to_epsg() == 2272
    assert "GIS data" in g.reason


def test_a_project_file_naming_the_crs(tmp_path):
    p = copy(tmp_path, title="A campus")
    (p.parent / ".saturday-swmm.json").write_text('{"crs": "EPSG:2272"}', encoding="utf-8")
    g = detect(p)
    assert g is not None and g.crs.to_epsg() == 2272
    assert ".saturday-swmm.json" in g.reason


def test_a_project_file_naming_a_crs_that_doesnt_fit_is_ignored(tmp_path):
    p = copy(tmp_path, title="A campus")
    (p.parent / "project.json").write_text('{"crs": "EPSG:32618"}', encoding="utf-8")  # UTM 18N: metres
    assert detect(p) is None


def test_a_prj_beside_the_model(tmp_path):
    from pyproj import CRS

    p = copy(tmp_path, title="A campus")
    p.with_suffix(".prj").write_text(CRS.from_epsg(2272).to_wkt(), encoding="utf-8")
    g = detect(p)
    assert g is not None and g.crs.to_epsg() == 2272 and "site.prj" in g.reason


def test_nothing_to_go_on(tmp_path):
    assert detect(copy(tmp_path, title="A campus")) is None


def test_a_drawing_on_a_blank_canvas_is_left_alone():
    assert detect(DATA / "Example1.inp") is None


def test_longitudes_and_latitudes():
    g = crs_detect.detect(None, [(-75.19, 39.95), (-75.18, 39.96)], None)
    assert g is not None and g.crs.to_epsg() == 4326


def test_placement_uses_it_and_says_so():
    with engine.Model.open(DREXEL) as m:
        place = layers.placement(m, "", (0.0, 0.0), DREXEL)
        net = layers.read_network(m, place)
    assert place.guessed and place.code == "EPSG:2272" and "worked out" in place.description
    lon, lat = net.nodes[0]["geometry"]["coordinates"]
    assert -75.21 < lon < -75.17 and 39.94 < lat < 39.97


def test_a_crs_or_anchor_given_wins():
    with engine.Model.open(DREXEL) as m:
        given = layers.placement(m, "EPSG:3365", (0.0, 0.0), DREXEL)
        anchored = layers.placement(m, "", (-75.0, 40.0), DREXEL)
    assert given.code == "EPSG:3365" and not given.guessed
    assert anchored.local and not anchored.guessed


@pytest.mark.parametrize("name", ["demo"])
def test_a_model_with_its_own_crs_is_not_second_guessed(name):
    p = PLUGIN / "data" / "demo.inp"
    with engine.Model.open(p) as m:
        place = layers.placement(m, "", (0.0, 0.0), p)
    assert place.code == "EPSG:32618" and not place.guessed


def test_a_round_trip_through_a_worked_out_crs_keeps_coordinates(tmp_path):
    p = tmp_path / "Philadelphia" / "x.inp"
    p.parent.mkdir()
    shutil.copy(DREXEL, p)
    with engine.Model.open(p) as m:
        place = layers.placement(m, "", (0.0, 0.0), p)
        pts = layers.model_points(m)[:50]
    back = place.to_model(place.to_lonlat(pts))
    assert max(max(abs(a - c), abs(b - d)) for (a, b), (c, d) in zip(pts, back, strict=True)) < 1e-3


BLACKSBURG = {
    "type": "FeatureCollection",
    "features": [{"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [-80.41 + i * 1e-3, 37.22 + i * 1e-3]}} for i in range(20)],
}


def test_a_model_in_downloads_ignores_everything_else_there(tmp_path):
    # Downloads holds whatever was downloaded: GIS data of other places, .prj files of other
    # projects. Only files named after the model count there.
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    p = downloads / "Drexel_Campus.inp"
    shutil.copy(DREXEL, p)
    (downloads / "blacksburg.geojson").write_text(json.dumps(BLACKSBURG), encoding="utf-8")
    (downloads / "2D Nodes.prj").write_text('PROJCS["NAD_1983_StatePlane_Virginia_South_FIPS_4502_Feet"]', encoding="utf-8")
    for i in range(20):
        (downloads / f"data ({i}).json").write_text('{"crs": "EPSG:2284"}', encoding="utf-8")  # Virginia South (ftUS)
    g = detect(p)
    assert g is not None and g.crs.to_epsg() == 2272 and "Philadelphia" in g.reason


def test_gis_data_of_somewhere_else_doesnt_overrule_the_title(tmp_path):
    p = copy(tmp_path, title="Drexel University campus (University City, Philadelphia)")
    (p.parent / "blacksburg.geojson").write_text(json.dumps(BLACKSBURG), encoding="utf-8")
    g = detect(p)
    assert g is not None and g.crs.to_epsg() == 2272
