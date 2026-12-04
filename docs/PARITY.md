# Parity with the OpenSWMM GUI

How SWMM 6 for RustGIS compares with HydroCouple's own desktop application,
[openswmm.gui](https://github.com/HydroCouple/openswmm.gui) (Qt 6, branch `swmm6_gui`, as of
October 2026). The GUI is the reference: it is built by the engine's authors alongside the
engine. This plugin works inside RustGIS, so some things are RustGIS's to do (the map, layers,
symbology, selection, editing, printing and layouts) and some can't be done from a plugin yet;
those are listed as such, with what the plugin does instead.

✅ there · 🟡 partly, or done differently · ⬜ not yet · 🔷 RustGIS does it

## Projects and coordinate systems

| OpenSWMM GUI | Here | |
|---|---|---|
| Open a .inp, recent files, several projects at once | ✅ | **Open Model** (system file dialog, remembers the folder); RustGIS's own projects hold several models. |
| Save / Save As | ✅ | **Run** saves map edits into the .inp (with `<model>.backup.inp`); **Save Layers to SWMM Model** writes a copy. |
| New project | ✅ | **Build Model from GIS**: a new model from layers of manholes, pipes, outfalls and catchments (any GIS data), with a design storm; or start from **Example Models**. |
| Choose / change the project CRS, local source CRS | ✅ | Worked out automatically (sidecars, .prj, GIS data, place names) or given in **Open With Options** and remembered as a `.prj`; local drawings placed at an anchor. |
| Portability check (relative paths) | 🟡 | The .inp is edited in place, so its relative paths are kept. |
| Examples | ✅ | **Example Models**: Saturday-SWMM's six (LID, Drexel, Northeast Philadelphia, Exton, Bellinge 1D and 2D), downloaded with their results (2D too), GIS layers and a scenario to compare; and Mill Creek, bundled. |

## Model data (the Object Browser and Property Editor)

| OpenSWMM GUI | Here | |
|---|---|---|
| Object Browser: every object by category, filter | ✅ | **SWMM Model** panel: a tree of every object grouped as the SWMM GUIs group them, with counts and search. |
| Property Editor for every object | ✅ | The panel's form: map objects from their layer's fields (selected and zoomed to); every other object from its .inp section. |
| Simulation Options dialog (7 tabs) | ✅ | **SWMM Model › Options › Options**: every option, with lists for the ones that are a choice. Dates, steps, routing, ignore flags, 2D options. |
| Climatology (evaporation, temperature, adjustments) | ✅ | Panel, from the .inp. |
| Curves, Time Series, Patterns editors | 🟡 | Panel: name, type and points (`x y ; x y …`). No table or plot of the curve yet; very long series are best edited in a file. |
| Control rules editor with syntax checking | 🟡 | Panel: one rule at a time (lines separated by `|`), checked by the engine before saving. No syntax highlighting. |
| LID controls, aquifers, snow packs, unit hydrographs, transects, streets, inlets | 🟡 | Panel, from the .inp, row by row. No dedicated multi-layer LID dialog. |
| Pollutants, land uses, buildup, washoff, treatment | 🟡 | Panel, from the .inp. |
| Inflows, DWF, RDII | ✅ | Panel, from the .inp; **Allocate Dry-Weather Flow** from population or meters, and **Fit RDII (RTK)** from flow monitoring, write them for you. |
| User flags | ⬜ | |
| Edits validated by the engine | ✅ | Every edit is opened by the engine first; one it refuses is not saved, and the error says why. |
| Undo / redo | 🟡 | Map edits: RustGIS's undo. .inp edits: `<model>.backup.inp` keeps the previous version. |

## Map editing

| OpenSWMM GUI | Here | |
|---|---|---|
| Move nodes, edit link vertices, reshape subcatchments | 🔷 | RustGIS's editing tools on the model's GeoPackage layers. |
| Add junctions, outfalls, storage, dividers, links | 🟡 | Add features with a new `name` on the Nodes or Links layer; **Run** adds them to the .inp. New subcatchments aren't added yet. |
| Auto-length conduits | ✅ | **Update Lengths**. |
| Query, selection, attribute table | 🔷 | RustGIS. |
| Select upstream / downstream | ✅ | **Trace Upstream** (with drainage area) and **Trace Downstream**. |
| Model validation | ✅ | **Check Model**: a dozen checks, on the map; **Fix Connectivity** finds and fixes what GIS data leaves behind. |
| Edit many elements at once | ✅ | **Working sets** (from the selection, a query on any field, a trace or a path) and **Group Edit** (set, multiply or add, checked by the engine). |

## Simulation

| OpenSWMM GUI | Here | |
|---|---|---|
| Run with progress, cancel | 🟡 | **Run** in a program of its own; long runs carry on in the background (**Refresh Results**). No cancel button yet. |
| Live results while running | ⬜ | Results appear when the run ends. |
| Engine version choice | ✅ | Pinned to the tested engine; **About › Updates** checks for newer ones and the engine-watch workflow updates the plugin. Plugin updates: one click in the Plugin Manager, from this plugin's own registry. |

## Results

| OpenSWMM GUI | Here | |
|---|---|---|
| Results on the map (themes) | ✅ | Results go into the model's own layers (`status`, peaks, summary fields); **Style Results**; any RustGIS symbology. |
| Animation over time | ✅ | **Animate** (1D) and **Animate 2D**, on RustGIS's time slider, GIF export. |
| Time series plots | ✅ | **Plot Results** for the selected elements, every variable, in the browser. |
| Comparison plot, observed data, calibration metrics | ✅ | **Load Observed** (CSV or SWMM calibration files) then **Plot Results**: NSE, KGE, R², RMSE, PBIAS and peak error per series. |
| Comparing runs | ✅ | **Save Scenario** and **Compare**: what got better, worse, fixed or new, on the map; scenarios from data sets with **Run Scenarios** and a side-by-side **Scenario Report**. |
| Status report | ✅ | **Status Report**: the .rpt with its sections listed and warnings marked. |
| Summary tables, statistics dashboard | 🟡 | The summary tables' values are in the layers' fields and the status report; the panel's **Attribute** tab shows any element's results at any time and their peaks. |
| Network profile (HGL) | ✅ | **HGL Profile**: through any nodes in order, with branches, freeboard, flows, Play over time, a scenario's HGL beside it, print and SVG; and the water on the 2D surface above each node for 1D-2D models. |
| Flow balance, travel time | ⬜ | |
| Tabular results | 🟡 | **SWMM Time Series** tool (a table), Plot Results. |
| Export map, print | 🔷 | RustGIS (Share, layouts). |

## 2D surface

| OpenSWMM GUI | Here | |
|---|---|---|
| 2D mesh results layer: depth heat map | ✅ | **2D Flood Map**: peak depth as a raster over the terrain in shaded relief. |
| Velocity, hazard, water level | ✅ | Peak velocity, Defra FD2320 flood hazard and peak water level rasters; **Flooded Cells** with every wet cell's peaks, time of peak, first wet and hours wet. |
| Velocity arrows | ✅ | **Animate 2D**: arrows on a grid at every reporting time. |
| 2D animation | ✅ | **Animate 2D**: the flood extent in depth bands at every reporting time. |
| 3D | ✅ | **3D Flood View**: the terrain in 3D with the flood lying on it at its level (RustGIS's terrain view). The GUI has no 3D view. |
| 2D cell time series (pick cells) | ✅ | **2D Cell Series** for selected Flooded Cells, or **Probe** a place on the map from the panel. |
| Surface (mesh) profile along a line | 🟡 | Along the HGL profile's path; not yet along any line drawn on the map. |
| Mesh generation, DTM sampling, thinning | ⬜ | Use the OpenSWMM GUI to make the mesh; the plugin reads it. |
| Mesh editing, boundary conditions, cell data assignment | ⬜ | `[2D_OPTIONS]` are edited in the panel; the mesh itself isn't. |
| Auto-couple 1D nodes to the mesh | ⬜ | |
| 2D groundwater, 2D quality, snow | ⬜ | Run by the engine; not mapped yet. |

## Elsewhere

| OpenSWMM GUI | Here | |
|---|---|---|
| Basemaps (XYZ, WMS, WMTS), vector and raster layers, GDAL import | 🔷 | RustGIS. |
| Layer styling, labels, legends | 🔷 | RustGIS. |
| Command palette, keyboard shortcuts | 🔷 | RustGIS's command search. |
| AI assistance | ✅ | The plugin's skill for the RustGIS AI Assistant. |
| Automated engine updates | ✅ | Daily engine watch, API contract check, tests on every desktop, release. The GUI is built against its engine by hand. |

## Beyond the GUI: InfoWater Pro's tools, for SWMM

Autodesk's InfoWater Pro (EPANET in ArcGIS Pro) sets the bar for modelling inside a GIS. Its
tools, and what the plugin has for them:

| InfoWater Pro | Here | |
|---|---|---|
| Model Builder (GIS gateway) | ✅ | **Build Model from GIS**: field mapping, snapping, units, flow direction, outfalls, a design storm. |
| Network Review and Fix | ✅ | **Fix Connectivity** (review on the map, then fix): close nodes, split pipes, orphans, flow direction, parts with no outfall, outfalls with several links; parallel and crossing pipes listed. |
| Elevation Extractor | ✅ | **Elevations from Terrain**: rims (and inverts at a depth, graded to a slope) from a DEM; 3D lengths. |
| Catchment tools | ✅ | **Subcatchment Builder**: area, width, slope from the DEM, imperviousness from footprints, infiltration from soils, outlets. |
| Attribute tab (element, output, time) | ✅ | The panel's **Attribute** tab: results source and time at the top, Find by ID and Use Map Selection, inputs and results at that time, Graph and Report. |
| Message Board | ✅ | The panel's **Messages** tab. |
| Domain, Selection Sets, Block Edit | ✅ | **Working sets** and **Group Edit** (the panel's **Sets** tab). |
| Profile view | ✅ | **HGL Profile**. |
| Scenario Manager, data sets, child scenarios, batch runs | ✅ | **Add to Scenario**, **Run Scenarios**, **Scenario Report**, **Open Scenario**, **Delete Scenario**. |
| Demand Allocator, Load Allocation | ✅ | **Allocate Dry-Weather Flow**. |
| RDII Analyst (RTK) | ✅ | **Fit RDII (RTK)**. |
| Calibrator | ✅ | **Calibrate** (Dynamically Dimensioned Search on parameter multipliers, by NSE). |
| Designer (pipe and pond sizing) | ✅ | **Size Pipes**, **Size Pond**. |
| Fire flow, water quality, energy | — | EPANET's, not SWMM's. |
