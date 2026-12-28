"""Reusable, explicit row matching for Archive Builder and SPMToolBOX.

A profile defines the columns on both sides, an exact/fuzzy rule per column,
optional business-specific value equivalences, and a duplicate-row policy.  The
module deliberately has no Qt or pandas dependency so matching can be tested
with plain dictionaries and reused by both windows.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Sequence


EXACT = "exact"
FUZZY = "fuzzy"
DUPLICATE_POLICIES = ("merge", "error")
_SEPARATOR_CHARS = "_-.\\/()[]{}:;"
_NUMERIC_RE = re.compile(
    r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$"
)


@dataclass(frozen=True, slots=True)
class FieldMapping:
    """One required component of the composite match key."""

    left_column: str
    right_column: str
    mode: str = FUZZY

    def normalised(self) -> "FieldMapping":
        mode = str(self.mode).strip().lower()
        return FieldMapping(
            str(self.left_column).strip(),
            str(self.right_column).strip(),
            mode if mode in (EXACT, FUZZY) else FUZZY,
        )


@dataclass(frozen=True, slots=True)
class ValueAliasRule:
    """Business values treated as equal for one fuzzy field mapping.

    Values on the same side are alternatives, e.g. left ``array`` and right
    ``array1|array(1)``.  Aliases never apply to exact fields.
    """

    mapping_index: int
    left_values: tuple[str, ...]
    right_values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MatchOptions:
    ignore_case: bool = True
    ignore_spaces: bool = True
    ignore_separators: bool = True
    numeric_equivalence: bool = True


@dataclass(frozen=True, slots=True)
class MatchProfile:
    mappings: tuple[FieldMapping, ...]
    aliases: tuple[ValueAliasRule, ...] = ()
    options: MatchOptions = field(default_factory=MatchOptions)
    duplicate_policy: str = "merge"
    name: str = "Custom match"
    version: int = 1

    def normalised(self) -> "MatchProfile":
        policy = str(self.duplicate_policy).strip().lower()
        # Legacy first-row profiles must never silently choose a duplicate.
        if policy == "first":
            policy = "error"
        return MatchProfile(
            mappings=tuple(item.normalised() for item in self.mappings),
            aliases=tuple(
                ValueAliasRule(
                    int(alias.mapping_index),
                    tuple(str(value).strip() for value in alias.left_values if str(value).strip()),
                    tuple(str(value).strip() for value in alias.right_values if str(value).strip()),
                )
                for alias in self.aliases
            ),
            options=self.options,
            duplicate_policy=policy if policy in DUPLICATE_POLICIES else "merge",
            name=str(self.name).strip() or "Custom match",
            version=int(self.version or 1),
        )

    def validate(self, left_columns: Sequence[str] = (), right_columns: Sequence[str] = ()) -> "MatchProfile":
        profile = self.normalised()
        if not profile.mappings:
            raise ValueError("Add at least one field mapping.")
        left_known = set(map(str, left_columns))
        right_known = set(map(str, right_columns))
        seen = set()
        for index, mapping in enumerate(profile.mappings, 1):
            if not mapping.left_column or not mapping.right_column:
                raise ValueError(f"Mapping {index}: choose both columns.")
            if left_known and mapping.left_column not in left_known:
                raise ValueError(f"Mapping {index}: unknown left column {mapping.left_column!r}.")
            if right_known and mapping.right_column not in right_known:
                raise ValueError(f"Mapping {index}: unknown REF column {mapping.right_column!r}.")
            pair = (mapping.left_column, mapping.right_column)
            if pair in seen:
                raise ValueError(f"Mapping {index}: duplicate field pair {pair!r}.")
            seen.add(pair)
        for alias in profile.aliases:
            if not 0 <= alias.mapping_index < len(profile.mappings):
                raise ValueError(f"Value alias refers to missing mapping {alias.mapping_index + 1}.")
            if profile.mappings[alias.mapping_index].mode == EXACT:
                raise ValueError(
                    f"Value alias {alias.mapping_index + 1}: aliases require fuzzy mode."
                )
            if not alias.left_values or not alias.right_values:
                raise ValueError(f"Value alias {alias.mapping_index + 1}: both sides need values.")
        return profile

    def to_dict(self) -> dict:
        profile = self.normalised()
        return {
            "version": profile.version,
            "name": profile.name,
            "duplicate_policy": profile.duplicate_policy,
            "options": {
                "ignore_case": profile.options.ignore_case,
                "ignore_spaces": profile.options.ignore_spaces,
                "ignore_separators": profile.options.ignore_separators,
                "numeric_equivalence": profile.options.numeric_equivalence,
            },
            "mappings": [
                {
                    "left_column": item.left_column,
                    "right_column": item.right_column,
                    "mode": item.mode,
                }
                for item in profile.mappings
            ],
            "aliases": [
                {
                    "mapping": alias.mapping_index,
                    "left_values": list(alias.left_values),
                    "right_values": list(alias.right_values),
                }
                for alias in profile.aliases
            ],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "MatchProfile":
        if not isinstance(data, dict):
            raise ValueError("Match profile must be a JSON object.")
        options = data.get("options") or {}
        mappings = []
        for item in data.get("mappings") or ():
            mappings.append(FieldMapping(
                left_column=str(item.get("left_column", "")),
                right_column=str(item.get("right_column", "")),
                mode=str(item.get("mode", FUZZY)),
            ))
        aliases = []
        for item in data.get("aliases") or ():
            aliases.append(ValueAliasRule(
                mapping_index=int(item.get("mapping", item.get("mapping_index", 0))),
                left_values=tuple(str(value) for value in item.get("left_values") or ()),
                right_values=tuple(str(value) for value in item.get("right_values") or ()),
            ))
        return cls(
            mappings=tuple(mappings),
            aliases=tuple(aliases),
            options=MatchOptions(
                ignore_case=bool(options.get("ignore_case", True)),
                ignore_spaces=bool(options.get("ignore_spaces", True)),
                ignore_separators=bool(options.get("ignore_separators", True)),
                numeric_equivalence=bool(options.get("numeric_equivalence", True)),
            ),
            duplicate_policy=str(data.get("duplicate_policy", "merge")),
            name=str(data.get("name", "Custom match")),
            version=int(data.get("version", 1)),
        ).normalised()

    def label(self) -> str:
        return " + ".join(
            f"{item.left_column}↔{item.right_column} ({item.mode})"
            for item in self.mappings
        )


@dataclass(slots=True)
class TableMatchReport:
    """Candidate and selected REF rows for every left/Results row."""

    candidates: list[tuple[int, ...]]
    selected: list[tuple[int, ...]]
    reasons: list[str]
    duplicate_policy: str = "merge"

    @property
    def matched(self) -> int:
        return sum(bool(rows) for rows in self.selected)

    @property
    def unmatched(self) -> int:
        return len(self.selected) - self.matched

    @property
    def rejected_duplicates(self):
        return {i: hits for i, hits in enumerate(self.candidates)
                if len(hits) > 1 and not self.selected[i]}

    @property
    def ambiguous(self) -> int:
        return sum(len(rows) > 1 for rows in self.candidates)

    def summary(self) -> str:
        total = len(self.selected)
        text = f"matched {self.matched}/{total} rows; {self.unmatched} unmatched"
        if self.ambiguous:
            text += f"; {self.ambiguous} with multiple REF candidates ({self.duplicate_policy})"
        return text


def split_values(text: object) -> tuple[str, ...]:
    """Split UI/JSON shorthand; use ``|`` so commas inside values stay safe."""
    return tuple(
        part.strip()
        for part in re.split(r"[|；\n]+", str(text or ""))
        if part.strip()
    )


def _basic(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        # Excel/DataFrame numeric cells often arrive as 1.0 even when the
        # displayed identifier is 1. Remove only that machine-introduced
        # representation; textual "1.0" and "01" remain distinct in Exact.
        if value.is_integer():
            value = int(value)
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if text.casefold() in ("nan", "nat"):
        return ""
    return text


def _decimal_token(text: str) -> str | None:
    compact = text.replace(",", "") if re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text) else text
    if not _NUMERIC_RE.fullmatch(compact):
        return None
    try:
        number = Decimal(compact)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    if number == 0:
        return "#num:0"
    normal = number.normalize()
    token = format(normal, "f")
    if len(token) > 160:
        token = format(normal, "e")
    return "#num:" + token


def normalise_value(value: Any, mode: str, options: MatchOptions) -> str:
    """Normalise one cell; exact keeps case and internal punctuation."""
    text = _basic(value)
    if not text:
        return ""
    if str(mode).lower() == EXACT:
        return text
    if options.numeric_equivalence:
        numeric = _decimal_token(text)
        if numeric is not None:
            return numeric
    if options.ignore_case:
        text = text.casefold()
    if options.ignore_spaces:
        text = "".join(text.split())
    if options.ignore_separators:
        text = text.translate({ord(char): None for char in _SEPARATOR_CHARS})
    return text


def _alias_tables(profile: MatchProfile):
    tables = {}
    for index, alias in enumerate(profile.aliases):
        if not 0 <= alias.mapping_index < len(profile.mappings):
            continue
        if profile.mappings[alias.mapping_index].mode != FUZZY:
            continue
        left, right = tables.setdefault(alias.mapping_index, ({}, {}))
        token = f"#alias:{alias.mapping_index}:{index}"
        # Fuzzy normalisation may make different spellings collide (for
        # example array(1) and array1). Register the complete equivalence
        # group on both sides so either spelling resolves to the same token.
        for value in tuple(alias.left_values) + tuple(alias.right_values):
            key = normalise_value(value, FUZZY, profile.options)
            if key:
                left[key] = token
                right[key] = token
    return tables


def _row_key(row: dict, profile: MatchProfile, side: str, aliases) -> tuple[tuple[str, ...] | None, str]:
    parts = []
    for index, mapping in enumerate(profile.mappings):
        column = mapping.left_column if side == "left" else mapping.right_column
        raw = row.get(column, "")
        value = normalise_value(raw, mapping.mode, profile.options)
        if mapping.mode == FUZZY:
            value = aliases.get(index, ({}, {}))[0 if side == "left" else 1].get(value, value)
        if not value:
            return None, column
        parts.append(value)
    return tuple(parts), ""


def match_rows(left_rows: Sequence[dict], right_rows: Sequence[dict],
               profile: MatchProfile) -> TableMatchReport:
    """Match rows using all configured fields (AND), never an empty key."""
    profile = profile.normalised().validate()
    aliases = _alias_tables(profile)
    right_index: dict[tuple[str, ...], list[int]] = {}
    for index, row in enumerate(right_rows):
        key, _empty = _row_key(row, profile, "right", aliases)
        if key is not None:
            right_index.setdefault(key, []).append(index)
    candidates: list[tuple[int, ...]] = []
    selected: list[tuple[int, ...]] = []
    reasons: list[str] = []
    for row in left_rows:
        key, empty_column = _row_key(row, profile, "left", aliases)
        if key is None:
            found = ()
            reason = f"empty match key: {empty_column}"
        else:
            found = tuple(right_index.get(key, ()))
            reason = "" if found else f"no REF row for key {key}"
        chosen = found
        if len(found) > 1 and profile.duplicate_policy == "error":
            chosen = ()
            reason = f"{len(found)} REF rows share this key; duplicate policy is error"
        candidates.append(found)
        selected.append(tuple(chosen))
        reasons.append(reason)
    return TableMatchReport(
        candidates=candidates,
        selected=selected,
        reasons=reasons,
        duplicate_policy=profile.duplicate_policy,
    )


def save_match_profile(profile: MatchProfile, path: str | Path) -> None:
    target = Path(path)
    target.write_text(
        json.dumps(profile.normalised().to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_match_profile(path: str | Path) -> MatchProfile:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return MatchProfile.from_dict(data).validate()


_HEADER_KINDS = {
    "wafer": ("wafer", "waferid", "wafername", "waferno", "wafercode", "晶圆", "晶圆号", "片号"),
    "lot": ("lot", "lotid", "lotno", "lotcode", "批次", "批次号"),
    "tool": ("tool", "toolsn", "toolid", "equipment", "机台", "设备", "设备号"),
    "pad": ("pad", "padname", "cell", "cellname", "测试点", "焊盘", "点位"),
    "die": ("die", "dieseq", "dieid", "dieno", "dienumber", "slot", "site", "序号", "芯片", "芯片号", "die序号"),
    "field_x": ("fieldx", "diecol", "refdiecol", "列", "场列"),
    "field_y": ("fieldy", "dierow", "refdierow", "行", "场行"),
    "time": ("time", "timestamp", "datetime", "时间", "测量时间"),
}


def _header_token(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(char for char in text if char.isalnum())


def _header_kind(column: object) -> str:
    token = _header_token(column)
    for kind, aliases in _HEADER_KINDS.items():
        if token in aliases:
            return kind
    return ""


def suggest_profile(left_columns: Sequence[str], right_columns: Sequence[str],
                    *, fuzzy: bool = True) -> MatchProfile:
    """Suggest a conservative editable starting point, never a hidden final rule."""
    remaining = list(right_columns)
    mappings = []
    used_kinds = set()
    for left in left_columns:
        kind = _header_kind(left)
        chosen = None
        if kind and kind not in used_kinds:
            chosen = next((right for right in remaining if _header_kind(right) == kind), None)
        if chosen is not None:
            mappings.append(FieldMapping(str(left), str(chosen), FUZZY if fuzzy else EXACT))
            remaining.remove(chosen)
            used_kinds.add(kind)
    # Unknown same-named columns may be parameters rather than identities.
    # Leave them for explicit manual mapping instead of guessing P1 ↔ P1.
    return MatchProfile(mappings=tuple(mappings), name="Suggested match")


__all__ = [
    "DUPLICATE_POLICIES",
    "EXACT",
    "FUZZY",
    "FieldMapping",
    "MatchOptions",
    "MatchProfile",
    "TableMatchReport",
    "ValueAliasRule",
    "load_match_profile",
    "match_rows",
    "normalise_value",
    "save_match_profile",
    "split_values",
    "suggest_profile",
]
