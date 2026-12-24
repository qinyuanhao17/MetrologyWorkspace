"""Workbook group controls and source-mapped editable sheet projections."""
from copy import copy, deepcopy
from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from html import escape
from itertools import chain
from math import ceil
import json
from uuid import uuid4

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PyQt6.QtCore import QAbstractProxyModel, QEvent, QModelIndex, QSignalBlocker, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDrag, QFontMetrics, QIcon, QPalette
from PyQt6.QtWidgets import (
    QApplication, QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QFileDialog, QFrame, QGridLayout, QHeaderView, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
    QMessageBox, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem,
    QStyle, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .appearance import (TREND_LINE_WIDTH, TREND_MARKER_SIZE,
                         fit_window_to_screen, widget_to_qimage)
from .plotting.sequence_axis import GroupLabelAxis
from .match_groups import (DEFAULT_FLAGS, GroupPlan, applied_state, copy_group_state,
                           filter_mask, flag_order, flag_value, group_state, normalized,
                           participation_ids, row_ids)
from .plotting import InteractivePlotWidget, place_legend_above_frame
from .plotting.identity_labels import measurement_caption
from .sheet import SheetModel, clipboard_rows, nonempty_cell_bounds, rectangular_cell_bounds
from .table_clipboard import attach_copy_feedback
from .widgets import ScrollSafeComboBox


class _ViewCells(Mapping):
    def __init__(self, proxy):
        self.proxy = proxy

    def __bool__(self):
        return bool(self.proxy.sourceModel().cells)

    def get(self, key, default=""):
        row, column = key
        if row < 0 or (self.proxy.rows is not None and row > len(self.proxy.rows)):
            return default
        return self.proxy.sourceModel().cells.get((self.proxy.source_row(row), column), default)

    def __getitem__(self, key):
        missing = object()
        value = self.get(key, missing)
        if value is missing:
            raise KeyError(key)
        return value

    def __iter__(self):
        if self.proxy.rows is None:
            yield from self.proxy.sourceModel().cells
            return
        positions = {source: row + 1 for row, source in enumerate(self.proxy.rows)}
        for row, column in self.proxy.sourceModel().cells:
            if row == 0:
                yield row, column
            elif row in positions:
                yield positions[row], column

    def __len__(self):
        return sum(1 for _ in self)


class ProjectedSheetModel(QAbstractProxyModel):
    """Keep the editable header and map every cell operation to its source row."""
    def __init__(self, source, parent=None):
        super().__init__(parent)
        self.rows = None
        self._sorted_rows = ()
        self.setSourceModel(source)
        self.cells = _ViewCells(self)
        self.undo = source.undo
        self._bounds_revision = None
        self._bounds = None
        source.changed.connect(self.refresh)

    def refresh(self):
        self._bounds_revision = None
        self.beginResetModel()
        self.endResetModel()

    def set_rows(self, rows):
        rows = None if rows is None else tuple(int(row) + 1 for row in rows)
        if rows != self.rows:
            self._bounds_revision = None
            self.beginResetModel()
            self.rows = rows
            self._sorted_rows = tuple(sorted(set(rows))) if rows is not None else ()
            self.endResetModel()

    def hidden_rows_before(self, section):
        """Original displayed row-number range collapsed at this boundary.

        Reordered records elsewhere in the view are not hidden. Mark only an
        omitted contiguous source run between adjacent displayed records.
        """
        if self.rows is None or not 1 <= section <= len(self.rows):
            return None
        low, high = sorted((self.source_row(section - 1), self.source_row(section)))
        if high - low <= 1:
            return None
        if bisect_right(self._sorted_rows, low) != bisect_left(self._sorted_rows, high):
            return None
        return low + 2, high  # Source row zero is the editable header, displayed as 1.

    def source_row(self, row):
        return row if self.rows is None or row == 0 else self.rows[row - 1]

    def mapToSource(self, index):
        if not index.isValid():
            return QModelIndex()
        return self.sourceModel().index(self.source_row(index.row()), index.column())

    def mapFromSource(self, index):
        if not index.isValid():
            return QModelIndex()
        if self.rows is None or index.row() == 0:
            row = index.row()
        else:
            try:
                row = self.rows.index(index.row()) + 1
            except ValueError:
                return QModelIndex()
        return self.index(row, index.column())

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else (len(self.rows) + 1 if self.rows is not None else self.sourceModel().rowCount())

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.sourceModel().columnCount()

    def index(self, row, column, parent=QModelIndex()):
        return self.createIndex(row, column) if not parent.isValid() and 0 <= row < self.rowCount() and 0 <= column < self.columnCount() else QModelIndex()

    def parent(self, index):
        return QModelIndex()

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        return self.sourceModel().data(self.mapToSource(index), role)

    def flags(self, index):
        return self.sourceModel().flags(self.mapToSource(index))

    @property
    def uniform_selectable(self):
        return getattr(self.sourceModel(), "uniform_selectable", False)

    @property
    def uniform_selection_flags(self):
        return (type(self).flags is ProjectedSheetModel.flags
                and type(self).headerData is ProjectedSheetModel.headerData
                and getattr(self.sourceModel(), "uniform_selection_flags", False))

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Vertical and role == Qt.ItemDataRole.DisplayRole:
            return str(self.source_row(section) + 1)
        if orientation == Qt.Orientation.Vertical and role == Qt.ItemDataRole.ToolTipRole:
            gap = self.hidden_rows_before(section)
            if gap is not None:
                start, end = gap
                count = end - start + 1
                return (f"{count:,} hidden {'row' if count == 1 else 'rows'} above "
                        f"(original {'row' if count == 1 else 'rows'} "
                        f"{start:,}" + (f"–{end:,}" if count > 1 else "") + ")")
        return self.sourceModel().headerData(section, orientation, role)

    def selection_extent(self):
        bounds = self.selection_bounds()
        return (bounds[2] + 1, bounds[3] + 1) if bounds else (0, 0)

    def selection_bounds(self):
        if self.rows is None:
            return self.sourceModel().selection_bounds()
        source = self.sourceModel()
        if self._bounds_revision != source.revision:
            width = len(source.source_headers())
            if (len(self.rows) + 1) * width <= 4 * len(source.cells):
                self._bounds = rectangular_cell_bounds(source.cells, (0, *self.rows), width)
            else:
                positions = {row: position + 1 for position, row in enumerate(self.rows)}
                self._bounds = nonempty_cell_bounds(source.cells.items(), positions)
            self._bounds_revision = source.revision
        return self._bounds

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        return self.sourceModel().setData(self.mapToSource(index), value, role)

    def edit(self, changes):
        self.sourceModel().edit(self._source_changes(changes))

    def range_editable(self, bounds):
        return self.sourceModel().range_editable(bounds)

    def _source_changes(self, changes):
        if self.rows is not None and any(r > len(self.rows) for r, _ in changes):
            raise ValueError("Paste fits only within displayed rows. Clear filters/sort before appending records.")
        return {(self.source_row(r), c): value for (r, c), value in changes.items()}

    def paste_cells(self, changes, *, bounds=None):
        if self.rows is not None and bounds is not None and bounds[2] > len(self.rows):
            raise ValueError("Paste exceeds the displayed rows. Hidden rows will not be changed.")
        mapped = self._source_changes(changes)
        if bounds is not None:
            top, left, bottom, right = bounds
            rows = [self.source_row(row) for row in range(top, bottom + 1)]
            bounds = min(rows), left, max(rows), right
        self.sourceModel().paste_cells(mapped, bounds=bounds)

    def replace_matrix(self, matrix, *, report_paste=False):
        if self.rows is not None:
            raise ValueError("Rows are hidden or sorted. Use Ctrl+V to edit visible rows, or show all rows before replacing the entire table.")
        self.sourceModel().replace_matrix(matrix, report_paste=report_paste)


class OrderModel(SheetModel):
    @property
    def uniform_selection_flags(self):
        return (type(self).flags is OrderModel.flags
                and type(self).headerData is OrderModel.headerData)

    def __init__(self, *, default_flag=""):
        super().__init__()
        self.default_flag = default_flag
        self.plan = None
        self.load(pd.DataFrame(columns=["TestFlag"]))

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 4

    def selection_extent(self):
        rows, columns = super().selection_extent()
        return (max(rows, len(self.plan.raw) + 1), 4) if self.plan is not None else (rows, columns)

    def selection_bounds(self):
        if self._selection_bounds is None:
            # Head/Mark/Group are visible calculated cells, not stored flags.
            flags = ((key, value) for key, value in self.cells.items() if key[1] == 0)
            if type(self).data is not OrderModel.data:
                rows = len(self.plan.raw) + 1 if self.plan is not None else 1
                calculated = (((row, column), self.data(self.index(row, column)))
                              for row in range(rows) for column in range(1, 4))
                self._selection_bounds = nonempty_cell_bounds(chain(flags, calculated))
            elif self.default_flag:
                self._selection_bounds = 0, 0, self.rowCount() - 1, 3
            else:
                bounds = nonempty_cell_bounds(flags)
                top, left, bottom = (min(0, bounds[0]), 0, bounds[2]) if bounds else (0, 1, 0)
                if self.plan is not None:
                    flagged = np.flatnonzero(np.asarray(self.plan.flags, dtype=bool))[::-1]
                    for column in range(1, 4):
                        visible_unflagged = ((column == 2 and self.plan.mark_enabled)
                                             or (column == 3 and self.plan.mark_only))
                        rows = range(len(self.plan.raw)-1, -1, -1) if visible_unflagged else flagged
                        values = self.plan.order_frame.iloc[:, column].to_numpy(copy=False)
                        for row in rows:
                            if str(values[row]).strip():
                                bottom = max(bottom, int(row)+1)
                                break
                self._selection_bounds = top, left, bottom, 3
        return self._selection_bounds

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else max(self.height, len(self.plan.raw) + 1 if self.plan is not None else 2)

    @staticmethod
    def _row_count(cells, plan):
        return max(2, max((r + 1 for (r, c), value in cells.items() if c == 0 and str(value).strip()), default=1),
                   len(plan.raw) + 1 if plan is not None else 1)

    def restore(self, state, emit_changed=True):
        cells, _, _ = state
        super().restore((cells, self._row_count(cells, None), 4), emit_changed)

    def apply(self, changes):
        self._selection_bounds = self._selection_extent = None
        cells = dict(self.cells)
        for key, value in changes.items():
            if key[1] == 0:
                if value:
                    cells[key] = value
                else:
                    cells.pop(key, None)
        reset = self._row_count(cells, self.plan) != self.rowCount()
        if reset:
            self.beginResetModel()
        self.cells = cells
        self.height = self._row_count(cells, None)
        if reset:
            self.endResetModel()
        else:
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 3))
        self.changed.emit()

    def set_plan(self, plan):
        self._selection_bounds = self._selection_extent = None
        reset = self._row_count(self.cells, plan) != self.rowCount()
        if reset:
            self.beginResetModel()
        self.plan = plan
        if reset:
            self.endResetModel()
        else:
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 3))

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and index.row() > 0 and index.column() == 0:
            try:
                flag_value(self.cells.get((index.row(), 0), ""))
            except ValueError as error:
                if role == Qt.ItemDataRole.BackgroundRole:
                    return QColor("#fff0f1")
                if role == Qt.ItemDataRole.ForegroundRole:
                    return QColor("#a3132b")
                if role == Qt.ItemDataRole.ToolTipRole:
                    return str(error)
        if index.isValid() and index.column() > 0:
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole, Qt.ItemDataRole.ToolTipRole):
                if index.row() == 0:
                    return ("TestFlag", "Head", "Mark", "Group")[index.column()]
                if self.plan is not None and index.row() <= len(self.plan.raw):
                    row = index.row() - 1
                    # Without a TestFlag the Mark is the whole Group, so the
                    # Mark-only plan must show it in the Group column too.
                    if (not self.plan.flags[row]
                            and not (index.column() == 2 and self.plan.mark_enabled)
                            and not (index.column() == 3 and self.plan.mark_only)):
                        return ""
                    return str(self.plan.order_frame.iat[row, index.column()])
                return ""
        if (index.isValid() and index.row() > 0 and index.column() == 0
                and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole, Qt.ItemDataRole.ToolTipRole)
                and not str(self.cells.get((index.row(), 0), "")).strip()):
            return self.default_flag
        return super().data(index, role)

    def flags(self, index):
        flags = super().flags(index)
        return flags & ~Qt.ItemFlag.ItemIsEditable if index.column() else flags

    def edit(self, changes):
        return super().edit({key: value for key, value in changes.items() if key[1] == 0})

    def flags_frame(self, count=0):
        # Order has only paired rows (or explicitly entered flags), not the
        # empty final-row marker used by ordinary source-table snapshots.
        extent = max(count, max((r for (r, c), value in self.cells.items()
                                 if c == 0 and str(value).strip()), default=0))
        values = [self.cells.get((r, 0), self.default_flag) for r in range(1, extent + 1)]
        return pd.DataFrame({"TestFlag": [value if str(value).strip() else self.default_flag for value in values]})


class _FilterValuePool(QListWidget):
    received = pyqtSignal(object)

    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.peer = None
        self._drag_origin = None
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDragEnabled(False)

    def mousePressEvent(self, event):
        position = event.position().toPoint()
        self._drag_origin = (position if event.button() == Qt.MouseButton.LeftButton
                             and self.itemAt(position) is not None else None)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None and self.peer is not None and event.buttons() & Qt.MouseButton.LeftButton:
            origin = self._drag_origin
            delta = event.position().toPoint() - origin
            if delta.manhattanLength() < QApplication.startDragDistance():
                return
            self._drag_origin = None
            peer_center = self.peer.viewport().mapToGlobal(self.peer.viewport().rect().center())
            peer_x = self.viewport().mapFromGlobal(peer_center).x()
            # Qt handles range selection. Only a horizontal drag toward the
            # other pool starts a transfer of the current selection.
            if abs(delta.x()) > abs(delta.y()) and (peer_x - origin.x()) * delta.x() > 0:
                self.startDrag(Qt.DropAction.MoveAction)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_origin = None
        super().mouseReleaseEvent(event)

    def selected_values(self):
        return {item.data(Qt.ItemDataRole.UserRole) for item in self.selectedItems() if not item.isHidden()}

    def startDrag(self, _supported_actions):
        items = [item for item in self.selectedItems() if not item.isHidden()]
        if items:
            drag = QDrag(self)
            drag.setMimeData(self.mimeData(items))
            drag.exec(Qt.DropAction.MoveAction)
            drag.deleteLater()

    def dragEnterEvent(self, event):
        if self.peer is not None and event.source() is self.peer:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        if event.source() is self.peer and self.peer is not None:
            self.received.emit(self.peer.selected_values())
            event.acceptProposedAction()
        else:
            event.ignore()


class ColumnFilterDialog(QDialog):
    def __init__(self, name, series, spec, parent):
        super().__init__(parent)
        self.setWindowTitle(f"Filter · {name}")
        self.resize(700, 510)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.query = QLineEdit(str(spec.get("query", "")))
        self.minimum = QLineEdit(str(spec.get("minimum", "")))
        self.maximum = QLineEdit(str(spec.get("maximum", "")))
        for label, field in (("Contains", self.query), ("Minimum", self.minimum), ("Maximum", self.maximum)):
            form.addRow(label, field)
        layout.addLayout(form)
        self.search = QLineEdit(placeholderText="Find values · Comma exact, space contains…")
        self.search.setToolTip(
            "Use commas (, or ，) to match complete values. Use spaces to match anything containing a term. "
            "Add a trailing comma to match a single value exactly."
        )
        self.available_pool = _FilterValuePool("Available Values")
        self.filter_pool = _FilterValuePool("Filter Pool")
        self.available_pool.peer = self.filter_pool
        self.filter_pool.peer = self.available_pool
        self.to_filter = QPushButton()
        self.to_available = QPushButton()
        self.swap_pools = QPushButton("Swap", objectName="swapFilterPools")
        pools = QGridLayout()
        pools.addWidget(QLabel("Available Values"), 0, 0)
        pools.addWidget(QLabel("Filter Pool"), 0, 2)
        pools.addWidget(self.search, 1, 0)
        pools.addWidget(self.available_pool, 2, 0)
        pools.addWidget(self.filter_pool, 2, 2)
        pools.setColumnStretch(0, 1)
        pools.setColumnStretch(2, 1)
        pools.setRowStretch(2, 1)
        arrows = QVBoxLayout()
        arrows.addStretch()
        for button, icon, label in (
                (self.to_filter, QStyle.StandardPixmap.SP_ArrowRight, "Move to Filter Pool"),
                (self.to_available, QStyle.StandardPixmap.SP_ArrowLeft, "Move to Available Values")):
            button.setIcon(button.style().standardIcon(icon))
            button.setToolTip(label)
            button.setAccessibleName(label)
        self.swap_pools.setToolTip("Swap all values between the two pools, including values hidden by search.")
        self.swap_pools.setAccessibleName("Swap Available Values and Filter Pool")
        self.swap_pools.clicked.connect(self._swap_pools)
        for button in (self.to_filter, self.swap_pools, self.to_available):
            button.setMinimumWidth(66)
            button.setAutoDefault(False)
            arrows.addWidget(button)
        arrows.addStretch()
        pools.addLayout(arrows, 2, 1)
        layout.addLayout(pools, 1)

        labels = series.fillna("").astype(str).str.strip()
        first = ~labels.duplicated()
        self._series = series[first]
        self._labels = labels[first].to_numpy()
        self._value_filter = spec.get("values")
        self._pool_values = None
        try:
            criteria = self._criteria()
        except ValueError:
            criteria = {}
        self._update_pools(criteria)
        for field in (self.query, self.minimum, self.maximum):
            field.textChanged.connect(self._criteria_changed)
        for source, destination, button in (
                (self.available_pool, self.filter_pool, self.to_filter),
                (self.filter_pool, self.available_pool, self.to_available)):
            source.itemSelectionChanged.connect(self._update_arrows)
            source.itemDoubleClicked.connect(
                lambda item, target=destination: self._move_values({item.data(Qt.ItemDataRole.UserRole)}, target))
            button.clicked.connect(
                lambda _checked, pool=source, target=destination: self._move_values(pool.selected_values(), target))
            destination.received.connect(lambda values, target=destination: self._move_values(values, target))
        self.search.textChanged.connect(self._find_values)
        self.removed = False
        if spec:
            remove = QPushButton("Remove filter", objectName="removeColumnFilter")
            remove.clicked.connect(self._remove)
            layout.addWidget(remove, alignment=Qt.AlignmentFlag.AlignLeft)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _find_values(self, text):
        query = text.replace('，', ',').casefold()
        exact = ',' in query
        if exact:
            terms = {term.strip() for term in query.split(',')}
            terms.discard('')
        else:
            terms = query.split()
        with QSignalBlocker(self.available_pool):
            for row in range(self.available_pool.count()):
                item = self.available_pool.item(row)
                value = item.text().casefold()
                hidden = bool(terms) and not (value in terms if exact else any(term in value for term in terms))
                item.setHidden(hidden)
                if hidden:
                    item.setSelected(False)
        self._update_arrows()

    def _update_arrows(self):
        self.to_filter.setEnabled(bool(self.available_pool.selected_values()))
        self.to_available.setEnabled(bool(self.filter_pool.selected_values()))

    def _criteria_changed(self):
        try:
            criteria = self._criteria()
        except ValueError:
            return
        self._value_filter = None
        self._update_pools(criteria)

    def _update_pools(self, criteria):
        rule = {**criteria, "values": self._value_filter}
        selected = set(self._labels[filter_mask(self._series, rule)]) if (
            criteria or self._value_filter is not None) else set()
        if selected == self._pool_values:
            return
        self._pool_values = selected
        self.available_pool.clear()
        self.filter_pool.clear()
        for value in self._labels:
            item = QListWidgetItem(value or "(blank)")
            item.setData(Qt.ItemDataRole.UserRole, value)
            pool = self.filter_pool if value in selected else self.available_pool
            pool.addItem(item)
        self._find_values(self.search.text())

    def _move_values(self, values, destination):
        if not values:
            return
        if destination is self.filter_pool:
            selected = self._pool_values | values
            self.search.clear()
        else:
            selected = self._pool_values - values
        self._apply_pool_filter([value for value in self._labels if value in selected] or None)

    def _swap_pools(self):
        self.search.clear()
        self._apply_pool_filter([value for value in self._labels if value not in self._pool_values])

    def _apply_pool_filter(self, values):
        self._value_filter = values
        for field in (self.query, self.minimum, self.maximum):
            with QSignalBlocker(field):
                field.clear()
        self._update_pools({})

    def _remove(self):
        self.removed = True
        self.accept()

    def _criteria(self):
        query = self.query.text().strip()
        output = {"query": query} if query else {}
        for key, field in (("minimum", self.minimum), ("maximum", self.maximum)):
            if field.text().strip():
                value = float(field.text())
                if not np.isfinite(value):
                    raise ValueError("Filter bounds must be finite numbers.")
                output[key] = value
        return output

    def specification(self):
        criteria = self._criteria()
        if self._value_filter is not None:
            criteria["values"] = self._value_filter
        return criteria


class GroupControls(QWidget):
    changed = pyqtSignal()
    apply_requested = pyqtSignal()
    mark2_apply_requested = pyqtSignal(dict)
    combined_imported = pyqtSignal(object, object, object)

    def __init__(self, parent=None, *, wafer_radius_order=False):
        super().__init__(parent)
        self.owner = parent
        self._match_workbook = parent is None or getattr(parent, "workspace_type", None) == "match_workbook"
        self.state = group_state()
        self.state["data_selection"] = {"records": [], "excluded": []}
        self.state["applied"] = deepcopy(self.state)
        self.reference, self.raw = pd.DataFrame(), pd.DataFrame()
        self.plan = None
        self._source_plans = []
        self.order_model = OrderModel(default_flag="" if self._match_workbook else "0")
        self._loading = False
        self._header_tables = {}
        self.order_model.changed.connect(self.flags_changed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setSpacing(10)
        self.enabled = QCheckBox("Head groups")
        self.mark_enabled = QCheckBox("Mark")
        self.mark2_enabled = QCheckBox("Mark2")
        self.mark2_import_button = QPushButton("Import Mark2 Excel…")
        self.mark2_export_button = QPushButton("Export Mark2 Excel…")
        self.mark2_export_button.setEnabled(False)
        self.mark2_file_buttons = QWidget()
        mark2_files = QHBoxLayout(self.mark2_file_buttons)
        mark2_files.setContentsMargins(0, 0, 0, 0)
        mark2_files.addWidget(self.mark2_import_button)
        mark2_files.addWidget(self.mark2_export_button)
        self.mark2_enabled.hide()
        self.mark2_import_button.hide()
        self.mark2_export_button.hide()
        self.mark2_file_buttons.hide()
        self.mark_enabled.setToolTip("Optional per-Wafer classification; disabling it groups by head only and retains every Mark.")
        self.names_button = QPushButton("Head names…")
        self.names_button.setEnabled(False)
        self.new_button = QPushButton("Marks…")
        self.order = QComboBox()
        self.radius_order = QCheckBox("Sort by Radius within Wafer")
        self.radius_order.setToolTip(
            "Sort each wafer by increasing radius in Group order or Original Wafer order. "
            "Rows with missing coordinates go last when the chosen X / Y columns are present."
        )
        self.radius_basis = QComboBox()
        self.radius_basis.addItem("Absolute X / Y", "absolute")
        self.radius_basis.addItem("FIELD X / FIELD Y", "field")
        self.order.setToolTip("Choose original row order or collect Wafer / Lot / PAD identities\n"
                             "in their first source order without changing source tables.")
        self._refresh_order_choices()
        self.group_order_button = QPushButton("Group order…")
        self.card = QCheckBox("Use group Card")
        self.card.setToolTip(
            "Group Match / Trend only: calibrate each head (and optional Mark) group with its own Card.\n"
            "All parameter plots always uses the overall Match Card when Card is checked."
        )
        self.apply_button = QPushButton("Apply", objectName="primary")
        form.addRow(self.enabled, self.names_button)
        form.addRow(self.mark_enabled, self.new_button)
        form.addRow(self.mark2_enabled, self.mark2_file_buttons)
        form.addRow("Trend order", self.order)
        if wafer_radius_order:
            form.addRow(self.radius_order, self.radius_basis)
        else:
            self.radius_order.setParent(self)
            self.radius_basis.setParent(self)
            self.radius_order.hide()
            self.radius_basis.hide()
        form.addRow("Group sequence", self.group_order_button)
        self.script_button = QPushButton("Group Script…", objectName="groupScript")
        self.script_button.clicked.connect(self.open_group_script)
        form.addRow(self.script_button)
        layout.addLayout(form)
        self.card.hide()  # Reparented onto Group plots by the Workbook.
        self.status = QLabel(objectName="hint")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.enabled.toggled.connect(lambda value: self.change("enabled", value))
        self.mark_enabled.toggled.connect(lambda value: self.change("mark_enabled", value))
        self.mark2_enabled.toggled.connect(lambda value: self.change("mark2_enabled", value))
        self.mark2_import_button.clicked.connect(self.import_mark2)
        self.mark2_export_button.clicked.connect(self.export_mark2)
        self.order.currentIndexChanged.connect(lambda: self.change("trend_order", self.order.currentData()))
        self.radius_order.toggled.connect(lambda value: self.change("radius_order", value))
        self.radius_basis.currentIndexChanged.connect(lambda: self.change("radius_basis", self.radius_basis.currentData()))
        self.names_button.clicked.connect(self.edit_names)
        self.new_button.clicked.connect(self.mark_new)
        self.group_order_button.clicked.connect(self.edit_group_order)
        self.apply_button.clicked.connect(self.apply_requested)

    @property
    def pending(self):
        current = {key: value for key, value in self.state.items() if key != "applied"}
        applied = {key: value for key, value in self.state.get("applied", {}).items() if key != "flags"}
        return current != applied

    def group_script(self):
        from .group_script import export_group_script
        return export_group_script(self.raw, self.flags_frame(), self.state)

    def apply_group_script(self, text):
        from .group_script import import_group_script
        state, flags = import_group_script(text, self.raw, self.state)
        if not flags.equals(self.flags_frame()):
            state['flag_revision'] = state.get('flag_revision',0) + 1
        self.restore(state, flags)
        self.changed.emit()

    def open_group_script(self):
        from .group_script import open_group_script
        return open_group_script(self)

    def change(self, key, value):
        if self._loading:
            return
        self.state[key] = value
        if key == "mark2_enabled" and value:
            self.state["enabled"] = self.state["mark_enabled"] = False
        self.refresh()
        self.changed.emit()

    def flags_changed(self):
        if self._loading:
            return
        self.state["flag_revision"] = self.state.get("flag_revision", 0) + 1
        self.refresh()
        self.changed.emit()

    def set_sources(self, reference, raw):
        if self.reference is reference and self.raw is raw:
            return
        self.reference, self.raw = reference, raw
        if len(raw) and len(reference) <= len(raw):
            ids = None
            for config in (self.state, self.state.get("applied", {})):
                selection = config.get("data_selection")
                if selection is not None and not selection["records"]:
                    if ids is None:
                        ids = participation_ids(raw, self.state.get("data_selection"))
                    selection["records"] = [{"key": key, "id": identifier} for key, identifier in zip(row_ids(raw), ids)]
        self.refresh()

    def refresh(self):
        self._refresh_order_choices()
        try:
            state = {key: value for key, value in self.state.items() if key != 'applied'}
            cached = next((plan for ref, raw, saved, plan in self._source_plans
                           if ref is self.reference and raw is self.raw and saved == state), None)
            if cached is None:
                previous = next((plan for ref, raw, saved, plan in self._source_plans
                                 if saved == state and (ref is self.reference or ref.equals(self.reference))
                                 and (raw is self.raw or raw.equals(self.raw))), None)
                if previous is not None:
                    # Undo can replay an exact detached snapshot. Rebind a new
                    # plan shell, never mutate the earlier result's sources or
                    # infer equality from row counts/numeric approximations.
                    cached = copy(previous)
                    cached.raw, cached.reference = self.raw, self.reference
                else:
                    for _ref, _raw, saved, plan in reversed(self._source_plans):
                        if saved == state:
                            cached = plan.rebind_sources(self.raw, self.reference)
                            if cached is not None:
                                break
            self.plan = cached or GroupPlan(self.raw, self.order_model.flags_frame(len(self.raw)),
                                            state, self.reference)
            self._source_plans = [(ref, raw, saved, plan) for ref, raw, saved, plan in self._source_plans
                                  if ref is not self.reference or raw is not self.raw][-1:]
            self._source_plans.append((self.reference, self.raw, copy_group_state(state), self.plan))
            detail = "; ".join(f"{spec['table']} / {spec['column']}" for spec in self.state["filters"])
            self.status.setText(f"{len(self.plan.included_rows):,} / {len(self.raw):,} paired rows · "
                                f"{len(self.plan.measurements)} measurement sets"
                                + (f" · Filters: {detail}" if detail else "")
                                + (" · Settings pending: click Apply" if self.pending else ""))
            self.apply_button.setEnabled(True)
        except (ValueError, IndexError) as error:
            self.plan = None
            self.status.setText(str(error))
            self.apply_button.setEnabled(False)
        self.order_model.set_plan(self.plan)
        mark2 = self.state["mark2_enabled"]
        for checkbox, key in ((self.enabled, "enabled"), (self.mark_enabled, "mark_enabled"), (self.mark2_enabled, "mark2_enabled")):
            with QSignalBlocker(checkbox):
                checkbox.setChecked(self.state[key])
        self.enabled.setEnabled(not mark2)
        self.mark_enabled.setEnabled(not mark2)
        self.names_button.setEnabled(not mark2 and bool(self.available_flags()))
        self.card.setEnabled(self.plan is not None and self.plan.enabled)
        self.new_button.setEnabled(self.state["mark_enabled"] and self.plan is not None)
        self.mark2_import_button.setEnabled(mark2)
        self.mark2_export_button.setEnabled(mark2 and bool(self.state["mark2"]["records"]))
        self.order.setEnabled(not mark2)
        self.order.setToolTip(
            "Mark2 is enabled. Set plot order in Groups → Manage groups Mark2."
            if mark2 else "Choose original row order or collect Wafer / Lot / PAD identities\n"
            "in their first source order without changing source tables.")
        self.group_order_button.setEnabled(not mark2)
        if mark2:
            matched = (sum(any(values) for values in self.plan.mark2_labels) if self.plan is not None else 0)
            guidance = ("Paste labels into the Mark2 table and click Confirm binding, or import Excel."
                        if not self.state["mark2"]["records"]
                        else "Set fields and order in Groups → Manage groups Mark2.")
            self.status.setText(self.status.text() + f"\nMark2: {len(self.state['mark2']['records']):,} label records · "
                                f"{matched:,}/{len(self.raw):,} Raw rows with selected labels. " + guidance)

    def import_mark2(self):
        from .mark2 import import_excel
        path, _ = QFileDialog.getOpenFileName(self, "Import Mark2 labels", "", "Excel (*.xlsx *.xlsm)")
        if not path:
            return
        try:
            from openpyxl import load_workbook
            from PyQt6.QtWidgets import QInputDialog
            book = load_workbook(path, read_only=True)
            sheets = book.sheetnames
            book.close()
            sheet = sheets[0]
            if len(sheets) > 1:
                sheet, ok = QInputDialog.getItem(self, "Mark2 worksheet", "Worksheet", sheets, 0, False)
                if not ok:
                    return
            self.change("mark2", import_excel(path, sheet))
        except Exception as error:
            QMessageBox.warning(self, "Cannot import Mark2", str(error))

    def export_mark2(self):
        if not self.state["mark2_enabled"] or not self.state["mark2"]["records"]:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Mark2 labels", "Mark2.xlsx", "Excel workbook (*.xlsx)")
        if not path:
            return
        try:
            from .mark2 import export_excel
            export_excel(path, self.state["mark2"])
        except Exception as error:
            QMessageBox.warning(self, "Cannot export Mark2", str(error))

    def manage_mark2(self):
        from .mark2_ui import Mark2Dialog
        if not self.state["mark2_enabled"] or not self.state["mark2"]["columns"]:
            QMessageBox.information(self, "Manage groups Mark2",
                                    "Enable Mark2 and bind labels in the Mark2 table or import its Excel first.")
            return
        dialog = Mark2Dialog(self.state["mark2"], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.mark2_apply_requested.emit(dialog.settings())

    def _refresh_order_choices(self):
        classified = self.state["enabled"] or self.state["mark_enabled"]
        if classified and self.state["trend_order"] == "wafers":
            self.state["trend_order"] = "groups"
        applied = self.state.get("applied", {})
        if (applied.get("enabled") or applied.get("mark_enabled")) and applied.get("trend_order") == "wafers":
            applied["trend_order"] = "groups"
        if not classified and self.state["trend_order"] == "groups":
            self.state["trend_order"] = "original"
            applied = self.state.get("applied", {})
            if (not (applied.get("enabled") or applied.get("mark_enabled"))
                    and applied.get("trend_order") == "groups"):
                applied["trend_order"] = "original"
        choices = [
            ("Original row order", "original", "Keep the original input row order, ignoring table sorting."),
        ]
        if classified:
            die_order = "Radius" if self.state["radius_order"] else "Die Seq"
            choices.insert(0, (f"Group → Wafer → {die_order}", "groups", f"Arrange by Group, Wafer and {die_order}."))
        else:
            choices.append(("Original Wafer order", "wafers", "Collect Wafer / Lot / PAD identities in first source order."))
        value = self.state["trend_order"]
        if value not in [choice[1] for choice in choices]:
            value = "original"
        with QSignalBlocker(self.order):
            current = [(self.order.itemText(i), self.order.itemData(i)) for i in range(self.order.count())]
            if current != [(label, data) for label, data, _ in choices]:
                self.order.clear()
                for label, data, tip in choices:
                    self.order.addItem(label, data)
                    self.order.setItemData(self.order.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
            self.order.setCurrentIndex(self.order.findData(value))
        with QSignalBlocker(self.radius_order), QSignalBlocker(self.radius_basis):
            self.radius_order.setChecked(self.state["radius_order"])
            self.radius_basis.setCurrentIndex(self.radius_basis.findData(self.state["radius_basis"]))
        can_sort_radius = value in ("wafers", "groups")
        self.radius_order.setEnabled(can_sort_radius)
        self.radius_basis.setEnabled(can_sort_radius and self.radius_order.isChecked())

    def flags_frame(self):
        return self.order_model.flags_frame(max(len(self.raw), len(self.reference)))

    def test_flag_values(self):
        external = getattr(self.owner, "test_flag_values", ())
        if callable(external):
            external = ()
        return [value for value in flag_order((*DEFAULT_FLAGS, *self.entered_flags(),
                                               *(str(value) for value in external))) if value]

    def set_test_flags(self, rows, value):
        value = flag_value(value)
        count = max(len(self.raw), len(self.reference))
        self.order_model.edit({(int(row) + 1, 0): value
                               for row in rows if 0 <= row < count})

    def set_test_flag_assignments(self, assignments):
        count = max(len(self.raw), len(self.reference))
        self.order_model.edit({(int(row) + 1, 0): flag_value(value)
                               for row, value in assignments.items()
                               if 0 <= int(row) < count})

    def restore(self, state, flags=None):
        self._loading = True
        try:
            self._source_plans.clear()
            self.state = group_state(state)
            self.state.setdefault("applied", deepcopy({k: v for k, v in self.state.items() if k != "applied"}))
            self.order_model.load(flags if flags is not None else pd.DataFrame(columns=["TestFlag"]))
            self.enabled.setChecked(self.state["enabled"])
            self.mark_enabled.setChecked(self.state["mark_enabled"])
            self.mark2_enabled.setChecked(self.state["mark2_enabled"])
            self.card.setChecked(self.state["use_group_card"])
            self.order.setCurrentIndex(max(0, self.order.findData(self.state["trend_order"])))
        finally:
            self._loading = False
        self.refresh()

    def accept_changes(self):
        self.state["applied"] = copy_group_state(
            {k: v for k, v in self.state.items() if k != "applied"}
        )
        self.state["applied"]["flags"] = self.flags_frame().iloc[:, 0].tolist()
        self.refresh()

    def set_display_groups(self, groups, show_wafer_groups):
        """Apply caption changes without accepting pending classification edits."""
        for state in (self.state, self.state.get("applied", {})):
            state["combined_groups"] = deepcopy(groups)
            state["show_wafer_groups"] = list(show_wafer_groups)
        self.refresh()

    def clear_filters(self):
        self.state["sort"] = []
        self.change("filters", [])

    def attach_header(self, view, table, *, column_offset=0):
        header = view.horizontalHeader()
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        # Qt's own customContextMenuRequested delivery crashes on Windows when
        # the slot asks the header for the clicked column, so the menu is opened
        # from an event filter instead of from that signal.
        self._header_tables[header] = (view, table, column_offset)
        header.installEventFilter(self)
        header.setToolTip("Right-click a column to filter or sort all three paired tables.")

    def eventFilter(self, watched, event):
        target = self._header_tables.get(watched)
        if target is not None and event.type() == QEvent.Type.ContextMenu:
            view, table, column_offset = target
            point = event.pos()
            self.column_menu(view, table, watched.logicalIndexAt(point) - column_offset, watched.mapToGlobal(point))
            return True
        return super().eventFilter(watched, event)

    def column_menu(self, view, table, column, point):
        if column < 0 or self.plan is None:
            return
        frame = {"order": self.plan.order_frame, "reference": self.reference, "raw": self.raw}[table]
        if column >= len(frame.columns):
            return
        name = str(frame.columns[column])
        menu = QMenu(self)
        asc, desc = menu.addAction(f"Sort {name} ascending"), menu.addAction(f"Sort {name} descending")
        filter_action = menu.addAction(f"Filter {name}…")
        remove = menu.addAction(f"Clear filter for {name}")
        action = menu.exec(point)
        if action is None:
            return
        if action in (asc, desc):
            request = ("sort", action == desc)
        elif action == remove:
            request = ("clear", False)
        elif action == filter_action:
            request = ("filter", False)
        else:
            return
        # The header is still dispatching its own context-menu signal here.
        # Replacing the paired-table models inside it crashes Qt on Windows, so
        # the chosen action is applied once the menu handler has returned.
        QTimer.singleShot(
            0, lambda: self.apply_column_request(table, name, frame, request)
        )

    def apply_column_request(self, table, name, frame, request):
        kind, descending = request
        if kind == "sort":
            specs = [s for s in self.state["sort"] if (s["table"], s["column"]) != (table, name)]
            specs.append({"table": table, "column": name, "descending": descending})
            self.change("sort", specs)
        elif kind == "clear":
            self.change("filters", [s for s in self.state["filters"] if (s["table"], s["column"]) != (table, name)])
        elif kind == "filter":
            specs = [s for s in self.state["filters"] if (s["table"], s["column"]) != (table, name)]
            current = next((s for s in self.state["filters"] if (s["table"], s["column"]) == (table, name)), {})
            dialog = ColumnFilterDialog(name, frame[name], current, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                if dialog.removed:
                    self.change("filters", specs)
                    return
                try:
                    specification = dialog.specification()
                    if specification:
                        specs.append({"table": table, "column": name, **specification})
                    self.change("filters", specs)
                except ValueError as error:
                    QMessageBox.warning(self, "Invalid filter", str(error))

    def entered_flags(self):
        values = []
        for (row, column), value in sorted(self.order_model.cells.items()):
            if row > 0 and column == 0:
                try:
                    values.append(flag_value(value))
                except ValueError:
                    pass  # Invalid cells still block Apply, but not correction of head names.
        return [flag for flag in flag_order(values) if flag]

    def available_flags(self):
        if self._match_workbook:
            return self.entered_flags()
        if not len(self.raw) and not len(self.reference):
            return []
        return list(self.test_flag_values())

    def edit_names(self):
        flags = self.available_flags()
        if not flags:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("TestFlag → head names")
        layout = QFormLayout(dialog)
        fields = {flag: QLineEdit(self.state["head_names"].get(flag, f"TestFlag {flag}")) for flag in flags}
        for flag, field in fields.items():
            layout.addRow(f"TestFlag {flag}", field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            names = {flag: field.text().strip() for flag, field in fields.items()}
            if not all(names.values()) or len(set(names.values())) != len(names):
                QMessageBox.warning(self, "Head names", "Use a distinct, non-empty name for each TestFlag.")
                return
            self.change("head_names", {**self.state["head_names"], **names})

    def edit_group_order(self):
        if self.plan is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Trend group order")
        layout = QVBoxLayout(dialog)
        values = QListWidget()
        values.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        for key in self.plan.group_keys:
            item = QListWidgetItem(self.plan.label(key))
            item.setData(Qt.ItemDataRole.UserRole, key)
            values.addItem(item)
        layout.addWidget(values)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            ordered = [values.item(i).data(Qt.ItemDataRole.UserRole) for i in range(values.count())]
            self.change("group_order", ordered + [key for key in self.state["group_order"] if key not in ordered])

    def mark_new(self):
        if self.plan is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Marks")
        dialog.resize(760, 700)
        layout = QVBoxLayout(dialog)
        picker = QPushButton(" / ".join(self.plan.identity_columns) or "Select grouping columns")
        menu = QMenu(picker)
        columns = [c for c in self.raw if normalized(c) not in {"dieseq", "seq", "fieldx", "fieldy", "xmm", "ymm", "xymm", "testflag"}
                   and "path" not in str(c).lower()
                   and (pd.to_numeric(self.raw[c], errors="coerce").isna().any()
                        or any(word in normalized(c) for word in ("wafer", "lot", "pad", "run", "batch", "tool", "recipe")))]
        for column in columns:
            action = menu.addAction(str(column))
            action.setCheckable(True)
            action.setChecked(column in self.plan.identity_columns)
        picker.setMenu(menu)
        layout.addWidget(picker)
        search = QLineEdit(placeholderText="Find Wafer / Lot / PAD…", objectName="markSearch")
        layout.addWidget(search)
        # The first Mark also catches wafers without an explicit assignment, so a
        # two-name vocabulary is still a binary classification.
        marks = QTreeWidget(objectName="markValues")
        marks.setColumnCount(2)
        marks.setHeaderLabels(["Mark", "Fallback"])
        marks.setToolTip("One Mark per Wafer. The ✓ row also catches Wafers without an explicit "
                         "assignment; rename it to label that bucket.")
        marks.setRootIsDecorated(False)
        marks.setUniformRowHeights(True)
        marks.setMaximumHeight(170)
        marks.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed)
        for spec in self.state["mark_values"]:
            item = QTreeWidgetItem([spec["name"], ""])
            item.setData(0, Qt.ItemDataRole.UserRole, spec["id"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            marks.addTopLevelItem(item)
        layout.addWidget(marks)
        mark_bar = QHBoxLayout()
        add_mark = QPushButton("Add Mark", objectName="addMark")
        delete_mark = QPushButton("Delete Mark", objectName="deleteMark")
        mark_bar.addWidget(add_mark)
        mark_bar.addWidget(delete_mark)
        mark_bar.addStretch()
        layout.addLayout(mark_bar)

        assignments = QTreeWidget(objectName="markAssignments")
        assignments.setColumnCount(2)
        assignments.setHeaderLabels(["Measurement set", "Mark"])
        assignments.setRootIsDecorated(False)
        assignments.setUniformRowHeights(True)
        assignments.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(assignments, 1)
        batch = QHBoxLayout()
        batch_mark = ScrollSafeComboBox(objectName="markVisible")
        batch_mark.setEditable(True)
        apply_visible = QPushButton("Assign Visible", objectName="assignVisibleMark")
        batch.addWidget(batch_mark, 1)
        assign_mode = ScrollSafeComboBox(objectName='markAssignmentMode')
        assign_mode.addItems(['Replace','Append'])
        assign_mode.setToolTip('Replace the current Mark, or append a composite Mark such as Old/POR.')
        batch.addWidget(assign_mode)
        batch.addWidget(apply_visible)
        layout.addLayout(batch)
        chosen = list(self.plan.identity_columns)
        original = {self.plan.ids[i]: self.plan.marks[i] for i in range(len(self.raw))}
        edited = set()
        draft_names = {}
        name_lookup = {}
        combos = []
        anchor = [None]
        rebuilding = False

        def mark_specs():
            return [{"id": marks.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole),
                     "name": marks.topLevelItem(i).text(0).strip()}
                    for i in range(marks.topLevelItemCount())]

        def names_by_id():
            return {spec["id"]: spec["name"] for spec in mark_specs() if spec["name"]}

        def refresh_visible_columns():
            nonlocal name_lookup
            fallback_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DialogApplyButton)
            blocker = QSignalBlocker(marks)
            for i in range(marks.topLevelItemCount()):
                item = marks.topLevelItem(i)
                item.setIcon(1, fallback_icon if i == 0 else QIcon())
                item.setToolTip(1, "Wafers without an explicit assignment fall into this Mark."
                                if i == 0 else "")
            del blocker
            by_id = names_by_id()
            names = list(by_id.values())
            fallback = names[0] if names else ""
            for _item, combo in combos:
                text = combo.currentText().strip()
                previous_id = name_lookup.get(text.casefold())
                target = by_id.get(previous_id) if previous_id else None
                if target is None:
                    target = text if text in names else fallback
                combo.blockSignals(True)
                combo.clear()
                combo.addItems(names)
                combo.setCurrentText(target)
                combo.blockSignals(False)
            name_lookup = {name.casefold(): spec_id for spec_id, name in by_id.items()}
            text = batch_mark.currentText().strip()
            batch_mark.blockSignals(True)
            batch_mark.clear()
            batch_mark.addItems(names)
            batch_mark.setCurrentText(text if text in names else (names[-1] if names else ""))
            batch_mark.blockSignals(False)

        def apply_search():
            needle = search.text().lower()
            for i in range(assignments.topLevelItemCount()):
                item = assignments.topLevelItem(i)
                item.setHidden(needle not in item.text(0).lower())

        def touched(ids, text):
            if rebuilding:
                return
            for identifier in ids:
                edited.add(identifier)
                draft_names[identifier] = str(text).strip()

        def rebuild():
            nonlocal chosen, rebuilding
            rebuilding = True
            chosen = [action.text() for action in menu.actions() if action.isChecked()]
            state = {**self.state, "identity_columns": chosen}
            state.pop("applied", None)
            plan = GroupPlan(self.raw, self.flags_frame(), state, self.reference)
            names = names_by_id()
            fallback = next(iter(names), "")
            assignments.clear()
            combos.clear()
            for measurement in plan.measurements:
                ids = [plan.ids[row] for row in measurement.rows]
                current = draft_names.get(ids[0]) if ids else None
                if current not in names:
                    current = next(
                        (names[original[identifier]] for identifier in ids if original.get(identifier) in names),
                        fallback,
                    )
                label = measurement.label.replace("\n", " / ")
                flags = ", ".join(dict.fromkeys(plan.head(plan.flags[row]) for row in measurement.rows))
                item = QTreeWidgetItem([label, ""])
                item.setData(0, Qt.ItemDataRole.UserRole, ids)
                item.setToolTip(0, f"{label}\n{len(ids):,} records · {flags}")
                assignments.addTopLevelItem(item)
                combo = ScrollSafeComboBox()
                combo.setEditable(True)
                combo.addItems([spec["name"] for spec in mark_specs() if spec["name"]])
                combo.setCurrentText(current if current else fallback)
                combo.currentTextChanged.connect(
                    lambda text, ids=ids: touched(ids, text))
                assignments.setItemWidget(item, 1, combo)
                combos.append((item, combo))
            picker.setText(" / ".join(chosen) or "Select grouping columns")
            apply_search()
            rebuilding = False

        def add_mark_value():
            used = {spec["id"] for spec in mark_specs()}
            index = 1
            while f"m{index}" in used:
                index += 1
            item = QTreeWidgetItem([f"Mark {index}", ""])
            item.setData(0, Qt.ItemDataRole.UserRole, f"m{index}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            marks.addTopLevelItem(item)
            marks.setCurrentItem(item)
            marks.editItem(item, 0)
            refresh_visible_columns()

        def delete_mark_value():
            item = marks.currentItem()
            if item is None or marks.topLevelItemCount() <= 1:
                return
            marks.takeTopLevelItem(marks.indexOfTopLevelItem(item))
            refresh_visible_columns()

        def assign_visible():
            name = batch_mark.currentText().strip()
            names = [spec["name"] for spec in mark_specs() if spec["name"]]
            if not name or name not in names:
                return
            targets = [(item,combo,('/'.join(dict.fromkeys((*combo.currentText().strip().split('/'),name)))
                                    if assign_mode.currentIndex() == 1 else name))
                       for item,combo in combos if not item.isHidden()]
            known = {n.casefold() for n in names}
            for _item,_combo,target in targets:
                if target.casefold() not in known:
                    spec_id = uuid4().hex
                    value = QTreeWidgetItem([target,''])
                    value.setData(0,Qt.ItemDataRole.UserRole,spec_id)
                    value.setFlags(value.flags() | Qt.ItemFlag.ItemIsEditable)
                    marks.addTopLevelItem(value)
                    known.add(target.casefold())
            refresh_visible_columns()
            for item, combo, target in targets:
                if item.isHidden():
                    continue
                touched(item.data(0, Qt.ItemDataRole.UserRole), target)
                combo.setCurrentText(target)

        def row_pressed(item, column):
            if column != 0 or item is None:
                return
            previous = anchor[0]
            if (QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
                    and previous is not None and previous is not item):
                source = next((combo for candidate, combo in combos if candidate is previous), None)
                if source is not None:
                    value = source.currentText().strip()
                    first, last = sorted((assignments.indexOfTopLevelItem(previous),
                                          assignments.indexOfTopLevelItem(item)))
                    for index in range(first, last + 1):
                        target = assignments.topLevelItem(index)
                        target_combo = assignments.itemWidget(target, 1)
                        if target.isHidden() or target_combo is None:
                            continue
                        touched(target.data(0, Qt.ItemDataRole.UserRole), value)
                        target_combo.setCurrentText(value)
            else:
                anchor[0] = item

        def validate():
            specs = mark_specs()
            names = [spec["name"] for spec in specs]
            if not specs or not all(names) or len({name.casefold() for name in names}) != len(names):
                QMessageBox.warning(dialog, "Marks", "Use one or more unique, non-empty Mark names.")
                return False
            return True

        def confirm():
            if validate():
                dialog.accept()

        marks.itemChanged.connect(lambda *_: refresh_visible_columns())
        add_mark.clicked.connect(add_mark_value)
        delete_mark.clicked.connect(delete_mark_value)
        apply_visible.clicked.connect(assign_visible)
        assignments.itemPressed.connect(row_pressed)
        search.textChanged.connect(apply_search)
        for action in menu.actions():
            action.toggled.connect(rebuild)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(confirm)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        refresh_visible_columns()
        rebuild()
        dialog.exec()
        if dialog.result() != QDialog.DialogCode.Accepted:
            return
        specs = mark_specs()
        fallback = specs[0]["id"]
        known = {spec["id"] for spec in specs}
        by_name = {spec["name"].casefold(): spec["id"] for spec in specs}
        generated = {}
        final = {}
        for item, combo in combos:
            ids = item.data(0, Qt.ItemDataRole.UserRole)
            text = combo.currentText().strip()
            key = text.casefold()
            mark_id = by_name.get(key)
            if mark_id is None and text:
                if key not in generated:
                    used = {spec["id"] for spec in specs} | set(generated.values())
                    index = len(specs) + 1
                    while f"m{index}" in used:
                        index += 1
                    generated[key] = f"m{index}"
                    specs.append({"id": generated[key], "name": text})
                mark_id = generated[key]
                by_name[key] = mark_id
            for identifier in ids:
                if mark_id is not None and identifier in edited:
                    final[identifier] = mark_id
                elif identifier in original:
                    previous = original[identifier]
                    final[identifier] = previous if previous in known else fallback
        rows = {}
        for identifier, mark_id in final.items():
            if mark_id != fallback:
                rows.setdefault(mark_id, []).append(identifier)
        old_names = {spec["id"]: spec["name"] for spec in self.state["mark_values"]}
        new_names = {spec["id"]: spec["name"] for spec in specs}
        renamed_marks = {old: new_names[key] for key, old in old_names.items() if key in new_names}
        renamed_groups = {}
        for key, old in old_names.items():
            new = new_names.get(key)
            if new is None or new == old:
                continue
            renamed_groups[old] = new
            for flag in dict.fromkeys(self.plan.flags):
                renamed_groups[f"{old} {self.plan.head(flag)}"] = f"{new} {self.plan.head(flag)}"
        for spec in self.state["filters"]:
            if spec.get("table") == "order" and spec.get("values") is not None:
                renames = {"Mark": renamed_marks, "Group": renamed_groups}.get(spec.get("column"), {})
                spec["values"] = [renames.get(value, value) for value in spec["values"]]
        self.state["identity_columns"] = chosen
        self.change("mark_values", [dict(spec) for spec in specs])
        self.change("mark_rows", {key: sorted(value) for key, value in rows.items()})

    def import_combined(self):
        matrix = clipboard_rows(QApplication.clipboard().text())
        if len(matrix) < 2:
            QMessageBox.warning(self, "Import combined", "Copy a table including its header first.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Assign combined-table columns")
        dialog.resize(640, 600)
        layout = QVBoxLayout(dialog)
        from .table_selection import RangeSelectionTableWidget
        table = RangeSelectionTableWidget(len(matrix[0]), 2)
        attach_copy_feedback(table)
        table.setHorizontalHeaderLabels(["Source column", "Destination"])
        pickers = []
        for i, name in enumerate(matrix[0]):
            table.setItem(i, 0, QTableWidgetItem(f"{i + 1}: {name or '(blank)'}"))
            picker = QComboBox()
            picker.addItems(["Ignore", "TestFlag", "Reference", "Raw Data"])
            picker.setCurrentText("TestFlag" if normalized(name) == "testflag" else "Raw Data" if name.strip() else "Ignore")
            pickers.append(picker)
            table.setCellWidget(i, 1, picker)
        table.setColumnWidth(0, 380)
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                frames = split_combined_table(matrix, [picker.currentText() for picker in pickers])
                self.combined_imported.emit(*frames)
            except ValueError as error:
                QMessageBox.warning(self, "Import combined", str(error))


def split_combined_table(matrix, destinations):
    output = []
    for role in ("Reference", "Raw Data", "TestFlag"):
        indices = [i for i, destination in enumerate(destinations) if destination == role]
        if not indices or (role == "TestFlag" and len(indices) != 1):
            raise ValueError("Choose Reference and Raw Data columns, and exactly one TestFlag column.")
        names = [str(matrix[0][i]).strip() for i in indices]
        if len(set(names)) != len(names):
            raise ValueError(f"Duplicate names in {role}; assign the Reference column separately.")
        frame = pd.DataFrame([[row[i] if i < len(row) else "" for i in indices] for row in matrix[1:]], columns=names)
        if role == "TestFlag":
            frame.columns = ["TestFlag"]
            for value in frame["TestFlag"]:
                flag_value(value)
        output.append(frame)
    return tuple(output)


def _group_boundary(plot, position, *, wafer=False):
    line = pg.InfiniteLine(position, angle=90, pen=pg.mkPen("#929292" if wafer else "#000000", width=1 if wafer else 2, style=Qt.PenStyle.DashLine))
    if not wafer and plot.palette().color(QPalette.ColorRole.Base).lightness() < 128:
        halo = pg.InfiniteLine(position, angle=90, pen=pg.mkPen("#eeeeee", width=4, style=Qt.PenStyle.DashLine))
        halo.setZValue(-10)
        plot.addItem(halo, ignoreBounds=True)
        line.contrast_halo = halo
    line.setZValue(-9 if not wafer else -10)
    line.setToolTip("Wafer boundary" if wafer else "Group boundary")
    plot.addItem(line, ignoreBounds=True)
    return line


def _combined_captions(plan, groups, starts, scope):
    memberships = {}
    for spec in plan.state["combined_groups"]:
        if scope in ("all", spec["id"]):
            for member in spec["members"]:
                memberships.setdefault(member, []).append(spec["name"])
    captions = []
    for start, end in zip(starts, starts[1:]):
        label = "\n".join(memberships.get(groups[start], ())) if start < end else ""
        if not label:
            continue
        if captions and captions[-1][1] == start + .5 and captions[-1][2] == label:
            captions[-1] = (captions[-1][0], end + .5, label)
        else:
            captions.append((start + .5, end + .5, label))
    return captions


def _group_wafer_captions(plan, show_wafers, options):
    spans, tooltips = [], []
    visible = set(plan.state["show_wafer_groups"])
    if plan.state["trend_order"] == "original" or not (show_wafers or (show_wafers is None and visible)):
        return spans, tooltips
    names = {normalized(column): column for column in plan.raw}
    fields = []
    for label, option, aliases in (
            ("Wafer ID", None, ("waferid", "wafer", "waferno")),
            ("Lot ID", "lot", ("lotid", "lot", "lotno")),
            ("PAD Name", "pad", ("padname", "pad"))):
        column = next((names[key] for key in aliases if key in names), None)
        if column is not None:
            values = plan.raw[column].fillna("").astype(str).str.strip().to_numpy()
            fields.append((label, option, values))
    offset = 0
    for span in plan.trend_spans():
        end = offset + len(span["rows"])
        if show_wafers or span["group"] in visible:
            labels, detail = [], []
            for label, option, values in fields:
                text = ", ".join(dict.fromkeys(values[row] or "(blank)" for row in span["rows"]))
                if option is None or options.get(option, True):
                    labels.append(f"{option.upper()}: {text}" if option else text)
                detail.append(f"{label}: {text}")
            spans.append((offset + .5, end + .5, "\n".join(labels)))
            tooltips.append("\n".join(detail))
        offset = end
    return spans, tooltips


def refresh_group_wafer_labels(plot, result, *, show_wafers=None, cache):
    """Update caption text in place when its options change without moving rows."""
    plan = result.group_plan
    key = plan, show_wafers
    if key not in cache:
        cache[key] = _group_wafer_captions(plan, show_wafers, plot._identity_labels)
    spans, tooltips = cache[key]
    die, groups, _old_spans = plot._group_tick_data
    plot._group_tick_data = die, groups, spans
    plot._wafer_axis.setVisible(bool(spans))
    plot._wafer_axis.setToolTip(" · ".join(tooltips))
    plot._refresh_group_axis()


def set_group_axes(plot, result, data, *, show_wafers=None):
    """Group axes; None uses per-Group visibility, bool overrides scoped plots."""
    plan = result.group_plan
    row_order = plan.state["trend_order"] == "original"
    rows = data["Source row"].tolist()
    groups = data["Group"].tolist()
    starts = [0] + [i for i in range(1, len(groups)) if groups[i] != groups[i - 1]] + [len(groups)]
    spans = [(start + .5, end + .5, plan.label(groups[start], multiline=True))
             for start, end in zip(starts, starts[1:]) if start < end]
    combined = [] if row_order else _combined_captions(plan, groups, starts, getattr(plot, "_combined_scope", None))
    if row_order:
        spans = []
    wafer_spans, wafer_tooltips = _group_wafer_captions(plan, show_wafers, getattr(plot, "_identity_labels", {}))
    die_column = result.die_column
    # Only this column is needed. Reading heterogeneous DataFrame rows here
    # rebuilds a Series for every plotted point, repeated across all panels.
    die_values = plan.raw[die_column].to_numpy() if die_column else None
    die = [str(die_values[row]) if die_values is not None else str(row + 1) for row in rows]
    plot._group_tick_data = (die, spans, wafer_spans)
    plot._group_spacing_plan = plan, getattr(plot, "_combined_scope", None) or "all"
    plot._combined_group_spans = combined
    for line in getattr(plot, "_group_boundaries", []):
        plot.removeItem(line)
        if hasattr(line, "contrast_halo"):
            plot.removeItem(line.contrast_halo)
    plot._group_boundaries = []
    if row_order:
        # Rows keep their input order, so the dashed lines must mark where the
        # wafer itself changes: a Lot or PAD change inside one wafer is not a
        # boundary the engineer can act on.
        wafers = {row: measurement.wafer for measurement in plan.measurements for row in measurement.rows}
        wafer_starts = [i + .5 for i in range(1, len(rows))
                        if wafers.get(rows[i]) != wafers.get(rows[i - 1])]
    else:
        wafer_starts = sorted({start for start, _, _ in spans[1:] + wafer_spans[1:]})
    boundaries = []
    for start in wafer_starts:
        index = int(start - .5)
        boundaries.append((start, row_order or groups[index] == groups[index - 1]))
    for name in ("group_boundaries", "wafer_boundaries"):
        previous = getattr(plot, name, None)
        if previous is not None:
            plot.removeItem(previous)
            setattr(plot, name, None)
    if len(boundaries) >= 24:
        wafers = [start for start, wafer in boundaries if wafer]
        groups_only = [start for start, wafer in boundaries if not wafer]
        dash = Qt.PenStyle.DashLine
        if wafers:
            plot.wafer_boundaries = plot.add_vertical_boundaries(wafers, pg.mkPen("#929292", width=1, style=dash))
        if groups_only:
            halo = (pg.mkPen("#eeeeee", width=4, style=dash)
                    if plot.palette().color(QPalette.ColorRole.Base).lightness() < 128 else None)
            plot.group_boundaries = plot.add_vertical_boundaries(groups_only, pg.mkPen("#000000", width=2, style=dash), halo=halo)
            plot.group_boundaries.setZValue(-9)
    else:
        plot._group_boundaries = [_group_boundary(plot, start, wafer=wafer) for start, wafer in boundaries]
    bottom = plot.getAxis("bottom")
    bottom.setHeight(40)
    plot.setLabel("bottom", "Die Seq")
    if not hasattr(plot, "_group_axis"):
        plot._group_axis = GroupLabelAxis()
        plot._group_axis.linkToView(plot.getViewBox())
        plot.getPlotItem().layout.addItem(plot._group_axis, 4, 1)
    if not hasattr(plot, "_wafer_axis"):
        plot._wafer_axis = GroupLabelAxis()
        plot._wafer_axis.linkToView(plot.getViewBox())
        layout = plot.getPlotItem().layout
        layout.removeItem(plot._group_axis)
        layout.addItem(plot._wafer_axis, 4, 1)
        layout.addItem(plot._group_axis, 5, 1)
    wafer_axis = plot._wafer_axis
    wafer_axis.setVisible(bool(wafer_spans))
    wafer_axis.boundaries = sorted({value for start, end, _ in wafer_spans for value in (start, end)})
    wafer_axis.update()
    wafer_axis.setStyle(tickLength=0, tickFont=plot.font(), tickTextOffset=3)
    wafer_axis.setPen(pg.mkPen(QColor(0, 0, 0, 0)))
    wafer_axis.setTextPen(bottom.textPen())
    wafer_axis.setToolTip(" · ".join(wafer_tooltips))
    axis = plot._group_axis
    axis.setVisible(not row_order)
    axis.boundaries = sorted({value for start, end, _ in spans for value in (start, end)})
    axis.update()
    axis.setStyle(tickLength=0, tickFont=plot.font(), tickTextOffset=3)
    axis.setHeight(0 if row_order else max((label.count("\n") + 1 for _, _, label in spans), default=2) * QFontMetrics(plot.font()).height() + 8)
    axis.setToolTip("" if row_order else "Groups: " + " · ".join(label for _, _, label in spans))
    axis.setPen(pg.mkPen(QColor(0, 0, 0, 0)))
    axis.setTextPen(bottom.textPen())
    combined_axis = getattr(plot, "_combined_group_axis", None)
    if combined and combined_axis is None:
        combined_axis = plot._combined_group_axis = GroupLabelAxis()
        combined_axis.linkToView(plot.getViewBox())
        plot.getPlotItem().layout.addItem(combined_axis, 6, 1)
        combined_axis.setPen(pg.mkPen(QColor(0, 0, 0, 0)))
    if combined_axis is not None:
        combined_axis.setVisible(bool(combined))
        combined_axis.setStyle(tickLength=0, tickFont=plot.font(), tickTextOffset=3)
        combined_axis.setTextPen(bottom.textPen())
        lines = max((label.count("\n") + 1 for _, _, label in combined), default=0)
        combined_axis.setHeight(lines * QFontMetrics(plot.font()).height() + 8 if lines else 0)
    if not hasattr(plot, "_refresh_group_axis"):
        def refresh(*_):
            die, spans, wafer_spans = plot._group_tick_data
            low, high = plot.getViewBox().viewRange()[0]
            spacing = getattr(plot, "_wafer_spacing", None)
            source_low, source_high = spacing.inverse([low, high]) if spacing is not None else (low, high)
            if spacing is not None:
                spans, wafer_spans = spacing.spans(spans), spacing.spans(wafer_spans)
            combined = plot._combined_group_spans
            if spacing is not None:
                combined = spacing.spans(combined)
            combined_axis = getattr(plot, "_combined_group_axis", None)
            label_axes = [(plot._group_axis, spans), (plot._wafer_axis, wafer_spans)]
            if combined_axis is not None:
                label_axes.append((combined_axis, combined))
            for target, captions in label_axes:
                target.boundaries = sorted({value for start, end, _ in captions for value in (start, end)})
                target.update()
            width = max(1., plot.getViewBox().sceneBoundingRect().width())
            scale = width / max(1e-9, high - low)
            metrics = QFontMetrics(plot.font())
            def sparse(candidates):
                kept, edge = [], -float("inf")
                for position, label in candidates:
                    pixel = (position - low) * scale
                    half = max((metrics.horizontalAdvance(line) for line in label.splitlines()), default=0) / 2
                    if label and pixel - half >= max(0, edge + 8) and pixel + half <= width:
                        kept.append((position, label))
                        edge = pixel + half
                return kept
            first, last = max(0, ceil(source_low) - 1), min(len(die) - 1, int(source_high) - 1)
            count = min(max(0, last - first + 1), max(2, int(width / 45)))
            indices = np.unique(np.linspace(first, last, count, dtype=int)) if count else []
            position = lambda value: float(spacing.forward(value)) if spacing is not None else value
            ticks = sparse([(position(int(i) + 1), die[i]) for i in indices])
            if count and not ticks:
                middle = (first + last) // 2
                ticks = sparse([(position(middle + 1), die[middle])])
            bottom.setTicks([ticks])
            labels = []
            for start, end, label in spans:
                start, end = max(low, start), min(high, end)
                if end > start:
                    # Thin whole Group labels at narrow widths instead of
                    # reducing every group to an indistinguishable ellipsis.
                    available = max(40, int(width / 2 - 8))
                    text = "\n".join(metrics.elidedText(line, Qt.TextElideMode.ElideMiddle, available)
                                     for line in label.splitlines())
                    labels.append(((start + end) / 2, text))
            plot._group_axis.setTicks([sparse(labels)])
            if combined_axis is not None:
                combined_labels = []
                for start, end, label in combined:
                    start, end = max(low, start), min(high, end)
                    available = int((end - start) * scale - 8)
                    if available >= 16:
                        text = "\n".join(metrics.elidedText(line, Qt.TextElideMode.ElideMiddle, available)
                                         for line in label.splitlines())
                        combined_labels.append(((start + end) / 2, text))
                combined_axis.setTicks([sparse(combined_labels)])
            wafer_labels = []
            for start, end, label in wafer_spans:
                start, end = max(low, start), min(high, end)
                available = int((end - start) * scale - 8)
                if available < 16 or not label:
                    continue
                values = label.splitlines()
                # Each identity stays inside its own wafer segment. Secondary
                # metadata is optional at narrow widths, never overlapped.
                text = [metrics.elidedText(values[0], Qt.TextElideMode.ElideMiddle, available)]
                text.extend(value for value in values[1:] if metrics.horizontalAdvance(value) <= available)
                wafer_labels.append(((start + end) / 2, "\n".join(text)))
            ticks = sparse(wafer_labels)
            plot._wafer_axis.setTicks([ticks])
            lines = max((text.count("\n") + 1 for _, text in ticks), default=0)
            plot._wafer_axis.setHeight(lines * metrics.height() + 8 if lines else 0)
        plot._refresh_group_axis = refresh
        plot.getViewBox().sigResized.connect(refresh)
        plot.getViewBox().sigRangeChanged.connect(refresh)
    plot._refresh_group_axis()


def draw_group_trend(plot, result, parameter, key="all", card_mode="raw", *, group_only=False, data=None, labels=None):
    """Append measurement spans; keep NaN gaps and the shared Trend chrome."""
    plot.clear()
    legend = place_legend_above_frame(plot)
    legend.setLabelTextColor("#30343b")
    legend.clear()
    legend.setZValue(10)
    if data is None:
        data = result.group_series(parameter, key, trend=True, card_mode=card_mode)
    plan = result.group_plan
    if labels is None:
        reference_label = "PMISH (Reference)" if result.match_type == "PMISH" else result.match_type
        labels = "PMISH", reference_label
    raw_label, reference_label = labels
    x = np.arange(1, len(data) + 1, dtype=float)
    reference = plot.plot(x, data["Reference"].to_numpy(float), pen=pg.mkPen("#ed7d31", width=TREND_LINE_WIDTH),
              symbol="o", symbolSize=TREND_MARKER_SIZE, symbolBrush="#ed7d31", symbolPen=None,
              name=escape(reference_label), connect="finite")
    reference.setZValue(5)  # Reference stays visible above overlapping Raw/Card curves.
    # Boundaries annotate the ordinal sequence; only missing observations break it.
    groups = data["Group"].tolist()
    starts = [0] + [i for i in range(1, len(groups)) if groups[i] != groups[i - 1]] + [len(groups)]
    trend = plot.plot(x, data["Trend value"].to_numpy(float),
              pen=pg.mkPen("#5b9bd5", width=TREND_LINE_WIDTH),
              symbol="o", symbolSize=TREND_MARKER_SIZE, symbolBrush="#5b9bd5", symbolPen=None,
              name=escape(raw_label), connect="finite")
    trend.opts["name"] = raw_label
    reference.opts["name"] = reference_label
    plot._match_trend_curves = (trend, reference)
    legend = place_legend_above_frame(plot)
    legend.setLabelTextColor("#30343b")
    offset, labels, boundaries, previous_group = 0, [], [], None
    group_axes = group_only or plan.state["trend_order"] == "original" or bool(getattr(plan, "scope_label", ""))
    # Group axes supply their own final boundaries. Do not create hundreds of
    # wafer lines only to remove them again below before the first paint.
    if not group_axes:
        for span in plan.trend_spans(key):
            if offset:
                if groups[offset] != previous_group:
                    boundaries.append(_group_boundary(plot, offset + .5))
                else:
                    line = _group_boundary(plot, offset + .5, wafer=True)
                    line.setToolTip("Wafer boundary")
                    boundaries.append(line)
            labels.append((offset + (len(span["rows"]) + 1) / 2,
                           measurement_caption(span["label"], getattr(plot, "_identity_labels", {}))))
            offset += len(span["rows"])
            previous_group = groups[offset - 1]
    plot._group_boundaries = boundaries
    die_column = result.die_column
    rows = data["Source row"].tolist()
    plot.set_point_rows(reference.scatter, rows)
    plot.set_point_rows(trend.scatter, rows)
    if "TEM Mean" in data:
        from .tem_match_ui import decorate_trend
        decorate_trend(plot, data, rows)
    die_values = plan.raw[die_column].to_numpy() if die_column else None
    die = [str(die_values[row]) if die_values is not None else str(row + 1) for row in rows]
    positions = np.unique(np.linspace(0, max(0, len(rows) - 1), min(24, len(rows)), dtype=int)) if rows else []
    # Keep long wafer labels sparse at realistic screen widths.
    major = [labels[i] for i in np.unique(np.linspace(0, len(labels) - 1, min(5, len(labels)), dtype=int))] if labels else []
    plot.getAxis("bottom").setTicks([[(int(i) + 1, die[i]) for i in positions]])
    plot.getAxis("bottom").setHeight(30)
    item = plot.getPlotItem()
    group_axis = getattr(plot, "_group_axis", None)
    if group_axis is None:
        group_axis = GroupLabelAxis()
        group_axis.linkToView(plot.getViewBox())
        group_axis.setStyle(tickLength=0)
        item.layout.addItem(group_axis, 4, 1)
        plot._group_axis = group_axis
    group_axis.setTicks([major])
    group_axis.boundaries = [float(i) + .5 for i in starts]
    group_axis.setHeight(52)
    pen = plot.getAxis("bottom").textPen()
    group_axis.setPen(pg.mkPen(QColor(0, 0, 0, 0)))
    group_axis.setTextPen(pen)
    plot.setLabel("bottom", "Measurement order · Die Seq")
    unavailable = data["Trend value"].isna().sum() if card_mode == "group" else 0
    title = parameter + (f" · {unavailable} unavailable/missing" if unavailable else "")
    plot.setLabel("left", title)
    if hasattr(plot, "set_scope_title"):
        plot.set_scope_title(title)
    else:
        plot.setTitle(title)
    if len(data):
        plot.set_auto_x_range((.5, len(data) + .5))
        plot.setXRange(.5, len(data) + .5, padding=0)
    if group_only or plan.state["trend_order"] == "original":
        set_group_axes(plot, result, data)
    elif getattr(plan, "scope_label", ""):
        set_group_axes(plot, result, data, show_wafers=True)
    return data


class _GroupTree(QTreeWidget):
    """Separate native check columns; names retain double-click editing."""
    def __init__(self, parent=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.setHeaderLabels(["Group", "Show Wafer"])
        self.setRootIsDecorated(False)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.setItemDelegate(_GroupNameDelegate(self))
        self._clear_anchor()
        self.model().modelReset.connect(self._clear_anchor)
        self.model().rowsRemoved.connect(self._clear_anchor)

    def _clear_anchor(self):
        self._anchor = self._pressed = None

    def mousePressEvent(self, event):
        self._pressed = self.itemAt(event.position().toPoint()) if event.button() == Qt.MouseButton.LeftButton else None
        self._column = self.columnAt(int(event.position().x()))
        self._before = self._pressed.data(self._column, Qt.ItemDataRole.CheckStateRole) if self._pressed else None
        self._shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self._pressed and self._shift and self._before is not None:
            self.setCurrentItem(self._pressed, self._column)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if event.button() != Qt.MouseButton.LeftButton or item is None or item is not self._pressed or self._before is None:
            super().mouseReleaseEvent(event)
            return
        column = self._column
        if self._shift and self._anchor is not None and self._anchor[1] == column:
            anchor = self.topLevelItem(self._anchor[0])
            state = anchor.checkState(column)
            first, last = sorted((self._anchor[0], self.indexOfTopLevelItem(item)))
            for row in range(first, last + 1):
                self.topLevelItem(row).setCheckState(column, state)
            event.accept()
        else:
            super().mouseReleaseEvent(event)
            if item.data(column, Qt.ItemDataRole.CheckStateRole) == self._before:
                item.setCheckState(column, Qt.CheckState.Unchecked if item.checkState(column) == Qt.CheckState.Checked else Qt.CheckState.Checked)
            self._anchor = (self.indexOfTopLevelItem(item), column)
        self._pressed = None


class _GroupNameDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        return super().createEditor(parent, option, index) if index.column() == 0 else None


class CombinedGroupDialog(QDialog):
    """Edit combined Group rows against fixed base Groups, committing on Apply."""
    def __init__(self, plan, parent=None):
        super().__init__(parent, objectName="combinedGroupEditor")
        self.setWindowTitle("Manage combined Groups")
        fit_window_to_screen(self, (720, 620), minimum=(520, 460))
        self.plan = plan
        self.groups = deepcopy(plan.state["combined_groups"])
        self.show_wafer_groups = set(plan.state["show_wafer_groups"])
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Base Groups (fixed)", objectName="panelTitle"))
        self.members = _GroupTree(objectName="combinedGroupMembers")
        self.members.setMinimumHeight(100)
        self.members.setMaximumHeight(240)
        keys = list(plan.group_keys)
        for spec in self.groups:
            keys.extend(key for key in spec["members"] if key not in keys)
        for key in keys:
            item = QTreeWidgetItem([plan.label(key) + (" · inactive" if not plan.rows(key) else ""), ""])
            item.setData(0, Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            self._set_wafer_checkbox(item, key)
            item.setSizeHint(0, QSize(0, 30))
            self.members.addTopLevelItem(item)
        self.members.setMinimumHeight(min(240, self.members.topLevelItemCount() * 36 + 44))
        layout.addWidget(self.members, 1)
        row_header = QHBoxLayout()
        row_header.addWidget(QLabel("Combined Groups", objectName="panelTitle"))
        row_header.addStretch()
        add = QPushButton("Add", objectName="addCombinedGroup")
        add.clicked.connect(self.add_group)
        row_header.addWidget(add)
        self.delete_button = QPushButton("Delete Group")
        self.delete_button.clicked.connect(self.delete_group)
        row_header.addWidget(self.delete_button)
        layout.addLayout(row_header)
        self.combined_list = _GroupTree(objectName="combinedGroupsList")
        self.combined_list.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed)
        for spec in self.groups:
            self._add_group_row(spec)
        layout.addWidget(self.combined_list, 2)
        self.error = QLabel("", objectName="hint")
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for tree in (self.members, self.combined_list):
            tree.viewport().installEventFilter(self)
        self.combined_list.currentItemChanged.connect(self.load_group)
        self.combined_list.itemSelectionChanged.connect(self._update_delete_button)
        self.combined_list.itemChanged.connect(self.edit_group)
        self.members.itemChanged.connect(self.update_members)
        if self.groups:
            self.combined_list.setCurrentItem(self.combined_list.topLevelItem(0))
        else:
            self.load_group()
        self._update_delete_button()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            for tree in (self.members, self.combined_list):
                if watched is tree.viewport() and tree.itemAt(event.position().toPoint()) is None:
                    self._clear_row_highlights()
                    return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._clear_row_highlights()
        super().mousePressEvent(event)

    def _clear_row_highlights(self):
        # The current combined Group still supplies the displayed membership checks.
        self.members.clearSelection()
        self.combined_list.clearSelection()

    def _update_delete_button(self):
        self.delete_button.setEnabled(bool(self.combined_list.selectedItems()))

    def _add_group_row(self, spec):
        item = QTreeWidgetItem([spec["name"], ""])
        item.setData(0, Qt.ItemDataRole.UserRole, spec["id"])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        item.setSizeHint(0, QSize(0, 34))
        self._set_wafer_checkbox(item, spec["id"])
        self.combined_list.addTopLevelItem(item)
        return item

    def _set_wafer_checkbox(self, item, key):
        item.setCheckState(1, Qt.CheckState.Checked if key in self.show_wafer_groups else Qt.CheckState.Unchecked)
        item.setToolTip(1, "Show Wafer ID, Lot ID and PAD Name in this Group's Trend and Bias plots. Apply to update.")

    def _update_wafer_checkbox(self, item):
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if item.checkState(1) == Qt.CheckState.Checked:
            self.show_wafer_groups.add(key)
        else:
            self.show_wafer_groups.discard(key)

    def _current_group(self):
        item = self.combined_list.currentItem()
        return next((s for s in self.groups if item is not None and s["id"] == item.data(0, Qt.ItemDataRole.UserRole)), None)

    def add_group(self):
        names = {self.plan.label(k).casefold() for k in self.plan.group_keys}
        names.update(s["name"].strip().casefold() for s in self.groups)
        number = 1
        while f"combined group {number}" in names:
            number += 1
        spec = {"id": "combined:" + uuid4().hex, "name": f"Combined Group {number}", "members": []}
        self.groups.append(spec)
        self.combined_list.setCurrentItem(self._add_group_row(spec))
        self.error.clear()

    def load_group(self, *_):
        spec = self._current_group()
        self.members._clear_anchor()
        with QSignalBlocker(self.members):
            for row in range(self.members.topLevelItemCount()):
                item = self.members.topLevelItem(row)
                if spec is None:
                    item.setData(0, Qt.ItemDataRole.CheckStateRole, None)
                else:
                    item.setCheckState(0, Qt.CheckState.Checked if item.data(0, Qt.ItemDataRole.UserRole) in spec["members"] else Qt.CheckState.Unchecked)

    def edit_group(self, item, column):
        if column == 1:
            self._update_wafer_checkbox(item)
            return
        spec = next(s for s in self.groups if s["id"] == item.data(0, Qt.ItemDataRole.UserRole))
        spec["name"] = item.text(0)
        self.error.clear()

    def update_members(self, item, column):
        if column == 1:
            self._update_wafer_checkbox(item)
            return
        spec = self._current_group()
        if spec is not None:
            spec["members"] = [self.members.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) for i in range(self.members.topLevelItemCount())
                               if self.members.topLevelItem(i).checkState(0) == Qt.CheckState.Checked]
            self.error.clear()

    def delete_group(self):
        selected = self.combined_list.selectedItems()
        if selected:
            item = selected[0]
            self.show_wafer_groups.discard(item.data(0, Qt.ItemDataRole.UserRole))
            self.groups = [spec for spec in self.groups if spec["id"] != item.data(0, Qt.ItemDataRole.UserRole)]
            self.combined_list.takeTopLevelItem(self.combined_list.indexOfTopLevelItem(item))
            self.error.clear()

    def accept(self):
        names = {self.plan.label(k).casefold() for k in self.plan.group_keys}
        for row, spec in enumerate(self.groups):
            name = spec["name"].strip()
            if not name or name.casefold() in names or len(set(spec["members"])) < 2:
                self.combined_list.setCurrentItem(self.combined_list.topLevelItem(row))
                self.error.setText("Use a unique, non-empty name and check at least two base Groups for each row.")
                return
            names.add(name.casefold())
        for spec in self.groups:
            spec["name"] = spec["name"].strip()
        super().accept()


class GroupPlotPage(QWidget):
    """Group scopes rendered through shared parameter blocks in one scroll area."""
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.workbook_window = parent
        self.result = None
        self._panels = {}
        self.plot_groups = {}
        self.parameter_sections = {}
        self.scopes = {}
        self.block_order = []
        self._restored = None
        self._render_pending = False
        layout = QVBoxLayout(self)
        self.card = QCheckBox("Apply All-parameter Card to Trend")
        self.card.setChecked(True)
        self.use_group_card = parent.group_controls.card
        self.use_group_card.setText("Apply Group Card to Trend")
        self.use_group_card.setParent(self)
        self.use_group_card.show()
        self.card.setToolTip("Use the Card fitted in All parameter plots. Mutually exclusive with Group Card; never applies two calibrations.")
        self.use_group_card.setToolTip("Use this Group plots block's fitted Card (combined Groups fit their own). Mutually exclusive with All-parameter Card.")
        self.use_group_card.toggled.connect(self.card_source_changed)
        self.status = QLabel(objectName="hint")
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status.setWordWrap(True)
        options = QHBoxLayout()
        for widget in (self.card, self.use_group_card):
            options.addWidget(widget)
        options.addWidget(self.status, 1)
        layout.addLayout(options)
        self.canvas = QWidget()
        self.plots = QVBoxLayout(self.canvas)
        self.plots.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.canvas)
        self.scroll.hide()
        layout.addWidget(self.scroll, 1)
        self.card.toggled.connect(self.trend_card_changed)

    def set_result(self, result):
        if result is None:
            self.result = None
            self.scopes.clear()
            self._panels.clear()
            self.plot_groups.clear()
            for section in self.parameter_sections.values():
                self.plots.removeWidget(section)
                section.deleteLater()
            self.parameter_sections.clear()
            self._render_pending = False
            self.scroll.hide()
            self.status.clear()
            return
        if self._restored is None and (self.result is None or self.result.result_mode != result.result_mode):
            self.card.blockSignals(True)
            self.card.setChecked(result.result_mode == "preview" and not self.use_group_card.isChecked())
            self.card.blockSignals(False)
        self.result = result
        plan = result.group_plan
        keys = list(plan.plot_group_keys) if plan.enabled else []
        self.scopes = {key: (plan.label(key), plan.rows(key)) for key in keys}
        self._restored = None
        if self.workbook_window.isVisible() and not self.isVisible():
            # Keep the latest result, not a queue of obsolete hidden redraws.
            # All scopes are still drawn on show/export; source analysis itself
            # remains current while the engineer edits another results tab.
            self._render_pending = True
            owner = self.workbook_window
            for key in self.scopes:
                for parameter in result.parameter_names:
                    owner._trend_card_state.setdefault(
                        (result.result_mode, f"group-plots:{key}:{parameter}"), self.card.isChecked() or self.use_group_card.isChecked())
            self._update_status()
            return
        self.render()

    def showEvent(self, event):
        super().showEvent(event)
        if self._render_pending:
            self.render()

    def _update_status(self):
        mode = "group" if self.use_group_card.isChecked() else "global"
        count = len(self.scopes) * len(self.result.parameter_names)
        self.status.setText(f"{count} plot blocks · Calibration: {mode} Card · Match fits only the displayed Group.")

    def card_source_changed(self, checked):
        controls = self.workbook_window.group_controls
        if controls._loading:
            return
        if checked:
            with QSignalBlocker(self.card):
                self.card.setChecked(False)
        controls.state["use_group_card"] = bool(checked)
        controls.state.setdefault("applied", {})["use_group_card"] = bool(checked)
        self.trend_card_changed(checked)

    def scope_label(self, key):
        return self.scopes[key][0]

    def render(self):
        if self.result is None:
            return
        self._render_pending = False
        scroll = self.scroll.verticalScrollBar().value()
        owner = self.workbook_window
        parameters = owner._reconciled_parameter_order(self.result.parameter_names)
        cells = [(key, parameter) for parameter in parameters for key in self.scopes]
        cells.sort(key=lambda cell: (parameters.index(cell[1]),
                                    self.block_order.index(cell) if cell in self.block_order else len(self.block_order)))
        mode = "group" if self.use_group_card.isChecked() else "global"
        visible = cells
        for cell in tuple(self._panels):
            if cell not in visible:
                panel = self._panels.pop(cell)[0]
                self.plot_groups.pop(cell, None)
                panel.parentWidget().layout().removeWidget(panel)
                panel.deleteLater()
        for parameter in tuple(self.parameter_sections):
            if parameter not in parameters or not self.scopes:
                section = self.parameter_sections.pop(parameter)
                self.plots.removeWidget(section)
                section.deleteLater()
        for parameter in parameters:
            if self.scopes and parameter not in self.parameter_sections:
                self.parameter_sections[parameter] = owner._create_parameter_section(parameter)
                self.plots.addWidget(self.parameter_sections[parameter])
        # A scope fits every mapped parameter. Prepare it once per Group for
        # this render, not once per Group × parameter; discard it next render
        # so edited sources/Card mode cannot reuse stale coefficients.
        scopes = {}
        for key, parameter in visible:
            section_layout = self.parameter_sections[parameter].layout()
            position = 1 + [cell for cell in visible if cell[1] == parameter].index((key, parameter))
            label, rows = self.scopes[key]
            show_wafers = key in self.result.group_plan.state["show_wafer_groups"]
            caption_settings = show_wafers
            if key not in scopes:
                scopes[key] = self.result.plot_scope(rows, local_card=mode == "group", label=label)
                scopes[key].group_plan.card_source_label = "Group Card" if mode == "group" else "All parameter plots Card"
            scoped = scopes[key]
            data = scoped.group_series(parameter, key, trend=True, card_mode="global")
            owner = self.workbook_window
            card_key = (self.result.result_mode, f"group-plots:{key}:{parameter}")
            trend_card = owner._trend_card_state.get(card_key, self.card.isChecked() or self.use_group_card.isChecked())
            card_issue = scoped.card_issues.get(parameter)
            signature = (label, mode, trend_card, caption_settings, scoped.group_plan.state["trend_order"], scoped.group_plan.trend_spans(key),
                         owner._selected_bias_views(), owner.workbook.mappings, self.result.result_mode, self.result.match_type, card_issue,
                         tuple(owner._plot_label_options["trend"].items()) if caption_settings else ())
            previous = self._panels.get((key, parameter))
            if previous is not None and previous[1].equals(data) and previous[2] == signature:
                section_layout.insertWidget(position, previous[0])
                continue
            block = self.plot_groups.get((key, parameter))
            if block is not None and (block["trend_card_key"][0] != self.result.result_mode
                    or block["workbook"].match_type != owner.workbook.match_type or tuple(block["plots"]) != tuple(
                    ["match", "trend"] + (["bias"] if owner.absolute_bias.isChecked() else [])
                    + (["bias-percent"] if owner.percent_bias.isChecked() else []))):
                section_layout.removeWidget(block["card"])
                block["card"].deleteLater()
                block = None
            if block is None:
                block = owner._create_plot_group(parameter, detail_key=f"group-plots:{key}:{parameter}")
                self.plot_groups[(key, parameter)] = block
                block["card"].workspace = self
                block["plot_area"].layoutChanged.connect(
                    lambda target=block: target["card"].setFixedHeight(54 + target["plot_scroll"].height()))
                checkbox = block["plots"]["trend"].card_checkbox
                checkbox.toggled.connect(lambda checked, target=block, name=parameter:
                    self.block_card_changed(name, target, checked))
            panel = block["card"]
            heading = panel.layout().itemAt(0).layout().itemAt(0).widget()
            heading.setText(f"⋮⋮  {label}")
            block.update(result=scoped, workbook=owner.workbook, group_scope=True, group_key=key,
                         fit_card=scoped.plot_fits[parameter], show_wafers=show_wafers)
            for plot in block["plots"].values():
                plot.clear()
            checkbox = block["plots"]["trend"].card_checkbox
            checkbox.blockSignals(True)
            checkbox.setChecked(trend_card)
            owner._trend_card_state[card_key] = trend_card
            checkbox.setToolTip(f"Apply the {'Group' if mode == 'group' else 'All parameter plots'} Card to Trend.")
            checkbox.blockSignals(False)
            owner._draw_parameter_group(parameter, block)
            wafers = [measurement.label.replace("\n", " / ") for measurement in scoped.group_plan.measurements
                      if set(measurement.rows) & set(scoped.source_rows)]
            block["note"].setText(f"{len(data):,} rows · {len(wafers)} Wafers · {mode} Card")
            if not np.isfinite(block["fit_card"].slope):
                block["note"].setText(block["note"].text() + " · Fit unavailable")
            if card_issue:
                block["note"].setText(block["note"].text() + " · Card unavailable")
            block["note"].setToolTip("\n".join(([card_issue] if card_issue else []) + wafers))
            panel.setFixedHeight(54 + block["plot_scroll"].height())
            section_layout.insertWidget(position, panel)
            self._panels[(key, parameter)] = (panel, data.copy(), deepcopy(signature))
        self.apply_parameter_order()
        self._update_status()
        self.scroll.show()
        self.scroll.verticalScrollBar().setValue(scroll)

    def block_card_changed(self, parameter, block, checked):
        self.workbook_window._trend_card_state[block["trend_card_key"]] = bool(checked)
        self.workbook_window._draw_trend_plot(parameter, block)
        self.workbook_window._decorate_sequence_plots(block)
        self.workbook_window._expand_parameter_group(block)
        self.changed.emit()

    def trend_card_changed(self, checked):
        if self.card.isChecked() and self.use_group_card.isChecked():
            with QSignalBlocker(self.use_group_card):
                self.use_group_card.setChecked(False)
            controls = self.workbook_window.group_controls
            controls.state["use_group_card"] = False
            controls.state.setdefault("applied", {})["use_group_card"] = False
        checked = self.card.isChecked() or self.use_group_card.isChecked()
        if self.result is not None:
            for key in self.scopes:
                for parameter in self.result.parameter_names:
                    self.workbook_window._trend_card_state[(self.result.result_mode, f"group-plots:{key}:{parameter}")] = bool(checked)
        self.render()
        self.changed.emit()

    def selection_state(self):
        return {"card": self.card.isChecked(),
                "block_order": [list(cell) for cell in self.block_order]}

    def clear_parameter_drop_previews(self):
        for section in self.parameter_sections.values():
            section._show_drop_position(None)
        for block in self.plot_groups.values():
            block["card"]._show_drop_position(None)

    def apply_parameter_order(self):
        for parameter in self.workbook_window._reconciled_parameter_order(self.parameter_sections):
            section = self.parameter_sections[parameter]
            self.plots.removeWidget(section)
            self.plots.addWidget(section)

    def move_parameter(self, source, target, *, before=True):
        lookup = {block["storage_key"]: cell for cell, block in self.plot_groups.items()}
        if source not in lookup or target not in lookup or source == target:
            return
        if lookup[source][1] != lookup[target][1]:
            return  # Group blocks stay inside their parameter section.
        cells = [(key, parameter) for parameter in self.result.parameter_names for key in self.scopes]
        ordered = [cell for cell in self.block_order if cell in cells] + [cell for cell in cells if cell not in self.block_order]
        cell, target_cell = lookup[source], lookup[target]
        ordered.remove(cell)
        ordered.insert(ordered.index(target_cell) + (not before), cell)
        self.block_order = ordered
        self.render()
        self.changed.emit()

    def restore_state(self, state):
        if not state:
            self._restored = None
            self.block_order = []
            return
        self._restored = deepcopy(state or {})
        self.block_order = [tuple(cell) for cell in self._restored.get("block_order", [])]
        self.card.blockSignals(True)
        self.card.setChecked(self._restored.get("card", True) and not self.use_group_card.isChecked())
        self.card.blockSignals(False)

    def page_image(self):
        if self._render_pending:
            self.render()
        image, scale = widget_to_qimage(self.canvas, 2)
        return image.copy(0, 0, image.width(), min(image.height(), round(self.plots.sizeHint().height() * scale)))
