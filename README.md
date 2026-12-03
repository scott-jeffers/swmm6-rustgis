# SWMM 6 for RustGIS

Stormwater and sewer modelling in [RustGIS](https://rustgis.app) with
[OpenSWMM 6](https://github.com/HydroCouple/openswmm.engine), the community-driven
continuation of the EPA Storm Water Management Model.

This plugin lets you:

- open a SWMM model (.inp) as map layers;
- run it;
- see where it floods, surcharges or runs over capacity;
- chart any node, link or subcatchment over time;
- edit the network on the map and save it back to the .inp.

OpenSWMM 6 is in alpha. The plugin follows it automatically: every new engine release is
tested on every desktop and shipped only when it passes (see
[Staying current with OpenSWMM](#staying-current-with-openswmm)).

![The bundled Mill Creek demo after a run, drawn by RustGIS: flooding junctions and the over-capacity pipe in red, surcharged junctions and pipes flowing full in orange, subcatchments shaded by runoff coefficient](docs/demo-results.png)

*The bundled Mill Creek demo after Run SWMM Model and Style Results. CI draws this map in
RustGIS on every run.*

## Install

This is a Python process plugin. It needs RustGIS 0.9.0 or later, on the desktop
(Windows, macOS or Linux) or the command line. It doesn't run in the web app.

1. Download `swmm6-<version>.rgplugin` from the
   [latest release](https://github.com/scott-jeffers/swmm6-rustgis/releases).
2. In RustGIS, go to **Plugins › Plugin Manager › Settings › Install From File…**.
   On the command line, run `rustgis-cli plugins install swmm6-<version>.rgplugin`.
3. RustGIS prepares the plugin's Python environment, including the OpenSWMM engine and
   pyproj. The first time takes a minute and downloads about 100 MB.

Once the plugin is listed in the [plugin registry](https://plugins.rustgis.app), you'll
also find it under **Plugins › Plugin Manager › Browse**. RustGIS then offers **Update**
for each new release.

> [!NOTE]
> Like every Python plugin, this one isn't sandboxed: it runs as a program on your
> computer. The code is all here to read. It reads and writes only the files you name
> (models, and the `.rpt` and `.out` files beside them). The network is used only by
> **About › Updates**, which checks PyPI for a newer engine.

## Quick start

1. Open the **SWMM** tab and click **Try the Demo** to load the bundled Mill Creek demo: six
   subcatchments, a storm sewer, a detention pond and one undersized pipe. (For your own
   model, click **Open Model** and pick its .inp.)
2. Click **Run SWMM Model** and leave the model blank to run the demo. The results come in
   as new layers, with a run summary and the system time series.
3. Click **Style Results**. Junctions J2 and J4 flood, so they turn red. So does pipe C4,
   which runs at 173% of its full-flow capacity.
4. Click any feature to see its results. The **Field Guide** table explains every field
   and gives its units.

To try a fix, open the demo's **Links** layer and change C4's `xsect_geom1` (its diameter)
from 0.6 to 0.9. Then run again with that layer as **Edited links layer**. J4 stops flooding.

## What's in it

The **SWMM** ribbon tab has these groups:

| Group | Button | What it does |
|---|---|---|
| Model | **Open Model** | Opens your system's file dialog, then adds the .inp to the map as layers: Nodes, Links, Subcatchments, Subcatchment Outlets and Rain Gages. Each feature carries every attribute the engine lists. The coordinate system is worked out for you (below). Works on an empty map. |
| Model | **Open With Options** | The same, with a coordinate system you give (remembered beside the model as a `.prj`), or a place for a model drawn on a blank canvas. |
| Model | **Try the Demo** | The bundled Mill Creek demo. |
| Model | **Save Layers to SWMM Model** | Writes edited layers into a .inp. Changes to geometry and attributes are saved, and new nodes and links are added. Everything else in the template is kept: time series, curves, controls, pollutants and options. |
| Simulate | **Run SWMM Model** | Runs the model, optionally with edited layers in place of the model's own. The results layers carry peak depth and HGL, flooding hours and volume, surcharge, peak flow and velocity, max/full flow and depth, and a `status` field. The run adds a **Summary** table (continuity errors, mass balance, findings, engine warnings) and a **System Time Series** table. |
| Results | **Style Results** | Colours result layers by `status`: red where nodes flood or links run over capacity, orange where they surcharge or run full. Subcatchments are shaded by runoff coefficient. |
| Results | **SWMM Results Snapshot** | Every element's values at one reporting time: the peak by default, a time index, or a date-time. |
| Results | **SWMM Time Series** | A table of one variable over time (depth, flow, runoff, flooding…) for chosen elements or the whole system. Leave the names blank to get the five largest peaks. |
| Engine | **About SWMM 6** | Four tabs. **Engine** shows the engine version and capabilities. **Compatibility** checks the engine against what this plugin relies on. **Updates** checks PyPI for a newer engine. **Credits** lists the people behind it. |

Every tool is also in the **Tools** pane, under **Plugins › SWMM 6**. Scripts can run
them with `gp.run` (`plugin:swmm6/run-model` and so on), as can RustGIS models and the
command line.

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

### Saving edits

Features are matched to model elements by `name`:

- A feature whose name is already in the model updates that element's geometry and every
  writable attribute that differs.
- A feature with a new name becomes a new node, or a new link between its `from_node` and
  `to_node`.
- A model element with no feature is kept as it was.
- Adding new subcatchments isn't supported yet. New subcatchment features are reported and
  skipped.

Coordinates that haven't moved are left exactly as they were. The **Field Guide** says
which fields are written back.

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
