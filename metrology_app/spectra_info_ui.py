"""Spectra Info tables and local Test Flag assignment."""
import csv
from pathlib import Path
import re

import pandas as pd
from PyQt6.QtCore import Qt, QSignalBlocker
from PyQt6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFileDialog,
                            QHeaderView, QHBoxLayout, QLabel, QListWidgetItem,
                            QMainWindow, QMessageBox, QMenu, QPushButton, QTabWidget, QTreeWidget, QTreeWidgetItem,
                            QStyledItemDelegate, QVBoxLayout, QWidget)

from .appearance import fit_window_to_screen
from .group_settings_ui import FlagTableView, confirm_partial_import
from .settings import apply_theme
from .spectra_info import INFO_COLUMNS, REQUIRED_REPORT_COLUMNS
from .table_clipboard import attach_copy_feedback
from .table_selection import RangeSelectionTableView
from .widgets import CheckableListWidget, selection_history_button


def _excel_time(value):
    # Match the company CSV's leading tab so Excel keeps all 17 digits.
    return "" if pd.isna(value) or not value else "\t" + str(value)


def _excel_frame(frame):
    if "Time" in frame:
        return frame.assign(Time=frame["Time"].map(_excel_time))
    return frame


class SpectraInfoWindow(QMainWindow):
    def __init__(self, viewer):
        super().__init__(viewer, Qt.WindowType.Window)
        from .matching_window import DataFrameModel
        owner = self

        class InfoModel(DataFrameModel):
            flag_history = viewer.edit_history

            @property
            def flag_column(self):
                return self.frame.columns.get_loc("Test Flag") if "Test Flag" in self.frame else -1

            @property
            def rows(self):
                return owner.result.spectrum_keys if owner.result is not None else ()

            def write_flags(self, changes):
                if owner.problems or owner.result is None:
                    return
                if not all(re.fullmatch(r"[+-]?\d+", str(value).strip()) for value in changes.values()):
                    raise ValueError("Test Flag must be an integer.")
                viewer.set_test_flags({key: int(value) for key, value in changes.items()})

            def clipboard_cell(self, row, column):
                value = self.frame.iat[row, column]
                if self.frame.columns[column] == "Time":
                    return _excel_time(value)
                return "" if pd.isna(value) else value

            def flags(self, index):
                flags = super().flags(index)
                if index.isValid() and self.frame.columns[index.column()] == "Test Flag":
                    flags |= Qt.ItemFlag.ItemIsEditable
                return flags

            def data(self, index, role=Qt.ItemDataRole.DisplayRole):
                if role == Qt.ItemDataRole.EditRole and index.isValid():
                    return str(self.frame.iat[index.row(), index.column()])
                return super().data(index, role)

            def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
                if (role != Qt.ItemDataRole.EditRole or not index.isValid()
                        or not self.flags(index) & Qt.ItemFlag.ItemIsEditable):
                    return False
                if owner.problems or not 0 <= index.row() < len(self.rows):
                    return False
                try:
                    self.write_flags({self.rows[index.row()]: value})
                except ValueError as error:
                    owner.status.setText(str(error))
                    return False
                return True
        self.viewer = viewer
        viewer.add_edit_history_actions(self)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Spectra Info")
        fit_window_to_screen(self, (1250, 730), minimum=(750, 450))
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(QLabel("Spectra Info", objectName="brand"))
        self.status = QLabel(objectName="muted")
        self.status.setWordWrap(True)
        heading.addWidget(self.status)
        tools.addLayout(heading, 1)
        self.columns_button = QPushButton("Choose Columns…", objectName="spectraInfoChooseColumns")
        self.columns_button.clicked.connect(self.open_column_picker)
        self.copy_button = QPushButton("Copy Table")
        self.load_button = QPushButton("Load Spectra Info…")
        self.load_button.setToolTip("Match CSV rows to checked spectra. Measurement columns apply to this "
                                    "session only. Test Flags are updated if present.")
        self.load_button.clicked.connect(self.choose_load)
        tools.addWidget(self.load_button)
        self.export_button = QPushButton("Export CSV…", objectName="primary")
        self.copy_button.clicked.connect(self.copy_table)
        self.export_button.clicked.connect(self.choose_export)
        tools.addWidget(self.copy_button)
        self.export_lot_button = QPushButton("Export CSV by Lot…")
        self.export_lot_button.setToolTip("Save the current tab as one CSV per visible Lot ID.")
        self.export_lot_button.clicked.connect(self.choose_export_by_lot)
        tools.addWidget(self.export_lot_button)
        tools.addWidget(self.export_button)
        layout.addLayout(tools)
        sync = QHBoxLayout()
        sync.setSpacing(6)
        self.to_group_button = QPushButton("Apply TestFlag to Group", objectName="subtle")
        self.from_group_button = QPushButton("Copy TestFlag from Group", objectName="subtle")
        self.to_group_button.setToolTip("Save the displayed spectra's Test Flags to this viewer's Groups.")
        self.to_group_button.clicked.connect(self._apply_to_group)
        self.from_group_button.clicked.connect(self._copy_from_group)
        for button in (self.to_group_button, self.from_group_button):
            button.setMinimumHeight(32)
            sync.addWidget(button)
        sync.addSpacing(4)
        self.undo_button = selection_history_button(False, "Undo")
        self.redo_button = selection_history_button(True, "Redo")
        for button, action in ((self.undo_button, self.undo_action), (self.redo_button, self.redo_action)):
            button.clicked.connect(action.trigger)
            button.setEnabled(action.isEnabled())
            action.enabledChanged.connect(button.setEnabled)
            button.setToolTip(f"{button.accessibleName()} ({action.shortcut().toString()})")
            sync.addWidget(button)
        self.flag_warning = QLabel(objectName="warning")
        self.flag_warning.setWordWrap(True)
        self.flag_warning.setStyleSheet("QLabel#warning { padding: 4px 9px; font-size: 12px; font-weight: 600; }")
        self.flag_warning.setToolTip("Copy restores only flags previously applied in this Spectra Viewer. "
                                     "Apply saves the visible Test Flags to Group.")
        sync.addStretch(1)
        sync.addWidget(self.flag_warning, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(sync)
        self.tabs = QTabWidget()
        self.tabs.tabBar().setExpanding(False)
        self.columns_button.setStyleSheet("QPushButton { font-size: 12px; padding: 4px 9px; margin-bottom: 4px; }")
        self.tabs.setCornerWidget(self.columns_button)
        self.models, self.tables = [], []
        self.column_picker = None
        for tab, title in enumerate(("Spectra Info", "With Test Flag", "XY")):
            table = FlagTableView() if tab == 1 else RangeSelectionTableView()
            table.copy_headers_for_full_columns = True
            model = InfoModel(parent=self)
            table.setModel(model)
            table.setAlternatingRowColors(True)
            table.setSortingEnabled(False)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            table.horizontalHeader().setDefaultSectionSize(135)
            header = table.horizontalHeader()
            header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            header.customContextMenuRequested.connect(
                lambda point, i=tab, h=header: self.build_column_menu(
                    i, h.logicalIndexAt(point), header=True).exec(h.mapToGlobal(point)))
            table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            table.customContextMenuRequested.connect(
                lambda point, i=tab, t=table: self.build_column_menu(i, t.indexAt(point).column()).exec(t.viewport().mapToGlobal(point)))
            attach_copy_feedback(table)
            self.models.append(model)
            self.tables.append(table)
            self.tabs.addTab(table, title)
        layout.addWidget(self.tabs, 1)
        self.issues = QTreeWidget()
        self.issues.setHeaderLabels(["Matching issues — export/copy blocked until resolved"])
        self.issues.setMaximumHeight(170)
        self.issues.setRootIsDecorated(False)
        layout.addWidget(self.issues)
        self.row_summary = QLabel(objectName="muted")
        self.row_summary.setToolTip("Total loaded spectra and rows displayed in Spectra Info.")
        self.statusBar().addPermanentWidget(self.row_summary)
        apply_theme(self)
        self.refresh()
        viewer.edit_history.indexChanged.connect(self._sync_flag_cells)

    def _sync_flag_cells(self):
        """Update the column in place so the queued report refresh keeps the selection."""
        model = self.models[1]
        if self.problems or not model.rows or model.flag_column < 0:
            return
        flags = [self.viewer.test_flags.get(key, 0) for key in model.rows]
        if model.frame["Test Flag"].tolist() != flags:
            model.frame["Test Flag"] = flags
            model.dataChanged.emit(model.index(0, model.flag_column),
                                   model.index(model.rowCount() - 1, model.flag_column))
        self._update_flag_status()

    def _apply_to_group(self):
        self.refresh()
        if self.to_group_button.isEnabled():
            self.viewer.group_options.apply_test_flags(
                {key: self.viewer.test_flags.get(key, 0) for key in self.result.spectrum_keys})
            self.refresh()

    def _copy_from_group(self):
        self.refresh()
        if self.from_group_button.isEnabled():
            self.viewer.set_test_flags(self._flag_differences)
            self.refresh()

    def _update_flag_status(self):
        keys = self.result.spectrum_keys if not self.problems else ()
        applied = self.viewer.group_options.applied_test_flags()
        self._flag_differences = {key: applied[key] for key in keys
                                  if key in applied and applied[key] != self.viewer.test_flags.get(key, 0)}
        missing = [key for key in keys if key not in applied]
        pending = sum(bool(self.viewer.test_flags.get(key)) for key in missing)
        count = len(self._flag_differences)
        self.to_group_button.setEnabled(bool(count or missing))
        self.from_group_button.setEnabled(bool(count))
        if count:
            hint = f"Restore {count:,} differing Test Flags from this viewer's applied Group settings."
        elif self.problems:
            hint = "Resolve the matching issues before copying Test Flags."
        elif not keys:
            hint = "Check spectra to display rows first."
        elif len(missing) == len(keys):
            hint = "No applied Group values for these rows. Apply Group settings in this Spectra Viewer first."
        else:
            hint = "All available applied Group values already match the displayed Test Flags."
        self.from_group_button.setToolTip(hint)
        messages = []
        if count:
            messages.append(f"{count:,} TestFlag mismatch" + ("es" if count != 1 else ""))
        if pending:
            messages.append(f"{pending:,} without an applied Group value")
            if not count:
                messages.append("Copy unavailable")
        self.flag_warning.setText(" · ".join(messages))
        self.flag_warning.setVisible(bool(messages))

    def refresh(self):
        try:
            self.result = self.viewer.spectra_info()
            frames = (self.result.without_flags, self.result.with_flags, self.result.xy)
            problems = self.result.issues
        except ValueError as error:
            self.result = None
            frames, problems = (pd.DataFrame(), pd.DataFrame(), pd.DataFrame()), (str(error),)
        self.source_columns = [tuple(frame.columns) for frame in frames]
        if self.result is not None:
            self.source_columns[0] = (*INFO_COLUMNS, *self.result.available_reference_columns)
        for tab, (model, table, frame) in enumerate(zip(self.models, self.tables, frames)):
            frame = frame.drop(columns=list(self.viewer.info_deleted_columns[tab]), errors="ignore")
            if not model.frame.equals(frame):
                model.set_frame(frame)
            signature = "|".join(frame.columns)
            if table.property("spectraInfoColumns") != signature:
                widths = {"Time": 185, "Die Seq": 70, "Tool SN": 90, "Type": 90,
                          "Relative Column": 110, "Relative Row": 110, "Test Flag": 80,
                          "FIELD X": 90, "FIELD Y": 90, "X(mm)": 110, "Y(mm)": 110}
                for column, name in enumerate(frame.columns):
                    table.setColumnWidth(column, widths.get(name, 135))
                table.setProperty("spectraInfoColumns", signature)
            # Invalid pairings must not be copied through Ctrl+C either.
            table.setEnabled(not problems)
        self.problems = problems
        self._update_flag_status()
        self.issues.clear()
        for issue in problems:
            self.issues.addTopLevelItem(QTreeWidgetItem([issue]))
        self.issues.setVisible(bool(problems))
        self.copy_button.setEnabled(not problems)
        self.export_button.setEnabled(not problems)
        self.export_lot_button.setEnabled(not problems and not frames[0].empty)
        order = ("original Raw Data order" if self.result is not None and self.result.raw_order
                 else "natural Wafer / Lot / PAD / Die / Time order")
        self.row_summary.setText(f"{len(self.viewer.catalog.spectra):,} total rows · {len(frames[0]):,} visible")
        self.status.setText(order
                            + (" · CSV values (session only)" if self.viewer._imported_info else "")
                            + (f" · {len(problems)} matching issues" if problems else ""))

    def build_column_menu(self, tab, column, *, header=False):
        menu = QMenu(self)
        frame = self.models[tab].frame
        if 0 <= column < len(frame.columns):
            selected = [index.column() for index in self.tables[tab].selectionModel().selectedColumns()]
            columns = sorted(selected) if column in selected else [column]
            names = [frame.columns[i] for i in columns if frame.columns[i] not in REQUIRED_REPORT_COLUMNS]
            if names:
                menu.addAction("Delete Column" if len(names) == 1 else "Delete Columns",
                               lambda: self.viewer.delete_info_columns(tab, names))
            if header:
                copy = menu.addAction("Copy Column" if len(columns) == 1 else "Copy Columns",
                                      lambda: self._copy_frame(frame.iloc[:, columns]))
                copy.setEnabled(not self.problems)
        hidden = self.viewer.info_deleted_columns[tab]
        if hidden:
            restore = menu.addMenu("Restore Columns")
            restore.addAction("Restore All Columns", lambda: self.viewer.restore_info_columns(tab, hidden))
            restore.addSeparator()
            for name in sorted(hidden, key=str.casefold):
                restore.addAction(name, lambda _checked=False, column=name: self.viewer.restore_info_columns(tab, (column,)))
        menu.addAction("Choose Columns…", self.open_column_picker)
        menu.addSeparator()
        menu.addAction(self.undo_action)
        menu.addAction(self.redo_action)
        return menu

    def open_column_picker(self):
        if self.column_picker is not None:
            self.column_picker.raise_()
            return self.column_picker
        dialog = self.column_picker = QDialog(self, objectName="spectraInfoColumnPicker")
        dialog.setWindowTitle("Choose Spectra Info columns")
        layout = QVBoxLayout(dialog)
        tabs = QTabWidget()
        lists = {}
        visible = {tab: set(self.models[tab].frame.columns) for tab in (0, 2)}
        for tab in (0, 2):
            choices = CheckableListWidget()
            for name in dict.fromkeys(self.source_columns[tab]):
                item = QListWidgetItem(name)
                if name in REQUIRED_REPORT_COLUMNS:
                    item.setCheckState(Qt.CheckState.Checked)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                    item.setToolTip("Required column")
                else:
                    item.setCheckState(Qt.CheckState.Checked if name in visible[tab] else Qt.CheckState.Unchecked)
                choices.addItem(item)
            tabs.addTab(choices, self.tabs.tabText(tab))
            lists[tab] = choices
        tabs.setCurrentIndex(int(self.tabs.currentIndex() == 2))
        layout.addWidget(tabs, 1)

        def set_column_checks(state):
            choices = tabs.currentWidget()
            with QSignalBlocker(choices):
                for row in range(choices.count()):
                    item = choices.item(row)
                    if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                        item.setCheckState(state)

        actions = QHBoxLayout()
        for label, state, tip in (
            ("All", Qt.CheckState.Checked, "Select all columns on this tab"),
            ("None", Qt.CheckState.Unchecked, "Keep only the required columns on this tab"),
        ):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.setToolTip(tip)
            button.clicked.connect(lambda _checked, state=state: set_column_checks(state))
            actions.addWidget(button)
        actions.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        actions.addWidget(buttons)
        layout.addLayout(actions)

        def finished(code):
            self.column_picker = None
            if code == QDialog.DialogCode.Accepted:
                hidden = [set(names) for names in self.viewer.info_deleted_columns]
                included = set(self.viewer.info_included_columns)
                for tab, choices in lists.items():
                    for row in range(choices.count()):
                        item = choices.item(row)
                        name = item.text()
                        checked = item.checkState() == Qt.CheckState.Checked
                        if checked == (name in visible[tab]):
                            continue
                        if checked:
                            hidden[tab].discard(name)
                            if tab == 0:
                                included.add(name)
                        else:
                            hidden[tab].add(name)
                self.viewer.set_info_columns(hidden, included=included)
            if not self.viewer.info_columns_configured:
                self.viewer.info_columns_configured = True
                self.viewer.stateChanged.emit()
            dialog.deleteLater()

        dialog.finished.connect(finished)
        fit_window_to_screen(dialog, (540, 495), minimum=(350, 300))
        dialog.open()
        return dialog

    def table_frame(self):
        self.refresh()
        if self.problems:
            raise ValueError("Resolve the Spectra Info matching issues before exporting or copying.")
        return self.models[self.tabs.currentIndex()].frame.copy()

    def copy_table(self):
        self._copy_frame(self.table_frame())

    @staticmethod
    def _copy_frame(frame):
        QApplication.clipboard().setText(_excel_frame(frame).to_csv(sep="\t", index=False, lineterminator="\n"))

    def export_csv(self, path):
        frame = _excel_frame(self.table_frame())
        frame.to_csv(path, index=False, encoding="utf-8-sig", lineterminator="\n")

    def export_csv_by_lot(self, directory, base_name="Spectra_Info"):
        frame = _excel_frame(self.table_frame())
        if frame.empty:
            raise ValueError("No visible rows to export.")
        paths = []
        for lot, rows in frame.groupby("Lot ID", sort=False, dropna=False):
            name = "" if pd.isna(lot) else str(lot)
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:96] or "No_Lot"
            stem = f"{base_name}_{name}"
            path = Path(directory) / f"{stem}.csv"
            number = 1
            while path.exists():
                number += 1
                path = Path(directory) / f"{stem}_{number}.csv"
            rows.to_csv(path, mode="x", index=False, encoding="utf-8-sig", lineterminator="\n")
            paths.append(path)
        return paths

    def choose_export_by_lot(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export CSV by Lot — Lot ID will be appended", "Spectra_Info.csv", "CSV (*.csv)",
            options=QFileDialog.Option.DontConfirmOverwrite)
        if filename:
            target = Path(filename)
            directory = target.parent
            base_name = target.stem if target.suffix.lower() == ".csv" else target.name
            try:
                paths = self.export_csv_by_lot(directory, base_name)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Spectra Info export failed", str(error))
            else:
                self.statusBar().showMessage(f"Exported {len(paths)} lot files to {directory}", 10000)

    def load_csv(self, path):
        result = self.viewer.load_spectra_info(path, parent=self)
        if result is None:
            return
        count, has_flags = result
        if not self.isVisible():
            self.refresh()
        self.tabs.setCurrentIndex(int(has_flags))
        self.statusBar().showMessage(f"Loaded {count:,} matched rows from {path}", 10000)

    def choose_load(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load Spectra Info", "", "CSV (*.csv)")
        if path:
            try:
                self.load_csv(path)
            except (OSError, ValueError, csv.Error) as error:
                QMessageBox.warning(self, "Cannot load Spectra Info", str(error))

    def choose_export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Spectra Info", "Spectra_Info.csv", "CSV (*.csv)")
        if path:
            try:
                self.export_csv(path)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Spectra Info export failed", str(error))


class _FlagValueDelegate(QStyledItemDelegate):
    def displayText(self, value, locale):
        return "0 (Fallback)" if value == "0" else super().displayText(value, locale)


class TestFlagDialog(QDialog):
    """Edit flag definitions locally. Row assignments belong in Group settings."""
    def __init__(self, parent, *, values=None, assignments=None, group_raw=None):
        super().__init__(parent)
        self.setWindowTitle("Set Test Flag")
        self.resize(460, 350)
        self.group_raw = group_raw
        self.assignments = dict(parent.test_flags if assignments is None else assignments)
        if values is None:
            values = parent.test_flag_values
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        layout.addWidget(QLabel("Test Flag values", objectName="brand"))
        hint = QLabel("Double-click a value to change it for all matching rows.", objectName="muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.values = QTreeWidget(objectName="testFlagValues")
        self.values.setItemDelegate(_FlagValueDelegate(self.values))
        self.values.setHeaderHidden(True)
        self.values.setAccessibleName("Test Flag values")
        self.values.setRootIsDecorated(False)
        self.values.setAlternatingRowColors(True)
        self.values.setEditTriggers(QTreeWidget.EditTrigger.DoubleClicked | QTreeWidget.EditTrigger.EditKeyPressed)
        for value in dict.fromkeys((*values, *self.assignments.values())):
            self.add_value(value)
        layout.addWidget(self.values, 1)
        value_bar = QHBoxLayout()
        self.add_flag_button = QPushButton("Add Flag")
        self.delete_flag_button = QPushButton("Delete Flag")
        self.add_flag_button.clicked.connect(self.add_flag)
        self.delete_flag_button.clicked.connect(self.delete_flag)
        value_bar.addWidget(self.add_flag_button)
        value_bar.addWidget(self.delete_flag_button)
        value_bar.addStretch()
        self.load_flags_button = QPushButton("Load TestFlag…")
        self.load_flags_button.setToolTip("Match a Spectra Info CSV to source rows and load only Test Flags.")
        self.load_flags_button.clicked.connect(self.choose_flag_csv)
        value_bar.addWidget(self.load_flags_button)
        layout.addLayout(value_bar)
        self.load_status = QLabel(objectName="muted")
        self.load_status.hide()
        layout.addWidget(self.load_status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Apply).setObjectName("primary")
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.values.itemChanged.connect(self.rename_flag)
        self.values.currentItemChanged.connect(self._update_delete_button)
        self._update_delete_button()
        apply_theme(self)

    def choose_flag_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load TestFlag from Spectra Info", "", "CSV (*.csv)")
        if path:
            try:
                self.load_test_flags(path)
            except (ValueError, OSError, csv.Error) as error:
                QMessageBox.warning(self, "Cannot load TestFlag", str(error))

    def load_test_flags(self, path):
        from .spectra_info import group_test_flags_from_csv, load_spectra_info_csv

        if self.group_raw is not None:
            rows = list(self.assignments)
            matched, ignored = group_test_flags_from_csv(path, self.group_raw.iloc[rows])
            updates = {rows[i]: value for i, value in matched.items()}
            total, target = len(rows), "Group rows"
        else:
            report = self.parent().spectra_info()
            matched, ignored = load_spectra_info_csv(path, report)
            if "Test Flag" not in matched:
                raise ValueError("Missing Test Flag column. Export the With Test Flag tab in Spectra Info.")
            updates = matched["Test Flag"].to_dict()
            total, target = len(report.spectrum_keys), "checked spectra"
        if not confirm_partial_import(self, len(updates), total, target, ignored=ignored):
            return
        self.assignments.update(updates)
        known = set(self.flag_values())
        for value in dict.fromkeys(updates.values()):
            if value not in known:
                self.add_value(value)
        self.load_status.setText(f"Matched {len(updates):,} rows · Click Apply to confirm Test Flags")
        self.load_status.show()

    def _update_delete_button(self):
        item = self.values.currentItem()
        self.delete_flag_button.setEnabled(item is not None and item.data(0, Qt.ItemDataRole.UserRole) != 0)

    def flag_values(self):
        return [self.values.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) for i in range(self.values.topLevelItemCount())]

    def add_value(self, value):
        item = QTreeWidgetItem([str(value)])
        item.setData(0, Qt.ItemDataRole.UserRole, value)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        self.values.addTopLevelItem(item)
        return item

    def add_flag(self):
        value = 1
        while value in self.flag_values():
            value += 1
        self.values.setCurrentItem(self.add_value(value))

    def delete_flag(self):
        item = self.values.currentItem()
        if item is None or item.data(0, Qt.ItemDataRole.UserRole) == 0:
            return
        old = item.data(0, Qt.ItemDataRole.UserRole)
        self.values.takeTopLevelItem(self.values.indexOfTopLevelItem(item))
        self.assignments = {key: 0 if value == old else value for key, value in self.assignments.items()}

    def rename_flag(self, item, column):
        if column != 0:
            return
        old = item.data(0, Qt.ItemDataRole.UserRole)
        try:
            value = int(item.text(0).strip())
            if value != old and value in self.flag_values():
                raise ValueError()
        except ValueError:
            blocker = QSignalBlocker(self.values)
            item.setText(0, str(old))
            del blocker
            QMessageBox.warning(self, "Test Flag", "Use a unique integer Test Flag.")
            return
        blocker = QSignalBlocker(self.values)
        item.setData(0, Qt.ItemDataRole.UserRole, value)
        item.setText(0, str(value))
        if old == 0 and value != 0:
            # Viewer flags are sparse. Group settings already supplies every eligible row.
            if self.group_raw is None:
                viewer = self.parent()
                for row in viewer.spectra_group_rows():
                    self.assignments.setdefault(viewer.catalog.spectra[row].key, 0)
            self.add_value(0)
        del blocker
        self._update_delete_button()
        self.assignments = {key: value if current == old else current for key, current in self.assignments.items()}
