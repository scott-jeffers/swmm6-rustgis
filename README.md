# Example model results

Results for Saturday-SWMM examples that have none, downloaded by SWMM › Example Models
(the plugin's `plugin/swmm6/examples.json` pins this branch's commit).

- `bellinge-2d/`: Saturday-SWMM's `examples/Bellinge-2D` (at d303775) run with openswmm
  6.0.0a4.dev3 by `scripts/example_results.py` (466 s on 2 cores): the 1D `.out` and `.rpt`,
  and a compact copy of the 2D results (`twod.write_compact`: depth to 0.1 mm, velocity to
  1 mm/s, the engine's maxima; 19 MB instead of the engine's 390 MB `.2d.h5`).
