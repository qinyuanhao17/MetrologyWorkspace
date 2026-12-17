"""Pure measurement/group preparation for owned linked-source snapshots."""
from .data import inspect_table
from .measurements import default_identity_columns, detect_measurements


def prepare_workbook_participation(book):
    """Detach the shared source exclusions before publishing any child widgets."""
    selection = book.grouping_state.get("applied", book.grouping_state)["data_selection"]
    source = book.final_match_raw if book.result_mode == "final" and book.final_match_raw is not None else book.raw
    return prepare_source_participation(source, selection, book=book,
                                        wafer_excluded=book.wafer_excluded_rows(source))


def prepare_source_participation(source, selection, *, book=None, wafer_excluded=()):
    from .match_groups import participation_rows, participation_source_keys
    from .selection_script import selection_view
    allowed = set(participation_rows(source, selection)) if selection is not None else set(range(len(source)))
    allowed.difference_update(wafer_excluded)
    return {"book": book, "hide_excluded": bool((selection or {}).get("hide_excluded", False)),
            "view": selection_view(selection),
            "excluded": frozenset(key for row, key in enumerate(participation_source_keys(source))
                                  if row not in allowed)}


def same_measurement_choices(previous, frame, metrics, candidates):
    """Only changes to still-numeric, non-grouping parameters are immaterial."""
    from .data import _has_numeric_value
    if (previous is None or not frame.columns.is_unique or not frame.columns.equals(previous.columns)
            or not frame.index.equals(previous.index)):
        return False
    parameters = set(metrics) - set(candidates)
    for name in frame:
        if frame[name].equals(previous[name]):
            continue
        if name not in parameters or not _has_numeric_value(frame[name]):
            return False
    return True


def prepare_measurement_choices(frame, reset=True, previous_groups=(), *, include_fit_quality=True):
    detected_wafer, counts, metrics = inspect_table(
        frame, include_fit_quality=include_fit_quality
    )
    normalize = lambda name: "".join(ch.lower() for ch in str(name) if ch.isalnum())
    excluded = {"fieldx", "fieldy", "x", "y", "xmm", "ymm", "xymm", "diex", "diey",
                "dieseq", "diesequence", "diesequenceno", "seq"}
    hints = ("wafer", "lot", "pad", "sample", "id", "name", "tool", "recipe", "group", "run", "batch")
    candidates = [c for c in frame if (c not in metrics or any(h in normalize(c) for h in hints))
                  and normalize(c) not in excluded and "path" not in c.lower()]
    if reset:
        defaults = {"waferid", "wafer", "waferno", "lotid", "lot", "lotno", "padname", "pad"}
        lot_column = next((c for c in candidates if normalize(c) in {"lotid", "lot", "lotno"}), None)
        pad_column = next((c for c in candidates if normalize(c) in {"padname", "pad"}), None)
        identity = default_identity_columns(frame, detected_wafer, lot_column, pad_column)
        if identity:
            # One wafer ID is enough when PAD/Lot stay constant; PAD joins
            # the identity only when it really splits the same wafer.
            chosen_groups = [c for c in candidates if c in identity]
        else:
            chosen_groups = [c for c in candidates if normalize(c) in defaults]
        if detected_wafer and detected_wafer not in chosen_groups:
            chosen_groups.insert(0, detected_wafer)
    else:
        chosen_groups = [c for c in candidates if c in previous_groups]
    primary = next((c for c in chosen_groups if normalize(c) in {"waferid", "wafer", "waferno"}),
                   chosen_groups[0] if chosen_groups else None)
    if not primary:
        counts = {}
    elif primary != detected_wafer:
        _, counts, _ = inspect_table(frame, primary)
    measurements = detect_measurements(frame, primary, chosen_groups, use_die_seq=False)
    return counts, metrics, candidates, chosen_groups, primary, measurements


def wafer_excluded_rows(frame, choices, *, measurements=None):
    """Resolve disabled measurement identities and the record limit on this source."""
    disabled = set(choices.get("disabled_wafers", ()))
    threshold = choices.get("min_records", 0)
    if not disabled and not threshold:
        return frozenset()
    if measurements is None:
        groups = choices.get("group_columns")
        *_, measurements = prepare_measurement_choices(frame, groups is None, groups or ())
    return frozenset(row for measurement in measurements
                     if measurement.key in disabled or len(measurement.rows) <= threshold
                     for row in measurement.rows)
