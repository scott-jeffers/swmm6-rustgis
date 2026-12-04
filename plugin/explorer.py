"""The SWMM panel: the model explorer, its property editor, results and 2D.

A pane beside the map, as the OpenSWMM GUI's Object Browser and Property Editor are:

- **Model**: a tree of every object in the model, grouped as the SWMM GUIs group them
  (Options, Climatology, Hydrology, Hydraulics, Inflows, Controls, Water quality, Curves,
  Time series, Time patterns), with counts and a search box. Choosing an object shows its
  properties in a form to edit: objects on the map are selected and zoomed to, and their
  edits go into the model's layers (and the .inp on the next Run); every other object
  (options, curves, time series, patterns, controls, LIDs, aquifers, pollutants...) is
  edited in the .inp itself, checked by the engine before it is saved.
- **Results**: plots, observed data, the status report and HGL profiles.
- **2D**: the flood map, its animation, the 3D view, and a probe that charts the water at
  any place picked on the map.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import livecmds as lc
import resultcmds as rc
from rustgis_plugin import Node, Panel, Request, host
from swmm6 import engine, inpfile, live, profile, store, twod

#: Options whose values are one of a list.
CHOICES = {
    "FLOW_UNITS": ["CFS", "GPM", "MGD", "CMS", "LPS", "MLD"],
    "INFILTRATION": ["HORTON", "MODIFIED_HORTON", "GREEN_AMPT", "MODIFIED_GREEN_AMPT", "CURVE_NUMBER"],
    "FLOW_ROUTING": ["STEADY", "KINWAVE", "DYNWAVE"],
    "LINK_OFFSETS": ["DEPTH", "ELEVATION"],
    "FORCE_MAIN_EQUATION": ["H-W", "D-W"],
    "INERTIAL_DAMPING": ["NONE", "PARTIAL", "FULL"],
    "NORMAL_FLOW_LIMITED": ["SLOPE", "FROUDE", "BOTH"],
    "SURCHARGE_METHOD": ["EXTRAN", "SLOT"],
    "NODE_CONTINUITY": ["EXPLICIT", "SEMI_IMPLICIT"],
}
YES_NO = {
    "ALLOW_PONDING",
    "SKIP_STEADY_STATE",
    "IGNORE_RAINFALL",
    "IGNORE_SNOWMELT",
    "IGNORE_GROUNDWATER",
    "IGNORE_RDII",
    "IGNORE_ROUTING",
    "IGNORE_QUALITY",
    "IGNORE_2D",
    "ANDERSON_ACCEL",
    "REPORT_2D",
    "INPUT",
    "CONTINUITY",
    "FLOWSTATS",
    "CONTROLS",
}
#: Map sections and the model table (and the gpkg's name column) that holds their objects.
MAP_TABLE = {
    "JUNCTIONS": "nodes",
    "OUTFALLS": "nodes",
    "DIVIDERS": "nodes",
    "STORAGE": "nodes",
    "CONDUITS": "links",
    "PUMPS": "links",
    "ORIFICES": "links",
    "WEIRS": "links",
    "OUTLETS": "links",
    "XSECTIONS": "links",
    "LOSSES": "links",
    "SUBCATCHMENTS": "subcatchments",
    "SUBAREAS": "subcatchments",
    "INFILTRATION": "subcatchments",
    "RAINGAGES": "gages",
}
#: Columns of the model's tables that are results (or bookkeeping), not inputs.
RESULT_PREFIXES = ("peak_", "depth_", "flood_", "surcharge_", "flow_", "inflow_", "status", "cmp_", "stats_", "runoff_coeff", "time_", "kind")
MAX_PER_SECTION = 3000
MAX_FIELDS = 64


# ---------------------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------------------


def state(req: Request) -> dict:
    """The panel's state when it opens: the active model's tree."""
    try:
        model = lc.active(req)
    except ValueError:
        p = Panel().text("info", "Open a model (SWMM › Open Model, or Example Models) to explore it.").nodes("objects", [])
        return _tab(p, str(req.panel.get("tab") or "attribute"), False).answer({})
    return _tab(_tree(Panel(), model), str(req.panel.get("tab") or "attribute"), twod.files(model.inp) is not None, req).answer({})


def tab(req: Request) -> dict:
    try:
        has2d = twod.files(lc.active(req).inp) is not None
    except ValueError:
        has2d = False
    return _tab(Panel(), str(req.panel.get("tab") or "attribute"), has2d, req).answer({})


ATTR_ITEMS = ["output", "time", "find", "attr-find", "attr-selected", "props", "explorer-save", "attr-output", "attr-graph", "attr-report"]
MODEL_ITEMS = ["objects", "props", "explorer-save", "explorer-duplicate", "explorer-delete"]
RESULT_ITEMS = ["plot-results", "load-observed", "status-report", "hgl-profile"]
TWOD_ITEMS = ["flood-map", "animate-2d", "view-3d", "cell-series", "probe"]
MESSAGE_ITEMS = ["messages", "messages-clear"]
SET_ITEMS = ["set", "set-info", "save-set", "group-edit", "delete-set"]


def _tab(p: Panel, which: str, has2d: bool, req: Request | None = None) -> Panel:
    shown = {"attribute": ATTR_ITEMS, "model": MODEL_ITEMS, "results": RESULT_ITEMS, "2d": TWOD_ITEMS, "messages": MESSAGE_ITEMS, "sets": SET_ITEMS}.get(
        which, []
    )
    for w in {*ATTR_ITEMS, *MODEL_ITEMS, *RESULT_ITEMS, *TWOD_ITEMS, *MESSAGE_ITEMS, *SET_ITEMS}:
        p.visible(w, w in shown)
    if which == "2d" and not has2d:
        p.text("info", "This model has no 2D surface ([2D_MESH_FILE]).")
    if req is not None and which in ("attribute", "messages", "sets"):
        import attrcmds
        from swmm6 import msglog

        try:
            model = lc.active(req)
        except ValueError:
            return p
        if which == "attribute":
            attrcmds.view(model, req, p)
        elif which == "sets":
            import setcmds

            setcmds.view(model, p, str(req.panel.get("set") or "") or None)
        else:
            p.text("messages", msglog.text(model.inp))
    return p


def _tree(p: Panel, model: live.Model) -> Panel:
    inp = inpfile.Inp.read(model.inp)
    top: list[Node] = []
    total = 0
    for group, sections in inpfile.GROUPS:
        kids = []
        for sec in sections:
            objs = inp.objects(sec)
            if not objs and sec not in ("OPTIONS",):
                continue
            leaves = [Node(f"o|{sec}|{o.name}"[:200], o.name) for o in objs[:MAX_PER_SECTION]] if sec not in inpfile.KEY_VALUE else []
            total += len(leaves)
            kids.append(Node(f"s|{sec}", sec.replace("_", " ").title(), count=len(objs), children=leaves))
        if kids:
            top.append(Node(f"g|{group}", group, count=sum(k.count or 0 for k in kids), children=kids))
    f = twod.files(model.inp)
    if f is not None:
        kids = [Node("s|2D_OPTIONS", "2D Options", count=len(inp.objects("2D_OPTIONS")))]
        top.append(Node("g|2D surface", "2D surface", children=kids))
    meta = store.meta(model.gpkg)
    info = f"{model.inp.name}\n{meta.get('placement', '')}"
    if meta.get("results"):
        info += f"\nResults: {Path(str(meta['results'])).name}"
    return p.nodes("objects", top).text("info", info[:3900]).value("objects", None)


# ---------------------------------------------------------------------------------------
# Choosing and editing
# ---------------------------------------------------------------------------------------


def choose(req: Request) -> dict:
    """A tree node was chosen: show its properties (and the object on the map)."""
    model = lc.active(req)
    node = str(req.panel.get("objects") or "")
    p = Panel()
    if node.startswith("s|") and node[2:] in inpfile.KEY_VALUE:
        return props(p.label("props", f"{node[2:].replace('_', ' ').title()}"), _settings_fields(model, node[2:])).answer({})
    if not node.startswith("o|"):
        return p._item("props", fields=[]).answer({})
    _, sec, name = node.split("|", 2)
    table = MAP_TABLE.get(sec)
    if table:
        fields = _map_fields(model, table, name)
        _show_on_map(model, table, name)
        return props(p.label("props", f"{name} ({sec.title()[:-1] if sec.endswith('S') else sec.title()})"), fields).answer({})
    inp = inpfile.Inp.read(model.inp)
    obj = next((o for o in inp.objects(sec) if o.name == name), None)
    if obj is None:
        raise ValueError(f"{name} is no longer in {sec}")
    vals = inp.values(obj)
    fields = []
    for k, v in vals.items():
        fields.append({"id": _fid(k), "kind": "text", "label": k, "default": v[:3900], "help": _help(sec, k)})
    return props(p.label("props", f"{name} ({sec.replace('_', ' ').title()})"), fields[:MAX_FIELDS]).answer({})


def _fid(label: str) -> str:
    out = "".join(c.lower() if c.isalnum() else "_" for c in label).strip("_")
    return (out or "field")[:64]


def _help(sec: str, col: str) -> str:
    if col == "Data":
        return "One row per ';'. For long series, edit the .inp (or a file the time series names)."
    if sec == "CONTROLS":
        return "The rule's lines, separated by '|'."
    return ""


def _settings_fields(model: live.Model, sec: str) -> list[dict]:
    inp = inpfile.Inp.read(model.inp)
    fields = []
    for o in inp.objects(sec)[:MAX_FIELDS]:
        v = inp.values(o)
        key, value = o.name, " ".join(list(v.values())[1:]).strip()
        f: dict[str, Any] = {"id": _fid(key), "label": key, "default": value}
        if key.upper() in CHOICES:
            choices = CHOICES[key.upper()]
            f.update(kind="select", choices=choices if value in choices else [value, *choices])
        elif key.upper() in YES_NO and value.upper() in ("YES", "NO"):
            f.update(kind="select", choices=["YES", "NO"], default=value.upper())
        else:
            f["kind"] = "text"
        fields.append(f)
    return fields


def props(p: Panel, fields: list[dict]) -> Panel:
    """Puts a new set of fields in the properties form, with their values: RustGIS keeps a
    form's value by field id, so without them a field shared with the element shown before
    (type, invert_elev...) would keep that element's value."""
    p._item("props", fields=fields)
    return p.value("props", {f["id"]: f.get("default") for f in fields})  # type: ignore[arg-type]


def _map_fields(model: live.Model, table: str, name: str) -> list[dict]:
    row = next((f["properties"] for f in store.read_features(model.gpkg, table) if str(f["properties"].get("name")) == name), None)
    if row is None:
        return []
    fields = []
    for k, v in row.items():
        if k == "name" or k.startswith(RESULT_PREFIXES):
            continue
        kind = "number" if isinstance(v, (int, float)) and not isinstance(v, bool) else "text"
        fields.append({"id": _fid(k), "label": k, "kind": kind, "default": v if v is not None else ("" if kind == "text" else 0)})
        if len(fields) >= MAX_FIELDS:
            break
    return fields


def _show_on_map(model: live.Model, table: str, name: str) -> None:
    layer = lc.layer_names(model).get(table)
    if layer and layer in lc.on_map():
        q = name.replace("'", "''")
        host.run("select.byAttributes", {"layer": layer, "where": f"\"name\" = '{q}'", "mode": "new"})
        try:
            point = _point_of(model, table, name)
            if point is not None:
                # A point has no extent to zoom to: centre on it at street scale.
                host.run("map.goToXY", {"lon": point[0], "lat": point[1], "scale": 2500})
            else:
                host.run("select.zoomTo", {})
        except Exception:  # noqa: BLE001
            pass


def _point_of(model: live.Model, table: str, name: str) -> tuple[float, float] | None:
    if table != "nodes":
        return None
    for f in store.read_features(model.gpkg, "nodes"):
        if str(f["properties"].get("name")) == name:
            g = f.get("geometry") or {}
            if g.get("type") == "Point":
                return float(g["coordinates"][0]), float(g["coordinates"][1])
    return None


def save(req: Request) -> dict:
    """Save Changes: the form's values into the chosen object."""
    model = lc.active(req)
    node = str(req.panel.get("objects") or "")
    form = req.panel.get("props") or {}
    if req.panel.get("tab") == "attribute":
        import attrcmds

        cur = attrcmds._current(model)
        if not cur.get("name") or not isinstance(form, dict):
            raise ValueError("Choose an element first: Find, or Use Map Selection")
        lc.require_saved(model, "Save Changes")
        changes = _save_map(model, attrcmds.KIND_TABLE[cur["kind"]], cur["name"], form)
        msg = f"Saved {changes}." if changes else "Nothing changed."
        host.notify(msg + (" Run to see what it does." if changes else ""))
        return Panel().text("info", msg).answer({"report": msg})
    if not node.startswith(("o|", "s|")) or not isinstance(form, dict):
        raise ValueError("Choose an object in the tree first")
    lc.require_saved(model, "Save Changes")
    if node.startswith("s|"):
        sec = node[2:]
        changes = _save_settings(model, sec, form)
    else:
        _, sec, name = node.split("|", 2)
        table = MAP_TABLE.get(sec)
        if table:
            changes = _save_map(model, table, name, form)
        else:
            changes = _save_inp(model, sec, name, form)
    msg = f"Saved {changes}." if changes else "Nothing changed."
    host.notify(msg + (" Run to see what it does." if changes else ""))
    return Panel().text("info", msg).answer({"report": msg})


def _save_map(model: live.Model, table: str, name: str, form: dict) -> str:
    row = next((f["properties"] for f in store.read_features(model.gpkg, table) if str(f["properties"].get("name")) == name), None)
    if row is None:
        raise ValueError(f"{name} isn't in the model's layers")
    by_id = {_fid(k): k for k in row}
    changes = {}
    for fid, v in form.items():
        k = by_id.get(fid)
        if k is None or k == "name":
            continue
        old = row.get(k)
        new: Any = v
        if isinstance(old, (int, float)) and not isinstance(old, bool):
            try:
                new = float(v)
            except (TypeError, ValueError):
                continue
            if isinstance(old, int) and float(new).is_integer():
                new = int(new)
        if new != old and not (new == "" and old is None):
            changes[k] = new
    if not changes:
        return ""
    store.update_rows(model.gpkg, table, {name: changes})
    layer = lc.layer_names(model)[table]
    if layer in lc.on_map():
        host.run("layer.reloadData", {"layer": layer})
    return f"{name}: " + ", ".join(f"{k} = {v}" for k, v in changes.items()) + " (on its layer; Run saves it to the .inp)"


def _save_settings(model: live.Model, sec: str, form: dict) -> str:
    def edit(inp: inpfile.Inp) -> list[str]:
        changed = []
        for o in inp.objects(sec):
            fid = _fid(o.name)
            if fid not in form:
                continue
            cur = " ".join(list(inp.values(o).values())[1:]).strip()
            new = str(form[fid]).strip()
            if new != cur:
                cols = inp.columns(sec)
                inp.set_values(o, {cols[0]: o.name, cols[1]: new})
                changed.append(f"{o.name} = {new}")
        return changed

    return _edit_inp(model, edit)


def _save_inp(model: live.Model, sec: str, name: str, form: dict) -> str:
    def edit(inp: inpfile.Inp) -> list[str]:
        obj = next((o for o in inp.objects(sec) if o.name == name), None)
        if obj is None:
            raise ValueError(f"{name} is no longer in {sec}")
        cur = inp.values(obj)
        new = {k: str(form.get(_fid(k), v)) for k, v in cur.items()}
        if new == cur:
            return []
        inp.set_values(obj, new)
        return [f"{sec.title()} {name}"]

    return _edit_inp(model, edit)


def _edit_inp(model: live.Model, edit) -> str:
    """Applies an edit to the .inp: map edits first (so none is lost), then the edit, checked
    by the engine before it replaces the file (the old one kept as <model>.backup.inp)."""
    live.sync(model)
    inp = inpfile.Inp.read(model.inp)
    changed = edit(inp)
    if not changed:
        return ""
    trial = model.inp.with_name(f".{model.inp.stem}.swmm6-check.inp")
    inp.write(trial)
    try:
        before = _errors(model.inp)
        after = _errors(trial)
        new = [e for e in after if e not in before]
        if new:
            raise ValueError("The engine doesn't accept that: " + " | ".join(new[:5]))
    except Exception:
        trial.unlink(missing_ok=True)
        raise
    shutil.copy2(model.inp, model.backup)
    trial.replace(model.inp)
    store.set_meta(model.gpkg, inp_mtime=model.inp.stat().st_mtime)
    return ", ".join(changed[:10]) + (f" and {len(changed) - 10} more" if len(changed) > 10 else "")


def _errors(path: Path) -> list[str]:
    with engine.Model.open(path) as m:
        return list(m.errors)


def duplicate(req: Request) -> dict:
    """Duplicate: a copy of the chosen object (not one on the map) named <name>_copy."""
    model = lc.active(req)
    node = str(req.panel.get("objects") or "")
    if not node.startswith("o|"):
        raise ValueError("Choose an object in the tree first")
    _, sec, name = node.split("|", 2)
    if sec in MAP_TABLE:
        raise ValueError("Copy objects on the map with the Edit tools (copy and paste on their layer)")
    lc.require_saved(model, "Duplicate")
    new_name = f"{name}_copy"

    def edit(inp: inpfile.Inp) -> list[str]:
        obj = next(o for o in inp.objects(sec) if o.name == name)
        vals = inp.values(obj)
        first = inp.columns(sec)[0]
        vals[first] = new_name
        if sec == "CONTROLS":
            vals["Rule"] = vals["Rule"].replace(f"RULE {name}", f"RULE {new_name}", 1)
        inp.add(sec, vals)
        return [f"{sec.title()} {new_name}"]

    msg = _edit_inp(model, edit)
    return _tree(Panel(), model).value("objects", f"o|{sec}|{new_name}").text("info", f"Added {msg}.").answer({"report": msg})


def delete(req: Request) -> dict:
    """Delete: removes the chosen object (not one on the map) from the .inp (a backup is kept)."""
    model = lc.active(req)
    node = str(req.panel.get("objects") or "")
    if not node.startswith("o|"):
        raise ValueError("Choose an object in the tree first")
    _, sec, name = node.split("|", 2)
    if sec in MAP_TABLE:
        raise ValueError("Delete objects on the map with the Edit tools, then Run")
    lc.require_saved(model, "Delete")

    def edit(inp: inpfile.Inp) -> list[str]:
        obj = next(o for o in inp.objects(sec) if o.name == name)
        inp.remove(obj)
        return [f"{sec.title()} {name}"]

    msg = _edit_inp(model, edit)
    host.notify(f"Deleted {msg} (the previous .inp is {model.backup.name}).")
    return _tree(Panel(), model).text("info", f"Deleted {msg}.").answer({"report": msg})


# ---------------------------------------------------------------------------------------
# 2D probe
# ---------------------------------------------------------------------------------------


def probe(req: Request) -> dict:
    """Probe: the water over time at the place picked on the map (its mesh cell)."""
    model = lc.active(req)
    f = rc._require_2d(model)
    place = req.panel.get("probe") or {}
    if not isinstance(place, dict) or "lon" not in place:
        raise ValueError("Click Probe the 2D Surface, then a place on the map")
    with engine.Model.open(model.inp) as m:
        from swmm6 import layers

        pl = layers.placement(m, model.crs, model.anchor, model.inp)
    x, y = pl._inv.transform(float(place["lon"]), float(place["lat"]))
    mesh = twod.read_mesh(f.mesh)
    cell = profile.cell_at(mesh, x, y)
    if cell is None:
        raise ValueError("That place is off the 2D mesh")
    req.params["cells"] = str(cell)
    return rc.cell_series(req)
