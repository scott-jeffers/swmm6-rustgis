"""The model's message board: what each tool did and found, kept beside the model.

InfoWater Pro's Message Board, for SWMM 6: runs (continuity, warnings, flooding), checks,
fixes, builds and comparisons each add an entry to ``<model>.swmm6-messages.jsonl``, which the
SWMM Model panel's Messages tab shows, newest first.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

MAX_ENTRIES = 200


def path_for(inp: Path) -> Path:
    return inp.with_name(f"{inp.stem}.swmm6-messages.jsonl")


def add(inp: Path, what: str, lines: list[str]) -> None:
    """Adds an entry: a title (Run, Check Model...) and its lines."""
    p = path_for(inp)
    entry = {"time": time.strftime("%Y-%m-%d %H:%M"), "what": what, "lines": [str(x) for x in lines if str(x).strip()][:60]}
    try:
        old = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
        keep = old[-(MAX_ENTRIES - 1) :]
        p.write_text("\n".join([*keep, json.dumps(entry, ensure_ascii=False)]) + "\n", encoding="utf-8")
    except OSError:
        pass  # a read-only folder: no board, nothing else lost


def entries(inp: Path) -> list[dict]:
    p = path_for(inp)
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def text(inp: Path, limit: int = 3900) -> str:
    """The board as text, newest first, cut to ``limit`` characters."""
    parts = []
    for e in reversed(entries(inp)):
        flagged = [ln for ln in e["lines"] if ln.startswith(("Error", "ERROR", "Warning", "WARNING"))]
        body = e["lines"][:6] + ([f"{len(flagged)} warnings and errors: see the report."] if len(flagged) > 3 else [])
        parts.append(f"{e['time']}  {e['what']}\n" + "\n".join(f"  {ln}" for ln in body))
        if sum(len(x) for x in parts) > limit:
            break
    s = "\n\n".join(parts)
    return s[:limit] if s else "No messages yet: they come as you build, check, fix and run the model."


def clear(inp: Path) -> None:
    path_for(inp).unlink(missing_ok=True)
