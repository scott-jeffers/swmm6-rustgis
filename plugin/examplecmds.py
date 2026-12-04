"""Example Models: Saturday-SWMM's example models, downloaded and opened on the map.

Each opens as any model does, with its results (so the map, animations, profiles and plots work
at once), its background GIS layers styled as Saturday-SWMM's viewer styles them, and its
alternative design saved as a scenario, so Compare shows what the design changes straight away.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import livecmds
import resultcmds
from rustgis_plugin import Request, host
from swmm6 import examples, live, twod


def open_example(req: Request) -> dict:
    chosen = str(req.params.get("example") or "")
    e = examples.find(chosen)
    if e is None:
        answer = livecmds.open_model(req, livecmds.demo_copy())
        answer["report"] = "Mill Creek: a small storm sewer bundled with the plugin.\n\n" + answer["report"]
        return answer
    todo = examples.missing(e)
    where, got = examples.download(e, progress=host.progress)
    fetched = f"Downloaded {got / 1e6:.1f} MB from Saturday-SWMM into {where}." if todo else f"Opened from {where} (downloaded before; your changes are kept)."
    inp = where / e["model"]
    gis = add_gis(e, where, inp.stem)
    answer = livecmds.open_model(req, inp)
    model = live.Model.of(inp)
    scenario = register_scenario(e, model)
    lines = [f"{e['title']} · {e['place']}", e["about"], "", fetched, answer["report"]]
    if gis:
        lines += ["", "Background layers: " + ", ".join(gis) + "."]
    if scenario:
        lines += ["", scenario]
    # A 2D example: its flood on the map straight away (terrain, peak depth, velocity, hazard).
    f = twod.files(inp)
    if f is not None and f.results is not None and f.results.is_file() and model.out.is_file():
        try:
            resultcmds.flood_map(Request({"params": {}}))
            lines += [
                "",
                "The 2D flood is on the map: peak depth over the terrain in shaded relief, with peak velocity, flood hazard and water level to switch on.",
            ]
        except Exception as err:  # noqa: BLE001 - the model is open; 2D Flood Map can try again
            lines += ["", f"Couldn't draw the 2D flood map ({err}): SWMM › 2D Flood Map."]
    ran = None
    if e.get("run") and not model.out.is_file() and _yes(req.params.get("run", True)):
        ran = livecmds.run(Request({"params": {"wait": 2}}))
        lines += ["", "Running it now, in the background (this one takes several minutes). SWMM › Refresh Results shows the results when it's done."]
    lines += ["", "Try: " + next_steps(e, model, ran is not None)]
    if e.get("credit"):
        lines += ["", "Data: " + e["credit"]]
    lines += ["", f"From Saturday-SWMM's examples: {examples.source()}"]
    return {**answer, "example": e["key"], "folder": str(where), "report": "\n".join(lines)}


def _yes(v: Any) -> bool:
    return v not in (False, "false", "False", 0, "0", "no", "")


def add_gis(e: dict[str, Any], where: Path, stem: str) -> list[str]:
    """The example's background layers, styled as Saturday-SWMM's viewer styles them, in a group.
    Added before the model's layers, so they're under them. Ones already on the map are left as
    they are."""
    there = livecmds.on_map()
    added, names = [], []
    for g in e.get("gis", []):
        names.append(g["name"])
        if g["name"] in there:
            continue
        host.run("layer.addData", {"path": str(where / g["path"]), "name": g["name"]})
        _style(g["name"], g.get("style") or {})
        if not g.get("visible", True):
            host.run("layer.visibility", {"layer": g["name"], "visible": False})
        added.append(g["name"])
    # Web tile layers the viewer shows from the start (the ones it keeps switched off, such as
    # Exton's lidar hillshade, are left out: a tile layer can't be added switched off).
    for t in e.get("tiles", []):
        if t.get("visible") and t["name"] not in there:
            try:
                host.run("map.addTiles", {"url": t["url"], "name": t["name"], "overlay": True, "opacity": 0.5})
                names.append(t["name"])
            except Exception:  # noqa: BLE001 - a background, not the model
                pass
    if added:
        group = f"{stem} background"
        try:
            if group in there:
                host.run("layer.group", {"layer": added, "group": group})
            else:
                host.run("group.add", {"name": group, "layers": added})
        except Exception:  # noqa: BLE001 - a group is tidier, not needed
            pass
    return names


def _style(layer: str, s: dict[str, Any]) -> None:
    """A Saturday-SWMM layer style (color, fill_opacity, line_width, point_radius, label_field)."""
    color = s.get("color")
    try:
        if s.get("point_radius"):
            host.run("layer.marker", {"layer": layer, "shape": "circle", "size": float(s["point_radius"]) * 2})
        if color:
            opacity = s.get("fill_opacity")
            fill = color + (f"{round(float(opacity) * 255):02x}" if opacity not in (None, 1) else "")
            if opacity == 0:
                host.run("layer.noFill", {"layer": layer})
            else:
                host.run("layer.color", {"layer": layer, "color": fill})
            if s.get("line_width") is not None:
                host.run("layer.outline", {"layer": layer, "color": color, "width": float(s["line_width"])})
                host.run("layer.lineStrokes", {"layer": layer, "strokes": [{"color": color, "width": float(s["line_width"])}]})
        if s.get("label_field"):
            host.run("labels.field", {"layer": layer, "field": s["label_field"]})
            host.run("labels.enable", {"layer": layer, "on": True})
    except Exception:  # noqa: BLE001 - a layer that can't take a style keeps RustGIS's
        pass


def register_scenario(e: dict[str, Any], model: live.Model) -> str:
    """The example's alternative design, as a saved scenario Compare finds."""
    s = e.get("scenario")
    if not s:
        return ""
    folder = livecmds.scenarios_folder(model)
    if not (folder / f"{s['name']}.out").is_file():
        return ""
    saved = livecmds.settings().get("scenarios") or {}
    mine = [n for n in saved.get(str(model.inp), []) if n != s["name"]] + [s["name"]]
    saved[str(model.inp)] = mine
    livecmds.settings({"scenarios": saved})
    return f"Scenario '{s['name']}' is saved with its results ({s['description'].rstrip('.')}): SWMM › Compare shows on the map what it changes."


def next_steps(e: dict[str, Any], model: live.Model, running: bool) -> str:
    if running:
        return "once it has run, 2D Flood Map, Animate 2D and 3D Flood View on the SWMM tab (or the SWMM Model panel's 2D tab)."
    if twod.files(model.inp) is not None:
        return (
            "Animate 2D to watch the flood spread street by street on the time slider; 3D Flood View for the water lying on the "
            "terrain; select Flooded Cells and 2D Cell Series for their depth over time, or Probe a spot from the SWMM Model panel; "
            "HGL Profile shows the street water above the pipes."
        )
    steps = ["Animate to play the results on the time slider", "HGL Profile between two nodes", "Plot Results for selected nodes or links"]
    if e.get("scenario"):
        steps.insert(0, f"Compare, to see where '{e['scenario']['label']}' does better or worse")
    if e["key"] in ("lid", "drexel"):
        steps.append("the SWMM Model panel's LID controls and usage")
    return "; ".join(steps) + "."
