"""SWMM 6 for RustGIS: stormwater modelling with the OpenSWMM 6 engine.

RustGIS starts this program once per command or tool call (see rustgis_plugin.py). Tools do
the modelling, in the background with progress and Cancel:

- open-model: a .inp model as map layers (nodes, links, subcatchments, outlets, rain gages);
- run-model: runs it (with any edits made on the map) and adds the results to the layers;
- save-model: writes edited layers back into a .inp;
- time-series: a variable over time, from a run's results;
- snapshot: every element's values at one moment (the peak, by default).

Commands work on the live model: its layers are a GeoPackage beside the .inp
(swmm6/store.py), which Run keeps in step with the .inp and the .out (swmm6/live.py,
livecmds.py): open, run, load and refresh results, animate them, HGL profiles, tracing, model
checks, lengths and scenarios. Opening works on an empty map, where tools don't.

Everything that touches the engine is in swmm6/engine.py.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

import attrcmds
import buildcmds
import designcmds
import examplecmds
import explorer
import livecmds
import loadcmds
import resultcmds
import scenariocmds
import setcmds
from rustgis_plugin import Request, ToolOutput, host, serve
from swmm6 import edit, engine, layers, picker, results

HERE = Path(__file__).resolve().parent
MANIFEST = json.loads((HERE / "plugin.json").read_text(encoding="utf-8"))
PLUGIN_VERSION = MANIFEST["version"]
DEMO = HERE / "data" / "demo.inp"

#: Each kind's default variable for the time-series tool.
DEFAULT_VARIABLE = {"node": "depth", "link": "flow", "subcatchment": "runoff", "system": "total_inflow"}


def handle(req: Request) -> Any:
    """Runs a tool or command."""
    tools = {
        "open-model": open_model,
        "run-model": run_model,
        "save-model": save_model,
        "time-series": time_series,
        "snapshot": snapshot,
    }
    commands = {
        "add-model": add_model,
        "add-model-options": add_model_options,
        "open-demo": open_demo,
        "run": livecmds.run,
        "refresh-results": livecmds.refresh,
        "load-results": livecmds.load_results,
        "animate": livecmds.animate,
        "stop-animation": livecmds.stop_animation,
        "trace-upstream": lambda r: livecmds.trace(r, downstream=False),
        "trace-downstream": lambda r: livecmds.trace(r, downstream=True),
        "check-model": livecmds.check_model,
        "update-lengths": livecmds.update_lengths,
        "hgl-profile": livecmds.hgl_profile,
        "save-scenario": livecmds.save_scenario,
        "compare": livecmds.compare,
        "flood-map": resultcmds.flood_map,
        "animate-2d": resultcmds.animate_2d,
        "view-3d": resultcmds.view_3d,
        "cell-series": resultcmds.cell_series,
        "plot-results": resultcmds.plot_results,
        "load-observed": resultcmds.load_observed,
        "status-report": resultcmds.status_report,
        "explorer-state": explorer.state,
        "explorer-tab": explorer.tab,
        "explorer-choose": explorer.choose,
        "explorer-save": explorer.save,
        "explorer-duplicate": explorer.duplicate,
        "explorer-delete": explorer.delete,
        "probe-2d": explorer.probe,
        "attr-show": attrcmds.show,
        "attr-selected": attrcmds.use_selection,
        "attr-find": attrcmds.locate,
        "attr-graph": attrcmds.graph,
        "attr-report": attrcmds.report,
        "messages-show": attrcmds.messages,
        "messages-clear": attrcmds.clear_messages,
        "save-set": setcmds.save_set,
        "choose-set": setcmds.choose_set,
        "delete-set": setcmds.delete_set,
        "group-edit": setcmds.group_edit,
        "scenario-change": scenariocmds.add_change,
        "run-scenarios": scenariocmds.run_batch,
        "scenario-report": scenariocmds.report,
        "open-scenario": scenariocmds.activate,
        "delete-scenario": scenariocmds.remove,
        "allocate-dwf": loadcmds.allocate_dwf,
        "rdii-fit": loadcmds.rdii_fit,
        "calibrate": designcmds.calibrate,
        "size-pipes": designcmds.size_pipes,
        "size-pond": designcmds.size_pond,
        "build-from-gis": buildcmds.build_from_gis,
        "fix-connectivity": buildcmds.fix_connectivity,
        "elevations-from-terrain": buildcmds.elevations_from_terrain,
        "subcatchment-builder": buildcmds.subcatchment_builder,
        "about": about,
        "style-results": style_results,
    }
    table = tools if req.kind == "tool" else commands
    if req.id not in table:
        raise ValueError(f"SWMM 6 has no {req.kind} '{req.id}'")
    out = table[req.id](req)
    if req.kind == "command" and req.id in LOGGED:
        _log(req, out)
    return out


#: Commands whose reports go on the model's message board (the panel's Messages tab).
LOGGED = {
    "run": "Run",
    "refresh-results": "Run",
    "check-model": "Check Model",
    "fix-connectivity": "Fix Connectivity",
    "build-from-gis": "Build From GIS",
    "elevations-from-terrain": "Elevations from Terrain",
    "subcatchment-builder": "Subcatchment Builder",
    "compare": "Compare Scenarios",
    "scenario-change": "Add to Scenario",
    "delete-scenario": "Delete Scenario",
    "save-scenario": "Save Scenario",
    "update-lengths": "Update Lengths",
    "group-edit": "Group Edit",
    "allocate-dwf": "Allocate Dry-Weather Flow",
    "rdii-fit": "RDII Fit",
}


def _log(req: Request, out: Any) -> None:
    """Puts a command's report on the active model's message board."""
    if not isinstance(out, dict):
        return
    report = str(out.get("report") or "")
    if not report or (req.id == "run" and out.get("state") == "running"):
        return
    try:
        model = livecmds.active(req)
    except Exception:  # noqa: BLE001 - no model open: no board
        return
    from swmm6 import msglog

    msglog.add(model.inp, LOGGED[req.id], report.splitlines())


# ---------------------------------------------------------------------------------------
# Parameters
# ---------------------------------------------------------------------------------------


def model_path(req: Request, param: str = "model", demo: bool = False) -> Path:
    """The .inp a tool names (a path: the tools' file parameters use "mode": "path"); blank
    is the bundled demo where ``demo`` allows it."""
    v = str(req.params.get(param) or "").strip()
    if not v and demo:
        return DEMO
    if not v:
        raise ValueError("Choose a SWMM model (.inp file)")
    p = Path(v).expanduser()
    if not p.is_absolute():
        p = (HERE / p).resolve()
    if not p.is_file():
        raise ValueError(f"No SWMM model at {p}")
    return p


def anchor(req: Request) -> tuple[float, float]:
    lon = float(req.params.get("anchor_lon") or 0.0)
    lat = float(req.params.get("anchor_lat") or 0.0)
    if not (-180 <= lon <= 180 and -85 <= lat <= 85):
        raise ValueError("The anchor must be a longitude from -180 to 180 and a latitude from -85 to 85")
    return lon, lat


def layer_features(req: Request, param: str) -> list[dict] | None:
    """The features of an optional layer parameter, or None when it isn't given."""
    name = req.params.get(param)
    if not name:
        return None
    return req.features(param)


def title(path: Path) -> str:
    return path.stem


def output_dir(model: Path, keep: bool) -> tuple[Path, bool]:
    """Where a run's .rpt and .out go: beside the model, unless that isn't wanted or
    possible (the bundled demo, a read-only folder), then a temporary folder."""
    if keep and HERE not in model.parents:
        try:
            probe = model.parent / f".{model.stem}.swmm6-write-test"
            probe.write_text("")
            probe.unlink()
            return model.parent, False
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="swmm6-")), True


def add_network(out: ToolOutput, net: layers.Network, prefix: str) -> None:
    pairs = [
        ("Subcatchments", net.subcatchments),
        ("Subcatchment Outlets", net.outlets),
        ("Links", net.links),
        ("Nodes", net.nodes),
        ("Rain Gages", net.gages),
    ]
    for name, feats in pairs:
        if feats:
            out.layer(f"{prefix} {name}", layers.collection(feats))


def rows_table(rows: list[dict]) -> dict:
    return layers.collection([layers.feature(None, r) for r in rows])


def describe(m: engine.Model, net: layers.Network, place_desc: str) -> list[str]:
    msgs = [
        f"{len(net.nodes)} nodes, {len(net.links)} links, {len(net.subcatchments)} subcatchments, {len(net.gages)} rain gages.",
        f"Placed as {place_desc}.",
    ]
    for kind, n in net.unplaced.items():
        msgs.append(f"{n} {kind} have no coordinates in the model and aren't drawn.")
    if m.errors:
        msgs.append(f"The engine found {len(m.errors)} input errors: " + " | ".join(m.errors[:5]))
    if m.input_warnings:
        msgs.append(f"{len(m.input_warnings)} input warnings: " + " | ".join(m.input_warnings[:5]))
    return msgs


# ---------------------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------------------


def open_model(req: Request) -> ToolOutput:
    """A .inp model as map layers."""
    path = model_path(req, demo=True)
    host.progress(f"Reading {path.name}")
    with engine.Model.open(path) as m:
        place = layers.placement(m, str(req.params.get("crs") or ""), anchor(req), path)
        net = layers.read_network(m, place)
        out = ToolOutput()
        add_network(out, net, title(path))
        out.table(f"{title(path)} Options", rows_table(layers.options_rows(m)))
        out.table(f"{title(path)} Field Guide", rows_table(layers.field_guide(m)))
        for line in describe(m, net, place.description):
            out.message(line)
    out.message(f"OpenSWMM {engine.version()}.")
    return out


def run_model(req: Request) -> ToolOutput:
    """Runs a model, with any edits from the map, and maps its results."""
    path = model_path(req, demo=True)
    folder, temporary = output_dir(path, bool(req.params.get("save_files", True)))
    rpt, outf = folder / f"{path.stem}.rpt", folder / f"{path.stem}.out"
    edited = any(req.params.get(p) for p in ("nodes", "links", "subcatchments"))
    try:
        host.progress(f"Opening {path.name}")
        with engine.Model.open(path, rpt, outf) as m:
            if m.errors:
                raise ValueError(f"{path.name} has input errors: " + " | ".join(m.errors[:10]))
            place = layers.placement(m, str(req.params.get("crs") or ""), anchor(req), path)
            report = None
            ignored: list[str] = []
            if edited:
                host.progress("Applying the edits made on the map")
                given = {}
                for param, kind in (("nodes", "node"), ("links", "link"), ("subcatchments", "subcatchment")):
                    feats = layer_features(req, param)
                    # A layer none of whose names is in the model isn't this model's: leave it out
                    # rather than add its features to the model.
                    if feats is not None and not any(m.has(kind, str((f.get("properties") or {}).get("name") or "")) for f in feats):
                        ignored.append(f"{req.params.get(param)} (no {kind} of {path.name} in it)")
                        feats = None
                    given[param] = feats
                report = edit.apply(m, place, given["nodes"], given["links"], given["subcatchments"])
                m.reload()
            last = [-1]

            def progress(frac: float) -> None:
                pct = int(frac * 100)
                if pct != last[0]:
                    last[0] = pct
                    host.progress(f"Simulating {path.name}: {pct}%")

            outcome = m.run(progress=progress)
            host.progress("Mapping the results")
            net = layers.read_network(m, place)
            guide_extra, system_rows = results.attach(m, net)
            summary = results.run_summary(m, outcome, net, system_rows, PLUGIN_VERSION, place.description)
            out = ToolOutput()
            prefix = f"{title(path)} Results"
            add_network(out, net, prefix)
            out.table(f"{prefix} Summary", rows_table(summary))
            m.finish()
            try:
                out.table(f"{prefix} System Time Series", rows_table(results.system_series_rows(str(outf))))
            except Exception as e:  # noqa: BLE001 - the summary is still worth having
                out.message(f"No system time series: {e}")
            out.table(f"{title(path)} Field Guide", rows_table(layers.field_guide(m, guide_extra)))
            for line in report.lines() if report else []:
                out.message(line)
            if ignored:
                out.message("Not applied, as they don't look like this model's layers: " + "; ".join(ignored))
            findings = {r["item"]: r["value"] for r in summary if r["group"] in ("Findings", "Continuity")}
            out.message(
                f"Simulated in {outcome.seconds:.1f} s ({outcome.steps} steps). "
                f"Continuity error: runoff {findings.get('Runoff continuity error', 0) or 0:.2f}%, "
                f"routing {findings.get('Flow routing continuity error', 0) or 0:.2f}%."
            )
            out.message(
                f"{findings.get('Nodes flooding', 0)} nodes flooding, {findings.get('Nodes surcharged (not flooding)', 0)} surcharged; "
                f"{findings.get('Links over capacity', 0)} links over capacity. Run the SWMM tab's Style Results to colour them."
            )
            if outcome.warnings:
                out.message(f"{len(outcome.warnings)} engine warnings (see the Summary table).")
            if not temporary:
                out.message(f"Report: {rpt}  Results: {outf}")
            return out
    finally:
        if temporary:
            shutil.rmtree(folder, ignore_errors=True)


def save_model(req: Request) -> ToolOutput:
    """Writes edited layers back into a .inp."""
    template = model_path(req, "template")
    target_text = str(req.params.get("output") or "").strip()
    target = Path(target_text).expanduser() if target_text else template.with_name(f"{template.stem}_edited.inp")
    if not target.is_absolute():
        target = template.parent / target
    if target.suffix.lower() != ".inp":
        target = target.with_suffix(".inp")
    if target.resolve() == template.resolve() and not req.params.get("overwrite"):
        raise ValueError("The output is the template itself: tick 'Overwrite the template' to replace it")
    if HERE in target.resolve().parents:
        raise ValueError("Choose an output outside the plugin's folder")
    given = {p: layer_features(req, p) for p in ("nodes", "links", "subcatchments", "gages")}
    if all(v is None for v in given.values()):
        raise ValueError("Choose at least one layer to save")
    host.progress(f"Applying the layers to {template.name}")
    with engine.Model.open(template) as m:
        place = layers.placement(m, str(req.params.get("crs") or ""), anchor(req), template)
        report = edit.apply(m, place, given["nodes"], given["links"], given["subcatchments"], given["gages"])
        m.write(target)
    out = ToolOutput()
    lines = report.lines() or ["No changes."]
    out.table(f"{target.stem} Save Report", rows_table([{"line": i + 1, "change": s} for i, s in enumerate(lines)]))
    for s in lines[:20]:
        out.message(s)
    out.message(f"Saved {target}")
    return out


def time_series(req: Request) -> ToolOutput:
    """A variable over time for a few elements (or the whole system)."""
    outf = results_path(req)
    kind = str(req.params.get("kind") or "node")
    variable = str(req.params.get("variable") or "").strip() or DEFAULT_VARIABLE.get(kind, "depth")
    names = [n.strip() for n in str(req.params.get("names") or "").split(",") if n.strip()]
    rows, used = results.element_series_rows(str(outf), kind, names, variable)
    out = ToolOutput()
    label = "System" if kind == "system" else kind.capitalize()
    out.table(f"{outf.stem} {label} {variable}", rows_table(rows))
    out.message(f"{variable} of {', '.join(used)} at {len(rows)} reporting times.")
    return out


def results_path(req: Request) -> Path:
    v = str(req.params.get("results") or "").strip()
    if not v:
        raise ValueError("Choose a SWMM results file (.out): Run SWMM Model writes one beside the model")
    p = Path(v).expanduser()
    if not p.is_file():
        raise ValueError(f"No SWMM results at {p}")
    return p


def snapshot(req: Request) -> ToolOutput:
    """The network's values at one reporting time."""
    path = model_path(req)
    outf_text = str(req.params.get("results") or "").strip()
    outf = Path(outf_text).expanduser() if outf_text else path.with_suffix(".out")
    if not outf.is_file():
        raise ValueError(f"No results at {outf}: run the model with 'Keep the report and results files' first")
    when, values, index = results.snapshot(str(outf), str(req.params.get("when") or "peak"))
    with engine.Model.open(path) as m:
        place = layers.placement(m, str(req.params.get("crs") or ""), anchor(req), path)
        net = layers.read_network(m, place)
    out = ToolOutput()
    prefix = f"{title(path)} at {when}"
    keep = {"node": ("name", "type"), "link": ("name", "type", "from_node", "to_node"), "subcatchment": ("name", "outlet")}
    for kind, feats, label in (("subcatchment", net.subcatchments, "Subcatchments"), ("link", net.links, "Links"), ("node", net.nodes, "Nodes")):
        snap = []
        for f in feats:
            p = f["properties"]
            props = {k: p.get(k) for k in keep[kind]}
            props["time"] = when
            props.update(values.get(kind, {}).get(p["name"], {}))
            snap.append(layers.feature(f["geometry"], props))
        if snap:
            out.layer(f"{prefix} {label}", layers.collection(snap))
    out.message(f"Values at {when} (reporting time {index}).")
    return out


# ---------------------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------------------


def add_model(req: Request) -> dict:
    """Open Model: the system's Open dialog (or the ``path`` given), then the model's layers,
    added with host requests so it works on an empty map (RustGIS runs tools only on a map
    with layers). The coordinate system is the model's own, or worked out (crs_detect)."""
    path = chosen_model(req)
    if path is None:
        host.notify("Open Model: no model chosen.")
        return {"report": "No model chosen."}
    return open_on_map(req, path)


def add_model_options(req: Request) -> dict:
    """Open With Options: Open Model with a coordinate system or a place given."""
    return add_model(req)


def open_demo(req: Request) -> dict:
    """Example Models: one of Saturday-SWMM's examples, or the bundled Mill Creek demo."""
    return examplecmds.open_example(req)


def chosen_model(req: Request) -> Path | None:
    """The model a command opens: its ``path``, else the one picked in the Open dialog
    (None when that's cancelled)."""
    if str(req.params.get("path") or "").strip():
        return model_path(req, "path")
    saved = livecmds.settings()
    try:
        picked = picker.choose_file("Open a SWMM model", ["inp"], saved.get("folder"))
    except picker.NoDialogError as e:
        raise ValueError(f"There's no Open dialog here ({e}): give the model's path in SWMM › Open With Options") from e
    except TimeoutError as e:
        raise ValueError(f"{e}: RustGIS gives a command 2 minutes. Click Open Model again.") from e
    if picked is None:
        return None
    if picked.suffix.lower() != ".inp" or not picked.is_file():
        raise ValueError(f"{picked.name} isn't a SWMM model (.inp)")
    return picked


def open_on_map(req: Request, path: Path) -> dict:
    anchor(req)  # checks the anchor
    return livecmds.open_model(req, path)


def about(req: Request) -> dict:
    """The engine, its compatibility with this plugin, updates and credits."""
    part = str(req.params.get("part") or "Engine")
    if part == "Compatibility":
        return {"report": compatibility_text()}
    if part == "Updates":
        return {"report": updates_text()}
    if part == "Credits":
        return {"report": CREDITS}
    return {"report": engine_text()}


def engine_text() -> str:
    eng = engine.openswmm()
    caps = eng.capabilities() if hasattr(eng, "capabilities") else {}
    feats = ", ".join(f"{k} {'yes' if v else 'no'}" for k, v in (caps.get("features") or {}).items())
    lines = [
        f"SWMM 6 for RustGIS {PLUGIN_VERSION}",
        f"OpenSWMM engine {engine.version()} (catalog revision {engine.catalog().revision()})",
        f"Features: {feats or 'unknown'}",
        f"Engine exports: {caps.get('c_exports', '?')} C functions",
    ]
    threads = caps.get("threads") or {}
    if threads:
        lines.append(f"Threads: {threads.get('logical_cpus', '?')} logical CPUs, OpenMP {'on' if threads.get('omp_available') else 'off'}")
    return "\n".join(lines)


def compatibility_text() -> str:
    r = engine.check_contract()
    lines = [
        f"OpenSWMM {r.version}, catalog revision {r.catalog_revision} (written for revision {engine.CATALOG_REVISION}).",
        f"{len(r.ok)} of {len(engine.CONTRACT)} engine features this plugin uses are there as they were.",
    ]
    if r.renamed:
        lines.append("Renamed by the engine (still working): " + ", ".join(f"{a} → {b}" for a, b in r.renamed.items()))
    if r.missing:
        lines.append("Missing (some tools may fail): " + "; ".join(f"{a}: {b}" for a, b in r.missing.items()))
    else:
        lines.append("Compatible.")
    counts = {k: len(engine.attributes(k)) for k in engine.KINDS}
    lines.append("Attributes the engine lists: " + ", ".join(f"{n} {k}" for k, n in counts.items()) + ".")
    tested = engine_lock()
    if tested:
        lines.append(f"Released with OpenSWMM {tested.get('version')} after its tests passed on {tested.get('tested')}.")
    return "\n".join(lines)


REGISTRY = "https://raw.githubusercontent.com/scott-jeffers/swmm6-rustgis/registry/registry.json"
UPDATE_HOW = (
    "To be offered every new version as soon as it's out: in Plugins › Plugin Manager › Settings, set the registry address to\n"
    f"{REGISTRY}\n"
    "(the RustGIS registry with the newest SWMM 6; every other plugin is still there). Plugin Manager › Installed then shows "
    "Update to X for SWMM 6, one click, no file to download."
)


def newest_plugin() -> str | None:
    """The newest SWMM 6 in this plugin's registry, or None when it can't be told."""
    try:
        info = host.fetch(REGISTRY)
        data = info.get("json") or json.loads(info.get("text") or "{}")
    except Exception:  # noqa: BLE001 - offline, or no network permission
        return None
    for p in data.get("plugins", []):
        if p.get("id") == MANIFEST["id"]:
            return str(p.get("version"))
    return None


def _semver(v: str) -> tuple:
    import re

    m = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?(?:-(.+))?", v or "")
    if not m:
        return (0,)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), 0 if m.group(4) else 1, m.group(4) or "")


def plugin_update_note() -> str:
    """A line about a newer SWMM 6, or "" when this is the newest."""
    newest = newest_plugin()
    if newest and _semver(newest) > _semver(PLUGIN_VERSION):
        return f"SWMM 6 {newest} is out (this is {PLUGIN_VERSION}): Plugins › Plugin Manager › Installed › Update."
    return ""


def updates_text() -> str:
    plugin_line = plugin_update_note() or f"SWMM 6 {PLUGIN_VERSION} is the newest version of this plugin."
    return plugin_line + "\n\n" + engine_updates_text() + "\n\n" + UPDATE_HOW


def engine_updates_text() -> str:
    mine = engine.version()
    try:
        info = host.fetch("https://pypi.org/pypi/openswmm/json")
        data = info.get("json") or json.loads(info.get("text") or "{}")
    except Exception as e:  # noqa: BLE001
        return f"OpenSWMM {mine} is installed. Couldn't check PyPI for a newer one: {e}"
    releases = data.get("releases") or {}
    latest = max(releases, key=_version_key) if releases else data.get("info", {}).get("version", mine)
    if _version_key(latest) > _version_key(mine):
        return (
            f"OpenSWMM {latest} is out; this plugin runs {mine}.\n"
            "This plugin's repository tests every new engine release automatically, and a new version of the plugin "
            "follows when the tests pass: RustGIS then shows Update in Plugins › Plugin Manager."
        )
    return f"OpenSWMM {mine} is the latest release. You're up to date."


def engine_lock() -> dict:
    """engine.lock.json: the engine version this release was tested with, and when."""
    try:
        return json.loads((HERE / "engine.lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _version_key(v: str) -> tuple:
    """Orders PEP 440 versions like 6.0.0a4.dev3 well enough for alpha, beta and rc."""
    import re

    m = re.match(r"(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?(?:\.post(\d+))?(?:\.dev(\d+))?", v)
    if not m:
        return (0,)
    major, minor, patch, pre, pren, post, dev = m.groups()
    # A dev release with no pre-release (6.0.0.dev2) comes before 6.0.0a1.
    pre_rank = -1 if pre is None and dev is not None else {"a": 0, "b": 1, "rc": 2, None: 3}[pre]
    return (int(major), int(minor), int(patch), pre_rank, int(pren or 0), int(post or 0), int(dev) if dev is not None else 10**9)


CREDITS = (
    "OpenSWMM 6 is the community-driven, open-source continuation of the EPA Storm Water Management Model, led by "
    "Caleb Buahin and the HydroCouple project with ASCE/EWRI and the Water Environment Federation: "
    "https://github.com/HydroCouple/openswmm.engine (the original EPA SWMM is in the public domain).\n"
    "RustGIS is by Qiusheng Wu and the opengeos community: https://rustgis.app\n"
    "This plugin (MIT): https://github.com/scott-jeffers/swmm6-rustgis"
)


#: Colours for the status classes Style Results draws.
STATUS_COLORS = {
    "node": {"Flooding": "#c0262d", "Surcharged": "#f28e2b", "OK": "#4e79a7"},
    "link": {"Over capacity": "#c0262d", "Full": "#f28e2b", "OK": "#4e79a7"},
}


def style_results(req: Request) -> dict:
    """Colours result layers by status: red where it floods or runs over capacity."""
    wanted = req.params.get("layer")
    styled = []
    try:
        styled += livecmds.style(livecmds.active(req))
    except ValueError:
        pass
    for layer in host.layers():
        fields = {f.get("name") for f in layer.get("fields") or []}
        name = layer.get("name")
        if layer.get("raster") or not fields & {"status", "runoff_coeff"} or (wanted and name != wanted) or name in styled:
            continue
        if "runoff_coeff" in fields:
            try:
                host.run("layer.symbology", {"layer": name, "type": "graduated", "field": "runoff_coeff", "classes": 5})
                host.run("layer.transparency", {"layer": name, "value": 40})
                styled.append(name)
            except Exception:  # noqa: BLE001 - no runoff coefficients (results loaded from an .out)
                pass
            continue
        kind = (
            "link"
            if fields & {"max_full_flow", "from_node"}
            else "node"
            if fields & {"flood_hours_flooded", "depth_maximum_depth", "peak_depth", "invert_elev"}
            else None
        )
        if kind is None:
            continue
        colors = STATUS_COLORS[kind]
        expr = "CASE " + " ".join(f"WHEN \"status\" = '{k}' THEN '{c}'" for k, c in colors.items()) + " ELSE '#999999' END"
        params: dict[str, Any] = {"layer": name}
        if kind == "link":
            params.update({"stroke": expr, "strokeWidth": "CASE WHEN \"status\" = 'OK' THEN 1.5 ELSE 3 END"})
        else:
            params.update({"fill": expr, "size": "CASE WHEN \"status\" = 'OK' THEN 6 ELSE 10 END"})
        host.run("layer.symbolBy", params)
        styled.append(name)
    if not styled:
        host.notify("No SWMM result layers on the map to style: run a model with Run SWMM Model first.")
        return {"styled": []}
    host.notify(f"Styled {', '.join(styled)}: red floods or runs over capacity, orange surcharges or runs full; subcatchments by runoff coefficient.")
    return {"styled": styled}


if __name__ == "__main__":
    import sys

    if len(sys.argv) >= 4 and sys.argv[1] == "--worker" and sys.argv[2] == "run":
        sys.exit(livecmds.worker(sys.argv[3], PLUGIN_VERSION))
    if len(sys.argv) >= 6 and sys.argv[1] == "--worker" and sys.argv[2] == "design":
        sys.exit(designcmds.worker(sys.argv[3], sys.argv[4], sys.argv[5]))
    if len(sys.argv) >= 5 and sys.argv[1] == "--worker" and sys.argv[2] == "batch":
        sys.exit(scenariocmds.worker(sys.argv[3], sys.argv[4]))
    serve(handle)
