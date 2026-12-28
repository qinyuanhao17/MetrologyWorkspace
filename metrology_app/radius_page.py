"""Signed-radius scatter plots using the selections from the Data tab."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QPushButton, QSpinBox, QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from .appearance import configure_resolution_combo, resolution_settings, screen_render_scale
from .array_plot import drawn_axes, wafer_grid_shape
from .data import combined_xy_unit, coordinate_columns, coordinates, number
from .map_selector import MapSelector, wafer_column_control
from .plot import infer_wafer_geometry, set_panel_title
from .radius_graphics import RadiusGrid
from .plotting.axis_range import edit_axis_range
from .wafer_graphics import PAGE_ZOOM_PERCENTAGES, StaticMapView
from .plotting.gpu import watch_viewport
from .settings import get_settings
from .plotting.identity_labels import measurement_caption

RADIUS_PLOTS_PER_PAGE = 120

def signed_radius(x, y):
    """R = sqrt(X² + Y²), mirrored to the negative side when X < 0."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    return np.hypot(x, y) * np.sign(x)


class RadiusPage(QWidget):
    draw_state_changed = pyqtSignal(dict)

    def __init__(self):
        super().__init__(objectName="radiusPage")
        settings = get_settings()
        self.frame = None
        self.selection = {}
        self.identity_labels = {"pad": True, "lot": True}
        self.signature = None
        self.ready = False
        self.has_drawn_once = False
        self.pending_input_refresh = False
        self.drawn_cells = set()
        self.base_size = (800, 600)
        self.plot_sources = []
        self._shape = (1, 1)
        self._export_dirty = True
        self.input_refresh_timer = QTimer(self, interval=120, singleShot=True)
        self.input_refresh_timer.timeout.connect(self.refresh_previous_selection)
        self._center_timer = QTimer(self, interval=0, singleShot=True)
        self._center_timer.timeout.connect(self.center_canvas)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.setSpacing(10)

        header = QVBoxLayout()
        header.setSpacing(8)
        toolbar = QHBoxLayout()
        self.select_button = QPushButton("Select maps")
        self.select_button.setToolTip(
            "Drag to select plots · Ctrl to add / remove · Shift to extend"
        )
        self.select_button.clicked.connect(self.show_selector)
        toolbar.addWidget(self.select_button)
        self.draw_button = QPushButton("Draw selected", objectName="primary")
        self.draw_button.clicked.connect(self.draw_plot)
        self.export_button = QPushButton("Export PNG")
        self.export_button.clicked.connect(self.export_png)
        self.copy_button = QPushButton("Copy PNG")
        self.copy_button.clicked.connect(self.copy_png)
        for control in (self.draw_button, self.export_button, self.copy_button):
            toolbar.addWidget(control)
        self.export_button.setEnabled(False)
        self.copy_button.setEnabled(False)
        header.addLayout(toolbar)
        appearance = QHBoxLayout()
        appearance.setSpacing(8)
        self.zoom = QComboBox(self)
        self.zoom.addItems(["Fit width", *(f"{value}%" for value in PAGE_ZOOM_PERCENTAGES)])
        self.zoom.currentTextChanged.connect(self.resize_canvas)
        self.zoom.setToolTip("Ctrl+wheel scales the entire grid, not the coordinates inside an individual plot.")
        toolbar.insertWidget(toolbar.indexOf(self.copy_button) + 1, QLabel("View", objectName="muted"))
        toolbar.insertWidget(toolbar.indexOf(self.copy_button) + 2, self.zoom)
        toolbar.addWidget(QLabel("Font", objectName="muted"))
        self.font_size = QComboBox()
        self.font_size.addItems(["8", "9", "10", "11", "12", "14", "16"])
        self.font_size.setCurrentText(str(settings.get("font_size", 10)))
        self.font_size.setFixedWidth(58)
        self.font_size.currentTextChanged.connect(self.redraw)
        toolbar.addWidget(self.font_size)
        toolbar.addWidget(QLabel("Resolution", objectName="muted"))
        self.resolution = QComboBox()
        configure_resolution_combo(self.resolution)
        self.resolution.setCurrentIndex(max(0, self.resolution.findText(settings.get("resolution", "High"))))
        self.resolution.currentIndexChanged.connect(self.change_resolution)
        toolbar.addWidget(self.resolution)
        toolbar.addStretch()
        self.x_column, self.y_column = QComboBox(), QComboBox()
        for title, combo in (("X", self.x_column), ("Y", self.y_column)):
            appearance.addWidget(QLabel(title, objectName="muted"))
            combo.setMinimumContentsLength(8)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            appearance.addWidget(combo, 1)
        appearance.addSpacing(12)
        appearance.addWidget(QLabel("Wafers / column", objectName="muted"))
        self.wafers_per_column = wafer_column_control()
        self.wafers_per_column.valueChanged.connect(self._reflow_wafers)
        appearance.addWidget(self.wafers_per_column)
        appearance.addWidget(QLabel("Wafers / page", objectName="muted"))
        self.page_size = QSpinBox()
        self.page_size.setRange(1, 99)
        self.page_size.setValue(int(settings.get("map_page_size", 12)))
        self.page_size.setFixedWidth(58)
        self.page_size.setKeyboardTracking(False)
        self.page_size.setToolTip(
            "Maximum wafers per page. Wide selections use fewer wafers per page to keep each wafer together.")
        self.page_size.valueChanged.connect(self._page_size_changed)
        appearance.addWidget(self.page_size)
        self.page_back = QToolButton(objectName="mapPageArrow")
        self.page_back.setFixedSize(32, 32)
        self.page_back.setAccessibleName("Previous page")
        self.page_back.setArrowType(Qt.ArrowType.LeftArrow)
        self.page_back.clicked.connect(lambda: self.change_page(-1))
        appearance.addWidget(self.page_back)
        self.page_label = QLabel("Page 1 / 1", objectName="hint")
        appearance.addWidget(self.page_label)
        self.page_next = QToolButton(objectName="mapPageArrow")
        self.page_next.setFixedSize(32, 32)
        self.page_next.setAccessibleName("Next page")
        self.page_next.setArrowType(Qt.ArrowType.RightArrow)
        self.page_next.clicked.connect(lambda: self.change_page(1))
        appearance.addWidget(self.page_next)
        self.page_index = 0
        header.addLayout(appearance)
        layout.addLayout(header)

        self.stack = QStackedWidget()
        self.empty = QLabel(objectName="subtitle")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.stack.addWidget(self.empty)
        self._figure = Figure(figsize=(8, 6), dpi=100, facecolor="white")
        self._canvas = None
        self.scroll = StaticMapView()
        self.scroll.point_removal_handler = self.refresh_point_removal
        self.scene = self.scroll.scene()
        self.radius_grid = RadiusGrid()
        self.scene.addItem(self.radius_grid)
        self.canvas_proxy = self.radius_grid
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        watch_viewport(self.scroll, self)
        self.copy_shortcut = QShortcut(QKeySequence.StandardKey.Copy, self)
        self.copy_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.copy_shortcut.activated.connect(self.copy_png)
        self.copy_button.setToolTip("Copy the full plot grid as a PNG. Ctrl+C works while this tab is active.")
        self.stack.addWidget(self.scroll)
        self.selector_panel = QWidget()
        box_layout = QVBoxLayout(self.selector_panel)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_bar = QHBoxLayout()
        box_bar.addStretch()
        self.selector = MapSelector()
        for title, handler in (("All", self.selector.selectAll), ("None", self.selector.clearSelection)):
            control = QPushButton(title, objectName="subtle")
            control.clicked.connect(handler)
            box_bar.addWidget(control)
        box_layout.addLayout(box_bar)
        box_layout.addWidget(self.selector, 1)
        self.stack.addWidget(self.selector_panel)
        layout.addWidget(self.stack, 1)
        self.status = QLabel(objectName="hint")
        self.radius_grid.status_callback = self.status.setText
        layout.addWidget(self.status)
        self.x_column.currentIndexChanged.connect(self.invalidate)
        self.y_column.currentIndexChanged.connect(self.invalidate)
        self.selector.changed.connect(self.selector_changed)

    @property
    def figure(self):
        self._ensure_export()
        return self._figure

    @property
    def canvas(self):
        self._ensure_export()
        if self._canvas is None:
            self._canvas = FigureCanvasQTAgg(self._figure)
            self._canvas.setParent(self)
            self._canvas.hide()
        return self._canvas

    def _ensure_export(self):
        if not self.ready or not self._export_dirty:
            return
        width, height = self.base_size
        scale = screen_render_scale(width, height, resolution_settings(self.resolution)[0])
        self._figure.set_dpi(100*scale)
        self._figure.set_size_inches(width/100, height/100, forward=False)
        if self._canvas is None:
            self._canvas = FigureCanvasQTAgg(self._figure)
            self._canvas.setParent(self)
            self._canvas.hide()
        self._canvas.setFixedSize(round(width*scale), round(height*scale))
        self._figure.clear()
        rows, columns = self._shape
        axes = self._figure.subplots(rows, columns, squeeze=False)
        base = int(self.font_size.currentText())
        for ax in axes.flat[len(self.plot_sources):]:
            ax.set_axis_off()
        for ax, source, panel in zip(axes.flat, self.plot_sources, self.radius_grid.panels):
            if source.get("skip"):
                ax.set_axis_off()
                continue
            if not len(source["value"]):
                ax.text(.5, .5, "No valid samples", ha="center", va="center", transform=ax.transAxes)
                ax.set(xticks=[], yticks=[])
                continue
            ax.scatter(source["radius"], source["value"], s=16, alpha=.78,
                       color=source["color"], edgecolors="white", linewidths=.25)
            ax.axvline(0, color="#707070", linewidth=.7, zorder=0)
            ax.set_xlim(*panel.axis_limits("X"))
            if "Y" in panel.manual_limits:
                ax.set_ylim(*panel.axis_limits("Y"))
            set_panel_title(ax, source["metric"], source["label"].replace("\n", " · "), source["stats"], base)
            ax._identity_classification = source["label"]
            ax._wafer_title_details[0].set_text(
                measurement_caption(source["label"], self.identity_labels, source.get("caption_fields")).replace("\n", " · "))
            ax.set_xlabel(f'Signed radius ({source["unit"]})', fontsize=max(6, base-1))
            ax.set_ylabel(source["metric"], fontsize=max(6, base-1))
            ax.tick_params(direction="out", top=True, right=True, labelsize=max(5, base-2))
            for spine in ax.spines.values():
                spine.set_color("#303030")
        grow = max(0, base-10)
        self._figure.subplots_adjust(left=(60+7*grow)/width, right=1-(30+4*grow)/width,
            top=1-(75+8*grow)/height, bottom=(55+6*grow)/height,
            wspace=.32+.02*grow, hspace=.48+.055*grow)
        self._export_dirty = False

    def draw_state(self):
        """Return the successful radius selection that can be restored later."""
        return {
            "enabled": self.has_drawn_once,
            "cells": tuple(sorted(self.drawn_cells)),
        }

    def restore_draw_state(self, state):
        """Resume automatic drawing from a previously successful selection."""
        if not isinstance(state, dict) or state.get("enabled") is not True:
            return
        try:
            cells = {
                (str(wafer), str(metric))
                for wafer, metric in state.get("cells", ())
            }
        except (TypeError, ValueError):
            return
        cells = self.selector.reconciled_cells(cells)
        if not cells:
            return
        self.has_drawn_once = True
        self.drawn_cells = set(cells)
        self.selector.set_selected_cells(cells, notify=False)
        self.selector.pending_draw = False
        self.invalidate()
        self.draw_state_changed.emit(self.draw_state())
        self.queue_input_refresh()

    @staticmethod
    def populate(combo, entries, selected):
        combo.blockSignals(True)
        combo.clear()
        for text, value in entries:
            combo.addItem(text, value)
        combo.setCurrentIndex(max(0, combo.findData(selected)))
        combo.blockSignals(False)

    def set_input(self, frame, selection):
        cells = selection.get("available_cells")
        signature = (id(frame), tuple(selection["wafers"]), tuple(selection["metrics"]), selection["wafer_column"],
                     tuple((key, tuple(selection["groups"].get(key, ()))) for key in selection["wafers"])
                     if "groups" in selection else None, cells)
        if signature == self.signature:
            if (selection.get('labels') != self.selection.get('labels')
                    or selection.get('caption_fields',{}) != self.selection.get('caption_fields',{})):
                labels = selection.get('labels',{})
                self.selection['labels'] = dict(labels)
                self.selection['caption_fields'] = dict(selection.get('caption_fields',{}))
                self.selector.set_labels(labels)
                for source in self.plot_sources:
                    if not source.get('skip'):
                        source['label'] = labels.get(source.get('wafer'),source['label'])
                        source['caption_fields'] = self.selection.get('caption_fields',{}).get(source.get('wafer'))
                for panel in self.radius_grid.panels:
                    if not panel.source.get('skip'):
                        panel.source['label'] = labels.get(panel.source.get('wafer'),panel.source['label'])
                        panel.source['caption_fields'] = self.selection.get('caption_fields',{}).get(panel.source.get('wafer'))
                    panel.update()
                self._export_dirty = True
            return
        # Only a data change may redraw by itself. Adding or removing wafers or
        # parameters rebuilds the box grid, so the engineer picks the boxes again
        # and presses Draw selected.
        grid_changed = (
            tuple(selection["wafers"]) != tuple(self.selection.get("wafers", ()))
            or tuple(selection["metrics"]) != tuple(self.selection.get("metrics", ()))
            or selection["wafer_column"] != self.selection.get("wafer_column")
            or cells != self.selection.get("available_cells")
        )
        changed_table = self.frame is not frame
        self.signature, self.frame, self.selection = signature, frame, selection.copy()
        if changed_table:
            entries = [(name, name) for name in frame]
            for combo, selected in zip((self.x_column, self.y_column), coordinate_columns(frame.columns)):
                self.populate(combo, entries, selected)
        self.selector.set_array(selection["wafers"], selection["metrics"], selection.get("labels"), cells)
        replay = (self.has_drawn_once and not grid_changed
                  and not self.selector.pending_draw
                  and set(self.selector.selected_cells()) == set(self.drawn_cells))
        self.invalidate(preserve_plot=replay)
        if replay:
            # Auto redraw only replays the last successful draw; a pending box
            # selection waits for the engineer to press Draw selected.
            self.queue_input_refresh()

    def invalidate(self, *_args, preserve_plot=False):
        if not preserve_plot:
            self.ready = False
        self.export_button.setEnabled(False)
        self.copy_button.setEnabled(False)
        self._export_dirty = True
        available = bool(self.selector.rowCount() and self.selector.columnCount())
        if not preserve_plot:
            self.stack.setCurrentWidget(self.selector_panel if available else self.empty)
        rows, columns = len(self.selection.get("wafers", [])), len(self.selection.get("metrics", []))
        count = len(self.selector.selected_cells())
        self.status.setText(
            f"{count} / {rows * columns} selected  ·  {rows} × {columns}"
        )

    def selector_changed(self):
        """A changed box selection waits for the explicit Draw selected click."""
        self.pending_input_refresh = False
        self.input_refresh_timer.stop()
        self.page_index = 0
        self.invalidate()

    def paginate_wafers(self, wafers, metrics=()):
        """One page at a time; a wafer always brings all its metrics along."""
        wafers = list(wafers)
        size = max(1, min(self.page_size.value(), RADIUS_PLOTS_PER_PAGE // max(1, len(metrics))))
        self.page_label.setToolTip(f"Up to {size} wafers per page for this selection.")
        pages = max(1, (len(wafers) + size - 1) // size)
        self.page_index = min(max(0, self.page_index), pages - 1)
        start = self.page_index * size
        return wafers[start:start + size], self.page_index, pages

    def change_page(self, delta):
        self.page_index = max(0, self.page_index + delta)
        if self.selector.selected_cells():
            self.draw_plot()

    def _page_size_changed(self, *_args):
        self.page_index = 0
        if self.has_drawn_once and self.selector.selected_cells():
            self.draw_plot()

    def _update_page_controls(self, index, pages):
        self.page_label.setText(f"Page {index + 1} / {pages}")
        self.page_back.setEnabled(index > 0)
        self.page_next.setEnabled(index < pages - 1)

    def queue_input_refresh(self):
        if not self.selector.selected_cells():
            self.pending_input_refresh = False
            self.input_refresh_timer.stop()
            return
        self.pending_input_refresh = True
        self.input_refresh_timer.start()

    def show_selector(self):
        self.pending_input_refresh = False
        self.input_refresh_timer.stop()
        available = bool(self.selector.rowCount() and self.selector.columnCount())
        if not available:
            self.empty.clear()
        self.stack.setCurrentWidget(self.selector_panel if available else self.empty)

    def _parts(self):
        wafers = self.selection.get("wafers", [])
        if "groups" in self.selection:
            return {key: np.asarray(self.selection["groups"][key], dtype=int) for key in wafers}
        ids = self.frame[self.selection["wafer_column"]].astype(str).str.strip()
        return {key: np.flatnonzero(ids == key) for key in wafers}

    def draw_plot(self):
        self.pending_input_refresh = False
        self.input_refresh_timer.stop()
        try:
            if self.frame is None or self.frame.empty:
                raise ValueError("Load or paste a table in Data first.")
            wafers, metrics = self.selection.get("wafers", []), self.selection.get("metrics", [])
            if not wafers or not metrics:
                raise ValueError("Select at least one measurement set and one parameter in Data.")
            x_name, y_name = self.x_column.currentData(), self.y_column.currentData()
            if x_name == y_name and combined_xy_unit(x_name) is None:
                raise ValueError("Choose different X and Y coordinate columns.")
            cells = self.selector.selected_cells()
            if not cells:
                raise ValueError("Select at least one plot box before drawing.")
            parts, labels = self._parts(), self.selection.get("labels", {})
            # Only the rows and columns that hold a drawn box end up on the
            # canvas, so its size follows the number of drawn plots.
            wafers, metrics = drawn_axes(wafers, metrics, cells)
            wafers, page_index, pages = self.paginate_wafers(wafers, metrics)
            self._update_page_controls(page_index, pages)
            base = int(self.font_size.currentText())
            colors = [f"C{index % 10}" for index in range(len(wafers))]
            unit = "mm" if all("mm" in name.lower() for name in (x_name, y_name)) else "coordinate units"
            drawn = 0
            sources = []
            names = {"".join(character.lower() for character in str(column) if character.isalnum()): column
                     for column in self.frame}
            die_column = next((names[name] for name in
                               ("dieseq", "dieid", "diesequence", "diesequenceno", "seq") if name in names), None)
            for color, wafer in zip(colors, wafers):
                for metric in metrics:
                    if (wafer, metric) not in cells:
                        sources.append({"skip": True})
                        continue
                    drawn += 1
                    part = self.frame.iloc[parts[wafer]]
                    frame = coordinates(part, x_name, y_name).assign(value=number(part[metric]), source_row=parts[wafer])
                    if die_column is not None:
                        frame["die"] = part[die_column].fillna("").astype(str).to_numpy()
                    data = frame.dropna(subset=["x", "y", "value"])
                    radius = signed_radius(data.x.to_numpy(), data.y.to_numpy())
                    if not data.empty:
                        _, standard = infer_wafer_geometry(data[["x", "y"]].to_numpy(), (x_name, y_name))
                        limit = standard / 2 if standard else max(float(np.abs(radius).max()) * 1.05, 1)
                    else:
                        limit = 1
                    stats = f"Min {data.value.min():.5g}   Max {data.value.max():.5g}   Mean {data.value.mean():.5g}"
                    sources.append({"wafer":wafer,"metric": metric, "label": labels.get(wafer, wafer),
                                    "caption_fields": self.selection.get("caption_fields",{}).get(wafer),
                                    "radius": radius, "value": data.value.to_numpy(float),
                                    "source_rows": data.source_row.to_numpy(int),
                                    "die": data["die"].tolist() if "die" in data else [""] * len(data),
                                    "limit": limit, "unit": unit, "color": color, "stats": stats})
            self._page_dimensions = len(wafers), len(metrics)
            self._set_grid_size()
            self.plot_sources = sources
            self._source_baselines = deepcopy(sources)
            self._export_dirty = True
            self.radius_grid.set_result(sources, self._shape, base, self.identity_labels)
            self.ready = True
            self.has_drawn_once = True
            self.drawn_cells = set(cells)
            self.selector.pending_draw = False
            self.draw_state_changed.emit(self.draw_state())
            self.refresh_canvas()
            self.export_button.setEnabled(True)
            self.copy_button.setEnabled(True)
            self.stack.setCurrentWidget(self.scroll)
            self.status.setText(f"{drawn} / {len(sources)} radius plots drawn · "
                                f"Page {page_index + 1} / {pages} · "
                                f"{len(wafers)} wafers × {len(metrics)} parameters.")
        except (ValueError, KeyError) as error:
            self.ready = False
            self.export_button.setEnabled(False)
            self.copy_button.setEnabled(False)
            self.status.setText(str(error))

    def refresh_point_removal(self, panel, removed_rows):
        try:
            index = self.radius_grid.panels.index(panel)
        except ValueError:
            return
        if index >= len(self._source_baselines):
            return
        baseline = self._source_baselines[index]
        if baseline.get("skip"):
            return
        removed = np.asarray(tuple(removed_rows), dtype=int)
        keep = ~np.isin(np.asarray(baseline["source_rows"], dtype=int), removed)
        updated = dict(baseline)
        for key in ("radius", "value", "source_rows"):
            updated[key] = np.asarray(baseline[key])[keep]
        if "die" in baseline:
            updated["die"] = [value for value, visible in zip(baseline["die"], keep) if visible]
        values = updated["value"]
        updated["stats"] = (
            f"Min {values.min():.5g}   Max {values.max():.5g}   Mean {values.mean():.5g}"
            if len(values) else "No valid samples"
        )
        if panel.update_source(updated):
            panel.set_geometry(panel.box, panel.base, panel.identity_labels)
            self.plot_sources[index] = updated
            panel.refresh_point_visibility()
            self._export_dirty = True

    def set_identity_labels(self, options):
        """Caption updates do not rebuild scatter points or alter box choices."""
        if self.identity_labels == options:
            return
        self.identity_labels = dict(options)
        self._export_dirty = True
        if self.ready:
            for panel in self.radius_grid.panels:
                panel.identity_labels = self.identity_labels
                panel.update()

    def refresh_previous_selection(self):
        if not self.pending_input_refresh:
            return
        # A data refresh redraws the radius plots in place: keep the zoom and
        # the scroll offset the engineer was reading.
        zoom = self.zoom.currentText()
        horizontal = self.scroll.horizontalScrollBar().value()
        vertical = self.scroll.verticalScrollBar().value()
        self.draw_plot()
        self.restore_canvas_view(zoom, horizontal, vertical)

    def restore_canvas_view(self, zoom, horizontal, vertical):
        def settle():
            try:
                if self.zoom.currentText() != zoom:
                    self.zoom.setCurrentText(zoom)
                self.scroll.horizontalScrollBar().setValue(
                    min(horizontal, self.scroll.horizontalScrollBar().maximum())
                )
                self.scroll.verticalScrollBar().setValue(
                    min(vertical, self.scroll.verticalScrollBar().maximum())
                )
            except RuntimeError:
                # The page was closed before the deferred pass ran.
                return

        QTimer.singleShot(0, settle)

    def stop(self):
        self.pending_input_refresh = False
        self.input_refresh_timer.stop()
        self._center_timer.stop()

    def _set_grid_size(self):
        self._shape = wafer_grid_shape(*self._page_dimensions, self.wafers_per_column.value())
        rows, columns = self._shape
        self.base_size = columns * 460, rows * 420 + 30

    def _reflow_wafers(self):
        if self.ready:
            self._set_grid_size()
            self.redraw()
            self.refresh_canvas()

    def redraw(self, *_):
        if self.ready:
            base = int(self.font_size.currentText())
            self._export_dirty = True
            self.radius_grid.relayout(self._shape, base, self.identity_labels)
            self._center_timer.start()

    def refresh_canvas(self):
        if not self.ready:
            return
        self.scene.setSceneRect(self.canvas_proxy.boundingRect())
        self.scroll.setSceneRect(self.scene.sceneRect())
        self.resize_canvas()
        # Settle once Qt has processed the canvas resize, so the first frame
        # never shows the squeezed stale transform until a zoom fixes it.
        QTimer.singleShot(0, self.settle_canvas)

    def settle_canvas(self):
        if not self.ready:
            return
        self.scene.setSceneRect(self.canvas_proxy.boundingRect())
        self.scroll.setSceneRect(self.scene.sceneRect())
        if getattr(self, "_canvas_resized", False):
            self._canvas_resized = False
            self.resize_canvas()
        self.scroll.viewport().update()

    def resize_canvas(self, *_):
        if not self.ready:
            return
        width, _height = self.base_size
        text = self.zoom.currentText()
        display_scale = min(1, max(280, self.scroll.viewport().width() - 20) / width) if text == "Fit width" else int(text[:-1]) / 100
        display_scale = max(.01, display_scale)
        self.scroll.resetTransform()
        self.scroll.scale(display_scale, display_scale)
        self._center_timer.start()

    def center_canvas(self):
        """Center the plot array horizontally without changing the visible row."""
        if not self.ready:
            return
        viewport_center = self.scroll.mapToScene(self.scroll.viewport().rect().center())
        canvas_center = self.canvas_proxy.sceneBoundingRect().center()
        self.scroll.centerOn(canvas_center.x(), viewport_center.y())

    def change_resolution(self, *_):
        if not self.ready:
            return
        _render_scale, dpi = resolution_settings(self.resolution)
        self._export_dirty = True
        self.status.setText(f"Resolution: {self.resolution.currentText()} · PNG output {dpi} dpi.")

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.MouseButtonDblClick and self.ready
                and event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            position = self.scroll.mapToScene(event.position().toPoint())
            for panel in self.radius_grid.panels:
                axis = panel.axis_at(panel.mapFromScene(position))
                if axis is not None:
                    limits = edit_axis_range(self, axis, panel.axis_limits(axis))
                    if limits is not None:
                        panel.set_axis_limits(axis, limits)
                        self._export_dirty = True
                    event.accept()
                    return True
        if event.type() == QEvent.Type.Wheel and self.ready:
            delta = event.angleDelta()
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.scroll.zoom_page(event, self.zoom)
                self._center_timer.stop()
                event.accept()
                return True
            else:
                horizontal = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier) or abs(delta.x()) > abs(delta.y())
                bar = self.scroll.horizontalScrollBar() if horizontal else self.scroll.verticalScrollBar()
                amount = delta.x() if abs(delta.x()) > abs(delta.y()) else delta.y()
                if not amount:
                    pixels = event.pixelDelta()
                    amount = pixels.x() if horizontal else pixels.y()
                bar.setValue(bar.value() - round(np.sign(amount) * max(bar.singleStep() * 3, 36)))
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.zoom.currentText() == "Fit width":
            QTimer.singleShot(0, self._resize_fit_width)

    def _resize_fit_width(self):
        if self.zoom.currentText() == "Fit width":
            self.resize_canvas()

    def export_png(self):
        if not self.ready:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export radius plot", "radius_plot.png", "PNG (*.png)")
        if path:
            path = str(Path(path).with_suffix(".png"))
            _render_scale, dpi = resolution_settings(self.resolution)
            self.figure.savefig(path, dpi=dpi, facecolor="white")
            self.status.setText(f"Exported ({dpi} dpi): {path}")

    def copy_png(self):
        if not self.ready:
            return
        _render_scale, dpi = resolution_settings(self.resolution)
        image = QImage.fromData(self.png_bytes(), "PNG")
        QApplication.clipboard().setImage(image)
        self.status.setText(f"Copied radius plot ({dpi} dpi) · {image.width()} × {image.height()} px")

    def png_bytes(self, *, dpi=None):
        """Use the exact current Copy PNG figure and resolution for reports."""
        buffer = BytesIO()
        if dpi is None:
            dpi = resolution_settings(self.resolution)[1]
        else:
            from .appearance import export_dpi, MAX_EXPORT_PIXELS
            dpi = export_dpi(self.figure, dpi, MAX_EXPORT_PIXELS)
        self.figure.savefig(buffer, format="png", dpi=dpi, facecolor="white")
        return buffer.getvalue()
