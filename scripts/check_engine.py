#!/usr/bin/env python3
"""Checks the installed OpenSWMM engine against what the plugin relies on, and reports what
changed in its API since the last snapshot.

    python scripts/check_engine.py                        # print the report; exit 1 if incompatible
    python scripts/check_engine.py --markdown report.md   # also write it as Markdown (a PR body)
    python scripts/check_engine.py --json report.json     # and as JSON (for the workflow)
    python scripts/check_engine.py --snapshot             # save the engine's API as engine/catalog-snapshot.json

The report has three parts:

1. The contract: every catalog path in plugin/swmm6/engine.py's CONTRACT, resolved in the
   installed engine's catalog: there, renamed (still works) or missing (the plugin breaks).
2. The layers: attributes that will appear in, or disappear from, the plugin's layers,
   because the engine's catalog lists them (that's automatic: no code change needed).
3. The API diff: every catalog member added, removed or changed since the snapshot, so a
   reviewer can see at a glance what the engine release did.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugin"))
SNAPSHOT = ROOT / "engine" / "catalog-snapshot.json"

from swmm6 import engine  # noqa: E402

#: The catalog fields that matter for a member's contract.
MEMBER_KEYS = ("form", "type", "access", "units", "returns", "params")


def snapshot() -> dict:
    """The installed engine's API, as the catalog lists it, in a stable form."""
    cat = engine.catalog().load()
    members = {}
    for m in cat["members"]:
        members[m["path"]] = {k: m[k] for k in MEMBER_KEYS if k in m}
    return {
        "openswmm": engine.version(),
        "catalog_revision": cat.get("revision"),
        "renamed": cat.get("renamed", {}),
        "removed": cat.get("removed", {}),
        "targets": sorted(cat["targets"]),
        "members": dict(sorted(members.items())),
        "attributes": {k: [a.name for a in engine.attributes(k)] for k in engine.KINDS},
    }


def diff(old: dict, new: dict) -> dict:
    om, nm = old.get("members", {}), new.get("members", {})
    changed = {p: {"was": om[p], "now": nm[p]} for p in sorted(set(om) & set(nm)) if om[p] != nm[p]}
    attrs = {}
    for kind in engine.KINDS:
        a, b = set(old.get("attributes", {}).get(kind, [])), set(new.get("attributes", {}).get(kind, []))
        if a != b:
            attrs[kind] = {"added": sorted(b - a), "removed": sorted(a - b)}
    return {
        "from": old.get("openswmm"),
        "to": new.get("openswmm"),
        "targets_added": sorted(set(new.get("targets", [])) - set(old.get("targets", []))),
        "targets_removed": sorted(set(old.get("targets", [])) - set(new.get("targets", []))),
        "members_added": sorted(set(nm) - set(om)),
        "members_removed": sorted(set(om) - set(nm)),
        "members_changed": changed,
        "renamed_new": {k: v for k, v in new.get("renamed", {}).items() if k not in old.get("renamed", {})},
        "removed_new": {k: v for k, v in new.get("removed", {}).items() if k not in old.get("removed", {})},
        "attributes": attrs,
    }


def markdown(contract: engine.ContractReport, d: dict | None) -> str:
    lines = [f"## OpenSWMM {contract.version}", ""]
    lines.append(f"Catalog revision {contract.catalog_revision} (the plugin was written for {engine.CATALOG_REVISION}).")
    lines.append("")
    lines.append("### Contract")
    lines.append("")
    if contract.compatible and not contract.renamed:
        lines.append(f"All {len(engine.CONTRACT)} engine paths the plugin relies on are there, unchanged. ✅")
    else:
        if contract.renamed:
            lines.append("Renamed (they still work through the catalog; update `CONTRACT` and the code to the new names):")
            lines += [f"- `{a}` → `{b}`" for a, b in contract.renamed.items()]
        if contract.missing:
            lines.append("**Missing — the plugin needs a fix before this engine can ship:** ❌")
            lines += [f"- `{a}`: {b}" for a, b in contract.missing.items()]
    if d is not None:
        lines += ["", f"### Changes since OpenSWMM {d['from']}", ""]
        if d["attributes"]:
            lines.append("Layer fields (automatic, from the catalog):")
            for kind, ch in d["attributes"].items():
                if ch["added"]:
                    lines.append(f"- {kind}: new fields {', '.join(f'`{x}`' for x in ch['added'])}")
                if ch["removed"]:
                    lines.append(f"- {kind}: fields gone {', '.join(f'`{x}`' for x in ch['removed'])}")
            lines.append("")
        for key, label in (("renamed_new", "Renamed in the catalog"), ("removed_new", "Removed from the catalog")):
            if d[key]:
                lines.append(f"{label}:")
                lines += [f"- `{a}`: {b}" for a, b in d[key].items()]
                lines.append("")
        counts = (
            f"{len(d['members_added'])} members added, {len(d['members_removed'])} removed, {len(d['members_changed'])} changed; "
            f"{len(d['targets_added'])} targets added, {len(d['targets_removed'])} removed."
        )
        lines.append(f"API: {counts}")
        if d["members_added"] or d["members_removed"] or d["members_changed"]:
            lines += ["", "<details><summary>The API diff</summary>", ""]
            lines += [f"- added `{p}`" for p in d["members_added"][:300]]
            lines += [f"- removed `{p}`" for p in d["members_removed"][:300]]
            for p, ch in list(d["members_changed"].items())[:300]:
                lines.append(f"- changed `{p}`: {json.dumps(ch['was'])} → {json.dumps(ch['now'])}")
            lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def main() -> int:
    # The report has ✅ and ❌; Windows consoles default to cp1252.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--markdown", type=Path, help="write the report as Markdown")
    ap.add_argument("--json", type=Path, help="write the report as JSON")
    ap.add_argument("--snapshot", action="store_true", help="save the installed engine's API as the new snapshot")
    args = ap.parse_args()

    contract = engine.check_contract()
    if not contract.compatible and "openswmm.engine.catalog" in contract.missing:
        text = markdown(contract, None)
        print(text)
        if args.markdown:
            args.markdown.write_text(text, encoding="utf-8")
        if args.json:
            args.json.write_text(json.dumps({"contract": contract.to_dict(), "diff": None}, indent=1) + "\n", encoding="utf-8")
        return 1
    new = snapshot()
    old = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.is_file() else None
    d = diff(old, new) if old and old.get("openswmm") != new["openswmm"] else None
    text = markdown(contract, d)
    print(text)
    if args.markdown:
        args.markdown.write_text(text, encoding="utf-8")
    if args.json:
        args.json.write_text(json.dumps({"contract": contract.to_dict(), "diff": d}, indent=1) + "\n", encoding="utf-8")
    if args.snapshot:
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(new, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Saved {SNAPSHOT.relative_to(ROOT)}")
    return 0 if contract.compatible else 1


if __name__ == "__main__":
    sys.exit(main())
