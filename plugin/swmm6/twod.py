"""2D surface flow: the mesh, its results, and what RustGIS can draw of them.

OpenSWMM 6 routes water over a 2D triangular mesh coupled to the 1D network. A model names
its mesh in ``[2D_MESH_FILE]`` (an OpenSWMM ``.2dm``: ``[2D_VERTICES]`` x y z, and
``[2D_TRIANGLES]`` v1 v2 v3 Manning's n) and its results file in ``[2D_OPTIONS]
OUTPUT_FILE`` (CF/UGRID HDF5, read with the engine's own reader).

This module is the only one that knows those formats. It gives:

- ``Mesh``: vertices (x, y, z in the model's coordinate system), triangles, Manning's n;
- ``Results``: reporting times, depth per triangle per time, water level, velocity
  (reconstructed per triangle from the edge fluxes, as the OpenSWMM GUI does), and maxima;
- rasters (``raster``): any per-vertex or per-triangle value on a regular grid, by linear
  interpolation over the triangles, written as GeoTIFF (geotiff.py).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

#: Depth below which a cell counts as dry for the maps (metres).
WET = 0.01
#: UK flood hazard rating (Defra FD2320): d * (v + 0.5) + DF, the debris factor 0.5 where
#: d > 0.25 m (else 0); classes and their colours.
HAZARD_CLASSES = [
    (0.0, 0.75, "Low", "#fef0d9"),
    (0.75, 1.25, "Moderate", "#fdcc8a"),
    (1.25, 2.0, "Significant", "#fc8d59"),
    (2.0, math.inf, "Extreme", "#d7301f"),
]
#: Depth bands for the flood maps (metres) and their colours (light to dark blue).
DEPTH_BANDS = [
    (0.01, 0.05, "#c6dbef"),
    (0.05, 0.10, "#9ecae1"),
    (0.10, 0.30, "#6baed6"),
    (0.30, 0.50, "#3182bd"),
    (0.50, math.inf, "#08519c"),
]


# ---------------------------------------------------------------------------------------
# Finding a model's 2D files
# ---------------------------------------------------------------------------------------


@dataclass
class Files:
    mesh: Path | None
    results: Path | None


def files(inp: Path) -> Files | None:
    """A model's mesh and 2D results files, or None when it has no 2D surface."""
    text = inp.read_text(encoding="utf-8", errors="replace")
    sec = _section(text, "2D_MESH_FILE")
    mesh = None
    for line in sec:
        parts = _split(line)
        if len(parts) >= 2 and parts[0].upper() == "FILE":
            mesh = _resolve(inp, parts[1])
    opts = {(_split(line) + [""])[0].upper(): (_split(line) + ["", ""])[1] for line in _section(text, "2D_OPTIONS")}
    if mesh is None and not opts:
        return None
    out = opts.get("OUTPUT_FILE")
    results = _resolve(inp, out) if out else inp.with_suffix(".2d.h5")
    if opts.get("IGNORE_2D", "").upper() == "YES":
        return None
    # Without the engine's results file, its compact copy (write_compact), as an example
    # model's download carries; a run writes the full file again, which then comes first.
    if not results.is_file() and compact_path(results).is_file():
        results = compact_path(results)
    return Files(mesh, results)


def compact_path(results: Path) -> Path:
    """Where the compact copy of a 2D results file goes: ``<model>.2d.npz`` beside it."""
    return results.with_suffix(".npz")


def _section(text: str, name: str) -> list[str]:
    m = re.search(rf"^\[{re.escape(name)}\]\s*$", text, re.M | re.I)
    if not m:
        return []
    rest = text[m.end() :]
    end = re.search(r"^\[", rest, re.M)
    body = rest[: end.start()] if end else rest
    return [ln for ln in body.splitlines() if ln.strip() and not ln.strip().startswith(";")]


def _split(line: str) -> list[str]:
    return [p.strip('"') for p in re.findall(r'"[^"]*"|\S+', line)]


def _resolve(inp: Path, name: str) -> Path:
    p = Path(name)
    return p if p.is_absolute() else (inp.parent / p)


# ---------------------------------------------------------------------------------------
# The mesh
# ---------------------------------------------------------------------------------------


@dataclass
class Mesh:
    xyz: np.ndarray  # (n_vertices, 3)
    tris: np.ndarray  # (n_cells, 3) vertex indices
    mannings: np.ndarray  # (n_cells,)
    vertex_nodes: dict[int, str] = field(default_factory=dict)

    @property
    def n_cells(self) -> int:
        return len(self.tris)

    def centroids(self) -> np.ndarray:
        return self.xyz[self.tris, :2].mean(axis=1)

    def bed(self) -> np.ndarray:
        """Each triangle's bed elevation: the mean of its vertices' (as the engine's)."""
        return self.xyz[self.tris, 2].mean(axis=1)

    def areas(self) -> np.ndarray:
        p = self.xyz[self.tris, :2]
        return 0.5 * np.abs((p[:, 1, 0] - p[:, 0, 0]) * (p[:, 2, 1] - p[:, 0, 1]) - (p[:, 2, 0] - p[:, 0, 0]) * (p[:, 1, 1] - p[:, 0, 1]))

    def extent(self) -> tuple[float, float, float, float]:
        return (float(self.xyz[:, 0].min()), float(self.xyz[:, 1].min()), float(self.xyz[:, 0].max()), float(self.xyz[:, 1].max()))


def read_mesh(path: Path) -> Mesh:
    """An OpenSWMM .2dm mesh."""
    verts: list[str] = []
    tris: list[str] = []
    vmap: list[str] = []
    tags_v: dict[str, int] = {}
    where = None
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith(";"):
                continue
            if s.startswith("["):
                where = s.upper()
                continue
            if where == "[2D_VERTICES]":
                verts.append(s)
            elif where == "[2D_TRIANGLES]":
                tris.append(s)
            elif where == "[2D_VERTEX_NODE_MAP]":
                vmap.append(s)
    xyz = np.empty((len(verts), 3))
    for i, s in enumerate(verts):
        p = s.split()
        xyz[i] = (float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0)
        if len(p) > 3:
            tags_v[p[3]] = i
    t = np.empty((len(tris), 3), dtype=np.int64)
    n = np.full(len(tris), np.nan)
    for i, s in enumerate(tris):
        p = s.split()
        t[i] = (int(p[0]), int(p[1]), int(p[2]))
        if len(p) > 3:
            try:
                n[i] = float(p[3])
            except ValueError:
                pass
    vertex_nodes = {}
    for s in vmap:
        p = s.split()
        if len(p) >= 2:
            key = p[0]
            idx = tags_v.get(key)
            if idx is None and key.isdigit():
                idx = int(key)
            if idx is not None:
                vertex_nodes[idx] = p[1]
    return Mesh(xyz, t, n, vertex_nodes)


# ---------------------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------------------


@dataclass
class Results:
    times: list[datetime]
    depth: np.ndarray  # (n_times, n_cells), metres
    speed: np.ndarray | None  # (n_times, n_cells), m/s
    vx: np.ndarray | None
    vy: np.ndarray | None
    mesh: Mesh
    kept: dict[str, np.ndarray] = field(default_factory=dict)
    node_depth: np.ndarray | None = None
    balance: dict[str, float] = field(default_factory=dict)

    def bed(self) -> np.ndarray:
        return self.kept["bed"] if "bed" in self.kept else self.mesh.bed()

    def wse(self) -> np.ndarray:
        return self.depth + self.bed()[None, :]

    def maxima(self) -> dict[str, np.ndarray]:
        """Peak depth, water level, velocity and hazard per triangle, the time step each
        peaked at, when it first got wet and for how many reporting steps it stayed wet."""
        d = np.nan_to_num(self.depth, nan=0.0)
        i = np.argmax(d, axis=0)
        out = {"max_depth": np.maximum(d.max(axis=0), self.kept.get("max_depth", 0)), "time_of_max": i}
        out["max_wse"] = self.kept["max_head"] if "max_head" in self.kept else out["max_depth"] + self.bed()
        if self.speed is not None:
            s = np.nan_to_num(np.where(d >= WET, self.speed, 0.0), nan=0.0)
            out["max_velocity"] = np.maximum(s.max(axis=0), np.nan_to_num(self.kept.get("max_velocity", 0)))
            hr = d * (s + 0.5) + np.where(d > 0.25, 0.5, 0.0)
            out["max_hazard"] = hr.max(axis=0)
        # When each cell first got wet.
        wet = d >= WET
        first = np.where(wet.any(axis=0), np.argmax(wet, axis=0), -1)
        out["first_wet"] = first
        dur = wet.sum(axis=0)
        out["wet_steps"] = dur
        return out


def read_results(path: Path, mesh: Mesh | None = None) -> Results:
    """The 2D results file: depth and velocity per triangle over time, and the maxima the
    engine kept over every solver step (sharper than the reporting times')."""
    if path.suffix.lower() == ".npz":
        return _read_compact(path, mesh)
    from openswmm.engine import Output2DReader

    r = Output2DReader(str(path))
    try:
        ds = set(r.datasets)
        if mesh is None:
            mesh = _mesh_from_file(r, ds)
        times = _times(r, ds)
        depth = np.asarray(r.read(_find(ds, "Mesh2_face_depth")), dtype=float)
        if depth.ndim == 1:
            depth = depth[None, :]
        n = mesh.n_cells
        depth = depth[:, :n]
        vx = vy = speed = None
        if "/Mesh2_face_vx" in ds and "/Mesh2_face_vy" in ds:
            vx = np.asarray(r.read("/Mesh2_face_vx"), dtype=float)[:, :n]
            vy = np.asarray(r.read("/Mesh2_face_vy"), dtype=float)[:, :n]
        else:
            try:
                vx, vy = _velocity(r, ds, mesh, depth)
            except Exception:  # noqa: BLE001 - files without velocities: depth only
                pass
        if vx is not None:
            speed = np.hypot(vx, vy)
        kept: dict[str, np.ndarray] = {}
        for key, name in (
            ("max_depth", "/Mesh2_face_max_depth"),
            ("max_head", "/Mesh2_face_max_head"),
            ("max_velocity", "/Mesh2_face_max_velocity"),
            ("time_max_depth_h", "/Mesh2_face_time_max_depth"),
            ("bed", "/Mesh2_face_z"),
        ):
            if name in ds:
                kept[key] = np.asarray(r.read(name), dtype=float)[:n]
        node_depth = np.asarray(r.read("/Mesh2_node_depth"), dtype=float) if "/Mesh2_node_depth" in ds else None
        balance = {}
        for d in ds:
            if d.startswith("/mass_balance_2d/"):
                try:
                    balance[d.rsplit("/", 1)[1]] = float(np.asarray(r.read(d)))
                except Exception:  # noqa: BLE001
                    pass
    finally:
        r.close()
    res = Results(times[: depth.shape[0]], depth, speed, vx, vy, mesh)
    res.kept = kept
    res.node_depth = node_depth
    res.balance = balance
    return res


def write_compact(res: Results, path: Path) -> None:
    """What the maps, animations, profiles and cell plots read of a 2D results file, in a
    compact copy (numpy's compressed .npz). The engine's file keeps every variable at full
    precision (Bellinge's is 390 MB); this keeps depth, velocity and the maxima to the
    tenth of a millimetre and velocity to the millimetre a second (a few tens of MB), so an example can come with its results."""

    def ints(a: np.ndarray, per_unit: float, down: bool = False) -> np.ndarray:
        # Whole tenths of a millimetre (depth) or millimetres a second (velocity), as integers
        # (a float32 of 0.01 is just under 0.01, and would make a wet cell dry).
        v = np.nan_to_num(np.asarray(a, dtype=float), nan=0.0) * per_unit
        return (np.floor(v) if down else np.round(v)).astype(np.int32)

    # Depth rounded down, never up: a cell dry in the engine's file (under WET) stays dry
    # here, and a wet one stays wet.
    arrays: dict[str, Any] = {
        "times": np.array([t.isoformat() for t in res.times]),
        "depth_dmm": ints(res.depth, 1e4, down=True),
        "balance": np.array(json.dumps(res.balance)),
        "cells": np.array(res.mesh.n_cells),
    }
    if res.vx is not None:
        arrays["vx_mm"], arrays["vy_mm"] = ints(res.vx, 1e3), ints(res.vy, 1e3)
    if res.node_depth is not None:
        arrays["node_depth_dmm"] = ints(res.node_depth, 1e4, down=True)
    for k, v in res.kept.items():
        arrays[f"kept_{k}"] = np.asarray(v, dtype=np.float64 if k == "bed" else np.float32)
    tmp = path.with_name(path.name + ".part.npz")
    np.savez_compressed(tmp, **arrays)
    tmp.replace(path)


def _read_compact(path: Path, mesh: Mesh | None) -> Results:
    with np.load(path, allow_pickle=False) as z:
        if mesh is None:
            raise ValueError(f"{path.name} holds results only: read it with the model's mesh")
        n = mesh.n_cells
        times = [datetime.fromisoformat(str(t)) for t in z["times"]]
        depth = z["depth_dmm"][:, :n] * 1e-4
        vx = z["vx_mm"][:, :n] * 1e-3 if "vx_mm" in z else None
        vy = z["vy_mm"][:, :n] * 1e-3 if "vy_mm" in z else None
        if vx is not None:
            # Velocity where the cell is dry is undefined (NaN in the engine's file).
            vx = np.where(depth >= WET, vx, np.nan)
            vy = np.where(depth >= WET, vy, np.nan)
        res = Results(times, depth, None if vx is None else np.hypot(vx, vy), vx, vy, mesh)
        res.kept = {k[5:]: z[k].astype(float)[:n] for k in z.files if k.startswith("kept_")}
        res.node_depth = z["node_depth_dmm"] * 1e-4 if "node_depth_dmm" in z else None
        res.balance = json.loads(str(z["balance"]))
    return res


def _find(ds: set[str], suffix: str) -> str:
    for d in sorted(ds, key=len):
        if d.endswith(suffix):
            return d
    raise KeyError(suffix)


def _mesh_from_file(r: Any, ds: set[str]) -> Mesh:
    x = np.asarray(r.read(_find(ds, "Mesh2_node_x")), dtype=float)
    y = np.asarray(r.read(_find(ds, "Mesh2_node_y")), dtype=float)
    z = np.asarray(r.read(_find(ds, "Mesh2_node_z")), dtype=float)
    faces = np.asarray(r.read(_find(ds, "Mesh2_face_nodes")), dtype=np.int64)[:, :3]
    return Mesh(np.column_stack([x, y, z]), faces, np.full(len(faces), np.nan))


def _times(r: Any, ds: set[str]) -> list[datetime]:
    from openswmm.engine import SurfaceResults  # noqa: F401 - the engine's calendar handling

    try:
        t = _find(ds, "time")
        vals = np.asarray(r.read(t), dtype=float)
        units = ""
        try:
            units = str(r.attributes(t).get("units", ""))
        except Exception:  # noqa: BLE001
            pass
        m = re.match(r"(seconds|minutes|hours|days) since (\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?)", units)
        if m:
            from datetime import timedelta

            base = datetime.fromisoformat(m.group(2).replace(" ", "T"))
            mult = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}[m.group(1)]
            # To the second: days since 1899 in floating point carry a millisecond of noise.
            return [base + timedelta(seconds=round(float(v) * mult)) for v in vals]
        return [datetime(2000, 1, 1) + __import__("datetime").timedelta(seconds=float(v)) for v in vals]
    except KeyError:
        return []


def _velocity(r: Any, ds: set[str], mesh: Mesh, depth: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Velocity per triangle from the signed edge-normal fluxes (per unit width times depth,
    or discharge), by a least-squares fit of a constant flux vector to the three edges
    (the RT0 reconstruction the OpenSWMM GUI uses)."""
    flux = np.asarray(r.read(_find(ds, "Mesh2_edge_flux")), dtype=float)  # (t, cells*3) or (t, cells, 3)
    length = np.asarray(r.read(_find(ds, "Mesh2_edge_length")), dtype=float)
    nx = np.asarray(r.read(_find(ds, "Mesh2_edge_nx")), dtype=float)
    ny = np.asarray(r.read(_find(ds, "Mesh2_edge_ny")), dtype=float)
    n = mesh.n_cells
    flux = flux.reshape(flux.shape[0], -1)[:, : n * 3].reshape(flux.shape[0], n, 3)
    length = length.reshape(-1)[: n * 3].reshape(n, 3)
    nx = nx.reshape(-1)[: n * 3].reshape(n, 3)
    ny = ny.reshape(-1)[: n * 3].reshape(n, 3)
    q = flux / np.where(length > 0, length, np.nan)[None]  # discharge per unit width (m2/s)
    # Least squares: [nx ny] (qx qy) = q over the three edges.
    a11 = (nx * nx).sum(1)
    a12 = (nx * ny).sum(1)
    a22 = (ny * ny).sum(1)
    det = a11 * a22 - a12 * a12
    b1 = np.nansum(q * nx[None], axis=2)
    b2 = np.nansum(q * ny[None], axis=2)
    qx = (a22 * b1 - a12 * b2) / det
    qy = (a11 * b2 - a12 * b1) / det
    h = np.where(depth >= WET, depth, np.nan)
    return qx / h, qy / h


# ---------------------------------------------------------------------------------------
# Rasters
# ---------------------------------------------------------------------------------------


def grid(mesh: Mesh, cell: float, values: np.ndarray, at: str = "vertex", mask: np.ndarray | None = None) -> tuple[np.ndarray, float, float]:
    """Values over the mesh on a regular grid of ``cell`` map units: linear interpolation
    over each triangle of per-vertex values, or each triangle's value for per-cell ones.
    NaN off the mesh (and in triangles ``mask`` leaves out). Returns the grid (north row
    first), and its west and north edges."""
    west, south, east, north = mesh.extent()
    west = math.floor(west / cell) * cell
    north = math.ceil(north / cell) * cell
    cols = int(math.ceil((east - west) / cell))
    rows = int(math.ceil((north - south) / cell))
    out = np.full((rows, cols), np.nan, dtype=np.float32)
    p = mesh.xyz[:, :2]
    keep = np.arange(mesh.n_cells) if mask is None else np.nonzero(mask)[0]
    for k in keep:
        i, j, m = mesh.tris[k]
        x0, y0 = p[i]
        x1, y1 = p[j]
        x2, y2 = p[m]
        c0 = int(math.floor((min(x0, x1, x2) - west) / cell))
        c1 = int(math.ceil((max(x0, x1, x2) - west) / cell))
        r0 = int(math.floor((north - max(y0, y1, y2)) / cell))
        r1 = int(math.ceil((north - min(y0, y1, y2)) / cell))
        if c1 <= c0 or r1 <= r0:
            continue
        xs = west + (np.arange(c0, c1) + 0.5) * cell
        ys = north - (np.arange(r0, r1) + 0.5) * cell
        gx, gy = np.meshgrid(xs, ys)
        det = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if det == 0:
            continue
        l0 = ((y1 - y2) * (gx - x2) + (x2 - x1) * (gy - y2)) / det
        l1 = ((y2 - y0) * (gx - x2) + (x0 - x2) * (gy - y2)) / det
        l2 = 1 - l0 - l1
        inside = (l0 >= -1e-9) & (l1 >= -1e-9) & (l2 >= -1e-9)
        if not inside.any():
            continue
        if at == "vertex":
            v = l0 * values[i] + l1 * values[j] + l2 * values[m]
        else:
            v = np.full(gx.shape, values[k])
        block = out[r0:r1, c0:c1]
        block[inside] = v[inside]
    return out, west, north
