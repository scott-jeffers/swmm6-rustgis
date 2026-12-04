"""Ground elevations from a terrain raster (a DEM), for nodes and subcatchments.

Read with rasterio (GDAL), which takes any raster RustGIS shows: GeoTIFF, IMG, ASCII grids,
VRTs. Points are transformed into the raster's coordinate system and the ground is
interpolated bilinearly between the four cells around them; cells with no data, and points
off the raster, give NaN.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from pyproj import CRS, Transformer


class Dem:
    def __init__(self, path: Path):
        try:
            import rasterio
        except ImportError as e:  # pragma: no cover - a platform without rasterio wheels
            raise ValueError("Reading terrain needs rasterio, which this computer's Python doesn't have") from e
        self.path = Path(path)
        self._ds = rasterio.open(str(path))
        self.crs = CRS.from_user_input(self._ds.crs.to_wkt()) if self._ds.crs else None
        self.nodata = self._ds.nodata
        self.transform = self._ds.transform
        self.width, self.height = self._ds.width, self._ds.height
        self.cell = (abs(self.transform.a), abs(self.transform.e))

    def close(self) -> None:
        self._ds.close()

    def __enter__(self) -> Dem:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def to_raster(self, xs: np.ndarray, ys: np.ndarray, crs: CRS | str) -> tuple[np.ndarray, np.ndarray]:
        if self.crs is None:
            return np.asarray(xs, float), np.asarray(ys, float)
        t = Transformer.from_crs(CRS.from_user_input(crs), self.crs, always_xy=True)
        x, y = t.transform(np.asarray(xs, float), np.asarray(ys, float))
        return np.asarray(x), np.asarray(y)

    def cells(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Fractional (column, row) of points in the raster's coordinates."""
        t = self.transform
        det = t.a * t.e - t.b * t.d
        dx, dy = np.asarray(x, float) - t.c, np.asarray(y, float) - t.f
        return (t.e * dx - t.b * dy) / det, (-t.d * dx + t.a * dy) / det

    def window(self, x: np.ndarray, y: np.ndarray, pad: int = 2) -> tuple[np.ndarray, int, int]:
        """The raster's cells around the points (row and column offsets of the window)."""
        from rasterio.windows import Window

        cols, rows = self.cells(x, y)
        ok = np.isfinite(cols) & np.isfinite(rows)
        if not ok.any():
            return np.zeros((0, 0)), 0, 0
        c0 = max(int(math.floor(np.nanmin(cols[ok]))) - pad, 0)
        r0 = max(int(math.floor(np.nanmin(rows[ok]))) - pad, 0)
        c1 = min(int(math.ceil(np.nanmax(cols[ok]))) + pad, self.width)
        r1 = min(int(math.ceil(np.nanmax(rows[ok]))) + pad, self.height)
        if c1 <= c0 or r1 <= r0:
            return np.zeros((0, 0)), 0, 0
        a = self._ds.read(1, window=Window(c0, r0, c1 - c0, r1 - r0), masked=False).astype(float)
        if self.nodata is not None:
            a[a == self.nodata] = np.nan
        a[(np.abs(a) < 1e-30) & (a != 0) | (a < -1e4)] = np.nan  # fill values of rasters with no no-data tag
        a[~np.isfinite(a)] = np.nan
        return a, r0, c0

    def sample(self, xs: np.ndarray, ys: np.ndarray, crs: CRS | str) -> np.ndarray:
        """Ground at points (given in ``crs``), bilinear between cell centres; NaN off the raster."""
        x, y = self.to_raster(xs, ys, crs)
        out = np.full(len(x), np.nan)
        if not len(x):
            return out
        # In chunks of nearby points, so a model spread over a large raster reads little of it.
        order = np.argsort(np.round(y / (self.cell[1] * 512)) * 1e9 + x)
        for chunk in np.array_split(order, max(1, len(order) // 2000)):
            a, r0, c0 = self.window(x[chunk], y[chunk])
            if a.size == 0:
                continue
            cols, rows = self.cells(x[chunk], y[chunk])
            fc, fr = cols - 0.5 - c0, rows - 0.5 - r0  # from cell centres
            i0, j0 = np.floor(fr).astype(int), np.floor(fc).astype(int)
            di, dj = fr - i0, fc - j0
            h, w = a.shape
            vals = np.full(len(chunk), np.nan)
            for k in range(len(chunk)):
                i, j = i0[k], j0[k]
                if not (-1 <= i < h and -1 <= j < w):
                    continue
                ii = [min(max(i, 0), h - 1), min(max(i + 1, 0), h - 1)]
                jj = [min(max(j, 0), w - 1), min(max(j + 1, 0), w - 1)]
                q = np.array([[a[ii[0], jj[0]], a[ii[0], jj[1]]], [a[ii[1], jj[0]], a[ii[1], jj[1]]]])
                wts = np.array([[(1 - di[k]) * (1 - dj[k]), (1 - di[k]) * dj[k]], [di[k] * (1 - dj[k]), di[k] * dj[k]]])
                good = np.isfinite(q)
                if good.any():
                    vals[k] = float((q[good] * wts[good]).sum() / wts[good].sum()) if wts[good].sum() > 0 else float(q[good].mean())
            out[chunk] = vals
        return out

    def horizontal_metres(self, lat: float = 0.0) -> tuple[float, float]:
        """The cell size in metres (a raster in degrees: at latitude ``lat``)."""
        if self.crs is not None and self.crs.is_geographic:
            return self.cell[0] * 111320 * math.cos(math.radians(lat)), self.cell[1] * 110540
        f = float(self.crs.axis_info[0].unit_conversion_factor) if self.crs is not None else 1.0
        return self.cell[0] * f, self.cell[1] * f

    def slope_pct(self, rings: list[np.ndarray], crs: CRS | str, z_metres: float = 1.0) -> list[float]:
        """The mean slope, in percent, over each polygon (rings in ``crs``); ``z_metres`` is
        one unit of the raster's values, in metres."""
        from rasterio.features import geometry_mask

        out = []
        for ring in rings:
            x, y = self.to_raster(ring[:, 0], ring[:, 1], crs)
            a, r0, c0 = self.window(x, y, pad=2)
            if a.size == 0 or min(a.shape) < 3:
                out.append(float("nan"))
                continue
            lat = float(np.nanmean(y)) if self.crs is not None and self.crs.is_geographic else 0.0
            cx, cy = self.horizontal_metres(lat)
            gy, gx = np.gradient(a * z_metres, cy, cx)
            s = np.hypot(gx, gy) * 100
            from rasterio.transform import Affine

            a0 = self.transform
            t = Affine(a0.a, a0.b, a0.c + c0 * a0.a + r0 * a0.b, a0.d, a0.e, a0.f + c0 * a0.d + r0 * a0.e)
            inside = ~geometry_mask([{"type": "Polygon", "coordinates": [list(zip(x.tolist(), y.tolist(), strict=True))]}], a.shape, t, all_touched=True)
            v = s[inside & np.isfinite(s)]
            out.append(float(v.mean()) if v.size else float("nan"))
        return out
