"""The SWMM tab's commands on the live model: the model's GeoPackage on the map (swmm6/store.py),
run, results, time slider, network tools, profiles and scenarios.

Commands work on the *active* model: the one opened last (kept in the plugin's settings), or
the one a ``model`` parameter names. They run on RustGIS's window thread, so anything long
(a simulation) runs in a program of its own (``main.py --worker``) that the command waits
for a while; a longer run carries on in the background and Refresh Results shows it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path
from typing import Any

from rustgis_plugin import Request, host
from swmm6 import live, network, picker, profile, store, twod

HERE = Path(__file__).resolve().parent
DEMO = HERE / "data" / "demo.inp"
#: Seconds a Run command waits for the simulation before leaving it to run in the background
#: (RustGIS gives a command 2 minutes, and its window waits meanwhile).
RUN_WAIT = 75

STATUS_COLORS = {
    "node": {"Flooding": "#d7191c", "Surcharged": "#fdae61", "OK": "#2c7bb6"},
    "link": {"Over capacity": "#d7191c", "Full": "#fdae61", "OK": "#2c7bb6"},
}
SEVERITY_COLORS = {"Error": "#d7191c", "Warning": "#fdae61", "Info": "#2c7bb6"}


# ---------------------------------------------------------------------------------------
# Settings and the active model
# ---------------------------------------------------------------------------------------


def settings(values: dict | None = None) -> dict:
    """The plugin's saved settings (commands only), after merging ``values`` into them."""
    try:
        if values is None:
            return host.call("host.settings") or {}
        return host.call("host.setSettings", {"values": values}) or {}
    except Exception:  # noqa: BLE001 - an older RustGIS, or a host without settings
        return {}


def active(req: Request) -> live.Model:
    """The model a command works on: ``model`` if given, else the one opened last."""
    given = str(req.params.get("model") or "").strip()
    path = Path(given).expanduser() if given else None
    if path is None:
        saved = settings().get("active")
        path = Path(saved) if saved else None
    if path is None or not path.is_file():
        raise ValueError("Open a model first: SWMM › Open Model (or Example Models)")
    return live.Model.of(path)


def layer_names(model: live.Model) -> dict[str, str]:
    """The map's layer for each of the model's tables: '<model> Nodes' and so on."""
    names = {t: f"{model.inp.stem} {label}" for t, (_, label) in store.TABLES.items()}
    names.update({t: f"{model.inp.stem} {label}" for t, (_, label) in store.STEP_TABLES.items()})
    names["issues"] = f"{model.inp.stem} Model Check"
    return names


def on_map() -> set[str]:
    try:
        return {str(x.get("name")) for x in host.layers()}
    except Exception:  # noqa: BLE001
        return set()


def show(model: live.Model, tables: list[str], zoom: bool = False, group: bool = True) -> list[str]:
    """Puts the model's tables on the map, or rereads the ones already there (their
    styling kept)."""
    names = layer_names(model)
    there = on_map()
    present = set(store.tables(model.gpkg))
    shown, added = [], []
    for t in tables:
        if t not in present or store.count(model.gpkg, t) == 0:
            continue
        name = names[t]
        if name in there:
            host.run("layer.reloadData", {"layer": name})
        else:
            host.run("gpkg.addLayer", {"path": str(model.gpkg), "table": t, "name": name, "limit": 100000})
            added.append(name)
        shown.append(name)
    if added and group:
        try:
            if model.inp.stem in there:
                host.run("layer.group", {"layer": added, "group": model.inp.stem})
            else:
                host.run("group.add", {"name": model.inp.stem, "layers": added})
        except Exception:  # noqa: BLE001 - grouping is a nicety
            pass
    if zoom and shown:
        host.run("layer.zoomTo", {"layer": shown})
    return shown


def unsaved_edits(model: live.Model) -> dict[str, int]:
    """Edits made on the model's layers that are still pending in RustGIS: {layer: count}.

    Saving them into the GeoPackage is the user's to do (Edit › Save Edits); a plugin can't,
    and doesn't try to."""
    out: dict[str, int] = {}
    there = on_map()
    for t in ("nodes", "links", "subcatchments", "gages"):
        name = layer_names(model)[t]
        if name not in there:
            continue
        try:
            pending = host.run("gpkg.pendingEdits", {"layer": name}) or {}
        except Exception:  # noqa: BLE001 - not a GeoPackage layer for editing
            continue
        k = sum(int(pending.get(x) or 0) for x in ("updates", "inserts", "deletes"))
        if k:
            out[name] = k
    return out


def require_saved(model: live.Model, doing: str) -> None:
    """Stops with what to do when edits on the map aren't saved yet."""
    pending = unsaved_edits(model)
    if pending:
        which = ", ".join(f"{k} on {name}" for name, k in pending.items())
        raise ValueError(f"Save your edits first ({which}): Edit › Save Edits, then {doing} again")


# ---------------------------------------------------------------------------------------
# Opening
# ---------------------------------------------------------------------------------------


def open_model(req: Request, path: Path) -> dict:
    crs = str(req.params.get("crs") or "").strip()
    lon = float(req.params.get("anchor_lon") or 0.0)
    lat = float(req.params.get("anchor_lat") or 0.0)
    old = live.Model.of(path)
    model = live.Model(path, crs or old.crs, (lon, lat) if (lon or lat) else old.anchor)
    rebuilt = live.needs_rebuild(model) or bool(crs) or (lon, lat) != (0.0, 0.0)
    if rebuilt:
        outcome = live.build(model)
        messages = outcome.messages
    else:
        meta = store.meta(model.gpkg)
        messages = [f"Reopened from {model.gpkg.name}, with the edits and results kept in it.", f"Placed as {meta.get('placement', '?')}."]
        # Results made since it was last open (a run elsewhere, or downloaded): loaded now.
        if live.newer_results(model):
            messages += live.load_results(model, model.out).messages
        if twod.files(model.inp) is not None and model.out.is_file():
            try:
                messages += live.build_2d(model)
            except Exception as e:  # noqa: BLE001 - the 1D results stand on their own
                messages.append(f"Couldn't map the 2D results: {e}")
    shown = show(model, live.MODEL_LAYERS, zoom=True)
    notes = []
    if crs and req.params.get("remember") and path != DEMO:
        notes.append(remember_crs(path, crs))
    meta = store.meta(model.gpkg)
    if meta.get("results"):
        style(model)
    settings({"active": str(path), "folder": str(path.parent)})
    notes += _daily_update_check()
    first = messages[0] if messages else ""
    where = f"Coordinate system {meta.get('code') or 'local'}" + (" (worked out automatically)." if "worked out" in str(meta.get("placement")) else ".")
    host.notify(f"Opened {path.name}: {first} {where}")
    return {"layers": shown, "model": str(path), "report": "\n".join([f"Opened {path}", *messages, *notes, HINT])}


HINT = (
    "Edit the layers as you like, save your edits (Edit › Save Edits), then SWMM › Run: the edits go into the .inp, "
    "the model runs, and the results appear in the same layers. The SWMM Model panel edits everything else."
)


def _daily_update_check() -> list[str]:
    """Once a day, when a model is opened: whether a newer SWMM 6 is out (a notice, nothing
    installed: updating is the user's, in the Plugin Manager)."""
    import datetime

    today = datetime.date.today().isoformat()
    if settings().get("update_checked") == today:
        return []
    settings({"update_checked": today})
    try:
        import main

        note = main.plugin_update_note()
    except Exception:  # noqa: BLE001 - never in the way of opening a model
        return []
    if note:
        host.notify(note)
        return [note]
    return []


def remember_crs(path: Path, crs_text: str) -> str:
    from pyproj import CRS
    from pyproj.enums import WktVersion

    prj = path.with_suffix(".prj")
    crs = CRS.from_user_input(crs_text if not crs_text.isdigit() else f"EPSG:{crs_text}")
    try:
        wkt = crs.to_wkt(WktVersion.WKT1_ESRI) or crs.to_wkt()
    except Exception:  # noqa: BLE001
        wkt = crs.to_wkt()
    try:
        prj.write_text(wkt, encoding="utf-8")
    except OSError as e:
        return f"Couldn't save {prj.name} beside the model ({e})."
    return f"Saved {prj.name} beside the model: it opens in this coordinate system from now on, in every SWMM tool."


def demo_copy() -> Path:
    """The demo, copied where it can be run and edited."""
    folder = Path(tempfile.gettempdir()) / "swmm6-demo"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "demo.inp"
    if not target.is_file() or target.stat().st_mtime < DEMO.stat().st_mtime:
        shutil.copy2(DEMO, target)
    return target


def chosen_file(req: Request, param: str, title: str, extensions: list[str]) -> Path | None:
    """A file a command was given, or the one picked in the Open dialog (None: cancelled)."""
    v = str(req.params.get(param) or "").strip()
    if v:
        p = Path(v).expanduser()
        if not p.is_file():
            raise ValueError(f"No file at {p}")
        return p
    try:
        picked = picker.choose_file(title, extensions, settings().get("folder"))
    except picker.NoDialogError as e:
        raise ValueError(f"There's no Open dialog here ({e}): give the file's path") from e
    except TimeoutError as e:
        raise ValueError(f"{e}: RustGIS gives a command 2 minutes. Try again.") from e
    if picked is not None and picked.suffix.lower().lstrip(".") not in extensions:
        raise ValueError(f"{picked.name} isn't a {' or '.join('.' + e for e in extensions)} file")
    return picked


# ---------------------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------------------


def status_path(model: live.Model) -> Path:
    return model.inp.with_name(f"{model.inp.stem}.swmm6-run.json")


def read_status(model: live.Model) -> dict:
    try:
        return json.loads(status_path(model).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run(req: Request) -> dict:
    """Run: the map's edits into the .inp, the simulation, the results into the layers."""
    model = active(req)
    st = read_status(model)
    if st.get("state") == "running" and _alive(st.get("pid")) and time.time() - float(st.get("started", 0)) < 6 * 3600:
        host.notify(f"{model.inp.name} is still running. SWMM › Refresh Results shows it when it's done.")
        return {"state": "running", "report": "Still running."}
    require_saved(model, "Run")
    saved = 0
    _spawn_worker(model)
    deadline = time.monotonic() + float(req.params.get("wait") or RUN_WAIT)
    while time.monotonic() < deadline:
        time.sleep(0.4)
        st = read_status(model)
        if st.get("state") in ("done", "failed"):
            break
    return _finish(model, st, saved)


def refresh(req: Request) -> dict:
    """Refresh Results: shows a finished background run, or loads an .out given."""
    model = active(req)
    if str(req.params.get("path") or "").strip():
        out = Path(str(req.params["path"])).expanduser()
        outcome = live.load_results(model, out)
        show(model, live.MODEL_LAYERS)
        style(model)
        host.notify(" ".join(outcome.messages[:2]))
        return {"report": "\n".join(outcome.messages)}
    st = read_status(model)
    if st.get("state") == "running" and _alive(st.get("pid")):
        host.notify(f"{model.inp.name} is still running ({st.get('progress') or 'simulating'}).")
        return {"state": "running", "report": st.get("progress") or "Running."}
    if st.get("state") in ("done", "failed"):
        return _finish(model, st, 0)
    if model.out.is_file():
        outcome = live.load_results(model, model.out)
        show(model, live.MODEL_LAYERS)
        style(model)
        host.notify(" ".join(outcome.messages[:1]))
        return {"report": "\n".join(outcome.messages)}
    raise ValueError(f"No results for {model.inp.name} yet: SWMM › Run")


def load_results(req: Request) -> dict:
    """Load Results: any .out (this model's run, SWMM 5's, PCSWMM's) into the model's layers."""
    model = active(req)
    out = chosen_file(req, "path", "Load SWMM results", ["out"])
    if out is None:
        return {"report": "No results chosen."}
    outcome = live.load_results(model, out)
    show(model, live.MODEL_LAYERS)
    style(model)
    host.notify(f"{model.inp.stem}: {outcome.messages[-1]}")
    return {"report": "\n".join(outcome.messages)}


def _finish(model: live.Model, st: dict, saved: int) -> dict:
    if st.get("state") == "failed":
        status_path(model).unlink(missing_ok=True)
        raise ValueError(f"The run failed: {st.get('error')}")
    if st.get("state") != "done":
        host.notify(f"{model.inp.name} is still running in the background. SWMM › Refresh Results shows it when it's done.")
        return {"state": "running", "report": "The model is still running; Refresh Results shows it when it's done."}
    show(model, live.MODEL_LAYERS)
    style(model)
    status_path(model).unlink(missing_ok=True)
    messages = list(st.get("messages") or [])
    if saved:
        messages.insert(0, f"Saved {saved} edit{'s' if saved != 1 else ''} made on the map.")
    host.notify(" ".join(m for m in messages if m.startswith(("Simulated", "Saved")))[:300] + " " + (messages[-1] if messages else ""))
    return {"state": "done", "report": "\n".join(messages)}


def _spawn_worker(model: live.Model) -> None:
    status_path(model).write_text(json.dumps({"state": "running", "started": time.time(), "pid": None}), encoding="utf-8")
    args = [sys.executable, str(HERE / "main.py"), "--worker", "run", str(model.inp)]
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(HERE)}
    if sys.platform.startswith("win"):
        flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        try:
            p = subprocess.Popen(args, creationflags=flags | 0x01000000, **kw)  # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            p = subprocess.Popen(args, creationflags=flags, **kw)
    else:
        p = subprocess.Popen(args, start_new_session=True, **kw)
    st = read_status(model)
    st["pid"] = p.pid
    status_path(model).write_text(json.dumps(st), encoding="utf-8")


def _alive(pid: Any) -> bool:
    if not pid:
        return True  # just started; not written yet
    try:
        if sys.platform.startswith("win"):
            import ctypes

            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259  # STILL_ACTIVE
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def worker(inp: str, plugin_version: str) -> int:
    """main.py --worker run <inp>: runs the model, writing its status for the command."""
    model = live.Model.of(Path(inp))
    path = status_path(model)
    started = time.time()

    def write(**st: Any) -> None:
        st.setdefault("started", started)
        st.setdefault("pid", os.getpid())
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, default=str), encoding="utf-8")
        tmp.replace(path)

    last = [0.0]

    def progress(text: str) -> None:
        if time.monotonic() - last[0] > 0.5:
            last[0] = time.monotonic()
            write(state="running", progress=text)

    try:
        write(state="running", progress="Starting")
        outcome = live.run(model, progress, plugin_version)
        write(state="done", messages=outcome.messages)
        return 0
    except Exception as e:  # noqa: BLE001 - reported to the command
        write(state="failed", error=str(e))
        return 1


# ---------------------------------------------------------------------------------------
# Styling
# ---------------------------------------------------------------------------------------


def style(model: live.Model) -> list[str]:
    """Colours the model's layers by their results' status."""
    names = layer_names(model)
    there = on_map()
    done = []
    for t, kind in (("nodes", "node"), ("links", "link")):
        name = names[t]
        if name not in there or "status" not in store.column_names(model.gpkg, t):
            continue
        colors = STATUS_COLORS[kind]
        expr = "CASE " + " ".join(f"WHEN \"status\" = '{k}' THEN '{c}'" for k, c in colors.items()) + " ELSE '#9e9e9e' END"
        if kind == "link":
            host.run("layer.symbolBy", {"layer": name, "stroke": expr, "strokeWidth": "CASE WHEN \"status\" = 'OK' THEN 1.5 ELSE 3.5 END"})
        else:
            host.run("layer.symbolBy", {"layer": name, "fill": expr, "size": "CASE WHEN \"status\" = 'OK' THEN 6 ELSE 11 END"})
        done.append(name)
    sub = names["subcatchments"]
    if sub in there and "runoff_coeff" in store.column_names(model.gpkg, "subcatchments"):
        try:
            host.run("layer.symbology", {"layer": sub, "type": "graduated", "field": "runoff_coeff", "classes": 5})
            host.run("layer.transparency", {"layer": sub, "value": 45})
            done.append(sub)
        except Exception:  # noqa: BLE001 - no values yet
            pass
    return done


# ---------------------------------------------------------------------------------------
# Results over time
# ---------------------------------------------------------------------------------------


def animate(req: Request) -> dict:
    """Animate: the results over time on the time slider, one reporting time a step."""
    model = active(req)
    if "node_steps" not in store.tables(model.gpkg):
        raise ValueError("No results over time yet: SWMM › Run (or Load Results) first")
    what = str(req.params.get("show") or "Nodes and links")
    tables = {"Nodes": ["node_steps"], "Links": ["link_steps"]}.get(what, ["link_steps", "node_steps"])
    shown = show(model, tables, group=True)
    names = layer_names(model)
    import sqlite3

    with sqlite3.connect(str(model.gpkg)) as con:
        dates = [r[0] for r in con.execute("SELECT DISTINCT time FROM node_steps ORDER BY time")]
    for t in tables:
        name = names[t]
        if t == "node_steps":
            host.run(
                "layer.symbolBy",
                {
                    "layer": name,
                    "fill": _ramp("pct_full", [(0, "#2c7bb6"), (50, "#abd9e9"), (80, "#fdae61"), (100, "#d7191c")]),
                    "size": 'CASE WHEN "overflow" > 0 THEN 13 ELSE 7 END',
                },
            )
        else:
            host.run(
                "layer.symbolBy",
                {
                    "layer": name,
                    "stroke": _ramp("capacity", [(0, "#2c7bb6"), (0.5, "#abd9e9"), (0.8, "#fdae61"), (0.999, "#d7191c")]),
                    "strokeWidth": '1.5 + 4 * coalesce("capacity", 0)',
                },
            )
        host.run("time.bind", {"layer": name, "field": "time"})
    if dates:
        host.run("time.set", {"dates": dates, "show": "step", "format": "YYYY-MM-DD HH:mm", "speed": 150})
        peak = _peak_step(model, dates)
        host.run("time.goTo", {"step": peak})
    for t in ("nodes", "links"):  # the static layers would hide the moving ones
        if names[t] in on_map():
            host.run("layer.visibility", {"layer": names[t], "visible": False})
    host.notify(
        f"Results over time on the time slider: {len(dates)} reporting times, opened at the peak. Press Play on the slider, or Map › Time › Export for a GIF."
    )
    return {
        "layers": shown,
        "steps": len(dates),
        "report": "Nodes are coloured by how full they are (red: at the rim), links by depth/full depth; flooding nodes grow.",
    }


def _ramp(field: str, stops: list[tuple[float, str]]) -> str:
    parts = " ".join(f"WHEN \"{field}\" >= {v} THEN '{c}'" for v, c in reversed(stops))
    return f"CASE {parts} ELSE '{stops[0][1]}' END"


def _peak_step(model: live.Model, dates: list[str]) -> int:
    import sqlite3

    with sqlite3.connect(str(model.gpkg)) as con:
        row = con.execute("SELECT time FROM node_steps GROUP BY time ORDER BY sum(coalesce(overflow,0)) DESC, sum(coalesce(depth,0)) DESC LIMIT 1").fetchone()
    return dates.index(row[0]) if row and row[0] in dates else 0


def stop_animation(req: Request) -> dict:
    model = active(req)
    names = layer_names(model)
    try:
        host.run("time.set", {"off": True})
    except Exception:  # noqa: BLE001
        pass
    there = on_map()
    for t in ("node_steps", "link_steps"):
        if names[t] in there:
            host.run("layer.remove", {"layer": names[t]})
    for t in ("nodes", "links"):
        if names[t] in there:
            host.run("layer.visibility", {"layer": names[t], "visible": True})
    return {"report": "Back to the peak results."}


# ---------------------------------------------------------------------------------------
# Network tools
# ---------------------------------------------------------------------------------------


def _selected(model: live.Model) -> tuple[list[str], list[str]]:
    names = layer_names(model)
    out: dict[str, list[str]] = {"nodes": [], "links": []}
    there = on_map()
    for t in ("nodes", "links"):
        if names[t] not in there:
            continue
        try:
            fc = host.features(names[t], selected=True)
        except Exception:  # noqa: BLE001
            continue
        out[t] = [str((f.get("properties") or {}).get("name")) for f in fc.get("features", []) if (f.get("properties") or {}).get("name")]
    return out["nodes"], out["links"]


def _select(model: live.Model, nodes: set[str], links: set[str]) -> None:
    names = layer_names(model)
    for t, items in (("links", links), ("nodes", nodes)):
        if not items:
            continue
        quoted = ", ".join("'" + n.replace("'", "''") + "'" for n in sorted(items))
        host.run("select.byAttributes", {"layer": names[t], "where": f'"name" IN ({quoted})', "mode": "new"})


def trace(req: Request, downstream: bool) -> dict:
    model = active(req)
    require_saved(model, "trace")
    nodes, links = _selected(model)
    if not nodes and not links:
        raise ValueError(f"Select one or more nodes or links of {model.inp.stem} on the map first, then trace")
    net = network.Network.read(model.gpkg)
    tn, tl = net.trace(nodes, links, downstream)
    _select(model, tn, tl)
    try:
        host.run("select.zoomTo", {})
    except Exception:  # noqa: BLE001
        pass
    unit = store.meta(model.gpkg).get("unit_system", "US")
    length = sum(float(net.links[x].get("length") or 0) for x in tl if x in net.links)
    side = "Downstream" if downstream else "Upstream"
    u = "ft" if unit == "US" else "m"
    lines = [f"{side} of {', '.join((nodes + links)[:5])}: {len(tn)} nodes and {len(tl)} links ({length:,.0f} {u} of conduit) selected."]
    if not downstream:
        subs = [s for s, p in net.subcatchments.items() if p.get("outlet") in tn]
        area = sum(float(net.subcatchments[s].get("area") or 0) for s in subs)
        lines.append(f"Drainage area: {len(subs)} subcatchments, {area:,.2f} {'acres' if unit == 'US' else 'hectares'}.")
    else:
        outs = [n for n in tn if str(net.nodes.get(n, {}).get("type", "")).upper() == "OUTFALL"]
        if outs:
            lines.append(f"Reaches {', '.join(outs)}.")
    host.notify(" ".join(lines))
    return {"nodes": len(tn), "links": len(tl), "report": "\n".join(lines)}


def check_model(req: Request) -> dict:
    """Check Model: problems to fix before running, as a layer and a report."""
    model = active(req)
    require_saved(model, "Check Model")
    net = network.Network.read(model.gpkg)
    unit = store.meta(model.gpkg).get("unit_system", "US")
    issues = net.check(unit)
    feats = []
    for i in issues:
        g = net.where(i["element_kind"], i["element"])
        if g:
            feats.append({"type": "Feature", "geometry": g, "properties": i})
    names = layer_names(model)
    if names["issues"] in on_map():
        host.run("layer.remove", {"layer": names["issues"]})
    if feats:
        store.write_table(model.gpkg, "issues", "POINT", feats)
        show(model, ["issues"], group=True)
        expr = "CASE " + " ".join(f"WHEN \"severity\" = '{k}' THEN '{c}'" for k, c in SEVERITY_COLORS.items()) + " ELSE '#9e9e9e' END"
        host.run("layer.symbolBy", {"layer": names["issues"], "fill": expr, "size": "CASE WHEN \"severity\" = 'Error' THEN 14 ELSE 10 END"})
        host.run("layer.marker", {"layer": names["issues"], "shape": "diamond"})
    counts = {s: sum(1 for i in issues if i["severity"] == s) for s in ("Error", "Warning", "Info")}
    head = f"Model check of {model.inp.name}: {counts['Error']} errors, {counts['Warning']} warnings, {counts['Info']} notes."
    host.notify(head + (" They're on the map as Model Check." if feats else ""))
    lines = [head] + [
        f"{i['severity']}: {i['element_kind']} {i['element']}: {i['issue']}{' (' + i['detail'] + ')' if i['detail'] else ''}" for i in issues[:200]
    ]
    return {"issues": len(issues), "report": "\n".join(lines)}


def update_lengths(req: Request) -> dict:
    """Update Lengths: conduit lengths from their lines on the map (the selected ones, or all)."""
    model = active(req)
    require_saved(model, "Update Lengths")
    net = network.Network.read(model.gpkg)
    unit = store.meta(model.gpkg).get("unit_system", "US")
    _, chosen = _selected(model)
    targets = [x for x in (chosen or list(net.links)) if str(net.links.get(x, {}).get("type", "")).upper() == "CONDUIT"]
    changes: dict[str, dict[str, Any]] = {}
    for lk in targets:
        drawn = net.geometry_length(lk, unit)
        old = float(net.links[lk].get("length") or 0)
        if drawn and abs(drawn - old) > 0.05:
            changes[lk] = {"length": round(drawn, 2)}
    store.update_rows(model.gpkg, "links", changes)
    show(model, ["links"])
    msg = f"Updated the length of {len(changes)} of {len(targets)} conduits from their lines on the map. SWMM › Run saves them to {model.inp.name}."
    host.notify(msg)
    return {"updated": len(changes), "report": msg}


def hgl_profile(req: Request) -> dict:
    """HGL Profile: a long-section along a path: through the nodes named (in order), or
    between selected nodes (the path that passes most of them), or from one node down to its
    outfall; the HGL at every time, its peak, branches, and a scenario's HGL to compare."""
    model = active(req)
    require_saved(model, "HGL Profile")
    net = network.Network.read(model.gpkg)
    given = [x.strip() for x in str(req.params.get("nodes") or "").split(",") if x.strip()]
    if given:
        a, route = profile.route_through(net, given)
    else:
        nodes, links = _selected(model)
        if links and not nodes:
            first, last = net.links.get(links[0]), net.links.get(links[-1])
            nodes = [str(first["from_node"]), str(last["to_node"])] if first and last else []
        if not nodes:
            raise ValueError("Select one node (to profile down to its outfall), two or more nodes, or a run of links on the map first")
        a, route = _best_route(net, nodes)
    meta = store.meta(model.gpkg)
    unit = meta.get("unit_system", "US")
    out = Path(meta["results"]) if meta.get("results") else (model.out if model.out.is_file() else None)
    compare = _profile_compare(model, req)
    t = req.params.get("time", req.panel.get("time") if req.panel.get("tab") == "attribute" else None)
    at = int(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else None
    data = profile.build(net, a, route, out, unit, f"{model.inp.stem}: HGL profile", compare=compare, at_time=at)
    end = data["stations"][-1]["name"]
    data["title"] = f"{model.inp.stem}: HGL profile {a} to {end}"
    try:
        profile.add_surface(data, model, net)
    except Exception:  # noqa: BLE001 - the 1D profile stands on its own
        pass
    target = _writable_folder(model) / f"{model.inp.stem} profile {a} to {end}.html"
    profile.write(data, target)
    _select(model, {s["name"] for s in data["stations"]}, set(route))
    opened = _open(target)
    where = "Opened in your browser." if opened else f"Saved as {target}."
    lines = [f"HGL profile from {a} to {end}: {len(route)} links, {len(data['stations'])} nodes. {where}"]
    lines += profile.summary(data)
    msg = "\n".join(lines)
    host.notify(lines[0])
    return {"path": str(target), "report": msg + f"\n{target}", "links": len(route)}


def _best_route(net: network.Network, nodes: list[str]) -> tuple[str, list[str]]:
    """The profile's path from selected nodes: one node runs on down to its outfall; two or
    more, the path between two of them (either way) that passes the most of them."""
    nodes = [n for n in nodes if n in net.nodes][:12]
    if not nodes:
        raise ValueError("The selected nodes aren't in the model")
    if len(nodes) == 1:
        return profile.route_through(net, nodes)
    wanted = set(nodes)
    best: tuple[int, int, str, list[str]] | None = None
    for x in nodes:
        for y in nodes:
            if x == y:
                continue
            route = net._bfs(x, y, "down")
            if not route:
                continue
            on = {x} | {str(net.links[lk]["to_node"]) for lk in route}
            score = (len(on & wanted), -len(route))
            if best is None or score > best[:2]:
                best = (*score, x, route)
    if best is None:
        a, b = nodes[0], nodes[1]
        return profile.route_through(net, [a, b])
    return best[2], best[3]


def _profile_compare(model: live.Model, req: Request) -> tuple[str, Path] | None:
    """The scenario whose HGL the profile shows beside this run's: ``compare`` by name, or the
    scenario chosen as the panel's results."""
    name = str(req.params.get("compare") or "").strip()
    if not name:
        chosen = str(req.panel.get("output") or "")
        name = chosen[2:] if chosen.startswith("s:") else ""
    if not name or name.lower() in ("none", "no"):
        return None
    out = scenarios_folder(model) / f"{name}.out"
    if not out.is_file():
        have = sorted(p.stem for p in scenarios_folder(model).glob("*.out")) if scenarios_folder(model).is_dir() else []
        raise ValueError(f"No results for a scenario called {name}" + (f". Scenarios with results: {', '.join(have)}" if have else ": Save Scenario keeps one"))
    return name, out


def _writable_folder(model: live.Model) -> Path:
    try:
        probe = model.inp.parent / ".swmm6-write-test"
        probe.write_text("")
        probe.unlink()
        return model.inp.parent
    except OSError:
        return Path(tempfile.mkdtemp(prefix="swmm6-"))


def _open(path: Path) -> bool:
    if os.environ.get("CI") or os.environ.get("SWMM6_NO_DIALOG"):
        return False
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
            return True
        return webbrowser.open(path.as_uri())
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------------------


def scenarios_folder(model: live.Model) -> Path:
    return model.inp.parent / f"{model.inp.stem} scenarios"


def save_scenario(req: Request) -> dict:
    """Save Scenario: the model as it is now (map edits included) and its results, by name."""
    model = active(req)
    name = "".join(c for c in str(req.params.get("name") or "").strip() if c.isalnum() or c in " -_").strip()
    if not name:
        raise ValueError("Give the scenario a name, such as Existing or Bigger C4")
    require_saved(model, "Save Scenario")
    changes = live.sync(model)
    folder = scenarios_folder(model)
    folder.mkdir(exist_ok=True)
    shutil.copy2(model.inp, folder / f"{name}.inp")
    notes = []
    if model.out.is_file() and not changes and model.out.stat().st_mtime >= model.inp.stat().st_mtime - 1:
        shutil.copy2(model.out, folder / f"{name}.out")
    else:
        notes.append("Its results aren't saved with it: the model has changed since its last run. Run it, then save the scenario again.")
    saved = settings().get("scenarios") or {}
    mine = saved.get(str(model.inp), [])
    mine = [s for s in mine if s != name] + [name]
    saved[str(model.inp)] = mine
    settings({"scenarios": saved})
    msg = f"Saved scenario '{name}' of {model.inp.stem}" + (" with its results." if not notes else ".")
    host.notify(msg + (" " + notes[0] if notes else ""))
    return {"scenario": name, "report": "\n".join([msg, *notes, f"In {folder}"])}


def compare(req: Request) -> dict:
    """Compare: the current results against a saved scenario's, on the model's layers."""
    model = active(req)
    folder = scenarios_folder(model)
    name = str(req.params.get("scenario") or "").strip()
    if not name:
        mine = (settings().get("scenarios") or {}).get(str(model.inp)) or []
        if not mine and folder.is_dir():
            mine = [p.stem for p in sorted(folder.glob("*.out"), key=lambda p: p.stat().st_mtime)]
        if not mine:
            raise ValueError("Save a scenario first (SWMM › Save Scenario), change the model, run it, then compare")
        name = mine[-1]
    other = folder / f"{name}.out"
    if not other.is_file():
        raise ValueError(f"Scenario '{name}' has no results: open {folder / (name + '.inp')}, run it, and save it again")
    if not model.out.is_file():
        raise ValueError("Run the model first: SWMM › Run")
    rows = live.compare(model, other, name)
    show(model, live.MODEL_LAYERS)
    names = layer_names(model)
    colors = {"Fixed": "#1a9641", "Better": "#a6d96a", "Same": "#bdbdbd", "Worse": "#fdae61", "New": "#d7191c"}
    expr = "CASE " + " ".join(f"WHEN \"cmp_change\" = '{k}' THEN '{c}'" for k, c in colors.items()) + " ELSE '#bdbdbd' END"
    host.run(
        "layer.symbolBy",
        {"layer": names["nodes"], "fill": expr, "size": "CASE WHEN \"cmp_change\" IN ('Fixed','New') THEN 12 WHEN \"cmp_change\" = 'Same' THEN 5 ELSE 8 END"},
    )
    host.run("layer.symbolBy", {"layer": names["links"], "stroke": expr, "strokeWidth": "CASE WHEN \"cmp_change\" = 'Same' THEN 1.2 ELSE 3.5 END"})
    host.notify(rows["headline"])
    return {"report": "\n".join(rows["lines"])}
