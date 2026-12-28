"""SPM flag conditions: inner / sigma band grading and vendor condition text.

Rules per parameter -- four flags, numbered from the inside band outwards,
1 means alarm, 0 means normal::

    Flag1 = if(value in inner        & SINDEX < limit1, 1, 0)
    Flag2 = if(value in 0..1 sigma   & SINDEX < limit2, 1, 0)
    Flag3 = if(value in 1..2 sigma   & SINDEX < limit3, 1, 0)
    Flag4 = if(value beyond 2 sigma, 1, 0)
    warning = Flag1|Flag2|Flag3|Flag4

A single value falls in exactly one band, so at most one of the four flags can
be 1; the warning is therefore a plain OR.

Everything in this module is pure logic (no PyQt), so it can be unit tested and
reused by other SPM tools.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

BOUND_KEYS = (
    "zone_2_down",
    "zone_1_down",
    "inner_down",
    "inner_up",
    "zone1_up",
    "zone_2_up",
)

ZONE_LABELS = (
    "inner",
    "0-1σ",
    "1-2σ",
    "beyond 2σ",
)

ZONE_COLOURS = ("green", "blue", "orange", "black")

SAMPLE_NAME = "DEP01"
SAMPLE_BOUNDS = (19.933, 21.133, 22.333, 24.555, 25.755, 26.955)


def fmt(value: float) -> str:
    """Plain text for a number: no trailing zeros, at most six decimals."""
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    if text in ("", "-0", "-"):
        text = "0"
    return text


def is_number(text) -> bool:
    try:
        float(text)
        return True
    except (TypeError, ValueError):
        return False


def zone_index(value: float, bounds) -> int:
    """0=inner, 1=0-1 sigma, 2=1-2 sigma, 3=beyond 2 sigma (strict comparisons)."""
    lo2, lo1, inner_down, inner_up, up1, up2 = bounds
    if inner_down < value < inner_up:
        return 0
    if lo1 < value < inner_down or inner_up < value < up1:
        return 1
    if lo2 < value < lo1 or up1 < value < up2:
        return 2
    return 3


def on_boundary(value: float, bounds) -> bool:
    return any(abs(value - edge) <= 1e-9 for edge in bounds)


def zone_name(value: float, bounds) -> str:
    if on_boundary(value, bounds):
        return "exactly on a bound (neither side applies)"
    return ZONE_LABELS[zone_index(value, bounds)]


def to_python(expr: str) -> str:
    """Translate the vendor condition syntax into a Python expression."""
    text = re.sub(r"\bif\s*\(", "IF(", expr)
    text = text.replace("&&", "&").replace("||", "|")
    text = text.replace("&", " and ").replace("|", " or ")
    text = re.sub(r"!(?!=)", " not ", text)
    text = re.sub(r"(?<![<>=!])=(?!=)", "==", text)
    return text


def _IF(condition, when_true, when_false):
    return when_true if condition else when_false


EVAL_NAMESPACE = {"__builtins__": {}, "IF": _IF}


def split_cells(line: str):
    """Split one pasted line: tab, comma, semicolon, ideographic comma, spaces."""
    return [cell for cell in re.split(r"[\t,;，、]+|\s+", line.strip()) if cell.strip()]


def parse_block(text: str):
    """Parse pasted text into ``(name|None, [6 bounds], extra_name)`` rows.

    Accepted shapes: seven columns (name + 6 bounds), six columns (bounds only),
    an optional eighth column with a per-row extra parameter name, and the
    vertical layout (one cell per line for a single parameter).
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return [], ["The clipboard is empty"]

    cells = [split_cells(line) for line in lines]
    lengths = {len(cell) for cell in cells}

    if all(len(cell) == 1 for cell in cells) and len(cells) in (6, 7):
        first = cells[0][0]
        if len(cells) == 7 and not is_number(first):
            name, values = first, [cell[0] for cell in cells[1:]]
        else:
            name, values = None, [cell[0] for cell in cells[:6]]
        if all(is_number(value) for value in values):
            return [(name, [float(value) for value in values], "")], []

    rows, errors = [], []
    for number, cell in enumerate(cells, 1):
        name, extra = None, ""
        if len(cell) >= 7:
            number_positions = [index for index, value in enumerate(cell) if is_number(value)]
            if len(number_positions) < 6:
                errors.append(f"line {number}: fewer than 6 numbers -> {' '.join(cell)}")
                continue
            start = number_positions[0]
            if start >= 1:
                name = cell[0]
                extra = " ".join(cell[start + 6:]).strip()
            numbers = [cell[start + offset] for offset in range(6)]
        elif len(cell) == 6:
            if not all(is_number(value) for value in cell):
                errors.append(f"line {number}: not six numbers -> {' '.join(cell)}")
                continue
            numbers = cell
        else:
            errors.append(
                f"line {number}: only {len(cell)} column(s), six numbers expected "
                f"(a parameter name may lead) -> {' '.join(cell)}"
            )
            continue
        if not all(is_number(value) for value in numbers):
            errors.append(f"line {number}: non-numeric cell among the six bounds -> {' '.join(numbers)}")
            continue
        rows.append((name, [float(value) for value in numbers], extra))

    if not rows and not errors:
        errors.append(f"Nothing recognised (column counts differ: {sorted(lengths)})")
    return rows, errors


@dataclass(slots=True)
class ParameterConditions:
    """Everything the validator needs for one parameter."""

    name: str
    bounds: tuple[float, ...]
    sname: str
    thresholds: tuple[float, float, float]
    flags: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class GeneratedConditions:
    """Result of one generation run."""

    text: str
    parameters: dict[str, ParameterConditions]
    flag_count: int
    skipped: int


@dataclass(slots=True)
class CheckRow:
    """One measured value evaluated against the generated conditions."""

    value: float
    zone: str
    band_threshold: float | None
    extra_value: float | None
    flags: dict[str, int]
    warning: int
    error: str = ""


def band_expressions(name: str, bounds, sname: str, thresholds):
    """Four ``(label, vendor expression)`` pairs, numbered from the inside out."""
    lo2, lo1, inner_down, inner_up, up1, up2 = bounds
    limit1, limit2, limit3 = thresholds

    first = f"({name}>{fmt(inner_down)})&({name}<{fmt(inner_up)})&({sname}<{fmt(limit1)})"

    core2 = (f"((({name}>{fmt(lo1)})&({name}<{fmt(inner_down)}))"
             f"|(({name}>{fmt(inner_up)})&({name}<{fmt(up1)})))")
    second = f"{core2}&({sname}<{fmt(limit2)})"

    core3 = (f"((({name}>{fmt(lo2)})&({name}<{fmt(lo1)}))"
             f"|(({name}>{fmt(up1)})&({name}<{fmt(up2)})))")
    third = f"{core3}&({sname}<{fmt(limit3)})"

    core4 = f"({name}<{fmt(lo2)})|({name}>{fmt(up2)})"

    return (
        (f"inner (green), {sname} below {fmt(limit1)}", f"if({first},1,0)"),
        (f"0-1 sigma (blue), {sname} below {fmt(limit2)}", f"if({second},1,0)"),
        (f"1-2 sigma (orange), {sname} below {fmt(limit3)}", f"if({third},1,0)"),
        ("beyond 2 sigma (black)", f"if({core4},1,0)"),
    )


def valid_identifier(text: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text or ""))


def build_conditions(rows, *, sname="SINDEX", thresholds=(0.70, 0.95, 0.98),
                     start_index=1, comments=False, now=None) -> GeneratedConditions:
    """Build the vendor condition text and the structures the validator uses.

    A row may be ``(name, six_bounds, sname)`` to use the global
    ``thresholds``, or ``(name, six_bounds, sname, three_thresholds)`` to
    carry its own inner / 0-1 sigma / 1-2 sigma limits.
    """
    parameters: dict[str, ParameterConditions] = {}
    warning_flags = []
    out = []
    index = start_index

    if comments:
        stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
        out.append(f"# SPM flag conditions  {stamp}")
        out.append(
            f"# Extra parameter {sname}: alarm when it drops below the band limit "
            f"(inner={fmt(thresholds[0])}, 0-1 sigma={fmt(thresholds[1])}, "
            f"1-2 sigma={fmt(thresholds[2])}); beyond 2 sigma is always an alarm."
        )

    for row in rows:
        if len(row) == 4:
            name, bounds, row_sname, row_thresholds = row
        else:
            name, bounds, row_sname = row
            row_thresholds = thresholds
        limits = tuple(row_thresholds)
        if len(limits) != 3:
            raise ValueError(f"{name}: three thresholds are required, got {limits!r}")
        extra = row_sname if valid_identifier(row_sname) else sname
        expressions = band_expressions(name, bounds, extra, limits)
        if comments:
            out.append("")
            bounds_text = "  ".join(f"{key}={fmt(value)}" for key, value in zip(BOUND_KEYS, bounds))
            limits_text = "  ".join(
                f"{label}={fmt(value)}" for label, value in zip(
                    ("inner", "0-1 sigma", "1-2 sigma"), limits
                )
            )
            out.append(f"# Parameter {name}: {bounds_text}")
            out.append(f"# Limits {name}: {limits_text}")
        flags = {}
        for label, expression in expressions:
            flag_name = f"Flag{index}"
            index += 1
            line = f"{flag_name} = {expression}"
            if comments:
                line = line.ljust(104) + f"# {label}"
            out.append(line)
            flags[flag_name] = expression
            warning_flags.append(flag_name)
        parameters[name] = ParameterConditions(
            name=name, bounds=tuple(bounds), sname=extra,
            thresholds=limits, flags=flags,
        )

    out.append(f"warning = {'|'.join(warning_flags)}")
    return GeneratedConditions(
        text="\n".join(out),
        parameters=parameters,
        flag_count=len(warning_flags),
        skipped=0,
    )


def evaluate(values, info: ParameterConditions, extra_values=None) -> list[CheckRow]:
    """Evaluate measured values against one generated parameter."""
    extra_values = dict(extra_values or {})
    results = []
    for value in values:
        namespace = dict(extra_values)
        namespace[info.name] = value
        flag_values: dict[str, int] = {}
        error = ""
        for flag_name, expression in info.flags.items():
            try:
                raw = eval(to_python(expression), dict(EVAL_NAMESPACE), namespace)  # noqa: S307
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                break
            flag_values[flag_name] = 1 if raw else 0
            namespace[flag_name] = flag_values[flag_name]

        zone = zone_index(value, info.bounds)
        band_threshold = info.thresholds[zone] if zone < 3 else None
        results.append(CheckRow(
            value=value,
            zone=zone_name(value, info.bounds),
            band_threshold=band_threshold,
            extra_value=extra_values.get(info.sname),
            flags=flag_values,
            warning=int(any(flag_values.values())) if not error else 0,
            error=error,
        ))
    return results


HELP_TEXT = """\
1. What is generated
   Each parameter gets four flags, numbered from the inside band outwards.
   1 = alarm, 0 = normal:

   Flag1 = if((value>inner_down)&(value<inner_up)&(SINDEX<limit1),1,0)            inner (green)
   Flag2 = if((((value>zone_1_down)&(value<inner_down))|((value>inner_up)&(value<zone1_up)))&(SINDEX<limit2),1,0)
                                                                                  0-1 sigma (blue)
   Flag3 = if((((value>zone_2_down)&(value<zone_1_down))|((value>zone1_up)&(value<zone_2_up)))&(SINDEX<limit3),1,0)
                                                                                  1-2 sigma (orange)
   Flag4 = if((value<zone_2_down)|(value>zone_2_up),1,0)                           beyond 2 sigma (black)
   warning = Flag1|Flag2|Flag3|Flag4

   A value falls in exactly one band, so at most one flag can be 1:
   inside a band with SINDEX below that band's limit -> that flag is 1 -> warning = 1;
   inside a band with SINDEX at or above the limit -> every flag is 0 -> warning = 0;
   beyond 2 sigma -> Flag4 = 1 -> warning = 1.

2. How the bounds get in
   1) Select "parameter name + six bounds" in Excel, Ctrl+C, then press
      "Paste from clipboard". Ctrl+V directly in the table works too.
   2) Column order is fixed and must be ascending:
      zone_2_down (-2 sigma) / zone_1_down (-1 sigma) / inner_down / inner_up /
      zone1_up (+1 sigma) / zone_2_up (+2 sigma)
   3) Six numbers without a name are accepted; names default to DEP01, DEP02, ...
   4) Vertical layouts (one name plus six numbers, one per line) are accepted.
   5) Column 8 "Extra parameter" may stay empty (the global SINDEX is used) or
      name a different extra parameter per row.
   6) "Import Excel" reads the first worksheet; a header row is optional.

3. Band limits
   The three boxes default to inner = 0.70, 0-1 sigma = 0.95, 1-2 sigma = 0.98.
   The test is "SINDEX below the limit" (<). If your limits are upper bounds
   (alarm when above), turn the comparisons into > instead.
   The band strip follows the selected table row, so a wrong column is visible.

4. Validation tab
   Paste measured values; each one is evaluated against the generated conditions
   and shown with its band, that band's limit, the SINDEX used, all four flags
   and the warning. The "Extra variables" box holds e.g. SINDEX=0.9.

5. Bounds behaviour
   All comparisons are strict > and <. A value sitting exactly on a bound is
   claimed by neither side and lands beyond 2 sigma, so it alarms. If the target
   system owns bounds inwards, use >= and <= instead.

6. Launching the standalone copy
   The toolbox runs inside Metrology Workspace. As a standalone script:
   python -B flag_condition_generator.py
"""

__all__ = [
    "BOUND_KEYS", "ZONE_LABELS", "ZONE_COLOURS", "SAMPLE_NAME", "SAMPLE_BOUNDS",
    "CheckRow", "GeneratedConditions", "HELP_TEXT", "ParameterConditions",
    "band_expressions", "build_conditions", "evaluate", "fmt", "is_number",
    "on_boundary", "parse_block", "split_cells", "to_python", "valid_identifier",
    "zone_index", "zone_name",
]
