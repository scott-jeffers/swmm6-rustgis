"""Loads: dry-weather flow allocated onto manholes, and RDII from flow monitoring by RTK.

``allocate`` is InfoWater Pro's Demand Allocator for a sewer: population or flow carried by
points (meters, buildings) or polygons (parcels, service areas) goes to the nearest node, or
is shared among the nodes inside each polygon, as a [DWF] baseline with a diurnal pattern.

``fit_rtk`` is the RTK method of EPA's SSOAP toolbox: the flow a monitor saw less its dry
weather flow is the RDII; three triangular unit hydrographs (short, medium, long: R, T, K)
are fitted to it against the rain on the sewershed, and written as a SWMM [HYDROGRAPHS]
entry and the node's [RDII].
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from itertools import product
from typing import Any

import numpy as np

#: A typical residential sanitary diurnal curve (hourly multipliers, midnight first), scaled
#: to average 1. After the shape of WEF MOP FD-5 and Metcalf & Eddy's examples.
DIURNAL = [0.62, 0.50, 0.42, 0.38, 0.40, 0.55, 0.95, 1.38, 1.52, 1.45, 1.32, 1.22, 1.15, 1.08, 1.02, 1.00, 1.05, 1.18, 1.32, 1.36, 1.28, 1.12, 0.95, 0.78]
DIURNAL_NAME = "DWF_DIURNAL"

#: Flow units: one of each, in cubic feet per second.
CFS_PER = {"CFS": 1.0, "GPM": 1 / 448.831, "MGD": 1.547229, "CMS": 35.3147, "LPS": 0.0353147, "MLD": 0.408734}
#: Per-capita rates: gallons a day (US) or litres a day (SI), in cubic feet per second.
CFS_PER_GPD = 1 / 646316.88
CFS_PER_LPD = 0.0353147 / 86400


def per_capita_to_model(rate_per_day: float, persons: float, us: bool, flow_units: str) -> float:
    cfs = rate_per_day * persons * (CFS_PER_GPD if us else CFS_PER_LPD)
    return cfs / CFS_PER.get(flow_units.upper(), 1.0)


@dataclass
class Allocation:
    loads: dict[str, float] = field(default_factory=dict)
    features: int = 0
    unassigned: int = 0
    inside: int = 0
    nearest: int = 0


def allocate(
    items: list[tuple[Any, float]],
    nodes: dict[str, tuple[float, float]],
    method: str = "nearest",
    max_distance: float | None = None,
) -> Allocation:
    """Allocates loads to nodes.

    Args:
        items: (shapely geometry in model coordinates, load) for each point or polygon.
        nodes: The candidate nodes' model coordinates.
        method: ``nearest`` (each feature's load to the node nearest its centre), or ``inside``
            (a polygon's load shared equally among the nodes inside it; the nearest node when
            none is).
        max_distance: Features farther than this from every node are left unassigned.
    """
    from shapely import STRtree
    from shapely.geometry import Point

    names = list(nodes)
    if not names:
        raise ValueError("There are no nodes to allocate to")
    pts = [Point(nodes[n]) for n in names]
    tree = STRtree(pts)
    out = Allocation()
    for geom, load in items:
        if geom is None or geom.is_empty or not np.isfinite(load) or load == 0:
            continue
        out.features += 1
        if method == "inside" and geom.geom_type in ("Polygon", "MultiPolygon"):
            hits = [i for i in tree.query(geom, predicate="contains")]
            if hits:
                share = load / len(hits)
                for i in hits:
                    out.loads[names[i]] = out.loads.get(names[i], 0.0) + share
                out.inside += 1
                continue
        c = geom.centroid if geom.geom_type != "Point" else geom
        i = int(tree.nearest(c))
        if max_distance is not None and pts[i].distance(c) > max_distance:
            out.unassigned += 1
            continue
        out.loads[names[i]] = out.loads.get(names[i], 0.0) + load
        out.nearest += 1
    return out


# ---------------------------------------------------------------------------------------
# RTK
# ---------------------------------------------------------------------------------------


@dataclass
class Rtk:
    r: tuple[float, float, float]
    t: tuple[float, float, float]
    k: tuple[float, float, float]
    nse: float
    volume_ratio: float
    fitted: np.ndarray
    rdii: np.ndarray

    @property
    def total_r(self) -> float:
        return float(sum(self.r))

    def rows(self, name: str) -> list[list[object]]:
        """The [HYDROGRAPHS] rows (after the gage row)."""
        parts = zip(("SHORT", "MEDIUM", "LONG"), self.r, self.t, self.k, strict=True)
        return [[name, "All", part, round(r, 5), round(t, 3), round(k, 3)] for part, r, t, k in parts]


def triangle(t_peak: float, k: float, dt_hours: float) -> np.ndarray:
    """A unit hydrograph triangle (peak at T hours, falling over K·T more), as the flow at
    each step per unit of rain volume (sums to 1 over its steps)."""
    base = t_peak * (1 + k)
    n = max(int(np.ceil(base / dt_hours)) + 1, 2)
    tt = (np.arange(n) + 0.5) * dt_hours
    up = np.clip(tt / t_peak, 0, 1)
    down = np.clip((base - tt) / (base - t_peak), 0, 1)
    q = np.where(tt <= t_peak, up, down)
    s = q.sum()
    return q / s if s > 0 else q


def _basis(rain_depth: np.ndarray, t: float, k: float, dt_hours: float) -> np.ndarray:
    """The flow, as depth over the sewershed per step, from all the rain through one triangle."""
    return np.convolve(rain_depth, triangle(t, k, dt_hours))[: len(rain_depth)]


def _nnls3(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Non-negative least squares for a few columns: the best of every active set."""
    m = a.shape[1]
    best, best_err = np.zeros(m), float(np.sum(b**2))
    for mask in product([0, 1], repeat=m):
        cols = [i for i in range(m) if mask[i]]
        if not cols:
            continue
        x, *_ = np.linalg.lstsq(a[:, cols], b, rcond=None)
        if (x < 0).any():
            continue
        full = np.zeros(m)
        full[cols] = x
        err = float(np.sum((a @ full - b) ** 2))
        if err < best_err:
            best, best_err = full, err
    return best


T_GRID = ((0.5, 1.0, 1.5, 2.0), (3.0, 4.0, 6.0), (8.0, 12.0, 18.0, 24.0))
K_FIXED = (1.67, 3.0, 4.0)


def fit_rtk(rain_depth: np.ndarray, rdii_flow: np.ndarray, dt_hours: float, area_flow_per_depth: float) -> Rtk:
    """Fits R (and T, from a grid) of three triangles to RDII.

    Args:
        rain_depth: Rain in each step (in or mm), on the same steps as ``rdii_flow``.
        rdii_flow: The observed flow less the dry weather flow (model flow units).
        dt_hours: The step.
        area_flow_per_depth: The flow (model units) that one unit of rain depth per hour over
            the whole sewershed makes (acre-in/hr in CFS is 1.0083).
    """
    rain_depth = np.nan_to_num(np.asarray(rain_depth, dtype=float))
    y = np.nan_to_num(np.asarray(rdii_flow, dtype=float))
    if rain_depth.sum() <= 0:
        raise ValueError("No rain in the period: RTK needs a storm")
    if not (y > 0).any():
        raise ValueError("The observed flow never rises above the dry weather flow")
    scale = area_flow_per_depth / dt_hours  # a depth per step, as flow
    best: tuple[float, tuple, np.ndarray, np.ndarray] | None = None
    for t in product(*T_GRID):
        a = np.column_stack([_basis(rain_depth, ti, ki, dt_hours) * scale for ti, ki in zip(t, K_FIXED, strict=True)])
        r = _nnls3(a, y)
        f = a @ r
        err = float(np.sum((f - y) ** 2))
        if best is None or err < best[0]:
            best = (err, t, r, f)
    assert best is not None
    err, t, r, f = best
    var = float(np.sum((y - y.mean()) ** 2))
    nse = 1 - err / var if var > 0 else 0.0
    vr = float(f.sum() / y[y > 0].sum()) if y[y > 0].sum() > 0 else 0.0
    return Rtk(tuple(float(x) for x in r), tuple(t), K_FIXED, nse, vr, f, y)  # type: ignore[arg-type]


def dry_weather_pattern(times: list[datetime], flow: np.ndarray, rain: np.ndarray, dry_hours: float = 24.0) -> np.ndarray:
    """The dry weather flow at each time: the mean observed flow at that hour of the day (and
    weekday or weekend) over times with no rain in the ``dry_hours`` before."""
    flow = np.asarray(flow, dtype=float)
    rain = np.nan_to_num(np.asarray(rain, dtype=float))
    if len(times) < 2:
        return np.zeros_like(flow)
    dt = (times[1] - times[0]).total_seconds() / 3600
    window = max(int(round(dry_hours / dt)), 1)
    recent = np.convolve(rain > 0, np.ones(window), mode="full")[: len(rain)] > 0
    key = np.array([t.hour + (24 if t.weekday() >= 5 else 0) for t in times])
    dwf = np.full_like(flow, np.nan)
    for k in np.unique(key):
        sel = (key == k) & ~recent & np.isfinite(flow)
        if not sel.any():
            sel = (key % 24 == k % 24) & ~recent & np.isfinite(flow)
        if sel.any():
            dwf[key == k] = float(np.mean(flow[sel]))
    if np.isnan(dwf).all():
        raise ValueError(f"No dry days in the flow record to learn the dry weather flow from (no rain for {dry_hours:g} hours)")
    fill = np.nanmin(dwf)
    return np.where(np.isnan(dwf), fill, dwf)
