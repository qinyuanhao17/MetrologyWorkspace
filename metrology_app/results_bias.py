"""Results vs reference analysis: bias, inner/all ranges and per-zone SINDEX limits.

Pure logic behind the SPM Toolbox *Results* tab.  The UI in
:mod:`metrology_app.results_zone_page` only reads files and draws what these
functions decide, so the zone maths can be tested without Qt.

Terminology used here:

* ``REF`` value  – the measured/model-input parameter value (first block of the
  results file, mirrored in the archive REF export);
* ``model`` value – the model output for the same parameter (last columns);
* ``bias``        – ``model - REF``;
* ``SINDEX``/``CINDEX`` – the similarity column used as the Y axis.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .archive_link import IDENTITY_LOOKUP, NON_PARAMETER_NAMES

INNER_FRACTION = 0.15
ALL_FRACTION = 0.005
SIGMA_FRACTION = 0.005
SIMILARITY_HINTS = ("sindex", "sindx", "cindex", "cidenx", "similarity")
ZONE_COUNT = 3
ZONE_LABELS = (
    "Zone 0",
    "Zone 1",
    "Zone 2",
)


@dataclass(frozen=True, slots=True)
class ZoneRules:
    """Configurable percentile cuts for the Results range system.

    ``inner_fraction`` and ``all_fraction`` are the tail fractions used for
    the inner and all A/B cuts.  ``sigma_fraction`` is shared by both range
    systems: sigma is always measured on the central
    ``sigma_fraction .. 1 - sigma_fraction`` part of the reference values.
    """

    inner_fraction: float = INNER_FRACTION
    all_fraction: float = ALL_FRACTION
    sigma_fraction: float = SIGMA_FRACTION
    keep_endpoints: bool = True

    def normalised(self) -> "ZoneRules":
        inner = min(max(float(self.inner_fraction), 0.0), 0.499)
        every = min(max(float(self.all_fraction), 0.0), 0.499)
        sigma = min(max(float(self.sigma_fraction), 0.0), 0.499)
        return ZoneRules(inner, every, sigma, bool(self.keep_endpoints))


def compact(text: object) -> str:
    """Casefold and drop every separator so headers can be compared safely."""
    return "".join(ch for ch in str(text or "").casefold() if ch.isalnum())


_RESULT_METADATA = {"gof", "ngof", "mse", "rmse", "r2", "fittime", "regiter",
                    "reftype", "logicalid", "seqinfo", "cursmefilepath", "qualityscore"}


def _results_headers(raw):
    """Keep original duplicate roles separate from literal headers like P.1."""
    if len(raw) < 2:
        raise ValueError("Results need a header and at least one data row.")
    headers = [str(v).strip() for v in raw.iloc[0]]
    reserved = set(headers)
    columns = []
    pairs = {}
    for index, name in enumerate(headers):
        column = name or f"Unnamed: {index}"
        if column in columns:
            suffix = 1
            while f"{column}.{suffix}" in reserved or f"{column}.{suffix}" in columns:
                suffix += 1
            column = f"{column}.{suffix}"
            if (name and compact(name) not in IDENTITY_LOOKUP
                    and compact(name) not in NON_PARAMETER_NAMES
                    and compact(name) not in _RESULT_METADATA
                    and not any(compact(name).rstrip("0123456789") == hint
                                for hint in SIMILARITY_HINTS)):
                if name in pairs:
                    raise ValueError(f"More than two Results columns named {name}.")
                pairs[name] = column
        columns.append(column)
    frame = raw.iloc[1:].reset_index(drop=True)
    frame.columns = columns
    frame.attrs["original_headers"] = tuple(headers)
    frame.attrs["embedded_pairs"] = {name: pairs[name] for name in columns if name in pairs}
    return frame


def read_results_table(path: str | "Path") -> pd.DataFrame:
    """Read a results workbook (.csv/.txt/.xlsx) with the usual encodings."""
    from pathlib import Path

    source = Path(path)
    suffix = source.suffix.lower()
    if suffix in (".xlsx", ".xlsm", ".xls"):
        return _results_headers(pd.read_excel(source, sheet_name=0, header=None,
                                               dtype=object, keep_default_na=False))
    raw = source.read_bytes()
    for codec in (("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else None),
                  "utf-8-sig", "gb18030"):
        if codec is None:
            continue
        try:
            text = raw.decode(codec)
        except UnicodeDecodeError:
            continue
        try:
            raw_frame = pd.read_csv(pd.io.common.StringIO(text), sep=None, engine="python",
                                    header=None, dtype=str, keep_default_na=False)
        except Exception:  # noqa: BLE001 - fall through to the next encoding
            continue
        return _results_headers(raw_frame)
    raise ValueError(f"Cannot decode the results file: {source}")


def numeric_share(series) -> float:
    """Fraction of filled cells that parse as numbers (used to spot REF columns)."""
    values = pd.to_numeric(series, errors="coerce")
    filled = series.notna() & series.astype(str).str.strip().ne("")
    if not filled.any():
        return 0.0
    return float(values[filled].notna().mean())


def numeric_column(frame: pd.DataFrame, column: str | None) -> np.ndarray:
    """One numeric array with NaN for missing/unparseable cells."""
    if column is None or column not in frame.columns:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[column], errors="coerce").to_numpy(float)


@dataclass(frozen=True, slots=True)
class ColumnPlan:
    """Which results column carries the REF value and the model output."""

    parameters: tuple[str, ...]
    ref_columns: tuple[str | None, ...]
    model_columns: tuple[str, ...]
    similarity_columns: tuple[str, ...]
    extras: tuple[str, ...]
    matched_by_name: tuple[bool, ...] = ()

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(name for name, column in zip(self.parameters, self.ref_columns)
                     if column is None)

    @property
    def positional(self) -> tuple[str, ...]:
        """Parameters whose REF column came from the positional block, not its name."""
        return tuple(name for name, by_name in zip(self.parameters, self.matched_by_name)
                     if not by_name)


def results_plan(frame, parameters=(), *, embedded=True):
    """Use actual duplicate headings for Archive, named model outputs for external REF."""
    duplicates = frame.attrs.get("embedded_pairs", {})
    pairs = duplicates if embedded else {}
    names = tuple(pairs or parameters)
    columns = list(frame.columns)
    models = []
    for name in names:
        if pairs:
            models.append(pairs[name])
            continue
        key = compact(name)
        outputs = [col for col in columns if compact(col) in
                   (key + "model", "model" + key, "模型" + key)]
        if not outputs:
            outputs = [col for col in columns if compact(col) == key and col not in duplicates]
        models.append(outputs[0] if len(outputs) == 1 else "")
    extras = tuple(c for c in columns if c not in models and c not in pairs)
    return ColumnPlan(names, names, tuple(models),
                      tuple(c for c in extras if compact(c) in SIMILARITY_HINTS),
                      extras, (True,) * len(names))


def plan_columns(frame: pd.DataFrame, parameters) -> ColumnPlan:
    """Map REF parameters onto the 'REF block then model block' layout.

    The results file carries more than ``2N`` columns: the REF values come
    first (they repeat what the REF export holds) and the last ``N`` columns
    are the model outputs.  Names are matched when possible; otherwise the
    block just before the model columns is used positionally.
    """
    parameters = tuple(str(name) for name in parameters)
    columns = [str(column) for column in frame.columns]
    count = len(parameters)
    if not count:
        raise ValueError("The REF file has no parameter columns")
    if len(columns) < count:
        raise ValueError(
            f"The results file has {len(columns)} columns, fewer than the "
            f"{count} REF parameters."
        )
    model_block = columns[-count:]
    lookup: dict[str, str] = {}
    for column in columns:
        lookup.setdefault(compact(column), column)
    refs = []
    by_name = []
    unresolved = []
    for index, name in enumerate(parameters):
        candidate = lookup.get(compact(name))
        if candidate in model_block:
            candidate = None
        refs.append(candidate)
        by_name.append(candidate is not None)
        if candidate is None:
            unresolved.append(index)
    # Name matching failed: fall back to the first numeric columns that are
    # neither model outputs nor similarity columns (the REF block normally
    # opens the table, before the similarity/extras block).
    if unresolved:
        hints = [column for column in columns if any(
            hint in compact(column) for hint in SIMILARITY_HINTS)]
        pool = [
            column for column in columns
            if column not in model_block and column not in hints
            and column not in refs
            and compact(column) not in IDENTITY_LOOKUP
            and compact(column) not in NON_PARAMETER_NAMES
            and numeric_share(frame[column]) >= 0.6
        ]
        for slot, index in enumerate(unresolved):
            if slot < len(pool):
                refs[index] = pool[slot]
    used = set(refs) | set(model_block)
    similarities = tuple(
        column for column in columns
        if column not in used and any(hint in compact(column)
                                      for hint in SIMILARITY_HINTS)
    )
    extras = tuple(column for column in columns if column not in used)
    return ColumnPlan(
        parameters=parameters,
        ref_columns=tuple(refs),
        model_columns=tuple(model_block),
        similarity_columns=similarities,
        extras=extras,
        matched_by_name=tuple(by_name),
    )


@dataclass(frozen=True, slots=True)
class Bounds:
    """A / B cuts, the shared sigma, and the sigma-trim diagnostics."""

    lower: float
    upper: float
    sigma: float
    middle_count: int
    sigma_lower: float = float("nan")
    sigma_upper: float = float("nan")
    sigma_count: int = 0
    removed_count: int = 0
    removed_below_mean: int = 0
    removed_above_mean: int = 0
    removed_below_near: float = float("nan")
    removed_below_far: float = float("nan")
    removed_above_near: float = float("nan")
    removed_above_far: float = float("nan")
    keep_endpoints: bool = True


# Historical name kept so older imports keep working.
InnerBounds = Bounds


def _distance_extent(values, mean: float) -> tuple[int, float, float]:
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return 0, float("nan"), float("nan")
    distances = np.abs(values - mean)
    return int(values.size), float(np.min(distances)), float(np.max(distances))


def _bounds(values, fraction: float, sigma_fraction: float = SIGMA_FRACTION,
            keep_endpoints: bool = True) -> Bounds:
    """A/B percentile cuts and sigma from the shared central sigma fraction.

    The A/B cuts decide Zone0.  Sigma is deliberately independent of A/B: it
    always comes from the configured central part (default 0.5%..99.5%), so
    inner and all use the same sigma definition.
    """
    array = np.asarray(values, dtype=float)
    array = array[np.isfinite(array)]
    if array.size == 0:
        raise ValueError("No finite value to analyse")
    fraction = min(max(float(fraction), 0.0), 0.499)
    sigma_fraction = min(max(float(sigma_fraction), 0.0), 0.499)
    lower = float(np.percentile(array, 100 * fraction))
    upper = float(np.percentile(array, 100 * (1.0 - fraction)))
    sigma_lower = float(np.percentile(array, 100 * sigma_fraction))
    sigma_upper = float(np.percentile(array, 100 * (1.0 - sigma_fraction)))
    sigma_middle = array[(array >= sigma_lower) & (array <= sigma_upper)]
    sigma = float(np.std(sigma_middle, ddof=1)) if sigma_middle.size > 1 else 0.0
    if keep_endpoints:
        middle = array[(array >= lower) & (array <= upper)]
    else:
        middle = array[(array > lower) & (array < upper)]
    mean = float(np.mean(array))
    removed = array[(array < sigma_lower) | (array > sigma_upper)]
    below = removed[removed < mean]
    above = removed[removed >= mean]
    below_count, below_near, below_far = _distance_extent(below, mean)
    above_count, above_near, above_far = _distance_extent(above, mean)
    return Bounds(
        lower=lower, upper=upper, sigma=sigma,
        middle_count=int(middle.size),
        sigma_lower=sigma_lower, sigma_upper=sigma_upper,
        sigma_count=int(sigma_middle.size),
        removed_count=int(removed.size),
        removed_below_mean=below_count,
        removed_above_mean=above_count,
        removed_below_near=below_near,
        removed_below_far=below_far,
        removed_above_near=above_near,
        removed_above_far=above_far,
        keep_endpoints=bool(keep_endpoints),
    )


def inner_bounds(values, fraction: float = INNER_FRACTION,
                 sigma_fraction: float = SIGMA_FRACTION,
                 keep_endpoints: bool = True) -> Bounds:
    """Inner A/B cut points, with sigma from the shared central fraction."""
    return _bounds(values, fraction, sigma_fraction, keep_endpoints)


def all_bounds(values, fraction: float = ALL_FRACTION,
               sigma_fraction: float = SIGMA_FRACTION,
               keep_endpoints: bool = True) -> Bounds:
    """All-data A/B cut points, with sigma from the shared central fraction."""
    return _bounds(values, fraction, sigma_fraction, keep_endpoints)


def range_bounds(values, mode: str, rules: ZoneRules | None = None) -> Bounds:
    """Return the inner or all bounds for one explicit rule set."""
    active = (rules or ZoneRules()).normalised()
    fraction = active.inner_fraction if str(mode).lower() != "all" else active.all_fraction
    return _bounds(values, fraction, active.sigma_fraction, active.keep_endpoints)


def zone_of(value: float, bounds: Bounds) -> int:
    """Zone 0..2 for a value; -1 outside 2 sigma, on an excluded edge, or NaN."""
    if not np.isfinite(value):
        return -1
    lower, upper, sigma = bounds.lower, bounds.upper, bounds.sigma
    if bounds.keep_endpoints:
        inside = lower <= value <= upper
    else:
        inside = lower < value < upper
        if value == lower or value == upper:
            return -1
    if inside:
        return 0
    if sigma <= 0:
        return -1
    gap = lower - value if value < lower else value - upper
    if gap > 2 * sigma:
        return -1
    if gap > sigma:
        return 2
    return 1


def zone_points(values, bounds: Bounds) -> np.ndarray:
    """Zone index per value (vector version of :func:`zone_of`)."""
    values = np.asarray(values, dtype=float)
    zones = np.full(values.shape, -1, dtype=int)
    finite = np.isfinite(values)
    if bounds.keep_endpoints:
        middle = finite & (values >= bounds.lower) & (values <= bounds.upper)
    else:
        middle = finite & (values > bounds.lower) & (values < bounds.upper)
    if bounds.sigma <= 0:
        zones[middle] = 0
        return zones
    zones[middle] = 0
    below = finite & (values < bounds.lower)
    above = finite & (values > bounds.upper)
    gaps = np.where(below, bounds.lower - values, values - bounds.upper)
    for mask in (below, above):
        zones[mask & (gaps <= bounds.sigma)] = 1
        zones[mask & (gaps > bounds.sigma) & (gaps <= 2 * bounds.sigma)] = 2
    return zones


def six_limits(bounds: Bounds) -> tuple[float, float, float, float, float, float]:
    """Zone2 down, zone1 down, zone0 down, zone0 up, zone1 up, zone2 up."""
    return (
        bounds.lower - 2 * bounds.sigma,
        bounds.lower - bounds.sigma,
        bounds.lower,
        bounds.upper,
        bounds.upper + bounds.sigma,
        bounds.upper + 2 * bounds.sigma,
    )


@dataclass(frozen=True, slots=True)
class ZoneStat:
    """How many samples sit in a zone and which SINDEX limit they imply."""

    zone: int
    count: int
    flagged: int
    threshold: float | None
    flagged_ratio: float = 0.0
    blocked: int = 0
    blocked_ratio: float = 0.0
    fallback: int = 0


@dataclass(frozen=True, slots=True)
class RangeAnalysis:
    """One range system (inner or all): bounds, zones and zone limits."""

    bounds: Bounds
    zones: np.ndarray
    stats: tuple[ZoneStat, ...]
    # These points stay in their zone and on the plots, but are excluded from
    # the SINDEX threshold and blocked calculations.
    fallback_mask: np.ndarray | None = None


@dataclass(slots=True)
class ParameterAnalysis:
    """Everything the Results tab needs for one parameter."""

    parameter: str
    spec: float
    ref: np.ndarray
    model: np.ndarray
    bias: np.ndarray
    sindex: np.ndarray
    inner: RangeAnalysis
    all: RangeAnalysis
    calibration: LinearFit | None = None
    absolute: bool = False

    def range(self, mode: str) -> RangeAnalysis:
        return self.all if str(mode).strip().lower() == "all" else self.inner

    def zone_mask(self, mode: str, zone: int) -> np.ndarray:
        return self.range(mode).zones == zone

    def sample_count(self, mode: str = "inner") -> int:
        valid = self.range(mode).zones >= 0
        return int(np.sum(valid))

    def flagged_total(self, mode: str = "inner") -> int:
        valid = self.range(mode).zones >= 0
        return int(np.sum(valid & (np.abs(self.bias) > self.spec)))


def _range_analysis(ref: np.ndarray, bias: np.ndarray, sindex: np.ndarray,
                    valid: np.ndarray, spec: float, bounds: Bounds,
                    fallback: int | tuple[int, int, int] = 0) -> RangeAnalysis:
    zones = np.where(valid, zone_points(np.where(valid, ref, np.nan), bounds), -1)
    counts = fallback if isinstance(fallback, tuple) else (fallback,) * ZONE_COUNT
    fallback_mask = np.zeros(ref.shape, dtype=bool)
    stats = []
    for zone in range(ZONE_COUNT):
        mask = valid & (zones == zone)
        count = int(np.sum(mask))
        flagged_mask = mask & (np.abs(bias) > float(spec))
        flagged = int(np.sum(flagged_mask))
        flagged_ratio = float(flagged / count) if count else 0.0

        # Within each parameter/zone, retreat the N highest-SINDEX failures.
        # Stable sorting makes ties deterministic: exactly N rows are retreated,
        # rather than every row sharing the cutoff value.
        flagged_indices = np.flatnonzero(flagged_mask & np.isfinite(sindex))
        order = np.argsort(-sindex[flagged_indices], kind="stable")
        retreat_indices = flagged_indices[order[:max(0, int(counts[zone]))]]
        fallback_mask[retreat_indices] = True
        effective_flagged = flagged_mask & ~fallback_mask

        threshold = float(np.max(sindex[effective_flagged])) if np.any(effective_flagged) else None
        if threshold is None:
            blocked_mask = np.zeros_like(mask)
        else:
            blocked_mask = (mask & np.isfinite(sindex) & ~fallback_mask
                            & (sindex < threshold))
        blocked = int(np.sum(blocked_mask))
        blocked_ratio = float(blocked / count) if count else 0.0
        stats.append(ZoneStat(
            zone=zone, count=count, flagged=flagged, threshold=threshold,
            flagged_ratio=flagged_ratio, blocked=blocked,
            blocked_ratio=blocked_ratio, fallback=int(retreat_indices.size),
        ))
    return RangeAnalysis(
        bounds=bounds, zones=zones, stats=tuple(stats),
        fallback_mask=fallback_mask,
    )


@dataclass(frozen=True, slots=True)
class LinearFit:
    slope: float
    intercept: float
    count: int
    scope: str
    rsq: float | None

    def apply(self, values):
        return self.slope * np.asarray(values, dtype=float) + self.intercept


def aligned_test_flags(frame, reference=None, report=None, source="Auto"):
    """Resolve TestFlag in Results order, including merged and unmatched REF rows."""
    def parse(value):
        text = str(value).strip().casefold()
        if text in ("", "nan", "none"):
            return None
        if text in ("0", "0.0", "1", "1.0"):
            return int(float(text))
        raise ValueError("TestFlag must contain 0 or 1")

    def column(headers):
        found = [c for c in headers if compact(c) == "testflag"]
        if len(found) > 1:
            raise ValueError("Multiple TestFlag columns")
        return found[0] if found else None

    left = column(frame.columns) if source != "REF" else None
    right = (column(reference.source_columns) if source != "Results"
             and reference is not None and report is not None else None)
    if not left and not right:
        raise ValueError(f"No matched TestFlag available ({source})")
    result = np.full(len(frame), np.nan)
    values = frame[left].tolist() if left else [None] * len(frame)
    for index, value in enumerate(values):
        flags = {parse(value)}
        if right:
            flags.update(parse(reference.source_rows[j].get(right))
                         for j in report.selected[index])
        flags.discard(None)
        if len(flags) > 1:
            raise ValueError(f"Conflicting TestFlag at Results row {index + 2}")
        if flags:
            result[index] = flags.pop()
    return result


def _linear_fit(x, y, valid, inner, scope, flags, test_value):
    if scope not in ("All", "Inner", "Test", "Inner + Test"):
        raise ValueError("Unknown calibration scope")
    mask = valid.copy()
    if "Inner" in scope:
        mask &= zone_points(y, inner) == 0
    if "Test" in scope:
        if flags is None or len(flags) != len(y):
            raise ValueError("Test requires an aligned TestFlag column")
        mask &= np.asarray(flags) == test_value
    x, y = x[mask], y[mask]
    if len(x) < 2 or np.ptp(x) == 0:
        raise ValueError("Need at least two distinct Results values")
    dx = x - x.mean()
    k = float(np.dot(dx, y - y.mean()) / np.dot(dx, dx))
    b = float(y.mean() - k * x.mean())
    if not np.isfinite([k, b]).all():
        raise ValueError("Invalid calibration coefficients")
    # R² describes the same points used to estimate the two coefficients.
    dy = y - y.mean()
    residual = dy - k * dx
    rsq = None if np.ptp(y) == 0 else float(1 - np.dot(residual, residual) / np.dot(dy, dy))
    return LinearFit(k, b, len(x), scope, rsq)


def analyse_parameter(parameter: str, ref, model, sindex, spec: float,
                      inner_fraction: float = INNER_FRACTION,
                      all_fraction: float = ALL_FRACTION,
                      sigma_fraction: float = SIGMA_FRACTION,
                      keep_endpoints: bool = True,
                      rules: ZoneRules | None = None,
                      fallback: int | tuple[int, int, int] = 0, *, absolute=False, calibration="Off",
                      flags=None, test_value=0) -> ParameterAnalysis:
    """Bias plus the inner and all zone systems for one parameter."""
    ref = np.asarray(ref, dtype=float)
    model = np.asarray(model, dtype=float)
    sindex = np.asarray(sindex, dtype=float)
    size = min(ref.size, model.size, sindex.size)
    ref, model, sindex = ref[:size], model[:size], sindex[:size]
    valid = np.isfinite(ref) & np.isfinite(model) & np.isfinite(sindex)
    kept = ref[valid]
    active = (rules or ZoneRules(
        inner_fraction, all_fraction, sigma_fraction, keep_endpoints
    )).normalised()
    if kept.size:
        inner = inner_bounds(
            kept, active.inner_fraction, active.sigma_fraction,
            active.keep_endpoints,
        )
        everything = all_bounds(
            kept, active.all_fraction, active.sigma_fraction,
            active.keep_endpoints,
        )
    else:
        empty = Bounds(float("nan"), float("nan"), 0.0, 0,
                       keep_endpoints=active.keep_endpoints)
        inner = everything = empty
    fit = None
    if calibration != "Off":
        fit = _linear_fit(model, ref, valid, inner, calibration, flags, test_value)
        model = fit.apply(model)
    bias = np.where(valid, model - ref, np.nan)
    if absolute:
        bias = np.abs(bias)
    return ParameterAnalysis(
        parameter=str(parameter),
        calibration=fit, absolute=absolute,
        spec=float(spec),
        ref=ref,
        model=model,
        bias=bias,
        sindex=sindex,
        inner=_range_analysis(ref, bias, sindex, valid, spec, inner, fallback),
        all=_range_analysis(ref, bias, sindex, valid, spec, everything, fallback),
    )


# ---------------------------------------------------------------- hierarchies

@dataclass(frozen=True, slots=True)
class AxisGroup:
    """A consecutive run of rows sharing one label (a lot or a wafer)."""

    start: int
    stop: int  # exclusive
    label: str


@dataclass(frozen=True, slots=True)
class Hierarchy:
    """Lot / wafer spans and die ticks used by the chart's bottom axis."""

    lot_groups: tuple[AxisGroup, ...] = ()
    wafer_groups: tuple[AxisGroup, ...] = ()
    die_ticks: tuple[tuple[int, str], ...] = ()

    @property
    def labelled(self) -> bool:
        return bool(self.lot_groups or self.wafer_groups or self.die_ticks)


def _runs(values, size: int) -> tuple[AxisGroup, ...]:
    groups: list[AxisGroup] = []
    index = 0
    while index < size:
        value = str(values[index]).strip() if index < len(values) else ""
        stop = index + 1
        while stop < size:
            following = str(values[stop]).strip() if stop < len(values) else ""
            if following != value:
                break
            stop += 1
        if value:
            groups.append(AxisGroup(start=index, stop=stop, label=value))
        index = stop
    return tuple(groups)


def build_hierarchy(records, size: int) -> Hierarchy:
    """Compress row-wise identity records into lot/wafer spans and die ticks."""
    records = list(records or ())
    lot = [str(record.get("lot", "")).strip() for record in records]
    wafer = [str(record.get("wafer", "")).strip() for record in records]
    die = [str(record.get("die", "")).strip() for record in records]
    ticks = tuple((index, die[index]) for index in range(min(size, len(die)))
                  if die[index])
    return Hierarchy(
        lot_groups=_runs(lot, size),
        wafer_groups=_runs(wafer, size),
        die_ticks=ticks,
    )


def identity_records(frame: pd.DataFrame) -> list[dict[str, str]] | None:
    """Per-row identity columns from a results table, when it carries them."""
    mapping: dict[str, str] = {}
    for column in frame.columns:
        kind = IDENTITY_LOOKUP.get(compact(column))
        if kind and kind not in mapping:
            mapping[kind] = column
    if not any(kind in mapping for kind in ("lot", "wafer", "die")):
        return None
    return [
        {kind: str(frame.at[index, column])
         for kind, column in mapping.items()}
        for index in frame.index
    ]


__all__ = [
    "ALL_FRACTION",
    "INNER_FRACTION",
    "SIGMA_FRACTION",
    "SIMILARITY_HINTS",
    "ZONE_COUNT",
    "ZONE_LABELS",
    "AxisGroup",
    "Bounds",
    "ColumnPlan",
    "Hierarchy",
    "InnerBounds",
    "ParameterAnalysis",
    "RangeAnalysis",
    "ZoneRules",
    "ZoneStat",
    "all_bounds",
    "analyse_parameter",
    "build_hierarchy",
    "compact",
    "identity_records",
    "inner_bounds",
    "numeric_column",
    "plan_columns",
    "results_plan",
    "range_bounds",
    "read_results_table",
    "six_limits",
    "zone_of",
    "zone_points",
]
