"""Working sets and Group Edit (InfoWater Pro's Selection Sets and Domain plus Block Edit, for SWMM).

A working set is a named list of nodes, links and subcatchments, kept beside the model in
``<model>.swmm6-sets.json``: made from the map's selection, a query on any field of the model's
layers (inputs and results alike: ``peak_depth > 2``, ``status = Surcharged``), a trace up or
down the network, or the path between two nodes. Group Edit sets, scales or adds to one
attribute of every element of a set, through the engine, which checks the model before it
is saved.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import engine

KINDS = ("nodes", "links", "subcatchments")
KIND_OF = {"nodes": "node", "links": "link", "subcatchments": "subcatchment", "gages": "gage"}
OPS = ["=", "≠", "<", "≤", ">", "≥", "contains", "is empty", "is not empty"]
HOW = ["Set to", "Multiply by", "Add"]
#: Attributes Group Edit reaches that are not plain engine attributes.
XSECT = {"diameter": 1, "depth": 1, "geom1": 1, "geom2": 2, "geom3": 3, "geom4": 4, **{f"xsect_geom{i}": i for i in range(1, 5)}}


def path_for(inp: Path) -> Path:
    return inp.with_name(f"{inp.stem}.swmm6-sets.json")


def load(inp: Path) -> dict[str, dict]:
    p = path_for(inp)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _write(inp: Path, sets: dict[str, dict]) -> None:
    path_for(inp).write_text(json.dumps(sets, indent=1, ensure_ascii=False), encoding="utf-8")


def save(inp: Path, name: str, members: dict[str, list[str]], how: str) -> dict:
    name = re.sub(r"\s+", " ", name).strip()[:80]
    if not name:
        raise ValueError("Give the working set a name")
    entry = {k: sorted(set(members.get(k) or [])) for k in KINDS}
    if not any(entry.values()):
        raise ValueError("The working set would be empty")
    entry["how"] = how
    sets = load(inp)
    sets[name] = entry
    _write(inp, sets)
    return entry


def delete(inp: Path, name: str) -> None:
    sets = load(inp)
    if name not in sets:
        raise ValueError(f"No working set called {name}")
    del sets[name]
    _write(inp, sets)


def describe(entry: dict) -> str:
    parts = [f"{len(entry.get(k) or [])} {k}" for k in KINDS if entry.get(k)]
    return ", ".join(parts) + (f" ({entry['how']})" if entry.get("how") else "")


def _number(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def matches(value: Any, op: str, wanted: str) -> bool:
    """Whether a field value passes a query: numbers compared as numbers, the rest as text
    (case aside)."""
    empty = value is None or (isinstance(value, str) and not value.strip())
    if op == "is empty":
        return empty
    if op == "is not empty":
        return not empty
    if empty:
        return False
    a, b = _number(value), _number(wanted)
    if op == "contains":
        return wanted.strip().lower() in str(value).lower()
    if a is not None and b is not None:
        return {"=": a == b, "≠": a != b, "<": a < b, "≤": a <= b, ">": a > b, "≥": a >= b}.get(op, False)
    if b is not None and op in ("<", "≤", ">", "≥"):
        return False  # text against a number: neither more nor less
    s, w = str(value).strip().lower(), wanted.strip().lower()
    return {"=": s == w, "≠": s != w, "<": s < w, "≤": s <= w, ">": s > w, "≥": s >= w}.get(op, False)


def query(rows: list[dict], field_name: str, op: str, wanted: str) -> list[str]:
    """The names of rows whose field passes the query."""
    if op not in OPS:
        raise ValueError(f"The operator is one of {', '.join(OPS)}")
    if rows and not any(field_name in r for r in rows):
        raise ValueError(f"No field called {field_name}. Fields: {', '.join(sorted(rows[0]))[:600]}")
    return [str(r.get("name")) for r in rows if r.get("name") is not None and matches(r.get(field_name), op, wanted)]


@dataclass
class GroupEdit:
    changed: list[tuple[str, Any, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def lines(self, attr: str, kind: str) -> list[str]:
        out = [f"Changed {attr} of {len(self.changed)} {kind}" + (f"; {len(self.skipped)} skipped" if self.skipped else "") + "."]
        for name, old, new in self.changed[:15]:
            out.append(f"  {name}: {_show(old)} → {_show(new)}")
        if len(self.changed) > 15:
            out.append(f"  … and {len(self.changed) - 15} more")
        out += [f"  Skipped {s}" for s in self.skipped[:10]]
        return out


def _show(v: Any) -> str:
    return f"{v:.4g}" if isinstance(v, float) else str(v)


def writable(kind: str) -> list[str]:
    names = [a.name for a in engine.attributes(KIND_OF[kind]) if a.writable]
    return names + (list(XSECT) if kind == "links" else [])


def group_edit(inp: Path, kind: str, names: list[str] | None, attr: str, how: str, value: Any, backup: bool = True) -> GroupEdit:
    """Sets, scales or adds to one attribute of the named elements, in the .inp, checked by the
    engine (the old .inp kept as <model>.backup.inp)."""
    if kind not in KIND_OF:
        raise ValueError(f"Kind is one of {', '.join(KIND_OF)}")
    if how not in HOW:
        raise ValueError(f"How is one of {', '.join(HOW)}")
    attrs = {a.name: a for a in engine.attributes(KIND_OF[kind]) if a.writable}
    if attr not in attrs and not (kind == "links" and attr in XSECT):
        raise ValueError(f"{attr} isn't an attribute Group Edit can change on {kind}. It can change: {', '.join(writable(kind))}")
    if how != "Set to" and _number(value) is None:
        raise ValueError(f"{how} needs a number")
    result = GroupEdit()
    tmp = inp.with_name(f".{inp.stem}.swmm6-group.inp")
    with engine.Model.open(inp) as m:
        before = set(m.errors)
        if names is None:  # every element of the kind
            names = [str(e.id) for e in m.elements(KIND_OF[kind])]
        for name in names:
            if not m.has(KIND_OF[kind], name):
                result.skipped.append(f"{name}: not in the model")
                continue
            el = m.element(KIND_OF[kind], name)
            try:
                if attr in XSECT and attr not in attrs:
                    x = m.xsect(el)
                    if not x:
                        result.skipped.append(f"{name}: no cross-section")
                        continue
                    i = XSECT[attr]
                    old = x[f"xsect_geom{i}"]
                    new = _apply(old, how, value)
                    g = [x["xsect_geom1"], x["xsect_geom2"], x["xsect_geom3"], x["xsect_geom4"]]
                    g[i - 1] = new
                    m.set_xsect(el, x["xsect_shape"], *g)
                else:
                    a = attrs[attr]
                    cur = m.read(el, [a])
                    if attr not in cur:
                        result.skipped.append(f"{name}: its type has no {attr}")
                        continue
                    old = cur[attr]
                    new = _apply(old, how, value)
                    m.write_attr(el, a, new)
                    new = m.read(el, [a]).get(attr, new)
                if old != new:
                    result.changed.append((name, old, new))
            except Exception as e:  # noqa: BLE001 - say which and why, go on
                result.skipped.append(f"{name}: {e}")
        if not result.changed:
            if result.skipped:
                raise ValueError(f"Nothing changed: {'; '.join(result.skipped[:3])}")
            return result
        m.write(tmp)
    with engine.Model.open(tmp) as m:
        new_errors = [e for e in m.errors if e not in before]
    if new_errors:
        tmp.unlink(missing_ok=True)
        raise ValueError("The engine doesn't accept that: " + " | ".join(new_errors[:5]))
    if backup:
        shutil.copy2(inp, inp.with_name(f"{inp.stem}.backup.inp"))
    tmp.replace(inp)
    return result


def _apply(old: Any, how: str, value: Any) -> Any:
    if how == "Set to":
        if isinstance(old, (int, float)) and not isinstance(old, bool):
            n = _number(value)
            if n is None:
                raise ValueError(f"{value!r} isn't a number")
            return int(n) if isinstance(old, int) and n.is_integer() else n
        return value
    o, v = _number(old), float(value)
    if o is None:
        raise ValueError(f"{old!r} isn't a number")
    out = o * v if how == "Multiply by" else o + v
    return int(out) if isinstance(old, int) and float(out).is_integer() else round(out, 6)
