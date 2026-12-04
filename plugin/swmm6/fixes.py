"""Connectivity review and fixes on a model's .inp (InfoWater Pro's Network Review tools, for SWMM).

Finds, within a tolerance in the model's map units:

- **close nodes**: two nodes nearly on top of each other (a manhole digitized twice). Fix:
  merge them, keeping the one with more links (its name, its data), the other's links and
  loads moved to it;
- **split candidates**: a node lying on a conduit's line that the conduit doesn't connect.
  Fix: split the conduit there, so the node joins it (inverts interpolated along the pipe);
- **orphan nodes**: nodes no link touches and nothing drains to. Fix: remove them;
- **parallel conduits**: two links between the same pair of nodes (review: a twin pipe, or
  one digitized twice);
- **crossing conduits**: conduit lines that cross with no node between them (review: sewers
  often cross at different depths, so these are listed, not changed);
- **flow direction**: conduits drawn against the flow. A network of pipes from GIS is drawn in
  whatever direction its editor clicked; water runs toward the outfalls, so each conduit is
  turned to point toward the nearest outfall along the network (and, between two nodes as far
  from it, downhill by invert). Fix: turn them round;
- **no outfall**: parts of the network that reach no outfall. Fix: their lowest node becomes
  an outfall;
- **outfall connections**: SWMM outfalls take one link, flowing in (ERROR 141 otherwise).
  Fix: the node becomes a junction, with a short conduit to a new outfall beside it.

``review`` lists them; ``apply`` makes the fixes chosen and returns what it did.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from shapely import STRtree
from shapely.geometry import LineString, Point

from .inptext import LINK_SECTIONS, NODE_SECTIONS, Doc, tokens

KINDS = (
    "close nodes",
    "split candidates",
    "orphan nodes",
    "flow direction",
    "no outfall",
    "outfall connections",
    "parallel conduits",
    "crossing conduits",
)
FIXABLE = ("close nodes", "split candidates", "orphan nodes", "flow direction", "no outfall", "outfall connections")


@dataclass
class Finding:
    kind: str
    element: str  # the node or link it is about
    other: str  # the node or link it involves
    detail: str
    at: tuple[float, float]  # model coordinates
    element_kind: str = "node"


@dataclass
class Review:
    findings: list[Finding] = field(default_factory=list)

    def count(self, kind: str) -> int:
        return sum(1 for f in self.findings if f.kind == kind)


def _lines(d: Doc) -> dict[str, list[tuple[float, float]]]:
    xy = d.coords()
    verts = d.vertices()
    out = {}
    for name, (_, a, b) in d.links().items():
        if a in xy and b in xy:
            out[name] = [xy[a], *verts.get(name, []), xy[b]]
    return out


def _referenced(d: Doc) -> set[str]:
    """Nodes something other than a link refers to: subcatchment outlets, inflows, dividers."""
    out = set()
    for r in d.rows("SUBCATCHMENTS"):
        if len(r) > 2:
            out.add(r[2])
    for s in ("INFLOWS", "DWF", "RDII", "TREATMENT"):
        out |= {r[0] for r in d.rows(s) if r}
    for r in d.rows("OUTFALLS"):
        if len(r) > 5:
            out.add(r[5])
    return out


def review(d: Doc, tol: float) -> Review:
    rv = Review()
    xy = d.coords()
    links = d.links()
    lines = _lines(d)
    degree: dict[str, int] = {}
    for _, a, b in links.values():
        degree[a] = degree.get(a, 0) + 1
        degree[b] = degree.get(b, 0) + 1
    nodes = [n for n in d.node_names() if n in xy]

    # Close nodes: a grid of tol-sized cells.
    cell = max(tol, 1e-9)
    grid: dict[tuple[int, int], list[str]] = {}
    for n in nodes:
        x, y = xy[n]
        grid.setdefault((int(x // cell), int(y // cell)), []).append(n)
    seen = set()
    for n in nodes:
        x, y = xy[n]
        gx, gy = int(x // cell), int(y // cell)
        for i in (gx - 1, gx, gx + 1):
            for j in (gy - 1, gy, gy + 1):
                for m in grid.get((i, j), ()):
                    if m == n or (m, n) in seen:
                        continue
                    dist = math.dist(xy[n], xy[m])
                    if dist <= tol:
                        seen.add((n, m))
                        keep, drop = (n, m) if (degree.get(n, 0), -len(n)) >= (degree.get(m, 0), -len(m)) else (m, n)
                        rv.findings.append(Finding("close nodes", drop, keep, f"{dist:.2f} apart: merge {drop} into {keep}", xy[drop]))

    # Split candidates and crossings: conduits as lines.
    names = [n for n in lines if links[n][0] == "CONDUITS"]
    geoms = [LineString(lines[n]) for n in names]
    tree = STRtree(geoms) if geoms else None
    if tree is not None:
        for n in nodes:
            p = Point(xy[n])
            for k in tree.query(p.buffer(tol)):
                lk = names[int(k)]
                _, a, b = links[lk]
                if n in (a, b):
                    continue
                g = geoms[int(k)]
                t = g.project(p)
                if g.distance(p) <= tol and tol < t < g.length - tol:
                    rv.findings.append(Finding("split candidates", n, lk, f"on conduit {lk}, {t:.1f} from {a}: split it there", xy[n]))
        done = set()
        for i, g in enumerate(geoms):
            for k in tree.query(g):
                j = int(k)
                if j <= i or (i, j) in done:
                    continue
                done.add((i, j))
                _, a1, b1 = links[names[i]]
                _, a2, b2 = links[names[j]]
                if {a1, b1} & {a2, b2}:
                    continue
                inter = g.intersection(geoms[j])
                if not inter.is_empty and inter.geom_type in ("Point", "MultiPoint"):
                    pt = inter if inter.geom_type == "Point" else inter.geoms[0]
                    rv.findings.append(Finding("crossing conduits", names[i], names[j], f"crosses {names[j]} with no node between them", (pt.x, pt.y), "link"))

    # Parallel links.
    pairs: dict[frozenset, list[str]] = {}
    for name, (_, a, b) in links.items():
        pairs.setdefault(frozenset((a, b)), []).append(name)
    for pair, group in pairs.items():
        if len(group) > 1 and len(pair) == 2:
            a, b = sorted(pair)
            mid = lines.get(group[0])
            at = mid[len(mid) // 2] if mid else xy.get(a, (0.0, 0.0))
            rv.findings.append(Finding("parallel conduits", group[1], group[0], f"{', '.join(group)} all join {a} and {b}", at, "link"))

    # Flow toward the outfalls.
    for f in _direction(d)[0]:
        rv.findings.append(f)

    # Orphans.
    used = _referenced(d)
    for n in nodes:
        if degree.get(n, 0) == 0 and n not in used:
            rv.findings.append(Finding("orphan nodes", n, "", "no link touches it and nothing drains to it: remove it", xy[n]))
    return rv


def apply(d: Doc, rv: Review, kinds: set[str]) -> list[str]:
    """Makes the fixes of the kinds chosen. Returns what was done, a line each."""
    done: list[str] = []
    if "close nodes" in kinds:
        merged: dict[str, str] = {}
        for f in rv.findings:
            if f.kind != "close nodes":
                continue
            keep = merged.get(f.other, f.other)
            drop = f.element
            if drop in merged or drop == keep:
                continue
            _merge_node(d, drop, keep)
            merged[drop] = keep
            done.append(f"Merged node {drop} into {keep}.")
        # Links that now join a node to itself go.
        for name, (_, a, b) in list(d.links().items()):
            if a == b:
                d.remove_link(name)
                done.append(f"Removed link {name}: both its ends were merged into {a}.")
    if "split candidates" in kinds:
        split_links: set[str] = set()
        for f in rv.findings:
            if f.kind != "split candidates" or f.other in split_links:
                continue
            if f.other not in d.links() or f.element not in d.coords():
                continue
            new = _split(d, f.other, f.element)
            split_links.add(f.other)
            done.append(f"Split conduit {f.other} at node {f.element} (new conduit {new}).")
    if "orphan nodes" in kinds:
        linked = {n for _, a, b in d.links().values() for n in (a, b)}
        present = set(d.node_names())
        for f in rv.findings:
            if f.kind == "orphan nodes" and f.element not in linked and f.element in present:
                d.remove_node(f.element)
                done.append(f"Removed orphan node {f.element}.")
    if "no outfall" in kinds:
        made = _outfalls_for_parts(d)
        done += [f"Made {n}, the lowest node of a part that reached no outfall, an outfall." for n in made]
    if "flow direction" in kinds:
        turned = _turn(d, _direction(d)[1])
        done += [f"Turned conduit {n} round, to flow toward its outfall." for n in turned]
    if "outfall connections" in kinds:
        done += _fix_outfalls(d)
    return done


def _graph(d: Doc) -> tuple[dict[str, list[tuple[str, str]]], dict[str, float], set[str]]:
    adj: dict[str, list[tuple[str, str]]] = {}
    for name, (_, a, b) in d.links().items():
        adj.setdefault(a, []).append((b, name))
        adj.setdefault(b, []).append((a, name))
    return adj, _inverts(d), {r[0] for r in d.rows("OUTFALLS") if r}


def _hops(adj: dict, sources: set[str]) -> dict[str, int]:
    from collections import deque

    dist = {s: 0 for s in sources}
    q = deque(sources)
    while q:
        n = q.popleft()
        for m, _ in adj.get(n, ()):
            if m not in dist:
                dist[m] = dist[n] + 1
                q.append(m)
    return dist


def _direction(d: Doc) -> tuple[list[Finding], list[str]]:
    """Conduits pointing away from their outfall: (findings, names)."""
    adj, inv, outfalls = _graph(d)
    if not outfalls:
        return [], []
    dist = _hops(adj, outfalls)
    xy = d.coords()
    found, names = [], []
    for name, (sec, a, b) in d.links().items():
        if sec != "CONDUITS" or a not in dist or b not in dist:
            continue
        wrong = dist[b] > dist[a] or (dist[a] == dist[b] and inv.get(b, 0.0) > inv.get(a, 0.0) + 1e-6)
        if b in outfalls and a not in outfalls:
            wrong = False
        if a in outfalls and b not in outfalls:
            wrong = True
        if wrong:
            names.append(name)
            at = ((xy[a][0] + xy[b][0]) / 2, (xy[a][1] + xy[b][1]) / 2) if a in xy and b in xy else (0.0, 0.0)
            found.append(Finding("flow direction", name, a, f"runs from {a} to {b}, away from its outfall: turn it round", at, "link"))
    unreached = [n for n in d.node_names() if n in adj and n not in dist]
    if unreached:
        parts = _parts(adj, unreached)
        for part in parts:
            low = min(part, key=lambda n: inv.get(n, 0.0))
            found.append(
                Finding("no outfall", low, "", f"a part of {len(part)} nodes reaches no outfall: make its lowest node, {low}, one", xy.get(low, (0.0, 0.0)))
            )
    for o in outfalls:
        k = len(adj.get(o, ()))
        out_links = [n for n, (_, a, _b) in d.links().items() if a == o]
        if k > 1 or out_links:
            found.append(Finding("outfall connections", o, "", f"{k} links: an outfall takes one, flowing in. Give it its own outfall", xy.get(o, (0.0, 0.0))))
    return found, names


def _parts(adj: dict, nodes: list[str]) -> list[list[str]]:
    left = set(nodes)
    parts = []
    while left:
        start = left.pop()
        part, stack = [start], [start]
        while stack:
            n = stack.pop()
            for m, _ in adj.get(n, ()):
                if m in left:
                    left.discard(m)
                    part.append(m)
                    stack.append(m)
        parts.append(part)
    return parts


def _outfalls_for_parts(d: Doc) -> list[str]:
    adj, inv, outfalls = _graph(d)
    dist = _hops(adj, outfalls) if outfalls else {}
    unreached = [n for n in d.node_names() if n in adj and n not in dist]
    made = []
    for part in _parts(adj, unreached):
        low = min(part, key=lambda n: inv.get(n, 0.0))
        _make_outfall(d, low)
        made.append(low)
    return made


def _make_outfall(d: Doc, name: str) -> None:
    row = d.first("JUNCTIONS", name) or d.first("STORAGE", name) or d.first("DIVIDERS", name)
    elev = row[1] if row and len(row) > 1 else "0"
    for s in ("JUNCTIONS", "STORAGE", "DIVIDERS"):
        d.drop(s, lambda r, s=s: not r or r[0] != name)
    d.add("OUTFALLS", [name, elev, "FREE", "", "NO"])


def _turn(d: Doc, names: list[str]) -> list[str]:
    todo = set(names)
    if not todo:
        return []

    def flip(r: list[str]) -> list[object] | None:
        if r[0] not in todo:
            return None
        r = list(r)
        r[1], r[2] = r[2], r[1]
        if len(r) > 6:
            r[5], r[6] = r[6], r[5]
        return r

    d.edit("CONDUITS", flip)
    verts = d.vertices()
    d.drop("VERTICES", lambda r: not r or r[0] not in todo)
    for n in names:
        for x, y in reversed(verts.get(n, [])):
            d.add("VERTICES", [n, round(x, 4), round(y, 4)])
    return sorted(todo)


def _fix_outfalls(d: Doc) -> list[str]:
    adj, inv, outfalls = _graph(d)
    xy = d.coords()
    done = []
    links = d.links()
    for o in sorted(outfalls):
        out_links = [n for n, (_, a, _b) in links.items() if a == o]
        if len(adj.get(o, ())) <= 1 and not out_links:
            continue
        row = d.first("OUTFALLS", o) or [o, "0"]
        elev = float(row[1]) if len(row) > 1 and row[1] != "*" else inv.get(o, 0.0)
        d.drop("OUTFALLS", lambda r, o=o: not r or r[0] != o)
        diam = max((_f(d.first("XSECTIONS", n) or [], 2) for _, n in adj.get(o, ())), default=1.0) or 1.0
        d.add("JUNCTIONS", [o, elev, max(diam * 2, 1.0), 0, 0, 0])
        new, k = f"{o}_OF", 1
        names = set(d.node_names())
        while new in names:
            k += 1
            new = f"{o}_OF{k}"
        x, y = xy.get(o, (0.0, 0.0))
        length = 10.0
        d.add("OUTFALLS", [new, round(elev - 0.01, 3), "FREE", "", "NO"])
        d.add("COORDINATES", [new, round(x + length, 4), round(y, 4)])
        cname = f"{new}_C"
        d.add("CONDUITS", [cname, o, new, length, 0.013, 0, 0, 0, 0])
        d.add("XSECTIONS", [cname, "CIRCULAR", round(diam, 4), 0, 0, 0, 1])
        done.append(f"Outfall {o} had {len(adj.get(o, ()))} links: it is a junction now, draining to a new outfall {new} by conduit {cname}.")
    return done


def _merge_node(d: Doc, drop: str, keep: str) -> None:
    # Loads on the dropped node move to the kept one; then every reference points at it.
    d.drop("COORDINATES", lambda r: not r or r[0] != drop)
    for s in NODE_SECTIONS:
        d.drop(s, lambda r: not r or r[0] != drop)
    d.rename_node(drop, keep)


def _split(d: Doc, link: str, node: str) -> str:
    """Splits a conduit at a node lying on it: the conduit runs to the node, a new one on."""
    links = d.links()
    _, a, b = links[link]
    xy = d.coords()
    line = [xy[a], *d.vertices().get(link, []), xy[b]]
    g = LineString(line)
    t = g.project(Point(xy[node]))
    frac = t / g.length if g.length else 0.5
    # The vertices before and after the split.
    run, before, after = 0.0, [], []
    for i in range(1, len(line) - 1):
        run += math.dist(line[i - 1], line[i])
        (before if run < t else after).append(line[i])
    taken = set(links)
    k = 2
    new = f"{link}_{k}"
    while new in taken:
        k += 1
        new = f"{link}_{k}"
    row = d.first("CONDUITS", link) or []
    length = float(row[3]) if len(row) > 3 else g.length
    inv = _inverts(d)
    up = inv.get(a, 0.0) + (_f(row, 5))
    dn = inv.get(b, 0.0) + (_f(row, 6))
    mid = up + frac * (dn - up)
    node_inv = inv.get(node, mid)
    off_mid = max(mid - node_inv, 0.0)

    def first_part(r: list[str]) -> list[object] | None:
        if r[0] != link:
            return None
        r = list(r)
        r[2] = node
        r[3] = f"{length * frac:.3f}"
        if len(r) > 6:
            r[6] = f"{off_mid:.3f}"
        return r

    d.edit("CONDUITS", first_part)
    second = list(row)
    second[0], second[1] = new, node
    second[3] = f"{length * (1 - frac):.3f}"
    if len(second) > 5:
        second[5] = f"{off_mid:.3f}"
    d.add("CONDUITS", second)
    xs = d.first("XSECTIONS", link)
    if xs:
        d.add("XSECTIONS", [new, *xs[1:]])
    loss = d.first("LOSSES", link)
    if loss:
        d.add("LOSSES", [new, *loss[1:]])
    d.drop("VERTICES", lambda r: not r or r[0] != link)
    for x, y in before:
        d.add("VERTICES", [link, round(x, 4), round(y, 4)])
    for x, y in after:
        d.add("VERTICES", [new, round(x, 4), round(y, 4)])
    return new


def _f(row: list[str], i: int) -> float:
    try:
        return float(row[i]) if len(row) > i and row[i] != "*" else 0.0
    except ValueError:
        return 0.0


def _inverts(d: Doc) -> dict[str, float]:
    out = {}
    for s in NODE_SECTIONS:
        for r in d.rows(s):
            if len(r) > 1:
                try:
                    out[r[0]] = float(r[1])
                except ValueError:
                    pass
    return out


__all__ = ["KINDS", "FIXABLE", "Finding", "Review", "review", "apply", "LINK_SECTIONS", "tokens"]
