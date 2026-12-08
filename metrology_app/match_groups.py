"""Source-preserving measurement classification and one paired row projection."""
from collections import Counter
from copy import copy
from decimal import Decimal, InvalidOperation
from functools import cached_property, lru_cache
from threading import current_thread, main_thread, local

import json
from uuid import uuid4
import weakref

import numpy as np
import pandas as pd

from .data import trim_trailing_blank_rows
from .measurements import Measurement, default_identity_columns, detect_measurements


def _copy_state_value(value):
    """Copy only the containers of one grouping value; scalars stay shared."""
    if isinstance(value, dict):
        if all(map(str.__instancecheck__, value.values())):
            return value.copy()
        return {key: _copy_state_value(item) for key, item in value.items()}
    if isinstance(value, list):
        if all(map(str.__instancecheck__, value)):
            return value.copy()
        return [_copy_state_value(item) for item in value]
    if isinstance(value, tuple):
        if all(map(str.__instancecheck__, value)):
            return value
        return tuple(_copy_state_value(item) for item in value)
    return value


def copy_group_state(state):
    """Detach a grouping state without the generic deep-copy machinery.

    ``group_state`` normalizes nested lists, dicts and record tables in place,
    so it must not alias the caller's draft state. Copying just the containers
    keeps large participation lists (one record per paired row) cheap.
    """
    return {key: _copy_state_value(value) for key, value in state.items()}


DEFAULT_FLAGS = ("0", "1", "-1")
DEFAULT_MARK_NAMES = ("Old", "New")


def normalized_mark_values(state):
    """Ordered Mark names; the first entry also catches unassigned wafers."""
    values = state.get("mark_values")
    if values is None:
        # Workbooks written before Marks were free-form used exactly Old/New.
        # Keeping those ids lets their saved group keys keep resolving.
        names = state.get("mark_names")
        names = names if isinstance(names, dict) else {}
        return [
            {"id": key, "name": str(names.get(key, key)).strip() or key}
            for key in DEFAULT_MARK_NAMES
        ]
    if not isinstance(values, list) or not values:
        raise ValueError("Keep at least one Mark.")
    result, seen_ids, seen_names = [], set(), set()
    for spec in values:
        if not isinstance(spec, dict):
            raise ValueError("Invalid Mark definition.")
        key, name = str(spec.get("id", "")).strip(), str(spec.get("name", "")).strip()
        if not key or not name or key in seen_ids or name.casefold() in seen_names:
            raise ValueError("Marks need unique, non-empty ids and names.")
        seen_ids.add(key)
        seen_names.add(name.casefold())
        result.append({"id": key, "name": name})
    return result


def normalized_mark_rows(state):
    """Row ids explicitly assigned to a Mark; the rest fall back to the first."""
    known = {spec["id"] for spec in state["mark_values"]}
    rows = state.get("mark_rows")
    if rows is None:
        fallback = "New" if "New" in known else state["mark_values"][0]["id"]
        legacy = [str(item) for item in (state.get("new_rows") or [])]
        rows = {fallback: legacy} if legacy else {}
    if not isinstance(rows, dict):
        raise ValueError("Invalid Mark assignments.")
    result = {}
    for key, assigned in rows.items():
        key = str(key)
        if key not in known or not isinstance(assigned, (list, tuple)):
            raise ValueError("Mark assignments must reference a defined Mark.")
        result[key] = sorted({str(item) for item in assigned})
    return result


def flag_order(values):
    values = list(dict.fromkeys(values))
    return ([flag for flag in DEFAULT_FLAGS if flag in values]
            + [flag for flag in values if flag and flag not in DEFAULT_FLAGS]
            + ([""] if "" in values else []))


def normalized(value):
    return "".join(c.lower() for c in str(value) if c.isalnum())


def flag_value(value):
    if pd.isna(value) or not str(value).strip():
        return ""
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError(f"Invalid TestFlag {value!r}; enter an integer or leave blank.") from None
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError(f"Invalid TestFlag {value!r}; enter an integer or leave blank.")
    return "0" if not number else format(number, "f").split(".")[0]


def group_state(state=None):
    source = state or {}
    # Normalize the accepted state separately below: copying it here and again
    # recursively doubles the largest participation/Mark lists on every edit.
    state = copy_group_state(
        {key: value for key, value in source.items() if key != "applied"}
    )
    state.setdefault("enabled", False)
    state.setdefault("mark2_enabled", False)
    if type(state["mark2_enabled"]) is not bool:
        raise ValueError("Mark2 needs a checkbox value.")
    from .mark2 import config as mark2_config
    state["mark2"] = mark2_config(state.get("mark2"))
    if state["mark2_enabled"]:
        state["enabled"] = False
        state["mark_enabled"] = False
    # Old workbooks used Old/New unconditionally; files that never stored Mark
    # data must not switch Mark on by themselves.
    legacy_marks = any(key in state for key in ("mark_values", "mark_names", "mark_rows", "new_rows"))
    state.setdefault("mark_enabled", legacy_marks)
    if not isinstance(state["mark_enabled"], bool):
        raise ValueError("Mark needs a checkbox value.")
    if not isinstance(state.get("mark_names", {}), dict):
        raise ValueError("Mark names must be a mapping.")
    state["mark_values"] = normalized_mark_values(state)
    state["mark_rows"] = normalized_mark_rows(state)
    state.pop("mark_names", None)
    state.pop("new_rows", None)
    state.setdefault("head_names", {"0": "TestFlag 0", "1": "TestFlag 1", "-1": "Unknown"})
    for flag, default in (("0", "TestFlag 0"), ("1", "TestFlag 1"), ("-1", "Unknown")):
        state["head_names"].setdefault(flag, default)
    state["head_names"] = {str(flag): str(name).strip() or f"TestFlag {flag}"
                           for flag, name in state["head_names"].items()}
    state.setdefault("identity_columns", None)
    state.setdefault("filters", [])
    state.setdefault("sort", [])
    state.setdefault("trend_order", "groups")
    # "Current table order" was folded into "Original row order": a saved table
    # order is still a row order, so keep it defined instead of resetting it.
    if state["trend_order"] == "table":
        state["trend_order"] = "original"
    elif state["trend_order"] not in ("groups", "original", "wafers"):
        state["trend_order"] = "groups"
    if (state["enabled"] or state["mark_enabled"]) and state["trend_order"] == "wafers":
        state["trend_order"] = "groups"
    state.setdefault("radius_order", False)
    state.setdefault("radius_basis", "absolute")
    if type(state["radius_order"]) is not bool or state["radius_basis"] not in ("absolute", "field"):
        raise ValueError("Invalid Wafer radius ordering settings.")
    wafer_order = state.get("wafer_source_order", ())
    if (not isinstance(wafer_order, (list, tuple))
            or any(not isinstance(key, (list, tuple)) or len(key) != 3
                   or any(not isinstance(value, str) for value in key) for key in wafer_order)):
        raise ValueError("Invalid original Wafer source order.")
    state.setdefault("group_order", [])
    state.setdefault("use_group_card", False)
    state.setdefault("combined_groups", [])
    state.setdefault("show_wafer_groups", [])
    if not isinstance(state["show_wafer_groups"], list) or any(not isinstance(key, str) for key in state["show_wafer_groups"]):
        raise ValueError("Invalid Group wafer-label settings.")
    state.setdefault("data_selection", None)
    selection = state["data_selection"]
    if selection is not None:
        if not isinstance(selection, dict) or not isinstance(selection.get("records"), list) or not isinstance(selection.get("excluded"), list):
            raise ValueError("Invalid data participation state.")
        if type(selection.get("hide_excluded", False)) is not bool:
            raise ValueError("Hide excluded rows needs a checkbox value.")
        records = selection["records"]
        if any(not isinstance(record, dict) or not isinstance(record.get("id"), str)
               or not isinstance(record.get("key"), str) for record in records):
            raise ValueError("Invalid source row identities.")
        ids = [record["id"] for record in records]
        keys = [record["key"] for record in records]
        id_set = set(ids)
        if (len(ids) != len(id_set) or len(keys) != len(set(keys))
                or any(not isinstance(value, str) or value not in id_set for value in selection["excluded"])):
            raise ValueError("Data participation needs unique source row identities.")
    mark_ids = {*(spec["id"] for spec in state["mark_values"]), "All"}
    seen_ids, seen_names = set(), set()
    for spec in state["combined_groups"]:
        if not isinstance(spec, dict):
            raise ValueError("Invalid combined Group definition.")
        key, name, members = spec.get("id"), str(spec.get("name", "")).strip(), spec.get("members", [])
        if (not isinstance(key, str) or not key.startswith("combined:") or key in seen_ids
                or not name or name.casefold() in seen_names or not isinstance(members, list)
                or any(not isinstance(m, str) or ":" not in m or m.split(":", 1)[0] not in mark_ids for m in members)
                or len(set(members)) < 2):
            raise ValueError("Combined Groups need a unique name, ID and at least two base Groups.")
        spec["name"] = name
        seen_ids.add(key)
        seen_names.add(name.casefold())
    for spec in state["filters"] + state["sort"]:
        if spec.get("table") == "order" and spec.get("column") == "Age":
            spec["column"] = "Mark"
            if spec.get("values") is not None:
                names = {spec["id"]: spec["name"] for spec in state["mark_values"]}
                spec["values"] = [names.get(value, value) for value in spec["values"]]
    if "applied" in source:
        state["applied"] = group_state(source["applied"])
    return state


def applied_state(state):
    return group_state(state.get("applied", state) if state else None)


# One analysis run asks for the same frame's identities several times (plan,
# participation and the Preview/Final guard). Cached entries hold a weak
# reference, so a replaced frame can never be served its predecessor's ids.
_ROW_IDS_CACHE = []
_ROW_IDS_CACHE_LIMIT = 6



_THREAD_CACHE = local()


def _thread_cache():
    # GUI cache behavior stays unchanged. Worker snapshots never reorder or
    # retain entries owned by another thread during pandas/NumPy calls.
    if current_thread() is main_thread():
        return _ROW_IDS_CACHE
    if not hasattr(_THREAD_CACHE, "entries"):
        _THREAD_CACHE.entries = []
    return _THREAD_CACHE.entries


def _cached_row_ids(frame):
    cache = _thread_cache()
    length, columns = len(frame), tuple(frame.columns)
    for index, (reference, cached_length, cached_columns, ids) in enumerate(cache):
        if reference() is frame and cached_length == length and cached_columns == columns:
            if index:
                cache.insert(0, cache.pop(index))
            return ids
    return None


def _remember_row_ids(frame, ids):
    cache = _thread_cache()
    try:
        reference = weakref.ref(frame)
    except TypeError:  # pragma: no cover - pandas frames always allow weak refs
        return
    cache.insert(0, (reference, len(frame), tuple(frame.columns), ids))
    del cache[_ROW_IDS_CACHE_LIMIT:]


def wafer_identity_keys(raw):
    """Wafer / Lot / PAD presentation identities, never participation IDs."""
    names = {normalized(c): c for c in raw}
    columns = [next((names[name] for name in aliases if name in names), None)
               for aliases in (("waferid", "wafer", "waferno"),
                               ("lotid", "lot", "lotno"), ("padname", "pad"))]
    if columns[0] is None:
        return None
    values = [raw[column].fillna("").astype(str).str.strip().to_numpy()
              if column is not None else [""] * len(raw) for column in columns]
    return tuple(zip(*values))


def row_identity_columns(raw):
    aliases = {normalized(c): c for c in raw}
    columns = [aliases[key] for key in ("waferid", "lotid", "padname", "dieseq") if key in aliases]
    return columns or [c for c in raw if normalized(c) == "cursmefilepath"]


def reuse_row_ids(previous, current):
    """Reuse immutable positional identities only after comparing their inputs."""
    if len(previous) != len(current) or not previous.columns.equals(current.columns):
        return
    columns = row_identity_columns(current)
    if columns and not previous[columns].equals(current[columns]):
        return
    _remember_row_ids(current, row_ids(previous))


@lru_cache(maxsize=16384)
def _encoded_row_id(columns, values, ordinal):
    return json.dumps([columns, values, ordinal], ensure_ascii=False)


@lru_cache(maxsize=6)
def _encoded_row_ids(columns, values):
    """Bounded immutable identities shared by equal source snapshots."""
    seen, ids = Counter(), []
    for key in values:
        ordinal = seen[key]
        seen[key] += 1
        ids.append(_encoded_row_id(columns, key, ordinal))
    return tuple(ids)


def row_ids(raw):
    """Identity plus occurrence preserves assignments across regrouping and Final.

    Source position is only used when no identifying columns are available.
    Neither displayed row order nor user-facing head names enter the identity.
    Frames are immutable snapshots here: replacing a table builds a new frame,
    so identities may be reused until that frame is gone.
    """
    from .wafer_id_mapping import original_raw
    raw = original_raw(raw)
    cached = _cached_row_ids(raw)
    if cached is not None:
        return cached
    columns = row_identity_columns(raw)
    if columns:
        identity = raw[columns].fillna("").astype(str)
        values = tuple(zip(*(identity[column].str.strip() for column in columns)))
    else:
        values = tuple(("row", str(position)) for position in range(len(raw)))
    ids = _encoded_row_ids(tuple(columns), values)
    _remember_row_ids(raw, ids)
    return ids


def filter_mask(series, spec):
    text = series.fillna("").astype(str).str.strip()
    mask = np.ones(len(text), dtype=bool)
    if spec.get("values") is not None:
        mask &= text.isin([str(v) for v in spec["values"]]).to_numpy()
    if spec.get("query"):
        mask &= text.str.contains(str(spec["query"]), case=False, regex=False).to_numpy()
    numeric = pd.to_numeric(series, errors="coerce")
    for key, operation in (("minimum", numeric.ge), ("maximum", numeric.le)):
        if spec.get(key) not in (None, ""):
            mask &= operation(float(spec[key])).to_numpy()
    return mask


@lru_cache(maxsize=16384)
def _participation_identity(key):
    """Read the saved row identity with an equivalent integer Die Seq spelling."""
    from .selection_script import canonical_die

    try:
        columns, values, _ordinal = json.loads(key)
    except (TypeError, ValueError):
        return None
    if (not isinstance(columns, list) or not isinstance(values, list)
            or len(columns) != len(values)
            or not all(isinstance(value, str) for value in (*columns, *values))):
        return None
    for position, column in enumerate(columns):
        if normalized(column) == "dieseq":
            try:
                values[position] = canonical_die(values[position])
            except (ArithmeticError, ValueError):
                return None
            return tuple(columns), tuple(values)
    return None


def match_source_ids(keys, previous):
    """Match literal keys first, then try a Die Seq alias if both sides are unambiguous."""
    matches = [previous.get(key) for key in keys]
    if not previous or all(matches):
        return matches
    claimed = {identifier for identifier in matches if identifier}
    if claimed == set(previous.values()):
        return matches
    candidates = {}
    for key, identifier in previous.items():
        identity = _participation_identity(key)
        if identity is not None:
            candidates.setdefault(identity, set()).add(identifier)
    identities = [_participation_identity(key) for key in keys]
    counts = Counter(identities)
    for position, (identifier, identity) in enumerate(zip(matches, identities)):
        alternatives = candidates.get(identity)
        if not identifier and alternatives and len(alternatives) == 1 and counts[identity] == 1:
            candidate = next(iter(alternatives))
            if candidate not in claimed:
                matches[position] = candidate
    return matches


def stage_rows_align(preview, final):
    """Allow equivalent Die Seq text while preserving positional classifications."""
    preview_keys, final_keys = row_ids(preview), row_ids(final)
    if preview_keys == final_keys:
        return True
    return (len(preview_keys) == len(final_keys)
            and match_source_ids(final_keys, dict(zip(preview_keys, preview_keys))) == list(preview_keys))


def participation_ids(raw, selection):
    """Persisted record IDs survive value edits and display sorting; new rows opt in."""
    previous = {record["key"]: record["id"] for record in (selection or {}).get("records", [])}
    return tuple(identifier or uuid4().hex for identifier in match_source_ids(row_ids(raw), previous))


def missing_excluded_records(previous, records):
    """Retain unchecked identities that are temporarily absent from the table."""
    if not previous or not previous["excluded"]:
        return []
    keys = {record["key"] for record in records}
    ids = {record["id"] for record in records}
    excluded = set(previous["excluded"])
    return [dict(record) for record in previous["records"]
            if record["id"] in excluded and record["id"] not in ids and record["key"] not in keys]


@lru_cache(maxsize=6)
def _encoded_source_keys(keys, paths):
    return tuple(json.dumps([key, path], ensure_ascii=False) for key, path in zip(keys, paths))


def participation_source_keys(frame):
    """A file path, when present, distinguishes separately imported measurements."""
    keys = row_ids(frame)
    path = next((column for column in frame if normalized(column) == "cursmefilepath"), None)
    if path is None:
        return keys
    values = tuple(frame[path].fillna("").astype(str).str.strip())
    return _encoded_source_keys(keys, values)


def participation_rows(raw, selection):
    if selection is None or not selection.get('excluded', []):
        return tuple(range(len(raw)))
    excluded = set((selection or {}).get("excluded", []))
    return tuple(i for i, key in enumerate(participation_ids(raw, selection)) if key not in excluded)


def trim_match_raw_tail(frame, selection, *, previous=None):
    """Keep an unchecked Raw record's pairing slot when its cells are cleared."""
    populated = trim_trailing_blank_rows(frame)
    excluded = set((selection or {}).get("excluded", ()))
    if len(populated) == len(frame) or not excluded:
        return populated
    # During a positional edit the old identity is authoritative. A saved
    # table already records the blank row's identity and exclusion together.
    source = frame if previous is None else previous
    records = {record["key"]: record["id"] for record in selection["records"]}
    identifiers = match_source_ids(row_ids(source), records)
    for row in range(min(len(source), len(frame)) - 1, len(populated) - 1, -1):
        if identifiers[row] in excluded:
            return frame.iloc[:row + 1]
    return populated


class GroupPlan:
    """Resolve inclusion, table order and grouped Trend spans from complete sources."""

    def __init__(self, raw, test_flags=None, state=None, reference=None, *, wafer_excluded=()):
        self.raw = raw
        self.reference = reference if reference is not None else pd.DataFrame(index=range(len(raw)))
        self.state = applied_state(state)
        from .mark2 import labels_for_raw
        self.mark2_enabled = self.state["mark2_enabled"]
        self.mark2_labels = (labels_for_raw(raw, self.state["mark2"])
                             if self.mark2_enabled and len(raw) else ())
        self.ids = row_ids(raw)
        self.wafer_excluded = frozenset(wafer_excluded)
        self.mark_enabled = self.state["mark_enabled"]
        if "flags" in self.state:
            test_flags = pd.DataFrame({"TestFlag": self.state["flags"]})
        if test_flags is None:
            column = next((c for c in raw if normalized(c) == "testflag"), None)
            test_flags = raw[[column]] if column else pd.DataFrame()
        if len(test_flags) > len(raw):
            raise ValueError("TestFlag has more rows than Raw Data. Keep the three tables row-aligned.")
        values = test_flags.iloc[:, 0].tolist() if len(test_flags.columns) else []
        values += [""] * (len(raw) - len(values))
        selected = set(participation_rows(raw, self.state["data_selection"]))
        parsed_values = {}
        def parsed_flag(i, value):
            try:
                # A workbook usually repeats a few flags over thousands of
                # rows. Keep type in the key: numeric NaN is blank, "nan" is invalid.
                key = (type(value), str(value))
                if key not in parsed_values:
                    parsed_values[key] = flag_value(value)
                return parsed_values[key]
            except ValueError:
                if i in selected and i not in self.wafer_excluded:
                    raise
                return ""
        self.flags = tuple(parsed_flag(i, value) for i, value in enumerate(values))
        names = [self.head(flag) for flag in dict.fromkeys(self.flags) if flag]
        if len(set(names)) != len(names):
            raise ValueError("Head names must be distinct.")
        has_flags = any(flag for flag in self.flags)
        # Stored TestFlags matter only when Head groups is enabled. Mark can
        # group independently without deleting the retained Head assignments.
        head_groups = bool(self.state["enabled"]) and has_flags
        mark_groups = self.mark_enabled and not head_groups
        self.head_groups = head_groups
        self.mark_only = mark_groups
        self.enabled = head_groups or mark_groups
        self.mark_values = tuple(self.state["mark_values"])
        self.mark_names = {spec["id"]: spec["name"] for spec in self.mark_values}
        self.fallback_mark = self.mark_values[0]["id"]
        assigned = {}
        for mark_id, assigned_ids in self.state["mark_rows"].items():
            for row_id in assigned_ids:
                assigned[row_id] = mark_id
        marked = match_source_ids(self.ids, dict(zip(assigned, assigned))) if assigned else self.ids
        self.marks = tuple(assigned.get(row_id, self.fallback_mark) for row_id in marked)
        self.row_groups = tuple(
            f"{mark if self.mark_enabled else 'All'}:{'' if mark_groups else flag}"
            for mark, flag in zip(self.marks, self.flags)
        )
        labels = {key: self.label(key) for key in set(self.row_groups)}
        self.labels = tuple(labels[key] for key in self.row_groups)
        self.order_frame = pd.DataFrame({"TestFlag": values,
                                         "Head": [self.head(flag) if head_groups else "" for flag in self.flags],
                                         "Mark": [self.mark_names[mark] if self.mark_enabled else ""
                                                  for mark in self.marks],
                                         "Group": self.labels if self.enabled else [""] * len(raw)})
        mask = np.ones(len(raw), dtype=bool)
        for spec in self.state["filters"]:
            if not self.mark_enabled and spec.get("table") == "order" and spec.get("column") == "Mark":
                continue
            series = self.column(spec)
            if series is None:
                if self.state["data_selection"] is not None:
                    continue  # A missing display-filter column cannot veto analysis participation.
                raise ValueError(f"Filter column unavailable: {spec.get('table')} / {spec.get('column')}")
            if (not self.mark_enabled and spec.get("table") == "order"
                    and spec.get("column") == "Group" and spec.get("values") is not None):
                heads = {self.label(f"{age}:{flag}"): self.head(flag)
                         for age in self.mark_names for flag in dict.fromkeys(self.flags)}
                spec = {**spec, "values": [heads.get(value, value) for value in spec["values"]]}
            mask &= filter_mask(series, spec)
        self.visible_rows = tuple(int(i) for i in np.flatnonzero(mask))
        self.point_selected_rows = (tuple(sorted(selected)) if self.state["data_selection"] is not None else self.visible_rows)
        self.included_rows = (tuple(row for row in self.point_selected_rows if row not in self.wafer_excluded)
                              if self.wafer_excluded else self.point_selected_rows)
        # Sort the complete source once: view filters must not silently remove
        # participating records from the "Current table order" Trend.
        displayed = pd.DataFrame(index=(range(len(raw)) if self.state["data_selection"] is not None else list(self.visible_rows)))
        ascending = []
        for i, spec in enumerate(self.state["sort"]):
            if not self.mark_enabled and spec.get("table") == "order" and spec.get("column") == "Mark":
                continue
            series = self.column(spec)
            if series is None:
                continue
            text = series.fillna("").astype(str).str.strip()
            numeric = pd.to_numeric(text, errors="coerce")
            displayed[str(i)] = numeric if numeric.notna().sum() == text.ne("").sum() else text
            ascending.append(not spec.get("descending", False))
        if len(displayed.columns):
            displayed = displayed.sort_values(list(displayed.columns), ascending=ascending, kind="stable", na_position="last")
        visible = set(self.visible_rows)
        participating = set(self.included_rows)
        self.display_rows = tuple(int(i) for i in displayed.index if i in visible)
        self.analysis_table_rows = tuple(int(i) for i in displayed.index if i in participating)
        names = {normalized(c): c for c in raw}
        wafer = next((names[c] for c in ("waferid", "wafer", "waferno") if c in names), None)
        columns = self.state["identity_columns"]
        if columns is None:
            columns = default_identity_columns(raw, wafer, names.get("lotid"), names.get("padname"))
        columns = [c for c in columns if c in raw]
        primary = wafer if wafer in columns else (columns[0] if columns else None)
        self.identity_columns = columns
        self.measurements = detect_measurements(raw, primary, columns, use_die_seq=False) if primary else []
        assigned = {row for measurement in self.measurements for row in measurement.rows}
        missing = tuple(i for i in range(len(raw)) if i not in assigned)
        if missing:
            self.measurements.append(Measurement("unassigned", "", "", "", missing,
                                                 "Identity pending", "No selected primary identity value."))
        configured = self.state["group_order"]
        if configured == [f"{mark}:{flag}" for mark in self.mark_names for flag in (*DEFAULT_FLAGS, "")]:
            configured = []  # Extend the previous default without altering the saved editing state.
        marks = tuple(self.mark_names) if self.mark_enabled else ("All",)
        flags = flag_order(self.flags) if head_groups else ([""] if mark_groups else [])
        candidates = [f"{mark}:{flag}" for mark in marks for flag in flags]
        order = list(dict.fromkeys(
            [key for key in configured if key in candidates] + candidates
        ))
        self.group_keys = tuple(key for key in order if self.rows(key))
        self.plot_group_keys = self.group_keys + tuple(spec["id"] for spec in self.state["combined_groups"])

    def rebind_sources(self, raw, reference):
        """Reuse classification only after proving its source dependencies unchanged."""
        if (self.state["filters"] or self.state["sort"] or len(raw) != len(self.raw)
                or not raw.columns.equals(self.raw.columns) or not raw.index.equals(self.raw.index)
                or (reference is not self.reference and not reference.equals(self.reference))):
            return None
        aliases = {"waferid", "wafer", "waferno", "lotid", "lot", "lotno", "padname", "pad",
                   "dieseq", "cursmefilepath", "testflag"}
        mark2_columns = ({normalized(c) for c in self.state["mark2"]["identity_columns"]}
                         if self.mark2_enabled else set())
        columns = [column for column in raw
                   if column in self.identity_columns or normalized(column) in aliases
                   or normalized(column) in mark2_columns]
        if columns and not raw[columns].equals(self.raw[columns]):
            return None
        result = copy(self)
        result.raw, result.reference = raw, reference
        result.__dict__.pop("_wafer_radius", None)
        reuse_row_ids(self.raw, raw)
        return result

    def head(self, flag):
        return self.state["head_names"].get(flag, f"TestFlag {flag}" if flag else "Not provided")

    def label(self, key, *, multiline=False):
        if key.startswith("combined:"):
            return next(spec["name"] for spec in self.state["combined_groups"] if spec["id"] == key)
        if key == "all":
            return getattr(self, "scope_label", "") or "All"
        if ":" not in key:
            # A bare Mark key selects one Mark across every TestFlag.
            return f"{self.mark_names[key]} All" if key in self.mark_names else self.head(key)
        mark, flag = key.split(":", 1)
        if mark == "All":
            return self.head(flag)
        if not flag and self.mark_only:
            # Grouped by Mark alone: the TestFlag column is not part of the name.
            return self.mark_names[mark]
        separator = "\n" if multiline else " "
        return f"{self.mark_names[mark]}{separator}{self.head(flag)}"

    def column(self, spec):
        frame = {"raw": self.raw, "reference": self.reference, "order": self.order_frame}.get(spec.get("table"))
        if frame is None or spec.get("column") not in frame:
            return None
        series = frame[spec["column"]].reset_index(drop=True)
        return series.reindex(range(len(self.raw))) if len(series) != len(self.raw) else series

    def rows(self, key="all"):
        if key.startswith("combined:"):
            spec = next((s for s in self.state["combined_groups"] if s["id"] == key), None)
            allowed = set(row for member in spec["members"] for row in self.rows(member)) if spec else set()
            return tuple(row for row in self.included_rows if row in allowed)
        if key == "all":
            return self.included_rows
        if ":" not in key:
            if not self.mark_enabled or key not in self.mark_names:
                return ()
            return tuple(i for i in self.included_rows if self.marks[i] == key)
        return tuple(i for i in self.included_rows if self.row_groups[i] == key)

    @property
    def sorts_wafer_radius(self):
        order = self.state["trend_order"]
        return self.state["radius_order"] and (order == "wafers" or (self.enabled and order == "groups"))

    @cached_property
    def _wafer_radius(self):
        from .data import coordinate_name, coordinates
        from .reference_alignment import MM_PER_COORDINATE_UNIT, infer_alignment_columns

        columns = infer_alignment_columns(self.raw)
        field = self.state["radius_basis"] == "field"
        x, y = (columns.field_x, columns.field_y) if field else (columns.x, columns.y)
        if x is None or y is None or not self.raw.columns.is_unique:
            return None
        xy = coordinates(self.raw, x, y)
        if not field and x != y:
            scales = [MM_PER_COORDINATE_UNIT.get(coordinate_name(column)[1:])
                      for column in (x, y)]
            if scales[0] is not None and scales[1] is not None and scales[0] != scales[1]:
                xy = xy * scales
        values = np.hypot(xy["x"].to_numpy(float), xy["y"].to_numpy(float))
        return np.where(np.isfinite(values), values, np.inf)

    def trend_spans(self, key="all", *, collect_wafers=False):
        """One continuous ordinal axis, with source-aligned wafer and group spans.

        ``collect_wafers`` draws the readable Wafer order without changing the
        saved Trend order; an expanded panel uses it for its own display.
        """
        allowed = set(self.rows(key))
        if not allowed:
            return []
        if self.mark2_enabled:
            from .mark2 import ordered_rows
            return [{"group": "all", "label": "Mark2", "rows": ordered_rows(allowed, self.mark2_labels, self.state["mark2"])}]
        order = "wafers" if collect_wafers else self.state["trend_order"]
        if order == "wafers":
            buckets = {}
            keys = wafer_identity_keys(self.raw)
            if keys is not None:
                # Scan the complete source: excluding a first observation must
                # not change the original order of its Wafer identity.
                for row, identity in enumerate(keys):
                    buckets.setdefault(identity, []).append(row)
            else:
                buckets[()] = list(self.included_rows)
            radius = self._wafer_radius if keys is not None and self.sorts_wafer_radius else None
            source_order = {tuple(key): index for index, key in enumerate(self.state.get("wafer_source_order", ()))}
            identities = sorted(buckets, key=lambda key: source_order.get(key, len(source_order))) if source_order else buckets
            spans, previous = [], None
            for identity in identities:
                rows = buckets[identity]
                if radius is not None:
                    rows = sorted(rows, key=radius.__getitem__)
                for row in rows:
                    if row not in allowed:
                        continue
                    group = self.row_groups[row]
                    boundary = (identity, group if self.enabled else "")
                    if not spans or previous != boundary:
                        wafer = identity[0] if identity else ""
                        spans.append({"group": group,
                                      "label": self.label(group) + ("\n" + wafer if wafer else ""),
                                      "rows": []})
                    spans[-1]["rows"].append(row)
                    previous = boundary
            return spans
        if order == "original":
            rows = [i for i in self.included_rows if i in allowed]
            spans = []
            identities = {row: (measurement.key, measurement.label)
                          for measurement in self.measurements for row in measurement.rows}
            previous = None
            for row in rows:
                label = self.row_groups[row]
                identity, wafer = identities.get(row, ("", ""))
                boundary = (label, identity)
                if not spans or previous != boundary:
                    spans.append({"group": label, "label": self.label(label) + ("\n" + wafer if wafer else ""), "rows": []})
                spans[-1]["rows"].append(row)
                previous = boundary
            return spans
        from .data import die_sequence_column
        die = die_sequence_column(self.raw.columns)
        die_values = pd.to_numeric(self.raw[die], errors="coerce").to_numpy(float) if die else None
        radius = self._wafer_radius if self.sorts_wafer_radius else None
        spans = []
        for group in self.group_keys:
            group_rows = set(self.rows(group)) & allowed
            for measurement in self.measurements:
                rows = [i for i in measurement.rows if i in group_rows]
                if die_values is not None and rows:
                    rows = [rows[i] for i in np.argsort(die_values[rows], kind="stable")]
                if radius is not None:
                    rows.sort(key=radius.__getitem__)
                if rows:
                    spans.append({"group": group, "label": f"{self.label(group)}\n{measurement.label}", "rows": rows})
        return spans
