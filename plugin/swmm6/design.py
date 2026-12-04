"""Automatic calibration and design sizing.

- ``calibrate``: multipliers on a few groups of parameters (subcatchment widths, imperviousness,
  roughness...) searched within bounds by Dynamically Dimensioned Search (Tolson and
  Shoemaker, 2007, Water Resources Research 43, W01413) for the best Nash-Sutcliffe fit of the
  model to observed flows and depths: PCSWMM's SRTC and InfoWater's Calibrator, for SWMM 6.
- ``size_pipes``: circular conduits stepped up through commercial sizes, run after run, until
  none runs fuller than the target or floods the node above it, and none is smaller than a
  conduit flowing into it.
- ``size_pond``: a storage node's area scaled, by bisection, until its peak depth leaves the
  freeboard asked.

Every trial is a copy of the model beside it (``work`` names them: ``.<model>.design-*``, so
files the model names by relative paths still resolve); the model itself changes only when
the result is applied, through the engine's check, with a backup.
"""

from __future__ import annotations

import math
import random
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from . import charts, engine, inptext, sets

US_SIZES_IN = [8, 10, 12, 15, 18, 21, 24, 27, 30, 33, 36, 42, 48, 54, 60, 66, 72, 78, 84, 90, 96, 102, 108, 114, 120, 132, 144]
SI_SIZES_MM = [150, 200, 225, 250, 300, 375, 450, 525, 600, 675, 750, 825, 900, 1050, 1200, 1350, 1500, 1650, 1800, 1950, 2100, 2400, 2700, 3000, 3300, 3600]

Progress = Callable[[str], None]


def _quiet(_: str) -> None:
    pass


def at(work: Path, name: str, ext: str) -> Path:
    """A work file: ``work`` is a path prefix beside the model."""
    return work.with_name(f"{work.name}-{name}{ext}")


def cleanup(work: Path) -> None:
    for f in work.parent.glob(f"{work.name}-*"):
        f.unlink(missing_ok=True)


def run_copy(inp: Path, work: Path, name: str) -> Path:
    """Runs a model copy; its .out (beside it, under the work prefix)."""
    out = at(work, name, ".out")
    with engine.Model.open(inp, at(work, name, ".rpt"), out) as m:
        if m.errors:
            raise ValueError("The engine doesn't accept the trial: " + " | ".join(m.errors[:3]))
        m.run()
        m.finish()
    return out


# ---------------------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------------------


@dataclass
class Param:
    kind: str  # nodes, links, subcatchments, gages
    attribute: str
    low: float
    high: float
    set_name: str = ""
    names: list[str] | None = None

    def label(self) -> str:
        return f"{self.attribute} of {('working set ' + self.set_name) if self.set_name else 'all ' + self.kind}"


@dataclass
class Calibration:
    params: list[Param]
    best: list[float]
    before: float
    after: float
    runs: int
    history: list[tuple[list[float], float]] = field(default_factory=list)
    fits_before: dict[str, dict] = field(default_factory=dict)
    fits_after: dict[str, dict] = field(default_factory=dict)
    best_inp: Path | None = None
    best_out: Path | None = None


def observed_targets(observed: dict[str, list], inp: Path) -> list[tuple[str, str, str, list]]:
    """(kind, element, variable, observations) for each observed series the model has: a
    column named after a link is its flow, after a node its depth; "<name> <variable>" names
    the variable."""
    d = inptext.Doc.read(inp)
    nodes = set(d.node_names())
    links = set(d.links())
    out = []
    for key, obs in observed.items():
        name, _, var = key.replace(":", " ").partition(" ")
        var = var.strip()
        if name in links:
            out.append(("link", name, var or "flow", obs))
        elif name in nodes:
            out.append(("node", name, var or "depth", obs))
    return out


def score(out: Path, targets: list[tuple[str, str, str, list]]) -> tuple[float, dict[str, dict]]:
    """The mean NSE over the targets, and each one's fit."""
    fits: dict[str, dict] = {}
    with engine.results(out) as r:
        times = engine.result_times(r)
        for kind, name, var, obs in targets:
            try:
                sim = np.asarray(engine.series(r, kind, name, var), dtype=float)
            except Exception:  # noqa: BLE001
                continue
            f = charts.fit(times, sim, obs)
            if f:
                fits[f"{name} {var}"] = f
    if not fits:
        raise ValueError("None of the observed series overlaps the simulation in time")
    return float(np.mean([f["NSE"] for f in fits.values()])), fits


def _trial(base: Path, work: Path, name: str, params: list[Param], x: list[float]) -> Path:
    path = at(work, f"{name}", ".inp")
    shutil.copy2(base, path)
    for p, m in zip(params, x, strict=True):
        if abs(m - 1) > 1e-12:
            sets.group_edit(path, p.kind, p.names, p.attribute, "Multiply by", m, backup=False)
    return path


def calibrate(
    base: Path, work: Path, params: list[Param], observed: dict[str, list], budget: int = 40, seed: int = 1, progress: Progress = _quiet
) -> Calibration:
    """Searches the multipliers for the best mean NSE, with Dynamically Dimensioned Search."""
    if not params:
        raise ValueError("Give at least one parameter to calibrate")
    for p in params:
        if not (0 < p.low <= 1 <= p.high):
            raise ValueError(f"{p.label()}: the range of multipliers must include 1 (low ≤ 1 ≤ high, low above 0)")
    targets = observed_targets(observed, base)
    if not targets:
        raise ValueError("None of the observed series is named after a node or link of the model")
    rng = random.Random(seed)
    progress("Running the model as it is")
    before, fits0 = score(run_copy(base, work, "trial-0"), targets)
    best_x = [1.0] * len(params)
    best_f = before
    best_fits = fits0
    history = [(list(best_x), before)]
    best_inp = base
    for i in range(1, budget):
        prob = 1 - math.log(i) / math.log(budget)
        dims = [j for j in range(len(params)) if rng.random() < prob] or [rng.randrange(len(params))]
        x = list(best_x)
        for j in dims:
            p = params[j]
            lo, hi = math.log(p.low), math.log(p.high)
            v = math.log(x[j]) + 0.2 * (hi - lo) * rng.gauss(0, 1)
            if v < lo:
                v = lo + (lo - v)
                v = hi if v > hi else v
            elif v > hi:
                v = hi - (v - hi)
                v = lo if v < lo else v
            x[j] = round(math.exp(v), 4)
        progress(f"Run {i + 1} of {budget}: best NSE {best_f:.3f}")
        try:
            trial = _trial(base, work, f"trial-{i}", params, x)
            f, fits = score(run_copy(trial, work, f"trial-{i}"), targets)
        except Exception:  # noqa: BLE001 - a trial the engine refuses scores nothing
            continue
        history.append((x, f))
        if f > best_f:
            best_x, best_f, best_fits, best_inp = x, f, fits, trial
    cal = Calibration(params, best_x, before, best_f, len(history), history, fits0, best_fits, best_inp)
    cal.best_out = best_inp.with_suffix(".out") if best_inp != base else at(work, "trial-0", ".out")
    return cal


# ---------------------------------------------------------------------------------------
# Pipe sizing
# ---------------------------------------------------------------------------------------


@dataclass
class Sizing:
    changes: dict[str, tuple[float, float]] = field(default_factory=dict)
    runs: int = 0
    still_failing: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    largest: list[str] = field(default_factory=list)
    final_inp: Path | None = None


def sizes(us: bool) -> list[float]:
    return [d / 12 for d in US_SIZES_IN] if us else [d / 1000 for d in SI_SIZES_MM]


def next_size(d: float, us: bool) -> float | None:
    for s in sizes(us):
        if s > d + 1e-6:
            return s
    return None


def size_pipes(
    base: Path, work: Path, names: list[str] | None, us: bool, target: float = 0.8, max_runs: int = 25, no_flooding: bool = True, progress: Progress = _quiet
) -> Sizing:
    """Upsizes circular conduits until their peak depth over full depth is at most ``target``
    and (with ``no_flooding``) the node above none of them floods."""
    trial = at(work, "sizing", ".inp")
    shutil.copy2(base, trial)
    d = inptext.Doc.read(trial)
    conduits = {r[0]: r for r in d.rows("CONDUITS")}
    chosen = [n for n in (names if names is not None else list(conduits)) if n in conduits]
    res = Sizing()
    xs = {r[0]: r for r in d.rows("XSECTIONS")}
    sizable = []
    for n in chosen:
        x = xs.get(n)
        if not x or x[1].upper() != "CIRCULAR":
            res.skipped.append(n)
        else:
            sizable.append(n)
    if not sizable:
        raise ValueError("No circular conduits to size" + (f" ({len(res.skipped)} of another shape)" if res.skipped else ""))
    original = {n: float(xs[n][2]) for n in sizable}
    current = dict(original)
    up_of = {n: [m for m, r in conduits.items() if r[2] == conduits[n][1]] for n in sizable}
    for run in range(1, max_runs + 1):
        progress(f"Run {run}: {sum(1 for n in sizable if current[n] != original[n])} conduits bigger so far")
        out = run_copy(trial, work, "sizing")
        res.runs = run
        failing = _failing(out, sizable, conduits, target, no_flooding)
        if not failing:
            break
        grew = False
        for n in failing:
            nxt = next_size(current[n], us)
            if nxt is None:
                if n not in res.largest:
                    res.largest.append(n)
                continue
            current[n] = nxt
            grew = True
        # Never smaller than a conduit flowing in.
        for _ in range(len(sizable)):
            moved = False
            for n in sizable:
                biggest_in = max((current.get(m, original.get(m, float(xs[m][2]) if m in xs else 0)) for m in up_of[n]), default=0.0)
                if biggest_in > current[n] + 1e-9:
                    current[n] = biggest_in
                    moved = grew = True
            if not moved:
                break
        if not grew:
            break
        _write_sizes(trial, current)
    else:
        failing = _failing(run_copy(trial, work, "sizing"), sizable, conduits, target, no_flooding)
    res.still_failing = failing
    res.changes = {n: (original[n], current[n]) for n in sizable if abs(current[n] - original[n]) > 1e-9}
    res.final_inp = trial
    return res


def _write_sizes(path: Path, sizes_now: dict[str, float]) -> None:
    d = inptext.Doc.read(path)

    def change(r: list[str]) -> list[object] | None:
        if r[0] in sizes_now and len(r) > 2:
            return [r[0], r[1], round(sizes_now[r[0]], 4), *r[3:]]
        return None

    d.edit("XSECTIONS", change)
    d.write(path)


def _failing(out: Path, names: list[str], conduits: dict[str, list[str]], target: float, no_flooding: bool) -> list[str]:
    bad = []
    with engine.results(out) as r:
        cap_names, cap = engine.all_series(r, "link", "capacity")
        col = {n: i for i, n in enumerate(cap_names)}
        flood: dict[str, float] = {}
        if no_flooding:
            nn, fl = engine.all_series(r, "node", "overflow")
            fl = np.nan_to_num(np.asarray(fl, dtype=float))
            flood = {n: float(fl[:, i].max()) for i, n in enumerate(nn)}
    cap = np.nan_to_num(np.asarray(cap, dtype=float))
    for n in names:
        if n not in col:
            continue
        full = float(cap[:, col[n]].max())
        if full > target + 1e-6 or (no_flooding and flood.get(conduits[n][1], 0.0) > 1e-6):
            bad.append(n)
    return bad


# ---------------------------------------------------------------------------------------
# Pond sizing
# ---------------------------------------------------------------------------------------


@dataclass
class PondSizing:
    node: str
    factor: float
    peak_depth: float
    max_depth: float
    runs: int
    met: bool
    final_inp: Path | None = None
    tried: list[tuple[float, float]] = field(default_factory=list)


def scale_storage(path: Path, node: str, factor: float) -> None:
    """Scales a storage node's surface area by ``factor`` in the .inp."""
    d = inptext.Doc.read(path)
    row = d.first("STORAGE", node)
    if row is None:
        raise ValueError(f"{node} isn't a storage node")
    shape = row[4].upper()
    curve = None

    def change(r: list[str]) -> list[object] | None:
        nonlocal curve
        if r[0] != node:
            return None
        r = list(r)
        if shape == "FUNCTIONAL":
            r[5] = f"{float(r[5]) * factor:.6g}"
            if len(r) > 7:
                r[7] = f"{float(r[7]) * factor:.6g}"
        elif shape == "TABULAR":
            curve = r[5]
        else:  # CYLINDRICAL, CONICAL, PARABOLIC, PYRAMIDAL: L and W
            s = math.sqrt(factor)
            r[5] = f"{float(r[5]) * s:.6g}"
            r[6] = f"{float(r[6]) * s:.6g}"
        return r

    d.edit("STORAGE", change)
    if curve is not None:

        def curve_change(r: list[str]) -> list[object] | None:
            if r[0] != curve:
                return None
            r = list(r)
            k = 2 if len(r) > 3 and r[1].upper() == "STORAGE" else 1
            vals = r[k:]
            for i in range(1, len(vals), 2):
                vals[i] = f"{float(vals[i]) * factor:.6g}"
            return [*r[:k], *vals]

        d.edit("CURVES", curve_change)
    d.write(path)


MIN_POND_FACTOR = 0.1


def size_pond(base: Path, work: Path, node: str, freeboard: float, max_runs: int = 14, progress: Progress = _quiet) -> PondSizing:
    """The smallest multiple of a storage node's area (to 2%) whose peak depth leaves
    ``freeboard`` below its full depth."""
    d = inptext.Doc.read(base)
    row = d.first("STORAGE", node)
    if row is None:
        raise ValueError(f"{node} isn't a storage node. Storage nodes: {', '.join(r[0] for r in d.rows('STORAGE')) or 'none'}")
    max_depth = float(row[2])
    allowed = max_depth - freeboard
    if allowed <= 0:
        raise ValueError(f"The freeboard is more than {node}'s depth ({max_depth:g})")

    def peak(f: float) -> float:
        trial = at(work, "pond", ".inp")
        shutil.copy2(base, trial)
        if abs(f - 1) > 1e-12:
            scale_storage(trial, node, f)
        out = run_copy(trial, work, "pond")
        with engine.results(out) as r:
            depth = np.nan_to_num(np.asarray(engine.series(r, "node", node, "depth"), dtype=float))
        return float(depth.max())

    tried = []
    p1 = peak(1.0)
    tried.append((1.0, p1))
    lo, hi = (1.0, None) if p1 > allowed else (None, 1.0)
    f = 1.0
    runs = 1
    # Bracket.
    while runs < max_runs and (lo is None or hi is None):
        if hi is not None and f <= MIN_POND_FACTOR:
            lo = f / 2  # small as it may be, it still meets the freeboard
            break
        f = f * 2 if hi is None else f / 2
        progress(f"Trying {f:g}× the area")
        p = peak(f)
        runs += 1
        tried.append((f, p))
        if p > allowed:
            lo = f
        else:
            hi = f
    if hi is None:
        return PondSizing(node, lo or f, min(p for _, p in tried), max_depth, runs, False, None, tried)
    if lo is None:
        lo = hi / 2
    while runs < max_runs and hi / lo > 1.02:
        mid = math.sqrt(lo * hi)
        progress(f"Trying {mid:.3g}× the area")
        p = peak(mid)
        runs += 1
        tried.append((mid, p))
        if p > allowed:
            lo = mid
        else:
            hi = mid
    final = at(work, "pond-final", ".inp")
    shutil.copy2(base, final)
    if abs(hi - 1) > 1e-12:
        scale_storage(final, node, hi)
    best_peak = min((p for f2, p in tried if abs(f2 - hi) < 1e-9), default=float("nan"))
    return PondSizing(node, hi, best_peak, max_depth, runs, True, final, tried)


def stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def apply_inp(model_inp: Path, trial: Path, backup: Path) -> None:
    """Puts a trial's .inp in place of the model's, after the engine's check."""
    with engine.Model.open(trial) as m:
        if m.errors:
            raise ValueError("The engine doesn't accept it: " + " | ".join(m.errors[:3]))
    shutil.copy2(model_inp, backup)
    shutil.copy2(trial, model_inp)


def describe_params(params: list[Param], x: list[float]) -> list[str]:
    return [f"  {p.label()}: × {m:.3g}" for p, m in zip(params, x, strict=True)]
