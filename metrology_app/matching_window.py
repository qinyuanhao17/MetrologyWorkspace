"""Qt workspace for multi-parameter Reference/Raw card matching."""

from __future__ import annotations

from copy import deepcopy
from contextlib import nullcontext
from dataclasses import asdict, replace
import json
from io import StringIO
from pathlib import Path
from uuid import uuid4
import subprocess
import sys

import numpy as np
import pandas as pd
import pyqtgraph as pg
import pyqtgraph.exporters
from PyQt6 import sip
from .plotting.parameter_layout import ParameterPlotArea, normalize_plot_layouts
from PyQt6.QtCore import (
    QAbstractTableModel, QEasingCurve, QEvent, QMimeData, QModelIndex, QPoint, QRect, QRectF,
    QPropertyAnimation, QSignalBlocker, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QActionGroup, QBrush, QColor, QDrag, QKeySequence, QPainter,
    QFontMetrics, QPalette, QPixmap, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionToolButton,
    QStyleOptionViewItem,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .appearance import TREND_LINE_WIDTH, TREND_MARKER_SIZE
from .appearance import (CORRELATION_FIT_COLOR, CORRELATION_POINT_COLOR,
                         fit_window_to_screen, help_title_label)
from .analysis_windows import LABELS as WINDOW_LABELS, scope_parts, validate_windows, window_entries, window_metadata
from .card_source import card_sources
from .card_source_ui import CardSourceControls
from .data import inspect_table
from .excel_export import write_workbook
from .diagnostics import get_logger
from .matching import MATCH_TYPES, MAX_ROWS, PARAMETER_UNITS, MatchWorkbook, ParameterMapping, bias_unit, extrema_sample_indices
from .match_wafer_statistics_page import MatchWaferStatisticsPage
from .plotting.selection import DataPointEdits
from .notes import WORKBOOK_NOTES_SCOPE, WorkbookNoteStore
from .match_groups import copy_group_state, group_state, row_ids
from .match_group_ui import CombinedGroupDialog, GroupControls, GroupPlotPage, ProjectedSheetModel, draw_group_trend, set_group_axes
from .data_selection import DataSelectionDialog
from .plotting import InteractivePlotWidget, place_legend_above_frame
from .plotting.sequence_axis import SpanLabelAxis, space_wafer_plot
from .plotting.wafer_metrics import MetricPlotSettingsLink, WaferMetricPlot
from .wafer_metrics import DEFAULT_METRIC_PLOTS, METRIC_PLOTS
from .matching.scatter import scatter_groups, scatter_series
from .plotting.match_scatter import ScatterLegend
from .plotting.annotations import attach_point_hover, plain_y_axes, set_plot_statistics
from .plotting.identity_labels import plot_label_options
from .settings import (
    MAX_RECENT_WKBS, apply_theme, forget_recent_wkb, recent_wkb_paths, remember_recent_wkb,
)
from .sheet import DuplicateHeaderBanner, SheetModel, SheetView, column_letter
from .table_clipboard import attach_copy_feedback
from .table_selection import RangeSelectionTableView
from .widgets import ScrollSafeComboBox
from .workspace_store import EXTENSIONS, MATCH_FILTER, WorkspaceSnapshot, file_revision, load_workspace, save_workspace, workspace_path
from .workspace_document import WkbDocument, commit_editors, local_snapshot, local_ui, recovery_decision, recovery_directory, writable_path
from .workbook_startup import AXIS_MODE_LABELS, analysis_settings as normalized_analysis_settings
from .workbook_progress import InlineProgress, WorkbookProgress, correlation_opening_progress, opening_workbook_progress
from .workbook_type import normalize_workbook_type
from .id_matching import align_reference, matching_keys as normalized_matching_keys
from .matching_conditions import MatchingConditions
from .mark2 import bind_labels, labels_table, metric_hierarchy_fields
from .mark2_ui import MetricsClassificationDialog


PLOT_LIMIT = 20_000
_PARAMETER_MIME = "application/x-metrology-match-parameter"
LOGGER = get_logger()
DEFAULT_METRIC_HIGHLIGHTING = {"slope_min": .9, "slope_max": 1.1, "rsq_min": .9}
_CUSTOM_METRICS_CHOICE = -1


MAPPING_UNIT_COLUMN = 13
WAFER_STATISTICS_LAYOUT = "wafer_mean|wafer_sigma|wafer_mean_bias|wafer_sigma_bias"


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
                if not getattr(self, "tem", False) and pd.isna(self.frame.iloc[index.row()]["Slope"]):
                    return "Match unavailable: need at least two finite pairs with distinct Raw values."
                return "Click anywhere in this cell, or press Space, to toggle this measurement set's Match, Trend and Bias plots."
            return None
        return super().data(index, role)

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and self.frame.columns[index.column()] == "Draw" and (getattr(self, "tem", False) or pd.notna(self.frame.iloc[index.row()]["Slope"])):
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


class _OrganizeTemButton(QToolButton):
    """Use the toolbar split style with an inert arrow and no popup actions."""

    def __init__(self):
        super().__init__(text="Organize TEM", objectName="primary")
        self.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)

    def initStyleOption(self, option):
        super().initStyleOption(option)
        option.features |= QStyleOptionToolButton.ToolButtonFeature.HasMenu

    def hitButton(self, position):
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(
            QStyle.ComplexControl.CC_ToolButton, option, QStyle.SubControl.SC_ToolButtonMenu, self)
        return not arrow.contains(position) and super().hitButton(position)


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

        self.series_legend = None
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

    def show_series(self, title, series, raw, reference, rows, dies):
        if self.series_legend is None:
            self.series_legend = ScatterLegend(self)
        self.heading.hide()
        legend = self.series_legend
        legend.draw(self, title, series, raw, reference, rows, dies)
        height = 34 + max(1, min(3, len(series))) * max(20, legend.table.sizeHintForRow(0))
        self.getPlotItem().layout.setRowFixedHeight(0, height)
        legend.setGeometry(0, 0, self.width(), height)
        legend.show()
        legend.raise_()

    def set_match_heading(self, title, formula):
        if self.series_legend is not None:
            self.series_legend.hide()
            self.series_legend.deleteLater()
            self.series_legend = None
            self.heading.show()
            self.getPlotItem().layout.setRowFixedHeight(0, self.HEADER_HEIGHT)
        self.title_label.setText(str(title))
        self.formula_label.setText(str(formula))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "heading"):
            return
        self.heading.setGeometry(0, 0, self.width(), self.HEADER_HEIGHT)
        self.heading.raise_()
        if self.series_legend is not None:
            self.series_legend.resize(self.width(), self.series_legend.height())


class _TrendPlotWidget(InteractivePlotWidget):
    """Trend plot with its legend in the header row and a Card toggle above it."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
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
        self.card_checkbox = QCheckBox("Card", self)
        self.card_checkbox.setObjectName("trendCardToggle")
        self.card_checkbox.setToolTip(
            "Show PMISH after applying the fitted Card; clear to show Raw Data."
        )
        self.card_checkbox.adjustSize()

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
        self.workbook_type = "type1"
        self.matching_keys = normalized_matching_keys()
        from .wafer_id_mapping import config as wafer_mapping_config
        self.wafer_id_mapping = wafer_mapping_config()
        self._wafer_mapping_revision = 0
        self._wafer_mapping_cache = []
        self._matching_settings_expanded_size = 450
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
        self.result = None
        self._removed_mapping_columns = set()
        self._manual_type1_mappings = False
        self._filename_fields = {}
        self._grr_scope = None
        self._saved_grr_report = None
        self._chart_edits = DataPointEdits(self._change_chart_checks, records=self._chart_records)
        self._mapping_candidates = ()
        # One fitted result per result mode, keyed on the exact inputs it read.
        self._result_cache = {}
        self._card_sources = card_sources()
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
        self._multi_scatter_stages = set()
        self._trend_card_state = {}
        self._statistics_state = {}
        self._plot_layout_states = {}
        self._single_wafer_checks = {"preview": {}, "final": {}}
        self._wafer_only_checks = {"preview": {}, "final": {}}
        self._metrics_wafer_only = True
        self._metrics_group_field = None
        self._mark2_metrics_checks = {"preview": {}, "final": {}}
        self._metrics_custom_fields = ()
        self._metrics_custom_enabled = False
        self._custom_metrics_checks = {"preview": {}, "final": {}}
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
        self._workbook_notes = WorkbookNoteStore()
        self._workbook_note_window = None
        self._spectra_windows = {}
        self._bias_die_maps = {}
        self._bias_map_cache = None
        self._recovered_children = {}
        self.second_axis_ratio = 10.0
        self.metric_highlighting = _metric_highlighting_limits()
        self.trend_axis_mode = "auto"
        self._recent_wkb_paths = list(recent_wkb_paths())
        from .tem_match_ui import TemController
        self.tem = TemController(self)
        self.tem_radius = None
        self.reference_model = SheetModel()
        self.reference_model.tem = self.tem
        self.raw_model = SheetModel()
        self.final_raw_model = SheetModel()
        self.mark2_model = SheetModel()
        self._mark2_table_inputs = None
        self.group_controls = GroupControls(self)
        self._group_proxies = {"reference": ProjectedSheetModel(self.reference_model, self),
                               "preview": ProjectedSheetModel(self.raw_model, self),
                               "final": ProjectedSheetModel(self.final_raw_model, self),
                               "order": ProjectedSheetModel(self.group_controls.order_model, self)}
        self.preview_model = DataFrameModel(parent=self)
        self.final_model = DataFrameModel(parent=self)
        self.summary_model = DataFrameModel(parent=self)
        self._build_ui()
        self.group_controls.changed.connect(self._group_controls_changed)
        self.group_controls.apply_requested.connect(self._apply_group_clicked)
        self.group_controls.mark2_apply_requested.connect(self._apply_mark2_settings)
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
                document.baseline.states["match"]["setup_splitter_sizes"] = self.setup_splitter.sizes()
                document.refresh_identity()

    def open_workbook_note(self):
        if self._workbook_note_window is None:
            from .note_window import NoteWindow

            window = NoteWindow(self, store=self._workbook_notes, saved_message="Updated Workbook draft")
            window.notes_changed.connect(self.document.identity_timer.start)
            window.closed.connect(self._workbook_note_closed)
            self._workbook_note_window = window
        window = self._workbook_note_window
        self._update_workbook_note_title()
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()
        return window

    def _update_workbook_note_title(self):
        if self._workbook_note_window is not None:
            name = self.workbook_path.name if self.workbook_path is not None else "Untitled Workbook"
            self._workbook_note_window.setWindowTitle(f"Note — {name}")

    def _workbook_note_closed(self):
        self._workbook_note_window = None

    def apply_workbook_note_theme(self, theme):
        if self._workbook_note_window is not None:
            self._workbook_note_window.apply_note_theme(theme)
        if self.tem.child:
            apply_theme(self.tem.child, theme)

    def require_workbook_note_closed(self):
        if self._workbook_note_window is None:
            return True
        window = self.open_workbook_note()
        QMessageBox.information(window, "Workbook Note",
                                "Close this Note window before closing or switching its Workbook.")
        return False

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
        state = {"workbook_type": self.workbook_type, "matching_keys": deepcopy(self.matching_keys),
                 "wafer_id_mapping": deepcopy(self.wafer_id_mapping),
                 "match_type": self.match_type.currentText(), "result_mode": self.result_mode.currentText().lower(),
                 "bias_mode": self._primary_bias_mode, "bias_views": self._selected_bias_views(),
                 "bias_limit": self._default_bias_limit,
                 "card_sources": capture(self._card_sources),
                 "setup_splitter_sizes": self.setup_splitter.sizes(), "parameter_order": list(self.parameter_order()),
                 "mappings": mappings, "workspace_selections": {"map": self._map_selection_states,
                                                                   "dynamic": self._dynamic_selection_states},
                 "correlation_selections": self._correlation_selection_states,
                 "trend_axis_settings": {"ratio": self.second_axis_ratio, "mode": self.trend_axis_mode},
                 "grouping_state": capture(self.group_controls.state),
                 "draft": not (self._analysis_current or self._group_only_pending) or self.result is None or not mappings or bool(any(self._input_sheet_errors.values()))}
        if self.tem.active:
            state["tem"] = self.tem.snapshot()
        ui = {"mapping_choices": self._mapping_state(),
              "manual_type1_mappings": self._manual_type1_mappings,
              "filename_fields": dict(self._filename_fields),
              "wafer_statistics_plot_type": self.match_statistics_page.plot_type,
              "wafer_statistics_zoom_bar_y_axis": self.match_statistics_page.zoom_bar_y_axis,
              "matching_settings_expanded": self.matching_settings_toggle.isChecked(),
              "matching_settings_expanded_size": self._matching_settings_expanded_size,
              "removed_mapping_columns": sorted(self._removed_mapping_columns),
              "metric_highlighting": dict(self.metric_highlighting),
              "single_wafer_checks": capture(self._single_wafer_checks),
              "wafer_only_checks": capture(self._wafer_only_checks),
              "metrics_wafer_only": self._metrics_wafer_only,
              "metrics_group_field": self._metrics_group_field,
              "mark2_metrics_checks": capture(self._mark2_metrics_checks),
              "metrics_custom_fields": list(self._metrics_custom_fields),
              "metrics_custom_enabled": self._metrics_custom_enabled,
              "custom_metrics_checks": capture(self._custom_metrics_checks),
              "metrics_chart_keys": list(self._selected_metrics_charts()),
              "group_plots": self.group_plot_page.selection_state(),
              "plot_layouts": capture(self._plot_layout_states),
              "plot_labels": capture(self._plot_label_options),
              "expand_wafer_ids": self.expand_wafer_ids.isChecked(),
              "multi_scatter_stages": sorted(self._multi_scatter_stages),
              "trend_cards": [[list(key), value] for key, value in self._trend_card_state.items()],
              "statistics": [[list(key), value] for key, value in self._statistics_state.items()]}
        if self._grr_scope is not None:
            ui["grr_scope"] = self._grr_scope
        snapshot = WorkspaceSnapshot("match_workbook", frames,
                                     {"match": state, "match_ui": ui, **capture(self._workspace_states)})
        note_draft = self._workbook_note_window.draft_note() if self._workbook_note_window is not None else None
        notes = self._workbook_notes.snapshot(note_draft)
        if notes is not None:
            snapshot.states[WORKBOOK_NOTES_SCOPE] = capture(notes)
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

    def restore_workspace(self, snapshot, *, analysis_settings=None, workbook=None, progress=None):
        if snapshot.workspace_type != self.workspace_type:
            raise ValueError("This WKB is not a Match Workbook.")
        if self._workbook_note_window is not None:
            raise ValueError("Close this Workbook’s Note window before switching workbooks.")
        workbook_notes = WorkbookNoteStore(snapshot.states.get(WORKBOOK_NOTES_SCOPE))
        workbook_type = normalize_workbook_type(snapshot.states["match"].get("workbook_type", "type1"))
        if workbook_type == "type2" and snapshot.states["match"].get("match_type") == "TEM":
            from .tem_match import validate_state
            validate_state(snapshot.states["match"].get("tem", {}))
        saved_card_sources = card_sources(snapshot.states["match"].get("card_sources"))
        matching_keys = normalized_matching_keys(snapshot.states["match"].get("matching_keys"))
        from .wafer_id_mapping import config as wafer_mapping_config
        wafer_mapping = wafer_mapping_config(snapshot.states["match"].get("wafer_id_mapping"))
        validate_windows(snapshot.states)
        group_state(snapshot.states["match"].get("grouping_state"))
        metric_limits = _metric_highlighting_limits(snapshot.states.get("match_ui", {}).get("metric_highlighting"))
        plot_layouts = normalize_plot_layouts(snapshot.states.get("match_ui", {}).get("plot_layouts"))
        labels = plot_label_options(snapshot.states.get("match_ui", {}).get("plot_labels"))
        multi_scatter = snapshot.states.get("match_ui", {}).get("multi_scatter_stages", [])
        if not isinstance(multi_scatter, list) or any(stage not in ("preview", "final") for stage in multi_scatter):
            raise ValueError("Invalid multi-series scatter stages.")
        expanded = snapshot.states.get("match_ui", {}).get("expand_wafer_ids", False)
        if type(expanded) is not bool:
            raise ValueError("Invalid Expand Wafers setting.")
        matching_expanded = snapshot.states.get("match_ui", {}).get("matching_settings_expanded", True)
        matching_size = snapshot.states.get("match_ui", {}).get("matching_settings_expanded_size", 450)
        if type(matching_expanded) is not bool or type(matching_size) is not int or matching_size < 450:
            raise ValueError("Invalid matching settings panel layout.")
        removed = snapshot.states.get("match_ui", {}).get("removed_mapping_columns", [])
        if not isinstance(removed, list) or any(not isinstance(name, str) for name in removed):
            raise ValueError("Invalid removed parameter mappings.")
        mapping_choices = snapshot.states.get("match_ui", {}).get("mapping_choices")
        manual_mappings = snapshot.states.get("match_ui", {}).get("manual_type1_mappings", False)
        if type(manual_mappings) is not bool:
            raise ValueError("Invalid parameter mapping mode.")
        from .workbook_naming import FIELDS
        filename_fields = snapshot.states.get("match_ui", {}).get("filename_fields", {})
        if (not isinstance(filename_fields, dict) or set(filename_fields) - set(FIELDS)
                or any(not isinstance(value, str) for value in filename_fields.values())):
            raise ValueError("Invalid Workbook name fields.")
        grr_scope = snapshot.states.get("match_ui", {}).get("grr_scope")
        if grr_scope is not None and not isinstance(grr_scope, str):
            raise ValueError("Invalid Dynamic report scope.")
        statistics_type = snapshot.states.get("match_ui", {}).get(
            "wafer_statistics_plot_type", MatchWaferStatisticsPage.DEFAULT_PLOT_TYPE)
        statistics_zoom = snapshot.states.get("match_ui", {}).get("wafer_statistics_zoom_bar_y_axis", False)
        if (not isinstance(statistics_type, str) or statistics_type not in MatchWaferStatisticsPage.PLOT_TYPES
                or not isinstance(statistics_zoom, bool)):
            raise ValueError("Invalid Wafer Mean / Sigma plot options.")
        if mapping_choices is not None:
            _mapping_choice_rows(mapping_choices)
        checks = snapshot.states.get("match_ui", {}).get("single_wafer_checks", {})
        wafer_only_checks = snapshot.states.get("match_ui", {}).get("wafer_only_checks", {})
        wafer_only = snapshot.states.get("match_ui", {}).get("metrics_wafer_only", True)
        metrics_field = snapshot.states.get("match_ui", {}).get("metrics_group_field")
        metrics_checks = snapshot.states.get("match_ui", {}).get("mark2_metrics_checks", {})
        custom_fields = metric_hierarchy_fields(snapshot.states.get("match_ui", {}).get("metrics_custom_fields", []))
        custom_enabled = snapshot.states.get("match_ui", {}).get("metrics_custom_enabled", False)
        custom_checks = snapshot.states.get("match_ui", {}).get("custom_metrics_checks", {})
        chart_keys = snapshot.states.get("match_ui", {}).get("metrics_chart_keys", list(DEFAULT_METRIC_PLOTS))
        if (not isinstance(chart_keys, list)
                or any(not isinstance(key, str) or key not in METRIC_PLOTS for key in chart_keys)
                or len(set(chart_keys)) != len(chart_keys)):
            raise ValueError("Invalid metrics chart selection.")
        if type(custom_enabled) is not bool or (custom_enabled and not custom_fields):
            raise ValueError("Invalid custom metrics classification.")
        if type(wafer_only) is not bool:
            raise ValueError("Invalid Wafer only setting.")
        if metrics_field is not None and (not isinstance(metrics_field, str) or not metrics_field.strip()):
            raise ValueError("Invalid metrics grouping field.")
        for scoped_checks in (metrics_checks, custom_checks):
            if not isinstance(scoped_checks, dict) or set(scoped_checks) - {"preview", "final"}:
                raise ValueError("Invalid Mark2 metrics plot selection.")
            for fields in scoped_checks.values():
                if not isinstance(fields, dict):
                    raise ValueError("Invalid Mark2 metrics plot selection.")
                for field, selections in fields.items():
                    if (not isinstance(field, str) or not field.strip() or not isinstance(selections, dict)
                            or any(not isinstance(name, str) or not isinstance(labels, list)
                                   or any(not isinstance(label, str) for label in labels)
                                   for name, labels in selections.items())):
                        raise ValueError("Invalid Mark2 metrics plot selection.")
        for saved_checks in (checks, wafer_only_checks):
            if not isinstance(saved_checks, dict) or set(saved_checks) - {"preview", "final"}:
                raise ValueError("Invalid single-wafer plot selection.")
            for selections in saved_checks.values():
                if not isinstance(selections, dict) or any(
                    not isinstance(name, str) or not isinstance(labels, list)
                    or any(not isinstance(label, str) for label in labels)
                    for name, labels in selections.items()
                ):
                    raise ValueError("Invalid single-wafer plot selection.")
        if self._spectra_windows:
            from .spectra_workbook import close_children
            close_children(self)
        self._close_stage_workspaces(tuple(self._stage_windows))
        self.tem.reset(snapshot.states["match"].get("tem", {}))
        self.workbook_type = workbook_type
        if workbook_type == "type2":
            with QSignalBlocker(self.match_type):
                self.match_type.setCurrentText("TEM" if snapshot.states["match"].get("match_type") == "TEM" else "Reference")
        self._card_sources = saved_card_sources
        self.matching_keys = matching_keys
        self.wafer_id_mapping = wafer_mapping
        self._wafer_mapping_cache.clear()
        self._wafer_mapping_revision += 1
        self._matching_settings_expanded_size = matching_size
        with QSignalBlocker(self.matching_settings_toggle):
            self.matching_settings_toggle.setChecked(matching_expanded)
        self._update_workbook_type_ui()
        self._clear_plot_groups()
        for key, action in self.metrics_chart_actions.items():
            with QSignalBlocker(action):
                action.setChecked(key in chart_keys)
        self.set_plot_labels(labels)
        self.expand_wafer_ids.setChecked(expanded)
        self._removed_mapping_columns = set(removed)
        self._manual_type1_mappings = manual_mappings
        self._filename_fields = dict(filename_fields)
        self._grr_scope = grr_scope
        self._saved_grr_report = None
        self._chart_edits.reset()
        self.match_statistics_page.clear()
        self.set_wafer_statistics_plot_type(statistics_type, refresh_identity=False)
        self.set_wafer_statistics_zoom_bar_y_axis(statistics_zoom, refresh_identity=False)
        self.set_metric_highlighting(metric_limits, refresh=False)
        self._recovered_children = {}
        state = snapshot.states["match"]
        self.group_controls.restore(state.get("grouping_state"), snapshot.frames.get("test_flags"))
        self.group_plot_page.restore_state(snapshot.states.get("match_ui", {}).get("group_plots"))
        self._workspace_states = {name: deepcopy(value) for name, value in snapshot.states.items()
                                  if name not in ("match", "match_ui", "recovery", WORKBOOK_NOTES_SCOPE)}
        self._workbook_notes = workbook_notes
        self._workspace_frames = {name: frame.copy() for name, frame in snapshot.frames.items() if "." in name}
        self._multi_scatter_stages = set(multi_scatter)
        self._trend_card_state = {tuple(key): value for key, value in snapshot.states.get("match_ui", {}).get("trend_cards", [])}
        self._statistics_state = {tuple(key): bool(value) for key, value in snapshot.states.get("match_ui", {}).get("statistics", [])}
        self._plot_layout_states = plot_layouts
        self._single_wafer_checks = {stage: deepcopy(checks.get(stage, {})) for stage in ("preview", "final")}
        self._wafer_only_checks = {stage: deepcopy(wafer_only_checks.get(stage, {})) for stage in ("preview", "final")}
        self._metrics_wafer_only = wafer_only
        self._metrics_group_field = metrics_field
        self._mark2_metrics_checks = {stage: deepcopy(metrics_checks.get(stage, {})) for stage in ("preview", "final")}
        self._metrics_custom_fields = custom_fields
        self._metrics_custom_enabled = custom_enabled
        self._custom_metrics_checks = {stage: deepcopy(custom_checks.get(stage, {})) for stage in ("preview", "final")}
        missing_id_fields = (self.workbook_type == "type2" and not self.matching_keys.get("by_row")
                             and not self.matching_keys["reference"])
        if not state.get("draft") and not missing_id_fields:
            if workbook is None:
                workbook = MatchWorkbook.from_snapshot(snapshot)
            return self._restore_analyzed_workbook(
                workbook, self.workbook_path or "Workspace.mwkb", analysis_settings=analysis_settings,
                mapping_choices=mapping_choices, progress=progress)
        else:
            self._restore_draft(snapshot, progress=progress)
            baseline = self.workspace_snapshot()
            if analysis_settings is not None:
                self.apply_analysis_settings(analysis_settings, refresh=False)
            return baseline

    def apply_analysis_settings(self, settings, *, refresh=True):
        """Apply one Workbook-wide policy without intermediate recalculations."""
        settings = normalized_analysis_settings({"workbook_type": self.workbook_type, **settings})
        changed_type = self.workbook_type != settings["workbook_type"]
        if self.workbook_type == settings["workbook_type"] == "type2":
            settings["match_type"] = self.match_type.currentText()
        self.workbook_type = settings["workbook_type"]
        with QSignalBlocker(self.match_type):
            self.match_type.setCurrentText(settings["match_type"])
        self._update_workbook_type_ui()
        mapping_state = self._mapping_state()
        changed_stage = self.result_mode.currentText().lower() != settings["result_mode"]
        with QSignalBlocker(self.match_type), QSignalBlocker(self.result_mode), \
                QSignalBlocker(self.absolute_bias), QSignalBlocker(self.percent_bias):
            self.match_type.setCurrentText(settings["match_type"])
            self.result_mode.setCurrentText(settings["result_mode"].title())
            self.absolute_bias.setChecked("absolute" in settings["bias_views"])
            self.percent_bias.setChecked("percent" in settings["bias_views"])
        self._primary_bias_mode = settings["bias_mode"]
        if settings["match_type"] in self.match_type_actions:
            self.match_type_actions[settings["match_type"]].setChecked(True)
        self.absolute_bias_action.setChecked(self.absolute_bias.isChecked())
        self.percent_bias_action.setChecked(self.percent_bias.isChecked())
        with QSignalBlocker(self.mode_tabs):
            self.mode_tabs.setCurrentIndex(self.result_mode.currentIndex())
        self._show_raw_mode(settings["result_mode"])
        if changed_stage or changed_type:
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

    def _restore_draft(self, snapshot, *, progress=None):
        state = snapshot.states["match"]
        self._auto_run_enabled = False
        self._auto_run_pending = False
        self.result = None
        self._result_cache.clear()
        self._analysis_current = False
        self.workbook = None
        self._clear_plot_groups()
        if progress is not None:
            from .sheet import prepare_sheet_frame
            prepared = progress.compute(lambda: {
                name: prepare_sheet_frame(snapshot.frames.get(name, pd.DataFrame()))
                for name in ("reference", "raw", "final_match_raw")
            })
        else:
            prepared = {}
        self._loading_input_sheets = True
        try:
            for name, model in (("reference", self.reference_model), ("raw", self.raw_model),
                                ("final_match_raw", self.final_raw_model)):
                frame = snapshot.frames.get(name, pd.DataFrame()).copy()
                if name in prepared:
                    model._linked_prepared_load = prepared[name]
                model.load(frame)
                if progress is not None:
                    progress.step("Restoring tables and groups…")
                try:
                    analysis_frame = self._analysis_input_frame(model.document_frame(), headers=model.headers())
                    if not analysis_frame.empty:
                        self._validate_input_frame(analysis_frame, name)
                except ValueError:
                    analysis_frame = pd.DataFrame()
                setattr(self, {"reference": "reference_frame", "raw": "raw_frame",
                               "final_match_raw": "final_match_frame"}[name], analysis_frame)
            for name, attribute in (("preview_raw", "preview_frame"), ("final_raw", "final_frame"),
                                     ("preview_map", "preview_map_frame"), ("final_map", "final_map_frame"),
                                     ("preview_dynamic", "preview_dynamic_frame"), ("final_dynamic", "final_dynamic_frame")):
                setattr(self, attribute, snapshot.frames.get(name, pd.DataFrame() if name.endswith("raw") else None))
            self.match_type.setCurrentText("Reference" if self.workbook_type == "type2" and state.get("match_type") != "TEM" else state.get("match_type", "KLA"))
            self.result_mode.setCurrentText(state.get("result_mode", "preview").title())
            self._show_raw_mode(self.result_mode.currentText().lower())
            self._primary_bias_mode = state.get("bias_mode", "absolute")
            self._default_bias_limit = state.get("bias_limit", .5)
            self.absolute_bias.setChecked("absolute" in state.get("bias_views", ["absolute"]))
            self.percent_bias.setChecked("percent" in state.get("bias_views", []))
            self._map_selection_states = state.get("workspace_selections", {}).get("map", {"preview": None, "final": None})
            self._dynamic_selection_states = state.get("workspace_selections", {}).get("dynamic", {"preview": None, "final": None})
            self._correlation_selection_states = state.get("correlation_selections", {"preview": None, "final": None})
            self.set_second_axis_ratio(state.get("trend_axis_settings", {}).get("ratio", 10.0))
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
        if not self.require_workbook_note_closed():
            return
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
        self.match_type.addItems([*MATCH_TYPES, "Reference"])
        self.match_type.hide()
        self.absolute_bias = QCheckBox("Bias", self)
        self.absolute_bias.setChecked(True)
        self.absolute_bias.hide()
        self.percent_bias = QCheckBox("Bias %", self)
        self.percent_bias.hide()
        self._build_menu_bar()

        root = QWidget(objectName="appRoot")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(14, 1, 14, 8)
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
        self.organize_tem = _OrganizeTemButton()
        self.organize_tem.clicked.connect(self.tem.open)
        self.organize_tem.hide()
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
        toolbar = QGridLayout()
        toolbar.setHorizontalSpacing(8)
        toolbar.setVerticalSpacing(2)
        toolbar.setColumnStretch(0, 1)
        indicator = InlineProgress(root, compact=True)
        indicator.setObjectName("workbookAnalysisProgress")
        self._analysis_progress = WorkbookProgress(indicator)
        self._analysis_progress_active = False
        toolbar.addWidget(indicator, 0, 1)
        toolbar.addLayout(mode_row, 1, 0)
        toolbar.addWidget(self.spectra_button, 1, 1, Qt.AlignmentFlag.AlignHCenter)
        toolbar.addWidget(self.organize_tem, 1, 2, Qt.AlignmentFlag.AlignRight)
        for button, kind, stage in ((self.correlation_button, "correlation", None),
                                    (self.preview_dynamic_button, "dynamic", "preview"),
                                    (self.final_dynamic_button, "dynamic", "final"),
                                    (self.preview_open_button, "map", "preview"),
                                    (self.final_open_button, "map", "final")):
            self._configure_window_button(button, kind, stage)
        layout.addLayout(toolbar)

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
        named_save = QAction("Save Workbook With Project Name…", self)
        named_save.triggered.connect(lambda: self.save_wkb_dialog(name_workbook=True))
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
            named_save,
            self.export_action,
            self.images_action,
        ):
            self.file_menu.addAction(action)
        self._refresh_recent_wkb_menu()
        recover_action = self.file_menu.addAction("Recover Workbook Draft…")
        recover_action.triggered.connect(self.recover_draft)

        self.export_menu = self.menuBar().addMenu("Export")
        self.export_menu.addAction(self.export_action)
        self.analysis_menu = self.menuBar().addMenu("Analysis")
        self.run_action = QAction("Run analysis", self)
        self.run_action.setShortcut(QKeySequence("Ctrl+Return"))
        self.run_action.triggered.connect(self._run_analysis_clicked)
        self.analysis_menu.addAction(self.run_action)
        statistics_types = self.analysis_menu.addMenu("Wafer Mean / Sigma Plot Type")
        self.wafer_statistics_menu_action = statistics_types.menuAction()
        self.wafer_statistics_plot_actions = {}
        statistics_action_group = QActionGroup(statistics_types)
        for key, label in MatchWaferStatisticsPage.PLOT_TYPES.items():
            action = statistics_types.addAction(label)
            action.setCheckable(True)
            statistics_action_group.addAction(action)
            action.setChecked(key == MatchWaferStatisticsPage.DEFAULT_PLOT_TYPE)
            action.triggered.connect(lambda _checked, value=key: self.set_wafer_statistics_plot_type(value))
            self.wafer_statistics_plot_actions[key] = action
        statistics_types.addSeparator()
        self.wafer_statistics_zoom_action = statistics_types.addAction("Zoom Bar Y Axis")
        self.wafer_statistics_zoom_action.setCheckable(True)
        self.wafer_statistics_zoom_action.setEnabled(MatchWaferStatisticsPage.DEFAULT_PLOT_TYPE == "bar")
        self.wafer_statistics_zoom_action.triggered.connect(self.set_wafer_statistics_zoom_bar_y_axis)
        self.metric_highlighting_action = self.analysis_menu.addAction("Metric highlighting…")
        self.metric_highlighting_action.triggered.connect(self.edit_metric_highlighting)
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
            lambda value: self.match_type_actions[value].setChecked(True) if value in self.match_type_actions else None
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
        self.second_axis_menu = self.analysis_menu.addMenu("Trend Y axes")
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

        self.wafer_id_mapping_menu = self.menuBar().addMenu("Wafer ID mapping")
        self.paste_wafer_id_list_action = self.wafer_id_mapping_menu.addAction("Paste Wafer ID List…")
        self.paste_wafer_id_list_action.triggered.connect(self.paste_wafer_id_list)
        self.import_wafer_mapping_action = self.wafer_id_mapping_menu.addAction("Import wafer ID mapping…")
        self.import_wafer_mapping_action.triggered.connect(self.import_wafer_id_mapping)
        self.export_wafer_mapping_action = self.wafer_id_mapping_menu.addAction("Export wafer ID mapping…")
        self.export_wafer_mapping_action.triggered.connect(self.export_wafer_id_mapping)
        self.export_menu.addAction(self.export_wafer_mapping_action)
        self.export_mark2_action = self.export_menu.addAction("Export Mark2 Excel…")
        self.export_mark2_action.triggered.connect(self.group_controls.export_mark2)
        self.export_ref_action = self.export_menu.addAction("Export REF…")
        self.export_ref_action.triggered.connect(self.export_ref_dialog)
        self.export_menu.aboutToShow.connect(self._update_export_menu)
        self.reset_wafer_mapping_action = self.wafer_id_mapping_menu.addAction("Reset wafer ID mapping")
        self.reset_wafer_mapping_action.triggered.connect(self.reset_wafer_id_mapping)

        self.groups_menu = self.menuBar().addMenu("Groups")
        self.group_settings_action = self.groups_menu.addAction("Group settings…")
        self.group_settings_action.triggered.connect(self.open_group_settings)
        self.manage_groups_action = self.groups_menu.addAction("Manage groups…")
        self.manage_groups_action.triggered.connect(self.manage_groups)
        self.manage_mark2_action = self.groups_menu.addAction("Manage groups Mark2…")
        self.manage_mark2_action.triggered.connect(self.group_controls.manage_mark2)
        self.data_selection_action = self.groups_menu.addAction("Data selection…")
        self.data_selection_action.triggered.connect(self.select_analysis_data)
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
        self.note_action = QAction("Note", self)
        self.note_action.triggered.connect(self.open_workbook_note)
        self.menuBar().addAction(self.note_action)
        self.group_settings_dialog = QDialog(self, objectName="groupSettingsDialog")
        self.group_settings_dialog.setWindowTitle("Group settings — Match Workbook")
        self.group_settings_dialog.setSizeGripEnabled(True)
        group_layout = QVBoxLayout(self.group_settings_dialog)
        group_layout.setContentsMargins(20, 18, 20, 12)
        group_layout.setSpacing(10)
        group_scroll = QScrollArea()
        group_scroll.setFrameShape(QFrame.Shape.NoFrame)
        group_scroll.setWidgetResizable(True)
        group_scroll.setWidget(self.group_controls)
        self.group_controls.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
        group_layout.addWidget(group_scroll, 1)
        group_close = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        group_close.addButton(self.group_controls.apply_button, QDialogButtonBox.ButtonRole.ApplyRole)
        group_close.rejected.connect(self.group_settings_dialog.reject)
        group_layout.addWidget(group_close)
        fit_window_to_screen(self.group_settings_dialog, (520, 360), minimum=(440, 320))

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
        if hasattr(self, "match_statistics_page"):
            self.match_statistics_page.set_label_options(options["trend"])
        for plot, fields in self.plot_label_checks.items():
            for field, box in fields.items():
                with QSignalBlocker(box):
                    box.setChecked(options[plot][field])
        blocks = list(self.plot_groups.values())
        blocks += list(self.group_plot_page.plot_groups.values())
        blocks += [detail for block in self.plot_groups.values()
                   for detail in block.get("wafer_details", {}).values()]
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
                    set_group_axes(plot, result, result.group_series(block["parameter"], trend=True),
                                   show_wafers=block.get("show_wafers"))
                else:
                    axis = plot.getAxis("bottom")
                    if isinstance(axis, SpanLabelAxis):
                        axis.spans = result.measurement_spans(show_pad=options["trend"]["pad"], show_lot=options["trend"]["lot"])
                        axis.setToolTip(" · ".join(label for _, _, label in axis.spans))
                        axis.refresh()
        for child in self._stage_windows:
            self._offer_plot_labels(child)
        for block in blocks if trend_changed else ():
            self._expand_parameter_group(block)
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _offer_plot_labels(self, workspace):
        for name, attribute in (("trend", "sequence_page"), ("map", "plot_page"), ("radius", "radius_page")):
            page = getattr(workspace, attribute, None)
            if page is not None:
                page.set_identity_labels(self._plot_label_options[name])

    def manage_groups(self):
        plan = self.result.group_plan if self.result is not None else None
        if plan is None or not plan.enabled:
            QMessageBox.warning(self, "Groups unavailable", "Enable Head groups or Mark and enter the paired data first.")
            return
        dialog = CombinedGroupDialog(plan, self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        groups = deepcopy(dialog.groups)
        show_wafer_groups = sorted(dialog.show_wafer_groups)
        dialog.deleteLater()
        if accepted:
            for state in (self.group_controls.state, self.group_controls.state["applied"]):
                state["combined_groups"] = deepcopy(groups)
                state["show_wafer_groups"] = show_wafer_groups.copy()
            self.group_controls.refresh()
            self._stage_sync_inputs = None
            try:
                self.run_analysis(apply_groups=False)
            except ValueError as error:
                QMessageBox.warning(self, "Cannot plot Groups", str(error))

    def selection_script(self, *, spectra=False):
        from .data_selection import selection_frame
        from .match_groups import GroupPlan, normalized
        from .selection_script import export_script, selection_view
        raw = self._effective_raw_frame()
        if raw.empty:
            raise ValueError("The Match Workbook has no Raw Data to copy a selection from.")
        reference = (self._matching_reference(strict=True) if self.workbook_type == "type2"
                     else self.reference_frame if len(self.reference_frame) == len(raw) else None)
        flags = self.group_controls.order_model.flags_frame(len(raw))
        plan = GroupPlan(raw, flags, self.group_controls.state, reference)
        frame = selection_frame(plan)
        if spectra:
            # Keep the WKB participation calculation, but address the original SME.
            literal = self._active_raw_frame()
            for column in literal:
                if normalized(column) == "waferid":
                    frame[f"Raw Data / {column}"] = literal[column].to_numpy()
        return export_script(frame, {"checked": list(plan.included_rows),
                             **selection_view(plan.state["data_selection"])})

    def _chart_records(self):
        from .match_groups import row_ids

        stage = self.result_mode.currentText()
        return tuple((stage, key) for key in row_ids(self._effective_raw_frame()))

    def _change_chart_checks(self, rows, checked):
        from .match_groups import applied_state, missing_excluded_records, participation_ids, row_ids

        if self.result is None:
            return set()
        raw = self._effective_raw_frame()
        controls = self.group_controls
        state = applied_state(controls.state)
        previous = state["data_selection"]
        identifiers = participation_ids(raw, previous)
        excluded = set((previous or {}).get("excluded", ()))
        if previous is None:
            included = set(self.result.group_plan.point_selected_rows if self.tem.active else self.result.source_rows)
            excluded.update(key for row, key in enumerate(identifiers) if row not in included)
        changed = {row for row in rows if 0 <= row < len(raw) and (identifiers[row] in excluded) == checked}
        if not changed:
            return set()
        records = [{"key": key, "id": identifier} for key, identifier in zip(row_ids(raw), identifiers)]
        records += missing_excluded_records(previous, records)
        keys = {identifiers[row] for row in changed}
        excluded = excluded - keys if checked else excluded | keys
        selection = {**(previous or {}), "records": records, "excluded": sorted(excluded)}
        try:
            with self._analysis_progress.display("Updating selected measurements…") as progress:
                self._apply_data_selection(selection, progress)
        except ValueError as error:
            self._set_status(str(error), warning=True)
            return set()
        return changed

    def select_analysis_data(self):
        from .match_groups import GroupPlan
        try:
            raw = self._effective_raw_frame()
            if raw.empty or (self.workbook_type == "type1" and len(raw) != len(self.reference_frame)):
                raise ValueError("Enter row-aligned Reference and Raw Data first.")
            plan = GroupPlan(raw, self.group_controls.order_model.flags_frame(len(raw)),
                             self.group_controls.state, self._matching_reference(strict=True))
            dialog = DataSelectionDialog(plan, self, apply_selection=self._apply_data_selection)
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
        except ValueError as error:
            QMessageBox.warning(self, "Cannot select analysis data", str(error))

    def _apply_data_selection(self, selection, progress):
        controls = self.group_controls
        previous = tuple(state["data_selection"] for state in (controls.state, controls.state["applied"]))
        was_busy = getattr(self, "_foreground_workbook_operation", False)
        self._foreground_workbook_operation = True
        try:
            self._prepare_data_selection(selection, progress)
        except ValueError:
            for state, selected in zip((controls.state, controls.state["applied"]), previous):
                state["data_selection"] = selected
            controls.refresh()
            self._refresh_group_projection()
            raise
        finally:
            self._foreground_workbook_operation = was_busy

    def _prepare_data_selection(self, selection, progress):
        from .match_groups import GroupPlan

        controls = self.group_controls
        live_raw, live_reference = controls.raw, controls.reference
        raw, reference = live_raw.copy(), live_reference.copy()
        flags = controls.order_model.flags_frame(len(raw))
        state = copy_group_state({key: value for key, value in controls.state.items() if key != "applied"})
        state["data_selection"] = deepcopy(selection)
        # Prepare the draft projection before committing the selection. The
        # normal refresh can reuse it when the tables and settings match.
        draft = progress.compute(lambda: GroupPlan(raw, flags, state, reference))
        draft.raw, draft.reference = live_raw, live_reference
        for config in (controls.state, controls.state["applied"]):
            config["data_selection"] = deepcopy(selection)
        controls._source_plans.append((live_reference, live_raw, state, draft))
        self._selection_columns_missing = set()
        controls.refresh()
        self._stage_sync_inputs = None
        self.run_analysis(apply_groups=False, progress=progress)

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
        self._schedule_spectra_info_refresh()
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
        if self.tem.active:
            self._analysis_current = False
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
        if hasattr(self, "order_stack"):
            self._refresh_mark2_table()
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

        inputs = QSplitter(Qt.Orientation.Horizontal)
        self.inputs_splitter = inputs
        (self.order_card, self.order_view, self.order_source,
         self.order_duplicate_banner) = self._table_card(
            "Order", "-1 = Unknown; 0 and 1 use your head names. Blank = not provided.",
            self.group_controls.order_model)
        self.confirm_mark2_button = QPushButton("Confirm binding")
        self.confirm_mark2_button.setToolTip("Bind the pasted labels to the active Raw Data in its original row order.")
        self.confirm_mark2_button.clicked.connect(self._confirm_mark2_binding)
        self.mark2_card, self.mark2_view, self.mark2_source, _ = self._table_card(
            "Mark2", "Paste the Mark2 label headers and values in the active Raw Data's original row order.\n"
            "Click Confirm binding, then choose the plot hierarchy in Groups → Manage groups Mark2.",
            self.mark2_model, action=self.confirm_mark2_button)
        guide = _label("Paste labels in Raw Data's original row order.", "hint")
        guide.setWordWrap(True)
        self.mark2_card.layout().insertWidget(1, guide)
        self.mark2_model.changed.connect(self._refresh_mark2_size)
        self.order_stack = QStackedWidget()
        self.order_stack.addWidget(self.order_card)
        self.order_stack.addWidget(self.mark2_card)
        (self.reference_card, self.reference_view, self.reference_source,
         self.reference_duplicate_banner) = self._table_card(
            "Reference", "Paste the prepared table first.", self.reference_model
        )
        (self.raw_card, self.raw_view, self.raw_source,
         self.raw_duplicate_banner) = self._table_card(
            "Raw Data", "Rows are matched to Reference from top to bottom.", self.raw_model
        )
        inputs.addWidget(self.order_stack)
        self.reference_view.customContextMenuRequested.connect(self.tem.table_menu)
        inputs.addWidget(self.reference_card)
        inputs.addWidget(self.raw_card)
        inputs.setSizes([280, 570, 650])
        inputs.setChildrenCollapsible(False)
        inputs.setMinimumHeight(280)
        from .floating_editor import FloatingEditor
        self.raw_floating_editor = FloatingEditor(self, self.raw_card, self.raw_view, inputs)
        for card in (self.order_stack, self.reference_card, self.raw_card):
            card.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
            )
        inputs.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.mapping_card = QFrame(objectName="panel")
        self.mapping_card.setMinimumHeight(170)
        mapping_outer = QVBoxLayout(self.mapping_card)
        mapping_outer.setContentsMargins(16, 14, 16, 12)
        self.matching_settings_bar = QWidget()
        self.matching_settings_bar.hide()
        self.matching_settings_bar_layout = QHBoxLayout(self.matching_settings_bar)
        self.matching_settings_bar_layout.setContentsMargins(0, 0, 0, 0)
        self.matching_settings_toggle = QCheckBox("Expand matching settings")
        self.matching_settings_toggle.setChecked(True)
        self.matching_settings_toggle.setToolTip(
            "Hide matching fields and parameter mappings to prevent accidental edits. Analysis keeps the current settings.")
        self.matching_settings_toggle.toggled.connect(self._matching_settings_expansion_changed)
        self.matching_settings_bar_layout.addWidget(self.matching_settings_toggle)
        self.matching_settings_bar_layout.addStretch()
        mapping_outer.addWidget(self.matching_settings_bar)
        self.matching_settings_body = QWidget()
        mapping_layout = QVBoxLayout(self.matching_settings_body)
        mapping_layout.setContentsMargins(0, 0, 0, 0)
        mapping_outer.addWidget(self.matching_settings_body, 1)
        self.matching_conditions = MatchingConditions(self)
        self.matching_conditions.changed.connect(self._matching_conditions_changed)
        self.matching_conditions.hide()
        mapping_layout.addWidget(self.matching_conditions)
        heading = QHBoxLayout()
        self.mapping_heading_layout = heading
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
        self.mapping_table = QTableWidget(0, MAPPING_UNIT_COLUMN + 1)
        attach_copy_feedback(self.mapping_table)
        self.mapping_table.setHorizontalHeaderLabels([
            "Use", "Parameter", "Reference column", "Raw Data column",
            "Slope", "Intercept", "R²", "Valid pairs", "Match type", "Result mode",
            "Bias limit ±", "Bias out of range", "Die Map", "Unit",
        ])
        self.mapping_table.verticalHeader().setVisible(False)
        self.mapping_table.setAlternatingRowColors(True)
        self.mapping_table.setItemDelegateForColumn(0, _DrawCellDelegate(self.mapping_table))
        header = self.mapping_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((52, 150, 180, 210, 100, 100, 90, 95, 100, 105, 185, 150, 145)):
            self.mapping_table.setColumnWidth(column, width)
        self.mapping_table.setColumnWidth(MAPPING_UNIT_COLUMN, 100)
        header.moveSection(header.visualIndex(MAPPING_UNIT_COLUMN), 4)
        self.mapping_table.itemChanged.connect(self._mapping_item_changed)
        self.mapping_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.mapping_table.customContextMenuRequested.connect(self._mapping_context_menu)
        self.mapping_table.setToolTip("Right-click a row to Delete that mapping. Source measurements stay unchanged.")
        mapping_layout.addWidget(self.mapping_table, 1)
        mapping_layout.addSpacing(1)
        mapping_footer = QHBoxLayout()
        self.mapping_size = _label("", "hint")
        mapping_footer.addWidget(self.mapping_size)
        mapping_footer.addStretch()
        self.tem_errors = QCheckBox("Show TEM Error Bars")
        self.tem_errors.setToolTip("Show TEM error bars in Trend. TEM Radius has its own Plot Settings.")
        self.tem_errors.toggled.connect(self.tem.set_show_errors)
        self.tem_errors.hide()
        mapping_footer.addWidget(self.tem_errors)
        mapping_layout.addLayout(mapping_footer)
        self.card_source_controls = CardSourceControls(self)
        mapping_layout.addWidget(self.card_source_controls)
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
        self._setup_handles = (self.setup_splitter.handle(1), self.setup_splitter.handle(2))
        self._setup_drag = None
        for handle in self._setup_handles:
            handle.installEventFilter(self)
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
        for view, table in ((self.order_view, "order"), (self.reference_view, "reference"), (self.raw_view, "raw")):
            self.group_controls.attach_header(view, table)
        return page

    def _table_card(self, title, subtitle, model, *, action=None):
        card = QFrame(objectName="sheetCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 12)
        heading = QHBoxLayout()
        guidance = subtitle
        if isinstance(model, SheetModel):
            guidance += ("\nRow 1 = headers · Ctrl+V paste · Ctrl+Shift+V replace table"
                         " · Ctrl+Z undo.")
        label = help_title_label(title, guidance)
        if model is self.reference_model:
            self.reference_title = label
        heading.addWidget(label)
        heading.addStretch()
        if action is not None:
            heading.addWidget(action)
        layout.addLayout(heading)
        if isinstance(model, SheetModel):
            view = SheetView(model)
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
        wafer_page_layout = QVBoxLayout(self.wafer_groups_widget)
        wafer_page_layout.setContentsMargins(0, 0, 0, 0)
        self.metrics_group_bar = QWidget()
        self.metrics_group_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        metrics_group_layout = QHBoxLayout(self.metrics_group_bar)
        metrics_group_layout.setContentsMargins(0, 0, 0, 0)
        metrics_group_layout.addWidget(QLabel("Classify by"))
        self.metrics_group_combo = QComboBox()
        self.metrics_group_combo.setMinimumWidth(220)
        self.metrics_group_combo.setToolTip("Classify by Wafer ID, full wafer identity, or imported Mark2 labels.")
        metrics_group_layout.addWidget(self.metrics_group_combo)
        metrics_group_layout.addWidget(QLabel("Values"))
        self.metrics_value_combo = QComboBox()
        self.metrics_value_combo.addItem("PMISH", "raw")
        self.metrics_value_combo.addItem("PMISH+Card", "card")
        self.metrics_value_combo.setToolTip("Mean, Mean Bias and STD use the selected values. PMISH+Card uses the overall Card.")
        metrics_group_layout.addWidget(self.metrics_value_combo)
        metrics_chart_button = QToolButton()
        metrics_chart_button.setText("Statistics charts")
        metrics_chart_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        metrics_chart_menu = QMenu(metrics_chart_button)
        self.metrics_chart_actions = {}
        for key, (title, _columns, _colors) in METRIC_PLOTS.items():
            action = metrics_chart_menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(key in DEFAULT_METRIC_PLOTS)
            action.toggled.connect(self._metrics_charts_changed)
            self.metrics_chart_actions[key] = action
        metrics_chart_button.setMenu(metrics_chart_menu)
        metrics_group_layout.addWidget(metrics_chart_button)
        self.metrics_value_combo.currentIndexChanged.connect(self._metrics_display_changed)
        metrics_group_layout.addStretch()
        wafer_page_layout.addWidget(self.metrics_group_bar)
        self.wafer_groups_layout = QVBoxLayout()
        wafer_page_layout.addLayout(self.wafer_groups_layout)
        self.wafer_groups_layout.setContentsMargins(0, 0, 0, 0)
        self.wafer_groups_layout.setSpacing(16)
        self.wafer_groups_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty_wafer_hint = _label("", "hint")
        self.wafer_groups_layout.addWidget(self.empty_wafer_hint)
        self.results_tabs.addTab(self.wafer_groups_widget, "Single-Wafer metrics")
        self.match_statistics_page = MatchWaferStatisticsPage()
        self.match_statistics_page.layout_changed.connect(self._match_statistics_layout_changed)
        self.results_tabs.addTab(self.match_statistics_page, "Wafer Mean / Sigma")
        self.group_plot_page = GroupPlotPage(self)
        # Until its tab is added the page has no layout slot; an unparented
        # child would otherwise float at the window's top-left over the menu bar.
        self.group_plot_page.hide()
        self.results_tabs.currentChanged.connect(self._refresh_visible_wafer_metrics)
        self.metrics_group_combo.currentIndexChanged.connect(self._metrics_group_changed)
        self.metrics_group_combo.activated.connect(self._edit_metrics_classification)
        layout.addWidget(self.results_tabs, 1)
        panel.setMinimumHeight(520)
        return panel

    def _expand_sequence_plots(self, *_):
        self._refresh_collected_trends()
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
        group["plot_area"].set_sequence_expanded(enabled)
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
        if (result.group_plan.enabled or result.group_plan.mark2_enabled or collect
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
        if self.results_tabs.currentWidget() is self.match_statistics_page:
            if self.match_statistics_page._dirty:
                self.match_statistics_page.render()
            return
        if self.results_tabs.currentWidget() is not self.wafer_groups_widget or self.result is None:
            return
        for parameter, group in self.plot_groups.items():
            if group.get("wafer_metrics_pending"):
                self._draw_wafer_metrics(parameter, group)
        self._resize_results_for_plot_groups()

    def _metrics_mark2_columns(self):
        plan = self.result.group_plan if self.result is not None else None
        if self.workbook_type == "type2" and plan is not None and plan.mark2_enabled:
            return plan.state["mark2"]["columns"]
        return []

    def _active_metrics_group_field(self):
        if self._metrics_group_field in self._metrics_mark2_columns():
            return self._metrics_group_field
        return None

    def _active_metrics_custom_fields(self):
        columns = self._metrics_mark2_columns()
        if (self._metrics_custom_enabled and columns
                and all(field is None or field in columns for field in self._metrics_custom_fields)):
            return self._metrics_custom_fields
        return ()

    def _sync_metrics_group_choices(self):
        plan = self.result.group_plan if self.result is not None else None
        fields = self._metrics_mark2_columns()
        active_field = self._active_metrics_group_field()
        custom_fields = self._active_metrics_custom_fields()
        with QSignalBlocker(self.metrics_group_combo):
            self.metrics_group_combo.clear()
            self.metrics_group_combo.addItem("Wafer only")
            self.metrics_group_combo.addItem("Wafer / Lot / PAD")
            for field in fields:
                self.metrics_group_combo.addItem(f"Mark2 · {field}", field)
            if fields:
                self.metrics_group_combo.addItem("Custom classification…", _CUSTOM_METRICS_CHOICE)
            if custom_fields:
                active_index = self.metrics_group_combo.count() - 1
            elif active_field is not None:
                active_index = fields.index(active_field) + 2
            else:
                active_index = int(not self._metrics_wafer_only)
            self.metrics_group_combo.setCurrentIndex(active_index)
        for group in self.plot_groups.values():
            if (group.get("metrics_source_plan") is not plan
                    or group.get("metrics_group_field") != active_field
                    or group.get("metrics_custom_fields") != custom_fields
                    or group.get("metrics_wafer_only") != (not custom_fields and active_field is None and self._metrics_wafer_only)):
                group["wafer_metrics_pending"] = True

    def _metrics_plot_checks(self):
        stage = self.workbook.result_mode
        custom_fields = self._active_metrics_custom_fields()
        if custom_fields:
            key = json.dumps(custom_fields, ensure_ascii=False)
            return self._custom_metrics_checks.setdefault(stage, {}).setdefault(key, {})
        field = self._active_metrics_group_field()
        if field is None:
            checks = self._wafer_only_checks if self._metrics_wafer_only else self._single_wafer_checks
            return checks.setdefault(stage, {})
        return self._mark2_metrics_checks.setdefault(stage, {}).setdefault(field, {})

    def _metrics_group_changed(self, index):
        field = self.metrics_group_combo.currentData()
        if field == _CUSTOM_METRICS_CHOICE:
            return  # The activated signal also handles opening the current custom choice.
        self._metrics_custom_enabled = False
        self._metrics_group_field = field
        self._metrics_wafer_only = index != 1
        self._metrics_display_changed()
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _edit_metrics_classification(self, index):
        if self.metrics_group_combo.itemData(index) != _CUSTOM_METRICS_CHOICE:
            return
        dialog = MetricsClassificationDialog(self._metrics_mark2_columns(), self._metrics_custom_fields, self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if accepted:
            self._metrics_custom_fields = metric_hierarchy_fields(dialog.fields.selection())
            self._metrics_custom_enabled = True
            self._metrics_group_field = None
            self._metrics_wafer_only = True
        dialog.deleteLater()
        self._sync_metrics_group_choices()
        if accepted:
            self._metrics_display_changed()
            self.document.refresh_identity()

    def _metrics_display_changed(self, *_args):
        if self.result is not None:
            for parameter, group in self.plot_groups.items():
                self._draw_wafer_metrics(parameter, group)
            self._resize_results_for_plot_groups()

    def _metrics_charts_changed(self, *_args):
        for group in self.plot_groups.values():
            if "wafer_summary" in group:
                self._draw_wafer_metric_charts(group)
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _selected_metrics_charts(self):
        return tuple(key for key, action in self.metrics_chart_actions.items() if action.isChecked())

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
                order = self._metrics_plot_checks()[name]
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
        plot = plot_class(background=None, frame_tick_length=3)
        plot.showGrid(x=True, y=True, alpha=0.18)
        plot.setLabel("bottom", bottom)
        plot.setLabel("left", left)
        plot.setToolTip(
            "Ctrl+scroll to zoom · Drag a box to zoom · Right-drag to pan · "
            "Ordinary scrolling moves the page · "
            "Double-click to fit this plot"
        )
        plot_item = plot.getPlotItem()
        plot_item.layout.setRowFixedHeight(0, _MatchPlotWidget.HEADER_HEIGHT)
        view = plot_item.getViewBox()
        view.setMouseMode(pg.ViewBox.RectMode)
        frame_pen = pg.mkPen(plot.palette().color(plot.foregroundRole()))
        view.setBorder(None)
        for axis_name in ("top", "right", "bottom", "left"):
            axis = plot_item.getAxis(axis_name)
            axis.setPen(frame_pen)
            axis.setTextPen(frame_pen)
        plain_y_axes(plot)
        return plot

    def paste_reference(self):
        try:
            self.set_reference_frame(clipboard_frame(QApplication.clipboard().text()), "Clipboard")
        except Exception as error:
            QMessageBox.warning(self, "Reference", str(error))

    def paste_raw(self):
        try:
            self.set_raw_frame(clipboard_frame(QApplication.clipboard().text()), "Clipboard",
                               report_paste=True)
        except Exception as error:
            QMessageBox.warning(self, "Raw Data", str(error))

    def set_reference_frame(self, frame, source="Reference"):
        if not isinstance(frame, pd.DataFrame) or len(frame) > MAX_ROWS:
            self._validate_input_frame(frame, "Reference")
        source_frame = frame.reset_index(drop=True)
        frame = self._analysis_input_frame(source_frame)
        self._validate_input_frame(frame, "Reference")
        view_state = self._capture_setup_view_state()
        mapping_state = self._mapping_state()
        self.reference_frame = frame.reset_index(drop=True)
        self._load_input_sheet(self.reference_model, source_frame)
        if self.tem.active:
            self.tem.refresh(edited=True)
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
        frame = self._analysis_input_frame(source_frame)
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

    def _load_input_sheet(self, model, frame, *, report_paste=False, prepared=None):
        self._loading_input_sheets = True
        try:
            if prepared is not None:
                model._linked_prepared_load = prepared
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
                state.get("enabled") or state.get("mark_enabled") or state.get("mark2_enabled")
                or state.get("data_selection") is not None for state in states)
            document = model._document_view()
            headers = model.headers()
            if preserve_rows:
                # Keep literal named headers and source rows for participation;
                # unnamed, populated columns use the existing spreadsheet alias.
                headers = [name if str(name).strip() else headers[column]
                           for column, name in enumerate(document.columns)]
            frame = self._analysis_input_frame(document, headers=headers, preserve_rows=preserve_rows,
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
            if self.tem.active and not error:
                self.tem.refresh(edited=True)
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
        if (name != "reference" and frame is self._active_raw_frame()
                and changed and all(row == 0 for row, _ in changed)
                and len(previous_raw.columns) == len(frame.columns) == len(document.columns)):
            # A literal header edit renames the same source column; it must not
            # strand a valid mapping on a header that no longer exists.
            renamed = {previous_raw.columns[column]: frame.columns[column] for _, column in changed
                       if column < len(frame.columns)}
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
            if name != "reference" and changed and any(row == 0 for row, _ in changed):
                for mapping in mapping_state:
                    if mapping["raw_column"] in frame.columns:
                        continue
                    reference = mapping["reference_column"]
                    base = reference[:-len(" Reference")].strip() if reference.lower().endswith(" reference") else reference
                    candidates = {column for column in (reference, base) if column in frame.columns}
                    if len(candidates) == 1:
                        mapping["raw_column"] = candidates.pop()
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

    def _effective_raw_frame(self, raw=None, *, strict=True):
        from .wafer_id_mapping import apply
        source = self._active_raw_frame() if raw is None else raw
        if self.workbook_type != "type2":
            return source
        for frame, result in self._wafer_mapping_cache:
            if frame is source:
                return result
        try:
            result = apply(source, self.wafer_id_mapping)
        except ValueError:
            if strict:
                raise
            return source
        self._wafer_mapping_cache = [(source, result), *self._wafer_mapping_cache[:3]]
        return result

    def set_wafer_id_mapping(self, state):
        """Validate before installing; failed imports leave the previous mapping intact."""
        from .wafer_id_mapping import apply, config, original_raw
        if self.workbook_type != "type2":
            raise ValueError("Wafer ID mapping is available only for Type2 workbooks.")
        state = config(state)
        for source in (self.raw_frame, self.final_match_frame):
            apply(source, state, source_only=True)
        # Saved Map/Dynamic snapshots may already carry the previous alias.
        # Recover their source IDs before replacing or clearing that alias.
        if self.wafer_id_mapping["records"]:
            for name in ("preview_frame", "final_frame", "preview_map_frame", "final_map_frame",
                         "preview_dynamic_frame", "final_dynamic_frame"):
                frame = getattr(self, name)
                if frame is not None:
                    try:
                        setattr(self, name, original_raw(apply(frame, self.wafer_id_mapping)))
                    except ValueError:
                        pass  # Independent data with different source identities.
        self.wafer_id_mapping = deepcopy(state)
        self._wafer_mapping_revision += 1
        self._wafer_mapping_cache.clear()
        self._result_cache.clear()
        self._stage_sync_inputs = None
        self.reset_wafer_mapping_action.setEnabled(bool(state["records"]))
        self._analysis_input_changed()
        try:
            mappings = self.selected_mappings()
        except ValueError:
            mappings = ()
        if not self._active_raw_frame().empty and not self.reference_frame.empty and mappings:
            self.run_analysis()
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def paste_wafer_id_list(self):
        from .wafer_id_mapping import list_source_wafer_ids, mapping_from_wafer_id_list
        from .wafer_id_mapping_ui import WaferIdListDialog

        if self.workbook_type != "type2":
            return
        sources = (self.raw_frame, self.final_match_frame)
        try:
            source_ids = list_source_wafer_ids(sources)
            if not source_ids:
                raise ValueError("Paste Raw Data with Wafer IDs before applying a Wafer ID list.")
        except ValueError as error:
            QMessageBox.warning(self, "Cannot paste Wafer ID list", str(error))
            return

        def apply_aliases(aliases):
            self.set_wafer_id_mapping(mapping_from_wafer_id_list(aliases, sources))

        dialog = WaferIdListDialog(source_ids, apply_aliases, self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.statusBar().showMessage("Wafer ID list applied.", 10000)
        finally:
            dialog.deleteLater()

    def import_wafer_id_mapping(self):
        if self._active_raw_frame().empty:
            QMessageBox.warning(self, "Cannot import Wafer ID mapping", "Paste Raw Data before importing its Wafer ID mapping.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import wafer ID mapping", "", "Excel workbook (*.xlsx *.xlsm)")
        if not path:
            return
        try:
            from .wafer_id_mapping import import_excel
            self.set_wafer_id_mapping(import_excel(path))
        except (ValueError, OSError, KeyError) as error:
            QMessageBox.warning(self, "Cannot import Wafer ID mapping", str(error))
        else:
            self.statusBar().showMessage(f"Wafer ID mapping imported: {path}", 10000)

    def export_wafer_id_mapping(self):
        if self.workbook_type != "type2":
            return
        if not self.wafer_id_mapping["records"] and self._active_raw_frame().empty:
            QMessageBox.warning(self, "Cannot export Wafer ID mapping", "Paste Raw Data before exporting a Wafer ID mapping template.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export wafer ID mapping", "Wafer_ID_mapping.xlsx", "Excel workbook (*.xlsx)")
        if not path:
            return
        try:
            from .wafer_id_mapping import export_excel
            saved = export_excel(path, self.wafer_id_mapping, self._active_raw_frame())
        except Exception as error:
            QMessageBox.warning(self, "Cannot export Wafer ID mapping", str(error))
        else:
            self.statusBar().showMessage(f"Wafer ID mapping exported: {saved}", 10000)

    def reset_wafer_id_mapping(self):
        try:
            self.set_wafer_id_mapping(None)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot reset Wafer ID mapping", str(error))
        else:
            self.statusBar().showMessage("Wafer ID mapping reset; processing uses the original Raw Wafer IDs.", 10000)

    def _sync_selection_to_raw(self, previous_raw, *, preserve_positions=False):
        """Keep the applied Data selection when the Raw Data table is replaced.

        Rows keep their record identity when it survives; rows that no longer
        match one fall back to the previous participation at the same position,
        so pasting a corrected table does not silently select everything again.
        """
        from .match_groups import participation_ids, reuse_row_ids, row_ids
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
                    reserved = {by_key[key] for key in new_keys if key in by_key}
                    used = set()
                    records = []
                    for position, key in enumerate(new_keys):
                        identifier = (old_ids[position] if position < len(old_ids) else None) if positional else by_key.get(key)
                        if identifier in used:
                            identifier = None
                        if identifier is None and position < len(old_ids):
                            candidate = old_ids[position]
                            if candidate not in used and candidate not in reserved:
                                identifier = candidate
                        identifier = identifier or uuid4().hex
                        used.add(identifier)
                        records.append({"key": key, "id": identifier})
                selection["records"] = [dict(record) for record in records]
                known = {record["id"] for record in records}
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

    def _refresh_group_projection(self):
        controls = self.group_controls
        controls.set_sources(self._matching_reference(), self._effective_raw_frame(strict=False))
        self._refresh_mark2_table()
        self.card_source_controls.refresh()
        plan = controls.plan
        selection = controls.state.get("applied", controls.state).get("data_selection") or {}
        hide = bool(selection.get("hide_excluded"))
        projected = plan is not None and bool(hide or controls.state["filters"] or controls.state["sort"])
        rows = plan.display_rows if projected else None
        if projected and hide:
            included = set(plan.included_rows)
            rows = tuple(row for row in rows if row in included)
        mode = self.result_mode.currentText().lower()
        for name, view, source in (("reference", self.reference_view, self.reference_model),
                                   (mode, self.raw_view, self.final_raw_model if mode == "final" else self.raw_model),
                                   ("order", self.order_view, controls.order_model)):
            proxy = self._group_proxies[name]
            local_projection = projected and not (self.workbook_type == "type2" and name == "reference")
            proxy.set_rows(rows if local_projection else None)
            model = proxy if local_projection else source
            if view.model() is not model:
                view.setModel(model)
        self._refresh_table_sizes()
        self.group_settings_action.setEnabled(True)
        index = self.results_tabs.indexOf(self.group_plot_page)
        # Mark alone groups a workbook without TestFlags, so the tab follows the
        # resolved plan instead of the Head-groups switch.
        grouped = bool(plan is not None and plan.enabled)
        if grouped and index < 0:
            self.results_tabs.addTab(self.group_plot_page, "Group plots")
        elif not grouped and index >= 0:
            self.results_tabs.removeTab(index)
            self.group_plot_page.hide()

    def _group_controls_changed(self):
        if self._loading_input_sheets:
            return
        self._analysis_current = False
        self._refresh_group_projection()
        self._group_only_pending = self.result is not None
        self._mark_bias_maps_stale()
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _toggle_multi_scatter(self, enabled):
        stage = self.result_mode.currentText().lower()
        if enabled:
            self._multi_scatter_stages.add(stage)
        else:
            self._multi_scatter_stages.discard(stage)
        if self._analysis_current and self.result is not None and self.result.result_mode == stage:
            for parameter, group in self.plot_groups.items():
                if "source_data" in group:
                    self._draw_match_scatter(parameter, group, group["source_data"])
        self.document.refresh_identity()

    def _scatter_scope(self):
        stage = self.workbook.result_mode
        source = self.workbook.card_sources[stage]
        if (self.workbook.workbook_type == "type2" and stage in self._multi_scatter_stages
                and source["mode"] == "group"):
            return source["scope"]
        return None

    def _card_source_changed(self, source):
        stage = self.result_mode.currentText().lower()
        if source == self._card_sources[stage]:
            return
        self._card_sources[stage] = source
        self._cancel_main_plot_refresh()
        self._cancel_linked_refresh()
        self._raw_keyboard_timer.stop()
        self._auto_run_pending = False
        self._pending_auto_view_state = None
        self._analysis_current = False
        self._group_only_pending = False
        self._clear_mapping_results()
        self.card_source_controls.refresh()
        if self.tem.active:
            self._analysis_input_changed()
        else:
            self._set_status("Card source changed. Run analysis to apply.", warning=True)
        self.document.refresh_identity()

    def _refresh_mark2_size(self):
        rows, _ = self.mark2_model.document_shape()
        raw = self._active_raw_frame()
        self.mark2_source.setText(f"{rows:,} label rows · {len(raw):,} Raw Data rows")

    def _refresh_mark2_table(self):
        enabled = self.workbook_type == "type2" and self.group_controls.state["mark2_enabled"]
        self.plot_labels_menu.setEnabled(not enabled)
        self.manage_groups_action.setEnabled(not enabled)
        self.order_stack.setCurrentWidget(self.mark2_card if enabled else self.order_card)
        if not enabled:
            return
        raw = self._active_raw_frame()
        state = self.group_controls.state["mark2"]
        previous = self._mark2_table_inputs
        if previous is not None:
            previous_raw, previous_headers, previous_records = previous
            if state["records"] is previous_records and tuple(state["columns"]) == previous_headers:
                if raw is previous_raw or not self.mark2_model.undo.isClean():
                    self._refresh_mark2_size()
                    return
        try:
            frame = labels_table(raw, state)
        except ValueError:
            # Imported identities may only be present in the other stage.
            frame = pd.DataFrame("", index=range(len(raw)), columns=state["columns"])
        self.mark2_model.load(frame)
        self._mark2_table_inputs = raw, tuple(state["columns"]), state["records"]
        self._refresh_mark2_size()

    def _confirm_mark2_binding(self):
        controls = self.group_controls
        if self.workbook_type != "type2" or not controls.state["mark2_enabled"]:
            return
        commit_editors(self)
        try:
            raw = self._active_raw_frame()
            model = self.final_raw_model if self.result_mode.currentText().lower() == "final" else self.raw_model
            if model.document_shape()[0] != len(raw):
                raise ValueError("Fix the active Raw Data table before binding Mark2 labels.")
            state = bind_labels(raw, self.mark2_model.document_frame(), controls.state["mark2"])
        except ValueError as error:
            QMessageBox.warning(self, "Cannot bind Mark2 labels", str(error))
            return
        self._apply_mark2_settings(state, require_ready=True)

    def _refresh_table_sizes(self):
        from .sheet import table_size_text
        plan = self.group_controls.plan
        raw = self.final_raw_model if self.result_mode.currentText().lower() == "final" else self.raw_model
        for label, view, source in (
                (self.order_source, self.order_view, self.group_controls.order_model),
                (self.reference_source, self.reference_view, self.reference_model),
                (self.raw_source, self.raw_view, raw)):
            if view is self.order_view:
                rows = len(plan.raw) if plan is not None else max(source.document_shape()[0], raw.document_shape()[0])
                columns = 4
            else:
                rows, columns = source.document_shape()
            projected = getattr(view.model(), "rows", None)
            visible = sum(0 < row <= rows for row in projected) if projected is not None else None
            label.setText(table_size_text(rows, columns, visible_rows=visible))

    def _apply_group_clicked(self):
        controls = self.group_controls
        if (self.workbook_type == "type2" and controls.state["mark2_enabled"]
                and not controls.state["mark2"]["records"]):
            controls.accept_changes()
            self._analysis_current = False
            self._group_only_pending = False
            self._auto_run_enabled = False
            self._invalidate_analysis()
            self.group_plot_page.set_result(None)
            self._set_status("Paste labels into the Mark2 table and click Confirm binding, or import Excel.",
                             warning=True)
            self.group_settings_dialog.accept()
            return
        try:
            self.run_analysis()
        except ValueError as error:
            QMessageBox.warning(self, "Cannot apply group settings", str(error))
        else:
            self.group_settings_dialog.accept()

    def _import_group_frames(self, reference, raw, flags):
        # One explicit column-assignment import; never infer duplicate Ref/Raw columns.
        self._auto_run_pending = False
        self.set_reference_frame(reference, "Combined clipboard")
        self.set_raw_frame(raw, "Combined clipboard", report_paste=True)
        explicit = [ParameterMapping(str(column), str(column), str(column)) for column in reference
                    if column in raw and pd.to_numeric(reference[column], errors="coerce").notna().any()]
        if explicit:
            self._populate_mappings(explicit)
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

    def _schedule_spectra_info_refresh(self):
        for viewer in self._spectra_windows.values():
            viewer.schedule_spectra_info_refresh()

    def _analysis_input_changed(self, *_, view_state=None, prepare_groups=True):
        """Refresh valid post-run edits without blanking plots or layout first."""
        self._schedule_spectra_info_refresh()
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
            if follows and getattr(child, "_copy_from_wkb", True):
                self._set_child_refresh_pending(child, True)
        self._analysis_current = False
        self._group_only_pending = False
        self._mark_bias_maps_stale()
        if prepare_groups:
            self._refresh_group_projection()
        else:
            self._refresh_mark2_table()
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
        if self.raw_view.keyboard_editing:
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
        if self._analysis_progress_active:
            # A foreground analysis can be painting its progress while this
            # older timer fires. Its explicit run already covers the inputs.
            return
        if self._raw_keyboard_timer.isActive():
            return  # An older zero-delay callback cannot bypass the latest keys.
        if self.raw_view.keyboard_editing:
            self._raw_keyboard_timer.start()  # A modal paste-size decision is still open.
            return
        if not self._auto_run_pending:
            return  # An explicit analysis/export already covered this request.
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
            })
            unit = self.mapping_table.cellWidget(row, MAPPING_UNIT_COLUMN).currentData()
            if unit is not None:
                state[-1]["unit"] = unit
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
        """Ignore columns without measurements; never mutate the source sheet."""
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
        return table_size_text(len(frame), len(frame.columns))

    def _populate_mappings(self, selected=None):
        self._sync_matching_fields()
        selected_rows = _mapping_choice_rows(selected)
        raw_frame = self._active_raw_frame()
        self._mapping_schema = (tuple(self.reference_frame.columns), tuple(raw_frame.columns))
        manual = self.workbook_type == "type1" and self._manual_type1_mappings
        suggestions = () if manual else MatchWorkbook.suggest_mappings(self.reference_frame, raw_frame)
        suggestion_by_reference = {mapping.reference_column: mapping for mapping in suggestions}
        if self.workbook_type == "type2":
            id_fields = () if self.matching_keys.get("by_row") else self.matching_keys["reference"]
            raw_names = {}
            for name in raw_frame:
                raw_names.setdefault(str(name).strip().casefold(), []).append(name)
            for name in inspect_table(self.reference_frame)[2]:
                candidates = raw_names.get(str(name).strip().casefold(), [])
                if len(candidates) == 1 and name not in id_fields:
                    suggestion_by_reference.setdefault(name, ParameterMapping(str(name), str(name), str(candidates[0])))
        numeric_columns = set(inspect_table(self.reference_frame)[2])
        reference_columns = [
            str(column)
            for column in self.reference_frame.columns
            if column in numeric_columns
            or str(column).strip().lower().endswith(" reference")
        ]
        if self.workbook_type == "type2":
            reference_columns = [name for name in reference_columns if name not in id_fields]
        if self.tem.active:
            from .tem_match import parameters
            reference_columns = [c for c in parameters(self.reference_frame) if c not in id_fields
                                 and (c in reference_columns or self.reference_frame[c].replace("", pd.NA).isna().all())]
            for name in reference_columns:
                if name.casefold() in raw_names and len(raw_names[name.casefold()]) == 1:
                    suggestion_by_reference.setdefault(name, ParameterMapping(name, name, raw_names[name.casefold()][0]))
            self.tem.refresh()
        self._mapping_candidates = tuple(reference_columns)
        reference_columns = [column for column in reference_columns if column not in self._removed_mapping_columns]
        rows = [state for state in selected_rows if state["reference_column"] in reference_columns]
        if not manual:
            present = {state["reference_column"] for state in rows}
            rows.extend({"reference_column": column} for column in reference_columns if column not in present)
        self.mapping_table.blockSignals(True)
        self.mapping_table.setColumnHidden(MAPPING_UNIT_COLUMN, self.workbook_type == "type2")
        self.mapping_table.setRowCount(len(rows))
        error_choices = self.tem.error_choices() if self.tem.active else []
        for row, mapping_state in enumerate(rows):
            reference_column = mapping_state["reference_column"]
            default_name = (
                reference_column[:-len(" Reference")].strip()
                if reference_column.strip().lower().endswith(" reference")
                else reference_column.strip()
            )
            suggestion = suggestion_by_reference.get(reference_column)
            configured = bool(
                mapping_state
                and (
                    mapping_state.get("checked")
                    or mapping_state.get("raw_column")
                    or mapping_state.get("name", default_name) != default_name
                )
            )
            if not configured and suggestion is not None and mapping_state.get("auto_suggest", True):
                mapping_state = {
                    **(mapping_state or {}),
                    "checked": True,
                    "name": suggestion.name,
                    "raw_column": suggestion.raw_column,
                }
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
            if requested_raw in raw_frame.columns:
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
            if self.tem.active:
                raw_picker.setObjectName("temMappingPicker")
                for side in range(2):
                    column = MAPPING_UNIT_COLUMN + 1 + side
                    picker = self.tem.error_picker(reference_column, side, error_choices, column)
                    picker.setObjectName("temMappingPicker")
                    self.mapping_table.setCellWidget(row, column, picker)
                    self._mapping_cell_context_menu(picker)
            limit_cell = QWidget()
            limit_layout = QHBoxLayout(limit_cell)
            limit_layout.setContentsMargins(4, 0, 4, 0)
            limit_layout.setSpacing(4)
            show_limit = QCheckBox(objectName="showBiasLimit")
            show_limit.setToolTip("Show red dashed ±limit lines on this parameter's absolute Bias plot.")
            show_limit.setAccessibleName(f"Show Bias limit for {reference_column}")
            show_limit.setChecked(mapping_state.get("show_bias_limit", False))
            limit_spin = QDoubleSpinBox(objectName="biasLimit")
            limit_spin.setProperty("temMapping", self.tem.active)
            limit_spin.setDecimals(6)
            limit_spin.setRange(0, float(np.finfo(float).max))
            limit_spin.setSingleStep(.1)
            limit_spin.setKeyboardTracking(False)
            limit_spin.setValue(mapping_state.get("bias_limit") if mapping_state.get("bias_limit") is not None else self._default_bias_limit)
            unit_picker = ScrollSafeComboBox()
            unit_picker.addItem("Auto", None)
            for option in PARAMETER_UNITS:
                unit_picker.addItem(option, option)
            unit_picker.setCurrentIndex(unit_picker.findData(mapping_state.get("unit")))
            unit_picker.setAccessibleName(f"Unit for {reference_column}")
            unit_picker.setToolTip("Labels values without converting them. Auto uses the Reference column.")
            self.mapping_table.setCellWidget(row, MAPPING_UNIT_COLUMN, unit_picker)
            self._mapping_cell_context_menu(unit_picker)
            unit = bias_unit(reference_column, self.workbook_type, unit=unit_picker.currentData())
            limit_spin.setSuffix(f" {unit}" if unit else "")
            limit_spin.setToolTip("Count |Bias| > limit. Equal-to-limit and non-finite values are not counted.\n"
                                  "The checkbox controls only the red limit lines, not the count. Bias % is not used.")
            limit_spin.setAccessibleName(f"Bias limit for {reference_column}")
            limit_layout.addWidget(show_limit)
            limit_layout.addWidget(limit_spin, 1)
            self.mapping_table.setCellWidget(row, 10, limit_cell)
            self._mapping_cell_context_menu(limit_cell)
            limit_spin.valueChanged.connect(lambda _value, cell=limit_cell: self._bias_limit_changed(cell))
            show_limit.toggled.connect(lambda _checked, cell=limit_cell: self._bias_limit_changed(cell))
            unit_picker.currentIndexChanged.connect(
                lambda _index, reference=reference_column, picker=unit_picker, spin=limit_spin:
                    self._mapping_unit_changed(reference, picker, spin))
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
            button.clicked.connect(lambda _=False, row=row: self.show_bias_die_map(row))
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
        if column in present:
            base = column[:-len(" Reference")].strip() if column.strip().lower().endswith(" reference") else column.strip()
            names = {row["name"] for row in state}
            number = 2
            while f"{base} {number}" in names:
                number += 1
            state.append({"reference_column": column, "checked": False,
                          "name": f"{base} {number}", "raw_column": "", "auto_suggest": False})
        elif self.workbook_type == "type1" and self._manual_type1_mappings:
            state.append({"reference_column": column, "auto_suggest": False})
        self._removed_mapping_columns.discard(column)
        self._populate_mappings(state)
        self._analysis_input_changed()

    def _mapping_cell_context_menu(self, cell):
        for widget in (cell, *cell.findChildren(QWidget)):
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if (self.workbook_type == "type2" and watched in getattr(self, "_setup_handles", ())
                and self._drag_setup_handle(watched, event)):
            return True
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

    def _mapping_item_changed(self, item):
        if item is not None and item.column() == 0:
            self._sync_select_all_mappings()
        self._analysis_input_changed()

    def _mapping_unit_changed(self, reference, picker, spin):
        unit = bias_unit(reference, self.workbook_type, unit=picker.currentData())
        spin.setSuffix(f" {unit}" if unit else "")
        self._analysis_input_changed(prepare_groups=False)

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
        self._mark_bias_maps_stale()
        self.mapping_table.blockSignals(True)
        for row in range(self.mapping_table.rowCount()):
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
            for column, field in enumerate(fields, start=4):
                if field == "Bias limit":
                    continue
                item = self.mapping_table.item(row, column)
                value = None if summary is None else summary[field]
                if value is None or pd.isna(value):
                    text = ("N/A" if self.tem.active and summary is not None
                            and field in ("Slope", "Intercept", "R²") else "")
                elif isinstance(value, (float, np.floating)):
                    text = f"{float(value):.8g}"
                else:
                    text = str(value)
                item.setText(text)
                self._style_mapping_metric(item, field, value)
                if summary is not None and field in ("Slope", "Intercept", "R²", "Valid pairs"):
                    issue = self.result.card_issues.get(key[0])
                    if issue:
                        item.setToolTip(issue)
                if field == "Bias out of range" and summary is not None:
                    unit = "dimensionless" if summary["Bias unit"] == "1" else summary["Bias unit"]
                    suffix = f" {unit}" if unit else ""
                    item.setToolTip(f"|Bias| > {summary['Bias limit']:g}{suffix}; includes all finite analysis rows.\n"
                                    "Equal-to-limit and missing/non-finite values are not counted.")
        self.mapping_table.blockSignals(False)
        self._refresh_bias_maps()

    def _refresh_bias_maps(self):
        if (self.result is None or not self._analysis_current
                or self.result.result_mode != self.result_mode.currentText().lower()):
            self._mark_bias_maps_stale()
            return

        from .bias_die_map import bias_map_points, refresh_bias_map
        coordinate_error = ""
        try:
            points, _ = bias_map_points(self)
        except ValueError as error:
            points, coordinate_error = (), str(error)
        tooltip = ("Show out-of-range points on the Die Map." if points else coordinate_error
                   or "No usable XY coordinates in mm in Raw Data or matching spectra.")
        mappings = set(self.result.mapping_columns)
        for row in range(self.mapping_table.rowCount()):
            key = (self.mapping_table.item(row, 1).text().strip(), self.mapping_table.item(row, 2).text(),
                   self.mapping_table.cellWidget(row, 3).currentText())
            button = self.mapping_table.cellWidget(row, 12)
            checked = self.mapping_table.item(row, 0).checkState() == Qt.CheckState.Checked
            button.setEnabled(bool(points) and checked and key in mappings)
            button.setToolTip(tooltip)
        for parameter, window in self._bias_die_maps.items():
            if sip.isdeleted(window) or not window.isVisible() or parameter not in self.result.parameter_names:
                continue
            if coordinate_error:
                window.set_data((), checked_keys=())
                window.empty.setText(coordinate_error)
                window.statusBar().showMessage(coordinate_error)
            else:
                refresh_bias_map(self, window, parameter)

    def _mark_bias_maps_stale(self):
        self._bias_map_cache = None
        for row in range(self.mapping_table.rowCount()):
            button = self.mapping_table.cellWidget(row, 12)
            if button is not None:
                button.setEnabled(False)
                button.setToolTip("Run analysis to update the Die Map.")
        for window in self._bias_die_maps.values():
            if not sip.isdeleted(window):
                window.statusBar().showMessage("Analysis changed. Run analysis to update this Die Map.")

    def show_bias_die_map(self, row):
        button = self.mapping_table.cellWidget(row, 12)
        if button is None or not button.isEnabled():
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
        self._sync_metrics_group_choices()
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
        self.results_panel.setMinimumHeight(520)
        if self.workbook_type == "type2":
            self._size_type2_panels(*self.setup_splitter.sizes()[:2])
        else:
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
        self.match_statistics_page.clear()
        self.summary_model.set_frame(pd.DataFrame())
        self._show_empty_plot_hint("Settings changed. Run the analysis again.")
        self._clear_mapping_results()
        self.result_status.setText("Settings changed. Run the analysis again.")
        self._update_state()

    def _update_state(self, *_):
        if self.tem_radius and not self._analysis_current:
            self.tem_radius.refresh()
        has_reference = not self.reference_frame.empty
        if hasattr(self, "card_source_controls"):
            if self.card_source_controls.mode.currentData() == "manual":
                self.card_source_controls.refresh()
            else:
                self.card_source_controls.refresh_offset()
        if hasattr(self, "mapping_size"):
            count = sum(not self.mapping_table.isColumnHidden(i)
                        for i in range(self.mapping_table.columnCount()))
            self.mapping_size.setText(
                f"{self.mapping_table.rowCount():,} rows × {count} columns")
        raw_frame = self._active_raw_frame()
        has_raw = not raw_frame.empty
        self.raw_view.setEnabled(True)
        if self.workbook_type == "type2":
            self._matching_reference()
            valid_rows = has_reference and has_raw and not self._id_match_error
        else:
            valid_rows = has_reference and has_raw and len(self.reference_frame) <= len(raw_frame)
        has_mapping = False
        missing_mapping_columns = []
        if valid_rows:
            for row in range(self.mapping_table.rowCount()):
                item = self.mapping_table.item(row, 0)
                picker = self.mapping_table.cellWidget(row, 3)
                if item and item.checkState() == Qt.CheckState.Checked:
                    if picker and picker.currentText() in raw_frame.columns:
                        has_mapping = True
                    else:
                        reference = self.mapping_table.item(row, 2)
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
                       + " — run Groups → Data selection… to re-select.")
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
        elif self.workbook_type == "type2" and self._id_match_error:
            message = self._id_match_error
            warning = True
        elif self.workbook_type == "type1" and len(self.reference_frame) > len(raw_frame):
            message = (f"Row count differs: Reference {len(self.reference_frame):,}; "
                       f"Raw Data {len(raw_frame):,}.")
            warning = True
        elif missing_mapping_columns:
            message = (
                "Choose a Raw Data column for: "
                + ", ".join(missing_mapping_columns)
                + "."
            )
            warning = True
        elif not has_mapping:
            message = "Select at least one valid parameter mapping."
            warning = True
        elif self.workbook_type == "type2" and not self.matching_keys.get("by_row"):
            message = "Ready to run. Rows will be matched by the selected ID fields."
        else:
            message = "Ready to run. Rows will be matched from top to bottom."
        if self.tem.active:
            message = message.replace("Reference", "TEM Data")
            if self.tem.negative:
                message = (message + " " if warning else "") + self.tem.negative
                warning = True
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

    def _update_workbook_type_ui(self):
        type2 = self.workbook_type == "type2"
        tabs = self.results_tabs
        metrics_index = tabs.indexOf(self.wafer_groups_widget)
        tabs.setTabText(metrics_index, "Statistical Chart" if type2 else "Single-Wafer metrics")
        statistics_index = tabs.indexOf(self.match_statistics_page)
        tabs.setTabVisible(statistics_index, not type2)
        self.wafer_statistics_menu_action.setVisible(not type2)
        self.wafer_id_mapping_menu.menuAction().setVisible(type2)
        self.reset_wafer_mapping_action.setEnabled(bool(type2 and self.wafer_id_mapping["records"]))
        self._sync_metrics_group_choices()
        self.group_controls.mark2_enabled.setVisible(type2)
        self.group_controls.mark2_import_button.setVisible(type2)
        self.group_controls.mark2_export_button.setVisible(type2)
        self.group_controls.mark2_file_buttons.setVisible(type2)
        self.manage_mark2_action.setVisible(type2)
        self._refresh_mark2_table()
        if self.tem.active and self.tem_radius is None:
            from .tem_radius_ui import RadiusPage
            self.tem_radius = RadiusPage(self)
            tabs.insertTab(metrics_index + 1, self.tem_radius, "TEM Radius")
            tabs.currentChanged.connect(self.tem_radius.refresh)
        if self.tem_radius is not None:
            tabs.setTabVisible(tabs.indexOf(self.tem_radius), self.tem.active)
        self.organize_tem.setVisible(self.tem.active)
        self.tem_errors.setVisible(self.tem.active)
        with QSignalBlocker(self.tem_errors):
            self.tem_errors.setChecked(self.tem.state.get("show_errors", True))
        # Keep logical result indices stable for all workbook modes.
        table = self.mapping_table
        table.setColumnCount(MAPPING_UNIT_COLUMN + 1 + (2 if self.tem.active else 0))
        if self.tem.active:
            table.verticalHeader().setDefaultSectionSize(38)
        else:
            table.verticalHeader().resetDefaultSectionSize()
        if self.tem.active:
            header = table.horizontalHeader()
            for side, label in enumerate(("PosError", "NegError")):
                column = MAPPING_UNIT_COLUMN + 1 + side
                table.setHorizontalHeaderItem(column, QTableWidgetItem(label))
                table.setColumnWidth(column, 155)
                header.moveSection(header.visualIndex(column), 4 + side)
        self.reference_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu if self.tem.active
                                                  else Qt.ContextMenuPolicy.DefaultContextMenu)
        self.tem.title()
        reference_name = "TEM Data" if self.tem.active else "Reference"
        self.matching_conditions.reference_label.setText(reference_name + " matching fields")
        self.matching_conditions.lists["reference"].setAccessibleName(reference_name + " matching fields")
        self.mapping_table.horizontalHeaderItem(2).setText(reference_name + " column")
        self.matching_conditions.setVisible(type2)
        self.match_type_menu.menuAction().setVisible(not type2)
        self.mapping_table.setColumnHidden(8, type2)
        self.mapping_table.setMinimumHeight(130 if type2 else 0)
        self.matching_settings_bar.setVisible(type2)
        header = self.matching_settings_bar_layout if type2 else self.mapping_heading_layout
        header.addWidget(self.analyze_button)
        self.analyze_button.show()
        self._apply_matching_settings_expansion()
        self._sync_matching_fields()

    def _size_type2_panels(self, inputs, settings):
        """Grow the scrollable page rather than borrowing height from another panel."""
        inputs = max(self.inputs_splitter.minimumHeight(), inputs)
        settings = max(self.mapping_card.minimumHeight(), min(settings, self.mapping_card.maximumHeight()))
        results = self.results_panel.minimumHeight()
        splitter = self.setup_splitter
        splitter.setFixedHeight(inputs + settings + results + 2 * splitter.handleWidth())
        splitter.setSizes([inputs, settings, results])

    def _drag_setup_handle(self, handle, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            index = self._setup_handles.index(handle) if self.matching_settings_toggle.isChecked() else 0
            self._setup_drag = (index, event.globalPosition().y(), self.setup_splitter.sizes()[:2])
            return True
        if self._setup_drag is None:
            return False
        if kind == QEvent.Type.MouseMove and event.buttons() & Qt.MouseButton.LeftButton:
            index, start, original = self._setup_drag
            sizes = original.copy()
            sizes[index] += round(event.globalPosition().y() - start)
            self._size_type2_panels(*sizes)
            return True
        if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            index, _, original = self._setup_drag
            self._setup_drag = None
            height = self.setup_splitter.sizes()[index]
            if height != original[index]:
                if index == 1:
                    self._matching_settings_expanded_size = height
                self.document.refresh_identity()
            return True
        return False

    def _apply_matching_settings_expansion(self):
        type2 = self.workbook_type == "type2"
        expanded = not type2 or self.matching_settings_toggle.isChecked()
        inputs = self.setup_splitter.sizes()[0]
        self.matching_settings_body.setVisible(expanded)
        if expanded:
            self.mapping_card.setMaximumHeight(16_777_215)
            self.mapping_card.setMinimumHeight(560 if type2 else 170)
        else:
            margins = self.mapping_card.layout().contentsMargins()
            height = self.matching_settings_bar.sizeHint().height() + margins.top() + margins.bottom()
            self.mapping_card.setFixedHeight(height)
        if type2:
            self._size_type2_panels(inputs, self._matching_settings_expanded_size)
        elif self.setup_splitter.minimumHeight() == self.setup_splitter.maximumHeight():
            # Returning from Type2 restores the ordinary Type1 splitter.
            self.setup_splitter.setMaximumHeight(16_777_215)
            self.setup_splitter.setMinimumHeight(1120)

    def _matching_settings_expansion_changed(self, expanded):
        if self.workbook_type != "type2":
            return
        if not expanded:
            self._matching_settings_expanded_size = max(450, self.setup_splitter.sizes()[1])
        self._apply_matching_settings_expansion()
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _sync_matching_fields(self):
        if hasattr(self, "matching_conditions"):
            schema = (tuple(self.reference_frame.columns), tuple(self._active_raw_frame().columns))
            if (getattr(self, "_matching_field_schema", None) == schema
                    and self.matching_conditions.selection() == self.matching_keys):
                return
            self.matching_conditions.set_fields(self.reference_frame.columns, self._active_raw_frame().columns,
                                                self.matching_keys)
            self._matching_field_schema = schema

    def set_matching_keys(self, keys):
        """Keep one matching policy for Preview and Final."""
        self.matching_keys = normalized_matching_keys(keys)
        self._sync_matching_fields()
        self._result_cache.clear()
        self._stage_sync_inputs = None
        self._populate_mappings(self._mapping_state())
        self._analysis_input_changed()
        if hasattr(self, "document"):
            self.document.refresh_identity()

    def _matching_conditions_changed(self):
        self.set_matching_keys(self.matching_conditions.selection())

    def _matching_reference(self, *, strict=False):
        if self.workbook_type == "type1":
            return self.reference_frame
        try:
            alignment = align_reference(self.reference_frame, self._effective_raw_frame(), self.matching_keys)
            self._id_match_error = ""
            self._id_alignment = alignment
            self.matching_conditions.status.setText(alignment.message.replace("Reference", "TEM Data")
                                                    if self.tem.active else alignment.message)
            self.matching_conditions.status.setToolTip(alignment.details)
            return alignment.reference
        except ValueError as error:
            self._id_match_error = str(error)
            self._id_alignment = None
            self.matching_conditions.status.setText(str(error).replace("Reference", "TEM Data")
                                                    if self.tem.active else str(error))
            self.matching_conditions.status.setToolTip(str(error))
            if strict:
                raise
            # Draft grouping remains defined on Raw positions; never fall back to positional matching.
            return pd.DataFrame("", index=range(len(self._active_raw_frame())), columns=self.reference_frame.columns)

    def current_workbook(self):
        mappings = self.selected_mappings()
        active_raw = self._active_raw_frame()
        if self.result_mode.currentText().lower() == "final" and active_raw.empty:
            raise ValueError("Paste Final Raw Data before running Final analysis.")
        preview_raw = self.raw_frame if not self.raw_frame.empty else active_raw
        if self.group_controls.state["enabled"] and self.result_mode.currentText().lower() == "final" and not self.raw_frame.empty:
            if row_ids(self.raw_frame) != row_ids(active_raw):
                raise ValueError("Preview/Final record identities or order differ. Align Wafer/Lot/PAD/Die records before sharing TestFlag/Mark classifications.")
        parameter_order = self._reconciled_parameter_order(
            mapping.name for mapping in mappings
        )
        return MatchWorkbook(
            reference=self.reference_frame,
            raw=preview_raw,
            mappings=mappings,
            workbook_type=self.workbook_type,
            matching_keys=self.matching_keys,
            card_sources=self._card_sources,
            wafer_id_mapping=self.wafer_id_mapping,
            match_type=self.match_type.currentText(),
            tem=self.tem.snapshot() if self.tem.active else None,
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
        return CorrelationWindow()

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
        if kind == "spectra":
            self._refresh_bias_maps()
        elif scope == f"{kind}.{stage}":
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
        from .correlation_window import CorrelationWindow
        if isinstance(workspace, CorrelationWindow) and max(raw.size, self.reference_frame.size) >= 8192:
            workspace.setWindowTitle(f"{mode} Correlation and Trend")
            was_busy = getattr(self, "_foreground_workbook_operation", False)
            self._foreground_workbook_operation = True
            try:
                with correlation_opening_progress(workspace, "Preparing REF and Raw Data…") as progress:
                    self._populate_correlation_workspace(workspace, scope, mode, raw, progress=progress)
            except Exception:
                if workspace in self._stage_windows:
                    self._forget_stage_workspace(workspace)
                workspace.document.force_close = True
                workspace.close()
                workspace.deleteLater()
                raise
            finally:
                self._foreground_workbook_operation = was_busy
        else:
            self._populate_correlation_workspace(workspace, scope, mode, raw)
        workspace.show()
        self.remember_stage_inputs()
        return workspace

    def _populate_correlation_workspace(self, workspace, scope, mode, raw, *, progress=None):
        stage = mode.lower()
        workspace._managed_scope = scope
        workspace._workbook_selection_applies = self._saved_workspace_selection_applies("correlation", stage, scope)
        book = self._analysis_workspace_workbook()
        manual_new = self._workspace_states.get(scope, {}).get("data_override") and "ui" not in self._workspace_states[scope]
        if manual_new:
            workspace.set_table(pd.DataFrame(), "Manual Raw Data")
            workspace.set_reference_table(pd.DataFrame(), "Manual Ref Data")
        elif book is None:
            # No row-identity borrowing when the sources are not paired.
            workspace.set_table(raw, f"{mode} Raw Data")
            reference = self.reference_frame if "ui" in self._workspace_states.get(scope, {}) else pd.DataFrame()
            workspace.set_reference_table(reference, f"{mode} Reference")
        else:
            reference, scoped_raw = self._child_correlation_frames(workspace, book=book)
            prepared = getattr(getattr(workspace, 'raw_model', None), '_linked_prepared_load', None)
            if prepared is not None and 'load_frame' in prepared:
                scoped_raw = prepared['load_frame']
            if ((self.workbook_type == "type1" and "ui" not in self._workspace_states.get(scope, {}))
                    or len(reference) != len(scoped_raw)):
                reference = pd.DataFrame()
            if progress is None:
                workspace.set_sources(reference, scoped_raw, self.selected_mappings(), mode)
            else:
                from .correlation_window import _aligned_reference_frame
                from .sheet import prepare_sheet_frame

                def prepare_sources():
                    aligned = _aligned_reference_frame(reference, scoped_raw) if not reference.empty else reference.copy()
                    return aligned, prepare_sheet_frame(aligned), prepare_sheet_frame(scoped_raw)

                aligned, ref_table, raw_table = progress.compute(prepare_sources)
                workspace.reference_model._linked_prepared_load = ref_table
                workspace.raw_model._linked_prepared_load = raw_table
                try:
                    workspace.set_sources(aligned, scoped_raw, self.selected_mappings(), mode,
                                          align_reference=False)
                finally:
                    workspace.reference_model._linked_prepared_load = None
                    workspace.raw_model._linked_prepared_load = None
        if book is not None and not manual_new and hasattr(workspace, "set_workbook_groups"):
            if progress is not None:
                progress.step("Preparing groups…")
                from .correlation_groups import prepare_group_result
                from .input_planning import prepare_workbook_participation
                raw_analysis = workspace.raw_model.frame()
                reference_analysis = workspace.reference_model.frame()
                applies = workspace._workbook_selection_applies
                groups, participation = progress.compute(lambda: (
                    prepare_group_result(book, raw_analysis, reference_analysis, applies, installed_raw=raw_analysis),
                    prepare_workbook_participation(book),
                ))
                workspace._prepared_group_result = groups
                workspace._prepared_participation = participation
            try:
                workspace.set_workbook_groups(book)
            finally:
                if progress is not None:
                    workspace._prepared_group_result = None
        self._bind_workspace_selection(workspace, "correlation", stage)
        self._offer_second_axis_settings(workspace)
        self._configure_managed_close(workspace, "correlation", stage)
        if hasattr(workspace, "setWindowTitle"):
            workspace.setWindowTitle(f"{mode} Correlation and Trend")
        if progress is not None:
            progress.step("Restoring analysis view…")
        try:
            self._register_stage_workspace(workspace, "correlation", stage, book=book)
        finally:
            if progress is not None:
                workspace._prepared_participation = None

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
        manual_new = self._workspace_states.get(scope, {}).get("data_override") and "ui" not in self._workspace_states[scope]
        if book is not None and self.result is None and not manual_new:
            self.run_analysis()
        self.workbook = book
        # The workspace owns the Card choice, so hand over untouched values.
        if manual_new:
            frame = pd.DataFrame()
        elif book is not None:
            frame = book.stage_frame(stage, apply_card=False, apply_selection=False)
        else:
            frame = getattr(self, f"{stage}_map_frame")
            if frame is None:
                frame = (pd.DataFrame() if not self._workspace_data_follows_workbook()
                         else self.final_match_frame if stage == "final" else self.raw_frame)
        workspace = self._wafer_window_factory()
        workspace._managed_scope = scope
        title = f"{str(stage).title()} · Match Workbook"
        self._offer_parameter_cards(workspace, stage=stage, raw_columns=frame.attrs.get("raw_parameter_columns", ()))
        workspace.set_table(frame, title)
        self._bind_workspace_selection(workspace, "map", stage)
        if not self._workspace_data_follows_workbook() and scope == f"map.{stage}":
            # TEM owns this table; KLA/NOVA keep deriving it from Raw Data until
            # the engineer edits the child window.
            self._capture_stage_map(stage, frame)
        # Child edits remain a draft until its Save, or the parent's Save.
        self._configure_managed_close(workspace, "map", stage)
        if hasattr(workspace, "setWindowTitle"):
            workspace.setWindowTitle(f"{str(stage).title()} Wafer Map / Radius")
        self._register_stage_workspace(workspace, "map", stage, book=book)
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

    def _register_stage_workspace(self, workspace, kind=None, stage=None, *, book=None):
        """Track a child window and the WKB snapshot it owns, when applicable."""
        book = book or self._analysis_workspace_workbook()
        if book is not None and hasattr(workspace, "set_workbook_participation"):
            workspace.set_workbook_participation(book)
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
                    snapshot.states = deepcopy(saved["analysis_states"])
                snapshot.states["ui"] = deepcopy(saved["ui"])
                for name in snapshot.frames:
                    frame = self._workspace_frames.get(f"{scope}.{name}")
                    if frame is not None:
                        snapshot.frames[name] = frame.copy()
                restore_linked = getattr(workspace, "restore_linked_workspace", None)
                # Manual Reference storage sets data_override even when Raw
                # remains linked. Its checkbox, not that whole-window legacy
                # flag, owns current Workbook classifications on restoration.
                if (kind == "correlation" and saved["ui"].get("copy_from_wkb", True)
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
                    if (kind in ("map", "correlation") and book is not None
                            and getattr(workspace, "_copy_from_wkb", False)):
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
        if self.workbook_type == "type2" and kind == "correlation" and hasattr(workspace, "copy_from_wkb_action"):
            workspace.copy_from_wkb_action.setText("Copy ID-matched data from WKB")
            workspace.copy_from_wkb_action.setToolTip("Follow Raw Data and the Reference aligned by this Workbook's selected ID fields.")
        if saved.get("data_override") and "ui" not in saved:
            workspace._independent_data = True
            workspace._use_workbook_data = False
            if hasattr(workspace, "set_copy_from_wkb"):
                workspace.set_copy_from_wkb(False)

    def _single_stage_window(self):
        """TEM keeps one analysis window at a time; KLA and NOVA allow all."""
        return self.workbook_type == "type1" and str(self.match_type.currentText()).strip().upper() == "TEM"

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
        raw = self._effective_raw_frame(strict=False)
        model = self.final_raw_model if self.result_mode.currentText().lower() == 'final' else self.raw_model
        source = model._literal_source(raw)
        return (
            self.reference_frame.copy(),
            source.frame if source is not None else raw.copy(),
            mappings,
            str(self.match_type.currentText()),
            self._matching_key_signature(),
            deepcopy(self._card_sources),
            deepcopy(self.tem.state.get("excluded")) if self.tem.active else None,
        )

    @staticmethod
    def _same_stage_inputs(left, right):
        if left is None or right is None:
            return False
        return (
            left[0].equals(right[0])
            and left[1].equals(right[1])
            and left[2] == right[2]
            and left[3] == right[3]
            and left[4:] == right[4:]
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
            if context is None or not getattr(child, '_copy_from_wkb', True):
                continue
            kind, _stage = context
            if kind == 'correlation':
                if any(len(getattr(getattr(child, name, None), 'plot_widgets', ())) > 6
                       for name in ('correlation_page', 'sequence_page')):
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
        if not self._stage_windows or self._syncing_stage_windows or self._analysis_progress_active:
            return
        if self._main_plot_refresh is not None:
            # Finish the bounded main-plot steps before the child data worker
            # competes with them for Python execution and large array copies.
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
                model = self.final_raw_model if self.result_mode.currentText().lower() == 'final' else self.raw_model
                hint = getattr(self, '_linked_value_hint', None)
                sparse = (hint is not None and hint[:2] == (id(model), model.revision)
                          and hint[2] * 4 < inputs[1].size)
                options['value_baseline'] = baseline() if follows and sparse and callable(baseline) else None
            descriptors.append((id(child), kind, stage, follows,
                                bool(getattr(child.model, "clipboard_locks", ())), options))
            if follows:
                self._set_child_refresh_pending(child, True)
                child.statusBar().showMessage("Updating from Match Workbook…")
        self._linked_update_pending = True
        self._queued_stage_inputs = inputs
        source_model = (self.final_raw_model if self.result_mode.currentText().lower() == 'final'
                        else self.raw_model)
        source = source_model._literal_source(inputs[1])
        from .linked_refresh import copy_linked_workbook
        self._linked_task.submit({"generation": self._linked_generation,
            "inputs": inputs, "book": copy_linked_workbook(book) if book is not None else None, "raw": inputs[1],
            "raw_version": source_model.literal_version if not self.wafer_id_mapping["records"] else None,
            "raw_source": source,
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
        for name in ("plot_page", "radius_page", "correlation_page", "sequence_page"):
            page = getattr(child, name, None)
            if page is None:
                continue
            if pending:
                if not was_pending:
                    page._linked_was_enabled = page.isEnabled()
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
        if kind == "correlation" and not reset_data and self._active_raw_frame().empty:
            # A parent Cut can leave Raw temporarily blank before replacement.
            # Keep the last linked data and choices, as Map does for invalid input.
            return
        book = book or (self._analysis_workspace_workbook() if kind == "correlation" else self.current_workbook())
        transaction = getattr(workspace, 'input_update', nullcontext)
        views = self._workspace_views(workspace)
        pages = self._workspace_pages(workspace)
        previous_groups = getattr(workspace, "selection", {}).get("groups", {})
        drawn = [(page, page.draw_state()) for page in
                 (getattr(workspace, "plot_page", None), getattr(workspace, "radius_page", None))
                 if kind == "map" and page is not None and page.has_drawn_once
                 and not page.selector.pending_draw]
        with transaction():
            if book is not None and kind != "correlation" and hasattr(workspace, 'set_workbook_participation'):
                workspace.set_workbook_participation(book)
            self._commit_stage_workspace(workspace, kind, stage, reset_data=reset_data, book=book)
            if book is not None and kind == "correlation" and hasattr(workspace, 'set_workbook_participation'):
                workspace.set_workbook_participation(book)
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
        if (not reset_data and hasattr(workspace, "copy_from_wkb_action")
                and not workspace._copy_from_wkb and not (source_policy or {}).get("reference_data")):
            return  # Manual input is never replenished by a parent refresh.
        if hasattr(workspace, "document") and not reset_data:
            baseline = workspace.document.baseline
            if baseline is not None:
                # Compare tables immediately; copying the unrelated Group/UI
                # state here adds work for every linked analysis window.
                current_frames = workspace._workspace_source_frames(readonly=True)
                source_frames = getattr(workspace, "_workbook_source_frames", baseline.frames)
                if source_policy is not None:
                    source_frames = {name: frame for name, frame in source_frames.items() if source_policy.get(name)}
                if any(not current_frames.get(name, pd.DataFrame()).equals(frame)
                       for name, frame in source_frames.items()):
                    workspace._independent_data = True
                    workspace._use_workbook_data = False
                    if source_policy is not None:
                        if source_policy["raw_data"]:
                            workspace.set_copy_from_wkb(False)
                        if source_policy["reference_data"] and self.workbook_type == "type1":
                            workspace.set_copy_reference_from_wkb(False)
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
                if self.workbook_type == "type2":
                    workspace.set_sources(reference, scoped_raw, mappings, str(stage).title())
                elif source_policy["reference_data"]:
                    reference = workspace.workbook_reference_frame(reference, scoped_raw)
                    if source_policy["raw_data"]:
                        workspace.set_workbook_sources(scoped_raw, mappings, str(stage).title(), reference=reference)
                    else:
                        workspace.set_workbook_reference(reference)
                else:
                    workspace.set_workbook_sources(scoped_raw, mappings, str(stage).title())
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
            elif kind == "map" and not self._workspace_data_follows_workbook():
                source = book.final_match_raw if stage == "final" and book.final_match_raw is not None else book.raw
                frame = book.participating_frame(source, paired_source=True, apply_selection=False)
            else:
                frame = (
                    self.workbook.stage_frame(stage, apply_card=False, apply_selection=False,
                                              use_snapshot=not (reset_data or getattr(workspace, "_copy_from_wkb", False)))
                    if kind == "map"
                    else self.workbook.dynamic_frame(stage, apply_card=False, apply_selection=applies)
                )
            label = "Wafer Map / Radius" if kind == "map" else "Dynamic"
            protects_metadata = kind == "map" and bool(getattr(getattr(workspace, "model", None), "clipboard_locks", ()))
            if protects_metadata:
                frame = workspace.model.merge_clipboard_frame(frame)
            self._offer_parameter_cards(workspace, stage=stage, raw_columns=frame.attrs.get("raw_parameter_columns", ()))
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
            accepted_link = workspace.document.baseline.states.get("ui", {}).get("copy_from_wkb", True)
            for name, frame in current_frames.items():
                if source_policy is None or (source_policy.get(name) and accepted_link):
                    workspace.document.baseline.frames[name] = frame.copy(deep=True)
            workspace._workbook_source_frames = deepcopy(current_frames)

    def _child_correlation_frames(self, workspace, *, book=None):
        """Complete editor sources; participation and visibility are separate."""
        raw = self._effective_raw_frame()
        return self._matching_reference(strict=True), raw

    def set_child_reference_copy(self, workspace, checked):
        """Follow the Type1 Reference without replacing the child's Raw table."""
        if self.workbook_type != "type1" or workspace not in self._stage_window_context:
            workspace.set_copy_reference_from_wkb(False)
            return
        if checked:
            reference, raw = self._child_correlation_frames(workspace)
            try:
                reference = workspace.workbook_reference_frame(reference, raw)
            except ValueError as error:
                workspace.set_copy_reference_from_wkb(False)
                QMessageBox.warning(workspace, "Cannot copy Ref from WKB", str(error))
                return
            with workspace.input_update():
                workspace.set_copy_reference_from_wkb(True)
                workspace._reference_excluded.clear()
                workspace.set_workbook_reference(reference)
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
        if kind in ("map", "dynamic") and not self._workspace_data_follows_workbook():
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
        elif getattr(workspace, "_workbook_selection_applies", True) and selection is not None:
            allowed = list(participation_rows(raw, selection))
        else:
            allowed = list(range(len(raw)))
        if len(allowed) != current_rows or len(raw) != len(self.reference_frame):
            return []
        frames = []
        plan = getattr(self.result, "group_plan", None)
        if plan is not None and len(plan.order_frame) == len(raw):
            frames.append(("Order", plan.order_frame.iloc[allowed].reset_index(drop=True)))
        frames.append(("Reference", self.reference_frame.iloc[allowed].reset_index(drop=True)))
        return frames

    def apply_child_selection_scope(self, workspace, *, refresh_source=True):
        """Choose participation without replacing manual or locked Map data."""
        context = self._stage_window_context.get(workspace)
        if context is None:
            return False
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
                     "sequence_page"):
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

    def _offer_parameter_cards(self, workspace, *, stage=None, raw_columns=()):
        """Hand this workbook's Cards to a workspace that offers the option."""
        setter = getattr(workspace, "set_parameter_cards", None)
        if not callable(setter):
            return
        if self.workbook is None:
            setter({})
            return
        try:
            stage = stage or self.workbook.result_mode
            if self._analysis_current and self.result is not None and self.result.result_mode == stage:
                cards = {name: (self.result.card(name).slope, self.result.card(name).intercept)
                         for name in self.result.parameter_names}
            else:
                # An edit can precede the queued analysis. Never give a newly
                # opened child the Card of the earlier source values.
                cards = self.workbook.parameter_cards(stage=stage)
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
        # A failed fit remains visible in the workbook, but has no usable
        # coefficients for a child plot or its saved state.
        setter({name: (slope, intercept) for name, (slope, intercept) in cards.items()
                if np.isfinite(slope) and np.isfinite(intercept)})

    def set_second_axis_ratio(self, ratio):
        """Keep every open Trend window on the decimal auto threshold."""
        self.second_axis_ratio = float(ratio)
        if self.second_axis_spin.value() != self.second_axis_ratio:
            self.second_axis_spin.setValue(self.second_axis_ratio)
        for workspace in tuple(self._stage_windows):
            context = self._stage_window_context.get(workspace)
            if context is None or context[0] != "correlation":
                continue
            setter = getattr(workspace, "set_second_axis_ratio", None)
            if not callable(setter):
                continue
            setter(self.second_axis_ratio)

    def set_trend_axis_mode(self, mode):
        """Use automatic, forced dual-axis, or forced single-axis plotting."""
        if mode not in AXIS_MODE_LABELS:
            return
        self.trend_axis_mode = mode
        self._refresh_axis_mode_menu()
        for workspace in tuple(self._stage_windows):
            context = self._stage_window_context.get(workspace)
            if context is None or context[0] != "correlation":
                continue
            setter = getattr(workspace, "set_trend_axis_mode", None)
            if not callable(setter):
                continue
            setter(mode)

    def _refresh_axis_mode_menu(self):
        for mode, action in self.second_axis_actions.items():
            marker = "●" if mode == self.trend_axis_mode else "○"
            action.setText(f"{marker} {AXIS_MODE_LABELS[mode]}")
        self.second_axis_spin.setEnabled(self.trend_axis_mode == "auto")

    def _offer_second_axis_settings(self, workspace):
        """Both stages always use the workbook menu's shared axis policy."""
        ratio_setter = getattr(workspace, "set_second_axis_ratio", None)
        mode_setter = getattr(workspace, "set_trend_axis_mode", None)
        if callable(ratio_setter):
            ratio_setter(self.second_axis_ratio)
        if callable(mode_setter):
            mode_setter(self.trend_axis_mode)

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
                if source_policy.get("raw_data") and baseline is not None:
                    source_frames = getattr(workspace, "_workbook_source_frames", baseline.frames)
                    previous_raw = source_frames.get("raw_data", baseline.frames.get("raw_data", pd.DataFrame()))
                    if not draft.frames.get("raw_data", pd.DataFrame()).equals(previous_raw):
                        # Saving can be the first operation after a local Raw
                        # edit. Detach here too, before omitting linked tables
                        # from the WKB, or that edit would be lost on reopen.
                        workspace._use_workbook_data = False
                        workspace._independent_data = True
                        workspace.set_copy_from_wkb(False)
                        draft.states["ui"]["copy_from_wkb"] = False
                        source_policy = workspace.workbook_copy_sources()
                # Save manual Reference independently of linked Raw, including
                # an intentionally empty Reference in a newly created window.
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
        if getattr(self, "_foreground_workbook_operation", False):
            event.ignore()
            return
        if not self.require_workbook_note_closed():
            event.ignore()
            return
        from .export_job import finish_export_before_close
        if finish_export_before_close(self, event):
            return
        if not self.document.confirm_close():
            event.ignore()
            return
        self.tem.reset({})
        from .spectra_workbook import close_children
        close_children(self)
        for window in self._bias_die_maps.values():
            if not sip.isdeleted(window):
                window.close()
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
                is_saved = path is not None and getattr(workspace, "_managed_scope", None) == scope
                page.set_grr_report_path(path if is_saved and not workspace.document.is_dirty() else None)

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
        self._offer_parameter_cards(workspace, stage=stage)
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
        return (reference, raw, self.workbook_type, self._matching_key_signature(), self._wafer_mapping_revision)

    def _matching_key_signature(self):
        return (tuple(self.matching_keys["reference"]), tuple(self.matching_keys["raw"]),
                self.matching_keys.get("by_row", False))

    def _analyze_workbook(self, workbook, *, progress=None):
        """Fit the workbook, reusing each stage's result while its inputs are intact.

        Preview and Final keep one cached result each, so switching stages and
        renaming or reordering Groups reuses the fitted Cards instead of
        refitting every parameter.
        """
        inputs = self._analysis_inputs(workbook.result_mode)
        cached = self._result_cache.get(workbook.result_mode)
        reuse = cached[1] if cached is not None and cached[0] == inputs else None
        plan = self.group_controls.plan
        metadata = cached[1] if cached is not None else None
        if progress is not None:
            from copy import copy
            from .linked_refresh import copy_linked_workbook
            detached = copy_linked_workbook(workbook)
            if reuse is not None:
                reuse = copy(reuse)
                reuse.summary = reuse.summary.copy()
                reuse.bias_limits = dict(reuse.bias_limits)
                reuse._measurement_spans = dict(reuse._measurement_spans)
                reuse._measurements = dict(reuse._measurements)
                reuse._metrics_group_cache = dict(getattr(reuse, "_metrics_group_cache", {}))
            result = progress.compute(lambda: detached.analyze(reuse=reuse))
        else:
            result = workbook.analyze(reuse=reuse, prepared_plan=plan, metadata_from=metadata)
        self._result_cache[workbook.result_mode] = (inputs, result)
        return result

    def _plot_group_identity(self):
        return self._wafer_mapping_revision, self._plot_group_source_identity()

    def _plot_group_source_identity(self):
        """Copy-free signature of every Group fact the drawn axes read.

        Curve values are compared separately through the drawn frame, so a
        refit that keeps every plotted row (a mapping toggle, a Bias limit)
        still preserves the surviving plot's zoom.
        """
        plan = self.result.group_plan
        if plan.mark2_enabled:
            config = plan.state["mark2"]
            return ("mark2", plan.ids, plan.included_rows, tuple(config["selected"]),
                    config["order_mode"], plan.mark2_labels)
        if not plan.enabled:
            # Classification names are irrelevant without Groups, but collecting
            # Wafer identities changes both the curve order and its captions.
            return (False, plan.ids, plan.included_rows,
                    plan.state["trend_order"] == "wafers" or self._trend_collects_wafers(),
                    tuple(self._plot_label_options["trend"].items()))
        return (
            plan.ids,
            plan.included_rows,
            plan.row_groups,
            plan.labels,
            plan.group_keys,
            plan.state["trend_order"],
            tuple(plan.state["show_wafer_groups"]),
            tuple(plan.identity_columns or ()),
            tuple(self._plot_label_options["trend"].items()),
        )

    def run_analysis(self, *, apply_groups=True, progress=None):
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
        if progress is not None:
            progress.step("Recalculating analysis…")
            self.result = self._analyze_workbook(self.workbook, progress=progress)
        else:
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
        if progress is not None:
            self._draw_all_parameters(progress=progress)
        else:
            self._draw_all_parameters()
        self.group_plot_page.set_result(self.result)
        self._publish_match_statistics()
        self._update_state()
        # Open analysis windows mirror the workbook tables they were built from.
        try:
            if self._background_stage_refresh:
                generation, book = self._linked_generation, self.workbook
                QTimer.singleShot(0, lambda: self.queue_stage_refresh(book=book)
                                  if generation == self._linked_generation else None)
            else:
                if progress is not None and self._stage_windows:
                    progress.step("Updating analysis windows…")
                self.sync_stage_windows()
        except Exception as error:
            LOGGER.warning("Could not refresh the analysis windows: %s", error)
        QTimer.singleShot(
            0,
            lambda value=scroll_value:
            self._restore_setup_scroll(value),
        )
        return self.result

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

    def _match_statistics_layout_changed(self, parameter, state):
        if self.workbook is None:
            return
        stage = self.workbook.result_mode
        layout = normalize_plot_layouts({stage: {parameter: {WAFER_STATISTICS_LAYOUT: state}}})
        self._plot_layout_states.setdefault(stage, {}).setdefault(parameter, {})[
            WAFER_STATISTICS_LAYOUT] = layout[stage][parameter][WAFER_STATISTICS_LAYOUT]
        self._plot_layout_identity_timer.start()

    def _publish_match_statistics(self):
        if self.tem_radius:
            self.tem_radius.refresh()
        if self.workbook_type == "type2":
            return
        layouts = {parameter: variants[WAFER_STATISTICS_LAYOUT]
                   for parameter, variants in self._plot_layout_states.get(self.workbook.result_mode, {}).items()
                   if WAFER_STATISTICS_LAYOUT in variants}
        self.match_statistics_page.set_raw_legend(self.match_type.currentText())
        self.match_statistics_page.set_label_options(self._plot_label_options["trend"])
        self.match_statistics_page.set_result(self.result, self._chart_edits, layouts)

    def _run_analysis_clicked(self):
        self._run_analysis_with_progress()

    def _apply_mark2_settings(self, settings, *, require_ready=False):
        self._run_analysis_with_progress(mark2=settings, require_ready=require_ready)

    def _run_analysis_with_progress(self, *, mark2=None, require_ready=False):
        if getattr(self, "_foreground_workbook_operation", False):
            return
        self._foreground_workbook_operation = True
        self._analysis_progress_active = True
        try:
            self._cancel_linked_refresh()
            with self._analysis_progress.display("Preparing analysis…") as progress:
                if mark2 is not None:
                    self.group_controls.change("mark2", mark2)
                if not require_ready or self.analyze_button.isEnabled():
                    self.run_analysis(progress=progress)
        except Exception as error:
            QMessageBox.warning(self, "Cannot run analysis", str(error))
        finally:
            self._analysis_progress_active = False
            self._foreground_workbook_operation = False

    def _draw_all_parameters(self, *, progress=None):
        self._cancel_main_plot_refresh()
        self._sync_metrics_group_choices()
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
                for dialog, _plot in tuple(group["wafer_popouts"].values()):
                    dialog.close()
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
        for index, parameter in enumerate(self._parameter_order, 1):
            if progress is not None:
                progress.step(f"Drawing charts · {index} / {len(self._parameter_order)}")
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
        card = self.result.card(parameter)
        source_card = (tuple(value if np.isfinite(value) else None
                             for value in (card.slope, card.intercept, card.r_squared)),
                       card.valid_pairs, self.result.card_issues.get(parameter))
        group = self.plot_groups.get(parameter)
        same_data = (group is not None and group.get("source_mapping") == source_mapping
                     and group.get("source_card") == source_card
                     and data.equals(group.get("source_data")))
        if same_data and group.get("source_identity") == identity:
            if self._scatter_scope() or group["plots"]["match"].series_legend is not None:
                self._draw_match_scatter(parameter, group, data)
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
        group["source_card"] = source_card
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
        self._refresh_visible_wafer_metrics(None)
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
        specs = [
            ("match", "PMISH", self.match_type.currentText()),
            ("trend", " ", ""),
        ]
        if self.absolute_bias.isChecked():
            specs.append(("bias", " ", "Bias"))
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
            plots[name] = plot
        primary_width = 340
        plot_container = ParameterPlotArea(plots, plot_height=primary_height)
        match_title = plots["match"].title_label
        match_formula = plots["match"].formula_label
        mode = self.result_mode.currentText().lower()
        trend_card_key = (mode, storage_key)
        trend_card_enabled = self._trend_card_state.get(
            trend_card_key, mode == "preview"
        )
        self._trend_card_state[trend_card_key] = trend_card_enabled
        trend_checkbox = plots["trend"].card_checkbox
        trend_checkbox.setToolTip(
            "Use this parameter's overall Match Card; Group plots selects its own Card source."
        )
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
        wafer_metrics_layout = QHBoxLayout()
        wafer_metrics_layout.setSpacing(14)
        wafer_metrics_layout.addWidget(wafer_view, 1, Qt.AlignmentFlag.AlignTop)
        wafer_plots = QWidget()
        wafer_plot_layout = QGridLayout(wafer_plots)
        wafer_plot_layout.setContentsMargins(0, 0, 0, 0)
        wafer_plot_layout.setHorizontalSpacing(14)
        wafer_plot_layout.setColumnStretch(len(METRIC_PLOTS), 1)
        wafer_scroll = QScrollArea()
        wafer_scroll.setFrameShape(QFrame.Shape.NoFrame)
        wafer_scroll.setWidgetResizable(True)
        wafer_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        wafer_scroll.setWidget(wafer_plots)
        wafer_scroll.setFixedHeight(280 + wafer_scroll.horizontalScrollBar().sizeHint().height())
        wafer_metrics_layout.addWidget(wafer_scroll, 3, Qt.AlignmentFlag.AlignTop)
        shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), wafer_view)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(lambda: self._clear_wafer_selection(parameter))
        wafer_layout.addLayout(wafer_metrics_layout)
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
            "wafer_metrics_layout": wafer_metrics_layout,
            "wafer_uncheck_all": uncheck_all,
            "wafer_plot_layout": wafer_plot_layout,
            "wafer_scroll": wafer_scroll,
            "wafer_popouts": {},
            "wafer_detail_layout": wafer_detail_layout,
            "wafer_details": {},
            "trend_card_key": trend_card_key,
        }
        group["statistics"] = statistics
        return group

    def _parameter_plot_layout_changed(self, parameter, stage, variant, area, scroll):
        layouts = normalize_plot_layouts({stage: {parameter: {variant: area.saveState()}}})
        self._plot_layout_states.setdefault(stage, {}).setdefault(parameter, {})[variant] = layouts[stage][parameter][variant]
        area.set_sequence_expanded(self.expand_wafer_ids.isChecked())
        scroll.setFixedHeight(area.height() + (scroll.horizontalScrollBar().sizeHint().height() if self.expand_wafer_ids.isChecked() else 0))
        sizes = self.setup_splitter.sizes()
        self._resize_results_for_plot_groups()
        self._restore_setup_splitter_layout(sizes)
        if hasattr(self, "document"):
            self._plot_layout_identity_timer.start()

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

    def _draw_match_scatter(self, parameter, group, data, *, reuse=False):
        """Repaint just Match when the display option changes, keeping Trend and Bias intact."""
        match_plot = group["plots"]["match"]
        result = group.get("result", self.result)
        indices, dies_all, _ = group["annotation_data"]
        dies = np.asarray(dies_all, dtype=object)
        rows = np.asarray(data["Source row"] if "Source row" in data else result.source_rows, dtype=int)
        raw = data["Raw"].to_numpy(float)
        reference = data["Reference"].to_numpy(float)
        scope = self._scatter_scope() if result is self.result else None
        if scope or match_plot.series_legend is not None or not reuse:
            match_plot.clear()
            match_plot._selectable_points.clear()
            reuse = False
        if scope:
            series = scatter_series(result.group_plan, scope, rows, raw, reference, PLOT_LIMIT)
            if series:
                match_plot.show_series(parameter, series, raw, reference, rows, dies)
                match_plot.getViewBox().updateAutoRange()
                return

        fit_card = group.get("fit_card") or result.card(parameter)
        raw, reference = raw[indices], reference[indices]
        valid = np.isfinite(raw) & np.isfinite(reference)
        fit_text = ""
        if reuse:
            points = match_plot.listDataItems()[0]
            points.setData(raw[valid], reference[valid])
        else:
            points = match_plot.plot(raw[valid], reference[valid], pen=None, symbol="o", symbolSize=5,
                                     symbolBrush=CORRELATION_POINT_COLOR, symbolPen=None)
        attach_point_hover(points, dies[indices][valid])
        match_plot.set_point_rows(points.scatter, rows[indices][valid])
        if valid.any() and np.isfinite(fit_card.slope) and np.isfinite(fit_card.intercept):
            low, high = float(np.min(raw[valid])), float(np.max(raw[valid]))
            x_line = np.array([low, high])
            y_line = fit_card.slope * x_line + fit_card.intercept
            if reuse:
                match_plot.listDataItems()[1].setData(x_line, y_line)
            else:
                match_plot.plot(x_line, y_line, pen=pg.mkPen(CORRELATION_FIT_COLOR, width=2))
            intercept_sign = "+" if fit_card.intercept >= 0 else "-"
            fit_text = (
                f"y = {fit_card.slope:.6g}x {intercept_sign} "
                f"{abs(fit_card.intercept):.6g}"
            )
            if np.isfinite(fit_card.r_squared):
                fit_text += f"\nR² = {fit_card.r_squared:.6g}"
        match_plot.set_match_heading(parameter, fit_text)
        match_plot.getViewBox().updateAutoRange()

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
            data = (result.group_series(parameter, trend=True, collect_wafers=collect)
                    if grouped or result.group_plan.mark2_enabled or collect or result.group_plan.state["trend_order"] == "wafers"
                    else result.series(parameter))
        card = result.card(parameter)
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
        die_column = next((column for column in source if str(column).lower().replace(" ", "") == "dieseq"), None)
        dies_all = source[die_column].astype(str).to_numpy()[list(source_rows)].tolist() if die_column is not None else ["N/A"] * len(source_rows)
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
        card_issue = result.card_issues.get(parameter)
        checkbox = plots["trend"].card_checkbox
        if workbook.workbook_type == "type2" or card_issue or not checkbox.isEnabled():
            usable_card = bool(np.isfinite([card.slope, card.intercept]).all())
            with QSignalBlocker(checkbox):
                checkbox.setChecked(self._trend_card_state.get(group["trend_card_key"], False) if usable_card else False)
            checkbox.setEnabled(usable_card)
            checkbox.setToolTip("Use this parameter's fitted Card." if usable_card else
                                "No valid Card is available; Trend shows the original Raw values.")
            if not usable_card:
                group["note"].setText(group["note"].text() + " · No valid Card; showing Raw values")
                if card_issue:
                    group["note"].setToolTip(card_issue)
        if not card_issue:
            group["note"].setToolTip("")
        chart_rows = np.asarray(source_rows, dtype=int)[indices]
        for name, plot in plots.items():
            plot.point_selection.set_data(
                self._chart_edits,
                ("Match Workbook", workbook.result_mode, parameter, group.get("storage_key", "main"), name),
            )
            plot._identity_labels = self._plot_label_options["trend"]
        try:
            measurement_spans = [] if grouped or result.group_plan.mark2_enabled else result.measurement_spans(
                show_pad=self._plot_label_options["trend"]["pad"],
                show_lot=self._plot_label_options["trend"]["lot"],
                collect_wafers=collect)
        except ValueError:
            measurement_spans = []
        if measurement_spans:
            # Reserve the same footer in every primary panel. Zooming restores
            # Lot/PAD without shifting the frames or exposing an axis title.
            lines = max(2, max(label.count("\n") + 1 for _, _, label in measurement_spans))
            plots["match"].getAxis("bottom").setHeight(lines * QFontMetrics(plots["match"].font()).height() + 12)
            spans_key = tuple(measurement_spans)
            for name in ("trend", "bias", "bias-percent"):
                plot = plots.get(name)
                if plot is None:
                    continue
                previous = plot.getAxis("bottom")
                signature = (spans_key, lines, plot.font().key())
                if (isinstance(previous, SpanLabelAxis)
                        and getattr(plot, "_span_axis_signature", None) == signature):
                    # Same wafers and font: the existing axis already renders
                    # these ticks; rebuilding it on every redraw was pure cost.
                    continue
                axis = SpanLabelAxis(measurement_spans, font=plot.font(), reserve_lines=lines)
                axis.setPen(previous.pen())
                axis.setTextPen(previous.textPen())
                axis.enableAutoSIPrefix(False)
                plot.setAxisItems({"bottom": axis})
                plot.setLabel("bottom", "")
                plot._span_axis_signature = signature
                axis.refresh()

        match_plot = plots["match"]
        if (not axes_only and not sequence_only or match_plot.series_legend is not None
                or result is self.result and self._scatter_scope()):
            self._draw_match_scatter(parameter, group, data, reuse=values_only)

        group["trend_data"] = (row, reference, raw, card_value)
        if sequence_only and not workbook.type2_tem:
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
            unit = (bias_unit(mapping.reference_column, workbook.workbook_type, unit=mapping.unit)
                    if mapping is not None else bias_unit(parameter, workbook.workbook_type))
            bias_plot.setLabel("left", f"Bias ({unit})" if unit and unit != "1" else "Bias")
            bias_plot.plot(
                row,
                bias,
                connect="finite",
                pen=pg.mkPen("#4f8bd6", width=TREND_LINE_WIDTH),
                symbol=None if workbook.workbook_type == "type2" and not np.isfinite(bias).any() else "o",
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
                connect="finite",
                pen=pg.mkPen("#4f8bd6", width=TREND_LINE_WIDTH),
                symbol=None if workbook.workbook_type == "type2" and not np.isfinite(bias_percent).any() else "o",
                symbolSize=TREND_MARKER_SIZE,
                symbolBrush="#4f8bd6",
                symbolPen=None,
            )
            bias_percent_plot.addItem(pg.InfiniteLine(
                pos=0, angle=0,
                pen=pg.mkPen("#8a8f98", width=1, style=Qt.PenStyle.DashLine),
            ), ignoreBounds=True)
            bias_percent_plot.setTitle("Bias %")
        for name in ("trend", "bias", "bias-percent"):
            plot = plots.get(name)
            if plot is not None:
                for curve in plot.listDataItems():
                    if curve.xData is not None and len(curve.xData) == len(chart_rows):
                        plot.set_point_rows(curve.scatter, chart_rows)
        header_height = max(_MatchPlotWidget.HEADER_HEIGHT,
                            *(getattr(plot, "_caption_header_height", 0) for plot in plots.values()))
        for primary_plot in plots.values():
            if primary_plot is match_plot and match_plot.series_legend is not None:
                continue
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
        plot_height = 330
        if result.group_plan.mark2_enabled:
            from .mark2_plotting import set_hierarchy_axis
            columns = result.group_plan.state["mark2"]["selected"]
            values = [result.group_plan.mark2_labels[int(row)] for row in source_rows]
            group["mark2_axis"] = (columns, values)
            for name in ("trend", "bias", "bias-percent"):
                if name in plots:
                    axis = set_hierarchy_axis(plots[name], columns, values)
                    plot_height = max(plot_height, int(300 + axis.height()))
                    plots[name]._wafer_spacing = None
            plots["match"].getAxis("bottom").setHeight(axis.height())
        group["plot_area"].set_plot_height(plot_height)
        group["primary_height"] = plot_height
        if "wafer_card" in group:
            if (self._defer_main_wafer_metrics
                    or (self.isVisible() and not self.wafer_groups_widget.isVisible() and "wafer_summary" in group)):
                group["wafer_metrics_pending"] = True
            else:
                self._draw_wafer_metrics(parameter, group)
        self._expand_parameter_group(group)

    def _decorate_sequence_plots(self, group, data=None):
        if "annotation_data" not in group:
            return
        indices, dies, reference_name = group["annotation_data"]
        plots = group["plots"]
        trend = plots["trend"]
        card = trend.card_checkbox.isChecked()
        enabled = True
        if enabled and data is None:
            data = group.get("tem_data")
            if data is None:
                data = group.get("result", self.result).series(group["parameter"])
        series = ({"trend": [("PMISH", data["Card Value" if card else "Raw"].to_numpy(float)),
                             (reference_name, data["Reference"].to_numpy(float))],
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
                    if "TEM Mean" in data and name == "trend":
                        labels = np.asarray(dies, dtype=object)[item.xData.astype(int) - 1]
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
        result = group.get("result", self.result)
        for curve in trend_plot.listDataItems():
            if not isinstance(curve, pg.PlotDataItem) or curve.yData is None:
                continue
            name = curve.name()
            if name == "PMISH":
                values = card_value if trend_plot.card_checkbox.isChecked() else raw
            elif name == str(result.match_type):
                values = reference
            else:
                continue
            curve.setData(row, values)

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
        unit = bias_unit(mapping.reference_column, workbook.workbook_type, unit=mapping.unit)
        suffix = f" {unit}" if unit else ""
        for value in (-limit, limit):
            line = pg.InfiniteLine(value, angle=0,
                                   pen=pg.mkPen("#dc2626", width=2, style=Qt.PenStyle.DashLine))
            line.setZValue(8)
            line.setToolTip(f"Bias limit: {value:+g}{suffix}")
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
        if workbook.type2_tem:
            if data is not None:
                group["tem_data"] = data
            data = group["tem_data"]
            column = next(m.reference_column for m in workbook.mappings if m.name == parameter)
            trend_plot.point_selection.tem_menu = lambda menu, rows: self.tem.menu(
                menu, ((result.id_alignment.reference_rows[i], column) for i in rows
                       if result.id_alignment.reference_rows[i] is not None))
        else:
            trend_plot.point_selection.tem_menu = None
        if result.group_plan.enabled:
            mode = "global" if trend_plot.card_checkbox.isChecked() else "raw"
            if data is not None:
                data = data.copy()
                data["Trend value"] = data["Card Value"] if mode == "global" else data["Raw"]
            draw_group_trend(trend_plot, result, parameter, card_mode=mode,
                             group_only=not group.get("show_wafers", False), data=data)
            return
        curves = tuple(trend_plot.listDataItems())
        row, reference, raw, card_value = group["trend_data"]
        pmish = card_value if trend_plot.card_checkbox.isChecked() else raw
        if reuse and len(curves) == 2 and [item.name() for item in curves] == ["PMISH", workbook.match_type]:
            curves[0].setData(row, pmish)
            curves[1].setData(row, reference)
        else:
            for item in curves:
                trend_plot.removeItem(item)
            place_legend_above_frame(trend_plot)
            for name, values, color in (("PMISH", pmish, "#5b9bd5"),
                                        (workbook.match_type, reference, "#ed7d31")):
                trend_plot.plot(row, values, pen=pg.mkPen(color, width=TREND_LINE_WIDTH),
                    symbol=None if workbook.workbook_type == "type2" and not np.isfinite(values).any() else "o",
                    symbolSize=TREND_MARKER_SIZE, symbolBrush=color, symbolPen=None, name=name)
        if workbook.type2_tem:
            from .tem_match_ui import decorate_trend
            source = np.asarray(data.get("Source row", result.source_rows), dtype=int)
            indices = group["annotation_data"][0]
            decorate_trend(trend_plot, data.iloc[indices], source[indices])
        place_legend_above_frame(trend_plot)
        title = parameter
        trend_plot.setLabel("left", title)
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
        field = self._active_metrics_group_field()
        custom_fields = self._active_metrics_custom_fields()
        wafer_only = not custom_fields and field is None and self._metrics_wafer_only
        try:
            summary = self.result.wafer_summary(
                parameter, mark2_column=field, wafer_only=wafer_only, custom_fields=custom_fields,
                value_mode=self.metrics_value_combo.currentData())
        except ValueError:
            summary = pd.DataFrame()
            enabled = False
        group["wafer_card"].setVisible(enabled)
        # One line per wafer: the identity's newline-separated fields (wafer,
        # PAD, Lot, ...) are joined with "/" in classification order so the
        # cell shows the whole label instead of eliding after the first line.
        display = summary.drop(columns=["Mean", "Reference Mean", "Mean Bias", "STD", "Reference STD",
                                        "Metrics Key", "Metrics Labels"], errors="ignore")
        display.insert(min(2, len(display.columns)), 'Row', np.arange(1, len(display) + 1))
        group["wafer_summary"] = summary
        group["metrics_group_field"] = field
        group["metrics_custom_fields"] = custom_fields
        group["metrics_wafer_only"] = wafer_only
        group["metrics_source_plan"] = self.result.group_plan
        keys = list(summary.get("Metrics Key", summary.get("Wafer", [])))
        group["wafer_keys"] = keys
        selected = self._metrics_plot_checks().setdefault(parameter, [])
        display["Draw"] = [key in selected for key in keys]
        if "Wafer" in display.columns:
            display["Wafer"] = [
                str(value).replace("\n", "/") for value in display["Wafer"]
            ]
        if custom_fields:
            display.rename(columns={"Wafer": "Classification"}, inplace=True)
        elif field is not None:
            display.rename(columns={"Wafer": f"Mark2 · {field}"}, inplace=True)
        group["wafer_model"].tem = self.tem.active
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
                header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
                wafer_view.setColumnWidth(0, 320)
            # Only in-range sections: the wafer column keeps the free width.
            for column in range(1, columns):
                wafer_view.setColumnWidth(column, 164 if column == 1 else 104)
            if "Draw" in display:
                draw_column = display.columns.get_loc("Draw")
                wafer_view.setItemDelegateForColumn(draw_column, group["wafer_draw_delegate"])
                header.moveSection(header.visualIndex(draw_column),
                                   0 if self.workbook.workbook_type == "type1" else draw_column)
        group["wafer_selected_row"] = None
        self._draw_wafer_metric_charts(group)
        self._draw_single_wafer_plots(parameter)

    def _draw_wafer_metric_charts(self, group):
        summary = group["wafer_summary"]
        parameter = group["parameter"]
        plot_layout = group["wafer_plot_layout"]
        levels = len(group["metrics_custom_fields"])
        height = 280 + 28 * levels if levels > 1 else 280
        group["wafer_view"].setFixedHeight(height)
        scroll = group["wafer_scroll"]
        scroll.setFixedHeight(height + scroll.horizontalScrollBar().sizeHint().height())
        visible_count = 0
        for column, key in enumerate(METRIC_PLOTS):
            visible = not summary.empty and self.metrics_chart_actions[key].isChecked()
            plot = group.get(key)
            if visible and plot is None:
                plot = self._plot_widget("", "", WaferMetricPlot)
                plot.enlarge_on_double_click = True
                plot.setToolTip("Double-click to enlarge · Click a point to find its table row · Esc to clear selection")
                plot.enlargeRequested.connect(lambda metric=key: self._open_wafer_metric(group, metric))
                plot.pointSelected.connect(lambda row: self._select_wafer(parameter, row, toggle=True))
                shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), plot)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                shortcut.activated.connect(lambda: self._clear_wafer_selection(parameter))
                plot_layout.addWidget(plot, 0, column, Qt.AlignmentFlag.AlignTop)
                group[key] = plot
            if plot is not None:
                plot.setVisible(visible)
            if visible:
                visible_count += 1
                plot.setFixedSize(420, height)
                self._update_wafer_metric_plot(group, key, plot)
            if key in group["wafer_popouts"]:
                dialog, enlarged = group["wafer_popouts"][key]
                if summary.empty:
                    dialog.close()
                else:
                    self._update_wafer_metric_plot(group, key, enlarged)
        if visible_count:
            # Leave any width beyond the displayed plots to the table.
            scroll.setMaximumWidth(420 * visible_count + plot_layout.horizontalSpacing() * (visible_count - 1))
        scroll.setVisible(bool(visible_count))

    def _update_wafer_metric_plot(self, group, key, plot):
        field = group["metrics_group_field"]
        category = "Wafer ID" if group["metrics_wafer_only"] else "Wafer / Lot / PAD"
        if field is not None:
            category = f"Mark2 · {field}"
        value_label = self.metrics_value_combo.currentText()
        custom_fields = group["metrics_custom_fields"]
        columns = tuple("Wafer" if field is None else f"Mark2 · {field}" for field in custom_fields)
        if len(columns) == 1:
            category = columns[0]
        plot.set_summary(key, group["wafer_summary"], category, value_label, hierarchy_columns=columns)
        plot.highlight_row(group.get("wafer_selected_row"))

    def _open_wafer_metric(self, group, key):
        if key in group["wafer_popouts"]:
            dialog, _ = group["wafer_popouts"][key]
            if dialog.isMinimized():
                dialog.showNormal()
            dialog.raise_()
            dialog.activateWindow()
            return
        dialog = QDialog(group["wafer_card"], Qt.WindowType.Window | Qt.WindowType.WindowMinMaxButtonsHint
                         | Qt.WindowType.WindowCloseButtonHint)
        dialog.setWindowTitle(f'{group["parameter"]} · {METRIC_PLOTS[key][0]}')
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog)
        plot = self._plot_widget("", "", WaferMetricPlot)
        plot.pointSelected.connect(lambda row: self._select_wafer(group["parameter"], row, toggle=True))
        layout.addWidget(plot)
        group["wafer_popouts"][key] = (dialog, plot)
        dialog.finished.connect(lambda _result: group["wafer_popouts"].pop(key, None))
        self._update_wafer_metric_plot(group, key, plot)
        plot._settings_link = MetricPlotSettingsLink(group[key], plot)
        dialog.finished.connect(plot._settings_link.close)
        fit_window_to_screen(dialog, (960, 620), minimum=(420, 280))
        dialog.show()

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
        self._highlight_wafer_metric_plots(group, None)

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
        self._highlight_wafer_metric_plots(group, row)

    @staticmethod
    def _highlight_wafer_metric_plots(group, row):
        for key in METRIC_PLOTS:
            plot = group.get(key)
            if plot is not None and not plot.isHidden():
                plot.highlight_row(row)
        for _dialog, plot in group["wafer_popouts"].values():
            plot.highlight_row(row)

    def _wafer_checked(self, parameter, row, checked):
        group = self.plot_groups[parameter]
        label = group["wafer_keys"][row]
        selected = self._metrics_plot_checks().setdefault(parameter, [])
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
        self._metrics_plot_checks()[parameter] = []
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
        selected = self._metrics_plot_checks()[parameter]
        labels = group["wafer_keys"]
        for label in tuple(details):
            if label not in selected or label not in labels or (not self.tem.active and pd.isna(summary.iloc[labels.index(label)]["Slope"])):
                group["wafer_detail_layout"].removeWidget(details[label]["card"])
                removed = details.pop(label)["card"]
                removed.hide()
                removed.deleteLater()
        mapping = next(m for m in self.workbook.mappings if m.name == parameter)
        plan = self.result.group_plan
        mark2_grouping = ({"mark2_enabled": True, "mark2": plan.state["mark2"]}
                          if plan.mark2_enabled else None)
        field = group["metrics_group_field"]
        wafer_only = group["metrics_wafer_only"]
        custom_fields = group["metrics_custom_fields"]
        by_row = self.workbook.matching_keys.get("by_row", False)
        signature = (mapping, self.workbook.result_mode, self._selected_bias_views(),
                     mark2_grouping, field, wafer_only, custom_fields, by_row)
        for label in selected:
            if label not in labels:
                continue
            row = labels.index(label)
            if pd.isna(summary.iloc[row]["Slope"]) and not self.tem.active:
                continue
            if self.tem.active:
                # Keep original Raw row IDs for selection and point actions in the detail panel.
                rows = self.result.wafer_source_rows(row, mark2_column=field, wafer_only=wafer_only,
                                                     custom_fields=custom_fields)
                scoped = self.result.plot_scope(rows, local_card=True, label=label)
                scoped.group_plan.enabled = False
                detail = details.get(label)
                if detail is None:
                    detail = self._create_plot_group(parameter, "single-tem:" + json.dumps([parameter, label]))
                    details[label] = detail
                else:
                    for plot in detail["plots"].values():
                        plot.clear()
                detail.update(workbook=self.workbook, result=scoped, source_raw=scoped._raw)
                detail["card"].findChild(_ParameterDragHandle).setText("⋮⋮  " + parameter + " · " + str(summary.iloc[row]["Wafer"]))
                self._draw_parameter_group(parameter, detail)
                self._single_wafer_tick_labels(detail)
                detail["card"].setFixedHeight(54 + detail["plot_scroll"].height())
                continue
            reference, raw = self.result.wafer_frames(row, mark2_column=field, wafer_only=wafer_only,
                                                     custom_fields=custom_fields)
            if self.workbook.workbook_type == "type2" and not by_row:
                # Repeated Raw IDs can share one aligned REF row. The detail
                # workbook matches again, so keep one copy of each source REF.
                reference = reference.drop_duplicates().reset_index(drop=True)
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
                                     grouping_state=mark2_grouping,
                                     workbook_type=self.workbook.workbook_type,
                                     matching_keys=self.workbook.matching_keys,
                                     wafer_id_mapping=self.workbook.wafer_id_mapping,
                                     result_mode=self.workbook.result_mode, bias_views=self.workbook.bias_views,
                                     bias_mode=self.workbook.bias_mode, bias_limit=self.workbook.bias_limit)
                detail.update(workbook=book, result=book.analyze(metadata_from=detail["result"]),
                              source_reference=reference, source_raw=raw)
                self._draw_parameter_group(parameter, detail, refresh="values")
                continue
            if detail is not None:
                group["wafer_detail_layout"].removeWidget(detail["card"])
                detail["card"].hide()
                detail["card"].deleteLater()
            if custom_fields:
                storage_key = "single-custom:" + json.dumps([custom_fields, parameter, label], ensure_ascii=False)
            elif field is None:
                prefix = "single-wafer-only:" if wafer_only else "single-wafer:"
                storage_key = prefix + json.dumps([parameter, label], ensure_ascii=False)
            else:
                storage_key = "single-mark2:" + json.dumps([field, parameter, label], ensure_ascii=False)
            detail = self._create_plot_group(parameter, storage_key)
            caption = summary.iloc[row]["Wafer"]
            if field is not None:
                caption = f"{field}: {caption}"
            detail["card"].findChild(_ParameterDragHandle).setText("⋮⋮  " + parameter + " · " + caption.replace("\n", " / "))
            detail["workbook"] = MatchWorkbook(reference, raw, [mapping], match_type=self.workbook.match_type,
                                              grouping_state=mark2_grouping,
                                              workbook_type=self.workbook.workbook_type,
                                              matching_keys=self.workbook.matching_keys,
                                              wafer_id_mapping=self.workbook.wafer_id_mapping,
                                              result_mode=self.workbook.result_mode, bias_views=self.workbook.bias_views,
                                              bias_mode=self.workbook.bias_mode, bias_limit=self.workbook.bias_limit)
            detail["result"] = detail["workbook"].analyze()
            detail.update(source_reference=reference, source_raw=raw, signature=signature)
            details[label] = detail
            self._draw_parameter_group(parameter, detail)
            self._single_wafer_tick_labels(detail)
            detail["card"].setFixedHeight(54 + detail["plot_scroll"].height())
        for label in selected:
            if label in details:
                group["wafer_detail_layout"].removeWidget(details[label]["card"])
                group["wafer_detail_layout"].addWidget(details[label]["card"])
                details[label]["card"].show()

    def _single_wafer_tick_labels(self, detail):
        if detail["result"].group_plan.mark2_enabled:
            return
        raw = detail["source_raw"]
        column = next((c for c in raw if str(c).casefold().replace(" ", "") == "dieseq"), None)
        labels = [str(v) for v in raw[column]] if column is not None else [str(i + 1) for i in range(len(raw))]
        for name in ("trend", "bias", "bias-percent"):
            plot = detail["plots"].get(name)
            if plot is None:
                continue
            def refresh(*_, target=plot):
                low, high = target.getViewBox().viewRange()[0]
                width = max(1., target.getViewBox().sceneBoundingRect().width())
                metrics = QFontMetrics(target.font())
                start, end = max(0, int(np.ceil(low)) - 1), min(len(labels) - 1, int(high) - 1)
                count = min(max(0, end - start + 1), max(1, int(width / 55)))
                indices = np.unique(np.linspace(start, end, count, dtype=int)) if count else []
                ticks, previous_edge = [], -float("inf")
                for i in indices:
                    x = (int(i) + 1 - low) * width / max(1e-9, high - low)
                    half = metrics.horizontalAdvance(labels[i]) / 2
                    if x - half >= max(0, previous_edge + 8) and x + half <= width:
                        ticks.append((int(i) + 1, labels[i]))
                        previous_edge = x + half
                target.getAxis("bottom").setTicks([ticks])
            plot.setLabel("bottom", "Die Seq" if column is not None else "Measurement order")
            plot.getAxis("bottom").setHeight(40)
            plot.getViewBox().sigResized.connect(refresh)
            plot.getViewBox().sigRangeChanged.connect(refresh)
            refresh()

    def _resize_results_for_plot_groups(self):
        total = 64
        wafer_total = 64 + self.metrics_group_bar.sizeHint().height()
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
                                + group["wafer_metrics_layout"].sizeHint().height())
                details = group["wafer_details"]
                if details:
                    wafer_height += (layout.spacing() + sum(d["card"].height() for d in details.values())
                                     + group["wafer_detail_layout"].spacing() * (len(details) - 1))
                layout.invalidate()
                group["wafer_card"].setFixedHeight(wafer_height)
                wafer_total += wafer_height + self.wafer_groups_layout.spacing()
        result_height = max(total, wafer_total)
        upper_sizes = self.setup_splitter.sizes()[:2]
        self.results_panel.setMinimumHeight(max(520, result_height))
        if self.workbook_type == "type2":
            self._size_type2_panels(*upper_sizes)
            return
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
        if self.workbook_type == "type2":
            self._size_type2_panels(*sizes[:2])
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

    def _export_stage_result(self, book):
        """Borrow an exact result without sharing mutable export caches."""
        from copy import copy
        from .match_groups import applied_state
        cached = self._result_cache.get(book.result_mode)
        if not book.type2_tem and cached is not None and cached[0] == self._analysis_inputs(book.result_mode):
            result = cached[1]
            state = applied_state(book.grouping_state)
            plan = result.group_plan
            flags = state.pop("flags", None)
            if flags is None:
                flags = book.test_flags.iloc[:, 0].tolist()
            flags = flags + [""] * (len(plan.raw) - len(flags))
            shared_selection = plan.enabled or state["data_selection"] is not None
            same_final_ids = (book.result_mode != "final" or not shared_selection
                              or book.final_match_raw is None or row_ids(book.raw) == plan.ids)
            if ({key: value for key, value in plan.state.items() if key != "flags"} == state
                    and result._mappings == book.mappings
                    and same_final_ids and plan.order_frame["TestFlag"].tolist() == flags
                    and result._card_source == book.card_sources[book.result_mode]
                    and result.bias_mode == book.bias_mode and result.match_type == book.match_type
                    and result.bias_limit == book.bias_limit):
                detached = copy(result)
                detached._measurements = dict(result._measurements)
                detached._measurement_spans = dict(result._measurement_spans)
                detached._group_cards = dict(result._group_cards)
                detached._metrics_group_cache = dict(getattr(result, "_metrics_group_cache", {}))
                return detached
        return book.analyze()

    def _export_plan(self, *, outline_only=False):
        """Gather stage data and report outlines before any child plot capture."""
        from copy import copy
        from .analysis_export import window_report_outline
        from .excel_export import stage_suffix

        if self.result is None:
            self.run_analysis()
        elif not self._analysis_current:
            self.run_analysis(apply_groups=False)
        else:
            self.workbook = self.current_workbook()
        # Correlation and Trend have optional sheets based on successful draws.
        # Resolve an in-flight draw before listing them. Map and Dynamic each
        # have a fixed output name and can wait until selected.
        if not outline_only or any(
            child.workspace_type == "correlation_trend" and any(
                page.has_drawn_once or page.background_render_pending
                for page in (child.correlation_page, child.sequence_page)
            ) for child in self._stage_windows
        ):
            self.finish_linked_updates()
        stages = []
        extra_frames = []
        # Capture both stages without switching the UI or accepting drafts.
        for mode in ("preview", "final"):
            raw = self.raw_frame if mode == "preview" else self.final_match_frame
            if raw.empty:
                if getattr(self.workbook, f"{mode}_raw") is not None:
                    extra_frames.append((f"FullMap{stage_suffix(mode)}", mode))
                continue
            book = copy(self.workbook)
            book.result_mode = mode
            result = self._export_stage_result(book)
            extra = []
            if (getattr(book, f"{mode}_map") is not None
                    or getattr(book, f"{mode}_raw") is not None):
                extra.append(("FullMap", mode))
            stages.append((book, result, raw, extra))
        reports = []
        sources = []
        for child in tuple(self._stage_windows):
            scope = str(getattr(child, "_managed_scope", "Analysis"))
            name = window_metadata(scope, self._workspace_states.get(scope, {}))["name"]
            report = window_report_outline(child)
            report["suffix"] = stage_suffix(scope_parts(scope)[1])
            if child.workspace_type == "wafer_map":
                report.update(scope=scope, fullmap_parameters=self.workbook.parameter_order)
            reports.append((f"{name} ", report))
            sources.append(child)
        open_scopes = {str(getattr(child, '_managed_scope', '')) for child in self._stage_windows}
        saved_scopes = {scope for scope, state in self._workspace_states.items()
                        if scope.split('.')[0] in {'map', 'dynamic'} and not state.get('deleted')}
        for kind in ('map', 'dynamic'):
            for stage in ('preview', 'final'):
                if getattr(self, f'{stage}_{kind}_frame') is not None:
                    saved_scopes.add(f'{kind}.{stage}')
        for scope in sorted(saved_scopes - open_scopes):
            kind, stage = scope_parts(scope)
            saved = self._workspace_states.get(scope, {})
            if saved.get('deleted'):
                continue
            frame = self._workspace_frames.get(f'{scope}.input_data')
            if frame is None and scope == f'{kind}.{stage}':
                frame = getattr(self, f'{stage}_{kind}_frame')
            if frame is None and kind == "map":
                # A linked map derives data from the corresponding stage.
                raw = self.final_match_frame if stage == "final" and not self.final_match_frame.empty else self.raw_frame
                if (self._single_stage_window() and getattr(self.workbook, f"{stage}_raw") is None
                        or raw.empty):
                    continue
            elif frame is None or frame.empty:
                continue
            report = {"kind": kind, "suffix": stage_suffix(stage), "frames": {"Data": None},
                      "plots": [], "pictures": []}
            if kind == 'map':
                report.update(scope=scope, fullmap_parameters=self.workbook.parameter_order)
            name = window_metadata(scope, saved)['name']
            reports.append((f'{name} ', report))
            sources.append((scope, frame, saved))
        groups = {}
        for stage, result, _, _ in stages:
            mode = stage.result_mode
            source = stage.card_sources[mode]
            if (stage.workbook_type == "type2" and mode in self._multi_scatter_stages
                    and source["mode"] == "group" and source["scope"]):
                rows = np.asarray(result.source_rows, dtype=int)
                groups[mode] = [(label, active, rows[indices]) for label, active, indices
                                in scatter_groups(result.group_plan, source["scope"], rows)]
        return {"scatter_groups": groups, "book": self.workbook, "stages": stages, "reports": reports, "extra_frames": extra_frames,
                "metrics": self._metrics_export_settings(stages), "plot_labels": dict(self._plot_label_options["trend"]),
                "wafer_statistics_options": {"plot_type": self.match_statistics_page.plot_type,
                                            "zoom_bar_y_axis": self.match_statistics_page.zoom_bar_y_axis,
                                            "raw_legend": self.match_statistics_page.raw_legend}}, sources

    def excel_export_sheet_plan(self, *, native, preview=False):
        from .export_sheets import export_sheet_contents
        self.tem_export_options = {}
        plan, sources = self._export_plan(outline_only=True)
        report_outputs, frame_outputs = {}, {}
        contents = export_sheet_contents(plan, matching=True, native=native,
                                         report_outputs=report_outputs, frame_outputs=frame_outputs)

        def capture(selected, cancelled, *, image_dpi=None):
            for stage, *_ in plan["stages"]:
                if stage.type2_tem:
                    stage.tem = dict(stage.tem, **self.tem_export_options)
            snapshot = self.excel_export_snapshot(plan, sources, report_outputs, frame_outputs, selected,
                                                  cancelled=cancelled, image_dpi=image_dpi)
            included = {source[0].result_mode for name, (kind, source) in contents.items()
                        if name in selected and kind == "match" and source[-1] == "all"}
            snapshot["scatter_groups"] = {mode: groups for mode, groups in plan["scatter_groups"].items()
                                          if mode in included}
            return snapshot

        if not preview:
            return list(contents), capture
        from .export_preview import preview_charts
        charts = preview_charts(contents, plot_labels=plan['plot_labels'], native=native,
                                scatter_groups=plan['scatter_groups'])
        child_names = set().union(*report_outputs.values())
        fullmap_sheets = {name for name, (kind, _) in contents.items() if kind == 'fullmap'}
        child_names.update(fullmap_sheets)

        def load_chart_sheet(name, cancelled):
            snapshot = capture([name], cancelled)
            captured = export_sheet_contents(snapshot, matching=True, native=native)
            return preview_charts({name: captured[name]}, plot_labels=plan['plot_labels'], native=native).get(name, ())

        bias_percent = any('percent' in stage.bias_views for stage, *_ in plan['stages']) if plan['stages'] else None
        return list(contents), capture, charts, child_names - charts.keys(), load_chart_sheet, bias_percent, fullmap_sheets

    def excel_export_snapshot(self, plan=None, sources=None, report_outputs=None,
                              frame_outputs=None, selected=None, *, cancelled=lambda: False, image_dpi=None):
        """Capture selected reports and detach the inputs for the Excel writer."""
        from copy import copy
        from .analysis_export import capture_saved_window, capture_window

        if plan is None:
            plan, sources = self._export_plan()
        book = plan["book"]
        parameters = [mapping.name for mapping in book.mappings]
        plot_labels = dict(self._plot_label_options["trend"])
        reports = []
        chosen = None if selected is None else set(selected)
        for index, ((prefix, outline), source) in enumerate(zip(plan["reports"], sources)):
            if cancelled():
                raise InterruptedError("Export cancelled")
            if chosen is not None and not chosen.intersection(report_outputs.get(index, ())):
                reports.append((prefix, dict(outline, omitted=True)))
                continue
            if isinstance(source, tuple):
                scope, frame, saved = source
                kind, stage = scope_parts(scope)
                if frame is None:
                    frame = book.stage_frame(stage, apply_card=False, apply_selection=False)
                selections = self._map_selection_states if kind == "map" else self._dynamic_selection_states
                source_book = copy(book)
                source_book.result_mode = stage
                report = capture_saved_window(kind, frame, scope=scope, saved=saved,
                                              selection=selections.get(stage), workbook=source_book,
                                              parameters=parameters, image_dpi=image_dpi)
            else:
                report = capture_window(source, image_dpi=image_dpi)
            if "fullmap_parameters" in outline:
                options = getattr(self, "tem_export_options", {}) if book.type2_tem else {}
                if book.type2_tem and not options.get("fullmap_radius"):
                    report["pictures"] = [pic for pic in report["pictures"] if pic[0] != "Radius"]
                report.update(scope=outline["scope"], fullmap_parameters=parameters,
                              include_fullmap_trends=(options.get("fullmap_trend", False) if book.type2_tem
                                                      else book.match_type == "TEM"), plot_labels=plot_labels)
            reports.append((prefix, report))
        def include_frame(stage, index):
            return chosen is None or frame_outputs.get((stage, index)) in chosen

        stages = []
        for stage, result, raw, frames in plan["stages"]:
            if cancelled():
                raise InterruptedError("Export cancelled")
            stage_frames = [(title, stage.stage_frame(mode, analysis_result=result)
                             if include_frame(mode, index) else None)
                            for index, (title, mode) in enumerate(frames)]
            stages.append((stage, result, raw.copy(deep=True), stage_frames))
        extra_frames = [(title, book.stage_frame(mode) if include_frame(None, index) else None)
                        for index, (title, mode) in enumerate(plan["extra_frames"])]
        return {"scatter_groups": plan["scatter_groups"],
                "reference": self.reference_model.document_frame(), "stages": stages, "reports": reports,
                "extra_frames": extra_frames, "plot_labels": plot_labels, "fullmap_parameters": parameters,
                "metrics": plan["metrics"], "wafer_statistics_options": plan["wafer_statistics_options"]}

    def _metrics_export_settings(self, stages):
        keys = self._selected_metrics_charts()
        if not keys or (self.workbook_type != "type2" and self.workbook.match_type not in {"NOVA", "KLA"}):
            return None
        active_mode = self.workbook.result_mode
        result = next((result for _, result, _, _ in stages if result.result_mode == active_mode), None)
        if result is None or not result.parameter_names:
            return None
        custom_fields = self._active_metrics_custom_fields()
        field = self._active_metrics_group_field()
        wafer_only = not custom_fields and field is None and self._metrics_wafer_only
        classification = {"mark2_column": field, "wafer_only": wafer_only, "custom_fields": custom_fields}
        try:
            if result.wafer_summary(result.parameter_names[0], **classification).empty:
                return None
        except ValueError:
            return None
        return {"stage": active_mode, "classification": classification, "charts": keys,
                "value_mode": self.metrics_value_combo.currentData(),
                "parameters": self.workbook.parameter_order}

    def export_excel(self, path, *, native=True, images=None):
        """Export a human-readable workbook with native, cell-bound Excel charts."""
        target = Path(path).with_suffix(".xlsx")
        from .export_job import confirm_multi_scatter, scatter_sizes
        snapshot = self.excel_export_snapshot()
        if native and not confirm_multi_scatter(self, scatter_sizes(snapshot)):
            return None
        write_workbook(target, native=native, images=images, **snapshot)
        self.result_status.setText(f"Exported {target.name}")
        return target

    def export_excel_dialog(self):
        try:
            default = str(Path.home() / f"matching-{self.workbook.result_mode if self.workbook else 'result'}.xlsx")
            path, _ = QFileDialog.getSaveFileName(self, "Export Excel", default, "Excel Workbook (*.xlsx)")
            if path:
                from .export_job import start_export
                start_export(self, path, None, matching=True, sheet_plan=self.excel_export_sheet_plan)
        except Exception as error:
            QMessageBox.warning(self, "Cannot export Excel", str(error))

    def _update_export_menu(self):
        type2 = self.workbook_type == "type2"
        has_raw = not self._active_raw_frame().empty
        self.export_wafer_mapping_action.setEnabled(type2 and (has_raw or bool(self.wafer_id_mapping["records"])))
        self.export_mark2_action.setEnabled(type2 and self.group_controls.mark2_export_button.isEnabled())
        self.export_ref_action.setEnabled(self.analyze_button.isEnabled())

    def export_ref_dialog(self):
        from .export_sheet_dialog import ExportSheetDialog
        from .ref_export import ref_mappings, ref_offset_option, write_ref

        try:
            book = self.current_workbook()
            raw = self._active_raw_frame()
            mappings = ref_mappings(book, raw)
            offset_field, unavailable = ref_offset_option(book)
            offset_result = None
            if offset_field is not None:
                try:
                    offset_result = self._export_stage_result(book)
                    offsets = offset_result.mark2_offset_table().to_numpy(float)
                    if not np.isfinite(offsets).any():
                        unavailable = "No offsets are available. Check the Card and matched Raw/REF pairs for this field."
                except ValueError as error:
                    unavailable = f"Could not calculate Mark2 Offset. {error}"
            dialog = ExportSheetDialog([mapping.name for mapping in mappings], self,
                                       title="Export REF",
                                       prompt="Select parameter columns to export in the active Raw Data order.")
            try:
                compensate = QCheckBox("Apply Mark2 Offset to REF", dialog)
                compensate.setEnabled(not unavailable)
                layout = dialog.layout()
                layout.insertWidget(layout.indexOf(dialog.buttons), compensate)
                if unavailable:
                    reason = _label(unavailable, "hint")
                    reason.setTextFormat(Qt.TextFormat.PlainText)
                    reason.setWordWrap(True)
                    layout.insertWidget(layout.indexOf(dialog.buttons), reason)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                selected = set(dialog.selected_sheets())
                apply_offset = compensate.isChecked()
            finally:
                dialog.deleteLater()
            path, _ = QFileDialog.getSaveFileName(self, "Export REF", "REF.xlsx", "Excel Workbook (*.xlsx)")
            if path:
                saved = write_ref(path, book, raw, [mapping for mapping in mappings if mapping.name in selected],
                                  offset_result=offset_result if apply_offset else None)
                self.statusBar().showMessage(f"REF exported: {saved}", 10000)
        except Exception as error:
            QMessageBox.warning(self, "Cannot export REF", str(error))

    def save_plot_images(self, folder):
        """Compatibility entry point for the Matplotlib export route."""
        return self.export_matplotlib(folder)

    def save_images_dialog(self):
        try:
            path, _ = QFileDialog.getSaveFileName(self, "Export Matplotlib", "matching-matplotlib.xlsx", "Excel Workbook (*.xlsx)")
            if path:
                from .export_job import start_export
                start_export(self, path, None, matching=True, native=False, sheet_plan=self.excel_export_sheet_plan)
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
    def save_workbook(self, path, *, capture_children=True, child=None):
        commit_editors(self)
        if self._workbook_note_window is not None and not self._workbook_note_window.flush_changes():
            return None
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
            self.tem.saving_other = child is not None and not capture_children
            if self.tem.child and not self.tem.saving_other:
                self.tem.child.finish_input()
            snapshot = self.workspace_snapshot()
            candidate = self._accepted_workspace_state()
        finally:
            self.tem.saving_other = False
            # Candidate construction must not accept anything before durable IO.
            self._restore_accepted_workspace_state(previous)
        expected = self.document.revision if target == self.document.path else self.document.selected_target_revision
        from .workspace_document import document_io, large_spectra_payload
        saved = (document_io(self, lambda: save_workspace(target, snapshot, expected_revision=expected), "Saving Workbook…")
                 if large_spectra_payload(snapshot, target) else save_workspace(target, snapshot, expected_revision=expected))
        self.document.last_warning = "; ".join(snapshot.warnings)
        self._restore_accepted_workspace_state(candidate)
        self.workbook_path = Path(saved).resolve()
        self._update_workbook_note_title()
        self.document.path = self.workbook_path
        self.document.revision = snapshot.revision
        self.document.untrusted_recovery = False
        if capture_children:
            self._recovered_children.clear()
        if self.tem.active and (capture_children or child is None):
            self.tem.accepted(snapshot.states["match"]["tem"])
        self.document.mark_clean(snapshot)
        for scope, spectra in self._spectra_windows.items():
            if spectra.document.path is None:
                spectra.document.mark_clean(WorkspaceSnapshot(
                    "spectra_viewer", {"spectra": snapshot.frames[f"{scope}.spectra"]},
                    {"ui": snapshot.states[scope]["ui"]},
                ))
            else:
                spectra.document.refresh_identity()
        for workspace, baseline in baselines.items():
            workspace.document.mark_clean(baseline)
            workspace._use_workbook_data = False
            scope = getattr(workspace, "_managed_scope", "")
            workspace._independent_data = bool(self._workspace_states.get(scope, {}).get("data_override"))
        # Everything below is auxiliary to an already committed file.
        try:
            self._set_saved_grr_report(None)
            self.workbook = None if snapshot.states["match"]["draft"] else MatchWorkbook.from_snapshot(snapshot)
            self.reveal_wkb_action.setEnabled(True)
            for workspace in children:
                model = getattr(workspace, "model", None)
                if model is not None and hasattr(model, "undo"):
                    model.undo.setClean()
            for workspace in self._stage_windows:
                if hasattr(workspace, "document"):
                    workspace.document.refresh_identity()
            self.document.refresh_identity()
            if self.document.has_changes():
                self.document.write_recovery()
            else:
                self.document.remove_recovery()
            self._save_grr_report(saved, snapshot)
            warning = f" · Warning: {self.document.last_warning}" if self.document.last_warning else ""
            self._set_status(f"Saved {saved.name}{warning}")
            LOGGER.info("WKB saved: %s", saved)
        except Exception as error:
            self.document.last_warning = str(error)
            LOGGER.warning("Workbook saved; auxiliary update failed: %s", error)
            self.statusBar().showMessage(f"Workbook saved; auxiliary update failed: {error}", 8000)
        return saved

    def _save_grr_report(self, saved, snapshot):
        from . import dynamic_grr
        from .workspace_document import document_io

        scope, inputs = dynamic_grr.match_inputs(snapshot)
        if not inputs:
            return
        try:
            warning = document_io(self, lambda: dynamic_grr.save_match_report(saved, snapshot.revision, inputs),
                                  "Saving GRR Excel report…")
        except Exception as error:
            warning = f"GRR report was not saved: {error}"
            LOGGER.warning(warning)
            if isinstance(error, dynamic_grr.GrrReportWriteError):
                QMessageBox.warning(self, "Could not update GRR Excel",
                                    f"The Match Workbook was saved. The companion report could not be updated.\n\n"
                                    f"{error.path}\n\nClose the report in Excel and save the Match Workbook again.")
        else:
            if self.document.path == saved and self.document.revision == snapshot.revision:
                self._set_saved_grr_report(dynamic_grr.match_report_path(saved), scope)
        if warning:
            self.document.last_warning = "; ".join(filter(None, (self.document.last_warning, warning)))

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
            self._remember_recent_wkb(saved)
            return saved
        except Exception as error:
            LOGGER.exception("Cannot save WKB")
            QMessageBox.warning(self, "Cannot save WKB", str(error))

    def save_wkb_dialog(self, *, capture_children=True, child=None, name_workbook=False):
        try:
            default_source = (
                self.workbook_path
                if self.workbook_path is not None
                else Path.home() / "matching-analysis.mwkb"
            )
            if default_source.suffix.lower() == ".bak":
                default_source = default_source.with_suffix("")
            fields = self._filename_fields
            if name_workbook or (self.workbook_type == "type1" and self._manual_type1_mappings):
                from .workbook_naming import choose_workbook_name, legacy_fields
                naming = choose_workbook_name(self, fields or legacy_fields(self.workbook_path))
                if naming is None:
                    return None
                filename, fields = naming
                default_source = default_source.with_name(filename)
            default = str(workspace_path(default_source, self.workspace_type))
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Save Matching Workbook As",
                default,
                "Matching Workbook (*.mwkb)",
            )
            if path:
                previous_fields = self._filename_fields
                self._filename_fields = fields
                saved = None
                try:
                    saved = self.save_workbook(path, capture_children=capture_children, child=child)
                finally:
                    if saved is None:
                        self._filename_fields = previous_fields
                self._remember_recent_wkb(saved)
                return saved
        except Exception as error:
            LOGGER.exception("Cannot save WKB")
            QMessageBox.warning(self, "Cannot save WKB", str(error))

    @recovery_decision
    def load_workbook(self, path, *, analysis_settings=None):
        if not self.require_workbook_note_closed():
            return None
        if getattr(self, "_foreground_workbook_operation", False):
            return None
        self._foreground_workbook_operation = True
        try:
            with opening_workbook_progress(self, "Reading Workbook…") as progress:
                return self._load_workbook(path, analysis_settings, progress)
        finally:
            self._foreground_workbook_operation = False

    def _read_workbook(self, path):
        snapshot = load_workspace(path, expected_type=self.workspace_type, defer_spectra=True)
        group_state(snapshot.states["match"].get("grouping_state"))
        normalize_plot_layouts(snapshot.states.get("match_ui", {}).get("plot_layouts"))
        _metric_highlighting_limits(snapshot.states.get("match_ui", {}).get("metric_highlighting"))
        workbook = None if snapshot.states["match"].get("draft") else MatchWorkbook.from_snapshot(snapshot)
        return snapshot, workbook

    def _load_workbook(self, path, analysis_settings, progress):
        snapshot, workbook = progress.compute(lambda: self._read_workbook(path))
        if analysis_settings is not None:
            analysis_settings = normalized_analysis_settings({
                "workbook_type": snapshot.states["match"].get("workbook_type", "type1"),
                **analysis_settings,
            })
        progress.suspend()
        if not self.document.confirm_close():
            return None
        progress.resume("Restoring tables and groups…")
        progress.step("Restoring tables and groups…")
        if snapshot.revision != file_revision(path):
            snapshot, workbook = progress.compute(lambda: self._read_workbook(path))
        if self._spectra_windows:
            from .spectra_workbook import close_children
            close_children(self)
        self._close_stage_workspaces(tuple(self._stage_windows))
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
        baseline = self.restore_workspace(snapshot, analysis_settings=analysis_settings if changed_settings else None,
                                          workbook=workbook, progress=progress)
        self.document.path = self.workbook_path
        self.document.revision = snapshot.revision
        self.document.untrusted_recovery = False
        self.document.mark_clean(baseline if changed_settings else None)
        from . import dynamic_grr
        scope, inputs = dynamic_grr.match_inputs(snapshot)
        if inputs:
            self._set_saved_grr_report(dynamic_grr.existing_match_report(self.workbook_path), scope)
        self._remember_recent_wkb(path)
        return self.workbook or snapshot

    def _restore_analyzed_workbook(self, workbook, path, *, analysis_settings=None, mapping_choices=None,
                                   progress=None):
        self.workbook_type = workbook.workbook_type
        self._card_sources = card_sources(workbook.card_sources)
        self.wafer_id_mapping = deepcopy(workbook.wafer_id_mapping)
        self._wafer_mapping_cache.clear()
        self._wafer_mapping_revision += 1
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
        frames = ((self.reference_model, self.reference_frame), (self.raw_model, self.raw_frame),
                  (self.final_raw_model, self.final_match_frame))
        if progress is not None:
            from .sheet import prepare_sheet_frame
            sources = tuple(frame for _, frame in frames)
            prepared = progress.compute(lambda: [prepare_sheet_frame(frame) for frame in sources])
        else:
            prepared = (None,) * len(frames)
        for (model, frame), table in zip(frames, prepared):
            self._load_input_sheet(model, frame, prepared=table)
            if progress is not None:
                progress.step("Restoring tables and groups…")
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
        if progress is not None:
            progress.step("Restoring analysis results…")
            self.result = self._analyze_workbook(self.workbook, progress=progress)
        else:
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
        if progress is not None:
            self._draw_all_parameters(progress=progress)
        else:
            self._draw_all_parameters()
        self.group_plot_page.set_result(self.result)
        self._publish_match_statistics()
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
        if not self.require_workbook_note_closed():
            return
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
        if not self.require_workbook_note_closed():
            return None
        from .workbook_startup import WorkbookStartupDialog
        dialog = WorkbookStartupDialog(self, new=new)
        try:
            if dialog.exec() != dialog.DialogCode.Accepted:
                return None
            if dialog.path is not None:
                return self.load_workbook(dialog.path)
            settings = dialog.settings()
            if not self.document.confirm_close():
                return None
            self._auto_run_enabled = False
            self._auto_run_pending = False
            self.workbook_path = None
            self.document.path = None
            self.document.revision = None
            self.document.untrusted_recovery = False
            self.reveal_wkb_action.setEnabled(False)
            snapshot = WorkspaceSnapshot("match_workbook", {
                "reference": pd.DataFrame(), "raw": pd.DataFrame(),
            }, {"match": {**settings, "draft": True},
                "match_ui": {"manual_type1_mappings": settings["workbook_type"] == "type1"}})
            self.restore_workspace(snapshot)
            self.document.mark_clean()
            return snapshot
        finally:
            dialog.deleteLater()


def _safe_filename(value):
    safe = "".join(character if character.isalnum() or character in "-_" else "-"
                   for character in str(value).strip())
    return safe.strip("-") or "parameter"



__all__ = ["DataFrameModel", "MatchingWindow", "clipboard_frame"]
