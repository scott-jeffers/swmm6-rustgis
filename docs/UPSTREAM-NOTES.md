# Notes for OpenSWMM

What building this plugin on `openswmm` 6.0.0a4.dev3 (from PyPI) turned up, for the
HydroCouple project. Each note says what we saw and how the plugin copes, so it can drop
the workaround when the engine changes. Thank you for the catalog: it's what makes a
plugin like this one practical on an alpha engine.

## Editing an open model: cross-section changes don't reach the hydraulics

The one we'd fix first. On a model that is open but not yet initialized, setting
`link.xsect` changes the stored geometry, but the conduit's derived full-flow properties
aren't recomputed. The simulation then runs with the old pipe. On the plugin's demo, with C4
widened from 0.6 m to 0.9 m:

| | C4 Max/Full Flow | Nodes flooding |
|---|---|---|
| edited in memory, then `initialize()` | 3.616 | J4 |
| the same edit, `write()`, re-opened, run | 1.215 | none |

The Python package (6.0.0a4.dev3) and the WebAssembly package (`6.0.0-alpha.4`) behave the
same. Recomputing a conduit's derived geometry in `initialize()`, or when the cross-section
is set, would fix it. Until then, the plugin and its web page write the edited model and
re-open it before running (`Model.reload()` in `plugin/swmm6/engine.py`).
`tests/test_roundtrip.py::test_an_edited_run_matches_a_saved_one` will show when that's no
longer needed.

## The API catalog works well for a downstream tool

`openswmm.engine.catalog` (paths, types, access, units, `renamed` and `removed`) lets the
plugin build its layer fields straight from the engine. A new writable attribute becomes
a new field with no code change. The plugin's CI checks every path it relies on against
each new release before it ships (`scripts/check_engine.py`). Two catalog requests would
help further:

- **Units for `mass_balance.runoff_total` and `routing_total`.** The catalog lists none.
  In an SI model they come back in cubic feet (the engine's internal units), while
  `node.stats.vol_flooded` and `subcatchment.stats.runoff_vol` come back in the model's
  units. The plugin divides by 35.3147 for SI models. `tests/test_results.py` checks the
  conversion against the per-subcatchment runoff volumes, so a change upstream is caught.
- **A way to tell input attributes from simulation state.** `node.depth` and
  `node.max_depth` are both `float`, `rw` and `length`, but only one is model input. The
  plugin keeps a short exclusion list (`NOT_INPUT` in `plugin/swmm6/engine.py`). A flag
  such as `"role": "input" | "state"` would let it go.

## The documentation differs from the wheel

| What | The stubs or guide say | 6.0.0a4.dev3 does | How the plugin copes |
|---|---|---|---|
| `Statistics.node_max_depth` and the other bulk arrays | methods (`_statistics.pyi`) | properties returning `ndarray` | `engine.value()` reads an attribute in either form |
| `OutputReader` | `get_period_count()`, `get_node_count()`, `get_node_series()` (quickstart) | `period_count`, `node_count`, `node_series` | uses `Results` instead |
| `Spatial.link_vertices` and `set_link_vertices` | a pair | `link_vertices` returns the whole polyline, end nodes included, but `set_link_vertices` takes the interior points only | drops end points that coincide with the nodes, so either behaviour works |

`Spatial.subcatchment_coord` returns `(0, 0)` for a subcatchment the .inp gives no
coordinate, where `None` or an error would be easier to tell apart. The plugin uses the
polygon's centroid instead.

## Writing models

- `Solver.write()` prints numbers with 17 significant digits, which shows unit round-trip
  noise in SI models (`52.000000000000007`, `1.9999999999999998`). The plugin rounds long
  decimals in data lines to 12 significant digits after writing.
- `Solver.write()` keeps `CRS` but moves it within `[OPTIONS]`, and writes every option
  explicitly. That's fine, but a diff against the original is noisy.
- An outfall with two inflowing links fails only at `initialize()` (ERROR 141), not at a
  lenient `open()`. Reporting it in `open_errors` would let a GUI flag it before a run.

## Licence metadata

PyPI lists `openswmm` as Apache-2.0. The `LICENSE` file on the `develop` branch is MIT.
Worth making them agree.
