"""The update automation's own logic: version order, wheel coverage, the bump, the API diff."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import bump_engine  # noqa: E402
import check_engine  # noqa: E402


def test_versions_sort_as_pip_does():
    vs = ["6.0.0", "6.0.0a4", "6.0.0.dev2", "6.0.0rc1", "6.0.0a4.dev3", "6.0.0b1", "6.0.1.dev1", "5.3.0.dev1", "6.0.0a3"]
    assert sorted(vs, key=bump_engine.version_key) == [
        "5.3.0.dev1",
        "6.0.0.dev2",
        "6.0.0a3",
        "6.0.0a4.dev3",
        "6.0.0a4",
        "6.0.0b1",
        "6.0.0rc1",
        "6.0.0",
        "6.0.1.dev1",
    ]


def wheel(tag: str, platform: str) -> dict:
    return {"filename": f"openswmm-6.0.0b1-{tag}-{tag}-{platform}.whl"}


def test_a_release_needs_a_wheel_for_every_desktop():
    full = [wheel("cp312", p) for p in ("win_amd64", "macosx_11_0_arm64", "macosx_11_0_x86_64", "manylinux_2_28_x86_64")]
    assert bump_engine.missing_platforms(full, "cp312") == []
    assert bump_engine.missing_platforms(full[:3], "cp312") == ["Linux x64"]
    # A wheel for another Python doesn't count.
    assert "Windows x64" in bump_engine.missing_platforms([wheel("cp311", "win_amd64"), *full[1:]], "cp312")
    # Nor does a yanked one.
    yanked = [dict(full[0], yanked=True), *full[1:]]
    assert bump_engine.missing_platforms(yanked, "cp312") == ["Windows x64"]


def test_newest_installable_skips_releases_without_wheels(monkeypatch):
    full = [wheel("cp312", p) for p in ("win_amd64", "macosx_11_0_arm64", "macosx_11_0_x86_64", "manylinux_2_28_x86_64")]
    monkeypatch.setattr(bump_engine, "_CACHE", {"6.0.0a4.dev3": full, "6.0.0a4": full, "6.0.0b1": full[:2], "6.0.0a3": full})
    latest, skipped = bump_engine.newest_installable("6.0.0a4.dev3")
    assert latest == "6.0.0a4" and "6.0.0b1" in skipped
    assert bump_engine.newest_installable("6.0.0a4")[0] is None


def test_apply_moves_the_pin_and_bumps_the_plugin(tmp_path, monkeypatch):
    plugin = tmp_path / "plugin"
    shutil.copytree(bump_engine.PLUGIN, plugin, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## 0.1.0 - 2026-12-03\n\n- First release.\n")
    for name, value in {
        "PLUGIN": plugin,
        "REQUIREMENTS": plugin / "requirements.txt",
        "LOCK": plugin / "engine.lock.json",
        "MANIFEST": plugin / "plugin.json",
        "CHANGELOG": tmp_path / "CHANGELOG.md",
    }.items():
        monkeypatch.setattr(bump_engine, name, value)
    before = json.loads((plugin / "plugin.json").read_text())["version"]
    new = bump_engine.apply("6.0.0b1")
    assert "openswmm==6.0.0b1" in (plugin / "requirements.txt").read_text()
    assert json.loads((plugin / "engine.lock.json").read_text())["version"] == "6.0.0b1"
    manifest = json.loads((plugin / "plugin.json").read_text())
    assert manifest["version"] == new == bump_engine.bump_patch(before)
    log = (tmp_path / "CHANGELOG.md").read_text()
    assert log.index(f"## {new}") < log.index("## 0.1.0") and "6.0.0b1" in log


def test_the_api_diff_reports_new_fields():
    new = check_engine.snapshot()
    old = json.loads(json.dumps(new))
    old["openswmm"] = "6.0.0a3"
    old["attributes"]["node"] = [a for a in old["attributes"]["node"] if a != "invert_elev"]
    removed_path = next(iter(old["members"]))
    del new["members"][removed_path]
    d = check_engine.diff(old, new)
    assert d["attributes"]["node"]["added"] == ["invert_elev"]
    assert d["members_removed"] == [removed_path]
    md = check_engine.markdown(check_engine.engine.check_contract(), d)
    assert "new fields `invert_elev`" in md and "6.0.0a3" in md


def test_the_snapshot_is_current():
    # engine/catalog-snapshot.json is the engine the plugin is pinned to; the engine-watch
    # workflow refreshes it with every engine update.
    saved = json.loads(check_engine.SNAPSHOT.read_text())
    assert saved["openswmm"] == check_engine.engine.version()
    assert saved == check_engine.snapshot()


@pytest.mark.parametrize("v", ["1.2.3", "0.1.9"])
def test_bump_patch(v):
    a, b, c = v.split(".")
    assert bump_engine.bump_patch(v) == f"{a}.{b}.{int(c) + 1}"
