"""The one place this plugin touches the OpenSWMM engine.

OpenSWMM 6 is in alpha, so its Python API moves. Everything the plugin needs from it goes
through this module, and as much as possible through the engine's own machine-readable API
catalog (``openswmm.engine.catalog``): which attributes a node, link or subcatchment has,
their units, whether they can be written, and what they were renamed to. So:

- an attribute the engine adds shows up in the plugin's layers without a code change;
- an attribute the engine renames keeps working (the catalog maps old paths to new ones);
- an attribute it removes is reported, not crashed on, and CI's contract check
  (``scripts/check_engine.py``) fails before such a version is released.

The paths in ``CONTRACT`` are what the plugin relies on beyond the catalog's listing. When
an engine update breaks one, this file is the only one to fix.
"""

from __future__ import annotations

import enum
import math
import re
import warnings
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

#: The catalog revision this plugin was written against (openswmm.engine.catalog.revision()).
CATALOG_REVISION = 2

#: Catalog paths the plugin relies on. scripts/check_engine.py checks every one against an
#: engine version before the plugin is released with it.
CONTRACT: tuple[str, ...] = (
    # Lifecycle and model-wide
    "solver.create",
    "solver.set_lenient_open",
    "solver.open",
    "solver.initialize",
    "solver.start",
    "solver.steps",
    "solver.end",
    "solver.report",
    "solver.close",
    "solver.destroy",
    "solver.write",
    "solver.open_errors",
    "solver.open_warnings",
    "solver.set_progress_callback",
    "solver.set_warning_callback",
    "solver.unit_system",
    "solver.flow_units",
    "solver.start_datetime",
    "solver.end_datetime",
    "solver.options",
    # Spatial
    "spatial.crs",
    "spatial.map_units",
    "spatial.map_dimensions",
    "spatial.node_has_coord",
    "spatial.node_coord",
    "spatial.set_node_coord",
    "spatial.link_vertices",
    "spatial.set_link_vertices",
    "spatial.subcatchment_polygon",
    "spatial.set_subcatchment_polygon",
    "spatial.gage_coord",
    "spatial.set_gage_coord",
    # Elements
    "node.id",
    "node.type",
    "link.id",
    "link.type",
    "link.from_node",
    "link.to_node",
    "link.set_nodes",
    "link.xsect",
    "subcatchment.id",
    "subcatchment.outlet",
    "subcatchment.gage",
    "gage.id",
    "nodes.add",
    "links.add",
    # Results
    "statistics.summary_tables",
    "mass_balance.runoff_continuity_error",
    "mass_balance.routing_continuity_error",
    "mass_balance.max_courant",
    "mass_balance.runoff_total",
    "mass_balance.routing_total",
)

#: Element kinds, and the catalog target each one's attributes come from.
KINDS = {
    "node": {"collection": "nodes", "target": "node"},
    "link": {"collection": "links", "target": "link"},
    "subcatchment": {"collection": "subcatchments", "target": "subcatchment"},
    "gage": {"collection": "gages", "target": "gage"},
}

#: Sub-views whose attributes are added to an element's, by element type, with a prefix.
SUBVIEWS = {
    "node": {"OUTFALL": "outfall", "STORAGE": "storage", "DIVIDER": "divider"},
    "link": {"PUMP": "pump", "WEIR": "weir", "ORIFICE": "orifice", "OUTLET": "outlet"},
}

#: Attributes that are simulation state, references or internals, not model input: left out
#: of the layers (results come from the engine's summary tables instead).
NOT_INPUT = {
    "node": {"solver", "index", "depth", "head", "volume", "lateral_inflow", "overflow", "inflow", "losses", "outflow", "virtual_rule_violation", "stats"},
    "link": {
        "solver",
        "index",
        "flow",
        "depth",
        "velocity",
        "capacity",
        "volume",
        "slot_volume",
        "hyd_power",
        "control_setting",
        "target_setting",
        "from_node",
        "to_node",
        "xsect",
        "stats",
        "loss_coeff",
    },
    "subcatchment": {
        "solver",
        "index",
        "runoff",
        "groundwater",
        "rainfall",
        "snow_depth",
        "evap",
        "infil",
        "frozen_ground",
        "gw_params",
        "outlet",
        "gage",
        "stats",
    },
    "gage": {"solver", "index", "rainfall", "rainfall_series"},
    "outfall": {"export_receipt"},
}

#: Cubic feet in a cubic metre.
FT3_PER_M3 = 35.31466672148859

#: Python types the catalog lists that become plain field values.
SCALAR_TYPES = {"float", "int", "bool", "str"}


class EngineUnavailableError(RuntimeError):
    """openswmm can't be imported: the plugin's environment isn't ready."""


def openswmm():
    """The ``openswmm.engine`` module.

    Raises:
        EngineUnavailableError: It isn't installed.
    """
    try:
        import openswmm.engine as engine
    except ImportError as e:  # pragma: no cover - only without the environment
        raise EngineUnavailableError(
            "The OpenSWMM engine isn't installed in this plugin's environment. In RustGIS open Plugins › Plugin Manager and choose Prepare for SWMM 6."
        ) from e
    return engine


def catalog():
    """The engine's API catalog module (``openswmm.engine.catalog``)."""
    from openswmm.engine import catalog as cat

    return cat


def version() -> str:
    """The installed openswmm version."""
    import openswmm

    return getattr(openswmm, "__version__", "unknown")


def value(obj: Any, name: str) -> Any:
    """An attribute that the engine exposes as a property in some versions and a method in
    others (``statistics.summary_tables`` has been both): read it either way."""
    v = getattr(obj, name)
    return v() if callable(v) else v


def plain(v: Any) -> Any:
    """A value as JSON can hold it: enums by name, numpy scalars as numbers, NaN as None."""
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, enum.Enum):
        return v.name
    if isinstance(v, np.bool_):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    return str(v)


_ENUM_NAMES: set[str] = set()


# ---------------------------------------------------------------------------------------
# The contract and the catalog
# ---------------------------------------------------------------------------------------


@dataclass
class ContractReport:
    """What an engine version offers of what the plugin relies on."""

    version: str
    catalog_revision: int
    ok: list[str] = field(default_factory=list)
    renamed: dict[str, str] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)

    @property
    def compatible(self) -> bool:
        """True when every path the plugin uses is there (renamed ones still resolve)."""
        return not self.missing

    def to_dict(self) -> dict:
        return {
            "openswmm": self.version,
            "catalog_revision": self.catalog_revision,
            "compatible": self.compatible,
            "ok": len(self.ok),
            "renamed": self.renamed,
            "missing": self.missing,
        }


def check_contract(paths: Iterable[str] = CONTRACT) -> ContractReport:
    """Checks the paths the plugin relies on against the installed engine's catalog.

    ``solver.*`` paths are checked on the Solver class itself, since the catalog lists the
    solver's own members under the ``solver`` target.

    Returns:
        Which paths resolve, which were renamed (and to what), and which are missing (and why).
    """
    eng = openswmm()
    try:
        cat = catalog()
    except ImportError:
        report = ContractReport(version(), 0)
        report.missing["openswmm.engine.catalog"] = (
            "this engine has no API catalog, which the plugin reads its attributes from (openswmm 6.0.0a4.dev3 and later have it)"
        )
        return report
    report = ContractReport(version(), cat.revision())
    for path in paths:
        try:
            entry = cat.lookup(path)
        except KeyError as e:
            # The catalog may not list a member that the class still has (lifecycle methods
            # of Solver, say): accept it when the class has it.
            target, _, name = path.rpartition(".")
            if target == "solver" and hasattr(eng.Solver, name):
                report.ok.append(path)
            else:
                report.missing[path] = str(e).strip("'\"")
            continue
        if entry["path"] != path:
            report.renamed[path] = entry["path"]
        else:
            report.ok.append(path)
    return report


@dataclass(frozen=True)
class Attribute:
    """An element attribute the catalog lists."""

    name: str  # the field name in the layers
    path: str  # the catalog path (node.invert_elev, link.weir.crest_height)
    attr: str  # the Python attribute on the target object
    sub: str | None  # the sub-view (outfall, weir...) or None
    type: str
    writable: bool
    units: str | None
    doc: str


def attributes(kind: str) -> list[Attribute]:
    """The input attributes of an element kind, from the engine's catalog.

    These are the catalog's scalar properties of the kind's target (and of its type-specific
    sub-views, prefixed: ``outfall_type``, ``weir_crest_height``), less simulation state.

    Args:
        kind: node, link, subcatchment or gage.

    Returns:
        The attributes, in catalog order.
    """
    cat = catalog()
    enums = enum_types()
    out: list[Attribute] = []

    def add(target: str, sub: str | None) -> None:
        skip = NOT_INPUT.get(sub or kind, set())
        for m in cat.members(target):
            if m.get("form") != "property" or m["name"] in skip or m["name"] in ("id",):
                continue
            t = str(m.get("type", ""))
            if t not in SCALAR_TYPES and t not in enums:
                continue
            name = f"{sub}_{m['name']}" if sub else m["name"]
            out.append(Attribute(name, m["path"], m["name"], sub, t, m.get("access") == "rw", m.get("units"), m.get("doc", "")))

    add(KINDS[kind]["target"], None)
    for sub in SUBVIEWS.get(kind, {}).values():
        if f"{kind}.{sub}" in cat.targets():
            add(f"{kind}.{sub}", sub)
    return out


def enum_types() -> set[str]:
    """The names of the engine's enum types (NodeType, XSectShape...)."""
    if not _ENUM_NAMES:
        eng = openswmm()
        for name in dir(eng):
            obj = getattr(eng, name)
            if isinstance(obj, type) and issubclass(obj, enum.Enum):
                _ENUM_NAMES.add(name)
        _ENUM_NAMES.update(t for t in catalog().load().get("enums", {}) if isinstance(t, str))
    return _ENUM_NAMES


def unit_label(units: str | None, unit_system: str, flow_units: Any) -> str:
    """Readable units for a catalog unit kind in this model's unit system."""
    if not units:
        return ""
    try:
        return catalog().unit_label(units, unit_system, flow_units) or ""
    except Exception:  # noqa: BLE001 - a label is a nicety
        return units


def enum_value(type_name: str, text: Any) -> Any:
    """An engine enum member from its name (``"CIRCULAR"`` for XSectShape)."""
    if not isinstance(text, str):
        return text
    enum_type = getattr(openswmm(), type_name, None)
    if enum_type is None:
        return text
    try:
        return enum_type[text.strip().upper()]
    except KeyError as e:
        names = ", ".join(enum_type.__members__)
        raise ValueError(f"'{text}' isn't a {type_name}: use one of {names}") from e


# ---------------------------------------------------------------------------------------
# A model open in the engine
# ---------------------------------------------------------------------------------------


@dataclass
class RunOutcome:
    """What a simulation left behind."""

    steps: int
    seconds: float
    warnings: list[str]
    report_path: str | None
    output_path: str | None


class Model:
    """A SWMM model open in the engine: read it, edit it, run it, write it.

    Use as a context manager so the engine handle is always freed:

        with Model.open("site.inp") as m:
            for node in m.elements("node"):
                ...
    """

    def __init__(self, solver: Any, path: str | None, rpt: str, out: str) -> None:
        self.s = solver
        self.path = path
        self.rpt = rpt
        self.out = out
        self._warnings: list[str] = []

    # ---- lifecycle

    @classmethod
    def open(cls, path: str | Path, rpt: str | Path = "", out: str | Path = "") -> Model:
        """Opens a .inp file leniently, so a model with errors can still be read and fixed.

        Args:
            path: The .inp file.
            rpt: Where the report goes when run ("" for none).
            out: Where the binary results go when run ("" for none).

        Raises:
            FileNotFoundError: There is no such file.
            ValueError: The engine can't read it at all.
        """
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"No SWMM model at {path}")
        eng = openswmm()
        s = eng.Solver(str(path), str(rpt), str(out))
        s.create()
        if hasattr(s, "set_lenient_open"):
            s.set_lenient_open(True)
        try:
            s.open()
        except eng.EngineError as e:
            s.destroy()
            raise ValueError(f"The engine couldn't read {path.name}: {_message(e)}") from e
        return cls(s, str(path), str(rpt), str(out))

    def close(self) -> None:
        """Frees the engine handle."""
        if self.s is not None:
            try:
                self.s.destroy()
            finally:
                self.s = None

    def __enter__(self) -> Model:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ---- what it is

    @property
    def errors(self) -> list[str]:
        """Input errors the engine found when it read the model."""
        return [e.strip() for e in (getattr(self.s, "open_errors", None) or [])]

    @property
    def input_warnings(self) -> list[str]:
        """Input warnings the engine found when it read the model."""
        return [w.strip() for w in (getattr(self.s, "open_warnings", None) or [])]

    @property
    def unit_system(self) -> str:
        return str(value(self.s, "unit_system"))

    @property
    def flow_units(self) -> Any:
        return value(self.s, "flow_units")

    @property
    def flow_units_name(self) -> str:
        fu = self.flow_units
        return getattr(fu, "name", str(fu))

    @property
    def crs(self) -> str:
        """The model's CRS ([OPTIONS] CRS), or "" when it has none."""
        try:
            return str(self.s.spatial.crs or "").strip()
        except Exception:  # noqa: BLE001 - CRSError: no CRS
            return ""

    @property
    def map_units(self) -> str:
        try:
            return str(value(self.s.spatial, "map_units") or "").upper()
        except Exception:  # noqa: BLE001
            return ""

    @property
    def map_dimensions(self) -> tuple[float, float, float, float] | None:
        try:
            d = tuple(float(x) for x in value(self.s.spatial, "map_dimensions"))
        except Exception:  # noqa: BLE001
            return None
        return d if len(d) == 4 and d[2] > d[0] and d[3] > d[1] else None

    @property
    def start(self) -> datetime | None:
        try:
            return value(self.s, "start_datetime")
        except Exception:  # noqa: BLE001
            return None

    @property
    def end(self) -> datetime | None:
        try:
            return value(self.s, "end_datetime")
        except Exception:  # noqa: BLE001
            return None

    def options(self) -> dict[str, str]:
        """The model's [OPTIONS], as the engine reads them."""
        try:
            return {str(k): str(v) for k, v in dict(self.s.options).items()}
        except Exception:  # noqa: BLE001
            return {}

    def count(self, kind: str) -> int:
        return len(getattr(self.s, KINDS[kind]["collection"]))

    def elements(self, kind: str) -> Iterable[Any]:
        return iter(getattr(self.s, KINDS[kind]["collection"]))

    def element(self, kind: str, key: int | str) -> Any:
        return getattr(self.s, KINDS[kind]["collection"])[key]

    def has(self, kind: str, name: str) -> bool:
        try:
            return name in getattr(self.s, KINDS[kind]["collection"])
        except Exception:  # noqa: BLE001
            return False

    def type_name(self, element: Any) -> str:
        t = getattr(element, "type", None)
        return getattr(t, "name", str(t)) if t is not None else ""

    def read(self, element: Any, attrs: list[Attribute]) -> dict[str, Any]:
        """An element's attribute values; attributes its type doesn't have are left out."""
        kind_type = self.type_name(element)
        out: dict[str, Any] = {}
        subs = {sub: t for t, sub in SUBVIEWS.get(_kind_of(element), {}).items()}
        for a in attrs:
            if a.sub and subs.get(a.sub) != kind_type:
                continue
            try:
                obj = getattr(element, a.sub) if a.sub else element
                out[a.name] = plain(getattr(obj, a.attr))
            except Exception:  # noqa: BLE001 - not set for this element; leave it out
                continue
        return out

    def write_attr(self, element: Any, a: Attribute, v: Any) -> None:
        """Sets an element attribute from a field value."""
        obj = getattr(element, a.sub) if a.sub else element
        if a.type in enum_types():
            v = enum_value(a.type, v)
        elif a.type == "float":
            v = float(v)
        elif a.type == "int":
            v = int(v)
        elif a.type == "bool":
            v = v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "y")
        else:
            v = "" if v is None else str(v)
        setattr(obj, a.attr, v)

    # ---- geometry, in model coordinates

    def node_xy(self, key: int | str) -> tuple[float, float] | None:
        sp = self.s.spatial
        try:
            if hasattr(sp, "node_has_coord") and not sp.node_has_coord(key):
                return None
            x, y = sp.node_coord(key)
        except Exception:  # noqa: BLE001
            return None
        return (float(x), float(y)) if _finite(x, y) else None

    def link_line(self, link: Any) -> list[tuple[float, float]] | None:
        """A link's line: its from node, its vertices, its to node."""
        a = self.node_xy(link.from_node.index)
        b = self.node_xy(link.to_node.index)
        if a is None or b is None:
            return None
        try:
            verts = [tuple(map(float, v)) for v in np.asarray(self.s.spatial.link_vertices(link.index)).reshape(-1, 2)]
        except Exception:  # noqa: BLE001
            verts = []
        # Engine versions differ on whether the polyline includes the end nodes: accept both.
        if verts and _close(verts[0], a):
            verts = verts[1:]
        if verts and _close(verts[-1], b):
            verts = verts[:-1]
        return [a, *verts, b]

    def subcatchment_ring(self, sub: Any) -> list[tuple[float, float]] | None:
        try:
            ring = [tuple(map(float, v)) for v in np.asarray(self.s.spatial.subcatchment_polygon(sub.index)).reshape(-1, 2)]
        except Exception:  # noqa: BLE001
            return None
        ring = [p for p in ring if _finite(*p)]
        if len(ring) < 3:
            return None
        if ring[0] != ring[-1]:
            ring.append(ring[0])
        return ring if len(ring) >= 4 else None

    def gage_xy(self, gage: Any) -> tuple[float, float] | None:
        try:
            x, y = self.s.spatial.gage_coord(gage.index)
        except Exception:  # noqa: BLE001
            return None
        return (float(x), float(y)) if _finite(x, y) and (x, y) != (0.0, 0.0) else None

    def set_node_xy(self, key: int | str, x: float, y: float) -> None:
        self.s.spatial.set_node_coord(key, float(x), float(y))

    def set_link_vertices(self, key: int | str, vertices: list[tuple[float, float]]) -> None:
        self.s.spatial.set_link_vertices(key, np.asarray(vertices, dtype=float).reshape(-1, 2))

    def set_subcatchment_ring(self, key: int | str, ring: list[tuple[float, float]]) -> None:
        self.s.spatial.set_subcatchment_polygon(key, np.asarray(ring, dtype=float).reshape(-1, 2))

    def set_gage_xy(self, key: int | str, x: float, y: float) -> None:
        self.s.spatial.set_gage_coord(key, float(x), float(y))

    def outlet_of(self, sub: Any) -> tuple[str, str] | None:
        """A subcatchment's outlet: ("node" | "subcatchment", its name)."""
        try:
            o = sub.outlet
        except Exception:  # noqa: BLE001
            return None
        if o is None:
            return None
        return (_kind_of(o), o.id)

    def xsect(self, link: Any) -> dict[str, Any]:
        """A link's cross-section as fields: xsect_shape and its geometry."""
        try:
            x = link.xsect
            shape, g1, g2, g3, g4 = x.as_tuple() if hasattr(x, "as_tuple") else tuple(x)
        except Exception:  # noqa: BLE001
            return {}
        out = {"xsect_shape": plain(shape), "xsect_geom1": plain(g1), "xsect_geom2": plain(g2), "xsect_geom3": plain(g3), "xsect_geom4": plain(g4)}
        return out

    def set_xsect(self, link: Any, shape: Any, g1: Any, g2: Any, g3: Any, g4: Any) -> None:
        link.xsect = (enum_value("XSectShape", shape), float(g1 or 0), float(g2 or 0), float(g3 or 0), float(g4 or 0))

    # ---- editing structure

    def add_node(self, name: str, type_name: str) -> Any:
        return self.s.nodes.add(name, enum_value("NodeType", type_name or "JUNCTION"))

    def add_link(self, name: str, type_name: str, from_node: str, to_node: str) -> Any:
        link = self.s.links.add(name, enum_value("LinkType", type_name or "CONDUIT"))
        link.set_nodes(from_node, to_node)
        return link

    def write(self, path: str | Path) -> None:
        """Writes the model, with any edits, to a .inp file.

        The engine writes numbers with 17 significant digits, which shows the noise of its
        unit conversions (52.000000000000007); they're rounded to 12 here.
        """
        self.s.write(str(path))
        tidy_numbers(Path(path))

    def reload(self) -> None:
        """Writes the model with its edits and opens that afresh, ready to run.

        Edits made on an open model don't all reach the simulation: the engine doesn't
        recompute a conduit's full-flow geometry when its cross-section changes (openswmm
        6.0.0a4; see docs/UPSTREAM-NOTES.md). Re-reading the written model applies every edit
        as the engine would from a file. tests/test_roundtrip.py checks that an edited run
        matches a saved-and-reopened one, so the day the engine recomputes, this can go.
        """
        import tempfile

        with tempfile.TemporaryDirectory(prefix="swmm6-") as tmp:
            edited = Path(tmp) / "edited.inp"
            self.write(edited)
            self.s.destroy()
            eng = openswmm()
            s = eng.Solver(str(edited), self.rpt, self.out)
            s.create()
            if hasattr(s, "set_lenient_open"):
                s.set_lenient_open(True)
            try:
                s.open()
            except eng.EngineError as e:
                s.destroy()
                self.s = None
                raise ValueError(f"The edited model can't be read: {_message(e)}") from e
            self.s = s

    # ---- running

    def run(self, progress: Callable[[float], None] | None = None, cancelled: Callable[[], bool] | None = None) -> RunOutcome:
        """Runs the simulation to its end.

        Args:
            progress: Called with the fraction done, 0 to 1.
            cancelled: Polled between steps; True stops the run.

        Returns:
            How it went.
        """
        eng = openswmm()
        s = self.s
        warns: list[str] = []
        if hasattr(s, "set_warning_callback"):
            s.set_warning_callback(lambda code, msg: warns.append(str(msg).strip()))
        if progress and hasattr(s, "set_progress_callback"):
            s.set_progress_callback(lambda frac: progress(float(frac)))
        t0 = datetime.now()
        steps = 0
        try:
            s.initialize()
            s.start(bool(self.out))
            for _ in s.steps():
                steps += 1
                if cancelled and steps % 500 == 0 and cancelled():
                    break
            s.end()
        except eng.EngineError as e:
            raise RuntimeError(f"The simulation stopped: {_message(e)}") from e
        finally:
            if hasattr(s, "set_progress_callback"):
                s.set_progress_callback(None)
        seconds = (datetime.now() - t0).total_seconds()
        self._warnings = warns
        return RunOutcome(steps, seconds, warns, self.rpt or None, self.out or None)

    def finish(self) -> None:
        """Writes the report and closes the results file of a run (after reading what's
        wanted from the engine: results can't be read once it's closed)."""
        eng = openswmm()
        if self.s is None:
            return
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                self.s.report()
            except eng.EngineError:
                pass
            try:
                self.s.close()
            except eng.EngineError:
                pass

    # ---- results

    def summary_tables(self) -> list[Any]:
        """The engine's report summary tables (Node Depth Summary, Link Flow Summary...)."""
        return list(value(self.s.statistics, "summary_tables"))

    def mass_balance(self) -> dict[str, Any]:
        """Continuity errors (%), the largest Courant number and the runoff and routing totals."""
        eng = openswmm()
        mb = self.s.mass_balance
        out: dict[str, Any] = {}
        for name, label in (("runoff_continuity_error", "Runoff continuity error"), ("routing_continuity_error", "Flow routing continuity error")):
            try:
                out[label] = 100.0 * float(value(mb, name))
            except Exception:  # noqa: BLE001
                pass
        try:
            out["Largest Courant number"] = float(value(mb, "max_courant"))
        except Exception:  # noqa: BLE001
            pass
        # The runoff and routing totals come in the engine's internal units, cubic feet, in
        # either unit system (the catalog gives them no units; checked against the report for
        # openswmm 6.0.0a4). tests/test_results.py checks this against the per-element
        # statistics, which are in the model's units, so a change upstream is caught.
        scale = 1.0 if self.unit_system == "US" else FT3_PER_M3
        for enum_name, method, group in (("RunoffTotal", "runoff_total", "Runoff"), ("RoutingTotal", "routing_total", "Routing")):
            enum_type = getattr(eng, enum_name, None)
            if enum_type is None:
                continue
            for member in enum_type:
                try:
                    out[f"{group} {member.name.lower().replace('_', ' ')}"] = float(getattr(mb, method)(member)) / scale
                except Exception:  # noqa: BLE001
                    continue
        return out


_LONG_FLOAT = re.compile(r"(?<![\w.])-?\d+\.\d{10,}(?:[eE][-+]?\d+)?(?![\w.])")


def tidy_numbers(path: Path) -> None:
    """Rounds over-long decimals in a .inp's data lines to 12 significant digits."""
    lines = path.read_text(encoding="utf-8", errors="surrogateescape").splitlines(keepends=True)
    section = ""
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("["):
            section = s.upper()
            continue
        if not s or s.startswith(";") or section == "[TITLE]":
            continue
        lines[i] = _LONG_FLOAT.sub(lambda m: format(float(m.group(0)), ".12g"), line)
    path.write_text("".join(lines), encoding="utf-8", errors="surrogateescape")


def _kind_of(obj: Any) -> str:
    name = type(obj).__name__.lower()
    if "subcatch" in name:
        return "subcatchment"
    if "node" in name:
        return "node"
    if "link" in name:
        return "link"
    if "gage" in name:
        return "gage"
    return name


def _close(p: tuple[float, float], q: tuple[float, float]) -> bool:
    return abs(p[0] - q[0]) <= 1e-6 * max(1.0, abs(q[0])) and abs(p[1] - q[1]) <= 1e-6 * max(1.0, abs(q[1]))


def _finite(*xs: Any) -> bool:
    try:
        return all(math.isfinite(float(x)) for x in xs)
    except (TypeError, ValueError):
        return False


def _message(e: Exception) -> str:
    return (getattr(e, "message", None) or str(e)).strip()


# ---------------------------------------------------------------------------------------
# Saved results (.out)
# ---------------------------------------------------------------------------------------


@contextmanager
def results(out_path: str | Path):
    """The engine's named results reader over a .out file.

    Yields an object with ``times``, ``nodes``, ``links``, ``subcatchments`` and ``system``
    collections; each element has ``variables`` (name -> series with ``read()``).
    """
    eng = openswmm()
    path = Path(out_path)
    if not path.is_file():
        raise FileNotFoundError(f"No SWMM results at {path}")
    r = eng.Results.open(str(path)) if hasattr(eng, "Results") else _results_module().Results.open(str(path))
    try:
        yield r
    finally:
        r.close()


def _results_module():
    from openswmm.engine import _results

    return _results


def result_times(r: Any) -> list[datetime]:
    """The reporting times of a results file, as datetimes."""
    times = value(r, "times")
    return [_as_datetime(t) for t in np.asarray(times)]


def _as_datetime(t: Any) -> datetime:
    if isinstance(t, datetime):
        return t
    if isinstance(t, np.datetime64):
        return datetime.fromisoformat(str(t.astype("datetime64[s]")))
    return datetime.fromisoformat(str(t))


def series_variables(r: Any, kind: str) -> list[str]:
    """The variables a results file has for an element kind (node, link, subcatchment, system)."""
    coll = _collection(r, kind)
    if kind == "system":
        return list(coll.variables)
    for name in coll:
        return list(coll[name].variables)
    return []


def series(r: Any, kind: str, name: str | None, variable: str) -> np.ndarray:
    """One element's (or the system's) series of a variable, one value per reporting time."""
    coll = _collection(r, kind)
    obj = coll if kind == "system" else coll[name]
    field_ = obj.variables[variable]
    return np.asarray(field_.read(), dtype=float).reshape(-1)


def all_series(r: Any, kind: str, variable: str) -> tuple[list[str], np.ndarray]:
    """A variable for every element of a kind: (names, array of shape (times, elements))."""
    coll = _collection(r, kind)
    names = list(coll)
    field_ = getattr(coll, variable)
    return names, np.asarray(field_.read(), dtype=float).reshape(-1, len(names))


def _collection(r: Any, kind: str) -> Any:
    return getattr(r, {"node": "nodes", "link": "links", "subcatchment": "subcatchments", "system": "system"}[kind])


def days_to_datetime(start: datetime | None, days: float) -> str | None:
    """A time given as days since the start of the simulation, as text."""
    if start is None or days is None or not _finite(days):
        return None
    return (start + timedelta(days=float(days))).strftime("%Y-%m-%d %H:%M")
