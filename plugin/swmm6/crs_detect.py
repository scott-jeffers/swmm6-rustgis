"""Working out the coordinate system of a SWMM model that doesn't say which it's in.

Most SWMM models don't name their coordinate system: [OPTIONS] CRS is new in SWMM 6, and
SWMM 5 has nowhere to put it. Their coordinates still usually are in a real one, a state
plane in feet or UTM in metres, and the numbers alone can't say which: a state plane
coordinate falls inside the areas of a hundred others. So this looks for evidence, the way a
modeller would, and only answers when the evidence and the coordinates agree:

1. coordinates that are longitude and latitude already;
2. a ``<model>.prj`` beside the model (as a shapefile has);
3. a coordinate system named in the files kept with the model: a JSON sidecar or project
   file (``"crs": "EPSG:2272"``), another ``.prj``, a GeoJSON ``crs`` member;
4. where the model's GIS data is: GeoJSON layers in longitude and latitude in its folder;
5. the places the model's title, notes and folder names mention, matched against the areas
   the EPSG registry gives each coordinate system ("Philadelphia" is a county in
   Pennsylvania South's).

A coordinate system is only taken if the model's middle, transformed with it, lands inside
its area of use (and near the GIS data when there is some). Where several do, the plain
NAD83 or WGS 84 one is preferred to its realisations (HARN, NSRS2007, 2011), which differ by
centimetres to a metre or two.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from pyproj import CRS, Transformer, database
from pyproj.aoi import AreaOfInterest
from pyproj.enums import PJType
from pyproj.exceptions import CRSError, ProjError

#: How far to look for files kept with a model.
MAX_DEPTH = 3
MAX_FILES = 400
MAX_READ = 256 * 1024
JSON_SUFFIXES = {".json", ".geojson"}
SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv"}

#: Words in area names that say nothing about where a place is.
GENERIC = {
    "usa",
    "united states",
    "us",
    "north",
    "south",
    "east",
    "west",
    "central",
    "northern",
    "southern",
    "eastern",
    "western",
    "zone",
    "onshore",
    "offshore",
    "world",
    "county",
    "counties",
    "parish",
    "parishes",
    "state",
    "states",
    "city",
    "island",
    "islands",
    "north america",
    "europe",
    "africa",
    "asia",
    "between",
    "and",
    "the",
    "of",
    "area",
    "areas",
    "mainland",
    "coast",
    "coastal",
    "river",
    "lake",
    "bay",
    "national",
    "grid",
    "district",
    "province",
    "region",
    "borough",
    "boroughs",
    "municipality",
    "municipalities",
    "town",
    "towns",
    "valley",
    "mountains",
    "harbor",
    "harbour",
    "port",
    "point",
    "cape",
    "saint",
    "san",
    "santa",
    "new",
    "great",
    "little",
    "upper",
    "lower",
    "university",
    "campus",
    "model",
    "demo",
    "example",
    "storm",
    "sewer",
    "drainage",
    "watershed",
    "creek",
}


@dataclass
class Guess:
    """A coordinate system worked out for a model, and why."""

    crs: CRS
    reason: str
    others: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        code = self.crs.to_epsg()
        return f"EPSG:{code} {self.crs.name}" if code else self.crs.name


def detect(inp: Path | None, points: list[tuple[float, float]], units: str | None) -> Guess | None:
    """The coordinate system ``points`` (a model's coordinates) are in, or None when it
    can't be told.

    Args:
        inp: The model's file; its folder is searched for evidence. None for no file.
        points: The model's coordinates (nodes, or its map's corners).
        units: The model's map units, "ft" or "m", or None when it doesn't say.
    """
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    box = (min(xs), min(ys), max(xs), max(ys))
    center = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
    span = max(box[2] - box[0], box[3] - box[1])

    if _looks_lonlat(box, span):
        return Guess(CRS.from_epsg(4326), "its coordinates are longitudes and latitudes")
    if inp is None:
        return None

    own = inp.with_suffix(".prj")
    if own.is_file():
        crs = _read_crs(own.read_text(encoding="utf-8", errors="replace"))
        if crs is not None and _lands(crs, center) is not None:
            return Guess(crs, f"{own.name} beside it")

    ev = Evidence.gather(inp)
    boxes = ev.boxes[:12]
    reach = max(5.0, _span_km(span, units) * 2)
    scored: dict[str, tuple[float, CRS, list[str]]] = {}

    def consider(crs: CRS, score: float, why: str) -> None:
        where = _lands(crs, center)
        if where is None:
            return
        # On top of GIS data kept with the model: strong support. Elsewhere, no penalty: a
        # folder can hold data from other places too.
        if any(_distance_km(where, b) <= reach for b in boxes):
            score += 3
            why_near = "where the GIS data beside it is"
        else:
            why_near = ""
        key = _key(crs)
        old = scored.get(key)
        reasons = [why] + ([why_near] if why_near else [])
        if old is None:
            scored[key] = (score + _unit_score(crs, units) + _plainness(crs), crs, reasons)
        else:
            scored[key] = (old[0] + score, old[1], old[2] + [r for r in reasons if r not in old[2]])

    for crs, where in ev.declared:
        consider(crs, 4, f"the coordinate system named in {where}")
    tried: set[str] = set()
    for box in boxes:
        for crs in _candidates_near(box, units):
            if _key(crs) not in tried:
                tried.add(_key(crs))
                consider(crs, 0, "")
    in_title = _phrases(ev.text)
    for crs, words in _candidates_named(ev.text, ev.folders, units):
        where = "title and notes" if all(w in in_title for w in words) else "folder or file name"
        consider(crs, 2 * len(words), f"{', '.join(repr(w.title()) for w in words)} in its {where}")

    ranked = sorted(scored.values(), key=lambda t: (-t[0], t[1].to_epsg() or 1 << 30))
    if not ranked or ranked[0][0] < 2:
        return None
    best = ranked[0]
    family = _family(best[1])
    others = [f"EPSG:{c.to_epsg()} {c.name}" for s, c, _ in ranked[1:6] if _family(c) != family and s >= best[0] - 1]
    reasons = [r for r in best[2] if r]
    return Guess(best[1], " and ".join(reasons[:3]) or "its coordinates", others)


# ---------------------------------------------------------------------------------------
# Evidence kept with a model
# ---------------------------------------------------------------------------------------


@dataclass
class Evidence:
    declared: list[tuple[CRS, str]] = field(default_factory=list)
    #: Each GeoJSON file's extent in longitude/latitude (the middle 96% of its points).
    boxes: list[tuple[float, float, float, float]] = field(default_factory=list)
    text: str = ""
    folders: str = ""

    @classmethod
    def gather(cls, inp: Path) -> Evidence:
        ev = cls()
        title = _title_text(inp)
        ev.text = title
        ev.folders = "\n".join(re.sub(r"[_\-.]+", " ", p) for p in (inp.stem, inp.parent.name, inp.parent.parent.name))
        seen: set[str] = set()
        for path in _nearby_files(inp):
            suffix = path.suffix.lower()
            try:
                if suffix == ".prj":
                    crs = _read_crs(path.read_text(encoding="utf-8", errors="replace"))
                    if crs is not None:
                        ev._declare(crs, path, inp, seen)
                elif suffix in JSON_SUFFIXES:
                    ev._json(path, inp, seen)
            except OSError:
                continue
        return ev

    def _declare(self, crs: CRS, path: Path, inp: Path, seen: set[str]) -> None:
        key = _key(crs)
        if key not in seen and crs.is_projected:
            seen.add(key)
            self.declared.append((crs, _relative(path, inp.parent)))

    def _json(self, path: Path, inp: Path, seen: set[str]) -> None:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            head = f.read(MAX_READ)
        # Coordinate systems named in it: "crs": "EPSG:2272", or a GeoJSON crs member.
        for m in re.finditer(r'"(?:crs|source_crs|srs|epsg|projection)"\s*:\s*"([^"]{4,200})"', head, re.I):
            crs = _read_crs(m.group(1))
            if crs is not None:
                self._declare(crs, path, inp, seen)
        for m in re.finditer(r'"name"\s*:\s*"(urn:ogc:def:crs:[^"]+|EPSG:\d+)"', head):
            crs = _read_crs(m.group(1))
            if crs is not None:
                self._declare(crs, path, inp, seen)
        if '"coordinates"' in head and not re.search(r'"crs"\s*:\s*\{', head):
            pairs = [(float(a), float(b)) for a, b in re.findall(r"\[\s*(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,2}\.\d+)", head)[:2000]]
            good = [(x, y) for x, y in pairs if -180 <= x <= 180 and -90 <= y <= 90]
            if len(good) >= 3 and len(good) >= 0.9 * len(pairs):
                xs = sorted(p[0] for p in good)
                ys = sorted(p[1] for p in good)
                lo, hi = int(len(xs) * 0.02), max(int(len(xs) * 0.98) - 1, 0)
                self.boxes.append((xs[lo], ys[lo], xs[hi], ys[hi]))


#: Folders that hold everything (a model saved in Downloads shares it with whatever else was
#: downloaded): only files named after the model count there.
SHARED_FOLDERS = {"downloads", "desktop", "documents", "my documents", "tmp", "temp"}
#: A folder with more entries than this is treated as shared too.
SHARED_SIZE = 150


def _nearby_files(inp: Path) -> list[Path]:
    """The .prj, JSON and GeoJSON files kept with a model: in its folder and the folders
    under it, unless its folder is a shared one (Downloads, the desktop, a crowded folder),
    where only files named after the model are."""
    folder = inp.parent
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    shared = folder.name.lower() in SHARED_FOLDERS or folder == Path.home() or len(entries) > SHARED_SIZE
    if shared:
        stem = inp.stem.lower()
        return sorted(p for p in entries if p.is_file() and p.name.lower().startswith(stem) and p.suffix.lower() in JSON_SUFFIXES | {".prj"})
    found: list[Path] = []

    def walk(d: Path, depth: int) -> None:
        if depth > MAX_DEPTH or len(found) >= MAX_FILES:
            return
        try:
            entries = sorted(d.iterdir(), key=lambda p: (p.is_dir(), p.name))
        except OSError:
            return
        for p in entries:
            if len(found) >= MAX_FILES:
                return
            if p.is_dir():
                if p.name not in SKIP_DIRS and not p.is_symlink():
                    walk(p, depth + 1)
            elif p.suffix.lower() in JSON_SUFFIXES | {".prj"}:
                try:
                    if p.stat().st_size <= 64 * 1024 * 1024:
                        found.append(p)
                except OSError:
                    pass

    walk(folder, 0)
    return found


def _title_text(inp: Path) -> str:
    """The model's [TITLE] section."""
    lines: list[str] = []
    try:
        with inp.open("r", encoding="utf-8", errors="replace") as f:
            inside = False
            for n, line in enumerate(f):
                s = line.strip()
                if s.startswith("["):
                    if inside:
                        break
                    inside = s.upper().startswith("[TITLE]")
                    continue
                if inside and s and not s.startswith(";;"):
                    lines.append(s.lstrip(";"))
                if n > 5000:
                    break
    except OSError:
        return ""
    return "\n".join(lines)[:4000]


def _relative(path: Path, folder: Path) -> str:
    try:
        return path.relative_to(folder).as_posix()
    except ValueError:
        return path.name


# ---------------------------------------------------------------------------------------
# Coordinate systems
# ---------------------------------------------------------------------------------------


def _looks_lonlat(box: tuple[float, float, float, float], span: float) -> bool:
    """Longitudes and latitudes: in range, over a small area (a drawing on a blank canvas
    spans tens of units or more), and not all at the origin."""
    inside = -180 <= box[0] and box[2] <= 180 and -90 <= box[1] and box[3] <= 90
    return inside and 0 < span < 1.0 and max(abs(v) for v in box) > 1.0


def _read_crs(text: str) -> CRS | None:
    t = text.strip()
    if not t:
        return None
    try:
        return CRS.from_user_input(t)
    except (CRSError, ValueError, TypeError):
        return None


@lru_cache(maxsize=4096)
def _transformer(wkt: str) -> Transformer:
    return Transformer.from_crs(CRS.from_wkt(wkt), 4326, always_xy=True)


def _lands(crs: CRS, center: tuple[float, float]) -> tuple[float, float] | None:
    """The model's middle in longitude/latitude with ``crs``, when that's inside its area of
    use (with a little leeway), else None."""
    if not crs.is_projected:
        return None
    try:
        lon, lat = _transformer(crs.to_wkt()).transform(*center)
    except (ProjError, CRSError):
        return None
    if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    area = crs.area_of_use
    if area is not None:
        w, s, e, n = area.bounds
        if w > e:  # crosses the antimeridian
            inside_lon = lon >= w - 0.25 or lon <= e + 0.25
        else:
            inside_lon = w - 0.25 <= lon <= e + 0.25
        if not (inside_lon and s - 0.25 <= lat <= n + 0.25):
            return None
    return lon, lat


def _key(crs: CRS) -> str:
    code = crs.to_epsg(min_confidence=70)
    return f"EPSG:{code}" if code else crs.to_wkt()


def _unit(crs: CRS) -> str:
    name = (crs.axis_info[0].unit_name if crs.axis_info else "").lower()
    return "ft" if "foot" in name or "feet" in name else "m" if "metre" in name or "meter" in name else "?"


def _unit_score(crs: CRS, units: str | None) -> float:
    if units is None:
        return 0.0
    return 0.5 if _unit(crs) == units else -1.0


def _family(crs: CRS) -> str:
    """A coordinate system's name without its datum realisation: NAD83(HARN) / Pennsylvania
    South (ftUS) and NAD83 / Pennsylvania South (ftUS) are one family."""
    name = crs.name
    name = re.sub(r"\(\s*(HARN|NSRS2007|2011|CSRS|CORS96|MA11|PA11|HARN Corrected|FBN)\s*\)", "", name)
    return re.sub(r"\s+", " ", name).strip().lower()


def _plainness(crs: CRS) -> float:
    """Prefer the datum most data is published in: plain NAD83 / WGS 84 / ETRS89 over their
    realisations, and a current code over a deprecated one."""
    name = crs.name
    score = 0.0
    if re.match(r"^(NAD83|WGS 84|ETRS89|GDA2020|GDA94|NZGD2000) /", name):
        score += 0.4
    if re.match(r"^NAD27", name):
        score -= 0.3
    return score


@lru_cache(maxsize=1)
def _projected() -> list:
    return [i for i in database.query_crs_info(auth_name="EPSG", pj_types=[PJType.PROJECTED_CRS]) if not i.deprecated and i.area_of_use]


def _from_info(code: str) -> CRS | None:
    try:
        return CRS.from_epsg(int(code))
    except (CRSError, ValueError):
        return None


def _candidates_near(box: tuple[float, float, float, float], units: str | None) -> list[CRS]:
    """Projected EPSG coordinate systems whose area holds the GIS data's middle."""
    lon, lat = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    infos = database.query_crs_info(
        auth_name="EPSG",
        pj_types=[PJType.PROJECTED_CRS],
        area_of_interest=AreaOfInterest(lon - 1e-4, lat - 1e-4, lon + 1e-4, lat + 1e-4),
        contains=True,
    )
    out = []
    for i in infos:
        if i.deprecated:
            continue
        crs = _from_info(i.code)
        if crs is not None and (units is None or _unit(crs) == units):
            out.append(crs)
    return out


_SPLIT = re.compile(r"\s+-\s+|[;,()/:]|\.\s|\.$")
_LEAD = re.compile(r"^(counties|county|parishes|parish|boroughs|borough|cities|city|towns|of|and|the|in)\s+", re.I)


@lru_cache(maxsize=1)
def _place_index() -> dict[str, list[str]]:
    """Place names in the EPSG areas of use -> the projected coordinate systems' codes."""
    index: dict[str, list[str]] = {}
    for i in _projected():
        for part in _SPLIT.split(i.area_of_use.name):
            p = part.strip()
            while True:
                q = _LEAD.sub("", p)
                if q == p:
                    break
                p = q
            p = p.strip(" .").lower()
            if len(p) < 4 or p in GENERIC or any(c.isdigit() for c in p) or len(p.split()) > 3:
                continue
            index.setdefault(p, []).append(i.code)
    return index


def _phrases(text: str, folders: str = "") -> set[str]:
    """Names of places the text may mention: runs of one to three capitalised words. A
    single word that starts a sentence ("Storm: ...") isn't taken as a name, nor are
    lowercase words ("green roofs" isn't Green County)."""
    out: set[str] = set()
    for chunk, strict in ((text, True), (folders, False)):
        for line in chunk.splitlines():
            words = [(m.group(0), m.start()) for m in re.finditer(r"[A-Za-z\u00C0-\u024F']+", line)]
            for k, (w, at) in enumerate(words):
                before = line[:at].rstrip()
                first = not before or before[-1] in '.:!?;"-('
                words[k] = (w, w[:1].isupper(), first and strict)
            for n in (1, 2, 3):
                for k in range(len(words) - n + 1):
                    run = words[k : k + n]
                    if not all(cap for _, cap, _ in run):
                        continue
                    if n == 1 and run[0][2]:
                        continue
                    out.add(" ".join(w for w, _, _ in run).lower())
    return out


def _candidates_named(text: str, folders: str, units: str | None) -> list[tuple[CRS, list[str]]]:
    """Projected coordinate systems whose area of use names a place the text mentions."""
    index = _place_index()
    hits: dict[str, list[str]] = {}
    for p in _phrases(text, folders):
        if p in GENERIC or len(p) < 4:
            continue
        for code in index.get(p, ()):
            hits.setdefault(code, []).append(p)
    out = []
    # A word that names hundreds of areas ("washington", "georgia") says little: weight by rarity.
    for code, words in hits.items():
        words = [w for w in sorted(set(words)) if len(index.get(w, ())) <= 120]
        if not words:
            continue
        crs = _from_info(code)
        if crs is not None and (units is None or _unit(crs) == units):
            out.append((crs, words))
    return out


# ---------------------------------------------------------------------------------------
# Distances
# ---------------------------------------------------------------------------------------


def _distance_km(p: tuple[float, float], box: tuple[float, float, float, float]) -> float:
    """From a point to a longitude/latitude box, roughly, in km."""
    lon = min(max(p[0], box[0]), box[2])
    lat = min(max(p[1], box[1]), box[3])
    dx = (p[0] - lon) * 111.32 * math.cos(math.radians(p[1]))
    dy = (p[1] - lat) * 110.57
    return math.hypot(dx, dy)


def _span_km(span: float, units: str | None) -> float:
    return span * (0.0003048 if units == "ft" else 0.001)


def describe(guess: Guess) -> str:
    text = f"{guess.name}, worked out from {guess.reason}"
    if guess.others:
        text += f" (also possible: {'; '.join(guess.others[:3])})"
    return text


__all__ = ["Guess", "detect", "describe"]


if __name__ == "__main__":  # python -m swmm6.crs_detect model.inp: what it works out
    import sys

    from . import engine
    from .layers import model_points

    p = Path(sys.argv[1])
    with engine.Model.open(p) as m:
        pts = model_points(m)
        u = {"FEET": "ft", "METERS": "m"}.get(m.map_units)
    g = detect(p, pts, u)
    print(json.dumps({"crs": g.name if g else None, "reason": g.reason if g else None, "others": g.others if g else []}, indent=2))
