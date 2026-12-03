# Changelog

Engine updates are added here by the engine-watch workflow (`scripts/bump_engine.py`).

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
