"""Numeric trends over Die Seq: one continuous curve per parameter.

Every selected measurement set is appended to the same curve, so a column of
data reads as a single line. The wafer is written below the axis instead of
splitting the line into separate panels; the screen grid uses PyQtGraph so the
curve can be zoomed and panned smoothly, while Matplotlib stays the print
backend for Export / Copy PNG.
"""

from html import escape
from copy import deepcopy
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd
import pyqtgraph as pg
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import LineCollection
from matplotlib.figure import Figure
from matplotlib.transforms import ScaledTranslation
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetricsF, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from .appearance import (MAX_COPY_PIXELS, MAX_EXPORT_PIXELS, configure_resolution_combo,
                         export_dpi, panel_title_label, resolution_settings,
                         TREND_LINE_WIDTH, TREND_MARKER_SIZE)
from .appearance import widget_to_qimage
from .array_plot import drawn_axes
from .data import die_sequence_column, number
from .map_selector import MapSelector
from .plotting import InteractivePlotWidget, PanelGrid, PlotPanel
from .plotting.parameter_filter import ParameterFilterBar
from .plotting.interactive import PlotScrollArea
from .plotting.sequence_axis import (
    DieSequenceAxis, SpanLabelAxis, WaferSpacing, WaferWidthSpinBox,
    fit_tick_labels, space_wafer_plot, span_label_ticks,
)
from .plotting.curve import ResponsivePlotDataItem
from .plotting.annotations import (attach_point_hover, plain_y_axes, plain_matplotlib_y,
                                  set_plot_statistics)
from .measurements import wafer_identity_labels
from .settings import get_settings, save_settings
from .trend import MAGNITUDE_RATIO_LIMIT, overlay_spec, parse_unit


HOME_PADDING = 0.06
LINE_COLOR = "#5b9bd5"
BOUNDARY_COLOR = "#929292"
MIN_LABEL_GAP_PIXELS = 30
COMPARE_COLOURS = (
    "#009E73",  # bluish green
    "#AA3377",  # reddish purple
    "#332288",  # indigo
    "#117733",  # green
    "#882255",  # wine
    "#999933",  # olive
    "#666666",  # neutral grey
)
COMPARE_CONTROL_WIDTH = 180
RAW_COMPARE_COLOURS = ("#5b9bd5", "#007c83", "#5342a6", "#0066c1", "#8b42a5",
                       "#008f9e", "#193b61", "#45a8a1")
REF_COMPARE_COLOURS = ("#ed7d31", "#ba1746", "#b48500", "#863a23", "#e45175",
                       "#a42119", "#c55a11", "#77591d")


class CompareComboBox(QComboBox):
    """A compact comparison selector whose wheel changes choices directly."""

    def wheelEvent(self, event):
        if self.count() < 2 or not event.angleDelta().y():
            event.ignore()
            return
        step = -1 if event.angleDelta().y() > 0 else 1
        self.setCurrentIndex((self.currentIndex() + step) % self.count())
        event.accept()


def normalized_name(value):
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def find_column(frame, aliases):
    names = {normalized_name(column): column for column in frame.columns}
    return next((names[alias] for alias in aliases if alias in names), None)


def format_die(value):
    return np.format_float_positional(value, trim="-") if np.isfinite(value) else ""


def tick_spacing(extent, panel_pixels):
    """Sample step that leaves room for two-digit Die Seq labels side by side."""
    units_per_pixel = max(1.0, float(extent)) / max(1.0, float(panel_pixels))
    return max(1, ceil(MIN_LABEL_GAP_PIXELS * units_per_pixel))


def sampled_ticks(groups, tick_step, extent, panel_pixels):
    """Die Seq tick positions and labels that never sit on top of each other.

    The measurement sets are concatenated without a gap, so sampling every span
    end-to-end would place one wafer's last label directly beside the next
    wafer's first label. Spans therefore stop before their final sample (except
    the last span), and any label that would still land closer than a two-digit
    number's width is dropped.
    """
    positions, labels = [], []
    for index, group in enumerate(groups):
        die_values = group["frame"]["__die"].to_numpy(float)
        local = set(range(0, len(die_values), tick_step))
        if index == len(groups) - 1:
            local.add(len(die_values) - 1)
        for step in sorted(local):
            positions.append(float(group["positions"][step]))
            labels.append(format_die(die_values[step]))
    gap = MIN_LABEL_GAP_PIXELS * max(1.0, float(extent)) / max(1.0, float(panel_pixels))
    kept_positions, kept_labels = [], []
    for position, label in zip(positions, labels):
        if kept_positions and position - kept_positions[-1] < gap:
            continue
        kept_positions.append(position)
        kept_labels.append(label)
    return kept_positions, kept_labels


class SequencePage(QWidget):
    """One line-and-marker curve per selected numeric parameter."""

    point_double_clicked = pyqtSignal(object, int)

    def __init__(self, *, defer_initial_input=False):
        super().__init__(objectName="sequencePage")
        self.plot_decimals = 3
        settings = get_settings()
        self.frame = pd.DataFrame()
        self.selection = {}
        self.identity_labels = {"pad": True, "lot": True}
        self._draw_on_show = False
        self.ready = False
        self.has_drawn_once = False
        self.groups = []
        self.metrics = []
        self.panel_specs = []
        stored_overlay = settings.get("trend_overlay", {})
        self.overlay = self._normalise_overlay(stored_overlay)
        stored_source_overlay = settings.get("trend_source_overlay", ())
        self.source_overlay = self._normalise_source_overlay(stored_source_overlay)
        self._source_overlay_initialised = bool(stored_source_overlay)
        self.wafer_ticks = []
        self.home_views = []
        self.cells = set()
        self._export_dirty = True
        self._copy_image = None
        self._copy_dpi = None
        self.base_size = (1100, 650)
        self.wafer_column = None
        self.die_column = None
        self._point_input_pending = False
        self.compare_timer = QTimer(self)
        self.compare_timer.setSingleShot(True)
        self.compare_timer.setInterval(140)
        self.compare_timer.timeout.connect(self._apply_compare_changes)
        self.input_refresh_timer = QTimer(self, interval=180, singleShot=True)
        self.input_refresh_timer.timeout.connect(self.refresh_previous_selection)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.setSpacing(10)

        header = QVBoxLayout()
        header.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.select_button = QPushButton("Select maps")
        self.select_button.setToolTip(
            "Drag to select curves · Ctrl to add / remove · Shift to extend"
        )
        self.select_button.clicked.connect(self.show_selector)
        toolbar.addWidget(self.select_button)
        self.draw_button = QPushButton("Draw selected", objectName="primary")
        self.draw_button.clicked.connect(self.start_draw)
        self.export_button = QPushButton("Export PNG")
        self.export_button.clicked.connect(self.export_png)
        self.copy_button = QPushButton("Copy PNG")
        self.copy_button.clicked.connect(self.copy_png)
        for control in (self.draw_button, self.export_button, self.copy_button):
            toolbar.addWidget(control)
        self.export_button.setEnabled(False)
        self.copy_button.setEnabled(False)
        toolbar.addStretch()
        self.summary = QLabel("0 × 0", objectName="accent")
        toolbar.addWidget(self.summary)
        header.addLayout(toolbar)

        options = self.plot_options = QHBoxLayout()
        options.setSpacing(8)
        options.addWidget(QLabel("Columns", objectName="muted"))
        self.columns = QComboBox()
        self.columns.addItems(["1", "2"])
        self.columns.setFixedWidth(54)
        self.columns.currentIndexChanged.connect(self.relayout)
        options.addWidget(self.columns)
        self.reset_button = QPushButton("Reset views")
        self.reset_button.setToolTip(
            "Ctrl+scroll to zoom · Ctrl+left-drag to zoom · Left-drag to select · Right-drag to pan.\n"
            "Ordinary scrolling moves the page.\n"
            "Reset returns every curve to its original range."
        )
        self.reset_button.clicked.connect(self.reset_views)
        options.addWidget(self.reset_button)
        options.addWidget(QLabel("Font", objectName="muted"))
        self.font_size = QComboBox()
        self.font_size.addItems(["8", "9", "10", "11", "12", "14", "16"])
        self.font_size.setCurrentText(str(settings.get("font_size", 10)))
        self.font_size.setFixedWidth(58)
        self.font_size.currentTextChanged.connect(self.restyle)
        options.addWidget(self.font_size)
        options.addWidget(QLabel("Resolution", objectName="muted"))
        self.resolution = QComboBox()
        configure_resolution_combo(self.resolution)
        self.resolution.setCurrentIndex(max(0, self.resolution.findText(settings.get("resolution", "High"))))
        self.resolution.currentIndexChanged.connect(self.change_resolution)
        options.addWidget(self.resolution)
        self.expand_wafer_ids = QCheckBox("Expand Wafers", objectName="expandWaferIds")
        self.expand_wafer_ids.setToolTip(
            "Space each Wafer compactly so its captions fit. Use the bottom horizontal scrollbar.\n"
            "Source rows, curve values, zoom and PNG size rules are unchanged. Saved with WKB."
        )
        self.expand_wafer_ids.toggled.connect(self.expand_layout)
        options.addWidget(self.expand_wafer_ids)
        self.wafer_width = WaferWidthSpinBox()
        self.wafer_width.valueChanged.connect(self.expand_layout)
        options.addWidget(self.wafer_width)
        self.axis_ratio_label = QLabel("Y axes", objectName="muted")
        options.addWidget(self.axis_ratio_label)
        self.axis_mode = QComboBox()
        for label, mode in (("Auto", "auto"), ("Always 2", "dual"),
                            ("Always 1", "single")):
            self.axis_mode.addItem(label, mode)
        self.axis_mode.setToolTip(
            "Auto: split different units or curves exceeding the median-value "
            "ratio. Always 2/1 overrides that decision for comparisons."
        )
        self.axis_mode.currentIndexChanged.connect(self.refresh_axis_split)
        options.addWidget(self.axis_mode)
        self.axis_ratio = QDoubleSpinBox()
        self.axis_ratio.setDecimals(3)
        self.axis_ratio.setRange(1.0, 1_000_000.0)
        self.axis_ratio.setSingleStep(0.1)
        self.axis_ratio.setValue(MAGNITUDE_RATIO_LIMIT)
        self.axis_ratio.setSuffix("×")
        self.axis_ratio.setFixedWidth(85)
        self.axis_ratio.setToolTip(
            "Auto mode: put a comparison on a second Y axis when the ratio "
            "of median absolute values exceeds this threshold. Decimal "
            "values are allowed. Saved with the Matching Workbook (.mwkb)."
        )
        self.axis_ratio.valueChanged.connect(self.refresh_axis_split)
        options.addWidget(self.axis_ratio)
        options.addStretch()
        header.addLayout(options)
        self.parameter_filter = ParameterFilterBar()
        self.parameter_filter.changed.connect(self.set_parameter_filter)
        header.addWidget(self.parameter_filter)
        layout.addLayout(header)

        self.figure = Figure(figsize=(11, 6.5), dpi=100, facecolor="white")
        FigureCanvasAgg(self.figure)
        self.copy_shortcut = QShortcut(QKeySequence.StandardKey.Copy, self)
        self.copy_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.copy_shortcut.activated.connect(self.copy_png)
        self.copy_button.setToolTip("Copy the full plot grid as a PNG. Ctrl+C works while this tab is active.")

        self.plot_host = None
        self.interactive_scroll = PlotScrollArea()
        self.interactive_scroll.setWidgetResizable(True)
        self.interactive_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.stack = QStackedWidget()
        self.empty = QLabel(objectName="subtitle")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.interactive_scroll)
        self.selector_panel = QWidget()
        box_layout = QVBoxLayout(self.selector_panel)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_bar = QHBoxLayout()
        box_bar.addStretch()
        self._selector = MapSelector()
        for title, handler in (("All", self.selector.selectAll), ("None", self.selector.clearSelection)):
            control = QPushButton(title, objectName="subtle")
            control.clicked.connect(handler)
            box_bar.addWidget(control)
        box_layout.addLayout(box_bar)
        box_layout.addWidget(self.selector, 1)
        self.stack.addWidget(self.selector_panel)
        layout.addWidget(self.stack, 1)
        self.status = QLabel(objectName="hint")
        layout.addWidget(self.status)
        self.selector.changed.connect(self.selector_changed)
        self.invalidate()
        self._defer_input = defer_initial_input
        self._selector_waiting = False

    @property
    def selector(self):
        self._apply_waiting_input()
        return self._selector

    def _apply_waiting_input(self):
        if getattr(self, "_selector_waiting", False):
            self._selector_waiting = self._defer_input = False
            self._update_selector()

    def showEvent(self, event):
        self._apply_waiting_input()
        super().showEvent(event)
        if self._draw_on_show and self.stack.currentWidget() is not self.selector_panel:
            self.request_background_draw(deferred=True)

    def selector_state(self):
        if not self._selector_waiting:
            return self._selector.selected_cells(), self._selector.pending_draw
        wafers, metrics = self.selection["wafers"], self.selection["metrics"]
        cells = {(wafer, metric) for wafer in wafers for metric in metrics}
        available = self.selection.get("available_cells")
        return (cells if available is None else cells & available), True

    def draw_state(self):
        """Return the last successful curve-box selection for WKB persistence."""
        cells = self.selector.selected_cells() if self.has_drawn_once else set()
        return {
            "enabled": self.has_drawn_once,
            "cells": tuple(sorted(cells)),
        }

    def restore_draw_state(self, state, *, background=False, wait_for_show=False):
        """Restore surviving curve boxes and redraw without another click."""
        if not isinstance(state, dict) or state.get("enabled") is not True:
            if isinstance(state, dict) and state.get("enabled") is False:
                self.has_drawn_once = False
                self.invalidate()
            return
        try:
            cells = {
                (wafer, str(metric))
                for wafer, metric in state.get("cells", ())
            }
        except (TypeError, ValueError):
            return
        cells = self.selector.reconciled_cells(cells)
        if not cells:
            return
        self.has_drawn_once = True
        self.cells = set(cells)
        self.selector.set_selected_cells(cells, notify=False)
        self.invalidate(preserve_plot=True)
        if wait_for_show:
            # The new input and reconciled boxes are already installed. No
            # worker or timer is needed until this tab is shown or exported.
            self._draw_on_show = True
        elif background:
            self.request_background_draw(deferred=True)
        else:
            self.draw_plot()

    def axis_ratio_limit(self):
        """Return the automatic second-axis threshold as a decimal number."""
        return float(self.axis_ratio.value())

    def axis_mode_value(self):
        """Return auto, dual, or single for compared Trend curves."""
        return self.axis_mode.currentData() or "auto"

    def restore_axis_mode(self, mode):
        """Restore a persisted axis mode without accepting unknown values."""
        index = self.axis_mode.findData(mode)
        if index >= 0:
            self.axis_mode.setCurrentIndex(index)
        self.axis_ratio.setEnabled(self.axis_mode_value() == "auto")

    def restore_axis_ratio(self, value):
        """Restore the second-axis threshold stored in a Matching Workbook."""
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        if not 1.0 <= value <= self.axis_ratio.maximum():
            return
        self.axis_ratio.setValue(value)

    def refresh_axis_split(self, *_args):
        """Re-split the axes after the engineer changes the threshold."""
        self.axis_ratio.setEnabled(self.axis_mode_value() == "auto")
        if self.ready:
            self.draw_plot()

    def set_axis_ratio_control_visible(self, visible):
        """Hide the in-page control when the Match Workbook menu owns it."""
        self.axis_ratio_label.setVisible(visible)
        self.axis_mode.setVisible(visible)
        self.axis_ratio.setVisible(visible)

    def refresh_previous_selection(self):
        if len(self.frame) < 2000:
            self.draw_plot()
        elif self.isVisible():
            self.request_background_draw()
        else:
            self._draw_on_show = True

    def set_input(self, frame, selection):
        self._flag_selection = None
        self.frame = frame
        self.selection = selection.copy()
        self.wafer_column = find_column(frame, ("waferid", "wafer", "waferno"))
        self.die_column = selection.get("die_column") or die_sequence_column(frame.columns)
        if self._defer_input and not self.isVisible():
            # There are no box edits before the first visit. Build the grid
            # using the latest data when the page first needs the selector.
            self._selector_waiting = bool(selection.get("wafers") and selection.get("metrics"))
            return
        self._selector_waiting = self._defer_input = False
        self._update_selector()

    def _update_selector(self):
        selection = self.selection
        self._updating_input = True
        try:
            self.selector.set_array(
                selection.get("wafers", []), selection.get("metrics", []),
                selection.get("labels"), selection.get("available_cells"),
            )
        finally:
            self._updating_input = False
        self.invalidate(preserve_plot=True)
        if (self.has_drawn_once and not self.selector.pending_draw
                and self.selector.selected_cells()):
            self.input_refresh_timer.start()

    def set_point_selection(self, selection):
        self.selection = selection.copy()
        self._point_input_pending = self.has_drawn_once

    def repaint_points(self, widget, points, removed):
        curves = widget.listDataItems() + [item for view in widget.secondary_views for item in view.addedItems
                                          if isinstance(item, pg.PlotDataItem)]
        selection = widget.point_selection
        spacing = getattr(widget, "_wafer_spacing", None)
        updated = False
        for item in curves:
            baseline = getattr(item, "_point_edit_baseline", None)
            if baseline is None:
                rows = selection.original_rows.get(item, getattr(item.scatter, "_selection_rows", None))
                if not removed or rows is None or points.isdisjoint(rows):
                    continue
                selection.prepare_item_update(item)
                x = item.xData
                saved = getattr(item, "_wafer_ordinals", None)
                if saved is not None and x is saved[1]:
                    x = saved[0]
                elif spacing is not None:
                    x = spacing.inverse(x)
                baseline = (x, item.yData, tuple(item.opts["data"]), np.asarray(rows), set())
                item._point_edit_baseline = baseline
            x, y, dies, rows, exclusions = baseline
            affected = points.intersection(rows if removed else exclusions)
            if not affected:
                continue
            if item in selection.masks or selection.selected:
                selection.prepare_item_update(item)
            if removed:
                exclusions.update(affected)
            else:
                exclusions.difference_update(affected)
            keep = ~np.isin(rows, tuple(exclusions))
            ordinals = x[keep]
            display = spacing.forward(ordinals) if spacing is not None else ordinals
            labels = [die for die, include in zip(dies, keep) if include]
            item.setData(x=display, y=y[keep], data=labels)
            attach_point_hover(item, labels)
            item._wafer_ordinals = (ordinals, item.xData)
            widget.set_point_rows(item.scatter, rows[keep])
            updated = True
        if updated:
            selection.update_highlight()
            set_plot_statistics(widget, [(item.name() or widget.getAxis("left").labelText, item.yData)
                                         for item in curves], True)
            self._export_dirty = True
            self._copy_image = self._copy_dpi = None
        return updated

    def _refresh_point_input(self):
        if self._point_input_pending:
            self.draw_plot()

    def selector_changed(self):
        """Changed curve boxes wait for the explicit Draw selected click."""
        self.invalidate(preserve_plot=getattr(self, "_updating_input", False))

    def show_selector(self):
        """Return to the box grid so another set of curves can be chosen."""
        available = bool(self.selector.rowCount() and self.selector.columnCount())
        self.empty.clear()
        self.stack.setCurrentWidget(self.selector_panel if available else self.empty)

    def invalidate(self, *, preserve_plot=False):
        self._point_input_pending = False
        self._cancel_background_draw()
        self.input_refresh_timer.stop()
        self.parameter_filter.set_parameters(
            [name for name in self.parameter_filter.names if name in self.frame.columns]
            if not self.frame.empty and self.selector.rowCount() and self.selector.columnCount() else (),
            sources=self.parameter_filter.source_groups)
        self._numeric_columns = {}
        self.ready = False
        self.groups = []
        self.metrics = []
        self.panel_specs = []
        self.wafer_ticks = []
        self.export_button.setEnabled(False)
        self.copy_button.setEnabled(False)
        self.figure.clear()
        if (not preserve_plot or self.frame.empty
                or not self.selector.rowCount() or not self.selector.columnCount()):
            self.clear_interactive()
        wafers = self.selection.get("wafers", [])
        metrics = self.selection.get("metrics", [])
        rows, columns = len(wafers), len(metrics)
        available = bool(self.selector.rowCount() and self.selector.columnCount())
        if not available:
            self.empty.clear()
            self.stack.setCurrentWidget(self.empty)
        elif not (preserve_plot and self.plot_host is not None and not self.selector.pending_draw
                  and self.stack.currentWidget() is self.interactive_scroll):
            self.stack.setCurrentWidget(self.selector_panel)
        count = len(self.selector.selected_cells())
        self.summary.setText(f"{count} / {rows * columns} selected  ·  {rows} × {columns}")

    def draw_canvas_message(self, message):
        """Keep the export figure readable when there is nothing to plot yet."""
        size = max(15, int(self.font_size.currentText()) + 3)
        self.figure.text(.5, .5, message, ha="center", va="center", color="#746b7e", fontsize=size)

    def _parts(self):
        wafers = self.selection.get("wafers", [])
        if "groups" in self.selection:
            return [(key, self.frame.iloc[list(self.selection["groups"].get(key, ()))]) for key in wafers]
        ids = self.frame[self.selection["wafer_column"]].astype(str).str.strip()
        return [(key, self.frame[ids == key]) for key in wafers]

    def _sequence_groups(self, cells):
        from .sequence_data import prepare_sequence_groups
        return prepare_sequence_groups(self.frame, self.selection, cells, self.wafer_column, self.die_column)

    def _label_spans(self):
        grouped = bool(self.selection.get("show_group_labels", self.selection.get("preserve_group_order")))
        spans = []
        labels = ([group["group_label"] for group in self.axis_groups] if grouped else
                  wafer_identity_labels(self.frame,
                                        [group["source_positions"] for group in self.axis_groups],
                                        self.wafer_column, show_pad=self.identity_labels["pad"],
                                        show_lot=self.identity_labels["lot"]))
        for group, label in zip(self.axis_groups, labels):
            start, end = group["start"] - .5, group["stop"] + .5
            if grouped and spans and spans[-1][2] == label and spans[-1][1] == start:
                spans[-1] = (spans[-1][0], end, label)
            else:
                spans.append((start, end, label))
        return spans

    def _boundary_positions(self):
        groups, wafers = [], []
        classified = bool(self.selection.get("group_labels"))
        for previous, current in zip(self.axis_groups, self.axis_groups[1:]):
            target = groups if classified and previous["group_label"] != current["group_label"] else wafers
            target.append(current["start"] - .5)
        return groups, wafers

    def _classification_spans(self, groups, edges):
        """Optional Wafer identities above base groups, with combined captions below."""
        show_wafer = self.selection.get("wafer_caption_keys", ())
        combined = self.selection.get("combined_labels", {})
        pairs = list(zip(groups, edges))
        identities = [(group, edge) for group, edge in pairs if group["key"] in show_wafer]
        captions = (wafer_identity_labels(
            self.frame, [group["source_positions"] for group, _ in identities], self.wafer_column,
            show_pad=self.identity_labels["pad"], show_lot=self.identity_labels["lot"]) if identities else [])
        wafers = [(start, end, caption) for (_, (start, end)), caption in zip(identities, captions)]
        combinations = []
        for group, (start, end) in pairs:
            label = combined.get(group["key"], "")
            if label and combinations and combinations[-1][1:] == (start, label):
                combinations[-1] = (combinations[-1][0], end, label)
            elif label:
                combinations.append((start, end, label))
        return wafers, combinations

    def _add_export_caption_row(self, axis, spans, offset, base, *, wafer=False):
        renderer = self.figure.canvas.get_renderer()
        font = axis.xaxis.label.get_fontproperties().copy()
        font.set_size(max(6, base - 2))
        ticks = span_label_ticks(
            spans, axis.get_xlim(), axis.bbox.width,
            lambda text: renderer.get_text_width_height_descent(text, font, False)[0],
            optional_fields=wafer)
        transform = axis.get_xaxis_transform() + ScaledTranslation(
            0, -offset / 72, self.figure.dpi_scale_trans)
        for position, caption in ticks:
            axis.text(position, 0, caption, transform=transform, ha="center", va="top",
                      color="#5f6368", fontproperties=font, clip_on=False)
        self._add_export_caption_dividers(axis, spans, offset, base)

    def _add_export_caption_dividers(self, axis, spans, offset, base):
        edges = sorted({edge for start, end, _ in spans for edge in (start, end)})
        lines = max((label.count("\n") + 1 for _, _, label in spans), default=1)
        height = (base + 3) * lines * self.figure.dpi / (72 * axis.bbox.height)
        transform = axis.get_xaxis_transform() + ScaledTranslation(
            0, -offset / 72, self.figure.dpi_scale_trans)
        dividers = LineCollection([[(edge, -height), (edge, 0)] for edge in edges],
                                  transform=transform, color="#000000", linewidth=1.25,
                                  clip_on=False)
        axis.add_collection(dividers, autolim=False)

    @staticmethod
    def _add_caption_axis(widget, spans, row, *, optional_fields=False, show_boundaries=False):
        axis = SpanLabelAxis(spans, font=widget.font(), optional_fields=optional_fields,
                             show_boundaries=show_boundaries)
        axis.setPen(pg.mkPen(QColor(0, 0, 0, 0)))
        axis.setTextPen(pg.mkPen("#5f6368"))
        widget.getPlotItem().layout.addItem(axis, row, 1)
        axis.linkToView(widget.getViewBox())
        axis.refresh()
        return axis

    def set_identity_labels(self, options):
        """Update wafer text in place; Group names, curves and zoom stay intact."""
        if self.identity_labels == options:
            return
        self.identity_labels = dict(options)
        if self.ready:
            spans = self._label_spans()
            wafers, _ = self._classification_spans(
                self.axis_groups, [(group["start"] - .5, group["stop"] + .5) for group in self.axis_groups])
            for widget in self.plot_widgets:
                axis = getattr(widget, "_wafer_axis", None)
                if axis is not None:
                    axis.spans = spans
                    axis.setToolTip(" · ".join(label for _, _, label in spans))
                    axis.refresh()
                axis = getattr(widget, "_group_wafer_axis", None)
                if axis is not None:
                    axis.spans = wafers
                    axis.setToolTip(" · ".join(label for _, _, label in wafers))
                    axis.refresh()
            self._export_dirty = True
            self._copy_image = self._copy_dpi = None
            self.expand_layout()

    @staticmethod
    def _format_die(value):
        return f"{value:g}" if np.isfinite(value) else ""

    def _panel_specs(self, metrics, groups):
        """Return panels in the user's requested source-major order."""
        sources = self.selection.get("sources", ())
        if not sources:
            base = [{"metric": metric, "source": None} for metric in metrics]
        else:
            base = []
            for source in sources:
                for metric in metrics:
                    if any(
                        group.get("source", {}).get("name") == source["name"]
                        and (group["key"], metric) in self.cells
                        for group in groups
                    ):
                        base.append({"metric": metric, "source": source})
        return [
            {
                **panel,
                "comparisons": tuple(
                    self.source_overlay.get(
                        (panel["source"]["name"], panel["metric"]), ()
                    ) if panel["source"] is not None
                    else self.overlay.get(panel["metric"], ())
                ),
            }
            for panel in base
        ]

    @staticmethod
    def _normalise_overlay(stored):
        """Accept legacy ``{primary: secondary}`` and the new list format."""
        if not isinstance(stored, dict):
            return {}
        normalised = {}
        for primary, value in stored.items():
            values = value if isinstance(value, (list, tuple)) else (value,)
            unique = []
            for secondary in values:
                secondary = str(secondary)
                if secondary != str(primary) and secondary not in unique:
                    unique.append(secondary)
            if unique:
                normalised[str(primary)] = unique
        return normalised

    @staticmethod
    def _normalise_source_overlay(stored):
        """Read source-aware comparisons from plain YAML-safe records."""
        if isinstance(stored, dict):
            stored = stored.get("panels", ())
        if not isinstance(stored, (list, tuple)):
            return {}
        normalised = {}
        for record in stored:
            if not isinstance(record, dict):
                continue
            source = str(record.get("source", "")).strip()
            metric = str(record.get("metric", "")).strip()
            if not source or not metric:
                continue
            comparisons = []
            for comparison in record.get("comparisons", ()):
                if not isinstance(comparison, dict):
                    continue
                compare_source = str(comparison.get("source", "")).strip()
                compare_metric = str(comparison.get("metric", "")).strip()
                series = (compare_source, compare_metric)
                if (compare_source and compare_metric
                        and series != (source, metric)
                        and series not in comparisons):
                    comparisons.append(series)
            if comparisons:
                normalised[(source, metric)] = comparisons
        return normalised

    def _available_source_series(self):
        """Return checked (table, parameter) pairs in Ref/Raw tab order."""
        available = []
        for source in self.selection.get("sources", ()):
            source_name = source["name"]
            for metric in self.metrics:
                if any(
                    group.get("source", {}).get("name") == source_name
                    and (group["key"], metric) in self.cells
                    for group in self.groups
                ):
                    available.append((source_name, metric))
        return available

    def _migrate_source_overlay(self):
        """Use legacy same-table comparisons once when source state is absent."""
        if self._source_overlay_initialised:
            return
        available = set(self._available_source_series())
        for source_name, primary in available:
            comparisons = [
                (source_name, secondary)
                for secondary in self.overlay.get(primary, ())
                if (source_name, secondary) in available
            ]
            if comparisons:
                self.source_overlay[(source_name, primary)] = comparisons
        self._source_overlay_initialised = True

    def _prune_overlay(self, metrics):
        self.overlay = self._normalise_overlay(self.overlay)
        available = set(metrics)
        checked = {metric for _key, metric in self.cells}
        self.overlay = {
            primary: [secondary for secondary in secondaries
                      if secondary in available and secondary in checked
                      and secondary != primary]
            for primary, secondaries in self.overlay.items()
            if primary in available and primary in checked
        }
        self.overlay = {primary: values for primary, values in self.overlay.items()
                        if values}
        if self.selection.get("sources"):
            self._migrate_source_overlay()
            available_series = set(self._available_source_series())
            self.source_overlay = {
                base: [series for series in comparisons
                       if series in available_series and series != base]
                for base, comparisons in self.source_overlay.items()
                if base in available_series
            }
            self.source_overlay = {
                base: comparisons
                for base, comparisons in self.source_overlay.items()
                if comparisons
            }

    def _persist_overlay(self):
        if getattr(self, "document_scoped", False):
            return
        try:
            save_settings({
                "trend_overlay": {
                    primary: list(secondaries)
                    for primary, secondaries in self.overlay.items()
                },
                "trend_source_overlay": {
                    "version": 1,
                    "panels": [
                        {
                            "source": source,
                            "metric": metric,
                            "comparisons": [
                                {"source": compare_source,
                                 "metric": compare_metric}
                                for compare_source, compare_metric in comparisons
                            ],
                        }
                        for (source, metric), comparisons
                        in self.source_overlay.items()
                    ],
                },
            })
        except OSError as error:
            self.status.setText(f"Could not save Trend comparison: {error}")

    def set_overlay(self, primary, secondary, primary_source=None,
                    secondary_source=None):
        """Add one comparison curve without removing either parameter panel."""
        primary, secondary = str(primary), str(secondary)
        if primary_source is not None:
            base = (str(primary_source), primary)
            comparison = (str(secondary_source or primary_source), secondary)
            available = set(self._available_source_series())
            if base not in available or comparison not in available or base == comparison:
                self.status.setText("Choose another checked table and parameter.")
                return False
            comparisons = self.source_overlay.setdefault(base, [])
            if comparison not in comparisons:
                comparisons.append(comparison)
            self._source_overlay_initialised = True
            self._persist_overlay()
            self.draw_plot()
            return True
        if primary == secondary or primary not in self.metrics or secondary not in self.metrics:
            self.status.setText("Choose two different selected parameters.")
            return False
        comparisons = self.overlay.setdefault(primary, [])
        if secondary in comparisons:
            return True
        comparisons.append(secondary)
        self._persist_overlay()
        self.draw_plot()
        return True

    def unlink_overlay(self, metric):
        """Compatibility helper: remove every comparison from one base panel."""
        metric = str(metric)
        if metric not in self.overlay:
            return False
        self.overlay.pop(metric, None)
        self._persist_overlay()
        self.draw_plot()
        return True

    def remove_overlay(self, primary, secondary):
        comparisons = self.overlay.get(str(primary), [])
        if str(secondary) not in comparisons:
            return False
        comparisons.remove(str(secondary))
        if not comparisons:
            self.overlay.pop(str(primary), None)
        self._persist_overlay()
        self.draw_plot()
        return True

    def _overlay_candidates(self, metric, current=None, source=None):
        if source is not None:
            base = (str(source), str(metric))
            selected = set(self.source_overlay.get(base, ()))
            return [
                series for series in self._available_source_series()
                if series != base
                and (series == current or series not in selected)
            ]
        checked = {name for _key, name in self.cells}
        selected = set(self.overlay.get(metric, ()))
        return [name for name in self.metrics
                if name != metric and name in checked
                and (name == current or name not in selected)]

    def add_compare(self, metric, source=None):
        candidates = self._overlay_candidates(metric, source=source)
        if not candidates:
            self.status.setText(
                "No other checked table and parameter is available for comparison."
                if source is not None
                else "No other checked parameter is available for comparison."
            )
            return False
        if source is not None:
            compare_source, compare_metric = candidates[0]
            return self.set_overlay(
                metric, compare_metric, source, compare_source
            )
        return self.set_overlay(metric, candidates[0])

    def replace_overlay(self, primary, index, selected, source=None):
        if source is not None:
            base = (str(source), str(primary))
            comparisons = self.source_overlay.get(base, [])
            selected = tuple(selected) if selected is not None else ()
            if (not 0 <= int(index) < len(comparisons)
                    or len(selected) != 2 or selected == base):
                return False
            index = int(index)
            if selected in comparisons and comparisons[index] != selected:
                comparisons.pop(index)
            else:
                comparisons[index] = selected
            self.compare_timer.start()
            return True
        primary, selected = str(primary), str(selected)
        comparisons = self.overlay.get(primary, [])
        if not 0 <= int(index) < len(comparisons) or selected == primary:
            return False
        index = int(index)
        if selected in comparisons and comparisons[index] != selected:
            comparisons.pop(index)
        else:
            comparisons[index] = selected
        self.compare_timer.start()
        return True

    def remove_overlay_at(self, primary, index, source=None):
        if source is not None:
            base = (str(source), str(primary))
            comparisons = self.source_overlay.get(base, [])
            if not 0 <= int(index) < len(comparisons):
                return False
            comparisons.pop(int(index))
            if not comparisons:
                self.source_overlay.pop(base, None)
            self._persist_overlay()
            self.draw_plot()
            return True
        comparisons = self.overlay.get(str(primary), [])
        if not 0 <= int(index) < len(comparisons):
            return False
        comparisons.pop(int(index))
        if not comparisons:
            self.overlay.pop(str(primary), None)
        self._persist_overlay()
        self.draw_plot()
        return True

    def _apply_compare_changes(self):
        self._persist_overlay()
        if self.ready:
            self.draw_plot()

    def build_overlay_control(self, metric, comparisons, source=None):
        """Build the Add Compare button and zero or more wheelable selectors."""
        control = QFrame(objectName="compareControls")
        control.setFrameShape(QFrame.Shape.StyledPanel)
        control.setFixedWidth(COMPARE_CONTROL_WIDTH)
        control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(control)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(4)
        add = QPushButton("Add Compare", objectName="subtle")
        add.setFixedHeight(28)
        source_name = source["name"] if source is not None else None
        available = bool(self._overlay_candidates(metric, source=source_name))
        add.setEnabled(available)
        add.setToolTip(
            "Add another selected parameter. Scroll a selector to switch quickly."
            if available else "No other selected parameter is available."
        )
        add.clicked.connect(
            lambda _checked=False, name=metric, table=source_name:
            self.add_compare(name, table)
        )
        layout.addWidget(add)
        for compare_index, comparison in enumerate(comparisons):
            if source_name is None:
                compare_source, secondary = None, comparison
            else:
                compare_source, secondary = comparison
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(3)
            combo = CompareComboBox()
            combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            combo.setMinimumWidth(0)
            combo.setToolTip("Scroll to switch the comparison parameter.")
            current = comparison if source_name is not None else secondary
            for candidate in self._overlay_candidates(
                    metric, current, source_name):
                if source_name is None:
                    combo.addItem(str(candidate), candidate)
                else:
                    candidate_source, candidate_metric = candidate
                    combo.addItem(
                        f"{candidate_source} · {candidate_metric}", candidate
                    )
            current_index = next((
                index for index in range(combo.count())
                if combo.itemData(index) == current
            ), -1)
            combo.setCurrentIndex(current_index)
            combo.currentIndexChanged.connect(
                lambda _choice, selector=combo, primary=metric,
                index=compare_index, table=source_name:
                self.replace_overlay(primary, index, selector.currentData(), table)
            )
            remove = QPushButton("×", objectName="subtle")
            remove.setFixedSize(28, 28)
            remove.setToolTip(
                f"Remove {self._legend_label(self._source(compare_source), secondary)} "
                "from this comparison."
            )
            remove.clicked.connect(
                lambda _checked=False, primary=metric, index=compare_index,
                table=source_name: self.remove_overlay_at(primary, index, table)
            )
            row_layout.addWidget(combo, 1)
            row_layout.addWidget(remove)
            layout.addWidget(row)
        # The frame stretches to the plot's height; keep the controls together
        # at the top instead of spreading them down the column.
        layout.addStretch(1)
        return control

    @property
    def background_render_pending(self):
        task = getattr(self, "_draw_task", None)
        return bool(getattr(self, "_background_requested", False)
                    or (task is not None and task.busy) or getattr(self, "_batch_state", None))

    def _cancel_background_draw(self):
        self._draw_on_show = False
        timer = getattr(self, "_draw_request_timer", None)
        if timer is not None:
            timer.stop()
        self._render_generation = getattr(self, "_render_generation", 0) + 1
        task = getattr(self, "_draw_task", None)
        if task is not None:
            task.cancel()
        self._background_requested = False
        timer = getattr(self, "_render_timer", None)
        if timer is not None:
            timer.stop()
        pending, self._batch_state = getattr(self, "_batch_state", None), None
        if pending is not None:
            pending["grid"].deleteLater()
            self.plot_widgets = []
            self.panel_hosts = []
            self.home_views = []

    def request_background_draw(self, *, deferred=False):
        if deferred:
            self._cancel_background_draw()
            self.input_refresh_timer.stop()
            self.ready = False
            self._background_requested = True
            self.export_button.setEnabled(False)
            self.copy_button.setEnabled(False)
            if not hasattr(self, "_draw_request_timer"):
                self._draw_request_timer = QTimer(self, interval=0, singleShot=True)
                self._draw_request_timer.timeout.connect(self.request_background_draw)
            self._draw_request_timer.start()
            return
        timer = getattr(self, "_draw_request_timer", None)
        owner = getattr(self.window(), "_managed_owner", None)
        if (timer is not None and getattr(self, "_background_requested", False)
                and owner is not None and owner.linked_updates_pending):
            timer.start(1)
            return
        if timer is not None:
            timer.stop()
        from .background_task import LatestTask
        from .sequence_data import prepare_sequence_values
        if not self.selector.selected_cells() or self.frame.empty:
            self.draw_plot()
            return
        if not hasattr(self, "_draw_task"):
            self._draw_task = LatestTask(prepare_sequence_values, self._accept_background_draw,
                                         self._background_draw_error, self)
        self.input_refresh_timer.stop()
        self._background_requested = True
        self.ready = False
        self.export_button.setEnabled(False)
        self.copy_button.setEnabled(False)
        names = set(self.selection.get("metrics", ()))
        for values in self.overlay.values():
            names.update(values)
        for values in self.source_overlay.values():
            names.update(name for _source, name in values)
        self.status.setText("Updating Trend…")
        self._draw_task.submit({"frame": self.frame.copy(deep=True), "selection": deepcopy(self.selection),
            "cells": frozenset(self.selector.selected_cells()), "wafer_column": self.wafer_column,
            "die_column": self.die_column, "metrics": tuple(names)})

    def _accept_background_draw(self, prepared):
        if prepared is not None:
            self.draw_plot(prepared=prepared, background_render=True)

    def _background_draw_error(self, message):
        self.invalidate()
        self.status.setText(f"Trend update failed: {message}")

    def finish_background_draw(self):
        if self._draw_on_show or getattr(self, "_background_requested", False) or self._batch_state:
            selecting = self.stack.currentWidget() is self.selector_panel
            self.draw_plot()
            if selecting:
                self.show_selector()

    def stop_background_draw(self):
        self._cancel_background_draw()
        task = getattr(self, "_draw_task", None)
        if task is not None:
            task.close()

    def start_draw(self):
        self._apply_waiting_input()
        if len(self.frame) >= 2000:
            self._cancel_background_draw()
            self.stack.setCurrentWidget(self.interactive_scroll)
            self.request_background_draw()
        else:
            self.draw_plot()

    def draw_plot(self, *_, prepared=None, background_render=False):
        self._apply_waiting_input()
        self._point_input_pending = False
        self._cancel_background_draw()
        self.input_refresh_timer.stop()
        self._numeric_columns = prepared["numeric"] if prepared is not None else {}
        try:
            metrics = self.selection.get("metrics", [])
            wafers = self.selection.get("wafers", [])
            if self.frame.empty:
                raise ValueError("Load or paste a table in Data first.")
            if not wafers or not metrics:
                raise ValueError("Select at least one measurement set and one numeric parameter in Data.")
            if not self.wafer_column:
                raise ValueError("A Wafer ID column is required for this plot.")
            cells = self.selector.selected_cells()
            if not cells:
                raise ValueError("Select at least one curve box before drawing.")
            groups, extent = ((prepared["groups"], prepared["extent"]) if prepared is not None
                              else self._sequence_groups(cells))
            if not groups:
                raise ValueError("The selected measurement sets contain no valid values in their Die columns.")

            drawn_wafers, drawn_metrics = drawn_axes(wafers, metrics, cells)
            if not drawn_metrics:
                raise ValueError("Select at least one curve box before drawing.")
            self.cells = set(cells)
            self.groups, self.metrics = groups, list(drawn_metrics)
            self._prune_overlay(self.metrics)
            self.panel_specs = self._panel_specs(self.metrics, groups)
            # Keep every panel on the same X frame, but shrink it to the spans
            # that actually carry a drawn curve instead of reserving blank
            # space for measurement sets the user left out.
            used = [group for group in groups
                    if any((group["key"], metric) in cells for metric in self.metrics)]
            self.view_groups = used or groups
            axis_groups = {}
            for group in self.view_groups:
                key = group["span_key"]
                if key not in axis_groups or group["stop"] > axis_groups[key]["stop"]:
                    axis_groups[key] = group
            self.axis_groups = sorted(axis_groups.values(), key=lambda group: group["start"])
            self.x_range = (
                min(group["start"] for group in self.axis_groups) - .5,
                max(group["stop"] for group in self.axis_groups) + .5,
            )
            total_points = sum(len(group["frame"]) for group in groups)
            self._update_parameter_choices()
            panels = self.display_panel_specs()
            if not panels:
                raise ValueError("No selected curves have data to plot.")
            columns = min(int(self.columns.currentText()), len(panels))
            rows = ceil(len(panels) / columns)
            panel_width = max(900, min(1900, 180 + 6 * total_points))
            self.base_size = (columns * panel_width, rows * 350 + 30)
            self.panel_pixels = max(320, panel_width - 150)
            self._export_dirty = True
            self._copy_image = None
            self._copy_dpi = None
            def finished():
                from .plotting.selection import restore_chart_selection
                restore_chart_selection(self)
                self.ready = True
                self.has_drawn_once = True
                self.selector.pending_draw = False
                self.export_button.setEnabled(True)
                self.copy_button.setEnabled(True)
                if not background_render:
                    self.stack.setCurrentWidget(self.interactive_scroll)
                comparison_state = (
                    self.source_overlay
                    if self.selection.get("sources") else self.overlay
                )
                comparison_count = sum(map(len, comparison_state.values()))
                comparison = (f" · {comparison_count} comparison"
                              if comparison_count else "")
                self.status.setText(f"{len(self.metrics)} of {len(metrics)} parameters · "
                                    f"{len(drawn_wafers)} of {len(wafers)} measurement sets · "
                                    f"{total_points} positions{comparison}.")
                if self._uses_second_axis():
                    self.status.setText(
                        self.status.text()
                        + " 已使用第二根 Y 轴，交叉点无物理含义。"
                    )
                if self._has_mixed_units():
                    self.status.setText(
                        self.status.text()
                        + " 单 Y 轴包含不同单位，仅供查看，不可直接比较数值。"
                    )
                missing = self._missing_overlay_metrics()
                if missing:
                    self.status.setText(
                        self.status.text()
                        + f" No valid values for: {', '.join(missing)}."
                    )
            self.render_interactive(panels, groups, columns, rows,
                                    batch=background_render, finished=finished)
        except (ValueError, KeyError) as error:
            self.invalidate()
            self.status.setText(str(error))

    def _metric_values(self, metric, groups):
        # Positional provenance is exact even when source index labels repeat.
        # Convert each current column once for curves, comparisons and export;
        # set_input/invalidate/draw discard this cache before any source edit.
        if metric not in self._numeric_columns:
            self._numeric_columns[metric] = number(self.frame[metric]).to_numpy(float)
        positions = [group["source_positions"] for group in groups]
        return (self._numeric_columns[metric][np.concatenate(positions)]
                if positions else np.asarray([], dtype=float))

    def _overlay_specs(self):
        for panel in self.panel_specs:
            chosen = self._chosen_groups(panel, self.groups)
            for comparison in panel.get("comparisons", ()):
                compare_source, secondary = self._comparison_series(
                    panel, comparison
                )
                secondary_groups = self._series_groups(
                    compare_source, secondary, self.groups
                )
                spec = overlay_spec(
                    panel["metric"], secondary,
                    self._metric_values(panel["metric"], chosen),
                    self._metric_values(secondary, secondary_groups),
                    ratio_limit=self.axis_ratio_limit(),
                    axis_mode=self.axis_mode_value(),
                )
                yield spec

    def _uses_second_axis(self):
        return any(spec["kind"] == "second-axis"
                   for spec in self._overlay_specs())

    def _has_mixed_units(self):
        return any(spec["mixed_units"] for spec in self._overlay_specs())

    def _missing_overlay_metrics(self):
        missing = []
        for panel in self.panel_specs:
            for comparison in panel.get("comparisons", ()):
                compare_source, secondary = self._comparison_series(
                    panel, comparison
                )
                groups = self._series_groups(
                    compare_source, secondary, self.groups
                )
                values = self._metric_values(secondary, groups)
                label = self._legend_label(compare_source, secondary)
                if not np.isfinite(values).any() and label not in missing:
                    missing.append(label)
        return missing

    def _chosen_groups(self, panel, groups):
        source = panel.get("source")
        source_name = (source or {}).get("name")
        metric = panel["metric"]
        return [
            group for group in groups
            if (group["key"], metric) in self.cells
            and (source is None
                 or group.get("source", {}).get("name") == source_name)
        ]

    @staticmethod
    def _coordinate_label(groups):
        return " / ".join(dict.fromkeys(group["coordinate_label"] for group in groups))

    @staticmethod
    def _coordinate_ticks(groups):
        ticks = []
        for group in groups:
            # Groups own these derived coordinates for one completed draw.
            # Multiple parameter panels share them; a new draw replaces them.
            if "coordinate_ticks" not in group:
                group["coordinate_ticks"] = tuple((float(position), format_die(value))
                    for position, value in zip(group["positions"], group["frame"]["__die"]))
            ticks.extend(group["coordinate_ticks"])
        return ticks

    def _source(self, source):
        """Resolve a source name to the metadata supplied by Ref/Raw tabs."""
        if source is None or isinstance(source, dict):
            return source
        return next((
            candidate for candidate in self.selection.get("sources", ())
            if candidate.get("name") == str(source)
        ), {"name": str(source)})

    def _series_groups(self, source, metric, groups):
        source = self._source(source)
        source_name = (source or {}).get("name")
        return [
            group for group in groups
            if (group["key"], metric) in self.cells
            and (source is None
                 or group.get("source", {}).get("name") == source_name)
        ]

    def _comparison_series(self, panel, comparison):
        if panel.get("source") is None:
            return None, str(comparison)
        source_name, metric = comparison
        return self._source(source_name), str(metric)

    def _comparison_colours(self, panel):
        primary = (panel.get("source") or {}).get("color", LINE_COLOR)
        used = {pg.mkColor(primary).name().lower()}
        colours = []
        for comparison in panel.get("comparisons", ()):
            source, _metric = self._comparison_series(panel, comparison)
            name = normalized_name((source or {}).get("name", ""))
            palette = (RAW_COMPARE_COLOURS if "raw" in name else
                       REF_COMPARE_COLOURS if "reference" in name else COMPARE_COLOURS)
            color = next((value for value in palette if value not in used), None)
            if color is None and palette is not COMPARE_COLOURS:
                hues = range(170, 286, 7) if palette is RAW_COMPARE_COLOURS else (*range(0, 53, 7), 350, 355)
                shades = (QColor.fromHsv(hue, saturation, value).name()
                          for value in (175, 218, 128, 245) for saturation in range(165, 241, 15)
                          for hue in hues)
                color = next((shade for shade in shades if shade not in used), None)
            if color is None:
                index = len(used)
                color = pg.intColor(index, hues=360, values=11).name().lower()
                while color in used:
                    index += 1
                    color = pg.intColor(index, hues=360, values=11).name().lower()
            used.add(color)
            colours.append(color)
        return colours

    @staticmethod
    def _legend_label(source, metric):
        return f"{source['name']} · {metric}" if source is not None else str(metric)

    @staticmethod
    def _axis_label(metric, unit):
        if unit is None:
            return f"{metric} (unit?)"
        return str(metric) if parse_unit(metric) == unit else f"{metric} [{unit}]"

    def ensure_export_figure(self):
        """Build the Matplotlib export mirror only when Export / Copy needs it."""
        if self._export_dirty or not self.figure.axes:
            self.build_export_figure(self.display_panel_specs(), self.view_groups or self.groups)
            self._export_dirty = False

    def build_export_figure(self, panels, groups):
        """Matplotlib mirror of the on-screen grid, used for Export / Copy PNG."""
        columns = min(int(self.columns.currentText()), len(panels))
        rows = ceil(len(panels) / columns)
        width, height = self.base_size
        base = int(self.font_size.currentText())
        label_spans = self._label_spans()
        wafers, combined = self._classification_spans(
            self.axis_groups, [(group["start"] - .5, group["stop"] + .5) for group in self.axis_groups])
        # Reserve physical annotation space for every row, not just the last.
        # A fixed hspace made large-font wafer labels overlap the next title.
        label_lines = max((label.count("\n") + 1 for _, _, label in label_spans), default=1)
        label_lines += sum(max((label.count("\n") + 1 for _, _, label in spans), default=0)
                           for spans in (wafers, combined))
        footer = max(95, (3 * base + 12 + label_lines * max(6, base - 2) * 1.2 + 8)
                     * self.figure.dpi / 72)
        header = ((base + 1) * 1.4 + 16) * self.figure.dpi / 72
        row_gap = footer + header
        height = max(height, rows * (220 + row_gap))
        plot_height = (height - rows * row_gap) / rows
        self.figure.clear()
        self.figure.set_size_inches(width / 100, height / 100, forward=False)
        axes = self.figure.subplots(rows, columns, squeeze=False)
        max_secondary_axes = 0
        for ax, panel in zip(axes.flat, panels):
            metric, panel_source = panel["metric"], panel["source"]
            comparisons = panel.get("comparisons", ())
            chosen = self._chosen_groups(panel, groups)
            source_mode = bool(self.selection.get("sources"))
            wafer_texts = []
            for start, end, label in label_spans:
                wafer_texts.append(ax.text((start + end) / 2, 0, label,
                                            transform=ax.get_xaxis_transform() + ScaledTranslation(
                                                0, -(3 * base + 12) / 72, self.figure.dpi_scale_trans),
                                            ha="center", va="top",
                                            fontsize=max(6, base - 2), color="#5f6368", clip_on=False))
            group_edges, wafer_edges = self._boundary_positions()
            for positions, color, width in ((group_edges, "#000000", 2), (wafer_edges, BOUNDARY_COLOR, 1)):
                for position in positions:
                    ax.axvline(position, color=color, linewidth=width, linestyle="--", zorder=0)

            def plot_metric(target, name, color, label, curve_groups):
                if not curve_groups:
                    return [], np.asarray([])
                positions = np.concatenate([group["positions"] for group in curve_groups])
                values = self._metric_values(name, curve_groups)
                lines = target.plot(
                    positions, values, color=color,
                    linestyle="-", linewidth=TREND_LINE_WIDTH, marker="o",
                    markersize=TREND_MARKER_SIZE,
                    markerfacecolor=color, label=label,
                )
                plain_matplotlib_y(target, self.plot_decimals)
                return lines, values

            primary_color = (panel_source["color"]
                             if source_mode and panel_source is not None else LINE_COLOR)
            primary_label = self._legend_label(panel_source, metric)
            primary_lines, values = plot_metric(
                ax, metric, primary_color, primary_label, chosen
            )
            legend_lines = list(primary_lines[:1])
            secondary_axes = []
            mixed_units = set()
            for comparison, secondary_color in zip(comparisons, self._comparison_colours(panel)):
                compare_source, secondary = self._comparison_series(
                    panel, comparison
                )
                secondary_groups = self._series_groups(
                    compare_source, secondary, groups
                )
                secondary_values = self._metric_values(
                    secondary, secondary_groups
                )
                spec = overlay_spec(
                    metric, secondary, values, secondary_values,
                    ratio_limit=self.axis_ratio_limit(),
                    axis_mode=self.axis_mode_value(),
                )
                if spec["mixed_units"]:
                    mixed_units.update((spec["unit"], spec["secondary_unit"]))
                target = ax
                if spec["kind"] == "second-axis":
                    twin = ax.twinx()
                    twin.spines.right.set_position(
                        ("axes", 1.02 + .08 * len(secondary_axes))
                    )
                    twin.set_ylabel(
                        self._legend_label(compare_source, self._axis_label(secondary, spec["secondary_unit"])),
                        color=secondary_color, fontsize=max(7, base - 1),
                    )
                    twin.tick_params(axis="y", colors=secondary_color,
                                     labelsize=max(6, base - 2))
                    target = twin
                    secondary_axes.append(twin)
                secondary_label = self._legend_label(compare_source, secondary)
                secondary_lines, _secondary_values = plot_metric(
                    target, secondary, secondary_color, secondary_label,
                    secondary_groups,
                )
                legend_lines.extend(secondary_lines[:1])
            if comparisons or source_mode:
                ax.legend(
                    legend_lines, [line.get_label() for line in legend_lines],
                    fontsize=max(6, base - 2), frameon=False,
                    ncol=min(3, len(legend_lines)),
                )
            if not np.isfinite(values).any():
                ax.text(.5, .5, "No valid numeric values", transform=ax.transAxes,
                        ha="center", va="center", fontsize=max(11, base))
            title = self._legend_label(panel_source, metric)
            if mixed_units:
                title += " · Mixed units (" + " / ".join(sorted(mixed_units)) + ")"
            ax.set_title(title, fontsize=base + 1, fontweight="semibold", pad=8)
            ylabel_options = {"fontsize": max(7, base - 1)}
            if comparisons:
                ylabel_options["color"] = primary_color
            ax.set_ylabel(title, **ylabel_options)
            if comparisons:
                ax.tick_params(axis="y", colors=primary_color)
            ax.set_xlabel(self._coordinate_label(chosen), fontsize=max(7, base - 1), labelpad=8)
            ax.set_xlim(*self.x_range)
            ax.tick_params(axis="y", labelsize=max(6, base - 2))
            ax.grid(axis="y", color="#d6d8dc", linewidth=.7)
            ax.set_axisbelow(True)
            ax._wafer_group_labels = wafer_texts
            ax._die_sequence_values = [group["frame"]["__die"].tolist() for group in groups]
            ax._wafer_ids = [group["wafer"] for group in groups]
            ax._coordinate_ticks = self._coordinate_ticks(chosen)
            for spine in ax.spines.values():
                spine.set_color("#c9ccd1")
            for twin in secondary_axes:
                twin.set_xlim(*self.x_range)
                twin._wafer_group_labels = wafer_texts
                twin._die_sequence_values = ax._die_sequence_values
                twin._wafer_ids = ax._wafer_ids
            max_secondary_axes = max(max_secondary_axes, len(secondary_axes))
        for ax in axes.flat[len(panels):]:
            ax.set_axis_off()
        right = max(.72, .985 - .075 * max_secondary_axes)
        self.figure.subplots_adjust(left=.065, right=right, top=1 - header / height,
                                    bottom=footer / height, hspace=row_gap / plot_height, wspace=.18)
        # Fit against the export renderer, not screen pixels or a fixed count.
        renderer = self.figure.canvas.get_renderer()
        for ax in axes.flat[:len(panels)]:
            texts = ax._wafer_group_labels
            if not texts:
                continue
            font = texts[0].get_fontproperties()
            die_ticks = ax._coordinate_ticks
            fitted_die = fit_tick_labels(
                die_ticks, ax.get_xlim(), ax.bbox.width,
                lambda text: renderer.get_text_width_height_descent(text, font, False)[0],
            )
            ax.set_xticks([position for position, _ in fitted_die],
                          [label for _, label in fitted_die], fontsize=max(6, base - 2))
            ticks = span_label_ticks(
                label_spans, ax.get_xlim(), ax.bbox.width,
                lambda text: renderer.get_text_width_height_descent(text, font, False)[0],
                optional_fields=not self.selection.get("show_group_labels", self.selection.get("preserve_group_order")),
            )
            for index, text in enumerate(texts):
                text.set_visible(index < len(ticks))
                if index < len(ticks):
                    position, label = ticks[index]
                    text.set_position((position, 0))
                    text.set_text(label)
            offset = 3 * base + 12
            levels = max((label.count("\n") + 1 for _, _, label in wafers), default=0)
            if self.selection.get("show_group_labels"):
                base_offset = offset + ((base + 3) * levels + 5 if levels else 0)
                self._add_export_caption_dividers(ax, label_spans, base_offset, base)
            if wafers or combined:
                if wafers:
                    self._add_export_caption_row(ax, wafers, offset, base, wafer=True)
                    for text in texts:
                        text.set_transform(text.get_transform() + ScaledTranslation(
                            0, -((base + 3) * levels + 5) / 72, self.figure.dpi_scale_trans))
                if combined:
                    base_levels = max((label.count("\n") + 1 for _, _, label in label_spans), default=1)
                    self._add_export_caption_row(ax, combined, offset + (base + 3) * (levels + base_levels) + 10, base)

    def clear_interactive(self, message=None):
        self._single_curve_layout = None
        self._rendered_panels = []
        # Filtering reparents nonmatching hosts to the page. Destroy those
        # too when replacing a grid, or every redraw leaves them behind.
        for host in getattr(self, "panel_hosts", ()):
            if host.parent() is self:
                host.deleteLater()
        if self.plot_host is not None:
            self.plot_host.setParent(None)
            self.plot_host.deleteLater()
            self.plot_host = None
        self.plot_widgets = []
        self.panel_hosts = []
        self.home_views = []
        if message:
            label = QLabel(message, objectName="subtitle")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(f"font-size: {max(15, int(self.font_size.currentText()) + 3)}pt;")
            label.setMinimumSize(600, 360)
            self.plot_host = label
            self.interactive_scroll.setWidget(label)

    @staticmethod
    def panel_parameters(panel):
        if panel.get("source") is not None:
            return ((panel["source"]["name"], panel["metric"]), *panel.get("comparisons", ()))
        return (panel["metric"], *panel.get("comparisons", ()))

    def display_panel_specs(self):
        return [panel for panel in self.panel_specs
                if self.parameter_filter.matches(self.panel_parameters(panel))]

    def export_plot_data(self):
        """Detached, full-resolution series with their exact source positions."""
        from .analysis_export import _series
        plots = []
        groups = self.view_groups or self.groups
        for panel in self.display_panel_specs():
            source, metric = panel["source"], panel["metric"]
            chosen = self._chosen_groups(panel, groups)
            primary = self._metric_values(metric, chosen)
            series = []
            candidates = [(source, metric, chosen, None)]
            for comparison in panel.get("comparisons", ()):
                other, name = self._comparison_series(panel, comparison)
                selected = self._series_groups(other, name, groups)
                values = self._metric_values(name, selected)
                specification = overlay_spec(metric, name, primary, values,
                    ratio_limit=self.axis_ratio_limit(), axis_mode=self.axis_mode_value())
                candidates.append((other, name, selected, specification))
            for owner, name, selected, specification in candidates:
                if not selected:
                    continue
                offset = min((owner or {}).get("rows") or (0,))
                item = _series(self._legend_label(owner, name),
                    np.concatenate([group["positions"] for group in selected]),
                    self._metric_values(name, selected),
                    **{"Source row": np.concatenate([group["source_positions"] for group in selected]) - offset + 1,
                       self._coordinate_label(selected): np.concatenate([group["frame"]["__die"].to_numpy() for group in selected]),
                       "Wafer": np.concatenate([np.repeat(group["wafer"], len(group["frame"])) for group in selected])})
                if owner is not None:
                    item["source"] = owner["name"]
                if specification is not None and specification["kind"] == "second-axis":
                    item["secondary"] = True
                    item["unit"] = str(specification["secondary_unit"] or name)
                    if owner is not None:
                        item["axis_label"] = self._legend_label(
                            owner, self._axis_label(name, specification["secondary_unit"]))
                series.append(item)
            title = self._legend_label(source, metric)
            plots.append({"sheet": "Trend", "title": title, "x": "Plot ordinal", "y": title, "series": series})
        return plots

    def set_parameter_filter(self, _parameter):
        """Reuse the current grid when possible, build missing plots on demand."""
        if not self.panel_specs or not self.plot_widgets or self._batch_state is not None:
            return
        selected = self.display_panel_specs()
        if not selected:
            return
        columns = min(int(self.columns.currentText()), len(selected))
        rows = ceil(len(selected) / columns)
        rendered = {id(panel) for panel in self._rendered_panels}
        self.base_size = (columns * max(900, min(1900, 180 + 6 * sum(len(group["frame"]) for group in self.groups))),
                          rows * 350 + 30)
        self._export_dirty = True
        self._copy_image = self._copy_dpi = None
        if any(id(panel) not in rendered for panel in selected):
            self.render_interactive(selected, self.groups, columns, rows, batch=len(self.frame) >= 2000)
            return
        grid = PanelGrid(columns, parent=self.interactive_scroll.viewport())
        grid.hide()
        grid.set_minimum_row_height(rows, 320)
        grid.resize(self.interactive_scroll.viewport().size())
        self.interactive_scroll.setUpdatesEnabled(False)
        try:
            for panel, host in zip(self._rendered_panels, self.panel_hosts):
                if self.parameter_filter.matches(self.panel_parameters(panel)):
                    grid.add_panel(host)
                    host.show()
                elif host.parent() is not self:
                    host.hide()
                    host.setParent(self)
            previous = self.interactive_scroll.takeWidget()
            if previous is not None:
                previous.deleteLater()
            self.plot_host = grid
            self.interactive_scroll.setWidget(grid)
            grid.show()
        finally:
            self.interactive_scroll.setUpdatesEnabled(True)
        self.expand_layout()

    def expand_layout(self, *_):
        """Fit each wafer locally while retaining the existing plotted items."""
        if self.plot_host is None or not self.plot_widgets:
            return
        enabled = self.expand_wafer_ids.isChecked()
        wafer_width = self.wafer_width.value()
        wafer_spans = [(group["start"] - .5, group["stop"] + .5, "")
                       for group in self.axis_groups] if wafer_width else ()
        widths = []
        for host, widget in zip(self.panel_hosts, self.plot_widgets):
            axis = getattr(widget, "_wafer_axis", None)
            width = 360
            spacing = None
            if enabled and axis is not None:
                metrics = QFontMetricsF(axis.style.get("tickFont") or widget.font())
                chrome = max(160, ceil(widget.width() - widget.getViewBox().sceneBoundingRect().width()))
                spacing = WaferSpacing(wafer_spans or axis.spans, self.x_range, metrics.horizontalAdvance,
                                       wafer_width=wafer_width)
                width = (self._fitted_wafer_plot_width(width) + spacing.width if wafer_width
                         else max(width, spacing.width + chrome))
            space_wafer_plot(widget, spacing)
            widget.setMinimumWidth(width)
            host.setMinimumWidth(width + COMPARE_CONTROL_WIDTH + 4 if enabled else 0)
            host.layout().invalidate()
            host.layout().activate()
            if host in self.plot_host.panels:
                widths.append(host.minimumWidth())
        self._expand_grid_width(widths)

    def _fitted_wafer_plot_width(self, minimum):
        columns = self.plot_host.columns
        viewport_width = self.interactive_scroll.viewport().width()
        return max(minimum, (viewport_width - (columns - 1) * 6) // columns - COMPARE_CONTROL_WIDTH - 4)

    def _expand_grid_width(self, widths):
        self._copy_image = self._copy_dpi = None
        enabled = self.expand_wafer_ids.isChecked()
        columns = getattr(self.plot_host, "columns", 1)
        self.plot_host.setSizePolicy(QSizePolicy.Policy.Expanding, self.plot_host.sizePolicy().verticalPolicy())
        self.plot_host.setMinimumWidth(columns * max(widths, default=0) + (columns - 1) * 6 if enabled else 0)
        if not enabled:
            for row in self.plot_host.row_splitters:
                row.refresh()
            self.plot_host.refresh()
            # Qt can defer the scroll area's layout request for another event
            # pass. Shrink the existing grid now, without rebuilding its plots.
            self.plot_host.resize(self.interactive_scroll.viewport().width(), self.plot_host.height())

    def _single_curve_geometry(self, panels, groups, columns, rows, caption_rows):
        """Keep single-table axes tied to their original row and die order."""
        if self.expand_wafer_ids.isChecked() or any(panel.get("comparisons") for panel in panels):
            return None
        # Ref/Raw panels have explicit source identities and can remap points
        # in place after TestFlag or Uncheck. A single table needs a new axis
        # when its input groups or coordinates change, even at the same size.
        coordinates = None
        if not self.selection.get("sources"):
            coordinates = tuple(
                (group["key"], np.asarray(group["source_positions"], dtype=np.intp).tobytes(),
                 group["frame"]["__die"].to_numpy(float).tobytes())
                for group in groups
            )
        return (
            int(self.font_size.currentText()), columns, rows, bool(self.axis_groups), coordinates,
            tuple(map(bool, caption_rows)), bool(self.selection.get("show_group_labels")),
            tuple((panel["metric"], (panel["source"] or {}).get("name"),
                   (panel["source"] or {}).get("color"),
                   self._coordinate_label(self._chosen_groups(panel, groups)))
                  for panel in panels),
        )

    def _refresh_single_curves(self, geometry, panels, groups, label_spans, caption_rows):
        if (geometry is None or geometry != getattr(self, "_single_curve_layout", None)
                or len(self.plot_widgets) != len(panels)):
            return False
        boundaries = self._boundary_positions()
        captions = (("_wafer_axis", label_spans), ("_group_wafer_axis", caption_rows[0]),
                    ("_combined_caption_axis", caption_rows[1]))
        curves = [widget.listDataItems() for widget in self.plot_widgets]
        if any(len(items) != 1 or widget.secondary_views
               for widget, items in zip(self.plot_widgets, curves)):
            return False
        for panel, widget, items in zip(panels, self.plot_widgets, curves):
            chosen = self._chosen_groups(panel, groups)
            positions = np.concatenate([group["positions"] for group in chosen])
            values = self._metric_values(panel["metric"], chosen)
            item, = items
            selection = widget.point_selection
            selection.prepare_item_update(item)
            selection.update_highlight()
            widget.set_auto_x_range(self.x_range)
            axis = widget.getAxis("bottom")
            axis.ticks = self._coordinate_ticks(chosen)
            axis.positions = [position for position, _ in axis.ticks]
            axis.refresh()
            if self.axis_groups:
                for divider, edges in zip((widget.group_boundaries, widget.wafer_boundaries), boundaries):
                    divider.positions = tuple(edges)
                    divider.update()
                widget._wafer_axis.optional_fields = not self.selection.get(
                    "show_group_labels", self.selection.get("preserve_group_order"))
                for name, spans in captions:
                    caption = getattr(widget, name, None)
                    if caption is not None:
                        caption.spans = list(spans)
                        caption.setToolTip(" · ".join(label for _, _, label in spans))
                        caption.refresh()
            if not (np.array_equal(item.xData, positions) and np.array_equal(item.yData, values, equal_nan=True)):
                item.setData(x=positions, y=values, data=None)
            item._point_edit_baseline = None
            self._attach_curve_points(widget, item, chosen)
            set_plot_statistics(widget, [(item.name() or widget.getAxis("left").labelText, values)], True)
            view = widget.getViewBox()
            view.autoRange(padding=HOME_PADDING)
            view.setXRange(*self.x_range, padding=0)
        QTimer.singleShot(0, self.remember_home_views)
        self._rendered_panels = panels
        return True

    def render_interactive(self, panels, groups, columns, rows, *, batch=False, finished=None):
        """Render every base panel plus any explicit comparison curves."""
        self.wafer_ticks = [(group["center"], group["group_label"] if self.selection.get("show_group_labels", self.selection.get("preserve_group_order")) else group["wafer"]) for group in self.axis_groups]
        label_spans = self._label_spans()
        caption_rows = self._classification_spans(
            self.axis_groups, [(group["start"] - .5, group["stop"] + .5) for group in self.axis_groups])
        geometry = self._single_curve_geometry(panels, groups, columns, rows, caption_rows)
        if self._refresh_single_curves(geometry, panels, groups, label_spans, caption_rows):
            if finished is not None:
                finished()
            return
        # Read the offset before the old grid is detached; replacing the grid
        # resets the scroll bar.
        previous_scroll = self.interactive_scroll.verticalScrollBar().value()
        self.clear_interactive()
        base = int(self.font_size.currentText())
        panel_height = 320
        grid = PanelGrid(columns)
        grid.set_minimum_row_height(rows, panel_height)
        if batch:
            if not hasattr(self, "_render_timer"):
                self._render_timer = QTimer(self, interval=5, singleShot=True)
                self._render_timer.timeout.connect(self._render_next_panels)
            self._batch_state = {"panels": iter(panels), "groups": groups, "grid": grid,
                "spans": label_spans, "base": base, "height": panel_height,
                "generation": self._render_generation,
                "finish": lambda: self._finish_interactive(grid, previous_scroll, geometry, panels, finished)}
            self._render_timer.start()
            return
        for panel in panels:
            self._append_interactive_panel(panel, groups, grid, label_spans, panel_height, base)
        self._finish_interactive(grid, previous_scroll, geometry, panels, finished)

    def _finish_interactive(self, grid, previous_scroll, geometry, panels, finished):
        self.plot_host = grid
        # Swapping the grid resets the scroll bar. Rebuild with painting off and
        # put the offset back before anything is drawn, so the panel list never
        # visibly jumps to the top and returns.
        self.interactive_scroll.setUpdatesEnabled(False)
        try:
            self.interactive_scroll.setWidget(grid)
            self.restore_page_scroll(previous_scroll)
        finally:
            self.interactive_scroll.setUpdatesEnabled(True)
        self.expand_layout()
        self._single_curve_layout = geometry
        QTimer.singleShot(0, self.remember_home_views)
        self._rendered_panels = panels
        if finished is not None:
            finished()
        # A filter can change while a batch is being assembled.
        if self.display_panel_specs() != panels:
            self.set_parameter_filter(self.parameter_filter.parameter)

    def _update_parameter_choices(self):
        choices = [key for panel in self.panel_specs for key in self.panel_parameters(panel)]
        if self.selection.get("sources"):
            self.parameter_filter.set_parameters([key[1] for key in choices], sources=[
                (source["name"], [name for owner, name in choices if owner == source["name"]])
                for source in self.selection["sources"]])
        else:
            self.parameter_filter.set_parameters(choices)

    def _render_next_panels(self):
        state = self._batch_state
        if state is None or state["generation"] != self._render_generation:
            return
        try:
            for _ in range(2):
                panel = next(state["panels"], None)
                if panel is None:
                    self._batch_state = None
                    state["finish"]()
                    return
                self._append_interactive_panel(panel, state["groups"], state["grid"],
                    state["spans"], state["height"], state["base"])
            self._render_timer.start()
        except Exception as error:
            self._background_draw_error(str(error))

    def _append_interactive_panel(self, panel, groups, grid, label_spans, panel_height, base):
        metric, panel_source = panel["metric"], panel["source"]
        comparisons = panel.get("comparisons", ())
        chosen = self._chosen_groups(panel, groups)
        widget = InteractivePlotWidget(background="w", auto_x_range=self.x_range)
        widget._selection_identity = self.panel_parameters(panel)[0]
        widget.point_selection.set_data(
            getattr(self, 'data_point_edits', None), ('Trend',),
        )
        widget.point_double_clicked.connect(lambda row: self._emit_point_double_clicked(widget, row))
        widget.setMinimumSize(360, 280)
        widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        widget.setToolTip("Ctrl+scroll to zoom · Ctrl+left-drag to zoom · Left-drag to select · Right-drag to pan · "
                          "Ordinary scrolling moves the page · "
                          "Double-click to remove · Shift+double-click to uncheck · "
                          "Double-click the background to fit this curve · Reset views restores all curves")
        plot = widget.getPlotItem()
        die_ticks = self._coordinate_ticks(chosen)
        plot.setAxisItems({"bottom": DieSequenceAxis(die_ticks, font=widget.font())})
        plot.setTitle(None)   # the QLabel above the plot owns the heading
        plot.showGrid(x=False, y=True, alpha=.18)
        plot.setLabel("bottom", self._coordinate_label(chosen), color="#30343b",
                      size=f"{max(7, base - 1)}pt")
        title = self._legend_label(panel_source, metric)
        plot.setLabel("left", title, color="#30343b", size=f"{max(7, base - 1)}pt")
        heading = panel_title_label(f"<b>{escape(title)}</b>", base + 1)
        container = PlotPanel(
            heading, widget,
            side_widget=self.build_overlay_control(
                metric, comparisons, panel_source
            ),
        )
        container.setFixedHeight(panel_height)
        chosen = self._chosen_groups(panel, groups)
        axis = plot.getAxis("bottom")
        source_mode = bool(self.selection.get("sources"))

        def curve(target, name, color, legend, label, curve_groups):
            if not curve_groups:
                return None
            positions = np.concatenate([group["positions"] for group in curve_groups])
            values = self._metric_values(name, curve_groups)
            pen = pg.mkPen(color, width=TREND_LINE_WIDTH)
            item = ResponsivePlotDataItem(
                positions, values, connect="finite", pen=pen, broadcast_uniform_symbols=True,
                cache_solid=True, antialias=True,
                symbol="o", symbolSize=TREND_MARKER_SIZE, symbolPen=None,
                symbolBrush=pg.mkBrush(color), name=label,
            )
            target.addItem(item)
            self._attach_curve_points(widget, item, curve_groups)
            item.rendering_changed.connect(widget._render_status_changed)
            if legend is not None and target is not plot:
                legend.addItem(item, label)
            return item

        if comparisons:
            primary_color = (panel_source["color"]
                             if source_mode and panel_source is not None
                             else LINE_COLOR)
            primary_values = self._metric_values(metric, chosen)
            plot.setLabel(
                "left", title,
                color=primary_color, size=f"{max(7, base - 1)}pt",
            )
            left = plot.getAxis("left")
            left.setPen(pg.mkPen(primary_color))
            left.setTextPen(pg.mkPen(primary_color))
            legend = plot.addLegend(offset=(10, 8), colCount=3)
            mixed_units = set()
            curve(
                plot, metric, primary_color, legend,
                self._legend_label(panel_source, metric), chosen,
            )
            for comparison, secondary_color in zip(comparisons, self._comparison_colours(panel)):
                compare_source, secondary = self._comparison_series(
                    panel, comparison
                )
                secondary_groups = self._series_groups(
                    compare_source, secondary, groups
                )
                secondary_values = self._metric_values(
                    secondary, secondary_groups
                )
                spec = overlay_spec(
                    metric, secondary, primary_values, secondary_values,
                    ratio_limit=self.axis_ratio_limit(),
                    axis_mode=self.axis_mode_value(),
                )
                if spec["mixed_units"]:
                    mixed_units.update((spec["unit"], spec["secondary_unit"]))
                target = plot
                if spec["kind"] == "second-axis":
                    target = widget.add_secondary_axis(
                        self._legend_label(compare_source, self._axis_label(secondary, spec["secondary_unit"])),
                        secondary_color,
                    )
                secondary_label = self._legend_label(compare_source, secondary)
                curve(
                    target, secondary, secondary_color, legend,
                    secondary_label, secondary_groups,
                )
            if mixed_units:
                title += " · Mixed units (" + " / ".join(sorted(mixed_units)) + ")"
                heading.setText(f"<b>{escape(title)}</b>")
                plot.setLabel(
                    "left", title,
                    color="#30343b", size=f"{max(7, base - 1)}pt",
                )
        elif source_mode:
            legend = plot.addLegend(offset=(10, 8))
            color = panel_source["color"] if panel_source else LINE_COLOR
            curve(
                plot, metric, color, legend,
                self._legend_label(panel_source, metric), chosen,
            )
        else:
            curve(plot, metric, LINE_COLOR, None, None, chosen)

        if self.axis_groups:
            group_edges, wafer_edges = self._boundary_positions()
            widget.group_boundaries = widget.add_vertical_boundaries(
                group_edges, pg.mkPen("#000000", width=2, style=Qt.PenStyle.DashLine))
            widget.wafer_boundaries = widget.add_vertical_boundaries(
                wafer_edges,
                pg.mkPen(BOUNDARY_COLOR, width=1, style=Qt.PenStyle.DashLine),
            )
        axis.setStyle(tickFont=widget.font(), tickTextOffset=0)
        axis.setPen(pg.mkPen("#30343b"))
        axis.setTextPen(pg.mkPen("#30343b"))
        if self.axis_groups:
            edges = [(group["start"] - .5, group["stop"] + .5) for group in self.axis_groups]
            wafers, combined = self._classification_spans(self.axis_groups, edges)
            if wafers:
                widget._group_wafer_axis = self._add_caption_axis(
                    widget, wafers, 4, optional_fields=True, show_boundaries=True)
            widget._wafer_axis = self._add_caption_axis(
                widget, label_spans, 5 if wafers else 4,
                show_boundaries=bool(self.selection.get("show_group_labels")),
                optional_fields=not self.selection.get("show_group_labels", self.selection.get("preserve_group_order")))
            if combined:
                widget._combined_caption_axis = self._add_caption_axis(
                    widget, combined, 6, show_boundaries=True)
        left = plot.getAxis("left")
        if not comparisons:
            left.setPen(pg.mkPen("#30343b"))
            left.setTextPen(pg.mkPen("#30343b"))
        left.setStyle(tickFont=widget.font())
        plain_y_axes(widget, self.plot_decimals)
        all_curves = widget.listDataItems() + [item for view in widget.secondary_views for item in view.addedItems
                                              if isinstance(item, pg.PlotDataItem)]
        set_plot_statistics(widget, [(item.name() or title, item.yData) for item in all_curves],
                            True)
        view = plot.getViewBox()
        # Left drag selects a region to zoom into; right drag pans.
        view.setMouseMode(pg.ViewBox.RectMode)
        view.setDefaultPadding(HOME_PADDING)
        view.autoRange(padding=HOME_PADDING)
        # The concatenated curves fill the axis in the export too; without
        # this the auto-range padding left a wide blank on both sides.
        view.setXRange(*self.x_range, padding=0)
        for secondary_view in widget.secondary_views:
            secondary_view.setMouseMode(pg.ViewBox.RectMode)
            secondary_view.setDefaultPadding(HOME_PADDING)
            secondary_view.autoRange(padding=HOME_PADDING)
            secondary_view.setXRange(*self.x_range, padding=0)
        widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        grid.add_panel(container)
        self.plot_widgets.append(widget)
        self.panel_hosts.append(container)

    def restore_page_scroll(self, value):
        """Put the panel list back where the engineer left it."""
        self.interactive_scroll.verticalScrollBar().setValue(int(value))

    @staticmethod
    def _attach_curve_points(widget, item, groups):
        attach_point_hover(item, [die if group.get("coordinate_label") != "Row Number" else None
                                 for group in groups for die in group["frame"]["__die"]])
        widget.set_point_rows(item.scatter, np.concatenate([group["source_positions"] for group in groups])
                              if groups else None)

    def _emit_point_double_clicked(self, widget, row):
        if self.ready and not self.background_render_pending:
            self.point_double_clicked.emit(widget, row)

    def remember_home_views(self):
        """Store the view each curve was drawn with, so Reset views can restore it."""
        self.home_views = [
            {
                "primary": widget.getPlotItem().getViewBox().viewRange(),
                "secondary": [view.viewRange() for view in widget.secondary_views],
            }
            for widget in self.plot_widgets
        ]

    def reset_views(self):
        """Restore every curve to the exact range it was drawn with."""
        if not self.plot_widgets:
            return
        if len(self.home_views) != len(self.plot_widgets):
            for widget in self.plot_widgets:
                widget.getPlotItem().getViewBox().autoRange(padding=HOME_PADDING)
                for view in widget.secondary_views:
                    view.autoRange(padding=HOME_PADDING)
            self.remember_home_views()
        else:
            for widget, home in zip(self.plot_widgets, self.home_views):
                widget.getPlotItem().getViewBox().setRange(
                    xRange=home["primary"][0], yRange=home["primary"][1], padding=0
                )
                for view, secondary_home in zip(
                    widget.secondary_views, home["secondary"]
                ):
                    view.setRange(
                        xRange=secondary_home[0], yRange=secondary_home[1], padding=0
                    )
        self.status.setText(f"Reset {len(self.plot_widgets)} curve views.")

    def relayout(self, *_):
        if self.ready:
            self.set_parameter_filter(self.parameter_filter.parameter)

    def refresh_statistics(self, *_):
        for widget in self.plot_widgets:
            curves = widget.listDataItems() + [item for view in widget.secondary_views for item in view.addedItems
                                               if isinstance(item, pg.PlotDataItem)]
            set_plot_statistics(widget, [(item.name() or widget.getAxis("left").labelText, item.yData)
                                         for item in curves], True)
        self._export_dirty = True
        self._copy_image = None
        self._copy_dpi = None

    def restyle(self, *_):
        if not self.ready:
            for text in self.figure.texts:
                text.set_fontsize(max(15, int(self.font_size.currentText()) + 3))
            if self.metrics:
                self.clear_interactive()
            return
        base = int(self.font_size.currentText())
        self._export_dirty = True
        self._copy_image = None
        self._copy_dpi = None
        # Font is presentation state: keep the existing curves, comparison
        # controls, panel sizes and zoom instead of rebuilding the plot grid.
        for container, widget in zip(self.panel_hosts, self.plot_widgets):
            heading = container.findChild(QLabel, "panelTitle")
            if heading is not None:
                heading.setStyleSheet(f"color: #20242a; font-size: {base + 1}pt;")
            plot = widget.getPlotItem()
            for name in ("left", "bottom"):
                axis = plot.getAxis(name)
                options = {key: getattr(axis, attribute) for key, attribute in
                           (("unitPower", "unitPower"), ("siPrefixEnableRanges", "_siPrefixEnableRanges"))
                           if hasattr(axis, attribute)}  # Not present in supported PyQtGraph 0.13.
                axis.setLabel(axis.labelText, units=axis.labelUnits, unitPrefix=axis.labelUnitPrefix,
                              **options,
                              **{**axis.labelStyle, "size": f"{max(7, base - 1)}pt"})
        self.expand_layout()

    def change_resolution(self, *_):
        if self.ready:
            _scale, dpi = resolution_settings(self.resolution)
            effective = export_dpi(self.figure, dpi, MAX_EXPORT_PIXELS)
            note = (f" · capped to {effective} dpi for this {len(self.metrics)}-plot size"
                    if effective < dpi else "")
            self.status.setText(f"PNG output: {dpi} dpi{note}. "
                                "This setting does not change the on-screen curves.")

    def export_png(self):
        self._refresh_point_input()
        if not self.ready:
            return
        self.ensure_export_figure()
        path, _ = QFileDialog.getSaveFileName(self, "Export Die Seq plots", "die_seq_plots.png", "PNG (*.png)")
        if not path:
            return
        path = str(Path(path).with_suffix(".png"))
        _scale, requested = resolution_settings(self.resolution)
        dpi = export_dpi(self.figure, requested, MAX_EXPORT_PIXELS)
        note = f" · capped from {requested} dpi" if dpi < requested else ""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.status.setText("Exporting…")
        QApplication.processEvents()
        try:
            self.figure.savefig(path, dpi=dpi, facecolor="white")
            self.status.setText(f"Exported ({dpi} dpi{note}): {path}")
        except Exception as error:
            self.status.setText(f"Export failed: {error}")
        finally:
            QApplication.restoreOverrideCursor()

    def copy_png(self):
        self._refresh_point_input()
        if not self.ready:
            return
        _scale, requested = resolution_settings(self.resolution)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.status.setText("Copying…")
        try:
            QApplication.processEvents()
            regions = self.plot_host.copy_regions()
            views = tuple((tuple(view.viewRange() for view in (widget.view_box, *widget.secondary_views)),
                           widget.axis_range_editor.manual_y_ticks()) for widget in self.plot_widgets)
            cache_key = (requested, regions, views)
            if self._copy_image is None or self._copy_dpi != cache_key:
                self._copy_image, scale = widget_to_qimage(
                    self.plot_host, requested / 100, MAX_COPY_PIXELS, regions=regions)
                self._copy_dpi = cache_key
                self._copy_scale = scale
            image = self._copy_image
            dpi = round(self._copy_scale * 100)
            note = f" · capped from {requested} dpi" if dpi < requested else ""
            QApplication.clipboard().setImage(image)
            self.status.setText(f"Copied Die Seq plots ({dpi} dpi{note}) · "
                                f"{image.width()} × {image.height()} px")
        except Exception as error:
            self.status.setText(f"Copy failed: {error}")
        finally:
            QApplication.restoreOverrideCursor()


__all__ = ["SequencePage", "find_column", "normalized_name"]
