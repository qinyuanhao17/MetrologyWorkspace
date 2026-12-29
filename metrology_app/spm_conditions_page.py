"""Conditions and Validate pages fed by the Results tab.

The old bounds table and generation-settings panel are no longer part of the
window.  These pages read ``ResultsZonePage.analyses`` directly, so the six
zone limits used for a parameter are exactly the ones shown on Results.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .control_help import context_help
from .results_bias import six_limits
from .spm_flag import valid_identifier, build_conditions, evaluate, fmt, is_number, zone_index

CONDITION_HEADERS = (
    "Parameter", "Inner", "0-1 sigma", "1-2 sigma",
    "Zone2 Down", "Zone1 Down", "Zone0 Down",
    "Zone0 Up", "Zone1 Up", "Zone2 Up",
)
CONDITION_WIDTHS = (104, 78, 78, 78, 82, 82, 82, 82, 82, 82)
BOUND_HEADERS = CONDITION_HEADERS
TABLE_WIDTHS = CONDITION_WIDTHS
DEFAULT_LIMITS = (0.70, 0.95, 0.98)


def _analysis_names(results_page) -> list[str]:
    return sorted(getattr(results_page, "analyses", {}) or {})


def _limits_widget(value: float) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setDecimals(4)
    box.setRange(0.0, 10.0)
    box.setSingleStep(0.01)
    box.setValue(value)
    box.setFixedWidth(76)
    return box


PAGE_STYLE = """
QLabel { color: #1f1f1f; }
QLabel#muted { color: #6b6b70; }
QCheckBox { color: #1f1f1f; }
QListWidget { background: #ffffff; color: #1f1f1f; }
QListWidget::item { color: #1f1f1f; }
QPlainTextEdit { background: #ffffff; color: #1f1f1f; }
QTableWidget { background: #ffffff; color: #1f1f1f;
              alternate-background-color: #f6f7f8; gridline-color: #d8dadd; }
QHeaderView::section { background: #eceff2; color: #1f1f1f; border: none;
                       border-bottom: 1px solid #d8dadd; padding: 4px; }
"""


class ConditionsPage(QWidget):
    """One table of per-parameter similarity limits and zone bounds."""

    def __init__(self, results_page, parent=None):
        super().__init__(parent)
        self.results_page = results_page
        self.last_generation = None
        self._similarity = None
        self._result_limits = None
        self.manual_mode = False
        self._auto_values: dict[str, tuple[float | None, ...]] = {}
        self._manual_values: dict[str, tuple[float, float, float]] = {}
        self._row_names: dict[int, str] = {}
        self._filling = False
        self._build_ui()
        self.setStyleSheet(PAGE_STYLE)
        self.refresh_from_results()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("Range"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Inner", "inner")
        self.mode_combo.addItem("All", "all")
        self.mode_combo.setFixedWidth(96)
        top.addWidget(self.mode_combo)
        top.addSpacing(10)

        self.auto_button = QPushButton("Auto")
        self.auto_button.setCheckable(True)
        self.auto_button.setChecked(True)
        self.manual_button = QPushButton("Hand key")
        self.manual_button.setCheckable(True)
        top.addWidget(self.auto_button)
        top.addWidget(self.manual_button)
        self.mode_label = QLabel("Limits from Results", objectName="muted")
        top.addWidget(self.mode_label)

        self.comment_check = QCheckBox("Comments")
        top.addWidget(self.comment_check)
        top.addStretch(1)
        self.generate_button = QPushButton("Generate conditions")
        self.generate_button.setObjectName("primaryButton")
        top.addWidget(self.generate_button)
        layout.addLayout(top)

        body = QSplitter(Qt.Orientation.Horizontal)
        body.setChildrenCollapsible(False)

        chooser = QWidget()
        chooser_layout = QVBoxLayout(chooser)
        chooser_layout.setContentsMargins(0, 0, 0, 0)
        chooser_layout.setSpacing(6)
        buttons = QHBoxLayout()
        buttons.addWidget(QLabel("Parameters"))
        buttons.addStretch(1)
        self.all_button = QPushButton("All")
        self.all_button.setFixedWidth(48)
        self.none_button = QPushButton("None")
        self.none_button.setFixedWidth(58)
        buttons.addWidget(self.all_button)
        buttons.addWidget(self.none_button)
        chooser_layout.addLayout(buttons)

        self.param_list = QListWidget()
        self.param_list.setUniformItemSizes(True)
        self.param_list.setMinimumWidth(150)
        chooser_layout.addWidget(self.param_list, 1)
        body.addWidget(chooser)

        self.bounds_table = QTableWidget(0, len(CONDITION_HEADERS))
        self.bounds_table.setHorizontalHeaderLabels(CONDITION_HEADERS)
        table_palette = self.bounds_table.palette()
        table_palette.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
        table_palette.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
        self.bounds_table.setPalette(table_palette)
        self.bounds_table.viewport().setAutoFillBackground(True)
        self.bounds_table.viewport().setPalette(table_palette)
        self.bounds_table.verticalHeader().setVisible(False)
        self.bounds_table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked
                                          | QTableWidget.EditTrigger.EditKeyPressed)
        self.bounds_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.bounds_table.setAlternatingRowColors(True)
        self.bounds_table.setFont(QFont(self.font().family(), 9))
        self.bounds_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive
        )
        for column, width in enumerate(CONDITION_WIDTHS):
            self.bounds_table.setColumnWidth(column, width)
        body.addWidget(self.bounds_table)
        body.setStretchFactor(0, 0)
        body.setStretchFactor(1, 1)
        body.setSizes([220, 1000])
        layout.addWidget(body, 2)

        output_bar = QHBoxLayout()
        self.copy_button = QPushButton("Copy all")
        self.save_button = QPushButton("Save as .txt")
        self.copy_button.setEnabled(False)
        self.save_button.setEnabled(False)
        output_bar.addWidget(self.copy_button)
        output_bar.addWidget(self.save_button)
        output_bar.addStretch(1)
        self.summary_label = QLabel("No conditions generated", objectName="muted")
        output_bar.addWidget(self.summary_label)
        layout.addLayout(output_bar)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(QFont("Consolas", 9))
        self.output.setPlaceholderText("Generated condition text")
        layout.addWidget(self.output, 3)

        self.all_button.clicked.connect(lambda: self._set_all(True))
        self.none_button.clicked.connect(lambda: self._set_all(False))
        self.param_list.itemChanged.connect(self._refresh_table)
        self.mode_combo.currentIndexChanged.connect(self._refresh_table)
        context_help(self.generate_button, "使用 Results 选择的相似度列和当前分区阈值，为已勾选参数生成卡控条件。")
        context_help(self.auto_button, "从 Results 读取各区卡控阈值，已包含各区的 Fallback 调整。")
        context_help(self.manual_button, "先载入自动阈值，再双击表格内对应分区的阈值进行修改。")
        self.generate_button.clicked.connect(self.generate)
        self.copy_button.clicked.connect(self.copy_result)
        self.save_button.clicked.connect(self.save_result)
        self.auto_button.clicked.connect(lambda: self.set_manual(False))
        self.manual_button.clicked.connect(lambda: self.set_manual(True))
        self.bounds_table.itemChanged.connect(self._on_condition_edited)

    # -------------------------------------------------------------- data

    def refresh_from_results(self) -> None:
        names = _analysis_names(self.results_page)
        previous_all = {
            self.param_list.item(row).text()
            for row in range(self.param_list.count())
        }
        previous_checked = {
            self.param_list.item(row).text()
            for row in range(self.param_list.count())
            if self.param_list.item(row).checkState() == Qt.CheckState.Checked
        }
        keep_checks = previous_all == set(names)
        self.param_list.blockSignals(True)
        self.param_list.clear()
        for name in names:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if not keep_checks or name in previous_checked else Qt.CheckState.Unchecked
            )
            self.param_list.addItem(item)
        self.param_list.blockSignals(False)
        self._sync_similarity()
        self._refresh_table()

    def _sync_similarity(self):
        column = self.results_page.sindex_combo.currentText().strip()
        limits = [(name, self._bounds_for(name), self._auto_for(name))
                  for name in self._selected_names()]
        if column != self._similarity:
            self._manual_values.clear()
        if column != self._similarity or limits != self._result_limits:
            self._similarity = column
            self._result_limits = limits
            self.last_generation = None
            self.output.clear()
            self.copy_button.setEnabled(False)
            self.save_button.setEnabled(False)
            self.summary_label.setText("No conditions generated")
        return column

    def _selected_names(self) -> list[str]:
        return [
            self.param_list.item(row).text()
            for row in range(self.param_list.count())
            if self.param_list.item(row).checkState() == Qt.CheckState.Checked
        ]

    def _mode(self) -> str:
        return self.mode_combo.currentData() or "inner"

    def _set_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.param_list.blockSignals(True)
        for row in range(self.param_list.count()):
            self.param_list.item(row).setCheckState(state)
        self.param_list.blockSignals(False)
        self._refresh_table()

    def _bounds_for(self, name: str):
        analysis = getattr(self.results_page, "analyses", {}).get(name)
        if analysis is None:
            return None
        return six_limits(analysis.range(self._mode()).bounds)

    def _auto_for(self, name: str) -> tuple[float | None, float | None, float | None]:
        analysis = getattr(self.results_page, "analyses", {}).get(name)
        if analysis is None:
            return (None, None, None)
        stats = analysis.range(self._mode()).stats
        return tuple(
            float(stat.threshold) if stat is not None and stat.threshold is not None else None
            for stat in stats
        )

    def _thresholds_for(self, name: str) -> tuple[float, float, float]:
        values = (self._manual_values.get(name, ())
                  if self.manual_mode else self._auto_for(name))
        if not values or len(values) < 3:
            values = self._auto_for(name)
        return tuple(0.0 if value is None else float(value) for value in values[:3])

    def set_manual(self, enabled: bool) -> None:
        if enabled and not self.manual_mode:
            for name in self.selected_names():
                auto = self._auto_for(name)
                self._manual_values[name] = tuple(
                    0.0 if value is None else float(value) for value in auto
                )
        self.manual_mode = bool(enabled)
        self.auto_button.blockSignals(True)
        self.manual_button.blockSignals(True)
        self.auto_button.setChecked(not self.manual_mode)
        self.manual_button.setChecked(self.manual_mode)
        self.auto_button.blockSignals(False)
        self.manual_button.blockSignals(False)
        self.mode_label.setText(
            "Manual key limits" if self.manual_mode else "Limits from Results"
        )
        self._refresh_table()

    def selected_names(self) -> list[str]:
        return self._selected_names()

    def _refresh_table(self, *_args) -> None:
        if self._filling:
            return
        self._filling = True
        names = self._selected_names()
        self._row_names = {}
        self.bounds_table.setRowCount(len(names))
        for row, name in enumerate(names):
            self._row_names[row] = name
            analysis = getattr(self.results_page, "analyses", {}).get(name)
            auto = self._auto_for(name)
            displayed = (self._manual_values.get(name, auto)
                         if self.manual_mode else auto)
            parameter = QTableWidgetItem(name)
            parameter.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            parameter.setToolTip(
                "Limits and bounds are read from Results; use Hand key to override the first three."
            )
            self.bounds_table.setItem(row, 0, parameter)
            for offset in range(3):
                value = displayed[offset] if offset < len(displayed) else None
                text = "—" if value is None else fmt(float(value))
                cell = QTableWidgetItem(text)
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if self.manual_mode:
                    flags |= Qt.ItemFlag.ItemIsEditable
                cell.setFlags(flags)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.bounds_table.setItem(row, 1 + offset, cell)
            bounds = self._bounds_for(name)
            for offset in range(6):
                value = bounds[offset] if bounds is not None else None
                item = QTableWidgetItem(fmt(value) if value is not None else "-")
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.bounds_table.setItem(row, 4 + offset, item)
        self._filling = False
        self.bounds_table.resizeColumnsToContents()
        for column in range(len(CONDITION_HEADERS)):
            self.bounds_table.setColumnWidth(
                column, max(self.bounds_table.columnWidth(column), CONDITION_WIDTHS[column])
            )

    def _on_condition_edited(self, item: QTableWidgetItem) -> None:
        if self._filling or not self.manual_mode or item.column() not in (1, 2, 3):
            return
        name = self._row_names.get(item.row())
        if name is None:
            return
        try:
            value = float(item.text())
        except (TypeError, ValueError):
            self._refresh_table()
            return
        values = list(self._thresholds_for(name))
        values[item.column() - 1] = value
        self._manual_values[name] = tuple(values)

    # ----------------------------------------------------------- actions

    def generate(self) -> None:
        names = self._selected_names()
        if not names:
            self.summary_label.setText("Select at least one parameter")
            return
        sname = self._sync_similarity()
        if not valid_identifier(sname):
            self.summary_label.setText("Choose a valid similarity column on Results.")
            return
        rows = []
        for name in names:
            bounds = self._bounds_for(name)
            if bounds is None:
                continue
            rows.append((name, bounds, sname, self._thresholds_for(name)))
        if not rows:
            self.summary_label.setText("Import REF on Results first")
            return
        generated = build_conditions(
            rows,
            sname=sname,
            thresholds=DEFAULT_LIMITS,
            start_index=1,
            comments=self.comment_check.isChecked(),
        )
        self.last_generation = generated
        self.output.setPlainText(generated.text)
        self.copy_button.setEnabled(True)
        self.save_button.setEnabled(True)
        self.summary_label.setText(
            f"{len(generated.parameters)} parameter(s) - {generated.flag_count} flags"
        )

    def copy_result(self) -> None:
        if self.output.toPlainText().strip():
            QApplication.clipboard().setText(self.output.toPlainText())

    def save_result(self) -> None:
        text = self.output.toPlainText()
        if not text.strip():
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save conditions", "conditions.txt", "Text files (*.txt);;All files (*)"
        )
        if path:
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)


class ValidatePage(QWidget):
    """Evaluate measured values against one Results-derived parameter."""

    def __init__(self, results_page, parent=None):
        super().__init__(parent)
        self.results_page = results_page
        self._build_ui()
        self.refresh_from_results()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        first = QHBoxLayout()
        first.setSpacing(8)
        first.addWidget(QLabel("Parameter"))
        self.parameter_combo = QComboBox()
        self.parameter_combo.setMinimumWidth(120)
        first.addWidget(self.parameter_combo)
        first.addWidget(QLabel("Range"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Inner", "inner")
        self.mode_combo.addItem("All", "all")
        self.mode_combo.setFixedWidth(96)
        first.addWidget(self.mode_combo)

        first.addWidget(QLabel("SINDEX"))
        self.sname_edit = QLineEdit("SINDEX")
        self.sname_edit.setFixedWidth(96)
        first.addWidget(self.sname_edit)
        first.addWidget(QLabel("Inner limit"))
        self.limit_inner = _limits_widget(DEFAULT_LIMITS[0])
        first.addWidget(self.limit_inner)
        first.addWidget(QLabel("0-1 sigma"))
        self.limit_one = _limits_widget(DEFAULT_LIMITS[1])
        first.addWidget(self.limit_one)
        first.addWidget(QLabel("1-2 sigma"))
        self.limit_two = _limits_widget(DEFAULT_LIMITS[2])
        first.addWidget(self.limit_two)
        first.addStretch(1)
        layout.addLayout(first)

        second = QHBoxLayout()
        second.setSpacing(8)
        second.addWidget(QLabel("Measured values"))
        self.values_edit = QLineEdit()
        self.values_edit.setPlaceholderText("comma or space separated")
        second.addWidget(self.values_edit, 1)
        second.addWidget(QLabel("Extra variables"))
        self.extra_edit = QLineEdit()
        self.extra_edit.setPlaceholderText("SINDEX=0.9")
        self.extra_edit.setMinimumWidth(180)
        second.addWidget(self.extra_edit)
        self.check_button = QPushButton("Validate")
        self.check_button.setObjectName("primaryButton")
        second.addWidget(self.check_button)
        layout.addLayout(second)

        self.check_table = QTableWidget(0, 9)
        self.check_table.setAlternatingRowColors(True)
        self.check_table.setFont(QFont(self.font().family(), 9))
        self.check_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive
        )
        layout.addWidget(self.check_table, 1)

        self.status_label = QLabel("", objectName="muted")
        layout.addWidget(self.status_label)

        self.check_button.clicked.connect(self.validate_values)
        self.parameter_combo.currentTextChanged.connect(lambda *_: self._autofill_thresholds())
        self.mode_combo.currentIndexChanged.connect(lambda *_: self._autofill_thresholds())

    def refresh_from_results(self) -> None:
        names = _analysis_names(self.results_page)
        current = self.parameter_combo.currentText()
        self.parameter_combo.blockSignals(True)
        self.parameter_combo.clear()
        self.parameter_combo.addItems(names)
        if current in names:
            self.parameter_combo.setCurrentText(current)
        self.parameter_combo.blockSignals(False)
        column = getattr(self.results_page, "sindex_combo", None)
        if column is not None and column.currentText().strip() not in ("", "—"):
            self.sname_edit.setText(column.currentText().strip())
        self._autofill_thresholds()

    def _autofill_thresholds(self) -> None:
        name = self.parameter_combo.currentText().strip()
        analysis = getattr(self.results_page, "analyses", {}).get(name)
        if analysis is None:
            return
        stats = analysis.range(self.mode_combo.currentData() or "inner").stats
        for box, value in zip(
            (self.limit_inner, self.limit_one, self.limit_two),
            (stat.threshold for stat in stats),
        ):
            if value is not None:
                box.setValue(float(value))

    def _thresholds(self) -> tuple[float, float, float]:
        return (
            self.limit_inner.value(),
            self.limit_one.value(),
            self.limit_two.value(),
        )

    def validate_values(self) -> None:
        name = self.parameter_combo.currentText().strip()
        analysis = getattr(self.results_page, "analyses", {}).get(name)
        if analysis is None:
            self.status_label.setText("Import REF on Results first")
            return
        bounds = six_limits(analysis.range(self.mode_combo.currentData() or "inner").bounds)
        sname = self.sname_edit.text().strip() or "SINDEX"

        values = []
        for token in self.values_edit.text().replace(";", " ").replace(",", " ").split():
            if not is_number(token):
                QMessageBox.warning(self, "Bad input", f"Not a number: {token}")
                return
            values.append(float(token))
        if not values:
            self.status_label.setText("Enter measured values")
            return

        extra_values = {}
        for token in self.extra_edit.text().replace(";", " ").replace(",", " ").split():
            if "=" in token:
                key, value = token.split("=", 1)
                if key.strip() and is_number(value):
                    extra_values[key.strip()] = float(value)

        generated = build_conditions(
            [(name, bounds, sname)],
            sname=sname,
            thresholds=self._thresholds(),
            start_index=1,
            comments=False,
        )
        info = generated.parameters[name]
        results = evaluate(values, info, extra_values)

        headers = ["Value", "Band", sname, "Band limit"] + list(info.flags) + ["warning"]
        self.check_table.clear()
        self.check_table.setRowCount(0)
        self.check_table.setColumnCount(len(headers))
        self.check_table.setHorizontalHeaderLabels(headers)
        widths = [64, 110, 76, 80] + [50] * len(info.flags) + [84]
        for column, width in enumerate(widths):
            self.check_table.setColumnWidth(column, width)

        dark = self.palette().color(self.palette().ColorRole.Window).lightness() < 128
        zone_colours = {
            0: QColor("#5fbf6a") if dark else QColor("#2f7d32"),
            1: QColor("#7fb4e8") if dark else QColor("#2f6f9f"),
            2: QColor("#f0a45e") if dark else QColor("#a85c12"),
            3: QColor("#f4f0f7") if dark else QColor("#262626"),
        }

        for result in results:
            row = self.check_table.rowCount()
            self.check_table.insertRow(row)
            self.check_table.setItem(row, 0, QTableWidgetItem(fmt(result.value)))
            band_item = QTableWidgetItem(result.zone)
            band_item.setForeground(zone_colours[zone_index(result.value, info.bounds)])
            self.check_table.setItem(row, 1, band_item)
            self.check_table.setItem(
                row, 2,
                QTableWidgetItem("-" if result.extra_value is None else fmt(result.extra_value)),
            )
            self.check_table.setItem(
                row, 3,
                QTableWidgetItem("-" if result.band_threshold is None else fmt(result.band_threshold)),
            )
            for offset, flag_value in enumerate(result.flags.values(), start=4):
                cell = QTableWidgetItem("-" if result.error else str(flag_value))
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.check_table.setItem(row, offset, cell)
            warning_item = QTableWidgetItem("variable missing" if result.error else str(result.warning))
            if result.error:
                warning_item.setToolTip(result.error)
            warning_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.check_table.setItem(row, len(headers) - 1, warning_item)

        self.status_label.setText(f"Validated {len(values)} value(s) against {name}")
