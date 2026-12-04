"""The .inp file as text: its sections, the objects in them, and edits to them.

The model explorer edits every kind of SWMM object, not only the ones on the map: options,
climate, curves, time series, patterns, controls, LIDs, aquifers, snow packs, pollutants,
land uses, transects, streets, inlets, inflows... Their columns differ by section, so this
uses the column names of the SWMM 5 input format below, and a section's own header comment
(``;;Name  Type  X-Value  Y-Value``) for sections it doesn't list.

An edit replaces an object's lines in place and leaves every other line of the file,
comments and spacing included, as it was. The engine then checks the result (live.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

#: Column names of the SWMM 5.2 input format, for sections whose file has no header.
COLUMNS: dict[str, list[str]] = {
    "TITLE": ["Text"],
    "OPTIONS": ["Option", "Value"],
    "REPORT": ["Item", "Value"],
    "FILES": ["Action", "File", "Name"],
    "EVENTS": ["Start Date", "Start Time", "End Date", "End Time"],
    "EVAPORATION": ["Data Source", "Parameters"],
    "TEMPERATURE": ["Data Element", "Values"],
    "ADJUSTMENTS": ["Parameter", "Monthly Adjustments"],
    "RAINGAGES": ["Name", "Format", "Interval", "SCF", "Source", "Source Name", "Station", "Units"],
    "SUBCATCHMENTS": ["Name", "Rain Gage", "Outlet", "Area", "%Imperv", "Width", "%Slope", "CurbLen", "SnowPack"],
    "SUBAREAS": ["Subcatchment", "N-Imperv", "N-Perv", "S-Imperv", "S-Perv", "PctZero", "RouteTo", "PctRouted"],
    "INFILTRATION": ["Subcatchment", "Param1", "Param2", "Param3", "Param4", "Param5", "Method"],
    "LID_CONTROLS": ["Name", "Type/Layer", "Parameters"],
    "LID_USAGE": ["Subcatchment", "LID Process", "Number", "Area", "Width", "InitSat", "FromImp", "ToPerv", "RptFile", "DrainTo", "FromPerv"],
    "AQUIFERS": ["Name", "Por", "WP", "FC", "Ksat", "Kslope", "Tslope", "ETu", "ETs", "Seep", "Ebot", "Egw", "Umc", "ETupat"],
    "GROUNDWATER": ["Subcatchment", "Aquifer", "Node", "Esurf", "A1", "B1", "A2", "B2", "A3", "Dsw", "Egwt", "Ebot", "Wgr", "Umc"],
    "GWF": ["Subcatchment", "Flow", "Equation"],
    "SNOWPACKS": ["Name", "Surface", "Parameters"],
    "JUNCTIONS": ["Name", "Elevation", "MaxDepth", "InitDepth", "SurDepth", "Aponded"],
    "OUTFALLS": ["Name", "Elevation", "Type", "Stage Data", "Gated", "Route To"],
    "DIVIDERS": ["Name", "Elevation", "Diverted Link", "Type", "Parameters"],
    "STORAGE": ["Name", "Elev.", "MaxDepth", "InitDepth", "Shape", "Curve/Params", "SurDepth", "Fevap", "Psi", "Ksat", "IMD"],
    "CONDUITS": ["Name", "From Node", "To Node", "Length", "Roughness", "InOffset", "OutOffset", "InitFlow", "MaxFlow"],
    "PUMPS": ["Name", "From Node", "To Node", "Pump Curve", "Status", "Startup", "Shutoff"],
    "ORIFICES": ["Name", "From Node", "To Node", "Type", "Offset", "Qcoeff", "Gated", "CloseTime"],
    "WEIRS": ["Name", "From Node", "To Node", "Type", "CrestHt", "Qcoeff", "Gated", "EndCon", "EndCoeff", "Surcharge", "RoadWidth", "RoadSurf", "Coeff. Curve"],
    "OUTLETS": ["Name", "From Node", "To Node", "Offset", "Type", "QTable/Qcoeff", "Qexpon", "Gated"],
    "XSECTIONS": ["Link", "Shape", "Geom1", "Geom2", "Geom3", "Geom4", "Barrels", "Culvert"],
    "TRANSECTS": ["Type", "Values"],
    "STREETS": ["Name", "Tcrown", "Hcurb", "Sx", "nRoad", "a", "W", "Sides", "Tback", "Sback", "nBack"],
    "INLETS": ["Name", "Type", "Parameters"],
    "INLET_USAGE": ["Conduit", "Inlet", "Node", "Number", "%Clogged", "Qmax", "aLocal", "wLocal", "Placement"],
    "LOSSES": ["Link", "Kentry", "Kexit", "Kavg", "Flap Gate", "Seepage"],
    "CONTROLS": ["Rule"],
    "POLLUTANTS": ["Name", "Units", "Crain", "Cgw", "Crdii", "Kdecay", "SnowOnly", "Co-Pollutant", "Co-Frac", "Cdwf", "Cinit"],
    "LANDUSES": ["Name", "Sweeping Interval", "Fraction Available", "Last Swept"],
    "COVERAGES": ["Subcatchment", "Land Use", "Percent"],
    "LOADINGS": ["Subcatchment", "Pollutant", "Buildup"],
    "BUILDUP": ["Land Use", "Pollutant", "Function", "Coeff1", "Coeff2", "Coeff3", "Per Unit"],
    "WASHOFF": ["Land Use", "Pollutant", "Function", "Coeff1", "Coeff2", "SweepRmvl", "BmpRmvl"],
    "TREATMENT": ["Node", "Pollutant", "Function"],
    "INFLOWS": ["Node", "Constituent", "Time Series", "Type", "Mfactor", "Sfactor", "Baseline", "Pattern"],
    "DWF": ["Node", "Constituent", "Baseline", "Patterns"],
    "RDII": ["Node", "Unit Hydrograph", "Sewer Area"],
    "HYDROGRAPHS": ["Hydrograph", "Month", "Response", "R", "T", "K", "Dmax", "Drecov", "Dinit"],
    "CURVES": ["Name", "Type", "X-Value", "Y-Value"],
    "TIMESERIES": ["Name", "Date", "Time", "Value"],
    "PATTERNS": ["Name", "Type", "Multipliers"],
}

#: Sections whose objects span several lines that all start with the object's name.
MULTI_LINE = {"CURVES", "TIMESERIES", "PATTERNS", "LID_CONTROLS", "SNOWPACKS", "HYDROGRAPHS", "INLETS", "TEMPERATURE", "ADJUSTMENTS"}
#: Sections drawn on the map: edited on the layers rather than here.
ON_MAP = {
    "JUNCTIONS",
    "OUTFALLS",
    "DIVIDERS",
    "STORAGE",
    "CONDUITS",
    "PUMPS",
    "ORIFICES",
    "WEIRS",
    "OUTLETS",
    "SUBCATCHMENTS",
    "RAINGAGES",
    "COORDINATES",
    "VERTICES",
    "POLYGONS",
    "SYMBOLS",
    "XSECTIONS",
    "SUBAREAS",
    "INFILTRATION",
}
#: Sections that are a list of key/value settings, each its own object.
KEY_VALUE = {"OPTIONS", "REPORT", "2D_OPTIONS", "EVAPORATION"}

#: How the explorer groups the sections, as the SWMM GUIs do.
GROUPS: list[tuple[str, list[str]]] = [
    ("Options", ["TITLE", "OPTIONS", "REPORT", "FILES", "EVENTS"]),
    ("Climatology", ["EVAPORATION", "TEMPERATURE", "ADJUSTMENTS"]),
    ("Hydrology", ["RAINGAGES", "SUBCATCHMENTS", "AQUIFERS", "GROUNDWATER", "GWF", "SNOWPACKS", "HYDROGRAPHS", "LID_CONTROLS", "LID_USAGE"]),
    ("Hydraulics: nodes", ["JUNCTIONS", "OUTFALLS", "DIVIDERS", "STORAGE"]),
    ("Hydraulics: links", ["CONDUITS", "PUMPS", "ORIFICES", "WEIRS", "OUTLETS", "XSECTIONS", "LOSSES", "TRANSECTS", "STREETS", "INLETS", "INLET_USAGE"]),
    ("Inflows", ["INFLOWS", "DWF", "RDII"]),
    ("Controls", ["CONTROLS"]),
    ("Water quality", ["POLLUTANTS", "LANDUSES", "COVERAGES", "LOADINGS", "BUILDUP", "WASHOFF", "TREATMENT"]),
    ("Curves", ["CURVES"]),
    ("Time series", ["TIMESERIES"]),
    ("Time patterns", ["PATTERNS"]),
]


@dataclass
class Section:
    name: str
    start: int  # line index of the [NAME] line
    end: int  # line index after its last line
    header: list[str] = field(default_factory=list)


@dataclass
class Obj:
    """An object: its lines in a section."""

    section: str
    name: str
    lines: list[int]  # indexes into Inp.lines


class Inp:
    def __init__(self, text: str):
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.splitlines()
        self.sections: dict[str, Section] = {}
        cur: Section | None = None
        for i, line in enumerate(self.lines):
            s = line.strip()
            m = re.match(r"^\[([^\]]+)\]", s)
            if m:
                if cur:
                    cur.end = i
                cur = Section(m.group(1).strip().upper(), i, len(self.lines))
                self.sections[cur.name] = cur
            elif cur and s.startswith(";;") and not cur.header:
                cols = re.split(r"\s{2,}|\t+", s.lstrip(";").strip())
                if len(cols) >= 2 and not set(s.replace(";", "").strip()) <= {"-", " "}:
                    cur.header = [c for c in cols if c]

    @classmethod
    def read(cls, path: Path) -> Inp:
        return cls(path.read_text(encoding="utf-8", errors="replace"))

    def text(self) -> str:
        return self.newline.join(self.lines) + self.newline

    def write(self, path: Path) -> None:
        path.write_text(self.text(), encoding="utf-8")

    # -- reading ---------------------------------------------------------------------

    def columns(self, section: str) -> list[str]:
        if section in COLUMNS:
            return COLUMNS[section]
        sec = self.sections.get(section)
        if sec and sec.header:
            return sec.header
        return ["Name", "Values"]

    def objects(self, section: str) -> list[Obj]:
        sec = self.sections.get(section)
        if not sec:
            return []
        out: dict[str, Obj] = {}
        order: list[str] = []
        if section == "CONTROLS":
            current = None
            for i in range(sec.start + 1, sec.end):
                s = self.lines[i].strip()
                if not s or s.startswith(";"):
                    continue
                m = re.match(r"(?i)^RULE\s+(\S+)", s)
                if m:
                    current = m.group(1)
                    out[current] = Obj(section, current, [])
                    order.append(current)
                if current:
                    out[current].lines.append(i)
            return [out[n] for n in order]
        if section == "TITLE":
            lines = [i for i in range(sec.start + 1, sec.end) if self.lines[i].strip() and not self.lines[i].strip().startswith(";;")]
            return [Obj(section, "Title", lines)] if lines else []
        for i in range(sec.start + 1, sec.end):
            s = self.lines[i].strip()
            if not s or s.startswith(";"):
                continue
            tok = _tokens(s)
            name = tok[0]
            if section in ("TRANSECTS",):
                if tok[0].upper() == "X1" and len(tok) > 1:
                    name = tok[1]
                    out.setdefault(name, Obj(section, name, []))
                    order.append(name) if name not in order else None
                    current_t = name
                else:
                    current_t = order[-1] if order else None
                if current_t:
                    out[current_t].lines.append(i)
                continue
            if name not in out:
                out[name] = Obj(section, name, [])
                order.append(name)
            elif section not in MULTI_LINE and section not in (
                "INFLOWS",
                "DWF",
                "LID_USAGE",
                "COVERAGES",
                "LOADINGS",
                "BUILDUP",
                "WASHOFF",
                "TREATMENT",
                "TEMPERATURE",
            ):
                pass
            out[name].lines.append(i)
        return [out[n] for n in order]

    def values(self, obj: Obj) -> dict[str, str]:
        """An object's fields for the form: its columns (one-line objects), or its kind and
        data rows (several lines, joined with ' ; ')."""
        cols = self.columns(obj.section)
        rows = [_tokens(self.lines[i].strip()) for i in obj.lines]
        if obj.section == "CONTROLS":
            return {"Rule": " | ".join(self.lines[i].strip() for i in obj.lines)}
        if obj.section == "TITLE":
            return {"Text": " | ".join(self.lines[i].strip() for i in obj.lines)}
        if len(rows) == 1 and obj.section not in MULTI_LINE:
            r = rows[0]
            vals = {c: (r[k] if k < len(r) else "") for k, c in enumerate(cols)}
            if len(r) > len(cols):
                vals[cols[-1]] = " ".join(r[len(cols) - 1 :])
            return vals
        # Several lines: name, then the rest of each line.
        data = " ; ".join(" ".join(r[1:]) for r in rows)
        return {cols[0]: obj.name, "Data": data}

    # -- writing ---------------------------------------------------------------------

    def set_values(self, obj: Obj, values: dict[str, str]) -> None:
        """Replaces an object's lines from edited form values."""
        cols = self.columns(obj.section)
        if obj.section in ("CONTROLS", "TITLE"):
            key = "Rule" if obj.section == "CONTROLS" else "Text"
            new = [p.strip() for p in str(values.get(key, "")).split("|")]
            self._replace(obj, [ln for ln in new if ln])
            return
        if "Data" in values:
            name = str(values.get(cols[0]) or obj.name).strip()
            rows = [r.strip() for r in str(values["Data"]).split(";") if r.strip()]
            width = max(len(name), 16)
            self._replace(obj, [f"{name:<{width}} {r}" for r in rows])
            return
        parts = [str(values.get(c, "")).strip() for c in cols]
        while parts and parts[-1] == "":
            parts.pop()
        parts = [p if p else "*" for p in parts]
        parts = [
            f'"{p}"' if (" " in p and not p.startswith('"') and c not in ("Parameters", "Values", "Monthly Adjustments", "Multipliers")) else p
            for p, c in zip(parts, cols, strict=False)
        ]
        self._replace(obj, ["  ".join(f"{p:<16}" for p in parts).rstrip()])

    def add(self, section: str, values: dict[str, str]) -> Obj:
        """Adds an object at the end of a section (creating the section if need be)."""
        sec = self.sections.get(section)
        if sec is None:
            self.lines += ["", f"[{section}]", ";;" + "  ".join(self.columns(section))]
            self.__init__(self.text())
            sec = self.sections[section]
        end = sec.end
        while end > sec.start + 1 and not self.lines[end - 1].strip():
            end -= 1
        self.lines.insert(end, "")
        obj = Obj(section, str(values.get(self.columns(section)[0]) or "new"), [end])
        self.set_values(obj, values)
        self.__init__(self.text())
        return obj

    def remove(self, obj: Obj) -> None:
        self._replace(obj, [])

    def _replace(self, obj: Obj, new_lines: list[str]) -> None:
        if not obj.lines:
            return
        first = obj.lines[0]
        for i in sorted(obj.lines, reverse=True):
            del self.lines[i]
        for k, ln in enumerate(new_lines):
            self.lines.insert(first + k, ln)
        self.__init__(self.text())


def _tokens(s: str) -> list[str]:
    s = s.split(";", 1)[0] if not s.startswith(";") else s
    return [t.strip('"') if t.startswith('"') else t for t in re.findall(r'"[^"]*"|\S+', s)]
