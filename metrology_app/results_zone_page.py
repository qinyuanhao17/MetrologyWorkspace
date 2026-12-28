"""Results tab: import REF + model results, pick parameters and draw zone charts."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QPoint, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QPainter, QPalette
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QDialogButtonBox,
    QSpinBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .control_help import context_help
from .archive_link import (
    ArchiveError,
    align_rows_to_reference,
    duplicate_details,
    load_reference_files,
    reference_match_columns,
)
from .results_bias import (
    ColumnPlan,
    Hierarchy,
    ParameterAnalysis,
    ZoneRules,
    all_bounds,
    analyse_parameter,
    aligned_test_flags,
    build_hierarchy,
    compact,
    identity_records,
    inner_bounds,
    numeric_column,
    results_plan,
    read_results_table,
    six_limits,
    SIMILARITY_HINTS,
)
from .structured_match import suggest_profile
from .structured_match_ui import StructuredMatchDialog

SPEC_DEFAULT = 1.0
TABLE_FILE_FILTER = (
    "Data tables (*.csv *.txt *.xlsx *.xlsm *.xls);;"
    "CSV files (*.csv);;Excel workbooks (*.xlsx *.xlsm *.xls);;All files (*)"
)
INNER_PERCENT_DEFAULT = 15.0
ALL_PERCENT_DEFAULT = 0.5
SIGMA_PERCENT_DEFAULT = 0.5
STATUS_COLUMNS = ("Parameter", "SPEC", "Zone 0", "Zone 1", "Zone 2", "Points")
STATUS_WIDTHS = (74, 64, 136, 136, 136, 64)
TABLE_COLUMNS = (
    "Parameter", "SPEC", "Mode",
    "Zone2 Down", "Zone1 Down", "Zone0 Down", "Zone0 Up", "Zone1 Up", "Zone2 Up",
)
TABLE_WIDTHS = (76, 60, 58, 72, 72, 72, 72, 72, 72)
SPEC_COLUMN = 1
MODE_COLUMN = 2
CURVE_COLOUR = "#5b9bd5"
BOUNDARY_COLOUR = "#929292"
FLAG_COLOUR = "#d9534f"
LIMIT_COLOUR = "#e04b4b"
EXPORT_SCALE = 4
EXPORT_DPI = 300


def _point_font(size: float) -> QFont:
    font = QFont()
    font.setPointSizeF(float(size))
    return font


def _fmt(value) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not np.isfinite(number):
        return "—"
    return f"{number:.4f}"


class ModelColumnDialog(QDialog):
    """Map each checked REF parameter to its corresponding Results column."""

    def __init__(self, parameters, ref_columns, model_columns, columns, parent=None):
        super().__init__(parent)
        self.setWindowTitle("REF ↔ Results Columns")
        self.resize(620, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.table = QTableWidget(len(parameters), 3)
        self.table.setHorizontalHeaderLabels(("Parameter", "REF column", "Results column"))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 130)
        self.table.setColumnWidth(1, 190)
        self.table.setColumnWidth(2, 260)
        self.ref_combos = []
        self.combos = []
        for row, name in enumerate(parameters):
            self.table.setItem(row, 0, QTableWidgetItem(str(name)))
            if getattr(parent, "_inline", False):
                ref_combo = QComboBox()
                ref_combo.addItems(columns)
                ref_combo.setCurrentText(ref_columns[row])
                self.table.setCellWidget(row, 1, ref_combo)
                self.ref_combos.append(ref_combo)
            else:
                self.table.setItem(row, 1, QTableWidgetItem(str(ref_columns[row] or "-")))
            combo = QComboBox()
            combo.addItem("")
            for column in columns:
                combo.addItem(str(column))
            current = model_columns[row] if row < len(model_columns) else ""
            if current in columns:
                combo.setCurrentText(str(current))
            self.table.setCellWidget(row, 2, combo)
            self.combos.append(combo)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        apply = QPushButton("Apply")
        apply.setObjectName("primaryButton")
        buttons.addWidget(cancel)
        buttons.addWidget(apply)
        layout.addLayout(buttons)

        cancel.clicked.connect(self.reject)
        apply.clicked.connect(self._accept)

    def _accept(self):
        selected = [combo.currentText().strip() for combo in self.combos]
        if any(not column for column in selected):
            QMessageBox.warning(self, "Results columns",
                                "Choose a Results column for every displayed parameter.")
            return
        if self.ref_combos:
            selected += [combo.currentText() for combo in self.ref_combos]
        if len(set(selected)) != len(selected):
            QMessageBox.warning(self, "Results columns",
                                "Each displayed parameter needs a different Results column.")
            return
        self.accept()

    def selection(self) -> tuple[str, ...]:
        return tuple(combo.currentText().strip() for combo in self.combos)


class PointFilterDialog(QDialog):
    """Inspect zone points and exclude individual rows from the recalculation."""

    def __init__(self, parameter: str, mode: str, analysis: ParameterAnalysis,
                 records, excluded, parent=None, *, raw_model=None):
        super().__init__(parent)
        self.setWindowTitle(f"{parameter} · {mode.title()} · remove points")
        self.resize(900, 620)
        self.parameter = str(parameter)
        self.mode = mode
        self.analysis = analysis
        self.raw_model = raw_model if raw_model is not None else analysis.model
        self.records = list(records or ())
        self._excluded = set(int(index) for index in (excluded or ()))
        self._building = False
        self.excluded_indices: set[int] = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        tools = QHBoxLayout()
        self.keep_all_button = QPushButton("Keep all")
        self.exclude_all_button = QPushButton("Exclude all")
        self.reset_button = QPushButton("Reset exclusions")
        tools.addWidget(self.keep_all_button)
        tools.addWidget(self.exclude_all_button)
        tools.addWidget(self.reset_button)
        tools.addStretch(1)
        layout.addLayout(tools)

        self.table = QTableWidget(0, 11)
        self.table.setHorizontalHeaderLabels(
            ("Keep", "Zone", "Row", "Lot", "Wafer", "Die", "REF", "Bias", "Similarity", "Results", "Used result")
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setFont(_point_font(8.5))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((52, 58, 46, 88, 84, 64, 84, 84, 92)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 1)

        self.status = QLabel("")
        self.status.setObjectName("muted")
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        apply = QPushButton("Apply and recalculate")
        apply.setObjectName("primaryButton")
        buttons.addWidget(cancel)
        buttons.addWidget(apply)
        layout.addLayout(buttons)

        cancel.clicked.connect(self.reject)
        apply.clicked.connect(self._accept)
        self.keep_all_button.clicked.connect(lambda: self._set_all(True))
        self.exclude_all_button.clicked.connect(lambda: self._set_all(False))
        self.reset_button.clicked.connect(self._reset)
        self.table.itemChanged.connect(self._on_item_changed)
        self._populate()

    def _record(self, index: int, key: str) -> str:
        if 0 <= index < len(self.records):
            return str(self.records[index].get(key, "")).strip()
        return ""

    def _populate(self) -> None:
        self._building = True
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        zones = self.analysis.range(self.mode).zones
        ref = self.analysis.ref
        bias = self.analysis.bias
        similarity = self.analysis.sindex
        spec = float(self.analysis.spec)
        red = QColor("#b3261e")
        for index in range(len(ref)):
            if not np.isfinite(ref[index]) or not np.isfinite(similarity[index]):
                continue
            zone = int(zones[index]) if index < len(zones) else -1
            if zone < 0:
                continue
            row = self.table.rowCount()
            self.table.insertRow(row)
            keep = QTableWidgetItem("")
            keep.setFlags(keep.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            keep.setCheckState(
                Qt.CheckState.Unchecked if index in self._excluded
                else Qt.CheckState.Checked
            )
            keep.setData(Qt.ItemDataRole.UserRole, index)
            keep.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 0, keep)
            self.table.setItem(row, 1, QTableWidgetItem(f"Zone {zone}"))
            self.table.setItem(row, 2, QTableWidgetItem(str(index + 1)))
            self.table.setItem(row, 3, QTableWidgetItem(self._record(index, "lot")))
            self.table.setItem(row, 4, QTableWidgetItem(self._record(index, "wafer")))
            self.table.setItem(row, 5, QTableWidgetItem(self._record(index, "die")))
            self.table.setItem(row, 6, QTableWidgetItem(f"{float(ref[index]):.6g}"))
            bias_value = float(bias[index]) if np.isfinite(bias[index]) else float("nan")
            self.table.setItem(row, 7, QTableWidgetItem(f"{bias_value:.6g}"))
            self.table.setItem(row, 8, QTableWidgetItem(f"{float(similarity[index]):.6f}"))
            self.table.setItem(row, 9, QTableWidgetItem(f"{self.raw_model[index]:.7g}"))
            self.table.setItem(row, 10, QTableWidgetItem(f"{self.analysis.model[index]:.7g}"))
            if np.isfinite(bias_value) and abs(bias_value) > spec:
                for column in range(1, 9):
                    item = self.table.item(row, column)
                    item.setForeground(QBrush(red))
        self._building = False
        self.table.setSortingEnabled(True)
        self.table.sortItems(8, Qt.SortOrder.DescendingOrder)
        self._update_count()

    def _keep_item_at(self, row: int) -> QTableWidgetItem:
        return self.table.item(row, 0)

    def _all_indices(self) -> list[int]:
        result = []
        for row in range(self.table.rowCount()):
            item = self._keep_item_at(row)
            if item is not None:
                result.append(int(item.data(Qt.ItemDataRole.UserRole)))
        return result

    def _set_all(self, checked: bool) -> None:
        self._building = True
        for row in range(self.table.rowCount()):
            item = self._keep_item_at(row)
            if item is not None:
                item.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
        self._building = False
        self._update_count()

    def _reset(self) -> None:
        self._excluded.clear()
        self._set_all(True)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if not self._building and item.column() == 0:
            self._update_count()

    def _update_count(self) -> None:
        total = self.table.rowCount()
        kept = sum(
            1 for row in range(total)
            if self._keep_item_at(row) is not None
            and self._keep_item_at(row).checkState() == Qt.CheckState.Checked
        )
        self.status.setText(f"{kept} kept / {total} points · {total - kept} excluded")

    def _accept(self) -> None:
        self.excluded_indices = set()
        for row in range(self.table.rowCount()):
            item = self._keep_item_at(row)
            if item is None:
                continue
            if item.checkState() != Qt.CheckState.Checked:
                self.excluded_indices.add(int(item.data(Qt.ItemDataRole.UserRole)))
        self.accept()


class HierarchyAxis(pg.AxisItem):
    """Wafer groups or one-based sample positions shared by all six plots."""

    AXIS_HEIGHT = 32

    def __init__(self, hierarchy: Hierarchy | None = None,
                 colour: str = "#dfe4ea", parent=None):
        super().__init__(orientation="bottom", parent=parent)
        self.hierarchy = hierarchy or Hierarchy()
        self.label_colour = colour
        self.mode = 0
        self.count = 0
        self.setHeight(self.AXIS_HEIGHT)
        self.setStyle(tickLength=0, tickTextOffset=0)
        self._font = QFont(self.font())
        self._font.setPointSizeF(9.0)

    def set_labels(self, mode, count):
        self.mode, self.count = mode, count
        self.setHeight(58 if mode == 1 else self.AXIS_HEIGHT)
        self.update()

    def sample_ticks(self, width, metrics):
        first = max(0, math.ceil(self.range[0]))
        last = min(self.count - 1, math.floor(self.range[1]))
        if last < first:
            return []
        slots = max(2, int(width / (metrics.horizontalAdvance(str(self.count)) + 18)))
        if last - first < slots:
            return range(first, last + 1)
        # Use round one-based labels and reserve room for both endpoints.
        spacing = (last - first) / (slots - 1)
        base = 10 ** math.floor(math.log10(spacing))
        step = next(base * k for k in (1, 2, 5, 10) if base * k >= spacing)
        start = math.ceil((first + 1 + spacing) / step) * step - 1
        return [first, *range(start, math.floor(last - spacing) + 1, step), last]

    def tickStrings(self, values, scale, spacing):
        return [""] * len(values)

    def paint(self, p, opt, widget):
        super().paint(p, opt, widget)
        hierarchy = self.hierarchy
        width = self.size().width()
        x_min, x_max = self.range
        if ((self.mode != 2 and not hierarchy.labelled) or width <= 4
                or not np.isfinite(x_min) or not np.isfinite(x_max)
                or x_max <= x_min):
            return

        def px(index: float) -> float:
            return (float(index) - x_min) / (x_max - x_min) * width

        p.save()
        p.setFont(self._font)
        p.setPen(pg.mkColor(self.label_colour))
        metrics = QFontMetrics(self._font)
        height = self.size().height() - 5
        if self.mode == 2:
            for index in self.sample_ticks(width, metrics):
                text = str(index + 1)
                extent = metrics.horizontalAdvance(text) + 2
                start = min(max(0, px(index) - extent / 2), width - extent)
                p.drawText(QRectF(start, 2, extent, height), Qt.AlignmentFlag.AlignCenter, text)
            p.restore()
            return
        tilted = self.mode == 1
        last_right = -4
        for group in hierarchy.wafer_groups:
            left = max(0.0, px(group.start - 0.5))
            right = min(width, px(group.stop - 0.5))
            if right <= left:
                continue
            budget = (height * math.sqrt(2) - metrics.height() - 4 if tilted
                      else min(width, max(112, right - left - 4)))
            text = metrics.elidedText(group.label, Qt.TextElideMode.ElideMiddle, max(1, int(budget)))
            length = metrics.horizontalAdvance(text) + 3
            extent = (length + metrics.height()) / math.sqrt(2) if tilted else length
            start = min(max(0, (left + right - extent) / 2), width - extent)
            if start < last_right + 4:
                continue
            p.save()
            p.translate(start + extent / 2, 3 + height / 2)
            if tilted:
                p.rotate(-45)
            p.drawText(QRectF(-length/2, -metrics.height()/2, length, metrics.height()),
                       Qt.AlignmentFlag.AlignCenter, text)
            p.restore()
            last_right = start + extent
        p.restore()

    def set_hierarchy(self, hierarchy: Hierarchy):
        self.hierarchy = hierarchy
        self.update()


PAGE_STYLE = """
QLabel { color: #1f1f1f; }
QLabel#muted { color: #6b6b70; }
QCheckBox { color: #1f1f1f; }
QListWidget { background: #ffffff; color: #1f1f1f; }
QListWidget::item { color: #1f1f1f; }
QTableWidget { background: #ffffff; color: #1f1f1f;
              alternate-background-color: #f6f7f8; gridline-color: #d8dadd; }
QHeaderView::section { background: #eceff2; color: #1f1f1f; border: none;
                       border-bottom: 1px solid #d8dadd; padding: 4px; }
QTabWidget::pane { border: 1px solid #d8dadd; background: #ffffff; }
QTabBar::tab { background: #e9ecef; color: #26262b; padding: 6px 14px; }
QTabBar::tab:selected { background: #ffffff; color: #111111; }
"""


class ResultsZonePage(QWidget):
    """Results tab: import REF + results, configure rules, draw 6 charts per parameter."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.reference = None
        self.fit_scopes = {}
        self.fit_errors = {}
        self._external_ref = None
        self._inline = False
        self._results_name = ""
        self._ref_profile = None
        self._ref_match_report = None
        self._aligned_reference = None
        self._aligned_ref_values = {}
        self.parameters: tuple[str, ...] = ()
        self.specs: dict[str, float] = {}
        self.ref_values: dict[str, np.ndarray] = {}
        self.frame = None
        self.plan: ColumnPlan | None = None
        self.analyses: dict[str, ParameterAnalysis] = {}
        self.arrays: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        self.records: list[dict] = []
        self.selected: list[str] = []
        self.hierarchy = Hierarchy()
        self.cards: dict[str, dict] = {}
        self.exclusions: dict[str, set[int]] = {}
        self.fallbacks: dict[str, tuple[int, int, int]] = {}
        self.rules = ZoneRules()
        self._param_rows: dict[str, tuple[int, int]] = {}
        self._status_rows: dict[str, int] = {}
        self._filling = False
        self._trim_name: str | None = None
        self._build_ui()
        self.setStyleSheet(PAGE_STYLE)

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(0)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        root.addWidget(self.splitter)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 4, 0)
        left_layout.setSpacing(6)

        source = QHBoxLayout()
        source.addWidget(QLabel("Results format"))
        self.source_mode = QComboBox()
        self.source_mode.addItems(["Auto detect", "Archive · paired columns", "Spectra · external REF"])
        self.source_mode.setToolTip("Changing format reinterprets the loaded Results and resets row exclusions.")
        source.addWidget(self.source_mode)
        self.source_info = QLabel("Import Results or start with a REF table.")
        self.source_info.setObjectName("muted")
        self.source_info.setWordWrap(True)
        self.source_info.setTextFormat(Qt.TextFormat.PlainText)
        source.addWidget(self.source_info, 1)
        left_layout.addLayout(source)
        first = QHBoxLayout()
        first.setSpacing(6)
        self.ref_button = QPushButton("Import REF")
        self.results_button = QPushButton("Import Results")
        self.results_button.setToolTip(
            "Archive: import once (duplicate headers = REF then model).\n"
            "Spectra: import Results and REF separately, then Match.")
        self.results_button.setObjectName("primary")
        first.addWidget(self.results_button)
        first.addWidget(self.ref_button)
        self.columns_button = QPushButton("Columns")
        self.columns_button.setToolTip(
            "Map checked REF parameters to their corresponding Results columns"
        )
        self.match_button = QPushButton("Match")
        self.match_button.setToolTip(
            "Configure Results ↔ REF identity matching and row alignment. "
            "Columns separately controls parameter/model output mapping."
        )
        first.addWidget(self.match_button)
        first.addWidget(self.columns_button)
        self.duplicate_button = QPushButton()
        self.duplicate_button.hide()
        self.duplicate_button.clicked.connect(self._show_duplicates)
        left_layout.addWidget(self.duplicate_button)
        self.match_button.setEnabled(False)
        self.columns_button.setEnabled(False)
        self.source_mode.currentIndexChanged.connect(self._change_format)
        first.addStretch(1)
        left_layout.addLayout(first)

        rules_one = QHBoxLayout()
        rules_one.setSpacing(5)
        signal = QHBoxLayout()
        signal.addWidget(QLabel("Similarity"))
        self.sindex_combo = QComboBox()
        self.sindex_combo.setMinimumWidth(140)
        self.sindex_combo.addItem("—")
        self.sindex_combo.setEnabled(False)
        self.sindex_combo.setToolTip(
            "Choose any Results column as Similarity. "
            "SINDEX/CINDEX is selected automatically when present."
        )
        self.sindex_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        signal.addWidget(self.sindex_combo, 1)
        self.mapping_hint = QLabel()
        self.mapping_hint.setWordWrap(True)
        signal.addWidget(self.mapping_hint, 1)
        left_layout.addLayout(signal)
        rules_one.addWidget(QLabel("Inner"))
        self.inner_spin = self._percent_spin(INNER_PERCENT_DEFAULT, 0.1, 49.9)
        rules_one.addWidget(self.inner_spin)
        rules_one.addWidget(QLabel("All"))
        self.all_spin = self._percent_spin(ALL_PERCENT_DEFAULT, 0.1, 49.9)
        rules_one.addWidget(self.all_spin)
        rules_one.addWidget(QLabel("Sigma"))
        self.sigma_spin = self._percent_spin(SIGMA_PERCENT_DEFAULT, 0.0, 49.9)
        rules_one.addWidget(self.sigma_spin)
        self.endpoints_check = QCheckBox("Keep A/B edges")
        self.endpoints_check.setChecked(True)
        rules_one.addWidget(self.endpoints_check)
        rules_one.addStretch(1)
        left_layout.addLayout(rules_one)

        rules_two = QHBoxLayout()
        rules_two.setSpacing(6)
        rules_two.addWidget(QLabel("Default SPEC"))
        self.spec_spin = QDoubleSpinBox()
        self.spec_spin.setDecimals(4)
        self.spec_spin.setRange(0.0, 1e9)
        self.spec_spin.setSingleStep(0.05)
        self.spec_spin.setValue(SPEC_DEFAULT)
        self.spec_spin.setFixedWidth(82)
        rules_two.addWidget(self.spec_spin)
        self.apply_spec_button = QPushButton("Apply all")
        rules_two.addWidget(self.apply_spec_button)
        self.apply_rules_button = QPushButton("Apply rules")
        rules_two.addWidget(self.apply_rules_button)
        rules_two.addStretch(1)
        left_layout.addLayout(rules_two)

        self.trim_info_label = QLabel("Sigma trim: no data")
        self.trim_info_label.setObjectName("muted")
        self.trim_info_label.setWordWrap(True)
        left_layout.addWidget(self.trim_info_label)

        third = QHBoxLayout()
        third.setSpacing(6)
        third.addWidget(QLabel("Parameters"))
        self.select_all_button = QPushButton("All")
        self.select_none_button = QPushButton("None")
        for button in (self.select_all_button, self.select_none_button):
            button.setFixedWidth(64)
        third.addWidget(self.select_all_button)
        third.addWidget(self.select_none_button)
        third.addStretch(1)
        left_layout.addLayout(third)

        self.parameter_list = QListWidget()
        self.parameter_list.setMinimumHeight(66)
        self.parameter_list.setMaximumHeight(108)
        list_font = self.parameter_list.font()
        list_font.setPointSizeF(8.5)
        self.parameter_list.setFont(list_font)
        left_layout.addWidget(self.parameter_list)

        self.status_table = QTableWidget(0, len(STATUS_COLUMNS))
        self.status_table.setHorizontalHeaderLabels(list(STATUS_COLUMNS))
        table_palette = self.status_table.palette()
        table_palette.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
        table_palette.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
        self.status_table.setPalette(table_palette)
        self.status_table.viewport().setAutoFillBackground(True)
        self.status_table.viewport().setPalette(table_palette)
        self.status_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.status_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.status_table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                          | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.status_table.setWordWrap(False)
        self.status_table.verticalHeader().setVisible(False)
        self.status_table.verticalHeader().setDefaultSectionSize(70)
        self.status_table.setFont(_point_font(9.0))
        header = self.status_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate(STATUS_WIDTHS):
            self.status_table.setColumnWidth(column, width)

        self.table = QTableWidget(0, len(TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(list(TABLE_COLUMNS))
        self.table.setAlternatingRowColors(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                   | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.table.setWordWrap(False)
        table_header = self.table.horizontalHeader()
        table_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header_font = table_header.font()
        header_font.setPointSizeF(7.5)
        table_header.setFont(header_font)
        table_header.setStretchLastSection(False)
        for column, width in enumerate(TABLE_WIDTHS):
            self.table.setColumnWidth(column, width)
        table_font = self.table.font()
        table_font.setPointSizeF(8.0)
        self.table.setFont(table_font)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)

        self.left_tabs = QTabWidget()
        status_page = QWidget()
        status_layout = QVBoxLayout(status_page)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.addWidget(self.status_table)
        bounds_page = QWidget()
        bounds_layout = QVBoxLayout(bounds_page)
        bounds_layout.setContentsMargins(0, 0, 0, 0)
        bounds_layout.addWidget(self.table)
        self.left_tabs.addTab(status_page, "Parameters")
        self.left_tabs.addTab(bounds_page, "Bounds")
        self.left_tabs.addTab(self._calibration_tab(), "Calibration")
        left_layout.addWidget(self.left_tabs, 1)

        self.status = QLabel("Archive: import Results once. Spectra: import Results and REF, then check Match.")
        self.status.setObjectName("muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.export_button = QPushButton("Export Excel…")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.export_excel)
        context_help(self.export_button, "导出全部参数，每条光谱一行。Results 左侧为光谱信息，右侧为各参数的 REF 和原始模型报值，未匹配 REF 留空。")
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        footer.addWidget(self.export_button)
        left_layout.addLayout(footer)
        self.splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(QLabel("Range"))
        self.range_combo = QComboBox()
        self.range_combo.addItems(["Inner", "All"])
        self.range_combo.setFixedWidth(90)
        bar.addWidget(self.range_combo)
        bar.addWidget(QLabel("Copy text"))
        self.export_font_combo = QComboBox()
        self.export_font_combo.addItems(["100%", "115%", "130%"])
        self.export_font_combo.setCurrentText("115%")
        self.export_font_combo.setFixedWidth(76)
        self.export_font_combo.setToolTip(
            "Export-only text scale. The chart geometry and on-screen fonts are unchanged."
        )
        bar.addWidget(self.export_font_combo)
        bar.addStretch(1)
        self.count_label = QLabel("0 samples")
        self.count_label.setObjectName("muted")
        right_layout.addLayout(bar)
        sizing = QHBoxLayout()
        sizing.addWidget(QLabel("Bias"))
        self.bias_mode = QComboBox()
        self.bias_mode.addItems(["Signed", "Absolute"])
        self.bias_mode.currentIndexChanged.connect(self._recompute)
        sizing.addWidget(self.bias_mode)
        self.point_size = QDoubleSpinBox()
        self.line_size = QDoubleSpinBox()
        for label, box, default, maximum in (("Point", self.point_size, 4, 14),
                                              ("Line", self.line_size, 1.2, 5)):
            box.setDecimals(1)
            box.setRange(0.2, maximum)
            box.setSingleStep(0.2)
            box.setValue(default)
            box.setKeyboardTracking(False)
            box.valueChanged.connect(self._draw_all_cards)
            sizing.addWidget(QLabel(label))
            sizing.addWidget(box)
        bar.addWidget(self.count_label)
        sizing.addStretch(1)
        self.axis_mode = QComboBox()
        self.axis_mode.addItems(["Wafer ID", "Wafer ID 45°", "Sample #"])
        context_help(self.axis_mode, "横轴可显示水平或倾斜的 Wafer ID，或改用从 1 开始的原始样本序号。密集时自动抽取刻度。")
        self.axis_mode.currentIndexChanged.connect(self._update_axes)
        sizing.addWidget(self.axis_mode)
        self.fit_width = QCheckBox("Fit width")
        self.fit_width.setToolTip(
            "Unchecked: expand with sample count. Checked: fit the panel. "
            "With Fit width on, per-parameter Copy uses the 4:3 slide layout.")
        self.fit_width.toggled.connect(self._update_chart_width)
        sizing.addWidget(self.fit_width)
        right_layout.addLayout(sizing)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.chart_host = QWidget()
        self.chart_layout = QVBoxLayout(self.chart_host)
        self.chart_layout.setContentsMargins(0, 6, 16, 0)
        self.chart_layout.setSpacing(10)
        self.scroll.setWidget(self.chart_host)
        self.scroll.viewport().installEventFilter(self)
        right_layout.addWidget(self.scroll, 1)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([780, 980])

        context_help(self.results_button, "导入 Results。Archive 同名列默认先 REF 后模型值；Spectra 模式需另导入 REF。")
        context_help(self.ref_button, "导入外部参考表。可先导入 Results，再用 Match 核对两张表的对应关系。")
        context_help(self.match_button, "按晶圆、批次、PAD 和 Die 等字段匹配。若候选冲突，请增加能区分记录的字段。")
        context_help(self.columns_button, "为勾选的参数指定模型报值列。Archive 模式还可以更换对应的 REF 列。")
        context_help(self.fit_width, "勾选后适应窗口，复制时使用 4:3 的 PPT 图。取消勾选后按样本数展宽，复制完整宽图。")
        context_help(self.apply_spec_button, "把上方的 SPEC 应用于全部参数，并重新计算超规点和相似度阈值。")
        context_help(self.apply_rules_button, "根据当前百分位、标准差和端点设置重新计算分区及校准结果。")
        self.ref_button.clicked.connect(self.import_reference)
        self.results_button.clicked.connect(self.import_results)
        self.columns_button.clicked.connect(self.choose_model_columns)
        self.match_button.clicked.connect(self.configure_reference_match)
        self.apply_spec_button.clicked.connect(self.apply_default_spec)
        self.apply_rules_button.clicked.connect(self.apply_rules)
        for spin in (self.inner_spin, self.all_spin, self.sigma_spin):
            spin.editingFinished.connect(self.apply_rules)
        self.endpoints_check.toggled.connect(self.apply_rules)
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.select_none_button.clicked.connect(lambda: self._set_all_checked(False))
        self.parameter_list.itemChanged.connect(self._on_parameter_checked)
        self.sindex_combo.currentTextChanged.connect(lambda *_: self._on_similarity_changed())
        self.range_combo.currentTextChanged.connect(lambda *_: self._on_range_changed())
        self.table.itemChanged.connect(self._on_table_edited)
        self.table.itemSelectionChanged.connect(self._update_trim_label)
        self.status_table.itemChanged.connect(self._on_status_edited)
        self.status_table.itemSelectionChanged.connect(self._update_trim_label)
        self.status_table.cellClicked.connect(self._on_status_cell_clicked)

    def _calibration_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 5, 0, 0)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("TestFlag"))
        self.flag_source = QComboBox()
        self.flag_source.addItems(["Auto", "Results", "REF"])
        self.test_value = QComboBox()
        self.test_value.addItems(["0", "1"])
        self.test_value.setToolTip("Archive convention: 0 = Test, 1 = Train")
        controls.addWidget(self.flag_source)
        controls.addWidget(QLabel("Test ="))
        controls.addWidget(self.test_value)
        controls.addStretch()
        layout.addLayout(controls)
        hint = QLabel("REF = Slope × Results + Intercept. Inner uses Zone 0. Fit on the selected rows, "
                      "then correct all valid rows. Test rows used for fitting are not independent validation.")
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)
        self.fit_table = QTableWidget(0, 6)
        self.fit_table.setHorizontalHeaderLabels(["Parameter", "Fit on", "N", "Slope", "Intercept", "RSQ"])
        self.fit_table.verticalHeader().hide()
        self.fit_table.verticalHeader().setDefaultSectionSize(39)
        self.fit_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.fit_table.horizontalHeaderItem(5).setToolTip("RSQ 为参与拟合样本的决定系数 R²。")
        for i, width in enumerate((100, 134, 52, 100, 100, 100)):
            self.fit_table.setColumnWidth(i, width)
        layout.addWidget(self.fit_table)
        context_help(self.flag_source, "Test 标记可来自 Results 或匹配后的 REF。Auto 遇到冲突时，请指定来源。")
        context_help(self.test_value, "选择测试集对应的 TestFlag 数值，默认 0 表示测试集。")
        self.flag_source.currentIndexChanged.connect(self._recompute)
        self.test_value.currentIndexChanged.connect(self._recompute)
        self.fit_notice = QLabel()
        self.fit_notice.setWordWrap(True)
        self.fit_notice.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.fit_notice)
        return tab

    def _set_scope(self, name, scope):
        self.fit_scopes[name] = scope
        self._recompute()

    def _sync_fits(self):
        table = self.fit_table
        table.setEnabled(bool(self.arrays))
        if tuple(table.item(i, 0).text() for i in range(table.rowCount())) != tuple(self.parameters):
            table.setRowCount(0)
            for name in self.parameters:
                row = table.rowCount()
                table.insertRow(row)
                table.setItem(row, 0, QTableWidgetItem(name))
                combo = QComboBox()
                combo.addItems(["Off", "Inner", "Test", "Inner + Test", "All"])
                context_help(combo, "Off 不校准，Inner 用 Zone 0，Test 用测试集，Inner + Test 取交集，All 用全部有效点。")
                combo.currentTextChanged.connect(lambda scope, n=name: self._set_scope(n, scope))
                table.setCellWidget(row, 1, combo)
        for row, name in enumerate(self.parameters):
            combo = table.cellWidget(row, 1)
            combo.blockSignals(True)
            combo.setCurrentText(self.fit_scopes.get(name, "Off"))
            combo.blockSignals(False)
            analysis = self.analyses.get(name)
            fit = analysis.calibration if analysis else None
            error = self.fit_errors.get(name, "")
            values = (fit.count, fit.slope, fit.intercept, fit.rsq) if fit else (None,) * 4
            for col, value in enumerate(values, 2):
                text = f"{value:.7g}" if value is not None else "—"
                if col == 5 and value is not None:
                    text = f"{value:.5f}"
                item = QTableWidgetItem("Error" if error and col == 2 else text)
                item.setToolTip(error or (str(value) if value is not None else ""))
                if col == 5 and fit and value is None:
                    item.setToolTip("拟合样本的 REF 全部相同，RSQ 无定义。")
                table.setItem(row, col, item)
        self.fit_notice.setText("  ·  ".join(f"{name}: {problem}" for name, problem in self.fit_errors.items()))
        self.fit_notice.setVisible(bool(self.fit_errors))
        count = sum(a.calibration is not None for a in self.analyses.values())
        self.left_tabs.setTabText(2, "Calibration" + (f" ({count})" if count else "")
                                  + (" !" if self.fit_errors else ""))

    def _percent_spin(self, value: float, low: float, high: float) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setDecimals(2)
        box.setRange(low, high)
        box.setSingleStep(0.5)
        box.setSuffix("%")
        box.setValue(value)
        box.setFixedWidth(70)
        return box

    # ------------------------------------------------------------- palettes

    def _plot_colours(self) -> tuple[str, str]:
        # The cards stay light in both themes; using the palette here made the
        # axis text white on a white plot under the dark application theme.
        return "#ffffff", "#1f1f1f"

    def _style_plot(self, plot: pg.PlotWidget, y_label: str = "SINDEX"):
        base_colour, text_colour = self._plot_colours()
        plot.setBackground(base_colour)
        for name in ("left", "right"):
            axis = plot.getAxis(name)
            axis.setPen(pg.mkPen(text_colour))
            axis.setTextPen(pg.mkPen(text_colour))
            axis.setWidth(None)
            axis.enableAutoSIPrefix(False)
            tick_font = QFont(axis.font())
            tick_font.setPointSizeF(9.0)
            axis.setStyle(tickFont=tick_font)
            axis.setMinimumWidth(QFontMetrics(tick_font).horizontalAdvance("−0.0000") + 10)
        plot.hideAxis("right")
        plot.showGrid(x=False, y=True, alpha=0.16)
        plot.setToolTip(y_label)
        plot.setTitle("", color=text_colour, size="7pt")
        view = plot.getPlotItem().getViewBox()
        view.setBackgroundColor(self.palette().color(QPalette.ColorRole.Base))
        plot.getPlotItem().setMenuEnabled(False)

    # ------------------------------------------------------------- rules

    def _rules_from_ui(self) -> ZoneRules:
        return ZoneRules(
            inner_fraction=self.inner_spin.value() / 100.0,
            all_fraction=self.all_spin.value() / 100.0,
            sigma_fraction=self.sigma_spin.value() / 100.0,
            keep_endpoints=self.endpoints_check.isChecked(),
        ).normalised()

    def apply_rules(self):
        if self._filling:
            return
        self.rules = self._rules_from_ui()
        self._recompute()
        self.set_status(
            f"Rules: Inner {self.inner_spin.value():g}% · "
            f"All {self.all_spin.value():g}% · "
            f"Sigma {self.sigma_spin.value():g}% · "
            f"edges {'kept' if self.rules.keep_endpoints else 'excluded'}"
        )

    # ------------------------------------------------------------- imports

    def import_reference(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import the REF used for the archive", "", TABLE_FILE_FILTER,
        )
        if paths and self.load_reference(paths):
            if self.frame is not None:
                # GUI imports always ask for confirmation, even when an
                # automatic suggestion already produced a partial profile.
                self.configure_reference_match()

    def load_reference(self, paths) -> bool:
        try:
            reference = load_reference_files(paths)
        except (ArchiveError, OSError, ValueError) as error:
            QMessageBox.critical(self, "Cannot read the REF file", str(error))
            return False
        if not reference.parameter_columns:
            QMessageBox.warning(self, "No parameter column",
                                "The REF file has no numeric parameter column.")
            return False
        self.fit_scopes.clear()
        self.fit_errors.clear()
        self._external_ref = reference
        if self._inline and self.frame is not None and self._mixed(reference, self.frame):
            self.source_mode.setCurrentIndex(2)
            return True
        if self._inline:
            self._inline = False
            self.source_mode.blockSignals(True)
            self.source_mode.setCurrentIndex(0)
            self.source_mode.blockSignals(False)
            self.frame = self.plan = None
            self._fill_similarity_choices()
            self.count_label.clear()
        self.match_button.setEnabled(True)
        self.reference = reference
        self._ref_profile = None
        self._ref_match_report = None
        self._aligned_reference = None
        self._aligned_ref_values = {}
        self.match_button.setText("Match")
        self.match_button.setToolTip("Configure Results ↔ REF identity matching and row alignment.")
        self._reset_parameters(reference.parameter_columns)
        if self.frame is not None:
            self.plan = results_plan(self.frame, self.parameters, embedded=False)
            self._auto_align_reference()
            self.count_label.setText(f"{len(self.frame)} samples · {len(self.parameters)} parameters")
            self._fill_similarity_choices()
            self._build_hierarchy()
            self._recompute()
        else:
            self._build_hierarchy()
            self.analyses = {}
            self.arrays = {}
            self._refresh_table()
            self._refresh_status_table()
            self._rebuild_cards()
            self._update_trim_label()
        status = f"REF: {len(self.parameters)} parameter(s)"
        if self.frame is not None:
            status += "; " + (self._ref_match_report.summary() if self._ref_match_report else "configure Match")
            if "" in self.plan.model_columns:
                status += "; choose missing outputs in Columns"
            if not self._select_sindex_column():
                status += "; choose Similarity"
        self._update_source_ui()
        self.set_status(status)
        return True

    def _reset_parameters(self, names):
        self.parameters = tuple(names)
        self.specs = {name: float(self.spec_spin.value()) for name in self.parameters}
        self.ref_values = {name: (self._reference_values(name) if self.reference is not None
                                  else numeric_column(self.frame, name)) for name in self.parameters}
        self.selected = list(self.parameters)
        self.exclusions = {}
        self.fallbacks = {}
        self._trim_name = next(iter(self.parameters), None)
        self._fill_parameter_list()

    def _reference_values(self, name: str) -> np.ndarray:
        values = []
        for row in self.reference.rows if self.reference else ():
            text = str(row.get(name, "")).strip().replace(",", ".")
            try:
                values.append(float(text))
            except ValueError:
                values.append(np.nan)
        return np.asarray(values, dtype=float)

    def export_excel(self):
        from .spm_export import export_spm
        from .workspace_document import document_io

        if self.frame is None or not self.parameters or self.plan is None:
            self.set_status("请先导入 Results 并配置参数。")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export SPM Excel", f"{Path(self._results_name).stem}_SPM.xlsx",
            "Excel workbook (*.xlsx)")
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != ".xlsx":
            path = Path(filename + ".xlsx")
            if path.exists():
                self.set_status(f"{path.name} 已存在，请选择其他文件名。")
                return
        sources = self.reference.sources if self.reference else ()
        results_path = self.frame.attrs.get("results_path")
        if any(path.resolve() == Path(src).resolve() for src in (*sources, results_path) if src):
            self.set_status("不能覆盖输入文件，请选择新的文件名。")
            return
        settings = [
            ("Results File", self._results_name),
            ("REF", ", ".join(Path(s).name for s in sources) if sources else "Inline"),
            ("Match", self._ref_profile.label() if self._ref_profile else None),
            ("Duplicate Policy", self._ref_match_report.duplicate_policy if self._ref_match_report else None),
            ("Bias", self.bias_mode.currentText()), ("TestFlag Source", self.flag_source.currentText()),
            ("Test Value", self.test_value.currentText()), ("Inner Fraction", self.rules.inner_fraction),
            ("All Fraction", self.rules.all_fraction), ("Sigma Fraction", self.rules.sigma_fraction),
            ("Keep Endpoints", self.rules.keep_endpoints),
        ]
        data = dict(frame=self.frame, plan=self.plan, records=self.records, reference=self.reference,
                    aligned=self._aligned_ref_values, report=self._ref_match_report,
                    analyses=self.analyses, similarity=self._select_sindex_column(),
                    exclusions=self.exclusions, scopes=self.fit_scopes, errors=self.fit_errors,
                    specs=self.specs, fallbacks=self.fallbacks, settings=settings)
        try:
            document_io(self, lambda: export_spm(path, **data), "Exporting SPM Excel…")
        except Exception as error:
            self.set_status(f"Excel 导出失败：{error}")
            return
        self.set_status(f"已导出 {path.name} · {len(self.frame)} 条光谱 · {len(self.parameters)} 个参数")

    def import_results(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import the model results", "", TABLE_FILE_FILTER,
        )
        if not path:
            return
        try:
            frame = read_results_table(path)
        except Exception as error:  # noqa: BLE001 - pandas raises several types
            QMessageBox.critical(self, "Cannot read the results", f"{path}\n{error}")
            return
        frame.attrs["results_path"] = str(Path(path).resolve())
        self.load_results(frame, Path(path).name, ask_columns=True)

    @staticmethod
    def _mixed(reference, frame):
        pairs = frame.attrs.get("embedded_pairs", {})
        if not pairs or reference is None:
            return False
        names = {compact(name) for name in reference.parameter_columns}
        return bool(names.intersection(map(compact, pairs)) and
                    names.difference(map(compact, pairs)))

    def _change_format(self):
        if self.frame is not None:
            self.load_results(self.frame, self._results_name)
        else:
            self._update_source_ui()

    def _show_duplicates(self):
        from PyQt6.QtWidgets import QPlainTextEdit
        report = self._ref_match_report
        if not report or not self.reference:
            return
        details = duplicate_details(self.reference, report.rejected_duplicates,
                                    self.reference.parameter_columns,
                                    strict=report.duplicate_policy == "error")
        dialog = QDialog(self)
        dialog.setWindowTitle("一对多匹配详情")
        layout = QVBoxLayout(dialog)
        view = QPlainTextEdit(dialog)
        view.setReadOnly(True)
        view.setPlainText(details)
        layout.addWidget(view)
        dialog.resize(760, 480)
        dialog.exec()
        dialog.deleteLater()

    def _update_source_ui(self):
        loaded = self.frame is not None
        report = self._ref_match_report
        rejected = len(report.rejected_duplicates) if report else 0
        self.duplicate_button.setVisible(bool(rejected))
        self.duplicate_button.setText(f"{rejected} 条一对多未匹配 · 查看原因及解决办法")
        self.match_button.setVisible(not self._inline)
        self.match_button.setEnabled(loaded and self.reference is not None)
        self.columns_button.setEnabled(loaded and bool(self.parameters))
        self.export_button.setEnabled(loaded and bool(self.parameters))
        if self._inline:
            info = "Archive · first = REF, second = model"
        elif self.reference is not None:
            info = f"External REF · {len(self.reference.rows)} rows"
        else:
            info = "Import REF to match samples." if loaded else "Import Results to begin."
        if self.reference is not None and self.reference.sources:
            info += " · " + Path(self.reference.sources[0]).name
        self.source_info.setText(info)
        sources = self.reference.sources if self.reference is not None else ()
        self.source_info.setToolTip("\n".join((self._results_name, *map(str, sources))))
        self.ref_button.setText("Replace REF…" if self.reference is not None else "Import REF…")
        missing = [n for n, c in zip(self.parameters, self.plan.model_columns) if not c] if self.plan else []
        self.mapping_hint.setText(f"Choose {len(missing)} output(s) in Columns" if missing else
                                  "Higher scores indicate better fits.")
        self.mapping_hint.setToolTip(", ".join(missing))
        self.columns_button.setText(f"Columns ({len(missing)} missing)" if missing else "Columns")

    def load_results(self, frame, label: str = "results", *, ask_columns: bool = False):
        mode = self.source_mode.currentIndex()
        pairs = frame.attrs.get("embedded_pairs", {})
        if mode == 1 and not pairs:
            self.source_mode.blockSignals(True)
            self.source_mode.setCurrentIndex(2 if self.frame is not None and not self._inline else 0)
            self.source_mode.blockSignals(False)
            self.set_status("No paired parameters found. Choose Auto detect or Spectra and import Results.")
            return
        new_file = self.frame is not frame
        # Never carry a hidden external table into another Results file.
        if self._inline and new_file:
            self._external_ref = None
        embedded = mode == 1 or (mode == 0 and bool(pairs) and not self._mixed(self._external_ref, frame))
        source_changed = self._inline != embedded
        if source_changed or new_file:
            self.fit_scopes.clear()
            self.fallbacks.clear()
        self._inline = embedded
        self._results_name = label
        self.frame = frame
        self._aligned_reference = None
        self._aligned_ref_values = {}
        self._ref_profile = self._ref_match_report = None
        self.match_button.setText("Inline REF" if embedded else "Match")
        self.match_button.setToolTip("First occurrence = REF, second = model" if embedded
                                     else "Match Results to external REF")
        self.reference = None if embedded else self._external_ref
        self.plan = results_plan(frame, self.reference.parameter_columns if self.reference else (),
                                 embedded=embedded)
        if not source_changed and self.reference is not None and self.parameters == self.plan.parameters:
            self.exclusions = {}
        else:
            self._reset_parameters(self.plan.parameters)
        self._auto_align_reference()
        self._fill_similarity_choices(new_file=new_file)
        self._build_hierarchy()
        self._recompute()
        self.count_label.setText(f"{len(frame)} samples · {len(self.parameters)} parameters")
        message = f"{label}: {len(frame)} rows, {len(frame.columns)} columns"
        if embedded:
            message += "; switch to Spectra for external REF or unpaired outputs"
        elif self.reference is None:
            message += "; import REF next, then use Match"
        elif not self._ref_match_report:
            message += "; configure Match before analysing"
        if not self._select_sindex_column():
            message += "; choose Similarity"
        if "" in self.plan.model_columns:
            message += "; choose missing outputs in Columns"
        self._update_source_ui()
        self.set_status(message)
        if ask_columns and self.reference is not None:
            if not self._ref_match_report or self._ref_match_report.unmatched:
                self.configure_reference_match()
            if "" in self.plan.model_columns:
                self.choose_model_columns()

    def configure_reference_match(self):
        """Edit arbitrary Results ↔ REF mappings without changing model columns."""
        if self.reference is None:
            self.set_status("Import a REF table before configuring Match.")
            return
        if self.frame is None:
            self.set_status("Import Results before configuring Results ↔ REF Match.")
            return
        left_columns = [str(column) for column in self.frame.columns]
        right_columns = reference_match_columns(self.reference)
        dialog = StructuredMatchDialog(
            left_columns,
            right_columns,
            left_title="Results",
            right_title="REF",
            profile=self._ref_profile or suggest_profile(left_columns, right_columns),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._apply_reference_profile(dialog.profile())
            self.set_status(self._ref_match_report.summary()
                            + ". Click Match to edit or save/load the profile.")
        except (ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Cannot apply REF Match", str(error))

    def _auto_align_reference(self) -> bool:
        if self.reference is None or self.frame is None:
            return False
        left_columns = [str(column) for column in self.frame.columns]
        profile = suggest_profile(left_columns, reference_match_columns(self.reference))
        if len(profile.mappings) < 2:
            # A single suggested key (for example Wafer only) is too weak to
            # apply silently; let the user confirm a composite key in Match.
            return False
        try:
            self._apply_reference_profile(profile, recompute=False)
        except (ValueError, RuntimeError):
            self._ref_profile = None
            self._ref_match_report = None
            self._aligned_reference = None
            self._aligned_ref_values = {}
            return False
        return True

    def _apply_reference_profile(self, profile, *, recompute=True):
        left_rows = self.frame.to_dict("records")
        report, aligned = align_rows_to_reference(left_rows, self.reference, profile)
        mapped_ref_columns = {str(mapping.right_column) for mapping in profile.mappings}
        remaining = tuple(name for name in self.parameters if name not in mapped_ref_columns)
        if remaining != self.parameters:
            # Numeric identity headers (Die No, custom sequence, etc.) are not
            # model parameters once the user explicitly uses them as Match keys.
            self.parameters = remaining
            self.specs = {name: self.specs.get(name, SPEC_DEFAULT) for name in remaining}
            self.ref_values = {name: self._reference_values(name) for name in remaining}
            self.selected = [name for name in self.selected if name in remaining]
            self.exclusions = {name: values for name, values in self.exclusions.items()
                               if name in remaining}
            self.fallbacks = {name: value for name, value in self.fallbacks.items()
                              if name in remaining}
            self._trim_name = remaining[0] if remaining else None
            self._fill_parameter_list()
        if self.plan.parameters != self.parameters:
            self.plan = results_plan(self.frame, self.parameters, embedded=False)
        self._ref_profile = profile.normalised()
        self._ref_match_report = report
        self._aligned_reference = aligned
        self._aligned_ref_values = {
            name: self._numeric_aligned_values(name) for name in self.parameters
        }
        self.match_button.setText(f"Match {report.matched}/{len(left_rows)}")
        details = [report.summary(), profile.label(),
                   f"Duplicate policy: {report.duplicate_policy}"]
        details.extend(f"Results row {index + 2}: {reason}"
                       for index, reason in enumerate(report.reasons) if reason)
        self.match_button.setToolTip("\n".join(details[:30]))
        self._build_hierarchy()
        self._update_source_ui()
        if recompute:
            self._recompute()

    def _numeric_aligned_values(self, name: str) -> np.ndarray:
        values = []
        for row in self._aligned_reference or ():
            text = str(row.get(name, "") if row else "").strip().replace(",", ".")
            try:
                values.append(float(text))
            except ValueError:
                values.append(np.nan)
        return np.asarray(values, dtype=float)

    def _build_hierarchy(self):
        records = None
        if self.frame is not None:
            records = identity_records(self.frame)
        if (records is None and self.reference is not None
                and self.frame is None):
            records = [dict(row) for row in self.reference.rows]
        if records is not None and self._aligned_reference is not None:
            for record, reference in zip(records, self._aligned_reference):
                if reference is None:
                    continue
                for key in ("lot", "wafer", "die"):
                    if not str(record.get(key, "") or "").strip():
                        record[key] = str(reference.get(key, "") or "")
        self.records = list(records or ())
        size = len(self.frame) if self.frame is not None else len(self.records)
        self.hierarchy = build_hierarchy(self.records, size)
        for card in self.cards.values():
            for axis in card.get("axes", ()):
                axis.set_hierarchy(self.hierarchy)

    def _fill_similarity_choices(self, *, new_file=False):
        # Similarity is a user-selectable role, not a hard-coded header type.
        # Offer every Results header, including custom/model/REF columns.
        previous = self.sindex_combo.currentText().strip()
        candidates = ([str(column) for column in self.frame.columns]
                      if self.frame is not None else [])
        preferred = None
        for hint in SIMILARITY_HINTS:
            preferred = next(
                (name for name in candidates if compact(name) == hint), None
            )
            if preferred:
                break
        if preferred is None:
            for hint in SIMILARITY_HINTS:
                preferred = next(
                    (name for name in candidates if hint in compact(name)), None
                )
                if preferred:
                    break
        selected = previous if not new_file and previous in candidates else preferred
        self.sindex_combo.blockSignals(True)
        self.sindex_combo.clear()
        self.sindex_combo.addItem("—")
        for name in candidates:
            self.sindex_combo.addItem(name)
        self.sindex_combo.setCurrentText(selected or "—")
        self.sindex_combo.setEnabled(bool(candidates))
        self.sindex_combo.blockSignals(False)

    def choose_model_columns(self) -> None:
        if self.frame is None or self.plan is None:
            return
        checked = set(self.selected)
        visible = [
            index for index, name in enumerate(self.plan.parameters)
            if name in checked
        ]
        if not visible:
            self.set_status("Select at least one REF parameter before opening Columns.")
            return
        parameters = tuple(self.plan.parameters[index] for index in visible)
        ref_columns = tuple(self.plan.ref_columns[index] for index in visible)
        model_columns = tuple(self.plan.model_columns[index] for index in visible)
        columns = [str(column) for column in self.frame.columns]
        dialog = ModelColumnDialog(
            parameters, ref_columns, model_columns, columns, self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected = dialog.selection()
        # Apply only the displayed rows.  Unchecked parameters keep their
        # existing mappings and reappear unchanged when checked again.
        refs = list(self.plan.ref_columns)
        if self._inline:
            for index, combo in zip(visible, dialog.ref_combos):
                refs[index] = combo.currentText()
                self.ref_values[self.parameters[index]] = numeric_column(self.frame, refs[index])
        updated = list(self.plan.model_columns)
        for index, column in zip(visible, selected):
            updated[index] = column
        self.plan = ColumnPlan(
            parameters=self.plan.parameters,
            ref_columns=tuple(refs),
            model_columns=tuple(updated),
            similarity_columns=self.plan.similarity_columns,
            extras=tuple(column for column in self.plan.extras if column not in selected),
            matched_by_name=self.plan.matched_by_name,
        )
        self._update_source_ui()
        self._recompute()
        self.set_status("Results columns: " + ", ".join(
            f'{name}="{column}"' for name, column in zip(parameters, selected)
        ))

    def _select_sindex_column(self) -> str | None:
        text = self.sindex_combo.currentText().strip()
        if not text or text == "—" or self.frame is None or text not in self.frame.columns:
            return None
        return text

    # -------------------------------------------------------------- compute

    def _recompute(self):
        self.fit_errors.clear()
        if self.frame is None or self.plan is None:
            self.analyses = {}
            self.arrays = {}
            self._refresh_table()
            self._refresh_status_table()
            self._rebuild_cards()
            self._update_trim_label()
            return
        similarity = self._select_sindex_column()
        sindex = (numeric_column(self.frame, similarity) if similarity
                  else np.full(len(self.frame), np.nan))
        self.arrays = {}
        self.analyses = {}
        for index, name in enumerate(self.parameters):
            if not similarity:
                break
            ref_column = (self.plan.ref_columns[index]
                          if index < len(self.plan.ref_columns) else None)
            model_column = (self.plan.model_columns[index]
                            if index < len(self.plan.model_columns) else None)
            if name in self._aligned_ref_values:
                ref = self._aligned_ref_values[name]
            elif ref_column is not None and self.reference is None:
                ref = numeric_column(self.frame, ref_column)
            else:
                # An unconfigured external REF must never be aligned by row number.
                ref = np.full(len(self.frame), np.nan)
            model = numeric_column(self.frame, model_column)
            self.arrays[name] = (
                np.asarray(ref, dtype=float),
                np.asarray(model, dtype=float),
                np.asarray(sindex, dtype=float),
            )
            self._analyse_one(name)
        self._refresh_table()
        self._refresh_status_table()
        self._rebuild_cards()
        self._update_trim_label()
        if not similarity:
            self.set_status(
                "Select a Results column for Similarity; "
                "SINDEX/CINDEX is detected automatically."
            )

    def _analyse_one(self, name: str):
        raw = self.arrays.get(name)
        if raw is None:
            return
        ref, model, sindex = self._masked_arrays(name)
        scope = self.fit_scopes.get(name, "Off")
        try:
            flags = None
            if "Test" in scope:
                flags = aligned_test_flags(self.frame, self.reference, self._ref_match_report,
                                           self.flag_source.currentText())
            self.analyses[name] = analyse_parameter(
                name, ref, model, sindex, spec=self.specs.get(name, SPEC_DEFAULT),
                rules=self.rules, fallback=self.fallbacks.get(name, 0),
                absolute=self.bias_mode.currentIndex() == 1, calibration=scope,
                flags=flags, test_value=int(self.test_value.currentText()))
        except ValueError as error:
            self.analyses.pop(name, None)
            self.fit_errors[name] = str(error)

    def _masked_arrays(self, name: str):
        raw = self.arrays.get(name)
        if raw is None:
            return None
        ref, model, sindex = (np.array(values, dtype=float, copy=True) for values in raw)
        excluded = self.exclusions.get(name, set())
        for index in excluded:
            if 0 <= int(index) < ref.size:
                ref[index] = np.nan
                model[index] = np.nan
                sindex[index] = np.nan
        return ref, model, sindex

    def _padded_reference(self, name: str) -> np.ndarray:
        values = self.ref_values.get(name, np.empty(0))
        size = len(self.frame) if self.frame is not None else 0
        if values.size == size:
            return values
        out = np.full(size, np.nan)
        usable = min(size, values.size)
        out[:usable] = values[:usable]
        return out

    # ---------------------------------------------------------------- table

    def _bounds_for(self, name: str):
        analysis = self.analyses.get(name)
        if analysis is not None:
            return analysis.inner.bounds, analysis.all.bounds
        values = self.ref_values.get(name)
        if values is None or not np.isfinite(values).any():
            return None, None
        return (
            inner_bounds(values, self.rules.inner_fraction,
                         self.rules.sigma_fraction, self.rules.keep_endpoints),
            all_bounds(values, self.rules.all_fraction,
                       self.rules.sigma_fraction, self.rules.keep_endpoints),
        )

    def _refresh_table(self):
        self._filling = True
        self.table.clearSpans()
        names = list(self.selected)
        self._param_rows = {}
        self.table.setRowCount(len(names) * 2)
        for index, name in enumerate(names):
            inner_row, all_row = index * 2, index * 2 + 1
            self._param_rows[name] = (inner_row, all_row)
            inner, everything = self._bounds_for(name)
            cells = {}
            if inner is not None:
                cells[inner_row] = six_limits(inner)
            if everything is not None:
                cells[all_row] = six_limits(everything)
            parameter_item = QTableWidgetItem(name)
            parameter_item.setToolTip(self._mapping_text(name) + "\n\n" + self._trim_text(name))
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            parameter_item.setFlags(flags)
            text_colour = self.palette().color(QPalette.ColorRole.Text)
            parameter_item.setForeground(QBrush(text_colour))
            self.table.setItem(inner_row, 0, parameter_item)
            self.table.setSpan(inner_row, 0, 2, 1)
            spec_item = QTableWidgetItem(_fmt(self.specs.get(name, SPEC_DEFAULT)))
            spec_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                               | Qt.ItemFlag.ItemIsEditable)
            spec_item.setForeground(QBrush(self.palette().color(QPalette.ColorRole.Text)))
            self.table.setItem(inner_row, SPEC_COLUMN, spec_item)
            self.table.setSpan(inner_row, SPEC_COLUMN, 2, 1)
            for row, mode in ((inner_row, "Inner"), (all_row, "All")):
                mode_item = QTableWidgetItem(mode)
                mode_item.setFlags(flags)
                mode_item.setForeground(QBrush(text_colour))
                self.table.setItem(row, MODE_COLUMN, mode_item)
                limits = cells.get(row)
                for offset in range(6):
                    text = _fmt(limits[offset]) if limits is not None else "—"
                    item = QTableWidgetItem(text)
                    item.setFlags(flags)
                    item.setToolTip(text)
                    item.setForeground(QBrush(text_colour))
                    self.table.setItem(row, 3 + offset, item)
        self._filling = False
        self._fit_table_columns()

    def _refresh_status_table(self):
        self._sync_fits()
        self._filling = True
        names = list(self.selected)
        self._status_rows = {}
        self.status_table.setRowCount(len(names))
        mode = self._mode()
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        for row, name in enumerate(names):
            self._status_rows[name] = row
            analysis = self.analyses.get(name)
            item = QTableWidgetItem(name)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            item.setToolTip(self._mapping_text(name) + "\n\n" + self._trim_text(name))
            self.status_table.setItem(row, 0, item)
            spec_item = QTableWidgetItem(_fmt(self.specs.get(name, SPEC_DEFAULT)))
            spec_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                               | Qt.ItemFlag.ItemIsEditable)
            spec_item.setToolTip("Per-parameter bias SPEC. Double-click to edit.")
            self.status_table.setItem(row, 1, spec_item)
            stats = analysis.range(mode).stats if analysis is not None else ()
            for zone in range(3):
                stat = stats[zone] if zone < len(stats) else None
                text = self._zone_cell_text(stat)
                cell = QTableWidgetItem(text)
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                cell.setToolTip(self._zone_tooltip(name, zone, stat, mode))
                cell.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if stat is not None and stat.count:
                    if stat.blocked_ratio >= 0.10:
                        cell.setBackground(QBrush(QColor("#5a2222") if dark else QColor("#f8d7da")))
                    elif stat.blocked:
                        cell.setBackground(QBrush(QColor("#54461f") if dark else QColor("#fff3cd")))
                self.status_table.setItem(row, 2 + zone, cell)
            points = QTableWidgetItem("Points")
            points.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            points.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            points.setForeground(QBrush(QColor("#2f6f9f")))
            points.setToolTip("Click to open the point list and exclude individual spectra.")
            self.status_table.setItem(row, 5, points)
        self._filling = False
        metrics = self.status_table.fontMetrics()
        for column, width in enumerate(STATUS_WIDTHS):
            if 2 <= column <= 4:
                width = max(width, metrics.horizontalAdvance("Blocked 9999 (100%)") + 26)
            self.status_table.setColumnWidth(column, width)

    def _zone_cell_text(self, stat) -> str:
        if stat is None:
            return "—"
        limit = "—" if stat.threshold is None else f"{stat.threshold:.4f}"
        return (
            f"{limit}\n"
            f"Fail {stat.flagged}/{stat.count}\nBlocked {stat.blocked} "
            f"({stat.blocked_ratio:.0%})"
        )

    def _zone_tooltip(self, name: str, zone: int, stat, mode: str) -> str:
        if stat is None:
            return f"{name} · Zone {zone}: no analysis"
        limit = "no limit" if stat.threshold is None else f"{stat.threshold:.6f}"
        return (
            f"{name} · {mode.title()} · Zone {zone}\n"
            f"points: {stat.count}\n"
            f"bias fail (|bias| > SPEC): {stat.flagged} ({stat.flagged_ratio:.1%})\n"
            f"similarity limit: {limit}\n"
            f"similarity below limit: {stat.blocked} ({stat.blocked_ratio:.1%})"
        )

    def showEvent(self, event):  # noqa: N802 - Qt naming
        super().showEvent(event)
        self._fit_table_columns()

    def _fit_table_columns(self) -> None:
        header = self.table.horizontalHeader()
        metrics = QFontMetrics(header.font())
        for column, minimum in enumerate(TABLE_WIDTHS):
            item = self.table.horizontalHeaderItem(column)
            label = item.text() if item is not None else ""
            width = max(minimum, metrics.horizontalAdvance(label) + 22)
            self.table.setColumnWidth(column, width)

    def _mapping_text(self, name: str) -> str:
        if self.plan is None:
            return name
        try:
            index = self.plan.parameters.index(name)
        except ValueError:
            return name
        ref_column = (self.plan.ref_columns[index]
                      if index < len(self.plan.ref_columns) else None)
        model_column = (self.plan.model_columns[index]
                        if index < len(self.plan.model_columns) else None)
        return f'{name}: "{ref_column or "—"}" → "{model_column or "—"}"'

    def _on_table_edited(self, item: QTableWidgetItem):
        if self._filling or item.column() != SPEC_COLUMN:
            return
        row = item.row()
        name = next((key for key, rows in self._param_rows.items() if row in rows), None)
        if name is not None:
            self._apply_spec_edit(name, item.text())

    def _on_status_cell_clicked(self, row: int, column: int):
        if column != 5:
            return
        name = self._status_rows.get(row)
        if name:
            self.open_point_filter(name)

    def _on_status_edited(self, item: QTableWidgetItem):
        if self._filling or item.column() != 1:
            return
        name = next((key for key, row in self._status_rows.items() if row == item.row()), None)
        if name is not None:
            self._apply_spec_edit(name, item.text())

    def _apply_spec_edit(self, name: str, text: str):
        try:
            value = float(text)
        except (TypeError, ValueError):
            value = None
        if value is None or value < 0:
            self._recompute()
            return
        self.specs[name] = value
        self._recompute()
        self.set_status(f"{name}: SPEC {value:.4g}")

    def apply_default_spec(self):
        if not self.parameters:
            return
        value = float(self.spec_spin.value())
        for name in self.parameters:
            self.specs[name] = value
        self._recompute()

    # --------------------------------------------------------------- params

    def _fill_parameter_list(self):
        self.parameter_list.blockSignals(True)
        self.parameter_list.clear()
        for name in self.parameters:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in self.selected
                              else Qt.CheckState.Unchecked)
            self.parameter_list.addItem(item)
        self.parameter_list.blockSignals(False)

    def _set_all_checked(self, checked: bool):
        self.parameter_list.blockSignals(True)
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for index in range(self.parameter_list.count()):
            self.parameter_list.item(index).setCheckState(state)
        self.parameter_list.blockSignals(False)
        self._on_parameter_checked()

    def _on_parameter_checked(self, *args):
        checked = {
            self.parameter_list.item(index).text()
            for index in range(self.parameter_list.count())
            if self.parameter_list.item(index).checkState() == Qt.CheckState.Checked
        }
        self.selected = [name for name in self.parameters if name in checked]
        self._trim_name = self.selected[0] if self.selected else None
        self._refresh_table()
        self._refresh_status_table()
        self._rebuild_cards()
        self._update_trim_label()

    def _on_similarity_changed(self):
        if self.frame is not None:
            self._recompute()
            similarity = self._select_sindex_column()
            if similarity:
                self.set_status(f"Similarity: {similarity}")

    def _on_range_changed(self):
        self._refresh_status_table()
        self._draw_all_cards()
        self._update_trim_label()

    def _mode(self) -> str:
        return "all" if self.range_combo.currentText().lower() == "all" else "inner"

    # --------------------------------------------------------------- trim text

    def _trim_text(self, name: str) -> str:
        analysis = self.analyses.get(name)
        if analysis is None:
            return f"{name}: sigma trim has no data"
        bounds = analysis.inner.bounds
        fraction = self.rules.sigma_fraction
        total = bounds.sigma_count + bounds.removed_count
        if total <= 0:
            return f"{name}: sigma trim has no finite points"
        head = f"{fraction * 100:.2f}% - {(1.0 - fraction) * 100:.2f}%"
        if not bounds.removed_count:
            return f"{name}: sigma {head} keeps all {total} point(s)"
        parts = []
        if bounds.removed_below_mean:
            parts.append(
                f"{bounds.removed_below_mean} below mean, "
                f"{bounds.removed_below_near:.4g}-{bounds.removed_below_far:.4g} away"
            )
        if bounds.removed_above_mean:
            parts.append(
                f"{bounds.removed_above_mean} above mean, "
                f"{bounds.removed_above_near:.4g}-{bounds.removed_above_far:.4g} away"
            )
        return (
            f"{name}: sigma {head} drops {bounds.removed_count} of {total} point(s); "
            + "; ".join(parts)
        )

    def _update_trim_label(self):
        name = self._selected_trim_name()
        if self.analyses and name in self.analyses:
            self.trim_info_label.setText(self._trim_text(name))
            self.trim_info_label.setToolTip(self._trim_text(name))
            return
        selected = list(self.selected)
        if not selected:
            self.trim_info_label.setText("Sigma trim: no data")
            return
        text = "; ".join(self._trim_text(name) for name in selected[:3])
        if len(selected) > 3:
            text += f"; +{len(selected) - 3} more"
        self.trim_info_label.setText(text)
        self.trim_info_label.setToolTip("\n".join(self._trim_text(name) for name in selected))

    def _selected_trim_name(self):
        row = self.status_table.currentRow()
        name = next((key for key, value in self._status_rows.items() if value == row), None)
        if name:
            return name
        row = self.table.currentRow()
        name = next((key for key, rows in self._param_rows.items() if row in rows), None)
        return name or self._trim_name

    # --------------------------------------------------------------- charts

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.Resize and watched is self.scroll.viewport()
                and self.cards):
            self._size_cards()
        return super().eventFilter(watched, event)

    def _size_cards(self):
        # Do not let a single PlotWidget's preferred height stretch all three rows.
        available = self.scroll.viewport().width() - self.chart_layout.contentsMargins().right()
        height = max(520, min(900, round(available * .75)))
        for entry in self.cards.values():
            entry["widget"].setFixedHeight(height)

    def _update_chart_width(self):
        # Each zone retains the original row positions, even for excluded points.
        # Sublinear growth keeps large exports manageable. Leave room for two
        # plots side by side at 4x within Qt's 32767-pixel paint coordinates.
        rows = len(self.frame) if self.frame is not None else 0
        width = 320 if self.fit_width.isChecked() else min(3800, max(320, round(80 + 52 * math.sqrt(rows))))
        self._size_cards()
        for card in self.cards.values():
            for plot in card["plots"]:
                plot.setMinimumWidth(width)
            card["widget"].layout().activate()
        self.chart_layout.invalidate()
        self.chart_host.setMinimumWidth(self.chart_layout.minimumSize().width())
        self.chart_layout.activate()

    def _rebuild_cards(self):
        while self.chart_layout.count():
            item = self.chart_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.cards = {}
        for name in self.selected:
            entry = self._make_card(name)
            self.cards[name] = entry
            self.chart_layout.addWidget(entry["widget"])
            entry["widget"].show()
        self.chart_layout.addStretch(1)
        self._update_chart_width()
        self._draw_all_cards()

    def _make_card(self, name, *, ppt=False):
        _, text_colour = self._plot_colours()
        card = QWidget()
        card_layout = QVBoxLayout(card)
        if ppt:
            card_layout.setContentsMargins(14, 10, 14, 12)
        else:
            card_layout.setContentsMargins(0, 0, 10, 0)
        card_layout.setSpacing(3)
        header = QHBoxLayout()
        header.setSpacing(4)
        title = QLabel()
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        caption = f"{name}  ·  Similarity: {self.sindex_combo.currentText()}"
        analysis = self.analyses.get(name)
        if analysis and analysis.calibration:
            fit = analysis.calibration
            rsq = "—" if fit.rsq is None else f"{fit.rsq:.5f}"
            caption += (f"  ·  {fit.scope} (n={fit.count})  y = {fit.slope:.6g}x "
                        f"{fit.intercept:+.6g}  ·  RSQ {rsq}")
        if name in self.fit_errors:
            caption += "  ·  Calibration error: " + self.fit_errors[name]
        title.setText(name if ppt else caption)
        title_font = title.font()
        title_font.setPointSizeF(11.0 if ppt else 9.0)
        title_font.setBold(True)
        title.setFont(title_font)
        header.addWidget(title, 1 if ppt else 0)
        spec_label = QLabel(f"SPEC {self.specs.get(name, SPEC_DEFAULT):.4g}")
        spec_label.setObjectName("muted")
        header.addWidget(spec_label)
        spec_label.setVisible(not ppt)
        fallback_button = QPushButton(self._fallback_label(name))
        fallback_button.setMinimumWidth(92)
        fallback_button.setToolTip(
            "Per zone, retreat the N highest-similarity out-of-SPEC points from "
            "the threshold calculation. Retreated points stay visible as red diamonds."
        )
        context_help(fallback_button, "按 Zone 0、1、2 分别设置回退数。各区相似度最高的 N 个超规点以红菱形保留，不参与阈值计算和卡控计数。")
        fallback_button.clicked.connect(
            lambda _=False, key=name: self.open_fallback(key)
        )
        header.addWidget(fallback_button)
        points_button = QPushButton("Points")
        context_help(points_button, "查看 REF、模型报值和修正值。取消勾选后应用，可排除该点并重新计算。")
        points_button.setMinimumWidth(64)
        points_button.clicked.connect(lambda _=False, key=name: self.open_point_filter(key))
        header.addWidget(points_button)
        copy_button = QPushButton("Copy")
        context_help(copy_button, "只复制当前参数的六张图。勾选 Fit width 后复制为 4:3，可直接粘贴到 PPT。")
        copy_button.setMinimumWidth(64)
        copy_button.clicked.connect(lambda _=False, key=name: self.copy_png(key))
        header.addWidget(copy_button)
        copy_button.setEnabled(analysis is not None)
        copy_button.setToolTip("Copy this parameter. Fit width uses a 4:3 grid for widescreen slides.")
        if not ppt:
            header.addStretch(1)
        card_layout.addLayout(header)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14 if ppt else 4)
        grid.setVerticalSpacing(10 if ppt else 4)
        plots, axes, bias_plots, sim_plots = [], [], [], []
        for zone in range(3):
            for column, kind in enumerate(("bias", "sim")):
                axis = HierarchyAxis(self.hierarchy, colour=text_colour)
                plot = pg.PlotWidget(axisItems={"bottom": axis})
                plot.setMinimumHeight(145)
                y_label = "Bias" if kind == "bias" else self.sindex_combo.currentText()
                self._style_plot(plot, y_label)
                grid.addWidget(plot, zone, column)
                plots.append(plot)
                axes.append(axis)
                (bias_plots if kind == "bias" else sim_plots).append(plot)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        card_layout.addLayout(grid)
        return {
            "widget": card, "plots": plots, "axes": axes,
            "bias_plots": bias_plots, "sim_plots": sim_plots,
            "fallback_button": fallback_button, "title": title, "spec_label": spec_label,
        }

    def _update_axes(self):
        for entry in self.cards.values():
            for axis in entry["axes"]:
                axis.set_labels(self.axis_mode.currentIndex(), axis.count)

    def _draw_all_cards(self):
        for name in self.cards:
            self._draw_card(name)

    def _add_wafer_lines(self, plot):
        for group in self.hierarchy.wafer_groups[1:]:
            plot.addItem(pg.InfiniteLine(
                pos=group.start - 0.5, angle=90, movable=False,
                pen=pg.mkPen((135, 145, 155, 85), width=1, style=Qt.PenStyle.DashLine),
            ))

    def _draw_card(self, name: str, entry=None, *, ppt=False):
        if entry is None:
            entry = self.cards.get(name)
        analysis = self.analyses.get(name)
        if entry is None:
            return
        _, text_colour = self._plot_colours()
        plots = entry["plots"]
        if analysis is None:
            for plot in plots:
                plot.clear()
                plot.setTitle("", color=text_colour, size="7pt")
            return
        mode = self._mode()
        ranges = analysis.range(mode)
        size = int(analysis.sindex.size)
        for axis in entry["axes"]:
            axis.set_labels(self.axis_mode.currentIndex(), size)
        pen_factor = EXPORT_SCALE if ppt else 1
        # Explicitly break both series at wafer boundaries as well as masked rows.
        breaks = [g.start for g in self.hierarchy.wafer_groups[1:] if 0 < g.start < size]
        x = np.arange(size, dtype=float)
        line_x = np.insert(x, breaks, np.nan) if breaks else x

        def draw_series(plot, values):
            if not np.isfinite(values).any():
                return
            plot.plot(line_x, np.insert(values, breaks, np.nan) if breaks else values,
                      connect="finite", pen=pg.mkPen(CURVE_COLOUR, width=self.line_size.value() * pen_factor),
                      symbol="o", symbolSize=self.point_size.value(),
                      symbolBrush=pg.mkBrush(CURVE_COLOUR), symbolPen=None)

        x_range = (-0.5, max(size - 0.5, 0.5))
        finite = analysis.sindex[np.isfinite(analysis.sindex)]
        if finite.size:
            low, high = float(finite.min()), float(finite.max())
            span = max(high - low, 1e-9)
            sindex_range = (low - 0.08 * span, high + 0.08 * span)
        else:
            sindex_range = (0.0, 1.0)
        spec = float(analysis.spec)
        fallback_mask = ranges.fallback_mask
        if fallback_mask is None:
            fallback_mask = np.zeros(size, dtype=bool)

        for zone in range(3):
            bias_plot = plots[zone * 2]
            sim_plot = plots[zone * 2 + 1]
            for plot in (bias_plot, sim_plot):
                plot.clear()
                self._add_wafer_lines(plot)
            mask = ranges.zones == zone

            bias = np.where(mask, analysis.bias, np.nan)
            draw_series(bias_plot, bias)
            zone_fallback = mask & fallback_mask & np.isfinite(analysis.bias)
            if np.any(zone_fallback):
                bias_plot.addItem(pg.ScatterPlotItem(
                    x=x[zone_fallback], y=analysis.bias[zone_fallback],
                    symbol="d", size=10,
                    pen=pg.mkPen(FLAG_COLOUR, width=1.8),
                    brush=pg.mkBrush("#ffffff"),
                ))
            bias_plot.addItem(pg.InfiniteLine(
                pos=0.0, angle=0, movable=False,
                pen=pg.mkPen(BOUNDARY_COLOUR, width=1, style=Qt.PenStyle.DashLine),
            ))
            for spec_value in ((spec,) if analysis.absolute else (-spec, spec)):
                bias_plot.addItem(pg.InfiniteLine(
                    pos=spec_value, angle=0, movable=False,
                    pen=pg.mkPen(LIMIT_COLOUR, width=1.3 * pen_factor, style=Qt.PenStyle.DashLine),
                ))
            finite_bias = analysis.bias[mask & np.isfinite(analysis.bias)]
            low = min([0.0 if analysis.absolute else -spec, spec, 0.0] + ([float(finite_bias.min())] if finite_bias.size else []))
            high = max([-spec, spec, 0.0] + ([float(finite_bias.max())] if finite_bias.size else []))
            span = max(high - low, 1e-9)
            bias_plot.setYRange(low - 0.08 * span, high + 0.08 * span, padding=0)
            bias_plot.setTitle(
                f"Zone {zone} · {'|Bias|' if analysis.absolute else 'Bias'} · "
                f"SPEC {'' if analysis.absolute else '±'}{spec:.4g}",
                color=text_colour, size="11pt" if ppt else "9pt",
            )
            bias_plot.setXRange(*x_range, padding=0.02)

            similarity = np.where(mask, analysis.sindex, np.nan)
            draw_series(sim_plot, similarity)
            zone_fallback = mask & fallback_mask & np.isfinite(analysis.sindex)
            if np.any(zone_fallback):
                sim_plot.addItem(pg.ScatterPlotItem(
                    x=x[zone_fallback], y=analysis.sindex[zone_fallback],
                    symbol="d", size=10,
                    pen=pg.mkPen(FLAG_COLOUR, width=1.8),
                    brush=pg.mkBrush("#ffffff"),
                ))
            stat = ranges.stats[zone]
            low, high = sindex_range
            if stat.threshold is not None:
                threshold = stat.threshold
                padding = max(high - low, 1e-6) * .18
                low = min(low, threshold - padding)
                high = max(high, threshold + padding)
                anchor = (0.5, 0) if threshold > (high + low) / 2 else (0.5, 1)
                sim_plot.addItem(pg.InfiniteLine(
                    pos=threshold, angle=0, movable=False,
                    pen=pg.mkPen(LIMIT_COLOUR, width=1.5 * pen_factor),
                    label=f"Limit {threshold:.7g}",
                    labelOpts={"position": .82, "color": "#b91c1c",
                               "fill": (255, 255, 255, 235),
                               "anchors": [anchor, anchor]},
                ))
            sim_plot.setYRange(low, high, padding=0)
            sim_plot.setTitle(
                f"Zone {zone} · {self.sindex_combo.currentText()}" + (" · No limit" if stat.threshold is None else ""),
                color=text_colour, size="11pt" if ppt else "9pt",
            )
            sim_plot.setXRange(*x_range, padding=0.02)

    # ----------------------------------------------------------- fallback

    def _fallback_label(self, name):
        counts = self.fallbacks.get(name)
        return "Fallback" if not counts else "Fallback " + " / ".join(map(str, counts))

    def open_fallback(self, name: str):
        if name not in self.analyses:
            self.set_status("Choose valid Results and Similarity first.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{name} · Fallback")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("每区独立回退相似度最高的超规点。设为 0 可恢复该区。"))
        grid = QGridLayout()
        fields = []
        counts = self.fallbacks.get(name, (0, 0, 0))
        for zone, stat in enumerate(self.analyses[name].range(self._mode()).stats):
            box = QSpinBox()
            box.setRange(0, max(counts[zone], stat.flagged))
            box.setValue(counts[zone])
            fields.append(box)
            grid.addWidget(QLabel(f"Zone {zone}"), zone, 0)
            grid.addWidget(box, zone, 1)
            grid.addWidget(QLabel(f"{self._mode().title()} 超规 {stat.flagged} 点"), zone, 2)
        layout.addLayout(grid)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._apply_fallbacks(name, tuple(box.value() for box in fields))
        dialog.deleteLater()

    def set_fallback(self, name: str, count: int, *, zone=0):
        counts = list(self.fallbacks.get(name, (0, 0, 0)))
        counts[zone] = max(0, int(count))
        self._apply_fallbacks(name, tuple(counts))

    def _apply_fallbacks(self, name, counts):
        if name not in self.analyses:
            return
        if any(counts):
            self.fallbacks[name] = counts
        else:
            self.fallbacks.pop(name, None)
        self._analyse_one(name)
        self._draw_card(name)
        self._refresh_status_table()
        entry = self.cards.get(name)
        if entry is not None:
            entry["fallback_button"].setText(self._fallback_label(name))
        active = self.analyses[name].range(self._mode())
        actual = " · ".join(f"Zone {stat.zone}: {stat.fallback}" for stat in active.stats)
        self.set_status(f"{name} · {self._mode().title()} fallback · {actual}")

    # ----------------------------------------------------------- points

    def open_point_filter(self, name: str):
        raw = self.arrays.get(name)
        analysis = self.analyses.get(name)
        if raw is None or analysis is None:
            QMessageBox.warning(self, "No data", "Import the REF and Results first.")
            return
        corrected = analysis.calibration.apply(raw[1]) if analysis.calibration else raw[1]
        display = analyse_parameter(
            name, raw[0], corrected, raw[2], spec=analysis.spec, rules=self.rules,
            absolute=analysis.absolute
        )
        dialog = PointFilterDialog(
            name, self._mode(), display, self.records,
            self.exclusions.get(name, set()), self, raw_model=raw[1],
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.excluded_indices:
            self.exclusions[name] = set(dialog.excluded_indices)
        else:
            self.exclusions.pop(name, None)
        self._recompute()
        self.set_status(
            f"{name}: {len(dialog.excluded_indices)} point(s) excluded; "
            "range and limits recalculated"
        )

    # ----------------------------------------------------------- copy / save

    @staticmethod
    def _scaled_font(font: QFont, factor: float) -> QFont:
        scaled = QFont(font)
        if scaled.pointSizeF() > 0:
            scaled.setPointSizeF(scaled.pointSizeF() * factor)
        elif scaled.pixelSize() > 0:
            scaled.setPixelSize(max(1, round(scaled.pixelSize() * factor)))
        return scaled

    def _apply_export_fonts(self, widget, factor: float):
        """Temporarily scale export text, including pyqtgraph labels."""
        state = {"fonts": [], "ticks": [], "axes": [], "wafer": []}
        if factor == 1.0:
            return state

        def scale_font(target):
            original = QFont(target.font())
            state["fonts"].append((target, original))
            target.setFont(self._scaled_font(original, factor))

        plots = widget.findChildren(pg.PlotWidget)
        # Capture dimensions before any font change can trigger automatic axis
        # resizing; otherwise the enlarged size would be restored as the original.
        for plot in plots:
            for orientation in ("left", "right", "bottom"):
                axis = plot.getAxis(orientation)
                if axis is None:
                    continue
                size = axis.fixedHeight if orientation == "bottom" else axis.fixedWidth
                state["axes"].append((axis, orientation, size))

        widgets = [widget, *widget.findChildren(QWidget)]
        for target in widgets:
            scale_font(target)
        for plot in plots:
            title = plot.getPlotItem().titleLabel
            scale_font(title)
            for orientation in ("left", "right", "bottom"):
                axis = plot.getAxis(orientation)
                if axis is None:
                    continue
                original_size = next(
                    size for saved_axis, saved_orientation, size in state["axes"]
                    if saved_axis is axis and saved_orientation == orientation
                )
                tick_font = QFont(axis.style.get("tickFont") or axis.font())
                state["ticks"].append((axis, tick_font))
                axis.setStyle(tickFont=self._scaled_font(tick_font, factor))
                if axis.label is not None:
                    scale_font(axis.label)
                if isinstance(axis, HierarchyAxis):
                    wafer_font = QFont(axis._font)
                    state["wafer"].append((axis, wafer_font))
                    axis._font = self._scaled_font(wafer_font, factor)
                    if original_size is not None:
                        axis.setHeight(round(original_size * factor))
                elif orientation in ("left", "right") and original_size is not None:
                    axis.setWidth(round(original_size * factor))
        for target in widgets:
            target.updateGeometry()
            if target.layout() is not None:
                target.layout().activate()
        return state

    def _restore_export_fonts(self, state):
        for target, font in state["fonts"]:
            target.setFont(font)
            if hasattr(target, "updateGeometry"):
                target.updateGeometry()
            elif hasattr(target, "update"):
                target.update()
        for axis, font in state["ticks"]:
            axis.setStyle(tickFont=font)
            axis.update()
        for axis, font in state["wafer"]:
            axis._font = font
            axis.update()
        for axis, orientation, size in state["axes"]:
            if orientation == "bottom":
                axis.setHeight(size)
            else:
                axis.setWidth(size)

    def _export_image(self, widget) -> QImage:
        scale = EXPORT_SCALE
        logical_size = widget.size()
        text_scale = float(self.export_font_combo.currentText().rstrip("%")) / 100.0
        hidden = [button for button in widget.findChildren(QPushButton)
                  if not button.isHidden()]
        for button in hidden:
            button.setVisible(False)
        font_state = self._apply_export_fonts(widget, text_scale)
        # Font/axis growth must not change the PPT aspect ratio or make repeated
        # Copy/Save operations produce different canvas sizes.
        widget.resize(logical_size)
        if widget.layout() is not None:
            widget.layout().activate()
        try:
            image = QImage(
                max(1, logical_size.width()) * scale,
                max(1, logical_size.height()) * scale,
                QImage.Format.Format_ARGB32_Premultiplied,
            )
            if image.isNull():
                return image
            dots_per_metre = round(EXPORT_DPI / 0.0254)
            image.setDotsPerMeterX(dots_per_metre)
            image.setDotsPerMeterY(dots_per_metre)
            image.fill(QColor("#ffffff"))
            painter = QPainter(image)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                painter.scale(scale, scale)
                widget.render(painter, QPoint(0, 0))
            finally:
                painter.end()
            return image
        finally:
            self._restore_export_fonts(font_state)
            widget.resize(logical_size)
            for target in [widget, *widget.findChildren(QWidget)]:
                if target.layout() is not None:
                    target.layout().activate()
            for button in hidden:
                button.setVisible(True)

    def _ppt_image(self, name):
        # Render a fresh grid at slide dimensions without stretching the screen
        # image or disturbing the user's scroll position or zoom.
        entry = self._make_card(name, ppt=True)
        card = entry["widget"]
        card.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        card.setStyleSheet(self.styleSheet())
        card.setFixedSize(1120, 840)
        try:
            card.show()
            self._draw_card(name, entry, ppt=True)
            return self._export_image(card)
        finally:
            card.close()
            card.deleteLater()

    def copy_png(self, name: str):
        if name not in self.cards or name not in self.analyses:
            return
        if self.fit_width.isChecked():
            image = self._ppt_image(name)
        else:
            entry = self.cards[name]
            caption = entry["title"].text()
            entry["title"].setText(name)
            entry["spec_label"].hide()
            try:
                image = self._export_image(entry["widget"])
            finally:
                entry["title"].setText(caption)
                entry["spec_label"].show()
        if image.isNull():
            self.set_status("Nothing to copy yet")
            return
        QApplication.clipboard().setImage(image)
        self.set_status(
            f"Copied {name} PNG ({image.width()}×{image.height()}, "
            f"{EXPORT_SCALE}×, {EXPORT_DPI} dpi, text "
            f"{self.export_font_combo.currentText()})"
        )

    def set_status(self, message: str):
        self.status.setText(message)


__all__ = ["HierarchyAxis", "ResultsZonePage", "SPEC_DEFAULT"]
