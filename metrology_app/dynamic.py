"""Cycle inference and per-die repeatability statistics for Dynamic tests."""

from __future__ import annotations

import pandas as pd

from .data import die_sequence_column


def _is_report_separator(column):
    text = "" if column is None else str(column).strip()
    return not text or text.lower() == "nan" or text.lower().startswith("unnamed:")


def prepare_dynamic_frame(
    frame,
    *,
    die_column="Die Seq",
    path_column="Cur SME File Path",  # Retained for callers. Paths no longer define cycles.
    cycle_column="Cycle",
):
    """Number observations for each Die independently in source row order.

    Old pasted pivot reports are commonly separated from the raw columns by an
    empty Excel column. Everything from that separator onward is deliberately
    discarded so report values cannot be selected as fresh measurements.
    """
    prepared = pd.DataFrame(frame).copy()
    if prepared.empty and not len(prepared.columns):
        return prepared.reset_index(drop=True)
    separator = next(
        (index for index, column in enumerate(prepared.columns)
         if _is_report_separator(column)),
        len(prepared.columns),
    )
    prepared = prepared.iloc[:, :separator].copy()
    if die_column == "Die Seq" and die_column not in prepared:
        die_column = die_sequence_column(prepared.columns) or die_column
    if die_column not in prepared:
        raise ValueError("Select a Die column in Wafers.")
    if cycle_column in prepared:
        prepared = prepared.drop(columns=[cycle_column])
    # Count rows, including measurements whose individual parameter is blank.
    # Keep the original Die labels and row positions for editing and export.
    dies = prepared[die_column]
    keys = dies.mask(dies.astype(str).str.strip().eq(""))
    cycles = keys.groupby(keys, sort=False).cumcount() + 1
    die_position = prepared.columns.get_loc(die_column)
    prepared.insert(die_position + 1, cycle_column, cycles.to_numpy())
    return prepared.reset_index(drop=True)


def _sort_measurement_labels(values):
    def key(value):
        try:
            return (0, float(value), str(value))
        except (TypeError, ValueError):
            return (1, 0.0, str(value))
    return sorted(values, key=key)


def dynamic_pivot(
    frame,
    parameter,
    *,
    die_column="Die Seq",
    cycle_column="Cycle",
):
    """Build Cycle × Die values and append per-die sample 3σ as the last row."""
    if die_column == "Die Seq" and die_column not in frame:
        die_column = die_sequence_column(frame.columns) or die_column
    required = (cycle_column, die_column, parameter)
    missing = [column for column in required if column not in frame]
    if missing:
        raise ValueError(f"Dynamic data is missing: {', '.join(missing)}")
    values = frame.loc[:, required].copy()
    values[parameter] = pd.to_numeric(values[parameter], errors="coerce")
    values = values.dropna(subset=[cycle_column, die_column])
    if values.duplicated([cycle_column, die_column]).any():
        raise ValueError(
            "Dynamic data contains a duplicate Cycle / Die Seq pair; "
            "split the measurement set instead of averaging it."
        )
    if not values[parameter].notna().any():
        raise ValueError(f"{parameter} has no numeric Dynamic values.")
    pivot = values.pivot(index=cycle_column, columns=die_column, values=parameter)
    pivot = pivot.reindex(
        index=_sort_measurement_labels(pivot.index),
        columns=_sort_measurement_labels(pivot.columns),
    )
    pivot.loc["3 Sigma"] = pivot.std(axis=0, ddof=1) * 3.0
    pivot.index.name = cycle_column
    pivot.columns.name = die_column
    return pivot


def cycle_trend(
    frame,
    parameter,
    *,
    die_column="Die Seq",
    cycle_column="Cycle",
):
    """Return Cycle × Die values for the Dynamic Trend tab.

    One curve per Die Seq is drawn against the Cycle axis, so the derived
    ``3 Sigma`` row of `dynamic_pivot` is dropped. Duplicate Cycle/Die pairs and
    empty measurements follow exactly the same rules as the pivot.
    """
    pivot = dynamic_pivot(
        frame, parameter, die_column=die_column, cycle_column=cycle_column
    )
    return pivot.iloc[:-1]


def selected_measurement_rows(frame, selection):
    """Return the rows of the one selected measurement set.

    Row positions are preserved so a pivot or trend point can be mapped back to
    the exact Data sheet row it came from.
    """
    selected = list(selection.get("wafers", ()))
    groups = selection.get("groups", {})
    if len(selected) != 1:
        raise ValueError("Select exactly one measurement set in Data.")
    indices = list(groups.get(selected[0], ()))
    if not indices:
        raise ValueError("The selected measurement set has no rows.")
    return frame.iloc[indices]


def changed_dynamic_parameters(before, after, old_selection, selection):
    """Return value-only changed parameters, or None when layout must rebuild.

    A replacement paste may omit the generated Cycle column. Its source
    column offsets can change while the plotted data and row map stay valid.
    """
    if not before.index.equals(after.index):
        return None
    if not before.columns.equals(after.columns):
        if not before.columns.drop("Cycle", errors="ignore").equals(
                after.columns.drop("Cycle", errors="ignore")):
            return None
    die_column = selection.get("die_column") or die_sequence_column(after.columns)
    # A different group label can still select exactly the same source rows.
    if old_selection != selection:
        if any(old_selection.get(key) != selection.get(key) for key in ("metrics", "die_column")):
            return None
        try:
            old_rows = selected_measurement_rows(before, old_selection)
            new_rows = selected_measurement_rows(after, selection)
        except ValueError:
            return None
        if not old_rows.index.equals(new_rows.index):
            return None
    if die_column not in before or die_column not in after or not before[die_column].equals(after[die_column]):
        return None
    parameters = list(selection.get("metrics", ()))
    if any(parameter not in before or parameter not in after for parameter in parameters):
        return None
    return [parameter for parameter in parameters
            if before.columns.get_loc(parameter) != after.columns.get_loc(parameter)
            or not before[parameter].equals(after[parameter])]


__all__ = [
    "changed_dynamic_parameters",
    "cycle_trend",
    "dynamic_pivot",
    "prepare_dynamic_frame",
    "selected_measurement_rows",
]
