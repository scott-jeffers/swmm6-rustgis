"""A .inp file as sections of rows, for edits that change a model's structure.

inpfile.Inp edits one object at a time, keeping every comment, for the model explorer. The
model-building tools change many objects at once (merge nodes, split conduits, write a new
model), so this keeps each section's lines in a list, edits rows in place, and writes the
file once. Comment lines and blank lines stay where they were.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path

#: Sections that name a node in a column (section -> the columns, 0-based, that hold a node).
NODE_COLUMNS: dict[str, tuple[int, ...]] = {
    "JUNCTIONS": (0,),
    "OUTFALLS": (0,),
    "DIVIDERS": (0,),
    "STORAGE": (0,),
    "CONDUITS": (1, 2),
    "PUMPS": (1, 2),
    "ORIFICES": (1, 2),
    "WEIRS": (1, 2),
    "OUTLETS": (1, 2),
    "INFLOWS": (0,),
    "DWF": (0,),
    "RDII": (0,),
    "TREATMENT": (0,),
    "COORDINATES": (0,),
}
NODE_SECTIONS = ("JUNCTIONS", "OUTFALLS", "DIVIDERS", "STORAGE")
LINK_SECTIONS = ("CONDUITS", "PUMPS", "ORIFICES", "WEIRS", "OUTLETS")
#: Sections keyed by a link's name in their first column.
LINK_KEYED = ("XSECTIONS", "LOSSES", "VERTICES")


def tokens(line: str) -> list[str]:
    s = line.split(";", 1)[0]
    return [t.strip('"') if t.startswith('"') else t for t in re.findall(r'"[^"]*"|\S+', s)]


def is_row(line: str) -> bool:
    s = line.strip()
    return bool(s) and not s.startswith(";")


def fmt(parts: list[object]) -> str:
    out = []
    for p in parts:
        s = "*" if p is None or p == "" else (_num(p) if isinstance(p, float) else str(p))
        if " " in s and not s.startswith('"'):
            s = f'"{s}"'
        out.append(f"{s:<16}")
    return " ".join(out).rstrip()


def _num(v: float) -> str:
    if v != v:  # NaN
        return "0"
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return s if s not in ("-0", "") else "0"


class Doc:
    """The file as an ordered list of sections, each a list of lines."""

    def __init__(self, text: str = ""):
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.preamble: list[str] = []
        self.sections: dict[str, list[str]] = {}
        self.titles: dict[str, str] = {}
        cur: list[str] | None = None
        for line in text.splitlines():
            m = re.match(r"^\s*\[([^\]]+)\]", line)
            if m:
                key = m.group(1).strip().upper()
                self.titles[key] = line.strip()
                cur = self.sections.setdefault(key, [])
                continue
            (cur if cur is not None else self.preamble).append(line)

    @classmethod
    def read(cls, path: Path) -> Doc:
        return cls(path.read_text(encoding="utf-8", errors="replace"))

    def text(self) -> str:
        out = list(self.preamble)
        for key, lines in self.sections.items():
            out.append(self.titles.get(key, f"[{key}]"))
            body = list(lines)
            while body and not body[-1].strip():
                body.pop()
            out += body
            out.append("")
        return self.newline.join(out).rstrip() + self.newline

    def write(self, path: Path) -> None:
        path.write_text(self.text(), encoding="utf-8")

    # -- rows -----------------------------------------------------------------------

    def rows(self, section: str) -> Iterator[list[str]]:
        for line in self.sections.get(section, []):
            if is_row(line):
                yield tokens(line)

    def first(self, section: str, name: str) -> list[str] | None:
        for r in self.rows(section):
            if r and r[0] == name:
                return r
        return None

    def add(self, section: str, parts: list[object], header: str | None = None) -> None:
        lines = self.sections.get(section)
        if lines is None:
            lines = self.sections[section] = [";;" + header.lstrip(";")] if header else []
            self.titles[section] = f"[{section}]"
        while lines and not lines[-1].strip():
            lines.pop()
        lines.append(fmt(parts))

    def drop(self, section: str, keep: Callable[[list[str]], bool]) -> int:
        """Removes the rows of a section for which ``keep`` is false; returns how many."""
        lines = self.sections.get(section)
        if not lines:
            return 0
        kept, gone = [], 0
        for line in lines:
            if is_row(line) and not keep(tokens(line)):
                gone += 1
                continue
            kept.append(line)
        self.sections[section] = kept
        return gone

    def edit(self, section: str, change: Callable[[list[str]], list[object] | None]) -> int:
        """Rewrites rows of a section: ``change`` returns the row's new parts, or None to keep
        the line as it was. Returns how many rows changed."""
        lines = self.sections.get(section)
        if not lines:
            return 0
        n = 0
        for i, line in enumerate(lines):
            if not is_row(line):
                continue
            old = tokens(line)
            new = change(list(old))
            if new is not None and [str(x) for x in new] != old:
                comment = line.split(";", 1)[1] if ";" in line and not line.strip().startswith(";") else ""
                lines[i] = fmt(new) + (f" ;{comment}" if comment else "")
                n += 1
        return n

    # -- the network ------------------------------------------------------------------

    def node_names(self) -> list[str]:
        return [r[0] for s in NODE_SECTIONS for r in self.rows(s) if r]

    def links(self) -> dict[str, tuple[str, str, str]]:
        """{name: (section, from, to)}"""
        return {r[0]: (s, r[1], r[2]) for s in LINK_SECTIONS for r in self.rows(s) if len(r) >= 3}

    def coords(self) -> dict[str, tuple[float, float]]:
        out = {}
        for r in self.rows("COORDINATES"):
            if len(r) >= 3:
                try:
                    out[r[0]] = (float(r[1]), float(r[2]))
                except ValueError:
                    pass
        return out

    def vertices(self) -> dict[str, list[tuple[float, float]]]:
        out: dict[str, list[tuple[float, float]]] = {}
        for r in self.rows("VERTICES"):
            if len(r) >= 3:
                try:
                    out.setdefault(r[0], []).append((float(r[1]), float(r[2])))
                except ValueError:
                    pass
        return out

    def rename_node(self, old: str, new: str) -> None:
        """Points every reference to node ``old`` at ``new`` (links, inflows, outlets...)."""
        for section, cols in NODE_COLUMNS.items():

            def change(r: list[str], cols: tuple[int, ...] = cols) -> list[object] | None:
                if not any(c < len(r) and r[c] == old for c in cols):
                    return None
                return [new if (k in cols and v == old) else v for k, v in enumerate(r)]

            self.edit(section, change)
        self.edit("SUBCATCHMENTS", lambda r: [*r[:2], new, *r[3:]] if len(r) > 2 and r[2] == old else None)

    def remove_node(self, name: str) -> None:
        for s in (*NODE_SECTIONS, "COORDINATES", "INFLOWS", "DWF", "RDII", "TREATMENT"):
            self.drop(s, lambda r: not r or r[0] != name)

    def remove_link(self, name: str) -> None:
        for s in (*LINK_SECTIONS, *LINK_KEYED):
            self.drop(s, lambda r: not r or r[0] != name)
