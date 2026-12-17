"""Qt page for Dynamic cycle tables and per-die 3σ bars."""

from __future__ import annotations

from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PyQt6.QtCore import (
    QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, QRectF, Qt, QTimer, QUrl, pyqtSignal,
)
from PyQt6.QtGui import QDesktopServices, QFont, QFontMetrics, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPushButton,
    QScrollArea, QSplitter, QTableView, QVBoxLayout, QWidget,
)
from pyqtgraph.graphicsItems.LegendItem import ItemSample, LegendItem

from . import dynamic_grr
from .background_task import LatestTask
from .data import die_sequence_column
from .dynamic import (changed_dynamic_parameters, dynamic_pivot,
                      prepare_dynamic_frame, selected_measurement_rows)
from .dynamic_detrend import METHODS, MIN_R_SQUARED, VALIDATION_HELP, detrend
from .plotting import InteractivePlotWidget
from .settings import get_settings
from .sheet import clipboard_rows
from .table_clipboard import ClipboardRangeOutline, copy_selection, selection_bounds
from .table_selection import RangeSelectionTableView


PLOT_WIDTH = 420
PLOT_HEIGHT = 270
PLOT_SPACING = 14
GRR_LABEL_GAP = 5
PLOT_COLUMNS = 3
GRR_COLOURS = {
    "dark": ("#4ade80", "#fbbf24", "#60a5fa", "#c4b5fd", "#f87171", "#f9a8d4"),
    "light": ("#166534", "#92400e", "#1d4ed8", "#6b21a8", "#b91c1c", "#9d174d"),
}
SERIES_COLOURS = (
    "#0072B2",
    "#D55E00",
    "#009E73",
    "#CC79A7",
    "#000000",
)


class CompactBarLegendSample(ItemSample):
    """Small colour swatch for the combined Dynamic chart legend."""

    SIZE = 10

    def __init__(self, item):
        super().__init__(item)
        self.setFixedWidth(self.SIZE)
        self.setFixedHeight(self.SIZE)

    def boundingRect(self):
        return QRectF(0, 0, self.SIZE, self.SIZE)

    def paint(self, painter, *_args):
        painter.setPen(pg.mkPen(self.item.opts["pen"]))
        painter.setBrush(pg.mkBrush(self.item.opts["brush"]))
        painter.drawRect(QRectF(1, 1, self.SIZE - 2, self.SIZE - 2))


class DynamicPivotModel(QAbstractTableModel):
    """Cycle × Die pivot whose measurement cells edit the shared Data sheet.

    The Cycle / Die labels and the derived ``3 Sigma`` row stay read-only; only
    the numbered cells are editable, which is how an engineer drops an outlier
    before the repeatability statistics are recomputed.
    """

    @property
    def uniform_selection_flags(self):
        return (type(self).flags is DynamicPivotModel.flags
                and type(self).headerData is DynamicPivotModel.headerData)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.frame = pd.DataFrame()
        self.cell_sources = {}
        self.edit_callback = None
        self.raw_columns = set()
        self.detrended = False

    def set_detrend_columns(self, fits):
        self.detrended = bool(fits)
        raw = {die for die, fit in fits.items() if not fit.valid}
        if self.raw_columns != raw:
            self.raw_columns = raw
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, self.columnCount() - 1)

    def set_frame(self, frame, cell_sources=None, edit_callback=None):
        self.beginResetModel()
        self.frame = frame.copy()
        self.cell_sources = dict(cell_sources or {})
        self.edit_callback = edit_callback
        self.endResetModel()

    def update_values(self, frame):
        """Keep the editor and its selection alive for a same-shape update."""
        old = self.frame
        self.frame = frame.copy()
        # ResizeToContents measures the whole table on each signal.
        if not old.equals(frame):
            self.dataChanged.emit(self.index(0, 0), self.index(len(frame) - 1, len(frame.columns) - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame.columns)

    @staticmethod
    def display_text(value):
        if pd.isna(value):
            return ""
        return f"{float(value):.8g}" if isinstance(value, (float, np.floating)) else str(value)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.display_text(self.frame.iat[index.row(), index.column()])
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignCenter
        if self.frame.index[index.row()] == "3 Sigma":
            if role == Qt.ItemDataRole.FontRole:
                font = QFont()
                font.setBold(True)
                return font
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            column = self.frame.columns[section]
            if isinstance(column, tuple) and len(column) >= 2:
                return f"{column[0]}\nDie {column[1]}"
            return f"Die {column} (Raw)" if column in self.raw_columns else f"Die {column}"
        return str(self.frame.index[section])

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and (index.row(), index.column()) in self.cell_sources:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole:
            return False
        return self.edit({(index.row(), index.column()): str(value)})

    def edit(self, changes):
        """Send edited cells to the Data sheet and show them straight away."""
        if self.edit_callback is None:
            return False
        targets = {}
        for (row, column), value in changes.items():
            source = self.cell_sources.get((row, column))
            if source is not None:
                targets[(row, column)] = (source, str(value))
        if not targets:
            return False
        self.edit_callback({source: value for source, value in targets.values()})
        # A raw edit needs the entire trend recalculated before it can be displayed.
        if not self.detrended:
            self._show_edits({cell: value for cell, (_source, value) in targets.items()})
        return True

    def _show_edits(self, changes):
        """Paint the edited cells and recompute the derived row immediately."""
        edited_columns = set()
        for (row, column), value in changes.items():
            if not 0 <= row < len(self.frame) or not 0 <= column < len(self.frame.columns):
                continue
            if row == len(self.frame) - 1:
                continue
            try:
                numeric = float(value) if str(value).strip() else np.nan
            except ValueError:
                self.frame.iat[row, column] = value
            else:
                self.frame.iat[row, column] = numeric
            edited_columns.add(column)
        if not edited_columns:
            return
        for column in edited_columns:
            values = pd.to_numeric(self.frame.iloc[:-1, column], errors="coerce")
            self.frame.iat[-1, column] = values.std(ddof=1) * 3.0
            self.dataChanged.emit(
                self.index(0, column), self.index(len(self.frame) - 1, column),
            )


class DynamicPivotView(RangeSelectionTableView):
    """Pivot grid with the same clipboard and undo keys as the Data sheet."""

    def __init__(self, model, history=None):
        super().__init__()
        self.setModel(model)
        self.history = history
        self.setAlternatingRowColors(True)
        self.setSelectionMode(self.SelectionMode.ContiguousSelection)
        self.setHorizontalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.setWordWrap(False)
        self.verticalHeader().setDefaultSectionSize(28)
        self.clipboard_outline = ClipboardRangeOutline(self)
        model.modelReset.connect(self.clipboard_outline.clear)
        model.dataChanged.connect(self.clipboard_outline.clear)
        if history is not None:
            history.changed.connect(self.clipboard_outline.clear)

    def sizeHintForColumn(self, column):
        # Measure these plain-text cells in one pass instead of querying every
        # delegate role on every refresh. The summary row uses bold text.
        model = self.model()
        if not 0 <= column < model.columnCount():
            return -1
        normal = self.fontMetrics()
        font = self.font()
        font.setBold(True)
        bold = QFontMetrics(font)
        width = max(((bold if row == "3 Sigma" else normal).horizontalAdvance(model.display_text(value))
                     for row, value in model.frame.iloc[:, column].items()), default=0)
        return width + 22  # Item padding, focus margins and grid line.

    def undo_stack(self):
        """The Data sheet's history, so one Ctrl+Z undoes one edit anywhere."""
        return getattr(self.history, "undo", None)

    def paste(self):
        matrix = clipboard_rows(QApplication.clipboard().text())
        index = self.currentIndex()
        if not matrix or not index.isValid():
            return
        changes = {
            (index.row() + row, index.column() + column): value
            for row, line in enumerate(matrix)
            for column, value in enumerate(line)
        }
        if self.model().edit(changes):
            # Only actual editable cells are marked; a derived row must not
            # appear to have accepted clipboard input.
            cells = [cell for cell in changes if cell in self.model().cell_sources]
            self.clipboard_outline.clear()
            self.selectionModel().select(
                QItemSelection(self.model().index(min(r for r, _ in cells), min(c for _, c in cells)),
                               self.model().index(max(r for r, _ in cells), max(c for _, c in cells))),
                QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def copy(self):
        return copy_selection(self)

    def cut(self):
        bounds = selection_bounds(self)
        if bounds is None:
            return False
        top, left, bottom, right = bounds
        cells = [(row, column) for row in range(top, bottom + 1) for column in range(left, right + 1)]
        model = self.model()
        if (self.history is None or any(cell not in model.cell_sources for cell in cells)
                or not copy_selection(self, cell_text=lambda row, column:
                                      self.history.cells.get(model.cell_sources[(row, column)], ""))):
            return False
        if self.model().edit({cell: "" for cell in cells}):
            self.clipboard_outline.show_range(bounds, "copy")
            return True
        return False

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste()
        elif event.matches(QKeySequence.StandardKey.Copy):
            self.copy()
        elif event.matches(QKeySequence.StandardKey.Cut):
            self.cut()
        elif event.key() == Qt.Key.Key_Escape:
            self.clipboard_outline.clear()
            super().keyPressEvent(event)
        elif event.matches(QKeySequence.StandardKey.Undo):
            stack = self.undo_stack()
            if stack is not None:
                stack.undo()
        elif event.matches(QKeySequence.StandardKey.Redo):
            stack = self.undo_stack()
            if stack is not None:
                stack.redo()
        elif event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            indexes = self.selectedIndexes()
            if not indexes and self.currentIndex().isValid():
                indexes = [self.currentIndex()]
            self.model().edit({
                (index.row(), index.column()): ""
                for index in indexes
            })
        else:
            super().keyPressEvent(event)


class DynamicPage(QWidget):
    grr_activated = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent, objectName="dynamicPage")
        self.frame = pd.DataFrame()
        self.baseline = pd.DataFrame()
        self.selection = {}
        self.data_model = None
        self.current_cells = {}
        self.parameter_models = {}
        self.parameter_tables = {}
        self.parameter_sections = []
        self._raw_pivots = {}
        self._fit_cache = {}
        self._summary_views = {}
        self._method_labels = {}
        self.detrend_method = "raw"
        self.show_raw_bars = True
        self.detrend_r_squared = MIN_R_SQUARED
        self.detrend_results = {}
        self.detrend_models = {}
        self.plots = []
        self.bar_items = []
        self.comparison_legend = None
        self.plot = None
        self.pivot_model = None
        self.table = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.setSpacing(10)

        controls = QHBoxLayout()
        self.load_grr_button = QPushButton("Load GRR", objectName="loadGrr")
        self.load_grr_button.clicked.connect(self._load_grr)
        controls.addWidget(self.load_grr_button)
        self.grr_status = QLabel(objectName="subtitle")
        self.grr_status.setTextFormat(Qt.TextFormat.PlainText)
        controls.addWidget(self.grr_status, 1)
        layout.addLayout(controls)

        self._saved_grr_report = None
        self._grr_saved_inputs = None
        self._grr_report = None
        self._grr_preview_directory = None
        self._grr_preview_path = None
        self._grr_display_path = None
        self.grr_report_controls = QWidget()
        report_row = QHBoxLayout(self.grr_report_controls)
        report_row.setContentsMargins(0, 0, 0, 0)
        self.grr_report_label = QLabel(objectName="subtitle")
        report_row.addWidget(self.grr_report_label)
        self.grr_report_path = QLineEdit()
        self.grr_report_path.setReadOnly(True)
        self.grr_report_path.setAccessibleName("Saved GRR Excel path")
        report_row.addWidget(self.grr_report_path, 1)
        self.open_grr_file_button = QPushButton("Open file", objectName="link")
        self.open_grr_file_button.clicked.connect(lambda: self._open_grr_report())
        report_row.addWidget(self.open_grr_file_button)
        self.open_grr_folder_button = QPushButton("Open folder", objectName="link")
        self.open_grr_folder_button.clicked.connect(lambda: self._open_grr_report(folder=True))
        report_row.addWidget(self.open_grr_folder_button)
        layout.addWidget(self.grr_report_controls)
        self.grr_report_controls.hide()

        self._grr_requested = False
        self._grr_axes = ((), ())
        self._grr_labels = {}
        self._grr_messages = {}
        self._grr_alignment_timer = QTimer(self, interval=0, singleShot=True)
        self._grr_alignment_timer.timeout.connect(self._layout_grr_results)
        self._grr_grades = {}
        self._grr_job = None
        self._grr_timer = QTimer(self, interval=200, singleShot=True)
        self._grr_timer.timeout.connect(self._start_grr)
        self._grr_task = LatestTask(
            lambda job, _cancelled: dynamic_grr.evaluate(job), self._accept_grr, self._fail_grr, self,
        )
        self._grr_template_task = LatestTask(
            lambda source, _cancelled: dynamic_grr.load_template(source),
            self._accept_grr_template, self._fail_grr_template, self,
        )
        self._grr_template_task.changed.connect(
            lambda: self.load_grr_button.setEnabled(not self._grr_template_task.busy),
        )

        self.message = QLabel(objectName="subtitle")
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        layout.addWidget(self.message, 1)

        self.content = QFrame(objectName="panel")
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(12, 12, 12, 12)
        content_layout.setSpacing(12)
        dark = get_settings().get("theme") == "dark"
        self._plot_background = "#17121d" if dark else "#f8f7fa"
        self._plot_foreground = "#cfc4d5" if dark else "#5f5965"
        self._die_source_rows = {}
        self._die_source_rows = {}

        self.results_splitter = QSplitter(Qt.Orientation.Vertical)
        self.results_splitter.setObjectName("dynamicResultsSplitter")
        self.results_splitter.setChildrenCollapsible(False)

        self.table_scroll = QScrollArea(objectName="dynamicTableScroll")
        self.table_scroll.setWidgetResizable(True)
        self.table_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.table_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.table_host = QWidget(objectName="dynamicTableHost")
        self.table_layout = QVBoxLayout(self.table_host)
        self.table_layout.setContentsMargins(0, 0, 0, 0)
        self.table_layout.setSpacing(PLOT_SPACING)
        self.table_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.table_scroll.setWidget(self.table_host)

        self.plot_scroll = QScrollArea(objectName="dynamicPlotScroll")
        self.plot_scroll.setWidgetResizable(False)
        self.plot_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.plot_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.plot_host = QWidget(objectName="dynamicPlotHost")
        self.plot_layout = QGridLayout(self.plot_host)
        self.plot_layout.setContentsMargins(0, 0, 0, 0)
        self.plot_layout.setHorizontalSpacing(PLOT_SPACING)
        self.plot_layout.setVerticalSpacing(PLOT_SPACING)
        self.plot_scroll.setWidget(self.plot_host)

        self.results_splitter.addWidget(self.table_scroll)
        self.results_splitter.addWidget(self.plot_scroll)
        self.results_splitter.setStretchFactor(0, 1)
        self.results_splitter.setStretchFactor(1, 1)
        self.results_splitter.setSizes([1, 1])
        content_layout.addWidget(self.results_splitter, 1)
        layout.addWidget(self.content, 1)
        self.content.hide()

    def set_input(self, frame, selection):
        changed = changed_dynamic_parameters(self.frame, frame, self.selection, selection)
        columns_changed = not self.frame.columns.equals(frame.columns)
        if not self.isVisible() and (changed is None or changed):
            self._cancel_grr()
        self.frame = pd.DataFrame(frame).copy()
        self.selection = dict(selection)
        if (changed is not None and self.parameter_models
                and self._update_parameters(changed, columns_changed)):
            self._refresh_grr()
            return
        self.refresh()

    @property
    def raw_pivots(self):
        return self._raw_pivots

    def _update_parameters(self, changed, columns_changed=False):
        """Recalculate only edited parameters; retain all widgets and zooms."""
        if not changed:
            return True
        try:
            selected = self._selected_rows()
            die_column = self.selection.get("die_column") or die_sequence_column(selected.columns)
            prepared = prepare_dynamic_frame(selected, die_column=die_column)
            pivots = {parameter: dynamic_pivot(prepared, parameter, die_column=die_column) for parameter in changed}
        except ValueError:
            return False
        if any(not pivot.index.equals(self.parameter_models[parameter].frame.index)
               or not pivot.columns.equals(self.parameter_models[parameter].frame.columns)
               for parameter, pivot in pivots.items()):
            return False
        for parameter, pivot in pivots.items():
            pivot = self._display_pivot(parameter, pivot)
            model = self.parameter_models[parameter]
            if columns_changed:
                model.cell_sources = self._pivot_cell_sources(
                    prepared, selected.index, pivot, self.frame.columns.get_loc(parameter), die_column)
            model.update_values(pivot)
            model.set_detrend_columns(self.detrend_results.get(parameter, {}))
            if parameter in self.detrend_models:
                self.detrend_models[parameter].update_values(self._detrend_summary(parameter))
        self.refresh_bars(pivots)
        return True

    def refresh_bars(self, changed=None):
        parameters = list(self.parameter_models)
        comparison = len(parameters) > 1
        dies = list(dict.fromkeys(die for model in self.parameter_models.values()
                                  for die in model.frame.columns))
        for index, parameter in enumerate(parameters):
            if changed is not None and parameter not in changed:
                continue
            pivot = self.parameter_models[parameter].frame
            bars = self.bar_items[index + (len(parameters) if comparison else 0)]
            self._update_bars(bars, parameter, pivot, pivot.columns)
            if comparison:
                offset = (index - (len(parameters) - 1) / 2.0) * (.78 / len(parameters))
                self._update_bars(self.bar_items[index], parameter, pivot, dies, offset)
        self._update_sigma_labels()

    def _update_sigma_labels(self):
        if self.detrend_method == "raw":
            return
        for plot in self.plots:
            mixed = any(getattr(item, "has_raw_bars", False) for item in plot.getPlotItem().items)
            label = "Detrended 3 Sigma"
            if mixed:
                label = "3 Sigma (faded = raw)" if self.show_raw_bars else "3 Sigma (includes raw)"
            plot.setLabel("left", label)

    def _display_pivot(self, parameter, pivot):
        """Use the same full-cycle correction for the grid, bars and GRR inputs."""
        if self._raw_pivots.get(parameter) is not pivot:
            self._fit_cache.pop(parameter, None)
            self._raw_pivots[parameter] = pivot
        if self.detrend_method == "raw":
            return pivot
        pivot = pivot.copy()
        fits = detrend(pivot.iloc[:-1], self.detrend_method, min_r_squared=self.detrend_r_squared,
                       fit_cache=self._fit_cache.setdefault(parameter, {}))
        self.detrend_results[parameter] = fits
        for die, fit in fits.items():
            if fit.valid:
                pivot[die] = np.append(fit.corrected, fit.sigma)
        return pivot

    def _detrend_summary(self, parameter):
        return pd.DataFrame({
            die: [fit.raw_sigma, fit.sigma, fit.amplitude, fit.r_squared, fit.status,
                  ", ".join(f"{name}={value:.6g}" for name, value in fit.parameters.items())]
            for die, fit in self.detrend_results[parameter].items()
        }, index=["Raw 3 Sigma", "Detrended 3 Sigma", "Trend amplitude", "Fit R²", "Validation", "Fit parameters"])

    def _update_bars(self, bars, parameter, pivot, dies, offset=0):
        sigma = pivot.loc["3 Sigma"].reindex(dies).to_numpy(float)
        brushes = None
        if self.detrend_method != "raw":
            fits = self.detrend_results[parameter]
            fallback = np.array([not fits[die].valid for die in dies]) & np.isfinite(sigma)
            bars.has_raw_bars = fallback.any()
            if self.show_raw_bars and bars.has_raw_bars:
                colour = bars.opts["brush"].color()
                colour.setAlphaF(.35)
                faded = pg.mkBrush(colour)
                brushes = [faded if missing else bars.opts["brush"]
                           for missing, value in zip(fallback, sigma) if np.isfinite(value)]
        finite = np.isfinite(sigma)
        x = np.arange(1, len(dies) + 1, dtype=float) + offset
        bars.setOpts(x=x[finite], height=sigma[finite], brushes=brushes)
        bars._selection_rows = [self._die_source_rows.get(str(die), []) for die, valid in zip(dies, finite) if valid]

    def set_data_model(self, model):
        """Edit the loaded table through the Data sheet's own undo history."""
        self.data_model = model

    def set_baseline(self, frame):
        """Remember the loaded values so Restore can return the table to them."""
        self.baseline = pd.DataFrame(frame).copy()

    def restore_parameter(self, parameter):
        """Put one parameter's cells back to the values it was loaded with."""
        if self.data_model is None or parameter not in self.frame.columns:
            return False
        if parameter not in self.baseline.columns:
            return False
        column = self.frame.columns.get_loc(parameter)

        def text(value):
            return "" if pd.isna(value) else str(value)

        changes = {}
        for row in range(min(len(self.frame), len(self.baseline))):
            original = self.baseline.iloc[row][parameter]
            if text(self.frame.iloc[row][parameter]) != text(original):
                changes[(row + 1, column)] = text(original)
        if not changes:
            return False
        self.data_model.edit(changes)
        return True

    def _edit_pivot_cells(self, changes):
        """Route pivot edits to the shared Data sheet as one undoable step."""
        if self.data_model is None:
            return
        self.data_model.edit({
            cell: str(value) for cell, value in changes.items()
        })

    def _selected_rows(self):
        return selected_measurement_rows(self.frame, self.selection)

    def _pivot_cell_sources(self, prepared, source_rows, pivot, column, die_column):
        """Map each editable pivot cell to its Data sheet cell."""
        positions = {
            (cycle, die): row
            for row, (cycle, die) in zip(
                source_rows, zip(prepared["Cycle"], prepared[die_column])
            )
        }
        return {
            (row, pivot_column): (
                positions[(pivot.index[row], pivot.columns[pivot_column])] + 1,
                column,
            )
            for row in range(max(0, len(pivot) - 1))
            for pivot_column in range(len(pivot.columns))
            if (pivot.index[row], pivot.columns[pivot_column]) in positions
        }

    def refresh(self, *_args):
        table_scroll = self.table_scroll.verticalScrollBar().value()
        plot_scroll = (
            self.plot_scroll.verticalScrollBar().value(),
            self.plot_scroll.horizontalScrollBar().value(),
        )
        self.current_cells = {
            parameter: (table.currentIndex().row(), table.currentIndex().column())
            for parameter, table in self.parameter_tables.items()
            if table.currentIndex().isValid()
        }
        self._clear_results()
        parameters = list(self.selection.get("metrics", ()))
        if not parameters:
            self.content.hide()
            self.message.clear()
            self.message.show()
            self._refresh_grr()
            return
        try:
            rows = self._selected_rows()
            die_column = self.selection.get("die_column") or die_sequence_column(rows.columns)
            prepared = prepare_dynamic_frame(rows, die_column=die_column)
            source_rows = list(rows.index)
            pivots = {
                parameter: dynamic_pivot(prepared, parameter, die_column=die_column)
                for parameter in parameters
            }
        except ValueError as error:
            self.content.hide()
            self.message.setText(str(error))
            self.message.show()
            self._refresh_grr()
            return

        # Every parameter keeps the same axes, including wholly missing rows and columns.
        first = pivots[parameters[0]]
        self._grr_axes = (
            first.index[:-1][:dynamic_grr.CYCLE_COUNT].tolist(),
            first.columns[:dynamic_grr.DIE_COUNT].tolist(),
        )
        dies = prepared[die_column]
        self._die_source_rows = {}
        for die, row in zip(dies, source_rows):
            self._die_source_rows.setdefault(str(die), []).append(int(row))
        for parameter, pivot in pivots.items():
            pivots[parameter] = self._display_pivot(parameter, pivot)
        if len(parameters) > 1:
            self._add_comparison_plot(parameters, pivots)
        for index, parameter in enumerate(parameters):
            self._add_parameter_section(
                parameter,
                pivots[parameter],
                self._pivot_cell_sources(
                    prepared, source_rows, pivots[parameter],
                    self.frame.columns.get_loc(parameter), die_column,
                ),
            )
            self._add_parameter_plot(
                parameter, pivots[parameter],
                SERIES_COLOURS[index % len(SERIES_COLOURS)],
            )
        self._update_sigma_labels()
        self._refresh_grr()
        self.plot = self.plots[0]
        self.pivot_model = self.parameter_models[parameters[0]]
        self.table = self.parameter_tables[parameters[0]]
        # Keep both panes where the engineer left them: deleting an outlier must
        # not scroll the table back to the top.
        self.table_scroll.verticalScrollBar().setValue(table_scroll)
        self.plot_scroll.verticalScrollBar().setValue(plot_scroll[0])
        self.plot_scroll.horizontalScrollBar().setValue(plot_scroll[1])
        self.message.hide()
        self.content.show()

    def _clear_results(self):
        self.bar_items = []
        self.comparison_legend = None
        self.plot = None
        self.pivot_model = None
        self.table = None
        while self.table_layout.count():
            item = self.table_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.close()
                widget.deleteLater()
        while self.plot_layout.count():
            item = self.plot_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.close()
                widget.deleteLater()
        self.parameter_models = {}
        self.parameter_tables = {}
        self.parameter_sections = []
        self.detrend_results = {}
        self.detrend_models = {}
        self.plots = []
        self._raw_pivots.clear()
        self._fit_cache.clear()
        self._summary_views.clear()
        self._method_labels.clear()
        self._grr_labels.clear()
        self._grr_axes = ((), ())

    def _new_plot(self, title):
        plot = InteractivePlotWidget(
            background=self._plot_background, frame_tick_length=3
        )
        plot.point_selection.set_data(getattr(self, "data_point_edits", None), ("Dynamic",))
        plot.setFixedSize(PLOT_WIDTH, PLOT_HEIGHT)
        plot.setLabel("bottom", self.selection.get("die_column") or die_sequence_column(self.frame.columns) or "Die Seq")
        plot.setLabel("left", "3 Sigma (nm)" if self.detrend_method == "raw" else "Detrended 3 Sigma")
        plot.setToolTip(
            "Ctrl+scroll to zoom · Left-drag to select · Ctrl+left-drag to zoom · Ordinary scrolling moves the page"
        )
        plot.getAxis("left").enableAutoSIPrefix(False)
        frame_pen = pg.mkPen(self._plot_foreground)
        plot.getPlotItem().getViewBox().setBorder(None)
        for axis_name in ("top", "right", "bottom", "left"):
            axis = plot.getAxis(axis_name)
            axis.setPen(frame_pen)
            axis.setTextPen(frame_pen)
        plot.showGrid(x=True, y=True, alpha=0.18)
        if title:
            plot.setTitle(title)
            accessible_title = str(title)
        else:
            plot.setTitle(None)
            accessible_title = "selected parameters"
        plot.setAccessibleName(f"Dynamic 3 Sigma — {accessible_title}")
        row, column = divmod(len(self.plots), PLOT_COLUMNS)
        card = QWidget()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GRR_LABEL_GAP)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(plot)
        self.plot_layout.addWidget(card, row, column)
        self.plots.append(plot)
        return plot

    def _add_parameter_section(self, parameter, pivot, cell_sources=None):
        section = QFrame(objectName="dynamicParameterSection")
        section.setProperty("parameter", parameter)
        section.setAccessibleName(f"Dynamic results — {parameter}")
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(10, 10, 10, 10)
        section_layout.setSpacing(10)

        heading = QHBoxLayout()
        heading.addWidget(QLabel(str(parameter), objectName="sectionTitle"))
        self._method_labels[parameter] = QLabel()
        heading.addWidget(self._method_labels[parameter])
        heading.addStretch()
        section_layout.addLayout(heading)

        model = DynamicPivotModel(section)
        model.set_frame(pivot, cell_sources, self._edit_pivot_cells)
        model.set_detrend_columns(self.detrend_results.get(parameter, {}))
        table = DynamicPivotView(model, self.data_model)
        table.setObjectName("dynamicParameterTable")
        table.setAccessibleName(f"Dynamic pivot — {parameter}")
        table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        table.horizontalHeader().setMinimumHeight(42)
        table.setFixedHeight(42 + len(pivot) * 28 + 22)
        cell = self.current_cells.get(parameter)
        if cell is not None and 0 <= cell[0] < len(pivot) and 0 <= cell[1] < len(pivot.columns):
            table.setCurrentIndex(model.index(*cell))
            table.selectionModel().select(
                model.index(*cell),
                table.selectionModel().SelectionFlag.Select,
            )
        section_layout.addWidget(table)

        self._update_summary(parameter, section)
        self.parameter_models[parameter] = model
        self.parameter_tables[parameter] = table
        self.parameter_sections.append(section)
        self.table_layout.addWidget(section)

    def _update_summary(self, parameter, section):
        active = self.detrend_method != "raw"
        label = self._method_labels[parameter]
        label.setVisible(active)
        view = self._summary_views.get(parameter)
        if not active:
            if view is not None:
                view.hide()
            self.detrend_models.pop(parameter, None)
            return
        label.setText(f"{METHODS[self.detrend_method]} · Edits change raw data")
        summary = self._detrend_summary(parameter)
        if view is None:
            model = DynamicPivotModel(section)
            model.set_frame(summary)
            view = DynamicPivotView(model)
            view.setAccessibleName(f"Detrend results — {parameter}")
            view.setToolTip(VALIDATION_HELP)
            view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            view.setFixedHeight(view.horizontalHeader().sizeHint().height() + len(summary) * 28 + 22)
            section.layout().addWidget(view)
            self._summary_views[parameter] = view
        else:
            view.model().update_values(summary)
            view.show()
        self.detrend_models[parameter] = view.model()

    def apply_detrend(self, method, threshold):
        previous = self.detrend_method
        self.detrend_method = method
        self.detrend_r_squared = threshold
        if previous == method and method in ("raw", "drift", "mean_drift"):
            return
        self.detrend_results = {}
        for parameter, section in zip(self.parameter_models, self.parameter_sections):
            pivot = self._display_pivot(parameter, self._raw_pivots[parameter])
            model = self.parameter_models[parameter]
            model.update_values(pivot)
            model.set_detrend_columns(self.detrend_results.get(parameter, {}))
            self._update_summary(parameter, section)
        if (previous == "raw") != (method == "raw"):
            for plot, (parameter, pivot) in zip(self.plots[-len(self.parameter_models):], self._raw_pivots.items()):
                plot.setTitle(self._parameter_title(parameter, pivot))
                if method == "raw":
                    plot.setLabel("left", "3 Sigma (nm)")
            if method == "raw" and len(self.parameter_models) > 1:
                self.plots[0].setLabel("left", "3 Sigma (nm)")
        self.refresh_bars()
        self._refresh_grr()

    @staticmethod
    def _set_die_ticks(plot, dies):
        count = len(dies)
        step = max(1, (count + 12) // 13)
        plot.getAxis("bottom").setTicks([[
            (float(i + 1), str(dies[i])) for i in range(0, count, step)
        ]])
        center = (count + 1) / 2
        half_span = max(count, 13) / 2
        plot.setXRange(center - half_span, center + half_span, padding=0)

    def _add_comparison_plot(self, parameters, pivots):
        plot = self._new_plot(None)
        plot_item = plot.getPlotItem()
        plot_item.layout.removeItem(plot_item.titleLabel)
        legend = LegendItem(
            offset=None,
            horSpacing=4,
            verSpacing=0,
            pen=None,
            brush=None,
            frame=False,
            labelTextColor=self._plot_foreground,
            labelTextSize="8pt",
            colCount=len(parameters),
            sampleType=CompactBarLegendSample,
        )
        plot_item.layout.addItem(
            legend, 0, 1, alignment=Qt.AlignmentFlag.AlignCenter
        )
        plot_item.layout.setRowFixedHeight(0, 22)
        self.comparison_legend = legend
        dies = list(dict.fromkeys(
            die for parameter in parameters for die in pivots[parameter].columns
        ))
        self._set_die_ticks(plot, dies)
        group_width = 0.78
        bar_width = group_width / len(parameters)
        for index, parameter in enumerate(parameters):
            colour = SERIES_COLOURS[index % len(SERIES_COLOURS)]
            offset = (index - (len(parameters) - 1) / 2.0) * bar_width
            bars = pg.BarGraphItem(
                x=[], height=[],
                width=bar_width * 0.86, brush=pg.mkBrush(colour),
                pen=pg.mkPen(colour, width=1),
            )
            self._update_bars(bars, parameter, pivots[parameter], dies, offset)
            plot.addItem(bars)
            legend.addItem(bars, parameter)
            self.bar_items.append(bars)

    def _parameter_title(self, parameter, pivot):
        units = " (nm)" if self.detrend_method == "raw" else ""
        return f"{max(0, len(pivot.index) - 1)} Cycles Dynamic of {parameter}{units}"

    def _add_parameter_plot(self, parameter, pivot, colour):
        plot = self._new_plot(self._parameter_title(parameter, pivot))
        dies = list(pivot.columns)
        self._set_die_ticks(plot, dies)
        bars = pg.BarGraphItem(
            x=[], height=[], width=0.72,
            brush=pg.mkBrush(colour), pen=pg.mkPen(colour, width=1),
        )
        self._update_bars(bars, parameter, pivot, dies)
        plot.addItem(bars)
        self.bar_items.append(bars)
        label = QLabel(objectName="dynamicGrrResult")
        label.setProperty("parameter", parameter)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        label.setFixedWidth(PLOT_WIDTH)
        label.hide()
        plot.parentWidget().layout().addWidget(label)
        plot.getAxis("bottom").geometryChanged.connect(self._grr_alignment_timer.start)
        self._grr_labels[parameter] = label

    @staticmethod
    def _align_grr_label(plot, label):
        axis = plot.getAxis("bottom")
        center = plot.mapFromScene(axis.label.sceneBoundingRect().center())
        center_x = label.mapFromGlobal(plot.viewport().mapToGlobal(center)).x()
        offset = 2 * center_x - label.width()
        left, right = max(0, offset), max(0, -offset)
        margins = label.contentsMargins()
        if (margins.left(), margins.right()) != (left, right):
            label.setContentsMargins(left, 0, right, 0)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_grr(activate=True)

    def set_grr_report_path(self, path):
        self._saved_grr_report = Path(path) if path is not None else None
        self._grr_saved_inputs = self._grr_measurements() if path is not None else None
        self._refresh_grr_report_path()
        if self.isVisible() and not dynamic_grr.cached_template_path().is_file():
            self._refresh_grr()

    def _refresh_grr_report_path(self):
        report = None
        if self._grr_saved_inputs is not None and self._saved_grr_report.is_file():
            if self._grr_measurements() == self._grr_saved_inputs:
                report = self._saved_grr_report
        if report is None and self._grr_report is not None:
            try:
                if self._grr_preview_path is None or not self._grr_preview_path.is_file():
                    if self._grr_preview_directory is None:
                        self._grr_preview_directory = TemporaryDirectory(
                            prefix="metrology-grr-preview-", ignore_cleanup_errors=True,
                        )
                    with NamedTemporaryFile(dir=self._grr_preview_directory.name, prefix="GRR_",
                                            suffix=".xlsx", delete=False) as preview:
                        preview.write(self._grr_report.content)
                    self._grr_preview_path = Path(preview.name)
                report = self._grr_preview_path
            except OSError as error:
                self.grr_status.setText(f"Could not write temporary GRR Excel: {error}")
        self._grr_display_path = report
        text = str(report) if report is not None else ""
        self.grr_report_label.setText(
            "GRR Excel (saved)" if report == self._saved_grr_report else "GRR Excel (temporary)"
        )
        self.grr_report_path.setText(text)
        self.grr_report_path.setToolTip(text)
        self.grr_report_controls.setVisible(bool(text))

    def _open_grr_report(self, *, folder=False):
        self._refresh_grr_report_path()
        report = self._grr_display_path
        if report is None:
            self.grr_status.setText("The GRR Excel report could not be found.")
            return
        target = report.parent if folder else report
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            self.grr_status.setText(f"Could not open {target}")

    def _load_grr(self):
        source, _ = QFileDialog.getOpenFileName(self, "Load GRR Template", "", "Excel Workbook (*.xlsx)")
        if not source:
            return
        self.grr_status.setText("Loading GRR template…")
        self._grr_template_task.submit(source)

    def _accept_grr_template(self, template):
        dynamic_grr.install_loaded_template(template)
        self._cancel_grr()
        self._grr_saved_inputs = None
        self._refresh_grr(activate=True, template_loaded=True)

    def _fail_grr_template(self, error):
        self.grr_status.clear()
        QMessageBox.warning(self, "Could not load GRR template", error)

    @property
    def grr_requested(self):
        # Saving can consume the selected pivots even if the Dynamic tab was never shown.
        return self._grr_requested or (bool(self.parameter_models) and dynamic_grr.cached_template_path().is_file())

    def restore_grr(self, state):
        self._grr_requested = bool(state)
        self._cancel_grr()

    def grr_state(self):
        if not self.grr_requested:
            return None
        valid, errors = self._grr_measurements()
        return {"parameters": [[str(name), [list(row) for row in valid[name]] if name not in errors else None]
                               for name in self.parameter_models]}

    def _grr_measurements(self):
        valid, errors = {}, {}
        cycles, dies = self._grr_axes
        for name, model in self.parameter_models.items():
            try:
                valid[name] = dynamic_grr.input_values(model.frame, cycles=cycles, dies=dies)
            except ValueError as error:
                errors[name] = str(error)
        return valid, errors

    def _cancel_grr(self):
        self._grr_timer.stop()
        if self._grr_task.busy:
            self._grr_task.cancel()
        self._grr_job = None
        self._grr_messages = {}
        self._grr_report = None
        if self._grr_preview_path is not None:
            try:
                self._grr_preview_path.unlink(missing_ok=True)
            except OSError:
                pass  # Excel may still hold an older temporary preview open.
            self._grr_preview_path = None

    def close_grr_preview(self):
        self._grr_template_task.cancel()
        self._cancel_grr()
        if self._grr_preview_directory is not None:
            self._grr_preview_directory.cleanup()
            self._grr_preview_directory = None

    def _refresh_grr(self, *, activate=False, template_loaded=False):
        if self._grr_template_task.busy and not template_loaded:
            return
        template = dynamic_grr.cached_template_path()
        installed = template.is_file()
        self.load_grr_button.setToolTip(
            "Select a different GRR master template." if installed else "Install an Excel GRR master template."
        )
        self.grr_status.clear()
        if not installed:
            self._cancel_grr()
            if self.isVisible() and (self._grr_requested or self._saved_grr_report):
                valid, errors = self._grr_measurements()
                ratings = dynamic_grr.saved_ratings(self._saved_grr_report, valid) if self._saved_grr_report else {}
                self._grr_messages = {name: (error, "") for name, error in errors.items()}
                self._record_grades(ratings.items())
                status = "Showing saved GRR ratings." if ratings else "GRR template missing."
                self.grr_status.setText(f"{status} Use Load GRR to recalculate.")
        elif self.isVisible():
            valid, errors = self._grr_measurements()
            if self.parameter_models and (activate or not self._grr_requested):
                self._grr_requested = True
                self.grr_activated.emit()
            messages = {name: (error, "") for name, error in errors.items()}
            if not valid:
                self._cancel_grr()
                self._grr_messages = messages
            else:
                try:
                    job = dynamic_grr.request(valid.items(), template)
                except (OSError, ValueError) as error:
                    self._cancel_grr()
                    self._grr_messages = {name: (str(error), "") for name in self.parameter_models}
                else:
                    if job != self._grr_job:
                        self._cancel_grr()
                        self._grr_job = job
                        self._grr_messages = {**messages, **{name: ("Calculating GRR...", "") for name in valid}}
                        if template_loaded:
                            self._start_grr()
                        else:
                            self._grr_timer.start()
                    else:
                        self._grr_messages.update(messages)
        self._show_grr_results()
        self._refresh_grr_report_path()

    def _start_grr(self):
        self._grr_task.submit(self._grr_job)

    def _accept_grr(self, report):
        self._grr_report = report
        self._refresh_grr_report_path()
        self._record_grades(report.results)
        self._show_grr_results()

    def _record_grades(self, results):
        palette = GRR_COLOURS["dark" if get_settings().get("theme") == "dark" else "light"]
        for name, text in results:
            grade = text.strip().casefold().rstrip(".!")
            if grade in ("excellent", "excelent", "exellent"):
                colour = palette[0]
            else:
                index = self._grr_grades.setdefault(grade, len(self._grr_grades) % (len(palette) - 1))
                colour = palette[index + 1]
            self._grr_messages[name] = (f"GRR: {text}", colour)

    def _fail_grr(self, error):
        for name, _ in self._grr_job.parameters:
            self._grr_messages[name] = (f"GRR unavailable: {error}", "")
        self._show_grr_results()

    def _show_grr_results(self):
        for parameter, label in self._grr_labels.items():
            text, colour = self._grr_messages.get(parameter, ("", ""))
            label.setText(text)
            label.setStyleSheet(f"color: {colour}; font-weight: 600;" if colour else "")
            label.setVisible(bool(text))
        self._update_plot_host_size()
        self._grr_alignment_timer.start()

    def _layout_grr_results(self):
        for label in self._grr_labels.values():
            if label.isVisible():
                self._align_grr_label(label.parentWidget().layout().itemAt(0).widget(), label)
        self._update_plot_host_size()

    def _update_plot_host_size(self):
        label_heights = {}
        for label in self._grr_labels.values():
            if not label.isHidden():
                card = label.parentWidget()
                row, _, _, _ = self.plot_layout.getItemPosition(self.plot_layout.indexOf(card))
                height = max(label.fontMetrics().height(), label.heightForWidth(PLOT_WIDTH))
                label.setFixedHeight(height)
                label_heights[row] = max(label_heights.get(row, 0), height)
        columns = min(PLOT_COLUMNS, len(self.plots))
        rows = (len(self.plots) + PLOT_COLUMNS - 1) // PLOT_COLUMNS
        width = columns * PLOT_WIDTH + max(0, columns - 1) * PLOT_SPACING
        height = rows * PLOT_HEIGHT + max(0, rows - 1) * PLOT_SPACING
        height += sum(label_height + GRR_LABEL_GAP for label_height in label_heights.values())
        self.plot_host.setFixedSize(width, height)


__all__ = ["DynamicPage", "DynamicPivotModel", "DynamicPivotView"]
