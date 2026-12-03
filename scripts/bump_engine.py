#!/usr/bin/env python3
"""Finds new OpenSWMM releases on PyPI and moves the plugin onto one.

    python scripts/bump_engine.py --check              # is there a newer openswmm? (sets GitHub outputs)
    python scripts/bump_engine.py --apply 6.0.0b1      # pin it and bump the plugin's version
    python scripts/bump_engine.py --lock               # record the installed engine in engine.lock.json

A release counts only when PyPI has wheels for every desktop RustGIS runs a Python plugin on
(Windows x64, macOS Intel and Apple silicon, Linux x64) for the plugin's Python: a release
without them can't be installed by every user, so the plugin waits for one that has them.
Pre-releases count (OpenSWMM 6 is all pre-releases for now); yanked ones don't.

--apply edits:

- plugin/requirements.txt: the ``openswmm==`` pin;
- plugin/engine.lock.json: the version (and, after --lock, its catalog revision and date);
- plugin/plugin.json: the plugin's version, patch + 1, since every package is new;
- CHANGELOG.md: an entry for it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
REQUIREMENTS = PLUGIN / "requirements.txt"
LOCK = PLUGIN / "engine.lock.json"
MANIFEST = PLUGIN / "plugin.json"
CHANGELOG = ROOT / "CHANGELOG.md"
PYPI = "https://pypi.org/pypi/openswmm/json"
PIN = re.compile(r"^openswmm==(\S+)\s*$", re.M)

#: Wheel platform tags every desktop needs, by platform.
PLATFORMS = {
    "Windows x64": re.compile(r"win_amd64"),
    "macOS Apple silicon": re.compile(r"macosx_\d+_\d+_(arm64|universal2)"),
    "macOS Intel": re.compile(r"macosx_\d+_\d+_(x86_64|universal2)"),
    "Linux x64": re.compile(r"manylinux_\d+_\d+_x86_64|manylinux\d+_x86_64"),
}


def version_key(v: str) -> tuple:
    """PEP 440 order for the versions OpenSWMM uses: 6.0.0a4.dev3 < 6.0.0a4 < 6.0.0b1 < 6.0.0."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?(?:\.post(\d+))?(?:\.dev(\d+))?$", v)
    if not m:
        return (-1,)
    major, minor, patch, pre, pren, post, dev = m.groups()
    return (
        int(major),
        int(minor),
        int(patch),
        # A dev release with no pre-release (6.0.0.dev2) comes before 6.0.0a1.
        -1 if pre is None and dev is not None else {"a": 0, "b": 1, "rc": 2, None: 3}[pre],
        int(pren or 0),
        int(post or 0),
        int(dev) if dev is not None else 10**9,
    )


def python_tag() -> str:
    """cp312 for the plugin's "python": {"version": "3.12"}."""
    version = json.loads(MANIFEST.read_text(encoding="utf-8")).get("python", {}).get("version", "3.12")
    major, minor = version.split(".")[:2]
    return f"cp{major}{minor}"


def pinned() -> str:
    m = PIN.search(REQUIREMENTS.read_text(encoding="utf-8"))
    if not m:
        raise SystemExit("plugin/requirements.txt has no openswmm== pin")
    return m.group(1)


def releases() -> dict[str, list[dict]]:
    with urllib.request.urlopen(PYPI, timeout=60) as r:  # noqa: S310 - a fixed https address
        return json.load(r).get("releases") or {}


def missing_platforms(files: list[dict], tag: str) -> list[str]:
    """The desktops a release has no wheel for (for the plugin's Python)."""
    wheels = [f["filename"] for f in files if f["filename"].endswith(".whl") and not f.get("yanked")]
    usable = [w for w in wheels if f"-{tag}-" in w or "-abi3-" in w or "py3-none" in w]
    return [name for name, rx in PLATFORMS.items() if not any(rx.search(w) for w in usable)]


def newest_installable(current: str) -> tuple[str | None, dict[str, list[str]]]:
    """The newest release past ``current`` with wheels for every desktop, and the newer
    releases passed over for missing wheels (and which)."""
    tag = python_tag()
    skipped: dict[str, list[str]] = {}
    for v in sorted(releases_cache(), key=version_key, reverse=True):
        if version_key(v) <= version_key(current):
            break
        files = releases_cache()[v]
        if not files or all(f.get("yanked") for f in files):
            continue
        gaps = missing_platforms(files, tag)
        if gaps:
            skipped[v] = gaps
            continue
        return v, skipped
    return None, skipped


_CACHE: dict | None = None


def releases_cache() -> dict:
    global _CACHE
    if _CACHE is None:
        _CACHE = releases()
    return _CACHE


def output(**values: str) -> None:
    """GitHub Actions step outputs (printed too)."""
    path = os.environ.get("GITHUB_OUTPUT")
    for k, v in values.items():
        print(f"{k}={v}")
        if path:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{k}={v}\n")


def bump_patch(v: str) -> str:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", v)
    if not m:
        raise SystemExit(f"plugin.json's version {v} isn't x.y.z")
    return f"{m.group(1)}.{m.group(2)}.{int(m.group(3)) + 1}"


def apply(version: str) -> str:
    old = pinned()
    REQUIREMENTS.write_text(PIN.sub(f"openswmm=={version}", REQUIREMENTS.read_text(encoding="utf-8")), encoding="utf-8")
    lock = json.loads(LOCK.read_text(encoding="utf-8")) if LOCK.is_file() else {"package": "openswmm"}
    lock.update({"version": version, "tested": None})
    LOCK.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")

    text = MANIFEST.read_text(encoding="utf-8")
    current = json.loads(text)["version"]
    new = bump_patch(current)
    # Edit the version line only, keeping the manifest's own formatting.
    text = re.sub(r'("version":\s*")' + re.escape(current) + '"', r"\g<1>" + new + '"', text, count=1)
    MANIFEST.write_text(text, encoding="utf-8")

    entry = f"## {new} - {date.today().isoformat()}\n\n- OpenSWMM engine {old} → {version} (automated: tests, contract and baselines passed).\n\n"
    log = CHANGELOG.read_text(encoding="utf-8") if CHANGELOG.is_file() else "# Changelog\n\n"
    head, sep, rest = log.partition("\n## ")
    CHANGELOG.write_text(head.rstrip() + "\n\n" + entry + (("## " + rest) if sep else ""), encoding="utf-8")
    return new


def lock() -> None:
    sys.path.insert(0, str(PLUGIN))
    from swmm6 import engine

    data = json.loads(LOCK.read_text(encoding="utf-8")) if LOCK.is_file() else {"package": "openswmm"}
    installed = engine.version()
    if installed != pinned():
        raise SystemExit(f"openswmm {installed} is installed, but requirements.txt pins {pinned()}")
    data.update({"version": installed, "catalog_revision": engine.catalog().revision(), "tested": date.today().isoformat()})
    LOCK.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"engine.lock.json: openswmm {installed}, catalog revision {data['catalog_revision']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true", help="look for a newer installable openswmm")
    g.add_argument("--apply", metavar="VERSION", help="move the pin to VERSION and bump the plugin")
    g.add_argument("--lock", action="store_true", help="record the installed engine in engine.lock.json")
    args = ap.parse_args()
    if args.check:
        current = pinned()
        latest, skipped = newest_installable(current)
        for v, gaps in skipped.items():
            print(f"openswmm {v} skipped: no wheel for {', '.join(gaps)}", file=sys.stderr)
        output(current=current, latest=latest or current, newer="true" if latest else "false", skipped=json.dumps(skipped))
    elif args.apply:
        new = apply(args.apply)
        output(plugin_version=new, engine_version=args.apply)
    else:
        lock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
