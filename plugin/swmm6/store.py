"""A SWMM model on the map: a GeoPackage beside the .inp that RustGIS edits in place.

``Drexel_Campus.inp`` gets ``Drexel_Campus.swmm6.gpkg``, with a table per layer (nodes,
links, subcatchments, outlets, gages) in longitude/latitude, every attribute the engine
lists, and the results of the last run as more columns. RustGIS opens each table with
``gpkg.addLayer``, so the layers are the file: an edit made on the map is saved into it
(``gpkg.saveEdits``), a run writes its results into the same rows, and ``layer.reloadData``
shows them with the layers' styling kept. Nothing is duplicated and nothing is re-added.

Tables of results over time (``node_steps``, ``link_steps``: a row per element per reporting
time) feed the time slider.

Written with the standard library's sqlite3 (GeoPackage 1.3): no GDAL needed. RustGIS may
hold the file open, so it is always changed in place, in transactions, never replaced.
"""

from __future__ import annotations

import contextlib
import json
import math
import sqlite3
import struct
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

#: The tables, their geometry types and their layer names (after the model's name).
TABLES = {
    "subcatchments": ("POLYGON", "Subcatchments"),
    "outlets": ("LINESTRING", "Subcatchment Outlets"),
    "links": ("LINESTRING", "Links"),
    "nodes": ("POINT", "Nodes"),
    "gages": ("POINT", "Rain Gages"),
}
STEP_TABLES = {"node_steps": ("POINT", "Nodes Over Time"), "link_steps": ("LINESTRING", "Links Over Time")}
#: The model's own layers, in drawing order (bottom first).
MODEL_TABLES = list(TABLES)
WGS84_WKT = (
    'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,AUTHORITY["EPSG","7030"]],'
    'AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],'
    'UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]]'
)
GPKG_APPLICATION_ID = 0x47504B47  # "GPKG"


def path_for(inp: Path) -> Path:
    """The GeoPackage of a model: <model>.swmm6.gpkg beside it."""
    return inp.with_name(f"{inp.stem}.swmm6.gpkg")


@contextlib.contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    con = sqlite3.connect(str(path), timeout=30)
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


# ---------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------


def create(path: Path) -> None:
    """An empty GeoPackage (the file is kept if it is one already)."""
    with connect(path) as con:
        con.execute(f"PRAGMA application_id={GPKG_APPLICATION_ID}")
        con.execute("PRAGMA user_version=10300")
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS gpkg_spatial_ref_sys(
              srs_name TEXT NOT NULL, srs_id INTEGER PRIMARY KEY, organization TEXT NOT NULL,
              organization_coordsys_id INTEGER NOT NULL, definition TEXT NOT NULL, description TEXT);
            CREATE TABLE IF NOT EXISTS gpkg_contents(
              table_name TEXT NOT NULL PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE,
              description TEXT DEFAULT '', last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
              min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER);
            CREATE TABLE IF NOT EXISTS gpkg_geometry_columns(
              table_name TEXT NOT NULL, column_name TEXT NOT NULL, geometry_type_name TEXT NOT NULL,
              srs_id INTEGER NOT NULL, z TINYINT NOT NULL, m TINYINT NOT NULL,
              CONSTRAINT pk_geom_cols PRIMARY KEY (table_name, column_name));
            CREATE TABLE IF NOT EXISTS swmm6_meta(key TEXT PRIMARY KEY, value TEXT);
            """
        )
        con.executemany(
            "INSERT OR IGNORE INTO gpkg_spatial_ref_sys VALUES(?,?,?,?,?,?)",
            [
                ("Undefined cartesian SRS", -1, "NONE", -1, "undefined", None),
                ("Undefined geographic SRS", 0, "NONE", 0, "undefined", None),
                ("WGS 84 geodetic", 4326, "EPSG", 4326, WGS84_WKT, None),
            ],
        )


def set_meta(path: Path, **values: Any) -> None:
    with connect(path) as con:
        con.executemany("INSERT OR REPLACE INTO swmm6_meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in values.items()])


def meta(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with connect(path) as con:
            return {k: json.loads(v) for k, v in con.execute("SELECT key, value FROM swmm6_meta")}
    except sqlite3.Error:
        return {}


def write_table(path: Path, table: str, geometry_type: str, features: list[dict], key: str = "name") -> None:
    """Replaces a table's rows with ``features`` (GeoJSON, lon/lat), keeping the table (and
    so RustGIS's layer on it). Columns are added for new properties; none are dropped."""
    columns = _columns(features)
    with connect(path) as con:
        _ensure_table(con, table, geometry_type, columns)
        con.execute(f'DELETE FROM "{table}"')
        _insert(con, table, columns, features)
        _update_extent(con, table)


def update_rows(path: Path, table: str, values: dict[str, dict[str, Any]], key: str = "name") -> int:
    """Sets columns of existing rows, matched by ``key``: {name: {column: value}}. Columns
    that aren't in the table are added. Returns the rows changed."""
    if not values:
        return 0
    columns = _columns([{"properties": v} for v in values.values()])
    changed = 0
    with connect(path) as con:
        have = _table_columns(con, table)
        for c, t in columns.items():
            if c not in have:
                con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}" {t}')
        for name, props in values.items():
            cols = [c for c in props if c != key]
            if not cols:
                continue
            sets = ", ".join(f'"{c}" = ?' for c in cols)
            cur = con.execute(f'UPDATE "{table}" SET {sets} WHERE "{key}" = ?', [_value(props[c]) for c in cols] + [name])
            changed += cur.rowcount
    return changed


def clear_columns(path: Path, table: str, columns: Iterable[str]) -> None:
    """Empties columns (the results of an earlier run) without dropping them."""
    with connect(path) as con:
        have = _table_columns(con, table)
        cols = [c for c in columns if c in have]
        if cols:
            con.execute(f'UPDATE "{table}" SET ' + ", ".join(f'"{c}" = NULL' for c in cols))


def write_rows(path: Path, table: str, geometry_type: str, columns: dict[str, str], rows: Iterable[tuple[dict, dict]]) -> int:
    """Replaces a table's rows from (geometry, properties) pairs, for the large tables of
    results over time. Returns the row count."""
    n = 0
    with connect(path) as con:
        _ensure_table(con, table, geometry_type, columns)
        con.execute(f'DELETE FROM "{table}"')
        names = list(columns)
        sql = f'INSERT INTO "{table}"(geom, {", ".join(chr(34) + c + chr(34) for c in names)}) VALUES(?{", ?" * len(names)})'
        batch = []
        for geom, props in rows:
            batch.append([encode(geom)] + [_value(props.get(c)) for c in names])
            if len(batch) >= 5000:
                con.executemany(sql, batch)
                n += len(batch)
                batch = []
        if batch:
            con.executemany(sql, batch)
            n += len(batch)
        _update_extent(con, table)
    return n


def drop_table(path: Path, table: str) -> None:
    with connect(path) as con:
        con.execute(f'DROP TABLE IF EXISTS "{table}"')
        con.execute("DELETE FROM gpkg_contents WHERE table_name = ?", (table,))
        con.execute("DELETE FROM gpkg_geometry_columns WHERE table_name = ?", (table,))


def tables(path: Path) -> list[str]:
    if not path.is_file():
        return []
    with connect(path) as con:
        return [r[0] for r in con.execute("SELECT table_name FROM gpkg_contents ORDER BY rowid")]


def count(path: Path, table: str) -> int:
    with connect(path) as con:
        return int(con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0])


# ---------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------


def read_features(path: Path, table: str) -> list[dict]:
    """A table's rows as GeoJSON features (lon/lat), in row order."""
    if table not in tables(path):
        return []
    with connect(path) as con:
        con.row_factory = sqlite3.Row
        out = []
        for row in con.execute(f'SELECT * FROM "{table}" ORDER BY fid'):
            props = {k: row[k] for k in row.keys() if k not in ("fid", "geom")}
            out.append({"type": "Feature", "geometry": decode(row["geom"]), "properties": props})
        return out


def column_names(path: Path, table: str) -> list[str]:
    with connect(path) as con:
        return list(_table_columns(con, table))


# ---------------------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------------------


def _columns(features: list[dict]) -> dict[str, str]:
    cols: dict[str, str] = {}
    for f in features:
        for k, v in (f.get("properties") or {}).items():
            if k in ("fid", "geom"):
                continue
            t = _sql_type(v)
            old = cols.get(k)
            if old is None or old == "NULL":
                cols[k] = t
            elif old != t and t != "NULL":
                cols[k] = "REAL" if {old, t} == {"INTEGER", "REAL"} else "TEXT"
    return {k: ("TEXT" if t == "NULL" else t) for k, t in cols.items()}


def _sql_type(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "INTEGER"
    if isinstance(v, int):
        return "INTEGER"
    if isinstance(v, float):
        return "REAL"
    return "TEXT"


def _value(v: Any) -> Any:
    if v is None or isinstance(v, (int, float, str)):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        return v
    if isinstance(v, (list, dict)):
        return json.dumps(v)
    return str(v)


def _table_columns(con: sqlite3.Connection, table: str) -> dict[str, str]:
    return {r[1]: r[2] for r in con.execute(f'PRAGMA table_info("{table}")')}


def _ensure_table(con: sqlite3.Connection, table: str, geometry_type: str, columns: dict[str, str]) -> None:
    have = _table_columns(con, table)
    if not have:
        defs = ", ".join(f'"{c}" {t}' for c, t in columns.items())
        con.execute(f'CREATE TABLE "{table}"(fid INTEGER PRIMARY KEY AUTOINCREMENT, geom {geometry_type}{", " + defs if defs else ""})')
        con.execute(
            "INSERT OR REPLACE INTO gpkg_contents(table_name, data_type, identifier, srs_id) VALUES(?, 'features', ?, 4326)",
            (table, table),
        )
        con.execute("INSERT OR REPLACE INTO gpkg_geometry_columns VALUES(?, 'geom', ?, 4326, 0, 0)", (table, geometry_type))
        return
    for c, t in columns.items():
        if c not in have:
            con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}" {t}')


def _insert(con: sqlite3.Connection, table: str, columns: dict[str, str], features: list[dict]) -> None:
    names = list(columns)
    sql = f'INSERT INTO "{table}"(geom{"".join(", " + chr(34) + c + chr(34) for c in names)}) VALUES(?{", ?" * len(names)})'
    con.executemany(sql, [[encode(f.get("geometry"))] + [_value((f.get("properties") or {}).get(c)) for c in names] for f in features])


def _update_extent(con: sqlite3.Connection, table: str) -> None:
    xs: list[float] = []
    ys: list[float] = []
    for (blob,) in con.execute(f'SELECT geom FROM "{table}"'):
        env = _envelope(blob)
        if env:
            xs += [env[0], env[1]]
            ys += [env[2], env[3]]
    if xs:
        con.execute(
            "UPDATE gpkg_contents SET min_x=?, max_x=?, min_y=?, max_y=?, last_change=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE table_name=?",
            (min(xs), max(xs), min(ys), max(ys), table),
        )


# ---------------------------------------------------------------------------------------
# Geometry: GeoPackage binary (a header with the envelope, then WKB)
# ---------------------------------------------------------------------------------------

_WKB_TYPES = {"Point": 1, "LineString": 2, "Polygon": 3, "MultiPolygon": 6}


def encode(geometry: dict | None) -> bytes | None:
    if not geometry:
        return None
    pts = list(_all_points(geometry))
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    # flags: little-endian (1), envelope [minx, maxx, miny, maxy] (code 1 << 1)
    header = b"GP" + bytes([0, 0b00000011]) + struct.pack("<i", 4326) + struct.pack("<4d", min(xs), max(xs), min(ys), max(ys))
    return header + _wkb(geometry)


def _wkb(g: dict) -> bytes:
    t = g["type"]
    c = g["coordinates"]
    if t == "Point":
        return struct.pack("<BIdd", 1, 1, float(c[0]), float(c[1]))
    if t == "LineString":
        return struct.pack("<BII", 1, 2, len(c)) + b"".join(struct.pack("<dd", float(x), float(y)) for x, y, *_ in c)
    if t == "Polygon":
        out = struct.pack("<BII", 1, 3, len(c))
        for ring in c:
            out += struct.pack("<I", len(ring)) + b"".join(struct.pack("<dd", float(x), float(y)) for x, y, *_ in ring)
        return out
    if t == "MultiPolygon":
        return struct.pack("<BII", 1, 6, len(c)) + b"".join(_wkb({"type": "Polygon", "coordinates": p}) for p in c)
    raise ValueError(f"Can't store a {t}")


def _all_points(g: dict) -> Iterator[tuple[float, float]]:
    t, c = g.get("type"), g.get("coordinates")
    if t == "Point":
        yield (float(c[0]), float(c[1]))
    elif t == "LineString":
        yield from ((float(p[0]), float(p[1])) for p in c)
    elif t == "Polygon":
        for ring in c:
            yield from ((float(p[0]), float(p[1])) for p in ring)
    elif t == "MultiPolygon":
        for poly in c:
            for ring in poly:
                yield from ((float(p[0]), float(p[1])) for p in ring)


def _envelope(blob: bytes | None) -> tuple[float, float, float, float] | None:
    if not blob or blob[:2] != b"GP":
        return None
    flags = blob[3]
    env = (flags >> 1) & 0b111
    if env:
        order = "<" if flags & 1 else ">"
        return struct.unpack(order + "4d", blob[8:40])
    g = decode(blob)
    pts = list(_all_points(g)) if g else []
    if not pts:
        return None
    return (min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts))


def decode(blob: bytes | None) -> dict | None:
    """GeoPackage binary to GeoJSON geometry (2D; Z and M dropped)."""
    if not blob or blob[:2] != b"GP":
        return None
    flags = blob[3]
    if flags & 0b00010000:  # empty
        return None
    env = (flags >> 1) & 0b111
    size = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get(env, 0)
    geom, _ = _read_wkb(blob, 8 + size)
    return geom


def _read_wkb(b: bytes, i: int) -> tuple[dict, int]:
    order = "<" if b[i] == 1 else ">"
    (code,) = struct.unpack_from(order + "I", b, i + 1)
    i += 5
    base = code % 1000
    dims = 2 + (1 if code // 1000 in (1, 2) else 0) + (1 if code // 1000 == 3 else 0)
    if code & 0x80000000:
        base = code & 0xFF
        dims = 2 + (1 if code & 0x80000000 else 0) + (1 if code & 0x40000000 else 0)

    def pts(n: int, i: int) -> tuple[list[list[float]], int]:
        out = []
        for _ in range(n):
            v = struct.unpack_from(order + "d" * dims, b, i)
            out.append([v[0], v[1]])
            i += 8 * dims
        return out, i

    if base == 1:
        p, i = pts(1, i)
        return {"type": "Point", "coordinates": p[0]}, i
    if base == 2:
        (n,) = struct.unpack_from(order + "I", b, i)
        p, i = pts(n, i + 4)
        return {"type": "LineString", "coordinates": p}, i
    if base == 3:
        (nr,) = struct.unpack_from(order + "I", b, i)
        i += 4
        rings = []
        for _ in range(nr):
            (n,) = struct.unpack_from(order + "I", b, i)
            r, i = pts(n, i + 4)
            rings.append(r)
        return {"type": "Polygon", "coordinates": rings}, i
    if base in (4, 5, 6):
        (n,) = struct.unpack_from(order + "I", b, i)
        i += 4
        parts = []
        for _ in range(n):
            g, i = _read_wkb(b, i)
            parts.append(g["coordinates"])
        kind = {4: "MultiPoint", 5: "MultiLineString", 6: "MultiPolygon"}[base]
        return {"type": kind, "coordinates": parts}, i
    raise ValueError(f"Unsupported WKB geometry type {code}")
