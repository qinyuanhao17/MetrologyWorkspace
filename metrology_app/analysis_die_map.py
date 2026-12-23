"""Die Map selection and participation for the plots of one analysis window."""
from dataclasses import replace

import pandas as pd

from .bias_die_map import die_map_points, workbook_spectral_metadata
from .data import die_sequence_column
from .match_groups import DEFAULT_FLAGS, flag_order, flag_value, normalized, stage_rows_align, wafer_identity_keys
from .spectra_map import SpectraMapWindow, WaferPointPlot


class AnalysisDieMapWindow(SpectraMapWindow):
    def __init__(self, owner, *, outliers=False):
        self.owner = owner
        self._outliers = outliers
        self._map_rows = {}
        self._row_keys = {}
        self._source_stamp = None
        self._chart_data = owner._chart_edits
        super().__init__(owner, read_only=True)
        if not outliers:
            self.setWindowTitle(f"Die Map — {owner.windowTitle()}")
            self.wafers_button.show()
            self.select_out_of_range_button.hide()
            self.set_source_editors(self._change_source_checks, self._set_source_flags)
        self.spectra_selected.connect(self._select_plot_rows)
        self._chart_data.add_preview_listener(self)

    def _create_wafer_plot(self, title, wafer):
        if self._outliers:
            return super()._create_wafer_plot(title, wafer)
        return WaferPointPlot(title, checked_label="")

    def install_points(self, points, *, checked=(), participating=(), rows=None, group_plan=None, raw_offset=0):
        """Connect each physical die to the exact row(s) used by its owner's plots."""
        if rows is None:
            rows = {point.key: (int(point.key.removeprefix("source-row:")),) for point in points}
        if rows != self._map_rows:
            self._chart_edits.reset()
            self.selection_history.clear()
        self._map_rows = rows
        self._row_keys = {row: key for key, positions in rows.items() for row in positions}
        self.update_participation(participating)
        groups = {}
        if group_plan is not None and group_plan.enabled:
            labels = group_plan.labels
            for key, positions in rows.items():
                row = positions[0] - raw_offset
                if 0 <= row < len(labels) and labels[row]:
                    groups[key] = {"group": labels[row]}
        self.update_groups(groups)
        selected = self._keys_at_rows(self._chart_data.preview_rows)
        self.set_data(points, checked_keys=checked, selected_keys=selected)

    def _keys_at_rows(self, rows):
        return {self._row_keys[row] for row in rows if row in self._row_keys}

    def set_chart_preview_rows(self, rows):
        self.select_spectrum_keys(self._keys_at_rows(rows))

    def _select_plot_rows(self, keys):
        rows = {row for key in keys for row in self._map_rows.get(key, ())}
        if rows:
            self._chart_data.highlight((), rows=rows, from_die_map=True)
        else:
            self._chart_data.clear_highlight()

    def _scope(self):
        raw = self.owner.model
        reference = (getattr(self.owner, "reference_model", None)
                     if getattr(self.owner, "_workbook_sources", False) else None)
        return raw, reference

    def _current_stamp(self):
        return tuple((model, model.revision) for model in self._scope() if model is not None)

    def _change_source_checks(self, keys, checked):
        if self._source_stamp != self._current_stamp():
            self.refresh_source()
            return set()
        rows = self._editable_rows(keys)
        changed = self._chart_data.set_checked(rows, checked) if rows else set()
        self.refresh_source()
        return {f"source-row:{row}" for row in changed}

    def _set_source_flags(self, keys, value):
        if self._source_stamp == self._current_stamp():
            rows = self._editable_rows(keys)
            if rows:
                self._chart_data.set_flag(rows, value)
        self.refresh_source()

    def _editable_rows(self, keys):
        # Paired Ref/Raw selects both plot rows but edits the actual Raw row.
        rows = {self._map_rows[key][0] for key in keys if key in self._map_rows}
        if self._ref_rows and not self._ref_paired and not self.owner._independent_reference_rows():
            # A legacy positional edit would otherwise write this different
            # Ref die's change to the Raw row at the same position.
            rows = {row for row in rows if row >= self._ref_rows}
        return rows

    @staticmethod
    def _frame(model):
        return pd.DataFrame() if model.duplicate_header_count() else model._analysis_view()

    def _reference_is_paired(self, raw, reference):
        if reference is None or reference.empty or len(raw) != len(reference):
            return False
        if self.owner._reference_follows_raw_die():
            return True
        return (all(die_sequence_column(frame.columns) and wafer_identity_keys(frame) is not None
                    for frame in (raw, reference))
                and stage_rows_align(raw, reference))

    def refresh_source(self):
        stamp = self._current_stamp()
        raw_model, ref_model = self._scope()
        raw = self._frame(raw_model)
        reference = self._frame(ref_model) if ref_model is not None else None
        split = len(reference) if reference is not None else 0
        raw_allowed = self.owner.participating_positions(raw)
        allowed = {split + row for row in raw_allowed}
        if reference is not None:
            allowed.update(self.owner._table_participating_positions("reference", reference))
        if self._source_stamp != stamp:
            if hasattr(self.owner, "die_map_frame"):
                raw = self.owner.die_map_frame(raw)
            self._build_source_points(raw, reference, split)
            self._source_stamp = stamp
        participating = {
            key for key, rows in self._analysis_rows.items()
            if rows[0] in allowed
        }
        options = getattr(self.owner, "display_options", None)
        groups = getattr(self.owner, "_group_plan", None)
        if getattr(self.owner, "derived_table", False) and groups is not None:
            flags = {key: int(groups.flags[rows[0] - split]) for key, rows in self._analysis_rows.items()
                     if 0 <= rows[0] - split < len(groups.flags) and groups.flags[rows[0] - split]}
            configured = flag_order((*DEFAULT_FLAGS, *self._chart_data.available_flags(), *flags.values()))
            self.update_test_flags(flags, flag_values=[int(value) for value in configured if value])
        if options is not None:
            if not options.enabled.isChecked():
                groups = None
            elif options.is_wafer:
                groups = options.wafer_group_plan
        self.install_points(self._analysis_points, participating=participating, rows=self._analysis_rows,
                            group_plan=groups, raw_offset=split)
        if not self._analysis_points:
            self.empty.setText("Die Map requires Wafer ID, Die Seq and coordinates in mm.")

    def _build_source_points(self, raw, reference, split):
        paired = self._reference_is_paired(raw, reference)
        self._ref_paired = paired
        self._ref_rows = split
        sources = [(raw, split)]
        if reference is not None and not reference.empty:
            sources.append((reference, 0))
        points, aliases, issues, flags = {}, {}, [], {}
        workbook = getattr(self.owner, "_managed_owner", None)
        metadata = workbook_spectral_metadata(workbook) if workbook is not None else ()
        for frame, offset in sources:
            if frame.empty:
                continue
            try:
                mapped, skipped = die_map_points(frame, range(len(frame)), metadata)
            except ValueError as error:
                issues.append(str(error))
                continue
            issues.extend(skipped)
            column = next((name for name in frame if normalized(name) in ("testflag", "testflags")), None)
            for point in mapped:
                row = int(point.key.removeprefix("source-row:"))
                position = split + row if paired else offset + row
                key = f"source-row:{position}"
                if key in points:
                    continue
                points[key] = replace(point, key=key)
                aliases[key] = (position, row) if paired else (position,)
                if column is not None:
                    try:
                        value = flag_value(frame[column].iloc[row])
                    except ValueError:
                        continue
                    if value:
                        flags[key] = int(value)
        self._analysis_points = tuple(points.values())
        self._analysis_rows = aliases
        configured = flag_order((*DEFAULT_FLAGS, *self._chart_data.available_flags(), *flags.values()))
        self.update_test_flags(flags, flag_values=[int(value) for value in configured if value])
        self.statusBar().setToolTip("\n".join(issues[:10]))
