"""Where a SWMM model sits on the map.

A SWMM model's coordinates are in whatever system its author drew it in: a state plane in
feet, UTM in metres, or none at all (EPA's examples are drawn on a blank canvas). RustGIS
reads layers in longitude and latitude, so every coordinate goes through a ``Placement``:

- the CRS asked for in the tool, else the model's own ``[OPTIONS] CRS``: a real projection,
  transformed exactly with pyproj, both ways;
- else the CRS worked out from the files kept with the model (``crs_detect``);
- else a *local* placement: the model's drawing is laid on a small transverse Mercator
  projection centred on an anchor (longitude/latitude, 0/0 by default), in the model's map
  units. It keeps every distance and angle of the drawing, and it is exactly invertible, so
  layers edited on the map save back to the same coordinates.
"""

from __future__ import annotations

from dataclasses import dataclass

from pyproj import CRS, Transformer
from pyproj.exceptions import CRSError

from .crs_detect import Guess, describe

WGS84 = CRS.from_epsg(4326)

#: SWMM [MAP] units, as PROJ units.
UNITS = {"FEET": "ft", "METERS": "m", "DEGREES": None, "NONE": None, "": None}


@dataclass
class Placement:
    """Model coordinates <-> longitude/latitude."""

    crs: CRS
    description: str
    local: bool
    _fwd: Transformer
    _inv: Transformer
    guessed: bool = False

    @property
    def code(self) -> str:
        """EPSG:xxxx, or "" for a CRS without a code."""
        c = self.crs.to_epsg()
        return f"EPSG:{c}" if c else ""

    @classmethod
    def build(
        cls,
        crs_text: str,
        model_crs: str,
        map_units: str,
        unit_system: str,
        center: tuple[float, float] | None,
        anchor: tuple[float, float],
        guess: Guess | None = None,
    ) -> Placement:
        """The placement for a model.

        Args:
            crs_text: The CRS the user gave ("" for none): EPSG:2272, 2272, WKT or PROJ text.
            model_crs: The model's own CRS ("" for none).
            map_units: The model's [MAP] units (FEET, METERS, DEGREES, NONE).
            unit_system: US or SI, for a model without map units.
            center: The middle of the model's drawing, which a local placement puts at the
                anchor.
            anchor: Longitude and latitude for a local placement.
            guess: The CRS worked out for a model without one (crs_detect.detect), used
                unless an anchor is given.

        Raises:
            ValueError: The CRS given can't be read.
        """
        for text, source in ((crs_text, "the CRS given"), (model_crs, "the model's CRS")):
            if text and text.strip():
                crs = parse_crs(text, source)
                return cls._of(crs, f"{_name(crs)} (from {source})", local=False)
        units = UNITS.get((map_units or "").upper())
        if (map_units or "").upper() == "DEGREES":
            return cls._of(WGS84, "longitude/latitude (the model's map units are degrees)", local=False)
        if guess is not None and anchor == (0.0, 0.0):
            return cls._of(guess.crs, describe(guess), local=False, guessed=True)
        if units is None:
            units = "ft" if unit_system == "US" else "m"
        lon, lat = anchor
        x0, y0 = center or (0.0, 0.0)
        # PROJ takes the false easting and northing in metres whatever +units says.
        metres = 0.3048 if units == "ft" else 1.0
        proj = f"+proj=tmerc +lat_0={lat!r} +lon_0={lon!r} +k=1 +x_0={x0 * metres!r} +y_0={y0 * metres!r} +units={units} +ellps=WGS84 +no_defs +type=crs"
        crs = CRS.from_proj4(proj)
        where = f"{abs(lat):.5f}°{'N' if lat >= 0 else 'S'}, {abs(lon):.5f}°{'E' if lon >= 0 else 'W'}"
        return cls._of(crs, f"local drawing in {'feet' if units == 'ft' else 'metres'}, centred at {where} (the model has no CRS)", local=True)

    @classmethod
    def _of(cls, crs: CRS, description: str, local: bool, guessed: bool = False) -> Placement:
        fwd = Transformer.from_crs(crs, WGS84, always_xy=True)
        inv = Transformer.from_crs(WGS84, crs, always_xy=True)
        return cls(crs, description, local, fwd, inv, guessed)

    def to_lonlat(self, pts: list[tuple[float, float]]) -> list[list[float]]:
        """Model coordinates to [lon, lat] pairs."""
        if not pts:
            return []
        xs, ys = zip(*pts, strict=True)
        lons, lats = self._fwd.transform(xs, ys)
        return [[round(float(a), 9), round(float(b), 9)] for a, b in zip(lons, lats, strict=True)]

    def to_model(self, pts: list[list[float]]) -> list[tuple[float, float]]:
        """[lon, lat] pairs to model coordinates."""
        if not pts:
            return []
        lons = [p[0] for p in pts]
        lats = [p[1] for p in pts]
        xs, ys = self._inv.transform(lons, lats)
        return [(round(float(a), 6), round(float(b), 6)) for a, b in zip(xs, ys, strict=True)]


def parse_crs(text: str, source: str = "the CRS") -> CRS:
    """A CRS from EPSG:2272, 2272, ESRI:102729, WKT or PROJ text."""
    t = text.strip()
    if t.isdigit():
        t = f"EPSG:{t}"
    try:
        return CRS.from_user_input(t)
    except CRSError as e:
        raise ValueError(f"Can't read {source} '{text}': give an EPSG code such as EPSG:2272") from e


def _name(crs: CRS) -> str:
    code = crs.to_epsg()
    return f"EPSG:{code} {crs.name}" if code else crs.name


def center_of(points: list[tuple[float, float]], dims: tuple[float, float, float, float] | None) -> tuple[float, float] | None:
    """The middle of a model's drawing: its [MAP] dimensions, else its points' extent."""
    if dims:
        return ((dims[0] + dims[2]) / 2.0, (dims[1] + dims[3]) / 2.0)
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
