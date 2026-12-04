"""The SWMM Model panel's Attribute and Messages tabs, through the plugin as RustGIS runs it."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fake_rustgis import PluginCallError, call_plugin
from swmm6 import inptext, live, msglog, scenarios, sets

DATA = Path(__file__).resolve().parent / "data"


@pytest.fixture
def drexel(tmp_path):
    inp = tmp_path / "Drexel_Campus.inp"
    shutil.copy(DATA / "drexel" / "Drexel_Campus.inp", inp)
    m = live.Model(inp)
    live.build(m)
    live.run(m)
    return m


class Host:
    """Answers host calls as RustGIS would, keeping the plugin's settings between calls."""

    def __init__(self) -> None:
        self.saved: dict = {}

    def answers(self, **more):
        def set_settings(p):
            self.saved.update(p.get("values") or {})
            return self.saved

        return {"host.settings": lambda p: self.saved, "host.setSettings": set_settings, **more}

    def call(self, cmd: str, model: live.Model, panel: dict | None = None, **params):
        return call_plugin({"kind": "command", "id": cmd, "params": {"model": str(model.inp), "panel": panel or {}, **params}}, self.answers())


def test_find_an_element_and_see_its_results_at_a_time(drexel):
    h = Host()
    junction = next(iter(live.store.read_features(drexel.gpkg, "nodes")))["properties"]["name"]
    answer, calls = h.call("attr-find", drexel, {"tab": "attribute", "find": {"id": junction.lower()}})
    items = answer["panel"]["items"]
    assert items["props"]["label"].startswith(f"{junction} (node)")
    assert any(f["label"] == "invert" or f["label"] == "elevation" for f in items["props"]["fields"]) or items["props"]["fields"]
    assert "Peaks:" in items["attr-output"]["text"] and "Depth" in items["attr-output"]["text"]
    labels = items["time"]["labels"]
    assert len(labels) > 10 and answer["panel"]["values"]["time"] == 0
    # Moving the time slider: the results at that time, the element kept.
    answer, _ = h.call("attr-show", drexel, {"tab": "attribute", "time": 5})
    assert answer["panel"]["values"]["time"] == 5 and f"At {labels[5]}" in answer["panel"]["items"]["attr-output"]["text"]
    # Report: its rows in the status report.
    answer, _ = h.call("attr-report", drexel, {"tab": "attribute"})
    assert junction in answer["report"]


def test_find_says_what_it_might_have_meant(drexel):
    with pytest.raises(PluginCallError, match="No node, link or subcatchment called"):
        Host().call("attr-find", drexel, {"find": {"id": "NO_SUCH_THING"}})


def test_scenario_results_are_a_source(drexel):
    h = Host()
    h.call("save-scenario", drexel, name="Base copy")
    answer, _ = h.call("explorer-tab", drexel, {"tab": "attribute"})
    ids = [o["id"] for o in answer["panel"]["items"]["output"]["options"]]
    assert ids[0] == "latest" and any(i.startswith("s:") for i in ids)


def test_runs_and_checks_go_on_the_message_board(drexel):
    h = Host()
    h.call("check-model", drexel)
    entries = msglog.entries(drexel.inp)
    assert entries and entries[-1]["what"] == "Check Model"
    answer, _ = h.call("explorer-tab", drexel, {"tab": "messages"})
    assert "Check Model" in answer["panel"]["items"]["messages"]["text"]
    assert answer["panel"]["items"]["messages"]["visible"] and not answer["panel"]["items"]["objects"]["visible"]
    h.call("messages-clear", drexel)
    assert msglog.entries(drexel.inp) == []


# -- working sets and Group Edit ----------------------------------------------------------


def test_a_working_set_from_a_query_and_group_edit_on_it(drexel):
    h = Host()
    links = live.store.read_features(drexel.gpkg, "links")
    biggest = max(float(f["properties"].get("xsect_geom1") or 0) for f in links)
    answer, _ = h.call("save-set", drexel, name="Big pipes", source="Query", kind="Links", field="xsect_geom1", op="≥", value=str(biggest))
    n = answer["links"]
    assert n >= 1 and sets.load(drexel.inp)["Big pipes"]["how"].startswith("links where xsect_geom1")
    big = sets.load(drexel.inp)["Big pipes"]["links"]
    before = {f["properties"]["name"]: f["properties"] for f in links}
    answer, _ = h.call("group-edit", drexel, set="Big pipes", kind="Links", attribute="roughness", how="Multiply by", value="2")
    assert answer["changed"] == len(big) and drexel.backup.is_file()
    after = {f["properties"]["name"]: f["properties"] for f in live.store.read_features(drexel.gpkg, "links")}
    for name in big:
        assert after[name]["roughness"] == pytest.approx(2 * before[name]["roughness"])
    others = [x for x in after if x not in big]
    assert all(after[x]["roughness"] == before[x]["roughness"] for x in others[:20])
    answer, _ = h.call("group-edit", drexel, set="Big pipes", kind="Links", attribute="diameter", how="Add", value="0.25")
    assert answer["changed"] == len(big)
    d = inptext.Doc.read(drexel.inp)
    assert float(d.first("XSECTIONS", big[0])[2]) == pytest.approx(biggest + 0.25)


def test_group_edit_refuses_what_the_engine_refuses(drexel):
    h = Host()
    h.call("save-set", drexel, name="All", source="Query", kind="Links", field="name", op="is not empty")
    before = drexel.inp.read_text(encoding="utf-8")
    with pytest.raises(PluginCallError, match="isn't an attribute Group Edit can change"):
        h.call("group-edit", drexel, set="All", kind="Links", attribute="colour", how="Set to", value="red")
    with pytest.raises(PluginCallError):
        h.call("group-edit", drexel, set="All", kind="Links", attribute="roughness", how="Set to", value="banana")
    assert drexel.inp.read_text(encoding="utf-8") == before


def test_queries_compare_numbers_as_numbers():
    rows = [{"name": "A", "d": 0.9}, {"name": "B", "d": "10"}, {"name": "C", "d": None}, {"name": "D", "d": "Surcharged"}]
    assert sets.query(rows, "d", ">", "2") == ["B"]
    assert sets.query(rows, "d", "is empty", "") == ["C"]
    assert sets.query(rows, "d", "contains", "surch") == ["D"]


# -- the profile -----------------------------------------------------------------------------


def test_a_profile_through_named_nodes_compared_with_a_scenario(drexel, monkeypatch):
    from swmm6 import network, profile

    monkeypatch.setenv("SWMM6_NO_DIALOG", "1")
    h = Host()
    net = network.Network.read(drexel.gpkg)
    route = net.path("MH055", None)
    mid = str(net.links[route[2]]["to_node"])
    h.call("save-scenario", drexel, name="Before")
    _, r2 = profile.route_through(net, ["MH055", mid, "OF1"])
    assert r2 == route
    answer, _ = h.call("hgl-profile", drexel, nodes=f"MH055, {mid}, OF1", compare="Before", time=10)
    page = Path(answer["path"]).read_text(encoding="utf-8")
    assert answer["links"] == len(route) and "Before" in page and '"start_index":10' in page
    assert "Peak HGL reaches the ground" in answer["report"] or "Least freeboard" in answer["report"]
    assert "against Before: from +0.00" in answer["report"]
    with pytest.raises(PluginCallError, match="No results for a scenario called Nope"):
        h.call("hgl-profile", drexel, nodes="MH055", compare="Nope")


def test_branches_and_flows_in_the_profile(drexel):
    from swmm6 import network, profile

    net = network.Network.read(drexel.gpkg)
    start, route = profile.route_through(net, ["MH055"])
    data = profile.build(net, start, route, drexel.out, "US", "P")
    assert any(s["branches"] for s in data["stations"])
    assert len(data["flows"]) == len(data["heads"]) and len(data["flows"][0]) == len(route)
    assert max(v for row in data["flows"] for v in row if v is not None) > 0


def test_the_profile_page_script_parses(drexel, tmp_path):
    import subprocess

    from swmm6 import network, profile

    node = shutil.which("node")
    if node is None:
        pytest.skip("no Node.js to check the page's script with")
    net = network.Network.read(drexel.gpkg)
    start, route = profile.route_through(net, ["MH055"])
    data = profile.build(net, start, route, drexel.out, "US", "P", compare=("Other", drexel.out), at_time=3)
    page = profile.html(data)
    js = tmp_path / "p.js"
    js.write_text(page[page.index("<script>") + 8 : page.rindex("</script>")], encoding="utf-8")
    subprocess.run([node, "--check", str(js)], check=True)


# -- scenarios from data sets ---------------------------------------------------------------


def test_scenarios_from_data_sets_batch_run_and_report(drexel, monkeypatch):
    monkeypatch.setenv("SWMM6_NO_DIALOG", "1")
    h = Host()
    h.call("scenario-change", drexel, scenario="Wetter", what="Rain gages", attribute="scale_factor", how="Multiply by", value="1.5")
    h.call("scenario-change", drexel, scenario="Wetter bigger", parent="Wetter", what="Links", attribute="diameter", how="Multiply by", value="1.25")
    h.call("scenario-change", drexel, scenario="Wetter bigger", what="Options", attribute="ROUTING_STEP", value="0:00:10")
    with pytest.raises(PluginCallError, match="No scenario called Nope to inherit"):
        h.call("scenario-change", drexel, scenario="X", parent="Nope", what="Links", attribute="roughness", how="Set to", value="0.013")
    with pytest.raises(PluginCallError):
        h.call("scenario-change", drexel, scenario="Bad", what="Links", attribute="roughness", how="Set to", value="banana")
    assert set(scenarios.load(drexel.inp)) == {"Wetter", "Wetter bigger"}  # the bad one was taken back
    answer, _ = h.call("run-scenarios", drexel, wait=110)
    assert answer["state"] == "done" and not answer["failed"]
    wet, both = answer["results"]["Wetter"], answer["results"]["Wetter bigger"]
    assert wet["flood_volume"] > both["flood_volume"] and both["outfalls"]["OF1"] > wet["outfalls"]["OF1"] * 0.9
    assert "ROUTING_STEP" in (scenarios.folder(drexel.inp) / "Wetter bigger.inp").read_text(encoding="utf-8")
    answer, _ = h.call("scenario-report", drexel)
    page = Path(answer["path"]).read_text(encoding="utf-8")
    assert "Wetter bigger" in page and "Child of Wetter" in page and "scale_factor" in page
    assert any(e["what"] == "Batch Run" for e in msglog.entries(drexel.inp))
    # The panel offers each scenario's results.
    answer, _ = h.call("explorer-tab", drexel, {"tab": "attribute"})
    assert {"s:Wetter", "s:Wetter bigger"} <= {o["id"] for o in answer["panel"]["items"]["output"]["options"]}
    with pytest.raises(PluginCallError, match="has child scenarios"):
        h.call("delete-scenario", drexel, scenario="Wetter")
    h.call("delete-scenario", drexel, scenario="Wetter bigger")
    assert not (scenarios.folder(drexel.inp) / "Wetter bigger.out").exists()


def test_switching_elements_replaces_the_form_values(drexel):
    h = Host()
    h.call("attr-find", drexel, {"tab": "attribute", "find": {"id": "MH055"}})
    answer, _ = h.call("attr-find", drexel, {"tab": "attribute", "find": {"id": "OF1"}})
    values = answer["panel"]["values"]["props"]
    assert values["type"] == "OUTFALL" and values["invert_elev"] != 66.34
    assert answer["panel"]["values"]["find"] == {"id": "OF1"}
