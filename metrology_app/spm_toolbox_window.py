"""SPMToolBOX: SPM flag condition generator, ported into the workspace shell.

The window is a thin shell over :mod:`metrology_app.spm_flag`, which owns every
rule and string.  What the user does here:

* paste a bounds block (one row per parameter, six ascending sigma bounds),
  import it from Excel, or load the sample row;
* set the extra parameter name (SINDEX by default) and the three band limits;
* generate vendor condition text, copy it, or save it as a .txt file;
* validate measured values against the generated flags on a second tab;
* import REF + model results and draw the four inner-zone SINDEX limit charts
  on the Results tab (bias > SPEC picks the limit inside each zone).
"""

from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QKeySequence, QPainter, QPalette, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .appearance import fit_window_to_screen, help_title_label
from .spm_flag import (
    BOUND_KEYS,
    HELP_TEXT,
    SAMPLE_BOUNDS,
    SAMPLE_NAME,
    build_conditions,
    evaluate,
    fmt,
    is_number,
    parse_block,
    valid_identifier,
    zone_index,
    zone_name,
)

N_COL = 8
GREEN = QColor("#4e9a51")
BLUE = QColor("#5b9bd5")
ORANGE = QColor("#e1873a")


def _dark_theme(widget) -> bool:
    palette = widget.palette()
    return palette.color(QPalette.ColorRole.Window).lightness() < 128


def _neutral(widget) -> QColor:
    """Text colour that works in both the light and the dark theme."""
    return widget.palette().color(QPalette.ColorRole.Text)


class ZoneBar(QWidget):
    """Draw the six bounds as seven bands so a misplaced column is visible."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._bounds = None

    def set_data(self, bounds):
        self._bounds = bounds
        self.update()

    def paintEvent(self, _event):  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self._bounds:
            painter.setPen(_neutral(self))
            painter.setFont(QFont(self.font().family(), 9))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter,
                "Select a table row to preview its sigma bands here.",
            )
            return

        outer = _neutral(self)
        edge = self.palette().color(QPalette.ColorRole.Mid)
        bands = (edge, ORANGE, BLUE, GREEN, BLUE, ORANGE, edge)
        rect = QRectF(self.rect().adjusted(10, 38, -10, -8))
        width = rect.width() / len(bands)
        for index, colour in enumerate(bands):
            painter.fillRect(
                QRectF(rect.left() + index * width, rect.top(), width, rect.height()), colour,
            )

        painter.setFont(QFont(self.font().family(), 7))
        metrics = painter.fontMetrics()
        for index in range(6):
            x = rect.left() + index * width
            painter.setPen(QPen(outer))
            painter.setBrush(outer)
            painter.drawEllipse(QPointF(x, rect.top() - 7), 2.4, 2.4)
            text = f"{BOUND_KEYS[index]}={fmt(self._bounds[index])}"
            text_width = metrics.horizontalAdvance(text)
            y = rect.top() - 14 - (16 if index % 2 else 0)
            x_text = x + 4 if index < 3 else x - text_width - 4
            x_text = min(max(x_text, rect.left()), rect.right() - text_width)
            painter.setPen(outer)
            painter.drawText(QPointF(x_text, y), text)


class PasteTable(QTableWidget):
    """Table that forwards Ctrl+V to the owning window."""

    def __init__(self, rows: int, cols: int, parent=None):
        super().__init__(rows, cols, parent)
        self.owner = None

    def keyPressEvent(self, event):  # noqa: N802 - Qt naming
        if event.matches(QKeySequence.StandardKey.Paste) and self.owner is not None:
            self.owner.paste_from_clipboard()
            return
        super().keyPressEvent(event)


class SPMToolboxWindow(QMainWindow):
    """SPMToolBOX main window: generate and validate SPM flag conditions."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("spmToolboxWindow")
        self.setWindowTitle("SPMToolBOX")
        fit_window_to_screen(self, (1420, 900), minimum=(1000, 680))
        self.last_generation = None
        self._build_ui()
        from .settings import apply_theme
        apply_theme(self)

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        root = QWidget(objectName="appRoot")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 18, 24, 16)
        outer.setSpacing(12)

        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("SPMToolBOX", objectName="pageTitle")
        header.addWidget(title)
        outer.addLayout(header)

        outer.addWidget(self._build_right_tabs(), 1)
        self.status = QLabel("Ready", objectName="muted")
        self.status.setWordWrap(True)
        self.status.hide()

        self.setCentralWidget(root)
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _sync_results_layout(self, index: int) -> None:
        """Results owns the whole window: hide the bounds panel, charts take the right half."""
        results = index == 0
        self.left_panel.setVisible(not results)
        self.status.setVisible(not results)
        total = max(self.main_split.width(), 1)
        if results:
            self.main_split.setSizes([0, total])
        else:
            left = min(660, max(320, total // 2))
            self.main_split.setSizes([left, total - left])

    def _build_left_panel(self):
        panel = QFrame(objectName="panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        layout.addWidget(help_title_label(
            "BOUNDS TABLE",
            "One row per parameter. Six ascending bounds: "
            "zone_2_down → zone_1_down → inner_down → inner_up → zone1_up → zone_2_up.",
        ))

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.paste_button = QPushButton("Paste from clipboard")
        self.excel_button = QPushButton("Import Excel")
        self.sample_button = QPushButton("Load sample")
        self.add_button = QPushButton("Add row")
        self.delete_button = QPushButton("Delete selected")
        self.clear_button = QPushButton("Clear")
        for button in (self.paste_button, self.excel_button, self.sample_button,
                       self.add_button, self.delete_button, self.clear_button):
            button.setMinimumHeight(26)
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.table = PasteTable(0, N_COL)
        self.table.owner = self
        self.table.setHorizontalHeaderLabels(
            ["Parameter", "z2 down", "z1 down", "inner down", "inner up", "z1 up", "z2 up",
             "Extra column"]
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 90)
        for column in range(1, 7):
            self.table.setColumnWidth(column, 78)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 1)

        self.zone_bar = ZoneBar()
        layout.addWidget(self.zone_bar)

        layout.addWidget(help_title_label(
            "GENERATION SETTINGS",
            "The three limits are the SINDEX ceilings of the inner, 0-1 sigma and "
            "1-2 sigma bands; a value below its band limit raises that band's flag.",
        ))

        limit_row = QHBoxLayout()
        limit_row.setSpacing(8)
        limit_row.addWidget(QLabel("SINDEX parameter"))
        self.sname_edit = QLineEdit("SINDEX")
        self.sname_edit.setFixedWidth(130)
        self.sname_edit.editingFinished.connect(self.update_hint)
        limit_row.addWidget(self.sname_edit)
        limit_row.addSpacing(6)
        limit_row.addWidget(QLabel("inner"))
        self.limit_inner = self._threshold(0.70)
        limit_row.addWidget(self.limit_inner)
        limit_row.addWidget(QLabel("0-1σ"))
        self.limit_one = self._threshold(0.95)
        limit_row.addWidget(self.limit_one)
        limit_row.addWidget(QLabel("1-2σ"))
        self.limit_two = self._threshold(0.98)
        limit_row.addWidget(self.limit_two)
        limit_row.addStretch(1)
        layout.addLayout(limit_row)

        option_row = QHBoxLayout()
        option_row.setSpacing(8)
        option_row.addWidget(QLabel("First flag number"))
        self.start_index = QSpinBox()
        self.start_index.setRange(1, 9999)
        self.start_index.setValue(1)
        self.start_index.setFixedWidth(84)
        self.start_index.setToolTip("Number of the first generated flag, e.g. Flag1.")
        option_row.addWidget(self.start_index)
        self.sort_check = QCheckBox("Sort the six bounds ascending")
        self.sort_check.setChecked(True)
        option_row.addWidget(self.sort_check)
        self.comment_check = QCheckBox("Write # comment lines")
        option_row.addWidget(self.comment_check)
        option_row.addStretch(1)
        self.generate_button = QPushButton("Generate conditions", objectName="primaryAction")
        self.generate_button.setMinimumHeight(30)
        option_row.addWidget(self.generate_button)
        layout.addLayout(option_row)

        self.hint = QLabel("", objectName="hint")
        self.hint.setWordWrap(True)
        self.hint.setMinimumHeight(48)
        layout.addWidget(self.hint)

        self.paste_button.clicked.connect(self.paste_from_clipboard)
        self.excel_button.clicked.connect(self.import_excel)
        self.sample_button.clicked.connect(self.load_sample)
        self.add_button.clicked.connect(lambda: self.add_row())
        self.delete_button.clicked.connect(self.delete_rows)
        self.clear_button.clicked.connect(self.clear_all)
        self.generate_button.clicked.connect(self.generate)
        self.table.itemSelectionChanged.connect(self.refresh_zone_bar)
        self.table.cellChanged.connect(self.refresh_zone_bar)

        self.update_hint()
        return panel

    def _threshold(self, value: float) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setDecimals(3)
        box.setRange(-1e6, 1e6)
        box.setSingleStep(0.01)
        box.setValue(value)
        box.setFixedWidth(96)
        box.valueChanged.connect(self.update_hint)
        return box

    def _build_right_tabs(self):
        self.tabs = QTabWidget()

        from .results_zone_page import ResultsZonePage
        from .spm_conditions_page import ConditionsPage, ValidatePage

        self.results_page = ResultsZonePage()
        self.tabs.addTab(self.results_page, "Results")

        self.conditions_page = ConditionsPage(self.results_page)
        self.tabs.addTab(self.conditions_page, "Conditions")

        self.validate_page = ValidatePage(self.results_page)
        self.tabs.addTab(self.validate_page, "Validate")
        return self.tabs

    def _on_tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is getattr(self, "conditions_page", None):
            self.conditions_page.refresh_from_results()
        elif widget is getattr(self, "validate_page", None):
            self.validate_page.refresh_from_results()

    # --------------------------------------------------------------- table

    def add_row(self, name: str = "", bounds=None, extra: str = ""):
        row = self.table.rowCount()
        self.table.blockSignals(True)
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(name or f"DEP{row + 1:02d}"))
        for column in range(6):
            text = fmt(bounds[column]) if bounds else ""
            self.table.setItem(row, 1 + column, QTableWidgetItem(text))
        self.table.setItem(row, 7, QTableWidgetItem(extra))
        self.table.blockSignals(False)

    def delete_rows(self):
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        if not rows:
            self.set_status("Select the rows to delete first.")
            return
        for row in rows:
            self.table.removeRow(row)
        self.refresh_zone_bar()

    def clear_all(self, *_):
        self.table.setRowCount(0)
        self.result_edit.clear()
        self.check_table.setRowCount(0)
        self.parameter_combo.clear()
        self.last_generation = None
        self.flag_count_label.setText("No conditions generated yet")
        self.zone_bar.set_data(None)
        self.set_status("Cleared.")

    def load_sample(self, *_):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        self.add_row(SAMPLE_NAME, SAMPLE_BOUNDS, "")
        self.table.selectRow(0)
        self.refresh_zone_bar()
        self.set_status("Sample loaded: DEP01 with the six reference bounds.")

    def paste_from_clipboard(self):
        text = QApplication.clipboard().text() or ""
        if not text.strip():
            self.set_status("The clipboard holds no text.")
            return
        rows, errors = parse_block(text)
        self._fill_rows(rows, errors)

    def _fill_rows(self, rows, errors):
        if not rows:
            detail = "; ".join(errors) if errors else "no usable data"
            self.set_status(f"Paste failed: {detail}")
            if errors:
                QMessageBox.warning(self, "Nothing parsed", "\n".join(errors[:12]))
            return
        start = self.table.currentRow()
        if start < 0:
            start = self.table.rowCount()
        self.table.blockSignals(True)
        for offset, (name, bounds, extra) in enumerate(rows):
            row = start + offset
            if row >= self.table.rowCount():
                self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(name or f"DEP{row + 1:02d}"))
            for column in range(6):
                self.table.setItem(row, 1 + column, QTableWidgetItem(fmt(bounds[column])))
            self.table.setItem(row, 7, QTableWidgetItem(extra or ""))
        self.table.blockSignals(False)
        self.refresh_zone_bar()
        message = f"Pasted {len(rows)} row(s)."
        if errors:
            message += f" {len(errors)} row(s) skipped."
            QMessageBox.warning(self, "Some rows were skipped", "\n".join(errors[:12]))
        self.set_status(message)

    def import_excel(self, *_):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a workbook", "", "Excel (*.xlsx *.xlsm)",
        )
        if not path:
            return
        try:
            from openpyxl import load_workbook
            workbook = load_workbook(path, data_only=True, read_only=True)
            sheet = workbook[workbook.sheetnames[0]]
            lines = []
            for row in sheet.iter_rows(values_only=True):
                cells = ["" if value is None else str(value).strip() for value in row]
                while cells and cells[-1] == "":
                    cells.pop()
                if any(cells):
                    lines.append("\t".join(cells))
            workbook.close()
        except Exception as error:  # noqa: BLE001
            QMessageBox.critical(self, "Cannot read the workbook", f"{path}\n{error}")
            return
        rows, errors = parse_block("\n".join(lines))
        self._fill_rows(rows, errors)

    def refresh_zone_bar(self, *_):
        row = self.table.currentRow()
        if row < 0 and self.table.rowCount():
            row = 0
        if row < 0:
            self.zone_bar.set_data(None)
            return
        values = []
        for column in range(1, 7):
            item = self.table.item(row, column)
            text = item.text().strip() if item else ""
            if not is_number(text):
                self.zone_bar.set_data(None)
                return
            values.append(float(text))
        self.zone_bar.set_data(sorted(values))

    # ----------------------------------------------------------- generate

    def _read_rows(self):
        rows, errors = [], []
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 0)
            name = name_item.text().strip() if name_item else ""
            if not name:
                name = f"DEP{row + 1:02d}"
            if not valid_identifier(name):
                errors.append(
                    f"row {row + 1}: parameter name {name!r} is not a valid identifier "
                    f"(letters, digits and underscore only)"
                )
                continue
            values, ok = [], True
            for column in range(1, 7):
                item = self.table.item(row, column)
                text = item.text().strip() if item else ""
                if text == "":
                    errors.append(f"row {row + 1}: {BOUND_KEYS[column - 1]} is empty")
                    ok = False
                    break
                if not is_number(text):
                    errors.append(
                        f"row {row + 1}: {BOUND_KEYS[column - 1]} is not a number ({text})"
                    )
                    ok = False
                    break
                values.append(float(text))
            if not ok:
                continue
            if self.sort_check.isChecked():
                values = sorted(values)
            elif any(values[index] > values[index + 1] for index in range(5)):
                errors.append(
                    f"row {row + 1}: the six bounds are not ascending "
                    f"(automatic sorting is off)"
                )
                continue
            extra_item = self.table.item(row, 7)
            extra = extra_item.text().strip() if extra_item else ""
            rows.append((name, values, extra))
        return rows, errors

    def _sname(self) -> str:
        text = self.sname_edit.text().strip() or "SINDEX"
        return text if valid_identifier(text) else "SINDEX"

    def generate(self):
        rows, errors = self._read_rows()
        if errors:
            QMessageBox.warning(self, "Some rows did not pass the checks",
                                "\n".join(errors[:12]))
        if not rows:
            self.set_status("Nothing to generate: paste a bounds table first.")
            return

        sname = self._sname()
        result = build_conditions(
            rows,
            sname=sname,
            thresholds=(self.limit_inner.value(), self.limit_one.value(),
                        self.limit_two.value()),
            start_index=self.start_index.value(),
            comments=self.comment_check.isChecked(),
        )
        result.skipped = len(errors)
        self.result_edit.setPlainText(result.text)
        self.last_generation = {"parameters": result.parameters, "sname": sname}

        self.parameter_combo.blockSignals(True)
        self.parameter_combo.clear()
        self.parameter_combo.addItems(list(result.parameters))
        self.parameter_combo.blockSignals(False)
        if not self.extra_edit.text().strip():
            self.extra_edit.setText(f"{sname}=0.9")

        self.flag_count_label.setText(
            f"{len(result.parameters)} parameter(s) · {result.flag_count} flag(s)"
        )
        self.tabs.setCurrentIndex(1)
        message = f"Generated {result.flag_count} flag(s) for {len(result.parameters)} parameter(s)."
        if errors:
            message += f" {len(errors)} row(s) skipped."
        self.set_status(message)

    # -------------------------------------------------------- copy / save

    def copy_result(self):
        text = self.result_edit.toPlainText()
        if not text.strip():
            self.set_status("There is no generated text to copy yet.")
            return
        QApplication.clipboard().setText(text)
        self.set_status("Condition text copied to the clipboard.")

    def save_result(self):
        text = self.result_edit.toPlainText()
        if not text.strip():
            self.set_status("There is no generated text to save yet.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save conditions",
            f"spm_flag_conditions_{datetime.now():%Y%m%d_%H%M}.txt",
            "Text (*.txt)",
        )
        if not path:
            return
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        self.set_status(f"Saved: {path}")

    # ------------------------------------------------------------ validate

    def run_check(self):
        if not self.last_generation:
            self.set_status("Generate the conditions first.")
            return
        name = self.parameter_combo.currentText().strip()
        parameters = self.last_generation["parameters"]
        if name not in parameters:
            self.set_status("Choose a parameter that already has generated conditions.")
            return
        info = parameters[name]

        values = []
        for token in self.values_edit.text().replace(";", " ").replace(",", " ").split():
            if not is_number(token):
                QMessageBox.warning(self, "Bad input", f"Not a number: {token}")
                return
            values.append(float(token))
        if not values:
            self.set_status("Type a few measured values before validating.")
            return

        extra_values = {}
        for token in self.extra_edit.text().replace(";", " ").replace(",", " ").split():
            if "=" in token:
                key, value = token.split("=", 1)
                if key.strip() and is_number(value):
                    extra_values[key.strip()] = float(value)

        results = evaluate(values, info, extra_values)
        headers = ["Value", "Band", info.sname, "Band limit"] + list(info.flags) + ["warning"]
        self.check_table.clear()
        self.check_table.setRowCount(0)
        self.check_table.setColumnCount(len(headers))
        self.check_table.setHorizontalHeaderLabels(headers)
        widths = [56, 96, 70, 74] + [44] * len(info.flags) + [78]
        for column, width in enumerate(widths):
            self.check_table.setColumnWidth(column, width)

        dark = _dark_theme(self)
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
                QTableWidgetItem("—" if result.extra_value is None else fmt(result.extra_value)),
            )
            self.check_table.setItem(
                row, 3,
                QTableWidgetItem("—" if result.band_threshold is None else fmt(result.band_threshold)),
            )
            for offset, flag_value in enumerate(result.flags.values(), start=4):
                cell = QTableWidgetItem("—" if result.error else str(flag_value))
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.check_table.setItem(row, offset, cell)
            warning_item = QTableWidgetItem("variable missing" if result.error else str(result.warning))
            if result.error:
                warning_item.setToolTip(result.error)
            warning_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.check_table.setItem(row, len(headers) - 1, warning_item)

        self.set_status(f"Validated {len(values)} value(s) against {name}.")

    # --------------------------------------------------------------- misc

    def update_hint(self, *_):
        self.hint.setText(
            f"Flag1 guards inner (alarm when {self._sname()} is below "
            f"{fmt(self.limit_inner.value())}), Flag2 guards 0-1 sigma (below "
            f"{fmt(self.limit_one.value())}), Flag3 guards 1-2 sigma (below "
            f"{fmt(self.limit_two.value())}), Flag4 is 1 only beyond 2 sigma. "
            f"The four are OR-ed: any flag at 1 raises the warning."
        )

    def set_status(self, message: str):
        self.status.setText(message)


def _self_test() -> int:
    """Headless smoke test used by the packaging check."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    window = SPMToolboxWindow()
    window.show()
    app.processEvents()

    window.generate()
    text = window.result_edit.toPlainText()
    print("[conditions]")
    print(text)
    print()

    window.extra_edit.setText("SINDEX=0.60")
    window.values_edit.setText("22.8 23.5 19.0 27.0")
    window.run_check()
    print("[validate]")
    for row in range(window.check_table.rowCount()):
        cells = [window.check_table.item(row, column).text()
                 if window.check_table.item(row, column) else ""
                 for column in range(window.check_table.columnCount())]
        print("  " + " | ".join(cells))
    print()

    rows, errors = parse_block("DEP03\t22.1\t23.2\t24.3\t25.4\t26.5\t27.6\n")
    print("[parse]", rows, errors)
    return 0


def main() -> int:
    import sys
    if "--self-test" in sys.argv:
        return _self_test()
    app = QApplication(sys.argv)
    window = SPMToolboxWindow()
    window.show()
    return app.exec()


__all__ = ["SPMToolboxWindow", "ZoneBar", "PasteTable", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
