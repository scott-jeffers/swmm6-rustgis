"""2D results for the map: flood layers, rasters and frames for the time slider.

From a model's mesh and 2D results (twod.py) this writes, into the model's GeoPackage:

- ``flood_max``: every triangle that got wet, with its peak depth, water level, velocity,
  flood hazard rating and class, when it peaked, when it first got wet and for how long;
- ``flood_steps``: at each reporting time, the wet area dissolved into depth bands (a few
  polygons a time, so the whole storm fits on the time slider);
- ``velocity_steps``: velocity arrows on a regular grid at each reporting time;

and, beside the model in ``<model> 2D/``, GeoTIFFs RustGIS draws as rasters: the terrain
(from the mesh's vertices), the peak depth, peak water level, peak velocity and hazard.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from . import geotiff, store, twod
from .geo import Placement

Progress = Callable[[str], None]
#: Most rows a table RustGIS opens may have (gpkg.addLayer's limit).
MAX_ROWS = 100_000


@dataclass
class Built:
    tables: list[str] = field(default_factory=list)
    rasters: dict[str, Path] = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


def folder(inp: Path) -> Path:
    return inp.with_name(f"{inp.stem} 2D")


def build(inp: Path, gpkg: Path, place: Placement, progress: Progress = lambda s: None, cell: float | None = None) -> Built:
    """Writes the 2D layers and rasters of a model that has a 2D surface and results."""
    out = Built()
    f = twod.files(inp)
    if f is None or f.mesh is None or not f.mesh.is_file():
        raise ValueError(f"{inp.name} has no 2D mesh")
    if f.results is None or not f.results.is_file():
        raise ValueError(f"No 2D results for {inp.name} yet: run it first")
    progress("Reading the 2D mesh")
    mesh = twod.read_mesh(f.mesh)
    progress("Reading the 2D results")
    res = twod.read_results(f.results, mesh)
    mx = res.maxima()
    bed = mesh.bed()
    times = res.times
    stamp = [t.strftime("%Y-%m-%dT%H:%M:%S") for t in times]
    area = mesh.areas()

    # Coordinates in longitude/latitude, once.
    lon, lat = place._fwd.transform(mesh.xyz[:, 0], mesh.xyz[:, 1])
    ll = np.column_stack([lon, lat])

    # -- peak flood polygons --------------------------------------------------------
    progress("Writing the peak flood layer")
    wet_threshold = twod.WET
    wet = np.nonzero(mx["max_depth"] >= wet_threshold)[0]
    while len(wet) > MAX_ROWS:
        wet_threshold *= 1.5
        wet = np.nonzero(mx["max_depth"] >= wet_threshold)[0]
    dt_h = ((times[1] - times[0]).total_seconds() / 3600.0) if len(times) > 1 else 0.0
    feats = []
    for k in wet:
        ring = ll[mesh.tris[k]].tolist()
        ring.append(ring[0])
        p: dict[str, Any] = {
            "cell": int(k),
            "bed": round(float(bed[k]), 3),
            "max_depth": round(float(mx["max_depth"][k]), 4),
            "max_wse": round(float(mx["max_wse"][k]), 4),
            "time_of_max": stamp[int(mx["time_of_max"][k])] if times else None,
            "first_wet": stamp[int(mx["first_wet"][k])] if times and mx["first_wet"][k] >= 0 else None,
            "wet_hours": round(float(mx["wet_steps"][k]) * dt_h, 2),
            "area_m2": round(float(area[k]), 2),
        }
        if "max_velocity" in mx:
            p["max_velocity"] = round(float(mx["max_velocity"][k]), 4)
            hr = float(mx["max_hazard"][k])
            p["hazard_rating"] = round(hr, 3)
            p["hazard"] = next(name for lo, hi, name, _ in twod.HAZARD_CLASSES if lo <= hr < hi)
        p["depth_band"] = _band(float(mx["max_depth"][k]))
        feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": p})
    store.write_table(gpkg, "flood_max", "POLYGON", feats)
    out.tables.append("flood_max")

    flooded = float((area[mx["max_depth"] >= 0.1]).sum())
    out.summary = {
        "cells": int(mesh.n_cells),
        "wet_cells": int(len(wet)),
        "flooded_area_m2": round(flooded, 1),
        "max_depth": round(float(mx["max_depth"].max()), 3),
        "max_velocity": round(float(mx["max_velocity"].max()), 3) if "max_velocity" in mx else None,
        "times": len(times),
    }
    out.messages.append(
        f"2D surface: {mesh.n_cells:,} triangles; {len(wet):,} got wet (over {wet_threshold * 1000:.0f} mm), "
        f"{flooded / 10000:,.2f} ha deeper than 10 cm; deepest {out.summary['max_depth']:.2f} m"
        + (f", fastest {out.summary['max_velocity']:.2f} m/s." if out.summary["max_velocity"] is not None else ".")
    )
    if "max_hazard" in mx:
        counts = {name: 0.0 for _, _, name, _ in twod.HAZARD_CLASSES}
        for k in wet:
            hr = float(mx["max_hazard"][k])
            counts[next(n for lo, hi, n, _ in twod.HAZARD_CLASSES if lo <= hr < hi)] += float(area[k])
        out.messages.append("Flood hazard (Defra FD2320) by area: " + ", ".join(f"{n} {a / 10000:,.2f} ha" for n, a in counts.items()) + ".")

    # -- flood extent over time, dissolved by depth band ---------------------------------
    progress("Dissolving the flood extent at each reporting time")
    out.tables += _flood_steps(gpkg, mesh, res, ll, stamp)

    # -- velocity arrows over time ----------------------------------------------------
    if res.speed is not None:
        progress("Placing velocity arrows")
        out.tables += _velocity_steps(gpkg, mesh, res, place, stamp)

    # -- rasters --------------------------------------------------------------------------
    epsg = place.crs.to_epsg() if not place.local else None
    if epsg:
        progress("Writing the 2D rasters")
        d = folder(inp)
        d.mkdir(exist_ok=True)
        cell = cell or _cell_size(area)
        g, west, north = twod.grid(mesh, cell, mesh.xyz[:, 2])
        out.rasters["terrain"] = geotiff.write(d / "terrain.tif", g, west, north, cell, epsg)
        node_max = _vertex_values(mesh, mx["max_depth"])
        wet_mask = mx["max_depth"] >= wet_threshold
        g, west, north = twod.grid(mesh, cell, node_max, mask=wet_mask)
        g = np.where(g >= wet_threshold, g, np.nan)
        out.rasters["max_depth"] = geotiff.write(d / "max_depth.tif", g, west, north, cell, epsg)
        g, west, north = twod.grid(mesh, cell, _vertex_values(mesh, mx["max_wse"], weights=mx["max_depth"]), mask=wet_mask)
        out.rasters["max_wse"] = geotiff.write(d / "max_wse.tif", g, west, north, cell, epsg)
        if "max_velocity" in mx:
            g, west, north = twod.grid(mesh, cell, mx["max_velocity"], at="cell", mask=wet_mask)
            out.rasters["max_velocity"] = geotiff.write(d / "max_velocity.tif", g, west, north, cell, epsg)
            g, west, north = twod.grid(mesh, cell, mx["max_hazard"], at="cell", mask=wet_mask)
            out.rasters["hazard"] = geotiff.write(d / "hazard.tif", g, west, north, cell, epsg)
        out.messages.append(f"Rasters at {cell:g} m cells in {d.name}/: " + ", ".join(p.name for p in out.rasters.values()) + ".")
    store.set_meta(gpkg, twod=out.summary, twod_rasters={k: str(v) for k, v in out.rasters.items()}, twod_times=stamp)
    return out


def _band(depth: float) -> str:
    for lo, hi, _ in twod.DEPTH_BANDS:
        if lo <= depth < hi:
            return f"{lo:g}-{hi:g} m" if math.isfinite(hi) else f"over {lo:g} m"
    return "dry"


def _cell_size(area: np.ndarray) -> float:
    """About a quarter of a typical triangle's side, rounded up to 0.5, 1, 2, 5 or 10 m."""
    side = math.sqrt(float(np.median(area)) * 2)
    target = max(0.5, side / 4)
    for c in (0.5, 1, 2, 5, 10):
        if target <= c:
            return float(c)
    return 10.0


def _vertex_values(mesh: twod.Mesh, cell_values: np.ndarray, weights: np.ndarray | None = None) -> np.ndarray:
    """Per-vertex values from per-triangle ones: the mean of the triangles around each
    vertex (weighted, e.g. by depth, so dry neighbours don't pull a water level down)."""
    n = len(mesh.xyz)
    w = np.ones(len(cell_values)) if weights is None else np.clip(weights, 0, None)
    num = np.zeros(n)
    den = np.zeros(n)
    for c in range(3):
        np.add.at(num, mesh.tris[:, c], cell_values * w)
        np.add.at(den, mesh.tris[:, c], w)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 0, num / den, np.nan)


def _flood_steps(gpkg: Path, mesh: twod.Mesh, res: twod.Results, ll: np.ndarray, stamp: list[str]) -> list[str]:
    import shapely

    tris = shapely.polygons(ll[mesh.tris])  # one triangle per cell, lon/lat

    def rows():
        for i, t in enumerate(stamp):
            d = np.nan_to_num(res.depth[i], nan=0.0)
            for lo, hi, _color in twod.DEPTH_BANDS:
                sel = np.nonzero((d >= lo) & (d < hi))[0]
                if len(sel) == 0:
                    continue
                try:
                    geom = shapely.coverage_union_all(tris[sel])
                except Exception:  # noqa: BLE001 - not a clean coverage: fall back
                    geom = shapely.union_all(tris[sel])
                geom = shapely.simplify(geom, 1e-6)
                gj = shapely.geometry.mapping(geom)
                if gj["type"] == "Polygon":
                    gj = {"type": "MultiPolygon", "coordinates": [gj["coordinates"]]}
                elif gj["type"] != "MultiPolygon":
                    continue
                gj = {"type": gj["type"], "coordinates": _lists(gj["coordinates"])}
                band = f"{lo:g}-{hi:g} m" if math.isfinite(hi) else f"over {lo:g} m"
                yield gj, {"time": t, "depth_band": band, "min_depth": lo, "cells": int(len(sel))}

    cols = {"time": "DATETIME", "depth_band": "TEXT", "min_depth": "REAL", "cells": "INTEGER"}
    store.write_rows(gpkg, "flood_steps", "MULTIPOLYGON", cols, rows())
    return ["flood_steps"]


def _lists(c: Any) -> Any:
    if isinstance(c, (list, tuple)):
        if c and isinstance(c[0], (int, float)):
            return [float(c[0]), float(c[1])]
        return [_lists(x) for x in c]
    return c


def _velocity_steps(gpkg: Path, mesh: twod.Mesh, res: twod.Results, place: Placement, stamp: list[str], spacing: float | None = None) -> list[str]:
    """Arrows on a regular grid: in each grid square, the mean velocity of its wet cells."""
    cen = mesh.centroids()
    area = mesh.areas()
    if spacing is None:
        west, south, east, north = mesh.extent()
        spacing = max(5.0, math.sqrt((east - west) * (north - south) / 15000.0))  # at most ~15,000 squares
        spacing = float(round(spacing / 5) * 5) or 5.0
    gx = np.floor((cen[:, 0] - cen[:, 0].min()) / spacing).astype(np.int64)
    gy = np.floor((cen[:, 1] - cen[:, 1].min()) / spacing).astype(np.int64)
    key = gx * 1_000_003 + gy
    uniq, inv = np.unique(key, return_inverse=True)
    # Arrow positions: the area-weighted middle of each square's cells.
    wsum = np.bincount(inv, weights=area)
    px = np.bincount(inv, weights=cen[:, 0] * area) / wsum
    py = np.bincount(inv, weights=cen[:, 1] * area) / wsum
    lon, lat = place._fwd.transform(px, py)
    budget = MAX_ROWS

    def rows():
        nonlocal budget
        for i, t in enumerate(stamp):
            d = np.nan_to_num(res.depth[i], nan=0.0)
            w = np.where(d >= 0.03, area, 0.0)
            ws = np.bincount(inv, weights=w, minlength=len(uniq))
            vx = np.bincount(inv, weights=np.nan_to_num(res.vx[i]) * w, minlength=len(uniq))
            vy = np.bincount(inv, weights=np.nan_to_num(res.vy[i]) * w, minlength=len(uniq))
            dd = np.bincount(inv, weights=d * area, minlength=len(uniq))
            with np.errstate(invalid="ignore", divide="ignore"):
                ux, uy, depth = vx / ws, vy / ws, dd / wsum
            speed = np.hypot(ux, uy)
            on = np.nonzero((ws > 0) & (speed >= 0.05))[0]
            if budget <= 0:
                break
            on = on[:budget]
            budget -= len(on)
            for j in on:
                angle = (math.degrees(math.atan2(ux[j], uy[j])) + 360.0) % 360.0
                yield (
                    {"type": "Point", "coordinates": [float(lon[j]), float(lat[j])]},
                    {"time": t, "speed": round(float(speed[j]), 3), "angle": round(angle, 1), "depth": round(float(depth[j]), 3)},
                )

    cols = {"time": "DATETIME", "speed": "REAL", "angle": "REAL", "depth": "REAL"}
    store.write_rows(gpkg, "velocity_steps", "POINT", cols, rows())
    return ["velocity_steps"]
