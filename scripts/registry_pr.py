#!/usr/bin/env python3
"""Opens the pull request that lists a new release in the RustGIS plugin registry.

    GH_TOKEN=<a token that can fork and push> python scripts/registry_pr.py --version 0.1.1 [--dry-run]

The registry (opengeos/rustgis-plugins) is curated: a maintainer reviews every version
before RustGIS users are offered it, so this opens a pull request and stops there. It:

1. forks opengeos/rustgis-plugins (once) and brings the fork's main up to date;
2. writes registry/<id>.json from dist/<id>.json (the release's package address and
   SHA-256), with this plugin's categories;
3. pushes a branch and opens the pull request, describing what changed and how it was
   tested; an older pull request of ours that is still open is closed as superseded.

It needs the gh CLI and a token in GH_TOKEN with permission to fork, push to the fork and
open pull requests (the REGISTRY_TOKEN secret in the workflows). GITHUB_TOKEN can't: it only
reaches this repository.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM = "opengeos/rustgis-plugins"
CATEGORIES = ["Hydrology", "Analysis", "Vector"]


def gh(*args: str, capture: bool = True) -> str:
    r = subprocess.run(["gh", *args], check=True, text=True, capture_output=capture)
    return r.stdout.strip() if capture else ""


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], check=True, cwd=cwd)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", required=True, help="the plugin version released (0.1.1)")
    ap.add_argument("--notes", default="", help="what changed, for the pull request")
    ap.add_argument("--dry-run", action="store_true", help="print what would be done")
    args = ap.parse_args()

    manifest = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))
    pid = manifest["id"]
    entry_path = ROOT / "dist" / f"{pid}.json"
    if not entry_path.is_file():
        print(f"error: no {entry_path.relative_to(ROOT)}: run python scripts/package.py --tag v{args.version} first", file=sys.stderr)
        return 1
    entry = json.loads(entry_path.read_text(encoding="utf-8"))
    entry["categories"] = CATEGORIES
    lock = json.loads((ROOT / "plugin" / "engine.lock.json").read_text(encoding="utf-8"))
    listed = subprocess.run(["gh", "api", f"repos/{UPSTREAM}/contents/registry/{pid}.json", "--silent"], capture_output=True).returncode == 0
    title = f"{'Update' if listed else 'Add'} {manifest['name']} {args.version}"
    body = "\n".join(
        [
            f"Updates **{manifest['name']}** (`{pid}`) to {args.version}.",
            "",
            args.notes or f"Engine: OpenSWMM {lock.get('version')} (catalog revision {lock.get('catalog_revision')}).",
            "",
            "This is a process plugin (Python), not sandboxed. How this release was tested, automatically, before this pull request:",
            "",
            "- unit and protocol tests on Windows, macOS (Intel and Apple silicon) and Linux;",
            "- the engine API contract (every engine path the plugin uses, checked against the engine's own catalog);",
            "- results against saved baselines for three models;",
            "- the package installed and run end to end in the latest RustGIS (`rustgis-cli` and the `rustgis` Python package).",
            "",
            "Permissions: `files` (the model, and the .rpt/.out written beside it), `edit` (the Open Model command adds layers;"
            " Style Results sets symbology), `network` (About › Updates reads https://pypi.org/pypi/openswmm/json via host.fetch).",
            "",
            f"Source: {manifest['homepage']}",
        ]
    )
    if args.dry_run:
        print(json.dumps(entry, indent=2))
        print(title)
        print(body)
        return 0

    # Let git push with the same token as gh (GH_TOKEN).
    gh("auth", "setup-git", capture=False)
    me = gh("api", "user", "--jq", ".login")
    gh("repo", "fork", UPSTREAM, "--clone=false", capture=False)
    fork = f"{me}/{UPSTREAM.split('/')[1]}"
    gh("api", "-X", "POST", f"repos/{fork}/merge-upstream", "-f", "branch=main", capture=False)
    branch = f"{pid}-{args.version}"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "registry"
        gh("repo", "clone", fork, str(work), "--", "--depth", "1", capture=False)
        git("switch", "-c", branch, cwd=work)
        (work / "registry" / f"{pid}.json").write_text(json.dumps(entry, indent=2) + "\n", encoding="utf-8")
        git("add", f"registry/{pid}.json", cwd=work)
        git("-c", "user.name=swmm6-bot", "-c", "user.email=swmm6-bot@users.noreply.github.com", "commit", "-m", f"{title}", cwd=work)
        git("push", "--force", "origin", branch, cwd=work)
    # Close our older pull requests that this one supersedes; reuse one for this version.
    existing = None
    for pr in json.loads(gh("pr", "list", "--repo", UPSTREAM, "--author", me, "--state", "open", "--json", "number,headRefName,url")):
        if pr["headRefName"] == branch:
            existing = pr["url"]
        elif pr["headRefName"].startswith(f"{pid}-"):
            gh("pr", "close", str(pr["number"]), "--repo", UPSTREAM, "--comment", f"Superseded by {title}.", capture=False)
    url = existing or gh("pr", "create", "--repo", UPSTREAM, "--head", f"{me}:{branch}", "--base", "main", "--title", title, "--body", body)
    print(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
