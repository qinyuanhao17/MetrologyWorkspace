"""Dynamic-analysis workspace built on the shared editable data tab."""

from __future__ import annotations

import pandas as pd
from PyQt6.QtGui import QActionGroup
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QDoubleSpinBox, QHBoxLayout, QLabel, QWidget, QWidgetAction

from . import dynamic_grr
from .data import die_sequence_column
from .dynamic import prepare_dynamic_frame
from .dynamic_detrend import METHODS, MIN_R_SQUARED, VALIDATION_HELP
from .dynamic_page import DynamicPage
from .dynamic_trend import DynamicTrendPage
from .window import MainWindow as DataWorkspaceWindow


class DynamicWindow(DataWorkspaceWindow):
    workspace_type = "dynamic"
    def __init__(self):
        self._group_change = False
        self._pending_dynamic_inputs = False
        super().__init__()
        self.setWindowTitle("Dynamic")
        self._grr_excel = None
        # Dynamic owns its input; its menu exposes local Data selection only.
        # Retain the saved scope fields for existing WKB compatibility.
        self.data_menu.removeAction(self.workbook_selection_action)
        self.data_menu.removeAction(self.full_data_action)
        self.tabs.removeTab(2)
        self.tabs.removeTab(1)
        self.dynamic_page = DynamicPage()
        self.dynamic_page.data_point_edits = self._chart_edits
        self.dynamic_page.set_data_model(self.model)
        self.tabs.addTab(self.dynamic_page, "2. Dynamic")
        self.dynamic_trend = DynamicTrendPage()
        self.dynamic_trend.data_point_edits = self._chart_edits
        self.tabs.addTab(self.dynamic_trend, "3. Trend")
        self.analysis_menu = self.menuBar().addMenu("Analysis")
        detrend_menu = self.analysis_menu.addMenu("Detrend")
        detrend_menu.setToolTipsVisible(True)
        self.detrend_methods = QActionGroup(detrend_menu)
        for method, label in METHODS.items():
            if method == "mean_drift":
                detrend_menu.addSeparator()
            action = detrend_menu.addAction(label)
            action.setCheckable(True)
            action.setData(method)
            if method != "raw":
                action.setToolTip(VALIDATION_HELP)
            self.detrend_methods.addAction(action)
            action.setChecked(method == "raw")
        self.detrend_methods.triggered.connect(self._detrend_changed)
        detrend_menu.addSeparator()
        row = QWidget(detrend_menu)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(16, 5, 12, 5)
        label = QLabel("Minimum R²")
        layout.addWidget(label)
        layout.addStretch()
        spin = self.detrend_threshold_spin = QDoubleSpinBox()
        spin.setAccessibleName(label.text())
        label.setBuddy(spin)
        spin.setRange(0., 1.)
        spin.setDecimals(2)
        spin.setSingleStep(.05)
        spin.setKeyboardTracking(False)
        spin.setValue(MIN_R_SQUARED)
        spin.setToolTip("Set to 0 to skip fit quality checks. Minimum sample counts still apply.")
        layout.addWidget(spin)
        threshold = QWidgetAction(detrend_menu)
        threshold.setDefaultWidget(row)
        detrend_menu.addAction(threshold)
        spin.valueChanged.connect(self._detrend_changed)
        self.show_raw_bars = detrend_menu.addAction("Show faded raw bars")
        self.show_raw_bars.setCheckable(True)
        self.show_raw_bars.setChecked(True)
        self.show_raw_bars.setToolTip(
            "Fade raw 3 Sigma bars for Dies without a valid correction. Uncheck for full opacity."
        )
        self.show_raw_bars.triggered.connect(self._detrend_changed)
        self.show_detrend_fit = self.analysis_menu.addAction("Show Detrend Fit in Trend")
        self.show_detrend_fit.setCheckable(True)
        self.show_detrend_fit.triggered.connect(self._detrend_changed)
        self.refresh_timer.setInterval(50)
        self.update_plan()
        self.document.mark_clean()

    def _detrend_state(self):
        return {"method": self.detrend_methods.checkedAction().data(),
                "show_raw_bars": self.show_raw_bars.isChecked(),
                "show_fit": self.show_detrend_fit.isChecked(), "min_r_squared": self.detrend_r_squared}

    @property
    def detrend_r_squared(self):
        return self.detrend_threshold_spin.value()

    def _detrend_changed(self, *_):
        self.finish_dynamic_inputs()
        self._apply_detrend()
        self.document.identity_timer.start()

    def _apply_detrend(self):
        state = self._detrend_state()
        method = state["method"]
        page = self.dynamic_page
        opacity_changed = page.show_raw_bars != state["show_raw_bars"]
        page.show_raw_bars = state["show_raw_bars"]
        if (page.detrend_method, page.detrend_r_squared) != (method, self.detrend_r_squared):
            page.apply_detrend(method, self.detrend_r_squared)
        elif opacity_changed and method != "raw":
            page.refresh_bars()
        self.dynamic_trend.set_detrend_display(page.detrend_results, state["show_fit"])

    def is_parameter_selectable(self, column, numeric):
        return bool(numeric and str(column).strip().lower() != "cycle")

    def set_table(self, frame, source, **kwargs):
        frame = pd.DataFrame(frame)
        chosen = self.die_picker.currentData()
        column = chosen if chosen in frame.columns else die_sequence_column(frame.columns)
        prepared = prepare_dynamic_frame(frame, die_column=column) if column else frame.reset_index(drop=True)
        self.dynamic_page.set_baseline(prepared)
        super().set_table(prepared, source, **kwargs)

    def workspace_snapshot(self, *, include_drafts=False, readonly=False):
        self.finish_dynamic_inputs()
        snapshot = super().workspace_snapshot(include_drafts=include_drafts, readonly=readonly)
        page = getattr(self, "dynamic_page", None)
        if page is not None and page.grr_requested:
            snapshot.states["grr"] = page.grr_state()
        if hasattr(self, "detrend_methods"):
            state = self._detrend_state()
            if (state["method"] != "raw" or state["show_fit"] or not state["show_raw_bars"]
                    or state["min_r_squared"] != MIN_R_SQUARED):
                snapshot.states["detrend"] = state
        return snapshot

    def restore_workspace(self, snapshot):
        self.dynamic_page.restore_grr(snapshot.states.get("grr"))
        super().restore_workspace(snapshot)
        state = snapshot.states.get("detrend", {})
        state = state if isinstance(state, dict) else {}
        method = state.get("method", "raw")
        if not isinstance(method, str) or method not in METHODS:
            method = "raw"
        for action in self.detrend_methods.actions():
            if action.data() == method:
                action.setChecked(True)
                break
        self.show_raw_bars.setChecked(state.get("show_raw_bars") is not False)
        self.show_detrend_fit.setChecked(state.get("show_fit") is True)
        threshold = state.get("min_r_squared", MIN_R_SQUARED)
        with QSignalBlocker(self.detrend_threshold_spin):
            self.detrend_threshold_spin.setValue(
                float(threshold) if type(threshold) in (int, float) and 0 <= threshold <= 1 else MIN_R_SQUARED)
        self._apply_detrend()

    def prepare_grr_save(self):
        if self.refresh_timer.isActive() and (
            self.dynamic_page.grr_requested or dynamic_grr.cached_template_path().is_file()
        ):
            self.recognize()

    def change_tab(self, index):
        if index >= 1:
            if self.refresh_timer.isActive():
                self.recognize()
            self.finish_dynamic_inputs()

    def recognize(self):
        with self.input_update():
            super().recognize()

    def change_group_columns(self):
        self._group_change = True
        try:
            with self.input_update():
                super().change_group_columns()
        finally:
            self._group_change = False

    def update_plan(self, *_args):
        super().update_plan()
        if self._input_update_depth or not hasattr(self, "dynamic_trend"):
            return
        self._pending_dynamic_inputs = True
        # While grouping on Data, skip intermediate selections in the open picker.
        if not (self._group_change and self.tabs.currentIndex() == 0):
            self.finish_dynamic_inputs()

    def finish_dynamic_inputs(self):
        if self._pending_dynamic_inputs:
            self._pending_dynamic_inputs = False
            self.dynamic_page.set_input(self._frame, self.selection)
            self.dynamic_trend.set_input(self._frame, self.selection, self.dynamic_page.detrend_results,
                                         raw_pivots=self.dynamic_page.raw_pivots)

    def showEvent(self, event):
        super().showEvent(event)
        if self._grr_excel is None:
            self._grr_excel = dynamic_grr.ExcelPrewarm()
            self.destroyed.connect(self._grr_excel.close)

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
            if self._grr_excel is not None:
                self.destroyed.disconnect(self._grr_excel.close)
                self._grr_excel.close()
                self._grr_excel = None
            self.dynamic_page.close_grr_preview()
            self.measurement_floating_editor.dock()


__all__ = ["DynamicWindow"]
