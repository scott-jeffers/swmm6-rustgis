"""The plugin as RustGIS runs it: a program speaking JSON lines (tests/fake_rustgis.py)."""

from __future__ import annotations

import copy

import pytest
from fake_rustgis import MANIFEST, PluginCallError, call_plugin

TOOLS = {t["id"]: t for t in MANIFEST["tools"]}
COMMANDS = {c["id"]: c for c in MANIFEST["commands"]}


def tool(tid, layers=None, **params):
    defaults = {p["name"]: p["default"] for p in TOOLS[tid]["params"] if "default" in p}
    result, calls = call_plugin({"kind": "tool", "id": tid, "params": {**defaults, **params}, "layers": layers or {}})
    assert calls == [], "tools make no host requests"
    assert isinstance(result["layers"], list) and isinstance(result["messages"], list)
    return result


def by_suffix(items, suffix):
    return next(x["geojson"] for x in items if x["name"].endswith(suffix))


def test_manifest_lists_what_main_handles():
    import main

    for t in MANIFEST["tools"]:
        assert t["id"] in ("open-model", "run-model", "save-model", "time-series", "snapshot")
    assert set(main_commands()) == set(COMMANDS)
    assert main.PLUGIN_VERSION == MANIFEST["version"]


def main_commands():
    import inspect

    import main

    src = inspect.getsource(main.handle)
    return [c for c in COMMANDS if f'"{c}"' in src]


def test_open_demo_adds_layers_and_zooms():
    result, calls = call_plugin({"kind": "command", "id": "open-demo", "params": {}})
    added = [c["params"]["name"] for c in calls if c["op"] == "gpkg.addLayer"]
    assert added == result["layers"] and "demo Nodes" in added
    assert all(c["params"]["path"].endswith("demo.swmm6.gpkg") for c in calls if c["op"] == "gpkg.addLayer")
    assert any(c["op"] == "layer.zoomTo" for c in calls)


def test_open_model_works_out_the_coordinate_system(tmp_path):
    import shutil

    from conftest import DATA

    inp = tmp_path / "Drexel_Campus.inp"
    shutil.copy(DATA / "drexel" / "Drexel_Campus.inp", inp)
    result, calls = call_plugin({"kind": "command", "id": "add-model", "params": {"path": str(inp)}})
    note = next(c["params"]["text"] for c in calls if c["op"] == "host.notify")
    assert "EPSG:2272" in note and "worked out automatically" in note
    assert "Philadelphia" in result["report"]
    from swmm6 import store

    nodes = store.read_features(store.path_for(inp), "nodes")
    lon, lat = nodes[0]["geometry"]["coordinates"]
    assert -75.21 < lon < -75.17 and 39.94 < lat < 39.97
    # The folder is remembered for the Open dialog.
    saved = next(c["params"]["values"] for c in calls if c["op"] == "host.setSettings")
    assert saved["folder"] == str(tmp_path)


def test_open_with_options_remembers_the_crs_beside_the_model(tmp_path):
    import shutil

    from conftest import DATA

    inp = tmp_path / "site.inp"
    shutil.copy(DATA / "drexel" / "Drexel_Campus.inp", inp)
    _, calls = call_plugin({"kind": "command", "id": "add-model-options", "params": {"path": str(inp), "crs": "EPSG:2272", "remember": True}})
    assert inp.with_suffix(".prj").is_file()
    # Opened again afresh with nothing given, it's in EPSG:2272 because of the .prj.
    from swmm6 import store

    store.path_for(inp).unlink()
    result, calls = call_plugin({"kind": "command", "id": "add-model", "params": {"path": str(inp)}})
    assert "site.prj" in result["report"]


def test_open_model_explains_a_model_it_cant_place(tmp_path):
    from conftest import DATA

    inp = tmp_path / "site.inp"
    text = (DATA / "drexel" / "Drexel_Campus.inp").read_text(encoding="utf-8")
    inp.write_text("[TITLE]\nA campus\n\n[OPTIONS]" + text.split("[OPTIONS]", 1)[1], encoding="utf-8")
    result, _ = call_plugin({"kind": "command", "id": "add-model", "params": {"path": str(inp)}})
    assert "Open With Options" in result["report"]


def test_open_the_demo_with_defaults():
    r = tool("open-model")
    names = [x["name"] for x in r["layers"]]
    assert names == ["demo Subcatchments", "demo Subcatchment Outlets", "demo Links", "demo Nodes", "demo Rain Gages"]
    assert {t["name"] for t in r["tables"]} == {"demo Options", "demo Field Guide"}


def test_run_maps_results(model):
    r = tool("run-model", model=str(model("demo")))
    nodes = by_suffix(r["layers"], "Results Nodes")
    status = {f["properties"]["name"]: f["properties"]["status"] for f in nodes["features"]}
    assert status["J4"] == "Flooding"
    assert any(t["name"].endswith("Summary") for t in r["tables"])
    assert any("flooding" in m for m in r["messages"])


def test_run_the_bundled_demo_leaves_nothing_in_the_plugin_folder():
    from fake_rustgis import PLUGIN

    tool("run-model")
    assert not list((PLUGIN / "data").glob("demo.*.out")) and not (PLUGIN / "data" / "demo.out").exists()


def test_run_with_layer_edits(model):
    path = model("demo")
    opened = tool("open-model", model=str(path))
    links = copy.deepcopy(by_suffix(opened["layers"], "Links"))
    for f in links["features"]:
        if f["properties"]["name"] == "C4":
            f["properties"]["xsect_geom1"] = 1.0
    r = tool("run-model", model=str(path), links="Edited Links", layers={"Edited Links": links})
    nodes = by_suffix(r["layers"], "Results Nodes")
    status = {f["properties"]["name"]: f["properties"]["status"] for f in nodes["features"]}
    assert status["J4"] != "Flooding"
    assert any("Updated" in m for m in r["messages"])


def test_run_ignores_a_layer_from_another_model(model):
    from fake_rustgis import COUNTRIES

    r = tool("run-model", model=str(model("demo")), subcatchments="Countries", layers={"Countries": COUNTRIES})
    assert any("don't look like this model's layers" in m for m in r["messages"])


def test_save_model(model, tmp_path):
    path = model("demo")
    opened = tool("open-model", model=str(path))
    nodes = by_suffix(opened["layers"], "Nodes")
    out = tmp_path / "saved.inp"
    r = tool("save-model", template=str(path), nodes="N", output=str(out), layers={"N": nodes})
    assert out.is_file()
    assert any("Saved" in m for m in r["messages"])
    with pytest.raises(PluginCallError, match="Overwrite"):
        tool("save-model", template=str(path), nodes="N", output=str(path), layers={"N": nodes})
    with pytest.raises(PluginCallError, match="at least one layer"):
        tool("save-model", template=str(path), output=str(out))


def test_time_series_and_snapshot(model):
    path = model("demo")
    tool("run-model", model=str(path))
    out = path.with_suffix(".out")
    r = tool("time-series", results=str(out), kind="system", variable="flooding")
    assert len(r["tables"][0]["geojson"]["features"]) == 72
    r = tool("snapshot", model=str(path))
    assert any(x["name"].endswith("Nodes") for x in r["layers"])


def test_errors_are_plain(tmp_path):
    with pytest.raises(PluginCallError, match="No SWMM model"):
        tool("open-model", model=str(tmp_path / "missing.inp"))
    with pytest.raises(PluginCallError, match="No SWMM results"):
        tool("time-series", results=str(tmp_path / "missing.out"))


@pytest.mark.parametrize("part", ["Engine", "Compatibility", "Credits"])
def test_about(part):
    result, _ = call_plugin({"kind": "command", "id": "about", "params": {"part": part}})
    assert result["report"]
    if part == "Compatibility":
        assert "Compatible." in result["report"]


def test_about_updates_reads_pypi():
    newer = {"json": {"releases": {"6.0.0a4.dev3": [], "6.0.0b1": []}}}
    result, calls = call_plugin({"kind": "command", "id": "about", "params": {"part": "Updates"}}, {"host.fetch": newer})
    assert "6.0.0b1 is out" in result["report"]
    assert calls[0]["op"] == "host.fetch"
    same = {"json": {"releases": {"6.0.0a4.dev3": []}}}
    result, _ = call_plugin({"kind": "command", "id": "about", "params": {"part": "Updates"}}, {"host.fetch": same})
    assert "up to date" in result["report"]


def test_style_results():
    layers = [
        {"name": "demo Results Nodes", "raster": False, "fields": [{"name": "status"}, {"name": "flood_hours_flooded"}]},
        {"name": "demo Results Links", "raster": False, "fields": [{"name": "status"}, {"name": "max_full_flow"}]},
        {"name": "Countries", "raster": False, "fields": [{"name": "name"}]},
    ]
    layers.append({"name": "demo Results Subcatchments", "raster": False, "fields": [{"name": "runoff_coeff"}]})
    result, calls = call_plugin({"kind": "command", "id": "style-results"}, {"host.layers": layers, "layer.symbolBy": {}})
    assert result["styled"] == ["demo Results Nodes", "demo Results Links", "demo Results Subcatchments"]
    assert any(c["op"] == "layer.symbology" for c in calls)
    styled = [c["params"] for c in calls if c["op"] == "layer.symbolBy"]
    assert "fill" in styled[0] and "stroke" in styled[1]


def test_style_results_with_nothing_to_style():
    result, calls = call_plugin({"kind": "command", "id": "style-results"})
    assert result["styled"] == []
    assert any(c["op"] == "host.notify" and "No SWMM result layers" in c["params"]["text"] for c in calls)


def test_unknown_ids_fail():
    with pytest.raises(PluginCallError):
        call_plugin({"kind": "command", "id": "no-such-command"})


def test_protocol_is_plain_ascii_whatever_the_system_encoding():
    # On Windows Python writes to a pipe in the system code page (cp1252), and RustGIS reads
    # UTF-8: a line with "°" or "›" in it was skipped and the plugin hung waiting for an
    # answer. Run as Windows would and check every line is ASCII.
    import json
    import os
    import subprocess
    import sys

    from fake_rustgis import PLUGIN

    env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
    request = json.dumps({"abi": 1, "kind": "command", "id": "open-demo", "params": {}, "lang": "en"})
    replies = "\n".join([request] + ['{"ok":{}}'] * 20) + "\n"
    out = subprocess.run([sys.executable, "main.py"], cwd=PLUGIN, input=replies.encode(), capture_output=True, env=env, timeout=120).stdout
    lines = out.splitlines()
    assert lines and all(line.isascii() for line in lines)
    assert any(b'"host.notify"' in line for line in lines)
    assert json.loads(lines[-1])["ok"]["layers"]


def test_open_model_without_a_desktop_says_how_to_give_a_path():
    import os

    os.environ["SWMM6_NO_DIALOG"] = "1"
    try:
        with pytest.raises(PluginCallError, match="Open With Options"):
            call_plugin({"kind": "command", "id": "add-model", "params": {}})
    finally:
        del os.environ["SWMM6_NO_DIALOG"]


def _drexel(tmp_path):
    import shutil

    from conftest import DATA

    inp = tmp_path / "Drexel_Campus.inp"
    shutil.copy(DATA / "drexel" / "Drexel_Campus.inp", inp)
    call_plugin({"kind": "command", "id": "add-model", "params": {"path": str(inp)}})
    return inp


def test_run_puts_results_into_the_open_layers(tmp_path):
    inp = _drexel(tmp_path)
    result, calls = call_plugin({"kind": "command", "id": "run", "params": {"model": str(inp)}})
    assert result["state"] == "done" and "Simulated" in result["report"]
    assert inp.with_suffix(".out").is_file()
    assert not any(c["op"] in ("host.addLayer",) for c in calls), "results go into the model's own layers"
    assert any(c["op"] in ("gpkg.addLayer", "layer.reloadData") for c in calls)


def test_run_asks_for_unsaved_edits_to_be_saved_first(tmp_path):
    inp = _drexel(tmp_path)
    layers = [{"id": "9", "name": "Drexel_Campus Links", "raster": False, "visible": True, "geometry": "LineString", "features": 114, "fields": []}]
    # Saving them is the user's (Edit › Save Edits): the plugin says so rather than saving.
    with pytest.raises(PluginCallError, match="Save your edits first"):
        call_plugin(
            {"kind": "command", "id": "run", "params": {"model": str(inp)}},
            answers={"host.layers": layers, "gpkg.pendingEdits": {"updates": 3, "inserts": 0, "deletes": 0}},
        )


def test_check_model_and_scenarios_by_command(tmp_path):
    inp = _drexel(tmp_path)
    result, _ = call_plugin({"kind": "command", "id": "check-model", "params": {"model": str(inp)}})
    assert result["report"].startswith("Model check of Drexel_Campus.inp")
    call_plugin({"kind": "command", "id": "run", "params": {"model": str(inp)}})
    result, _ = call_plugin({"kind": "command", "id": "save-scenario", "params": {"model": str(inp), "name": "Existing"}})
    assert (tmp_path / "Drexel_Campus scenarios" / "Existing.out").is_file()
    result, _ = call_plugin({"kind": "command", "id": "compare", "params": {"model": str(inp), "scenario": "Existing"}})
    assert "Against 'Existing'" in result["report"]


def test_a_newer_plugin_is_noticed(monkeypatch):
    import main

    def registry(version):
        return lambda url: {"url": url, "json": {"plugins": [{"id": "other", "version": "9.0.0"}, {"id": "swmm6", "version": version}]}}

    monkeypatch.setattr(main.host, "fetch", registry("99.0.0"))
    assert "SWMM 6 99.0.0 is out" in main.plugin_update_note()
    monkeypatch.setattr(main.host, "fetch", registry(main.PLUGIN_VERSION))
    assert main.plugin_update_note() == ""
    monkeypatch.setattr(main.host, "fetch", registry("0.0.1"))
    assert main.plugin_update_note() == ""
    assert main._semver("0.5.0") > main._semver("0.5.0-rc1") > main._semver("0.4.9")
