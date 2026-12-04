#!/usr/bin/env python3
"""Builds this plugin's own RustGIS registry: the RustGIS registry, plus the newest SWMM 6.

    python scripts/own_registry.py --out registry-site [--package dist/swmm6-0.4.0.rgplugin --tag v0.4.0]

RustGIS offers **Update** in the Plugin Manager when its registry lists a newer version of an
installed plugin. The RustGIS registry is curated, so a new SWMM 6 reaches it only after a
maintainer has reviewed it. This builds a registry RustGIS can be pointed at instead (Plugin
Manager › Settings › registry address) that is the RustGIS registry as it is now, every
plugin and its blocklist, with SWMM 6's entry replaced by the newest release here: Browse
shows everything it did, and Installed offers SWMM 6's updates the day they're released.

The release and engine-watch workflows publish it to this repository's ``registry`` branch,
read from https://raw.githubusercontent.com/scott-jeffers/swmm6-rustgis/registry/registry.json.

Without --package, it takes the newest release's .rgplugin from GitHub (with gh).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM = "https://plugins.rustgis.app/registry.json"
REPO = "scott-jeffers/swmm6-rustgis"
CATEGORIES = ["Hydrology", "Analysis", "Vector"]


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "swmm6-registry"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def newest_release() -> tuple[str, Path]:
    """The newest release with a package: its tag and the package, downloaded."""
    releases = json.loads(subprocess.run(["gh", "api", f"repos/{REPO}/releases?per_page=20"], check=True, capture_output=True, text=True).stdout)
    for rel in releases:
        if rel.get("draft"):
            continue
        asset = next((a for a in rel.get("assets", []) if a["name"].endswith(".rgplugin")), None)
        if asset:
            d = Path(tempfile.mkdtemp()) / asset["name"]
            url = f"repos/{REPO}/releases/assets/{asset['id']}"
            data = subprocess.run(["gh", "api", "-H", "Accept: application/octet-stream", url], check=True, capture_output=True).stdout
            d.write_bytes(data)
            return rel["tag_name"], d
    raise SystemExit("no release with a package")


def entry(package: Path, tag: str) -> dict:
    with zipfile.ZipFile(package) as z:
        name = next(n for n in z.namelist() if n.endswith("plugin.json") and n.count("/") <= 1)
        m = json.loads(z.read(name))
    data = package.read_bytes()
    e = {
        "id": m["id"],
        "name": m["name"],
        "version": m["version"],
        "description": m.get("description", ""),
        "author": m.get("author", ""),
        "homepage": m.get("homepage", ""),
        "license": m.get("license", ""),
        "permissions": m.get("permissions", []),
        "minRustgisVersion": m.get("minRustgisVersion"),
        "categories": CATEGORIES,
        "package": f"https://github.com/{REPO}/releases/download/{tag}/{package.name}",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "runtime": m.get("runtime", "process"),
    }
    if isinstance(m.get("python"), dict):
        e["python"] = m["python"].get("version", "3.12")
    if m.get("i18n"):
        e["i18n"] = m["i18n"]
    return {k: v for k, v in e.items() if v is not None}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--package", type=Path)
    ap.add_argument("--tag")
    args = ap.parse_args()
    if args.package:
        tag, package = args.tag or f"v{json.loads((ROOT / 'plugin' / 'plugin.json').read_text())['version']}", args.package
    else:
        tag, package = newest_release()
    ours = entry(package, tag)

    upstream = json.loads(get(UPSTREAM))
    plugins = []
    for p in upstream.get("plugins", []):
        if p.get("id") == ours["id"]:
            continue
        # Package addresses relative to the RustGIS registry, made absolute (one package, or
        # one per platform).
        for holder in [p, *(p.get("packages") or {}).values()]:
            if isinstance(holder, dict) and holder.get("package") and "://" not in holder["package"]:
                holder["package"] = urllib.parse.urljoin(UPSTREAM, holder["package"])
        plugins.append(p)
    plugins.append(ours)
    plugins.sort(key=lambda p: p.get("id", ""))
    try:
        blocklist = json.loads(get(urllib.parse.urljoin(UPSTREAM, "blocklist.json")))
    except Exception:  # noqa: BLE001 - an empty blocklist rather than none
        blocklist = {"blocked": []}

    args.out.mkdir(parents=True, exist_ok=True)
    registry = {"version": upstream.get("version", 1), "plugins": plugins}
    (args.out / "registry.json").write_text(json.dumps(registry, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.out / "blocklist.json").write_text(json.dumps(blocklist, indent=1) + "\n", encoding="utf-8")
    (args.out / "README.md").write_text(
        "# SWMM 6's RustGIS registry\n\nThe RustGIS plugin registry with the newest SWMM 6, built by "
        "scripts/own_registry.py. Point RustGIS at it in Plugins › Plugin Manager › Settings:\n\n"
        f"    https://raw.githubusercontent.com/{REPO}/registry/registry.json\n",
        encoding="utf-8",
    )
    print(f"{len(plugins)} plugins; {ours['id']} {ours['version']} from {ours['package']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
