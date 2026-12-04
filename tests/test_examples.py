"""Example Models: the Saturday-SWMM catalog, downloading an example and opening one."""

from __future__ import annotations

import json
import re
import shutil

import pytest
from conftest import DATA
from fake_rustgis import PLUGIN, call_plugin
from swmm6 import examples


def test_the_catalog_is_whole_and_pinned():
    cat = examples.catalog()
    assert {e["key"] for e in cat} == {"lid", "drexel", "phl", "ext", "1d", "2d"}
    pinned = examples.source().rsplit("/tree/", 1)[1].split("/")[0]
    assert len(pinned) == 40
    for e in cat:
        paths = [f["path"] for f in e["files"]]
        assert e["model"] in paths and all(f["size"] > 0 for f in e["files"]), e["key"]
        assert all(f["url"].startswith("https://") for f in e["files"])
        # Every GitHub file at a commit (Saturday-SWMM's, or this repository's example-results).
        assert all(re.search(r"/[0-9a-f]{40}/", f["url"]) for f in e["files"] if "githubusercontent" in f["url"])
        assert all(pinned in f["url"] for f in e["files"] if "saturday-swmm/" in f["url"])
        assert all(g["path"] in paths for g in e["gis"])
        if e.get("scenario"):
            assert f"{e['model'][:-4]} scenarios/{e['scenario']['name']}.out" in paths
        assert e["model"].replace(".inp", ".out") in paths, f"{e['key']} has no results"


def test_the_dialog_lists_every_example():
    manifest = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
    form = next(c for c in manifest["commands"] if c["id"] == "open-demo")["form"]
    assert form[0]["choices"] == examples.choices()
    assert form[0]["default"] in form[0]["choices"]
    for choice in examples.choices()[1:]:
        assert examples.find(choice) is not None
    assert examples.find("drexel")["title"] == "Drexel campus" and examples.find("") is None
    with pytest.raises(ValueError, match="No example called"):
        examples.find("Atlantis")


def test_downloading_keeps_what_is_there(tmp_path):
    e = examples.find("lid")
    served = {f["url"]: b"x" * f["size"] for f in e["files"]}
    fetched = []

    def fetch(url):
        fetched.append(url)
        return served[url]

    where, got = examples.download(e, tmp_path, fetch=fetch)
    assert got == e["bytes"] and len(fetched) == len(e["files"]) and not examples.missing(e, tmp_path)
    assert (where / e["model"]).is_file() and not list(where.rglob("*.part"))
    (where / e["model"]).write_text("edited", encoding="utf-8")
    assert examples.download(e, tmp_path, fetch=fetch)[1] == 0  # nothing again; the edit kept
    assert (where / e["model"]).read_text(encoding="utf-8") == "edited"
    (where / e["model"]).unlink()
    served[e["files"][0]["url"]] = b"short"
    if e["files"][0]["path"] != e["model"]:
        (where / e["files"][0]["path"]).unlink()
    with pytest.raises(ValueError, match="came in at|not"):
        examples.download(e, tmp_path, fetch=lambda url: b"short")


def test_opening_an_example(tmp_path, monkeypatch):
    shutil.copytree(DATA / "examples", tmp_path, dirs_exist_ok=True)
    monkeypatch.setenv("SWMM6_EXAMPLES", str(tmp_path))
    answer, calls = call_plugin({"kind": "command", "id": "open-demo", "params": {"example": "LID sample (Philadelphia, under 1 MB)"}})
    report = answer["report"]
    assert report.startswith("LID sample · Philadelphia") and "Opened from" in report
    assert "EPSG:2272" in report and "Results from LID_Sample.out" in report
    assert "Scenario 'No LID fully impervious' is saved with its results" in report
    assert any(c["op"] == "gpkg.addLayer" for c in calls)
    answer, _ = call_plugin({"kind": "command", "id": "compare", "params": {"model": str(tmp_path / "LID Sample" / "LID_Sample.inp")}})
    assert "Against 'No LID fully impervious'" in answer["report"]


def test_no_example_is_the_bundled_demo():
    answer, _ = call_plugin({"kind": "command", "id": "open-demo", "params": {}})
    assert answer["report"].startswith("Mill Creek")
