"""Batch Wafer and Site entry. Preview exactly the additions that OK will apply."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QKeySequence
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .tem_widgets import bar, button, combo


class EntryLine(QLineEdit):
    def __init__(self, dialog, row):
        super().__init__()
        self.dialog = dialog
        self.row = row
        self.setAccessibleName(f"{dialog.field} {row + 1}")
        self.textChanged.connect(dialog.preview)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.dialog.focus_row(max(0, self.row + (-1 if key == Qt.Key.Key_Up else 1)))
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            text = QApplication.clipboard().text()
            if len(text.splitlines()) > 1 or "\t" in text or "\n" in text:
                self.dialog.paste(self.row, text)
                return
        super().keyPressEvent(event)


class BatchEntry(QDialog):
    def __init__(self, owner, *, sites=False):
        super().__init__(owner)
        self.wafers = owner.layer.wafers
        self.sites = sites
        self.field = "Site" if sites else "Wafer ID"
        self.setWindowTitle("Add sites" if sites else "Add wafers")
        self.resize(528, 516 if sites else 471)
        body = QVBoxLayout(self)
        body.setContentsMargins(18, 16, 18, 16)
        body.setSpacing(10)
        if sites:
            self.scope = combo(["All wafers", "Selected wafers"])
            self.selected = QListWidget()
            self.selected.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
            self.selected.addItems(list(self.wafers))
            self.selected.setMaximumHeight(105)
            self.selected.hide()
            self.scope.currentIndexChanged.connect(lambda i: self.selected.setVisible(bool(i)))
            self.count = QSpinBox()
            self.count.setRange(1, 100)
            self.count.setValue(3)
            self.count.setMinimumWidth(68)
            bar(body, "Apply to", self.scope, None, "Pictures per site", self.count)
            body.addWidget(self.selected)
            self.scope.currentIndexChanged.connect(self.preview)
            self.selected.itemSelectionChanged.connect(self.preview)
            self.count.valueChanged.connect(self.preview)
        bar(
            body,
            QLabel("Site list" if sites else "Wafer list", objectName="panelTitle"),
            None,
            button("Paste column", self.paste_column),
        )
        body.addWidget(QLabel("One value per row. Press Enter for the next row or paste an Excel column."))
        self.table = table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels([self.field, "Status"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.setColumnWidth(1, 165)
        table.verticalHeader().setDefaultSectionSize(34)
        table.verticalHeader().setMinimumWidth(38)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setMinimumHeight(190)
        dark = self.palette().base().color().lightness() < 128
        self.colors = ("#60D5B8", "#FFBB77") if dark else ("#087562", "#9B5710")
        table.setStyleSheet(
            "QTableWidget {gridline-color: rgba(130,140,160,82);}"
            "QLineEdit {background:transparent; border:none; border-radius:0; margin:0; padding:0 10px;}"
            "QLineEdit:focus {background:rgba(65,124,238,24);border:1px solid #4786ED; padding:0 9px;}"
        )
        body.addWidget(table, 1)
        self.summary = QLabel()
        self.submit = button("Add sites" if sites else "Add wafers", self.accept, True)
        bar(body, self.summary, None, button("Cancel", self.reject), self.submit)
        self.ensure_rows(8)
        table.cellWidget(0, 0).setPlaceholderText("e.g. (5,0)" if sites else "e.g. XLM001#01")
        self.preview()
        self.focus_row(0)

    def ensure_rows(self, size):
        for i in range(self.table.rowCount(), size):
            self.table.insertRow(i)
            self.table.setCellWidget(i, 0, EntryLine(self, i))
            self.table.setItem(i, 1, QTableWidgetItem())

    def focus_row(self, i):
        self.ensure_rows(i + 1)
        self.table.scrollToItem(self.table.item(i, 1))
        line = self.table.cellWidget(i, 0)
        line.setFocus()
        line.selectAll()

    def paste_column(self):
        first = next(
            (i for i in range(self.table.rowCount()) if not self.table.cellWidget(i, 0).text().strip()),
            self.table.rowCount(),
        )
        self.paste(first, QApplication.clipboard().text())

    def paste(self, start, text):
        rows = [value.strip() for value in text.splitlines() if value.strip()]
        if not rows:
            return
        if any("\t" in value for value in rows):
            self.summary.setText("Paste just one column at a time.")
            return
        # Keep any later entries rather than overwriting them with a long paste.
        tail = [self.table.cellWidget(i, 0).text() for i in range(start + 1, self.table.rowCount())]
        while tail and not tail[-1]:
            tail.pop()
        self.ensure_rows(start + len(rows) + len(tail) + 1)
        for i, value in enumerate(rows + tail, start):
            line = self.table.cellWidget(i, 0)
            line.blockSignals(True)
            line.setText(value)
            line.blockSignals(False)
        self.preview()
        self.focus_row(start + len(rows))

    def preview(self):
        self.additions = []
        targets = []
        if self.sites:
            ids = {item.text() for item in self.selected.selectedItems()}
            targets = [w for w in self.wafers if not self.scope.currentIndex() or w in ids]
        seen = set()
        for i in range(self.table.rowCount()):
            value = self.table.cellWidget(i, 0).text().strip()
            status = self.table.item(i, 1)
            new = False
            if not value:
                message = ""
            elif value in seen:
                message = "Duplicate · skipped"
            elif not self.sites:
                new = value not in self.wafers
                message = "New" if new else "Already exists"
                if new:
                    self.additions.append(value)
            elif not targets:
                message = "Select wafers"
            else:
                missing = [w for w in targets if value not in self.wafers[w]]
                new = bool(missing)
                existing = len(targets) - len(missing)
                message = f"{len(missing)} new" if new else "Already exists"
                if new and existing:
                    message += f", {existing} {'exists' if existing == 1 else 'exist'}"
                self.additions.extend((w, value) for w in missing)
            seen.add(value)
            status.setText(message)
            status.setForeground(QColor(self.colors[0 if new else 1]))
        total = len(self.additions)
        self.submit.setEnabled(bool(total))
        if self.sites and not targets:
            self.summary.setText("Select at least one wafer.")
        elif self.sites:
            pictures = total * self.count.value()
            self.summary.setText(
                f"{total} new site{'s' if total != 1 else ''}   ·   {pictures} picture{'s' if pictures != 1 else ''}"
            )
        else:
            self.summary.setText(f"{total} new wafer" + ("s" if total != 1 else ""))
