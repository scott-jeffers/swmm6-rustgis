"""Model building: a model from GIS features, connectivity fixes, and terrain."""

from __future__ import annotations

import numpy as np
import pytest
from swmm6 import build, engine, fixes, geotiff, inptext, terrain


def pt(x, y, **p):
    return {"geometry": {"type": "Point", "coordinates": [x, y]}, "properties": p}


def ln(pts, **p):
    return {"geometry": {"type": "LineString", "coordinates": pts}, "properties": p}


def square(x, y, w, **p):
    return {"geometry": {"type": "Polygon", "coordinates": [[[x, y], [x + w, y], [x + w, y + w], [x, y + w], [x, y]]]}, "properties": p}


RECIPE = dict(
    unit_system="SI",
    node_id="MH",
    node_rim="RIM",
    link_id="ID",
    link_diameter="DIA",
    diameter_units="millimetres",
    link_up_invert="UI",
    link_down_invert="DI",
    sub_id="SID",
    sub_outlet="OUT",
    snap=1.0,
    crs="EPSG:32618",
    map_units="Meters",
)


def built(tmp_path, nodes, links, subs=(), outfalls=None, **kw):
    r = build.Recipe(**{**RECIPE, **kw})
    b = build.build(list(nodes), list(links), list(subs), r, "test", outfalls)
    p = tmp_path / "t.inp"
    p.write_text(b.text, encoding="utf-8")
    return b, p


def test_a_model_from_gis_features_runs(tmp_path):
    nodes = [pt(0, 0, MH="A", RIM=105), pt(100, 0, MH="B", RIM=104), pt(200, 0, MH="C", RIM=103)]
    links = [
        ln([[0.3, 0], [50, 1], [100, 0]], ID="P1", DIA=300, UI=101, DI=100.5),
        ln([[200, 0], [100.2, 0.1]], ID="P2", DIA=375, UI=99.5, DI=100.2),  # drawn uphill
        ln([[200, 0], [300, 0]], ID="P3", DIA=450),  # ends on no node
    ]
    subs = [square(-50, 10, 40, SID="S1"), square(110, 10, 60, SID="S2", OUT="C")]
    b, p = built(tmp_path, nodes, links, subs)
    assert (b.nodes, b.conduits, b.subcatchments) == (4, 3, 2)
    assert any("Added 1 junctions" in n for n in b.notes) and any("Turned 1 conduits" in n for n in b.notes)
    d = inptext.Doc.read(p)
    assert d.links()["P2"][1:] == ("B", "C")  # turned to run downhill
    assert [r[0] for r in d.rows("OUTFALLS")] == ["J4"]
    assert d.first("SUBCATCHMENTS", "S2")[2] == "C" and d.first("SUBCATCHMENTS", "S1")[2] == "A"
    assert float(d.first("XSECTIONS", "P1")[2]) == pytest.approx(0.3)
    assert float(d.first("CONDUITS", "P1")[6]) == pytest.approx(0.3)  # 100.5 over B's 100.2
    with engine.Model.open(p, p.with_suffix(".rpt"), p.with_suffix(".out")) as m:
        assert not m.errors
        m.run()
        m.finish()


def test_the_design_storm_is_the_depth_asked():
    rows = build.storm(50.0)
    assert rows[0] == ("0:00", 0.0) and rows[-1] == ("24:00", 50.0)
    assert rows[24][1] == pytest.approx(0.663 * 50, rel=1e-3)  # noon


def test_outfalls_from_their_own_layer(tmp_path):
    nodes = [pt(0, 0, MH="A", RIM=10), pt(50, 0, MH="B", RIM=9)]
    links = [ln([[0, 0], [50, 0]], ID="P1"), ln([[50, 0], [80, 0]], ID="P2")]
    b, p = built(tmp_path, nodes, links, outfalls=[pt(80.4, 0, OID="OF1"), pt(500, 500, OID="OF2")], outfall_id="OID")
    d = inptext.Doc.read(p)
    assert {r[0] for r in d.rows("OUTFALLS")} == {"OF1", "OF2"}
    assert d.links()["P2"][2] == "OF1"


def _doc(text_rows):
    return inptext.Doc("\n".join(text_rows) + "\n")


NET = [
    "[OUTFALLS]",
    "OUT 0 FREE * NO",
    "[JUNCTIONS]",
    "A 3 5 0 0 0",
    "B 2 5 0 0 0",
    "B2 2 5 0 0 0",
    "M 1 5 0 0 0",
    "ORPH 1 5 0 0 0",
    "[CONDUITS]",
    "C1 A B 100 0.013 0 0 0 0",  # drawn against the flow (B is a branch end draining to A)
    "C2 B2 M 100 0.013 0 0 0 0",
    "C3 M OUT 100 0.013 0 0 0 0",
    "C4 A M 200 0.013 0 0 0 0",
    "[XSECTIONS]",
    "C1 CIRCULAR 1 0 0 0 1",
    "C2 CIRCULAR 1 0 0 0 1",
    "C3 CIRCULAR 1 0 0 0 1",
    "C4 CIRCULAR 1 0 0 0 1",
    "[COORDINATES]",
    "OUT 300 0",
    "A 0 0",
    "B 100 0",
    "B2 100.2 0",
    "M 200 0",
    "ORPH 900 900",
    "[VERTICES]",
    "C4 100 50",
]


def test_connectivity_review_and_fixes():
    d = _doc(NET)
    rv = fixes.review(d, 1.0)
    assert rv.count("close nodes") == 1 and rv.count("orphan nodes") == 1
    assert rv.count("flow direction") == 1 and rv.findings[[f.kind for f in rv.findings].index("flow direction")].element == "C1"
    done = fixes.apply(d, rv, set(fixes.FIXABLE))
    assert any("Merged node B2 into B" in x or "Merged node B into B2" in x for x in done)
    links = d.links()
    assert "ORPH" not in d.node_names()
    after = fixes.review(d, 1.0)
    assert after.count("flow direction") == 0 and after.count("close nodes") == 0 and after.count("orphan nodes") == 0
    assert links["C3"][1:] == ("M", "OUT") and links["C2"][1:] == ("B", "M")


def test_splitting_a_conduit_at_a_node_on_it():
    d = _doc(
        [
            "[OUTFALLS]",
            "OUT 0 FREE * NO",
            "[JUNCTIONS]",
            "A 2 5 0 0 0",
            "MID 1 5 0 0 0",
            "[CONDUITS]",
            "C1 A OUT 200 0.013 0 0 0 0",
            "[XSECTIONS]",
            "C1 CIRCULAR 1 0 0 0 1",
            "[COORDINATES]",
            "A 0 0",
            "MID 100 0.2",
            "OUT 200 0",
        ]
    )
    rv = fixes.review(d, 0.5)
    assert rv.count("split candidates") == 1
    fixes.apply(d, rv, {"split candidates"})
    links = d.links()
    assert links["C1"][1:] == ("A", "MID") and links["C1_2"][1:] == ("MID", "OUT")
    assert float(d.first("CONDUITS", "C1")[3]) == pytest.approx(100, abs=0.5)
    assert d.first("XSECTIONS", "C1_2")[1] == "CIRCULAR"


def test_outfalls_with_several_links_get_their_own():
    d = _doc(
        [
            "[OUTFALLS]",
            "OUT 0 FREE * NO",
            "[JUNCTIONS]",
            "A 2 5 0 0 0",
            "B 2 5 0 0 0",
            "[CONDUITS]",
            "C1 A OUT 100 0.013 0 0 0 0",
            "C2 B OUT 100 0.013 0 0 0 0",
            "[XSECTIONS]",
            "C1 CIRCULAR 1.5 0 0 0 1",
            "C2 CIRCULAR 1 0 0 0 1",
            "[COORDINATES]",
            "A 0 0",
            "B 0 100",
            "OUT 100 0",
        ]
    )
    rv = fixes.review(d, 0.5)
    assert rv.count("outfall connections") == 1
    fixes.apply(d, rv, {"outfall connections"})
    assert [r[0] for r in d.rows("OUTFALLS")] == ["OUT_OF"] and d.links()["OUT_OF_C"][1:] == ("OUT", "OUT_OF")
    assert float(d.first("XSECTIONS", "OUT_OF_C")[2]) == 1.5


def test_terrain_sampling_and_slope(tmp_path):
    # A plane rising 1 m every 10 m eastward: ground = 100 + x/10, in UTM 18N.
    west, north, cell = 500000.0, 4400000.0, 5.0
    cols = (np.arange(200) + 0.5) * cell
    data = np.tile(100 + cols / 10, (100, 1))
    path = geotiff.write(tmp_path / "dem.tif", data, west, north, cell, 32618)
    with terrain.Dem(path) as dem:
        g = dem.sample(np.array([west + 250.0, west + 2000.0]), np.array([north - 100.0, north - 100.0]), "EPSG:32618")
        assert g[0] == pytest.approx(125.0, abs=0.01) and np.isnan(g[1])
        ring = np.array([[west + 100, north - 100], [west + 300, north - 100], [west + 300, north - 300], [west + 100, north - 300], [west + 100, north - 100]])
        assert dem.slope_pct([ring], "EPSG:32618")[0] == pytest.approx(10.0, abs=0.2)
