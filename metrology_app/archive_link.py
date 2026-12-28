"""Bridge between the Reference Summary output and the Archive Builder.

``Reference Summary`` writes one CSV per measurement channel; those files carry
vendor specific identity columns (``WaferID``/``LotID``/``PadName``/``Slot``/
``TestID`` ...) and numeric measurement columns, but *not* the 17 digit
timestamp the archive record stores.  The archive, on the other hand, needs one
parameter value per spectrum and per parameter column.

This module normalises those headers to the identity names the ``.sme`` spectra
carry, combines several channel files into one table, and pairs every spectrum
with the reference row that describes it.  Pairing is explicit and reported:
the exact timestamp is tried first, then wafer/PAD/die identity keys, and every
unmatched spectrum keeps a readable reason instead of silently exporting a NaN.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from .archive_builder import ArchiveError, timestamp_digits
from .structured_match import MatchProfile, match_rows


def _compact(text: object) -> str:
    """Casefold and drop every separator, so headers can be compared safely."""
    return "".join(ch for ch in str(text or "").casefold() if ch.isalnum())


IDENTITY_ALIASES: dict[str, tuple[str, ...]] = {
    "wafer": ("waferid", "wafer", "wafername", "waferno", "wafernumber",
              "wafercode", "晶圆", "晶圆号", "片号"),
    "lot": ("lotid", "lot", "lotno", "lotnumber", "lotcode", "批次", "批次号"),
    "tool": ("toolsn", "tool", "toolserialnumber", "toolid", "equipment", "instrument",
             "机台", "设备", "设备号"),
    "pad": ("padname", "pad", "cell", "cellname", "measurementpad", "测试点", "焊盘", "点位"),
    "die": ("dieseq", "die", "dieid", "dieno", "dienumber", "序号", "芯片", "芯片号",
            "slot", "slotno", "slotnumber",
            "site", "siteno", "sitenumber", "sitenum", "siteindex"),
    "field_x": ("fieldx", "refdiecol", "diecol", "relativecolumn", "relcol",
                "diecolumn", "column"),
    "field_y": ("fieldy", "refdierow", "dierow", "relativerow", "relrow",
                "dierow", "row"),
    "time": ("time", "timestamp", "datetime", "measuredtime", "measuretime",
             "starttime", "measdatetime", "时间", "测量时间", "量测时间"),
}
IDENTITY_LOOKUP = {alias: kind for kind, aliases in IDENTITY_ALIASES.items()
                   for alias in aliases}

DISPLAY_NAMES = {
    "wafer": "Wafer ID", "lot": "Lot ID", "tool": "Tool SN", "pad": "PAD Name",
    "die": "Die Seq", "field_x": "FIELD X", "field_y": "FIELD Y", "time": "Time",
}

# Columns that look numeric but are bookkeeping, not a REF parameter.
NON_PARAMETER_NAMES = {
    "testflag", "seq", "num", "no", "index", "line", "block", "blocks", "lbh", "note",
    "notes", "comment", "status", "file", "filename", "mpname", "chipx",
    "chipy", "waferx", "wafery", "xmm", "ymm", "resulttype", "count", "rows",
    # Reference Summary channel keys describe the measurement, not a REF value.
    "recipe", "metrologyunit", "azimuthangle", "testid", "testlabel",
}

MATCH_ORDERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "Auto (Time then Wafer+PAD+Die)": (
        ("time",),
        ("wafer", "lot", "pad", "die"),
        ("wafer", "pad", "die"),
        ("wafer", "lot", "pad"),
        ("wafer", "pad"),
    ),
    "Time only": (("time",),),
    "Wafer + PAD": (("wafer", "pad"),),
    "Wafer + Lot + PAD": (("wafer", "lot", "pad"),),
    "Wafer + Lot + PAD + Die": (("wafer", "lot", "pad", "die"),),
    "Wafer + Lot + PAD + Die + FIELD X/Y": (
        ("wafer", "lot", "pad", "die", "field_x", "field_y"),
    ),
}
MATCH_ORDER_LABELS = tuple(MATCH_ORDERS)

KEY_SHORT_NAMES = {
    "time": "Time", "wafer": "Wafer", "lot": "Lot", "tool": "ToolSN",
    "pad": "PAD", "die": "Die", "field_x": "X", "field_y": "Y",
}


@dataclass(slots=True)
class LinkedReference:
    """Reference rows normalised to the archive's identity names.

    ``rows`` keep the raw parameter cells (strings); parameter columns are the
    numeric measurement columns, prefixed with a channel tag when more than one
    source file was combined.
    """

    columns: tuple[str, ...]
    parameter_columns: tuple[str, ...]
    rows: tuple[dict[str, str], ...]
    sources: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    identity_columns: dict[str, str] = field(default_factory=dict)
    # Original headers/cells are retained for user-defined structured matching.
    source_columns: tuple[str, ...] = ()
    source_rows: tuple[dict[str, str], ...] = ()

    def __len__(self) -> int:
        return len(self.rows)


def _decode_csv(path: Path) -> str:
    raw = path.read_bytes()
    for codec in (("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else None),
                  "utf-8-sig", "gb18030"):
        if codec is None:
            continue
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            continue
    raise ArchiveError(f"Cannot decode reference file: {path}")


def _read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    text = _decode_csv(path)
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = "\t" if first.count("\t") > first.count(",") else ","
    reader = csv.reader(io_text(text), delimiter=delimiter)
    rows = [row for row in reader if any(str(cell).strip() for cell in row)]
    if not rows:
        raise ArchiveError(f"Reference file is empty: {path.name}")
    header = [str(cell).strip().lstrip("\ufeff") for cell in rows[0]]
    if len(set(header)) != len(header):
        raise ArchiveError(f"Duplicate reference column names: {path.name}")
    if any(len(row) > len(header) for row in rows[1:]):
        raise ArchiveError(f"Extra cells in reference table: {path.name}")
    body = [[str(cell).strip() for cell in row] for row in rows[1:]]
    if not body:
        raise ArchiveError(f"Reference file has a header but no data rows: {path.name}")
    return header, body


def _read_excel(path: Path) -> tuple[list[str], list[list[str]]]:
    import pandas as pd

    frame = pd.read_excel(path, dtype=object, keep_default_na=False)
    header = [str(column).strip().lstrip("\ufeff") for column in frame.columns]
    body = []
    for values in frame.itertuples(index=False, name=None):
        row = [str(value).strip() if value is not None else "" for value in values]
        if any(row):
            body.append(row)
    if not body:
        raise ArchiveError(f"Reference workbook has a header but no data rows: {path.name}")
    return header, body


def _read_table(path: Path) -> tuple[list[str], list[list[str]]]:
    if path.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
        return _read_excel(path)
    return _read_csv(path)


def io_text(text: str):
    """A StringIO with the csv module's required newline handling."""
    import io
    return io.StringIO(text, newline="")


def _numeric(text: str) -> bool:
    value = "" if text is None else str(text).strip()
    if not value:
        return False
    try:
        number = float(value)
    except ValueError:
        return False
    return math.isfinite(number)


def _parameter_like(values: Sequence[str]) -> bool:
    """A column is a parameter when most of its filled cells are numbers."""
    filled = [value for value in values if str(value).strip()]
    if not filled:
        return False
    numeric = sum(1 for value in filled if _numeric(value))
    return numeric >= max(1, int(round(0.6 * len(filled))))


def _channel_tag(header: Sequence[str], row: Sequence[str], path: Path) -> str:
    """Describe one channel file so combined parameter columns stay distinct."""
    wanted = ("recipe", "metrologyunit", "azimuthangle", "testid", "testlabel")
    parts = []
    for column, value in zip(header, row):
        key = _compact(column)
        if key in wanted and str(value).strip():
            parts.append(str(value).strip())
    tag = "_".join(dict.fromkeys(parts))
    return (tag or path.stem)[:36]


def _canonical_header(header: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """Map canonical identity names to the real header, return the rest."""
    mapping: dict[str, str] = {}
    others: list[str] = []
    for column in header:
        key = IDENTITY_LOOKUP.get(_compact(column))
        if key and key not in mapping:
            mapping[key] = column
        else:
            others.append(column)
    return mapping, others


def load_reference_files(paths: Iterable[str | Path], label: str | None = None) -> LinkedReference:
    """Combine one or more reference tables into a single matched-ready table."""
    files = [Path(path) for path in paths]
    if not files:
        raise ArchiveError("No reference file was supplied")
    multiple = len(files) > 1
    columns: list[str] = list(DISPLAY_NAMES.values())
    parameter_columns: list[str] = []
    rows: list[dict[str, str]] = []
    notes: list[str] = []
    identity_columns: dict[str, str] = {}
    source_columns: list[str] = []
    source_rows: list[dict[str, str]] = []
    for path in files:
        header, body = _read_table(path)
        for column in header:
            if column not in source_columns:
                source_columns.append(column)
        identity, others = _canonical_header(header)
        for key, column in identity.items():
            identity_columns.setdefault(key, column)
        tag = _channel_tag(header, body[0], path) if multiple else ""
        # A Results export may be imported here as the REF table too.  Its
        # layout is identity + REF block + similarity/extras + model outputs.
        # Only the numeric columns before SINDEX/CINDEX are REF parameters;
        # source_columns/source_rows still retain every header for Match.
        similarity_offsets = [
            header.index(column) for column in others
            if any(hint in _compact(column) for hint in ("sindex", "cindex"))
        ]
        parameter_others = (
            [column for column in others
             if header.index(column) < min(similarity_offsets)]
            if similarity_offsets else others
        )
        for column in parameter_others:
            values = [row[header.index(column)] if header.index(column) < len(row) else ""
                      for row in body]
            if not _parameter_like(values):
                continue
            if _compact(column) in NON_PARAMETER_NAMES:
                continue
            name = f"{tag}|{column}" if tag else column
            if name not in parameter_columns:
                parameter_columns.append(name)
        for raw_row in body:
            source_rows.append({
                column: (raw_row[index].strip() if index < len(raw_row) else "")
                for index, column in enumerate(header)
            })
            record: dict[str, str] = {}
            for key, column in identity.items():
                if column in header:
                    record[key] = source_rows[-1][column]
            for name in parameter_columns:
                if "|" not in name and name in header:
                    record[name] = source_rows[-1][name]
            if tag:
                for column in others:
                    name = f"{tag}|{column}"
                    if name in parameter_columns and column in header:
                        record[name] = source_rows[-1][column]
            rows.append(record)
        if not identity:
            notes.append(f"{path.name}: no wafer/PAD identity column found")
    if not rows:
        raise ArchiveError("Reference files produced no usable rows")
    for name in parameter_columns:
        columns.append(name)
    return LinkedReference(
        columns=tuple(columns),
        parameter_columns=tuple(parameter_columns),
        rows=tuple(rows),
        sources=tuple(str(path) for path in files),
        notes=tuple(notes),
        identity_columns=identity_columns,
        source_columns=tuple(source_columns),
        source_rows=tuple(source_rows),
    )


def _norm_text(value: Any) -> str:
    return " ".join(str(value if value is not None else "").split()).casefold()


def _norm_number(value: Any) -> str:
    """Normalise an integer-like identity (die/field) to its plain digits."""
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    try:
        number = float(text)
    except ValueError:
        return _norm_text(text)
    if not math.isfinite(number):
        return ""
    if number.is_integer():
        return str(int(number))
    return repr(number)


def _identity_of(row: dict, kinds: Sequence[str]) -> tuple:
    values = []
    for kind in kinds:
        raw = row.get({"time": "timestamp", "tool": "tool_sn"}.get(kind), row.get(kind))
        if kind == "time":
            digits = timestamp_digits(raw)
            values.append(digits if len(digits) in (14, 17) else "")
        elif kind in ("die", "field_x", "field_y"):
            values.append(_norm_number(raw))
        else:
            values.append(_norm_text(raw))
    return tuple(values)


def _key_label(kinds: Sequence[str]) -> str:
    return "+".join(KEY_SHORT_NAMES.get(kind, kind) for kind in kinds)


@dataclass(slots=True)
class MatchReport:
    """Which reference row each spectrum got, and why some got none."""

    order: str
    hits: list[dict | None] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    ambiguous: int = 0
    merged: int = 0
    rejected_duplicates: dict[int, tuple[int, ...]] = field(default_factory=dict)

    @property
    def matched(self) -> int:
        return sum(1 for hit in self.hits if hit is not None)

    def summary(self) -> str:
        total = len(self.hits)
        parts = [f"{key} {count}" for key, count in sorted(self.counts.items()) if count]
        detail = " (" + ", ".join(parts) + ")" if parts else ""
        text = f"matched {self.matched}/{total} spectra{detail}"
        if self.merged:
            text += f"; {self.merged} merged several channel rows"
        if self.ambiguous:
            text += f"; {self.ambiguous} had several candidate rows"
        return text


def _compatible(left, right, fields):
    for field in fields:
        a, b = (_identity_of(row, (field,))[0] for row in (left, right))
        # A second-resolution observation is compatible with a timestamp
        # inside that second. Two REF candidates still need identical times.
        if field == "time" and a and b and len(a) != len(b) and a[:14] == b[:14]:
            continue
        if a and b and a != b:
            return False
    return True


def _merge_cells(rows, names):
    """Merge complementary channel tables only. Never pick a conflicting label."""
    result = dict(rows[0])
    for row in rows[1:]:
        for key in ("time", "lot", "wafer", "pad", "die", "tool", "field_x", "field_y"):
            if key == "time":
                # Never let missing precision collapse separate measurements.
                times = [_identity_of(r, ("time",))[0] or _norm_text(r.get("time"))
                         for r in (result, row)]
                if all(times) and times[0] != times[1]:
                    return None
            elif not _compatible(result, row, (key,)):
                return None
            if not result.get(key) and row.get(key):
                result[key] = row[key]
        for name in names:
            value = str(row.get(name, "")).strip()
            existing = str(result.get(name, "")).strip()
            if not value:
                continue
            if existing and existing != value and not (
                _numeric(existing) and _numeric(value) and float(existing) == float(value)
            ):
                return None
            result[name] = value
    return result


def duplicate_details(reference, rejected, names, *, strict=False):
    """Explain unresolved matches using REF data ordinals, independent of spreadsheet headers."""
    groups = {}
    for source_index, candidates in rejected.items():
        groups.setdefault(candidates, []).append(source_index + 1)
    if not groups:
        return ""
    lines = [f"一对多未匹配 {len(rejected)} 条，涉及 {len(groups)} 组 REF 候选。",
             "序号从 1 开始，按导入顺序计数，多文件 REF 按加载顺序连续编号。"]
    if strict:
        lines.append("当前规则拒绝全部重复候选。若确认是同一次量测的互补记录，可选择 Merge compatible rows only。")
    lines.extend(["请在两侧增加能区分量测的匹配字段，如 Die、FIELD X/Y 或 Tool SN。",
                  "同一点多次量测时，请用两侧对应的 17 位 Time（文本）或唯一光谱文件名精确匹配。",
                  "若 REF 缺少时间，请从原始量测结果补齐。仅凭行号无法区分重复量测。"])

    def preview(numbers):
        return ", ".join(map(str, numbers[:10])) + (" …" if len(numbers) > 10 else "")

    for indices, samples in groups.items():
        rows = [reference.rows[i] for i in indices]
        lines.append(f"\n样本 {preview(samples)} → REF {preview([i + 1 for i in indices])}")
        identity = []
        differences = []
        for key, label in DISPLAY_NAMES.items():
            values = list(dict.fromkeys(r[key] for r in rows if r.get(key)))
            if len(values) == 1:
                identity.append(f"{label}={values[0]}")
            elif values:
                differences.append(f"{label}={' / '.join(values[:4])}")
        if identity:
            lines.append("  " + " · ".join(identity))
        if differences:
            lines.append("  可核对的差异字段：" + "，".join(differences))
        elif not strict:
            lines.append("  现有身份字段无法区分候选，请核对重复量测的时间或文件名。")
        for name in names:
            values = list(dict.fromkeys(str(r.get(name, "")).strip() for r in rows if r.get(name, "") != ""))
            if len(values) > 1:
                lines.append(f"  {name}  " + " / ".join(values[:5]))
    return "\n".join(lines)


def _conflict_reason(candidates, label):
    conflicts = []
    for field in ("die", "lot", "wafer", "pad", "field_x", "field_y", "time", "tool"):
        values = {_identity_of(row, (field,))[0] for row in candidates} - {""}
        if len(values) > 1:
            conflicts.append(KEY_SHORT_NAMES[field] + "=" + "/".join(sorted(values)[:5]))
    detail = ", ".join(conflicts[:3]) or "different parameter values"
    return f"{len(candidates)} conflicting reference rows for {label} ({detail})"


def match_spectra(spectra: Sequence[dict], reference: LinkedReference,
                  order: str | None = None) -> MatchReport:
    """Pair every spectrum with the reference row selected by ``order``.

    Each spectrum is a dict with ``wafer``/``lot``/``tool_sn``/``pad``/``die``/
    ``field_x``/``field_y``/``timestamp``.  Keys are tried in the order's
    sequence, so the first key set that yields candidates wins.
    """
    label = order if order in MATCH_ORDERS else MATCH_ORDER_LABELS[0]
    key_sets = MATCH_ORDERS[label]
    names = reference.parameter_columns
    row_numbers = {id(row): i for i, row in enumerate(reference.rows)}
    indexes: list[dict[tuple, list[dict]]] = []
    for kinds in key_sets:
        index: dict[tuple, list[dict]] = {}
        for row in reference.rows:
            key = _identity_of(row, kinds)
            if any(not part for part in key):
                continue
            index.setdefault(key, []).append(row)
            if kinds == ("time",) and len(key[0]) == 17:
                index.setdefault((key[0][:14],), []).append(row)
        indexes.append(index)
    report = MatchReport(order=label)
    for spectrum in spectra:
        hit = None
        failure = ""
        for kinds, index in zip(key_sets, indexes):
            key = _identity_of(spectrum, kinds)
            if any(not part for part in key):
                continue
            candidates = index.get(key)
            if kinds == ("time",) and not candidates and len(key[0]) == 17:
                candidates = index.get((key[0][:14],))
            if not candidates:
                continue
            if label == MATCH_ORDER_LABELS[0] or kinds == ("time",):
                candidates = [row for row in candidates if _compatible(
                    spectrum, row, ("time", "lot", "wafer", "pad", "die", "tool", "field_x", "field_y"))]
                if not candidates:
                    failure = "no compatible reference identity or timestamp"
                    continue
            chosen = _merge_cells(candidates, names)
            if chosen is None:
                report.ambiguous += 1
                report.rejected_duplicates[len(report.hits)] = tuple(row_numbers[id(r)] for r in candidates)
                failure = _conflict_reason(candidates, _key_label(kinds))
                break
            note = ""
            if len(candidates) > 1:
                report.merged += 1
                note = f"{len(candidates)} compatible channel rows merged"
            key_name = _key_label(kinds)
            hit = {
                "row": chosen,
                "key": key_name,
                "note": note,
                "identity": {key: spectrum.get(key, "") for key in
                             ("wafer", "lot", "tool_sn", "pad", "die")},
                "field_x": spectrum.get("field_x"),
                "field_y": spectrum.get("field_y"),
            }
            report.counts[key_name] = report.counts.get(key_name, 0) + 1
            break
        report.hits.append(hit)
        if hit is None:
            report.reasons.append(failure or _unmatched_reason(spectrum, key_sets))
        else:
            report.reasons.append("")
    return report


def _unmatched_reason(spectrum: dict, key_sets: Sequence[Sequence[str]]) -> str:
    wanted = ", ".join(
        f"{_key_label(kinds)}={_identity_of(spectrum, kinds)}" for kinds in key_sets[:3]
    )
    return f"no reference row for {wanted}"



SPECTRA_MATCH_COLUMNS = (
    ("Wafer ID", "wafer"),
    ("Lot ID", "lot"),
    ("Tool SN", "tool_sn"),
    ("PAD Name", "pad"),
    ("Die Seq", "die"),
    ("FIELD X", "field_x"),
    ("FIELD Y", "field_y"),
    ("Time", "timestamp"),
    ("SME Name", "sme_name"),
)


def spectra_match_columns() -> tuple[str, ...]:
    return tuple(label for label, _key in SPECTRA_MATCH_COLUMNS)


def _reference_source_rows(reference: LinkedReference) -> tuple[dict[str, str], ...]:
    if reference.source_rows and len(reference.source_rows) == len(reference.rows):
        return reference.source_rows
    # Compatibility for tests/bridges constructing LinkedReference manually.
    rows = []
    for row in reference.rows:
        rows.append({
            display: str(row.get(kind, "") or "")
            for kind, display in DISPLAY_NAMES.items()
        })
    return tuple(rows)


def reference_match_columns(reference: LinkedReference) -> tuple[str, ...]:
    if reference.source_columns:
        return reference.source_columns
    return tuple(DISPLAY_NAMES.values())


def align_rows_to_reference(left_rows, reference: LinkedReference,
                            profile: MatchProfile):
    """Return the generic report plus one merged REF row per left row.

    ``None`` means unmatched or rejected duplicate candidates.
    The original left row order is never changed.
    """
    right_rows = _reference_source_rows(reference)
    profile = profile.validate(
        [str(column) for row in left_rows for column in row],
        reference_match_columns(reference),
    )
    report = match_rows(left_rows, right_rows, profile)
    aligned = []
    for index, candidates in enumerate(report.selected):
        if not candidates:
            aligned.append(None)
            continue
        rows = [reference.rows[i] for i in candidates]
        chosen = _merge_cells(rows, reference.parameter_columns)
        if chosen is None:
            report.selected[index] = ()
            report.reasons[index] = _conflict_reason(rows, profile.label())
        aligned.append(chosen)
    return report, aligned


def match_spectra_structured(spectra: Sequence[dict], reference: LinkedReference,
                             profile: MatchProfile) -> MatchReport:
    """Archive Adapter for the same structured matcher used by SPMToolBOX."""
    left_rows = [
        {label: spectrum.get(key, "") for label, key in SPECTRA_MATCH_COLUMNS}
        for spectrum in spectra
    ]
    generic, aligned = align_rows_to_reference(left_rows, reference, profile)
    profile = profile.normalised()
    report = MatchReport(order="Custom structured", rejected_duplicates=generic.rejected_duplicates)
    for index, (spectrum, chosen) in enumerate(zip(spectra, aligned)):
        hit = None
        candidates = generic.selected[index]
        if not candidates and len(generic.candidates[index]) > 1:
            report.ambiguous += 1
        if chosen is not None:
            note = profile.label()
            if len(candidates) > 1:
                report.merged += 1
                note += (f"; {len(candidates)} REF rows share this key; "
                         "their parameter cells were merged")
            hit = {
                "row": chosen,
                "key": "Custom",
                "note": note,
                "identity": {key: spectrum.get(key, "") for key in
                             ("wafer", "lot", "tool_sn", "pad", "die")},
                "field_x": spectrum.get("field_x"),
                "field_y": spectrum.get("field_y"),
            }
            report.counts["Custom"] = report.counts.get("Custom", 0) + 1
        report.hits.append(hit)
        report.reasons.append("" if hit is not None else generic.reasons[index])
    return report


def reference_parameter_value(row: dict, name: str) -> float:
    """Only blanks and explicit NaN denote missing measurements."""
    raw = row.get(name)
    text = "" if raw is None else str(raw).strip()
    if not text or text.lower() == "nan":
        return float("nan")
    if not _numeric(text):
        raise ArchiveError(f"Invalid REF value in {name}: {text!r}")
    return float(text)


__all__ = [
    "MATCH_ORDER_LABELS",
    "MATCH_ORDERS",
    "LinkedReference",
    "MatchReport",
    "align_rows_to_reference",
    "load_reference_files",
    "match_spectra",
    "match_spectra_structured",
    "reference_match_columns",
    "spectra_match_columns",
    "reference_parameter_value",
]
