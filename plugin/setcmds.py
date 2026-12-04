"""Working sets and Group Edit: the commands, the panel's Sets tab and the ribbon's buttons."""

from __future__ import annotations

from typing import Any

import livecmds as lc
from rustgis_plugin import Panel, Request, host
from swmm6 import live, network, sets, store

SOURCES = [
    "Map selection",
    "Query",
    "Upstream of the selection",
    "Downstream of the selection",
    "Path between two selected nodes",
]
KIND_LABEL = {"Nodes": "nodes", "Links": "links", "Subcatchments": "subcatchments"}


def _selected_all(model: live.Model) -> dict[str, list[str]]:
    names = lc.layer_names(model)
    there = lc.on_map()
    out: dict[str, list[str]] = {k: [] for k in sets.KINDS}
    for t in sets.KINDS:
        if names[t] not in there:
            continue
        try:
            fc = host.features(names[t], selected=True)
        except Exception:  # noqa: BLE001
            continue
        out[t] = [str((f.get("properties") or {}).get("name")) for f in fc.get("features", []) if (f.get("properties") or {}).get("name")]
    return out


def members_from(model: live.Model, req: Request) -> tuple[dict[str, list[str]], str]:
    """The elements a Save Working Set request names, and how it found them."""
    source = str(req.params.get("source") or SOURCES[0])
    if source == "Query":
        kind = KIND_LABEL.get(str(req.params.get("kind") or "Nodes"), "nodes")
        fname = str(req.params.get("field") or "").strip()
        op = str(req.params.get("op") or "=")
        wanted = str(req.params.get("value") if req.params.get("value") is not None else "")
        if not fname:
            raise ValueError("Give the field to query, such as diameter, peak_depth or status")
        rows = [f["properties"] for f in store.read_features(model.gpkg, kind)]
        found = sets.query(rows, fname, op, wanted)
        return {kind: found}, f"{kind} where {fname} {op} {wanted}".strip()
    sel = _selected_all(model)
    if source == "Map selection":
        if not any(sel.values()):
            raise ValueError(f"Select elements of {model.inp.stem} on the map first")
        return sel, "from the map's selection"
    net = network.Network.read(model.gpkg)
    if source in ("Upstream of the selection", "Downstream of the selection"):
        if not sel["nodes"] and not sel["links"]:
            raise ValueError("Select nodes or links on the map to trace from")
        down = source.startswith("Down")
        tn, tl = net.trace(sel["nodes"], sel["links"], down)
        out = {"nodes": sorted(tn), "links": sorted(tl), "subcatchments": []}
        if not down:
            out["subcatchments"] = sorted(s for s, p in net.subcatchments.items() if p.get("outlet") in tn)
        return out, f"{'downstream' if down else 'upstream'} of {', '.join((sel['nodes'] + sel['links'])[:3])}"
    if source == "Path between two selected nodes":
        if len(sel["nodes"]) < 2:
            raise ValueError("Select two nodes on the map")
        a, b = sel["nodes"][:2]
        route = net.path(a, b) or net.path(b, a)
        if not route:
            raise ValueError(f"No links join {a} and {b}")
        nodes = {str(net.links[x]["from_node"]) for x in route} | {str(net.links[x]["to_node"]) for x in route}
        return {"nodes": sorted(nodes), "links": route}, f"the path from {a} to {b}"
    raise ValueError(f"Make a working set from one of: {', '.join(SOURCES)}")


def _set_options(model: live.Model) -> list[dict]:
    return [{"id": name[:200], "label": f"{name}: {sets.describe(e)}"[:200]} for name, e in sets.load(model.inp).items()]


def view(model: live.Model, p: Panel, chosen: str | None = None) -> Panel:
    opts = _set_options(model)
    p._item("set", options=opts)
    if chosen and any(o["id"] == chosen for o in opts):
        p.value("set", chosen)
    if not opts:
        p.text("set-info", "No working sets yet. Save Working Set makes one from the map's selection, a query (any field, results too), a trace or a path.")
    return p


def save_set(req: Request) -> dict:
    """Save Working Set: a named set of elements, from the selection, a query, a trace or a path."""
    model = lc.active(req)
    members, how = members_from(model, req)
    name = str(req.params.get("name") or "").strip() or how[:60]
    entry = sets.save(model.inp, name, members, how)
    _select_set(model, entry)
    msg = f"Working set {name}: {sets.describe(entry)}."
    return view(model, Panel(), name).text("set-info", msg).answer({"report": msg, "set": name, **{k: len(entry[k]) for k in sets.KINDS}})


def _select_set(model: live.Model, entry: dict) -> None:
    names = lc.layer_names(model)
    there = lc.on_map()
    host.run("select.clear", {})
    for t in sets.KINDS:
        items = entry.get(t) or []
        if names[t] not in there or not items:
            continue
        quoted = ", ".join("'" + n.replace("'", "''") + "'" for n in items[:5000])
        host.run("select.byAttributes", {"layer": names[t], "where": f'"name" IN ({quoted})', "mode": "new"})
    try:
        host.run("select.zoomTo", {})
    except Exception:  # noqa: BLE001
        pass


def choose_set(req: Request) -> dict:
    """A working set was chosen: its elements selected on the map."""
    model = lc.active(req)
    name = str(req.panel.get("set") or req.params.get("set") or "")
    entry = sets.load(model.inp).get(name)
    if entry is None:
        raise ValueError(f"No working set called {name}")
    _select_set(model, entry)
    return Panel().text("set-info", f"{name}: {sets.describe(entry)}. Selected on the map.").answer({"set": name})


def delete_set(req: Request) -> dict:
    model = lc.active(req)
    name = str(req.panel.get("set") or req.params.get("set") or "")
    sets.delete(model.inp, name)
    return view(model, Panel()).text("set-info", f"Deleted working set {name}.").answer({"report": f"Deleted working set {name}."})


def group_edit(req: Request) -> dict:
    """Group Edit: one attribute of every element of a working set (or the selection), set,
    multiplied or added to, checked by the engine before the model is saved."""
    model = lc.active(req)
    lc.require_saved(model, "Group Edit")
    kind = KIND_LABEL.get(str(req.params.get("kind") or "Links"), "links")
    attr = str(req.params.get("attribute") or "").strip()
    how = str(req.params.get("how") or "Set to")
    value: Any = req.params.get("value")
    which = str(req.params.get("set") or req.panel.get("set") or "").strip()
    if which and which.lower() not in ("selection", "map selection"):
        entry = sets.load(model.inp).get(which)
        if entry is None:
            raise ValueError(f"No working set called {which}. Working sets: {', '.join(sets.load(model.inp)) or 'none yet'}")
        names = entry.get(kind) or []
        source = f"working set {which}"
    else:
        names = _selected_all(model)[kind]
        source = "the selection"
    if not names:
        raise ValueError(f"{source[0].upper() + source[1:]} has no {kind}")
    if not attr:
        raise ValueError(f"Name the attribute to change. On {kind}: {', '.join(sets.writable(kind))}")
    live.sync(model)
    result = sets.group_edit(model.inp, kind, names, attr, how, value)
    if result.changed:
        live.build(model)
        names_map = lc.layer_names(model)
        for t in sets.KINDS:
            if names_map[t] in lc.on_map():
                host.run("layer.reloadData", {"layer": names_map[t]})
    lines = [f"Group Edit on {source}: {attr} {how.lower()} {value}.", *result.lines(attr, kind)]
    if result.changed:
        lines.append(f"The previous .inp is {model.backup.name}. Run to see what it does.")
    report = "\n".join(lines)
    host.notify(lines[1])
    return {"report": report, "changed": len(result.changed), "skipped": len(result.skipped)}
