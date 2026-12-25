"""Pair SME metadata to original Workbook rows without changing source data."""
from collections import defaultdict
import csv
from dataclasses import dataclass
import re

import pandas as pd

from .match_groups import normalized
from .selection_script import canonical_die


INFO_COLUMNS = ("Wafer ID", "Lot ID", "Tool SN", "PAD Name", "Die Seq",
                "Relative Column", "Relative Row", "Time", "Type")
XY_COLUMNS = ("Wafer ID", "Lot ID", "PAD Name", "Die Seq", "FIELD X", "FIELD Y", "X(mm)", "Y(mm)")
REQUIRED_REPORT_COLUMNS = frozenset((*INFO_COLUMNS, "Test Flag"))
_REPORT_FIELD_KEYS = {normalized(name) for name in REQUIRED_REPORT_COLUMNS} | {
    "wafer", "waferno", "wafernumber", "lot", "lotno", "lotnumber", "toolserialnumber", "pad",
    "seq", "diesequence", "diesequenceno", "dieid", "fieldx", "fieldy", "colx", "rowy", "refdiecol", "refdierow",
}


def normalize_info_column_choices(hidden, included=()):
    """Keep the Spectra Info projection authoritative for both report variants."""
    report = set(hidden[0]) - REQUIRED_REPORT_COLUMNS
    return ([report, set(report), set(hidden[2]) - REQUIRED_REPORT_COLUMNS],
            set(included) - REQUIRED_REPORT_COLUMNS - report)


@dataclass(frozen=True)
class SpectraInfo:
    with_flags: pd.DataFrame
    source_rows: tuple[int, ...]
    issues: tuple[str, ...]
    xy: pd.DataFrame
    raw_order: bool = True
    spectrum_keys: tuple[str, ...] = ()
    available_reference_columns: tuple[str, ...] = ()

    @property
    def without_flags(self):
        return self.with_flags.drop(columns="Test Flag")


def spectrum_time(spectrum):
    """Use the time read from SME metadata, never its external file's mtime."""
    return _time_text(spectrum.identity.timestamp)


def _time_text(value):
    text = _text(value)
    if re.fullmatch(r"\d{17}", text):
        return text
    if re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d{1,3})?", text):
        return re.sub(r"\D", "", text).ljust(17, "0")
    return text


def _filename_time(value):
    name = re.split(r"[/\\]", _text(value))[-1]
    match = re.search(r"(\d{17})(?:\(\d+\))?\.sme$", name, re.I)
    return match[1] if match else ""


def _text(value):
    return "" if pd.isna(value) else str(value).strip()


def _ocd_csv_lines(stream):
    """Allow padding outside CSV quotes without touching quoted content."""
    quoted = False
    for line in stream:
        if not quoted and not line.strip(" \t\r\n"):
            yield "\n"
            continue
        if '"' not in line:
            yield line
            continue
        output = []
        at_start = not quoted
        after_quote = False
        for index, char in enumerate(line):
            if quoted:
                if char == '"':
                    quoted = False
                    after_quote = True
            elif char in " \t" and (at_start or after_quote):
                continue
            elif char == ",":
                at_start, after_quote = True, False
            else:
                # A second quote immediately after a closing quote is escaped.
                if char == '"' and after_quote and line[index - 1] != '"':
                    raise csv.Error("Missing comma between quoted fields.")
                quoted = char == '"' and (at_start or after_quote)
                at_start, after_quote = False, False
            output.append(char)
        yield "".join(output)


def _read_spectra_info_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(_ocd_csv_lines(stream), strict=True)
        headers = ["Test Flag" if normalized(c) == "testflag" else c.strip()
                   for c in next((row for row in reader if row), [])]
        # OCD may append one delimiter independently to the header and data rows.
        if headers and not headers[-1]:
            headers.pop()
        missing = [name for name in INFO_COLUMNS if name not in headers]
        if missing:
            raise ValueError("Missing Spectra Info columns: " + ", ".join(missing))
        if len(set(headers)) != len(headers) or "" in headers:
            raise ValueError("Spectra Info contains duplicate or blank column names.")
        rows = []
        for row in reader:
            if not row:
                continue
            if len(row) == len(headers) + 1 and not row[-1].strip(" \t"):
                row.pop()
            if len(row) != len(headers):
                raise ValueError(f"CSV row {reader.line_num} has the wrong number of fields.")
            rows.append([value.strip(" \t") for value in row])
    if not rows:
        raise ValueError("Spectra Info CSV contains no measurements.")
    return pd.DataFrame(rows, columns=headers)


def _validate_csv_flags(frame):
    if "Test Flag" in frame:
        for i, value in frame["Test Flag"].items():
            if not re.fullmatch(r"[+-]?\d+", value.strip()):
                raise ValueError(f"Test Flag must be an integer at CSV row {i + 2}.")


def group_test_flags_from_csv(path, raw):
    """Return Group source row assignments and the count of unrelated CSV rows."""
    frame = _read_spectra_info_csv(path)
    if "Test Flag" not in frame:
        raise ValueError("Missing Test Flag column. Export the With Test Flag tab in Spectra Info.")
    names = {normalized(name): name for name in raw}
    aliases = {
        "Wafer ID": ("waferid", "wafer", "waferno"),
        "Lot ID": ("lotid", "lot", "lotno"),
        "PAD Name": ("padname", "pad", "slot"),
        "Die Seq": ("dieseq", "diesequence", "seq"),
        "Relative Column": ("fieldx", "relativecolumn", "colx", "refdiecol"),
        "Relative Row": ("fieldy", "relativerow", "rowy", "refdierow"),
        "Tool SN": ("toolsn",),
        "Type": ("type",),
        "Time": ("time", "cursmefilepath"),
    }
    columns = {name: next((names[a] for a in options if a in names), None)
               for name, options in aliases.items()}
    if not columns["Wafer ID"] or not columns["Die Seq"]:
        raise ValueError("Group data requires Wafer ID and Die Seq to load Test Flags.")
    columns = {name: source for name, source in columns.items() if source is not None}

    target = pd.DataFrame({name: raw[source] for name, source in columns.items()})
    if columns.get("Time") is not None and columns["Time"] == names.get("cursmefilepath"):
        target["Time"] = target["Time"].map(_filename_time)
    if "Type" not in target:
        target["Type"] = "Accuracy"  # Same default as build_spectra_info.
    matched, ignored = _match_info_rows(frame, target, range(len(raw)))
    return matched["Test Flag"].to_dict(), ignored


def load_spectra_info_csv(path, report):
    """Return matched rows in report order and the number of unrelated CSV rows."""
    if report.issues or not report.spectrum_keys:
        raise ValueError("Check spectra and resolve matching issues before loading Spectra Info.")
    return _match_info_rows(_read_spectra_info_csv(path), report.with_flags, report.spectrum_keys)


def _match_info_rows(frame, target, keys):
    """Match both import destinations using the identity fields available on the target."""
    columns = [name for name in INFO_COLUMNS if name in target]

    def identities(data):
        for values in data[columns].itertuples(index=False, name=None):
            identity = []
            for name, value in zip(columns, values):
                text = _text(value)
                if name in ("Die Seq", "Relative Column", "Relative Row"):
                    text = canonical_die(text)
                elif name == "Time":
                    text = _time_text(text)
                identity.append(text)
            yield tuple(identity)

    candidates = defaultdict(list)
    for identity, key in zip(identities(target), keys):
        candidates[identity].append(key)
    positions = {}
    for i, identity in enumerate(identities(frame)):
        matches = candidates.get(identity, ())
        if not matches:
            continue
        if len(matches) > 1:
            raise ValueError(f"CSV row {i + 2} must match exactly one target row "
                             f"(found {len(matches)}). Check the identifiers and full Time value.")
        if matches[0] in positions:
            raise ValueError(f"Duplicate measurement at CSV row {i + 2}.")
        positions[matches[0]] = i
    if not positions:
        raise ValueError("No CSV rows match the current data. Check the identifiers and full Time value.")
    matched_keys = [key for key in keys if key in positions]
    result = frame.iloc[[positions[key] for key in matched_keys]].drop(columns=list(INFO_COLUMNS))
    _validate_csv_flags(result)
    if "Test Flag" in result:
        result["Test Flag"] = result["Test Flag"].map(int)
    result.index = matched_keys
    return result, len(frame) - len(result)


def _raw_pairs(raw, spectra, required, verify_timestamp, *, coordinates=True):
    """Pair each selected SME once, retaining original Raw Data row positions."""
    columns = {normalized(c): c for c in raw}
    if "dieseq" not in columns and "seq" in columns:
        columns["dieseq"] = columns["seq"]
    names = ("waferid", "lotid", "padname", "dieseq")
    if coordinates:
        names += ("fieldx", "fieldy")
    missing = [name for name in names if name not in columns]
    if missing:
        raise ValueError("Raw Data is missing matching columns: " + ", ".join(missing))
    index = defaultdict(list)
    for row, values in enumerate(raw[[columns[name] for name in names]].itertuples(index=False, name=None)):
        key = tuple(_text(v) if i < 3 else canonical_die(_text(v)) for i, v in enumerate(values))
        index[key].append(row)
    paths = raw[columns["cursmefilepath"]].tolist() if "cursmefilepath" in columns else [""] * len(raw)
    pairs, issues = defaultdict(list), []
    for source in spectra:
        if source.key not in required:
            continue
        identity = source.identity
        label = f"{identity.wafer} / {identity.lot} / {identity.pad} / Die {identity.die_seq} ({source.path.name})"
        key = (identity.wafer.strip(), identity.lot.strip(), identity.pad.strip(),
               canonical_die(identity.die_seq))
        if coordinates:
            key += (canonical_die(identity.field_x), canonical_die(identity.field_y))
        candidates = index.get(key, ())
        if not candidates:
            issues.append(f"No Raw Data match: {label}; check Wafer/Lot/PAD/Die/FIELD X/FIELD Y.")
            continue
        if verify_timestamp:
            time = spectrum_time(source)
            candidates = [row for row in candidates if re.fullmatch(r"\d{17}", time) and _filename_time(paths[row]) == time]
            if not candidates:
                issues.append(f"Timestamp mismatch or missing timestamp: {label}; SME time {time or '(missing)' }.")
                continue
        if len(candidates) != 1:
            issues.append(f"Ambiguous Raw Data match ({len(candidates)} rows): {label}.")
            continue
        pairs[candidates[0]].append(source)
    return sorted(pairs.items()), issues


def selection_coordinates(raw, spectra, *, verify_timestamp):
    """Snapshot unambiguous Raw Data coordinates for Copy WKB Selection."""
    if raw is None or raw.empty or not raw.columns.is_unique:
        return {}
    columns = {normalized(c): c for c in raw}
    if not {"xmm", "ymm"} <= columns.keys():
        return {}
    try:
        pairs, _ = _raw_pairs(raw, spectra, {s.key for s in spectra},
                              verify_timestamp and "cursmefilepath" in columns,
                              coordinates={"fieldx", "fieldy"} <= columns.keys())
    except ValueError:
        return {}
    xy = raw[[columns["xmm"], columns["ymm"]]].astype("string").fillna("")
    return {source.key: xy.iloc[row].tolist() for row, sources in pairs for source in sources}


def group_rows_in_raw_order(raw, spectra, *, verify_timestamp=True):
    """Project matched spectra onto Raw order and retain all remaining spectra."""
    if raw is None or raw.empty or not raw.columns.is_unique or not spectra:
        return None
    columns = {normalized(column) for column in raw}
    positions = {source.key: row for row, source in enumerate(spectra)}
    try:
        pairs, _ = _raw_pairs(raw, spectra, positions, verify_timestamp and "cursmefilepath" in columns,
                              coordinates={"fieldx", "fieldy"} <= columns)
    except ValueError:
        return None
    ordered = [positions[sources[0].key] for _, sources in pairs if len(sources) == 1]
    if not ordered:
        return None
    matched = set(ordered)
    return (*ordered, *(row for row in range(len(spectra)) if row not in matched))


def build_spectra_info(raw, reference, spectra, *, checked_keys, visible_keys=None,
                       verify_timestamp=True, flags=None, reference_columns=None, imported=None):
    """Return original Raw-order tables, or natural SME order without Raw Data.

    Matching uses Wafer/Lot/PAD/Die/FIELD X/FIELD Y, optionally disambiguated by
    the filename time from Raw Data. Each required SME must match exactly one
    raw row and no two required SMEs may consume the same row. With no Raw Data,
    source_rows refers to the input spectra positions; Reference is not paired.
    XY always comes from SME coordinates, with missing values left empty.
    """
    spectra = tuple(spectra)
    visible = {s.key for s in spectra} if visible_keys is None else set(visible_keys)
    required = set(checked_keys) | visible
    flags = flags or {}
    raw_order = raw is not None and not raw.empty
    if raw_order:
        pairs, issues = _raw_pairs(raw, spectra, required, verify_timestamp)
    else:
        pairs = [(row, [source]) for row, source in sorted(enumerate(spectra), key=lambda item: item[1].sort_key)
                 if source.key in required]
        issues, reference = [], pd.DataFrame()
    records, rows, coordinates, keys = [], [], [], []
    # SME metadata owns these report fields even when Reference supplies aliases.
    ref_positions = []
    for column, name in enumerate(reference.columns):
        key = normalized(name)
        if key not in _REPORT_FIELD_KEYS and key.removeprefix("ref") not in _REPORT_FIELD_KEYS:
            ref_positions.append(column)
    available_reference_columns = tuple(reference.columns[column] for column in ref_positions)
    if reference_columns is not None:
        ref_positions = [column for column in ref_positions if reference.columns[column] in reference_columns]
    reference = reference.iloc[:, ref_positions]
    ref_columns = list(reference.columns)
    for row, sources in pairs:
        if len(sources) != 1:
            issues.append(f"Ambiguous spectra: {len(sources)} files match Raw Data row {row + 1}; select one measurement.")
            continue
        source = sources[0]
        if source.key not in visible:
            continue
        identity = source.identity
        records.append([identity.wafer, identity.lot, identity.tool_sn, identity.pad, identity.die_seq,
                        identity.field_x, identity.field_y, spectrum_time(source), "Accuracy",
                        *[reference.iat[row, i] if row < len(reference) else "" for i in range(len(ref_columns))],
                        flags.get(source.key, 0)])
        coordinates.append([identity.wafer, identity.lot, identity.pad, identity.die_seq,
                            identity.field_x, identity.field_y, source.x_mm, source.y_mm])
        rows.append(row)
        keys.append(source.key)
    frame = pd.DataFrame(records, columns=[*INFO_COLUMNS, *ref_columns, "Test Flag"])
    if imported:
        for name, values in imported.items():
            original = frame[name].tolist() if name in frame else [""] * len(keys)
            frame[name] = [values.get(key, value) for key, value in zip(keys, original)]
        frame["Test Flag"] = frame.pop("Test Flag")
        available_reference_columns = tuple(dict.fromkeys((*available_reference_columns, *imported)))
    return SpectraInfo(frame,
                       tuple(rows), tuple(issues), pd.DataFrame(coordinates, columns=XY_COLUMNS),
                       raw_order, tuple(keys), available_reference_columns)
