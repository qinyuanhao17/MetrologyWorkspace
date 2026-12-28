"""Interactive SME spectra review workspace."""
from __future__ import annotations

from math import isfinite
from pathlib import Path, PureWindowsPath
from ntpath import commonpath
import os
from time import monotonic

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QItemSelectionModel, QSignalBlocker, QSize, QTimer, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QColor, QIcon, QKeySequence, QPainter, QPalette, QPen, QPixmap, QPixmapCache, QUndoCommand, QUndoStack
from PyQt6.QtWidgets import (
    QAbstractScrollArea,
    QComboBox,
    QDialog,
    QFileDialog,
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QPushButton,
    QSlider,
    QSplitter,
    QStyle,
    QStyleOptionViewItem,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .appearance import fit_window_to_screen, style_titlebar
from .spectra_color_dialog import CHANNEL_COLORS, SpectrumColorDialog
from .file_dialogs import choose_folders
from .settings import apply_theme as apply_window_theme, get_settings, save_settings, theme_stylesheet
from .widgets import ScrollSafeComboBox
from .sme_spectra import (
    M_COLS,
    CHANNEL_FIELDS,
    ChannelKey,
    LoadResult,
    SpectrumCatalog,
    SpectrumFile,
    SPECTRUM_GROUP_FIELDS,
    load_folders,
    natural_key,
)
from .spectra_map import SpectraMapWindow
from .spectra_analysis import SpectralSeries, average_series, residual_series, three_sigma_series
from .spectra_export_dialog import SpectraExportDialog, SpectraExportThread
from .spectra_plots import (
    CurveGroup,
    CurveSegment,
    FloatingPlotWindow,
    MuellerPanel,
    ResizablePlotSplitter,
    SpectrumPlotPanel,
    SpectrumViewMenu,
    WaferChannelKey,
    highlight_pens,
)


ROLE_KIND = Qt.ItemDataRole.UserRole
ROLE_KEY = Qt.ItemDataRole.UserRole + 1
ROLE_SPECTRA = Qt.ItemDataRole.UserRole + 2
ROLE_LEAF_GROUP = Qt.ItemDataRole.UserRole + 3
ROLE_SORT_TEXT = Qt.ItemDataRole.UserRole + 4
ROLE_BASE_TEXT = Qt.ItemDataRole.UserRole + 5
ROLE_HIGHLIGHT = Qt.ItemDataRole.UserRole + 6
ROLE_COLOR = Qt.ItemDataRole.UserRole + 7
GROUP_LABELS = (("wafer", "Wafer ID"), ("lot", "Lot"), ("pad", "PAD Name"), ("die", "Die"), ("folder", "Folder"))
GROUP_KINDS = {key for key, _ in GROUP_LABELS}
WAFER_AGGREGATES = {"average": average_series, "3sigma": three_sigma_series}
TREE_COLUMNS = (
    "Wafer / Spectrum",
    "SME Name",
    "Lot ID",
    "Tool SN",
    "PAD Name",
    "Die Seq",
    "FIELD X",
    "FIELD Y",
    "Time",
    "Folder",
    "Instrument",
    "Mode",
    "Version",
    "Sample ID",
    "Channel Count",
    "Channel ID",
)
VIEW_LABELS = (
    ("mueller", "Mueller"),
    ("N", "N"),
    ("C", "C"),
    ("S", "S"),
    ("psi_delta", "Psi Delta"),
    ("reflectance", "Reflectance"),
)
LEGEND_METRICS = {
    "Mueller": tuple(M_COLS),
    "NCS": ("N", "C", "S"),
    "Psi Delta": ("psi", "delta"),
    "Reflectance": ("reflectance",),
}


class _ChannelSlider(QSlider):
    levels = (("AOI", "AZI"), ("CH", "AOI", "AZI"), CHANNEL_FIELDS)

    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(0, len(self.levels) - 1)
        self.custom = False
        self.setValue(self.maximum())
        self.setPageStep(1)
        self.setFixedSize(106, 28)
        self.setAccessibleName("Channel grouping level")

    def set_fields(self, fields):
        self.custom = fields not in self.levels
        if not self.custom:
            with QSignalBlocker(self):
                self.setValue(self.levels.index(fields))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = self.height() // 2
        step = (self.width() - 2 * y) / self.maximum()
        center = y + round(self.value() * step)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.palette().midlight())
        painter.drawRoundedRect(0, 1, self.width(), 2 * y - 2, y - 1, y - 1)
        if not self.custom:
            painter.setBrush(QColor("#0986dc"))
            painter.drawRoundedRect(1, 2, center + y - 2, 2 * y - 4, y - 2, y - 2)
        for i in range(self.maximum() + 1):
            painter.setBrush(QColor("white") if not self.custom and i <= self.value() else self.palette().shadow())
            r = 9 if not self.custom and i == self.value() else 2
            painter.drawEllipse(y + round(i * step) - r, y - r, 2 * r, 2 * r)
        if self.hasFocus():
            painter.setPen(self.palette().highlight().color())
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(0, 0, self.width() - 1, self.height() - 1, y, y)

    def _move_to(self, event):
        x = event.position().x() - self.height() / 2
        level = max(0, min(self.maximum(), round(x * self.maximum() / (self.width() - self.height()))))
        if self.custom and level == self.value():
            self.valueChanged.emit(level)
        else:
            self.setValue(level)
        QToolTip.showText(self.mapToGlobal(self.rect().bottomLeft()), self.toolTip(), self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._move_to(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._move_to(event)


class _SpectrumTreeItem(QTreeWidgetItem):
    def __lt__(self, other):
        column = self.treeWidget().sortColumn()
        def key(item):
            value = item.data(column, ROLE_SORT_TEXT)
            text = item.text(column) if value is None else str(value)
            if column in (5, 6, 7, 14, 15):
                try:
                    return (0, float(text), natural_key(item.text(0)))
                except ValueError:
                    pass
            return (1, natural_key(text), natural_key(item.text(0)))
        return key(self) < key(other)


def _line_icon(color: QColor, *, selected=False, highlighted=False) -> QIcon:
    pixmap = QPixmap(24, 14)
    pixmap.fill(color)
    painter = QPainter(pixmap)
    border = QColor("#ffffff" if color.lightness() < 128 else "#000000")
    border.setAlpha(210 if selected else 60)
    painter.setPen(QPen(border, 2 if selected else 1))
    inset = int(selected)
    painter.drawRect(pixmap.rect().adjusted(inset, inset, -1, -1))
    if highlighted:
        for pen in highlight_pens():
            painter.setPen(pen)
            painter.drawLine(4, 7, 20, 7)
    painter.end()
    return QIcon(pixmap)


class _SpectrumLegend(QListWidget):
    colorRequested = pyqtSignal(object)

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.pos())
        if item is not None and event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionViewItem()
            self.initViewItemOption(option)
            option.rect = self.visualItemRect(item)
            option.features |= QStyleOptionViewItem.ViewItemFeature.HasDecoration
            option.decorationSize = self.iconSize()
            swatch = self.style().subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, option, self)
            if swatch.contains(event.pos()):
                self.colorRequested.emit(item.data(Qt.ItemDataRole.UserRole))
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class SpectraLoadThread(QThread):
    progress = pyqtSignal(int, int, str)
    preparation_progress = pyqtSignal(int, int)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, folders, parent=None):
        super().__init__(parent)
        self.folders = (Path(folders),) if isinstance(folders, (str, Path)) else tuple(map(Path, folders))
        self.pack_workbook = bool(getattr(parent, "_workbook_embedded", False)
                                  and getattr(parent, "spec_save_type", "embedded") == "embedded")
        from .spectra_workbook import import_compression_threads
        logical_cpus = os.cpu_count()
        self.compression_threads = import_compression_threads(
            logical_cpus, get_settings()["spectra_import_compression_threads"])[1]
        self.read_threads = min(4, logical_cpus or 1)
        self.active_compression_threads = 0
        self.workbook_samples = {}
        self.packed_versions = set()

    def run(self):
        last_progress = 0.0

        def progress(done, total, message):
            nonlocal last_progress
            now = monotonic()
            if done == 0 or done == total or now - last_progress >= 0.05:
                self.progress.emit(done, total, message)
                last_progress = now

        def preparation_progress(done, total):
            nonlocal last_progress
            now = monotonic()
            if done == 0 or done == total or now - last_progress >= 0.05:
                self.preparation_progress.emit(done, total)
                last_progress = now

        try:
            result = load_folders(
                self.folders,
                progress=progress,
                cancelled=self.isInterruptionRequested,
                workers=self.read_threads,
            )
            if self.pack_workbook and result.spectra and not result.cancelled:
                from .spectra_workbook import compression_workers, encode_sources
                pending = tuple(s for s in result.spectra
                                if (s.key, s.size_bytes, s.mtime_ns) not in self.packed_versions)
                if pending:
                    self.active_compression_threads = compression_workers(self.compression_threads, len(pending))
                    self.workbook_samples = encode_sources(
                        pending, cancelled=self.isInterruptionRequested, workers=self.active_compression_threads,
                        progress=preparation_progress)
            if result.cancelled or self.isInterruptionRequested():
                self.workbook_samples = {}
                result = LoadResult((), (), True)
        except Exception as error:
            self.failed.emit(str(error))
            return
        self.completed.emit(result)


class _SpectraEdit(QUndoCommand):
    def __init__(self, text, undo, redo):
        super().__init__(text)
        self._undo, self._redo = undo, redo

    def undo(self):
        self._undo()

    def redo(self):
        self._redo()


class SpectraViewerWindow(QMainWindow):
    """A minimal source-preserving spectrum browser and plotting workspace."""
    stateChanged = pyqtSignal()
    workspace_type = "spectra_viewer"

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Spectra Viewer")
        fit_window_to_screen(self, (1480, 900), minimum=(1000, 680))
        self.catalog = SpectrumCatalog()
        self._plot_revision = 0
        self._mueller_wavelength_range = (None, None)
        self._rendered_view_signatures = {}
        self._pending_plot_paints = []
        self._pending_plot_updates = {}
        self._plot_paint_timer = QTimer(self, singleShot=True, interval=0)
        self._plot_paint_timer.timeout.connect(self._paint_next_plot)
        self._resizing_panels = set()
        self._resize_paint_timer = QTimer(self, singleShot=True, interval=0)
        self._resize_paint_timer.timeout.connect(self._flush_plot_resizes)
        self._plot_status_base = ""
        # Keep dense-view caches bounded while accommodating high-DPI plot grids.
        QPixmapCache.setCacheLimit(max(QPixmapCache.cacheLimit(), 64 * 1024))
        self._checked_keys: set[str] = set()
        self._hidden_channel_keys: set[WaferChannelKey] = set()
        self._hidden_wafers = {}
        self._hidden_groups = {}
        self.test_flags = {}
        self.edit_history = QUndoStack(self)
        self.info_deleted_columns = [set(), set(), set()]
        self.info_included_columns = set()
        self._imported_info = {}
        self.info_columns_configured = False
        self.spec_save_type = "embedded"
        self._unavailable_paths = {}
        self._unavailable_checked = set()
        self.test_flag_values = [0, 1, -1]
        self.test_flag_grouping = ["wafer", "lot", "pad"]
        self._spectra_info_source = None
        self._spectra_info_reference_columns = None
        self.info_window = None
        self._info_refresh_timer = QTimer(self, singleShot=True, interval=0)
        self._info_refresh_timer.timeout.connect(self._refresh_spectra_info)
        self.stateChanged.connect(self.schedule_spectra_info_refresh)
        self._channel_colors: dict[WaferChannelKey, QColor] = {}
        self.custom_colors = [None] * 8
        self._color_mode = "wafer"
        self._group_color_level = 0
        self._group_color_labels = {}
        self._folder_level = 0
        self._folder_path = None
        self._import_folders = ()
        self._folder_catalog = None
        self._folder_default = None
        self._folder_root = None
        self._legend_angles = {}
        self._color_key_revision = -1
        self._color_keys = {}
        self._color_order = {}
        self._selected_keys: set[str] = set()
        self.highlighted_keys: set[str] = set()
        self._baseline_key: str | None = None
        self._analysis_mode = "original"
        self._analysis_cache_revision = None
        self._residual_cache = {}
        self._aggregate_cache = {}
        self._analysis_segments = {}
        self._analysis_notes = {}
        self.floating_plot_windows: dict[SpectrumPlotPanel, FloatingPlotWindow] = {}
        self._syncing_selection = False
        self.map_window: SpectraMapWindow | None = None
        self._map_data_signature = None
        self._loader: SpectraLoadThread | None = None
        self._exporter: SpectraExportThread | None = None
        self.export_dialog = None
        self._load_replace = True
        self._load_cancel_requested = False
        self._expanded_paths: set[tuple[str, ...]] = set()
        self._syncing_tree = False
        self._unfold_queue: list[QTreeWidgetItem] = []
        self._all_group_items: list[QTreeWidgetItem] = []
        self._unfold_timer = QTimer(self, interval=0, singleShot=True)
        self._unfold_timer.timeout.connect(self._unfold_next_batch)
        self.spectrum_items: dict[str, QTreeWidgetItem] = {}
        self._spectrum_groups_by_key: dict[str, QTreeWidgetItem] = {}
        self.view_actions: dict[str, QAction] = {}
        self._plot_layout_signature = None
        from .selection_script import selection_view
        self._data_selection_view = selection_view(None)
        self._selection_xy = {}
        self._workbook_selection_source = None
        apply_window_theme(self)
        self._build_view_actions()
        self._build_ui()
        self._build_menus()
        self.add_edit_history_actions(self)
        self.apply_theme(self.palette())
        from .workspace_document import WkbDocument
        self._workbook_embedded = True
        self.document = WkbDocument(self)
        from .spectra_groups import SpectraGroupOptions
        self.group_options = SpectraGroupOptions(self)
        self.stateChanged.connect(self.document.identity_timer.start)
        self.tree.itemSelectionChanged.connect(self.document.identity_timer.start)
        for panel in (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()):
            panel.uncheckRequested.connect(self.uncheck_selected_spectra)
            panel.plot.getViewBox().sigRangeChanged.connect(lambda *_: self.document.identity_timer.start())
            if panel.secondary is not None:
                panel.secondary.sigRangeChanged.connect(lambda *_: self.document.identity_timer.start())
        self.document.mark_clean()

    def workspace_snapshot(self):
        from .spectra_workbook import snapshot
        return snapshot(self)

    def showEvent(self, event):
        super().showEvent(event)
        style_titlebar(self, get_settings()["theme"])
        if getattr(self, "_spec_shown", False):
            return
        self._spec_shown = True
        document = self.document
        if document.path is not None or document.forced_dirty or self.catalog.spectra:
            return
        current = self.workspace_snapshot()
        baseline = document.baseline
        if baseline is None or not baseline.frames["spectra"].empty:
            return
        # Qt resolves initial splitter geometry on first show. Accept geometry
        # alone; explicit source or control edits made before show stay dirty.
        controls = lambda state: {key: value for key, value in state.items() if key != "splitters"}
        if controls(current.states["ui"]) == controls(baseline.states["ui"]):
            document.mark_clean(current)

    def restore_workspace(self, snapshot):
        from .spectra_workbook import restore
        restore(self, snapshot)

    def save_spec(self, path=None, *, save_as=False):
        return self.document.save(path, save_as=save_as)

    def save_wkb(self):
        try:
            return self.save_spec()
        except Exception as error:
            QMessageBox.warning(self, "Cannot save Spectra", str(error))
            return None

    def load_workspace(self, path):
        from .workspace_store import load_workspace, file_revision
        if self._loader is not None:
            raise ValueError("Wait for the current spectrum import to finish.")
        draft = load_workspace(path, expected_type=self.workspace_type)
        if not self.document.confirm_close():
            return None
        if draft.revision != file_revision(path):
            draft = load_workspace(path, expected_type=self.workspace_type)
        if "recovery" in draft.states:
            self.document.recover(path, draft)
            return draft
        self.restore_workspace(draft)
        self.document.path = Path(path).resolve()
        self.document.revision = draft.revision
        self.document.untrusted_recovery = False
        self.document.mark_clean()
        self.document.remember_recent()
        return draft

    def open_spec_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open Spectra", "", "Spectra files (*.spec);;Backups (*.bak)")
        if path:
            try:
                self.load_workspace(path)
            except Exception as error:
                QMessageBox.warning(self, "Cannot open Spectra", str(error))

    def save_spec_as_dialog(self):
        try:
            return self.save_spec(save_as=True)
        except Exception as error:
            QMessageBox.warning(self, "Cannot save Spectra", str(error))
            return None

    def _build_view_actions(self):
        for key, label in VIEW_LABELS:
            action = QAction(label, self)
            action.setCheckable(True)
            action.setChecked(True)
            action.toggled.connect(self._view_visibility_changed)
            self.view_actions[key] = action

    def _build_menus(self):
        self.file_menu = self.menuBar().addMenu("File")
        self.open_spec_action = self.file_menu.addAction("Open Spectra File…")
        self.open_spec_action.setShortcut("Ctrl+O")
        self.open_spec_action.triggered.connect(self.open_spec_dialog)
        self.save_spec_action = self.file_menu.addAction("Save Spectra")
        self.save_spec_action.setShortcut("Ctrl+S")
        self.save_spec_action.triggered.connect(self.save_wkb)
        self.save_spec_as_action = self.file_menu.addAction("Save Spectra As…")
        self.save_spec_as_action.setShortcut("Ctrl+Shift+S")
        self.save_spec_as_action.triggered.connect(self.save_spec_as_dialog)
        self.file_menu.addSeparator()
        self.load_spectra_action = QAction("Load Spectra…", self)
        self.load_spectra_action.triggered.connect(
            lambda: self.choose_folder(replace=True)
        )
        self.file_menu.addAction(self.load_spectra_action)
        self.add_spectra_action = QAction("Add Spectra…", self)
        self.add_spectra_action.setEnabled(False)
        self.add_spectra_action.triggered.connect(
            lambda: self.choose_folder(replace=False)
        )
        self.file_menu.addAction(self.add_spectra_action)

        self.data_menu = self.menuBar().addMenu("Data")
        self.data_selection_action = self.data_menu.addAction("Data selection…")
        self.data_selection_action.triggered.connect(self.open_data_selection)
        self.copy_wkb_selection_action = self.data_menu.addAction("Copy WKB Selection")
        self.copy_wkb_selection_action.setEnabled(False)
        self.copy_wkb_selection_action.setToolTip("Available in a Spectra Viewer opened from Match Workbook.")
        self.copy_wkb_selection_action.triggered.connect(self.copy_wkb_selection)
        self.test_flag_action = self.data_menu.addAction("Set Test Flag…")
        self.test_flag_action.triggered.connect(self.open_test_flags)

        self.options_menu = self.menuBar().addMenu("Options")
        self._build_compression_option()
        self.spec_save_menu = self.options_menu.addMenu("Spec Save Type")
        self.spec_save_group = QActionGroup(self)
        self.spec_save_group.setExclusive(True)
        self.spec_save_actions = {}
        for mode, label in (("embedded", "Embed Spectra Data"), ("paths", "Spectra Paths Only")):
            action = self.spec_save_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(mode == self.spec_save_type)
            self.spec_save_group.addAction(action)
            action.triggered.connect(lambda _checked, mode=mode: self.set_spec_save_type(mode))
            self.spec_save_actions[mode] = action
        self.views_menu = SpectrumViewMenu("Views", self.options_menu)
        self.options_menu.addMenu(self.views_menu)
        for key, _label in VIEW_LABELS:
            self.views_menu.addAction(self.view_actions[key])
        self.verify_spectra_time_action = self.options_menu.addAction("Verify Spectra Info Filename Timestamp")
        self.verify_spectra_time_action.setCheckable(True)
        self.verify_spectra_time_action.setChecked(True)
        self.verify_spectra_time_action.setToolTip("Match the time at the end of the Raw Data SME filename to the time inside the spectrum.")
        self.verify_spectra_time_action.toggled.connect(lambda _checked: self.stateChanged.emit())
        self.analysis_menu = self.options_menu.addMenu("Plot Mode")
        self.analysis_action_group = QActionGroup(self)
        self.analysis_actions = {}
        for key, label, shortcut in (("original", "Original", "Alt+O"), ("residual", "Residual", "Alt+R"),
                                     ("average", "Wafer Average", "Alt+A"), ("3sigma", "3-Sigma", "Alt+S")):
            action = self.analysis_menu.addAction(label)
            action.setShortcut(shortcut)
            action.setCheckable(True)
            action.setChecked(key == "original")
            self.analysis_action_group.addAction(action)
            action.triggered.connect(lambda _checked=False, mode=key: self.set_analysis_mode(mode))
            self.analysis_actions[key] = action
        self.set_bsl_action = QAction("Set as BSL", self)
        self.clear_bsl_action = QAction("Clear BSL", self)
        for action, shortcut, callback in ((self.set_bsl_action, "B", self.set_selected_as_baseline),
                                           (self.clear_bsl_action, "C", self.clear_baseline)):
            action.setShortcut(shortcut)
            action.setEnabled(False)
            action.triggered.connect(callback)
        self.plot_actions = [*self.analysis_actions.values(), self.set_bsl_action, self.clear_bsl_action]
        for action in self.plot_actions:
            action.setAutoRepeat(False)
        self.addActions(self.plot_actions)
        self.analysis_actions["residual"].setEnabled(False)
        self.analysis_actions["residual"].setToolTip(
            "Measured − mean BSL for the selected Channel fields at each exact wavelength. No interpolation.")
        self.analysis_actions["average"].setToolTip("Mean of checked spectra per Wafer / Lot / PAD and channel at each exact wavelength.")
        self.analysis_actions["3sigma"].setToolTip("3 × sample SD (n−1) per Wafer/channel; at least two finite observations per exact wavelength.")

    def _build_compression_option(self):
        from .spectra_workbook import import_compression_threads
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 4, 10, 4)
        label = QLabel("Import Compression Threads")
        self.compression_threads_combo = combo = ScrollSafeComboBox()
        label.setBuddy(combo)
        combo.setAccessibleName(label.text())
        combo.setToolTip("Used for embedded spectra on the next import. Paths Only skips compression.")
        combo.setMaxVisibleItems(10)
        combo.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        _, automatic, manual = import_compression_threads(os.cpu_count())
        combo.addItem(f"Auto ({automatic} {'thread' if automatic == 1 else 'threads'})", "auto")
        for count in manual:
            combo.addItem(str(count), count)
        layout.addWidget(label)
        layout.addWidget(combo, 1)
        action = QWidgetAction(self.options_menu)
        action.setDefaultWidget(row)
        self.options_menu.addAction(action)
        self.options_menu.aboutToShow.connect(self._restore_compression_option)
        self._restore_compression_option()
        combo.activated.connect(self._save_compression_option)

    def _restore_compression_option(self):
        from .spectra_workbook import import_compression_threads
        preference, _, _ = import_compression_threads(
            os.cpu_count(), get_settings()["spectra_import_compression_threads"])
        self.compression_threads_combo.setCurrentIndex(self.compression_threads_combo.findData(preference))

    def _save_compression_option(self, index):
        try:
            save_settings({"spectra_import_compression_threads": self.compression_threads_combo.itemData(index)})
        except OSError as error:
            self._restore_compression_option()
            QMessageBox.warning(self, "Cannot save import preference", str(error))

    def _build_ui(self):
        root = QWidget(objectName="spectraRoot")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(10)

        heading = QHBoxLayout()
        title = QLabel("Filter By", objectName="navigationLabel")
        heading.addWidget(title)
        self.group_by_combo = QComboBox()
        for key, label in GROUP_LABELS:
            self.group_by_combo.addItem(label, key)
        self.group_by_combo.setMinimumWidth(134)
        self.group_by_combo.currentIndexChanged.connect(self._grouping_changed)
        heading.addWidget(self.group_by_combo)
        heading.addWidget(QLabel("Color By", objectName="navigationLabel"))
        self.color_by_combo = QComboBox()
        self.color_by_combo.addItem("Wafer", "wafer")
        self.color_by_combo.addItem("SME Name", "sme")
        self.color_by_combo.addItem("Folder", "folder")
        self.color_by_combo.addItem("TestFlag", "testflag")
        self.color_by_combo.addItem("Group", "group")
        self.color_by_combo.setMinimumWidth(116)
        self.color_by_combo.currentIndexChanged.connect(
            lambda index: self.set_color_mode(self.color_by_combo.itemData(index)))
        heading.addWidget(self.color_by_combo)
        self.group_color_level_combo = QComboBox()
        self.group_color_level_combo.setAccessibleName("Group color level")
        self.group_color_level_combo.setToolTip(
            "Choose how many levels of the Mark path determine the color. Enabled Head groups stay distinct.")
        self.group_color_level_combo.setVisible(False)
        self.group_color_level_combo.currentIndexChanged.connect(self._group_color_level_changed)
        heading.addWidget(self.group_color_level_combo)
        self.folder_level_combo = QComboBox()
        self.folder_level_combo.setAccessibleName("Absolute folder path")
        self.folder_level_combo.setPlaceholderText("Choose folder path…")
        self.folder_level_combo.setMinimumWidth(145)
        self.folder_level_combo.setMaximumWidth(265)
        self.folder_level_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.folder_level_combo.currentIndexChanged.connect(self._folder_level_changed)
        heading.addWidget(self.folder_level_combo)
        self._refresh_folder_levels()
        self.baseline_label = QLabel("BSL: —", objectName="hint")
        self.baseline_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        heading.addWidget(self.baseline_label, 1)
        self.open_map_button = QPushButton("Open Die Map", objectName="primary")
        self.open_map_button.setEnabled(False)
        self.open_map_button.clicked.connect(self.open_wafer_map)
        self.spectra_info_button = QPushButton("Spectra Info", objectName="primary")
        self.spectra_info_button.setEnabled(False)
        self.spectra_info_button.clicked.connect(self.open_spectra_info)
        self.channel_slider = _ChannelSlider()
        channel_label = QLabel("Channel Level")
        channel_label.setBuddy(self.channel_slider)
        self._set_channel_fields(CHANNEL_FIELDS)
        heading.addWidget(channel_label)
        heading.addWidget(self.channel_slider)
        self.channel_slider.valueChanged.connect(self._channel_level_changed)
        self.wavelength_start_edit, self.wavelength_stop_edit = (QLineEdit(), QLineEdit())
        for field, label in ((self.wavelength_start_edit, "Wavelength Start"),
                             (self.wavelength_stop_edit, "Wavelength Stop")):
            field.setPlaceholderText(label)
            field.setAccessibleName(f"{label} (nm)")
            field.setToolTip(f"Mueller {label.lower()} (nm). Leave blank to use the data range.")
            field.setMaximumWidth(136)
            field.editingFinished.connect(self._apply_mueller_wavelength_range)
            heading.addWidget(field)
        self.view_all_button = QPushButton("View All")
        self.view_all_button.setEnabled(False)
        self.view_all_button.setToolTip("Fit all spectrum plots, including floating windows.")
        self.view_all_button.clicked.connect(self._view_all_plots)
        heading.addWidget(self.view_all_button)
        heading.addWidget(self.spectra_info_button)
        heading.addWidget(self.open_map_button)
        outer.addLayout(heading)

        # Across the three nested splitters the four columns share 5:6:8:21.
        main = ResizablePlotSplitter(Qt.Orientation.Horizontal, default_sizes=(1, 7))
        self.main_splitter = main
        main.setObjectName("spectraSplitter")
        main.setHandleWidth(7)
        main.setOpaqueResize(False)
        main.addWidget(self._build_tree_panel())
        main.addWidget(self._build_plot_panel())
        main.reset_sizes()
        outer.addWidget(main, 1)

        footer_widget = QWidget()
        footer = QHBoxLayout(footer_widget)
        footer.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel("", objectName="hint")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setFixedWidth(300)
        footer.addWidget(self.progress)
        self.cancel_load = QPushButton("Cancel")
        self.cancel_load.setVisible(False)
        self.cancel_load.clicked.connect(self.cancel_loading)
        footer.addWidget(self.cancel_load)
        outer.addWidget(footer_widget)
        self.setCentralWidget(root)
        self.cancel_load.ensurePolished()
        self.progress.ensurePolished()
        footer_widget.setMinimumHeight(max(self.cancel_load.sizeHint().height(), self.progress.sizeHint().height()))

    def _build_tree_panel(self):
        panel = QFrame(objectName="panel")
        panel.setMinimumWidth(0)
        panel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        self.tree = QTreeWidget(objectName="spectraTree")
        self.tree.setMinimumWidth(0)
        self.tree.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.tree.setColumnCount(len(TREE_COLUMNS))
        self.tree.setHeaderLabels(TREE_COLUMNS)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionsClickable(True)
        self.tree.header().setSortIndicatorShown(False)
        self.tree.header().sectionClicked.connect(self._sort_tree)
        self.tree.header().sectionDoubleClicked.connect(self._reset_tree_sort)
        self._tree_sort = None
        self.tree.header().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive
        )
        self.tree.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.tree.setTextElideMode(Qt.TextElideMode.ElideNone)
        for index, width in enumerate((
            230, 310, 150, 110, 120, 70, 80, 80, 190, 320, 120, 90, 110, 150, 100, 100,
        )):
            self.tree.setColumnWidth(index, width)
        self.tree.setAlternatingRowColors(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_context_menu)
        self.tree.itemChanged.connect(self._tree_item_changed)
        self.tree.itemSelectionChanged.connect(self._tree_selection_changed)
        self.tree.itemExpanded.connect(self._tree_item_expanded)
        self.tree.itemCollapsed.connect(lambda item: self._remember_expansion(item, False))
        layout.addWidget(self.tree, 1)
        self.tree_summary = QLabel("No spectra loaded", objectName="hint")
        self.tree_summary.setWordWrap(True)
        layout.addWidget(self.tree_summary)
        return panel

    def _build_plot_panel(self):
        frame = QFrame(objectName="panel")
        frame.setMinimumWidth(0)
        frame.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        layout = QVBoxLayout(frame)
        self.plot_panel_layout = layout
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        legend_column = ResizablePlotSplitter(Qt.Orientation.Vertical)
        self.legend_splitter = legend_column
        self._legend_defaults = None
        legend_column.setObjectName("spectraLegendSplitter")
        self.legends: dict[str, QListWidget] = {}
        self.legend_sections: dict[str, QWidget] = {}
        for name in LEGEND_METRICS:
            section_widget = QWidget()
            section_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            section = QVBoxLayout(section_widget)
            section.setContentsMargins(0, 0, 0, 0)
            section.setSpacing(4)
            title = QLabel(name, objectName="navigationLabel")
            title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            section.addWidget(title)
            section_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            section_widget.customContextMenuRequested.connect(
                lambda pos, section=name, widget=section_widget:
                self.build_legend_menu(section).exec(widget.mapToGlobal(pos)))
            legend = _SpectrumLegend(objectName="spectrumLegend")
            legend.setIconSize(QSize(24, 14))
            legend.colorRequested.connect(self._choose_legend_color)
            legend.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            legend.setAccessibleName(f"{name} channel legend")
            legend.setFlow(QListWidget.Flow.TopToBottom)
            legend.setWrapping(False)
            legend.setUniformItemSizes(True)
            legend.setWordWrap(False)
            legend.setTextElideMode(Qt.TextElideMode.ElideRight)
            legend.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            legend.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            legend.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            legend.customContextMenuRequested.connect(
                lambda pos, section=name, widget=legend:
                self.build_legend_menu(section).exec(widget.viewport().mapToGlobal(pos)))
            legend.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            legend.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            legend.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            legend.setSpacing(1)
            legend.setMinimumHeight(32)
            legend.setToolTip("Click to select spectra. Double-click the color block to recolor "
                              "or the label to hide or restore curves. "
                              "Right-click for Select Wafer, Select Channel, Show All or Hide All.")
            legend.itemClicked.connect(self._legend_clicked)
            legend.itemDoubleClicked.connect(self._legend_double_clicked)
            section.addWidget(legend, 1)
            legend_column.addWidget(section_widget)
            if legend_column.count() > 1:
                handle = legend_column.handle(legend_column.count() - 1)
                handle.setToolTip(f"Drag to resize or reopen {name}. Double-click to show all legends.")
            self.legends[name] = legend
            self.legend_sections[name] = section_widget
        from .widgets import LinkedVerticalScroll
        self._legend_scroll_link = LinkedVerticalScroll(legend_column, self.legends.values())
        legend_column.setMinimumWidth(90)
        self.legend_plot_splitter = ResizablePlotSplitter(Qt.Orientation.Horizontal, default_sizes=(6, 29))
        self.legend_plot_splitter.addWidget(legend_column)

        self.plot_panels = {
            key: SpectrumPlotPanel(title, compact=True, context_menu=self.build_tree_menu)
            for key, title in (("N", "N"), ("C", "C"), ("S", "S"), ("psi", "Psi"),
                               ("delta", "Delta"), ("reflectance", "Reflectance"))
        }
        self.mueller_panel = MuellerPanel(context_menu=self.build_tree_menu)
        self.all_plot_panels = {
            **self.plot_panels,
            "mueller": self.mueller_panel,
        }
        from .plotting.selection import DataPointEdits
        self._chart_edits = DataPointEdits(self._change_chart_checks, self._set_chart_flags,
                                          flag_values=lambda: self.test_flag_values)
        for plot_widget in self.all_plot_panels.values():
            plot_widget.data_point_edits = self._chart_edits
            if isinstance(plot_widget, SpectrumPlotPanel):
                plot_widget.sigDoubleClicked.connect(self.open_plot_window)
                plot_widget.spectraSelected.connect(self.select_spectrum_keys)
                plot_widget.resizeRequested.connect(lambda panel=plot_widget: self._queue_plot_resize(panel))
            else:
                for subplot in plot_widget.mij_plots.values():
                    subplot.sigDoubleClicked.connect(self.open_plot_window)
                    subplot.spectraSelected.connect(self.select_spectrum_keys)
                    subplot.resizeRequested.connect(lambda panel=subplot: self._queue_plot_resize(panel))
        self.psi_delta_stack = QWidget()
        self.psi_delta_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        stack = QVBoxLayout(self.psi_delta_stack)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        for key in ("psi", "delta"):
            stack.addWidget(self.plot_panels[key], 1)
        self.left_plot_splitter = ResizablePlotSplitter(Qt.Orientation.Vertical)
        self.left_plot_splitter.setObjectName("spectraLeftPlotSplitter")
        self.left_plot_splitter.splitterMoved.connect(self._sync_wavelength_label)
        self.plot_splitter = ResizablePlotSplitter(Qt.Orientation.Horizontal, default_sizes=(8, 21))
        self.plot_splitter.setObjectName("spectraPlotSplitter")
        self.plot_placeholder = QLabel(
            "Check one or more spectra to draw their channels.",
            objectName="subtitle",
        )
        self.plot_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0,0,0,0)
        body_layout.addWidget(self.plot_placeholder, 1)
        self.plot_splitter.hide()
        body_layout.addWidget(self.plot_splitter, 1)
        self.legend_plot_splitter.addWidget(body)
        layout.addWidget(self.legend_plot_splitter,1)
        self._refresh_plot_layout()
        return frame

    def choose_folder(self, *, replace: bool):
        if self._loader is not None:
            return
        folders = choose_folders(self, "Load spectra folders")
        if folders:
            self.start_loading(folders, replace=replace)

    def start_loading(self, folder, *, replace: bool):
        if self._loader is not None or self._exporter is not None:
            return
        folders = (folder,) if isinstance(folder, (str, Path)) else tuple(folder)
        if not folders:
            return
        if replace and self.catalog.spectra:
            answer = QMessageBox.question(
                self,
                "Replace loaded spectra",
                "Replace the current spectrum batch with the selected folders?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._load_replace = replace
        self._load_cancel_requested = False
        self._loader = SpectraLoadThread(folders, self)
        if not replace and self._loader.pack_workbook:
            # SpectrumCatalog.merge keeps the original object for these files.
            cache = getattr(self, "_workbook_samples", {})
            self._loader.packed_versions = {
                (s.key, s.size_bytes, s.mtime_ns) for s in self.catalog.spectra
                if (s.key, id(s)) in cache
            }
        self._loader.progress.connect(self._show_progress)
        self._loader.preparation_progress.connect(self._show_preparation_progress)
        self._loader.completed.connect(self._loading_completed)
        self._loader.failed.connect(self._loading_failed)
        self._loader.finished.connect(self._loading_finished)
        self.load_spectra_action.setEnabled(False)
        self.add_spectra_action.setEnabled(False)
        self.cancel_load.setVisible(True)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.status.setText("Scanning spectrum folders…")
        self._loader.start()

    def cancel_loading(self):
        if self._exporter is not None:
            self._exporter.requestInterruption()
        if self._loader is not None:
            self._load_cancel_requested = True
            self._loader.requestInterruption()
            self.status.setText("Cancelling import…")

    def _show_progress(self, done: int, total: int, message: str):
        if self._load_cancel_requested:
            return
        self.status.setToolTip(message)
        if total:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
            self.status.setText(f"Reading {done} / {total} · {message}")
        else:
            self.status.setText(message)

    def _show_preparation_progress(self, done, total):
        if self._load_cancel_requested:
            return
        message = f"Preparing embedded spectra {done} / {total}"
        workers = self._loader.active_compression_threads if self._loader else 0
        self.status.setToolTip(f"{message} · {workers} compression threads" if workers else message)
        self.status.setText(message)
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def _loading_failed(self, message):
        if self._load_cancel_requested:
            self.status.setText("Spectrum loading cancelled; existing data was kept.")
        else:
            self.status.setText(f"Spectrum import failed: {message}")
            self.status.setToolTip(message)

    def _loading_completed(self, result: LoadResult):
        if result.cancelled or self._load_cancel_requested:
            self.status.setText("Spectrum loading cancelled; existing data was kept.")
            return
        if not result.spectra:
            self.status.setText(f"No readable spectra found{self._issue_summary(result.issues)}. Existing data was kept.")
            return
        if self._loader is not None:
            if self._load_replace:
                self._workbook_samples = self._loader.workbook_samples
            elif self._loader.workbook_samples:
                self._workbook_samples = {**getattr(self, "_workbook_samples", {}), **self._loader.workbook_samples}
        folders = self._loader.folders if self._loader is not None else ()
        self.apply_load_result(result, replace=self._load_replace, folders=folders)

    def _loading_finished(self):
        loader, self._loader = self._loader, None
        if loader is not None:
            loader.deleteLater()
        self.load_spectra_action.setEnabled(True)
        self.add_spectra_action.setEnabled(bool(self.catalog.spectra))
        self.cancel_load.setVisible(False)
        self.progress.setVisible(False)

    def _prune_workbook_samples(self):
        cache = getattr(self, "_workbook_samples", None)
        if cache:
            live = {(s.key, id(s)) for s in self.catalog.spectra}
            self._workbook_samples = {key: record for key, record in cache.items() if key in live}

    def apply_load_result(self, result: LoadResult, *, replace: bool, allow_empty_replace=False, folders=()):
        if result.cancelled:
            return
        if replace and not result.spectra and not allow_empty_replace:
            self.catalog.issues = list(result.issues)
            self._rebuild_tree()
            self.status.setText(
                f"No readable spectra found{self._issue_summary(result.issues)}; "
                "existing spectra were kept."
            )
            return
        imported = tuple(str(Path(folder).resolve()) for folder in folders)
        if replace:
            self.edit_history.clear()
            self._selection_histories = {}
            self._imported_info = {}
            self._selection_xy = {}
            self._import_folders = tuple(dict.fromkeys(imported))
            self._folder_path = None
            self._folder_level = 0
            self.group_options.reset()
            self.catalog.replace(result)
            self._unavailable_paths.clear()
            self._unavailable_checked.clear()
            self.spec_save_actions["embedded"].setEnabled(True)
            self._baseline_key = None
            self._plot_revision += 1
            self._checked_keys.clear()
            self._selected_keys.clear()
            self._apply_highlights(set())
            self._hidden_channel_keys.clear()
            self._hidden_wafers.clear()
            self._hidden_groups.clear()
            self.test_flags.clear()
            self._channel_colors.clear()
        else:
            if result.spectra and imported:
                previous = self._import_folders or tuple(map(str, dict.fromkeys(
                    self._source_folder(spectrum) for spectrum in self.catalog.spectra)))
                self._import_folders = tuple(dict.fromkeys((*previous, *imported)))
            report = self.catalog.merge(result)
            recovered = {source.key for source in result.spectra} & self._unavailable_paths.keys()
            self._checked_keys.update(recovered & self._unavailable_checked)
            for key in recovered:
                self._unavailable_paths.pop(key, None)
            self._unavailable_checked.difference_update(recovered)
            self.spec_save_actions["embedded"].setEnabled(not self._unavailable_paths)
            if report.added or report.replaced:
                self._plot_revision += 1
        self._prune_workbook_samples()
        self.status.clear()
        self._rebuild_tree()
        self.add_spectra_action.setEnabled(bool(self.catalog.spectra))
        self.open_map_button.setEnabled(
            any(spectrum.has_map_point for spectrum in self.catalog.spectra)
        )
        self._refresh_placeholder()
        self._refresh_plots()
        self._sync_map()

    def _refresh_placeholder(self):
        spectra = self.catalog.spectra
        if hasattr(self, 'group_options'):
            self.group_options.refresh_enabled()
        self.spectra_info_button.setEnabled(bool(spectra))
        self.view_all_button.setEnabled(bool(self._checked_keys))
        self.test_flag_action.setEnabled(bool(spectra))
        self.copy_wkb_selection_action.setEnabled(self._workbook_selection_source is not None and bool(spectra))
        if not spectra:
            text = "Load a folder containing SME spectra."
        elif not self._checked_keys:
            text = "Check one or more spectra to draw their channels."
        else:
            text = f"{len(self._checked_keys)} spectra selected."
        self.plot_placeholder.setText(text)
        checked = len(self._checked_keys)
        hidden = len(spectra) - checked if self._data_selection_view.get("hide_excluded") else 0
        count = self.catalog.channel_count
        grouped = ""
        if self.channel_fields != CHANNEL_FIELDS or self.instrument_family:
            groups = {self._display_channel(channel.key) for source in spectra for channel in source.channels}
            grouped = f" ({len(groups)} display groups)"
        self.tree_summary.setText(
            f"{len(spectra)} spectra · {count} channels{grouped} · {checked} checked · {hidden} hidden"
            + self._issue_summary(self.catalog.issues)
        )

    @staticmethod
    def _issue_summary(issues):
        encrypted = sum(issue.status == "encrypted" for issue in issues)
        other = len(issues) - encrypted
        return ((f" · {encrypted} encrypted (decrypted SME copies required)" if encrypted else "")
                + (f" · {other} load issues" if other else ""))

    def apply_theme(self, palette):
        for panel in (*self.plot_panels.values(), self.mueller_panel):
            panel.apply_theme(palette)
        self._sync_wavelength_label()
        if self.catalog.spectra:
            self._refresh_plots()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "plot_panels"):
            style = theme_stylesheet()
            if self.styleSheet() != style:
                self.setStyleSheet(style)
            style_titlebar(self, get_settings()["theme"])
            self.apply_theme(self.palette())

    def visible_view_keys(self) -> tuple[str, ...]:
        return tuple(
            panel for key, _label in VIEW_LABELS if self.view_actions[key].isChecked()
            for panel in (("psi", "delta") if key == "psi_delta" else (key,))
        )

    def _layout_legends(self, legend_keys, visible):
        legend_views = {
            "NCS": ("N", "C", "S"),
            "Psi Delta": ("psi", "delta"),
            "Mueller": ("mueller",),
            "Reflectance": ("reflectance",),
        }
        mueller = legend_keys["Mueller"] if "mueller" in visible else set()
        expanded = []
        for name, section in self.legend_sections.items():
            enabled = any(key in visible for key in legend_views[name])
            section.setVisible(enabled)
            keys = legend_keys[name]
            expanded.append(enabled and bool(keys) and (name == "Mueller" or keys != mueller))
        self.legend_splitter.setVisible(any(expanded))
        # Only change sizes when the defaults change, preserving manual drags.
        if expanded != self._legend_defaults:
            self._legend_defaults = expanded
            if any(expanded):
                self.legend_splitter._initial_sizes_applied = True
                self.legend_splitter.setSizes([1000 if show else 0 for show in expanded])

    def _sync_wavelength_label(self):
        column = self.left_plot_splitter
        sizes = column.sizes()
        last = max((i for i, height in enumerate(sizes) if height), default=column.count() - 1)
        for i in range(column.count()):
            panel = column.widget(i)
            if panel is self.psi_delta_stack:
                self.plot_panels["psi"].plot.getAxis("bottom").showLabel(False)
                panel = self.plot_panels["delta"]
            panel.plot.getAxis("bottom").showLabel(i == last)

    def _refresh_plot_layout(self):
        visible = self.visible_view_keys()
        if visible != self._plot_layout_signature:
            for splitter in (self.left_plot_splitter, self.plot_splitter):
                while splitter.count():
                    widget = splitter.widget(0)
                    widget.setParent(None)
            regular = [key for key in visible if key not in ("mueller", "delta")]
            self.left_plot_splitter._default_sizes = tuple(2 if key == "psi" else 1 for key in regular)
            for key in regular:
                widget = self.psi_delta_stack if key == "psi" else self.all_plot_panels[key]
                self.left_plot_splitter.addWidget(widget)
                widget.show()
            if regular:
                self.plot_splitter.addWidget(self.left_plot_splitter)
                self.left_plot_splitter.show()
                self.left_plot_splitter.reset_sizes()
                self._sync_wavelength_label()
            else:
                self.left_plot_splitter.hide()
            if "mueller" in visible:
                self.plot_splitter.addWidget(self.mueller_panel)
                self.mueller_panel.show()
            if regular and "mueller" in visible:
                self.plot_splitter.reset_sizes()
            self._plot_layout_signature = visible
        for panel in self.all_plot_panels.values():
            panel.setVisible(panel.parent() is not None)
        has_plots = bool(self.checked_spectra() and visible)
        self.plot_splitter.setVisible(has_plots)
        self.plot_placeholder.setVisible(
            not self.checked_spectra() or not visible
        )

    def checked_spectra(self) -> tuple[SpectrumFile, ...]:
        return tuple(
            spectrum
            for spectrum in self.catalog.spectra
            if spectrum.key in self._checked_keys
        )

    def _remember_expansion(self, item: QTreeWidgetItem, expanded: bool):
        path = self._item_path(item)
        if expanded:
            self._expanded_paths.add(path)
        else:
            self._expanded_paths.discard(path)

    def _tree_item_expanded(self, item: QTreeWidgetItem):
        self._remember_expansion(item, True)
        if item.data(0, ROLE_LEAF_GROUP):
            self._populate_spectrum_children(item)

    @classmethod
    def _item_path(cls, item: QTreeWidgetItem) -> tuple[str, ...]:
        parts = []
        while item is not None:
            parts.append(item.data(0, ROLE_BASE_TEXT) or item.text(0))
            item = item.parent()
        return tuple(reversed(parts))

    def _new_group_item(self, text: str, kind: str, *, leaf=False):
        item = _SpectrumTreeItem([text, *([""] * (len(TREE_COLUMNS) - 1))])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Unchecked)
        item.setData(0, ROLE_KIND, kind)
        item.setData(0, ROLE_BASE_TEXT, text)
        item.setData(0, ROLE_LEAF_GROUP, leaf)
        if leaf:
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        for column in range(len(TREE_COLUMNS)):
            item.setToolTip(column, text)
        return item

    def _grouping_changed(self):
        self._expanded_paths.clear()
        self._rebuild_tree(remember_expansion=False)
        self.stateChanged.emit()

    @staticmethod
    def _source_folder(spectrum):
        path = PureWindowsPath(str(spectrum.path))
        if not path.is_absolute() and not spectrum.path.is_absolute():
            path = PureWindowsPath(str(spectrum.path.absolute()))
        return path.parent

    @staticmethod
    def _folder_at_level(folder, level):
        parents = folder.parents
        return parents[min(level, len(parents)) - 1] if level and parents else folder

    def _folder_key(self, spectrum):
        folder = self._source_folder(spectrum)
        root = self._folder_root
        if root is not None and folder.is_relative_to(root):
            return str(PureWindowsPath(*folder.parts[:len(root.parts) + 1]))
        return str(folder)

    def _refresh_folder_levels(self):
        spectra = self.catalog.spectra
        combo = self.folder_level_combo
        if spectra is not self._folder_catalog or self._import_folders != getattr(self, "_shown_import_folders", None):
            self._folder_catalog = spectra
            self._shown_import_folders = self._import_folders
            # Skip wrapper directories until the readable spectra actually branch.
            sources = set(self._source_folder(spectrum) for spectrum in spectra)
            folders = sources
            if len(sources) < 2 and self._import_folders:
                folders = set(map(PureWindowsPath, self._import_folders))
            volumes = {}
            for folder in folders:
                volumes.setdefault(folder.anchor.casefold(), []).append(str(folder))
            anchors = tuple(PureWindowsPath(commonpath(paths)) for paths in volumes.values())
            choices = {path for folder in anchors for path in (folder, *folder.parents)}
            # Files in an intermediate directory do not count as a second child.
            if len(anchors) == 1 and sources:
                parents = {parent for folder in sources for parent in folder.parents}
                deepest = PureWindowsPath(commonpath([str(folder) for folder in sources - parents]))
                choices.update((deepest, *deepest.parents))
            paths = sorted(choices, key=lambda path: (-len(path.parts), natural_key(str(path))))
            self._folder_default = anchors[0] if len(anchors) == 1 else None
            with QSignalBlocker(combo):
                combo.clear()
                for path in map(str, paths):
                    combo.addItem(path, path)
                    combo.setItemData(combo.count() - 1, path, Qt.ItemDataRole.ToolTipRole)
            if folders and self._folder_path and combo.findData(self._folder_path) < 0:
                self._folder_path = None
                self._folder_level = 0
        current = self._folder_path
        if current is None and self._folder_default is not None:
            current = str(self._folder_at_level(self._folder_default, self._folder_level))
        with QSignalBlocker(combo):
            combo.setCurrentIndex(combo.findData(current))
        self._folder_root = PureWindowsPath(current) if current else None
        combo.setToolTip((current + "\n" if current else "") +
                         "Filter By and Color By group spectra by immediate subfolder.")
        combo.setVisible(self.group_by_combo.currentData() == "folder" or self.color_mode == "folder")
        combo.setEnabled(bool(spectra))

    def _folder_level_changed(self, index):
        self._folder_path = self.folder_level_combo.itemData(index)
        self._folder_level = 0
        if self.group_by_combo.currentData() == "folder":
            self._grouping_changed()
        else:
            self._refresh_folder_levels()
        if self.color_mode == "folder":
            self._refresh_plots()

    def _sort_tree(self, column):
        order = (Qt.SortOrder.DescendingOrder if self._tree_sort == (column, Qt.SortOrder.AscendingOrder)
                 else Qt.SortOrder.AscendingOrder)
        self._tree_sort = column, order
        self.tree.setSortingEnabled(True)
        self.tree.sortItems(column, order)
        self.tree.header().setSortIndicatorShown(True)

    def _reset_tree_sort(self, _column):
        self._tree_sort = None
        self.tree.setSortingEnabled(False)
        self.tree.header().setSortIndicatorShown(False)
        self._rebuild_tree()

    def _rebuild_tree(self, *, remember_expansion=True):
        self._unfold_timer.stop()
        self._unfold_queue = []
        if remember_expansion:
            self._remember_all_expanded(self.tree.invisibleRootItem())
        self.tree.blockSignals(True)
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        self.spectrum_items = {}
        self._spectrum_groups_by_key = {}
        self._all_group_items = []
        group_by = self.group_by_combo.currentData()
        self._refresh_folder_levels()
        fields = ("folder",) if group_by == "folder" else SPECTRUM_GROUP_FIELDS[group_by]
        header = {"wafer": "Wafer", "lot": "Lot", "pad": "PAD", "die": "Die", "folder": "Folder"}[group_by]
        self.tree.headerItem().setText(0, f"{header} / Spectrum")

        def add_groups(parent, groups, depth=0):
            kind = fields[depth]
            leaf = depth == len(fields) - 1
            for value, members in groups.items():
                text = (f"Die {value}" if value is not None else "Unknown die") if kind == "die" else (
                    value or {"wafer": "Unknown wafer", "lot": "Unknown lot", "pad": "(No PAD)"}[kind])
                item = self._new_group_item(text, kind, leaf=leaf)
                representative = members
                while isinstance(representative, dict):
                    representative = next(iter(representative.values()))
                source = representative[0]
                identity = source.identity
                # Collapsed branches sort by their first default-order source,
                # without materialising all of their lazy spectrum leaves.
                sort_values = (source.path.name, identity.lot, identity.tool_sn, identity.pad,
                               identity.die_seq, identity.field_x, identity.field_y,
                               identity.timestamp, str(source.path.parent),
                               self._unique_text(c.instrument for c in source.channels),
                               self._unique_text(c.metadata.get("mode") for c in source.channels),
                               self._unique_text(c.metadata.get("version") for c in source.channels),
                               self._unique_text(c.metadata.get("sample_id") for c in source.channels),
                               len(source.channels), self._unique_text(c.channel_id for c in source.channels))
                for column, value in enumerate(sort_values, 1):
                    item.setData(column, ROLE_SORT_TEXT, "" if value is None else str(value))
                parent.addChild(item)
                self._all_group_items.append(item)
                if leaf:
                    ordered = tuple(members)
                    item.setData(0, ROLE_SPECTRA, ordered)
                    for spectrum in ordered:
                        self._spectrum_groups_by_key[spectrum.key] = item
                else:
                    add_groups(item, members, depth + 1)
                self._set_aggregate_state(item)

        add_groups(self.tree.invisibleRootItem(), self.catalog.grouped(group_by, folder_key=self._folder_key))
        if self.catalog.issues:
            errors = self._new_group_item("Load errors", "errors")
            errors.setFlags(errors.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            for issue in self.catalog.issues:
                child = QTreeWidgetItem([
                    issue.path.name,
                    issue.status,
                    *([""] * (len(TREE_COLUMNS) - 2)),
                ])
                child.setText(TREE_COLUMNS.index("Folder"), str(issue.path.parent))
                for column in range(len(TREE_COLUMNS)):
                    child.setToolTip(column, f"{issue.path}\n{issue.message}")
                errors.addChild(child)
            self.tree.addTopLevelItem(errors)
        self._restore_expanded(self.tree.invisibleRootItem())
        if self._tree_sort is not None:
            self.tree.setSortingEnabled(True)
            self.tree.sortItems(*self._tree_sort)
        self.tree.blockSignals(False)
        self._select_tree_keys()
        self._update_baseline_marker()
        self._refresh_placeholder()

        self.refresh_group_labels(emit_state=False)

    def build_tree_menu(self, wafer=None, *, menu=None):
        tree_context = menu is None
        if tree_context:
            menu = QMenu(self)
            menu.setObjectName("spectrumTreeMenu")
            menu.setStyleSheet("QMenu#spectrumTreeMenu::separator { height: 1px; background: palette(mid); margin: 5px 8px; }")
        menu.addAction("Check All Spectra", self.check_all_spectra)
        menu.addAction("Uncheck All Spectra", self.uncheck_all_spectra)
        menu.addSeparator()
        menu.addAction("Check Selected", self.check_selected_spectra).setEnabled(bool(self._selected_keys))
        menu.addAction("Uncheck Selected", self.uncheck_selected_spectra).setEnabled(bool(self._selected_keys))
        highlight = menu.addAction("Highlight")
        highlight.setCheckable(True)
        highlight.setChecked(bool(self._selected_keys) and self._selected_keys <= self.highlighted_keys)
        highlight.setEnabled(bool(self._selected_keys))
        highlight.triggered.connect(self.highlight_selected_spectra)
        menu.addAction('Clear Highlight', self.clear_highlights).setEnabled(bool(self.highlighted_keys))
        self.group_options.mark_menu(menu)
        flags = menu.addMenu("Set Test Flag")
        flags.setEnabled(bool(self._selected_keys))
        for value in self.test_flag_values:
            flags.addAction("0 (Fallback)" if value == 0 else str(value),
                            lambda _=False, value=value: self._set_chart_flags(self._selected_keys, value))
        unselected = {s.key for s in self.catalog.spectra
                      if (wafer is None or (s.identity.wafer,s.identity.lot,s.identity.pad) == wafer)
                      and (wafer is None or s.has_map_point)
                      and s.key not in self._selected_keys}
        for label, checked in (("Check Unselected",True),("Uncheck Unselected",False)):
            menu.addAction(label, lambda _=False, checked=checked:self.set_spectrum_checks(
                {key:checked for key in unselected})).setEnabled(bool(unselected))
        identities = {(s.identity.wafer,s.identity.lot,s.identity.pad) for s in self.catalog.spectra
                      if s.key in self._selected_keys}
        identity = wafer if wafer is not None else next(iter(identities)) if len(identities) == 1 else None
        for label, flags_only in (("Apply Check To Similar Wafer",False),("Apply Flag to Similar Wafer",True)):
            menu.addAction(label, lambda _=False, flags_only=flags_only:
                           self.apply_to_similar_wafer(identity,flags_only=flags_only)).setEnabled(identity is not None)
        menu.addSeparator()
        menu.addAction(self.set_bsl_action)
        menu.addAction(self.clear_bsl_action)
        if tree_context:
            menu.addSeparator()
            menu.addAction("Fold Tree", self.fold_tree)
            menu.addAction("Unfold Tree", self.unfold_tree)
            menu.addAction("Delete Tree", self.delete_selected_tree).setEnabled(
                bool(self._selected_keys) and self._loader is None)
        menu.addSeparator()
        export = menu.addMenu("Export Checked Spectra…")
        for mode, label in (("original", "Original Folder"), ("wafer", "Wafer Folder"), ("group", "Group Folder")):
            export.addAction(label, lambda _checked=False, mode=mode: self.choose_spectra_export(mode))
        export.setEnabled(bool(self._checked_keys) and self._loader is None and self._exporter is None)
        return menu

    def apply_to_similar_wafer(self, wafer, *, flags_only=False):
        from .die_selection import similar_wafer_flags, similar_wafer_selection
        try:
            updates, matched, skipped = (similar_wafer_flags(self.catalog.spectra,wafer,self.test_flags)
                if flags_only else similar_wafer_selection(self.catalog.spectra,wafer,self._checked_keys))
        except ValueError as error:
            self.status.setText(str(error))
            return
        if updates:
            (self.set_test_flags if flags_only else self.set_spectrum_checks)(updates)
        message = f"Applied {'flags to' if flags_only else 'to'} {len(matched)} similar wafers; skipped {len(skipped)}. X/Y tolerance: < 0.4 mm."
        self.status.setText(message)
        self.status.setToolTip('\n'.join(f"{' / '.join(identity)}: {reason}" for identity,reason in skipped))
        if self.map_window is not None:
            self.map_window.statusBar().showMessage(message)
            self.map_window.statusBar().setToolTip(self.status.toolTip())

    def choose_spectra_export(self, layout="original"):
        if self._exporter is not None or not self._checked_keys:
            return
        folder = QFileDialog.getExistingDirectory(self, "Export checked spectra")
        if folder:
            self.export_checked_spectra(folder, layout=layout)

    def export_checked_spectra(self, folder, *, layout="original"):
        if self._exporter is not None or self._loader is not None:
            return
        if self.export_dialog is not None:
            self.export_dialog.close()
            self.export_dialog.deleteLater()
        spectra = self.checked_spectra()
        folders = None
        if layout == "wafer":
            folders = {s.path: (s.identity.wafer,) for s in spectra}
        elif layout == "group":
            groups = self.group_options.labels()
            folders = {s.path: (self._group_caption(groups.get(s.key, {})) or "Unassigned", s.identity.wafer)
                       for s in spectra}
        self.export_dialog = SpectraExportDialog([s.path for s in spectra], folder, self, folders=folders)
        self._exporter = self.export_dialog.worker
        self._exporter.progress.connect(self._export_progress)
        self._exporter.completed.connect(self._export_completed)
        self._exporter.finished.connect(self._export_finished)
        self.load_spectra_action.setEnabled(False)
        self.add_spectra_action.setEnabled(False)
        self.progress.setRange(0, len(self._checked_keys))
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_load.show()
        self.status.setText("Exporting checked spectra…")
        self.export_dialog.show()
        self._exporter.start()

    def _export_progress(self, done, total, name):
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        self.status.setText(f"Exporting {done} / {total} · {name}")

    def _export_completed(self, report):
        message = report["message"]
        self.status.setText(message)
        self.status.setToolTip(message)

    def _export_finished(self):
        worker, self._exporter = self._exporter, None
        if worker is not None:
            worker.deleteLater()
        self.progress.hide()
        self.cancel_load.hide()
        self.load_spectra_action.setEnabled(True)
        self.add_spectra_action.setEnabled(bool(self.catalog.spectra))

    def set_workbook_selection_source(self, source):
        """Bind a live source for explicit, one-time participation copying."""
        self._workbook_selection_source = source
        self.copy_wkb_selection_action.setToolTip(
            "Copy the Workbook Selection Script once, including checks, filters and view settings."
            if source is not None else "Available in a Spectra Viewer opened from Match Workbook.")
        self._refresh_placeholder()

    def set_spec_save_type(self, mode):
        if mode not in ("embedded", "paths"):
            raise ValueError("Unknown Spectra save type.")
        if mode == "embedded" and self._unavailable_paths:
            raise ValueError("Restore unavailable SME files before embedding spectra data.")
        self.spec_save_type = mode
        self.spec_save_actions[mode].setChecked(True)
        self.stateChanged.emit()

    def copy_wkb_selection(self):
        if self._workbook_selection_source is None or self._loader is not None or not self.catalog.spectra:
            return False
        spectra = self.catalog.spectra
        dialog = self._data_selection_dialog()
        try:
            copied = dialog.apply_selection_script(self._workbook_selection_source(), allow_partial=True)
            from .spectra_info import selection_coordinates
            raw = self._spectra_info_source()[0] if self._spectra_info_source is not None else None
            self._selection_xy = selection_coordinates(
                raw, spectra, verify_timestamp=self.verify_spectra_time_action.isChecked())
            self._data_selection_view = dialog.view_state()
            checked = set(copied["checked"])
            self.set_spectrum_checks({spectrum.key: row in checked for row, spectrum in enumerate(spectra)})
        except ValueError as error:
            QMessageBox.warning(self, "Cannot copy WKB selection", str(error))
            return False
        finally:
            dialog.deleteLater()
        self.status.setText(f"Copied WKB selection to {copied['matched']} spectra; {copied['unmatched']} unmatched spectra kept their state.")
        return True

    def _data_selection_dialog(self):
        from .data_selection import FrameSelectionDialog
        from .spectra_groups import materialized_groups
        from .match_groups import GroupPlan
        spectra = self.catalog.spectra
        group_flags = self.group_options.group_flags()
        frame, state, flags = materialized_groups(spectra, self.group_options.saved, group_flags)
        order = GroupPlan(frame, flags, state).order_frame
        order["TestFlag"] = [group_flags.get(source.key, 0) for source in spectra]
        if self._selection_xy:
            for axis, column in enumerate(("X(mm)", "Y(mm)")):
                frame[column] = [self._selection_xy[source.key][axis] if source.key in self._selection_xy else value
                                 for source, value in zip(spectra, frame[column])]
        ids = tuple(source.key for source in spectra)
        excluded = set(ids) - self._checked_keys
        view = self._data_selection_view
        return FrameSelectionDialog(frame, excluded, self, prefix_raw=True, record_ids=ids,
                                      extra_frames=[("Order", order)],
                                      filters=view.get("filters"), row_bools=view.get("row_bools"),
                                      group_bools=view.get("group_bools"), show=view.get("show", "all"),
                                      search=view.get("search", ""), hide_excluded=view.get("hide_excluded", False),
                                      context=view.get("context"))

    def set_spectra_info_source(self, source, *, reference_columns=None):
        """Bind current original-order Raw Data and row-aligned Reference frames."""
        self._spectra_info_source = source
        self._spectra_info_reference_columns = reference_columns
        self._refresh_placeholder()
        self.schedule_spectra_info_refresh()

    def schedule_spectra_info_refresh(self):
        """Coalesce source edits without changing Spectra participation or plots."""
        self._info_refresh_timer.start()

    def schedule_spectra_info_mapping_refresh(self, first, last):
        if first.column() == 0 or first.column() <= 2 <= last.column():
            self.schedule_spectra_info_refresh()

    def spectra_info(self):
        from .spectra_info import build_spectra_info
        sources = self.catalog.spectra
        raw, reference = self._spectra_info_source() if self._spectra_info_source is not None else (None, None)
        defaults = self._spectra_info_reference_columns
        columns = defaults() if defaults is not None else None
        if columns is not None:
            columns = set(columns) | self.info_included_columns
        return build_spectra_info(raw, reference, sources, checked_keys=self._checked_keys,
                                  visible_keys=self._checked_keys, verify_timestamp=self.verify_spectra_time_action.isChecked(),
                                  flags=self.test_flags, reference_columns=columns, imported=self._imported_info)

    def load_spectra_info(self, path, *, parent=None):
        from .group_settings_ui import confirm_partial_import
        from .spectra_info import load_spectra_info_csv

        report = self.spectra_info()
        data, ignored = load_spectra_info_csv(path, report)
        if not confirm_partial_import(parent or self, len(data), len(report.spectrum_keys),
                                      "checked spectra", ignored=ignored):
            return None
        has_flags = "Test Flag" in data
        flags = data.pop("Test Flag").to_dict() if has_flags else {}
        old_flags = {key: self.test_flags.get(key, 0) for key in flags}
        old_records = self.group_options.saved["records"]
        new_records = self.group_options.flag_records_with(flags) if flags else old_records
        previous = self._imported_info
        updated = previous.copy()
        for name, values in data.items():
            updated[name] = {**previous.get(name, {}), **values.to_dict()}
        hidden = self.info_deleted_columns
        visible = [names.difference(data.columns) if tab < 2 else names
                   for tab, names in enumerate(hidden)]

        def apply(columns, changes, deleted, records):
            self._imported_info = columns
            self.info_deleted_columns = deleted
            if changes:
                self._apply_test_flags(changes, records)
            self._info_refresh_timer.stop()
            self._refresh_spectra_info()

        if flags or len(data.columns):
            self.record_edit("Load Spectra Info", lambda: apply(previous, old_flags, hidden, old_records),
                             lambda: apply(updated, flags, visible, new_records))
        return len(data), has_flags

    def spectra_group_rows(self):
        from .spectra_info import group_rows_in_raw_order

        spectra = self.catalog.spectra
        rows = None
        if self._spectra_info_source is not None:
            raw, _reference = self._spectra_info_source()
            rows = group_rows_in_raw_order(raw, spectra, verify_timestamp=self.verify_spectra_time_action.isChecked())
        if rows is None:
            rows = range(len(spectra))
        if self._data_selection_view.get("hide_excluded"):
            return tuple(i for i in rows if spectra[i].key in self._checked_keys)
        return tuple(rows)

    def open_spectra_info(self):
        from .spectra_info_ui import SpectraInfoWindow
        if self.info_window is None or sip.isdeleted(self.info_window):
            self.info_window = SpectraInfoWindow(self)
        else:
            self.info_window.refresh()
        self.info_window.show()
        self.info_window.raise_()
        self.info_window.activateWindow()
        if self.info_window.problems:
            QMessageBox.warning(self.info_window, "Spectra Info matching issues",
                                "\n".join(self.info_window.problems[:8]) + "\nResolve these issues before exporting or copying.")
        elif not self.info_columns_configured:
            self.info_window.open_column_picker()
        return self.info_window

    def _refresh_spectra_info(self):
        self.group_options.refresh_order()
        if self.info_window is not None and not sip.isdeleted(self.info_window) and self.info_window.isVisible():
            self.info_window.refresh()

    def add_edit_history_actions(self, window):
        """Window-local shortcuts share report/flag history without reaching parent WKB edits."""
        for name, shortcut, create in (("undo", "Ctrl+Z", self.edit_history.createUndoAction),
                                       ("redo", "Ctrl+Shift+Z", self.edit_history.createRedoAction)):
            action = create(window, name.title())
            action.setShortcut(QKeySequence(shortcut))
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            window.addAction(action)
            setattr(window, name + "_action", action)

    def record_edit(self, title, undo, redo):
        self.edit_history.push(_SpectraEdit(title,undo,redo))

    def refresh_group_labels(self, *, emit_state=True):
        if not hasattr(self, 'group_options'):
            return
        blocked = self.tree.blockSignals(True)
        for item in self._all_group_items:
            kind = item.data(0, ROLE_KIND)
            if kind not in ('wafer', 'folder'):
                continue
            keys = set()
            self._spectrum_descendants(item, keys)
            group = self.group_options.group_caption(keys)
            base = item.data(0, ROLE_BASE_TEXT) or item.text(0)
            caption = base
            if kind == 'folder':
                folder = PureWindowsPath(base)
                if folder == self._folder_root:
                    caption = '(Root files)'
                elif folder.parent == self._folder_root:
                    caption = folder.name
            item.setText(0, f'{caption} | {group}' if group else caption)
            item.setToolTip(0, f'{base} | {group}' if group else base)
        self.tree.blockSignals(blocked)
        if self.color_mode in ("testflag", "group") or any(self._hidden_groups.values()):
            self._refresh_plots()
        for legend in self.legends.values():
            self._refresh_legend(legend,[legend.item(i).data(Qt.ItemDataRole.UserRole) for i in range(legend.count())])
        self._sync_map()
        if emit_state:
            self.stateChanged.emit()

    def delete_info_columns(self, tab, columns):
        hidden = [set(names) for names in self.info_deleted_columns]
        hidden[0 if tab == 1 else tab].update(columns)
        self.set_info_columns(hidden, "Delete report columns")

    def restore_info_columns(self, tab, columns):
        hidden = [set(names) for names in self.info_deleted_columns]
        columns = set(columns)
        hidden[0 if tab == 1 else tab].difference_update(columns)
        included = self.info_included_columns | columns if tab != 2 else self.info_included_columns
        self.set_info_columns(hidden, "Restore report columns", included=included)

    def set_info_columns(self, hidden, title="Choose report columns", *, included=None):
        from .spectra_info import normalize_info_column_choices

        previous = ([set(names) for names in self.info_deleted_columns], set(self.info_included_columns))
        updated = normalize_info_column_choices(hidden, previous[1] if included is None else included)
        if updated != previous:
            self.record_edit(title, lambda: self._apply_info_columns(*previous),
                             lambda: self._apply_info_columns(*updated))

    def _apply_info_columns(self, hidden, included):
        self.info_deleted_columns = [set(names) for names in hidden]
        self.info_included_columns = set(included)
        self.stateChanged.emit()
        self._info_refresh_timer.stop()
        self._refresh_spectra_info()

    def set_test_flags(self, updates):
        if any(type(value) is not int for value in updates.values()):
            raise ValueError("Test Flags must be integers.")
        valid = {source.key for source in self.catalog.spectra}
        changes = {key: value for key, value in updates.items() if key in valid}
        previous = {key: self.test_flags.get(key, 0) for key in changes}
        before = self.group_options.saved["records"]
        after = self.group_options.flag_records_with(changes)
        if changes != previous or before != after:
            self.record_edit("Set Test Flag", lambda: self._apply_test_flags(previous, before),
                             lambda: self._apply_test_flags(changes, after))
        else:
            self._sync_map()
            self.stateChanged.emit()

    def _apply_test_flags(self, updates, records):
        groups = self.group_options
        changed_keys = {key for key in updates if groups.saved["records"].get(key) != records.get(key)}
        groups.saved["records"] = records
        valid = {source.key for source in self.catalog.spectra}
        for key, value in updates.items():
            if key in valid:
                if value not in self.test_flag_values:
                    self.test_flag_values.append(value)
                if value:
                    self.test_flags[key] = value
                else:
                    self.test_flags.pop(key, None)
        groups.flags_changed(changed_keys=changed_keys)

    def open_test_flags(self):
        from .spectra_info_ui import TestFlagDialog
        dialog = TestFlagDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.test_flag_values = dialog.flag_values()
            self.set_test_flags(dialog.assignments)
        dialog.deleteLater()

    def open_data_selection(self):
        if not self.catalog.spectra or self._loader is not None:
            return
        dialog = self._data_selection_dialog()
        spectra = self.catalog.spectra
        ids = dialog.model.ids
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._checked_keys = {source.key for key, source in zip(ids, spectra) if key in dialog.model.checked}
            self._data_selection_view = dialog.view_state()
            self._rebuild_tree()
            self._refresh_selection_outputs()
        dialog.deleteLater()

    def _tree_context_menu(self, position):
        self.build_tree_menu().exec(self.tree.viewport().mapToGlobal(position))

    @property
    def baseline_spectrum(self):
        return next((s for s in self.catalog.spectra if s.key == self._baseline_key), None)

    def set_selected_as_baseline(self):
        if len(self._selected_keys) == 1:
            self.set_baseline(next(iter(self._selected_keys)))

    def set_baseline(self, key):
        if not any(s.key == key for s in self.catalog.spectra):
            raise ValueError("Unknown baseline spectrum")
        self._baseline_key = key
        self._update_baseline_marker()
        self.set_analysis_mode("residual")

    def clear_baseline(self):
        self._baseline_key = None
        self._update_baseline_marker()
        self._refresh_plots()

    @property
    def analysis_mode(self):
        return self._analysis_mode

    def set_analysis_mode(self, mode):
        if mode not in self.analysis_actions:
            raise ValueError("Unknown spectrum plot mode")
        if mode == "residual" and self.baseline_spectrum is None:
            return
        self._analysis_mode = mode
        self.analysis_actions[mode].setChecked(True)
        self._refresh_plots()

    def _update_baseline_marker(self):
        baseline = self.baseline_spectrum
        if baseline is None:
            self._baseline_key = None
            if self._analysis_mode == "residual":
                self._analysis_mode = "original"
            self.baseline_label.setText("BSL: —")
            self.baseline_label.setToolTip("")
        else:
            identity = baseline.identity
            self.baseline_label.setText(
                f"BSL: {identity.wafer} · {identity.lot} · {identity.pad} · {identity.display_name}")
            self.baseline_label.setToolTip(str(baseline.path))
        self.set_bsl_action.setEnabled(len(self._selected_keys) == 1)
        self.clear_bsl_action.setEnabled(baseline is not None)
        self.analysis_actions["residual"].setEnabled(baseline is not None)
        self.analysis_actions[self._analysis_mode].setChecked(True)
        for key, item in self.spectrum_items.items():
            font = item.font(0)
            font.setBold(key == self._baseline_key)
            item.setFont(0, font)

    def _refresh_selection_outputs(self):
        self._refresh_placeholder()
        self._refresh_plots()
        self._sync_map()

    def delete_selected_tree(self):
        if self._loader is not None or not self.catalog.remove(self._selected_keys):
            return
        self._prune_workbook_samples()
        remaining = {source.key for source in self.catalog.spectra}
        self._checked_keys.intersection_update(remaining)
        self._apply_highlights(self.highlighted_keys & remaining)
        self.test_flags = {key: value for key, value in self.test_flags.items()
                           if key in remaining}
        self._selected_keys.clear()
        self._plot_revision += 1
        self._rebuild_tree()
        self.add_spectra_action.setEnabled(bool(self.catalog.spectra))
        self.open_map_button.setEnabled(any(s.has_map_point for s in self.catalog.spectra))
        self.status.clear()
        self._refresh_selection_outputs()

    def check_all_spectra(self):
        self._set_all_spectra_checked(True)

    def uncheck_all_spectra(self):
        self._set_all_spectra_checked(False)

    def check_selected_spectra(self):
        self._set_selected_spectra_checked(True)

    def uncheck_selected_spectra(self):
        self._set_selected_spectra_checked(False)

    def highlight_selected_spectra(self, enabled=True):
        before = set(self.highlighted_keys)
        after = before | self._selected_keys if enabled else before - self._selected_keys
        if before != after:
            self.record_edit('Highlight spectra', lambda:self._apply_highlights(before),
                             lambda:self._apply_highlights(after))

    def _apply_highlights(self, keys):
        self.highlighted_keys = set(keys) & {s.key for s in self.catalog.spectra}
        for panel in (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()):
            panel.set_emphasized_keys(self.highlighted_keys)
        for panel in self._floating_panels():
            panel.set_emphasized_keys(self.highlighted_keys)
        self._sync_legend_selection()
        self._sync_map()
        self.stateChanged.emit()

    def clear_highlights(self):
        before = set(self.highlighted_keys)
        if before:
            self.record_edit('Clear Highlight', lambda: self._apply_highlights(before),
                             lambda: self._apply_highlights(set()))

    def _set_selected_spectra_checked(self, checked):
        if not self._selected_keys:
            return
        self.set_spectrum_checks({key: checked for key in self._selected_keys})

    def _change_chart_checks(self, keys, checked):
        valid = {source.key for source in self.catalog.spectra}
        changed = {key for key in keys & valid if (key in self._checked_keys) != checked}
        if changed:
            self.set_spectrum_checks({key: checked for key in changed})
        return changed

    def _set_chart_flags(self, keys, value):
        self.set_test_flags({key: int(value or 0) for key in keys})

    def set_spectrum_checks(self, updates):
        from .data_selection import record_chart_checks
        ids = tuple(s.key for s in self.catalog.spectra)
        valid = set(ids)
        added = {key for key, value in updates.items() if value and key in valid and key not in self._checked_keys}
        removed = {key for key, value in updates.items() if not value and key in self._checked_keys}
        record_chart_checks(self, ids, added, removed)
        for key, checked in updates.items():
            if key in valid:
                self._checked_keys.add(key) if checked else self._checked_keys.discard(key)
        self._syncing_tree = True
        try:
            for key, item in self.spectrum_items.items():
                item.setCheckState(0, Qt.CheckState.Checked if key in self._checked_keys
                                   else Qt.CheckState.Unchecked)
            for index in range(self.tree.topLevelItemCount()):
                self._sync_item_tree(self.tree.topLevelItem(index))
        finally:
            self._syncing_tree = False
        self._refresh_selection_outputs()

    def _set_all_spectra_checked(self, checked: bool):
        keys = {spectrum.key for spectrum in self.catalog.spectra}
        self._checked_keys = keys if checked else set()
        self._syncing_tree = True
        try:
            for item in self._all_group_items:
                if item.data(0, ROLE_KIND) in GROUP_KINDS:
                    self._set_descendants(item, checked)
            for index in range(self.tree.topLevelItemCount()):
                top = self.tree.topLevelItem(index)
                if top.data(0, ROLE_KIND) in GROUP_KINDS:
                    self._sync_item_tree(top)
        finally:
            self._syncing_tree = False
        self._refresh_selection_outputs()

    def fold_tree(self):
        self._unfold_timer.stop()
        self._unfold_queue = []
        self.tree.collapseAll()
        self._expanded_paths.clear()

    def unfold_tree(self):
        self._unfold_queue = list(self._all_group_items)
        self._unfold_timer.start()

    def _unfold_next_batch(self):
        if self._unfold_queue:
            for _ in range(12):
                if not self._unfold_queue:
                    break
                item = self._unfold_queue.pop(0)
                if item.treeWidget() is self.tree:
                    item.setExpanded(True)
            if self._unfold_queue:
                self._unfold_timer.start()

    def _remember_all_expanded(self, parent: QTreeWidgetItem):
        for index in range(parent.childCount()):
            item = parent.child(index)
            path = self._item_path(item)
            if item.isExpanded():
                self._expanded_paths.add(path)
            self._remember_all_expanded(item)

    def _restore_expanded(self, parent: QTreeWidgetItem):
        for index in range(parent.childCount()):
            item = parent.child(index)
            path = self._item_path(item)
            expanded = path in self._expanded_paths
            item.setExpanded(expanded)
            if expanded and item.data(0, ROLE_LEAF_GROUP):
                self._populate_spectrum_children(item)
            self._restore_expanded(item)

    def _populate_spectrum_children(self, group_item: QTreeWidgetItem):
        if group_item.childCount():
            return
        spectra = group_item.data(0, ROLE_SPECTRA) or ()
        blocked = self.tree.blockSignals(True)
        sorting = self.tree.isSortingEnabled()
        self.tree.setSortingEnabled(False)
        try:
            for spectrum in spectra:
                identity = spectrum.identity
                channel_metadata = [channel.metadata for channel in spectrum.channels]
                leaf = _SpectrumTreeItem([
                    identity.display_name,
                    spectrum.path.name,
                    identity.lot,
                    identity.tool_sn,
                    identity.pad,
                    "" if identity.die_seq is None else str(identity.die_seq),
                    "" if identity.field_x is None else str(identity.field_x),
                    "" if identity.field_y is None else str(identity.field_y),
                    identity.timestamp,
                    str(spectrum.path.parent),
                    self._unique_text(channel.instrument for channel in spectrum.channels),
                    self._unique_text(
                        metadata.get("mode") for metadata in channel_metadata
                    ),
                    self._unique_text(
                        metadata.get("version") for metadata in channel_metadata
                    ),
                    self._unique_text(
                        metadata.get("sample_id") for metadata in channel_metadata
                    ),
                    str(len(spectrum.channels)),
                    self._unique_text(channel.channel_id for channel in spectrum.channels),
                ])
                leaf.setFlags(leaf.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                leaf.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if spectrum.key in self._checked_keys
                    else Qt.CheckState.Unchecked,
                )
                leaf.setData(0, ROLE_KIND, "spectrum")
                leaf.setData(0, ROLE_KEY, spectrum.key)
                for column in range(len(TREE_COLUMNS)):
                    leaf.setToolTip(column, leaf.text(column))
                leaf.setToolTip(0, spectrum.embedded_filename)
                font = leaf.font(0)
                font.setBold(spectrum.key == self._baseline_key)
                leaf.setFont(0, font)
                group_item.addChild(leaf)
                leaf.setHidden(bool(self._data_selection_view.get("hide_excluded") and spectrum.key not in self._checked_keys))
                self.spectrum_items[spectrum.key] = leaf
        finally:
            self.tree.setSortingEnabled(sorting)
            self.tree.blockSignals(blocked)

    @staticmethod
    def _unique_text(values) -> str:
        result = []
        for value in values:
            text = "" if value is None else str(value)
            if text and text not in result:
                result.append(text)
        return ", ".join(result)

    def _tree_item_changed(self, item: QTreeWidgetItem, column: int):
        if column or self._syncing_tree:
            return
        kind = item.data(0, ROLE_KIND)
        self._syncing_tree = True
        try:
            if kind == "spectrum":
                key = item.data(0, ROLE_KEY)
                if item.checkState(0) == Qt.CheckState.Checked:
                    self._checked_keys.add(key)
                else:
                    self._checked_keys.discard(key)
                self._sync_parents(item)
            elif kind in GROUP_KINDS:
                checked = item.checkState(0) == Qt.CheckState.Checked
                self._set_descendants(item, checked)
                self._sync_parents(item)
        finally:
            self._syncing_tree = False
        self._refresh_placeholder()
        self._refresh_plots()
        self._sync_map()

    def _set_descendants(self, item: QTreeWidgetItem, checked: bool):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        kind = item.data(0, ROLE_KIND)
        if item.data(0, ROLE_LEAF_GROUP):
            for spectrum in item.data(0, ROLE_SPECTRA) or ():
                if checked:
                    self._checked_keys.add(spectrum.key)
                else:
                    self._checked_keys.discard(spectrum.key)
            for index in range(item.childCount()):
                item.child(index).setCheckState(0, state)
            item.setCheckState(0, state)
            return
        for index in range(item.childCount()):
            child = item.child(index)
            if child.data(0, ROLE_KIND) == "spectrum":
                child.setCheckState(0, state)
                key = child.data(0, ROLE_KEY)
                if checked:
                    self._checked_keys.add(key)
                else:
                    self._checked_keys.discard(key)
            elif child.data(0, ROLE_KIND) in GROUP_KINDS:
                self._set_descendants(child, checked)
                child.setCheckState(0, state)

    def _sync_item_tree(self, item: QTreeWidgetItem):
        for index in range(item.childCount()):
            self._sync_item_tree(item.child(index))
        self._set_aggregate_state(item)

    def _sync_parents(self, item: QTreeWidgetItem):
        parent = item.parent()
        while parent is not None:
            self._set_aggregate_state(parent)
            parent = parent.parent()

    def _set_aggregate_state(self, item: QTreeWidgetItem):
        kind = item.data(0, ROLE_KIND)
        if kind not in GROUP_KINDS:
            return
        if item.data(0, ROLE_LEAF_GROUP) and item.data(0, ROLE_SPECTRA):
            spectra = item.data(0, ROLE_SPECTRA)
            checked = sum(spectrum.key in self._checked_keys for spectrum in spectra)
            if checked == len(spectra):
                state = Qt.CheckState.Checked
            elif checked:
                state = Qt.CheckState.PartiallyChecked
            else:
                state = Qt.CheckState.Unchecked
            item.setCheckState(0, state)
            return
        states = [item.child(index).checkState(0) for index in range(item.childCount())]
        if states and all(state == Qt.CheckState.Checked for state in states):
            state = Qt.CheckState.Checked
        elif any(state != Qt.CheckState.Unchecked for state in states):
            state = Qt.CheckState.PartiallyChecked
        else:
            state = Qt.CheckState.Unchecked
        item.setCheckState(0, state)

    def _color_for(self, key: WaferChannelKey) -> QColor:
        color = self._channel_colors.get(key)
        if color is None:
            index = len(self._channel_colors)
            if index < len(CHANNEL_COLORS):
                color = QColor(CHANNEL_COLORS[index])
            else:
                used = {value.name() for value in self._channel_colors.values()}
                candidate = index
                while True:
                    hue = (0.05 + (candidate - len(CHANNEL_COLORS)) * 0.61803398875) % 1.0
                    saturation = .65 + .25 * ((candidate * .41421356237) % 1.0)
                    value = .7 + .2 * ((candidate * .73205080757) % 1.0)
                    color = QColor.fromHsvF(hue, saturation, value)
                    if color.name() not in used:
                        break
                    candidate += 1
            self._channel_colors[key] = color
        return color

    @property
    def color_mode(self):
        # A 3σ curve represents multiple files, so retain one wafer/channel key.
        return "wafer" if self._analysis_mode in WAFER_AGGREGATES else self._color_mode

    def set_color_mode(self, mode):
        if mode not in ("wafer", "sme", "folder", "testflag", "group"):
            raise ValueError("Unknown spectrum color mode")
        self._color_mode = mode
        self._refresh_plots()

    def _set_channel_fields(self, fields, family=False, split=True):
        self.channel_fields = tuple(fields)
        self.instrument_family = family
        self.split_color = split
        self.channel_slider.set_fields(self.channel_fields)
        description = " + ".join("Instrument family" if family and name == "Instrument" else name
                                 for name in fields) or "All channels"
        self.channel_slider.setAccessibleDescription(description)
        self.channel_slider.setToolTip("Channel grouping: " + description)

    def _channel_level_changed(self, level):
        self._set_channel_fields(self.channel_slider.levels[level])
        self._plot_revision += 1
        self._refresh_placeholder()
        self._refresh_plots()

    def _group_color_level_changed(self, index):
        self._group_color_level = self.group_color_level_combo.itemData(index)
        self._refresh_plots()

    def _group_caption(self, labels):
        parts = labels.get("mark", "").split("/")
        mark = "/".join(parts[:self._group_color_level or None])
        return " ".join(part for part in (mark, labels.get("head")) if part)

    def _refresh_group_color_levels(self):
        combo = self.group_color_level_combo
        active = self.color_mode == "group"
        combo.setVisible(active)
        if not active:
            return

        depth = 1
        colors = {}
        for key, labels in self.group_options.labels().items():
            depth = max(depth, labels["mark"].count("/") + 1)
            group = self._group_caption(labels)
            if group:
                colors[key] = group
        self._group_color_labels = colors

        levels = [0, *range(1, depth + 1)]
        if self._group_color_level > depth:
            levels.append(self._group_color_level)
        with QSignalBlocker(combo):
            if [combo.itemData(i) for i in range(combo.count())] != levels:
                combo.clear()
                combo.addItem("Deepest", 0)
                for level in levels[1:]:
                    combo.addItem(f"Level {level}", level)
            combo.setCurrentIndex(combo.findData(self._group_color_level))

    def _color_assignments(self):
        if self.color_mode == "folder":
            return self._folder_root
        if self.color_mode == "group":
            return self._group_color_labels
        return frozenset(self.test_flags.items()) if self.color_mode == 'testflag' else None

    def _display_channel(self, key):
        return key.grouped(self.channel_fields, self.instrument_family)

    def _color_key(self, spectrum, channel):
        if self._color_key_revision != self._plot_revision:
            self._color_key_revision = self._plot_revision
            self._color_keys.clear()
            self._color_order.clear()
        mode = self.color_mode
        value = None
        if mode == "testflag":
            value = str(self.test_flags.get(spectrum.key, 0))
        elif mode == "group":
            value = self._group_color_labels.get(spectrum.key, "Unassigned")
        elif mode == "folder":
            value = self._folder_root
        cache_key = (id(spectrum), id(channel), mode, value)
        cached = self._color_keys.get(cache_key)
        if cached is not None:
            return cached
        if mode == "folder":
            value = self._folder_key(spectrum)
        display = self._display_channel(channel.key)
        if not self.split_color:
            key = WaferChannelKey("", display)
        elif value is not None:
            key = WaferChannelKey("", display, category=mode, category_value=value)
        else:
            identity = spectrum.identity
            individual = mode == "sme"
            key = WaferChannelKey(identity.wafer, display, identity.lot, identity.pad,
                                  spectrum.key if individual else "", spectrum.path.name if individual else "")
        self._color_keys[cache_key] = key
        if key not in self._color_order:
            self._color_order[key] = key.sort_key
        return key

    def _segments_for(self, metric: str) -> dict[WaferChannelKey, list[CurveSegment]]:
        revision = self._plot_revision, self._baseline_key
        if revision != self._analysis_cache_revision:
            self._analysis_cache_revision = revision
            self._residual_cache.clear()
            self._aggregate_cache.clear()
            self._analysis_segments.clear()
        signature = revision, self._analysis_mode, self.color_mode, self._color_assignments(), frozenset(self._checked_keys)
        cached = self._analysis_segments.get(metric)
        if self._analysis_mode != "original" and cached is not None and cached[0] == signature:
            self._analysis_notes.update(cached[2])
            return cached[1]
        groups = {}
        aggregate = WAFER_AGGREGATES.get(self._analysis_mode)
        notes = {}
        baseline = self.baseline_spectrum if self._analysis_mode == "residual" else None
        for spectrum in self.checked_spectra():
            if baseline is not None and spectrum.key == baseline.key:
                continue
            for channel in spectrum.channels:
                values = channel.series(metric)
                if values is None:
                    continue
                x = channel.wavelength
                if self._analysis_mode == "residual":
                    cache_key = spectrum.key, id(channel), metric
                    if cache_key not in self._residual_cache:
                        try:
                            self._residual_cache[cache_key] = residual_series(
                                channel, baseline.channels, metric, fields=self.channel_fields,
                                family=self.instrument_family)
                        except ValueError as error:
                            self._residual_cache[cache_key] = str(error)
                    result = self._residual_cache[cache_key]
                    if isinstance(result, str):
                        notes[spectrum.key, channel.key, metric] = f"{spectrum.path.name} · {metric}: {result}"
                        continue
                    x, values = result.wavelength, result.values
                display = self._color_key(spectrum, channel)
                # Preserve separate physical series even when their legend is shared.
                key = (display, channel.key, self._wafer_identity(spectrum)) if aggregate else display
                groups.setdefault(key, []).append(
                    CurveSegment(
                        spectrum.key,
                        x,
                        values,
                    )
                )
        if aggregate is not None:
            aggregated = {}
            for (key, physical, wafer), segments in groups.items():
                membership = tuple(s.spectrum_key for s in segments)
                cache_key = self._analysis_mode, metric, key, physical, wafer
                previous = self._aggregate_cache.get(cache_key)
                if previous is None or previous[0] != membership:
                    try:
                        result = aggregate(SpectralSeries(s.x, s.y) for s in segments)
                    except ValueError as error:
                        result = str(error)
                    self._aggregate_cache[cache_key] = membership, result
                result = self._aggregate_cache[cache_key][1]
                if isinstance(result, str):
                    notes[key, metric] = f"{key.legend_label} · {metric}: {result}"
                    continue
                aggregated.setdefault(key, []).append(CurveSegment(
                    f"{self._analysis_mode}:{key!r}:{physical!r}:{wafer!r}", result.wavelength, result.values, frozenset(membership)))
            groups = aggregated
        if self._analysis_mode != "original":
            self._analysis_segments[metric] = signature, groups, notes
            self._analysis_notes.update(notes)
        return groups

    def _curve_groups(
        self,
        segments: dict[WaferChannelKey, list[CurveSegment]],
        colors,
    ) -> list[CurveGroup]:
        return [
            CurveGroup(key, colors(key), tuple(values))
            for key, values in sorted(
                segments.items(),
                key=lambda pair: self._color_order[pair[0]],
            )
            if values
        ]

    def _refresh_legend(self, legend: QListWidget, channel_keys: list[WaferChannelKey]):
        current = [
            legend.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(legend.count())
        ]
        if current != channel_keys:
            legend.blockSignals(True)
            desired = set(channel_keys)
            for index in range(legend.count() - 1, -1, -1):
                if legend.item(index).data(Qt.ItemDataRole.UserRole) not in desired:
                    legend.takeItem(index)
            retained = {legend.item(i).data(Qt.ItemDataRole.UserRole): legend.item(i)
                        for i in range(legend.count())}
            for index, key in enumerate(channel_keys):
                item = retained.get(key)
                if item is None:
                    item = QListWidgetItem(key.legend_label)
                    item.setSizeHint(QSize(320, 22))
                    item.setData(Qt.ItemDataRole.UserRole, key)
                    legend.insertItem(index, item)
                elif legend.row(item) != index:
                    legend.takeItem(legend.row(item))
                    legend.insertItem(index, item)
            legend.blockSignals(False)
        for index, key in enumerate(channel_keys):
            item = legend.item(index)
            label = self.group_options.legend_label(key) if self.split_color else key.channel.legend_label
            display = label
            if key.category == "folder":
                folder = PureWindowsPath(key.category_value)
                if folder.parent == self._folder_root and folder.name:
                    display = label.replace(key.category_value, folder.name, 1)
            if item.text() != display:
                item.setText(display)
            angle = self._angle_two(key)
            info = f"{self._analysis_mode}:{angle}:{label}"
            if item.data(Qt.ItemDataRole.UserRole + 2) != info:
                item.setToolTip(
                    f"{label}\nClick to select the checked spectra in this entry.\n"
                    "Double-click the color block to recolor or the label to hide or restore these curves.\n"
                f"Source: {key.spectrum_key or ' · '.join((key.wafer, key.lot, key.pad))}\n"
                f"Angle 2: {angle}\n"
                + ("3σ = 3 × sample SD (n−1), per Wafer/channel; n ≥ 2 at each exact wavelength."
                   if self._analysis_mode == "3sigma" else
                   "Average of checked spectra per Wafer / Lot / PAD and channel at each exact wavelength."
                   if self._analysis_mode == "average" else
                   "Residual = measured − BSL at exact wavelengths; no interpolation or phase wrapping."
                   if self._analysis_mode == "residual" else "Original measured spectrum.")
                )
                item.setData(Qt.ItemDataRole.UserRole + 2, info)
            hidden = key in self._hidden_channel_keys
            if not hidden and item.isHidden():
                item.setHidden(False)
            foreground = QColor("#77747c") if hidden else self._foreground_color()
            style = f"{hidden}:{foreground.name()}"
            if item.data(Qt.ItemDataRole.UserRole + 1) != style:
                item.setForeground(foreground)
                font = item.font()
                font.setStrikeOut(hidden)
                item.setFont(font)
                item.setData(Qt.ItemDataRole.UserRole + 1, style)

    def _foreground_color(self) -> QColor:
        return (
            QColor("#d8d3df")
            if self.palette().color(QPalette.ColorRole.Window).lightness() < 128
            else QColor("#2b2730")
        )

    def _sync_legend_selection(self):
        selected = {
            self._color_key(spectrum, channel)
            for spectrum in self.checked_spectra()
            if spectrum.key in self._selected_keys
            for channel in spectrum.channels
        }
        highlighted = {
            self._color_key(spectrum, channel)
            for spectrum in self.checked_spectra()
            if spectrum.key in self.highlighted_keys
            for channel in spectrum.channels
        }
        for legend in self.legends.values():
            blocked = legend.blockSignals(True)
            first_new = None
            for index in range(legend.count()):
                item = legend.item(index)
                key = item.data(Qt.ItemDataRole.UserRole)
                active = key in selected
                emphasized = key in highlighted
                font = item.font()
                color = self._color_for(key)
                if (item.isSelected() != active or font.bold() != (active or emphasized)
                        or bool(item.data(ROLE_HIGHLIGHT)) != emphasized
                        or item.data(ROLE_COLOR) != color):
                    legend.selectionModel().select(
                        legend.indexFromItem(item),
                        QItemSelectionModel.SelectionFlag.Select if active
                        else QItemSelectionModel.SelectionFlag.Deselect,
                    )
                    font.setBold(active or emphasized)
                    item.setFont(font)
                    item.setIcon(_line_icon(color, selected=active, highlighted=emphasized))
                    item.setData(ROLE_COLOR, color)
                    item.setData(ROLE_HIGHLIGHT, emphasized)
                    if active and first_new is None:
                        first_new = item
            legend.blockSignals(blocked)
            if first_new is not None:
                legend.scrollToItem(first_new)

    def _angle_two(self, key: WaferChannelKey) -> str:
        angle = self._legend_angles.get(key)
        return "?" if angle is None else f"{float(angle):g}°"

    def _refresh_plots(self):
        if getattr(self, "_viewport_revision", None) != self._plot_revision:
            from .plotting.gpu import configure_viewport
            dense = sum(channel.numeric.size for source in self.catalog.spectra
                        for channel in source.channels) > 1_000_000
            for panel in (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()):
                if vars(panel.plot).get("_shared_strokes", False) != dense:
                    configure_viewport(panel.plot, shared_strokes=dense)
            self._viewport_revision = self._plot_revision
        self._refresh_tree_visibility()
        if self._pending_plot_updates:
            self._cancel_plot_paints()
        checked = self.checked_spectra()
        blocked = self.color_by_combo.blockSignals(True)
        self.color_by_combo.setCurrentIndex(self.color_by_combo.findData(self.color_mode))
        self.color_by_combo.blockSignals(blocked)
        aggregate_by_wafer = self._analysis_mode in WAFER_AGGREGATES
        self.color_by_combo.setEnabled(not aggregate_by_wafer)
        self._refresh_group_color_levels()
        self._refresh_folder_levels()
        self.color_by_combo.setToolTip(
            "Colors follow Wafer ID / Lot / PAD and channel in this plot mode."
            if aggregate_by_wafer else
            "Color by Wafer ID/Lot/PAD, SME file, immediate subfolder, TestFlag or applied Group.")
        self._legend_angles = {}
        self._color_members = {}
        for source in self.catalog.spectra:
            for channel in source.channels:
                self._color_members.setdefault(self._color_key(source,channel),set()).add(source.key)
        available = set(self._color_members)
        folder_colors = {}
        for key in sorted(available, key=lambda key: self._color_order[key]):
            if key.category == "folder" and key.category_value in folder_colors:
                self._channel_colors[key] = folder_colors[key.category_value]
            else:
                color = self._color_for(key)
                if key.category == "folder":
                    folder_colors[key.category_value] = color
        large = self.isVisible() and sum(channel.numeric.size for spectrum in checked
                                        for channel in spectrum.channels) > 1_000_000
        visible_views = set(self.visible_view_keys())
        rendered_views = visible_views | {
            key for key, panel in self.plot_panels.items()
            if self._window_source(panel) in self.floating_plot_windows
        }
        self._analysis_notes = {}
        channel_keys: dict[WaferChannelKey, None] = {}
        legend_keys = {name: set() for name in LEGEND_METRICS}
        for spectrum in checked:
            for channel in spectrum.channels:
                key = self._color_key(spectrum, channel)
                self._legend_angles.setdefault(key, channel.metadata.get("angle_2_deg"))
                channel_keys.setdefault(key, None)
                for name, metrics in LEGEND_METRICS.items():
                    if key not in legend_keys[name] and any(
                        channel.series(metric) is not None for metric in metrics
                    ):
                        legend_keys[name].add(key)
        if self._analysis_mode != "original":
            active_metrics = rendered_views - {"mueller"}
            if "mueller" in visible_views:
                active_metrics.update(M_COLS)
            legend_keys = {name: {key for metric in metrics if metric in active_metrics
                                  for key in self._segments_for(metric)}
                           for name, metrics in LEGEND_METRICS.items()}
            channel_keys = {key: None for keys in legend_keys.values() for key in keys}
        ordered_keys = sorted(channel_keys, key=lambda key: self._color_order[key])
        for key in ordered_keys:
            self._color_for(key)
        for name, legend in self.legends.items():
            self._refresh_legend(legend, [key for key in ordered_keys if key in legend_keys[name]])
        self._layout_legends(legend_keys, visible_views)
        self._sync_legend_selection()
        selected = set(self._selected_keys)
        colors = self._color_for
        families = {"N": "NCS", "C": "NCS", "S": "NCS", "psi": "Psi Delta", "delta": "Psi Delta",
                    "mueller": "Mueller", "reflectance": "Reflectance"}
        hidden_spectra = {
            family: {spectrum.key for spectrum in checked
                     if self._wafer_identity(spectrum) in wafers}
            for family, wafers in self._hidden_wafers.items() if wafers
        }
        for family, groups in self._hidden_groups.items():
            if groups:
                labels = self.group_options.labels()
                if not any(label["group"] for label in labels.values()):
                    continue
                hidden_spectra.setdefault(family, set()).update(
                    spectrum.key for spectrum in checked
                    if self._legend_group(labels, spectrum) in groups)
        signatures = {
            key: (self._plot_revision, frozenset(self._checked_keys), self._analysis_mode, self.color_mode, self._color_assignments(),
                  self._baseline_key if self._analysis_mode == "residual" else None,
                  frozenset(hidden_spectra.get(family, ())))
            for key, family in families.items()
        }
        wavelength_range = self._mueller_wavelength_range
        signatures["mueller"] += (wavelength_range,)
        changed_panels = []
        # Retain shared wavelength buffers only for this batch. Discarding
        # pending updates also drops the index on a cancelled Check All.
        wavelength_axes = {}

        def update_panel(panel, primary, secondary=None, wavelength_range=(None, None)):
            if large:
                self._pending_plot_updates[panel] = (primary, secondary, wavelength_range, wavelength_axes)
            else:
                panel.set_curves(primary(), secondary=secondary() if secondary else None, selected_keys=selected,
                                 hidden_keys=self._hidden_channel_keys, wavelength_range=wavelength_range)
            changed_panels.append(panel)

        metric_families = {metric: family for family, metrics in LEGEND_METRICS.items()
                           for metric in metrics}

        def curves_for(metric):
            hidden = hidden_spectra.get(metric_families[metric])
            def groups():
                series = self._segments_for(metric)
                if hidden:
                    series = {key: [segment for segment in segments
                                    if (segment.spectrum_keys or {segment.spectrum_key}) - hidden]
                              for key, segments in series.items()}
                if metric in M_COLS and wavelength_range != (None, None):
                    series = {key: self._clip_wavelengths(segments, wavelength_range)
                              for key, segments in series.items()}
                return self._curve_groups(series, colors)
            return groups

        for metric in self.plot_panels:
            if metric not in rendered_views or self._rendered_view_signatures.get(metric) == signatures[metric]:
                continue
            update_panel(self.plot_panels[metric], curves_for(metric))
            self._rendered_view_signatures[metric] = signatures[metric]

        mueller_plots = self.mueller_panel.mij_plots
        showing_mueller = "mueller" in visible_views or any(
            panel in self.floating_plot_windows for panel in mueller_plots.values()
        )
        if showing_mueller and self._rendered_view_signatures.get("mueller") != signatures["mueller"]:
            for name, panel in mueller_plots.items():
                update_panel(panel, curves_for(name), wavelength_range=wavelength_range)
            self._rendered_view_signatures["mueller"] = signatures["mueller"]
        for panel in (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()):
            panel.set_analysis_mode(self._analysis_mode)
            if large and panel._hidden_keys != self._hidden_channel_keys:
                if panel not in self._pending_plot_updates:
                    self._pending_plot_updates[panel] = None
                    changed_panels.append(panel)
            elif not large:
                panel.set_hidden_keys(self._hidden_channel_keys)
        self._refresh_plot_layout()
        self._sync_floating_plots()
        if checked and not self.visible_view_keys():
            self.plot_placeholder.setText("Choose at least one view.")
        if self._loader is None:
            if self._analysis_notes:
                self.status.setText(f"Analysis: {len(self._analysis_notes)} channel/metric results unavailable (hover for details).")
                self.status.setToolTip("\n".join(list(dict.fromkeys(self._analysis_notes.values()))[:30]))
            elif self.status.text().startswith("Analysis:"):
                self.status.clear()
                self.status.setToolTip("")
        if changed_panels:
            self._schedule_plot_paints(changed_panels, large)
        self.stateChanged.emit()

    def _refresh_tree_visibility(self):
        hide = bool(self._data_selection_view.get("hide_excluded", False))
        if not hide and not getattr(self, "_tree_hiding_excluded", False):
            return
        self._tree_hiding_excluded = hide
        for key, item in self.spectrum_items.items():
            item.setHidden(hide and key not in self._checked_keys)
        for item in self._all_group_items:
            item.setHidden(hide and item.checkState(0) == Qt.CheckState.Unchecked)

    def _queue_plot_resize(self, panel):
        # Qt must keep painting the backing store while a window is exposed.
        # The curve cache coalesces geometry work and keeps its previous image.
        self._resizing_panels.add(panel)
        self._resize_paint_timer.start()

    def _flush_plot_resizes(self):
        panels = [panel for panel in self._resizing_panels if not sip.isdeleted(panel)]
        self._resizing_panels.clear()
        for panel in panels:
            panel.plot.viewport().update()

    def _schedule_plot_paints(self, panels, large):
        remaining = [panel for panel in self._pending_plot_paints if not sip.isdeleted(panel)]
        self._cancel_plot_paints(discard_updates=False)
        if self.isVisible() and large:
            self._pending_plot_paints = list(dict.fromkeys((*remaining, *panels)))
            # Normalized Mueller traces often require the CPU rasterizer.
            # Start those jobs early so process startup overlaps GL drawing.
            mueller = self.mueller_panel.mij_plots
            if vars(mueller["M00"].plot).get("_gpu_strokes", False):
                early = {mueller["M00"], mueller["M11"]}
                self._pending_plot_paints.sort(key=lambda panel: panel not in early)
            self._plot_status_base = self.status.text()
            self._plot_paint_total = len(self._pending_plot_paints)
            for panel in self._pending_plot_paints:
                panel.plot.setUpdatesEnabled(False)
            self._plot_paint_timer.start(0)

    @property
    def plot_render_pending(self):
        return (bool(self._resizing_panels) or bool(self._pending_plot_paints) or self._plot_paint_timer.isActive()
                or any(panel.render_pending for panel in
                       (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values(),
                        *self._floating_panels())
                       if panel.isVisible()))

    def _cancel_plot_paints(self, *, discard_updates=True):
        self._plot_paint_timer.stop()
        for panel in self._pending_plot_paints:
            if not sip.isdeleted(panel):
                panel.plot.setUpdatesEnabled(True)
        self._pending_plot_paints = []
        if discard_updates and self._pending_plot_updates:
            self._pending_plot_updates.clear()
            self._rendered_view_signatures.clear()
        if self.status.text().startswith("Drawing "):
            self.status.setText(self._plot_status_base)

    def _paint_next_plot(self):
        if not self._pending_plot_paints:
            if any(panel.render_pending for panel in
                   (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values())
                   if panel.isVisible()):
                self._plot_paint_timer.start(16)
            elif self.status.text().startswith("Drawing "):
                self.status.setText(self._plot_status_base)
            return
        panel = self._pending_plot_paints.pop(0)
        if not sip.isdeleted(panel):
            if panel in self._pending_plot_updates:
                update = self._pending_plot_updates.pop(panel)
                if update is None:
                    panel.set_hidden_keys(self._hidden_channel_keys)
                    panel.set_selected_keys(self._selected_keys)
                else:
                    primary, secondary, wavelength_range, wavelength_axes = update
                    panel.set_curves(primary(), secondary=secondary() if secondary else None,
                                     selected_keys=self._selected_keys, hidden_keys=self._hidden_channel_keys,
                                     wavelength_range=wavelength_range, wavelength_axes=wavelength_axes)
                floating = self.floating_plot_windows.get(self._window_source(panel))
                if floating is not None and not sip.isdeleted(floating):
                    floating.sync_from(panel)
            panel.plot.setUpdatesEnabled(True)
        if self._loader is None:
            done = self._plot_paint_total - len(self._pending_plot_paints)
            self.status.setText(f"Drawing {done} / {self._plot_paint_total} plots…")
        self._plot_paint_timer.start(0 if self._pending_plot_paints else 16)

    @staticmethod
    def _clip_wavelengths(segments, wavelength_range):
        start, stop = wavelength_range
        start = -float("inf") if start is None else start
        stop = float("inf") if stop is None else stop
        clipped = []
        for segment in segments:
            x = segment.x
            inside = (x >= start) & (x <= stop)
            indices = inside.nonzero()[0]
            if not indices.size:
                continue
            section = slice(indices[0], indices[-1] + 1)
            x = x[section]
            y = segment.y[section]
            if len(x) != indices.size:
                # Keep gaps where the source leaves and re-enters the interval.
                x = x.astype(float)
                x[~inside[section]] = float("nan")
            clipped.append(CurveSegment(segment.spectrum_key, x, y, segment.spectrum_keys))
        return clipped

    def _apply_mueller_wavelength_range(self):
        fields = self.wavelength_start_edit, self.wavelength_stop_edit
        try:
            start, stop = (float(field.text()) if field.text().strip() else None for field in fields)
            if any(value is not None and not isfinite(value) for value in (start, stop)):
                raise ValueError
            if start is not None and stop is not None and start >= stop:
                raise ValueError
        except ValueError:
            field = self.sender() or fields[1]
            QToolTip.showText(field.mapToGlobal(field.rect().bottomLeft()),
                              "Enter finite wavelengths in nm, with Start below Stop.", field)
            return
        if (start, stop) != self._mueller_wavelength_range:
            self._mueller_wavelength_range = (start, stop)
            self._refresh_plots()

    def _view_all_plots(self):
        for panel in (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()):
            panel.view_all()
        for panel in self._floating_panels():
            panel.view_all()

    def _floating_panels(self):
        for window in self.floating_plot_windows.values():
            if not sip.isdeleted(window):
                yield from window.panels

    def _window_source(self, panel):
        return self.plot_panels["psi"] if panel is self.plot_panels["delta"] else panel

    def open_plot_window(self, source: SpectrumPlotPanel):
        source = self._window_source(source)
        window = self.floating_plot_windows.get(source)
        if window is not None and not sip.isdeleted(window):
            for item in window.sources:
                window.sync_from(item)
            window.show()
            window.raise_()
            window.activateWindow()
            return window
        companion = self.plot_panels["delta"] if source is self.plot_panels["psi"] else None
        window = FloatingPlotWindow(source, companion)
        window.addActions(self.plot_actions)
        for panel in window.panels:
            panel.spectraSelected.connect(self.select_spectrum_keys)
        self.floating_plot_windows[source] = window
        window.destroyed.connect(
            lambda _=None, panel=source, windows=self.floating_plot_windows: windows.pop(panel, None)
        )
        window.show()
        window.raise_()
        window.activateWindow()
        return window

    def _sync_floating_plots(self):
        for source, window in list(self.floating_plot_windows.items()):
            if sip.isdeleted(source) or sip.isdeleted(window):
                self.floating_plot_windows.pop(source, None)
                continue
            for item in window.sources:
                if item not in self._pending_plot_updates:
                    window.sync_from(item)

    def _legend_clicked(self, item: QListWidgetItem):
        key = item.data(Qt.ItemDataRole.UserRole)
        self.select_spectrum_keys(self._checked_keys.intersection(self._color_members.get(key, ())))

    def visible_color_labels(self):
        visible = self.visible_view_keys()
        panels = [panel for name, panel in self.plot_panels.items() if name in visible]
        if "mueller" in visible:
            panels.extend(self.mueller_panel.mij_plots.values())
        panels.extend(panel for panel in self._floating_panels() if panel.isVisible())
        colors = {}
        for panel in panels:
            for group in panel.groups:
                if group.segments:
                    colors.setdefault(group.color.name(), set()).add(group.key)
        return {color: sorted(self.group_options.legend_label(key) for key in keys)
                for color, keys in colors.items()}

    def _choose_legend_color(self, key):
        current = self._color_for(key)
        color = SpectrumColorDialog.pick(current, self)
        if not color.isValid() or color == current:
            return
        for channel in self._channel_colors:
            if channel == key or (key.category == channel.category == "folder"
                                  and channel.category_value == key.category_value):
                self._channel_colors[channel] = color
        self._rendered_view_signatures.clear()
        self._refresh_plots()

    def _legend_double_clicked(self, item: QListWidgetItem):
        key = item.data(Qt.ItemDataRole.UserRole)
        self.toggle_channel(key)

    def show_all_channels(self, section):
        legend = self.legends[section]
        keys = {legend.item(index).data(Qt.ItemDataRole.UserRole) for index in range(legend.count())}
        if (self._hidden_channel_keys & keys or self._hidden_wafers.get(section)
                or self._hidden_groups.get(section)):
            self._hidden_channel_keys.difference_update(keys)
            self._hidden_wafers.pop(section, None)
            self._hidden_groups.pop(section, None)
            self._refresh_plots()

    @staticmethod
    def _wafer_identity(spectrum):
        identity = spectrum.identity
        return identity.wafer, identity.lot, identity.pad

    @staticmethod
    def _legend_group(labels, spectrum):
        return labels.get(spectrum.key, {}).get("group") or "Unassigned"

    def _set_legend_visible(self, section, identity, visible, members, hidden_by_section):
        hidden = hidden_by_section.setdefault(section, set())
        if visible:
            hidden.discard(identity)
            keys = members[identity]
            if keys <= self._hidden_channel_keys:
                # Restore only this choice after Hide All, even with shared colors.
                hidden.update(other for other, groups in members.items()
                              if other != identity and groups & keys and groups <= self._hidden_channel_keys)
                self._hidden_channel_keys.difference_update(keys)
        else:
            hidden.add(identity)
        self._refresh_plots()

    def build_legend_menu(self, section):
        menu = QMenu(self.legends[section])
        legend = self.legends[section]
        keys = {legend.item(index).data(Qt.ItemDataRole.UserRole) for index in range(legend.count())}
        show_all = menu.addAction("Show All", lambda: self.show_all_channels(section))
        hide_all = menu.addAction("Hide All", lambda: self.hide_all_channels(section))

        def crossed_out(hidden=False):
            return [legend.item(i) for i in range(legend.count())
                    if legend.item(i).isHidden() == hidden and legend.item(i).font().strikeOut()]

        def set_crossed_hidden(hidden):
            for item in crossed_out(not hidden):
                item.setHidden(hidden)
            sync_actions()

        hide_crossed = menu.addAction("Hide Crossed Out", lambda: set_crossed_hidden(True))
        show_crossed = menu.addAction("Show Crossed Out", lambda: set_crossed_hidden(False))
        select = SpectrumViewMenu("Select Channel", menu)
        menu.addMenu(select).setEnabled(bool(keys))
        channel_actions = {}
        for channel in sorted({key.channel for key in keys}, key=lambda channel: channel.sort_key):
            action = select.addAction(channel.legend_label)
            action.setCheckable(True)
            action.setToolTip("Show or hide this channel across all wafers and plots. Spectrum checks stay unchanged.")
            action.triggered.connect(lambda visible, key=channel: self.set_channel_visible(key, visible))
            channel_actions[channel] = action

        wafers = SpectrumViewMenu("Select Wafer", menu)
        metrics = LEGEND_METRICS[section]
        wafer_keys = {}
        group_keys = {}
        labels = self.group_options.labels()
        for spectrum in self.checked_spectra():
            for channel in spectrum.channels:
                key = self._color_key(spectrum, channel)
                if key in keys and any(channel.series(metric) is not None for metric in metrics):
                    wafer_keys.setdefault(self._wafer_identity(spectrum), set()).add(key)
                    group_keys.setdefault(self._legend_group(labels, spectrum), set()).add(key)
        menu.addMenu(wafers).setEnabled(bool(wafer_keys))
        wafer_actions = {}
        for wafer in sorted(wafer_keys, key=lambda identity: tuple(map(natural_key, identity))):
            action = wafers.addAction(" · ".join(filter(None, wafer)) or "(Blank Wafer ID)")
            action.setCheckable(True)
            action.triggered.connect(lambda visible, identity=wafer:
                                     self._set_legend_visible(section, identity, visible, wafer_keys, self._hidden_wafers))
            wafer_actions[wafer] = action

        groups = SpectrumViewMenu("Select Group", menu)
        menu.addMenu(groups).setEnabled(bool(group_keys and any(v["group"] for v in labels.values())))
        group_actions = {}
        for group in sorted(group_keys, key=natural_key):
            action = groups.addAction(group.replace("&", "&&"))
            action.setCheckable(True)
            action.triggered.connect(lambda visible, name=group:
                                     self._set_legend_visible(section, name, visible, group_keys, self._hidden_groups))
            group_actions[group] = action

        def sync_actions(_checked=False):
            hide_crossed.setEnabled(bool(crossed_out()))
            show_crossed.setEnabled(bool(crossed_out(hidden=True)))
            hidden_groups = self._hidden_groups.get(section, ())
            hidden_wafers = self._hidden_wafers.get(section, ())
            show_all.setEnabled(bool(keys & self._hidden_channel_keys or hidden_wafers or hidden_groups))
            visible_wafers = {wafer for wafer, groups in wafer_keys.items()
                              if wafer not in hidden_wafers and groups - self._hidden_channel_keys}
            hide_all.setEnabled(bool(visible_wafers) if wafer_keys else bool(keys - self._hidden_channel_keys))
            for channel, action in channel_actions.items():
                action.setChecked(any(key.channel == channel and key not in self._hidden_channel_keys for key in keys))
            for wafer, action in wafer_actions.items():
                action.setChecked(wafer in visible_wafers)
            for group, action in group_actions.items():
                action.setChecked(group not in hidden_groups and bool(group_keys[group] - self._hidden_channel_keys))

        for action in (show_all, hide_all, *channel_actions.values(), *wafer_actions.values(), *group_actions.values()):
            action.triggered.connect(sync_actions)
        menu.aboutToShow.connect(sync_actions)
        select.aboutToShow.connect(sync_actions)
        wafers.aboutToShow.connect(sync_actions)
        groups.aboutToShow.connect(sync_actions)
        sync_actions()
        return menu

    def hide_all_channels(self, section):
        legend = self.legends[section]
        keys = {legend.item(index).data(Qt.ItemDataRole.UserRole) for index in range(legend.count())}
        if keys - self._hidden_channel_keys:
            self._hidden_channel_keys.update(keys)
            self._refresh_plots()

    def toggle_channel(self, key: ChannelKey | WaferChannelKey):
        self.set_channel_visible(key, self.channel_hidden(key))

    def _channel_display_keys(self, key):
        if isinstance(key, WaferChannelKey):
            return {key}
        target = self._display_channel(key)
        return {self._color_key(source, channel) for source in self.catalog.spectra
                for channel in source.channels if self._display_channel(channel.key) == target}

    def set_channel_visible(self, key: ChannelKey | WaferChannelKey, visible: bool):
        keys = self._channel_display_keys(key)
        if visible:
            self._hidden_channel_keys.difference_update(keys)
        else:
            self._hidden_channel_keys.update(keys)
        self._refresh_plots()

    def channel_hidden(self, key: ChannelKey | WaferChannelKey) -> bool:
        keys = self._channel_display_keys(key)
        return bool(keys) and keys <= self._hidden_channel_keys

    def _view_visibility_changed(self, _checked: bool):
        self._refresh_plots()

    def _tree_selection_changed(self):
        if self._syncing_selection or self._syncing_tree:
            return
        keys = set()
        for item in self.tree.selectedItems():
            self._spectrum_descendants(item, keys)
        self.select_spectrum_keys(keys, sync_tree=False)

    def _spectrum_descendants(self, item: QTreeWidgetItem, keys: set[str]):
        kind = item.data(0, ROLE_KIND)
        if kind == "spectrum":
            keys.add(item.data(0, ROLE_KEY))
            return
        if item.data(0, ROLE_LEAF_GROUP):
            for spectrum in item.data(0, ROLE_SPECTRA) or ():
                keys.add(spectrum.key)
            return
        for index in range(item.childCount()):
            child = item.child(index)
            self._spectrum_descendants(child, keys)

    def select_spectrum_keys(self, keys, *, sync_tree=True):
        valid_keys = {spectrum.key for spectrum in self.catalog.spectra}
        selected = {str(key) for key in keys} & valid_keys
        changed = selected != self._selected_keys
        self._selected_keys = selected
        self.set_bsl_action.setEnabled(len(selected) == 1)
        if sync_tree:
            self._select_tree_keys()
        self._sync_legend_selection()
        large = sum(channel.numeric.size for spectrum in self.checked_spectra()
                    if spectrum.key in selected for channel in spectrum.channels) > 1_000_000
        for panel in (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()):
            if changed and ((large and self.isVisible()) or panel in self._pending_plot_updates):
                self._pending_plot_updates.setdefault(panel, None)
            else:
                panel.set_selected_keys(self._selected_keys)
        for panel in self._floating_panels():
            panel.set_selected_keys(self._selected_keys)
        if changed and (large or self.plot_render_pending):
            self._schedule_plot_paints((*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()), True)
        self._sync_map()

    def _select_tree_keys(self):
        self._syncing_selection = True
        self.tree.clearSelection()
        self.tree.setCurrentItem(None)
        first = None
        for key in self._selected_keys:
            if key in self.spectrum_items:
                continue
            group_item = self._spectrum_groups_by_key.get(key)
            if group_item is None:
                continue
            ancestors = []
            parent = group_item
            while parent is not None:
                ancestors.append(parent)
                parent = parent.parent()
            for ancestor in reversed(ancestors):
                ancestor.setExpanded(True)
            self._populate_spectrum_children(group_item)
        for key, item in self.spectrum_items.items():
            item.setSelected(key in self._selected_keys)
            if key in self._selected_keys and first is None:
                first = item
        if first is not None:
            self.tree.setCurrentItem(first, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.tree.scrollToItem(first)
        self._syncing_selection = False

    def open_wafer_map(self):
        if self.map_window is not None and not sip.isdeleted(self.map_window):
            self._sync_map()
            self.map_window.show_selection()
            return self.map_window
        self.map_window = SpectraMapWindow(pin_owner=self)
        self.map_window.selection_menu_factory = self.build_tree_menu
        self.add_edit_history_actions(self.map_window)
        self.map_window.set_edit_history_actions(self.map_window.undo_action, self.map_window.redo_action)
        self.map_window.spectra_selected.connect(self.select_spectrum_keys)
        self.map_window.check_selected_requested.connect(self.check_selected_spectra)
        self.map_window.uncheck_selected_requested.connect(self.uncheck_selected_spectra)
        self.map_window.checks_changed.connect(self.set_spectrum_checks)
        self.map_window.test_flags_changed.connect(self.set_test_flags)
        self.map_window.destroyed.connect(self._map_window_destroyed)
        self._sync_map()
        self.map_window.show_selection()
        return self.map_window

    def _map_window_destroyed(self, *_args):
        self.map_window = None
        self._map_data_signature = None

    def _sync_map(self):
        if self.map_window is None or sip.isdeleted(self.map_window):
            return
        self.map_window.update_test_flags(self.test_flags, flag_values=self.test_flag_values)
        self.map_window.update_groups(self.group_options.labels())
        self.map_window.update_highlights(self.highlighted_keys)
        signature = (
            tuple(
                (spectrum.key, id(spectrum))
                for spectrum in self.catalog.spectra
            ),
        )
        if signature == self._map_data_signature:
            self.map_window.update_checks(self._checked_keys, selected_keys=self._selected_keys)
            return
        self.map_window.set_data(
            self.catalog.spectra,
            checked_keys=self._checked_keys,
            selected_keys=self._selected_keys,
        )
        self._map_data_signature = signature

    def mousePressEvent(self, event):
        child = self.childAt(event.position().toPoint())
        while child is not None and child is not self:
            if isinstance(child, QAbstractScrollArea):
                return super().mousePressEvent(event)
            child = child.parentWidget()
        if event.button() == Qt.MouseButton.LeftButton:
            self.select_spectrum_keys(set())
        super().mousePressEvent(event)

    def closeEvent(self, event):
        if not getattr(self, "_workbook_child", False) and not self.document.confirm_close():
            event.ignore()
            return
        self._resize_paint_timer.stop()
        self._info_refresh_timer.stop()
        if self.info_window is not None and not sip.isdeleted(self.info_window):
            self.info_window.close()
        for panel in self._resizing_panels:
            if not sip.isdeleted(panel):
                panel.plot.setUpdatesEnabled(True)
        self._resizing_panels.clear()
        self._cancel_plot_paints()
        if self._exporter is not None:
            self._exporter.requestInterruption()
            self._exporter.wait()
        if self.export_dialog is not None:
            self.export_dialog.close()
        for panel in (*self.plot_panels.values(), *self.mueller_panel.mij_plots.values()):
            panel.cancel_rendering()
        if self._loader is not None:
            self._load_cancel_requested = True
            self._loader.requestInterruption()
            if not self._loader.wait(2000):
                self._loader.wait()
        if self.map_window is not None and not sip.isdeleted(self.map_window):
            self.map_window.close()
            self.map_window = None
        for window in tuple(self.floating_plot_windows.values()):
            if not sip.isdeleted(window):
                window.close()
        self.floating_plot_windows.clear()
        callback = getattr(self, "_workbook_on_close", None)
        if callable(callback):
            callback(self)
        self._workbook_selection_source = None
        self._spectra_workbook_owner = None
        self.document.closed()
        super().closeEvent(event)

