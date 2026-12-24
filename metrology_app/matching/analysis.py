"""Deep module for row-aligned Reference/Raw card matching workflows."""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass
from copy import copy, deepcopy
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

from ..card_source import (card_sources as normalize_card_sources, fit_rows, manual_cards,
                           mapping_key, mark2_field_labels, mark2_values)
from ..data import die_sequence_column
from ..measurements import default_identity_columns, detect_measurements, wafer_identity_labels
from ..trend import parse_unit
from ..workbook_type import normalize_workbook_type
from ..id_matching import align_reference, matching_keys as normalized_matching_keys


SCHEMA_VERSION = 10
MAX_ROWS = 100_000
MAX_PARAMETERS = 50
MATCH_TYPES = ("KLA", "NOVA", "TEM", "PMISH")
PARAMETER_UNITS = ("nm", "Å", "degree")
_ALLOWED_RESULT_MODES = {"preview", "final"}
_ALLOWED_BIAS_MODES = {"absolute", "percent"}
_ROW_COLUMN = "__wkb_row__"
_WORKSPACE_KINDS = ("map", "dynamic")
_WORKSPACE_STAGES = ("preview", "final")


def _normalized_workspace_selections(selections):
    """Return the durable Map/Dynamic selection shape used by WKB files."""
    normalized = {
        kind: {stage: None for stage in _WORKSPACE_STAGES}
        for kind in _WORKSPACE_KINDS
    }
    if selections is None:
        return normalized
    if not isinstance(selections, dict):
        raise TypeError("Workspace selections must be a mapping.")
    unknown_kinds = set(selections) - set(_WORKSPACE_KINDS)
    if unknown_kinds:
        raise ValueError("Unknown workspace selection kind.")
    for kind, stages in selections.items():
        if stages is None:
            continue
        if not isinstance(stages, dict):
            raise TypeError("Workspace selection stages must be a mapping.")
        unknown_stages = set(stages) - set(_WORKSPACE_STAGES)
        if unknown_stages:
            raise ValueError("Unknown workspace selection stage.")
        for stage, state in stages.items():
            if state is None:
                continue
            if not isinstance(state, dict):
                raise TypeError("Each workspace selection must be a mapping.")
            saved = {}
            for field in ("wafers", "metrics"):
                values = state.get(field, ())
                if isinstance(values, (str, bytes)):
                    raise TypeError(
                        f"Workspace selection {field} must be a sequence."
                    )
                try:
                    values = tuple(str(value) for value in values)
                except TypeError as error:
                    raise TypeError(
                        f"Workspace selection {field} must be a sequence."
                    ) from error
                if any(not value.strip() for value in values):
                    raise ValueError(
                        f"Workspace selection {field} cannot contain blanks."
                    )
                if len(set(values)) != len(values):
                    raise ValueError(
                        f"Workspace selection {field} cannot contain duplicates."
                    )
                saved[field] = values
            if kind == "map":
                for field, label in (
                    ("map_draw", "Wafer Map"),
                    ("radius_draw", "Radius Plot"),
                ):
                    if field not in state:
                        continue
                    draw_state = state[field]
                    if not isinstance(draw_state, dict):
                        raise TypeError(f"{label} draw state must be a mapping.")
                    enabled = draw_state.get("enabled", False)
                    if not isinstance(enabled, bool):
                        raise TypeError(
                            f"{label} draw state enabled must be boolean."
                        )
                    raw_cells = draw_state.get("cells", ())
                    if isinstance(raw_cells, (str, bytes)):
                        raise TypeError(
                            f"{label} draw cells must be a sequence."
                        )
                    cells = []
                    try:
                        for cell in raw_cells:
                            if isinstance(cell, (str, bytes)) or len(cell) != 2:
                                raise TypeError
                            wafer, metric = (str(value) for value in cell)
                            if not wafer.strip() or not metric.strip():
                                raise ValueError
                            cells.append((wafer, metric))
                    except (TypeError, ValueError) as error:
                        raise ValueError(
                            f"{label} draw cells must contain non-blank pairs."
                        ) from error
                    if len(set(cells)) != len(cells):
                        raise ValueError(
                            f"{label} draw cells cannot contain duplicates."
                        )
                    saved[field] = {
                        "enabled": enabled,
                        "cells": tuple(cells),
                    }
            normalized[kind][stage] = saved
    return normalized


def _normalized_correlation_selections(selections):
    """Return durable per-stage Correlation/Trend sidebar and draw state."""
    normalized = {stage: None for stage in _WORKSPACE_STAGES}
    if selections is None:
        return normalized
    if not isinstance(selections, dict):
        raise TypeError("Correlation selections must be a mapping.")
    if set(selections) - set(_WORKSPACE_STAGES):
        raise ValueError("Unknown correlation selection stage.")
    for stage, state in selections.items():
        if state is None:
            continue
        if not isinstance(state, dict):
            raise TypeError("Each correlation selection must be a mapping.")
        saved = {}
        for source in ("reference", "raw"):
            source_state = state.get(source, {})
            if not isinstance(source_state, dict):
                raise TypeError(
                    f"Correlation {source} selection must be a mapping."
                )
            selected = {}
            for field in ("wafers", "metrics"):
                values = source_state.get(field, ())
                if isinstance(values, (str, bytes)):
                    raise TypeError(
                        f"Correlation {source} {field} must be a sequence."
                    )
                try:
                    values = tuple(str(value) for value in values)
                except TypeError as error:
                    raise TypeError(
                        f"Correlation {source} {field} must be a sequence."
                    ) from error
                if any(not value.strip() for value in values):
                    raise ValueError(
                        f"Correlation {source} {field} cannot contain blanks."
                    )
                if len(set(values)) != len(values):
                    raise ValueError(
                        f"Correlation {source} {field} cannot contain duplicates."
                    )
                selected[field] = values
            saved[source] = selected
        for field, label in (
            ("correlation_draw", "Correlation"),
            ("trend_draw", "Trend"),
        ):
            draw_state = state.get(field, {})
            if not isinstance(draw_state, dict):
                raise TypeError(f"{label} draw state must be a mapping.")
            enabled = draw_state.get("enabled", False)
            if not isinstance(enabled, bool):
                raise TypeError(f"{label} draw state enabled must be boolean.")
            raw_cells = draw_state.get("cells", ())
            if isinstance(raw_cells, (str, bytes)):
                raise TypeError(f"{label} draw cells must be a sequence.")
            cells = []
            try:
                for cell in raw_cells:
                    if isinstance(cell, (str, bytes)) or len(cell) != 3:
                        raise TypeError
                    source, wafer, metric = (str(value) for value in cell)
                    if not source.strip() or not wafer.strip() or not metric.strip():
                        raise ValueError
                    cells.append((source, wafer, metric))
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"{label} draw cells must contain non-blank triples."
                ) from error
            if len(set(cells)) != len(cells):
                raise ValueError(f"{label} draw cells cannot contain duplicates.")
            saved[field] = {"enabled": enabled, "cells": tuple(cells)}
        ratio = state.get("trend_axis_ratio")
        if ratio is not None:
            try:
                ratio = float(ratio)
            except (TypeError, ValueError) as error:
                raise TypeError(
                    "Trend second-axis ratio must be a number."
                ) from error
            if not np.isfinite(ratio) or not 1 <= ratio <= 1_000_000:
                raise ValueError(
                    "Trend second-axis ratio must be between 1 and 1000000."
                )
            saved["trend_axis_ratio"] = ratio
        mode = state.get("trend_axis_mode")
        if mode is not None:
            if mode not in ("auto", "dual", "single"):
                raise ValueError("Trend Y-axis mode must be auto, dual, or single.")
            saved["trend_axis_mode"] = mode
        normalized[stage] = saved
    return normalized


def _normalized_trend_axis_settings(settings, selections, active_stage):
    """One workbook-wide policy; migrate an older stage policy as one pair."""
    if settings is None:
        other_stage = "final" if active_stage == "preview" else "preview"
        legacy = next((
            state for stage in (active_stage, other_stage)
            if (state := selections.get(stage)) is not None
            and any(key in state for key in ("trend_axis_ratio", "trend_axis_mode"))
        ), {})
        settings = {
            "ratio": legacy.get("trend_axis_ratio", 10.0),
            "mode": legacy.get("trend_axis_mode", "auto"),
        }
    if not isinstance(settings, dict):
        raise TypeError("Trend axis settings must be a mapping.")
    if set(settings) - {"ratio", "mode"}:
        raise ValueError("Unknown Trend axis setting.")
    try:
        ratio = float(settings.get("ratio", 10.0))
    except (TypeError, ValueError) as error:
        raise TypeError("Trend second-axis ratio must be a number.") from error
    if not np.isfinite(ratio) or not 1 <= ratio <= 1_000_000:
        raise ValueError("Trend second-axis ratio must be between 1 and 1000000.")
    mode = settings.get("mode", "auto")
    if mode not in ("auto", "dual", "single"):
        raise ValueError("Trend Y-axis mode must be auto, dual, or single.")
    return {"ratio": ratio, "mode": mode}


@dataclass(frozen=True, slots=True)
class ParameterMapping:
    """One named Reference column paired with one Raw Data column."""

    name: str
    reference_column: str
    raw_column: str
    bias_limit: float | None = None
    show_bias_limit: bool = False
    unit: str | None = None

    def __post_init__(self):
        if not all(str(value).strip() for value in (self.name, self.reference_column, self.raw_column)):
            raise ValueError("Parameter mapping names and columns cannot be blank.")
        if self.bias_limit is not None:
            object.__setattr__(self, "bias_limit", _validated_bias_limit(self.bias_limit))
        if not isinstance(self.show_bias_limit, bool):
            raise ValueError("Show Bias limit must be a checkbox value.")
        if self.unit is not None and (not isinstance(self.unit, str) or self.unit not in PARAMETER_UNITS):
            raise ValueError("Invalid parameter mapping unit.")

    @property
    def effective_unit(self):
        return self.unit or parse_unit(self.reference_column)


@dataclass(frozen=True, slots=True)
class Card:
    """Linear calibration fitted as Reference = slope × Raw + intercept."""

    slope: float
    intercept: float
    r_squared: float
    valid_pairs: int


def _validated_bias_limit(value):
    try:
        limit = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("Bias limit must be a finite, non-negative number.") from None
    if not np.isfinite(limit) or limit < 0:
        raise ValueError("Bias limit must be a finite, non-negative number.")
    return limit


def bias_unit(reference_column, workbook_type, *, unit=None):
    """Return the display unit for absolute Bias in a Match Workbook."""
    return "" if workbook_type == "type2" else (unit or parse_unit(reference_column))


class MatchAnalysisResult:
    """Compact result; materialize derived rows for only the selected parameter."""

    def __init__(self, reference, raw, mappings, cards, result_mode, bias_mode, match_type, bias_limit=.5,
                 *, workbook_type="type1", offset_labels=()):
        self._reference = reference
        self._raw = raw
        self._mappings = mappings
        self._cards = cards
        self.card_issues = {}
        self.result_mode = result_mode
        self.bias_mode = bias_mode
        self.match_type = match_type
        self.workbook_type = workbook_type
        self.mapping_columns = tuple(
            (mapping.name, mapping.reference_column, mapping.raw_column)
            for mapping in mappings
        )
        self._mapping_by_name = {mapping.name: mapping for mapping in mappings}
        self._measurements = {}
        self._measurement_spans = {}
        self._offset_labels = offset_labels
        self._mark2_offsets = {}
        self.summary = pd.DataFrame([
            {
                "Parameter": mapping.name,
                "Reference column": mapping.reference_column,
                "Raw column": mapping.raw_column,
                "Slope": cards[mapping.name].slope,
                "Intercept": cards[mapping.name].intercept,
                "R²": cards[mapping.name].r_squared,
                "Valid pairs": cards[mapping.name].valid_pairs,
                "Match type": match_type,
                "Result mode": result_mode.title(),
            }
            for mapping in mappings
        ])
        self.bias_limits = {}
        self.set_bias_limit(bias_limit)

    def set_bias_limit(self, value, parameter=None):
        """Count strict absolute-Bias exceedances over all included finite rows."""
        limit = _validated_bias_limit(value)
        if parameter is not None:
            if parameter not in self._mapping_by_name:
                raise ValueError(f"Unknown parameter: {parameter}")
            self.bias_limits[parameter] = limit
        else:
            self.bias_limit = limit
            self.bias_limits.update({m.name: m.bias_limit if m.bias_limit is not None else limit for m in self._mappings})
        counts = []
        for index, mapping in enumerate(self._mappings):
            if parameter is not None and mapping.name != parameter:
                counts.append(self.summary.at[index, "Bias out of range"])
                continue
            bias = self.series(mapping.name)["Bias"].to_numpy(float)
            counts.append(int(np.count_nonzero(np.isfinite(bias) & (np.abs(bias) > self.bias_limits[mapping.name]))))
        self.summary["Bias limit"] = [self.bias_limits[m.name] for m in self._mappings]
        self.summary["Bias unit"] = [bias_unit(mapping.reference_column, self.workbook_type, unit=mapping.unit)
                                     for mapping in self._mappings]
        self.summary["Bias out of range"] = counts

    @property
    def parameter_names(self):
        return tuple(mapping.name for mapping in self._mappings)

    def card(self, parameter):
        try:
            return self._cards[parameter]
        except KeyError as error:
            raise ValueError(f"Unknown parameter: {parameter}") from error

    @property
    def die_column(self):
        return die_sequence_column(self._raw.columns)

    def raw_column(self, parameter):
        """The Raw Data column one parameter is fitted against."""
        try:
            return str(self._mapping_by_name[parameter].raw_column)
        except KeyError as error:
            raise ValueError(f"Unknown parameter: {parameter}") from error

    def mark2_offset_table(self):
        """One row per imported label; missing paired data stays blank."""
        settings = getattr(self, "_card_source", {}).get("mark2_offset", {})
        labels = mark2_values(self.group_plan, settings["field"]) if settings.get("enabled") else ()
        return pd.DataFrame({parameter: pd.Series(self._mark2_offsets.get(parameter, {}), dtype=float)
                             for parameter in self.parameter_names}, index=list(labels))

    def _offset_values(self, parameter, labels):
        offsets = self._mark2_offsets[parameter]
        return np.fromiter((offsets.get(label, 0.) for label in labels), dtype=float, count=len(labels))

    def series(self, parameter):
        """Return plot/export rows for one parameter without expanding all parameters."""
        try:
            mapping = self._mapping_by_name[parameter]
        except KeyError as error:
            raise ValueError(f"Unknown parameter: {parameter}") from error
        card = self._cards[parameter]
        reference = pd.to_numeric(self._reference[mapping.reference_column], errors="coerce").to_numpy(float)
        raw = pd.to_numeric(self._raw[mapping.raw_column], errors="coerce").to_numpy(float)
        card_value = card.slope * raw + card.intercept
        offset = None
        if self._offset_labels and self.result_mode == "preview":
            if parameter not in self._mark2_offsets:
                labels = np.asarray(self._offset_labels, dtype=object)
                residual = reference - card_value
                valid = np.isfinite(raw) & np.isfinite(residual) & (labels != "")
                self._mark2_offsets[parameter] = pd.Series(residual[valid]).groupby(
                    labels[valid], sort=False).mean().to_dict()
            offset = self._offset_values(parameter, self._offset_labels)
            card_value += offset
        evaluated = card_value if self.result_mode == "preview" else raw.copy()
        bias = evaluated - reference
        bias_percent = np.full(len(reference), np.nan, dtype=float)
        np.divide(bias * 100.0, reference, out=bias_percent,
                  where=np.isfinite(reference) & (reference != 0))
        selected = bias_percent if self.bias_mode == "percent" else bias
        values = {
            "Reference": reference,
            "Raw": raw,
            "Card Value": card_value,
            "Evaluated Value": evaluated,
            "Bias": bias,
            "Bias %": bias_percent,
            "Selected Bias": selected,
        }
        values.update(getattr(self, "tem_values", {}).get(parameter, {}))
        if offset is not None:
            values["Mark2 Offset"] = offset
        return pd.DataFrame(values, index=self._reference.index.copy())

    def _metrics_groups(self, wafer_column=None, *, mark2_column=None, wafer_only=False, custom_fields=()):
        """Measurement rows for the metrics tab, separate from Raw identities."""
        if mark2_column is None and not custom_fields:
            return self._measurement_groups(wafer_column, wafer_only=wafer_only)
        plan = self.group_plan
        from ..mark2 import metric_hierarchy_fields
        fields = metric_hierarchy_fields(custom_fields)
        selected = [field for field in fields if field is not None] if fields else [mark2_column]
        if not plan.mark2_enabled or any(field not in plan.state["mark2"]["columns"] for field in selected):
            raise ValueError("Choose an imported Mark2 label column for metrics grouping.")
        if getattr(self, "_metrics_group_plan", None) is not plan:
            self._metrics_group_plan = plan
            self._metrics_group_cache = {}
        if fields:
            key = (wafer_column, fields)
            if key not in self._metrics_group_cache:
                self._metrics_group_cache[key] = self._custom_metrics_measurements(fields, selected, wafer_column)
            return self._raw, self._metrics_group_cache[key]
        if mark2_column not in self._metrics_group_cache:
            from ..mark2 import labels_for_raw
            from ..measurements import Measurement
            labels = labels_for_raw(plan.raw, {**plan.state["mark2"], "selected": [mark2_column]})
            buckets = {}
            for position, source_row in enumerate(self.source_rows):
                buckets.setdefault(labels[source_row][0], []).append(position)
            missing = "(No Mark2 label)"
            while missing in buckets:
                missing += " "
            self._metrics_group_cache[mark2_column] = [
                Measurement(json.dumps(["mark2", mark2_column, value], ensure_ascii=False),
                            "", "", "", tuple(rows), value or missing,
                            f"Mark2 · {mark2_column}")
                for value, rows in buckets.items()
            ]
        return self._raw, self._metrics_group_cache[mark2_column]

    def _custom_metrics_measurements(self, fields, selected, wafer_column):
        from ..mark2 import labels_for_raw, natural_key
        from ..measurements import Measurement

        plan = self.group_plan
        imported = labels_for_raw(plan.raw, {**plan.state["mark2"], "selected": selected}) if selected else ()
        wafer_ids = ()
        if None in fields:
            source, column = _wafer_groups(self._reference, self._raw, wafer_column)
            wafer_ids = source[column].fillna("").astype(str).str.strip().tolist()
        indices = [None if field is None else selected.index(field) for field in fields]
        buckets = {}
        for position, source_row in enumerate(self.source_rows):
            labels = imported[source_row] if imported else ()
            values = tuple(wafer_ids[position] if index is None else labels[index] for index in indices)
            buckets.setdefault(values, []).append(position)

        # Keep a visible placeholder distinct from a literal imported label.
        missing = []
        for index, field in enumerate(fields):
            label = "(No Wafer ID)" if field is None else "(No Mark2 label)"
            used = {values[index] for values in buckets}
            while label in used:
                label += "*"
            missing.append(label)

        # The exact text breaks natural-sort ties so equal parent labels stay contiguous.
        ordered = sorted(buckets, key=lambda values: tuple((natural_key(value), value) for value in values))
        measurements = []
        for values in ordered:
            levels = tuple(value or fallback for value, fallback in zip(values, missing))
            measurements.append(Measurement(
                json.dumps(values, ensure_ascii=False), "", "", "", tuple(buckets[values]),
                " / ".join(levels), "Custom classification", levels,
            ))
        return measurements

    def wafer_summary(self, parameter, wafer_column=None, *, mark2_column=None, wafer_only=False,
                      custom_fields=(), value_mode=None):
        """Fit each group independently and optionally summarize its measured values."""
        if value_mode not in (None, "raw", "card"):
            raise ValueError("Choose raw PMISH or PMISH+Card for wafer metrics.")
        try:
            mapping = self._mapping_by_name[parameter]
        except KeyError as error:
            raise ValueError(f"Unknown parameter: {parameter}") from error
        _, measurements = self._metrics_groups(wafer_column, mark2_column=mark2_column,
                                               wafer_only=wafer_only, custom_fields=custom_fields)
        reference = pd.to_numeric(self._reference[mapping.reference_column], errors="coerce").to_numpy(float)
        raw = pd.to_numeric(self._raw[mapping.raw_column], errors="coerce").to_numpy(float)
        measured = raw
        if value_mode == "card":
            overall_card = self.card(parameter)
            measured = overall_card.slope * raw + overall_card.intercept
            if self._offset_labels:
                measured += self._offset_values(parameter, self._offset_labels)
        statistic_columns = ["Mean", "Reference Mean", "Mean Bias", "STD", "Reference STD"] if value_mode else []
        rows = []
        for measurement in measurements:
            positions = list(measurement.rows)
            group_raw, group_reference = raw[positions], reference[positions]
            valid = np.isfinite(group_raw) & np.isfinite(group_reference)
            valid_count = int(valid.sum())
            if valid_count >= 2 and np.ptp(group_raw[valid]) > 0:
                card = _fit_card(
                    group_raw[valid], group_reference[valid],
                    f"{parameter} / {measurement.label}",
                )
                slope, intercept, r_squared = card.slope, card.intercept, card.r_squared
            else:
                slope = intercept = r_squared = np.nan
            group_label = "Not grouped" if mark2_column is None else f"Mark2 · {mark2_column}"
            if self.group_plan.enabled:
                labels = list(dict.fromkeys(
                    self.group_plan.labels[self.source_rows[row]] for row in measurement.rows
                ))
                group_label = ("Mixed: " if len(labels) > 1 else "") + " / ".join(labels)
            row = {
                "Wafer": measurement.label,
                "Group": group_label,
                "Slope": slope,
                "Intercept": intercept,
                "R²": r_squared,
                "Valid pairs": valid_count,
            }
            if custom_fields:
                row.update({"Metrics Key": measurement.key, "Metrics Labels": measurement.levels})
            if value_mode:
                group_measured = measured[positions]
                measured_pairs, ref_pairs = group_measured[valid], group_reference[valid]
                has_measured_pairs = valid_count and np.isfinite(measured_pairs).all()
                row.update({
                    "Mean": measured_pairs.mean() if has_measured_pairs else np.nan,
                    "Reference Mean": ref_pairs.mean() if valid_count else np.nan,
                    "Mean Bias": (measured_pairs - ref_pairs).mean() if has_measured_pairs else np.nan,
                    "STD": measured_pairs.std(ddof=1) if has_measured_pairs and valid_count >= 2 else np.nan,
                    "Reference STD": ref_pairs.std(ddof=1) if valid_count >= 2 else np.nan,
                })
            rows.append(row)
        columns = ["Wafer", "Group", "Slope", "Intercept", "R²", "Valid pairs"]
        if custom_fields:
            columns.extend(["Metrics Key", "Metrics Labels"])
        return pd.DataFrame(rows, columns=columns + statistic_columns)

    def wafer_statistics_index(self, *, group_order=False):
        """Return measurement labels, classification and original Raw positions."""
        _, measurements = self._measurement_groups()
        rows = []
        for measurement in measurements:
            positions = tuple(self.source_rows[row] for row in measurement.rows)
            if self.group_plan.enabled:
                labels = list(dict.fromkeys(self.group_plan.labels[row] for row in positions))
                group = ("Mixed: " if len(labels) > 1 else "") + " / ".join(labels)
            else:
                group = "Not grouped"
            rows.append((measurement.label, group, positions))
        if group_order:
            order = {row: rank for rank, row in enumerate(
                row for span in self.group_plan.trend_spans() for row in span["rows"])}
            rows.sort(key=lambda entry: min((order.get(row, len(order)) for row in entry[2]),
                                            default=len(order)))
        return rows

    def wafer_measurement_rows(self, *, group_order=False):
        return tuple(rows for _, _, rows in self.wafer_statistics_index(group_order=group_order))

    def wafer_series_statistics(self, parameter, row_groups):
        """Return Reference and Raw mean and population sigma for each source-row group."""
        positions = {row: index for index, row in enumerate(self.source_rows)}
        frame = self.series(parameter)[["Reference", "Raw"]].to_numpy(float)
        for rows in row_groups:
            samples = frame[[positions[row] for row in rows if row in positions]]
            statistics = []
            for values in samples.T:
                finite = values[np.isfinite(values)]
                statistics.append((float(finite.mean()), float(finite.std(ddof=0)))
                                  if len(finite) else (np.nan, np.nan))
            yield tuple(statistics)

    def group_card(self, parameter, key):
        cache_key = (parameter, key)
        if cache_key not in self._group_cards:
            data = self.group_series(parameter, key)
            try:
                self._group_cards[cache_key] = _fit_card(data["Raw"].to_numpy(float),
                                                      data["Reference"].to_numpy(float), parameter)
            except ValueError:
                self._group_cards[cache_key] = None
        return self._group_cards[cache_key]

    def plot_scope(self, rows, *, local_card=False, label=""):
        """One source-aligned plot range, with explicit local/overall calibration."""
        allowed = set(rows)
        positions = [i for i, row in enumerate(self.source_rows) if row in allowed]
        reference, raw = self._reference.iloc[positions], self._raw.iloc[positions]
        fits = {}
        for mapping in self._mappings:
            x = pd.to_numeric(raw[mapping.raw_column], errors="coerce").to_numpy(float)
            y = pd.to_numeric(reference[mapping.reference_column], errors="coerce").to_numpy(float)
            try:
                fits[mapping.name] = _fit_card(x, y, mapping.name)
            except ValueError:
                fits[mapping.name] = Card(np.nan, np.nan, np.nan, int((np.isfinite(x) & np.isfinite(y)).sum()))
        result = MatchAnalysisResult(reference, raw, self._mappings,
                                     fits if local_card else self._cards,
                                     self.result_mode, self.bias_mode, self.match_type, self.bias_limit,
                                     workbook_type=self.workbook_type)
        if not local_card:
            result.card_issues = self.card_issues
            if self._offset_labels:
                result._offset_labels = tuple(self._offset_labels[i] for i in positions)
                result._mark2_offsets = self._mark2_offsets.copy()
        result.tem_values = {p: {k: v[positions] for k, v in fields.items()}
                             for p, fields in getattr(self, "tem_values", {}).items()}
        result.source_rows = tuple(self.source_rows[i] for i in positions)
        result.id_alignment = getattr(self, "id_alignment", None)
        result.group_plan = copy(self.group_plan)
        result.group_plan.included_rows = result.source_rows
        result.group_plan.display_rows = tuple(row for row in self.group_plan.display_rows if row in allowed)
        result.group_plan.scope_label = label
        result._group_cards = {}
        result.plot_fits = fits
        for name, limit in self.bias_limits.items():
            result.set_bias_limit(limit, name)
        return result

    def wafer_source_rows(self, row, **options):
        _, groups = self._metrics_groups(**options)
        return tuple(self.source_rows[i] for i in groups[row].rows)

    def wafer_frames(self, row, *, mark2_column=None, wafer_only=False, custom_fields=()):
        """Paired sources for exactly one group in wafer_summary."""
        _, measurements = self._metrics_groups(mark2_column=mark2_column, wafer_only=wafer_only,
                                               custom_fields=custom_fields)
        if not 0 <= row < len(measurements):
            raise ValueError("Unknown single-wafer row.")
        indices = list(measurements[row].rows)
        reference = self._reference.iloc[indices].reset_index(drop=True).copy()
        for p, fields in getattr(self, "tem_values", {}).items():
            reference[self._mapping_by_name[p].reference_column] = fields["TEM Mean"][indices]
        return (reference,
                self._raw.iloc[indices].reset_index(drop=True).copy())

    def group_series(self, parameter, key="all", *, trend=False, card_mode="raw",
                     collect_wafers=False):
        data = self.series(parameter)
        lookup = {row: i for i, row in enumerate(self.source_rows)}
        rows = ([row for span in self.group_plan.trend_spans(key, collect_wafers=collect_wafers)
                 for row in span["rows"]]
                if trend else self.group_plan.rows(key))
        if not rows and getattr(self, "tem_values", None) and not self.group_plan.enabled:
            rows = self.group_plan.rows(key)
        output = data.iloc[[lookup[row] for row in rows]].copy()
        output["Source row"] = rows
        output["Group"] = [self.group_plan.row_groups[row] for row in rows]
        output["Trend value"] = output["Raw"].to_numpy(float)
        if card_mode == "global":
            output["Trend value"] = output["Card Value"].to_numpy(float)
        elif card_mode == "group":
            output["Trend value"] = np.nan
            for group in dict.fromkeys(output["Group"]):
                card = self.group_card(parameter, group)
                if card is not None:
                    mask = output["Group"] == group
                    output.loc[mask, "Trend value"] = card.slope * output.loc[mask, "Raw"] + card.intercept
        return output

    def group_summary(self, parameter):
        rows = []
        for key in self.group_plan.group_keys:
            data = self.group_series(parameter, key)
            card = self.group_card(parameter, key)
            valid = np.isfinite(data["Raw"]) & np.isfinite(data["Reference"])
            rows.append({"Group": self.group_plan.label(key), "Slope": card.slope if card else np.nan,
                         "Intercept": card.intercept if card else np.nan,
                         "R²": card.r_squared if card else np.nan, "Valid pairs": int(valid.sum()),
                         "Status": "" if card else "Card unavailable: need two distinct valid Raw values"})
        return pd.DataFrame(rows)

    def measurement_ticks(self, wafer_column=None):
        """Return one multi-line Raw Data identity label at each group centre."""
        _source, measurements = self._measurement_groups(wafer_column)
        return tuple(
            (float(np.mean(measurement.rows)) + 1.0, measurement.label)
            for measurement in measurements
            if measurement.rows
        )

    def measurement_spans(self, wafer_column=None, *, show_pad=True, show_lot=True,
                          collect_wafers=False):
        """Identity values and contiguous half-edge spans on the plotted row axis.

        ``collect_wafers`` describes the row axis of an expanded panel: each
        Wafer identity occupies one range, exactly as it is drawn there.
        """
        key = (wafer_column, show_pad, show_lot, collect_wafers,
               self.group_plan.state["trend_order"])
        if key in self._measurement_spans:
            return list(self._measurement_spans[key])
        source, measurements = self._measurement_groups(wafer_column)
        runs = []
        if collect_wafers or self.group_plan.state["trend_order"] == "wafers":
            spans = self.group_plan.trend_spans(collect_wafers=collect_wafers)
            lookup = {row: index for index, row in enumerate(self.source_rows)}
            source = source.iloc[[lookup[row] for span in spans for row in span["rows"]]].reset_index(drop=True)
            offset = 0
            for span in spans:
                runs.append(np.arange(offset, offset + len(span["rows"])))
                offset += len(span["rows"])
        else:
            for measurement in measurements:
                rows = np.asarray(measurement.rows, dtype=int)
                for run in np.split(rows, np.flatnonzero(np.diff(rows) != 1) + 1):
                    if len(run):
                        runs.append(run)
        labels = wafer_identity_labels(source, runs, wafer_column,
                                       show_pad=show_pad, show_lot=show_lot)
        spans = sorted((float(run[0]) + .5, float(run[-1]) + 1.5, label)
                       for run, label in zip(runs, labels))
        self._measurement_spans[key] = tuple(spans)
        return spans

    def _measurement_groups(self, wafer_column=None, *, wafer_only=False):
        # Analysis owns its paired source slices. Metadata is shared by its
        # parameters, but never by a later analysis or a newly created scope.
        key = (wafer_column, wafer_only)
        if key in self._measurements:
            return self._measurements[key]
        source, column = _wafer_groups(self._reference, self._raw, wafer_column)
        identity = [column]
        if not wafer_only:
            names = {_normalized(candidate): candidate for candidate in source.columns}
            lot_column = next((names[name] for name in ("lotid", "lot", "lotno") if name in names), None)
            pad_column = next((names[name] for name in ("padname", "pad") if name in names), None)
            identity = default_identity_columns(source, column, lot_column, pad_column)
        measurements = detect_measurements(
            source,
            column,
            identity,
            use_die_seq=False,
        )
        self._measurements[key] = source, measurements
        return source, measurements

class MatchWorkbook:
    """One Reference/Raw workbook with analysis and durable `.wkb` persistence."""

    def __init__(self, reference, raw, mappings, match_type="KLA",
                 result_mode="preview", bias_mode="absolute",
                 preview_raw=None, final_raw=None, final_match_raw=None,
                 bias_views=None,
                 setup_splitter_sizes=None, parameter_order=None,
                 preview_map=None, final_map=None,
                 preview_dynamic=None, final_dynamic=None,
                 workspace_selections=None, correlation_selections=None,
                 trend_axis_settings=None, workspace_states=None,
                 workspace_frames=None, test_flags=None, grouping_state=None, bias_limit=.5,
                 workbook_type="type1", matching_keys=None, wafer_id_mapping=None, card_sources=None, tem=None):
        self.reference = reference
        self.raw = raw
        self.workbook_type = normalize_workbook_type(workbook_type)
        self.card_sources = normalize_card_sources(card_sources)
        self.matching_keys = normalized_matching_keys(matching_keys)
        from ..wafer_id_mapping import config
        self.wafer_id_mapping = config(wafer_id_mapping) if self.workbook_type == "type2" else config()
        self._effective_raw_cache = []
        from ..match_groups import group_state
        self.test_flags = test_flags
        self.grouping_state = group_state(grouping_state)
        self.bias_limit = _validated_bias_limit(bias_limit)
        self.workspace_states = dict(workspace_states or {})
        self.workspace_frames = dict(workspace_frames or {})
        self.preview_raw = preview_raw
        self.final_raw = final_raw
        self.final_match_raw = final_match_raw
        self.preview_map = preview_map
        self.final_map = final_map
        self.preview_dynamic = preview_dynamic
        self.final_dynamic = final_dynamic
        self.workspace_selections = _normalized_workspace_selections(
            workspace_selections
        )
        self.correlation_selections = _normalized_correlation_selections(
            correlation_selections
        )
        self.mappings = tuple(mappings)
        self.type2_tem = self.workbook_type == "type2" and match_type == "TEM"
        self.tem = deepcopy(tem or {})
        self.match_type = "Reference" if self.workbook_type == "type2" and not self.type2_tem else str(match_type).upper()
        self.result_mode = str(result_mode).lower()
        self.trend_axis_settings = _normalized_trend_axis_settings(
            trend_axis_settings, self.correlation_selections, self.result_mode
        )
        for state in self.correlation_selections.values():
            if state is not None:
                state.pop("trend_axis_ratio", None)
                state.pop("trend_axis_mode", None)
        self.bias_mode = str(bias_mode).lower()
        self.bias_views = tuple(
            str(view).lower() for view in (
                (self.bias_mode,) if bias_views is None else bias_views
            )
        )
        self.setup_splitter_sizes = (
            None
            if setup_splitter_sizes is None
            else tuple(int(size) for size in setup_splitter_sizes)
        )
        self.parameter_order = tuple(
            mapping.name for mapping in self.mappings
        ) if parameter_order is None else tuple(str(name) for name in parameter_order)
        self._validate()

    def _validate(self):
        from ..match_groups import applied_state
        grouping = applied_state(self.grouping_state)
        if grouping["mark2_enabled"] and (not grouping["mark2"]["records"] or not grouping["mark2"]["selected"]):
            raise ValueError("Paste labels into the Mark2 table and click Confirm binding, or import Excel. "
                             "Select at least one field in Groups → Manage groups Mark2.")
        if not isinstance(self.reference, pd.DataFrame) or not isinstance(self.raw, pd.DataFrame):
            raise TypeError("Reference and Raw Data must be pandas DataFrames.")
        if self.workbook_type == "type1" and len(self.reference) > len(self.raw):
            raise ValueError("Reference has more rows than Raw Data. Keep the sources aligned by original row position.")
        if max(len(self.reference), len(self.raw)) > MAX_ROWS:
            raise ValueError(f"A workbook supports at most {MAX_ROWS:,} rows.")
        if not self.reference.columns.is_unique or not self.raw.columns.is_unique:
            raise ValueError("Reference and Raw Data column names must be unique.")
        if _ROW_COLUMN in self.reference.columns or _ROW_COLUMN in self.raw.columns:
            raise ValueError(f"{_ROW_COLUMN!r} is reserved for WKB storage.")
        self._validate_stage_source(self.preview_raw, "Preview FullMap")
        self._validate_stage_source(self.final_raw, "Final Raw Data")
        self._validate_stage_source(self.final_match_raw, "Final Match Raw Data")
        self.effective_raw(self.raw)
        if self.final_match_raw is not None:
            self.effective_raw(self.final_match_raw)
        self._validate_workspace_snapshot(self.preview_map, "Preview Map")
        self._validate_workspace_snapshot(self.final_map, "Final Map")
        self._validate_workspace_snapshot(self.preview_dynamic, "Preview Dynamic")
        self._validate_workspace_snapshot(self.final_dynamic, "Final Dynamic")
        if (
            self.workbook_type == "type1" and self.final_match_raw is not None
            and len(self.reference) > len(self.final_match_raw)
        ):
            raise ValueError(
                "Reference has more rows than Final Raw Data. "
                "Keep the sources aligned by original row position."
            )
        if not self.mappings:
            raise ValueError("Select at least one Reference/Raw parameter mapping.")
        if len(self.mappings) > MAX_PARAMETERS:
            raise ValueError(f"A workbook supports at most {MAX_PARAMETERS} parameters.")
        if len({mapping.name for mapping in self.mappings}) != len(self.mappings):
            raise ValueError("Mapped parameter names must be unique.")
        for mapping in self.mappings:
            if mapping.reference_column not in self.reference.columns:
                raise ValueError(f"Reference column not found: {mapping.reference_column}")
            if mapping.raw_column not in self.raw.columns:
                raise ValueError(f"Raw Data column not found: {mapping.raw_column}")
            for label, frame in (
                ("Preview FullMap", self.preview_raw),
                ("Final Raw Data", self.final_raw),
                ("Final Match Raw Data", self.final_match_raw),
            ):
                if frame is not None and mapping.raw_column not in frame.columns:
                    raise ValueError(
                        f"{label} column not found for {mapping.name}: {mapping.raw_column}"
                    )
        if self.workbook_type == "type1" and self.match_type not in MATCH_TYPES:
            raise ValueError("Match type must be TEM, NOVA, or KLA.")
        if self.result_mode not in _ALLOWED_RESULT_MODES:
            raise ValueError("Result mode must be preview or final.")
        if self.bias_mode not in _ALLOWED_BIAS_MODES:
            raise ValueError("Bias mode must be absolute or percent.")
        if (
            not self.bias_views
            or len(set(self.bias_views)) != len(self.bias_views)
            or any(view not in _ALLOWED_BIAS_MODES for view in self.bias_views)
        ):
            raise ValueError("Bias views must contain absolute, percent, or both.")
        if self.bias_mode not in self.bias_views:
            raise ValueError("The primary Bias mode must be included in Bias views.")
        if (
            self.setup_splitter_sizes is not None
            and (
                len(self.setup_splitter_sizes) != 3
                or any(size < 0 for size in self.setup_splitter_sizes)
            )
        ):
            raise ValueError("Setup splitter layout must contain three non-negative sizes.")
        mapping_names = tuple(mapping.name for mapping in self.mappings)
        if (
            len(set(self.parameter_order)) != len(self.parameter_order)
            or set(self.parameter_order) != set(mapping_names)
        ):
            raise ValueError("Parameter order must contain every mapped parameter once.")

    @staticmethod
    def _validate_stage_source(frame, label):
        if frame is None:
            return
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"{label} must be a pandas DataFrame.")
        if frame.empty:
            raise ValueError(f"{label} must contain at least one data row.")
        if len(frame) > MAX_ROWS:
            raise ValueError(f"{label} supports at most {MAX_ROWS:,} rows.")
        if not frame.columns.is_unique:
            raise ValueError(f"{label} column names must be unique.")
        if _ROW_COLUMN in frame.columns:
            raise ValueError(f"{_ROW_COLUMN!r} is reserved for WKB storage.")

    @staticmethod
    def _validate_workspace_snapshot(frame, label):
        if frame is None:
            return
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"{label} must be a pandas DataFrame.")
        if len(frame) > MAX_ROWS:
            raise ValueError(f"{label} supports at most {MAX_ROWS:,} rows.")
        if not frame.columns.is_unique:
            raise ValueError(f"{label} column names must be unique.")
        if _ROW_COLUMN in frame.columns:
            raise ValueError(f"{_ROW_COLUMN!r} is reserved for WKB storage.")

    @staticmethod
    def suggest_mappings(reference, raw):
        """Match `<name> Reference` columns to Raw Data columns by normalized name."""
        raw_names = {}
        for column in raw.columns:
            raw_names.setdefault(_normalized(column), []).append(str(column))
        mappings = []
        for column in reference.columns:
            text = str(column).strip()
            if not text.lower().endswith(" reference"):
                continue
            name = text[:-len(" reference")].strip()
            candidates = raw_names.get(_normalized(name), [])
            if len(candidates) == 1:
                mappings.append(ParameterMapping(name, str(column), candidates[0]))
        return tuple(mappings)

    @property
    def mapping_columns(self):
        """The (name, Reference, Raw) triplets one fitted Card is keyed on."""
        return tuple(
            (mapping.name, mapping.reference_column, mapping.raw_column)
            for mapping in self.mappings
        )

    def plan_inputs(self, prepared_plan=None):
        """Resolve the included rows and Group plan this workbook analyzes."""
        analysis_raw = (
            self.final_match_raw
            if self.result_mode == "final" and self.final_match_raw is not None
            else self.raw
        )
        analysis_raw = self.effective_raw(analysis_raw)
        alignment = self.id_alignment(analysis_raw) if self.workbook_type == "type2" else None
        analysis_reference = alignment.reference if alignment is not None else self.reference
        from ..match_groups import GroupPlan, applied_state
        # TEM now shares the same optional Head/Mark grouping as KLA and NOVA.
        state = self.grouping_state
        flags = self.test_flags
        plan = prepared_plan
        expected = applied_state(state)
        expected_flags = expected.pop('flags', None)
        if expected_flags is None:
            if flags is not None and len(flags.columns):
                expected_flags = flags.iloc[:, 0].tolist()
            else:
                from ..match_groups import normalized
                column = next((c for c in analysis_raw if normalized(c) == 'testflag'), None)
                expected_flags = analysis_raw[column].tolist() if column else []
        expected_flags = expected_flags + [''] * (len(analysis_raw) - len(expected_flags))
        if not (plan is not None and plan.raw is analysis_raw
                and (plan.reference is analysis_reference or (alignment is not None and plan.reference.equals(analysis_reference)))
                and {k: v for k, v in plan.state.items() if k != 'flags'} == expected
                and plan.order_frame['TestFlag'].tolist() == expected_flags):
            plan = GroupPlan(analysis_raw, flags, state, analysis_reference)
        if alignment is not None:
            plan.id_alignment = alignment
        if (plan.enabled or state.get("data_selection") is not None) and self.result_mode == "final" and self.final_match_raw is not None:
            from ..match_groups import row_ids
            if row_ids(self.raw) != row_ids(analysis_raw):
                raise ValueError("Preview/Final source identities differ; classifications cannot be shared by row count alone.")
        if not plan.included_rows and plan.state["data_selection"] is None:
            raise ValueError("No paired records pass the current filters.")
        return plan, analysis_raw

    def reuses(self, result, plan, source, source_rows):
        """True while a previous result still fits this workbook's paired rows.

        Group names, order and axes live on the plan, so renaming or reordering
        Groups reuses the fitted Cards and only swaps that plan in.
        """
        if result is None:
            return False
        return (
            result.match_type == self.match_type
            and result.result_mode == self.result_mode
            and result.bias_mode == self.bias_mode
            and result.mapping_columns == self.mapping_columns
            and result._card_source == source and result._card_fit_rows == source_rows
            and result.group_plan.raw.attrs.get("metrology_wafer_id_mapping") == plan.raw.attrs.get("metrology_wafer_id_mapping")
            and result.group_plan.ids == plan.ids
            and result.source_rows == plan.included_rows
        )

    def analyze(self, reuse=None, *, prepared_plan=None, metadata_from=None):
        """Fit every mapping against the paired rows the current Group plan keeps.

        ``reuse`` is a result from an untouched workbook: its Cards stay and
        only the Group plan, wafer summaries and Bias limits are refreshed.
        ``metadata_from`` may supply label metadata after a numeric edit; every
        source dependency is compared and fitted Cards are still recomputed.
        """
        plan, analysis_raw = self.plan_inputs(prepared_plan)
        source = self.card_sources[self.result_mode]
        source_rows = fit_rows(source, plan, self.workbook_type)
        offset_labels = ()
        offset = source.get("mark2_offset")
        if self.workbook_type == "type2" and self.result_mode == "preview" and offset and offset["enabled"]:
            labels = mark2_field_labels(plan, offset["field"])
            if labels is not None:
                offset_labels = tuple(labels[row] for row in plan.included_rows)
        if self.type2_tem:
            plan = copy(plan)
            paired = {i for i, pos in enumerate(plan.id_alignment.reference_rows) if pos is not None}
            plan.included_rows = tuple(i for i in plan.included_rows if i in paired)
            plan.display_rows = tuple(i for i in plan.display_rows if i in paired)
            source_rows = tuple(i for i in source_rows if i in paired)
        if not self.type2_tem and self.reuses(reuse, plan, source, source_rows):
            reuse._measurement_spans.clear()
            reuse.group_plan = plan
            reuse.source_rows = plan.included_rows
            reuse._group_cards = {}
            reuse._mappings = self.mappings
            reuse._mapping_by_name = {mapping.name: mapping for mapping in self.mappings}
            if reuse._offset_labels != offset_labels:
                reuse._offset_labels = offset_labels
                reuse._mark2_offsets = {}
            # Bias limits are workbook inputs, not fit results.
            reuse.set_bias_limit(self.bias_limit)
            return reuse
        reference_frame = plan.reference if self.workbook_type == "type2" else self.reference
        if len(reference_frame) < len(analysis_raw):
            # Missing trailing Reference is a missing pair, not a reason to
            # discard Raw rows or compact later measurements into empty slots.
            # Padding belongs only to derived analysis, never the source table.
            reference_frame = reference_frame.reset_index(drop=True).reindex(range(len(analysis_raw)))
        reference_frame = reference_frame.iloc[list(plan.included_rows)]
        analysis_raw = analysis_raw.iloc[list(plan.included_rows)]
        tem_values = {}
        if self.type2_tem:
            from ..tem_match import split_values
            reference_frame, tem_values = split_values(reference_frame, self.mappings, self.tem)
        fit_reference, fit_raw = reference_frame, analysis_raw
        if source["mode"] == "group" and source_rows != plan.included_rows:
            included = set(source_rows)
            positions = [index for index, row in enumerate(plan.included_rows) if row in included]
            fit_reference, fit_raw = reference_frame.iloc[positions], analysis_raw.iloc[positions]
        cards, issues = {}, {}
        manual = manual_cards(source) if source["mode"] == "manual" else None
        for mapping in self.mappings:
            if manual is not None:
                coefficients = manual.get(mapping_key(mapping))
                if coefficients is None:
                    issues[mapping.name] = "Enter this parameter's Slope and Intercept in Edit coefficients."
                    coefficients = (np.nan, np.nan)
                cards[mapping.name] = Card(*coefficients, np.nan, 0)
                continue
            reference = pd.to_numeric(fit_reference[mapping.reference_column], errors="coerce").to_numpy(float)
            raw = pd.to_numeric(fit_raw[mapping.raw_column], errors="coerce").to_numpy(float)
            try:
                cards[mapping.name] = _fit_card(raw, reference, mapping.name)
            except ValueError as error:
                if source["mode"] == "all" and self.workbook_type == "type1" and plan.state["data_selection"] is None:
                    raise
                if source["mode"] == "group":
                    issues[mapping.name] = (str(error) if source_rows else
                                            "Choose a group or Mark2 label with participating rows.")
                cards[mapping.name] = Card(np.nan, np.nan, np.nan, int((np.isfinite(raw) & np.isfinite(reference)).sum()))
        result = MatchAnalysisResult(
            reference_frame, analysis_raw, self.mappings, cards,
            self.result_mode, self.bias_mode, self.match_type, self.bias_limit,
            workbook_type=self.workbook_type, offset_labels=offset_labels,
        )
        result.tem_values = tem_values
        result.card_issues = issues
        result._card_source = deepcopy(source)
        result._card_fit_rows = source_rows
        result.group_plan = plan
        result.id_alignment = getattr(plan, "id_alignment", None)
        result.source_rows = plan.included_rows
        result._group_cards = {}
        if (metadata_from is not None and result.source_rows == metadata_from.source_rows
                and plan.state == metadata_from.group_plan.state):
            for key, (old_source, measurements) in metadata_from._measurements.items():
                requested, wafer_only = key
                try:
                    source, column = _wafer_groups(result._reference, result._raw, requested)
                except ValueError:
                    continue
                aliases = {"waferid", "wafer", "waferno", "lotid", "lot", "lotno", "padname", "pad"}
                columns = [name for name in source if name == column or _normalized(name) in aliases]
                if (len(source) == len(old_source) and source.columns.equals(old_source.columns)
                        and source[columns].equals(old_source[columns])):
                    result._measurements[key] = source, measurements
                    if not wafer_only:
                        result._measurement_spans.update({
                            span_key: value for span_key, value in metadata_from._measurement_spans.items()
                            if span_key[0] == requested
                        })
        return result

    def id_alignment(self, raw=None):
        """Align a derived Reference to Raw; source tables stay literal and independent."""
        if raw is None:
            raw = self.final_match_raw if self.result_mode == "final" and self.final_match_raw is not None else self.raw
        return align_reference(self.reference, self.effective_raw(raw), self.matching_keys)

    def effective_raw(self, raw=None):
        """Canonical processing IDs, separate from the persisted Raw source."""
        from ..wafer_id_mapping import apply
        raw = self.raw if raw is None else raw
        for source, result in self._effective_raw_cache:
            if source is raw:
                return result
        result = apply(raw, self.wafer_id_mapping)
        self._effective_raw_cache = [(raw, result), *self._effective_raw_cache[:3]]
        return result

    def participating_frame(self, frame, *, paired_source=False, apply_selection=True):
        """Project traceable Workbook rows; never position-match independent data."""
        from ..match_groups import applied_state, participation_rows, participation_source_keys
        selection = applied_state(self.grouping_state)["data_selection"]
        if selection is None or not apply_selection:
            return frame.reset_index(drop=True).copy()
        source = self.final_match_raw if self.result_mode == "final" and self.final_match_raw is not None else self.raw
        keys = participation_source_keys(source)
        allowed = set(participation_rows(source, selection))
        if paired_source:
            return frame.iloc[sorted(allowed)].reset_index(drop=True).copy()
        excluded = {key for i, key in enumerate(keys) if i not in allowed}
        # Identity columns, including duplicate occurrences, are preserved by
        # the derived KLA/NOVA data. Independent TEM tables are not this source.
        if self.match_type == "TEM" and not self.type2_tem:
            return frame.reset_index(drop=True).copy()
        if not any("".join(c.lower() for c in str(column) if c.isalnum()) in ("waferid", "cursmefilepath") for column in source) and not frame.equals(source):
            return frame.reset_index(drop=True).copy()
        return frame.iloc[[i for i, key in enumerate(participation_source_keys(frame)) if key not in excluded]].reset_index(drop=True).copy()

    def stage_frame(self, stage, *, apply_card=None, apply_selection=True, use_snapshot=True,
                    analysis_result=None):
        """Build map-ready Preview or Final rows while preserving wafer metadata.

        ``apply_card`` defaults to the stage's historical behaviour: Preview
        runs every mapped parameter through its Card, Final uses the table as
        it was pasted. Passing ``apply_card=False`` returns the untouched
        measurement values so a workspace can offer the Card as a choice.
        ``use_snapshot=False`` derives the current stage source for a linked
        Map without replacing or mutating the stored independent Map snapshot.
        """
        stage = str(stage).lower()
        if stage not in _ALLOWED_RESULT_MODES:
            raise ValueError("Stage must be preview or final.")
        if apply_card is None:
            apply_card = stage == "preview"
        snapshot = self.preview_map if stage == "preview" else self.final_map
        if use_snapshot and snapshot is not None:
            return self._saved_analysis_frame(snapshot, apply_selection=apply_selection)
        source = self.preview_raw if stage == "preview" else self.final_raw
        if source is None:
            if self.match_type == "TEM" and not self.type2_tem:
                return pd.DataFrame()
            source = (
                self.final_match_raw
                if stage == "final" and self.final_match_raw is not None
                else self.raw
            )
        source = self.effective_raw(source)
        frame = source.reset_index(drop=True).copy()
        result = (analysis_result or self._analyze_stage(stage)) if apply_card else None
        offset_labels = None
        if stage == "preview" and result is not None and result._offset_labels:
            field = result._card_source["mark2_offset"]["field"]
            plan = result.group_plan
            if source is plan.raw:
                offset_labels = mark2_field_labels(plan, field)
            else:
                from ..mark2 import labels_for_raw
                mark2 = plan.state["mark2"]
                try:
                    offset_labels = tuple(label for (label,) in labels_for_raw(source, {**mark2, "selected": [field]}))
                except ValueError:
                    # An independent source may lack the identity fields used by Mark2.
                    pass
        targets = {mapping.name for mapping in self.mappings}
        for mapping in self.mappings:
            if mapping.raw_column not in source.columns:
                raise ValueError(
                    f"{stage.title()} data column not found for {mapping.name}: "
                    f"{mapping.raw_column}"
                )
            if not apply_card:
                # A linked editor owns the complete literal Raw source. Keep a
                # noncolliding Match alias for older saved parameter choices,
                # but never rename, round or overwrite a source column.
                if mapping.name not in frame:
                    frame[mapping.name] = source[mapping.raw_column].to_numpy(copy=True)
                continue
            values = pd.to_numeric(source[mapping.raw_column], errors="coerce").to_numpy(float)
            card = result.card(mapping.name)
            corrected = card.slope * values + card.intercept
            if offset_labels is not None:
                corrected += result._offset_values(mapping.name, offset_labels)
            frame[mapping.name] = corrected
            if (mapping.name != mapping.raw_column and mapping.raw_column not in targets
                    and mapping.raw_column in frame):
                frame.drop(columns=[mapping.raw_column], inplace=True)
        if not apply_card:
            frame.attrs["raw_parameter_columns"] = tuple(source.columns)
        return self.participating_frame(
            frame,
            paired_source=source is self.raw or source is self.final_match_raw,
            apply_selection=apply_selection,
        )

    def _analyze_stage(self, stage):
        stage = str(stage).lower()
        if stage not in _ALLOWED_RESULT_MODES:
            raise ValueError("Stage must be preview or final.")
        if stage == self.result_mode:
            return self.analyze()
        book = copy(self)
        book.result_mode = stage
        return book.analyze()

    def parameter_cards(self, *, stage=None):
        """Return the fitted Card of every mapping as {(name): (slope, intercept)}."""
        result = self._analyze_stage(stage or self.result_mode)
        return {
            mapping.name: (
                result.card(mapping.name).slope,
                result.card(mapping.name).intercept,
            )
            for mapping in self.mappings
        }

    def _saved_analysis_frame(self, snapshot, *, apply_selection):
        from ..wafer_id_mapping import apply

        frame = apply(snapshot, self.wafer_id_mapping, allow_missing_fields=True)
        return self.participating_frame(frame, apply_selection=apply_selection)

    def dynamic_frame(self, stage, *, apply_card=None, apply_selection=True):
        """Return the stage's saved Dynamic table or its stage-data default."""
        stage = str(stage).lower()
        if stage not in _ALLOWED_RESULT_MODES:
            raise ValueError("Stage must be preview or final.")
        snapshot = (
            self.preview_dynamic if stage == "preview" else self.final_dynamic
        )
        if snapshot is not None:
            return self._saved_analysis_frame(snapshot, apply_selection=apply_selection)
        return self.stage_frame(stage, apply_card=apply_card, apply_selection=apply_selection)

    def to_snapshot(self):
        from ..workspace_store import WorkspaceSnapshot
        frames = {"reference": self.reference, "raw": self.raw}
        if self.test_flags is not None:
            frames["test_flags"] = self.test_flags
        for name in ("preview_raw", "final_raw", "final_match_raw", "preview_map",
                     "final_map", "preview_dynamic", "final_dynamic"):
            frame = getattr(self, name)
            if frame is not None:
                frames[name] = frame
        frames.update(self.workspace_frames)
        state = {name: getattr(self, name) for name in (
            "workbook_type", "matching_keys", "wafer_id_mapping", "match_type", "result_mode", "bias_mode", "bias_views",
            "setup_splitter_sizes", "parameter_order", "workspace_selections",
            "correlation_selections", "trend_axis_settings", "grouping_state", "bias_limit", "card_sources")}
        if self.type2_tem:
            state["tem"] = deepcopy(self.tem)
        state["mappings"] = []
        for mapping in self.mappings:
            record = asdict(mapping)
            if mapping.unit is None:
                record.pop("unit")
            state["mappings"].append(record)
        return WorkspaceSnapshot("match_workbook", frames, {"match": state, **self.workspace_states})

    def save(self, path):
        from ..workspace_store import save_workspace
        return save_workspace(path, self.to_snapshot())

    @classmethod
    def from_snapshot(cls, snapshot):
        if snapshot.workspace_type != "match_workbook":
            raise ValueError("This WKB is not a Match Workbook.")
        state = dict(snapshot.states["match"])
        state.pop("draft", None)
        state["mappings"] = tuple(ParameterMapping(**record) for record in state["mappings"])
        names = ("reference", "raw", "test_flags", "preview_raw", "final_raw", "final_match_raw",
                 "preview_map", "final_map", "preview_dynamic", "final_dynamic")
        frames = {name: snapshot.frames[name] for name in names if name in snapshot.frames}
        return cls(**frames, **state,
                   workspace_states={key: value for key, value in snapshot.states.items() if key != "match"},
                   workspace_frames={key: value for key, value in snapshot.frames.items() if key not in names})

    @classmethod
    def load(cls, path):
        from ..workspace_store import load_workspace
        return cls.from_snapshot(load_workspace(path, expected_type="match_workbook"))

    @classmethod
    def _load_legacy(cls, path):
        source = Path(path)
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            try:
                metadata = pd.read_sql_query("SELECT * FROM metadata LIMIT 1", connection).iloc[0]
            except (sqlite3.DatabaseError, IndexError, pd.errors.DatabaseError) as error:
                raise ValueError("This file is not a valid Matching Workbook (WKB).") from error
            schema_version = int(metadata["schema_version"])
            if schema_version not in set(range(1, SCHEMA_VERSION + 1)):
                raise ValueError(
                    f"Unsupported WKB schema {metadata['schema_version']}; "
                    f"expected 1 through {SCHEMA_VERSION}."
                )
            mapping_rows = pd.read_sql_query(
                "SELECT name, reference_column, raw_column FROM parameter_mappings ORDER BY position",
                connection,
            )
            reference = _read_frame(connection, "reference_data")
            raw = _read_frame(connection, "raw_data")
            preview_raw = (
                _read_frame(connection, "preview_raw_data")
                if schema_version >= 2 and _table_exists(connection, "preview_raw_data")
                else None
            )
            final_raw = (
                _read_frame(connection, "final_raw_data")
                if schema_version >= 2 and _table_exists(connection, "final_raw_data")
                else None
            )
            final_match_raw = (
                _read_frame(connection, "final_match_raw_data")
                if schema_version >= 3
                and _table_exists(connection, "final_match_raw_data")
                else None
            )
            preview_map = (
                _read_frame(connection, "preview_map_data")
                if schema_version >= 4 and _table_exists(connection, "preview_map_data")
                else None
            )
            final_map = (
                _read_frame(connection, "final_map_data")
                if schema_version >= 4 and _table_exists(connection, "final_map_data")
                else None
            )
            preview_dynamic = (
                _read_frame(connection, "preview_dynamic_data")
                if schema_version >= 5
                and _table_exists(connection, "preview_dynamic_data")
                else None
            )
            final_dynamic = (
                _read_frame(connection, "final_dynamic_data")
                if schema_version >= 5
                and _table_exists(connection, "final_dynamic_data")
                else None
            )
        mappings = tuple(ParameterMapping(row.name, row.reference_column, row.raw_column)
                         for row in mapping_rows.itertuples(index=False))
        saved_bias_views = (
            str(metadata["bias_views"]).split(",")
            if "bias_views" in metadata.index
            and pd.notna(metadata["bias_views"])
            and str(metadata["bias_views"]).strip()
            else None
        )
        saved_splitter_sizes = None
        if (
            "setup_splitter_sizes" in metadata.index
            and pd.notna(metadata["setup_splitter_sizes"])
            and str(metadata["setup_splitter_sizes"]).strip()
        ):
            try:
                saved_splitter_sizes = tuple(
                    int(size)
                    for size in str(metadata["setup_splitter_sizes"]).split(",")
                )
            except ValueError as error:
                raise ValueError(
                    "This Matching Workbook has an invalid saved layout."
                ) from error
        saved_parameter_order = None
        if (
            "parameter_order" in metadata.index
            and pd.notna(metadata["parameter_order"])
            and str(metadata["parameter_order"]).strip()
        ):
            try:
                saved_parameter_order = tuple(
                    str(name) for name in json.loads(metadata["parameter_order"])
                )
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                raise ValueError(
                    "This Matching Workbook has an invalid saved parameter order."
                ) from error
        saved_workspace_selections = None
        if (
            schema_version >= 6
            and "workspace_selections" in metadata.index
            and pd.notna(metadata["workspace_selections"])
            and str(metadata["workspace_selections"]).strip()
        ):
            try:
                saved_workspace_selections = json.loads(
                    metadata["workspace_selections"]
                )
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                raise ValueError(
                    "This Matching Workbook has invalid workspace selections."
                ) from error
        saved_correlation_selections = None
        if (
            schema_version >= 9
            and "correlation_selections" in metadata.index
            and pd.notna(metadata["correlation_selections"])
            and str(metadata["correlation_selections"]).strip()
        ):
            try:
                saved_correlation_selections = json.loads(
                    metadata["correlation_selections"]
                )
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                raise ValueError(
                    "This Matching Workbook has invalid Correlation/Trend selections."
                ) from error
        saved_trend_axis_settings = None
        if (
            "trend_axis_settings" in metadata.index
            and pd.notna(metadata["trend_axis_settings"])
            and str(metadata["trend_axis_settings"]).strip()
        ):
            try:
                saved_trend_axis_settings = json.loads(metadata["trend_axis_settings"])
            except (TypeError, ValueError) as error:
                raise ValueError(
                    "This Matching Workbook has invalid Trend axis settings."
                ) from error
        return cls(
            reference=reference,
            raw=raw,
            mappings=mappings,
            match_type=metadata["match_type"],
            result_mode=metadata["result_mode"],
            bias_mode=metadata["bias_mode"],
            bias_views=saved_bias_views,
            preview_raw=preview_raw,
            final_raw=final_raw,
            final_match_raw=final_match_raw,
            preview_map=preview_map,
            final_map=final_map,
            preview_dynamic=preview_dynamic,
            final_dynamic=final_dynamic,
            setup_splitter_sizes=saved_splitter_sizes,
            parameter_order=saved_parameter_order,
            workspace_selections=saved_workspace_selections,
            correlation_selections=saved_correlation_selections,
            trend_axis_settings=saved_trend_axis_settings,
        )


def _wafer_groups(reference, raw, requested=None):
    if requested:
        if requested in raw.columns:
            return raw, requested
        if requested in reference.columns:
            return reference, requested
        raise ValueError(f"Wafer column not found: {requested}")
    preferred = {"waferid", "wafer"}
    for frame in (raw, reference):
        for column in frame.columns:
            if _normalized(column) in preferred:
                return frame, column
    raise ValueError("No Wafer ID column was found for single-wafer metrics.")

def _normalized(value):
    return "".join(character.lower() for character in str(value) if character.isalnum())


def _fit_card(raw, reference, parameter):
    valid = np.isfinite(raw) & np.isfinite(reference)
    x, y = raw[valid], reference[valid]
    if len(x) < 2:
        raise ValueError(f"{parameter}: at least two numeric Reference/Raw pairs are required.")
    x_delta = x - x.mean()
    denominator = float(np.dot(x_delta, x_delta))
    if denominator == 0:
        raise ValueError(f"{parameter}: Raw Data values must not all be identical.")
    y_mean = float(y.mean())
    slope = float(np.dot(x_delta, y - y_mean) / denominator)
    intercept = float(y_mean - slope * x.mean())
    fitted = slope * x + intercept
    residual_sum = float(np.dot(y - fitted, y - fitted))
    total_sum = float(np.dot(y - y_mean, y - y_mean))
    r_squared = float(1.0 - residual_sum / total_sum) if total_sum else np.nan
    if np.isfinite(r_squared) and abs(r_squared - 1.0) < 1e-14:
        r_squared = 1.0
    return Card(slope, intercept, r_squared, int(valid.sum()))


def _write_frame(connection, table, frame):
    stored = frame.reset_index(drop=True).copy()
    stored.insert(0, _ROW_COLUMN, np.arange(len(stored), dtype=np.int64))
    stored.to_sql(table, connection, index=False, if_exists="replace", chunksize=2_000)


def _read_frame(connection, table):
    frame = pd.read_sql_query(f'SELECT * FROM "{table}" ORDER BY "{_ROW_COLUMN}"', connection)
    return frame.drop(columns=[_ROW_COLUMN])


def _table_exists(connection, table):
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


__all__ = [
    "Card", "MAX_PARAMETERS", "MAX_ROWS", "MatchAnalysisResult",
    "MatchWorkbook", "ParameterMapping", "SCHEMA_VERSION",
]
