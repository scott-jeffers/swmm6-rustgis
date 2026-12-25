# Changelog

Engine updates are added here by the engine-watch workflow (`scripts/bump_engine.py`).

## 0.6.4 - 2026-12-25

- OpenSWMM engine 6.0.0a4.dev3 → 6.0.0a4.dev5 (automated: tests, contract and baselines passed).

## 0.6.3 - 2026-12-09

- Each release also carries **swmm6-core**, the plugin's GIS-free core (the .inp model, the
  engine, results, checks, building, loads, scenarios, calibration and design) as a wheel, for
  the [QGIS plugin](https://github.com/scott-jeffers/swmm6-qgis) and anyone else
  (`scripts/build_core.py`). A test keeps the core free of anything RustGIS.

## 0.6.2 - 2026-12-04

- The panel's properties form shows the element chosen: moving from one element to another
  (by Find, the map's selection or the Model tab's tree) kept the first one's values in the
  fields both share, such as type and invert.

## 0.6.1 - 2026-12-04

- **Find** in the Attribute tab centres the map on a node at street scale; zooming to a single
  point's selection showed the whole world instead.

## 0.6.0 - 2026-12-04

The tools of InfoWater Pro, Autodesk's modelling suite in ArcGIS Pro, for SWMM.

- **Build a model from GIS.** **Build Model from GIS** makes a new model from layers of
  manholes, pipes, outfalls and catchments, mapping their fields, snapping ends to nodes,
  turning pipes to run downhill and adding a design storm. **Fix Connectivity** finds what GIS
  data leaves behind (nodes digitised twice, pipes against the flow, parts with no outfall,
  orphans, outfalls with several links), puts it on the map, and fixes it.
  **Elevations from Terrain** sets rims and inverts from a DEM; **Subcatchment Builder** sets
  area, width, slope, imperviousness, infiltration and outlets from shapes, a DEM, footprints
  and soils.
- **The panel works like InfoWater's Attribute tab.** It opens on **Attribute**: the results
  (this run's or a scenario's) and the time at the top, **Find** by ID or **Use Map Selection**,
  the element's inputs to edit and its results at that time and at their peaks, **Graph** and
  **Report**. A **Messages** tab keeps what each tool found and did.
- **Working sets and Group Edit.** Name a set of elements from the selection, a query on any
  field (inputs or results: `peak_capacity ≥ 0.99`), a trace or a path; then set, multiply or
  add to one attribute of all of them, checked by the engine.
- **A complete profile.** **HGL Profile** goes through any nodes in order, shows the branches
  joining, freeboard, flows and slopes, a scenario's HGL beside this run's, prints and saves as SVG.
- **Scenarios from data sets.** **Add to Scenario** records changes (an attribute of a working
  set, the rain, an option) as a scenario, which can inherit another's. **Run Scenarios** runs
  them in the background; **Scenario Report** sets BASE and every scenario side by side;
  **Open Scenario** opens one to look at and edit.
- **Loads.** **Allocate Dry-Weather Flow** puts population or metered flow from points or
  polygons on the nearest manholes (or shares it among those inside), with a diurnal pattern.
  **Fit RDII (RTK)** fits short, medium and long unit hydrographs to a flow monitor's
  rain-derived inflow and writes them into the model.
- **Calibration and design.** **Calibrate** searches multipliers on up to four parameter groups
  for the best fit to observed data (Dynamically Dimensioned Search). **Size Pipes** steps
  circular pipes up through commercial sizes until none runs too full or floods; **Size Pond**
  finds the storage area that leaves the freeboard asked. Each runs in the background and
  changes the model only when asked.
- The ribbon's groups: Model, Build, Loads, Simulate, Results, 2D Surface, Network, Scenarios.
- New requirement: rasterio (terrain), except on Windows on ARM, which has no wheels for it.

## 0.5.1 - 2026-12-04

- **Every example opens with its results, 2D included.** Bellinge 2D now comes with the results
  of an OpenSWMM 6 run (its 1D .out and a compact copy of the 2D results, 19 MB instead of the
  engine's 390 MB), and opens with the flood on the map: peak depth over the terrain in shaded
  relief, with velocity, hazard and water level to switch on, ready for Animate 2D and 3D Flood
  View. No run needed.
- **Opening a model shows the results beside it.** Open Model on a 2D model with results beside
  it (the engine's .2d.h5, or its compact .2d.npz) maps the 2D surface too, as a run does; and
  reopening any model loads results made since it was last open (a run elsewhere, a download).
- **The 2D flood under the network.** The flood map's layers go under the model's nodes and
  links, and over its subcatchments; the terrain lets the basemap show through.

## 0.5.0 - 2026-12-04

- **Example Models.** Try the Demo is now a window of Saturday-SWMM's example models, the ones
  its viewer shows: the LID sample, Drexel campus, Northeast Philadelphia's sanitary sewers,
  downtown Exton's stormwater, and Bellinge in 1D and 2D (plus the bundled Mill Creek demo).
  Each downloads from Saturday-SWMM's GitHub once, into Documents › SWMM 6 Examples, and opens
  with its results, its background GIS layers styled as the viewer styles them, and its
  alternative design saved as a scenario to Compare. Bellinge 2D starts its run in the
  background.

## 0.4.1 - 2026-12-04

- **Updates in one click.** This plugin now publishes its own RustGIS registry (the RustGIS
  registry with SWMM 6's newest release) after every release and daily. Point Plugin Manager ›
  Settings at it once and Installed offers **Update** for every new SWMM 6. The plugin says when
  an update is waiting, once a day when a model is opened and in **About › Updates**.

## 0.4.0 - 2026-12-04

- **2D surfaces.** Models with a 2D mesh (OpenSWMM 6's `[2D_MESH_FILE]`) run as any other, and
  their results go on the map: **2D Flood Map** (terrain in shaded relief, peak depth, velocity,
  Defra FD2320 hazard and water level, as GeoTIFFs in the model's coordinate system, and
  Flooded Cells with each cell's peaks and timing), **Animate 2D** (the flood extent in depth
  bands and flow arrows on the time slider), **3D Flood View** (the terrain in 3D with the
  flood lying on it), **2D Cell Series** and a map **Probe**. The HGL profile shows the water on
  the surface above each manhole. Tested on the Bellinge 2D model from Saturday-SWMM.
- **The SWMM Model panel**: a tree of every object in the model with an editor for each, like
  the OpenSWMM GUI's Object Browser and Property Editor. Map objects are edited on their
  layers; options, climatology, curves, time series, patterns, controls, LIDs, aquifers,
  pollutants and the rest in the .inp, which the engine checks before it is saved.
- **Plot Results** with observed data (**Load Observed**) and goodness of fit (NSE, KGE, R²,
  RMSE, PBIAS, peak error), and the **Status Report** in the browser.
- docs/PARITY.md compares the plugin with HydroCouple's OpenSWMM GUI.
- The hint after opening a model now says to save edits (Edit › Save Edits) before Run.
- New requirement: shapely (the flood extents).

## 0.3.0 - 2026-12-03

- **The model lives on the map.** Opening a model writes `<model>.swmm6.gpkg` beside it, and
  its layers are that GeoPackage, edited in place. **Run** writes your saved edits into the
  .inp (keeping `<model>.backup.inp`), runs the model and puts the results into the same
  layers, styling kept: no more duplicate result layers, nothing to reload. A long run carries
  on in the background (**Refresh Results**). **Load Results** reads any .out, SWMM 5's and
  PCSWMM's included.
- **Animate**: the results over time on RustGIS's time slider, a step per reporting time,
  opened at the peak; export a GIF from Map › Time.
- **HGL Profile**: a long-section between two nodes (or down to the outfall) with the
  ground, pipes, peak HGL and the HGL at every reporting time, with Play.
- **Network tools**: Trace Upstream (with drainage area), Trace Downstream, Check Model (a
  dozen checks, on the map) and Update Lengths.
- **Scenarios**: Save Scenario and Compare, which maps what got better, worse, fixed or new.
- Results from an .out alone now include each subcatchment's runoff coefficient.
- Saving edits only counts elements that actually changed.

## 0.2.1 - 2026-12-03

- A model saved in Downloads (or the desktop, or any crowded folder) has its coordinate
  system worked out from its own title and files only: GIS data and .prj files of other
  projects downloaded there no longer get in the way. GIS data near a model now supports a
  coordinate system rather than ruling the others out.

## 0.2.0 - 2026-12-03

- **Open Model opens your system's file dialog.** No more typing paths: pick the .inp and its
  layers go on the map, on an empty map too. The dialog starts in the folder you used last.
- **The coordinate system is worked out for you.** A model that doesn't say which coordinate
  system it's drawn in (most SWMM 5 models) has it worked out from the evidence kept with it:
  a `.prj`, a project file naming it, GeoJSON layers in its folder, places named in its title
  or folder. A coordinate system is only taken when the model lands inside its area, and the
  status bar and report say which was used and why. The Drexel campus example opens in
  EPSG:2272 by itself. Every tool (run, save, snapshot) works it out the same way.
- **Open With Options** gives a coordinate system by hand and remembers it beside the model
  (`<model>.prj`), or places a model drawn on a blank canvas.
- **Try the Demo** opens the bundled Mill Creek demo.
- The SWMM tab's buttons have their own icons.
- The Windows hang and feet-anchor fixes from 0.1.2 (below), which wasn't released on its own.

## 0.1.2 - 2026-12-03

- Fixes commands hanging on Windows ("Running…" forever). Python wrote messages to RustGIS in
  the Windows code page, so a message with "°" or "›" wasn't UTF-8; RustGIS skipped the line
  and the plugin waited for an answer that never came. The plugin now writes plain ASCII
  JSON and reads its input as UTF-8, whatever the system's encoding.
- A model drawn in feet without a coordinate system now lands on the longitude and latitude
  given for it. PROJ takes its false easting in metres, so models with large coordinates,
  such as unlabelled state plane ones, were placed well away from the anchor.

## 0.1.1 - 2026-12-03

- Run SWMM Model with edited layers now gives the same results as saving the edits and
  running the saved model. The engine doesn't recompute a conduit's full-flow geometry when
  its size changes on an open model, so the plugin writes and re-opens the edited model
  before running (reported in docs/UPSTREAM-NOTES.md).
- The release workflow now opens the registry pull request reliably, and reports a failure
  instead of hiding it.

## 0.1.0 - 2026-12-03

- First release, on OpenSWMM 6.0.0a4.dev3.
- Open SWMM models (.inp) as layers: nodes, links, subcatchments, subcatchment outlets and
  rain gages. Each layer carries every attribute the engine's API catalog lists.
- Run models with the OpenSWMM 6 engine, optionally with edits made on the map, and map
  the results: flooding, surcharge, peak depths and flows, a `status` field, a run summary
  and the system time series.
- Save layers edited on the map back to the .inp, keeping everything else the model has.
- Time series and results snapshots from a run's .out file.
- Style Results colours flooding and over-capacity elements, and shades subcatchments by
  runoff coefficient.
- Models without a CRS are placed exactly and reversibly at an anchor point.
- The About command shows the engine in use, checks its compatibility and looks for
  updates.
- A skill for the RustGIS AI Assistant.
- Automated engine updates: a daily watch for new OpenSWMM releases, an API contract check
  against the engine's catalog, tests on every desktop, results baselines, and a release
  when everything passes.
