"""Desktop shell: editable data and wafer/parameter selection."""
from copy import deepcopy
from contextlib import contextmanager
from pathlib import Path
from math import isfinite

import pandas as pd
from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, QSize, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QKeySequence
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLayout, QLineEdit, QMainWindow, QMessageBox, QPushButton,
    QMenu, QScrollArea, QSpinBox, QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)
from PyQt6.QtWidgets import QApplication

from .data import inspect_table, read_table
from .widgets import DieColumnComboBox, WaferColumnButton
from .diagnostics import get_logger
from .sheet import (
    DuplicateHeaderBanner, SheetModel, SheetView, clipboard_rows, column_letter, table_size_text,
)
from .plot_page import PlotPage
from .radius_page import RadiusPage
from .measurements import default_identity_columns, detect_measurements
from .appearance import fit_window_to_screen, help_title_label
from .settings import apply_theme, recent_wkb_paths
from .workspace_store import EXTENSIONS, WORKSPACE_FILTER, WORKSPACE_LABELS, WorkspaceSnapshot, file_revision, load_workspace, is_workspace_path
from .workspace_document import WkbDocument, analysis_state, restore_analysis_state, recovery_decision, recovery_directory


DEFAULT_UNCHECKED_PARAMETERS = {"mse", "gof", "ngof", "lbh", "regiter", "reglter", "cindex"}
LOGGER = get_logger()


def parameter_checked_by_default(name):
    normalized = "".join(character.lower() for character in str(name) if character.isalnum())
    return normalized not in DEFAULT_UNCHECKED_PARAMETERS


def label(text, role="muted"):
    widget = QLabel(text)
    widget.setObjectName(role)
    return widget


def button(text, callback, role=""):
    widget = QPushButton(text)
    widget.setObjectName(role)
    widget.clicked.connect(callback)
    return widget


class ChoiceTree(QTreeWidget):
    """Treat the full visible row as the checkbox hit area."""

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self.refresh_row_heights()

    def refresh_row_heights(self):
        """Multi-line rows follow the current font; stale hints hide them."""
        metrics = self.fontMetrics()
        for index in range(self.topLevelItemCount()):
            item = self.topLevelItem(index)
            lines = max(1, len(item.text(0).splitlines()))
            item.setSizeHint(0, QSize(0, metrics.lineSpacing() * lines + 12))

    def mousePressEvent(self, event):
        left = event.button() == Qt.MouseButton.LeftButton
        self._pressed_item = self.itemAt(event.position().toPoint()) if left else None
        self._pressed_state = self._pressed_item.checkState(0) if self._pressed_item else None
        super().mousePressEvent(event)
        if left and self._pressed_item is None:
            self.clearSelection()
            self.setCurrentItem(None)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        pressed, before = getattr(self, "_pressed_item", None), getattr(self, "_pressed_state", None)
        super().mouseReleaseEvent(event)
        if (event.button() == Qt.MouseButton.LeftButton and item is pressed
                and item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable
                and item.checkState(0) == before):
            state = Qt.CheckState.Unchecked if before == Qt.CheckState.Checked else Qt.CheckState.Checked
            item.setCheckState(0, state)
        self._pressed_item = None


def choices(headers):
    widget = ChoiceTree()
    widget.setColumnCount(len(headers))
    widget.setHeaderLabels(headers)
    widget.setRootIsDecorated(False)
    widget.setUniformRowHeights(True)
    widget.setAlternatingRowColors(False)
    widget.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
    widget.header().setStretchLastSection(False)
    widget.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    widget.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    return widget


class CheckMenu(QMenu):
    """Keep the popup open while toggling multiple grouping criteria."""

    def mouseReleaseEvent(self, event):
        action = self.actionAt(event.pos())
        if action and action.isCheckable():
            action.trigger()
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class WaferSelectionPanel(QFrame):
    def __init__(self, *, include_die=False):
        super().__init__(objectName="panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        heading = QHBoxLayout()
        heading.addWidget(help_title_label("Wafers", "Checked metadata headers form one measurement identity."))
        heading.addStretch()
        self.all_button = QPushButton("All", objectName="link")
        self.none_button = QPushButton("None", objectName="link")
        heading.addWidget(self.all_button)
        heading.addWidget(self.none_button)
        layout.addLayout(heading)
        self.group_picker = WaferColumnButton("Select grouping columns", objectName="groupPicker")
        self.group_menu = CheckMenu(self.group_picker)
        self.group_picker.setMenu(self.group_menu)
        self.group_menu.aboutToShow.connect(lambda: self.group_menu.setMinimumWidth(self.group_picker.width()))
        layout.addWidget(self.group_picker)
        if include_die:
            self.die_picker = DieColumnComboBox()
            layout.addWidget(self.die_picker)
        record_row = QHBoxLayout()
        record_row.addWidget(label("Records >", "muted"))
        self.min_records = QSpinBox()
        self.min_records.setRange(0, 1_000_000)
        self.min_records.setToolTip(
            "Measurement sets at or below this count are hidden and unchecked. 0 disables the filter."
        )
        record_row.addWidget(self.min_records)
        record_row.addStretch(1)
        layout.addLayout(record_row)
        self.wafer_list = choices(["Wafer ID", "Records"])
        self.wafer_list.setUniformRowHeights(False)
        self.wafer_list.setHeaderHidden(True)
        self.wafer_list.setMinimumHeight(170)
        layout.addWidget(self.wafer_list, 1)
        self.wafer_count = label("No Wafers detected", "hint")
        layout.addWidget(self.wafer_count)


class MainWindow(QMainWindow):
    selection_changed = pyqtSignal(dict)
    include_fit_quality = True
    workspace_type = "wafer_map"

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Wafer Insight")
        # Prefer a large workspace, but never larger than the display lets us
        # show above the taskbar; the shell centres it again when it opens.
        fit_window_to_screen(self, (1520, 950), minimum=(1000, 680))
        apply_theme(self)
        self.model = SheetModel()
        self._frame = pd.DataFrame()
        self.measurements = []
        self._reset_selection = True
        self.parameter_cards = {}
        self._pending_selection_state = None
        self._input_update_depth = 0
        self._input_plan_pending = False
        self._input_draw_pending = {}
        self._managed_close_handler = None
        self._local_selection_excluded = set()
        from .plotting.selection import DataPointEdits
        self._chart_edits = DataPointEdits(self._change_chart_checks, self._set_chart_flags,
                                           self._chart_records, flag_values=self._test_flag_values)
        self._point_edit_target = None
        self._local_view = {"filters": [], "row_bools": [], "group_bools": [], "show": "all",
                            "search": "", "hide_excluded": False}
        self._workbook_selection_applies = True
        self._copy_from_wkb = False
        self.source_path = ""
        self.refresh_timer = QTimer(self, interval=250, singleShot=True)
        self.refresh_timer.timeout.connect(self.recognize)
        root = QWidget(objectName="appRoot")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(20, 12, 20, 10)
        outer.setSpacing(8)
        self.tabs = QTabWidget(objectName="workspaceTabs")
        self.tabs.addTab(self.build_data_page(), "1. Data")
        self.plot_page = PlotPage()
        self.plot_page.document_scoped = True
        self.plot_page.scroll.data_point_edits = self._chart_edits
        self._chart_edits.add_preview_listener(self.plot_page.scroll)
        self.plot_page.scroll.add_point_edit_menu()
        self.plot_page.scroll.point_removal_handler = self._refresh_map_after_point_removal
        self.plot_page.draw_state_changed.connect(
            lambda _state: self.selection_changed.emit(self.selection_state())
        )
        self.tabs.addTab(self.plot_page, "2. Wafer Maps")
        self.radius_page = RadiusPage()
        self.radius_page.scroll.data_point_edits = self._chart_edits
        self._chart_edits.add_preview_listener(self.radius_page.scroll)
        self.radius_page.scroll.add_point_edit_menu()
        self.radius_page.draw_state_changed.connect(
            lambda _state: self.selection_changed.emit(self.selection_state())
        )
        self.tabs.addTab(self.radius_page, "3. Radius Plot")
        self.tabs.currentChanged.connect(self.change_tab)
        self._analysis_die_map = None
        if self.workspace_type in ("wafer_map", "correlation_trend") and not getattr(self, "derived_table", False):
            self.tabs.tabBar().setObjectName("analysisToolTabBar")
            self.die_map_button = QPushButton("Die Map")
            self.die_map_button.clicked.connect(self.open_analysis_die_map)
            self.tabs.setCornerWidget(self.die_map_button, Qt.Corner.TopRightCorner)
        outer.addWidget(self.tabs, 1)
        self.setCentralWidget(root)
        self.model.changed.connect(self.refresh_timer.start)
        self.model.changed.connect(self.plot_page.scroll.clear_point_edits)
        self.model.changed.connect(self.radius_page.scroll.clear_point_edits)
        self.model.changed.connect(self._refresh_table_sizes)
        self.model.undo.cleanChanged.connect(self.update_dirty)
        self.sheet.selectionModel().currentChanged.connect(self.current_cell)
        self.model.load(pd.DataFrame())
        self.recognize()
        self.document = WkbDocument(self)
        self.document.mark_clean()
        self.file_menu = self.menuBar().addMenu("File")
        self.file_menu.addAction(self.open_workspace_action)
        self.recent_workspace_menu = self.file_menu.addMenu("Open Recent")
        self.recent_workspace_menu.aboutToShow.connect(self.refresh_recent_workspaces)
        self.file_menu.addSeparator()
        self.data_menu = self.menuBar().addMenu("Data")
        if self.workspace_type in ("wafer_map", "correlation_trend"):
            self.copy_from_wkb_action = self.data_menu.addAction("Copy from WKB")
            self.copy_from_wkb_action.setCheckable(True)
            self.copy_from_wkb_action.setEnabled(False)
            self.copy_from_wkb_action.setToolTip("Copy input from the owning Match Workbook; uncheck to clear unlocked input. Locked metadata stays in place.")
            self.copy_from_wkb_action.toggled.connect(self._copy_from_wkb_changed)
            self.data_menu.addSeparator()
        self.selection_scope_group = QActionGroup(self)
        self.selection_scope_group.setExclusive(True)
        self.workbook_selection_action = QAction("Match Workbook selection", self, checkable=True)
        self.workbook_selection_action.setChecked(True)
        self.full_data_action = QAction("Full data (before selection)", self, checkable=True)
        for action in (self.workbook_selection_action, self.full_data_action):
            self.selection_scope_group.addAction(action)
            self.data_menu.addAction(action)
            action.setVisible(False)
        self.data_selection_action = QAction("Data selection…", self)
        self.data_selection_action.triggered.connect(self.open_data_selection)
        self.data_menu.addAction(self.data_selection_action)
        self.copy_wkb_selection_action = QAction("Copy WKB Selection", self)
        self.copy_wkb_selection_action.setEnabled(False)
        self.copy_wkb_selection_action.setToolTip("Copy the Workbook Selection Script once, including checks, filters and view settings.")
        self.copy_wkb_selection_action.triggered.connect(self.copy_wkb_selection)
        self.data_menu.addAction(self.copy_wkb_selection_action)
        self.selection_scope_group.triggered.connect(lambda _action: self._selection_scope_changed())
        self.workspace_actions = []
        for text, handler, shortcut in (("Save", self.save_wkb, "Ctrl+S"),
                                        ("Save As…", self.save_wkb_as, "Ctrl+Shift+S"),
                                        ("Recover draft…", self.recover_draft, None)):
            action = QAction(text, self)
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
                action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            action.triggered.connect(handler)
            self.file_menu.addAction(action)
            self.workspace_actions.append(action)
        self.save_workspace_action, self.save_as_workspace_action, self.recover_workspace_action = self.workspace_actions
        self.file_menu.addSeparator()
        self.export_excel_action = self.file_menu.addAction("Export Excel")
        self.export_excel_action.triggered.connect(self.export_excel_dialog)
        self.export_matplotlib_action = self.file_menu.addAction("Export Matplotlib")
        self.export_matplotlib_action.triggered.connect(self.export_matplotlib_dialog)
        self.ownership_label = QLabel()
        self.statusBar().addPermanentWidget(self.ownership_label)
        if self.workspace_type == 'wafer_map':
            from .correlation_options import CorrelationOptions
            self.display_options = CorrelationOptions(self)
            self.document.mark_clean()
        self.document.refresh_identity()

    @property
    def workspace_path(self):
        return self.document.path

    def export_excel(self, path, *, native=True, images=None):
        from .analysis_export import write_window
        result = write_window(self, path, native=native, images=images)
        self.statusBar().showMessage(f"Exported {result.name}")
        return result

    def export_matplotlib(self, path):
        target = Path(path)
        if target.suffix.lower() != ".xlsx":  # Preserve existing folder callers.
            target.mkdir(parents=True, exist_ok=True)
            target = target / "analysis-matplotlib.xlsx"
        return self.export_excel(target, native=False)

    def export_excel_dialog(self):
        from .export_job import default_export_path, start_export
        from .file_dialogs import choose_save_file
        default = default_export_path(self, 'analysis.xlsx')
        path = choose_save_file(self, "Export Excel", default, "Excel Workbook (*.xlsx)", suffix=".xlsx")
        if path:
            try:
                from .analysis_export import capture_window
                start_export(self, path, lambda **options: capture_window(self, **options))
            except Exception as error:
                QMessageBox.warning(self, "Cannot export Excel", str(error))

    def export_matplotlib_dialog(self):
        from .export_job import default_export_path, start_export
        from .file_dialogs import choose_save_file
        default = default_export_path(self, 'analysis-matplotlib.xlsx')
        path = choose_save_file(self, "Export Matplotlib", default, "Excel Workbook (*.xlsx)", suffix=".xlsx")
        if path:
            try:
                from .analysis_export import capture_window
                start_export(self, path, lambda **options: capture_window(self, **options), native=False)
            except Exception as error:
                QMessageBox.warning(self, "Cannot export Matplotlib", str(error))

    def _workspace_source_frames(self, *, readonly=False):
        """Read source tables without collecting unrelated plot/UI state."""
        def source(model):
            return model._document_view() if readonly else model.document_frame()
        if self.workspace_type == "correlation_trend":
            return {"raw_data": source(self.model),
                    "reference_data": source(self.reference_model)
                    if hasattr(self, "reference_model") else pd.DataFrame()}
        return {"input_data": source(self.model)}

    def workspace_snapshot(self, *, include_drafts=False, readonly=False):
        """Consume or detach read-only state views immediately on the GUI thread."""
        frames = self._workspace_source_frames(readonly=readonly)
        states = {"ui": analysis_state(self)}
        if self.workspace_type == 'wafer_map' and getattr(self,'display_options',None) is not None:
            states['wafer_groups'] = self.display_options.snapshot(readonly=readonly)
        if getattr(self, "_participation_excluded", None):
            states["workbook_participation"] = {"excluded": sorted(self._participation_excluded)}
        states["data_selection"] = {
            "excluded": sorted(getattr(self, "_local_selection_excluded", set())),
            "follow_workbook": bool(getattr(self, "_workbook_selection_applies", True)),
            "hide_workbook_excluded": bool(getattr(self, "_hide_workbook_excluded", False)),
            "view": (getattr(self, "_local_view", {}) if readonly
                     else deepcopy(getattr(self, "_local_view", {}))),
        }
        return WorkspaceSnapshot(self.workspace_type, frames, states)

    def restore_workspace(self, snapshot):
        if snapshot.workspace_type != self.workspace_type:
            raise ValueError("This WKB belongs to a different tool.")
        self._chart_edits.reset()
        excluded = snapshot.states.get("workbook_participation", [])
        if isinstance(excluded, dict):
            excluded = excluded.get("excluded", [])
        if not isinstance(excluded, list) or any(not isinstance(key, str) for key in excluded):
            raise ValueError("Invalid Workbook participation state.")
        self._participation_excluded = set(excluded)
        local = snapshot.states.get("data_selection", {})
        if isinstance(local, dict):
            self._hide_workbook_excluded = bool(local.get("hide_workbook_excluded", False))
            saved_excluded = local.get("excluded", [])
            if isinstance(saved_excluded, list) and all(isinstance(key, str) for key in saved_excluded):
                self._local_selection_excluded = set(saved_excluded)
            self._workbook_selection_applies = bool(local.get("follow_workbook", True))
            # Keep QActionGroup's exclusive checked action in sync. These
            # programmatic changes never trigger the user-only data reload.
            self.workbook_selection_action.setChecked(self._workbook_selection_applies)
            self.full_data_action.setChecked(not self._workbook_selection_applies)
            saved_view = local.get("view", {})
            if isinstance(saved_view, dict):
                self._local_view = {
                    "filters": deepcopy(saved_view.get("filters", [])),
                    "row_bools": deepcopy(saved_view.get("row_bools", [])),
                    "group_bools": deepcopy(saved_view.get("group_bools", [])),
                    "show": str(saved_view.get("show", "all")),
                    "search": str(saved_view.get("search", "")),
                    "hide_excluded": bool(saved_view.get("hide_excluded", False)),
                }
                if saved_view.get("context"):
                    self._local_view["context"] = deepcopy(saved_view["context"])
        self._restore_workspace_tables(snapshot)
        restore_analysis_state(self, snapshot.states.get("ui", {}))

    def _restore_workspace_tables(self, snapshot):
        """Install source tables before restoring controls and drawn results."""
        if self.workspace_type == "correlation_trend":
            self.set_table(snapshot.frames["raw_data"], "WKB Raw Data")
            self.set_reference_table(snapshot.frames["reference_data"], "WKB Ref Data")
        else:
            frame = snapshot.frames["input_data"]
            if self.workspace_type == "dynamic":
                self.dynamic_page.set_baseline(frame)
            # WKB already contains the editable sheet, including invalid drafts.
            # Do not run import-time Dynamic inference over saved measurements.
            MainWindow.set_table(self, frame, "WKB workspace")
            if self.workspace_type == 'wafer_map' and getattr(self,'display_options',None) is not None:
                self.display_options.restore(snapshot.states.get('wafer_groups',{}))

    @recovery_decision
    def load_workspace(self, path):
        snapshot = load_workspace(path, expected_type=self.workspace_type)
        owner = getattr(self, "_managed_owner", None)
        if owner is not None and "recovery" in snapshot.states:
            raise ValueError("Recover drafts from the owning Match Workbook, not an individual analysis window.")
        if not self.allow_replace():
            return None
        if snapshot.revision != file_revision(path):
            # Choosing Save may have replaced the same file we are opening.
            snapshot = load_workspace(path, expected_type=self.workspace_type)
        if owner is not None and "recovery" in snapshot.states:
            raise ValueError("Recover drafts from the owning Match Workbook, not an individual analysis window.")
        if "recovery" in snapshot.states:
            self.document.recover(path, snapshot)
            return snapshot
        self.restore_workspace(snapshot)
        if owner is not None:
            # Import a complete analysis into this scope, never silently detach it.
            self._use_workbook_data = False
            self._independent_data = True
            self.document.forced_dirty = True
            if self.workspace_type == "correlation_trend":
                owner._offer_second_axis_settings(self)
            self.document.refresh_identity()
            return snapshot
        self.document.path = Path(path).resolve()
        self.document.revision = snapshot.revision
        self.document.untrusted_recovery = False
        self.document.mark_clean()
        self.document.remember_recent()
        return snapshot

    def save_wkb(self):
        try:
            saved = self.document.save()
            if saved:
                owner = getattr(self, "_managed_owner", None)
                document = owner.document if owner else self.document
                warning = f" · Warning: {document.last_warning}" if document.last_warning else ""
                self.statusBar().showMessage(f"Saved: {document.path}{warning}", 8000)
            return saved
        except Exception as error:
            LOGGER.exception("Unable to save WKB workspace")
            QMessageBox.warning(self, "Cannot save WKB", str(error))
            return None

    def refresh_recent_workspaces(self):
        self.recent_workspace_menu.clear()
        for path in recent_wkb_paths():
            try:
                snapshot = load_workspace(path, expected_type=self.workspace_type)
            except (OSError, ValueError):
                continue
            if "recovery" in snapshot.states:
                continue  # Recovery drafts have their own explicit entry point.
            action = self.recent_workspace_menu.addAction(path.name)
            action.setToolTip(str(path))
            action.triggered.connect(lambda _=False, target=path: self.load_path(target))
        if not self.recent_workspace_menu.actions():
            self.recent_workspace_menu.addAction("No Recent Workspaces").setEnabled(False)

    def save_wkb_as(self):
        if getattr(self, "_managed_owner", None) is not None:
            return None
        try:
            return self.document.save(save_as=True)
        except Exception as error:
            QMessageBox.warning(self, "Cannot save WKB", str(error))
            return None

    def recover_draft(self):
        if getattr(self, "_managed_owner", None) is not None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Recover workspace draft", str(recovery_directory()), WORKSPACE_FILTER)
        if path and self.allow_replace():
            try:
                self.document.recover(path)
            except Exception as error:
                QMessageBox.warning(self, "Cannot recover draft", str(error))

    def export_standalone_copy(self, path=None):
        try:
            return self.document.export_copy(path)
        except Exception as error:
            QMessageBox.warning(self, "Cannot export standalone copy", str(error))
            return None

    def configure_workbook_owner(self, owner, scope):
        if getattr(self, "_managed_owner", None) is owner and getattr(self, "_managed_scope", None) == scope:
            self._update_workbook_data_action()
            self.document.refresh_identity()
            return
        selection_applies = self._workbook_selection_applies
        self._managed_owner, self._managed_scope = owner, scope
        self.copy_wkb_selection_action.setEnabled(True)
        self.document.timer.stop()
        self.file_menu.removeAction(self.open_workspace_action)
        self.file_menu.removeAction(self.recent_workspace_menu.menuAction())
        self.file_menu.removeAction(self.save_as_workspace_action)
        self.save_as_workspace_action.setShortcut(QKeySequence())
        self.save_as_workspace_action.setEnabled(False)
        self.file_menu.removeAction(self.recover_workspace_action)
        self.recover_workspace_action.setEnabled(False)
        self.save_workspace_action.setText("Save Changes to Workbook")
        action = self.file_menu.addAction("Export Standalone Copy…")
        action.triggered.connect(lambda: self.export_standalone_copy())
        action = self.file_menu.addAction("Show Match Workbook")
        action.triggered.connect(lambda: (owner.show(), owner.raise_(), owner.activateWindow()))
        if not hasattr(self, "copy_from_wkb_action"):
            # Dynamic has no Copy checkbox; retain its only explicit reset.
            self.use_workbook_data_action = self.file_menu.addAction("Use Workbook Data…")
            self.use_workbook_data_action.triggered.connect(lambda: owner.reset_child_to_workbook(self))
        owner.match_type.currentTextChanged.connect(self._update_workbook_data_action)
        self._update_workbook_data_action()
        if hasattr(self, "copy_from_wkb_action"):
            # TEM Map data starts independent, but explicit Copy remains usable.
            copy_default = self.copy_from_wkb_action.isEnabled() and (
                self.workspace_type != "wafer_map" or owner._workspace_data_follows_workbook())
            # Correlation sources may already have been prepared in the saved
            # Full data scope. Binding ownership must not replace that choice.
            self._workbook_selection_applies = copy_default and selection_applies
            self.set_copy_from_wkb(copy_default)
            if hasattr(self, "display_options"):
                self.display_options.set_workbook_data_copied(
                    self.display_options.workbook_data_copied()
                )
        self.document.refresh_identity()

    def _update_workbook_data_action(self, *_):
        # TEM Map/Radius starts independent; explicit Copy opts into Raw updates.
        # Dynamic retains its existing independent-table contract.
        kind = self._managed_scope.split(".", 1)[0]
        available = kind in ("correlation", "map") or self._managed_owner._workspace_data_follows_workbook()
        if hasattr(self, "use_workbook_data_action"):
            self.use_workbook_data_action.setVisible(available)
            self.use_workbook_data_action.setEnabled(available)
        if hasattr(self, "copy_from_wkb_action"):
            self.copy_from_wkb_action.setEnabled(available)
            if not available:
                self.set_copy_from_wkb(False)
        self._update_workbook_selection_actions(available)

    def _update_workbook_selection_actions(self, available):
        has_copy = hasattr(self, "copy_from_wkb_action")
        enabled = available and (self.workspace_type == "wafer_map" or not has_copy or self._copy_from_wkb
                                 or getattr(self, "_copy_reference_from_wkb", False))
        for action in (self.workbook_selection_action, self.full_data_action):
            action.setVisible(bool(getattr(self, "_managed_owner", None)) if has_copy else available)
            action.setEnabled(enabled)
        if has_copy and not enabled:
            self._workbook_selection_applies = False
        # QActionGroup must see checked-state changes to maintain exclusivity.
        # setChecked does not trigger the user-only scope reload handler.
        self.workbook_selection_action.setChecked(enabled and self._workbook_selection_applies)
        self.full_data_action.setChecked(enabled and not self._workbook_selection_applies)

    def set_copy_from_wkb(self, checked):
        """Restore the input choice without copying or clearing source tables."""
        self._copy_from_wkb = bool(checked)
        if hasattr(self, "copy_from_wkb_action"):
            with QSignalBlocker(self.copy_from_wkb_action):
                self.copy_from_wkb_action.setChecked(self._copy_from_wkb)
            self._update_workbook_selection_actions(self.copy_from_wkb_action.isEnabled())

    def _copy_from_wkb_changed(self, checked):
        owner = getattr(self, "_managed_owner", None)
        if owner is None:
            self.set_copy_from_wkb(self._copy_from_wkb)
            return
        if checked:
            populated = any(not frame.empty for frame in self.workspace_snapshot().frames.values())
            if not owner.reset_child_to_workbook(self, confirm=populated):
                self.set_copy_from_wkb(False)
            elif hasattr(self, "display_options"):
                self.display_options.set_workbook_data_copied(
                    self.display_options.workbook_data_copied()
                )
            return
        with self.input_update():
            if hasattr(self, "reference_model"):
                self.set_reference_table(pd.DataFrame())
            if self.model.clipboard_locks:
                # Preserve locked headers, values and row slots even when the
                # Workbook copy is switched off. edit clears only unlocked cells.
                self.model.edit({cell: "" for cell in self.model.cells})
                self.recognize()
            else:
                self.set_table(pd.DataFrame(), "Manual input")
        self._workbook_selection_applies = False
        self.set_copy_from_wkb(False)
        if hasattr(self, "display_options"):
            self.display_options.set_workbook_data_copied(False)
        self._use_workbook_data = False
        self._independent_data = True
        self.document.refresh_identity()

    def build_data_page(self):
        page = QWidget(objectName="dataPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.setSpacing(10)
        self.warning_banner = DuplicateHeaderBanner(self.model)
        self.warning_banner.renamed.connect(self._auto_rename_completed)
        self.message = self.warning_banner.message
        self.message.setText("")
        self.message.hide()
        self.auto_rename_button = self.warning_banner.button
        self.auto_rename_button.hide()
        self.warning_banner.hide()
        layout.addWidget(self.warning_banner)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.data_splitter = splitter
        self.measurement_panel = self.build_sheet_card()
        splitter.addWidget(self.measurement_panel)
        side = QWidget()
        right = QVBoxLayout(side)
        right.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)
        right.addWidget(self.build_wafer_card(), 2)
        right.addWidget(self.build_parameter_card(), 3)
        side.setMinimumWidth(340)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(side)
        scroll.setMinimumWidth(355)
        sidebar = QWidget()
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(12)
        sidebar_layout.addWidget(scroll, 1)
        splitter.addWidget(sidebar)
        splitter.setSizes([1080, 365])
        splitter.setStretchFactor(0, 1)
        splitter.setHandleWidth(16)
        layout.addWidget(splitter, 1)
        from .floating_editor import FloatingEditor
        self.measurement_floating_editor = FloatingEditor(
            self, self.measurement_panel, self.sheet, splitter,
            title="Measurement table")
        return page

    def default_parameters(self, metrics):
        """Wafer Map starts with no measurement parameter selected."""
        return []

    def is_parameter_selectable(self, column, numeric):
        """Allow specialized workspaces to keep derived numeric fields read-only."""
        return bool(numeric)

    def set_parameter_cards(self, cards):
        """Offer the Match Workbook's parameter Cards as a Data-tab option."""
        # An insufficient selected subset has no fitted Card. Keep its source
        # measurements available without applying or persisting NaN coefficients.
        self.parameter_cards = {name: card for name, card in (cards or {}).items()
                                if all(isfinite(value) for value in card)}
        check = getattr(self, "card_check", None)
        if check is None:
            return
        check.blockSignals(True)
        try:
            if not self.parameter_cards:
                check.setChecked(False)
            check.setEnabled(bool(self.parameter_cards))
        finally:
            check.blockSignals(False)

    def carded_frame(self, frame):
        """Return the frame the plots use: carded only when the box is ticked."""
        check = getattr(self, "card_check", None)
        if not self.parameter_cards or check is None or not check.isChecked():
            return frame
        carded = frame.copy()
        for name, card in self.parameter_cards.items():
            if name not in carded.columns:
                continue
            slope, intercept = card
            values = pd.to_numeric(carded[name], errors="coerce")
            carded[name] = slope * values + intercept
        return carded

    def card_toggled(self, *_args):
        """Re-derive the analysed values with or without the Cards."""
        self.recognize()

    def build_sheet_card(self):
        derived = getattr(self, "derived_table", False)
        card = QFrame(objectName="sheetCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 15, 16, 12)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.addWidget(help_title_label(
            "Measurement table",
            "Row 1 = headers." if derived else "Row 1 = headers · Ctrl+V pastes cells.",
        ))
        heading.addStretch()
        for title, handler, shortcut in (
            ("New", self.new_table, "Ctrl+N"),
            ("Open file", self.open_file, "Ctrl+O"),
            ("Paste table", self.paste_table, "Ctrl+Shift+V"),
            ("Export CSV", self.save_table, ""),
        ):
            if not derived or title == "Export CSV":
                control = button(title, handler, "primary" if title == "Open file" else "subtle")
                control.setFixedSize(104, 34)
                control.setToolTip(shortcut)
                heading.addWidget(control)
            action = QAction(title, self)
            action.setShortcut(QKeySequence(shortcut))
            if title == "Open file":
                self.open_workspace_action = action
                action.setText("Open…")
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            action.triggered.connect(handler)
            self.addAction(action)
        self.file_label = label("Untitled", "muted")
        self.file_label.setMaximumWidth(260)
        layout.addLayout(heading)
        formula = QHBoxLayout()
        self.address = QLineEdit("A1")
        self.address.setReadOnly(True)
        self.address.setFixedWidth(62)
        self.address.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.formula = QLineEdit()
        self.formula.setReadOnly(derived)
        self.formula.setPlaceholderText("")
        self.formula.editingFinished.connect(self.edit_formula)
        formula.addWidget(self.address)
        formula.addWidget(self.formula, 1)
        self.undo_button = button("Undo", self.model.undo.undo, "subtle")
        self.redo_button = button("Redo", self.model.undo.redo, "subtle")
        self.model.undo.canUndoChanged.connect(self.undo_button.setEnabled)
        self.model.undo.canRedoChanged.connect(self.redo_button.setEnabled)
        self.undo_button.setEnabled(False)
        self.redo_button.setEnabled(False)
        formula.addWidget(self.undo_button)
        formula.addWidget(self.redo_button)
        self.undo_button.setHidden(derived)
        self.redo_button.setHidden(derived)
        layout.addLayout(formula)
        self.sheet = SheetView(self.model, read_only=derived,
                               metadata_locks=not derived and self.workspace_type in ("wafer_map","correlation_trend"))
        self.sheet.table_pasted.connect(self.mark_table_pasted)
        layout.addWidget(self.sheet, 1)
        footer = QHBoxLayout()
        footer.addWidget(self.file_label)
        # The window title and status bar already name the source; the footer
        # only reports the table size.
        self.file_label.hide()
        self.data_badge = label("0 rows × 0 columns", "hint")
        footer.addWidget(self.data_badge)
        self.selection_count = label("", "hint")
        footer.addWidget(self.selection_count)
        footer.addStretch()
        self.dirty_label = label("Saved", "hint")
        footer.addWidget(self.dirty_label)
        layout.addLayout(footer)
        return card

    def card_header(self, layout, title, subtitle, tree):
        heading = QHBoxLayout()
        heading.addWidget(help_title_label(title, subtitle))
        heading.addStretch()
        heading.addWidget(button("All", lambda: self.check_all(tree, True), "link"))
        heading.addWidget(button("None", lambda: self.check_all(tree, False), "link"))
        layout.addLayout(heading)

    def build_wafer_card(self):
        include_die = self.workspace_type in ("dynamic", "correlation_trend")
        card = WaferSelectionPanel(include_die=include_die)
        self.group_picker, self.group_menu = card.group_picker, card.group_menu
        self.wafer_list, self.wafer_count = card.wafer_list, card.wafer_count
        self.min_records = card.min_records
        self.group_checks = {}
        card.all_button.clicked.connect(lambda: self.check_all(self.wafer_list, True))
        card.none_button.clicked.connect(lambda: self.check_all(self.wafer_list, False))
        self.min_records.valueChanged.connect(self.apply_record_filter)
        self.wafer_list.itemChanged.connect(self.update_plan)
        if include_die:
            self.die_picker = card.die_picker
            self.die_picker.currentIndexChanged.connect(self._die_picker_changed)
        return card

    def _add_die_picker(self, layout):
        picker = DieColumnComboBox()
        layout.addWidget(picker)
        picker.currentIndexChanged.connect(self._die_picker_changed)
        return picker

    def _die_picker_changed(self):
        self.update_plan()
        if hasattr(self, "document"):
            self.document.identity_timer.start()

    @staticmethod
    def _populate_die_picker(picker, columns):
        picker.set_columns(columns)

    @staticmethod
    def _restore_die_picker(picker, column):
        with QSignalBlocker(picker):
            picker.setCurrentIndex(max(0, picker.findData(column)))

    def build_parameter_card(self):
        card = QFrame(objectName="panel")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        self.parameter_list = choices(["Column header", "Type"])
        self.parameter_list.setMinimumHeight(190)
        self.card_header(layout, "Parameters", "Each selected parameter becomes one column.", self.parameter_list)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a column…")
        self.search.textChanged.connect(self.filter_parameters)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        self.numeric_only = QCheckBox("Numeric")
        self.numeric_only.setChecked(True)
        self.numeric_only.toggled.connect(self.filter_parameters)
        search_row.addWidget(self.numeric_only)
        self.card_check = QCheckBox("Card")
        self.card_check.setToolTip(
            "Plot and analyse the mapped parameters with the Match Workbook "
            "Card (slope × value + intercept).\n"
            "The table keeps the values you loaded; only the plots and their "
            "statistics use the carded values.\n"
            "Available when this window was opened from a Match Workbook."
        )
        self.card_check.setEnabled(False)
        self.card_check.toggled.connect(self.card_toggled)
        search_row.addWidget(self.card_check)
        layout.addLayout(search_row)
        layout.addWidget(self.parameter_list, 1)
        self.parameter_list.itemChanged.connect(self.update_plan)
        self.parameter_count = label("No headers detected", "hint")
        layout.addWidget(self.parameter_count)
        return card

    def change_tab(self, index):
        if index in (1, 2):
            if self.refresh_timer.isActive():
                self.recognize()
            if (
                index == 1
                and self.plot_page.dirty
                and not self.plot_page.has_drawn_once
            ):
                self.plot_page.show_selector()

    @staticmethod
    def selected(tree):
        return [tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                for i in range(tree.topLevelItemCount())
                if tree.topLevelItem(i).checkState(0) == Qt.CheckState.Checked]

    def selection_state(self):
        """Return the user choices that remain meaningful across table reloads."""
        state = {
            "wafers": tuple(self.selected(self.wafer_list)),
            "metrics": tuple(self.selected(self.parameter_list)),
            "map_draw": self.plot_page.draw_state(),
            "radius_draw": self.radius_page.draw_state(),
            "min_records": int(self.min_records.value()) if hasattr(self, "min_records") else 0,
        }
        if hasattr(self, "die_picker") and self.die_picker.currentData() is not None:
            state["die_column"] = self.die_picker.currentData()
        return state

    @staticmethod
    def _set_checked_values(tree, values, *, keep_current_if_missing=False):
        desired = set(values)
        available = {
            tree.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
            for index in range(tree.topLevelItemCount())
        }
        matched = desired & available
        if desired and not matched and keep_current_if_missing:
            return
        tree.blockSignals(True)
        for index in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(index)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                value = item.data(0, Qt.ItemDataRole.UserRole)
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if value in matched else Qt.CheckState.Unchecked,
                )
        tree.blockSignals(False)

    def _apply_selection_state(self, state):
        if not isinstance(state, dict):
            return
        self._set_checked_values(
            self.wafer_list,
            state.get("wafers", ()),
            keep_current_if_missing=True,
        )
        self._set_checked_values(
            self.parameter_list,
            state.get("metrics", ()),
        )
        if hasattr(self, "die_picker"):
            self._restore_die_picker(self.die_picker, state.get("die_column"))

    def restore_selection(self, state):
        """Restore surviving wafer/parameter choices and refresh every plot page."""
        if isinstance(state, dict) and hasattr(self, "min_records"):
            threshold = state.get("min_records")
            if isinstance(threshold, int) and not isinstance(threshold, bool):
                with QSignalBlocker(self.min_records):
                    self.min_records.setValue(threshold)
        self._apply_selection_state(state)
        self.apply_record_filter()
        self.update_plan()
        if isinstance(state, dict):
            self._restore_page_draw(self.plot_page, state.get("map_draw"))
            self._restore_page_draw(self.radius_page, state.get("radius_draw"))

    @contextmanager
    def input_update(self):
        """Publish one final plan after sources, participation and choices agree."""
        # Loading tables can temporarily switch tabs or replace an unfinished
        # canvas with the selector. Remember what was visible before that.
        linked = getattr(getattr(self, "_managed_owner", None), "_syncing_stage_windows", False)
        visible_page = self.tabs.currentWidget() if linked and not self._input_update_depth else None
        if hasattr(visible_page, "interactive_scroll") and not visible_page.interactive_scroll.isVisible():
            visible_page = None
        self._input_update_depth += 1
        try:
            yield
        finally:
            self._input_update_depth -= 1
            if self._input_update_depth == 0:
                if self._input_plan_pending:
                    self._input_plan_pending = False
                    self.update_plan()
                pending, self._input_draw_pending = self._input_draw_pending, {}
                # The final plan queued automatic redraws. Explicit saved draws
                # supersede them; a slow first page may process the other page's
                # Qt timer before its saved choices are restored below.
                for page in pending:
                    page.input_refresh_timer.stop()
                for page, state in pending.items():
                    if linked and page is not visible_page and hasattr(page, "request_background_draw"):
                        page.restore_draw_state(state, wait_for_show=True)
                    elif (getattr(self, "_defer_plot_refresh", False)
                            and hasattr(page, "request_background_draw")):
                        page.restore_draw_state(state, background=True)
                    else:
                        page.restore_draw_state(state)

    def _restore_page_draw(self, page, state):
        if self._input_update_depth:
            self._input_draw_pending[page] = state
        else:
            page.restore_draw_state(state)

    def check_all(self, tree, checked):
        tree.blockSignals(True)
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            # A records-filtered row stays out of the drawing even when All is
            # pressed; the threshold has priority over the bulk selection.
            if checked and item.isHidden():
                continue
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        tree.blockSignals(False)
        self.update_plan()

    def group_columns(self):
        return [column for column, check in self.group_checks.items() if check.isChecked()]

    def update_group_picker(self):
        selected = [column for column, check in self.group_checks.items() if check.isChecked()]
        summary = " / ".join(selected) if selected else "Select grouping columns"
        self.group_picker.setText(summary)
        self.group_picker.setToolTip(summary + "\nChecked metadata fields form the measurement identity.")

    def set_group_columns(self, columns):
        self.group_menu.clear()
        self.group_checks = {}
        for column, checked in columns:
            action = QAction(column, self.group_menu)
            action.setCheckable(True)
            action.setChecked(checked)
            action.toggled.connect(self.change_group_columns)
            self.group_menu.addAction(action)
            self.group_checks[column] = action
        self.update_group_picker()
        self.group_picker.setEnabled(bool(columns))

    def _measurement_frame(self, frame):
        return frame

    def recognize(self):
        self.refresh_timer.stop()
        reset = self._reset_selection
        previous_wafers = set(self.selected(self.wafer_list))
        previous_metrics = set(self.selected(self.parameter_list))
        previous_groups = [c for c, check in self.group_checks.items() if check.isChecked()]
        try:
            frame = self.model._analysis_view()
            # The table keeps the loaded values; the Card option only changes
            # what the plots and their statistics are computed from.
            frame = self.carded_frame(self._measurement_frame(frame))
            from .input_planning import prepare_measurement_choices
            prepared = getattr(self, "_prepared_recognition", None)
            if (reset and prepared is not None
                    and not (getattr(self, "card_check", None) and self.card_check.isChecked())
                    and prepared["include_fit_quality"] == self.include_fit_quality
                    and self.model.matches_analysis(prepared["frame"])):
                choices = prepared["choices"]
            else:
                choices = prepare_measurement_choices(frame, reset, previous_groups,
                                                       include_fit_quality=self.include_fit_quality)
            counts, metrics, candidates, chosen_groups, primary, self.measurements = choices
            if reset or list(self.group_checks) != candidates:
                self.set_group_columns([(c, c in chosen_groups) for c in candidates])
            self._frame = frame
            self.warning_banner.hide()
            self.message.hide()
            self.auto_rename_button.hide()
            for tree in (self.wafer_list, self.parameter_list):
                tree.blockSignals(True)
                tree.clear()
            for measurement in self.measurements:
                item = QTreeWidgetItem([measurement.label, str(len(measurement.rows))])
                item.setSizeHint(0, QSize(0, 20 * len(measurement.label.splitlines()) + 12))
                item.setToolTip(0, measurement.detail)
                item.setToolTip(1, measurement.detail)
                item.setData(0, Qt.ItemDataRole.UserRole, measurement.key)
                item.setData(0, Qt.ItemDataRole.UserRole + 1, len(measurement.rows))
                item.setCheckState(0, Qt.CheckState.Checked if self._reset_selection or measurement.key in previous_wafers else Qt.CheckState.Unchecked)
                self.wafer_list.addTopLevelItem(item)
            self.wafer_list.refresh_row_heights()
            defaults = self.default_parameters(metrics)
            chosen = set(defaults) if self._reset_selection else previous_metrics
            for column in frame:
                numeric = column in metrics
                item = QTreeWidgetItem([column, "NUMERIC" if numeric else "METADATA"])
                item.setData(0, Qt.ItemDataRole.UserRole, column)
                item.setData(0, Qt.ItemDataRole.UserRole + 1, numeric)
                item.setToolTip(0, column)
                if self.is_parameter_selectable(column, numeric):
                    item.setCheckState(0, Qt.CheckState.Checked if column in chosen else Qt.CheckState.Unchecked)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                self.parameter_list.addTopLevelItem(item)
            self._reset_selection = False
            self._refresh_selection_badge()
            self.wafer_count.setText(f"{len(self.measurements)} measurement sets / {len(counts)} {primary or 'groups'} values")
            self.wafer_count.setToolTip(self.wafer_list.toolTip())
            self.parameter_count.setText(f"{len(metrics)} numeric / {len(frame.columns)} headers detected")
            if len(frame) and not chosen_groups:
                self.message.setText("Choose one or more grouping columns on the right to identify measurement sets.")
                self.message.show()
                self.warning_banner.show()
        except ValueError as error:
            self._frame = pd.DataFrame()
            self.measurements = []
            self.wafer_list.clear()
            self.parameter_list.clear()
            self.message.setText(str(error))
            self.message.show()
            self.auto_rename_button.setVisible(bool(self.model.duplicate_header_count()))
            self.warning_banner.show()
        finally:
            self.wafer_list.blockSignals(False)
            self.parameter_list.blockSignals(False)
        if hasattr(self, "die_picker"):
            self._populate_die_picker(self.die_picker, self._frame.columns)
        pending_selection = self._pending_selection_state
        self._pending_selection_state = None
        if pending_selection is not None:
            self._apply_selection_state(pending_selection)
        self.apply_record_filter()
        self.filter_parameters()
        if reset:
            for i in range(self.parameter_list.topLevelItemCount()):
                item = self.parameter_list.topLevelItem(i)
                if item.checkState(0) == Qt.CheckState.Checked:
                    self.parameter_list.scrollToItem(item, self.parameter_list.ScrollHint.PositionAtTop)
                    break
        self.update_plan()
        self.current_cell(self.sheet.currentIndex())
        self.update_dirty()

    def change_group_columns(self):
        self.update_group_picker()
        self._reset_selection = False
        self.recognize()
        self.check_all(self.wafer_list, True)

    def apply_record_filter(self, *_args):
        """Hide and uncheck measurement sets at or below the records threshold."""
        if not hasattr(self, "min_records"):
            return
        threshold = self.min_records.value()
        blocker = QSignalBlocker(self.wafer_list)
        for index in range(self.wafer_list.topLevelItemCount()):
            item = self.wafer_list.topLevelItem(index)
            records = int(item.data(0, Qt.ItemDataRole.UserRole + 1) or 0)
            hidden = records <= threshold
            item.setHidden(hidden)
            if hidden:
                item.setCheckState(0, Qt.CheckState.Unchecked)
        del blocker
        self.update_plan()

    def filter_parameters(self, *_args):
        query = self.search.text().strip().lower()
        for i in range(self.parameter_list.topLevelItemCount()):
            item = self.parameter_list.topLevelItem(i)
            numeric = item.data(0, Qt.ItemDataRole.UserRole + 1)
            item.setHidden(query not in item.text(0).lower() or (self.numeric_only.isChecked() and not numeric))

    def set_workbook_participation(self, book):
        """Update traceable exclusions without replacing a child's editable data."""
        from .input_planning import prepare_workbook_participation
        prepared = getattr(self, "_prepared_participation", None)
        if prepared is None or prepared["book"] is not book:
            prepared = prepare_workbook_participation(book)
        source = book.final_match_raw if book.result_mode == "final" and book.final_match_raw is not None else book.raw
        self._install_workbook_participation(prepared, source)

    def _install_workbook_participation(self, prepared, source):
        self._hide_workbook_excluded = prepared["hide_excluded"]
        self._workbook_selection_view = deepcopy(prepared["view"])
        self._participation_excluded = set(prepared["excluded"])
        if self.workspace_type != "correlation_trend" and not any(
                "".join(c.lower() for c in str(column) if c.isalnum()) in ("waferid", "cursmefilepath") for column in source):
            self._participation_excluded = set()
        if (prepared["book"] is not None and prepared["book"].match_type == "TEM" and self.workspace_type != "correlation_trend"
                and not (self.workspace_type == "wafer_map" and self._workbook_selection_applies)):
            self._participation_excluded = set()  # TEM Map/Dynamic inputs have no paired-source provenance.
        self._refresh_selection_badge()
        self.update_plan()

    def _effective_selection_exclusions(self):
        excluded = set(getattr(self, "_local_selection_excluded", set()))
        if getattr(self, "_workbook_selection_applies", True):
            inherited = getattr(self, "_participation_excluded", set())
            excluded = set(inherited) if hasattr(self, "_workbook_selection_view") else excluded | inherited
        return excluded

    def participating_positions(self, frame):
        """Rows of this window's table that its plots may use."""
        from .match_groups import participation_source_keys
        excluded = self._effective_selection_exclusions()
        if not excluded:
            return set(range(len(frame)))
        return set(i for i, key in enumerate(participation_source_keys(frame)) if key not in excluded)

    def open_analysis_die_map(self):
        from .analysis_die_map import AnalysisDieMapWindow

        if self._analysis_die_map is None:
            self._analysis_die_map = AnalysisDieMapWindow(self)
            self._analysis_die_map.destroyed.connect(self._analysis_die_map_destroyed)
        self._analysis_die_map.refresh_source()
        mapping = self._analysis_die_map
        mapping.show_selection()
        return mapping

    def _analysis_die_map_destroyed(self):
        self._analysis_die_map = None

    def _refresh_analysis_die_map(self):
        if self._analysis_die_map is not None and self._analysis_die_map.isVisible():
            self._analysis_die_map.refresh_source()

    def _chart_records(self):
        from .match_groups import participation_source_keys

        return participation_source_keys(self.model._analysis_view())

    def _change_chart_checks(self, rows, checked):
        from .match_groups import participation_source_keys

        if self.refresh_timer.isActive() or getattr(self, "_source_refresh_pending", False):
            return set()
        keys = participation_source_keys(self.model._analysis_view())
        rows = {int(row) for row in rows if 0 <= row < len(keys)}
        excluded = self._effective_selection_exclusions()
        changed = {row for row in rows if (keys[row] in excluded) == checked}
        if changed:
            changed_keys = {keys[row] for row in changed}
            from .data_selection import record_chart_checks
            record_chart_checks(self, keys, changed_keys if checked else (), () if checked else changed_keys)
            view = self._workbook_selection_view if (self._workbook_selection_applies and
                    hasattr(self, "_workbook_selection_view")) else self._local_view
            self._apply_local_data_selection(excluded - changed_keys if checked else excluded | changed_keys,
                                             deepcopy(view))
        return changed

    def _set_chart_flags(self, rows, value):
        if self.refresh_timer.isActive() or getattr(self, "_source_refresh_pending", False):
            return
        self._write_chart_flags(rows, value)

    def _test_flag_values(self):
        from .match_groups import DEFAULT_FLAGS, flag_order, flag_value, normalized

        frame = self.model._analysis_view()
        column = next((name for name in frame.columns if normalized(name) == "testflag"), None)
        values = list(DEFAULT_FLAGS)
        if column is not None:
            for value in frame[column].tolist():
                try:
                    values.append(flag_value(value))
                except ValueError:
                    continue
        return [value for value in flag_order(values) if value]

    def _write_chart_flags(self, rows, value):
        owner = getattr(self, "_managed_owner", None)
        if owner is not None and hasattr(owner, "set_child_chart_flags"):
            if owner.set_child_chart_flags(self, rows, value):
                return True
        self._write_sheet_flags(self.model, rows, value)
        if hasattr(self, "display_options"):
            self.display_options.set_source_test_flags(rows, value)
        return False

    @staticmethod
    def _write_sheet_flags(model, rows, value):
        headers = tuple(model.source_headers())
        column = next((i for i, name in enumerate(headers)
                       if "".join(c for c in name.lower() if c.isalnum()) == "testflag"), len(headers))
        count = len(model._analysis_view())
        changes = {(int(row) + 1, column): value for row in rows if 0 <= row < count}
        if changes and column == len(headers):
            changes[0, column] = "TestFlag"
        if changes:
            model.edit(changes)

    def _refresh_map_after_point_removal(self, panel, removed_rows):
        if self.plot_page.result is None or self.plot_page.frame is None:
            return
        wafer = panel.source.get("wafer")
        metric = panel.source.get("metric")
        if wafer is None or metric is None:
            return
        self.plot_page.refresh_edited_map(
            self.plot_page.frame,
            self.plot_page.selection,
            (wafer, metric),
            excluded_rows=removed_rows,
        )

    def _apply_point_participation(self, widget, row, removed, refresh):
        self._point_edit_target = (widget, row, removed) if widget is not None else None
        try:
            return refresh()
        finally:
            self._point_edit_target = None

    def _refresh_selection_badge(self):
        self._refresh_table_projection()
        if not hasattr(self, "selection_count"):
            return
        frame = self._frame
        if frame is None or frame.empty:
            self.selection_count.setText("")
            return
        allowed = self.participating_positions(frame)
        self.selection_count.setText(
            f"{len(allowed):,} of {len(frame):,} rows used" if len(allowed) != len(frame) else "")

    def _refresh_table_sizes(self):
        """Keep source and visible dimensions current, even before plot recognition."""
        raw_rows, _ = self.model.data_shape()
        for name, view, model, caption in (
                ("raw", getattr(self, "sheet", None), self.model, getattr(self, "data_badge", None)),
                ("reference", getattr(self, "reference_sheet", None), getattr(self, "reference_model", None),
                 getattr(self, "reference_footer", None))):
            if view is None or model is None or caption is None:
                continue
            rows, columns = model.data_shape()
            projected = getattr(view.model(), "rows", None)
            visible = sum(0 < row <= rows for row in projected) if projected is not None else None
            text = table_size_text(rows, columns, visible_rows=visible)
            if name == "reference":
                if model.duplicate_header_count():
                    text += " · Fix duplicate row-1 headers"
                elif rows and raw_rows and rows != raw_rows:
                    text += f"; Raw Data has {raw_rows:,} rows"
            caption.setText(text)

    def _refresh_table_projection(self):
        """A reversible editor view; the complete document remains authoritative."""
        for name, view, model in (("raw", getattr(self, "sheet", None), self.model),
                                  ("reference", getattr(self, "reference_sheet", None), getattr(self, "reference_model", None))):
            if view is None or model is None:
                continue
            if self._table_selection_hidden(name):
                from .match_group_ui import ProjectedSheetModel
                attribute = f"_{name}_participation_proxy"
                proxy = getattr(self, attribute, None)
                if proxy is None:
                    proxy = ProjectedSheetModel(model, self)
                    setattr(self, attribute, proxy)
                if model.duplicate_header_count():
                    continue  # Keep the previous safe row map while headers are repaired.
                frame = model.document_frame().iloc[:model.data_shape()[0]]
                positions = self._table_participating_positions(name, frame)
                proxy.set_rows(sorted(positions))
                view.setModel(proxy) if view.model() is not proxy else None
            elif view.model() is not model:
                view.setModel(model)
        self._refresh_table_sizes()

    def _table_selection_hidden(self, _name):
        return (getattr(self, "_hide_workbook_excluded", False)
                if self._workbook_selection_applies else self._local_view.get("hide_excluded", False))

    def _table_participating_positions(self, name, frame):
        raw = self.model.document_frame().iloc[:self.model.data_shape()[0]] if name == "reference" else frame
        return self.participating_positions(raw if len(raw) == len(frame) else frame)

    def _selection_scope_changed(self, *_args):
        applies = self.workbook_selection_action.isChecked()
        if applies == self._workbook_selection_applies:
            self._refresh_selection_badge()
            return
        self._workbook_selection_applies = applies
        owner = getattr(self, "_managed_owner", None)
        apply_scope = getattr(owner, "apply_child_selection_scope", None) if owner else None
        if callable(apply_scope):
            apply_scope(self)
        else:
            self._refresh_selection_badge()
            self.update_plan()

    def _data_selection_dialog(self):
        from .data_selection import FrameSelectionDialog
        frame = self.model.frame()
        owner = getattr(self, "_managed_owner", None)
        context = getattr(owner, "child_selection_context", None) if owner is not None else None
        extra_frames = context(self) if callable(context) else []
        saved_view = getattr(self, "_local_view", {}) or {}
        excluded = getattr(self, "_local_selection_excluded", set())
        if self._workbook_selection_applies and hasattr(self, "_workbook_selection_view"):
            saved_view = self._workbook_selection_view
            excluded = self._participation_excluded
        return FrameSelectionDialog(frame, excluded,
                                      self, extra_frames=extra_frames,
                                      filters=saved_view.get("filters"),
                                      row_bools=saved_view.get("row_bools"),
                                      group_bools=saved_view.get("group_bools"),
                                      show=saved_view.get("show", "all"),
                                      search=saved_view.get("search", ""),
                                      hide_excluded=saved_view.get("hide_excluded", False),
                                      context=saved_view.get("context"))

    def _apply_data_selection_dialog(self, dialog):
        self._apply_local_data_selection(set(dialog.excluded), dialog.view_state())

    def _apply_local_data_selection(self, excluded, view):
        already_local = not self._workbook_selection_applies
        self._local_selection_excluded = excluded
        self._local_view = view
        self._workbook_selection_applies = False
        self.full_data_action.setChecked(True)
        if self._point_edit_target is not None and already_local:
            # A point edit does not change the installed Workbook scope or
            # its grouping. Apply only the new local checkbox state.
            self._refresh_selection_badge()
            self.update_plan()
            self.document.identity_timer.start()
        else:
            self._refresh_selection_scope()

    def _refresh_selection_scope(self):
        owner = getattr(self, "_managed_owner", None)
        apply_scope = getattr(owner, "apply_child_selection_scope", None) if owner else None
        if callable(apply_scope):
            apply_scope(self, refresh_source=False)
        else:
            self._refresh_selection_badge()
            self.update_plan()
            self.document.refresh_identity()

    def copy_wkb_selection(self):
        owner = getattr(self, "_managed_owner", None)
        if owner is None or self.model.frame().empty:
            return False
        dialog = self._data_selection_dialog()
        try:
            copied = dialog.apply_selection_script(owner.selection_script(), allow_partial=True)
            dialog.accept()
            self._apply_data_selection_dialog(dialog)
            self.statusBar().showMessage(f"Copied WKB Selection Script to {copied['matched']} rows; {copied['unmatched']} unmatched rows kept their state.")
            return True
        except ValueError as error:
            QMessageBox.warning(self, "Cannot copy WKB selection", str(error))
            return False
        finally:
            dialog.deleteLater()

    def open_data_selection(self):
        """Choose the rows of this window's table that feed its plots."""
        if self.model.frame().empty:
            return
        dialog = self._data_selection_dialog()
        initial = (set(dialog.model.checked), dialog.view_state())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if initial != (dialog.model.checked, dialog.view_state()):
                self._apply_data_selection_dialog(dialog)
        dialog.deleteLater()

    def update_plan(self, *_args):
        if self._input_update_depth:
            self._input_plan_pending = True
            return
        self._refresh_selection_badge()
        wafers, metrics = self.selected(self.wafer_list), self.selected(self.parameter_list)
        groups = self.group_columns()
        aliases = {"waferid", "wafer", "waferno"}
        primary = next((c for c in groups if "".join(ch.lower() for ch in c if ch.isalnum()) in aliases),
                       groups[0] if groups else None)
        self.selection = {"wafers": wafers, "metrics": metrics, "wafer_column": primary,
                          "groups": {m.key: m.rows for m in self.measurements},
                          "labels": {m.key: m.label for m in self.measurements}}
        if hasattr(self, "die_picker"):
            self.selection["die_column"] = self.die_picker.currentData()
        allowed = self.participating_positions(self._frame)
        self.selection["groups"] = {key: tuple(row for row in rows if row in allowed)
                                    for key, rows in self.selection["groups"].items()}
        self.selection["wafers"] = [key for key in wafers if self.selection["groups"].get(key)]
        if self.workspace_type == 'wafer_map' and getattr(self,'display_options',None) is not None:
            self.display_options.decorate_wafer_selection(self.selection)
        self._publish_plot_inputs(self._frame, self.selection)
        self.statusBar().showMessage(f"{len(wafers)} measurement sets selected    ·    {len(metrics)} parameters selected")
        self.selection_changed.emit(self.selection_state())

    def _publish_plot_inputs(self, frame, selection):
        if self._point_edit_target is not None:
            target = self._point_edit_target[0]
            if isinstance(target, tuple):
                if self.plot_page.refresh_edited_map(frame, selection, target):
                    self.radius_page.selection = selection.copy()
                    return
        self.plot_page.set_input(frame, selection)
        self.radius_page.set_input(frame, selection)
        self._refresh_analysis_die_map()

    def set_workbook_groups(self, book):
        if self.workspace_type != 'wafer_map':
            return
        if self.model.duplicate_header_count():
            return
        from .correlation_groups import prepare_group_context
        # Participation is carried separately by set_workbook_participation().
        context = prepare_group_context(book,self.model._analysis_view(),False,classification_only=True)
        self.display_options.remember_workbook(context)
        self.display_options.refresh()

    def current_cell(self, index, *_args):
        if index.isValid():
            self.address.setText(f"{column_letter(index.column())}{index.row() + 1}")
            self.formula.setText(self.model.cells.get((index.row(), index.column()), ""))

    def edit_formula(self):
        index = self.sheet.currentIndex()
        if index.isValid():
            self.model.setData(index, self.formula.text())

    def update_dirty(self, *_args):
        if self.sender() is not None:
            from PyQt6 import sip
            if sip.isdeleted(self.model.undo):
                return
        self.dirty_label.setText("Edited · not saved" if not self.model.undo.isClean() else "No pending edits")

    def allow_replace(self):
        if hasattr(self, "document"):
            return self.document.confirm_close()
        if self.model.undo.isClean():
            return True
        return QMessageBox.question(self, "Unsaved edits", "Discard the current unsaved table edits?",
                                    QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                    QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Discard

    def set_managed_close_handler(self, handler):
        """Let an owning workbook persist this table before the window closes."""
        self._managed_close_handler = handler

    def mark_table_pasted(self):
        """Treat the first paste into an empty sheet as a brand-new table."""
        if self._frame.empty:
            self._pending_selection_state = None
        else:
            self._pending_selection_state = self.selection_state()
        self._reset_selection = True

    def set_table(self, frame, source, *, keep_local_selection=False, report_paste=False):
        from .match_groups import participation_source_keys
        if report_paste:
            frame = self.model.merge_clipboard_frame(frame)
        previous_selection = self.selection_state()
        had_table = not self._frame.empty
        previous_excluded = set(getattr(self, "_local_selection_excluded", set()))
        previous_keys = []
        if had_table and keep_local_selection and previous_excluded:
            try:
                previous_keys = list(participation_source_keys(self.model.frame()))
            except ValueError:
                previous_keys = []
        with self.input_update():
            self.source_path = str(source)
            self.file_label.setText(Path(source).name or "Untitled")
            self.file_label.setToolTip(str(source))
            self._reset_selection = True
            headers_updated = (keep_local_selection and not report_paste and self.model.update_headers(frame))
            if not headers_updated:
                self.model.load(frame, report_paste=report_paste)
            for i, column in enumerate(frame.columns):
                width = 158 if column in ("Wafer ID", "PAD Name") else 118
                self.sheet.setColumnWidth(i, width)
            if not headers_updated:
                self.sheet.setCurrentIndex(self.model.index(0, 0))
            if report_paste and len(frame.columns):
                self.sheet.mark_pasted_range((0, 0, len(frame), len(frame.columns) - 1))
            if not getattr(self, "_defer_plot_refresh", False):
                self.tabs.setCurrentIndex(0)
            self.recognize()
            if keep_local_selection and previous_keys and previous_excluded:
                # Keep this window's own selection when the Workbook refreshes its
                # data: surviving identities win, otherwise the same row position does.
                try:
                    keys = list(participation_source_keys(frame.reset_index(drop=True)))
                except ValueError:
                    keys = []
                surviving_keys = set(keys)
                old_keys = set(previous_keys)
                replacements = {
                    old: new for old, new in zip(previous_keys, keys)
                    if new not in old_keys and old not in surviving_keys and old in previous_excluded
                }
                self._local_selection_excluded = (previous_excluded - replacements.keys()) | set(replacements.values())
                self._refresh_selection_badge()
                self.update_plan()
            if had_table:
                self.restore_selection(previous_selection)
            else:
                self.check_all(self.wafer_list, True)

    def new_table(self):
        if self.allow_replace():
            self.set_table(pd.DataFrame(), "Untitled")

    def open_file(self):
        kind = self.workspace_type
        file_filter = f"{WORKSPACE_LABELS[kind]} (*{EXTENSIONS[kind]} *.wkb *.bak);;Backups (*.bak);;Tables (*.csv *.xlsx)"
        path, _ = QFileDialog.getOpenFileName(self, "Open workspace or table", "", file_filter)
        if path:
            self.load_path(path)

    def load_path(self, path):
        if is_workspace_path(path):
            try:
                return self.load_workspace(path)
            except Exception as error:
                LOGGER.exception("Unable to open workspace")
                QMessageBox.warning(self, "Unable to open workspace", str(error))
                return None
        if not self.allow_replace():
            return
        try:
            sheet = 0
            if Path(path).suffix.lower() == ".xlsx":
                with pd.ExcelFile(path, engine="openpyxl") as book:
                    sheets = book.sheet_names
                if len(sheets) > 1:
                    sheet, ok = QInputDialog.getItem(self, "Select worksheet", "Worksheet", sheets, editable=False)
                    if not ok:
                        return
            self.set_table(read_table(path, sheet=sheet, dtype=str), str(path))
            LOGGER.info("Measurement table opened: %s", Path(path).resolve())
        except Exception as error:
            LOGGER.exception("Unable to open measurement table")
            QMessageBox.warning(self, "Unable to open table", str(error))

    def paste_table(self):
        matrix = clipboard_rows(QApplication.clipboard().text())
        if len(matrix) < 2:
            QMessageBox.information(self, "Paste table", "Copy a header row and at least one data row first.")
            return
        if not self.allow_replace():
            return
        width = max(map(len, matrix))
        matrix = [row + [""] * (width - len(row)) for row in matrix]
        try:
            self.set_table(pd.DataFrame(matrix[1:], columns=matrix[0]), "Clipboard", report_paste=True)
        except ValueError as error:
            QMessageBox.warning(self, "Unable to paste", str(error))

    def save_table(self):
        try:
            frame = self.model.frame()
            path, _ = QFileDialog.getSaveFileName(self, "Save table", "measurements.csv", "CSV (*.csv)")
            if path:
                frame.to_csv(path, index=False, encoding="utf-8-sig")
                self.file_label.setText(Path(path).name)
                self.statusBar().showMessage(f"Saved: {path}")
                LOGGER.info("Measurement table saved: %s", Path(path).resolve())
        except Exception as error:
            LOGGER.exception("Unable to save measurement table")
            QMessageBox.warning(self, "Unable to save table", str(error))

    def closeEvent(self, event):
        from .export_job import finish_export_before_close
        if finish_export_before_close(self, event):
            return
        if self.document.confirm_close():
            if self._analysis_die_map is not None:
                self._analysis_die_map.close()
            self.measurement_floating_editor.dock()
            self.document.closed()
            self.refresh_timer.stop()
            self.plot_page.stop()
            self.radius_page.stop()
            for name in ("correlation_page", "sequence_page", "wafer_statistics_page"):
                page = getattr(self, name, None)
                if page is not None:
                    page.stop_background_draw()
            callback = getattr(self, "_managed_after_close_handler", None)
            if callable(callback):
                callback()
            event.accept()
        else:
            event.ignore()

    def auto_rename_columns(self):
        """Number repeated row-1 headers so the table can be read again.

        The button sits next to the duplicate-name warning; renaming keeps every
        other cell untouched and is undoable with Ctrl+Z.
        """
        return self.warning_banner.rename_duplicates()

    def _auto_rename_completed(self, renames):
        if not renames:
            self.auto_rename_button.hide()
            return
        summary = ", ".join(f"{old} → {new}" for old, new in renames.values())
        self.recognize()
        if self.model.duplicate_header_count():
            self.statusBar().showMessage(f"Still duplicated after renaming: {summary}", 8000)
        else:
            self.statusBar().showMessage(f"Renamed {len(renames)} duplicate column(s): {summary}", 8000)
