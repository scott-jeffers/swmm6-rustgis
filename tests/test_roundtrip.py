"""Layers edited on the map, saved back into the model."""

from __future__ import annotations

import copy

import pytest
from swmm6 import edit, engine, layers


def open_layers(path, crs="", anchor=(0.0, 0.0)):
    with engine.Model.open(path) as m:
        place = layers.placement(m, crs, anchor)
        return layers.read_network(m, place)


def save(template, out, crs="", anchor=(0.0, 0.0), **given):
    with engine.Model.open(template) as m:
        place = layers.placement(m, crs, anchor)
        rep = edit.apply(m, place, given.get("nodes"), given.get("links"), given.get("subcatchments"), given.get("gages"))
        m.write(out)
    return rep


def model_values(path):
    with engine.Model.open(path) as m:
        out = {}
        for kind in ("node", "link", "subcatchment"):
            attrs = engine.attributes(kind)
            for e in m.elements(kind):
                out[(kind, e.id)] = m.read(e, attrs)
        out["coords"] = {n.id: m.node_xy(n.index) for n in m.elements("node")}
        out["lines"] = {lk.id: m.link_line(lk) for lk in m.elements("link")}
        out["rings"] = {s.id: m.subcatchment_ring(s) for s in m.elements("subcatchment")}
    return out


def same(a, b):
    assert a.keys() == b.keys()
    for k in a:
        if k in ("coords", "lines", "rings"):
            for name in a[k]:
                pa, pb = a[k][name], b[k][name]
                if pa is None:
                    assert pb is None
                    continue
                flat_a = pa if isinstance(pa[0], float) else [c for p in pa for c in p]
                flat_b = pb if isinstance(pb[0], float) else [c for p in pb for c in p]
                assert flat_a == pytest.approx(flat_b, abs=1e-4), (k, name)
        else:
            for f, v in a[k].items():
                if isinstance(v, float):
                    assert b[k][f] == pytest.approx(v, rel=1e-9, abs=1e-9), (k, f)
                else:
                    assert b[k][f] == v, (k, f)


@pytest.mark.parametrize(("name", "anchor"), [("demo", (0.0, 0.0)), ("example1", (-80.0, 35.0)), ("site_drainage", (10.0, 50.0))])
def test_saving_unedited_layers_changes_nothing(model, tmp_path, name, anchor):
    src = model(name)
    net = open_layers(src, anchor=anchor)
    out = tmp_path / "out.inp"
    save(src, out, anchor=anchor, nodes=net.nodes, links=net.links, subcatchments=net.subcatchments, gages=net.gages)
    same(model_values(src), model_values(out))


def test_edits_are_saved(model, tmp_path):
    src = model("demo")
    net = open_layers(src)
    nodes = copy.deepcopy(net.nodes)
    links = copy.deepcopy(net.links)
    for f in nodes:
        if f["properties"]["name"] == "J4":
            f["properties"]["invert_elev"] = 48.5
    nodes.append(
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-75.0, 40.655]}, "properties": {"name": "J9", "invert_elev": 53.0, "max_depth": 2.0}}
    )
    links.append(
        {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [[-75.0, 40.655], [-75.001, 40.6545], nodes[0]["geometry"]["coordinates"]]},
            "properties": {"name": "C9", "from_node": "J9", "to_node": "J1", "length": 120, "roughness": 0.013, "xsect_shape": "CIRCULAR", "xsect_geom1": 0.45},
        }
    )
    for f in links:
        if f["properties"]["name"] == "C4":
            f["properties"]["xsect_geom1"] = 0.9
    out = tmp_path / "edited.inp"
    rep = save(src, out, nodes=nodes, links=links)
    assert rep.added == {"node": ["J9"], "link": ["C9"]} and not rep.problems
    with engine.Model.open(out) as m:
        assert m.element("node", "J4").invert_elev == pytest.approx(48.5)
        assert m.element("node", "J9").type.name == "JUNCTION"
        c9 = m.element("link", "C9")
        assert (c9.from_node.id, c9.to_node.id) == ("J9", "J1")
        assert m.xsect(c9)["xsect_geom1"] == pytest.approx(0.45)
        assert len(m.link_line(c9)) == 3
        assert m.xsect(m.element("link", "C4"))["xsect_geom1"] == pytest.approx(0.9)
        assert not m.errors
    # And it runs: the bigger C4 stops J4 flooding.
    with engine.Model.open(out, tmp_path / "e.rpt", "") as m:
        m.run()
        net2 = layers.read_network(m, layers.placement(m, "", (0, 0)))
        from swmm6 import results

        results.attach(m, net2)
        assert net2.index["node"]["J4"]["status"] != "Flooding"


def test_bad_values_are_reported_not_fatal(model, tmp_path):
    src = model("demo")
    net = open_layers(src)
    nodes = copy.deepcopy(net.nodes)
    nodes[0]["properties"]["invert_elev"] = "high"
    nodes.append({"type": "Feature", "geometry": None, "properties": {"name": ""}})
    rep = save(src, tmp_path / "x.inp", nodes=nodes)
    assert any("invert_elev" in p for p in rep.problems)
    assert any("no name" in p for p in rep.problems)


def test_new_subcatchments_are_reported(model, tmp_path):
    src = model("demo")
    net = open_layers(src)
    subs = copy.deepcopy(net.subcatchments)
    subs.append({"type": "Feature", "geometry": subs[0]["geometry"], "properties": {"name": "S99"}})
    rep = save(src, tmp_path / "x.inp", subcatchments=subs)
    assert any("S99" in p for p in rep.problems)


def test_numbers_are_tidy(model, tmp_path):
    src = model("demo")
    out = tmp_path / "o.inp"
    with engine.Model.open(src) as m:
        m.write(out)
    import re

    assert not re.search(r"\d\.\d{13,}", out.read_text())


def test_an_edited_run_matches_a_saved_one(model, tmp_path):
    # The engine doesn't recompute a conduit's full-flow geometry when its size changes on an
    # open model, so Model.reload() writes and re-reads the edited model before a run. This
    # checks the result equals running the saved file.
    from swmm6 import results

    src = model("demo")

    def peak(m):
        m.run()
        net = layers.read_network(m, layers.placement(m, "", (0, 0)))
        results.attach(m, net)
        return net.index["link"]["C4"]["flow_max_full_flow"], net.index["node"]["J4"]["status"]

    with engine.Model.open(src, tmp_path / "a.rpt", "") as m:
        link = m.element("link", "C4")
        m.set_xsect(link, "CIRCULAR", 0.9, 0, 0, 0)
        m.reload()
        edited = peak(m)
    saved = tmp_path / "saved.inp"
    with engine.Model.open(src) as m:
        m.set_xsect(m.element("link", "C4"), "CIRCULAR", 0.9, 0, 0, 0)
        m.write(saved)
    with engine.Model.open(saved, tmp_path / "b.rpt", "") as m:
        reopened = peak(m)
    assert edited[0] == pytest.approx(reopened[0], rel=1e-6)
    assert edited[1] == reopened[1] != "Flooding"
