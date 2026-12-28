"""Qt workspace for multi-parameter Reference/Raw card matching."""

from __future__ import annotations

from copy import deepcopy
from contextlib import nullcontext
from dataclasses import asdict, replace
from html import escape
import json
from io import StringIO
from pathlib import Path, PureWindowsPath
import re
from uuid import uuid4
import subprocess
import sys

import numpy as np
import pandas as pd
import pyqtgraph as pg
import pyqtgraph.exporters
from PyQt6 import sip
from .linked_refresh import with_workbook_bias, workbook_map_source
from .plotting.parameter_layout import ParameterPlotArea, normalize_plot_layouts
from PyQt6.QtCore import (
    QAbstractTableModel, QDateTime, QEasingCurve, QEvent, QMimeData, QModelIndex, QPoint, QRect, QRectF,
    QPropertyAnimation, QSignalBlocker, QSize, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QActionGroup, QBrush, QColor, QDrag, QKeySequence, QPainter,
    QFontMetrics, QFontMetricsF, QPalette, QPixmap, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTableWidgetItem,
    QTabBar,
    QTabWidget,
    QTimeEdit,
    QToolButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .appearance import TREND_LINE_WIDTH, TREND_MARKER_SIZE
from .appearance import (CORRELATION_FIT_COLOR, CORRELATION_POINT_COLOR,
                         fit_window_to_screen, help_title_label)
from . import dynamic_grr, file_dialogs
from .analysis_windows import LABELS as WINDOW_LABELS, scope_parts, validate_windows, window_entries, window_metadata
from .data import inspect_table, trim_trailing_blank_rows
from .excel_export import write_workbook
from .trend import MAGNITUDE_RATIO_LIMIT, ZOOM_BAR_Y_AXIS, parse_unit
from .diagnostics import get_logger
from .matching import MATCH_TYPES, MAX_ROWS, PARAMETER_UNITS, MatchWorkbook, ParameterMapping, extrema_sample_indices
from .match_groups import copy_group_state, group_state, por_group_defaults, row_ids, stage_rows_align, trim_match_raw_tail
from .match_wafer_statistics_page import MatchWaferStatisticsPage
from .measurements import compare_match_row_order
from .metadata_locks import is_metadata_column
from .match_group_ui import (CombinedGroupDialog, GroupControls, GroupPlotPage, ProjectedSheetModel,
                             draw_group_trend, refresh_group_wafer_labels, set_group_axes)
from .data_selection import DataSelectionDialog
from .plotting import InteractivePlotWidget, place_legend_above_frame
from .plotting.sequence_axis import DieSequenceAxis, SpanLabelAxis, WaferWidthSpinBox, space_wafer_plot
from .plotting.annotations import attach_point_hover, plain_y_axes, set_plot_statistics
from .plotting.identity_labels import plot_label_options
from .settings import (
    MAX_RECENT_WKBS, apply_theme, forget_recent_wkb, recent_wkb_paths, remember_recent_wkb,
)
from .sheet import DuplicateHeaderBanner, SheetModel, SheetView, column_letter
from .table_clipboard import attach_copy_feedback
from .table_selection import RangeSelectionTableView, RangeSelectionTableWidget
from .widgets import ScrollSafeComboBox, configure_date_calendar
from .window import WaferSelectionPanel
from .workspace_store import EXTENSIONS, MATCH_FILTER, WorkspaceSnapshot, file_revision, file_stamp, load_workspace, save_workspace
from .workspace_document import WkbDocument, commit_editors, local_snapshot, local_ui, recovery_decision, recovery_directory, writable_path
from .workbook_startup import AXIS_MODE_LABELS, analysis_settings as normalized_analysis_settings


PLOT_LIMIT = 20_000
_PARAMETER_MIME = "application/x-metrology-match-parameter"
LOGGER = get_logger()
DEFAULT_METRIC_HIGHLIGHTING = {"slope_min": .9, "slope_max": 1.1, "rsq_min": .9}
WORKBOOK_NAME_FIELDS = ("Project", "Layer", "Site", "Version")
MAPPING_UNIT_COLUMN = 13


def _mapping_choice_rows(selected):
    """Keep row order and repeated References; accept older Reference-keyed drafts."""
    if selected is None:
        return []
    if isinstance(selected, dict):
        if any(not isinstance(column, str) or not isinstance(state, dict)
               for column, state in selected.items()):
            raise ValueError("Invalid parameter mapping choices.")
        selected = [dict(state, reference_column=column) for column, state in selected.items()]
    if not isinstance(selected, (list, tuple)):
        raise ValueError("Invalid parameter mapping choices.")
    rows = []
    for choice in selected:
        state = dict(asdict(choice), checked=True) if isinstance(choice, ParameterMapping) else choice
        if (not isinstance(state, dict)
                or not isinstance(state.get("reference_column"), str)
                or not state["reference_column"].strip()
                or any(not isinstance(state.get(field, ""), str) for field in ("name", "raw_column"))
                or type(state.get("checked", False)) is not bool
                or type(state.get("auto_suggest", True)) is not bool
                or type(state.get("show_bias_limit", False)) is not bool):
            raise ValueError("Invalid parameter mapping choices.")
        limit = state.get("bias_limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float))
                                  or not np.isfinite(limit) or limit < 0):
            raise ValueError("Invalid parameter mapping Bias limit.")
        unit = state.get("unit")
        if unit is not None and (not isinstance(unit, str) or unit not in PARAMETER_UNITS):
            raise ValueError("Invalid parameter mapping unit.")
        rows.append(dict(state))
    return rows


def _metric_highlighting_limits(state=None):
    if state is not None and not isinstance(state, dict):
        raise ValueError("Invalid metric highlighting settings.")
    try:
        limits = {key: float((state or {}).get(key, default))
                  for key, default in DEFAULT_METRIC_HIGHLIGHTING.items()}
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("Invalid metric highlighting settings.") from error
    if (not all(np.isfinite(value) for value in limits.values())
            or not -1_000_000 <= limits["slope_min"] <= limits["slope_max"] <= 1_000_000
            or not 0 <= limits["rsq_min"] <= 1):
        raise ValueError("Slope minimum must not exceed maximum; R² minimum must be between 0 and 1.")
    return limits


def _metric_warning(field, value, limits):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if not np.isfinite(number):
        return ""
    if field == "Slope" and not limits["slope_min"] <= number <= limits["slope_max"]:
        return f"Slope is outside the accepted {limits['slope_min']:g}–{limits['slope_max']:g} range."
    if field == "R²" and number < limits["rsq_min"]:
        return f"R² is below {limits['rsq_min']:g}."
    return ""


def reveal_path_in_folder(path):
    """Open the platform file manager and reveal one existing file."""
    path = Path(path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer.exe", "/select,", str(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])
    return path


def _label(text, role="muted"):
    widget = QLabel(text)
    widget.setObjectName(role)
    return widget


def clipboard_frame(text):
    """Parse an Excel/CSV clipboard block while preserving identifiers as text."""
    if not text or not text.strip():
        raise ValueError("The clipboard does not contain a table.")
    delimiter = "\t" if "\t" in text.partition("\n")[0] else ","
    frame = pd.read_csv(StringIO(text), sep=delimiter, dtype=str, keep_default_na=False)
    if frame.empty or not len(frame.columns):
        raise ValueError("The clipboard table has headers but no data rows.")
    return frame


class _AnalysisWindowMenu(QMenu):
    """Names open one window; indicators choose which windows reopen together."""

    renameRequested = pyqtSignal(str)
    openRequested = pyqtSignal(str)
    deleteRequested = pyqtSignal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self._last_click = None
        self._ignore_release = False
        self._pending_action = None
        self._open_timer = QTimer(self, singleShot=True)
        self._open_timer.timeout.connect(self._open_pending)
        self.aboutToShow.connect(self._reset_click)
        self.aboutToHide.connect(self._cancel_open)
        self.setToolTipsVisible(True)

    def _reset_click(self):
        self._cancel_open()
        self._last_click = None
        self._ignore_release = False

    def _cancel_open(self):
        self._open_timer.stop()
        self._pending_action = None

    def _open_pending(self):
        action = self._pending_action
        if self.isVisible() and action is not None and action.isEnabled():
            scope = action.data()
            self.hide()
            self.openRequested.emit(scope)

    def _on_indicator(self, action, position):
        # Both application themes reserve the rightmost 35 logical pixels for
        # the menu indicator (theme*.qss). Text clicks must not toggle it.
        return position.x() >= self.actionGeometry(action).right() - 35

    def contextMenuEvent(self, event):
        action = self.actionAt(event.pos())
        if action is None or not action.isCheckable() or not action.isEnabled():
            return super().contextMenuEvent(event)
        self._cancel_open()
        context = QMenu(self)
        delete = context.addAction("Delete window…")
        if context.exec(event.globalPos()) is delete:
            self.hide()
            self.deleteRequested.emit(action.data())
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._ignore_release:
                self._ignore_release = False
                event.accept()
                return
            action = self.actionAt(event.position().toPoint())
            if action is not None and action.isCheckable() and action.isEnabled():
                self._cancel_open()
                self._last_click = (action, action.isChecked())
                if self._on_indicator(action, event.position().toPoint()):
                    action.trigger()
                else:
                    self._pending_action = action
                    # A short delay distinguishes opening from the existing
                    # double-click rename gesture without opening a ghost window.
                    self._open_timer.start(QApplication.doubleClickInterval())
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        action = self.actionAt(event.position().toPoint())
        if (event.button() == Qt.MouseButton.LeftButton and action is not None
                and action.isCheckable() and action.isEnabled()
                and not self._on_indicator(action, event.position().toPoint())):
            self._cancel_open()
            # Undo only the first click of this same gesture, not a different
            # item's earlier click. Renaming never changes its reopening choice.
            if self._last_click is not None and self._last_click[0] is action:
                action.setChecked(self._last_click[1])
            self._ignore_release = True
            self.hide()
            self.renameRequested.emit(action.data())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        action = self.activeAction()
        if (event.key() in (Qt.Key.Key_F2, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and action is not None
                and action.isCheckable() and action.isEnabled()):
            self._cancel_open()
            if event.key() == Qt.Key.Key_Space:
                action.trigger()
            else:
                self.hide()
                (self.renameRequested if event.key() == Qt.Key.Key_F2 else self.openRequested).emit(action.data())
            event.accept()
            return
        super().keyPressEvent(event)


class DataFrameModel(QAbstractTableModel):
    """Read-only, lazy Qt view over a DataFrame; no per-cell object cache."""

    @property
    def uniform_selection_flags(self):
        return (type(self).flags is QAbstractTableModel.flags
                and type(self).headerData is DataFrameModel.headerData)

    def __init__(self, frame=None, parent=None, *, quality_limits=None):
        super().__init__(parent)
        self.frame = frame if frame is not None else pd.DataFrame()
        self.quality_limits = _metric_highlighting_limits(quality_limits)

    def set_quality_limits(self, limits):
        self.quality_limits = dict(limits)
        if self.rowCount() and self.columnCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, self.columnCount() - 1),
                                  [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.ToolTipRole])

    def set_frame(self, frame):
        self.beginResetModel()
        self.frame = frame
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frame.columns)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        value = self.frame.iat[index.row(), index.column()]
        warning = self._quality_warning(index.column(), value)
        if role == Qt.ItemDataRole.BackgroundRole and warning:
            dark = QApplication.palette().color(
                QPalette.ColorRole.Base
            ).lightness() < 128
            return QBrush(QColor("#4a1822" if dark else "#fff0f1"))
        if role == Qt.ItemDataRole.ForegroundRole and warning:
            dark = QApplication.palette().color(
                QPalette.ColorRole.Base
            ).lightness() < 128
            return QBrush(QColor("#ffb4bd" if dark else "#a3132b"))
        if role == Qt.ItemDataRole.ToolTipRole and warning:
            return warning
        if role not in (
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.ToolTipRole,
        ):
            return None
        if pd.isna(value):
            return ""
        if isinstance(value, (float, np.floating)):
            return f"{value:.8g}"
        return str(value)

    def _quality_warning(self, column, value):
        return _metric_warning(str(self.frame.columns[column]), value, self.quality_limits)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return str(self.frame.columns[section])
        return str(section + 1)


class _WaferMetricsModel(DataFrameModel):
    checkedChanged = pyqtSignal(int, bool)

    @property
    def uniform_selection_flags(self):
        return (type(self).flags is _WaferMetricsModel.flags
                and type(self).headerData is _WaferMetricsModel.headerData)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and self.frame.columns[index.column()] == "Draw":
            if role == Qt.ItemDataRole.CheckStateRole:
                return Qt.CheckState.Checked if self.frame.iat[index.row(), index.column()] else Qt.CheckState.Unchecked
            if role == Qt.ItemDataRole.ToolTipRole:
                if pd.isna(self.frame.iloc[index.row()]["Slope"]):
                    return "Match unavailable: need at least two finite pairs with distinct Raw values."
                return "Click anywhere in this cell, or press Space, to toggle this measurement set's Match, Trend and Bias plots."
            return None
        return super().data(index, role)

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and self.frame.columns[index.column()] == "Draw" and pd.notna(self.frame.iloc[index.row()]["Slope"]):
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if (role != Qt.ItemDataRole.CheckStateRole or not index.isValid()
                or self.frame.columns[index.column()] != "Draw"
                or not self.flags(index) & Qt.ItemFlag.ItemIsUserCheckable):
            return False
        checked = value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        self.frame.iat[index.row(), index.column()] = checked
        self.dataChanged.emit(index, index, [role])
        self.checkedChanged.emit(index.row(), checked)
        return True


class _DrawCellDelegate(QStyledItemDelegate):
    """One centred indicator, with the whole cell as its mouse hit target."""

    def paint(self, painter, option, index):
        self.initStyleOption(option, index)
        option.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        side = 18
        rect = QRect(0, 0, side, side)
        rect.moveCenter(option.rect.center())
        dark = option.palette.color(QPalette.ColorRole.Base).lightness() < 128
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        checked = index.data(Qt.ItemDataRole.CheckStateRole) in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        border = "#9b8ea8" if dark else "#94a3b8"
        fill = "#1b1425" if dark else "#ffffff"
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not enabled:
            painter.setOpacity(.45)
        painter.setPen(pg.mkPen("#2563eb" if checked else border, width=1))
        painter.setBrush(QColor("#2563eb" if checked else fill))
        painter.drawRoundedRect(QRectF(rect).adjusted(.5, .5, -.5, -.5), 3, 3)
        if checked:
            painter.setPen(pg.mkPen("#ffffff", width=2))
            painter.drawLine(rect.left() + 4, rect.top() + 9, rect.left() + 7, rect.top() + 12)
            painter.drawLine(rect.left() + 7, rect.top() + 12, rect.left() + 13, rect.top() + 5)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if not index.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return False
        if event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() != Qt.MouseButton.LeftButton or not option.rect.contains(event.position().toPoint()):
                return False
        elif event.type() == QEvent.Type.KeyPress:
            if event.key() not in (Qt.Key.Key_Space, Qt.Key.Key_Select):
                return False
        else:
            return event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
        checked = index.data(Qt.ItemDataRole.CheckStateRole) in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        return model.setData(index, Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked,
                             Qt.ItemDataRole.CheckStateRole)


class _WaferMetricsView(RangeSelectionTableView):
    clearRequested = pyqtSignal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        header = self.horizontalHeader()
        self.uncheck_all = QToolButton(header.viewport(), objectName="waferUncheckAll")
        self.uncheck_all.setText("×")
        self.uncheck_all.setFixedSize(20, 20)
        self.uncheck_all.setAutoRaise(True)
        self.uncheck_all.setAccessibleName("Uncheck all")
        self.uncheck_all.setToolTip("Uncheck all\nRemove all Draw plots for this parameter. Data and point selection are unchanged.")
        self.uncheck_all.setEnabled(False)
        self.uncheck_all.hide()
        header.geometriesChanged.connect(self._position_uncheck_all)
        header.sectionResized.connect(self._position_uncheck_all)
        header.sectionMoved.connect(self._position_uncheck_all)

    def _position_uncheck_all(self, *_):
        header = self.horizontalHeader()
        column = next((i for i in range(header.count())
                       if self.model().headerData(i, Qt.Orientation.Horizontal) == "Draw"), -1)
        if column < 0 or header.isSectionHidden(column):
            self.uncheck_all.hide()
            return
        self.uncheck_all.move(header.sectionViewportPosition(column) + header.sectionSize(column) - 24,
                              (header.viewport().height() - self.uncheck_all.height()) // 2)
        self.uncheck_all.setVisible(header.viewport().rect().contains(self.uncheck_all.geometry()))

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self._position_uncheck_all()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.indexAt(event.position().toPoint()).isValid():
            self.clearRequested.emit()
        super().mousePressEvent(event)


class _ParameterDragHandle(QLabel):
    """Small keyboard-neutral pointer handle for reordering parameter cards."""

    def __init__(self, parameter, parent=None):
        super().__init__(f"⋮⋮  {parameter}", parent)
        self.parameter = parameter
        self._press_position = None
        self.setObjectName("parameterDragHandle")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("Drag to reorder this parameter.")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_position = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (
            self._press_position is not None
            and event.buttons() & Qt.MouseButton.LeftButton
            and (event.position().toPoint() - self._press_position).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            mime = QMimeData()
            mime.setData(_PARAMETER_MIME, self.parameter.encode("utf-8"))
            drag = QDrag(self)
            drag.setMimeData(mime)
            card = self.parentWidget()
            if card is not None:
                preview = card.grab()
                if preview.width() > 520:
                    preview = preview.scaledToWidth(
                        520, Qt.TransformationMode.SmoothTransformation
                    )
                ghost = QPixmap(preview.size())
                ghost.fill(Qt.GlobalColor.transparent)
                painter = QPainter(ghost)
                painter.setOpacity(0.72)
                painter.drawPixmap(0, 0, preview)
                painter.end()
                drag.setPixmap(ghost)
                drag.setHotSpot(QPoint(28, 22))
            drag.exec(Qt.DropAction.MoveAction)
            if hasattr(self.window(), "clear_parameter_drop_previews"):
                self.window().clear_parameter_drop_previews()
            self._press_position = None
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._press_position = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseReleaseEvent(event)


class _ParameterCard(QFrame):
    """Drop target that delegates order changes to the matching workspace."""

    def __init__(self, parameter, workspace):
        super().__init__(objectName="sheetCard")
        self.parameter = parameter
        self.workspace = workspace
        self.setAcceptDrops(True)
        self.setProperty("parameter", parameter)
        self._drop_indicator = QFrame(self)
        self._drop_indicator.setObjectName("parameterDropIndicator")
        self._drop_indicator.setFixedHeight(4)
        self._drop_indicator.hide()
        self._drop_effect = QGraphicsOpacityEffect(self._drop_indicator)
        self._drop_indicator.setGraphicsEffect(self._drop_effect)
        self._drop_animation = QPropertyAnimation(
            self._drop_effect, b"opacity", self
        )
        self._drop_animation.setDuration(180)
        self._drop_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(_PARAMETER_MIME):
            target = self._parameter_drop_target(event)
            position = target.mapFromGlobal(self.mapToGlobal(event.position().toPoint()))
            target._show_drop_position(position.y() < target.height() / 2)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(_PARAMETER_MIME):
            target = self._parameter_drop_target(event)
            position = target.mapFromGlobal(self.mapToGlobal(event.position().toPoint()))
            target._show_drop_position(position.y() < target.height() / 2)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if not event.mimeData().hasFormat(_PARAMETER_MIME):
            event.ignore()
            return
        parameter = bytes(event.mimeData().data(_PARAMETER_MIME)).decode("utf-8")
        target = self._parameter_drop_target(event)
        position = target.mapFromGlobal(self.mapToGlobal(event.position().toPoint()))
        before = position.y() < target.height() / 2
        target.workspace.clear_parameter_drop_previews()
        target.workspace.move_parameter(parameter, target.parameter, before=before)
        event.acceptProposedAction()

    def _parameter_drop_target(self, event):
        owner = getattr(self.workspace, "workbook_window", self.workspace)
        source = bytes(event.mimeData().data(_PARAMETER_MIME)).decode("utf-8")
        if source in owner.plot_groups:
            card = self
            while card is not None:
                if isinstance(card, _ParameterCard) and card.parameter in owner.plot_groups:
                    return card
                card = card.parentWidget()
        return self

    def dragLeaveEvent(self, event):
        self.workspace.clear_parameter_drop_previews()
        super().dragLeaveEvent(event)

    def _show_drop_position(self, before):
        value = "" if before is None else ("before" if before else "after")
        if self.property("dropPosition") == value:
            return
        self.setProperty("dropPosition", value)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()
        self._drop_animation.stop()
        if before is None:
            self._drop_indicator.hide()
            return
        self._place_drop_indicator(before)
        self._drop_effect.setOpacity(0.2)
        self._drop_indicator.show()
        self._drop_indicator.raise_()
        self._drop_animation.setStartValue(0.2)
        self._drop_animation.setEndValue(1.0)
        self._drop_animation.start()

    def _place_drop_indicator(self, before):
        margin = 12
        y = 0 if before else max(0, self.height() - 4)
        self._drop_indicator.setGeometry(
            margin, y, max(0, self.width() - 2 * margin), 4
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        position = self.property("dropPosition")
        if position in {"before", "after"}:
            self._place_drop_indicator(position == "before")


class _MatchPlotWidget(InteractivePlotWidget):
    """Match plot with a reserved title-and-fit row above the data area."""

    HEADER_HEIGHT = 46

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        plot = self.getPlotItem()
        plot.setTitle(None)
        plot.layout.setRowFixedHeight(0, self.HEADER_HEIGHT)

        self.heading = QWidget(self)
        heading_layout = QHBoxLayout(self.heading)
        heading_layout.setContentsMargins(42, 0, 8, 0)
        heading_layout.setSpacing(8)
        self.title_label = QLabel(objectName="matchPlotTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.formula_label = QLabel(objectName="matchPlotFormula")
        self.formula_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.formula_label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.formula_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        heading_layout.addWidget(self.title_label, 3)
        heading_layout.addWidget(self.formula_label, 2)

    def set_match_heading(self, title, formula):
        self.title_label.setText(str(title))
        self.formula_label.setText(str(formula))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "heading"):
            return
        self.heading.setGeometry(0, 0, self.width(), self.HEADER_HEIGHT)
        self.heading.raise_()


class _TrendPlotWidget(InteractivePlotWidget):
    """Trend plot with its legend in the header row and a Card toggle above it."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._right_curve = None
        self.clear = self._clear_trend_items
        item = self.getPlotItem()
        # The legend is the only layout item in the header row; the title moves
        # into an overlay label (same pattern as the Match plot heading) because
        # sharing one layout cell makes Qt warn on every redraw.
        item.setTitle(None)
        item.layout.removeItem(item.titleLabel)
        item.layout.setRowFixedHeight(0, _MatchPlotWidget.HEADER_HEIGHT)
        self.title_label = QLabel(objectName="trendPlotTitle", parent=self)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        title_font = self.title_label.font()
        title_font.setPointSizeF(11.0)
        self.title_label.setFont(title_font)
        self.card_checkbox = QCheckBox("Calibration", self)
        self.card_checkbox.setObjectName("trendCardToggle")
        self.card_checkbox.setToolTip(
            "Show calibrated values for this parameter. Uncheck to show raw data."
        )
        self.card_checkbox.adjustSize()

    def bind_legend_visibility(self, hidden, key):
        # Single-wafer and group refreshes can replace the entire plot widget.
        self._hidden_trends = hidden
        self._trend_key = key
        place_legend_above_frame(self).sigSampleClicked.connect(self._legend_clicked)

    def _legend_clicked(self, curve):
        # Both renderers store raw then reference, regardless of legend order.
        for role, item in enumerate(self._match_trend_curves):
            if item is curve:
                key = (self._trend_key, role)
                if item.isVisible():
                    self._hidden_trends.discard(key)
                else:
                    self._hidden_trends.add(key)
                break

    def _return_reference_to_primary(self):
        if self._right_curve is not None:
            self.secondary_views[0].removeItem(self._right_curve)
            self.view_box.addItem(self._right_curve)
            self._right_curve = None

    def _clear_trend_items(self):
        self._return_reference_to_primary()
        self.getPlotItem().clear()
        self._match_trend_curves = ()

    def set_dual_y_axes(self, enabled, title, labels):
        curves = getattr(self, "_match_trend_curves", ())
        for role, curve in enumerate(curves):
            if (self._trend_key, role) in self._hidden_trends:
                curve.hide()
        if enabled and len(curves) == 2:
            color = "#ed7d31"
            if self.secondary_views:
                right = self.secondary_views[0]
                axis = self.secondary_axes[0]
                right.show()
                axis.setStyle(showValues=True, tickLength=-5, autoExpandTextSpace=True)
                axis.setWidth(None)
                axis.setMinimumWidth(70)
                axis.setPen(pg.mkPen(color))
                axis.setTextPen(pg.mkPen(color))
                axis.setLabel(escape(labels[1]), color=color)
            else:
                right = self.add_secondary_axis(escape(labels[1]), color, above_primary=True)
                right.setMouseEnabled(x=False, y=False)
                right.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            if self._right_curve is not curves[1]:
                self._return_reference_to_primary()
                self._right_curve = curves[1]
                self.view_box.removeItem(self._right_curve)
                right.addItem(self._right_curve)
                right.enableAutoRange(axis=right.YAxis)
                self.view_box.enableAutoRange(axis=self.view_box.YAxis)
            self.setLabel("left", escape(labels[0]), color="#5b9bd5")
        else:
            changed = self._right_curve is not None
            self._return_reference_to_primary()
            if self.secondary_views:
                self.secondary_views[0].hide()
                axis = self.secondary_axes[0]
                axis.setLabel(None)
                axis.setMinimumWidth(0)
                self._frame_axes(0)
            self.setLabel("left", title, color="#30343b")
            if changed:
                self.view_box.enableAutoRange(axis=self.view_box.YAxis)

    def set_scope_title(self, title):
        self._scope_title = title
        self._refresh_scope_title()

    def _refresh_scope_title(self):
        if not hasattr(self, "_scope_title"):
            return
        # Caption and Card occupy the first header row; the legend has its own
        # row underneath. Reserve horizontal room for the Card, not the legend.
        reserve = self.card_checkbox.width() + 20
        available = int(max(40, self.width() - 2 * reserve - 40))
        self.title_label.setGeometry(0, 0, self.width(), self.title_label.fontMetrics().height() + 4)
        self.title_label.setText(QFontMetrics(self.title_label.font()).elidedText(
            self._scope_title, Qt.TextElideMode.ElideMiddle, available
        ))
        self.title_label.setToolTip(self._scope_title)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "card_checkbox"):
            return
        self.card_checkbox.adjustSize()
        self.card_checkbox.move(
            max(8, self.width() - self.card_checkbox.width() - 12),
            8,
        )
        self.card_checkbox.raise_()
        self.title_label.raise_()
        self._refresh_scope_title()


class MatchingWindow(QMainWindow):
    """Build Preview or Final results from one row-aligned matching workbook."""
    workspace_type = "match_workbook"

    def __init__(self, wafer_window_factory=None, dynamic_window_factory=None,
                 correlation_window_factory=None):
        super().__init__()
        self.setWindowTitle("Match Workbook")
        fit_window_to_screen(self, (1520, 930), minimum=(1050, 700))
        apply_theme(self)
        self.reference_frame = pd.DataFrame()
        self.raw_frame = pd.DataFrame()
        self.final_match_frame = pd.DataFrame()
        self.preview_frame = pd.DataFrame()
        self.final_frame = pd.DataFrame()
        self.preview_map_frame = None
        self.final_map_frame = None
        self.preview_dynamic_frame = None
        self.final_dynamic_frame = None
        self.workbook = None
        self.workbook_path = None
        self._filename_fields = {}
        self._raw_legend = ""
        self.result = None
        self._removed_mapping_columns = set()
        self._mapping_candidates = ()
        # One fitted result per result mode, keyed on the exact inputs it read.
        self._result_cache = {}
        self._analysis_current = False
        self._group_only_pending = False
        self._primary_bias_mode = "absolute"
        self._auto_run_enabled = False
        self._auto_run_pending = False
        self._raw_keyboard_timer = QTimer(self, interval=120, singleShot=True)
        self._raw_keyboard_timer.timeout.connect(self._run_paste_analysis)
        self._pending_auto_view_state = None
        self._loading_input_sheets = False
        self._input_sheet_errors = {"reference": "", "raw": "", "final_raw": ""}
        self._selection_columns_missing = set()
        self._parameter_order = []
        self._displayed_raw_mode = "preview"
        self._raw_sources = {"preview": "No data", "final": "No data"}
        self._trend_card_state = {}
        self._hidden_trends = set()
        self._statistics_state = {}
        self._plot_layout_states = {}
        self._single_wafer_checks = {"preview": {}, "final": {}}
        self._wafer_panel_states = {"preview": {}, "final": {}}
        self._wafer_panel_source = None
        self._wafer_panel_choice = None
        self._wafer_panel_items = None
        self._wafer_measurements = []
        self._wafer_panel_actions = {}
        self._plot_label_options = plot_label_options()
        self._plot_layout_identity_timer = QTimer(self)
        self._plot_layout_identity_timer.setSingleShot(True)
        self._plot_layout_identity_timer.setInterval(150)
        self._plot_layout_identity_timer.timeout.connect(lambda: self.document.refresh_identity())
        self._wafer_window_factory = wafer_window_factory or self._default_wafer_window_factory
        self._dynamic_window_factory = (
            dynamic_window_factory or self._default_dynamic_window_factory
        )
        self._correlation_window_factory = (
            correlation_window_factory or self._default_correlation_window_factory
        )
        self._map_selection_states = {"preview": None, "final": None}
        self._dynamic_selection_states = {"preview": None, "final": None}
        self._grr_scope = None
        self._saved_grr_report = None
        self._correlation_selection_states = {
            "preview": None, "final": None
        }
        self._stage_windows = []
        self._syncing_stage_windows = False
        self._stage_sync_inputs = None
        from .background_task import LatestTask
        from .linked_refresh import prepare_linked_sources
        self._linked_generation = 0
        self._linked_result = None
        self._linked_queue = []
        self._queued_stage_inputs = None
        self._linked_update_pending = False
        self._background_stage_refresh = False
        self._main_plot_refresh = None
        self._defer_main_wafer_metrics = False
        self._main_plot_timer = QTimer(self, interval=1, singleShot=True)
        self._main_plot_timer.timeout.connect(self._render_main_plot_step)
        self._linked_prepare_timer = QTimer(self, interval=10, singleShot=True)
        self._linked_prepare_timer.timeout.connect(self.queue_stage_refresh)
        self._linked_commit_timer = QTimer(self, interval=5, singleShot=True)
        self._linked_commit_timer.timeout.connect(self._commit_linked_step)
        self._linked_task = LatestTask(prepare_linked_sources, self._publish_linked_refresh,
                                       self._linked_refresh_error, self)
        self._stage_plot_cache = {}
        self._stage_window_context = {}
        self._workspace_states = {}
        self._workspace_frames = {}
        self._spectra_windows = {}
        self._bias_die_maps = {}
        from .plotting.selection import DataPointEdits
        self._chart_edits = DataPointEdits(self._change_chart_checks, self._set_chart_flags,
                                           self._chart_records, flag_values=self.test_flag_values)
        self._recovered_children = {}
        self.second_axis_ratio = MAGNITUDE_RATIO_LIMIT
        self.metric_highlighting = _metric_highlighting_limits()
        self.trend_axis_mode = "auto"
        self._recent_wkb_paths = list(recent_wkb_paths())
        self.reference_model = SheetModel()
        self.raw_model = SheetModel()
        self.final_raw_model = SheetModel()
        self.group_controls = GroupControls(self, wafer_radius_order=True, initial_state=por_group_defaults())
        self._group_proxies = {"reference": ProjectedSheetModel(self.reference_model, self),
                               "preview": ProjectedSheetModel(self.raw_model, self),
                               "final": ProjectedSheetModel(self.final_raw_model, self)}
        self.preview_model = DataFrameModel(parent=self)
        self.final_model = DataFrameModel(parent=self)
        self.summary_model = DataFrameModel(parent=self)
        self._build_ui()
        self.group_controls.changed.connect(self._group_controls_changed)
        self.group_controls.apply_requested.connect(self._apply_group_clicked)
        self.group_controls.combined_imported.connect(self._import_group_frames)
        self.reference_model.changed.connect(
            lambda: self._input_sheet_changed("reference")
        )
        self.raw_model.changed.connect(lambda: self._input_sheet_changed("raw"))
        self.final_raw_model.changed.connect(
            lambda: self._input_sheet_changed("final_raw")
        )
        self.raw_view.table_pasted.connect(self._raw_table_pasted)
        self._update_state()
        self.document = WkbDocument(self)
        self.document.mark_clean()
        self._initial_layout_pending = True

    def showEvent(self, event):
        super().showEvent(event)
        if self._initial_layout_pending:
            self._initial_layout_pending = False
            document = self.document
            if document.path is None and not document.forced_dirty and not document.untrusted_recovery:
                # Qt resolves the initial splitter geometry only on first show.
                # Accept that geometry alone, never pre-show data/settings edits.
                baseline = document.baseline
                layout = {**baseline.states["match"], "setup_splitter_sizes": self.setup_splitter.sizes()}
                document.baseline = replace(baseline, states={**baseline.states, "match": layout})
                document.refresh_identity()

    def _input_sheet_models(self):
        return (("reference", self.reference_model), ("raw", self.raw_model),
                ("final_match_raw", self.final_raw_model))

    def _restore_input_locks(self, ui):
        saved = ui.get("metadata_locks", {})
        if not isinstance(saved, dict):
            saved = {}
        for name, model in self._input_sheet_models():
            columns = saved.get(name)
            if not isinstance(columns, (list, tuple)):
                columns = ()
            model.set_clipboard_locks(column for column in columns
                                      if isinstance(column, str) and is_metadata_column(column))

    def workspace_snapshot(self, *, include_drafts=False, readonly=False, validate=True):
        """Capture document state; read-only views are for immediate GUI-thread comparison only."""
        capture = (lambda value: value) if readonly else deepcopy
        frames = {"reference": self.reference_model.document_frame(),
                  "raw": self.raw_model.document_frame(),
                  "test_flags": self.group_controls.flags_frame(),
                  "final_match_raw": self.final_raw_model.document_frame()}
        if not len(frames["final_match_raw"].columns):
            del frames["final_match_raw"]
        for name, frame in (("preview_raw", self.preview_frame), ("final_raw", self.final_frame),
                            ("preview_map", self.preview_map_frame), ("final_map", self.final_map_frame),
                            ("preview_dynamic", self.preview_dynamic_frame), ("final_dynamic", self.final_dynamic_frame)):
            if frame is not None and (not frame.empty or name.endswith(("map", "dynamic"))):
                frames[name] = frame
        frames.update(self._workspace_frames)
        try:
            mappings = [asdict(m)
                        for m in self.selected_mappings()]
        except ValueError:
            mappings = []  # Incomplete mapping choices are retained in match_ui.
        state = {"match_type": self.match_type.currentText(), "result_mode": self.result_mode.currentText().lower(),
                 "bias_mode": self._primary_bias_mode, "bias_views": self._selected_bias_views(),
                 "bias_limit": self._default_bias_limit,
                 "setup_splitter_sizes": self.setup_splitter.sizes(), "parameter_order": list(self.parameter_order()),
                 "mappings": mappings, "workspace_selections": {"map": self._map_selection_states,
                                                                   "dynamic": self._dynamic_selection_states},
                 "correlation_selections": self._correlation_selection_states,
                 "trend_axis_settings": {"ratio": self.second_axis_ratio, "mode": self.trend_axis_mode},
                 "grouping_state": capture(self.group_controls.state),
                 "draft": not (self._analysis_current or self._group_only_pending) or self.result is None or not mappings or bool(any(self._input_sheet_errors.values()))}
        ui = {"mapping_choices": self._mapping_state(),
              "removed_mapping_columns": sorted(self._removed_mapping_columns),
              "metric_highlighting": dict(self.metric_highlighting),
              "single_wafer_checks": capture(self._single_wafer_checks),
              "wafer_panel": capture(self._wafer_panel_states),
              "group_plots": self.group_plot_page.selection_state(),
              "plot_layouts": capture(self._plot_layout_states),
              "wafer_statistics_plot_type": self.match_statistics_page.plot_type,
              "wafer_statistics_zoom_bar_y_axis": self.match_statistics_page.zoom_bar_y_axis,
              "trend_dual_y_axes": self.trend_dual_y_axes_action.isChecked(),
              "plot_labels": capture(self._plot_label_options),
              "filename_fields": dict(self._filename_fields),
              "raw_legend": self._raw_legend,
              "expand_wafer_ids": self.expand_wafer_ids.isChecked(),
              "wafer_width": self.wafer_width.value(),
              "trend_cards": [[list(key), value] for key, value in self._trend_card_state.items()],
              "statistics": [[list(key), value] for key, value in self._statistics_state.items()]}
        if self._grr_scope is not None:
            ui["grr_scope"] = self._grr_scope
        locks = {name: sorted(model.clipboard_locks) for name, model in self._input_sheet_models()
                 if model.clipboard_locks}
        if locks:
            ui["metadata_locks"] = locks
        snapshot = WorkspaceSnapshot("match_workbook", frames,
                                     {"match": state, "match_ui": ui, **capture(self._workspace_states)})
        if validate and not state["draft"]:
            try:
                MatchWorkbook.from_snapshot(snapshot)
            except (ValueError, TypeError):
                state["draft"] = True  # Row counts/mappings may be mid-edit after a previous run.
        if include_drafts:
            for child in self._stage_windows:
                context = self._stage_window_context.get(child)
                if context and hasattr(child, "workspace_snapshot"):
                    scope = getattr(child, "_managed_scope", ".".join(context))
                    draft = child.workspace_snapshot()
                    snapshot.states[scope] = {"ui": draft.states["ui"], "workspace_type": draft.workspace_type,
                                              "window": dict(window_metadata(scope, self._workspace_states.get(scope, {}))),
                                              "data_override": True,
                                              "analysis_states": {key: deepcopy(value) for key, value in draft.states.items() if key != "ui"}}
                    for name, frame in draft.frames.items():
                        snapshot.frames[f"{scope}.{name}"] = frame
        if self._spectra_windows:
            from .spectra_workbook import snapshot as spectra_snapshot
        for scope, child in self._spectra_windows.items():
            draft = spectra_snapshot(child)
            snapshot.states[scope] = {"window": dict(window_metadata(scope, self._workspace_states.get(scope, {}))),
                                      "ui": draft.states["ui"], "workspace_type": "spectra_viewer", "data_override": True}
            snapshot.frames[f"{scope}.spectra"] = draft.frames["spectra"]
        return snapshot

    def _accepted_workspace_state(self):
        return {name: deepcopy(getattr(self, name)) for name in (
            "preview_map_frame", "final_map_frame", "preview_dynamic_frame", "final_dynamic_frame",
            "_map_selection_states", "_dynamic_selection_states", "_correlation_selection_states",
            "_workspace_states", "_workspace_frames")}

    def _restore_accepted_workspace_state(self, state):
        for name, value in state.items():
            setattr(self, name, value)

    def restore_workspace(self, snapshot, *, analysis_settings=None):
        if snapshot.workspace_type != self.workspace_type:
            raise ValueError("This WKB is not a Match Workbook.")
        validate_windows(snapshot.states)
        group_state(snapshot.states["match"].get("grouping_state"))
        metric_limits = _metric_highlighting_limits(snapshot.states.get("match_ui", {}).get("metric_highlighting"))
        plot_layouts = normalize_plot_layouts(snapshot.states.get("match_ui", {}).get("plot_layouts"))
        statistics_plot_type = snapshot.states.get("match_ui", {}).get(
            "wafer_statistics_plot_type", MatchWaferStatisticsPage.DEFAULT_PLOT_TYPE,
        )
        if not isinstance(statistics_plot_type, str) or statistics_plot_type not in MatchWaferStatisticsPage.PLOT_TYPES:
            raise ValueError("Invalid Wafer Mean / Sigma plot type.")
        ui = snapshot.states.get("match_ui", {})
        dual_y_axes = ui.get("trend_dual_y_axes", False)
        if type(dual_y_axes) is not bool:
            raise ValueError("Invalid Trend dual Y axes setting.")
        labels = plot_label_options(ui.get("plot_labels"))
        filename_fields = ui.get("filename_fields", {})
        if (not isinstance(filename_fields, dict) or set(filename_fields) - set(WORKBOOK_NAME_FIELDS)
                or any(not isinstance(value, str) for value in filename_fields.values())):
            raise ValueError("Invalid workbook filename fields.")
        raw_legend = ui.get("raw_legend", "")
        if not isinstance(raw_legend, str):
            raise ValueError("Invalid Raw legend.")
        expanded = snapshot.states.get("match_ui", {}).get("expand_wafer_ids", False)
        if type(expanded) is not bool:
            raise ValueError("Invalid Expand Wafers setting.")
        wafer_width = ui.get("wafer_width", 0)
        if type(wafer_width) is not int or not 0 <= wafer_width <= WaferWidthSpinBox.MAXIMUM:
            raise ValueError("Invalid Wafer width setting.")
        removed = snapshot.states.get("match_ui", {}).get("removed_mapping_columns", [])
        if not isinstance(removed, list) or any(not isinstance(name, str) for name in removed):
            raise ValueError("Invalid removed parameter mappings.")
        mapping_choices = snapshot.states.get("match_ui", {}).get("mapping_choices")
        if mapping_choices is not None:
            _mapping_choice_rows(mapping_choices)
        checks = snapshot.states.get("match_ui", {}).get("single_wafer_checks", {})
        if not isinstance(checks, dict) or set(checks) - {"preview", "final"}:
            raise ValueError("Invalid single-wafer plot selection.")
        for selections in checks.values():
            if not isinstance(selections, dict) or any(
                not isinstance(name, str) or not isinstance(labels, list)
                or any(not isinstance(label, str) for label in labels)
                for name, labels in selections.items()
            ):
                raise ValueError("Invalid single-wafer plot selection.")
        wafer_states = snapshot.states.get("match_ui", {}).get("wafer_panel", {})
        if not isinstance(wafer_states, dict) or set(wafer_states) - {"preview", "final"}:
            raise ValueError("Invalid Wafers panel settings.")
        for choices in wafer_states.values():
            if not isinstance(choices, dict):
                raise ValueError("Invalid Wafers panel settings.")
            groups, die = choices.get("group_columns", []), choices.get("die_column")
            threshold = choices.get("min_records", 0)
            disabled = choices.get("disabled_wafers", [])
            if (not isinstance(groups, list) or any(not isinstance(c, str) for c in groups)
                    or (die is not None and not isinstance(die, str))
                    or not isinstance(disabled, list) or any(not isinstance(key, str) for key in disabled)
                    or type(threshold) is not int or not 0 <= threshold <= 1_000_000):
                raise ValueError("Invalid Wafer or Die selection.")

        if self._spectra_windows:
            from .spectra_workbook import close_children
            close_children(self)
        self._close_stage_workspaces(tuple(self._stage_windows))
        self._clear_plot_groups()
        self._hidden_trends.clear()
        with QSignalBlocker(self.trend_dual_y_axes_action):
            self.trend_dual_y_axes_action.setChecked(dual_y_axes)
        self._filename_fields = dict(filename_fields)
        self.set_raw_legend(raw_legend, refresh_identity=False)
        self.set_plot_labels(labels)
        with QSignalBlocker(self.wafer_width):
            self.wafer_width.setValue(wafer_width)
        self.expand_wafer_ids.setChecked(expanded)
        self._removed_mapping_columns = set(removed)
        self.set_metric_highlighting(metric_limits, refresh=False)
        self._recovered_children = {}
        state = snapshot.states["match"]
        self.group_controls.restore(state.get("grouping_state"), snapshot.frames.get("test_flags"))
        self.group_plot_page.restore_state(snapshot.states.get("match_ui", {}).get("group_plots"))
        self._workspace_states = {name: deepcopy(value) for name, value in snapshot.states.items()
                                  if name not in ("match", "match_ui", "recovery")}
        self._workspace_frames = {name: frame.copy() for name, frame in snapshot.frames.items() if "." in name}
        self._grr_scope = snapshot.states.get("match_ui", {}).get("grr_scope")
        self._trend_card_state = {tuple(key): value for key, value in snapshot.states.get("match_ui", {}).get("trend_cards", [])}
        self._statistics_state = {tuple(key): bool(value) for key, value in snapshot.states.get("match_ui", {}).get("statistics", [])}
        self._plot_layout_states = plot_layouts
        self.set_wafer_statistics_plot_type(statistics_plot_type, refresh_identity=False)
        self.set_wafer_statistics_zoom_bar_y_axis(
            ui.get("wafer_statistics_zoom_bar_y_axis") is True, refresh_identity=False,
        )
        self._single_wafer_checks = {stage: deepcopy(checks.get(stage, {})) for stage in ("preview", "final")}
        self._wafer_panel_states = {stage: deepcopy(wafer_states.get(stage, {})) for stage in ("preview", "final")}
        self._wafer_panel_choice = None
        if not state.get("draft"):
            workbook = MatchWorkbook.from_snapshot(snapshot)
            return self._restore_analyzed_workbook(
                workbook, self.workbook_path or "Workspace.mwkb", analysis_settings=analysis_settings,
                mapping_choices=mapping_choices)
        else:
            self._restore_draft(snapshot)
            baseline = self.workspace_snapshot()
            if analysis_settings is not None:
                self.apply_analysis_settings(analysis_settings, refresh=False)
            return baseline

    def apply_analysis_settings(self, settings, *, refresh=True):
        """Apply one Workbook-wide policy without intermediate recalculations."""
        settings = normalized_analysis_settings(settings)
        mapping_state = self._mapping_state()
        changed_stage = self.result_mode.currentText().lower() != settings["result_mode"]
        with QSignalBlocker(self.match_type), QSignalBlocker(self.result_mode), \
                QSignalBlocker(self.absolute_bias), QSignalBlocker(self.percent_bias):
            self.match_type.setCurrentText(settings["match_type"])
            self.result_mode.setCurrentText(settings["result_mode"].title())
            self.absolute_bias.setChecked("absolute" in settings["bias_views"])
            self.percent_bias.setChecked("percent" in settings["bias_views"])
        self._primary_bias_mode = settings["bias_mode"]
        self.match_type_actions[settings["match_type"]].setChecked(True)
        self.absolute_bias_action.setChecked(self.absolute_bias.isChecked())
        self.percent_bias_action.setChecked(self.percent_bias.isChecked())
        with QSignalBlocker(self.mode_tabs):
            self.mode_tabs.setCurrentIndex(self.result_mode.currentIndex())
        self._show_raw_mode(settings["result_mode"])
        if changed_stage:
            self._populate_mappings(mapping_state)
        self.set_second_axis_ratio(settings["trend_axis_settings"]["ratio"])
        self.set_trend_axis_mode(settings["trend_axis_settings"]["mode"])
        for child in self._stage_windows:
            update = getattr(child, "_update_workbook_data_action", None)
            if callable(update):
                update()
        self._update_state()
        if refresh and self.analyze_button.isEnabled() and not any(self._input_sheet_errors.values()):
            self.run_analysis()
        elif refresh:
            self._analysis_current = False
            self._invalidate_analysis()
        self.document.refresh_identity()

    def _restore_draft(self, snapshot):
        state = snapshot.states["match"]
        self._auto_run_enabled = False
        self._auto_run_pending = False
        self.result = None
        self._result_cache.clear()
        self._analysis_current = False
        self.workbook = None
        self._clear_plot_groups()
        self._loading_input_sheets = True
        try:
            for name, model in self._input_sheet_models():
                frame = snapshot.frames.get(name, pd.DataFrame()).copy()
                model.load(frame)
                try:
                    document = model._document_view()
                    selection = self.group_controls.state.get("applied", self.group_controls.state)["data_selection"]
                    source = (trim_trailing_blank_rows(document) if name == "reference"
                              else trim_match_raw_tail(document, selection))
                    analysis_frame = self._analysis_input_frame(source, headers=model.headers())
                    if not analysis_frame.empty:
                        self._validate_input_frame(analysis_frame, name)
                except ValueError:
                    analysis_frame = pd.DataFrame()
                setattr(self, {"reference": "reference_frame", "raw": "raw_frame",
                               "final_match_raw": "final_match_frame"}[name], analysis_frame)
            self._restore_input_locks(snapshot.states.get("match_ui", {}))
            for name, attribute in (("preview_raw", "preview_frame"), ("final_raw", "final_frame"),
                                     ("preview_map", "preview_map_frame"), ("final_map", "final_map_frame"),
                                     ("preview_dynamic", "preview_dynamic_frame"), ("final_dynamic", "final_dynamic_frame")):
                setattr(self, attribute, snapshot.frames.get(name, pd.DataFrame() if name.endswith("raw") else None))
            self.match_type.setCurrentText(state.get("match_type", "KLA"))
            self.result_mode.setCurrentText(state.get("result_mode", "preview").title())
            self._show_raw_mode(self.result_mode.currentText().lower())
            self._primary_bias_mode = state.get("bias_mode", "absolute")
            self._default_bias_limit = state.get("bias_limit", .5)
            self.absolute_bias.setChecked("absolute" in state.get("bias_views", ["absolute"]))
            self.percent_bias.setChecked("percent" in state.get("bias_views", []))
            self._map_selection_states = state.get("workspace_selections", {}).get("map", {"preview": None, "final": None})
            self._dynamic_selection_states = state.get("workspace_selections", {}).get("dynamic", {"preview": None, "final": None})
            self._correlation_selection_states = state.get("correlation_selections", {"preview": None, "final": None})
            self.set_second_axis_ratio(state.get("trend_axis_settings", {}).get("ratio", MAGNITUDE_RATIO_LIMIT))
            self.set_trend_axis_mode(state.get("trend_axis_settings", {}).get("mode", "auto"))
            if self.reference_frame.columns.is_unique:
                self._populate_mappings(snapshot.states.get("match_ui", {}).get("mapping_choices", {}))
            else:
                self.mapping_table.setRowCount(0)
            self._parameter_order = list(state.get("parameter_order", []))
            self._input_sheet_errors = {name: "" for name in ("reference", "raw", "final_raw")}
            for name, model in (("reference", self.reference_model), ("raw", self.raw_model), ("final_raw", self.final_raw_model)):
                if model.duplicate_header_count():
                    self._input_sheet_errors[name] = "Duplicate column names in row 1. Rename them to continue."
            self.preview_model.set_frame(self.preview_frame)
            self.final_model.set_frame(self.final_frame)
            self.summary_model.set_frame(pd.DataFrame())
            self.result_status.setText("Draft restored · Run analysis when the inputs are ready")
            self.reference_source.setText(self._source_text("WKB draft", self.reference_model.document_frame()))
            self._raw_sources = {"preview": self._source_text("WKB draft", self.raw_model.document_frame()),
                                 "final": self._source_text("WKB draft", self.final_raw_model.document_frame())}
            self.raw_source.setText(self._raw_sources[self.result_mode.currentText().lower()])
        finally:
            self._loading_input_sheets = False
        self._update_state()
        sizes = state.get("setup_splitter_sizes")
        self._refresh_group_projection()
        if sizes:
            self._restore_setup_splitter_layout(sizes)

    def recover_draft(self):
        path, _ = QFileDialog.getOpenFileName(self, "Recover Match draft", str(recovery_directory()), MATCH_FILTER)
        if path and self.document.confirm_close():
            try:
                self.document.recover(path)
            except Exception as error:
                QMessageBox.warning(self, "Cannot recover draft", str(error))

    def _build_ui(self):
        self.result_mode = QComboBox(self)
        self.result_mode.addItems(["Preview", "Final"])
        self.result_mode.hide()
        self.match_type = QComboBox(self)
        self.match_type.addItems(MATCH_TYPES)
        self.match_type.hide()
        self.absolute_bias = QCheckBox("Bias", self)
        self.absolute_bias.setChecked(True)
        self.absolute_bias.hide()
        self.percent_bias = QCheckBox("Bias %", self)
        self.percent_bias.hide()
        self._build_menu_bar()

        root = QWidget(objectName="appRoot")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(6)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        self.mode_tabs = QTabBar()
        self.mode_tabs.setObjectName("workspaceModeTabs")
        self.mode_tabs.setExpanding(False)
        self.mode_tabs.addTab("Preview")
        self.mode_tabs.addTab("Final")
        mode_row.addWidget(self.mode_tabs)
        mode_row.addStretch()
        self.correlation_button = QToolButton(
            text="Open Correlation and Trend", objectName="primary"
        )
        self.correlation_button.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.correlation_button.clicked.connect(
            self._open_correlation_clicked
        )
        self.preview_open_button = QToolButton(
            text="Open Preview Wafer Map / Radius", objectName="primary"
        )
        self.preview_open_button.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.preview_open_button.clicked.connect(
            lambda: self._open_stage_clicked("preview")
        )
        self.final_open_button = QToolButton(
            text="Open Final Wafer Map / Radius", objectName="primary"
        )
        self.final_open_button.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.final_open_button.clicked.connect(
            lambda: self._open_stage_clicked("final")
        )
        self.preview_dynamic_button = QToolButton(
            text="Open Preview Dynamic", objectName="primary"
        )
        self.preview_dynamic_button.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.preview_dynamic_button.clicked.connect(
            lambda: self._open_dynamic_clicked("preview")
        )
        self.final_dynamic_button = QToolButton(
            text="Open Final Dynamic", objectName="primary"
        )
        self.final_dynamic_button.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.final_dynamic_button.clicked.connect(
            lambda: self._open_dynamic_clicked("final")
        )
        mode_row.addWidget(self.correlation_button)
        mode_row.addWidget(self.preview_dynamic_button)
        mode_row.addWidget(self.final_dynamic_button)
        mode_row.addWidget(self.preview_open_button)
        mode_row.addWidget(self.final_open_button)
        self.spectra_button = QToolButton(text="Open Spectra Viewer", objectName="primary")
        self.spectra_button.clicked.connect(lambda: self._open_checked_windows("spectra", "preview"))
        self._configure_window_button(self.spectra_button, "spectra", "preview")
        mode_row.addWidget(self.spectra_button)
        for button, kind, stage in ((self.correlation_button, "correlation", None),
                                    (self.preview_dynamic_button, "dynamic", "preview"),
                                    (self.final_dynamic_button, "dynamic", "final"),
                                    (self.preview_open_button, "map", "preview"),
                                    (self.final_open_button, "map", "final")):
            self._configure_window_button(button, kind, stage)
        layout.addLayout(mode_row)

        self.setup_page = self._build_setup_page()
        layout.addWidget(self.setup_page, 1)
        self.setCentralWidget(root)
        self.mode_tabs.currentChanged.connect(self._mode_tab_changed)
        self.result_mode.currentIndexChanged.connect(self._result_mode_changed)
        self._update_mode_actions()

    def _build_menu_bar(self):
        self.file_menu = self.menuBar().addMenu("File")
        self.new_action = QAction("New Workbook…", self)
        self.new_action.setShortcut(QKeySequence("Ctrl+N"))
        self.new_action.triggered.connect(lambda: self.start_workbook(new=True))
        self.open_action = QAction("Open Workbook…", self)
        self.open_action.setShortcut(QKeySequence("Ctrl+O"))
        self.open_action.triggered.connect(self.open_wkb_dialog)
        self.open_recent_menu = QMenu("Open Recent WKB", self.file_menu)
        self.reveal_wkb_action = QAction("Reveal Workbook in Folder", self)
        self.reveal_wkb_action.setEnabled(False)
        self.reveal_wkb_action.triggered.connect(self.reveal_wkb_in_folder)
        self.save_action = QAction("Save Workbook", self)
        self.save_action.setToolTip("Save Workbook data, shared settings and all open analysis drafts.")
        self.save_action.setShortcut(QKeySequence("Ctrl+S"))
        self.save_action.triggered.connect(self.save_wkb)
        self.save_as_action = QAction("Save Workbook As…", self)
        self.save_as_action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.save_as_action.triggered.connect(self.save_wkb_dialog)
        for action in (self.new_action, self.open_action, self.save_action, self.save_as_action):
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.export_action = QAction("Export Excel", self)
        self.export_action.triggered.connect(self.export_excel_dialog)
        self.images_action = QAction("Export Matplotlib", self)
        self.images_action.triggered.connect(self.save_images_dialog)
        for action in (
            self.new_action,
            self.open_action,
            self.open_recent_menu.menuAction(),
            self.reveal_wkb_action,
            self.save_action,
            self.save_as_action,
            self.export_action,
            self.images_action,
        ):
            self.file_menu.addAction(action)
        self._refresh_recent_wkb_menu()
        recover_action = self.file_menu.addAction("Recover Workbook Draft…")
        recover_action.triggered.connect(self.recover_draft)

        self.data_menu = self.menuBar().addMenu("Data")
        self.data_selection_action = self.data_menu.addAction("Data selection…")
        self.data_selection_action.triggered.connect(self.select_analysis_data)

        self.analysis_menu = self.menuBar().addMenu("Analysis")
        self.run_action = QAction("Run analysis", self)
        self.run_action.setShortcut(QKeySequence("Ctrl+Return"))
        self.run_action.triggered.connect(self._run_analysis_clicked)
        self.analysis_menu.addAction(self.run_action)
        self.metric_highlighting_action = self.analysis_menu.addAction("Metric highlighting…")
        self.metric_highlighting_action.triggered.connect(self.edit_metric_highlighting)
        self.raw_legend_action = self.analysis_menu.addAction("Raw Legend…")
        self.raw_legend_action.triggered.connect(self.edit_raw_legend)
        wafer_plot_type_menu = self.analysis_menu.addMenu("Wafer Mean / Sigma Plot Type")
        wafer_plot_type_group = QActionGroup(wafer_plot_type_menu)
        wafer_plot_type_group.setExclusive(True)
        self.wafer_statistics_plot_actions = {}
        for plot_type, label in MatchWaferStatisticsPage.PLOT_TYPES.items():
            action = QAction(label, wafer_plot_type_group, checkable=True)
            action.setChecked(plot_type == MatchWaferStatisticsPage.DEFAULT_PLOT_TYPE)
            action.triggered.connect(lambda _checked, mode=plot_type: self.set_wafer_statistics_plot_type(mode))
            wafer_plot_type_menu.addAction(action)
            self.wafer_statistics_plot_actions[plot_type] = action
        wafer_plot_type_menu.addSeparator()
        self.wafer_statistics_zoom_action = wafer_plot_type_menu.addAction(ZOOM_BAR_Y_AXIS)
        self.wafer_statistics_zoom_action.setCheckable(True)
        self.wafer_statistics_zoom_action.triggered.connect(self.set_wafer_statistics_zoom_bar_y_axis)
        self.match_type_menu = self.analysis_menu.addMenu("Match Type")
        self.match_type_group = QActionGroup(self)
        self.match_type_group.setExclusive(True)
        self.match_type_actions = {}
        for match_type in MATCH_TYPES:
            action = QAction(match_type, self, checkable=True)
            action.setChecked(match_type == self.match_type.currentText())
            action.triggered.connect(
                lambda _checked=False, value=match_type:
                self.match_type.setCurrentText(value)
            )
            self.match_type_group.addAction(action)
            self.match_type_menu.addAction(action)
            self.match_type_actions[match_type] = action
        self.match_type.currentTextChanged.connect(
            lambda value: self.match_type_actions[value].setChecked(True)
        )

        self.bias_menu = self.analysis_menu.addMenu("Bias")
        self.absolute_bias_action = QAction("Bias", self, checkable=True)
        self.percent_bias_action = QAction("Bias %", self, checkable=True)
        self.absolute_bias_action.setChecked(True)
        self.absolute_bias_action.toggled.connect(self.absolute_bias.setChecked)
        self.percent_bias_action.toggled.connect(self.percent_bias.setChecked)
        self.absolute_bias.toggled.connect(self.absolute_bias_action.setChecked)
        self.percent_bias.toggled.connect(self.percent_bias_action.setChecked)
        self.bias_menu.addAction(self.absolute_bias_action)
        self.bias_menu.addAction(self.percent_bias_action)

        # One explicit mode choice plus a decimal auto threshold. Plain menu
        # actions use a radio-style text marker instead of misleading boxes.
        self.trend_dual_y_axes_action = self.analysis_menu.addAction("Trend Dual Y Axes")
        self.trend_dual_y_axes_action.setCheckable(True)
        self.trend_dual_y_axes_action.toggled.connect(self._apply_trend_dual_y_axes)
        self.second_axis_menu = QMenu("Trend Y axes", self)
        self.second_axis_actions = {}
        for mode, label in AXIS_MODE_LABELS.items():
            action = QAction(label, self)
            action.triggered.connect(
                lambda _checked=False, value=mode:
                self.set_trend_axis_mode(value)
            )
            self.second_axis_actions[mode] = action
        self.second_axis_menu.addAction(self.second_axis_actions["auto"])
        ratio_row = QWidget(self.second_axis_menu)
        ratio_layout = QHBoxLayout(ratio_row)
        ratio_layout.setContentsMargins(16, 2, 12, 4)
        ratio_layout.addWidget(QLabel("Median ratio >", ratio_row))
        self.second_axis_spin = QDoubleSpinBox(ratio_row)
        self.second_axis_spin.setDecimals(3)
        self.second_axis_spin.setRange(1.0, 1_000_000.0)
        self.second_axis_spin.setSingleStep(0.1)
        self.second_axis_spin.setSuffix("×")
        self.second_axis_spin.setValue(self.second_axis_ratio)
        self.second_axis_spin.setToolTip(
            "Auto: split same-unit curves when their median absolute values "
            "differ by more than this ratio. Different units always split."
        )
        self.second_axis_spin.valueChanged.connect(self.set_second_axis_ratio)
        ratio_layout.addWidget(self.second_axis_spin)
        ratio_action = QWidgetAction(self.second_axis_menu)
        ratio_action.setDefaultWidget(ratio_row)
        self.second_axis_menu.addAction(ratio_action)
        self.second_axis_menu.addSeparator()
        self.second_axis_menu.addAction(self.second_axis_actions["dual"])
        self.second_axis_menu.addAction(self.second_axis_actions["single"])
        self._refresh_axis_mode_menu()

        self.groups_menu = self.menuBar().addMenu("Groups")
        self.group_settings_action = self.groups_menu.addAction("Group settings…")
        self.group_settings_action.triggered.connect(self.open_group_settings)
        self.manage_groups_action = self.groups_menu.addAction("Manage groups…")
        self.manage_groups_action.triggered.connect(self.manage_groups)
        self.plot_labels_menu = self.groups_menu.addMenu("Plot labels")
        labels_panel = QWidget()
        labels_layout = QGridLayout(labels_panel)
        labels_layout.addWidget(QLabel("Wafer captions only · no filtering"), 0, 0, 1, 3)
        labels_layout.addWidget(QLabel("PAD"), 1, 1)
        labels_layout.addWidget(QLabel("Lot ID"), 1, 2)
        self.plot_label_checks = {}
        for row, (name, title) in enumerate((("trend", "Trend"), ("map", "Wafer Map"), ("radius", "Radius")), 2):
            labels_layout.addWidget(QLabel(title), row, 0)
            self.plot_label_checks[name] = {}
            for column, field in enumerate(("pad", "lot"), 1):
                check = QCheckBox()
                check.setAccessibleName(f"Show {field.upper() if field == 'pad' else 'Lot ID'} in {title} Wafer captions")
                check.setToolTip("Original source orders and Group Show Wafer only. Group names and data selection are unchanged.")
                check.setChecked(self._plot_label_options[name][field])
                check.toggled.connect(lambda _checked: self.set_plot_labels({
                    plot: {key: box.isChecked() for key, box in fields.items()}
                    for plot, fields in self.plot_label_checks.items()}))
                self.plot_label_checks[name][field] = check
                labels_layout.addWidget(check, row, column)
        labels_action = QWidgetAction(self.plot_labels_menu)
        labels_action.setDefaultWidget(labels_panel)
        self.plot_labels_menu.addAction(labels_action)
        from .group_settings_ui import GroupSettingsDialog
        self.group_settings_dialog = GroupSettingsDialog(
            self, self.group_controls, "Group settings — Match Workbook",
            hint=None,
            objectName="groupSettingsDialog")
        self.order_view = self.group_settings_dialog.table
        self.group_controls.attach_header(self.order_view, "order", column_offset=4)

        # Compatibility aliases for callers that previously enabled toolbar buttons.
        self.open_button = self.open_action
        self.save_button = self.save_action
        self.save_as_button = self.save_as_action
        self.export_button = self.export_action
        self.images_button = self.images_action

    def open_group_settings(self):
        """One modeless settings window edits this Workbook's shared group state."""
        if not self.group_settings_action.isEnabled():
            return
        dialog = self.group_settings_dialog
        dialog.setWindowTitle(f"Group settings — {self.windowTitle()}")
        dialog.showNormal()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def set_plot_labels(self, options):
        """Workbook-owned caption preferences, separate from all grouping state."""
        options = plot_label_options(options)
        if self._plot_label_options == options:
            return
        trend_changed = self._plot_label_options["trend"] != options["trend"]
        self._plot_label_options = options
        for plot, fields in self.plot_label_checks.items():
            for field, box in fields.items():
                with QSignalBlocker(box):
                    box.setChecked(options[plot][field])
        blocks = list(self.plot_groups.values())
        blocks += list(self.group_plot_page.plot_groups.values())
        blocks += [detail for block in self.plot_groups.values()
                   for detail in block.get("wafer_details", {}).values()]
        caption_cache = {}
        for block in blocks if trend_changed else ():
            result = block.get("result", self.result)
            if result is None:
                continue
            for name in ("trend", "bias", "bias-percent"):
                plot = block["plots"].get(name)
                if plot is None:
                    continue
                plot._identity_labels = options["trend"]
                if result.group_plan.enabled:
                    if hasattr(plot, "_refresh_group_axis"):
                        refresh_group_wafer_labels(plot, result, show_wafers=block.get("show_wafers"),
                                                   cache=caption_cache)
                    else:
                        data = result.group_series(block["parameter"], block.get("group_key", "all"), trend=True)
                        set_group_axes(plot, result, data, show_wafers=block.get("show_wafers"))
                else:
                    axis = getattr(plot, "_wafer_axis", None)
                    if isinstance(axis, SpanLabelAxis):
                        axis.spans = result.measurement_spans(
                            show_pad=options["trend"]["pad"], show_lot=options["trend"]["lot"],
                            collect_wafers=result is self.result and self._trend_collects_wafers())
                        axis.setToolTip(" · ".join(label for _, _, label in axis.spans))
                        axis.refresh()
        for child in self._stage_windows:
            self._offer_plot_labels(child)
        if hasattr(self, "match_statistics_page"):
            self.match_statistics_page.set_label_options(options["trend"])
        if trend_changed and self.expand_wafer_ids.isChecked():
            for block in blocks:
                self._expand_parameter_group(block)
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def edit_raw_legend(self):
        label, accepted = QInputDialog.getText(
            self, "Raw Legend", "Raw label (blank uses the default):", text=self._raw_legend,
        )
        if accepted:
            self.set_raw_legend(label)

    def _source_plot_labels(self, match_type):
        raw = self._raw_legend or "PMISH"
        reference = f"{match_type} (Reference)" if raw.casefold() == match_type.casefold() else match_type
        return raw, reference

    def set_raw_legend(self, label, *, refresh_identity=True):
        label = label.strip()
        if self._raw_legend == label:
            return
        self._raw_legend = label
        blocks = [*self.plot_groups.values(), *self.group_plot_page.plot_groups.values()]
        for _, groups in self._stage_plot_cache.values():
            blocks.extend(groups.values())
        blocks += [detail for block in blocks for detail in block.get("wafer_details", {}).values()]
        for block in blocks:
            if "annotation_data" not in block:
                continue
            labels = self._source_plot_labels(block["annotation_data"][2])
            match, trend = block["plots"]["match"], block["plots"]["trend"]
            match.setLabel("bottom", escape(labels[0]))
            match.setLabel("left", escape(labels[1]))
            legend = trend.getPlotItem().legend
            for curve, name in zip(getattr(trend, "_match_trend_curves", ()), labels):
                curve.opts["name"] = name
                if legend is not None and (item := legend.getLabel(curve)) is not None:
                    item.setText(escape(name))
            if legend is not None:
                legend.updateSize()
                place_legend_above_frame(trend)
            if self.trend_dual_y_axes_action.isChecked():
                trend.set_dual_y_axes(True, block["parameter"], labels)
            statistics = getattr(trend, "_statistics_series", ())
            if len(statistics) == len(labels):
                set_plot_statistics(trend, [(name, series) for name, (_, series) in zip(labels, statistics)])
        self.match_statistics_page.set_raw_legend(label)
        if refresh_identity:
            self.document.refresh_identity()

    def _apply_trend_dual_y_axes(self, checked):
        blocks = [*self.plot_groups.values(), *self.group_plot_page.plot_groups.values()]
        for _, groups in self._stage_plot_cache.values():
            blocks.extend(groups.values())
        blocks += [detail for block in blocks for detail in block.get("wafer_details", {}).values()]
        for block in blocks:
            if "annotation_data" in block:
                labels = self._source_plot_labels(block["annotation_data"][2])
                block["plots"]["trend"].set_dual_y_axes(checked, block["parameter"], labels)
        self.document.refresh_identity()

    def _offer_plot_labels(self, workspace):
        for name, attribute in (("trend", "sequence_page"), ("map", "plot_page"), ("radius", "radius_page")):
            page = getattr(workspace, attribute, None)
            if page is not None:
                if name == 'trend' and hasattr(workspace,'set_workbook_plot_labels'):
                    workspace.set_workbook_plot_labels(self._plot_label_options[name])
                else:
                    page.set_identity_labels(self._plot_label_options[name])

    def manage_groups(self, *, plan=None, parent=None):
        if plan is None and self.result is not None:
            plan = self.result.group_plan
        parent = self if parent is None else parent
        if plan is None or not plan.enabled:
            QMessageBox.warning(parent, "Groups unavailable", "Enable Head groups or Mark and enter the paired data first.")
            return
        dialog = CombinedGroupDialog(plan, parent)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        groups = deepcopy(dialog.groups)
        show_wafer_groups = sorted(dialog.show_wafer_groups)
        dialog.deleteLater()
        if accepted and (groups != plan.state["combined_groups"]
                         or set(show_wafer_groups) != set(plan.state["show_wafer_groups"])):
            self.group_controls.set_display_groups(groups, show_wafer_groups)
            self._stage_sync_inputs = None
            try:
                self.run_analysis(apply_groups=False)
            except ValueError as error:
                QMessageBox.warning(parent, "Cannot plot Groups", str(error))

    def selection_script(self):
        from .data_selection import selection_frame
        from .match_groups import GroupPlan
        from .selection_script import export_script, selection_view
        raw = self._active_raw_frame()
        if raw.empty:
            raise ValueError("The Match Workbook has no Raw Data to copy a selection from.")
        reference = self.reference_frame if len(self.reference_frame) == len(raw) else None
        plan = GroupPlan(raw, self.group_controls.flags_frame(), self.group_controls.state, reference,
                         wafer_excluded=self._match_wafer_excluded_rows(raw))
        return export_script(selection_frame(plan), {"checked": list(plan.included_rows),
                             **selection_view(plan.state["data_selection"])})

    def _chart_records(self):
        from .match_groups import row_ids

        stage = self.result_mode.currentText()
        return tuple((stage, key) for key in row_ids(self._active_raw_frame()))

    def _set_row_checks(self, rows, checked, *, included=None):
        from .match_groups import applied_state, missing_excluded_records, participation_ids, row_ids

        raw = self._active_raw_frame()
        previous = applied_state(self.group_controls.state)["data_selection"]
        keys = row_ids(raw)
        ids = participation_ids(raw, previous)
        excluded = set((previous or {}).get("excluded", ()))
        if previous is None and included is not None:
            included_rows = set(included)
            excluded.update(identifier for row, identifier in enumerate(ids) if row not in included_rows)
        changed = {int(row) for row in rows if 0 <= row < len(keys) and (ids[row] in excluded) == checked}
        if not changed:
            return set()
        records = [{"key": key, "id": identifier} for key, identifier in zip(keys, ids)]
        records += missing_excluded_records(previous, records)
        delta = {ids[row] for row in changed}
        from .data_selection import record_chart_checks
        record_chart_checks(self, ids, delta if checked else (), () if checked else delta)
        excluded = excluded - delta if checked else excluded | delta
        selection = {**(previous or {}), "records": records, "excluded": sorted(excluded)}
        for state in (self.group_controls.state, self.group_controls.state["applied"]):
            state["data_selection"] = deepcopy(selection)
        self._stage_sync_inputs = None
        return changed

    def _change_chart_checks(self, rows, checked):
        changed = self._set_row_checks(rows, checked)
        if changed:
            self.group_controls.refresh()
            self._apply_wafer_participation()
        return changed

    def _apply_wafer_participation(self):
        try:
            if self.result is not None:
                self.run_analysis(apply_groups=False)
                return
            self._refresh_group_projection()
        except ValueError as error:
            self._set_status(str(error), warning=True)
        self.sync_stage_windows()
        self.document.refresh_identity()

    def _set_chart_flags(self, rows, value):
        if value is not None and self.group_controls.apply_chart_flags(rows, value):
            self._stage_sync_inputs = None
            self._apply_wafer_participation()

    def test_flag_values(self):
        from .match_groups import DEFAULT_FLAGS, flag_order

        return [value for value in flag_order((*DEFAULT_FLAGS, *self.group_controls.entered_flags()))
                if value]

    def open_test_flags(self):
        model = self.order_view.model()
        rows = {model.source_row(row) for selected in self.order_view.selectionModel().selection()
                for row in range(selected.top(), selected.bottom() + 1)}
        if rows:
            self._edit_test_flags(rows, self.group_settings_dialog)
        else:
            QMessageBox.information(self.group_settings_dialog, "Set Test Flag", "Select one or more rows in the table.")

    def _edit_test_flags(self, rows, parent, value=None):
        if value is None:
            from .plotting.selection import ask_test_flag

            value = ask_test_flag(parent)
        if value is None:
            return
        count = len(self._active_raw_frame())
        if parent is self.group_settings_dialog:
            count = max(count, self.group_controls.order_model.document_shape()[0])
        self.group_controls.order_model.edit({(int(row) + 1, 0): value
                                              for row in rows if 0 <= row < count})

    def select_analysis_data(self):
        from .match_groups import GroupPlan
        try:
            raw = self._active_raw_frame()
            if raw.empty or len(self.reference_frame) > len(raw):
                raise ValueError("Enter Raw Data with at least as many rows as Reference first.")
            plan = GroupPlan(raw, self.group_controls.flags_frame(), self.group_controls.state, self.reference_frame,
                             wafer_excluded=self._match_wafer_excluded_rows(raw))
            dialog = DataSelectionDialog(plan, self)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            selection = deepcopy(dialog.selection)
            dialog.deleteLater()
            if not accepted:
                return
            for state in (self.group_controls.state, self.group_controls.state["applied"]):
                state["data_selection"] = deepcopy(selection)
            self._selection_columns_missing = set()
            self.group_controls.refresh()
            self._stage_sync_inputs = None
            if self._analysis_workspace_workbook() is None:
                self._refresh_group_projection()
                self.sync_stage_windows()
                self.document.refresh_identity()
            else:
                self.run_analysis(apply_groups=False)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot select analysis data", str(error))

    def _install_shortcuts(self):
        for title, shortcut, handler in (
            ("Open WKB", "Ctrl+O", self.open_wkb_dialog),
            ("Save WKB", "Ctrl+S", self.save_wkb),
            ("Save WKB As…", "Ctrl+Shift+S", self.save_wkb_dialog),
            ("Run analysis", "Ctrl+Return", self._run_analysis_clicked),
        ):
            action = QAction(title, self)
            action.setShortcut(QKeySequence(shortcut))
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            action.triggered.connect(handler)
            self.addAction(action)

    def _mode_tab_changed(self, index):
        if index >= 0 and self.result_mode.currentIndex() != index:
            self.result_mode.setCurrentIndex(index)
        self._update_mode_actions()

    def _result_mode_changed(self, index):
        if self._chart_edits.preview_rows:
            self._chart_edits.clear_highlight()
        if hasattr(self, "_linked_task"):
            self._cancel_linked_refresh()
        had_result = self.result is not None
        mapping_state = self._mapping_state()
        splitter_sizes = (
            tuple(self.setup_splitter.sizes())
            if hasattr(self, "setup_splitter")
            else ()
        )
        scroll_value = (
            self.setup_scroll.verticalScrollBar().value()
            if hasattr(self, "setup_scroll")
            else 0
        )
        if index >= 0 and self.mode_tabs.currentIndex() != index:
            self.mode_tabs.setCurrentIndex(index)
        self._show_raw_mode(self.result_mode.currentText().lower())
        schema = (tuple(self.reference_frame.columns), tuple(self._active_raw_frame().columns))
        if getattr(self, '_mapping_schema', None) != schema:
            self._populate_mappings(mapping_state)
        if had_result:
            self._show_mapping_results()
        self._update_mode_actions()
        self._update_state()
        if had_result and self.analyze_button.isEnabled():
            try:
                self.run_analysis()
                if splitter_sizes:
                    self._restore_setup_splitter_layout(splitter_sizes)
                QTimer.singleShot(
                    0,
                    lambda value=scroll_value:
                    self._restore_setup_scroll(value),
                )
            except Exception as error:
                self._set_status(
                    f"Could not update {self.result_mode.currentText()}: {error}",
                    warning=True,
                )
        else:
            # No new stage was accepted. Keep the child's accepted data usable
            # while rejecting work queued for the stage just left.
            for child in self._stage_windows:
                if not getattr(child, "_source_refresh_pending", False):
                    continue
                self._set_child_refresh_pending(child, False)
                child.statusBar().clearMessage()
                for name in ("correlation_page", "sequence_page"):
                    page = getattr(child, name, None)
                    if (page is not None and page.has_drawn_once and not page.ready
                            and not page.selector.pending_draw):
                        page.request_background_draw()
                page = getattr(child, "plot_page", None)
                if page is not None and page.has_drawn_once and page.dirty and not page.selector.pending_draw:
                    page.queue_input_refresh()

    def _update_mode_actions(self):
        preview = self.result_mode.currentText().lower() == "preview"
        self.preview_open_button.setVisible(preview)
        self.final_open_button.setVisible(not preview)
        self.preview_dynamic_button.setVisible(preview)
        self.final_dynamic_button.setVisible(not preview)
        if hasattr(self, "raw_card"):
            self.raw_card.show()

    def _show_raw_mode(self, mode):
        """Put the mode's independent editable Raw Data model in the shared view."""
        mode = "final" if str(mode).lower() == "final" else "preview"
        model = self.final_raw_model if mode == "final" else self.raw_model
        if hasattr(self, "raw_view") and self.raw_view.model() is not model:
            self.raw_view.setModel(model)
        if hasattr(self, "raw_duplicate_banner"):
            self.raw_duplicate_banner.set_model(model)
        self._displayed_raw_mode = mode
        if hasattr(self, "raw_source"):
            self.raw_source.setText(self._raw_sources[mode])
        if hasattr(self, "order_view"):
            self._refresh_group_projection()

    def _build_setup_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.setSpacing(10)

        self.match_type.currentTextChanged.connect(self._analysis_input_changed)
        self.status = _label("", "hint")
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        self.wafer_warning = _label(
            "Ref and Raw wafer order differs. Align the wafer order before running Match.", "warning"
        )
        self.wafer_warning.setWordWrap(True)
        self.wafer_warning.hide()
        layout.addWidget(self.wafer_warning)

        inputs = QSplitter(Qt.Orientation.Horizontal)
        self.inputs_splitter = inputs
        (self.reference_card, self.reference_view, self.reference_source,
         self.reference_duplicate_banner) = self._table_card(
            "Reference", "Paste the prepared table first.", self.reference_model
        )
        (self.raw_card, self.raw_view, self.raw_source,
         self.raw_duplicate_banner) = self._table_card(
            "Raw Data", "Rows are matched to Reference from top to bottom.", self.raw_model
        )
        inputs.addWidget(self.reference_card)
        inputs.addWidget(self.raw_card)
        self.wafer_panel = WaferSelectionPanel(include_die=True)
        self.wafer_panel.setMinimumWidth(235)
        self.wafer_panel.wafer_list.setMinimumHeight(72)
        self.wafer_panel.all_button.clicked.connect(lambda: self._check_match_wafers(True))
        self.wafer_panel.none_button.clicked.connect(lambda: self._check_match_wafers(False))
        self.wafer_panel.wafer_list.model().dataChanged.connect(self._match_wafer_changed)
        self.wafer_panel.wafer_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.wafer_panel.wafer_list.customContextMenuRequested.connect(self._match_wafer_menu)
        self.wafer_panel.min_records.valueChanged.connect(self._match_wafer_threshold_changed)
        self.wafer_panel.die_picker.currentIndexChanged.connect(self._match_die_column_changed)
        inputs.addWidget(self.wafer_panel)
        inputs.setSizes([560, 640, 290])
        inputs.setStretchFactor(0, 1)
        inputs.setStretchFactor(1, 1)
        inputs.setChildrenCollapsible(False)
        inputs.setCollapsible(2, True)
        inputs.handle(2).setToolTip("Drag right to hide Wafers, or left to show it.")
        inputs.setMinimumHeight(280)
        from .floating_editor import FloatingEditor
        self.raw_floating_editor = FloatingEditor(self, self.raw_card, self.raw_view, inputs)
        for card in (self.reference_card, self.raw_card):
            card.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
            )
        inputs.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.mapping_card = QFrame(objectName="panel")
        self.mapping_card.setMinimumHeight(170)
        mapping_layout = QVBoxLayout(self.mapping_card)
        mapping_layout.setContentsMargins(16, 14, 16, 12)
        heading = QHBoxLayout()
        heading.addWidget(help_title_label(
            "Parameter mapping",
            "Numeric Reference columns are listed; “Reference” suffix columns pair by name.",
        ))
        self.mapping_add_button = QToolButton()
        self.mapping_add_button.setText("+")
        self.mapping_add_button.setAccessibleName("Add parameter mapping")
        self.mapping_add_button.setToolTip("Add a parameter mapping. A Reference column can be used by multiple mappings.")
        self.mapping_add_button.clicked.connect(self.add_parameter_mapping)
        self.mapping_add_button.setFixedSize(28, 28)
        heading.addWidget(self.mapping_add_button)
        heading.addStretch()
        self._default_bias_limit = .5  # Legacy WKB fallback; new limits live in mapping rows.
        self.select_all_mappings = QCheckBox("Select all")
        self.select_all_mappings.setEnabled(False)
        self.select_all_mappings.toggled.connect(
            self._set_all_mappings_checked
        )
        heading.addWidget(self.select_all_mappings)
        self.analyze_button = QPushButton("Run analysis", objectName="primary")
        self.analyze_button.clicked.connect(self._run_analysis_clicked)
        heading.addWidget(self.analyze_button)
        mapping_layout.addLayout(heading)
        self.mapping_table = RangeSelectionTableWidget(0, MAPPING_UNIT_COLUMN + 1)
        attach_copy_feedback(self.mapping_table)
        self.mapping_table.setHorizontalHeaderLabels([
            "Use", "Parameter", "Reference column", "Raw Data column",
            "Slope", "Intercept", "R²", "Valid pairs", "Match type", "Result mode",
            "Bias limit ±", "Bias out of range", "Die Map", "Unit",
        ])
        self.mapping_table.verticalHeader().setVisible(False)
        self.mapping_table.verticalHeader().setDefaultSectionSize(48)
        self.mapping_table.verticalHeader().setMinimumSectionSize(44)
        self.mapping_table.setAlternatingRowColors(True)
        self.mapping_table.setItemDelegateForColumn(0, _DrawCellDelegate(self.mapping_table))
        header = self.mapping_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((52, 150, 180, 210, 100, 100, 90, 95, 100, 105, 185, 150)):
            self.mapping_table.setColumnWidth(column, width)
        self.mapping_table.setColumnWidth(12, 145)
        self.mapping_table.setColumnWidth(MAPPING_UNIT_COLUMN, 100)
        header.moveSection(header.visualIndex(MAPPING_UNIT_COLUMN), 4)
        self.mapping_table.itemChanged.connect(self._mapping_item_changed)
        self.mapping_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.mapping_table.customContextMenuRequested.connect(self._mapping_context_menu)
        self.mapping_table.setToolTip("Right-click a row to Delete that mapping. Source measurements stay unchanged.")
        mapping_layout.addWidget(self.mapping_table, 1)
        mapping_footer = QHBoxLayout()
        self.mapping_size = _label(f"0 rows × {self.mapping_table.columnCount()} columns", "hint")
        mapping_footer.addWidget(self.mapping_size)
        mapping_footer.addStretch()
        mapping_layout.addLayout(mapping_footer)
        self.mapping_card.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )

        self.results_panel = self._build_results_panel()
        self.results_panel.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.setup_splitter = QSplitter(Qt.Orientation.Vertical)
        self.setup_splitter.setChildrenCollapsible(False)
        self.setup_splitter.setHandleWidth(10)
        self.setup_splitter.addWidget(inputs)
        self.setup_splitter.addWidget(self.mapping_card)
        self.setup_splitter.addWidget(self.results_panel)
        self.setup_splitter.setSizes([430, 190, 520])
        self.setup_splitter.setMinimumHeight(1120)

        self.setup_scroll = QScrollArea()
        self.setup_scroll.setObjectName("matchingSetupScroll")
        self.setup_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.setup_scroll.setWidgetResizable(True)
        self.setup_scroll.setWidget(self.setup_splitter)
        layout.addWidget(self.setup_scroll, 1)
        self.absolute_bias.toggled.connect(self._bias_view_changed)
        self.percent_bias.toggled.connect(self._bias_view_changed)
        for view, table in ((self.reference_view, "reference"), (self.raw_view, "raw")):
            self.group_controls.attach_header(view, table)
        self.reference_view.verticalHeader().sectionDoubleClicked.connect(
            lambda row: self._jump_parallel_row(self.reference_view, self.raw_view, row))
        self.raw_view.verticalHeader().sectionDoubleClicked.connect(
            lambda row: self._jump_parallel_row(self.raw_view, self.reference_view, row))
        from .widgets import LinkedVerticalScroll
        self._input_scroll_link = LinkedVerticalScroll(self, (self.reference_view, self.raw_view, self.order_view), align_first_pair=True)
        return page

    @staticmethod
    def _jump_parallel_row(source, target, row):
        model, target_model = source.model(), target.model()
        if (model is None or target_model is None
                or not 0 <= row < min(model.rowCount(), target_model.rowCount())):
            return
        source.selectRow(row)
        target.selectRow(row)
        source.scrollTo(model.index(row, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        target.verticalScrollBar().setValue(source.verticalScrollBar().value())

    def _table_card(self, title, subtitle, model):
        card = QFrame(objectName="sheetCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 12)
        heading = QHBoxLayout()
        guidance = subtitle
        if isinstance(model, SheetModel):
            guidance += ("\nRow 1 = headers · Ctrl+V paste · Ctrl+Shift+V replace table"
                         " · Ctrl+Z undo.\nClick a metadata lock icon or press Ctrl+L to toggle protection.")
        heading.addWidget(help_title_label(title, guidance))
        heading.addStretch()
        layout.addLayout(heading)
        if isinstance(model, SheetModel):
            view = SheetView(model, metadata_locks=True)
            view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            for surface in (view, view.horizontalHeader()):
                surface.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                surface.customContextMenuRequested.connect(
                    lambda point, target=surface: self._sheet_correlation_menu(
                        view, target.viewport().mapToGlobal(point)))
            duplicate_banner = DuplicateHeaderBanner(model)
            layout.addWidget(duplicate_banner)
        else:
            view = RangeSelectionTableView()
            duplicate_banner = None
            view.setModel(model)
            attach_copy_feedback(view)
            view.setAlternatingRowColors(True)
            view.setWordWrap(False)
            view.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
            view.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
            view.horizontalHeader().setDefaultSectionSize(140)
        layout.addWidget(view, 1)
        footer = QHBoxLayout()
        source = _label("No data", "hint")
        footer.addWidget(source)
        footer.addStretch()
        layout.addLayout(footer)
        return card, view, source, duplicate_banner

    def _sheet_correlation_menu(self, view, position):
        model = view.model()
        ranges = view.selectionModel().selection()
        columns = {column for selected in ranges for column in range(selected.left(), selected.right() + 1)}
        if len(columns) != 2:
            return
        menu = QMenu(self)
        draw = menu.addAction("Draw Correlation")
        chosen = menu.exec(position)
        menu.deleteLater()
        if chosen == draw and view.model() is model and view.selectionModel().selection() == ranges:
            ordered = sorted(columns, key=view.horizontalHeader().visualIndex)
            self._draw_sheet_correlation(model, ranges, ordered)

    def _draw_sheet_correlation(self, model, ranges, columns):
        from .correlation_page import fit_numeric_pair, show_pair_correlation

        height, _ = model.selection_extent()
        selected_rows = np.zeros((2, height), dtype=bool)
        for selected in ranges:
            for index, column in enumerate(columns):
                if selected.left() <= column <= selected.right():
                    selected_rows[index, max(1, selected.top()):selected.bottom() + 1] = True
        rows = np.flatnonzero(selected_rows[0] & selected_rows[1])
        labels = [model.data(model.index(0, column)) or f"Column {column_letter(column)}"
                  for column in columns]
        if labels[0] == labels[1]:
            labels = [f"{label} ({column_letter(column)})" for label, column in zip(labels, columns)]
        data = pd.DataFrame({label: [model.data(model.index(int(row), column)) for row in rows]
                             for label, column in zip(labels, columns)})
        try:
            fit = fit_numeric_pair(data, *labels)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot draw correlation", str(error))
            return
        show_pair_correlation(self, fit)

    def _build_results_panel(self):
        panel = QFrame(objectName="panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(14)
        self.result_status = _label("", "hint")
        self.result_status.hide()

        self.results_tabs = QTabWidget()
        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(8, 0, 8, 0)
        self.expand_wafer_ids = QCheckBox("Expand Wafers", objectName="expandWaferIds")
        self.expand_wafer_ids.setToolTip(
            "Collect each Wafer identity and give it room for its captions; scroll a card from its bottom bar.\n"
            "This changes only the on-screen drawing order and layout, not source rows, fits or selections.\n"
            "Saved with WKB."
        )
        self.expand_wafer_ids.toggled.connect(self._expand_sequence_plots)
        corner_layout.addWidget(self.expand_wafer_ids)
        self.wafer_width = WaferWidthSpinBox()
        self.wafer_width.setToolTip(
            "Auto fits the captions. On Wafer Mean / Sigma, enter extra spacing "
            "beyond the minimum plot spacing. On Trend, extra width is added to the fitted captions."
        )
        self.wafer_width.valueChanged.connect(self._resize_expanded_sequence_plots)
        corner_layout.addWidget(self.wafer_width)
        self.results_tabs.setCornerWidget(corner)
        self.plot_groups_widget = QWidget()
        self.plot_groups_layout = QVBoxLayout(self.plot_groups_widget)
        self.plot_groups_layout.setContentsMargins(0, 0, 0, 0)
        self.plot_groups_layout.setSpacing(8)
        self.plot_groups_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.plot_groups = {}
        self.empty_plots_hint = _label("", "hint")
        self.plot_groups_layout.addWidget(self.empty_plots_hint)
        self.results_tabs.addTab(self.plot_groups_widget, "All parameter plots")

        self.wafer_groups_widget = QWidget()
        self.wafer_groups_layout = QVBoxLayout(self.wafer_groups_widget)
        self.wafer_groups_layout.setContentsMargins(0, 0, 0, 0)
        self.wafer_groups_layout.setSpacing(16)
        self.wafer_groups_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty_wafer_hint = _label("", "hint")
        self.wafer_groups_layout.addWidget(self.empty_wafer_hint)
        self.results_tabs.addTab(self.wafer_groups_widget, "Single-Wafer metrics")
        self.match_statistics_page = MatchWaferStatisticsPage()
        self.match_statistics_page.layout_changed.connect(
            self._match_statistics_layout_changed
        )
        self.results_tabs.addTab(self.match_statistics_page, "Wafer Mean / Sigma")
        self.group_plot_page = GroupPlotPage(self)
        # Until its tab is added the page has no layout slot; an unparented
        # child would otherwise float at the window's top-left over the menu bar.
        self.group_plot_page.hide()
        self.results_tabs.currentChanged.connect(self._refresh_visible_wafer_metrics)
        layout.addWidget(self.results_tabs, 1)
        panel.setMinimumHeight(520)
        return panel

    def _expand_sequence_plots(self, *_):
        self._refresh_collected_trends()
        self._resize_expanded_sequence_plots()

    def _resize_expanded_sequence_plots(self, *_):
        self.match_statistics_page.set_wafer_expansion(self.expand_wafer_ids.isChecked(), self.wafer_width.value())
        groups = [*self.plot_groups.values(), *self.group_plot_page.plot_groups.values()]
        groups += [detail for group in self.plot_groups.values() for detail in group.get("wafer_details", {}).values()]
        for group in groups:
            self._expand_parameter_group(group)
        self._resize_results_for_plot_groups()
        for group in self.group_plot_page.plot_groups.values():
            group["card"].setFixedHeight(54 + group["plot_scroll"].height())
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _expand_parameter_group(self, group):
        enabled = self.expand_wafer_ids.isChecked()
        group["plot_area"].set_sequence_expanded(enabled, self.wafer_width.value())
        scroll = group["plot_scroll"]
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if enabled else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedHeight(group["plot_area"].height() + (scroll.horizontalScrollBar().sizeHint().height() if enabled else 0))

    def _trend_collects_wafers(self):
        """Expanded unclassified Trends collect each Wafer identity in turn.

        Expansion is a readability request: captions and the ordinal axis only
        line up when one Wafer / Lot / PAD identity occupies one range. The
        saved Trend order is untouched, so collapsing restores it exactly.
        """
        if self.result is None or not self.expand_wafer_ids.isChecked():
            return False
        return not self.result.group_plan.enabled

    def _parameter_plot_data(self, parameter):
        """The rows one parameter card draws, in the order it draws them."""
        result = self.result
        collect = self._trend_collects_wafers()
        if (result.group_plan.enabled or collect
                or result.group_plan.state["trend_order"] == "wafers"):
            return result.group_series(parameter, trend=True, collect_wafers=collect)
        return result.series(parameter)

    def _refresh_collected_trends(self):
        """Repaint the cards whose drawn order follows the Expand Wafers choice."""
        if self.result is None or self.result.group_plan.enabled:
            return
        identity = self._plot_group_identity()
        for parameter, group in self.plot_groups.items():
            mapping = next((m for m in self.workbook.mappings if m.name == parameter), None)
            source_mapping = None if mapping is None else (mapping.reference_column, mapping.raw_column, mapping.unit)
            data = self._parameter_plot_data(parameter)
            if (group.get("source_identity") == identity
                    and group.get("source_mapping") == source_mapping
                    and data.equals(group.get("source_data"))):
                continue
            # Only a moved order may reuse the drawn Match points; a changed
            # observation set repaints the whole card.
            refresh = ("sequence" if self._same_observations(data, group.get("source_data"))
                       else "full")
            self._draw_parameter_group(parameter, group, refresh=refresh)
            group["source_identity"] = identity
            group["source_mapping"] = source_mapping
            group["source_data"] = data.copy()

    @staticmethod
    def _same_observations(data, previous):
        """True when two drawn frames hold the same observations in another order."""
        if previous is None or len(previous) != len(data):
            return False
        columns = [column for column in data.columns
                   if column in previous.columns
                   and column not in ("Source row", "Group", "Trend value")]
        if not columns:
            return False
        for column in columns:
            left = np.sort(pd.to_numeric(data[column], errors="coerce").to_numpy(float))
            right = np.sort(pd.to_numeric(previous[column], errors="coerce").to_numpy(float))
            if not np.array_equal(left, right, equal_nan=True):
                return False
        return True

    def _refresh_visible_wafer_metrics(self, _index):
        if self.results_tabs.currentWidget() is self.match_statistics_page and self.result is not None:
            self.match_statistics_page.render()
            return
        if self.results_tabs.currentWidget() is not self.wafer_groups_widget or self.result is None:
            return
        for parameter, group in self.plot_groups.items():
            if group.get("wafer_metrics_pending"):
                self._draw_wafer_metrics(parameter, group)
        self._resize_results_for_plot_groups()

    def parameter_order(self):
        """Return the user-visible parameter card order."""
        return tuple(self._parameter_order)

    def _reconciled_parameter_order(self, names):
        names = tuple(names)
        retained = [name for name in self._parameter_order if name in names]
        retained.extend(name for name in names if name not in retained)
        return tuple(retained)

    def move_parameter(self, parameter, target, before=True):
        """Move one parameter card relative to another, as a drag/drop operation."""
        for name, group in self.plot_groups.items():
            details = group.get("wafer_details", {})
            source = next((label for label, detail in details.items() if detail["storage_key"] == parameter), None)
            destination = next((label for label, detail in details.items() if detail["storage_key"] == target), None)
            if source is not None and destination is not None and source != destination:
                order = self._single_wafer_checks[self.workbook.result_mode][name]
                order.remove(source)
                index = order.index(destination)
                order.insert(index if before else index + 1, source)
                for label in order:
                    if label in details:
                        group["wafer_detail_layout"].removeWidget(details[label]["card"])
                        group["wafer_detail_layout"].addWidget(details[label]["card"])
                self.document.refresh_identity()
                return
        order = list(self._reconciled_parameter_order(self.plot_groups))
        if parameter not in order or target not in order or parameter == target:
            return
        order.remove(parameter)
        target_index = order.index(target)
        order.insert(target_index if before else target_index + 1, parameter)
        self._parameter_order = order
        self._apply_parameter_order()
        self.document.refresh_identity()

    def _apply_parameter_order(self):
        for layout, key in (
            (self.plot_groups_layout, "card"),
            (self.wafer_groups_layout, "wafer_card"),
        ):
            for parameter in self._parameter_order:
                group = self.plot_groups.get(parameter)
                if group is None:
                    continue
                widget = group[key]
                layout.removeWidget(widget)
                layout.addWidget(widget)
        self.group_plot_page.apply_parameter_order()

    def clear_parameter_drop_previews(self):
        for group in self.plot_groups.values():
            group["card"]._show_drop_position(None)
            group["wafer_card"]._show_drop_position(None)
            for detail in group.get("wafer_details", {}).values():
                detail["card"]._show_drop_position(None)
        self.group_plot_page.clear_parameter_drop_previews()

    def _create_parameter_section(self, parameter):
        """A draggable outer section; its existing children move without redraw."""
        card = _ParameterCard(parameter, self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        heading = QHBoxLayout()
        handle = _ParameterDragHandle(parameter, card)
        font = handle.font()
        font.setBold(True)
        handle.setFont(font)
        heading.addWidget(handle)
        heading.addStretch()
        layout.addLayout(heading)
        return card

    @staticmethod
    def _plot_widget(bottom, left, plot_class=InteractivePlotWidget):
        plot = plot_class(background="w", frame_tick_length=3)
        plot.setBackground("w")
        palette = plot.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
        palette.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
        palette.setColor(QPalette.ColorRole.WindowText, QColor("#20242a"))
        palette.setColor(QPalette.ColorRole.Text, QColor("#20242a"))
        plot.setPalette(palette)
        plot.showGrid(x=True, y=True, alpha=0.18)
        plot.setLabel("bottom", bottom)
        plot.setLabel("left", left)
        plot.setToolTip(
            "Ctrl+scroll to zoom · Left-drag to select · Ctrl+left-drag to zoom · Right-drag to pan · "
            "Ordinary scrolling moves the page · "
            "Double-click a point to remove · Shift+double-click to uncheck"
        )
        plot_item = plot.getPlotItem()
        plot_item.layout.setRowFixedHeight(0, _MatchPlotWidget.HEADER_HEIGHT)
        view = plot_item.getViewBox()
        view.setMouseMode(pg.ViewBox.RectMode)
        frame_pen = pg.mkPen("#30343b")
        view.setBorder(None)
        for axis_name in ("top", "right", "bottom", "left"):
            axis = plot_item.getAxis(axis_name)
            axis.setPen(frame_pen)
            axis.setTextPen(frame_pen)
        for label in plot.findChildren(QLabel):
            label.setStyleSheet("color: #20242a; background: transparent;")
        for check in plot.findChildren(QCheckBox):
            check.setStyleSheet("QCheckBox { color: #20242a; background: transparent; }")
        plain_y_axes(plot)
        return plot

    def paste_reference(self):
        try:
            view = self.reference_view
            if getattr(view.model(), "rows", None) is not None:
                view.setCurrentIndex(view.model().index(0, 0))
                view.paste()
                return
            frame = clipboard_frame(QApplication.clipboard().text())
            self.set_reference_frame(self.reference_model.merge_clipboard_frame(frame), "Clipboard")
        except Exception as error:
            QMessageBox.warning(self, "Reference", str(error))

    def paste_raw(self):
        try:
            view = self.raw_view
            if getattr(view.model(), "rows", None) is not None:
                view.setCurrentIndex(view.model().index(0, 0))
                view.paste()
                return
            frame = clipboard_frame(QApplication.clipboard().text())
            model = self.final_raw_model if self.result_mode.currentText() == "Final" else self.raw_model
            self.set_raw_frame(model.merge_clipboard_frame(frame), "Clipboard", report_paste=True)
        except Exception as error:
            QMessageBox.warning(self, "Raw Data", str(error))

    def set_reference_frame(self, frame, source="Reference"):
        if not isinstance(frame, pd.DataFrame) or len(frame) > MAX_ROWS:
            self._validate_input_frame(frame, "Reference")
        source_frame = frame.reset_index(drop=True)
        frame = self._analysis_input_frame(trim_trailing_blank_rows(source_frame))
        self._validate_input_frame(frame, "Reference")
        view_state = self._capture_setup_view_state()
        mapping_state = self._mapping_state()
        self.reference_frame = frame.reset_index(drop=True)
        self._load_input_sheet(self.reference_model, source_frame)
        self._input_sheet_errors["reference"] = ""
        self.reference_source.setText(self._source_text(source, self.reference_frame))
        self._refresh_selection_columns_warning()
        self._populate_mappings(mapping_state)
        self._analysis_input_changed(view_state=view_state)

    def set_raw_frame(self, frame, source="Raw Data", *, report_paste=False):
        previous_raw = self._active_raw_frame()
        mode = self.result_mode.currentText().lower()
        title = "Final Raw Data" if mode == "final" else "Raw Data"
        if not isinstance(frame, pd.DataFrame) or len(frame) > MAX_ROWS:
            self._validate_input_frame(frame, title)
        source_frame = frame.reset_index(drop=True)
        frame = self._analysis_input_frame(trim_trailing_blank_rows(source_frame))
        self._validate_input_frame(frame, title)
        view_state = self._capture_setup_view_state()
        mapping_state = self._mapping_state()
        stored = frame.reset_index(drop=True)
        if mode == "final":
            self.final_match_frame = stored
            model = self.final_raw_model
            error_key = "final_raw"
        else:
            self.raw_frame = stored
            model = self.raw_model
            error_key = "raw"
        self._load_input_sheet(model, source_frame, report_paste=report_paste)
        flag_column = next((column for column in source_frame if "".join(c.lower() for c in column if c.isalnum()) == "testflag"), None)
        if mode == "preview" and flag_column is not None:
            self.group_controls.restore(
                self.group_controls.state,
                source_frame[[flag_column]].rename(columns={flag_column: "TestFlag"}))
        self._input_sheet_errors[error_key] = ""
        self._raw_sources[mode] = self._source_text(source, stored)
        self.raw_source.setText(self._raw_sources[mode])
        self._sync_selection_to_raw(previous_raw)
        self._refresh_selection_columns_warning()
        self._populate_mappings(mapping_state)
        self._analysis_input_changed(view_state=view_state)

    def _load_input_sheet(self, model, frame, *, report_paste=False):
        self._loading_input_sheets = True
        try:
            model.load(frame, report_paste=report_paste)
        finally:
            self._loading_input_sheets = False

    def _input_sheet_changed(self, name):
        """Synchronize an editable grid with the matching domain frames."""
        if self._loading_input_sheets:
            return
        view_state = self._capture_setup_view_state()
        mapping_state = self._mapping_state()
        previous_raw = self._active_raw_frame()
        if name == "reference":
            model = self.reference_model
            title = "Reference"
        elif name == "final_raw":
            model = self.final_raw_model
            title = "Final Raw Data"
        else:
            model = self.raw_model
            title = "Raw Data"
        try:
            states = (self.group_controls.state, self.group_controls.state.get("applied", {}))
            preserve_rows = name == "reference" or any(
                state.get("enabled") or state.get("mark_enabled")
                or state.get("data_selection") is not None for state in states)
            document = model._document_view()
            headers = model.headers()
            if preserve_rows:
                # Keep literal named headers and source rows for participation;
                # unnamed, populated columns use the existing spreadsheet alias.
                headers = [name if str(name).strip() else headers[column]
                           for column, name in enumerate(document.columns)]
            source = document
            if name == "reference":
                source = trim_trailing_blank_rows(document)
            elif preserve_rows:
                previous = self.final_match_frame if name == "final_raw" else self.raw_frame
                selection = self.group_controls.state.get("applied", self.group_controls.state)["data_selection"]
                source = (trim_match_raw_tail(document, selection, previous=previous)
                          if model.preserves_record_positions else trim_trailing_blank_rows(document))
            frame = self._analysis_input_frame(source, headers=headers, preserve_rows=preserve_rows,
                                               source=model._literal_source(document))
            if not frame.empty:
                self._validate_input_frame(frame, title)
            error = ""
        except ValueError as exc:
            frame = pd.DataFrame()
            error = str(exc)
        self._input_sheet_errors[name] = error
        if name == "reference":
            self.reference_frame = frame
            source = self.reference_source
        elif name == "final_raw":
            self.final_match_frame = frame
            source = self.raw_source
            self._raw_sources["final"] = (
                "No data" if frame.empty else self._source_text("Edited", frame)
            )
        else:
            self.raw_frame = frame
            source = self.raw_source
            self._raw_sources["preview"] = (
                "No data" if frame.empty else self._source_text("Edited", frame)
            )
        source.setText(
            f"Fix table · {error}" if error
            else ("No data" if frame.empty else self._source_text("Edited", frame))
        )
        if name != "reference":
            self._sync_selection_to_raw(previous_raw, preserve_positions=model.preserves_record_positions)
        self._refresh_selection_columns_warning()
        changed = model.changed_cells
        change_bounds = model.changed_cell_bounds
        data_only = (change_bounds[0] > 0 if change_bounds is not None
                     else changed is not None and all(row > 0 for row, _ in changed))
        # A whole table paste is not a rename, even when only one column differs.
        if (name != "reference" and frame is self._active_raw_frame()
                and changed and not data_only and not error and not model.full_table_paste
                and len(previous_raw.columns) == len(frame.columns)):
            # Input frames omit empty spreadsheet columns. Find edited names
            # first, then use their position in the compact analysis frame.
            edited = {headers[col] for row, col in changed if row == 0 and col < len(headers)}
            headers_only = all(row == 0 for row, _ in changed)
            renamed = {
                old: new for old, new in zip(previous_raw.columns, frame.columns)
                if old != new and new in edited and
                (headers_only or (old not in frame.columns and new not in previous_raw.columns))
            }
            for mapping in mapping_state:
                mapping["raw_column"] = renamed.get(mapping["raw_column"], mapping["raw_column"])
        same_mapping_controls = (name != "reference" and changed is not None
                                 and data_only
                                 and getattr(self, "_mapping_schema", None) == (tuple(self.reference_frame.columns), tuple(frame.columns)))
        if (name == "reference" and changed is not None
                and data_only
                and getattr(self, "_mapping_schema", None) == (tuple(frame.columns), tuple(self._active_raw_frame().columns))):
            numeric = set(inspect_table(frame)[2])
            candidates = tuple(str(column) for column in frame
                               if column in numeric or str(column).strip().lower().endswith(" reference"))
            same_mapping_controls = candidates == getattr(self, "_mapping_candidates", None)
        # Reference eligibility is rechecked on its edits. When candidates and
        # both schemas are unchanged, value edits cannot change mapping controls.
        if not same_mapping_controls:
            self._populate_mappings(mapping_state)
        controls = self.group_controls
        # With unchanged dimensions and no row projection/pending settings,
        # the queued post-run analysis can prepare the Group plan once.
        defer_groups = (self._auto_run_enabled and not error and not controls.pending
                        and not controls.state["filters"] and not controls.state["sort"]
                        and self.reference_frame.shape == controls.reference.shape
                        and self._active_raw_frame().shape == controls.raw.shape
                        and self.reference_frame.columns.equals(controls.reference.columns)
                        and self._active_raw_frame().columns.equals(controls.raw.columns))
        self._analysis_input_changed(view_state=view_state, prepare_groups=not defer_groups)

    def _active_raw_frame(self):
        return (
            self.final_match_frame
            if self.result_mode.currentText().lower() == "final"
            else self.raw_frame
        )

    def _sync_selection_to_raw(self, previous_raw, *, preserve_positions=False):
        """Keep the applied Data selection when the Raw Data table is replaced.

        Rows keep their record identity when it survives; rows that no longer
        match one fall back to the previous participation at the same position,
        so pasting a corrected table does not silently select everything again.
        """
        from .match_groups import (match_source_ids, missing_excluded_records,
                                   participation_ids, reuse_row_ids, row_ids)
        current = self._active_raw_frame()
        if current.empty:
            # An empty stage has no replacement records. Keep the shared
            # selection for the other stage and for a later paste/undo.
            return
        reuse_row_ids(previous_raw, current)
        old_keys, new_keys = row_ids(previous_raw), row_ids(current)
        if old_keys == new_keys and all(
                config.get("data_selection") is None and config.get("mark_rows") is not None
                and "new_rows" not in config
                for config in (self.group_controls.state, self.group_controls.state.get("applied", {}))):
            return  # No record identity moved; Marks need no remapping.
        records = None
        for config in (self.group_controls.state, self.group_controls.state.get("applied", {})):
            selection = config.get("data_selection")
            if selection is not None:
                if records is None:
                    # Both the draft and applied states must receive the same
                    # mapping, or the settings would look pending forever.
                    old_ids = participation_ids(previous_raw, selection)
                    # The persisted records may belong to the other stage when
                    # this stage is first populated. Do not discard their IDs
                    # just because this stage's previous table was empty.
                    by_key = {record["key"]: record["id"] for record in selection["records"]}
                    by_key.update(zip(old_keys, old_ids))
                    # A cell clear/edit cannot move another record to this row,
                    # even if two records now have identical blank identities.
                    positional = preserve_positions
                    matches = match_source_ids(new_keys, by_key)
                    reserved = set(matches)
                    used = set()
                    records = []
                    for position, (key, match) in enumerate(zip(new_keys, matches)):
                        identifier = (old_ids[position] if positional and position < len(old_ids)
                                      else match)
                        if identifier in used:
                            identifier = None
                        if identifier is None and position < len(old_ids):
                            candidate = old_ids[position]
                            if candidate not in used and candidate not in reserved:
                                identifier = candidate
                        identifier = identifier or uuid4().hex
                        used.add(identifier)
                        records.append({"key": key, "id": identifier})
                retained = missing_excluded_records(selection, records)
                selection["records"] = [dict(record) for record in records] + retained
                known = {record["id"] for record in selection["records"]}
                selection["excluded"] = [identifier for identifier in selection["excluded"]
                                         if identifier in known]
            if len(current) == len(previous_raw):
                marks = config.get("mark_rows")
                if marks is None:  # A state built before Marks were free-form.
                    legacy = set(config.get("new_rows", []))
                    marks = ({"New": [new for old, new in zip(old_keys, new_keys) if old in legacy]}
                             if legacy else {})
                else:
                    remapped = {}
                    for key, assigned in marks.items():
                        assigned_ids = set(assigned)
                        remapped[key] = [new for old, new in zip(old_keys, new_keys)
                                         if old in assigned_ids]
                    marks = remapped
                config["mark_rows"] = {key: assigned for key, assigned in marks.items() if assigned}
                config.pop("new_rows", None)

    def _refresh_selection_columns_warning(self):
        """Flag an applied selection whose filter columns no longer exist."""
        selection = self.group_controls.state.get("applied", {}).get("data_selection")
        if selection is None:
            selection = self.group_controls.state.get("data_selection")
        used = set()
        for row in (selection or {}).get("view_filter_groups", []) or []:
            for spec in row:
                if isinstance(spec, dict) and spec.get("column"):
                    used.add(str(spec["column"]))
        for spec in (selection or {}).get("view_filters", []) or []:
            if isinstance(spec, dict) and spec.get("column"):
                used.add(str(spec["column"]))
        available = {"Order / TestFlag", "Order / Head", "Order / Mark", "Order / Group"}
        available |= {f"Reference / {column}" for column in self.reference_frame.columns}
        available |= {f"Raw Data / {column}" for column in self._active_raw_frame().columns}
        self._selection_columns_missing = used - available

    def _refresh_match_wafer_choices(self, raw):
        from .input_planning import prepare_measurement_choices, same_measurement_choices

        panel = self.wafer_panel
        stage = self.result_mode.currentText().lower()
        state = self._wafer_panel_states[stage]
        groups = state.get("group_columns")
        choice = (stage, None if groups is None else tuple(groups))
        if (choice == self._wafer_panel_choice and raw is not self._wafer_panel_source
                and same_measurement_choices(self._wafer_panel_source, raw,
                                             self._wafer_panel_metrics, self._wafer_panel_actions)):
            self._wafer_panel_source = raw
        if raw is not self._wafer_panel_source or choice != self._wafer_panel_choice:
            panel.die_picker.set_columns(raw.columns)
            counts, self._wafer_panel_metrics, candidates, selected, primary, measurements = prepare_measurement_choices(
                raw, groups is None, groups or (),
            )
            if list(self._wafer_panel_actions) != candidates:
                panel.group_menu.clear()
                self._wafer_panel_actions = {}
                for column in candidates:
                    action = QAction(column, panel.group_menu, checkable=True)
                    panel.group_menu.addAction(action)
                    action.toggled.connect(self._match_wafer_groups_changed)
                    self._wafer_panel_actions[column] = action
            for column, action in self._wafer_panel_actions.items():
                with QSignalBlocker(action):
                    action.setChecked(column in selected)
            panel.group_picker.setText(" / ".join(selected) or "Select grouping columns")
            panel.group_picker.setEnabled(bool(candidates))
            panel.wafer_count.setText(f"{len(measurements)} measurement sets / {len(counts)} {primary or 'groups'} values")
            self._wafer_panel_source, self._wafer_panel_choice = raw, choice
            self._wafer_measurements = measurements
            self._wafer_panel_items = None

        with QSignalBlocker(panel.min_records), QSignalBlocker(panel.die_picker):
            panel.min_records.setValue(state.get("min_records", 0))
            panel.die_picker.setCurrentIndex(max(0, panel.die_picker.findData(state.get("die_column"))))

    def _refresh_match_wafer_items(self, point_rows):
        panel = self.wafer_panel
        threshold = panel.min_records.value()
        disabled = frozenset(self._current_wafer_choices().get("disabled_wafers", ()))
        signature = (point_rows, threshold, disabled)
        if signature == self._wafer_panel_items:
            return
        metadata_changed = self._wafer_panel_items is None
        self._wafer_panel_items = signature
        selected = set(point_rows)
        with QSignalBlocker(panel.wafer_list):
            if panel.wafer_list.topLevelItemCount() != len(self._wafer_measurements) or any(
                panel.wafer_list.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) != measurement.key
                or panel.wafer_list.topLevelItem(i).text(1) != str(len(measurement.rows))
                for i, measurement in enumerate(self._wafer_measurements)
            ):
                panel.wafer_list.clear()
                for measurement in self._wafer_measurements:
                    item = QTreeWidgetItem([measurement.label, str(len(measurement.rows))])
                    item.setData(0, Qt.ItemDataRole.UserRole, measurement.key)
                    panel.wafer_list.addTopLevelItem(item)
            for i, measurement in enumerate(self._wafer_measurements):
                item = panel.wafer_list.topLevelItem(i)
                if metadata_changed:
                    item.setText(0, measurement.label)
                    item.setToolTip(0, measurement.detail)
                    item.setToolTip(1, measurement.detail)
                    item.setSizeHint(0, QSize(0, 20 * len(measurement.label.splitlines()) + 12))
                active = sum(row in selected for row in measurement.rows)
                hidden = len(measurement.rows) <= threshold
                if hidden or measurement.key in disabled:
                    state = Qt.CheckState.Unchecked
                elif active == len(measurement.rows):
                    state = Qt.CheckState.Checked
                else:
                    state = Qt.CheckState.PartiallyChecked
                item.setCheckState(0, state)
                item.setHidden(hidden)

    def _match_wafer_changed(self, top_left, _bottom_right, roles):
        tree = self.wafer_panel.wafer_list
        # Font and layout updates also change item data, even on a partially checked wafer.
        if tree.signalsBlocked() or Qt.ItemDataRole.CheckStateRole not in roles:
            return
        index = top_left.row()
        item = tree.topLevelItem(index)
        if item is not None and not item.isHidden() and item.checkState(0) != Qt.CheckState.PartiallyChecked:
            key = self._wafer_measurements[index].key
            # A partially checked row is enabled. Toggle the wafer regardless
            # of which check state Qt advances the indicator to.
            enable = key in self._current_wafer_choices().get("disabled_wafers", ())
            self._set_match_wafers({key}, enable)
            self._apply_wafer_participation()

    def _match_wafer_menu(self, point):
        tree = self.wafer_panel.wafer_list
        item = tree.itemAt(point)
        if item is None:
            return
        measurement = self._wafer_measurements[tree.indexOfTopLevelItem(item)]
        menu = QMenu(tree)
        menu.addAction("Check All", lambda: self._check_all_wafer_points(measurement))
        menu.exec(tree.viewport().mapToGlobal(point))
        menu.deleteLater()

    def _check_all_wafer_points(self, measurement):
        changed = self._set_match_wafers({measurement.key}, True)
        points = self._set_row_checks(measurement.rows, True, included=self._match_point_selected_rows())
        if points:
            self.group_controls.refresh()
        if changed or points:
            self._apply_wafer_participation()

    def _current_wafer_choices(self):
        return self._wafer_panel_states[self.result_mode.currentText().lower()]

    def _set_match_wafers(self, keys, checked):
        choices = self._current_wafer_choices()
        before = set(choices.get("disabled_wafers", ()))
        after = before - keys if checked else before | keys
        if before == after:
            return False
        if after:
            choices["disabled_wafers"] = sorted(after)
        else:
            choices.pop("disabled_wafers", None)
        self._stage_sync_inputs = None
        return True

    def _check_match_wafers(self, checked):
        threshold = self.wafer_panel.min_records.value()
        keys = {measurement.key for measurement in self._wafer_measurements if len(measurement.rows) > threshold}
        if self._set_match_wafers(keys, checked):
            self._apply_wafer_participation()

    def _match_wafer_groups_changed(self):
        state = self._wafer_panel_states[self.result_mode.currentText().lower()]
        state["group_columns"] = [column for column, action in self._wafer_panel_actions.items() if action.isChecked()]
        self._stage_sync_inputs = None
        self._apply_wafer_participation()

    def _match_wafer_threshold_changed(self, threshold):
        self._wafer_panel_states[self.result_mode.currentText().lower()]["min_records"] = threshold
        self._stage_sync_inputs = None
        self._apply_wafer_participation()

    def _match_die_column_changed(self):
        state = self._wafer_panel_states[self.result_mode.currentText().lower()]
        state["die_column"] = self.wafer_panel.die_picker.currentData()
        self._apply_wafer_participation()

    def _match_point_selected_rows(self):
        from .match_groups import GroupPlan, participation_rows

        controls = self.group_controls
        if controls.plan is not None and not controls.pending:
            return controls.plan.included_rows
        applied = controls.state["applied"]
        selection = applied.get("data_selection")
        if controls.plan is not None and selection is None and applied.get("filters"):
            try:
                return GroupPlan(controls.raw, controls.flags_frame(), applied,
                                 controls.reference).included_rows
            except (ValueError, IndexError):
                # A table edit can temporarily make the applied filters unusable.
                pass
        return participation_rows(controls.raw, selection)

    def _match_wafer_excluded_rows(self, raw):
        from .input_planning import wafer_excluded_rows

        measurements = self._wafer_measurements if raw is self._wafer_panel_source else None
        return wafer_excluded_rows(raw, self._current_wafer_choices(), measurements=measurements)

    def _refresh_group_projection(self):
        controls = self.group_controls
        raw = self._active_raw_frame()
        controls.set_sources(self.reference_frame, raw)
        self._refresh_match_wafer_choices(raw)
        plan = controls.plan
        selected = self._match_point_selected_rows()
        self._refresh_match_wafer_items(selected)
        selection = controls.state.get("applied", controls.state).get("data_selection") or {}
        hide = bool(selection.get("hide_excluded"))
        # An invalid Group draft must not disable an applied Data Selection.
        projected = len(raw) > 0 and (hide or (plan is not None and bool(controls.state["filters"] or controls.state["sort"])))
        rows = plan.display_rows if projected and plan is not None else None
        if projected and hide:
            included = set(selected) - self._match_wafer_excluded_rows(raw)
            order = rows if rows is not None else range(len(raw))
            rows = tuple(row for row in order if row in included)
        mode = self.result_mode.currentText().lower()
        for name, view, source in (("reference", self.reference_view, self.reference_model),
                                   (mode, self.raw_view, self.final_raw_model if mode == "final" else self.raw_model)):
            proxy = self._group_proxies[name]
            displayed = rows
            if name == "reference" and rows is not None and len(self.reference_frame) > len(raw):
                # Excess Reference rows have no Raw selection and must remain editable.
                displayed = (*rows, *range(len(raw), len(self.reference_frame)))
            proxy.set_rows(displayed)
            model = proxy if projected else source
            if view.model() is not model:
                view.setModel(model)
        order_rows = sorted(rows) if projected else range(max(len(controls.raw), controls.order_model.document_shape()[0]))
        self.group_settings_dialog.set_rows(controls.raw, order_rows)
        self._refresh_table_sizes()
        self.group_settings_action.setEnabled(True)
        self.manage_groups_action.setEnabled(True)
        index = self.results_tabs.indexOf(self.group_plot_page)
        # Mark alone groups a workbook without TestFlags, so the tab follows the
        # resolved plan instead of the Head-groups switch.
        grouped = bool(plan is not None and plan.enabled)
        if grouped and index < 0:
            self.results_tabs.addTab(self.group_plot_page, "Group plots")
        elif not grouped and index >= 0:
            self.results_tabs.removeTab(index)
            self.group_plot_page.hide()
        # Every Match Type exposes the same per-measurement results. TEM used
        # to calculate these values but hide their tab, which made its result
        # surface inconsistent with KLA and NOVA.
        wafer_index = self.results_tabs.indexOf(self.wafer_groups_widget)
        if wafer_index < 0:
            self.results_tabs.insertTab(1, self.wafer_groups_widget, "Single-Wafer metrics")

    def _group_controls_changed(self):
        if self._loading_input_sheets:
            return
        self._refresh_group_projection()
        self._analysis_current = False
        self._group_only_pending = self.result is not None
        if hasattr(self, "document"):
            self.document.identity_timer.start()

    def _refresh_table_sizes(self):
        from .sheet import table_size_text
        raw = self.final_raw_model if self.result_mode.currentText().lower() == "final" else self.raw_model
        for label, view, source in (
                (self.reference_source, self.reference_view, self.reference_model),
                (self.raw_source, self.raw_view, raw)):
            rows, columns = source.data_shape()
            projected = getattr(view.model(), "rows", None)
            visible = sum(0 < row <= rows for row in projected) if projected is not None else None
            label.setText(table_size_text(rows, columns, visible_rows=visible))

    def _apply_group_clicked(self):
        try:
            self.run_analysis()
        except ValueError as error:
            QMessageBox.warning(self, "Cannot apply group settings", str(error))
        else:
            self.group_settings_dialog.accept()

    def _import_group_frames(self, reference, raw, flags):
        # One explicit column-assignment import; never infer duplicate Ref/Raw columns.
        model = self.final_raw_model if self.result_mode.currentText() == "Final" else self.raw_model
        try:
            reference = self.reference_model.merge_clipboard_frame(reference)
            raw = model.merge_clipboard_frame(raw)
        except ValueError as error:
            QMessageBox.warning(self, "Import combined", str(error))
            return
        self._auto_run_pending = False
        self.set_reference_frame(reference, "Combined clipboard")
        self.set_raw_frame(raw, "Combined clipboard", report_paste=True)
        state = copy_group_state(self.group_controls.state)
        self.group_controls.restore(state, flags)
        self.group_controls.flags_changed()

    def _capture_setup_view_state(self):
        if not hasattr(self, "setup_splitter"):
            return None
        return (
            tuple(self.setup_splitter.sizes()),
            self.setup_scroll.verticalScrollBar().value(),
        )

    def _analysis_input_changed(self, *_, view_state=None, prepare_groups=True):
        """Refresh valid post-run edits without blanking plots or layout first."""
        if self._chart_edits.preview_rows:
            self._chart_edits.clear_highlight()
        model = self.final_raw_model if self.result_mode.currentText().lower() == 'final' else self.raw_model
        changed = model.changed_cells
        # This is a cost hint, never proof of correctness. Sparse updates still
        # prove the complete baseline and schema before publishing any delta.
        self._linked_value_hint = ((id(model), model.revision, len(changed))
                                   if changed is not None else None)
        self._cancel_linked_refresh()
        for child in self._stage_windows:
            context = self._stage_window_context.get(child)
            if context is None or not isinstance(child, QWidget):
                continue
            kind, _stage = context
            follows = kind == "correlation" or (kind == "map" and (
                self._workspace_data_follows_workbook() or getattr(child, "_copy_from_wkb", False)))
            if follows and (getattr(child, "_copy_from_wkb", True)
                            or getattr(child, "_copy_reference_from_wkb", False)):
                self._set_child_refresh_pending(child, True)
        self._analysis_current = False
        self._group_only_pending = False
        if prepare_groups:
            self._refresh_group_projection()
        else:
            self._refresh_table_sizes()
        if self._auto_run_enabled:
            if self._pending_auto_view_state is None:
                self._pending_auto_view_state = (
                    view_state or self._capture_setup_view_state()
                )
            self._update_state()
            self._queue_auto_analysis()
        else:
            self._invalidate_analysis()
        if self._stage_windows:
            generation = self._linked_generation
            QTimer.singleShot(0, lambda: self.queue_stage_refresh()
                              if generation == self._linked_generation else None)

    def _raw_table_pasted(self):
        """Re-run a valid workbook after the user has opted in by running once."""
        self._queue_auto_analysis()

    def _queue_auto_analysis(self):
        """Coalesce valid post-run edits into one layout-preserving analysis."""
        if not self._auto_run_enabled or self.group_controls.pending:
            return
        # Cell editor commits arrive outside the view's paste/undo key handler.
        # Give consecutive edits the same quiet period on costly linked workbooks.
        linked_edit = (self._stage_windows and self.raw_view.model().changed_cells is not None
                       and (self._active_raw_frame().size >= 8192 or self._heavy_linked_graphics()))
        if self.raw_view.keyboard_editing or linked_edit:
            self._auto_run_pending = True
            self._raw_keyboard_timer.start()
            return
        if self._auto_run_pending:
            if not self._raw_keyboard_timer.isActive():
                return
            # A non-keyboard action must not be held by the typing debounce.
            self._raw_keyboard_timer.stop()
        self._auto_run_pending = True
        QTimer.singleShot(0, self._run_paste_analysis)

    def _run_paste_analysis(self):
        if self._raw_keyboard_timer.isActive():
            return  # An older zero-delay callback cannot bypass the latest keys.
        if not self._auto_run_pending:
            return  # An explicit analysis/export already covered this request.
        if (self.raw_view.keyboard_editing or
                (self._stage_windows and self.raw_view.state() == self.raw_view.State.EditingState)):
            # A modal paste decision or the next cell editor is still open.
            self._raw_keyboard_timer.start()
            return
        self._auto_run_pending = False
        view_state = self._pending_auto_view_state
        self._pending_auto_view_state = None
        if not self._auto_run_enabled or not self.analyze_button.isEnabled() or self.group_controls.pending:
            if view_state is not None:
                sizes, scroll_value = view_state
                self._restore_setup_view_state(sizes, scroll_value)
            return
        try:
            self._background_stage_refresh = True
            try:
                self.run_analysis(apply_groups=False)
            finally:
                self._background_stage_refresh = False
            if view_state is not None:
                sizes, scroll_value = view_state
                self._restore_setup_splitter_layout(sizes)
                QTimer.singleShot(
                    0,
                    lambda saved_sizes=sizes, saved_scroll=scroll_value:
                    self._restore_setup_view_state(saved_sizes, saved_scroll),
                )
        except Exception as error:
            self._set_status(
                f"Automatic analysis could not run: {error}", warning=True
            )

    def _mapping_state(self):
        """Capture complete and incomplete mapping edits across input-table changes."""
        state = []
        for row in range(self.mapping_table.rowCount()):
            use = self.mapping_table.item(row, 0)
            name = self.mapping_table.item(row, 1)
            reference = self.mapping_table.item(row, 2)
            picker = self.mapping_table.cellWidget(row, 3)
            if reference is None:
                continue
            requested_raw = ""
            if picker is not None:
                requested_raw = picker.property("requestedRawColumn")
                if requested_raw is None:
                    requested_raw = picker.currentText()
            state.append({
                "reference_column": reference.text(),
                "auto_suggest": reference.data(Qt.ItemDataRole.UserRole) is not False,
                "checked": bool(
                    use is not None
                    and use.checkState() == Qt.CheckState.Checked
                ),
                "name": name.text().strip() if name is not None else "",
                "raw_column": str(requested_raw or ""),
                "bias_limit": self.mapping_table.cellWidget(row, 10).findChild(QDoubleSpinBox).value(),
                "show_bias_limit": self.mapping_table.cellWidget(row, 10).findChild(QCheckBox).isChecked(),
                "unit": self.mapping_table.cellWidget(row, MAPPING_UNIT_COLUMN).currentData(),
            })
        return state

    def _clear_stage_frames(self):
        self.preview_frame = pd.DataFrame()
        self.final_frame = pd.DataFrame()
        self.preview_model.set_frame(self.preview_frame)
        self.final_model.set_frame(self.final_frame)

    def set_preview_frame(self, frame, source="Preview FullMap"):
        if self.raw_frame.empty:
            raise ValueError("Paste the matching Raw Data before Preview FullMap.")
        self._validate_input_frame(frame, "Preview FullMap")
        self.preview_frame = frame.reset_index(drop=True)
        self.preview_map_frame = None
        self.preview_model.set_frame(self.preview_frame)
        self._update_state()

    def set_final_frame(self, frame, source="Final Raw Data"):
        if self.raw_frame.empty:
            raise ValueError("Paste the matching Raw Data before Final Raw Data.")
        self._validate_input_frame(frame, "Final Raw Data")
        self.final_frame = frame.reset_index(drop=True)
        self.final_map_frame = None
        self.final_model.set_frame(self.final_frame)
        self._update_state()

    @staticmethod
    def _analysis_input_frame(frame, *, headers=None, preserve_rows=True, source=None):
        """Exclude empty columns and optionally exclude blank rows."""
        if source is not None:
            from .table_version import LiteralFrameSource
            if isinstance(source, LiteralFrameSource) and source.matches(frame, source.version):
                version = source.version
                names = tuple(frame.columns) if headers is None else tuple(headers)
                if (version.row_count and version.columns and names == version.headers
                        and all(name.strip() for name in version.headers)
                        and all(column[0].strip() for column in version.columns)
                        and (preserve_rows or all(map(str.strip, version.columns[0])))):
                    # Nothing is removed or renamed. Keep readonly data, with
                    # independent pandas metadata; validation still follows.
                    return frame.copy(deep=False)
        def nonblank(value):
            if isinstance(value, str):
                return bool(value.strip(None))
            missing = pd.isna(value)
            return False if np.isscalar(missing) and missing else bool(str(value).strip())

        # Keep the mixed/typed fallback, but classify a large literal sheet in
        # pandas' native loop instead of checking every cell in Python.
        literal_strings = (not preserve_rows and pd.api.types.infer_dtype(
            frame.to_numpy(copy=False).ravel("K"), skipna=False) == "string")
        if preserve_rows or literal_strings:
            # Presence needs one nonblank value, not normalization of all cells.
            columns = np.fromiter((any(nonblank(value) for value in column)
                                   for _name, column in frame.items()), dtype=bool,
                                  count=len(frame.columns))
            if not preserve_rows:
                rows = np.zeros(len(frame), dtype=bool)
                for column in np.flatnonzero(columns):
                    pending = np.flatnonzero(~rows)
                    if not len(pending):
                        break
                    values = frame.iloc[:, column].to_numpy(copy=False)
                    rows[pending] = np.fromiter((bool(value.strip(None)) for value in values[pending]),
                                               dtype=bool, count=len(pending))
        else:
            text = frame.fillna("").astype(str)
            populated = text.apply(lambda column: column.str.strip().ne(""))
            columns = populated.any(axis=0).to_numpy()
            rows = populated.any(axis=1)
        result = frame.iloc[:, columns].copy()
        if headers is None:
            headers = [name if str(name).strip() else f"Column {column_letter(column)}"
                       for column, name in enumerate(frame.columns)]
        result.columns = [name for name, keep in zip(headers, columns) if keep]
        if not preserve_rows:
            result = result.loc[rows]
        return result.reset_index(drop=True)

    @staticmethod
    def _validate_input_frame(frame, name):
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            raise ValueError(f"{name} must contain headers and at least one data row.")
        if len(frame) > MAX_ROWS:
            raise ValueError(f"{name} supports at most {MAX_ROWS:,} rows.")
        if not frame.columns.is_unique:
            raise ValueError(f"{name} column names must be unique.")

    @staticmethod
    def _source_text(_source, frame):
        # The paired tables only report their size; the file name and origin are
        # already visible in the window title and File menu.
        from .sheet import table_size_text
        return table_size_text(len(trim_trailing_blank_rows(frame)), len(frame.columns))

    def _populate_mappings(self, selected=None):
        rows = _mapping_choice_rows(selected)
        raw_frame = self._active_raw_frame()
        self._mapping_schema = (tuple(self.reference_frame.columns), tuple(raw_frame.columns))
        numeric_columns = set(inspect_table(self.reference_frame)[2])
        reference_columns = [
            str(column)
            for column in self.reference_frame.columns
            if column in numeric_columns
            or str(column).strip().lower().endswith(" reference")
        ]
        self._mapping_candidates = tuple(reference_columns)
        self.mapping_table.blockSignals(True)
        self.mapping_table.setRowCount(len(rows))
        for row, mapping_state in enumerate(rows):
            reference_column = mapping_state["reference_column"]
            default_name = (
                reference_column[:-len(" Reference")].strip()
                if reference_column.strip().lower().endswith(" reference")
                else reference_column.strip()
            )
            mapping_state = {
                "checked": False,
                "name": default_name,
                "raw_column": "",
                **mapping_state,
            }
            use = QTableWidgetItem()
            use.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            use.setToolTip("Click anywhere in this cell, or press Space, to toggle this parameter's use in analysis.")
            use.setCheckState(
                Qt.CheckState.Checked
                if mapping_state["checked"]
                else Qt.CheckState.Unchecked
            )
            self.mapping_table.setItem(row, 0, use)
            self.mapping_table.setItem(
                row,
                1,
                QTableWidgetItem(mapping_state["name"] or default_name),
            )
            reference_item = QTableWidgetItem(reference_column)
            reference_item.setData(Qt.ItemDataRole.UserRole, mapping_state.get("auto_suggest", True))
            reference_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.mapping_table.setItem(row, 2, reference_item)
            raw_picker = ScrollSafeComboBox()
            raw_picker.addItem("")
            raw_picker.addItems([str(column) for column in raw_frame.columns])
            requested_raw = mapping_state["raw_column"]
            raw_picker.setProperty("requestedRawColumn", requested_raw)
            if requested_raw and requested_raw not in raw_frame.columns:
                raw_picker.addItem(requested_raw)
                raw_picker.setItemData(raw_picker.count() - 1, "Column missing from Raw Data.", Qt.ItemDataRole.ToolTipRole)
            raw_picker.setCurrentText(requested_raw)
            raw_picker.setToolTip(
                "Choose a Raw Data column for this Reference parameter."
            )
            raw_picker.currentTextChanged.connect(
                lambda text, picker=raw_picker: self._raw_mapping_changed(
                    picker, text
                )
            )
            self.mapping_table.setCellWidget(row, 3, raw_picker)
            self._mapping_cell_context_menu(raw_picker)
            limit_cell = QWidget()
            limit_layout = QHBoxLayout(limit_cell)
            limit_layout.setContentsMargins(4, 0, 4, 0)
            limit_layout.setSpacing(4)
            show_limit = QCheckBox(objectName="showBiasLimit")
            show_limit.setToolTip("Show red dashed ±limit lines on this parameter's absolute Bias plot.")
            show_limit.setAccessibleName(f"Show Bias limit for {reference_column}")
            show_limit.setChecked(mapping_state.get("show_bias_limit", False))
            limit_spin = QDoubleSpinBox(objectName="biasLimit")
            limit_spin.setDecimals(6)
            limit_spin.setRange(0, float(np.finfo(float).max))
            limit_spin.setSingleStep(.1)
            limit_spin.setKeyboardTracking(False)
            limit_spin.setValue(mapping_state.get("bias_limit") if mapping_state.get("bias_limit") is not None else self._default_bias_limit)
            auto_unit = parse_unit(reference_column)
            unit_picker = ScrollSafeComboBox()
            unit_picker.addItem("Auto", None)
            for unit in PARAMETER_UNITS:
                unit_picker.addItem(unit, unit)
            unit_picker.setCurrentIndex(unit_picker.findData(mapping_state.get("unit")))
            unit_picker.setAccessibleName(f"Unit for {reference_column}")
            unit_picker.setToolTip(f"Auto uses {auto_unit} from the Reference column. This setting labels values without converting them.")
            self.mapping_table.setCellWidget(row, MAPPING_UNIT_COLUMN, unit_picker)
            self._mapping_cell_context_menu(unit_picker)
            limit_spin.setSuffix(" " + (unit_picker.currentData() or auto_unit))
            unit_picker.currentIndexChanged.connect(
                lambda _index, picker=unit_picker, spin=limit_spin, inferred=auto_unit:
                    self._mapping_unit_changed(picker.currentData() or inferred, spin)
            )
            limit_spin.setToolTip("Count |Bias| > limit in this parameter's unit. Equal-to-limit and non-finite values are not counted.\n"
                                  "The checkbox controls only the red limit lines, not the count. Bias % is not used.")
            limit_spin.setAccessibleName(f"Bias limit for {reference_column}")
            limit_layout.addWidget(show_limit)
            limit_layout.addWidget(limit_spin, 1)
            self.mapping_table.setCellWidget(row, 10, limit_cell)
            self._mapping_cell_context_menu(limit_cell)
            limit_spin.valueChanged.connect(lambda _value, cell=limit_cell: self._bias_limit_changed(cell))
            show_limit.toggled.connect(lambda _checked, cell=limit_cell: self._bias_limit_changed(cell))
            for column in range(4, 12):
                if column == 10:
                    continue
                result_item = QTableWidgetItem("")
                result_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                )
                self.mapping_table.setItem(row, column, result_item)
            button = QPushButton("Show Die Map")
            button.setEnabled(False)
            button.clicked.connect(lambda _=False, r=row: self.show_bias_die_map(r))
            self.mapping_table.setCellWidget(row, 12, button)
        self.mapping_table.blockSignals(False)
        self._sync_select_all_mappings()

    def add_parameter_mapping(self):
        present = {self.mapping_table.item(row, 2).text() for row in range(self.mapping_table.rowCount())}
        choices = list(self._mapping_candidates)
        if not choices:
            return
        default = next((i for i, column in enumerate(choices) if column not in present), 0)
        column, accepted = QInputDialog.getItem(self, "Add parameter mapping", "Reference column:", choices, default, False)
        if not accepted:
            return
        state = self._mapping_state()
        base = column[:-len(" Reference")].strip() if column.strip().lower().endswith(" reference") else column.strip()
        name = base
        if column in present:
            names = {row["name"] for row in state}
            number = 2
            while f"{base} {number}" in names:
                number += 1
            name = f"{base} {number}"
        state.append({"reference_column": column, "checked": False,
                      "name": name, "raw_column": "", "auto_suggest": False})
        self._removed_mapping_columns.discard(column)
        self._populate_mappings(state)
        self._analysis_input_changed()

    def _mapping_cell_context_menu(self, cell):
        for widget in (cell, *cell.findChildren(QWidget)):
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        # Handle the editor's event before QAbstractSpinBox can route it to
        # its built-in text menu. Child wrappers need no Python signal slots.
        if event.type() == QEvent.Type.ContextMenu and isinstance(watched, QWidget):
            viewport = self.mapping_table.viewport()
            cell = watched
            while cell.parentWidget() is not None and cell.parentWidget() is not viewport:
                cell = cell.parentWidget()
            if cell.parentWidget() is viewport:
                self._mapping_context_menu(viewport.mapFromGlobal(event.globalPos()),
                                           row=self.mapping_table.rowAt(cell.y() + 1))
                return True
        return super().eventFilter(watched, event)

    def _mapping_context_menu(self, position, *, row=None):
        if row is None:
            row = self.mapping_table.indexAt(position).row()
        if row < 0:
            return
        self.mapping_table.setCurrentCell(row, 1)
        menu = QMenu(self.mapping_table)
        menu.addAction("Delete", lambda: self.remove_parameter_mapping(row))
        menu.exec(self.mapping_table.viewport().mapToGlobal(position))
        menu.deleteLater()

    def remove_parameter_mapping(self, row):
        """Remove the targeted row, independently of its Use checkbox."""
        state = self._mapping_state()
        if not 0 <= row < len(state):
            return
        removed = {state.pop(row)["reference_column"]}
        self._removed_mapping_columns.update(removed - {row["reference_column"] for row in state})
        self._populate_mappings(state)
        self._analysis_input_changed()
        if not self.analyze_button.isEnabled():
            self._invalidate_analysis()
            self.group_plot_page.set_result(None)

    def _raw_mapping_changed(self, picker, text):
        picker.setProperty("requestedRawColumn", text)
        self._analysis_input_changed()

    def _mapping_unit_changed(self, unit, spin):
        spin.setSuffix(" " + unit)
        self._analysis_input_changed(prepare_groups=False)

    def _mapping_item_changed(self, item):
        if item is not None and item.column() == 0:
            self._sync_select_all_mappings()
        self._analysis_input_changed()

    def _set_all_mappings_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.mapping_table.blockSignals(True)
        try:
            for row in range(self.mapping_table.rowCount()):
                item = self.mapping_table.item(row, 0)
                if item is not None:
                    item.setCheckState(state)
        finally:
            self.mapping_table.blockSignals(False)
        self._sync_select_all_mappings()
        self._analysis_input_changed()

    def _sync_select_all_mappings(self):
        row_count = self.mapping_table.rowCount()
        all_checked = row_count > 0 and all(
            self.mapping_table.item(row, 0) is not None
            and self.mapping_table.item(row, 0).checkState()
            == Qt.CheckState.Checked
            for row in range(row_count)
        )
        self.select_all_mappings.blockSignals(True)
        self.select_all_mappings.setEnabled(row_count > 0)
        self.select_all_mappings.setChecked(all_checked)
        self.select_all_mappings.blockSignals(False)

    def selected_mappings(self):
        raw_frame = self._active_raw_frame()
        mappings = []
        for row in range(self.mapping_table.rowCount()):
            use = self.mapping_table.item(row, 0)
            if use is None or use.checkState() != Qt.CheckState.Checked:
                continue
            name = self.mapping_table.item(row, 1).text().strip()
            reference_column = self.mapping_table.item(row, 2).text()
            raw_column = self.mapping_table.cellWidget(row, 3).currentText()
            if reference_column not in self.reference_frame.columns:
                raise ValueError(f"Reference column is missing: {reference_column}.")
            if not raw_column or raw_column not in raw_frame.columns:
                raise ValueError(f"Choose a Raw Data column for {reference_column}.")
            cell = self.mapping_table.cellWidget(row, 10)
            mappings.append(ParameterMapping(name, reference_column, raw_column,
                                             cell.findChild(QDoubleSpinBox).value(),
                                             cell.findChild(QCheckBox).isChecked(),
                                             unit=self.mapping_table.cellWidget(row, MAPPING_UNIT_COLUMN).currentData()))
        if not mappings:
            raise ValueError("Select at least one parameter mapping.")
        return tuple(mappings)

    def _selected_bias_views(self):
        views = []
        if self.absolute_bias.isChecked():
            views.append("absolute")
        if self.percent_bias.isChecked():
            views.append("percent")
        return tuple(views)

    def _bias_view_changed(self, _checked):
        """Bias plots are optional: unchecking one removes its plot."""
        views = self._selected_bias_views()
        if views and self._primary_bias_mode not in views:
            self._primary_bias_mode = views[0]
        if self.result is not None:
            self._draw_all_parameters()
            self.group_plot_page.render()

    def _bias_limit_changed(self, cell):
        row = next((r for r in range(self.mapping_table.rowCount()) if self.mapping_table.cellWidget(r, 10) is cell), None)
        if row is None:
            return
        parameter = self.mapping_table.item(row, 1).text().strip()
        value = cell.findChild(QDoubleSpinBox).value()
        show = cell.findChild(QCheckBox).isChecked()
        if self.result is not None and parameter in self.result.parameter_names:
            if self.result.bias_limits[parameter] != value:
                self.result.set_bias_limit(value, parameter)
            self.summary_model.set_frame(self.result.summary)
            self._show_mapping_results()
            self.workbook.mappings = tuple(replace(m, bias_limit=value, show_bias_limit=show) if m.name == parameter else m
                                           for m in self.workbook.mappings)
            self._draw_bias_limit(parameter)
            for detail in self.plot_groups.get(parameter, {}).get("wafer_details", {}).values():
                detail["workbook"].mappings = tuple(replace(m, bias_limit=value, show_bias_limit=show) for m in detail["workbook"].mappings)
                if detail["result"].bias_limits[parameter] != value:
                    detail["result"].set_bias_limit(value, parameter)
                detail["signature"] = (detail["workbook"].mappings[0], self.workbook.result_mode, self._selected_bias_views())
                self._draw_bias_limit(parameter, detail)
            for (key, name), block in self.group_plot_page.plot_groups.items():
                if name == parameter:
                    block["result"].set_bias_limit(value, parameter)
                    self._draw_bias_limit(parameter, block)
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _clear_mapping_results(self):
        for window in self._bias_die_maps.values():
            if not sip.isdeleted(window):
                window.statusBar().showMessage("Analysis changed. Run analysis to update this Die Map.")
        self.mapping_table.blockSignals(True)
        for row in range(self.mapping_table.rowCount()):
            button = self.mapping_table.cellWidget(row, 12)
            if button is not None:
                button.setEnabled(False)
            for column in range(4, self.mapping_table.columnCount()):
                item = self.mapping_table.item(row, column)
                if item is not None:
                    item.setText("")
                    self._style_mapping_metric(item, "", None)
        self.mapping_table.blockSignals(False)

    def _show_mapping_results(self):
        if self.result is None:
            self._clear_mapping_results()
            return
        summaries = {
            (str(row["Parameter"]), str(row["Reference column"]), str(row["Raw column"])): row
            for _, row in self.result.summary.iterrows()
        }
        fields = (
            "Slope", "Intercept", "R²", "Valid pairs", "Match type", "Result mode", "Bias limit", "Bias out of range"
        )
        self.mapping_table.blockSignals(True)
        for row in range(self.mapping_table.rowCount()):
            key = (self.mapping_table.item(row, 1).text().strip(),
                   self.mapping_table.item(row, 2).text(), self.mapping_table.cellWidget(row, 3).currentText())
            summary = summaries.get(key) if self.mapping_table.item(row, 0).checkState() == Qt.CheckState.Checked else None
            self.mapping_table.cellWidget(row, 12).setEnabled(summary is not None)
            for column, field in enumerate(fields, start=4):
                if field == "Bias limit":
                    continue
                item = self.mapping_table.item(row, column)
                value = None if summary is None else summary[field]
                if value is None or pd.isna(value):
                    text = ""
                elif isinstance(value, (float, np.floating)):
                    text = f"{float(value):.8g}"
                else:
                    text = str(value)
                item.setText(text)
                self._style_mapping_metric(item, field, value)
                if field == "Bias out of range" and summary is not None:
                    unit = "dimensionless" if summary["Bias unit"] == "1" else summary["Bias unit"]
                    item.setToolTip(f"|Bias| > {summary['Bias limit']:g} {unit}; includes all finite analysis rows.\n"
                                    "Equal-to-limit and missing/non-finite values are not counted.")
        self.mapping_table.blockSignals(False)
        from .bias_die_map import refresh_bias_map
        for parameter, window in self._bias_die_maps.items():
            if not sip.isdeleted(window) and window.isVisible() and parameter in self.result.parameter_names:
                try:
                    refresh_bias_map(self, window, parameter)
                except ValueError as error:
                    window.set_data((), checked_keys=())
                    window.empty.setText(str(error))

    def show_bias_die_map(self, row):
        if self.result is None:
            return None
        from .bias_die_map import open_bias_map
        parameter = self.mapping_table.item(row, 1).text().strip()
        try:
            return open_bias_map(self, parameter)
        except ValueError as error:
            QMessageBox.warning(self, "Die Map unavailable", str(error))
            return None

    def _style_mapping_metric(self, item, field, value):
        """Apply accessible threshold styling without changing numeric text."""
        item.setBackground(QBrush())
        item.setForeground(QBrush())
        item.setToolTip("")
        font = item.font()
        font.setBold(False)
        item.setFont(font)
        message = _metric_warning(field, value, self.metric_highlighting)
        if not message:
            return
        dark = self.palette().color(QPalette.ColorRole.Base).lightness() < 128
        item.setBackground(QColor("#4a1822" if dark else "#fff0f1"))
        item.setForeground(QColor("#ffb4bd" if dark else "#a3132b"))
        item.setToolTip(message)
        font.setBold(True)
        item.setFont(font)

    def set_metric_highlighting(self, limits, *, refresh=True):
        self.metric_highlighting = _metric_highlighting_limits(limits)
        for model in self.findChildren(DataFrameModel):
            model.set_quality_limits(self.metric_highlighting)
        if refresh:
            self._show_mapping_results()
            self.document.refresh_identity()

    def edit_metric_highlighting(self):
        dialog = QDialog(self, objectName="metricHighlightingDialog")
        dialog.setWindowTitle("Metric highlighting")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 12)
        layout.setSpacing(12)
        form = QGridLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)
        fields = {}
        for row, (key, label, name) in enumerate((
                ("slope_min", "Slope minimum", "slopeHighlightMinimum"),
                ("slope_max", "Slope maximum", "slopeHighlightMaximum"),
                ("rsq_min", "R² minimum", "rsqHighlightMinimum"))):
            spin = QDoubleSpinBox(dialog, objectName=name)
            spin.setDecimals(6)
            spin.setRange(*((0, 1) if key == "rsq_min" else (-1_000_000, 1_000_000)))
            spin.setSingleStep(.01)
            spin.setValue(self.metric_highlighting[key])
            form.addWidget(QLabel(label), row, 0)
            form.addWidget(spin, row, 1)
            fields[key] = spin
        form.setColumnStretch(1, 1)
        layout.addLayout(form)
        error = _label("", "hint")
        error.setWordWrap(True)
        layout.addWidget(error)
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        apply = QPushButton("Apply", objectName="primary")
        buttons.addButton(apply, QDialogButtonBox.ButtonRole.ApplyRole)
        apply.clicked.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        def validate():
            valid = fields["slope_min"].value() <= fields["slope_max"].value()
            apply.setEnabled(valid)
            error.setText("" if valid else "Slope minimum must not exceed maximum.")
        for spin in fields.values():
            spin.valueChanged.connect(validate)
        fit_window_to_screen(dialog, (480, 300), minimum=(420, 280))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_metric_highlighting({key: spin.value() for key, spin in fields.items()})
        dialog.deleteLater()

    def _clear_plot_groups(self, *, current_only=False):
        if not current_only:
            for _, groups in self._stage_plot_cache.values():
                for group in groups.values():
                    group['card'].deleteLater()
                    group['wafer_card'].deleteLater()
            self._stage_plot_cache.clear()
        for layout in (self.plot_groups_layout, self.wafer_groups_layout):
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
        self.plot_groups.clear()
        self.match_statistics_page.clear()
        self.results_panel.setMinimumHeight(520)
        self.setup_splitter.setMinimumHeight(1120)

    def _show_empty_plot_hint(self, text):
        self._clear_plot_groups()
        self.empty_plots_hint = _label(text, "hint")
        self.plot_groups_layout.addWidget(self.empty_plots_hint)
        self.empty_wafer_hint = _label("", "hint")
        self.wafer_groups_layout.addWidget(self.empty_wafer_hint)

    def _invalidate_analysis(self, *_):
        if hasattr(self, "_linked_task"):
            self._cancel_linked_refresh()
        if self.result is None and self.workbook is None:
            self._update_state()
            return
        self.result = None
        self.workbook = None
        self.summary_model.set_frame(pd.DataFrame())
        self._show_empty_plot_hint("Settings changed. Run the analysis again.")
        self._clear_mapping_results()
        self.result_status.setText("Settings changed. Run the analysis again.")
        self._update_state()

    def _update_state(self, *_):
        has_reference = not self.reference_frame.empty
        if hasattr(self, "mapping_size"):
            self.mapping_size.setText(
                f"{self.mapping_table.rowCount():,} rows × {self.mapping_table.columnCount()} columns")
        raw_frame = self._active_raw_frame()
        has_raw = not raw_frame.empty
        wafer_inputs = (self.reference_frame, raw_frame)
        if any(current is not previous for current, previous in zip(
                wafer_inputs, getattr(self, "_checked_wafer_inputs", (None, None)))):
            wafer_mismatch, die_mismatch = compare_match_row_order(*wafer_inputs)
            mismatches = [f"Ref and Raw {name} order differs." for name, differs in
                          (("wafer", wafer_mismatch), ("Die", die_mismatch)) if differs]
            self.wafer_warning.setText(
                " ".join([*mismatches, "Align the source rows before running Match."]) if mismatches else ""
            )
            self.wafer_warning.setVisible(bool(mismatches))
            self._checked_wafer_inputs = wafer_inputs
        self.raw_view.setEnabled(True)
        valid_rows = has_reference and has_raw and len(self.reference_frame) <= len(raw_frame)
        has_mapping = False
        missing_mapping_columns = []
        if valid_rows:
            for row in range(self.mapping_table.rowCount()):
                item = self.mapping_table.item(row, 0)
                picker = self.mapping_table.cellWidget(row, 3)
                if item and item.checkState() == Qt.CheckState.Checked:
                    reference = self.mapping_table.item(row, 2)
                    if (reference is not None and reference.text() in self.reference_frame.columns
                            and picker and picker.currentText() in raw_frame.columns):
                        has_mapping = True
                    else:
                        if reference is not None:
                            missing_mapping_columns.append(reference.text())
        has_mapping = has_mapping and not missing_mapping_columns
        self.analyze_button.setEnabled(bool(valid_rows and has_mapping))
        self.mapping_add_button.setEnabled(bool(self._mapping_candidates))
        self.save_button.setEnabled(True)  # Incomplete tables can be saved as drafts.
        self.export_button.setEnabled(self.result is not None)
        self.images_button.setEnabled(self.result is not None)
        # Independent child editors do not require a valid paired-match result.
        for button in (self.preview_open_button, self.final_open_button,
                       self.preview_dynamic_button, self.final_dynamic_button, self.correlation_button):
            button.setEnabled(True)
        self._update_mode_actions()
        raw_error_key = (
            "final_raw"
            if self.result_mode.currentText().lower() == "final"
            else "raw"
        )
        input_error = (
            self._input_sheet_errors["reference"]
            or self._input_sheet_errors[raw_error_key]
        )
        self.run_action.setEnabled(bool(valid_rows and has_mapping and not input_error))
        missing_selection_columns = sorted(getattr(self, "_selection_columns_missing", set()))
        warning = False
        if missing_selection_columns:
            message = ("Data selection columns changed: "
                       + ", ".join(missing_selection_columns)
                       + " — run Data → Data selection… to re-select.")
            warning = True
        elif input_error:
            message = input_error
            warning = True
        elif not has_reference:
            message = "Reference is empty. Paste Reference to run matching, or open an analysis window and supply its data manually."
            warning = True
        elif not has_raw:
            prefix = "Final Raw Data" if raw_error_key == "final_raw" else "Raw Data"
            message = (
                f"{prefix} is empty. Parameter mappings were kept. "
                f"Paste the row-aligned {prefix}, then choose a Raw Data column "
                "for each selected parameter."
            )
            warning = True
        elif len(self.reference_frame) > len(raw_frame):
            message = (f"Row count differs: Reference {len(self.reference_frame):,}; "
                       f"Raw Data {len(raw_frame):,}.")
            warning = True
        elif missing_mapping_columns:
            message = (
                "Check the source columns for these mappings: "
                + ", ".join(missing_mapping_columns)
                + "."
            )
            warning = True
        elif not has_mapping:
            message = "Select at least one valid parameter mapping."
            warning = True
        else:
            message = "Ready to run. Rows will be matched from top to bottom."
        self._set_status(message, warning=warning)

    def _set_status(self, message, warning=False):
        """Show blocking guidance as a visible warning bar, not muted helper text."""
        role = "warning" if warning else "hint"
        if self.status.objectName() != role:
            self.status.setObjectName(role)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
        self.status.setText(message if warning else "")
        self.status.setVisible(bool(warning and message))

    def current_workbook(self):
        mappings = self.selected_mappings()
        active_raw = self._active_raw_frame()
        if self.result_mode.currentText().lower() == "final" and active_raw.empty:
            raise ValueError("Paste Final Raw Data before running Final analysis.")
        preview_raw = self.raw_frame if not self.raw_frame.empty else active_raw
        if self.group_controls.state["enabled"] and self.result_mode.currentText().lower() == "final" and not self.raw_frame.empty:
            if not stage_rows_align(self.raw_frame, active_raw):
                raise ValueError("Preview/Final record identities or order differ. Align Wafer/Lot/PAD/Die records before sharing TestFlag/Mark classifications.")
        parameter_order = self._reconciled_parameter_order(
            mapping.name for mapping in mappings
        )
        return MatchWorkbook(
            reference=self.reference_frame,
            raw=preview_raw,
            mappings=mappings,
            match_type=self.match_type.currentText(),
            result_mode=self.result_mode.currentText().lower(),
            bias_mode=self._primary_bias_mode,
            bias_limit=self._default_bias_limit,
            # The checkboxes only decide which Bias plots are shown; the
            # workbook itself always keeps a primary Bias mode.
            bias_views=self._selected_bias_views()
            or (self._primary_bias_mode,),
            preview_raw=None if self.preview_frame.empty else self.preview_frame,
            final_raw=None if self.final_frame.empty else self.final_frame,
            final_match_raw=(
                None if self.final_match_frame.empty else self.final_match_frame
            ),
            preview_map=self.preview_map_frame,
            final_map=self.final_map_frame,
            preview_dynamic=self.preview_dynamic_frame,
            final_dynamic=self.final_dynamic_frame,
            workspace_selections={
                "map": self._map_selection_states,
                "dynamic": self._dynamic_selection_states,
            },
            correlation_selections=self._correlation_selection_states,
            trend_axis_settings={
                "ratio": self.second_axis_ratio,
                "mode": self.trend_axis_mode,
            },
            setup_splitter_sizes=tuple(self.setup_splitter.sizes()),
            parameter_order=parameter_order,
            test_flags=self.group_controls.flags_frame(),
            grouping_state=self.group_controls.state,
            workspace_states={"match_ui": {"wafer_panel": deepcopy(self._wafer_panel_states)}},
        )

    def _analysis_workspace_workbook(self):
        """A child editor may open without relaxing the matching domain rules."""
        try:
            return self.current_workbook()
        except ValueError:
            return None

    @staticmethod
    def _default_wafer_window_factory():
        from .window import MainWindow
        return MainWindow()

    @staticmethod
    def _default_dynamic_window_factory():
        from .dynamic_window import DynamicWindow
        return DynamicWindow()

    @staticmethod
    def _default_correlation_window_factory():
        from .correlation_window import CorrelationWindow
        window = CorrelationWindow()
        # The owner creates a new instance on reopen. Release the old Qt
        # widget tree on accepted close, even while Python cycles remain.
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        return window

    def _configure_window_button(self, button, kind, stage):
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = _AnalysisWindowMenu(button)
        button.setMenu(menu)
        menu.aboutToShow.connect(lambda: self._populate_window_menu(menu, kind, stage or self.result_mode.currentText().lower()))
        menu.renameRequested.connect(self._rename_analysis_window)
        menu.openRequested.connect(self._open_menu_window)
        menu.deleteRequested.connect(self._delete_analysis_window)
        button.setToolTip("Open checked windows; click a window name to open it individually. Double-click a name to rename (F2).")

    def _populate_window_menu(self, menu, kind, stage):
        menu.clear()
        menu.addAction("New window…").triggered.connect(lambda: self._new_analysis_window(kind, stage))
        entries = self._analysis_window_entries(kind, stage)
        if entries:
            menu.addSeparator()
        for scope, metadata in entries:
            action = menu.addAction(metadata["name"])
            action.setData(scope)
            action.setToolTip("Click to open this window; use its checkbox to reopen it with others. Double-click to rename (F2).")
            action.setCheckable(True)
            action.setChecked(metadata["checked"])
            action.toggled.connect(lambda checked, key=scope: self._check_analysis_window(key, checked))

    def _open_menu_window(self, scope):
        try:
            kind, stage = scope_parts(scope)
            self._open_analysis_scope(kind, stage, scope)
        except Exception as error:
            QMessageBox.warning(self, "Cannot open analysis window", str(error))

    def _check_analysis_window(self, scope, checked):
        saved = self._workspace_states.setdefault(scope, {})
        metadata = dict(window_metadata(scope, saved))
        metadata["checked"] = checked
        saved["window"] = metadata
        self.document.refresh_identity()

    def _analysis_window_entries(self, kind, stage):
        entries = window_entries(self._workspace_states, kind, stage)
        default_scope = f"{kind}.{stage}"
        # Offer the original first window even before it has been opened. Do
        # not mutate the document just because the engineer opens the menu.
        if entries:
            return sorted(entries, key=lambda entry: entry[0] != default_scope)
        # Retain tiny tombstones so deleting the last window doesn't recreate
        # the original first window on the next menu open or WKB restore.
        if any(scope.startswith(kind + ".") and scope_parts(scope) == (kind, stage)
               for scope in self._workspace_states):
            return []
        return [(default_scope, window_metadata(default_scope, {}))]

    def _delete_analysis_window(self, scope):
        kind, stage = scope_parts(scope)
        metadata = dict(window_metadata(scope, self._workspace_states.get(scope, {})))
        answer = QMessageBox.question(self, "Delete analysis window",
            f'Delete "{metadata["name"]}" and its independent data and settings from this Workbook?\n'
            "This change is pending until you save the Workbook. Other windows and source tables are unchanged.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        if kind == "spectra" and scope in self._spectra_windows:
            child = self._spectra_windows.pop(scope)
            child._workbook_on_close = None
            child.close()
            child.deleteLater()
        children = tuple(child for child in self._stage_windows if getattr(child, "_managed_scope", None) == scope)
        try:
            self._close_stage_workspaces(children)
        except RuntimeError as error:
            QMessageBox.warning(self, "Cannot delete analysis window", str(error))
            return
        self._workspace_states[scope] = {"window": metadata, "deleted": True}
        self._recovered_children.pop(scope, None)
        for name in tuple(self._workspace_frames):
            if name.startswith(scope + "."):
                del self._workspace_frames[name]
        if kind != "spectra" and scope == f"{kind}.{stage}":
            if kind in ("map", "dynamic"):
                setattr(self, f"{stage}_{kind}_frame", None)
            selections = (self._correlation_selection_states if kind == "correlation" else
                          self._map_selection_states if kind == "map" else self._dynamic_selection_states)
            selections.pop(stage, None)
        self.document.refresh_identity()

    def _new_analysis_window(self, kind, stage):
        entries = self._analysis_window_entries(kind, stage)
        names = {metadata["name"].casefold() for _scope, metadata in entries}
        index = 1
        while (default := f"{WINDOW_LABELS[kind]} {index}").casefold() in names:
            index += 1
        name, accepted = QInputDialog.getText(self, "New analysis window", "Window name:", text=default)
        if not accepted:
            return
        name = name.strip()
        if not name or name.casefold() in names or any(char in name for char in "\r\n\0"):
            QMessageBox.warning(self, "Invalid window name", "Enter a non-empty, unique name for this tool and stage.")
            return
        scope = f"{kind}.{uuid4().hex}.{stage}"
        default_scope = f"{kind}.{stage}"
        new_default = bool(entries) and not window_entries(self._workspace_states, kind, stage) and default_scope not in self._workspace_states
        if new_default:
            self._workspace_states[default_scope] = {"window": dict(entries[0][1])}
        # New is a manual editor, not another linked copy of the first window.
        self._workspace_states[scope] = {"window": {"name": name, "checked": True}, "data_override": True}
        try:
            child = self._open_analysis_scope(kind, stage, scope)
            self._capture_managed_stage_workspace(child)
        except Exception as error:
            self._workspace_states.pop(scope, None)
            if new_default:
                self._workspace_states.pop(default_scope, None)
            QMessageBox.warning(self, "Cannot create analysis window", str(error))
        self.document.refresh_identity()

    def _rename_analysis_window(self, scope):
        kind, stage = scope_parts(scope)
        entries = self._analysis_window_entries(kind, stage)
        names = [metadata["name"] for _scope, metadata in entries]
        metadata = window_metadata(scope, self._workspace_states.get(scope, {}))
        selected = metadata["name"]
        name, accepted = QInputDialog.getText(self, "Rename analysis window", "Window name:", text=selected)
        if not accepted:
            return
        name = name.strip()
        if (not name or any(char in name for char in "\r\n\0")
                or any(name.casefold() == value.casefold() for value in names if value != selected)):
            QMessageBox.warning(self, "Invalid window name", "Enter a non-empty, unique name for this tool and stage.")
            return
        self._workspace_states.setdefault(scope, {})["window"] = {**metadata, "name": name}
        for child in (*self._stage_windows, *self._spectra_windows.values()):
            if getattr(child, "_managed_scope", None) == scope:
                child._analysis_window_name = name
                if hasattr(child, "document"):
                    child.document.refresh_identity()
                else:
                    child.setWindowTitle(name + " — Match Workbook")
        self.document.refresh_identity()

    def _open_analysis_scope(self, kind, stage, scope):
        if kind == "spectra":
            return self.open_spectra_workspace(scope=scope)
        if kind == "correlation":
            return self.open_correlation_workspace(scope=scope)
        if kind == "map":
            return self.open_stage_workspace(stage, scope=scope)
        return self.open_dynamic_workspace(stage, scope=scope)

    def open_spectra_workspace(self, *, scope="spectra.preview"):
        from .spectra_workbook import open_child
        return open_child(self, scope)

    def _open_checked_windows(self, kind, stage):
        entries = self._analysis_window_entries(kind, stage)
        if not entries:
            return
        for scope, metadata in entries:
            if metadata["checked"]:
                self._open_analysis_scope(kind, stage, scope)

    def _saved_workspace_selection_applies(self, kind, stage, scope=None):
        saved = self._workspace_states.get(scope or f"{kind}.{stage}", {})
        selection = saved.get("analysis_states", {}).get("data_selection", {})
        return bool(selection.get("follow_workbook", True))

    def open_correlation_workspace(self, *, scope=None):
        """Open the active WKB sources without combining or renaming tables."""
        raw = self._active_raw_frame()
        mode = self.result_mode.currentText()
        stage = mode.lower()
        scope = scope or f"correlation.{stage}"
        existing = self._prepare_stage_window("correlation", stage, scope=scope)
        if existing is not None:
            return existing
        workspace = self._correlation_window_factory()
        workspace._managed_scope = scope
        workspace._workbook_selection_applies = self._saved_workspace_selection_applies("correlation", stage, scope)
        book = self._analysis_workspace_workbook()
        saved = self._workspace_states.get(scope, {})
        copy_reference = saved.get("ui", {}).get("copy_reference_from_wkb", False)
        manual_new = saved.get("data_override") and "ui" not in saved
        if manual_new:
            workspace.set_table(pd.DataFrame(), "Manual Raw Data")
            workspace.set_reference_table(pd.DataFrame(), "Manual Ref Data")
        else:
            reference, scoped_raw = self._child_correlation_frames(workspace, book=book)
            if hasattr(workspace, "workbook_reference_frame"):
                if copy_reference:
                    workspace.restore_ref_fill_columns(saved["ui"])
                reference = (workspace.workbook_reference_frame(reference, scoped_raw)
                             if copy_reference else pd.DataFrame())
                if book is None:
                    workspace.set_table(scoped_raw, f"{mode} Raw Data")
                    if copy_reference:
                        workspace.set_workbook_reference(reference)
                else:
                    workspace.set_sources(reference, scoped_raw, book.mappings, mode, align_reference=False)
            elif book is not None:
                workspace.set_sources(pd.DataFrame(), scoped_raw, self.selected_mappings(), mode)
            else:
                workspace.set_table(raw, f"{mode} Raw Data")
                workspace.set_reference_table(pd.DataFrame(), f"{mode} Reference")
        if book is not None and not manual_new and hasattr(workspace, "set_workbook_groups"):
            workspace.set_workbook_groups(book)
        self._bind_workspace_selection(workspace, "correlation", stage)
        self._offer_second_axis_settings(workspace)
        self._configure_managed_close(workspace, "correlation", stage)
        if hasattr(workspace, "setWindowTitle"):
            workspace.setWindowTitle(f"{mode} Correlation and Trend")
        self._register_stage_workspace(workspace, "correlation", stage, book=book)
        workspace.show()
        self.remember_stage_inputs()
        return workspace

    def _open_correlation_clicked(self):
        try:
            self._open_checked_windows("correlation", self.result_mode.currentText().lower())
        except Exception as error:
            QMessageBox.warning(
                self, "Cannot open Correlation and Trend", str(error)
            )

    def open_stage_workspace(self, stage, *, scope=None):
        scope = scope or f"map.{stage}"
        existing = self._prepare_stage_window("map", stage, scope=scope)
        if existing is not None:
            return existing
        book = self._analysis_workspace_workbook()
        saved = self._workspace_states.get(scope, {})
        manual_new = saved.get("data_override") and "ui" not in saved
        if book is not None and self.result is None and not manual_new:
            self.run_analysis()
        self.workbook = book
        # The workspace owns the Card choice, so hand over untouched values.
        if manual_new:
            frame = pd.DataFrame()
        elif book is not None:
            copied = saved.get("ui", {}).get("copy_from_wkb", book.match_type != "TEM")
            frame = book.stage_frame(stage, apply_card=False, apply_selection=False)
            if copied:
                if frame.empty and book.match_type == "TEM":
                    frame = workbook_map_source(book, stage, use_snapshot=False)
                else:
                    # Like the offered Cards, Bias must follow an edit even
                    # when the queued analysis has not yet run.
                    frame = with_workbook_bias(
                        book, frame, stage=str(stage).lower(),
                        current_result=self.result if self._analysis_current else None,
                    )
        else:
            frame = getattr(self, f"{stage}_map_frame")
            if frame is None:
                frame = (pd.DataFrame() if not self._workspace_data_follows_workbook()
                         else self.final_match_frame if stage == "final" else self.raw_frame)
        workspace = self._wafer_window_factory()
        workspace._managed_scope = scope
        title = f"{str(stage).title()} · Match Workbook"
        transaction = getattr(workspace, 'input_update', nullcontext)
        with transaction():
            self._offer_parameter_cards(workspace, raw_columns=frame.attrs.get("raw_parameter_columns", ()))
            workspace.set_table(frame, title)
            self._bind_workspace_selection(workspace, "map", stage)
            if not self._workspace_data_follows_workbook() and scope == f"map.{stage}":
                # TEM owns this table; KLA/NOVA keep deriving it from Raw Data until
                # the engineer edits the child window.
                self._capture_stage_map(stage, frame)
            # Child edits remain a draft until its Save, or the parent's Save.
            self._configure_managed_close(workspace, "map", stage)
            if book is not None and hasattr(workspace, "set_workbook_participation"):
                workspace.set_workbook_participation(book)
            if book is not None and hasattr(workspace, "set_workbook_groups"):
                workspace.set_workbook_groups(book)
        if hasattr(workspace, "setWindowTitle"):
            workspace.setWindowTitle(f"{str(stage).title()} Wafer Map / Radius")
        self._register_stage_workspace(workspace, "map", stage, book=book, source_context_ready=True)
        workspace.show()
        self.remember_stage_inputs()
        return workspace

    def _capture_stage_map(self, stage, frame):
        if self._syncing_stage_windows:
            # A refresh we pushed ourselves must not turn derived data into a
            # saved snapshot.
            return
        snapshot = frame.reset_index(drop=True).copy()
        if str(stage).lower() == "preview":
            self.preview_map_frame = snapshot
        else:
            self.final_map_frame = snapshot

    def _capture_stage_model(self, stage, model):
        if self._syncing_stage_windows:
            return
        try:
            frame = model.frame()
        except ValueError:
            return
        self._capture_stage_map(stage, frame)

    def _register_stage_workspace(self, workspace, kind=None, stage=None, *, book=None, source_context_ready=False):
        """Track a child window and the WKB snapshot it owns, when applicable."""
        book = book or self._analysis_workspace_workbook()
        if not source_context_ready:
            transaction = getattr(workspace, 'input_update', nullcontext) if kind == 'map' else nullcontext
            with transaction():
                if kind == "correlation" and hasattr(workspace, "workbook_copy_sources"):
                    self._set_correlation_participation(workspace, book)
                elif book is not None and hasattr(workspace, "set_workbook_participation"):
                    workspace.set_workbook_participation(book)
                if kind == 'map' and book is not None and hasattr(workspace,'set_workbook_groups'):
                    workspace.set_workbook_groups(book)
        self._stage_windows.append(workspace)
        if kind is not None:
            self._stage_window_context[workspace] = (
                str(kind).lower(), str(stage).lower()
            )
            scope = getattr(workspace, "_managed_scope", f"{kind}.{stage}")
            saved = self._workspace_states.get(scope)
            metadata = dict(window_metadata(scope, saved or {}))
            workspace._analysis_window_name = metadata["name"]
            if saved and "ui" in saved and hasattr(workspace, "workspace_snapshot"):
                workspace._independent_data = bool(saved.get("data_override"))
                snapshot = workspace.workspace_snapshot()
                if "analysis_states" in saved:
                    # An independent source can intentionally have no Workbook
                    # groups. Do not retain keys from the temporary linked input.
                    live_states = snapshot.states
                    snapshot.states = deepcopy(saved["analysis_states"])
                    if kind == "correlation" and hasattr(workspace, "workbook_copy_sources"):
                        # Participation has already been prepared from the current
                        # parent. Restore it with the tables, before replaying plots.
                        snapshot.states["workbook_participation"] = live_states.get(
                            "workbook_participation", {"excluded": []})
                        local = snapshot.states.setdefault("data_selection", {})
                        if isinstance(local, dict):
                            local["hide_workbook_excluded"] = live_states["data_selection"]["hide_workbook_excluded"]
                snapshot.states["ui"] = deepcopy(saved["ui"])
                for name in snapshot.frames:
                    frame = self._workspace_frames.get(f"{scope}.{name}")
                    if frame is not None:
                        snapshot.frames[name] = frame.copy()
                restore_linked = getattr(workspace, "restore_linked_workspace", None)
                # Manual Reference storage sets data_override even when Raw
                # remains linked. Its checkbox, not that whole-window legacy
                # flag, owns current Workbook classifications on restoration.
                if (kind == "correlation" and (saved["ui"].get("copy_from_wkb", True)
                        or saved["ui"].get("copy_reference_from_wkb", False))
                        and callable(restore_linked)):
                    restore_linked(snapshot)
                else:
                    workspace.restore_workspace(snapshot)
            self._workspace_states.setdefault(scope, {})["window"] = metadata
            if kind == "correlation":
                self._offer_second_axis_settings(workspace)
            if hasattr(workspace, "document"):
                workspace.document.mark_clean()
                if self.document.untrusted_recovery:
                    workspace.document.forced_dirty = True
                recovered = self._recovered_children.pop(scope, None)
                if recovered:
                    workspace.restore_workspace(recovered["draft"])
                    workspace._use_workbook_data = bool(recovered.get("follow_source"))
                    workspace.document.baseline = deepcopy(recovered["baseline"])
                    if (kind in ("map", "correlation") and
                            (getattr(workspace, "_copy_from_wkb", False)
                             or getattr(workspace, "_copy_reference_from_wkb", False))):
                        # Recovery may freeze a linked table while a newer
                        # Workbook version is still being prepared. Compare
                        # against its own accepted source before reconnecting;
                        # independent Raw edits and manual Ref remain protected.
                        workspace._workbook_source_frames = deepcopy(workspace.document.baseline.frames)
                        syncing = self._syncing_stage_windows
                        self._syncing_stage_windows = True
                        try:
                            self._refresh_stage_workspace(workspace, kind, stage, book=book)
                        finally:
                            self._syncing_stage_windows = syncing
                    if kind == "correlation":
                        self._offer_second_axis_settings(workspace)
                if self.document.untrusted_recovery or recovered:
                    workspace.document.refresh_identity()
                workspace._managed_after_close_handler = lambda child=workspace: self._forget_stage_workspace(child)
        self._offer_plot_labels(workspace)
        if hasattr(workspace, "destroyed"):
            workspace.destroyed.connect(
                lambda *_args, window=workspace:
                self._forget_stage_workspace(window)
            )

    def _forget_stage_workspace(self, workspace):
        if workspace in self._stage_windows:
            self._stage_windows.remove(workspace)
        self._stage_window_context.pop(workspace, None)
        if hasattr(self, "document"):
            try:
                self.document.refresh_identity()
            except RuntimeError as error:
                if not self._deleted_qt_object(error):
                    raise

    def _capture_workspace_selection(self, kind, stage, state):
        if not isinstance(state, dict):
            return
        if kind == "correlation":
            saved = deepcopy(state)
            saved.pop("trend_axis_ratio", None)
            saved.pop("trend_axis_mode", None)
            saved.pop("trend_axis_local", None)
            self._correlation_selection_states[str(stage).lower()] = saved
            return
        states = (
            self._map_selection_states
            if kind == "map"
            else self._dynamic_selection_states
        )
        saved = {
            "wafers": tuple(state.get("wafers", ())),
            "metrics": tuple(state.get("metrics", ())),
            "min_records": int(state.get("min_records", 0) or 0),
        }
        if kind == "map":
            for field in ("map_draw", "radius_draw"):
                if not isinstance(state.get(field), dict):
                    continue
                draw_state = state[field]
                saved[field] = {
                    "enabled": draw_state.get("enabled") is True,
                    "cells": tuple(
                        tuple(cell) for cell in draw_state.get("cells", ())
                    ),
                }
        states[str(stage).lower()] = saved

    def _bind_workspace_selection(self, workspace, kind, stage):
        """Keep a stage workspace's surviving choices across close/reopen."""
        stage = str(stage).lower()
        if getattr(workspace, "_managed_scope", f"{kind}.{stage}") != f"{kind}.{stage}":
            return  # Named instances restore their own accepted selection.
        if (kind == "correlation" and self._workspace_states.get(f"{kind}.{stage}")
                and hasattr(workspace, "workspace_snapshot")):
            # Registration restores the complete accepted child document below.
            # Do not draw the same saved selection first on provisional tables,
            # or replace the accepted selection with an intermediate snapshot.
            return
        if kind == "map":
            states = self._map_selection_states
        elif kind == "dynamic":
            states = self._dynamic_selection_states
        else:
            states = self._correlation_selection_states
        # Accepted choices are captured only by Save, not by each checkbox.
        saved = states.get(stage)
        restore = getattr(workspace, "restore_selection", None)
        if saved is not None and callable(restore):
            restore(saved)
        current = getattr(workspace, "selection_state", None)
        if callable(current):
            self._capture_workspace_selection(kind, stage, current())

    def _configure_managed_close(self, workspace, kind, stage):
        setter = getattr(workspace, "set_managed_close_handler", None)
        if not callable(setter):
            return
        setter(
            lambda frame, workspace_kind=kind, stage_name=stage,
            child=workspace:
            self._save_managed_workspace_on_close(
                workspace_kind, stage_name, frame, child
            )
        )
        configure = getattr(workspace, "configure_workbook_owner", None)
        if callable(configure):
            configure(self, getattr(workspace, "_managed_scope", f"{kind}.{stage}"))
        scope = getattr(workspace, "_managed_scope", f"{kind}.{stage}")
        saved = self._workspace_states.get(scope, {})
        if saved.get("data_override") and "ui" not in saved:
            workspace._independent_data = True
            workspace._use_workbook_data = False
            if hasattr(workspace, "set_copy_from_wkb"):
                workspace.set_copy_from_wkb(False)

    def _single_stage_window(self):
        """TEM keeps one analysis window at a time; KLA and NOVA allow all."""
        return str(self.match_type.currentText()).strip().upper() == "TEM"

    def _workspace_data_follows_workbook(self):
        """KLA and NOVA derive Map/Dynamic from the workbook's Raw Data.

        TEM starts with independent Map/Radius and Dynamic tables. A Map can
        opt into continued Raw updates with its explicit Copy checkbox.
        """
        return not self._single_stage_window()

    def _prepare_stage_window(self, kind, stage, *, scope=None):
        """TEM keeps one window per analysis button.

        Opening a button whose window is already open brings that window
        forward and refreshes it instead of stacking a second copy; the other
        two kinds stay open. KLA and NOVA may open each window separately.
        """
        if not self._stage_windows:
            return None
        wanted = (str(kind).lower(), str(stage).lower())
        for workspace in tuple(self._stage_windows):
            if self._stage_window_context.get(workspace) != wanted:
                continue
            if getattr(workspace, "_managed_scope", f"{kind}.{stage}") != (scope or f"{kind}.{stage}"):
                continue
            # Reopening is activation, never a destructive data refresh.
            workspace.show()
            raise_window = getattr(workspace, "raise_", None)
            if callable(raise_window):
                raise_window()
            activate = getattr(workspace, "activateWindow", None)
            if callable(activate):
                activate()
            return workspace
        return None

    def _close_stage_windows(self):
        """Persist and close every open analysis window."""
        workspaces = tuple(self._stage_windows)
        if not workspaces:
            return
        self._save_stage_workspaces_before_close(workspaces)
        self._close_stage_workspaces(workspaces)

    def _stage_window_inputs(self):
        """Workbook tables the open analysis windows mirror."""
        try:
            mappings = tuple(self.selected_mappings())
        except ValueError:
            mappings = ()
        raw = self._active_raw_frame()
        model = self.final_raw_model if self.result_mode.currentText().lower() == 'final' else self.raw_model
        source = model._literal_source(raw)
        return (
            self.reference_frame.copy(),
            source.frame if source is not None else raw.copy(),
            mappings,
            str(self.match_type.currentText()),
            self.result_mode.currentText().lower(),
        )

    @staticmethod
    def _same_stage_inputs(left, right):
        if left is None or right is None:
            return False
        return (
            left[0].equals(right[0])
            and left[1].equals(right[1])
            and left[2] == right[2]
            and left[3:] == right[3:]
        )

    def remember_stage_inputs(self):
        """Mark the workbook tables the open windows were built from."""
        self._stage_sync_inputs = self._stage_window_inputs()

    @property
    def linked_updates_pending(self):
        return (self._linked_update_pending or self._linked_task.busy
                or self._linked_prepare_timer.isActive() or self._linked_commit_timer.isActive()
                or self._main_plot_refresh is not None)

    def _cancel_linked_refresh(self):
        self._linked_generation += 1
        self._linked_task.cancel()
        self._linked_prepare_timer.stop()
        self._linked_commit_timer.stop()
        self._linked_result = None
        self._linked_queue = []
        self._queued_stage_inputs = None
        self._linked_update_pending = False

    def _heavy_linked_graphics(self):
        """Keep the small-source shortcut only when its drawn pages are light."""
        for child in self._stage_windows:
            context = self._stage_window_context.get(child)
            if context is None or not (getattr(child, '_copy_from_wkb', True)
                                       or getattr(child, '_copy_reference_from_wkb', False)):
                continue
            kind, _stage = context
            if kind == 'correlation':
                # Filtered Trend grids own only the displayed widgets, but
                # preparing the source still covers the full selection.
                for name in ('correlation_page', 'sequence_page', 'wafer_statistics_page'):
                    page = getattr(child, name, None)
                    if max(len(getattr(page, 'plot_widgets', ())),
                           len(getattr(page, 'panel_specs', ()))) > 6:
                        return True
            elif kind == 'map' and (self._workspace_data_follows_workbook()
                                   or getattr(child, '_copy_from_wkb', False)):
                page = getattr(child, 'plot_page', None)
                if max(len(getattr(getattr(page, 'map_grid', None), 'panels', ())),
                       len(getattr(page, 'drawn_cells', ()))) > 8:
                    return True
        return False

    def queue_stage_refresh(self, *, book=None):
        """Prepare one owned source version; newer edits replace its request."""
        if not self._stage_windows or self._syncing_stage_windows:
            return
        model = self.final_raw_model if self.result_mode.currentText().lower() == 'final' else self.raw_model
        hint = getattr(self, '_linked_value_hint', None)
        sparse = (hint is not None and hint[:2] == (id(model), model.revision)
                  and hint[2] * 4 < self._active_raw_frame().size)
        # Only overlap small edits with the main plots. Bulk replacements
        # compete with those plots for both Python time and array copies.
        if self._main_plot_refresh is not None and (book is None or not sparse):
            self._linked_prepare_timer.start()
            return
        if any(not isinstance(child, QWidget) for child in self._stage_windows):
            self.sync_stage_windows()
            return
        # A small source may still drive dozens of graphs. Use the existing
        # deferred prepare/commit path for those pages, retaining the shortcut
        # for small sources with light graphics.
        if self._active_raw_frame().size < 8192 and not self._heavy_linked_graphics():
            self.sync_stage_windows()
            return
        if self.raw_view.keyboard_editing or self._raw_keyboard_timer.isActive():
            self._linked_prepare_timer.start()
            return
        inputs = self._stage_window_inputs()
        if self._same_stage_inputs(inputs, self._queued_stage_inputs):
            return
        if (self._same_stage_inputs(inputs, self._stage_sync_inputs)
                and not any(getattr(child, "_source_refresh_pending", False)
                            for child in self._stage_windows)):
            return
        book = book if book is not None else self._analysis_workspace_workbook()
        descriptors = []
        for child in tuple(self._stage_windows):
            context = self._stage_window_context.get(child)
            if context is None:
                continue
            kind, stage = context
            follows = kind == "correlation" or (kind == "map" and (
                self._workspace_data_follows_workbook() or getattr(child, "_copy_from_wkb", False)))
            follows = follows and getattr(child, "_copy_from_wkb", True)
            options = {"include_fit_quality": getattr(child, "include_fit_quality", True),
                       "carded": bool(getattr(child, "card_check", None) and child.card_check.isChecked()),
                       "applies": getattr(child, "_workbook_selection_applies", True)}
            if follows and not child.model.clipboard_locks:
                options['document'] = child.model._document_view()
                options['revision'] = child.model.revision
            if kind == "correlation":
                options["reference"] = child.reference_model.frame().copy(deep=True)
                options["trend_groups"] = deepcopy(child.selection.get("groups", {}))
                baseline = getattr(child, 'linked_value_baseline', None)
                options['value_baseline'] = baseline() if follows and sparse and callable(baseline) else None
            descriptors.append((id(child), kind, stage, follows,
                                bool(getattr(child.model, "clipboard_locks", ())), options))
            if follows or getattr(child, "_copy_reference_from_wkb", False):
                self._set_child_refresh_pending(child, True)
                child.statusBar().showMessage("Updating from Match Workbook…")
        self._linked_prepare_timer.stop()
        self._linked_update_pending = True
        self._queued_stage_inputs = inputs
        source = model._literal_source(inputs[1])
        from .linked_refresh import copy_linked_workbook
        self._linked_task.submit({"generation": self._linked_generation,
            "inputs": inputs, "book": copy_linked_workbook(book) if book is not None else None, "raw": inputs[1],
            "raw_version": model.literal_version, "raw_source": source,
            "children": tuple(descriptors)})

    def _publish_linked_refresh(self, result):
        if result is None or result["generation"] != self._linked_generation:
            return
        self._linked_result = result
        self._linked_queue = list(self._stage_windows)
        self._linked_commit_timer.start()

    def _commit_linked_step(self):
        result = self._linked_result
        if result is None or result["generation"] != self._linked_generation:
            return
        if not self._linked_queue:
            self._stage_sync_inputs = result["inputs"]
            self._queued_stage_inputs = None
            self._linked_update_pending = False
            self._linked_result = None
            return
        child = self._linked_queue.pop(0)
        context = self._stage_window_context.get(child)
        if context is not None and child in self._stage_windows and not sip.isdeleted(child):
            kind, stage = context
            book = result["book"]
            if book is None and kind != "correlation":
                self._linked_commit_timer.start()
                return
            follows = kind == "correlation" or (kind == "map" and (
                self._workspace_data_follows_workbook() or getattr(child, "_copy_from_wkb", False)))
            try:
                self._syncing_stage_windows = True
                child._defer_plot_refresh = True
                table = result["tables"].pop(id(child), None)
                child.model._linked_prepared_load = table
                child._prepared_recognition = table.get("recognition") if table else None
                child._prepared_group_result = table.get("group_result") if table else None
                child._prepared_participation = result.get("participation")
                if follows:
                    self._refresh_stage_workspace(child, kind, stage, book=book)
                elif book is not None:
                    child.set_workbook_participation(book)
                self._set_child_refresh_pending(child, False)
            except Exception as error:
                self._linked_refresh_error(str(error))
                return
            finally:
                child.model._linked_prepared_load = None
                child._prepared_recognition = None
                child._prepared_group_result = None
                child._prepared_participation = None
                child._defer_plot_refresh = False
                self._syncing_stage_windows = False
        if result["generation"] == self._linked_generation:
            self._linked_commit_timer.start()

    def _linked_refresh_error(self, message):
        self._linked_update_pending = False
        self._queued_stage_inputs = None
        self._linked_result = None
        self._linked_queue = []
        LOGGER.warning("Background Workbook update failed: %s", message)
        for child in self._stage_windows:
            if getattr(child, "_source_refresh_pending", False):
                child.statusBar().showMessage(f"Workbook update failed: {message}")

    @staticmethod
    def _set_child_refresh_pending(child, pending):
        was_pending = getattr(child, "_source_refresh_pending", False)
        child._source_refresh_pending = pending
        for name in ("plot_page", "radius_page", "correlation_page", "sequence_page", "wafer_statistics_page"):
            page = getattr(child, name, None)
            if page is None:
                continue
            if pending:
                if not was_pending:
                    page._linked_was_enabled = page.isEnabled()
                    # Keep the last complete canvas during the source handoff.
                    # The controls still disable immediately, including export.
                    scroll = getattr(page, "interactive_scroll", None)
                    page._linked_pause_paint = scroll is not None and scroll.isVisible() and scroll.updatesEnabled()
                    if page._linked_pause_paint:
                        scroll.setUpdatesEnabled(False)
                page.setEnabled(False)
                page.input_refresh_timer.stop()
                if hasattr(page, "pending_input_refresh"):
                    page.pending_input_refresh = False
                if hasattr(page, "revision") and hasattr(page, "worker"):
                    page.revision += 1  # Reject an already queued Map result.
                    if page.worker is not None:
                        page.worker.requestInterruption()
                cancel = getattr(page, "_cancel_background_draw", None)
                if callable(cancel):
                    cancel()
            elif was_pending:
                page.setEnabled(getattr(page, "_linked_was_enabled", True))
                if getattr(page, "_linked_pause_paint", False):
                    page.interactive_scroll.setUpdatesEnabled(True)
                    page._linked_pause_paint = False
            available = (getattr(page, "ready", False) or
                         (getattr(page, "result", None) is not None and not getattr(page, "dirty", True)))
            available = available and not pending and not getattr(page, "background_render_pending", False)
            for control in ("export_button", "export_all_button", "copy_button"):
                button = getattr(page, control, None)
                if button is not None:
                    button.setEnabled(bool(available))

    def finish_linked_updates(self):
        """Explicit save/export materializes current inputs before capture."""
        inputs_changed = self._stage_windows and not self._same_stage_inputs(
            self._stage_window_inputs(), self._stage_sync_inputs)
        if inputs_changed or self.linked_updates_pending or any(
                getattr(child, "_source_refresh_pending", False) for child in self._stage_windows):
            self.sync_stage_windows()
        for child in self._stage_windows:
            for name in ("correlation_page", "sequence_page"):
                page = getattr(child, name, None)
                finish = getattr(page, "finish_background_draw", None)
                if callable(finish):
                    finish()

    def sync_stage_windows(self):
        """Refresh open analysis windows from the Match Workbook tables.

        Correlation follows Workbook sources. Map/Radius follows by default
        for KLA/NOVA, or after an explicit Copy from WKB in TEM. Dynamic keeps
        its independent input table.
        """
        if not self._stage_windows or self._syncing_stage_windows:
            return
        self._cancel_linked_refresh()
        inputs = self._stage_window_inputs()
        if (self._same_stage_inputs(inputs, self._stage_sync_inputs)
                and not any(getattr(child, "_source_refresh_pending", False)
                            for child in self._stage_windows)):
            for workspace in self._stage_windows:
                self._set_child_refresh_pending(workspace, False)
            return
        self._syncing_stage_windows = True
        try:
            book = self._analysis_workspace_workbook()
            complete = True
            for workspace in tuple(self._stage_windows):
                context = self._stage_window_context.get(workspace)
                if context is None:
                    continue
                kind, stage = context
                if book is None and (kind != "correlation" or not hasattr(workspace, "workbook_copy_sources")):
                    continue  # Derived Map/Card inputs still require a valid Workbook.
                # TEM starts with independent Map data, but an explicit Copy
                # opts this window into the same continuing Raw-data link.
                follows = kind == "correlation" or (
                    kind == "map" and (self._workspace_data_follows_workbook()
                                       or getattr(workspace, "_copy_from_wkb", False))
                )
                if not follows:
                    if hasattr(workspace, 'set_workbook_participation'):
                        workspace.set_workbook_participation(book)
                    continue
                try:
                    self._refresh_stage_workspace(workspace, kind, stage, book=book)
                    self._set_child_refresh_pending(workspace, False)
                except Exception as error:
                    complete = False
                    LOGGER.warning(
                        "Could not refresh the %s %s window: %s",
                        stage, kind, error,
                    )
                    if hasattr(workspace, "statusBar"):
                        workspace.statusBar().showMessage(f"Workbook update failed: {error}")
            if complete:
                self._stage_sync_inputs = inputs
        finally:
            self._syncing_stage_windows = False

    def _refresh_stage_workspace(self, workspace, kind, stage, *, reset_data=False, book=None):
        if (kind == "correlation" and not reset_data and self._active_raw_frame().empty
                and not getattr(workspace, "_copy_reference_from_wkb", False)):
            # A parent Cut can leave Raw temporarily blank before replacement.
            # Keep the last linked data and choices, as Map does for invalid input.
            return
        book = book or (self._analysis_workspace_workbook() if kind == "correlation" else self.current_workbook())
        transaction = getattr(workspace, 'input_update', nullcontext)
        views = self._workspace_views(workspace)
        pages = self._workspace_pages(workspace)
        previous_groups = getattr(workspace, "selection", {}).get("groups", {})
        map_pages = [page for name in ("plot_page", "radius_page")
                     if kind == "map" and (page := getattr(workspace, name, None)) is not None]
        drawn = [(page, page.draw_state()) for page in map_pages if page.has_drawn_once
                 and not page.selector.pending_draw]
        exclusions = getattr(workspace, "_effective_selection_exclusions", None)
        previous_exclusions = exclusions() if map_pages and not reset_data and callable(exclusions) else None
        with transaction():
            if book is not None and kind != "correlation" and hasattr(workspace, 'set_workbook_participation'):
                workspace.set_workbook_participation(book)
            self._commit_stage_workspace(workspace, kind, stage, reset_data=reset_data, book=book)
            if kind == "correlation" and hasattr(workspace, 'set_workbook_participation'):
                self._set_correlation_participation(workspace, book)
            if previous_exclusions is not None and previous_exclusions != exclusions():
                # Changing participation can update the derived Bias cells as
                # well as the plot membership. Skip the table loader's generic
                # draw restore and let the membership change retain exact boxes.
                for page in map_pages:
                    workspace._input_draw_pending.pop(page, None)
            restored_pages = set(getattr(workspace, "_input_draw_pending", ()))
        if previous_groups != getattr(workspace, "selection", {}).get("groups", {}):
            # Participation can remove a whole wafer without changing its source
            # table. Resume the existing draw after the input transaction, even
            # when the unchanged-table shortcut skipped selection restoration.
            for page, state in drawn:
                if page in restored_pages:
                    continue  # The source replacement already restored this page.
                surviving = set(state["cells"]) & {
                    (wafer, metric) for wafer in page.selector.wafers
                    for metric in page.selector.metrics}
                if surviving:
                    page.restore_draw_state({**state, "cells": tuple(surviving)})
        # Deferred plan/draw restoration can switch the stacked sub-page. Keep
        # the engineer's view only after the complete input transaction commits.
        self._restore_workspace_views(views)
        self._restore_workspace_pages(pages)

    def _commit_stage_workspace(self, workspace, kind, stage, *, reset_data, book):
        """Push the current workbook tables into one open analysis window."""
        source_policy = workspace.workbook_copy_sources() if kind == "correlation" and hasattr(workspace, "workbook_copy_sources") else None
        if source_policy is not None:
            self._detach_edited_correlation_sources(workspace, reset_raw=reset_data)
            source_policy = workspace.workbook_copy_sources()
            if not reset_data and not any(source_policy.values()):
                return
        elif (not reset_data and hasattr(workspace, "copy_from_wkb_action")
                and not workspace._copy_from_wkb):
            return  # Manual input is never replenished by a parent refresh.
        if source_policy is None and hasattr(workspace, "document") and not reset_data:
            baseline = workspace.document.baseline
            if baseline is not None:
                # Compare tables immediately; copying the unrelated Group/UI
                # state here adds work for every linked analysis window.
                current_frames = workspace._workspace_source_frames(readonly=True)
                source_frames = getattr(workspace, "_workbook_source_frames", baseline.frames)
                if any(not current_frames.get(name, pd.DataFrame()).equals(frame)
                       for name, frame in source_frames.items()):
                    workspace._independent_data = True
                    workspace._use_workbook_data = False
                    workspace.document.refresh_identity()
                    return  # Never overwrite the child's unsaved measurement draft.
            if (source_policy is None and self._workspace_states.get(getattr(workspace, "_managed_scope", f"{kind}.{stage}"), {}).get("data_override")
                    and not getattr(workspace, "_use_workbook_data", False)
                    and not (kind == "map" and getattr(workspace, "_copy_from_wkb", False))):
                if hasattr(workspace, "ownership_label"):
                    workspace.ownership_label.setToolTip("Using independently edited data; not overwritten by Workbook source changes.")
                return
        state = getattr(workspace, "selection_state", None)
        saved = state() if callable(state) else None
        tabs = getattr(workspace, "tabs", None)
        tab_index = (
            tabs.currentIndex() if hasattr(tabs, "currentIndex") else None
        )
        if kind == "correlation":
            recreated = []
            if reset_data and saved is not None:
                for source, name in (("reference", "reference_model"), ("raw", "raw_model")):
                    model = getattr(workspace, name, None)
                    if model is not None and model.frame().empty:
                        recreated.append(source)
            reference, scoped_raw = self._child_correlation_frames(workspace, book=book)
            if source_policy is not None:
                reference = (workspace.workbook_reference_frame(reference, scoped_raw)
                             if source_policy["reference_data"] else None)
            if source_policy is not None and (reset_data or (source_policy["raw_data"] and not scoped_raw.empty)):
                old_raw = workspace.raw_model._document_view()
                if saved is not None and old_raw.shape == scoped_raw.shape:
                    # Value/Card/Group changes cannot rename an unchanged
                    # schema. Only normalize the table when a rename is possible.
                    candidates = [(old, new) for old, new in zip(old_raw.columns, scoped_raw.columns)
                                  if old not in scoped_raw and new not in old_raw]
                    renamed = {}
                    if candidates:
                        new_raw = scoped_raw.fillna("").astype(str)
                        renamed = {old: new for old, new in candidates
                                   if old_raw[old].equals(new_raw[new])}
                    if renamed:
                        saved["raw"]["metrics"] = tuple(renamed.get(name, name) for name in saved["raw"]["metrics"])
                        for field in ("correlation_draw", "trend_draw"):
                            draw = saved.get(field, {})
                            draw["cells"] = tuple((source, key, renamed.get(name, name) if source == "Raw Data" else name)
                                                  for source, key, name in draw.get("cells", ()))
                try:
                    mappings = self.selected_mappings()
                except ValueError:
                    mappings = ()  # Raw copying does not depend on a fitted Card.
                workspace.set_workbook_sources(scoped_raw, mappings, str(stage).title(), reference=reference)
            elif source_policy is not None:
                workspace.set_workbook_reference(reference)
            else:
                workspace.set_sources(reference, scoped_raw, self.selected_mappings(), str(stage).title())
            if book is not None and hasattr(workspace, "set_workbook_groups"):
                workspace.set_workbook_groups(book)
            if recreated:
                defaults = state()
                for source in recreated:
                    saved[source] = defaults[source]
        else:
            self.workbook = book
            applies = getattr(workspace, "_workbook_selection_applies", True)
            prepared = getattr(getattr(workspace, "model", None), "_linked_prepared_load", None)
            if kind == "map" and prepared is not None and "source_frame" in prepared:
                frame = prepared.get('load_frame', prepared["source_frame"])
            elif kind == "map":
                frame = workbook_map_source(
                    book, stage,
                    use_snapshot=not (reset_data or getattr(workspace, "_copy_from_wkb", False)),
                )
            else:
                frame = book.dynamic_frame(stage, apply_card=False, apply_selection=applies)
            label = "Wafer Map / Radius" if kind == "map" else "Dynamic"
            protects_metadata = kind == "map" and bool(getattr(getattr(workspace, "model", None), "clipboard_locks", ()))
            if protects_metadata:
                frame = workspace.model.merge_clipboard_frame(frame)
            self._offer_parameter_cards(workspace, raw_columns=frame.attrs.get("raw_parameter_columns", ()))
            if not reset_data and hasattr(workspace, 'model') and workspace.model.matches_document(frame):
                page = getattr(workspace, 'plot_page', None) if kind == 'map' else None
                if (page is not None and page.dirty and page.has_drawn_once
                        and not page.selector.pending_draw and not page.pending_input_refresh):
                    # The source table can already be current while its Map
                    # job was cancelled by an Undo/Redo back to this version.
                    page.restore_draw_state(page.draw_state())
                return  # Its stage's source did not change; Card/participation still did.
            workspace.set_table(
                frame, f"{str(stage).title()} {label} · Match Workbook",
                # Scope/copy changes retain the stored source identities. A
                # filtered row's position must not exclude another record when
                # returning to Full data; locked mixed tables still need remapping.
                keep_local_selection=not reset_data or protects_metadata,
            )
            if protects_metadata:
                # The mixed table owns retained metadata, not just a derived
                # Workbook copy. Save must capture its exact editable source.
                workspace._use_workbook_data = False
                workspace._independent_data = True
        if kind == 'map' and book is not None and hasattr(workspace,'set_workbook_groups'):
            workspace.set_workbook_groups(book)
        if tabs is not None and tab_index is not None and tab_index >= 0:
            # Refreshing data must not move the engineer off the tab they are
            # reading; loading a fresh window still starts at its first tab.
            tabs.setCurrentIndex(tab_index)
        restore = getattr(workspace, "restore_selection", None)
        if saved is not None and callable(restore):
            restore(saved)
        if kind == "correlation":
            self._offer_second_axis_settings(workspace)
        if hasattr(workspace, "document") and workspace.document.baseline is not None and not reset_data:
            # Parent-driven table refreshes are not child edits. Keep draft
            # configuration intact while advancing the table-only baseline.
            current_frames = workspace._workspace_source_frames(readonly=True)
            accepted = workspace.document.baseline.states.get("ui", {})
            for name, frame in current_frames.items():
                accepted_link = (accepted.get("copy_reference_from_wkb", False) if name == "reference_data"
                                 else accepted.get("copy_from_wkb", True))
                if source_policy is None or (source_policy.get(name) and accepted_link):
                    workspace.document.baseline.frames[name] = frame.copy(deep=True)
            workspace._workbook_source_frames = {
                name: frame.copy(deep=True) for name, frame in current_frames.items()
                if source_policy is None or source_policy.get(name)
            }

    @staticmethod
    def _detach_edited_correlation_sources(workspace, *, reset_raw=False):
        baseline = workspace.document.baseline
        if baseline is None:
            return
        installed = getattr(workspace, "_workbook_source_frames", baseline.frames)
        current = workspace._workspace_source_frames(readonly=True)
        changed = False
        for name, follows in workspace.workbook_copy_sources().items():
            if not follows or (name == "raw_data" and reset_raw):
                continue
            if not current[name].equals(installed.get(name, baseline.frames.get(name, pd.DataFrame()))):
                if name == "raw_data":
                    workspace.set_copy_from_wkb(False)
                else:
                    workspace.set_copy_reference_from_wkb(False)
                changed = True
        if changed:
            workspace._independent_data = True
            workspace._use_workbook_data = False
            workspace.document.refresh_identity()

    def _child_correlation_frames(self, workspace, *, book=None):
        """Complete editor sources; participation and visibility are separate."""
        prepared = getattr(getattr(workspace, "model", None), "_linked_prepared_load", None)
        if prepared is not None and "source_frame" in prepared:
            return self.reference_frame, prepared["source_frame"]
        raw = self._active_raw_frame()
        return self.reference_frame, with_workbook_bias(book, raw)

    def _set_correlation_participation(self, workspace, book):
        if book is not None:
            workspace.set_workbook_participation(book)
        elif hasattr(workspace, "workbook_copy_sources"):
            from .input_planning import prepare_source_participation
            from .match_groups import applied_state
            raw = self._active_raw_frame()
            selection = applied_state(self.group_controls.state)["data_selection"]
            workspace._install_workbook_participation(prepare_source_participation(
                raw, selection, wafer_excluded=self._match_wafer_excluded_rows(raw)), raw)

    def set_child_reference_copy(self, workspace, checked):
        """Attach or detach Ref without changing the child's Raw table."""
        if workspace not in self._stage_window_context:
            workspace.set_copy_reference_from_wkb(False)
            return
        if checked:
            raw = self._active_raw_frame()
            try:
                reference = workspace.workbook_reference_frame(self.reference_frame, raw, ask=True)
            except ValueError as error:
                workspace.set_copy_reference_from_wkb(False)
                QMessageBox.warning(workspace, "Cannot copy Ref from WKB", str(error))
                return
            with workspace.input_update():
                if not workspace._copy_from_wkb:
                    workspace._workbook_selection_applies = True
                workspace.set_copy_reference_from_wkb(True)
                workspace._reference_excluded.clear()
                workspace.set_workbook_reference(reference)
                self._set_correlation_participation(workspace, self._analysis_workspace_workbook())
            baseline = workspace.document.baseline
            if baseline is not None:
                installed = getattr(workspace, "_workbook_source_frames", baseline.frames)
                workspace._workbook_source_frames = {
                    **installed, "reference_data": workspace.reference_model.document_frame()
                }
        else:
            workspace.set_copy_reference_from_wkb(False)
            workspace._refresh_selection_scope()
        workspace.document.refresh_identity()

    def child_selection_context(self, workspace):
        """Order / Reference frames shown in a child's own Data selection."""
        context = self._stage_window_context.get(workspace)
        if context is None:
            return []
        kind, stage = context
        copied_map = kind == "map" and getattr(workspace, "_copy_from_wkb", False)
        if kind in ("map", "dynamic") and not (self._workspace_data_follows_workbook() or copied_map):
            return []
        try:
            current_rows = len(workspace.model.frame())
        except ValueError:
            return []
        if not current_rows:
            return []
        from .match_groups import applied_state, participation_rows
        book = self._analysis_workspace_workbook()
        if book is None:
            return []
        raw = (book.final_match_raw
               if str(stage).lower() == "final" and book.final_match_raw is not None
               else book.raw)
        if kind == "correlation":
            raw = self._active_raw_frame()
        selection = applied_state(book.grouping_state)["data_selection"]
        if len(raw) == current_rows:
            allowed = list(range(len(raw)))
        elif getattr(workspace, "_workbook_selection_applies", True):
            excluded = book.wafer_excluded_rows(raw, stage=None if kind == "correlation" else stage)
            allowed = [row for row in participation_rows(raw, selection) if row not in excluded]
        else:
            allowed = list(range(len(raw)))
        if len(allowed) != current_rows or len(raw) < len(self.reference_frame):
            return []
        frames = []
        plan = getattr(self.result, "group_plan", None)
        if plan is not None and len(plan.order_frame) == len(raw):
            frames.append(("Order", plan.order_frame.iloc[allowed].reset_index(drop=True)))
        frames.append(("Reference", self.reference_frame.reindex(allowed).reset_index(drop=True)))
        return frames

    def set_child_chart_flags(self, workspace, rows, value):
        # Chart-level TestFlag edits are child-local. The child detaches from
        # Workbook Groups before applying them and never mutates the parent.
        return False

    def apply_child_selection_scope(self, workspace, *, refresh_source=True):
        """Choose participation without replacing manual or locked Map data."""
        context = self._stage_window_context.get(workspace)
        if context is None:
            return False
        if context[0] == "correlation" and hasattr(workspace, "workbook_copy_sources"):
            self._set_correlation_participation(workspace, self._analysis_workspace_workbook())
            workspace.document.refresh_identity()
            return True
        if not refresh_source:
            book = self._analysis_workspace_workbook()
            if book is not None:
                workspace.set_workbook_participation(book)
            else:
                workspace._refresh_selection_badge()
                workspace.update_plan()
            workspace.document.refresh_identity()
            return True
        kind, stage = context
        if kind == "map" and (not getattr(workspace, "_copy_from_wkb", True)
                              or not self._workspace_data_follows_workbook()
                              or bool(getattr(workspace.model, "clipboard_locks", ()))):
            book = self._analysis_workspace_workbook()
            if book is not None:
                workspace.set_workbook_participation(book)
            else:
                workspace._refresh_selection_badge()
                workspace.update_plan()
            workspace.document.refresh_identity()
            return True
        if kind in ("map", "dynamic") and not self._workspace_data_follows_workbook():
            return False
        if getattr(workspace, "_independent_data", False) and QMessageBox.question(
                workspace, "Use Workbook Data",
                "Discard this analysis's independent measurements and use current Workbook data?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Discard:
            return False
        previous = self._accepted_workspace_state()
        try:
            if kind in ("map", "dynamic"):
                setattr(self, f"{stage}_{kind}_frame", None)
            self._refresh_stage_workspace(workspace, kind, stage, reset_data=True)
        except Exception as error:
            QMessageBox.warning(workspace, "Cannot change selection scope", str(error))
            return False
        finally:
            self._restore_accepted_workspace_state(previous)
        workspace._use_workbook_data = True
        workspace._independent_data = False
        if hasattr(workspace, "copy_from_wkb_action"):
            workspace.set_copy_from_wkb(True)
        workspace._workbook_source_frames = deepcopy(workspace.workspace_snapshot().frames)
        workspace.document.forced_dirty = True
        workspace.document.refresh_identity()
        return True

    def reset_child_to_workbook(self, workspace, *, confirm=True):
        """Explicitly replace an independent table; acceptance still requires Save."""
        context = self._stage_window_context.get(workspace)
        if context is None:
            return False
        kind, stage = context
        if kind == "dynamic" and not self._workspace_data_follows_workbook():
            return False
        if self.document.untrusted_recovery:
            QMessageBox.warning(self, "Cannot replace recovered analysis", "Save the entire recovered Workbook As first.")
            return False
        message = ("Replace this analysis's Raw Data with current Workbook Raw Data? Ref Data will be kept.\n"
                   if kind == "correlation" and hasattr(workspace, "workbook_copy_sources") else
                   "Discard this analysis's independent measurements and use current Workbook data?\n")
        choice = QMessageBox.question(workspace, "Use Workbook Data",
                                      message + "Other analysis drafts and the saved file are unchanged until you save.",
                                      QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel) if confirm else QMessageBox.StandardButton.Discard
        if choice != QMessageBox.StandardButton.Discard:
            return False
        previous = self._accepted_workspace_state()
        previous_scope = getattr(workspace, "_workbook_selection_applies", True)
        protects_metadata = kind == "map" and bool(getattr(getattr(workspace, "model", None), "clipboard_locks", ()))
        if (hasattr(workspace, "copy_from_wkb_action") and not workspace._copy_from_wkb
                and not protects_metadata):
            workspace._workbook_selection_applies = True
        try:
            if kind in ("map", "dynamic"):
                setattr(self, f"{stage}_{kind}_frame", None)
            self._refresh_stage_workspace(workspace, kind, stage, reset_data=True)
        except Exception as error:
            workspace._workbook_selection_applies = previous_scope
            QMessageBox.warning(workspace, "Cannot use Workbook data", str(error))
            return False
        finally:
            self._restore_accepted_workspace_state(previous)
        protects_metadata = kind == "map" and bool(getattr(getattr(workspace, "model", None), "clipboard_locks", ()))
        workspace._use_workbook_data = not protects_metadata
        workspace._independent_data = protects_metadata
        if hasattr(workspace, "copy_from_wkb_action"):
            workspace.set_copy_from_wkb(True)
        workspace._workbook_source_frames = deepcopy(workspace.workspace_snapshot().frames)
        workspace.document.forced_dirty = True
        workspace.document.refresh_identity()
        return True

    @staticmethod
    def _workspace_pages(workspace):
        """Stacked sub-pages (curve boxes versus drawn plots) to keep visible."""
        pages = []
        for name in ("plot_page", "radius_page", "correlation_page",
                     "sequence_page", "wafer_statistics_page"):
            page = getattr(workspace, name, None)
            stack = getattr(page, "stack", None)
            if stack is None or not hasattr(stack, "setCurrentWidget"):
                continue
            current = stack.currentWidget()
            if current is not None:
                pages.append((stack, current))
        return pages

    @staticmethod
    def _restore_workspace_pages(pages):
        """Leave the engineer on the sub-page they were reading."""
        for stack, current in pages:
            try:
                stack.setCurrentWidget(current)
            except RuntimeError:
                # The page was destroyed before the refresh finished.
                return

    def _offer_parameter_cards(self, workspace, *, raw_columns=()):
        """Hand this workbook's Cards to a workspace that offers the option."""
        setter = getattr(workspace, "set_parameter_cards", None)
        if not callable(setter):
            return
        if self.workbook is None:
            setter({})
            return
        try:
            if self._analysis_current and self.result is not None:
                cards = {name: (self.result.card(name).slope, self.result.card(name).intercept)
                         for name in self.result.parameter_names}
            else:
                # An edit can precede the queued analysis. Never give a newly
                # opened child the Card of the earlier source values.
                cards = self.workbook.parameter_cards()
        except Exception as error:
            LOGGER.warning("Could not compute the parameter Cards: %s", error)
            return
        if raw_columns:
            alias_cards = dict(cards)
            for column in raw_columns:
                mappings = [mapping for mapping in self.workbook.mappings if mapping.raw_column == column]
                if len(mappings) == 1:
                    cards[column] = alias_cards[mappings[0].name]
                elif mappings and not any(mapping.name == column for mapping in mappings):
                    # Multiple reference calibrations have no unique Card for
                    # the original Raw column; their separate aliases retain it.
                    cards.pop(column, None)
        setter(cards)

    def set_second_axis_ratio(self, ratio):
        """Restore the legacy Workbook default for unopened analyses."""
        self.second_axis_ratio = float(ratio)
        if self.second_axis_spin.value() != self.second_axis_ratio:
            self.second_axis_spin.setValue(self.second_axis_ratio)

    def set_trend_axis_mode(self, mode):
        """Use automatic, forced dual-axis, or forced single-axis plotting."""
        if mode not in AXIS_MODE_LABELS:
            return
        self.trend_axis_mode = mode
        self._refresh_axis_mode_menu()

    def _refresh_axis_mode_menu(self):
        for mode, action in self.second_axis_actions.items():
            marker = "●" if mode == self.trend_axis_mode else "○"
            action.setText(f"{marker} {AXIS_MODE_LABELS[mode]}")
        self.second_axis_spin.setEnabled(self.trend_axis_mode == "auto")

    def _offer_second_axis_settings(self, workspace):
        """Seed a child from legacy Workbook defaults before it owns a policy."""
        if getattr(workspace, "_local_axis_policy_loaded", False):
            return
        ratio_setter = getattr(workspace, "set_second_axis_ratio", None)
        mode_setter = getattr(workspace, "set_trend_axis_mode", None)
        if callable(ratio_setter):
            ratio_setter(self.second_axis_ratio)
        if callable(mode_setter):
            mode_setter(self.trend_axis_mode)
            workspace._local_axis_policy_loaded = True

    @staticmethod
    def _workspace_views(workspace):
        """Editable grids whose position must survive a data refresh."""
        views = []
        for name in ("sheet", "reference_sheet"):
            view = getattr(workspace, name, None)
            if view is None or not hasattr(view, "verticalScrollBar"):
                continue
            index = view.currentIndex()
            views.append((
                view,
                index.row(),
                index.column(),
                view.horizontalScrollBar().value(),
                view.verticalScrollBar().value(),
            ))
        return views

    @staticmethod
    def _restore_workspace_views(views):
        """Put each grid back on the cell and offset it was showing."""
        if not views:
            return
        for view, row, column, horizontal, vertical in views:
            model = view.model()
            if model is not None and row >= 0 and column >= 0:
                index = model.index(row, column)
                if index.isValid():
                    view.setCurrentIndex(index)
            view.horizontalScrollBar().setValue(horizontal)
            view.verticalScrollBar().setValue(vertical)

        def settle():
            for view, _row, _column, horizontal, vertical in views:
                try:
                    view.horizontalScrollBar().setValue(
                        min(horizontal, view.horizontalScrollBar().maximum())
                    )
                    view.verticalScrollBar().setValue(
                        min(vertical, view.verticalScrollBar().maximum())
                    )
                except RuntimeError:
                    # The window was closed before the deferred pass ran.
                    return

        QTimer.singleShot(0, settle)

    def _save_managed_workspace_on_close(
        self, kind, stage, frame, workspace=None
    ):
        if self.workbook_path is None or not writable_path(self.workbook_path) or self.workbook_path.suffix.lower() != EXTENSIONS[self.workspace_type]:
            return self.save_wkb_dialog(capture_children=False, child=workspace) or False
        return self.save_workbook(self.workbook_path, capture_children=False, child=workspace)

    def _capture_managed_stage_workspace(self, workspace):
        """Copy a managed child's live state before either window is destroyed."""
        context = self._stage_window_context.get(workspace)
        if context is None:
            return
        kind, stage = context
        if hasattr(workspace, "workspace_snapshot"):
            draft = local_snapshot(workspace)
            scope = getattr(workspace, "_managed_scope", f"{kind}.{stage}")
            prior = self._workspace_states.get(scope, {})
            baseline = workspace.document.baseline
            edited = baseline is None or any(
                not frame.equals(baseline.frames.get(name, pd.DataFrame()))
                for name, frame in draft.frames.items())
            reset_data = bool(getattr(workspace, "_use_workbook_data", False))
            override = not reset_data and bool(prior.get("data_override") or edited)
            source_policy = workspace.workbook_copy_sources() if kind == "correlation" and hasattr(workspace, "workbook_copy_sources") else None
            if source_policy is not None:
                self._detach_edited_correlation_sources(workspace)
                source_policy = workspace.workbook_copy_sources()
                draft.states["ui"]["copy_from_wkb"] = source_policy["raw_data"]
                draft.states["ui"]["copy_reference_from_wkb"] = source_policy["reference_data"]
                # Persist each editable source independently.
                reset_data = False
                override = True
            if reset_data:
                if kind in ("map", "dynamic") and scope == f"{kind}.{stage}":
                    setattr(self, f"{stage}_{kind}_frame", None)
                for name in tuple(self._workspace_frames):
                    if name.startswith(scope + "."):
                        del self._workspace_frames[name]
            self._workspace_states[scope] = {"ui": draft.states["ui"], "workspace_type": draft.workspace_type,
                                              "window": dict(window_metadata(scope, prior)),
                                              "data_override": override,
                                              "analysis_states": {key: deepcopy(value) for key, value in draft.states.items() if key != "ui"}}
            if scope != f"{kind}.{stage}":
                # Each named draft owns its tables. Only the legacy/default
                # window uses the Workbook's single stage Map/Dynamic fields.
                owns_data = override or kind == "dynamic" or (kind == "map" and not self._workspace_data_follows_workbook())
                for name, frame in draft.frames.items():
                    key = f"{scope}.{name}"
                    if owns_data and (source_policy is None or not source_policy.get(name)):
                        self._workspace_frames[key] = frame.copy()
                    else:
                        self._workspace_frames.pop(key, None)
                return
            if kind == "correlation" and override:
                for name, frame in draft.frames.items():
                    if source_policy is None or not source_policy.get(name):
                        self._workspace_frames[f"{scope}.{name}"] = frame.copy()
                    else:
                        self._workspace_frames.pop(f"{scope}.{name}", None)
            elif kind == "correlation" and f"{scope}.reference_data" in self._workspace_frames:
                # A linked legacy table may have just migrated its Reference
                # aliases. Do not retain the old headers beside the new UI state.
                self._workspace_frames[f"{scope}.reference_data"] = draft.frames["reference_data"].copy()
            if kind in ("map", "dynamic"):
                frame = draft.frames["input_data"]
                try:
                    MatchWorkbook._validate_workspace_snapshot(frame, "Child draft")
                except ValueError:
                    # An invalid child sheet must not prevent the parent from
                    # opening its otherwise valid analysis or the sheet editor.
                    self._workspace_frames[f"{scope}.input_data"] = frame.copy()
                else:
                    if kind == "map" and (override or not self._workspace_data_follows_workbook()):
                        self._capture_stage_map(stage, frame)
                    elif kind == "dynamic":
                        self._capture_stage_dynamic(stage, frame)
                    self._workspace_frames.pop(f"{scope}.input_data", None)
        if kind == "correlation":
            selection_getter = getattr(workspace, "selection_state", None)
            if callable(selection_getter):
                self._capture_workspace_selection(
                    kind, stage, selection_getter()
                )
            return
        model = getattr(workspace, "model", None)
        frame_getter = getattr(model, "frame", None)
        if callable(frame_getter) and not hasattr(workspace, "workspace_snapshot"):
            frame = frame_getter()
            if kind == "dynamic":
                # Dynamic owns its table in every match type.
                self._capture_stage_dynamic(stage, frame)
            elif kind == "map":
                # Legacy adapters have no document baseline; accept their table
                # only at the explicit save boundary.
                self._capture_stage_map(stage, frame)
        selection_getter = getattr(workspace, "selection_state", None)
        if callable(selection_getter):
            self._capture_workspace_selection(
                kind, stage, selection_getter()
            )

    @staticmethod
    def _deleted_qt_object(error):
        return (
            isinstance(error, RuntimeError)
            and "has been deleted" in str(error)
        )

    def _save_stage_workspaces_before_close(self, workspaces):
        for workspace in workspaces:
            try:
                self._capture_managed_stage_workspace(workspace)
            except RuntimeError as error:
                if not self._deleted_qt_object(error):
                    raise
                self._forget_stage_workspace(workspace)
        if self.workbook_path is not None:
            self.save_workbook(self.workbook_path)
            return
        # An unsaved Match window has no WKB target. Keep the in-memory
        # workbook coherent and allow its owned children to close with it.
        self.workbook = self.current_workbook()
        for workspace in workspaces:
            model = getattr(workspace, "model", None)
            undo = getattr(model, "undo", None)
            if undo is not None:
                undo.setClean()

    def _close_stage_workspaces(self, workspaces):
        for workspace in workspaces:
            context = self._stage_window_context.get(workspace)
            if context is not None:
                setter = getattr(workspace, "set_managed_close_handler", None)
                if callable(setter):
                    setter(None)
            if hasattr(workspace, "document"):
                workspace.document.force_close = True
            close = getattr(workspace, "close", None)
            if not callable(close):
                self._forget_stage_workspace(workspace)
                continue
            try:
                closed = close()
            except RuntimeError as error:
                if not self._deleted_qt_object(error):
                    raise
                self._forget_stage_workspace(workspace)
                continue
            if closed is False:
                if context is not None:
                    self._configure_managed_close(
                        workspace, context[0], context[1]
                    )
                raise RuntimeError("An analysis workspace refused to close.")
            delete_later = getattr(workspace, "deleteLater", None)
            if callable(delete_later):
                delete_later()
            self._forget_stage_workspace(workspace)

    def closeEvent(self, event):
        """One parent decision covers its open child drafts; no silent write."""
        from .export_job import finish_export_before_close
        if finish_export_before_close(self, event):
            return
        if not self.document.confirm_close():
            event.ignore()
            return
        for window in self._bias_die_maps.values():
            if not sip.isdeleted(window):
                window.close()
        from .spectra_workbook import close_children
        close_children(self)
        self._cancel_main_plot_refresh()
        self._cancel_linked_refresh()
        self.group_settings_dialog.hide()
        self.raw_floating_editor.dock()
        workspaces = tuple(self._stage_windows)
        if not workspaces:
            self._linked_task.close()
            self._auto_run_pending = False
            self._raw_keyboard_timer.stop()
            self._plot_layout_identity_timer.stop()
            self.document.closed()
            event.accept()
            return
        try:
            self._close_stage_workspaces(workspaces)
        except Exception as error:
            LOGGER.exception("Cannot close Match Workbook and its workspaces")
            QMessageBox.warning(
                self,
                "Cannot close Match Workbook",
                "The open analysis workspaces could not be saved and closed "
                f"with this Match Workbook.\n\n{error}",
            )
            event.ignore()
            return
        event.accept()
        self._linked_task.close()
        self._auto_run_pending = False
        self._raw_keyboard_timer.stop()
        self._plot_layout_identity_timer.stop()
        self.document.closed()

    def _open_stage_clicked(self, stage):
        try:
            self._open_checked_windows("map", stage)
        except Exception as error:
            QMessageBox.warning(self, f"Cannot open {stage.title()}", str(error))

    def _set_saved_grr_report(self, path, scope=None):
        self._saved_grr_report = (scope, path) if path is not None else None
        for workspace in self._stage_windows:
            page = getattr(workspace, "dynamic_page", None)
            if page is not None and not sip.isdeleted(page):
                is_saved_scope = path is not None and getattr(workspace, "_managed_scope", None) == scope
                page.set_grr_report_path(path if is_saved_scope and not workspace.document.is_dirty() else None)

    def open_dynamic_workspace(self, stage, *, scope=None):
        scope = scope or f"dynamic.{stage}"
        existing = self._prepare_stage_window("dynamic", stage, scope=scope)
        if existing is not None:
            return existing
        book = self._analysis_workspace_workbook()
        if book is not None and self.result is None:
            self.run_analysis()
        self.workbook = book
        # Dynamic measures its own table: restore the saved Dynamic table when
        # the workbook has one, otherwise start from an empty grid instead of
        # copying the Raw/Map data (Preview and Final behave the same way).
        saved_dynamic = (
            self.preview_dynamic_frame
            if str(stage).lower() == "preview"
            else self.final_dynamic_frame
        )
        if self._workspace_states.get(scope, {}).get("data_override") and "ui" not in self._workspace_states[scope]:
            saved_dynamic = None
        frame = (
            pd.DataFrame()
            if saved_dynamic is None
            else saved_dynamic.reset_index(drop=True).copy()
        )
        workspace = self._dynamic_window_factory()
        workspace._managed_scope = scope
        title = f"{str(stage).title()} Dynamic · Match Workbook"
        self._offer_parameter_cards(workspace)
        workspace.set_table(frame, title)
        self._bind_workspace_selection(workspace, "dynamic", stage)
        model = getattr(workspace, "model", None)
        if model is not None and scope == f"dynamic.{stage}":
            # Dynamic holds its own table in every match type, so opening the
            # window freezes the table it starts from.
            self._capture_dynamic_model(stage, model)
        elif scope == f"dynamic.{stage}":
            self._capture_stage_dynamic(stage, frame)
        self._configure_managed_close(workspace, "dynamic", stage)
        if hasattr(workspace, "setWindowTitle"):
            workspace.setWindowTitle(f"{str(stage).title()} Dynamic")
        page = getattr(workspace, "dynamic_page", None)
        if page is not None:
            page.grr_activated.connect(lambda: setattr(self, "_grr_scope", scope))
        self._register_stage_workspace(workspace, "dynamic", stage)
        if page is not None and self._saved_grr_report is not None:
            saved_scope, report = self._saved_grr_report
            if scope == saved_scope and not workspace.document.is_dirty():
                page.set_grr_report_path(report)
        workspace.show()
        self.remember_stage_inputs()
        return workspace

    def _capture_stage_dynamic(self, stage, frame):
        if self._syncing_stage_windows:
            return
        snapshot = frame.reset_index(drop=True).copy()
        if str(stage).lower() == "preview":
            self.preview_dynamic_frame = snapshot
        else:
            self.final_dynamic_frame = snapshot

    def _capture_dynamic_model(self, stage, model):
        if self._syncing_stage_windows:
            return
        try:
            frame = model.frame()
        except ValueError:
            return
        self._capture_stage_dynamic(stage, frame)

    def _open_dynamic_clicked(self, stage):
        try:
            self._open_checked_windows("dynamic", stage)
        except Exception as error:
            QMessageBox.warning(
                self, f"Cannot open {stage.title()} Dynamic", str(error)
            )

    def _analysis_inputs(self, mode):
        """Cheap fingerprint of the tables one stage fits its Cards from.

        Sheet models count every edit, replacement and undo, so equal counters
        mean the frames still hold the values the Cards were fitted against.
        Each stage reads its own Raw Data table, so the other stage's edits do
        not invalidate a result that never looked at them.
        """
        reference = (self.reference_model.revision,
                     tuple(self.reference_frame.columns))
        if str(mode).lower() == "final":
            raw = (self.final_raw_model.revision,
                   tuple(self.final_match_frame.columns))
        else:
            raw = (self.raw_model.revision, tuple(self.raw_frame.columns))
        return (reference, raw)

    def _analyze_workbook(self, workbook):
        """Fit the workbook, reusing each stage's result while its inputs are intact.

        Preview and Final keep one cached result each, so switching stages and
        renaming or reordering Groups reuses the fitted Cards instead of
        refitting every parameter.
        """
        inputs = self._analysis_inputs(workbook.result_mode)
        cached = self._result_cache.get(workbook.result_mode)
        reuse = cached[1] if cached is not None and cached[0] == inputs else None
        result = workbook.analyze(reuse=reuse, prepared_plan=self.group_controls.plan,
                                  metadata_from=cached[1] if cached is not None else None)
        result.selected_die_column = self._wafer_panel_states[workbook.result_mode].get("die_column")
        self._result_cache[workbook.result_mode] = (inputs, result)
        return result

    def _plot_group_identity(self):
        """Copy-free signature of every Group fact the drawn axes read.

        Curve values are compared separately through the drawn frame, so a
        refit that keeps every plotted row (a mapping toggle, a Bias limit)
        still preserves the surviving plot's zoom.
        """
        plan = self.result.group_plan
        die_column = self.result.die_column
        # The standard Die Seq is already part of plan.ids.
        die_identity = (die_column, tuple(plan.raw[die_column].astype(str))) if (
            die_column is not None and die_column != "Die Seq"
        ) else (die_column,)
        radius_rows = (tuple(tuple(span["rows"]) for span in plan.trend_spans())
                       if plan.sorts_wafer_radius else ())
        if not plan.enabled:
            # Classification names are irrelevant without Groups, but collecting
            # Wafer identities changes both the curve order and its captions.
            return (False, plan.ids, plan.included_rows, die_identity,
                    plan.state["trend_order"] == "wafers" or self._trend_collects_wafers(),
                    radius_rows,
                    tuple(self._plot_label_options["trend"].items()))
        return (
            plan.ids,
            plan.included_rows,
            die_identity,
            plan.row_groups,
            plan.labels,
            plan.group_keys,
            tuple((spec["id"], spec["name"], tuple(spec["members"])) for spec in plan.state["combined_groups"]),
            plan.state["trend_order"],
            radius_rows,
            tuple(plan.state["show_wafer_groups"]),
            tuple(plan.identity_columns or ()),
            tuple(self._plot_label_options["trend"].items()),
        )

    def run_analysis(self, *, apply_groups=True):
        self._cancel_main_plot_refresh()
        self._raw_keyboard_timer.stop()
        self._auto_run_pending = False
        self._pending_auto_view_state = None
        scroll_value = self.setup_scroll.verticalScrollBar().value()
        self._refresh_group_projection()
        if apply_groups:
            if self.group_controls.plan is None:
                raise ValueError(self.group_controls.status.text())
            self.group_controls.accept_changes()
            self._stage_sync_inputs = None
        self.workbook = self.current_workbook()
        self.result = self._analyze_workbook(self.workbook)
        self._analysis_current = True
        self._group_only_pending = False
        self._auto_run_enabled = True
        self._parameter_order = list(self.workbook.parameter_order)
        self.summary_model.set_frame(self.result.summary)
        self._show_mapping_results()
        self._result_descriptor = (
            f"{self.workbook.match_type} · {self.workbook.result_mode.title()} · "
            f"{len(self.result.parameter_names)} parameters"
        )
        self.result_status.setText(self._result_descriptor)
        self._draw_all_parameters()
        self.group_plot_page.set_result(self.result)
        self._publish_match_statistics_result()
        self._update_state()
        # Open analysis windows mirror the workbook tables they were built from.
        try:
            if self._background_stage_refresh:
                generation, book = self._linked_generation, self.workbook
                QTimer.singleShot(0, lambda: self.queue_stage_refresh(book=book)
                                  if generation == self._linked_generation else None)
            else:
                self.sync_stage_windows()
        except Exception as error:
            LOGGER.warning("Could not refresh the analysis windows: %s", error)
        QTimer.singleShot(
            0,
            lambda value=scroll_value:
            self._restore_setup_scroll(value),
        )
        return self.result

    def _run_analysis_clicked(self):
        try:
            self.run_analysis()
            self._auto_run_enabled = True
        except Exception as error:
            QMessageBox.warning(self, "Cannot run analysis", str(error))

    def _draw_all_parameters(self):
        self._cancel_main_plot_refresh()
        splitter_sizes = tuple(self.setup_splitter.sizes())
        if self.result is None:
            self._clear_plot_groups()
            self._show_empty_plot_hint("")
            return
        self._parameter_order = list(
            self._reconciled_parameter_order(self.result.parameter_names)
        )
        layout_key = (tuple(self._parameter_order), self.workbook.result_mode, self.workbook.match_type,
                      tuple(self._selected_bias_views()), self.result.group_plan.enabled)
        previous_key = getattr(self, "_plot_layout_key", None)
        if previous_key is not None and previous_key[1] != layout_key[1] and self.plot_groups:
            # At most one rendered set per stage. Closures, Card settings and
            # panel arrangements stay with their own Preview/Final widgets.
            self._stage_plot_cache[previous_key[1]] = (previous_key, self.plot_groups)
            for group in self.plot_groups.values():
                for layout, key in ((self.plot_groups_layout, 'card'), (self.wafer_groups_layout, 'wafer_card')):
                    layout.removeWidget(group[key])
                    group[key].hide()
            previous_key, self.plot_groups = self._stage_plot_cache.pop(layout_key[1], (None, {}))
            for group in self.plot_groups.values():
                self.plot_groups_layout.addWidget(group['card'])
                self.wafer_groups_layout.addWidget(group['wafer_card'])
                group['card'].show()
                group['wafer_card'].show()
        reuse = previous_key is not None and previous_key[1:] == layout_key[1:] and bool(self.plot_groups)
        if not reuse:
            self._clear_plot_groups(current_only=True)
        else:
            for parameter in set(self.plot_groups) - set(self._parameter_order):
                group = self.plot_groups.pop(parameter)
                for layout, key in ((self.plot_groups_layout, "card"), (self.wafer_groups_layout, "wafer_card")):
                    layout.removeWidget(group[key])
                    group[key].deleteLater()
        self._plot_layout_key = layout_key
        identity = self._plot_group_identity()
        if (self._background_stage_refresh and reuse and self._parameter_order
                and self._active_raw_frame().size >= 8192
                and all(parameter in self.plot_groups for parameter in self._parameter_order)):
            self._main_plot_refresh = {"result": self.result, "identity": identity,
                "revisions": self._main_plot_revisions(), "splitter_sizes": splitter_sizes,
                "previous_key": previous_key, "layout_key": layout_key,
                "jobs": [("parameter", parameter) for parameter in self._parameter_order]}
            self.result_status.setText("Updating plots…")
            self._main_plot_timer.start()
            return
        for parameter in self._parameter_order:
            self._draw_one_parameter(parameter, identity)
        self._finish_main_plot_refresh(previous_key, layout_key, splitter_sizes)

    def _main_plot_revisions(self):
        return (self.reference_model.revision, self.raw_model.revision, self.final_raw_model.revision)

    def _cancel_main_plot_refresh(self):
        self._main_plot_timer.stop()
        self._main_plot_refresh = None

    def _render_main_plot_step(self):
        state = self._main_plot_refresh
        if state is None:
            return
        if state["result"] is not self.result or state["revisions"] != self._main_plot_revisions():
            self._cancel_main_plot_refresh()
            return
        try:
            kind, parameter = state["jobs"].pop(0)
            if kind == "parameter":
                self._defer_main_wafer_metrics = True
                try:
                    self._draw_one_parameter(parameter, state["identity"])
                finally:
                    self._defer_main_wafer_metrics = False
                group = self.plot_groups[parameter]
                if group.get("wafer_metrics_pending") and (not self.isVisible() or self.wafer_groups_widget.isVisible()):
                    state["jobs"].insert(0, ("wafer", parameter))
            else:
                self._draw_wafer_metrics(parameter, self.plot_groups[parameter])
            if state["jobs"]:
                self._main_plot_timer.start()
            else:
                self._main_plot_refresh = None
                self._finish_main_plot_refresh(state["previous_key"], state["layout_key"], state["splitter_sizes"])
        except Exception as error:
            self._cancel_main_plot_refresh()
            self._set_status(f"Could not update plots: {error}", warning=True)
            LOGGER.exception("Automatic parameter plot refresh failed")

    def _draw_one_parameter(self, parameter, identity):
        data = self._parameter_plot_data(parameter)
        mapping = next(m for m in self.workbook.mappings if m.name == parameter)
        source_mapping = (mapping.reference_column, mapping.raw_column, mapping.unit)
        group = self.plot_groups.get(parameter)
        same_data = (group is not None and group.get("source_mapping") == source_mapping
                     and data.equals(group.get("source_data")))
        if same_data and group.get("source_identity") == identity:
            self._draw_bias_limit(parameter)
            return
        if group is None:
            group = self._create_plot_group(parameter)
            self.plot_groups[parameter] = group
            self.plot_groups_layout.addWidget(group["card"])
            self.wafer_groups_layout.addWidget(group["wafer_card"])
            mode = "full"
        elif same_data:
            # Same curves, new Group names/order/boundaries: keep the
            # plotted items and repaint only the axes that read the plan.
            mode = "axes"
        elif (group.get("source_mapping") == source_mapping
                and group.get("source_identity") == identity
                and self._can_refresh_parameter_values(parameter, group, data)):
            mode = "values"
        else:
            mode = "full"
        if mode == "full":
            for plot in group["plots"].values():
                plot.clear()
                if plot.getPlotItem().legend is not None:
                    plot.getPlotItem().legend.clear()
        self._draw_parameter_group(parameter, group, refresh=mode, data=data)
        group["source_identity"] = identity
        group["source_mapping"] = source_mapping
        group["source_data"] = data.copy()

    def _finish_main_plot_refresh(self, previous_key, layout_key, splitter_sizes):
        if (previous_key is not None and previous_key[1:] == layout_key[1:]
                and self.plot_groups and previous_key[0] != layout_key[0]):
            self._apply_parameter_order()
        if not any(
            not group["wafer_card"].isHidden()
            for group in self.plot_groups.values()
        ):
            self.empty_wafer_hint = _label(
                "",
                "hint",
            )
            self.wafer_groups_layout.addWidget(self.empty_wafer_hint)
        self._resize_results_for_plot_groups()
        self._restore_setup_splitter_layout(splitter_sizes)
        self.result_status.setText(self._result_descriptor)

    def _create_plot_group(self, parameter, detail_key=None):
        storage_key = detail_key or parameter
        card = _ParameterCard(storage_key, self)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 14)
        card_layout.setSpacing(12)

        heading = QHBoxLayout()
        heading.addWidget(_ParameterDragHandle(storage_key, card))
        heading.addStretch()
        statistics = None  # Statistics are automatic empty-space hover readouts.
        note = _label("", "hint")
        heading.addWidget(note)
        card_layout.addLayout(heading)

        primary_height = 330
        raw_label, ref_label = self._source_plot_labels(self.match_type.currentText())
        specs = [
            ("match", escape(raw_label), escape(ref_label)),
            ("trend", " ", ""),
        ]
        if self.absolute_bias.isChecked():
            specs.append(("bias", " ", "Bias (nm)"))
        if self.percent_bias.isChecked():
            specs.append(("bias-percent", " ", "Bias (%)"))
        plots = {}
        for name, bottom, left in specs:
            if name == "match":
                plot_class = _MatchPlotWidget
            elif name == "trend":
                plot_class = _TrendPlotWidget
            else:
                plot_class = InteractivePlotWidget
            plot = self._plot_widget(bottom, left, plot_class=plot_class)
            plot.getPlotItem().setContentsMargins(6, 4, 8, 8)
            if name in {"bias", "bias-percent"}:
                plot.getAxis("left").enableAutoSIPrefix(False)
                copy_column = plot.getViewBox().getMenu(None).addAction("Copy Data Column")
                copy_column.setEnabled(False)
                copy_column.triggered.connect(
                    lambda _checked, chart=plot: self._copy_bias_data_column(chart)
                )
                plot._copy_data_column_action = copy_column
            plots[name] = plot
        primary_width = 340
        plot_container = ParameterPlotArea(plots, plot_height=primary_height)
        match_title = plots["match"].title_label
        match_formula = plots["match"].formula_label
        mode = self.result_mode.currentText().lower()
        trend_card_key = (mode, storage_key)
        plots["trend"].bind_legend_visibility(self._hidden_trends, trend_card_key)
        trend_card_enabled = self._trend_card_state.get(
            trend_card_key, mode == "preview"
        )
        self._trend_card_state[trend_card_key] = trend_card_enabled
        trend_checkbox = plots["trend"].card_checkbox
        trend_checkbox.setChecked(trend_card_enabled)
        trend_checkbox.toggled.connect(
            lambda checked, name=parameter:
            self._trend_card_toggled(name, checked, detail_key)
        )
        plot_scroll = QScrollArea()
        plot_scroll.setFrameShape(QFrame.Shape.NoFrame)
        plot_scroll.setWidgetResizable(True)
        plot_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        plot_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        plot_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        plot_scroll.setWidget(plot_container)
        plot_scroll.setFixedHeight(plot_container.height())
        card_layout.addWidget(plot_scroll)
        variant = "|".join(plots)
        saved_layout = self._plot_layout_states.get(mode, {}).get(storage_key, {}).get(variant)
        if saved_layout is not None:
            plot_container.restoreState(saved_layout)
        plot_container.layoutChanged.connect(
            lambda: self._parameter_plot_layout_changed(storage_key, mode, variant, plot_container, plot_scroll)
        )

        if detail_key is not None:
            group = {"parameter": parameter, "card": card, "note": note, "plots": plots, "plot_area": plot_container, "plot_scroll": plot_scroll,
                     "trend_card_key": trend_card_key, "storage_key": storage_key, "statistics": statistics}
            return group

        wafer_card = self._create_parameter_section(parameter)
        wafer_layout = wafer_card.layout()
        wafer_header = wafer_layout.itemAt(0).layout()
        wafer_model = _WaferMetricsModel(parent=wafer_card, quality_limits=self.metric_highlighting)
        wafer_view = _WaferMetricsView(objectName="waferMetricsTable")
        wafer_view.setModel(wafer_model)
        attach_copy_feedback(wafer_view)
        uncheck_all = wafer_view.uncheck_all
        uncheck_all.clicked.connect(lambda: self._uncheck_all_wafers(parameter))
        wafer_model.modelReset.connect(wafer_view._position_uncheck_all)
        draw_delegate = _DrawCellDelegate(wafer_view)
        wafer_view.setAlternatingRowColors(True)
        wafer_view.setFixedHeight(280)
        wafer_view.setMinimumWidth(180)
        wafer_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        wafer_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        wafer_view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        wafer_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        wafer_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        wafer_model.checkedChanged.connect(lambda row, checked: self._wafer_checked(parameter, row, checked))
        wafer_view.selectionModel().selectionChanged.connect(lambda *_: self._wafer_selection_changed(parameter))
        wafer_view.clearRequested.connect(lambda: self._clear_wafer_selection(parameter))
        wafer_metrics_splitter = QSplitter(Qt.Orientation.Horizontal)
        wafer_metrics_splitter.setHandleWidth(8)
        wafer_metrics_splitter.setChildrenCollapsible(False)
        wafer_metrics_splitter.addWidget(wafer_view)
        wafer_r2 = self._plot_widget("Wafer", "R²")
        wafer_slope = self._plot_widget("Wafer", "Slope")
        for plot in (wafer_r2, wafer_slope):
            plot.getAxis("left").enableAutoSIPrefix(False)
        wafer_plot_area = ParameterPlotArea(
            {"wafer_r2": wafer_r2, "wafer_slope": wafer_slope},
            plot_height=280,
            titles={"wafer_r2": "R²", "wafer_slope": "Slope"},
            initial_sizes=(420, 420),
        )
        saved_wafer_layout = self._plot_layout_states.get(mode, {}).get(
            storage_key, {}
        ).get("wafer_r2|wafer_slope")
        if saved_wafer_layout is not None:
            wafer_plot_area.restoreState(saved_wafer_layout)
        wafer_plot_area.layoutChanged.connect(
            lambda area=wafer_plot_area, name=parameter, stage=mode, key=storage_key:
            self._single_wafer_plot_layout_changed(name, stage, key, area)
        )
        for plot in (wafer_r2, wafer_slope):
            plot.setToolTip("Click a point to find its row. Click the same point again, or press Esc, to clear the highlight.")
            # Dense single-wafer plots thin the row-number ticks out so the
            # labels never overlap, however narrow the card becomes.
            plot.getPlotItem().getViewBox().sigResized.connect(
                lambda *_args, name=parameter: self._refresh_wafer_ticks(name)
            )
        for widget in (wafer_view, wafer_r2, wafer_slope):
            shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), widget)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda: self._clear_wafer_selection(parameter))
        wafer_plot_area.setMinimumWidth(416)
        wafer_metrics_splitter.addWidget(wafer_plot_area)
        wafer_metrics_splitter.setStretchFactor(0, 1)
        wafer_metrics_splitter.setStretchFactor(1, 1)
        wafer_metrics_splitter.setSizes([900, 600])
        wafer_layout.addWidget(wafer_metrics_splitter)
        wafer_detail_layout = QVBoxLayout()
        wafer_detail_layout.setSpacing(12)
        wafer_layout.addLayout(wafer_detail_layout)
        wafer_card.hide()

        card.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        group = {
            "parameter": parameter,
            "card": card,
            "note": note,
            "plots": plots,
            "plot_area": plot_container,
            "plot_scroll": plot_scroll,
            "match_title": match_title,
            "match_formula": match_formula,
            "primary_height": primary_height,
            "primary_width": primary_width,
            "wafer_card": wafer_card,
            "wafer_model": wafer_model,
            "wafer_view": wafer_view,
            "wafer_draw_delegate": draw_delegate,
            "wafer_header": wafer_header,
            "wafer_metrics_splitter": wafer_metrics_splitter,
            "wafer_plot_area": wafer_plot_area,
            "wafer_uncheck_all": uncheck_all,
            "wafer_r2": wafer_r2,
            "wafer_slope": wafer_slope,
            "wafer_detail_layout": wafer_detail_layout,
            "wafer_details": {},
            "trend_card_key": trend_card_key,
        }
        group["statistics"] = statistics
        return group

    def _parameter_plot_layout_changed(self, parameter, stage, variant, area, scroll):
        layouts = normalize_plot_layouts({stage: {parameter: {variant: area.saveState()}}})
        self._plot_layout_states.setdefault(stage, {}).setdefault(parameter, {})[variant] = layouts[stage][parameter][variant]
        area.set_sequence_expanded(self.expand_wafer_ids.isChecked(), self.wafer_width.value())
        scroll.setFixedHeight(area.height() + (scroll.horizontalScrollBar().sizeHint().height() if self.expand_wafer_ids.isChecked() else 0))
        sizes = self.setup_splitter.sizes()
        self._resize_results_for_plot_groups()
        self._restore_setup_splitter_layout(sizes)
        if hasattr(self, "document"):
            self._plot_layout_identity_timer.start()

    def _single_wafer_plot_layout_changed(self, parameter, stage, storage_key, area):
        variant = "wafer_r2|wafer_slope"
        layouts = normalize_plot_layouts({
            stage: {storage_key: {variant: area.saveState()}}
        })
        self._plot_layout_states.setdefault(stage, {}).setdefault(
            storage_key, {}
        )[variant] = layouts[stage][storage_key][variant]
        sizes = self.setup_splitter.sizes()
        self._resize_results_for_plot_groups()
        self._restore_setup_splitter_layout(sizes)
        if hasattr(self, "document"):
            self._plot_layout_identity_timer.start()

    def _match_statistics_layout_changed(self, parameter, state):
        if self.workbook is None:
            return
        stage = self.workbook.result_mode
        variant = "wafer_mean|wafer_sigma|wafer_mean_bias|wafer_sigma_bias"
        layouts = normalize_plot_layouts({
            stage: {parameter: {variant: state}}
        })
        self._plot_layout_states.setdefault(stage, {}).setdefault(
            parameter, {}
        )[variant] = layouts[stage][parameter][variant]
        if hasattr(self, "document"):
            self._plot_layout_identity_timer.start()

    def set_wafer_statistics_plot_type(self, plot_type, *, refresh_identity=True):
        self.match_statistics_page.set_plot_type(plot_type)
        self.wafer_statistics_plot_actions[plot_type].setChecked(True)
        self.wafer_statistics_zoom_action.setEnabled(plot_type == "bar")
        if refresh_identity:
            self.document.refresh_identity()

    def set_wafer_statistics_zoom_bar_y_axis(self, enabled, *, refresh_identity=True):
        self.match_statistics_page.set_zoom_bar_y_axis(enabled)
        self.wafer_statistics_zoom_action.setChecked(enabled)
        if refresh_identity:
            self.document.refresh_identity()

    def _publish_match_statistics_result(self):
        if self.result is None or self.workbook is None:
            return
        mode = self.workbook.result_mode
        variant = "wafer_mean|wafer_sigma|wafer_mean_bias|wafer_sigma_bias"
        layouts = {
            parameter: states[variant]
            for parameter, states in self._plot_layout_states.get(mode, {}).items()
            if variant in states
        }
        self.match_statistics_page.set_result(
            self.result, self._chart_edits, layouts,
        )
        self.match_statistics_page.set_label_options(
            self._plot_label_options["trend"]
        )

    def _can_refresh_parameter_values(self, parameter, group, data):
        """Same ungrouped rows/styles: replace arrays, keeping Qt artists alive."""
        old = group.get("source_data")
        card = self.result.card(parameter)
        if (self.result.group_plan.enabled or old is None or data.empty
                or not old.index.equals(data.index)
                or not np.isfinite(old[["Raw", "Reference"]].to_numpy(float)).all()
                or not np.isfinite(data[["Raw", "Reference"]].to_numpy(float)).all()
                or not np.isfinite([card.slope, card.intercept]).all()):
            return False
        counts = {name: len(plot.listDataItems()) for name, plot in group["plots"].items()}
        return (counts.get("match") == 2 and counts.get("trend") == 2
                and all(counts.get(name, 1) == 1 for name in ("bias", "bias-percent")))

    @staticmethod
    def _copy_bias_data_column(plot):
        QApplication.clipboard().setText(
            plot._bias_data_column.to_csv(index=False, lineterminator="\n")
        )

    def _draw_parameter_group(self, parameter, group, *, refresh="full", data=None):
        """Paint one parameter card.

        ``refresh="axes"`` keeps every plotted row; ``refresh="sequence"`` keeps
        the Match points and repaints only the ordinals that follow the drawn
        Wafer order.
        """
        axes_only = refresh == "axes"
        values_only = refresh == "values"
        sequence_only = refresh == "sequence"
        result = group.get("result", self.result)
        workbook = group.get("workbook", self.workbook)
        grouped = result.group_plan.enabled
        collect = result is self.result and self._trend_collects_wafers()
        if data is None:
            data = (result.group_series(parameter, group.get("group_key", "all"), trend=True,
                                        collect_wafers=collect)
                    if grouped or collect or result.group_plan.state["trend_order"] == "wafers"
                    else result.series(parameter))
        card = result.card(parameter)
        fit_card = group.get("fit_card", card)
        mapping = next(
            (
                candidate
                for candidate in workbook.mappings
                if candidate.name == parameter
            ),
            None,
        )
        reference_all = data["Reference"].to_numpy(float)
        raw_all = data["Raw"].to_numpy(float)
        evaluated_all = data["Evaluated Value"].to_numpy(float)
        card_value_all = data["Card Value"].to_numpy(float)
        bias_all = data["Bias"].to_numpy(float)
        bias_percent_all = data["Bias %"].to_numpy(float)
        indices = extrema_sample_indices(
            reference_all, raw_all, evaluated_all, card_value_all,
            bias_all, bias_percent_all,
            limit=PLOT_LIMIT,
        )
        source_rows = data["Source row"].tolist() if "Source row" in data else result.source_rows
        source = result.group_plan.raw
        die_column = result.die_column
        dies_all = source[die_column].astype(str).to_numpy()[list(source_rows)].tolist() if die_column is not None else ["N/A"] * len(source_rows)
        chart_rows = np.asarray(source_rows, dtype=int)[indices]
        group["annotation_data"] = (indices, dies_all, workbook.match_type)
        row = np.arange(1, len(data) + 1, dtype=float)[indices]
        reference = reference_all[indices]
        raw = raw_all[indices]
        evaluated = evaluated_all[indices]
        card_value = card_value_all[indices]
        bias = bias_all[indices]
        bias_percent = bias_percent_all[indices]
        display_note = ""
        if len(indices) < len(data):
            display_note = f" · display {len(indices):,}/{len(data):,}; calculations use all rows"
        group["note"].setText(
            f"{len(data):,} rows" if not display_note else display_note.removeprefix(" · ")
        )
        plots = group["plots"]
        for name, plot in plots.items():
            plot.point_selection.set_data(
                self._chart_edits,
                ("Match Workbook", self.result_mode.currentText(), parameter,
                 group.get("storage_key", "main"), name),
            )
            plot._combined_scope = "all" if result is self.result else group.get("group_key")
            plot._identity_labels = self._plot_label_options["trend"]
        try:
            measurement_spans = [] if grouped else result.measurement_spans(
                show_pad=self._plot_label_options["trend"]["pad"],
                show_lot=self._plot_label_options["trend"]["lot"],
                collect_wafers=collect)
        except ValueError:
            measurement_spans = []
        if not grouped:
            axis_title = str(die_column) if die_column is not None else ""
            die_ticks = tuple(enumerate(dies_all, 1)) if axis_title else ()
            if die_column is None and len(data) and ("source_raw" in group or not measurement_spans):
                axis_title = "Measurement order"
                die_ticks = tuple((position, str(position)) for position in range(1, len(data) + 1))
            self._set_ungrouped_sequence_axes(plots, axis_title, die_ticks, measurement_spans)

        match_plot = plots["match"]
        valid = np.isfinite(raw) & np.isfinite(reference)
        if not axes_only and not sequence_only:
            fit_text = ""
            if values_only:
                points = match_plot.listDataItems()[0]
                points.setData(raw[valid], reference[valid])
            else:
                points = match_plot.plot(raw[valid], reference[valid], pen=None, symbol="o", symbolSize=5,
                                         symbolBrush=CORRELATION_POINT_COLOR, symbolPen=None,
                                         broadcast_uniform_symbols=True)
            attach_point_hover(points, np.asarray(dies_all, dtype=object)[indices][valid])
            match_plot.set_point_rows(points.scatter, chart_rows[valid])
            if valid.any() and np.isfinite(fit_card.slope) and np.isfinite(fit_card.intercept):
                low, high = float(np.min(raw[valid])), float(np.max(raw[valid]))
                x_line = np.array([low, high])
                y_line = fit_card.slope * x_line + fit_card.intercept
                if values_only:
                    match_plot.listDataItems()[1].setData(x_line, y_line)
                else:
                    match_plot.plot(x_line, y_line, pen=pg.mkPen(CORRELATION_FIT_COLOR, width=2))
                intercept_sign = "+" if fit_card.intercept >= 0 else "-"
                fit_text = (
                    f"y = {fit_card.slope:.6g}x {intercept_sign} "
                    f"{abs(fit_card.intercept):.6g}\nR² = {fit_card.r_squared:.6g}"
                )
            match_plot.set_match_heading(parameter, fit_text)

        group["trend_data"] = (row, reference, raw, card_value)
        group["trend_rows"] = chart_rows
        if sequence_only:
            # Collected Wafer order: the observations are the same, so every
            # Trend and Bias curve keeps its identity while its ordinals move.
            self._draw_collected_trend(parameter, group, row, reference, raw, card_value)
        else:
            self._draw_trend_plot(parameter, group, data=data, reuse=values_only)

        bias_plot = plots.get("bias")
        if bias_plot is not None and (axes_only or values_only):
            for curve in bias_plot.listDataItems():
                curve.setData(row, bias, connect="finite")
        if bias_plot is not None and sequence_only:
            self._reorder_curve(bias_plot, row, bias)
        if bias_plot is not None and not axes_only and not sequence_only and not values_only:
            unit = mapping.effective_unit if mapping is not None else parse_unit(parameter)
            bias_plot.setLabel("left", "Bias" if unit == "1" else f"Bias ({unit})")
            bias_plot.plot(
                row,
                bias,
                antialias=True, broadcast_uniform_symbols=True,
                connect="finite",
                pen=pg.mkPen("#4f8bd6", width=TREND_LINE_WIDTH),
                cache_solid=len(row) >= 10000,
                symbol="o",
                symbolSize=TREND_MARKER_SIZE,
                symbolBrush="#4f8bd6",
                symbolPen=None,
            )
            # Zero is a reference, not an observation to include in auto-range.
            bias_plot.addItem(pg.InfiniteLine(
                pos=0, angle=0,
                pen=pg.mkPen("#8a8f98", width=1, style=Qt.PenStyle.DashLine),
            ), ignoreBounds=True)
            bias_plot.setTitle("Bias")
            self._draw_bias_limit(parameter, group)

        bias_percent_plot = plots.get("bias-percent")
        if bias_percent_plot is not None and (axes_only or values_only):
            for curve in bias_percent_plot.listDataItems():
                curve.setData(row, bias_percent, connect="finite")
        if bias_percent_plot is not None and sequence_only:
            self._reorder_curve(bias_percent_plot, row, bias_percent)
        if bias_percent_plot is not None and not axes_only and not sequence_only and not values_only:
            bias_percent_plot.plot(
                row,
                bias_percent,
                antialias=True, broadcast_uniform_symbols=True,
                connect="finite",
                pen=pg.mkPen("#4f8bd6", width=TREND_LINE_WIDTH),
                cache_solid=len(row) >= 10000,
                symbol="o",
                symbolSize=TREND_MARKER_SIZE,
                symbolBrush="#4f8bd6",
                symbolPen=None,
            )
            bias_percent_plot.addItem(pg.InfiniteLine(
                pos=0, angle=0,
                pen=pg.mkPen("#8a8f98", width=1, style=Qt.PenStyle.DashLine),
            ), ignoreBounds=True)
            bias_percent_plot.setTitle("Bias %")
        for name, metric in (("bias", "Bias"), ("bias-percent", "Bias %")):
            plot = plots.get(name)
            if plot is not None:
                values = data[metric]
                plot._bias_data_column = values.where(np.isfinite(values)).rename(f"{parameter} {metric}")
                plot._copy_data_column_action.setEnabled(bool(len(values)))
                for curve in plot.listDataItems():
                    if curve.xData is not None and len(curve.xData) == len(chart_rows):
                        plot.set_point_rows(curve.scatter, chart_rows)
        header_height = max(_MatchPlotWidget.HEADER_HEIGHT,
                            *(getattr(plot, "_caption_header_height", 0) for plot in plots.values()))
        for primary_plot in plots.values():
            primary_plot.getPlotItem().layout.setRowFixedHeight(
                0, header_height
            )
            primary_plot.getViewBox().updateAutoRange()
        for name in ("trend", "bias", "bias-percent"):
            plot = plots.get(name)
            if plot is not None and len(data):
                plot.set_auto_x_range((.5, len(data) + .5))
                plot.setXRange(.5, len(data) + .5, padding=0)
        if grouped:
            for name in ("bias", "bias-percent"):
                plot = plots.get(name)
                if plot is not None:
                    plot.setXRange(.5, len(data) + .5, padding=0)
                    set_group_axes(plot, result, data, show_wafers=group.get("show_wafers"))
        if axes_only or values_only:
            self._draw_bias_limit(parameter, group)
        if not grouped and not values_only:
            for name in ("trend", "bias", "bias-percent"):
                plot = plots.get(name)
                if plot is None:
                    continue
                old = getattr(plot, "_measurement_boundaries", None)
                if old is not None and old.scene() is not None:
                    plot.removeItem(old)
                plot._measurement_boundaries = plot.add_vertical_boundaries(
                    [start for start, _end, _label in measurement_spans[1:]],
                    pg.mkPen("#929292", width=1, style=Qt.PenStyle.DashLine))
                plot.wafer_boundaries = plot._measurement_boundaries
        self._decorate_sequence_plots(group, data)
        if "wafer_card" in group:
            if (self._defer_main_wafer_metrics
                    or (self.isVisible() and not self.wafer_groups_widget.isVisible() and "wafer_summary" in group)):
                group["wafer_metrics_pending"] = True
            else:
                self._draw_wafer_metrics(parameter, group)
        self._expand_parameter_group(group)

    @staticmethod
    def _set_ungrouped_sequence_axes(plots, title, ticks, spans):
        # Reserve the same footer in every panel so the Match and sequence
        # frames stay aligned while Lot/PAD captions adapt to the zoom.
        font = plots["trend"].font()
        font_height = QFontMetricsF(font).height()
        die_height = 2 * font_height + 12 if title else 0
        lines = max(2, max((caption.count("\n") + 1 for _, _, caption in spans), default=0))
        caption_height = lines * font_height + 12 if spans else 0
        plots["match"].getAxis("bottom").setHeight(die_height + caption_height)
        signature = (title, ticks, tuple(spans), font.key())
        for name in ("trend", "bias", "bias-percent"):
            plot = plots.get(name)
            if plot is None or getattr(plot, "_span_axis_signature", None) == signature:
                continue
            previous = plot.getAxis("bottom")
            bottom = DieSequenceAxis(ticks, font=font)
            bottom.setPen(previous.pen())
            bottom.setTextPen(previous.textPen())
            bottom.enableAutoSIPrefix(False)
            plot.setAxisItems({"bottom": bottom})
            plot.setLabel("bottom", title)
            bottom.setHeight(die_height)
            bottom.refresh()
            caption_axis = getattr(plot, "_wafer_axis", None)
            layout = plot.getPlotItem().layout
            if caption_axis is None:
                caption_axis = SpanLabelAxis(spans, font=font, reserve_lines=lines)
                caption_axis.setTextPen(bottom.textPen())
                caption_axis.setPen(pg.mkPen(QColor(0, 0, 0, 0)))
                layout.addItem(caption_axis, 4, 1)
                caption_axis.linkToView(plot.getViewBox())
                plot._wafer_axis = caption_axis
            else:
                caption_axis.spans = list(spans)
                caption_axis.reserve_lines = lines
                caption_axis.setStyle(tickFont=font)
                caption_axis.setToolTip(" · ".join(label for _, _, label in spans))
            caption_axis.setVisible(bool(spans))
            caption_axis.refresh()
            plot._span_axis_signature = signature

    def _decorate_sequence_plots(self, group, data=None):
        if "annotation_data" not in group:
            return
        indices, dies, reference_name = group["annotation_data"]
        plots = group["plots"]
        trend = plots["trend"]
        card = trend.card_checkbox.isChecked()
        enabled = True
        if enabled and data is None:
            data = group.get("result", self.result).series(group["parameter"])
        raw_label, ref_label = self._source_plot_labels(reference_name)
        series = ({"trend": [(raw_label, data["Card Value" if card else "Raw"].to_numpy(float)),
                             (ref_label, data["Reference"].to_numpy(float))],
                  "bias": [("Bias", data["Bias"].to_numpy(float))],
                  "bias-percent": [("Bias %", data["Bias %"].to_numpy(float))]}
                  if enabled else {name: [] for name in ("trend", "bias", "bias-percent")})
        for name, values in series.items():
            plot = plots.get(name)
            if plot is None:
                continue
            for item in plot.listDataItems():
                if item.opts.get("symbol") is not None and item.xData is not None:
                    labels = dies if len(item.xData) == len(dies) else np.asarray(dies, dtype=object)[indices]
                    attach_point_hover(item, labels)
            set_plot_statistics(plot, values, enabled)

    @staticmethod
    def _reorder_curve(plot, row, values):
        """Move one Bias curve's ordinals; the curve object and fit stay."""
        for curve in plot.listDataItems():
            if isinstance(curve, pg.PlotDataItem) and curve.yData is not None:
                curve.setData(row, values, connect="finite")

    def _draw_collected_trend(self, parameter, group, row, reference, raw, card_value):
        """Reuse the Trend curves while the collected Wafer order moves them."""
        trend_plot = group["plots"]["trend"]
        raw_values = card_value if trend_plot.card_checkbox.isChecked() else raw
        for curve, values in zip(getattr(trend_plot, "_match_trend_curves", ()), (raw_values, reference)):
            curve.setData(row, values)
            trend_plot.set_point_rows(curve.scatter, group["trend_rows"])

    def _draw_bias_limit(self, parameter, group=None):
        group = group if group is not None else self.plot_groups.get(parameter)
        plot = None if group is None else group["plots"].get("bias")
        if plot is None:
            return
        for line in getattr(plot, "_bias_limit_lines", []):
            plot.removeItem(line)
        plot._bias_limit_lines = []
        workbook = group.get("workbook", self.workbook)
        result = group.get("result", self.result)
        mapping = next((m for m in workbook.mappings if m.name == parameter), None)
        if mapping is None or not mapping.show_bias_limit:
            return
        limit = result.bias_limits[parameter]
        for value in (-limit, limit):
            line = pg.InfiniteLine(value, angle=0,
                                   pen=pg.mkPen("#dc2626", width=2, style=Qt.PenStyle.DashLine))
            line.setZValue(8)
            line.setToolTip(f"Bias limit: {value:+g} {mapping.effective_unit}")
            plot.addItem(line)
            plot._bias_limit_lines.append(line)

    def _trend_card_toggled(self, parameter, checked, detail_key=None):
        group = self.plot_groups.get(parameter)
        if group is not None and detail_key is not None:
            group = next((detail for detail in group["wafer_details"].values() if detail["storage_key"] == detail_key), None)
        if group is None:
            return
        self._trend_card_state[group["trend_card_key"]] = bool(checked)
        self._draw_trend_plot(parameter, group)
        self._decorate_sequence_plots(group)
        plot = group["plots"]["trend"]
        space_wafer_plot(plot, getattr(plot, "_wafer_spacing", None))

    def _draw_trend_plot(self, parameter, group, *, data=None, reuse=False):
        """Redraw only Trend so its Card control feels immediate and stable."""
        if "trend_data" not in group:
            return
        trend_plot = group["plots"]["trend"]
        result = group.get("result", self.result)
        workbook = group.get("workbook", self.workbook)
        labels = self._source_plot_labels(workbook.match_type)
        if result.group_plan.enabled:
            mode = "global" if trend_plot.card_checkbox.isChecked() else "raw"
            if data is None:
                data = result.group_series(parameter, group.get("group_key", "all"), trend=True, card_mode=mode)
            else:
                data = data.copy()
                data["Trend value"] = data["Card Value"] if mode == "global" else data["Raw"]
            draw_group_trend(trend_plot, result, parameter, card_mode=mode,
                             group_only=not group.get("show_wafers", False), data=data, labels=labels)
            trend_plot.set_dual_y_axes(self.trend_dual_y_axes_action.isChecked(), parameter, labels)
            return
        curves = tuple(trend_plot.listDataItems())
        row, reference, raw, card_value = group["trend_data"]
        raw_values = card_value if trend_plot.card_checkbox.isChecked() else raw
        if reuse and len(curves) == 2 and tuple(item.name() for item in curves) == labels:
            curves[0].setData(row, raw_values)
            curves[1].setData(row, reference)
        else:
            trend_plot._return_reference_to_primary()
            for item in curves:
                trend_plot.removeItem(item)
            legend = place_legend_above_frame(trend_plot)
            legend.setLabelTextColor("#30343b")
            for name, values, color in zip(labels, (raw_values, reference), ("#5b9bd5", "#ed7d31")):
                curve = trend_plot.plot(row, values, pen=pg.mkPen(color, width=TREND_LINE_WIDTH),
                    cache_solid=True, antialias=True,
                    broadcast_uniform_symbols=True, symbol="o", symbolSize=TREND_MARKER_SIZE,
                    symbolBrush=color, symbolPen=None, name=escape(name))
                curve.opts["name"] = name
        trend_plot._match_trend_curves = tuple(trend_plot.listDataItems())
        for curve in trend_plot.listDataItems():
            trend_plot.set_point_rows(curve.scatter, group["trend_rows"])
        legend = place_legend_above_frame(trend_plot)
        legend.setLabelTextColor("#30343b")
        title = parameter
        trend_plot.set_dual_y_axes(self.trend_dual_y_axes_action.isChecked(), title, labels)
        if hasattr(trend_plot, "set_scope_title"):
            trend_plot.set_scope_title(title)
        else:
            trend_plot.setTitle(title)
        trend_plot.getPlotItem().layout.setRowFixedHeight(
            0, getattr(trend_plot, "_caption_header_height", _MatchPlotWidget.HEADER_HEIGHT)
        )

    def _draw_wafer_metrics(self, parameter, group):
        group["wafer_metrics_pending"] = False
        enabled = True
        try:
            summary = self.result.wafer_summary(parameter, group_order=True)
            measurement_rows = self.result.wafer_measurement_rows(group_order=True)
        except ValueError:
            summary = pd.DataFrame()
            measurement_rows = ()
            enabled = False
        group["wafer_card"].setVisible(enabled)
        previous = group.get("wafer_summary")
        reuse_points = (previous is not None and previous.get("Wafer", pd.Series(dtype=object)).equals(summary.get("Wafer", pd.Series(dtype=object)))
                        and all(len(group[key].listDataItems()) == 2 and key in group.get("wafer_highlights", {})
                                for key in ("wafer_r2", "wafer_slope")))
        metric_points = {key: group[key].listDataItems()[0] for key in ("wafer_r2", "wafer_slope")} if reuse_points else {}
        # One line per wafer: the identity's newline-separated fields (wafer,
        # PAD, Lot, ...) are joined with "/" in classification order so the
        # cell shows the whole label instead of eliding after the first line.
        display = summary.copy()
        display.insert(min(2, len(display.columns)), 'Row', np.arange(1, len(display) + 1))
        group["wafer_summary"] = summary
        selected = self._single_wafer_checks.setdefault(self.workbook.result_mode, {}).setdefault(parameter, [])
        display.insert(0,"Draw",[label in selected for label in summary.get("Wafer", [])])
        if "Wafer" in display.columns:
            display["Wafer"] = [
                str(value).replace("\n", "/") for value in display["Wafer"]
            ]
        group["wafer_model"].set_frame(display)
        group["wafer_uncheck_all"].setEnabled(bool(display["Draw"].any()))
        wafer_view = group.get("wafer_view")
        if wafer_view is not None:
            # Configure the header only once it owns sections: the per-section
            # resize mode dereferences an empty section list (index -1) and
            # crashes inside Qt while the table has no columns yet.
            header = wafer_view.horizontalHeader()
            columns = header.count()
            if columns:
                header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
                for column,name in enumerate(display.columns):
                    if name == 'Wafer':
                        header.setSectionResizeMode(column,QHeaderView.ResizeMode.Interactive)
                    wafer_view.setColumnWidth(column,320 if name=='Wafer' else 164 if name=='Group' else 96 if name=='Draw' else 104)
            if "Draw" in display:
                wafer_view.setItemDelegateForColumn(display.columns.get_loc("Draw"), group["wafer_draw_delegate"])
        # Row numbers, not wafer names: the single-wafer table alongside shows the
        # same index. Dense rows thin the labels out to every nth row number.
        group["wafer_tick_count"] = len(summary)
        group["wafer_tick_levels"] = None
        for key in ("wafer_r2", "wafer_slope"):
            if not reuse_points:
                group[key].clear()
        if not reuse_points:
            group["wafer_highlights"] = {}
        group["wafer_selected_row"] = None
        if summary.empty:
            self._draw_single_wafer_plots(parameter)
            return
        x = np.arange(len(summary), dtype=float)
        self._refresh_wafer_ticks(parameter)
        wafer_r2 = group["wafer_r2"]
        wafer_slope = group["wafer_slope"]
        r_squared = summary["R²"].to_numpy(float)
        slope = summary["Slope"].to_numpy(float)
        valid_r2 = np.isfinite(r_squared)
        valid_slope = np.isfinite(slope)
        if reuse_points:
            metric_points["wafer_r2"].setData(x[valid_r2], r_squared[valid_r2], data=np.flatnonzero(valid_r2))
            metric_points["wafer_slope"].setData(x[valid_slope], slope[valid_slope], data=np.flatnonzero(valid_slope))
        elif valid_r2.any():
            curve = wafer_r2.plot(x[valid_r2], r_squared[valid_r2], pen=None,
                                 symbol="o", symbolSize=8, symbolBrush="#4f8bd6", data=np.flatnonzero(valid_r2))
            curve.sigPointsClicked.connect(lambda _curve, points, _event: self._select_wafer(parameter, int(points[0].data()), toggle=True))
        if valid_slope.any() and not reuse_points:
            curve = wafer_slope.plot(x[valid_slope], slope[valid_slope], pen=None,
                                    symbol="o", symbolSize=8, symbolBrush="#e09f3e", data=np.flatnonzero(valid_slope))
            curve.sigPointsClicked.connect(lambda _curve, points, _event: self._select_wafer(parameter, int(points[0].data()), toggle=True))
        for key, valid in (("wafer_r2", valid_r2), ("wafer_slope", valid_slope)):
            chart = group[key]
            curves = chart.listDataItems()
            if curves and hasattr(self, "_chart_edits"):
                chart.point_selection.set_data(
                    self._chart_edits,
                    ("Wafer metrics", self.result_mode.currentText(), parameter, key),
                )
                chart.set_point_rows(curves[0].scatter, [
                    rows for rows, present in zip(measurement_rows, valid) if present
                ])
        wafer_r2.setTitle("Single-Wafer R²")
        wafer_slope.setTitle("Single-Wafer slope")
        for key in ("wafer_r2", "wafer_slope"):
            if reuse_points:
                group["wafer_highlights"][key].setData([], [])
                continue
            highlight = pg.ScatterPlotItem(size=14, pen=pg.mkPen("#dc2626", width=2), brush=pg.mkBrush(None))
            highlight.setZValue(10)
            # pyqtgraph dispatches clicks to the ring above the data point;
            # clicking that ring is the same as clicking the selected point.
            highlight.sigClicked.connect(lambda *_: self._clear_wafer_selection(parameter))
            group[key].addItem(highlight, ignoreBounds=True)
            group["wafer_highlights"][key] = highlight
        self._draw_single_wafer_plots(parameter)

    def _wafer_selection_changed(self, parameter):
        group = self.plot_groups.get(parameter)
        if group is None:
            return
        rows = group["wafer_view"].selectionModel().selectedRows()
        if rows:
            self._select_wafer(parameter, rows[0].row(), scroll=False)
        else:
            self._clear_wafer_selection(parameter)

    def _clear_wafer_selection(self, parameter):
        group = self.plot_groups.get(parameter)
        if group is None:
            return
        group["wafer_selected_row"] = None
        view = group["wafer_view"]
        with QSignalBlocker(view.selectionModel()):
            view.clearSelection()
            view.setCurrentIndex(QModelIndex())
        for highlight in group.get("wafer_highlights", {}).values():
            highlight.setData([], [])

    def _select_wafer(self, parameter, row, *, toggle=False, scroll=True):
        group = self.plot_groups.get(parameter)
        if group is None or not 0 <= row < len(group.get("wafer_summary", [])):
            return
        if toggle and group.get("wafer_selected_row") == row:
            self._clear_wafer_selection(parameter)
            return
        group["wafer_selected_row"] = row
        view = group["wafer_view"]
        index = group["wafer_model"].index(row, 0)
        if not any(index.row() == row for index in view.selectionModel().selectedRows()):
            view.setCurrentIndex(index)
            view.selectRow(row)
        if scroll:
            # Do not reset horizontal scroll to the Wafer column, hiding Draw.
            view.verticalScrollBar().setValue(view.verticalHeader().sectionPosition(row)
                                              - view.viewport().height() // 2 + view.rowHeight(row) // 2)
        for key, column in (("wafer_r2", "R²"), ("wafer_slope", "Slope")):
            value = group["wafer_summary"].iloc[row][column]
            highlight = group.get("wafer_highlights", {}).get(key)
            if highlight is not None:
                highlight.setData([float(row)] if np.isfinite(value) else [], [value] if np.isfinite(value) else [])

    def _wafer_checked(self, parameter, row, checked):
        group = self.plot_groups[parameter]
        label = group["wafer_summary"].iloc[row]["Wafer"]
        selected = self._single_wafer_checks.setdefault(self.workbook.result_mode, {}).setdefault(parameter, [])
        if checked and label not in selected:
            selected.append(label)
        elif not checked and label in selected:
            selected.remove(label)
        group["wafer_uncheck_all"].setEnabled(bool(selected))
        self._draw_single_wafer_plots(parameter)
        self._resize_results_for_plot_groups()
        self.document.refresh_identity()

    def _uncheck_all_wafers(self, parameter):
        group = self.plot_groups[parameter]
        self._single_wafer_checks[self.workbook.result_mode][parameter] = []
        model = group["wafer_model"]
        column = model.frame.columns.get_loc("Draw")
        model.frame["Draw"] = False
        if model.rowCount():
            model.dataChanged.emit(model.index(0, column), model.index(model.rowCount() - 1, column),
                                   [Qt.ItemDataRole.CheckStateRole])
        group["wafer_uncheck_all"].setEnabled(False)
        self._draw_single_wafer_plots(parameter)
        self._resize_results_for_plot_groups()
        self.document.refresh_identity()

    def _draw_single_wafer_plots(self, parameter):
        group = self.plot_groups[parameter]
        details = group["wafer_details"]
        summary = group["wafer_summary"]
        selected = self._single_wafer_checks[self.workbook.result_mode][parameter]
        labels = list(summary.get("Wafer", []))
        for label in tuple(details):
            if label not in selected or label not in labels or pd.isna(summary.iloc[labels.index(label)]["Slope"]):
                group["wafer_detail_layout"].removeWidget(details[label]["card"])
                removed = details.pop(label)["card"]
                removed.hide()
                removed.deleteLater()
        mapping = next(m for m in self.workbook.mappings if m.name == parameter)
        die_column = self.result.die_column
        signature = (mapping, self.workbook.result_mode, self._selected_bias_views(), die_column)
        for label in selected:
            if label not in labels:
                continue
            row = labels.index(label)
            if pd.isna(summary.iloc[row]["Slope"]):
                continue
            reference, raw = self.result.wafer_frames(row, group_order=True)
            detail = details.get(label)
            if (detail is not None and detail["source_reference"].equals(reference)
                    and detail["source_raw"].equals(raw) and detail["signature"] == signature):
                continue
            reuse_detail = (detail is not None and detail["signature"] == signature
                            and detail["source_reference"].equals(reference)
                            and detail["source_raw"].drop(columns=[mapping.raw_column]).equals(raw.drop(columns=[mapping.raw_column]))
                            and all(np.isfinite(pd.to_numeric(frame[column], errors="coerce")).all()
                                    for frame, column in ((reference, mapping.reference_column),
                                                          (raw, mapping.raw_column),
                                                          (detail["source_raw"], mapping.raw_column)))
                            and all(len(detail["plots"][name].listDataItems()) == count
                                    for name, count in (("match", 2), ("trend", 2)))
                            and np.isfinite([summary.iloc[row]["Slope"], summary.iloc[row]["Intercept"]]).all())
            if reuse_detail:
                book = MatchWorkbook(reference, raw, [mapping], match_type=self.workbook.match_type,
                                     result_mode=self.workbook.result_mode, bias_views=self.workbook.bias_views,
                                     bias_mode=self.workbook.bias_mode, bias_limit=self.workbook.bias_limit)
                detail.update(workbook=book, result=book.analyze(metadata_from=detail["result"]),
                              source_reference=reference, source_raw=raw)
                detail["result"].selected_die_column = die_column
                self._draw_parameter_group(parameter, detail, refresh="values")
                continue
            if detail is not None:
                group["wafer_detail_layout"].removeWidget(detail["card"])
                detail["card"].hide()
                detail["card"].deleteLater()
            storage_key = "single-wafer:" + json.dumps([parameter, label], ensure_ascii=False)
            detail = self._create_plot_group(parameter, storage_key)
            detail["card"].findChild(_ParameterDragHandle).setText("⋮⋮  " + parameter + " · " + label.replace("\n", " / "))
            detail["workbook"] = MatchWorkbook(reference, raw, [mapping], match_type=self.workbook.match_type,
                                              result_mode=self.workbook.result_mode, bias_views=self.workbook.bias_views,
                                              bias_mode=self.workbook.bias_mode, bias_limit=self.workbook.bias_limit)
            detail["result"] = detail["workbook"].analyze()
            detail["result"].selected_die_column = die_column
            detail.update(source_reference=reference, source_raw=raw, signature=signature)
            details[label] = detail
            self._draw_parameter_group(parameter, detail)
            detail["card"].setFixedHeight(54 + detail["plot_scroll"].height())
        for label in selected:
            if label in details:
                group["wafer_detail_layout"].removeWidget(details[label]["card"])
                group["wafer_detail_layout"].addWidget(details[label]["card"])
                details[label]["card"].show()

    def _refresh_wafer_ticks(self, parameter, _view_box=None):
        """Redraw the row-number ticks of one single-wafer card, if it has data."""
        group = self.plot_groups.get(parameter)
        if group is None:
            return
        count = int(group.get("wafer_tick_count") or 0)
        if count <= 0:
            return
        levels = self._wafer_row_tick_levels(group, count)
        if levels == group.get("wafer_tick_levels"):
            return
        group["wafer_tick_levels"] = levels
        for key in ("wafer_r2", "wafer_slope"):
            group[key].getAxis("bottom").setTicks([levels])

    @staticmethod
    def _wafer_row_tick_levels(group, count):
        """Show every nth row number so neighbouring labels cannot overlap."""
        plot = group["wafer_r2"]
        metrics = QFontMetrics(plot.font())
        widest = max(
            metrics.horizontalAdvance("1"),
            metrics.horizontalAdvance(str(count)),
        )
        spacing = max(28.0, float(widest) + 12.0)
        width = float(plot.getPlotItem().getViewBox().width())
        if width < 120.0:  # Not laid out yet; refine once the card is shown.
            width = 480.0
        room = max(1, int(width // spacing))
        step = max(1, (count + room - 1) // room)
        return [(float(index), str(index + 1)) for index in range(0, count, step)]

    def _resize_results_for_plot_groups(self):
        total = 64
        wafer_total = 64
        # Older fixed-width layouts could leave this splitter wider than its
        # viewport after a re-run. Clear that constraint every time results
        # are rebuilt so four plots fit the visible workbook.
        self.setup_splitter.setMinimumWidth(0)
        for group in self.plot_groups.values():
            card_height = 54 + group["plot_scroll"].height()
            group["card"].setFixedHeight(card_height)
            total += card_height + self.plot_groups_layout.spacing()
            if not group["wafer_card"].isHidden():
                for detail in group["wafer_details"].values():
                    detail["card"].setFixedHeight(54 + detail["plot_scroll"].height())
                # Derive height from the live sections, not a cached hint for
                # the formerly expanded card while deleted docks await Qt.
                layout = group["wafer_card"].layout()
                margins = layout.contentsMargins()
                wafer_height = (margins.top() + margins.bottom()
                                + group["wafer_header"].sizeHint().height() + layout.spacing()
                                + group["wafer_metrics_splitter"].sizeHint().height())
                details = group["wafer_details"]
                if details:
                    wafer_height += (layout.spacing() + sum(d["card"].height() for d in details.values())
                                     + group["wafer_detail_layout"].spacing() * (len(details) - 1))
                layout.invalidate()
                group["wafer_card"].setFixedHeight(wafer_height)
                wafer_total += wafer_height + self.wafer_groups_layout.spacing()
        result_height = max(total, wafer_total)
        self.results_panel.setMinimumHeight(max(520, result_height))
        upper_height = sum(self.setup_splitter.sizes()[:2])
        self.setup_splitter.setMinimumHeight(max(
            1120, max(650, upper_height + 2 * self.setup_splitter.handleWidth())
            + self.results_panel.minimumHeight()
        ))

    def _restore_setup_splitter_layout(self, sizes):
        """Keep the two user-positioned upper boundaries while results expand."""
        if sip.isdeleted(self.setup_splitter):
            return
        if len(sizes) != self.setup_splitter.count() or len(sizes) != 3:
            return
        current_total = sum(self.setup_splitter.sizes())
        if current_total <= 0:
            return
        first, second, third = (max(0, int(size)) for size in sizes)
        available_for_results = current_total - first - second
        third = max(third, self.results_panel.minimumHeight(), available_for_results)
        self.setup_splitter.setSizes([first, second, third])
        self.setup_splitter.moveSplitter(first, 1)
        second_handle = first + self.setup_splitter.handleWidth() + second
        self.setup_splitter.moveSplitter(second_handle, 2)

    def _restore_setup_view_state(self, sizes, scroll_value):
        self._restore_setup_splitter_layout(sizes)
        self._restore_setup_scroll(scroll_value)

    def _restore_setup_scroll(self, value):
        """A queued restore must not access a view destroyed after closing."""
        if not sip.isdeleted(self.setup_scroll):
            self.setup_scroll.verticalScrollBar().setValue(value)

    def excel_export_snapshot(self, *, image_dpi=None):
        """Capture both stages and open child inputs on the GUI thread."""
        if self.result is None:
            self.run_analysis()
        elif not self._analysis_current:
            self.run_analysis(apply_groups=False)
        else:
            self.workbook = self.current_workbook()
        self.finish_linked_updates()
        from copy import copy
        stages = []
        extra_frames = []
        # Capture both stages without switching the UI or accepting drafts.
        for mode in ("preview", "final"):
            raw = self.raw_frame if mode == "preview" else self.final_match_frame
            if raw.empty:
                if getattr(self.workbook, f"{mode}_raw") is not None:
                    from .excel_export import stage_suffix
                    extra_frames.append((f"FullMap{stage_suffix(mode)}", self.workbook.stage_frame(mode)))
                continue
            book = copy(self.workbook)
            book.result_mode = mode
            result = book.analyze()
            result.selected_die_column = self._wafer_panel_states[mode].get("die_column")
            extra = []
            if (getattr(book, f"{mode}_map") is not None
                    or getattr(book, f"{mode}_raw") is not None):
                extra.append(("FullMap", book.stage_frame(mode)))
            stages.append((book, result, raw.copy(deep=True), extra))
        from .analysis_export import capture_window, capture_saved_window
        reports = []
        for child in tuple(self._stage_windows):
            scope = str(getattr(child, "_managed_scope", "Analysis"))
            name = window_metadata(scope, self._workspace_states.get(scope, {}))["name"]
            map_child = child.workspace_type == "wafer_map"
            parameters = [mapping.name for mapping in self.workbook.mappings]
            report = capture_window(child, image_dpi=image_dpi)
            if map_child:
                report.update(scope=scope, fullmap_parameters=parameters,
                              include_fullmap_trends=self.workbook.match_type == 'TEM',
                              plot_labels=dict(self._plot_label_options["trend"]))
            reports.append((f"{name} ", report))
        open_scopes = {str(getattr(child, '_managed_scope', '')) for child in self._stage_windows}
        saved_scopes = {scope for scope, state in self._workspace_states.items()
                        if scope.split('.')[0] in {'map', 'dynamic'} and not state.get('deleted')}
        for kind in ('map', 'dynamic'):
            for stage in ('preview', 'final'):
                if getattr(self, f'{stage}_{kind}_frame') is not None:
                    saved_scopes.add(f'{kind}.{stage}')
        parameters = [mapping.name for mapping in self.workbook.mappings]
        for scope in sorted(saved_scopes - open_scopes):
            kind, stage = scope_parts(scope)
            saved = self._workspace_states.get(scope, {})
            if saved.get('deleted'):
                continue
            frame = self._workspace_frames.get(f'{scope}.input_data')
            if frame is None and scope == f'{kind}.{stage}':
                frame = getattr(self, f'{stage}_{kind}_frame')
            if frame is None and kind == 'map':
                frame = self.workbook.stage_frame(stage, apply_card=False, apply_selection=False)
            if frame is None or frame.empty:
                continue
            selections = self._map_selection_states if kind == 'map' else self._dynamic_selection_states
            source_book = copy(self.workbook)
            source_book.result_mode = stage
            report = capture_saved_window(kind, frame, scope=scope, saved=saved,
                                          selection=selections.get(stage), workbook=source_book,
                                          parameters=parameters, image_dpi=image_dpi)
            if kind == 'map':
                report.update(scope=scope, fullmap_parameters=parameters,
                              include_fullmap_trends=self.workbook.match_type == 'TEM',
                              plot_labels=dict(self._plot_label_options['trend']))
            name = window_metadata(scope, saved)['name']
            reports.append((f'{name} ', report))
        return {"reference": self.reference_model.document_frame().copy(deep=True), "stages": stages,
                "reports": reports, "extra_frames": extra_frames, "plot_labels": dict(self._plot_label_options["trend"]),
                "wafer_statistics_options": {"plot_type": self.match_statistics_page.plot_type,
                                             "zoom_bar_y_axis": self.match_statistics_page.zoom_bar_y_axis,
                                             "raw_legend": self._raw_legend},
                "fullmap_parameters": [mapping.name for mapping in self.workbook.mappings]}

    def export_excel(self, path, *, native=True, images=None):
        """Export a human-readable workbook with native, cell-bound Excel charts."""
        target = Path(path).with_suffix(".xlsx")
        write_workbook(target, native=native, images=images, **self.excel_export_snapshot())
        self.result_status.setText(f"Exported {target.name}")
        return target

    def export_excel_dialog(self):
        try:
            from .export_job import default_export_path, start_export
            fallback = Path.home() / f"matching-{self.workbook.result_mode if self.workbook else 'result'}.xlsx"
            default = default_export_path(self, str(fallback))
            path = file_dialogs.choose_save_file(self, "Export Excel", default, "Excel Workbook (*.xlsx)", suffix=".xlsx")
            if path:
                start_export(self, path, self.excel_export_snapshot, matching=True)
        except Exception as error:
            QMessageBox.warning(self, "Cannot export Excel", str(error))

    def save_plot_images(self, folder):
        """Compatibility entry point for the Matplotlib export route."""
        return self.export_matplotlib(folder)

    def save_images_dialog(self):
        try:
            from .export_job import default_export_path, start_export
            default = default_export_path(self, 'matching-matplotlib.xlsx')
            path = file_dialogs.choose_save_file(self, "Export Matplotlib", default, "Excel Workbook (*.xlsx)", suffix=".xlsx")
            if path:
                start_export(self, path, self.excel_export_snapshot, matching=True, native=False)
        except Exception as error:
            QMessageBox.warning(self, "Cannot export Matplotlib", str(error))

    def export_matplotlib(self, path):
        """Export one Excel file containing data and embedded Matplotlib pictures."""
        target = Path(path)
        if target.suffix.lower() != ".xlsx":  # Preserve existing folder callers.
            target.mkdir(parents=True, exist_ok=True)
            target = target / "matching-matplotlib.xlsx"
        saved = self.export_excel(target, native=False)
        self.result_status.setText(f"Exported Matplotlib: {saved.name}")
        return saved

    @recovery_decision
    def save_workbook(self, path, *, capture_children=True, child=None, filename_fields=None):
        commit_editors(self)
        if self._auto_run_pending:
            # Save the result of edits made before Save, even when their
            # automatic analysis is still queued by the typing debounce.
            self._raw_keyboard_timer.stop()
            self._run_paste_analysis()
        self.finish_linked_updates()
        previous = self._accepted_workspace_state()
        children = tuple(self._stage_windows) if capture_children else (() if child is None else (child,))
        baselines = {}
        try:
            if capture_children:
                for scope, recovered in self._recovered_children.items():
                    draft = recovered["draft"]
                    follow_source = bool(recovered.get("follow_source"))
                    if follow_source:
                        kind, stage = scope_parts(scope)
                        if kind in ("map", "dynamic") and scope == f"{kind}.{stage}":
                            setattr(self, f"{stage}_{kind}_frame", None)
                        for name in tuple(self._workspace_frames):
                            if name.startswith(scope + "."):
                                del self._workspace_frames[name]
                    ui = local_ui(draft.states["ui"]) if draft.workspace_type == "correlation_trend" else deepcopy(draft.states["ui"])
                    self._workspace_states[scope] = {"ui": ui,
                                                     "window": dict(window_metadata(scope, self._workspace_states.get(scope, {}))),
                                                     "analysis_states": {key: deepcopy(value) for key, value in draft.states.items() if key != "ui"},
                                                     "workspace_type": draft.workspace_type, "data_override": not follow_source}
                    for name, frame in draft.frames.items():
                        if not follow_source or draft.workspace_type == "dynamic":
                            self._workspace_frames[f"{scope}.{name}"] = frame.copy(deep=True)
            for workspace in children:
                if hasattr(workspace, "document"):
                    commit_editors(workspace)
                    prepare_grr = getattr(workspace, "prepare_grr_save", None)
                    if prepare_grr is not None:
                        prepare_grr()
                    baselines[workspace] = workspace.workspace_snapshot()
                try:
                    self._capture_managed_stage_workspace(workspace)
                except RuntimeError as error:
                    if not self._deleted_qt_object(error):
                        raise
                    self._forget_stage_workspace(workspace)
            target = self.document.choose_target(path)
            if target is None:
                return None
            spectra_children = tuple(self._spectra_windows.items())
            snapshot = self.workspace_snapshot()
            if filename_fields is not None:
                snapshot.states["match_ui"]["filename_fields"] = dict(filename_fields)
            candidate = self._accepted_workspace_state()
        finally:
            # Candidate construction must not accept anything before durable IO.
            self._restore_accepted_workspace_state(previous)
        expected = self.document.revision if target == self.document.path else self.document.selected_target_revision
        from .workspace_document import document_io, large_spectra_payload
        saved = (document_io(self, lambda: save_workspace(target, snapshot, expected_revision=expected), "Saving Workbook…")
                 if large_spectra_payload(snapshot, target) else save_workspace(target, snapshot, expected_revision=expected))
        self.document.last_warning = "; ".join(snapshot.warnings)
        self._restore_accepted_workspace_state(candidate)
        if filename_fields is not None:
            self._filename_fields = dict(filename_fields)
        self.workbook_path = Path(saved).resolve()
        self.document.path = self.workbook_path
        self.document.revision = snapshot.revision
        self.document.untrusted_recovery = False
        if capture_children:
            self._recovered_children.clear()
        # Everything below is auxiliary to an already committed file.
        try:
            self._set_saved_grr_report(None)
            self.document.mark_clean(snapshot)
            # The background write can process close/open events. Only update
            # the live instances whose data was included in this snapshot.
            for scope, spectra in spectra_children:
                if self._spectra_windows.get(scope) is not spectra or sip.isdeleted(spectra):
                    continue
                if spectra.document.path is None:
                    spectra.document.mark_clean(WorkspaceSnapshot(
                        "spectra_viewer", {"spectra": snapshot.frames[f"{scope}.spectra"]},
                        {"ui": snapshot.states[scope]["ui"]},
                    ))
                else:
                    spectra.document.refresh_identity()
            for workspace, baseline in baselines.items():
                if workspace not in self._stage_windows:
                    continue
                workspace.document.mark_clean(baseline)
                workspace._use_workbook_data = False
                scope = getattr(workspace, "_managed_scope", "")
                workspace._independent_data = bool(self._workspace_states.get(scope, {}).get("data_override"))
            self.workbook = None if snapshot.states["match"]["draft"] else MatchWorkbook.from_snapshot(snapshot)
            self.reveal_wkb_action.setEnabled(True)
            for workspace in children:
                if workspace not in self._stage_windows:
                    continue
                model = getattr(workspace, "model", None)
                if model is not None and hasattr(model, "undo"):
                    model.undo.setClean()
            for workspace in self._stage_windows:
                if hasattr(workspace, "document"):
                    workspace.document.refresh_identity()
            # The Workbook title includes child drafts. Refresh after the
            # saved children have accepted their baselines.
            self.document.refresh_identity()
            unsaved = self.isWindowModified()
            if unsaved:
                self.document.write_recovery()
            else:
                self.document.remove_recovery()
            grr_scope, grr_inputs = dynamic_grr.match_inputs(snapshot)
            if grr_inputs and grr_inputs.get("parameters"):
                try:
                    grr_warning = document_io(
                        self, lambda: dynamic_grr.save_match_report(Path(saved), snapshot.revision, grr_inputs),
                        "Saving GRR Excel report…",
                    )
                except Exception as error:
                    grr_warning = f"GRR report was not saved: {error}"
                    LOGGER.warning(grr_warning)
                    if isinstance(error, dynamic_grr.GrrReportWriteError):
                        QMessageBox.warning(
                            self, "Could not update GRR Excel",
                            f"The Match Workbook was saved. The GRR Excel report could not be updated.\n\n"
                            f"{error.path}\n\nIf this file is open in Excel, close it and save the Match Workbook again.",
                        )
                else:
                    if self.document.path == saved and self.document.revision == snapshot.revision:
                        self._set_saved_grr_report(dynamic_grr.match_report_path(saved), grr_scope)
                if grr_warning:
                    self.document.last_warning = "; ".join(filter(None, (self.document.last_warning, grr_warning)))
            warning = f" · Warning: {self.document.last_warning}" if self.document.last_warning else ""
            pending = " · Unsaved changes remain" if unsaved else ""
            self._set_status("")
            self.statusBar().showMessage(f"Saved {saved.name}{pending}{warning}", 8000)
            LOGGER.info("WKB saved: %s", saved)
        except Exception as error:
            self.document.last_warning = str(error)
            LOGGER.warning("Workbook saved; auxiliary update failed: %s", error)
            self.statusBar().showMessage(f"Workbook saved; auxiliary update failed: {error}", 8000)
        return saved

    def _refresh_recent_wkb_menu(self):
        from .workspace_store import workspace_kind
        self.open_recent_menu.clear()
        if not self._recent_wkb_paths:
            empty_action = self.open_recent_menu.addAction("No Recent WKB")
            empty_action.setEnabled(False)
            return
        for index, path in enumerate(self._recent_wkb_paths, start=1):
            if Path(path).is_file():
                try:
                    if workspace_kind(path) != "match_workbook":
                        continue
                except (OSError, ValueError):
                    continue
            action = self.open_recent_menu.addAction(f"{index}. {Path(path).name}")
            action.setToolTip(str(path))
            action.triggered.connect(
                lambda _checked=False, recent_path=Path(path):
                self._open_recent_wkb(recent_path)
            )

    def _remember_recent_wkb(self, path):
        path = Path(path).resolve()
        fallback = [path] + [
            Path(item).resolve()
            for item in self._recent_wkb_paths
            if Path(item).resolve() != path
        ]
        try:
            self._recent_wkb_paths = list(remember_recent_wkb(path))
        except Exception as error:
            self._recent_wkb_paths = fallback[:MAX_RECENT_WKBS]
            LOGGER.warning("Recent WKB list could not be saved: %s", error)
        self._refresh_recent_wkb_menu()

    def _forget_recent_wkb(self, path):
        path = Path(path).resolve()
        fallback = [
            Path(item).resolve()
            for item in self._recent_wkb_paths
            if Path(item).resolve() != path
        ]
        try:
            self._recent_wkb_paths = list(forget_recent_wkb(path))
        except OSError as error:
            self._recent_wkb_paths = fallback
            LOGGER.warning("Recent WKB list could not be updated: %s", error)
        self._refresh_recent_wkb_menu()

    def _open_recent_wkb(self, path):
        path = Path(path).resolve()
        if not path.is_file():
            self._forget_recent_wkb(path)
            QMessageBox.warning(
                self,
                "Recent WKB not found",
                f"This workbook is no longer available:\n\n{path}",
            )
            return
        try:
            workbook = self.start_workbook(path=path)
            return workbook
        except Exception as error:
            LOGGER.exception("Cannot open recent WKB")
            QMessageBox.warning(self, "Cannot open WKB", str(error))

    def reveal_wkb_in_folder(self):
        path = self.workbook_path
        if path is None:
            return
        try:
            reveal_path_in_folder(path)
        except FileNotFoundError:
            self.reveal_wkb_action.setEnabled(False)
            self._forget_recent_wkb(path)
            QMessageBox.warning(
                self,
                "WKB not found",
                f"This workbook is no longer available:\n\n{path}",
            )
        except OSError as error:
            LOGGER.exception("Cannot reveal WKB")
            QMessageBox.warning(self, "Cannot reveal WKB", str(error))

    def save_wkb(self):
        if (self.workbook_path is None or self.workbook_path.suffix.lower() != EXTENSIONS[self.workspace_type]
                or self.document.untrusted_recovery or not writable_path(self.workbook_path)):
            return self.save_wkb_dialog()
        try:
            saved = self.save_workbook(self.workbook_path)
            if saved is not None:
                self._remember_recent_wkb(saved)
            return saved
        except Exception as error:
            LOGGER.exception("Cannot save WKB")
            QMessageBox.warning(self, "Cannot save WKB", str(error))

    def save_wkb_dialog(self, *, capture_children=True, child=None):
        try:
            naming = _match_save_filename(self)
            if naming is None:
                return None
            filename, fields = naming
            directory = self.workbook_path.parent if self.workbook_path is not None else Path.home()
            default = str(directory / filename)
            path = file_dialogs.choose_save_file(
                self,
                "Save Matching Workbook As",
                default,
                "Matching Workbook (*.mwkb)",
                suffix=".mwkb",
            )
            if path:
                saved = self.save_workbook(path, capture_children=capture_children, child=child, filename_fields=fields)
                if saved is not None:
                    self._remember_recent_wkb(saved)
                return saved
        except Exception as error:
            LOGGER.exception("Cannot save WKB")
            QMessageBox.warning(self, "Cannot save WKB", str(error))

    @recovery_decision
    def load_workbook(self, path, *, analysis_settings=None, snapshot=None):
        from .workspace_document import document_io, large_spectra_payload
        if snapshot is None:
            snapshot = (document_io(self, lambda: load_workspace(path, expected_type=self.workspace_type, defer_spectra=True), "Opening Workbook…")
                        if large_spectra_payload(path=path) else load_workspace(path, expected_type=self.workspace_type, defer_spectra=True))
        if snapshot.workspace_type != self.workspace_type:
            raise ValueError('This WKB is not a Match Workbook.')
        group_state(snapshot.states["match"].get("grouping_state"))
        normalize_plot_layouts(snapshot.states.get("match_ui", {}).get("plot_layouts"))
        _metric_highlighting_limits(snapshot.states.get("match_ui", {}).get("metric_highlighting"))
        if analysis_settings is not None:
            analysis_settings = normalized_analysis_settings(analysis_settings)
        if not snapshot.states.get("match", {}).get("draft"):
            MatchWorkbook.from_snapshot(snapshot)
        if not self.document.confirm_close():
            return None
        if (snapshot.source_stamp != file_stamp(path) if snapshot.source_stamp is not None
                else snapshot.revision != file_revision(path)):
            snapshot = document_io(self,lambda: load_workspace(path, expected_type=self.workspace_type, defer_spectra=True),'Opening latest Workbook…')
            group_state(snapshot.states["match"].get("grouping_state"))
            normalize_plot_layouts(snapshot.states.get("match_ui", {}).get("plot_layouts"))
            _metric_highlighting_limits(snapshot.states.get("match_ui", {}).get("metric_highlighting"))
            if not snapshot.states.get("match", {}).get("draft"):
                MatchWorkbook.from_snapshot(snapshot)
        if self._spectra_windows:
            from .spectra_workbook import close_children
            close_children(self)
        self._close_stage_workspaces(tuple(self._stage_windows))
        self._saved_grr_report = None
        if "recovery" in snapshot.states:
            self.document.recover(path, snapshot)
            return self.workbook or snapshot
        self.workbook_path = Path(path).resolve()
        self._auto_run_enabled = False
        self._auto_run_pending = False
        self.result = None
        self._result_cache.clear()
        self.workbook = None
        # Use the file's original choices as the accepted basis, even when
        # launch choices differ. Only the effective choices are drawn.
        changed_settings = (analysis_settings is not None and analysis_settings !=
                            normalized_analysis_settings(snapshot.states["match"], allow_empty_bias=True))
        baseline = self.restore_workspace(snapshot, analysis_settings=analysis_settings if changed_settings else None)
        self.document.path = self.workbook_path
        self.document.revision = snapshot.revision
        self.document.untrusted_recovery = False
        self.document.mark_clean(baseline if changed_settings else None)
        grr_scope, grr_inputs = dynamic_grr.match_inputs(snapshot)
        if grr_inputs and grr_inputs.get("parameters"):
            self._set_saved_grr_report(dynamic_grr.existing_match_report(self.workbook_path), grr_scope)
        self._remember_recent_wkb(path)
        return self.workbook or snapshot

    def _restore_analyzed_workbook(self, workbook, path, *, analysis_settings=None, mapping_choices=None):
        self.workbook_path = Path(path).resolve()
        self.reveal_wkb_action.setEnabled(True)
        self._map_selection_states = {
            stage: workbook.workspace_selections["map"][stage]
            for stage in ("preview", "final")
        }
        self._dynamic_selection_states = {
            stage: workbook.workspace_selections["dynamic"][stage]
            for stage in ("preview", "final")
        }
        self._correlation_selection_states = {
            stage: workbook.correlation_selections[stage]
            for stage in ("preview", "final")
        }
        self.second_axis_ratio = workbook.trend_axis_settings["ratio"]
        self._default_bias_limit = workbook.bias_limit
        self.trend_axis_mode = workbook.trend_axis_settings["mode"]
        self.second_axis_spin.blockSignals(True)
        self.second_axis_spin.setValue(self.second_axis_ratio)
        self.second_axis_spin.blockSignals(False)
        self._refresh_axis_mode_menu()
        self.reference_frame = workbook.reference
        self.raw_frame = workbook.raw
        self.final_match_frame = (
            pd.DataFrame()
            if workbook.final_match_raw is None
            else workbook.final_match_raw
        )
        if (
            self.final_match_frame.empty
            and workbook.result_mode == "final"
        ):
            # Schema 1/2 workbooks used the same Raw Data for both modes.
            # Copy it once into the new independent Final input on migration.
            self.final_match_frame = workbook.raw.copy()
        self.preview_frame = (
            pd.DataFrame() if workbook.preview_raw is None else workbook.preview_raw
        )
        self.final_frame = (
            pd.DataFrame() if workbook.final_raw is None else workbook.final_raw
        )
        self.preview_map_frame = (
            None if workbook.preview_map is None else workbook.preview_map.copy()
        )
        self.final_map_frame = (
            None if workbook.final_map is None else workbook.final_map.copy()
        )
        self.preview_dynamic_frame = (
            None
            if workbook.preview_dynamic is None
            else workbook.preview_dynamic.copy()
        )
        self.final_dynamic_frame = (
            None
            if workbook.final_dynamic is None
            else workbook.final_dynamic.copy()
        )
        self._load_input_sheet(self.reference_model, self.reference_frame)
        self._load_input_sheet(self.raw_model, self.raw_frame)
        self._load_input_sheet(self.final_raw_model, self.final_match_frame)
        self._restore_input_locks(workbook.workspace_states.get("match_ui", {}))
        self.group_controls.restore(workbook.grouping_state, workbook.test_flags)
        self._refresh_group_projection()
        self._input_sheet_errors = {
            "reference": "", "raw": "", "final_raw": "",
        }
        self.preview_model.set_frame(self.preview_frame)
        self.final_model.set_frame(self.final_frame)
        self.reference_source.setText(self._source_text(Path(path).name, self.reference_frame))
        self._raw_sources = {
            "preview": self._source_text(Path(path).name, self.raw_frame),
            "final": (
                "No data"
                if self.final_match_frame.empty
                else self._source_text(Path(path).name, self.final_match_frame)
            ),
        }
        self.match_type.setCurrentText(workbook.match_type)
        self.result_mode.setCurrentText(workbook.result_mode.title())
        self._show_raw_mode(workbook.result_mode)
        self.absolute_bias.blockSignals(True)
        self.percent_bias.blockSignals(True)
        self._primary_bias_mode = workbook.bias_mode
        self.absolute_bias.setChecked("absolute" in workbook.bias_views)
        self.percent_bias.setChecked("percent" in workbook.bias_views)
        self.absolute_bias.blockSignals(False)
        self.percent_bias.blockSignals(False)
        self.absolute_bias_action.setChecked(self.absolute_bias.isChecked())
        self.percent_bias_action.setChecked(self.percent_bias.isChecked())
        self._populate_mappings(workbook.mappings if mapping_choices is None else mapping_choices)
        self._parameter_order = list(workbook.parameter_order)
        self._update_state()
        baseline = None
        if analysis_settings is not None:
            baseline = self.workspace_snapshot()
            baseline.states["match"]["draft"] = False
            self.apply_analysis_settings(analysis_settings, refresh=False)
        if analysis_settings is not None and not self.analyze_button.isEnabled():
            self._analysis_current = False
            self._clear_plot_groups()
            self.summary_model.set_frame(pd.DataFrame())
            self.result_status.setText("Workbook opened · Complete the selected stage's inputs, then Run analysis")
            if workbook.setup_splitter_sizes is not None:
                self._restore_setup_splitter_layout(workbook.setup_splitter_sizes)
            return baseline
        self.workbook = self.current_workbook()
        self.result = self._analyze_workbook(self.workbook)
        self._analysis_current = True
        self._auto_run_enabled = True
        self._result_descriptor = (
            f"{self.workbook.match_type} · {self.workbook.result_mode.title()} · "
            f"{len(self.result.parameter_names)} parameters"
        )
        self.result_status.setText(self._result_descriptor)
        self.summary_model.set_frame(self.result.summary)
        self._show_mapping_results()
        self._draw_all_parameters()
        self.group_plot_page.set_result(self.result)
        self._publish_match_statistics_result()
        if workbook.setup_splitter_sizes is not None:
            self._restore_setup_splitter_layout(workbook.setup_splitter_sizes)
            QTimer.singleShot(
                0,
                lambda sizes=workbook.setup_splitter_sizes:
                    self._restore_setup_splitter_layout(sizes),
            )
        QTimer.singleShot(0, lambda: self._restore_setup_scroll(0))
        LOGGER.info("WKB opened: %s", Path(path).resolve())
        self._update_state()
        return baseline

    def open_wkb_dialog(self):
        try:
            path, _ = QFileDialog.getOpenFileName(self, "Open Matching Workbook", "",
                                                  MATCH_FILTER)
            if path:
                self.start_workbook(path=path)
        except Exception as error:
            LOGGER.exception("Cannot open WKB")
            QMessageBox.warning(self, "Cannot open WKB", str(error))

    def start_workbook(self, *, path=None, new=False):
        """Open a workbook as saved; only a new workbook asks for its settings."""
        if path is not None:
            return self.load_workbook(path)
        from .workbook_startup import WorkbookStartupDialog
        dialog = WorkbookStartupDialog(self, new=new)
        try:
            if dialog.exec() != dialog.DialogCode.Accepted:
                return None
            if dialog.path is not None:
                return self.load_workbook(dialog.path, snapshot=dialog.snapshot)
            settings = dialog.settings()
            if not self.document.confirm_close():
                return None
            self._auto_run_enabled = False
            self._auto_run_pending = False
            self.workbook_path = None
            self._saved_grr_report = None
            self.document.path = None
            self.document.revision = None
            self.document.untrusted_recovery = False
            self.reveal_wkb_action.setEnabled(False)
            snapshot = WorkspaceSnapshot("match_workbook", {
                "reference": pd.DataFrame(), "raw": pd.DataFrame(),
            }, {"match": {**settings, "draft": True, "grouping_state": por_group_defaults()}, "match_ui": {}})
            self.restore_workspace(snapshot)
            self.document.mark_clean()
            return snapshot
        finally:
            dialog.deleteLater()


def _match_save_filename(parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Name Match Workbook")
    dialog.setObjectName("workbookNameDialog")
    dialog.setMinimumWidth(460)
    form = QFormLayout(dialog)
    form.setContentsMargins(20, 20, 20, 20)
    form.setVerticalSpacing(10)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    fields = []
    defaults = parent._filename_fields or _legacy_workbook_name_fields(parent.workbook_path)
    # Keep the Project key for existing workbooks and saved filenames.
    for key in WORKBOOK_NAME_FIELDS:
        field = QLineEdit(defaults.get(key, ""), dialog)
        field.setObjectName(key)
        form.addRow("Product" if key == "Project" else key, field)
        fields.append(field)

    now = QDateTime.currentDateTime()
    date_input = QDateEdit(now.date(), dialog, objectName="workbookDateInput")
    configure_date_calendar(date_input)
    time_input = QTimeEdit(now.time(), dialog, objectName="workbookTimeInput")
    time_input.setDisplayFormat("HH:mm")
    date_enabled = QCheckBox("Date", objectName="workbookDateEnabled")
    date_enabled.setChecked(True)
    date_enabled.toggled.connect(date_input.setEnabled)
    time_enabled = QCheckBox("Time", objectName="workbookTimeEnabled")
    time_enabled.setChecked(True)
    time_enabled.toggled.connect(time_input.setEnabled)
    form.addRow(date_enabled, date_input)
    form.addRow(time_enabled, time_input)

    preview = QLabel(dialog)
    preview.setTextFormat(Qt.TextFormat.PlainText)
    preview.setWordWrap(True)
    form.addRow("File Name", preview)

    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, parent=dialog,
    )
    proceed = buttons.button(QDialogButtonBox.StandardButton.Ok)
    proceed.setText("Continue")
    proceed.setObjectName("primary")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)

    def update_preview():
        parts = [field.text().strip() for field in fields]
        timestamp = []
        if date_enabled.isChecked():
            timestamp.append(date_input.date().toString("yyyyMMdd"))
        if time_enabled.isChecked():
            timestamp.append(time_input.time().toString("HHmm"))
        filename = "_".join([*parts, *timestamp]) + EXTENSIONS["match_workbook"]
        message = ""
        if not all(parts):
            message = "Enter Product, Layer, Site and Version."
        elif any(re.search(r'[<>:"/\\|?*\x00-\x1f]', part) for part in parts):
            message = "Remove characters that Windows does not allow in file names."
        elif PureWindowsPath(filename).is_reserved():
            message = "Choose a file name that Windows does not reserve."
        preview.setText(message or filename)
        proceed.setEnabled(not message)

    for field in fields:
        field.textChanged.connect(update_preview)
    date_input.dateChanged.connect(update_preview)
    time_input.timeChanged.connect(update_preview)
    date_enabled.toggled.connect(update_preview)
    time_enabled.toggled.connect(update_preview)
    update_preview()
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return preview.text(), {field.objectName(): field.text().strip() for field in fields}
        return None
    finally:
        dialog.deleteLater()


def _legacy_workbook_name_fields(path):
    """Recover fields from conventional names saved before fields were stored."""
    if path is None:
        return {}
    parts = Path(path).stem.split("_")
    fields, suffix = parts[:4], parts[4:]
    if len(fields) != 4 or not all(fields):
        return {}
    if suffix and not re.fullmatch(r"\d{8}(?:_\d{4})?|\d{4}", "_".join(suffix)):
        return {}
    return dict(zip(WORKBOOK_NAME_FIELDS, fields))


def _safe_filename(value):
    safe = "".join(character if character.isalnum() or character in "-_" else "-"
                   for character in str(value).strip())
    return safe.strip("-") or "parameter"



__all__ = ["DataFrameModel", "MatchingWindow", "clipboard_frame"]
