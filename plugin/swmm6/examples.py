"""The Saturday-SWMM example models: their catalog, and downloading one.

examples.json (written by scripts/examples_catalog.py) lists each example's words, files (from
Saturday-SWMM's GitHub repository at a fixed commit, and its website for the Bellinge results),
alternative scenario and GIS layers. A download goes to a folder of the example's own, in
Documents/SWMM 6 Examples; files already there are kept, so an example opens again without the
network and with the changes made to it.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CATALOG = HERE / "examples.json"
MILL_CREEK = "Mill Creek demo (built in)"


def catalog() -> list[dict[str, Any]]:
    return json.loads(CATALOG.read_text(encoding="utf-8"))["examples"]


def source() -> str:
    return json.loads(CATALOG.read_text(encoding="utf-8"))["source"]


def label(e: dict[str, Any]) -> str:
    """The example's line in the Example Models list: what it is, where, and its download."""
    city = e["place"].split(",")[0]
    return f"{e['title']} ({city}, {e['bytes'] / 1e6:.0f} MB)" if e["bytes"] >= 1e6 else f"{e['title']} ({city}, under 1 MB)"


def choices() -> list[str]:
    return [MILL_CREEK] + [label(e) for e in catalog()]


def find(chosen: str) -> dict[str, Any] | None:
    """The example a choice names (its label, title or key, any case); None for Mill Creek."""
    c = chosen.strip().lower()
    if not c or c.startswith("mill creek"):
        return None
    for e in catalog():
        if c in (label(e).lower(), e["title"].lower(), e["key"].lower()) or label(e).lower().startswith(c):
            return e
    raise ValueError(f"No example called '{chosen}'. The examples: {', '.join(choices())}")


def home() -> Path:
    """Where examples are downloaded: SWMM6_EXAMPLES, else Documents/SWMM 6 Examples."""
    if os.environ.get("SWMM6_EXAMPLES"):
        return Path(os.environ["SWMM6_EXAMPLES"]).expanduser()
    docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "SWMM 6 Examples"


def folder(e: dict[str, Any], root: Path | None = None) -> Path:
    return (root or home()) / e["folder"]


def missing(e: dict[str, Any], root: Path | None = None) -> list[dict[str, Any]]:
    """The example's files not yet downloaded. A file there is whole (each is written beside
    it first, then put in place) and may have been changed since, by a run or an edit: kept."""
    where = folder(e, root)
    return [f for f in e["files"] if not (where / f["path"]).is_file()]


Fetch = Callable[[str], bytes]


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "swmm6-rustgis"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def download(e: dict[str, Any], root: Path | None = None, progress: Callable[[str], None] = lambda _: None, fetch: Fetch = _fetch) -> tuple[Path, int]:
    """Downloads the files of the example not yet in its folder. Returns the folder and the
    number of bytes downloaded."""
    where = folder(e, root)
    todo = missing(e, root)
    total = sum(f["size"] for f in todo)
    done = 0
    for f in todo:
        progress(f"Downloading {e['title']}: {f['path']} ({done / 1e6:.0f} of {total / 1e6:.0f} MB)")
        try:
            data = fetch(f["url"])
        except OSError as err:
            raise ValueError(
                f"Couldn't download {f['path']} of {e['title']} ({err}). Check the internet connection and try again: what's downloaded is kept."
            ) from err
        if len(data) != f["size"]:
            raise ValueError(f"{f['path']} of {e['title']} came in at {len(data)} bytes, not {f['size']}: try again")
        target = where / f["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        part.write_bytes(data)
        part.replace(target)
        done += len(data)
    return where, done
