#!/usr/bin/env python3
"""Writes plugin/swmm6/examples.json: the Saturday-SWMM example models, for SWMM › Example Models.

    python scripts/examples_catalog.py PATH_TO_SATURDAY_SWMM_CHECKOUT

The examples are Saturday-SWMM's own (https://saturday-swmm.com, examples/ in its repository):
the same models, results, alternative scenario and GIS layers its viewer opens. This reads them
from a checkout and lists every file the plugin downloads, from GitHub at the checkout's commit
(so the files never change under a catalog), with its size; the cards' words are the viewer's
own (frontend/src/pages/ViewerHomePage.tsx). The Bellinge results are too big for git, so
Saturday-SWMM's website builds them; they are downloaded from there.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "plugin" / "swmm6" / "examples.json"
REPO = "scott-jeffers/saturday-swmm"
SITE = "https://saturday-swmm.com/viewer/examples/"

# The viewer's card key -> the example's folder in examples/ and how it opens here.
FOLDERS = {
    "lid": "LID_Sample",
    "drexel": "Drexel_Campus",
    "phl": "Philadelphia_Sanitary",
    "ext": "Exton_Stormwater",
    "1d": "Bellinge_SWMM",
    "2d": "Bellinge-2D",
}

# Results made here for an example Saturday-SWMM has none for (scripts/example_results.py),
# kept on this repository's example-results branch, at a commit.
RESULTS = {
    "2d": (
        "https://raw.githubusercontent.com/scott-jeffers/swmm6-rustgis/263899c6bb8bb90fcd6422b9518b09c8d2db0ce9/bellinge-2d/",
        ["BellingeSWMM_v021_nopervious.out", "BellingeSWMM_v021_nopervious.rpt", "BellingeSWMM_v021_nopervious.2d.npz"],
    ),
}

# The 2D example here is the repository's (a design storm, its mesh and rain files beside it):
# the website's is a run of the 29 June 2012 storm, whose 11 years of rain gauge records
# aren't published. It has no results until it's run.
BELLINGE_2D = {
    "title": "Bellinge 2D flood",
    "about": "The Bellinge network with a 156,000-triangle street surface mesh under a 40 mm design storm, "
    "with the results of an OpenSWMM 6 run: the street flooding's depth, velocity and hazard, its spread "
    "over time, and a 3D view.",
    "tags": ["2D surface mesh", "Street flooding", "OpenSWMM 6", "Results"],
}


def cards(src: Path) -> dict[str, dict]:
    """The viewer's example cards, by key."""
    text = (src / "frontend" / "src" / "pages" / "ViewerHomePage.tsx").read_text(encoding="utf-8")
    block = text[text.index("const EXAMPLE_CARDS") :]
    block = block[: block.index("\n]\n")]
    out = {}
    for m in re.finditer(r"\{\s*key: '([^']+)'(.*?)\n  \}", block, re.S):
        body = m.group(2)

        def field(name: str, body: str = body) -> str:
            f = re.search(rf"{name}: '((?:[^'\\]|\\.)*)'", body)
            return f.group(1).replace("\\'", "'") if f else ""

        tags = re.findall(r"'((?:[^'\\]|\\.)*)'", re.search(r"tags: \[(.*?)\]", body, re.S).group(1))
        out[m.group(1)] = {"title": field("title"), "place": field("place"), "size": field("size"), "about": field("about"), "tags": tags}
    return out


def head(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "swmm6-examples"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return int(r.headers["Content-Length"])


def credit(folder: Path) -> str:
    """The first lines of the example's attribution, as plain text."""
    p = folder / "ATTRIBUTION.md"
    if not p.is_file():
        return ""
    lines = []
    for line in p.read_text(encoding="utf-8").splitlines()[1:]:
        if line.startswith("#"):
            break
        line = re.sub(r"\*\*|`", "", line).strip()
        line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", line)
        if line:
            lines.append(line)
    return "\n".join(lines[:8])


def main() -> int:
    src = Path(sys.argv[1]).resolve()
    sha = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    raw = f"https://raw.githubusercontent.com/{REPO}/{sha}/examples/"
    words = cards(src)
    examples = []
    for key, dirname in FOLDERS.items():
        folder = src / "examples" / dirname
        card = {**words[key], **(BELLINGE_2D if key == "2d" else {})}
        files: list[dict] = []

        def add(rel: str, path: str | None = None, url: str | None = None, folder: Path = folder, files: list[dict] = files, dirname: str = dirname) -> None:
            f = folder / rel
            files.append({"url": url or raw + f"{dirname}/{rel}", "path": path or rel, "size": f.stat().st_size if f.is_file() else head(url)})

        if (folder / ".saturday-swmm.json").is_file():
            add(".saturday-swmm.json")
        if (folder / "ATTRIBUTION.md").is_file():
            add("ATTRIBUTION.md")
        entry: dict = {"key": key, **card, "credit": credit(folder), "folder": dirname.replace("_", " ").replace("-", " ")}
        if key == "1d":
            # The website's run of the model (its report step 5 minutes), with the model it ran.
            for ext in ("inp", "out", "rpt"):
                add(f"bellinge.{ext}", path=f"Bellinge.{ext}", url=SITE + f"bellinge.{ext}")
            entry["model"] = "Bellinge.inp"
        else:
            inp = next(p for p in folder.glob("*.inp") if not p.name.startswith("."))
            entry["model"] = inp.name
            for p in sorted(folder.iterdir()):
                if p.is_file() and (p.suffix in (".inp", ".out", ".rpt", ".2dm") or (key == "2d" and p.suffix == ".dat")):
                    add(p.name)
        if key in RESULTS:
            base, names = RESULTS[key]
            for name in names:
                add(name, url=base + name)
        # The alternative design, saved as a scenario to compare against.
        sc = folder / "scenarios.json"
        if sc.is_file():
            alt = next((s for s in json.loads(sc.read_text(encoding="utf-8"))["scenarios"] if s.get("parent")), None)
            if alt:
                rel = Path(alt["inp"])
                # Named as Save Scenario names them, in the folder it keeps them in.
                name = " ".join("".join(c for c in alt["name"].replace("/", "-") if c.isalnum() or c in " -_").split())
                stem = Path(entry["model"]).stem
                for ext in ("inp", "out"):
                    add(rel.with_suffix(f".{ext}").as_posix(), path=f"{stem} scenarios/{name}.{ext}")
                entry["scenario"] = {"name": name, "label": alt["name"], "description": alt.get("description", "")}
        # Background GIS layers, as the viewer opens them.
        gis, tiles = [], []
        lj = folder / "gis" / "layers.json"
        if lj.is_file():
            for layer in json.loads(lj.read_text(encoding="utf-8"))["layers"]:
                if layer.get("type") == "vector" and (folder / "gis" / "source" / f"{layer['id']}.geojson").is_file():
                    path = "gis/" + "".join(c for c in layer["name"] if c.isalnum() or c in " -_,").strip() + ".geojson"
                    add(f"gis/source/{layer['id']}.geojson", path=path)
                    gis.append({"path": path, "name": layer["name"], "visible": layer.get("visible", True), "style": layer.get("style", {})})
                elif layer.get("type") == "tiles" and (layer.get("web") or {}).get("kind") == "xyz":
                    tiles.append({"name": layer["name"], "url": layer["web"]["url"], "visible": layer.get("visible", False)})
        entry["gis"], entry["tiles"] = gis, tiles
        entry["files"] = files
        entry["bytes"] = sum(f["size"] for f in files)
        examples.append(entry)
        print(f"{key}: {card['title']}, {len(files)} files, {entry['bytes'] / 1e6:.1f} MB")
    catalog = {"source": f"https://github.com/{REPO}/tree/{sha}/examples", "examples": examples}
    OUT.write_text(json.dumps(catalog, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
