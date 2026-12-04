"""A small GeoTIFF writer: one float32 band, a projected coordinate system by EPSG code, no
data marked. Enough for the plugin's 2D rasters (terrain, depth, water level, velocity),
without GDAL. Strips of rows, Deflate-compressed (zlib) with a horizontal floating-point
predictor-free layout, which every GeoTIFF reader takes."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

# TIFF tag codes
_IMAGE_WIDTH, _IMAGE_LENGTH, _BITS, _COMPRESSION, _PHOTOMETRIC = 256, 257, 258, 259, 262
_STRIP_OFFSETS, _SAMPLES, _ROWS_PER_STRIP, _STRIP_BYTES = 273, 277, 278, 279
_PLANAR, _SAMPLE_FORMAT = 284, 339
_PIXEL_SCALE, _TIEPOINT, _GEOKEYS = 33550, 33922, 34735
_GDAL_NODATA = 42113


def write(path: Path, data: np.ndarray, west: float, north: float, cell: float, epsg: int, nodata: float = -9999.0) -> Path:
    """Writes ``data`` (rows from north to south) as a GeoTIFF whose top-left corner is
    (``west``, ``north``) with square cells of ``cell`` map units, in EPSG:``epsg``."""
    arr = np.asarray(data, dtype="<f4")
    arr = np.where(np.isfinite(arr), arr, np.float32(nodata)).astype("<f4")
    rows, cols = arr.shape
    rows_per_strip = max(1, min(rows, (256 * 1024) // max(1, cols * 4)))
    strips = []
    for r0 in range(0, rows, rows_per_strip):
        strips.append(zlib.compress(arr[r0 : r0 + rows_per_strip].tobytes(), 6))

    projected = epsg not in (4326, 4258, 4269, 4267)
    geokeys = [1, 1, 0, 0]  # version, revision, minor, count (filled below)
    keys = [
        (1024, 0, 1, 1 if projected else 2),  # GTModelTypeGeoKey: projected / geographic
        (1025, 0, 1, 1),  # GTRasterTypeGeoKey: PixelIsArea
        (3072 if projected else 2048, 0, 1, epsg),  # ProjectedCSTypeGeoKey / GeographicTypeGeoKey
    ]
    geokeys[3] = len(keys)
    for k in keys:
        geokeys += list(k)

    nodata_text = (repr(float(nodata)) + "\0").encode("ascii")
    entries: list[tuple[int, int, int, bytes]] = []  # tag, type, count, value bytes

    def short(tag: int, *v: int) -> None:
        entries.append((tag, 3, len(v), struct.pack(f"<{len(v)}H", *v)))

    def long(tag: int, *v: int) -> None:
        entries.append((tag, 4, len(v), struct.pack(f"<{len(v)}I", *v)))

    def double(tag: int, *v: float) -> None:
        entries.append((tag, 12, len(v), struct.pack(f"<{len(v)}d", *v)))

    short(_IMAGE_WIDTH, cols)
    short(_IMAGE_LENGTH, rows) if rows < 65536 else long(_IMAGE_LENGTH, rows)
    short(_BITS, 32)
    short(_COMPRESSION, 8)  # Deflate
    short(_PHOTOMETRIC, 1)  # min-is-black
    long(_STRIP_OFFSETS, *([0] * len(strips)))  # patched below
    short(_SAMPLES, 1)
    long(_ROWS_PER_STRIP, rows_per_strip)
    long(_STRIP_BYTES, *[len(s) for s in strips])
    short(_PLANAR, 1)
    short(_SAMPLE_FORMAT, 3)  # IEEE float
    double(_PIXEL_SCALE, cell, cell, 0.0)
    double(_TIEPOINT, 0.0, 0.0, 0.0, west, north, 0.0)
    short(_GEOKEYS, *geokeys)
    entries.append((_GDAL_NODATA, 2, len(nodata_text), nodata_text))
    entries.sort(key=lambda e: e[0])

    # Layout: header (8) | IFD | out-of-line values | strips
    n = len(entries)
    ifd_size = 2 + n * 12 + 4
    offset = 8 + ifd_size
    extra = b""
    placed: list[tuple[int, int, int, bytes]] = []
    value_offsets: dict[int, int] = {}
    for tag, typ, count, val in entries:
        if len(val) > 4:
            value_offsets[tag] = offset + len(extra)
            extra += val + (b"\0" if len(val) % 2 else b"")
        placed.append((tag, typ, count, val))
    strip_start = offset + len(extra)
    offsets, pos = [], strip_start
    for s in strips:
        offsets.append(pos)
        pos += len(s)
    # Patch the strip offsets now that they're known.
    patched = struct.pack(f"<{len(offsets)}I", *offsets)
    final = []
    for tag, typ, count, val in placed:
        if tag == _STRIP_OFFSETS:
            val = patched
        final.append((tag, typ, count, val))
    extra = b""
    for tag, _typ, _count, val in final:
        if len(val) > 4:
            value_offsets[tag] = offset + len(extra)
            extra += val + (b"\0" if len(val) % 2 else b"")

    out = bytearray(b"II*\0" + struct.pack("<I", 8))
    out += struct.pack("<H", n)
    for tag, typ, count, val in final:
        if len(val) <= 4:
            out += struct.pack("<HHI", tag, typ, count) + val.ljust(4, b"\0")
        else:
            out += struct.pack("<HHII", tag, typ, count, value_offsets[tag])
    out += struct.pack("<I", 0)
    out += extra
    for s in strips:
        out += s
    path.write_bytes(bytes(out))
    return path
