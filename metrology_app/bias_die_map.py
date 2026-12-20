"""Source-row-aligned absolute-Bias points; no spectral sample decoding."""
from dataclasses import dataclass
import json
import math

import numpy as np
import pandas as pd

from .data import coordinates, die_sequence_column
from .match_groups import normalized
from .selection_script import canonical_die
from .sme_spectra import SpectrumIdentity


@dataclass(frozen=True)
class DieMapPoint:
    key: str
    identity: SpectrumIdentity
    x_mm: float
    y_mm: float

    @property
    def has_map_point(self):
        return True

    @property
    def sort_key(self):
        return (self.identity.die_seq or 0, self.key)


def out_of_range_rows(result, parameter):
    bias = result.series(parameter)["Bias"].to_numpy(float)
    rows = result.source_rows
    if len(rows) != len(bias):
        raise ValueError("Analysis source-row identities do not match the Bias values.")
    return {row for row, value in zip(rows, bias)
            if np.isfinite(value) and abs(value) > result.bias_limits[parameter]}


def die_map_points(raw, source_rows, metadata=()):
    """Join Wafer/Lot/PAD/Die to embedded XY; prefer explicitly labelled mm columns."""
    columns = {normalized(name): name for name in raw}
    def column(*aliases):
        return next((columns[a] for a in aliases if a in columns), None)
    identities = [column("waferid", "wafer", "waferno"), column("lotid", "lot"),
                  column("padname", "pad"), die_sequence_column(raw.columns) or column("dieorder", "die")]
    if identities[0] is None or identities[3] is None:
        raise ValueError("Die Map requires Wafer ID and Die Seq columns.")
    xy = column("xmm"), column("ymm")
    if not all(xy) and (combined := column("xymm")) is not None:
        xy = combined, combined
    embedded = coordinates(raw, *xy).to_numpy(dtype=float, na_value=np.nan) if all(xy) else None
    fields = (column("fieldx", "colx", "refdiecol", "relativecolumn", "diecol", "chipx"),
              column("fieldy", "rowy", "refdierow", "relativerow", "dierow", "chipy"))
    def field_index(value):
        try:
            return int(canonical_die(value))
        except ValueError:
            return None

    tool = column("toolsn")
    lookup = {}
    for record in metadata:
        data = json.loads(record) if isinstance(record, str) else record
        identity = data.get("identity", {})
        if not identity:
            continue  # Paths-only drafts contain no cached coordinates.
        try:
            pos = float(data["x_mm"]), float(data["y_mm"])
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in pos):
            continue
        key = tuple(str(identity.get(k, "")).strip() for k in ("wafer", "lot", "pad")) + (canonical_die(identity.get("die_seq", "")),)
        pair = tuple(field_index(identity.get(name)) for name in ("field_x", "field_y"))
        lookup.setdefault(key, {}).setdefault(pos, set()).add(pair)
    points, issues = [], []
    for row in source_rows:
        values = raw.iloc[row]
        def text(name):
            return "" if name is None or pd.isna(values[name]) else str(values[name]).strip()
        key = tuple(text(name) for name in identities[:3]) + (canonical_die(text(identities[3])),)
        try:
            if embedded is not None:
                pos = tuple(embedded[row])
            else:
                candidates = lookup.get(key, {})
                if len(candidates) != 1:
                    raise ValueError("missing or ambiguous spectral XY")
                pos = next(iter(candidates))
            if not all(math.isfinite(v) for v in pos):
                raise ValueError("non-finite XY")
            die = int(key[3])
            field_values = [field_index(text(name)) for name in fields]
            matches = lookup.get(key, {}).get(pos, ())
            if None in field_values and len(matches) == 1:
                pair = next(iter(matches))
                if all(value is None or value == cached for value, cached in zip(field_values, pair)):
                    field_values = pair
        except (TypeError, ValueError) as error:
            issues.append(f"Source row {row + 1}: {error}")
            continue
        identity = SpectrumIdentity(key[0], key[1], key[2], die, "", tool_sn=text(tool),
                                    field_x=field_values[0], field_y=field_values[1])
        points.append(DieMapPoint(f"source-row:{row}", identity, *pos))
    return tuple(points), tuple(issues)


def workbook_spectral_metadata(owner):
    """Return the stored die coordinates without opening or decoding spectra."""
    from .workspace_frames import StoredFrame

    metadata = []
    for name, frame in owner._workspace_frames.items():
        if name.endswith(".spectra") and name[:-8] not in owner._spectra_windows and "metadata" in frame.columns:
            metadata.extend(frame.column_values("metadata") if isinstance(frame, StoredFrame) else frame["metadata"])
    for viewer in owner._spectra_windows.values():
        metadata.extend({"identity": {name: getattr(s.identity, name) for name in
                                      ("wafer", "lot", "pad", "die_seq", "field_x", "field_y")},
                         "x_mm": s.x_mm, "y_mm": s.y_mm} for s in viewer.catalog.spectra)
    return metadata


def _refresh_test_flags(owner, window):
    from .match_groups import flag_value

    flags = owner.group_controls.flags_frame()["TestFlag"]
    window.update_test_flags(
        {f"source-row:{row}": int(value) for row, flag in enumerate(flags) if (value := flag_value(flag))},
        flag_values=[int(value) for value in owner.test_flag_values()],
    )


def refresh_bias_map(owner, window, parameter):
    result = owner.result
    raw = owner._active_raw_frame()
    participation = result.source_rows
    selected_rows = out_of_range_rows(result, parameter)
    signature = (id(owner._active_raw_frame()), id(result), tuple(result.source_rows),
                 tuple((name, id(frame)) for name, frame in owner._workspace_frames.items() if name.endswith(".spectra")),
                 tuple((name, id(viewer.catalog.spectra)) for name, viewer in owner._spectra_windows.items()))
    if getattr(window, "_bias_points_signature", None) != signature:
        points, window._bias_issues = die_map_points(raw, range(len(raw)), workbook_spectral_metadata(owner))
        if points != getattr(window, "_bias_points", None):
            window._bias_points = points
        window._bias_points_signature = signature
    points = window._bias_points
    selected = {f"source-row:{row}" for row in selected_rows}
    previewed = {f"source-row:{row}" for row in owner._chart_edits.preview_rows}
    participating = {f"source-row:{row}" for row in participation}
    in_scope = participating | previewed
    wafers = {(p.identity.wafer, p.identity.lot, p.identity.pad) for p in points if p.key in in_scope}
    context = tuple(p for p in points if (p.identity.wafer, p.identity.lot, p.identity.pad) in wafers)
    _refresh_test_flags(owner, window)
    window.install_points(context, checked=selected,
                          participating=participating, group_plan=result.group_plan)
    window.setWindowTitle(f"{parameter} — Bias Die Map")
    window.empty.setText("No matching XY coordinates in mm. Load spectra or supply X (mm) / Y (mm).")
    missing = len(in_scope - {p.key for p in points if p.has_map_point})
    window.statusBar().showMessage(f"{len(selected_rows)} out-of-range rows · {missing} missing XY · Gray: excluded · Red: out of range · Blue: normal")
    window.statusBar().setToolTip("\n".join(window._bias_issues))


def open_bias_map(owner, parameter):
    from PyQt6 import sip
    from .analysis_die_map import AnalysisDieMapWindow
    window = owner._bias_die_maps.get(parameter)
    if window is None or sip.isdeleted(window):
        window = AnalysisDieMapWindow(owner, outliers=True)

        def source_rows(keys):
            if (owner.result is None
                    or window._bias_points_signature[0] != id(owner._active_raw_frame())):
                return set()
            return {int(key.removeprefix("source-row:")) for key in keys}

        def set_checked(keys, checked):
            changed = owner._change_chart_checks(source_rows(keys), checked)
            return {f"source-row:{row}" for row in changed}

        def set_flags(keys, value):
            owner._set_chart_flags(source_rows(keys), value)
            _refresh_test_flags(owner, window)

        window.set_source_editors(set_checked, set_flags)
        owner._bias_die_maps[parameter] = window
    refresh_bias_map(owner, window, parameter)
    window.show_selection()
    return window
