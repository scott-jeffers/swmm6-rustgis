---
name: swmm-modeling
description: Use when the user wants to work with a SWMM stormwater or sewer model (.inp) in RustGIS - build one from GIS layers, open it on the map, run a simulation, find flooding or surcharged pipes, chart depths or flows over time, profile the HGL, edit many elements at once, run scenarios, allocate dry-weather flow, fit RDII, calibrate, or size pipes and ponds.
---

# SWMM modelling with the SWMM 6 plugin

The SWMM 6 plugin runs the OpenSWMM 6 engine (the community continuation of EPA SWMM). Its
tools run through `gp.run` with the ids below; each takes a model or results file by path.

## Tools

| Tool | What it does | Key parameters |
|---|---|---|
| `plugin:swmm6/open-model` | Adds a .inp model as layers: `<model> Nodes`, `Links`, `Subcatchments`, `Subcatchment Outlets`, `Rain Gages`, plus `Options` and `Field Guide` tables | `model` (.inp path), `crs` (blank: the model's own, else worked out from the files beside it), `anchor_lon`/`anchor_lat` (where to put a model with no CRS) |
| `plugin:swmm6/run-model` | Runs the model and adds `<model> Results ...` layers with peak depths, flooding, surcharge, peak flows and a `status` field, plus `Results Summary` and `Results System Time Series` tables. Writes `<model>.rpt` and `<model>.out` beside the model | `model`, `save_files` (true), optional `nodes`, `links`, `subcatchments`: edited layers to run in place of the model's |
| `plugin:swmm6/save-model` | Writes edited layers back into a .inp, keeping everything else the template has | `template` (the .inp the layers came from), `nodes`, `links`, `subcatchments`, `gages` (layer names), `output` (blank: `<template>_edited.inp`) |
| `plugin:swmm6/time-series` | A table of a variable over time | `results` (.out), `kind` (node, link, subcatchment, system), `names` (comma-separated; blank: the 5 largest peaks), `variable` |
| `plugin:swmm6/snapshot` | Layers of every element's values at one time | `model`, `results` (blank: the .out beside the model), `when` (`peak`, an index, or `2026-06-01 00:30`) |

The live model (commands; they work on the model opened last, or the one `model` names):
`plugin:swmm6/run` saves the map's edits to the .inp, runs it and puts the results into the
model's own layers (`<model> Nodes`, `<model> Links`...: `status`, `peak_depth`, `peak_flow`,
the engine's summary fields); `refresh-results`; `load-results` with `{"path": "x.out"}`;
`animate` (time slider); `hgl-profile` (select one or two nodes first); `trace-upstream`
and `trace-downstream` (select first); `check-model`; `update-lengths`; `save-scenario` with
`{"name": "Existing"}`; `compare` with `{"scenario": "Existing"}`. Edits the user made must
be saved by the user (Edit › Save Edits) before `run`; never try to save them yourself.

2D models (`[2D_MESH_FILE]`): after `run`, `plugin:swmm6/flood-map` maps the peak depth,
velocity, hazard and water level over the terrain; `animate-2d` puts the flood on the time
slider; `view-3d` shows it in 3D (`{"off": true}` to go back); `cell-series` charts the
selected Flooded Cells. The run's report lists the 2D surface's flooded area and hazard.

The SWMM Model panel's commands edit any object: `explorer-choose` with
`{"panel": {"objects": "s|OPTIONS"}}` (or `"o|CURVES|<name>"`) shows its fields, and
`explorer-save` with `{"panel": {"objects": ..., "props": {field: value}}}` saves them, checked
by the engine. Ask the user before changing their model.

Opening (these work on an empty map, where tools don't): `plugin:swmm6/add-model` with
`{"path": "C:/Models/site.inp"}` adds a model's layers (without a path it shows the user the
system's Open dialog, so always pass one from a script or the assistant);
`plugin:swmm6/add-model-options` the same with `crs` and `remember` (save `<model>.prj`);
`plugin:swmm6/open-demo` the bundled demo, or with `{"example": "lid" | "drexel" | "phl" | "ext" | "1d" | "2d"}` one of Saturday-SWMM's example models, downloaded and opened with results, GIS layers and a scenario to Compare; `plugin:swmm6/style-results` colours result layers by `status` (red: flooding or
over capacity; orange: surcharged or full); `plugin:swmm6/about` with `{"part": "Engine" |
"Compatibility" | "Updates" | "Credits"}`.

Building and InfoWater-style tools (commands; parameters as their forms name them):
`build-from-gis` (`nodes`, `conduits`, `outfalls`, `subcatchments` layers and their field
names, `units`, `snap`, `storm_depth`), `fix-connectivity` (`mode` Review|Fix),
`elevations-from-terrain` (`dem` raster layer), `subcatchment-builder`;
`save-set` (`name`, `source` Map selection|Query|Upstream of the selection|Downstream of the
selection|Path between two selected nodes, and for a query `kind`, `field`, `op`, `value`),
`group-edit` (`set` or blank for the selection, `kind` Links|Nodes|Subcatchments,
`attribute`, `how` Set to|Multiply by|Add, `value`); `hgl-profile` also takes `nodes` (IDs in
order) and `compare` (a scenario); `scenario-change` (`scenario`, `parent`, `what`, `set`,
`attribute`, `how`, `value`), `run-scenarios`, `scenario-report`, `open-scenario`,
`delete-scenario`; `allocate-dwf` (`layer`, `field`, `field_is`, `rate`, `method`);
`rdii-fit` (`node`, `observed` CSV, `area`, `dwf`); `calibrate` (`p1`..`p4` attributes,
`p1_kind`, `p1_range` like `0.5-2`, `runs`, `apply`), `size-pipes` (`set`, `target`,
`apply`), `size-pond` (`node`, `freeboard`, `apply`). Calibrate, sizing and Run Scenarios run
in the background: call them again to get a result that outlasted the wait. Ask the user
before applying changes to their model. The panel's Attribute tab: `attr-find` with
`{"panel": {"find": {"id": "J4"}}}` shows an element's results; `attr-show` with
`{"panel": {"time": 120}}` at a reporting time.

## Fields worth knowing

- Nodes: `status` (Flooding, Surcharged, OK), `depth_maximum_depth`, `depth_maximum_hgl`,
  `flood_hours_flooded`, `flood_total_flood_volume`, `surcharge_hours_surcharged`,
  `inflow_maximum_total_inflow`; inputs `invert_elev`, `max_depth`, `type`.
- Links: `status` (Over capacity, Full, OK), `max_full_flow` (peak / full-pipe flow),
  `max_full_depth`, `flow_maximum_flow`, `flow_maximum_veloc`; inputs `xsect_shape`,
  `xsect_geom1` (diameter or depth), `length`, `roughness`, `offset_up`, `offset_dn`.
- The `Field Guide` table lists every field with its meaning and units, and whether
  save-model writes it. Units follow the model's flow units (US or SI).

## Recipes

- "Where does it flood?": run-model, then select `status = 'Flooding'` on the Results Nodes
  layer; the Summary table's Findings rows give counts and the worst node.
- "What if this pipe were bigger?": open-model, edit `xsect_geom1` on the Links layer, then
  run-model with `links` set to that layer, and compare `status` before and after.
- "Chart the hydrograph at J4": time-series with `kind` node, `names` J4, `variable`
  total_inflow (or depth), on the `.out` beside the model.
- A model without a CRS has one worked out from the files kept with it (a .prj, a project
  JSON, GeoJSON layers beside it, places its title names); the open message says which and
  why. When nothing gives it away the model lands at 0°, 0°: ask the user for its EPSG code
  (for example EPSG:2272 for Pennsylvania South state plane, feet) and run
  `add-model-options` with `crs` and `remember: true`, which saves `<model>.prj` so every
  tool uses it from then on.

Say which engine version ran (the Summary table's Engine row) when reporting results.
