"""Compact classification editor shared by analytical windows."""
import re
from functools import partial

from PyQt6.QtCore import (QAbstractTableModel, QEvent, QItemSelection, QItemSelectionModel,
                          QModelIndex, QObject, QTimer, Qt)
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QLabel,
                            QVBoxLayout, QHBoxLayout, QSizePolicy, QHeaderView, QLineEdit,
                            QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QToolButton)

from .appearance import fit_window_to_screen
from .match_groups import flag_value, normalized
from .sheet import clipboard_rows
from .table_clipboard import attach_copy_feedback, copy_selection
from .table_selection import RangeSelectionTableView
from .widgets import ScriptPanel, confirm_import_matches


def confirm_partial_import(parent, matched, total, target, *, ignored=0):
    if matched == total and not ignored:
        return True
    missing = total - matched
    heading = "Current Group rows" if target == "Group rows" else "Checked spectra"
    if missing:
        verb = "has" if missing == 1 else "have"
        coverage = f"{missing:,} {verb} no match in the CSV and will stay unchanged."
    else:
        coverage = f"All {total:,} {target} matched."
    if ignored:
        subject = "1 CSV row has" if ignored == 1 else f"{ignored:,} CSV rows have"
        source = "Group" if target == "Group rows" else "the checked spectra"
        skipped = f"{subject} no match in {source} and will be skipped."
    else:
        skipped = "All CSV rows matched. None will be skipped."
    return confirm_import_matches(parent, "CSV", matched, f"{heading} ({total:,})", coverage,
                                  f"CSV rows ({matched + ignored:,})", skipped)


def _natural(value):
    return tuple(int(part) if part.isdigit() else part.casefold()
                 for part in re.split(r"(\d+)", str(value)))


class ColumnValueFilterDialog(QDialog):
    """Excel-style multi-value filter for one identity column."""
    def __init__(self, parent, title, values, selected=None):
        super().__init__(parent)
        self.setWindowTitle(f"Filter {title}")
        self.resize(330, 470)
        layout = QVBoxLayout(self)
        self.search = QLineEdit(placeholderText=f"Search {title}…")
        layout.addWidget(self.search)
        self.values = QListWidget()
        selected = set(values) if selected is None else set(selected)
        for value in values:
            item = QListWidgetItem(value or "(Blank)")
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if value in selected else Qt.CheckState.Unchecked)
            self.values.addItem(item)
        layout.addWidget(self.values, 1)
        controls = QHBoxLayout()
        all_button = QPushButton("Select All")
        none_button = QPushButton("Clear")
        all_button.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        none_button.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        controls.addWidget(all_button)
        controls.addWidget(none_button)
        controls.addStretch(1)
        layout.addLayout(controls)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.search.textChanged.connect(self._filter_items)

    def _filter_items(self, text):
        query = text.strip().casefold()
        for row in range(self.values.count()):
            item = self.values.item(row)
            item.setHidden(query not in item.text().casefold())

    def _set_all(self, state):
        for row in range(self.values.count()):
            if not self.values.item(row).isHidden():
                self.values.item(row).setCheckState(state)

    def selected_values(self):
        return tuple(self.values.item(row).data(Qt.ItemDataRole.UserRole)
                     for row in range(self.values.count())
                     if self.values.item(row).checkState() == Qt.CheckState.Checked)


class ExcelHeaderFilters(QObject):
    """Place compact filter arrows on selected table columns."""
    def __init__(self, table, columns, parent=None):
        super().__init__(parent or table)
        self.table = table
        self.header = table.horizontalHeader()
        self.columns = tuple(columns)
        self.buttons = {}
        for column in self.columns:
            button = QToolButton(self.header.viewport())
            button.setText("▾")
            button.setAutoRaise(True)
            button.setFixedSize(18, 18)
            button.setToolTip("Filter by value")
            button.clicked.connect(partial(self.open_filter, column))
            self.buttons[column] = button
        self.header.sectionResized.connect(self.position_buttons)
        self.header.sectionMoved.connect(self.position_buttons)
        self.header.installEventFilter(self)
        table.horizontalScrollBar().valueChanged.connect(self.position_buttons)
        table.model().modelReset.connect(self.position_buttons)
        QTimer.singleShot(0, self.position_buttons)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show) and watched is getattr(self, "header", None):
            self.position_buttons()
        return False

    def position_buttons(self, *_):
        count = self.table.model().columnCount() if self.table.model() is not None else 0
        for column, button in self.buttons.items():
            visible = column < count and not self.header.isSectionHidden(column)
            button.setVisible(visible)
            if visible:
                x = self.header.sectionViewportPosition(column) + self.header.sectionSize(column) - 20
                button.move(max(self.header.sectionViewportPosition(column) + 2, x), 2)
        self._mark_active()

    def _mark_active(self):
        model = self.table.model()
        for column, button in self.buttons.items():
            active = hasattr(model, "filter_for") and model.filter_for(column) is not None
            button.setStyleSheet("color:#1665c0;font-weight:700;" if active else "")

    def open_filter(self, column):
        model = self.table.model()
        if not hasattr(model, "set_column_filter"):
            return
        dialog = ColumnValueFilterDialog(self.table.window(), model.headers[column],
                                         model.distinct_values(column), model.filter_for(column))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected = dialog.selected_values()
            available = set(model.distinct_values(column))
            model.set_column_filter(column, None if set(selected) == available else selected)
            self._mark_active()


class GroupDetailsModel(QAbstractTableModel):
    headers = ('Wafer ID','Lot ID','PAD Name','Die Seq','TestFlag','Head','Mark','Group')
    uniform_selection_flags = True

    def __init__(self, controls, sources, parent=None, *, number_source_rows=True):
        super().__init__(parent)
        self.controls = controls
        self.number_source_rows = number_source_rows
        self.sources = None
        self.rows = ()
        self._source_rows = ()
        self.filters = {}
        self.identities = []
        self.set_rows(sources)
        controls.order_model.dataChanged.connect(self.refresh)
        controls.order_model.modelReset.connect(self.refresh)

    def set_rows(self, sources, rows=None):
        rows = range(len(sources)) if rows is None else rows if isinstance(rows, range) else tuple(rows)
        rows = tuple(rows)
        if self.sources is sources and self._source_rows == rows:
            return
        self.beginResetModel()
        if self.sources is not sources:
            self.sources = sources
            columns = {normalized(column): index for index, column in enumerate(sources.columns)}
            fields = (('waferid', 'wafer', 'waferno'), ('lotid', 'lot', 'lotno'),
                      ('padname', 'pad', 'slot'), ('dieseq', 'diesequence'))
            headers = [next((columns[name] for name in aliases if name in columns), None) for aliases in fields]
            self.identities = [None if column is None else sources.iloc[:, column].fillna("").astype(str).to_numpy()
                               for column in headers]
        self._source_rows = rows
        self.rows = self._filtered_rows()
        self.endResetModel()

    def _filtered_rows(self):
        rows = self._source_rows
        for column, allowed in self.filters.items():
            rows = tuple(row for row in rows
                         if str(self._value(row, column, Qt.ItemDataRole.DisplayRole)) in allowed)
        return rows

    def distinct_values(self, column):
        if not 0 <= column < len(self.headers):
            return ()
        return tuple(sorted({str(self._value(row, column, Qt.ItemDataRole.DisplayRole))
                             for row in self._source_rows},
                            key=_natural))

    def filter_for(self, column):
        return self.filters.get(column)

    def set_column_filter(self, column, values):
        self.beginResetModel()
        if values is None:
            self.filters.pop(column, None)
        else:
            self.filters[column] = frozenset(str(value) for value in values)
        self.rows = self._filtered_rows()
        self.endResetModel()

    def clear_filters(self):
        if not self.filters:
            return
        self.beginResetModel()
        self.filters.clear()
        self.rows = self._filtered_rows()
        self.endResetModel()

    def source_row(self, row):
        return self.rows[row]

    def refresh(self, *_):
        if self.filters:
            rows = self._filtered_rows()
            if rows != self.rows:
                self.beginResetModel()
                self.rows = rows
                self.endResetModel()
            elif self.rows:
                self.dataChanged.emit(self.index(0, 4), self.index(len(self.rows) - 1, 7))
        elif self.rows:
            self.dataChanged.emit(self.index(0,4),self.index(len(self.rows)-1,7))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Horizontal:
                return self.headers[section]
            return str((self.source_row(section) if self.number_source_rows else section) + 1)

    def _value(self, row, column, role=Qt.ItemDataRole.DisplayRole):
        if column < 4:
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole, Qt.ItemDataRole.ToolTipRole):
                values = self.identities[column]
                return "" if values is None or row >= len(values) else values[row]
            return None
        model = self.controls.order_model
        return model.data(model.index(row + 1, column - 4), role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        return self._value(self.source_row(index.row()), index.column(), role)

    def flags(self, index):
        value = super().flags(index)
        return value | Qt.ItemFlag.ItemIsEditable if index.column() == 4 else value

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if index.isValid() and index.column() == 4 and role == Qt.ItemDataRole.EditRole:
            try:
                text = flag_value(value)
            except ValueError:
                return False
            if text not in self.controls.test_flag_values():
                return False
            model = self.controls.order_model
            return model.setData(model.index(self.source_row(index.row())+1,0),text,role)
        return False


    flag_column = 4
    @property
    def flag_history(self):
        return self.controls.order_model.undo

    def write_flags(self, changes):
        allowed = set(self.controls.test_flag_values())
        values = {(row + 1, 0): flag_value(value) for row, value in changes.items()}
        if any(value not in allowed for value in values.values()):
            raise ValueError("Choose an existing Test Flag: " + ", ".join(sorted(allowed)))
        self.controls.order_model.edit(values)


class FlagTableView(RangeSelectionTableView):
    """Edit a single flag column in display order, retaining row identities across filters."""
    handles_copy_cut = True
    copy_headers_for_full_columns = False

    def __init__(self):
        super().__init__()
        self.horizontalHeader().sectionClicked.connect(self._header_clicked)

    def _header_clicked(self, _column):
        self.copy_headers_for_full_columns = True

    def mousePressEvent(self, event):
        # Clicking the only visible cell may leave the selection unchanged.
        self.copy_headers_for_full_columns = False
        super().mousePressEvent(event)

    def selectionChanged(self, selected, deselected):
        self.copy_headers_for_full_columns = False
        super().selectionChanged(selected, deselected)

    def _select_pasted_flags(self, changes):
        # Editing flags can hide rows, so resolve the selection after the edit.
        self.copy_headers_for_full_columns = False
        model = self.model()
        column = model.flag_column
        selection = QItemSelection()
        start = None
        for row, source in enumerate(model.rows):
            if source in changes:
                if start is None:
                    start = row
            elif start is not None:
                selection.select(model.index(start, column), model.index(row - 1, column))
                start = None
        if start is not None:
            selection.select(model.index(start, column), model.index(model.rowCount() - 1, column))
        self.clipboard_outline.clear()
        self.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def _flag_rows(self, column):
        rows = set()
        for selected in self.selectionModel().selection():
            if selected.left() != column or selected.right() != column:
                return []
            rows.update(range(selected.top(), selected.bottom() + 1))
        index = self.currentIndex()
        if not rows and index.isValid() and index.column() == column:
            rows.add(index.row())
        return sorted(rows)

    def keyPressEvent(self, event):
        if self.model() is None:
            return super().keyPressEvent(event)
        model = self.model()
        column = model.flag_column
        if event.matches(QKeySequence.StandardKey.Undo):
            model.flag_history.undo()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Redo) or (
            event.key() == Qt.Key.Key_Z and event.modifiers() ==
            (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        ):
            model.flag_history.redo()
            event.accept()
            return
        rows = self._flag_rows(column)
        if event.matches(QKeySequence.StandardKey.Copy):
            ranges = self.selectionModel().selection()
            if rows and len(ranges) > 1:
                text = "\n".join(str(model.index(row, column).data()) for row in rows)
                QApplication.clipboard().setText(text)
                self.clipboard_outline.clear()
            else:
                copy_selection(self, cell_text=getattr(model, "clipboard_cell", None),
                               include_headers=self.copy_headers_for_full_columns or not rows)
            event.accept()
            return
        cut = event.matches(QKeySequence.StandardKey.Cut)
        if cut or event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            event.accept()
            if not rows:
                return
            if cut:
                text = "\n".join(str(model.index(row, column).data()) for row in rows)
                QApplication.clipboard().setText(text)
                if QApplication.clipboard().text() != text:
                    return
            model.write_flags({model.rows[row]: "0" for row in rows})
            return
        if rows and event.matches(QKeySequence.StandardKey.Paste):
            clip = clipboard_rows(QApplication.clipboard().text())
            if clip and len(clip[0]) == 1 and normalized(clip[0][0]) == "testflag":
                clip = clip[1:]
            try:
                if any(len(row) != 1 or not row[0].strip() for row in clip):
                    raise ValueError("Paste one TestFlag column with no blank cells.")
                if len(rows) == 1:
                    rows = range(rows[0], model.rowCount())
                if len(clip) > len(rows):
                    raise ValueError("Too many TestFlags for the available visible rows or selection.")
                changes = {model.rows[row]: cell[0] for row, cell in zip(rows, clip)}
                if changes:
                    model.write_flags(changes)
                    self._select_pasted_flags(changes)
            except ValueError as error:
                QMessageBox.warning(self, "Cannot paste Test Flags", str(error))
            event.accept()
            return
        text = event.text().strip()
        if rows and re.fullmatch(r"[+-]?\d+", text):
            try:
                model.write_flags({model.rows[row]: text for row in rows})
            except ValueError as error:
                QMessageBox.warning(self, "Cannot set Test Flag", str(error))
            event.accept()
            return
        super().keyPressEvent(event)


class GroupSettingsDialog(QDialog):
    def __init__(self, owner, controls, title, *, trend=True, number_source_rows=True,
                 hint='Edit TestFlag directly. Double-click Mark or right-click selected Mark cells to assign.', **kwargs):
        super().__init__(owner, **kwargs)
        self.setWindowTitle(title)
        self.setSizeGripEnabled(True)
        self.controls = controls
        self.number_source_rows = number_source_rows
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        if not trend:
            for widget in (controls.trend_label, controls.order, controls.group_order_button,
                           controls.radius_order, controls.radius_basis):
                widget.hide()
        classification = controls.toolbar.primary
        self.set_flags_button = QPushButton('Set Test Flag…')
        if (callable(getattr(controls, 'test_flag_values', None))
                and callable(getattr(controls, 'set_test_flags', None))):
            self.flag_menu = None
            self.set_flags_button.clicked.connect(self.choose_test_flag)
        else:
            self.flag_menu = None
            self.set_flags_button.setEnabled(False)
        classification.addWidget(self.set_flags_button)
        classification.addStretch(1)
        controls.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Maximum)
        controls.layout().removeWidget(controls.status)
        layout.addWidget(controls)
        if hint:
            self.set_flags_button.setToolTip(hint)
        self.table = FlagTableView()
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_mark_menu)
        self.table.doubleClicked.connect(
            lambda index: self.show_mark_menu(self.table.visualRect(index).center()))

        self.table.setAlternatingRowColors(True)
        self.table.setVerticalScrollMode(self.table.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.script_panel = ScriptPanel("Group Script", controls.group_script, controls.apply_group_script)
        layout.addWidget(self.script_panel.beside(self.table), 1)
        controls.changed.connect(self.script_panel.refresh_script)
        self.table.setFocus()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton(controls.apply_button,QDialogButtonBox.ButtonRole.ApplyRole)
        buttons.rejected.connect(self.reject)
        if getattr(owner, 'workspace_type', None) != 'spectra_viewer':
            self.rejected.connect(controls.cancel_group_edit)
        self.rejected.connect(lambda: self.script_panel.editor.sync_script(None, discard=True))
        footer = QHBoxLayout()
        controls.status.setObjectName("tableSummary")
        for button in buttons.buttons():
            button.setMinimumWidth(88)
        footer.addWidget(controls.status,1)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        fit_window_to_screen(self,(1320,700),minimum=(650,380))

    def showEvent(self, event):
        if not event.spontaneous():
            self.controls.begin_group_edit()
        super().showEvent(event)

    def mark_menu(self, index):
        plan = self.controls.plan
        if not index.isValid() or index.column() != 6 or plan is None or not plan.mark_enabled:
            return None
        rows = (self.selected_source_rows() if self.table.selectionModel().isSelected(index)
                else {index.model().source_row(index.row())})
        menu = QMenu(self.table)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        for spec in plan.mark_values:
            action = menu.addAction(spec["name"])
            action.triggered.connect(lambda _, key=spec["id"]: self.controls.set_marks(rows, key))
        return menu

    def show_mark_menu(self, point):
        menu = self.mark_menu(self.table.indexAt(point))
        if menu is not None:
            menu.popup(self.table.viewport().mapToGlobal(point))

    def selected_source_rows(self):
        model = self.table.model()
        if model is None:
            return set()
        return {model.source_row(row)
                for selected in self.table.selectionModel().selection()
                for row in range(selected.top(), selected.bottom() + 1)}

    def choose_test_flag(self):
        if not len(self.controls.raw):
            QMessageBox.information(self, "Set Test Flag", "There are no measurement sets to assign.")
            return
        from .spectra_info_ui import TestFlagDialog
        rows = self.controls.table_rows
        if rows is None:
            rows = range(len(self.controls.raw))
        flags = self.controls.flags_frame()["TestFlag"]
        assignments = {row: int(flag_value(flags.iat[row]) or 0) for row in rows}
        values = [int(v) for v in self.controls.test_flag_values()]
        dialog = TestFlagDialog(self, values=values, assignments=assignments, group_raw=self.controls.raw)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if dialog.flag_values() != values:
                self.controls.configured_flags = dialog.flag_values()
            changes = {row: flag for row, flag in dialog.assignments.items() if flag != assignments[row]}
            if changes:
                self.controls.set_test_flag_assignments(changes)
            else:
                self.controls.refresh()
            self.table.setFocus()
        dialog.deleteLater()

    def apply_test_flag(self, value):
        rows = self.selected_source_rows()
        if rows and str(value) in self.controls.test_flag_values():
            self.controls.set_test_flags(rows, value)

    def set_rows(self, sources, rows=None):
        model = self.table.model()
        if model is None:
            model = GroupDetailsModel(self.controls, sources, self.table, number_source_rows=self.number_source_rows)
            self.table.setModel(model)
            self.header_filters = ExcelHeaderFilters(self.table, range(len(GroupDetailsModel.headers)))
            attach_copy_feedback(self.table)
            for column,width in enumerate((150,130,124,84,88,110,104)):
                self.table.setColumnWidth(column,width)
        model.set_rows(sources, rows)
        return model
