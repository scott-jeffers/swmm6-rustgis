# SWMM 6 for RustGIS

Stormwater and sewer modelling in [RustGIS](https://rustgis.app) with
[OpenSWMM 6](https://github.com/HydroCouple/openswmm.engine), the community-driven
continuation of the EPA Storm Water Management Model.

This plugin lets you:

- build a model from GIS layers, fix its connectivity, and set its elevations and
  catchments from terrain and soils;
- open a SWMM model (.inp) as map layers, run it, and see where it floods, surcharges or runs
  over capacity;
- look at any element's inputs and results at any time, chart it, profile the HGL;
- edit the network on the map, or many elements at once, and save it back to the .inp;
- allocate sewage, fit RDII to flow monitoring, calibrate, size pipes and ponds;
- run scenarios side by side.

It has the tools of Autodesk's InfoWater Pro (EPANET in ArcGIS Pro), for SWMM (below).

OpenSWMM 6 is in alpha. The plugin follows it automatically: every new engine release is
tested on every desktop and shipped only when it passes (see
[Staying current with OpenSWMM](#staying-current-with-openswmm)).

![The bundled Mill Creek demo after a run, drawn by RustGIS: flooding junctions and the over-capacity pipe in red, surcharged junctions and pipes flowing full in orange, subcatchments shaded by runoff coefficient](docs/demo-results.png)

*The bundled Mill Creek demo after a run and Style Results. CI draws this map in RustGIS on
every release.*

## Install

This is a Python process plugin. It needs RustGIS 0.9.0 or later, on the desktop
(Windows, macOS or Linux) or the command line. It doesn't run in the web app.

1. Download `swmm6-<version>.rgplugin` from the
   [latest release](https://github.com/scott-jeffers/swmm6-rustgis/releases).
2. In RustGIS, go to **Plugins › Plugin Manager › Settings › Install From File…**.
   On the command line, run `rustgis-cli plugins install swmm6-<version>.rgplugin`.
3. RustGIS prepares the plugin's Python environment, including the OpenSWMM engine and
   pyproj. The first time takes a minute and downloads about 100 MB.

### Updates

So you never download a package by hand again, point RustGIS at this plugin's registry once:
in **Plugins › Plugin Manager › Settings**, set the registry address to

    https://raw.githubusercontent.com/scott-jeffers/swmm6-rustgis/registry/registry.json

It is the RustGIS plugin registry, every plugin and its blocklist, with SWMM 6 set to the
newest release here (the Registry workflow publishes it after every release and daily). From
then on **Plugin Manager › Installed** shows **Update to X** for SWMM 6 as soon as a release is
out: one click. RustGIS doesn't let a plugin replace itself, so the click is yours; the plugin
tells you when one is waiting (once a day, when you open a model, and in **About › Updates**).
Once SWMM 6 is in the [RustGIS registry](https://plugins.rustgis.app) itself, the default
address offers its updates too, after the registry's review.

> [!NOTE]
> Like every Python plugin, this one isn't sandboxed: it runs as a program on your
> computer. The code is all here to read. It reads and writes only the files you name
> (models, and the `.rpt` and `.out` files beside them). The network is used only to
> check for updates: PyPI for a newer engine (**About › Updates**) and this plugin's registry
> for a newer plugin (that, and once a day when you open a model).

## Quick start

1. Open the **SWMM** tab and click **Example Models**, pick one (Drexel campus is a good start)
   and click **Run**: it downloads from Saturday-SWMM and opens with its results, background GIS
   layers and an alternative design to compare (below). For your own model, click **Open Model**
   and pick its .inp.
2. Click **Run**. The results go into the model's own layers, coloured: red where nodes flood
   or pipes run over capacity, orange where they surcharge or run full.
3. Click **Animate** and press Play on the time slider to watch the storm go through the
   network. Select a flooding node and click **HGL Profile** for its long-section.
4. To try a fix, click **Save Scenario** ("Existing"), make the pipe bigger in the Links
   layer (`xsect_geom1`), save your edits (**Edit › Save Edits**), **Run** again, and click
   **Compare**: what got better turns green.

## How it works: the model lives on the map

Opening a model writes `<model>.swmm6.gpkg` beside the .inp: a GeoPackage with a table for
each layer, which RustGIS edits in place. That is what keeps the map, the .inp and the .out
in step without reloading anything:

- **Edit** the layers as you would any GeoPackage: move nodes, change a pipe's size or
  roughness, redraw a subcatchment. Save your edits (**Edit › Save Edits**).
- **Run** writes those edits into the .inp (keeping the previous version as
  `<model>.backup.inp`), runs it with the OpenSWMM 6 engine, and writes the results into the
  same rows: the engine's summary tables, the peak of every variable and when it happened,
  and a `status`. The layers refresh with their styling kept. A run that takes more than a
  minute or so carries on in the background: **Refresh Results** shows it when it's done.
- **Load Results** reads any .out into the layers, including one written by SWMM 5 or
  PCSWMM.
- Opening the model again reopens the GeoPackage, with your edits and results in it, unless
  the .inp was changed elsewhere since.

## 2D surfaces

OpenSWMM 6 routes water over a 2D triangular mesh coupled to the 1D network. A model with a
`[2D_MESH_FILE]` runs as any other (**Run**), and its 2D results go on the map:

- **2D Flood Map**: the terrain from the mesh in shaded relief, the peak flood depth over it,
  and the peak velocity, flood hazard (Defra FD2320) and peak water level as rasters to switch
  on. **Flooded Cells** carry every wet cell's peak depth, level, velocity, hazard, when it
  peaked, when it first got wet and for how long, for Identify and selection.
- **Animate 2D**: the flood extent in depth bands, with flow arrows, at every reporting time
  on the time slider. Export a GIF from Map › Time.
- **3D Flood View**: the terrain in 3D with the flood lying on it at its level.
- **2D Cell Series** (selected cells) and the panel's **Probe** (any place): depth, level
  and velocity over time.
- **HGL Profile** adds the water on the surface above each manhole.

The rasters are GeoTIFFs in `<model> 2D/` beside the model, in the model's coordinate system,
for any other GIS too. Tested on the Bellinge 2D model (155,688 triangles, 1,020 nodes) from
Saturday-SWMM: a 12-hour storm runs in under 8 minutes on two cores, and its maps take 20 s.

## Example models

**SWMM › Example Models** opens the example models of [Saturday-SWMM](https://saturday-swmm.com),
the same ones its viewer shows, downloaded from its
[GitHub repository](https://github.com/scott-jeffers/saturday-swmm/tree/main/examples):

| Example | Where | What's in it |
|---|---|---|
| LID sample | Philadelphia | A small storm sewer with seven kinds of green infrastructure; scenario: no LID. |
| Drexel campus | Philadelphia | 97 parcels with green roofs, permeable pavement and bioretention; building, parcel and inlet layers; scenario: no LID. |
| Northeast Philadelphia sewers | Philadelphia | A sanitary system for 144,000 people: dry-weather flow, RDII, pumps, an equalization basin, control rules; scenario: Bustleton I/I reduction. |
| Downtown Exton stormwater | Exton, Pennsylvania | The Valley Creek watershed built from public GIS, 1,800+ links, checked against USGS StreamStats; seven GIS layers; scenario: upsized culverts. |
| Bellinge | Odense, Denmark | A real network of about 1,000 pipes and 700 subcatchments, with a 24-hour run's results. |
| Bellinge 2D flood | Odense, Denmark | The same network with a 156,000-triangle street surface mesh, with its 2D results: it opens with the flood mapped, ready for Animate 2D and 3D Flood View. |

Each downloads once, into **Documents › SWMM 6 Examples** (a folder per example), and opens from
there after, with your changes kept. It opens with its results, so Animate, HGL Profile and Plot
Results work at once; its background GIS layers are styled as Saturday-SWMM styles them, under the
model; and its alternative design is saved as a scenario, so **Compare** shows on the map what the
design changes. Saturday-SWMM has no results for Bellinge 2D (the engine's 2D results file is 390 MB), so
`scripts/example_results.py` runs it here and its .out, .rpt and a compact copy of its 2D results
(`<model>.2d.npz`, 19 MB, read wherever the full file isn't there) are kept on this
repository's `example-results` branch. The files are pinned to a commit of Saturday-SWMM (`plugin/swmm6/examples.json`);
`python scripts/examples_catalog.py PATH_TO_SATURDAY_SWMM` lists them again from a newer one.

## Building a model from GIS

The **Build** group makes a model out of the GIS data you have, as InfoWater Pro's Model
Builder does:

1. **Build Model from GIS**: pick the layers of manholes (points), pipes (lines), and if you
   have them outfalls and catchments (polygons), and which of their fields hold IDs, rims,
   inverts, depths, diameters and roughness. Pipe ends snap to the nearest manhole within the
   tolerance (or get a junction of their own), pipes are turned to run downhill when their
   inverts say so, catchments drain to their nearest manhole, and a 24-hour SCS Type II design
   storm of the depth you give is added. The model is written to **Documents › SWMM 6 Models**
   and opened.
2. **Fix Connectivity**: **Review** puts what GIS data leaves behind on the map as **Model
   Fixes** (nodes closer than the tolerance, nodes lying on pipes they don't join, pipes drawn
   against the flow, parts that reach no outfall, outfalls with several links, orphan nodes,
   parallel and crossing pipes); **Fix** makes the fixes you tick. A backup is kept.
3. **Elevations from Terrain**: rims from a DEM (any raster on the map), and inverts at a depth
   below ground, graded to a least slope; conduit lengths in 3D.
4. **Subcatchment Builder**: area, width (area ÷ flow length, or √area), slope from the DEM,
   imperviousness from building and paving footprints, infiltration from a soils layer's
   hydrologic groups, and outlets to the nearest node.

Tested on Chester County's published storm pipes, inlets and outfalls for downtown Exton
(over 500 pipes) with a USGS 3DEP DEM: built, fixed, elevated, checked and run.

## Like InfoWater Pro

- **The Attribute tab.** The SWMM Model panel opens on **Attribute**: choose the results
  (this model's run, or any scenario's) and the time at the top, **Find** an element by its ID
  (it's selected and zoomed to) or **Use Map Selection**, and see its inputs to edit (**Save
  Changes**) and its results at that time and at their peaks. **Graph** charts it over time,
  **Report** shows its rows in the status report.
- **Messages**: what each run, check, fix, build and search found and did, newest first.
- **Working sets** (the **Sets** tab, and **Save Working Set** under Network): name the map's
  selection, a query on any field (an input such as `xsect_geom1`, or a result such as
  `peak_capacity ≥ 0.99` or `status = Flooding`), everything upstream or downstream of the
  selection, or the path between two nodes. Choosing a set selects it on the map.
- **Group Edit**: set, multiply or add to one attribute (roughness, diameter, invert_elev,
  imperv_pct, width…) of every element of a set or of the selection. The engine checks the
  model first; the previous .inp is kept.
- **HGL Profile**: through two or more selected nodes (or the nodes you name, in order, or
  one node down to its outfall). Ground, pipes, the branches joining, the HGL at every time
  (with Play) and its peak, freeboard, flows and slopes, and a scenario's HGL beside this
  run's. It prints on one landscape page and saves as SVG.
- **Scenarios from data sets**: **Add to Scenario** records a change (an attribute of a
  working set or of every element of a kind, the rain gages' scale factor, a simulation
  option) in a scenario, which may inherit another's changes. **Run Scenarios** runs them in
  the background, **Scenario Report** sets BASE and every scenario side by side (flooding,
  flood volume by node, full pipes, outfall peaks, continuity), **Open Scenario** opens one's
  own model, and the Attribute tab, **Compare** and the profile read any scenario's results.
- **Allocate Dry-Weather Flow**: population (times a per-capita rate) or metered flow on
  points or polygons goes to the nearest manhole, or is shared among the manholes inside each
  polygon, as `[DWF]` baselines with an hourly diurnal pattern.
- **Fit RDII (RTK)**: from a flow monitor's record, the flow less its dry-weather flow (from
  the record's dry days, or the model's run) is the RDII; three triangular unit hydrographs
  (short, medium, long) are fitted to it against the rain, charted, and written as the node's
  `[RDII]` and a `[HYDROGRAPHS]` entry.
- **Calibrate**: multipliers on up to four parameter groups (subcatchment widths,
  imperviousness, roughness, the rain…) are searched within their ranges, run after run, for
  the best mean Nash-Sutcliffe fit to the observed data loaded, by Dynamically Dimensioned
  Search; a page charts the fit before and after.
- **Size Pipes**: circular pipes are stepped up through commercial sizes until none runs
  fuller than the target or floods the node above it, and none is smaller than a pipe flowing
  into it. **Size Pond**: the storage area that leaves the freeboard asked.

Calibrate, Size Pipes, Size Pond and Run Scenarios run in the background; click again to see
a search that outlasts the wait. They change the model only when you tick Apply.

## The SWMM Model panel

**SWMM › SWMM Model** opens a pane beside the map. Besides its Attribute, Sets and Messages
tabs (above), its **Model** tab is like the OpenSWMM GUI's Object Browser and Property Editor:
a tree of every object in the model, grouped as the SWMM GUIs group them, with counts and a
search box. Choose one to edit it:

- objects on the map (nodes, links, subcatchments, rain gages) are selected and zoomed to,
  and their fields edited on their layer (**Run** saves them to the .inp);
- everything else (the simulation options, climatology, curves, time series, patterns,
  control rules, LIDs, aquifers, snow packs, pollutants, land uses, inflows, transects,
  streets, inlets, 2D options) is edited in the .inp. The engine reads the edited model before
  it is saved: an edit it refuses isn't saved, and the error says why. The previous .inp is
  kept as `<model>.backup.inp`.

Its Results tab plots the selected elements (with observed data and goodness of fit), opens
the status report and draws HGL profiles; its 2D tab maps, animates and probes the surface.

[docs/PARITY.md](docs/PARITY.md) compares the plugin with HydroCouple's OpenSWMM GUI, feature
by feature.

## What's in it

The **SWMM** ribbon tab:

| Group | Button | What it does |
|---|---|---|
| Model | **Open Model** | Your system's file dialog, then the model on the map: Nodes, Links, Subcatchments, Subcatchment Outlets and Rain Gages, with every attribute the engine lists. The coordinate system is worked out for you (below). Works on an empty map. |
| Model | **Open With Options** | The same with a coordinate system you give (remembered beside the model as a `.prj`), or a place for a model drawn on a blank canvas. |
| Model | **Example Models** | Saturday-SWMM's example models (below), or the bundled Mill Creek demo. |
| Build | **Build Model from GIS**, **Fix Connectivity**, **Elevations from Terrain**, **Subcatchment Builder** | See Building a model from GIS, above. |
| Loads | **Allocate Dry-Weather Flow**, **Fit RDII (RTK)**, **Load Observed** | Sewage onto manholes; RDII from flow monitoring; measured data for plots and calibration. |
| Simulate | **Run** | Edits into the .inp, the simulation, the results into the layers. |
| Simulate | **Refresh Results** | Shows a run that finished in the background. |
| Simulate | **Load Results** | Any SWMM .out into the layers. |
| Simulate | **Calibrate**, **Size Pipes**, **Size Pond** | See Like InfoWater Pro, above. |
| Results | **Style Results** | Colours by `status`; subcatchments by runoff coefficient. |
| Results | **Animate** / **Stop Animation** | The results over time on the time slider, one step per reporting time, opened at the peak: nodes by how full they are (flooding ones grow), links by how full they run. Map › Time exports a GIF. |
| Results | **HGL Profile** | Select two or more nodes (or one, to go down to its outfall): a long-section of the ground, pipes, branches, peak HGL and the HGL at every reporting time, with Play, freeboard, flows and a scenario's HGL, in your browser. |
| Results | **Plot Results** | Time series of the selected elements, every variable, with observed data (**Load Observed**) and its goodness of fit: NSE, KGE, R², RMSE, PBIAS, peak error. |
| Results | **Status Report** | The run's report, with its sections listed and warnings marked. |
| 2D Surface | **2D Flood Map**, **Animate 2D**, **3D Flood View**, **2D Cell Series** | See 2D surfaces, above. |
| Results | **SWMM Time Series** | A table of one variable over time for chosen elements or the whole system. |
| Network | **Trace Upstream** / **Trace Downstream** | Selects everything upstream (with its drainage area) or downstream (to the outfall) of the selected nodes or links. |
| Network | **Check Model** | Problems to fix before running, on the map as **Model Check**: no outfall, orphan and dead-end nodes, parts that drain nowhere, adverse or flat slopes, crowns above rims, zero lengths or sizes, very short conduits, pipes smaller than the one upstream, lengths that differ from the map, missing subcatchment outlets. |
| Network | **Save Working Set**, **Group Edit** | Named sets of elements, and one attribute changed across one. |
| Network | **Update Lengths** | Conduit lengths from their lines on the map (the selected conduits, or all). |
| Scenarios | **Save Scenario** | The model as it is now, with its results, under a name. |
| Scenarios | **Add to Scenario**, **Run Scenarios**, **Scenario Report**, **Open Scenario**, **Delete Scenario** | Scenarios from data sets (above). |
| Scenarios | **Compare** | The latest results against a scenario's, on the layers: Fixed and Better in green, Worse in orange, New problems in red, with the changes in `cmp_` fields. |
| Model | **About SWMM 6** | The engine in use, its compatibility with this plugin, updates and credits. |

The tools (**Open SWMM Model**, **Run SWMM Model**, **Save Layers to SWMM Model**, **SWMM
Time Series**, **SWMM Results Snapshot**) are in the **Tools** pane under **Plugins › SWMM
6**, for scripts (`gp.run`), RustGIS models and the command line. They work on files and
add layers of their own.

The plugin also gives the RustGIS **AI Assistant** a skill. You can ask it to "run the
model and tell me where it floods" or "what if C4 were 900 mm?".

### Where your model lands on the map

Most SWMM models don't say which coordinate system they're drawn in: SWMM 5 has nowhere to
put it. A state plane coordinate in feet falls inside the areas of over a hundred coordinate
systems, so the numbers alone can't tell. The plugin works it out from evidence, as you
would, and takes a coordinate system only when the model's coordinates land inside its area
(and on top of the GIS data kept with it, when there is some):

1. the model's own `[OPTIONS] CRS` (SWMM 6), or the one you give;
2. coordinates that are already longitudes and latitudes;
3. a `<model>.prj` beside the model;
4. a coordinate system named in the files kept with it: a project or sidecar JSON
   (`"crs": "EPSG:2272"`), another `.prj`, a GeoJSON `crs`;
5. GeoJSON layers in longitude and latitude in the model's folder: the coordinate system that
   puts the model on top of them;
6. places named in the model's title and notes, or its folder's name, matched against the
   areas of use in the EPSG registry. "Philadelphia" is a county in Pennsylvania South's, so
   a Philadelphia model drawn in state plane feet opens in EPSG:2272.

The status bar and the run report say which coordinate system was used and why, and any
others that would also fit. If nothing gives it away, **Open Model** says so: give the EPSG
code once in **Open With Options**, with **Remember** ticked, and it's saved beside the model
as a `.prj` that every tool reads from then on.

A model drawn on a blank canvas (EPA's examples, for instance) is placed at the longitude and
latitude you give, 0°, 0° by default. Distances and angles keep their true scale, and saving
maps the coordinates back exactly.

### Saving edits into the .inp

Features are matched to model elements by `name`:

- A feature whose name is already in the model updates that element's geometry and every
  writable attribute that differs. Nothing else in the .inp changes: time series, curves,
  controls, pollutants and options are kept.
- A feature with a new name becomes a new node, or a new link between its `from_node` and
  `to_node`.
- A model element with no feature is kept as it was.
- Adding new subcatchments isn't supported yet. New subcatchment features are reported and
  skipped.

Saving edits into the GeoPackage is yours to do (**Edit › Save Edits**): RustGIS doesn't let
a plugin do it, and Run says so if there are edits still to save.

## Staying current with OpenSWMM

OpenSWMM 6 is an alpha, so its Python API still moves. The plugin was built so that the
engine can change without breaking it, and so that a change that does break it is caught
before you see it.

**1. All engine calls go through one module: [`plugin/swmm6/engine.py`](plugin/swmm6/engine.py).**
Where it can, it reads the engine through the engine's own machine-readable API catalog
(`openswmm.engine.catalog`). The layers' fields, their units and whether they can be
written all come from the catalog. That has three consequences:

- An attribute the engine adds becomes a new field without a code change.
- A renamed attribute keeps working, because the catalog maps old names to new ones.
- A removed one is reported instead of crashing the plugin.

**2. A contract.** `CONTRACT` in `engine.py` lists every engine path the plugin relies on.
[`scripts/check_engine.py`](scripts/check_engine.py) checks each one against an engine
version, and reports which are present, renamed or missing. It also reports what the
release changed in the engine's API since the last snapshot
([`engine/catalog-snapshot.json`](engine/catalog-snapshot.json)).

**3. A daily watch:** [`.github/workflows/engine-watch.yml`](.github/workflows/engine-watch.yml).

```mermaid
flowchart LR
    A[PyPI: new openswmm<br/>with wheels for every desktop] --> B[Move the pin on a branch]
    B --> C{Linux · Windows ·<br/>macOS arm · macOS Intel}
    C --> D[Contract]
    C --> E[Tests]
    C --> F[Results baselines]
    D & E & F --> G{Verdict}
    G -- all pass --> H[PR merged automatically,<br/>tagged, released]
    H --> I[Release checked end to end<br/>in RustGIS, then a registry PR]
    I --> J[RustGIS users<br/>see Update]
    G -- results moved --> K[PR labelled results-changed,<br/>refreshed baselines in the diff,<br/>waits for a person]
    G -- contract or test broke --> L[PR labelled needs-fix<br/>and an issue; users stay<br/>on the tested engine]
```

The watch never strands anyone:

- **Only tested engines ship.** `plugin/requirements.txt` pins one exact openswmm version,
  and the pin moves only when every check passes.
- **Releases can't change after the fact.** A published package never changes, so an
  engine release can't break a plugin version someone already installed.
- **Every desktop is covered.** A new openswmm release counts only once PyPI has wheels
  for every desktop: Windows x64, macOS Apple silicon and Intel, and Linux x64.
- **The numbers are checked.** [`tests/baselines/`](tests/baselines) holds each test
  model's peak depths, flood volumes, peak flows and continuity. If a new engine moves
  any of them by more than 5%, the update waits for a person. The refreshed baselines are
  committed in its pull request, so the diff shows exactly what moved.
- **Users can check for themselves.** In RustGIS, **About › Compatibility** runs the same
  contract check against the installed engine, and **About › Updates** says when a newer
  engine is out.

[`ci.yml`](.github/workflows/ci.yml) also runs weekly against the latest RustGIS, because
a new RustGIS can break a plugin as easily as a new engine.

### One-time setup for the maintainer

1. In **Settings › Actions › General**, turn on **Allow GitHub Actions to create and approve
   pull requests**. Without it, the engine watch can't open its pull requests.
2. Optionally, add a `REGISTRY_TOKEN` secret: a fine-grained or classic token that can
   fork `opengeos/rustgis-plugins` and open pull requests there. With it, each release
   opens its own registry pull request. Without it, the release summary tells you what to
   submit.
3. Optionally, set these repository variables:
   - `ENGINE_AUTO_RELEASE` = `false` makes the watch stop at the pull request, so a person
     merges every engine update.
   - `RUSTGIS_VERSION` (for example `v0.9.0`) tests against a fixed RustGIS instead of the
     latest.
4. For the first release, push a tag: `git tag v0.1.0 && git push origin v0.1.0`. Then
   open a pull request on [opengeos/rustgis-plugins](https://github.com/opengeos/rustgis-plugins)
   that adds `registry/swmm6.json` from the release, or let `REGISTRY_TOKEN` do it. The
   registry is curated, and every version is reviewed before it's listed.

To try an engine version by hand, go to **Actions › Engine watch › Run workflow** and
enter the version.

## Develop

You need Python 3.12.

```sh
pip install -r plugin/requirements.txt pytest pre-commit
pytest                                  # unit, protocol, round-trip and baseline tests
python scripts/check_engine.py          # the engine contract and API report
python scripts/package.py               # check and package into dist/
pip install rustgis && python scripts/smoke_session.py   # run every tool inside real RustGIS
pre-commit run --all-files              # lint
```

To work on it live in RustGIS, use **Plugins › Plugin Manager › Settings › Add Plugin
Folder…** and pick `plugin/`.

| Path | What |
|---|---|
| `plugin/main.py` | The tools and commands. |
| `plugin/swmm6/engine.py` | Everything that touches OpenSWMM: the contract, catalog-driven attributes, the model, results. |
| `plugin/swmm6/layers.py` | A model as GeoJSON layers, and the Field Guide. |
| `plugin/swmm6/results.py` | Summary tables as fields, status, run summary, time series, snapshots. |
| `plugin/swmm6/edit.py` | Layers back into a model. |
| `plugin/swmm6/geo.py` | CRS and local placement (pyproj). |
| `plugin/engine.lock.json` | The engine version this release was tested with. |
| `plugin/skills/` | The AI Assistant skill. |
| `scripts/bump_engine.py` | Finds installable openswmm releases on PyPI and moves the pin. |
| `scripts/check_engine.py` | The contract check and the API diff. |
| `scripts/registry_pr.py` | Opens the registry pull request for a release. |
| `scripts/smoke_session.py` | End to end in RustGIS's Python package, drawing `docs/demo-results.png`. |
| `docs/UPSTREAM-NOTES.md` | What we found in the engine's API, for the OpenSWMM project. |

## Credits

- [OpenSWMM](https://github.com/HydroCouple/openswmm.engine) is led by Caleb Buahin and
  the HydroCouple project, with ASCE/EWRI and the Water Environment Federation. It
  continues EPA SWMM, which is in the public domain.
- [RustGIS](https://github.com/opengeos/RustGIS) is by Qiusheng Wu and the opengeos
  community. `plugin/rustgis_plugin.py` comes from the
  [Python plugin template](https://github.com/opengeos/rustgis-python-plugin-template).
- The example models in `tests/data/` are from the OpenSWMM repository.

MIT licensed. The OpenSWMM engine carries its own licence.
