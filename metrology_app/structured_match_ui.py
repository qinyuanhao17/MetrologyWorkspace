"""Qt editor for :mod:`metrology_app.structured_match` profiles."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

from .structured_match import (
    DUPLICATE_POLICIES,
    EXACT,
    FUZZY,
    FieldMapping,
    MatchOptions,
    MatchProfile,
    ValueAliasRule,
    load_match_profile,
    save_match_profile,
    split_values,
    suggest_profile,
)


class StructuredMatchDialog(QDialog):
    """Edit column mappings, fuzzy options and business value aliases."""

    def __init__(self, left_columns, right_columns, *, left_title="Results",
                 right_title="REF", profile: MatchProfile | None = None, parent=None):
        super().__init__(parent)
        self.left_columns = [str(column) for column in left_columns]
        self.right_columns = [str(column) for column in right_columns]
        self.left_title = str(left_title)
        self.right_title = str(right_title)
        self.setWindowTitle("Structured Match")
        self.resize(1040, 760)
        self._build_ui()
        self._populate(profile or suggest_profile(self.left_columns, self.right_columns))

    def _build_ui(self):
        layout = QVBoxLayout(self)
        intro = QLabel(
            "All field mappings are combined with AND. Empty keys never match. "
            "Exact keeps case and punctuation; Fuzzy uses the options below. "
            "Save the configuration as JSON to reuse it in Archive Builder or SPMToolBOX."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("Profile name"))
        self.name_edit = QLineEdit("Custom match")
        name_row.addWidget(self.name_edit, 1)
        self.load_button = QPushButton("Load JSON…")
        self.save_button = QPushButton("Save JSON…")
        name_row.addWidget(self.load_button)
        name_row.addWidget(self.save_button)
        layout.addLayout(name_row)

        layout.addWidget(QLabel(f"Field mappings: {self.left_title} ↔ {self.right_title}"))
        self.mapping_table = QTableWidget(0, 3)
        self.mapping_table.setHorizontalHeaderLabels([
            f"{self.left_title} column", f"{self.right_title} column", "Mode",
        ])
        self.mapping_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.mapping_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.mapping_table.setColumnWidth(2, 100)
        self.mapping_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.mapping_table, 3)
        mapping_buttons = QHBoxLayout()
        self.add_mapping_button = QPushButton("Add mapping")
        self.remove_mapping_button = QPushButton("Remove mapping")
        self.suggest_button = QPushButton("Auto suggest")
        mapping_buttons.addWidget(self.add_mapping_button)
        mapping_buttons.addWidget(self.remove_mapping_button)
        mapping_buttons.addWidget(self.suggest_button)
        mapping_buttons.addStretch(1)
        layout.addLayout(mapping_buttons)

        options_row = QHBoxLayout()
        self.case_check = QCheckBox("Ignore case")
        self.spaces_check = QCheckBox("Ignore spaces")
        self.separators_check = QCheckBox("Ignore separators  _ - . / \\ ( ) [ ]")
        self.numeric_check = QCheckBox("Numeric equivalence  1 = 1.0 = 01")
        for widget in (self.case_check, self.spaces_check, self.separators_check, self.numeric_check):
            options_row.addWidget(widget)
        options_row.addStretch(1)
        layout.addLayout(options_row)

        alias_label = QLabel(
            "Value equivalence rules (fuzzy fields only). Separate alternatives with |, "
            "for example left array and right array1|array(1)."
        )
        alias_label.setWordWrap(True)
        layout.addWidget(alias_label)
        self.alias_table = QTableWidget(0, 3)
        self.alias_table.setHorizontalHeaderLabels([
            "Field mapping", f"{self.left_title} value(s)", f"{self.right_title} value(s)",
        ])
        self.alias_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.alias_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.alias_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.alias_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.alias_table, 2)
        alias_buttons = QHBoxLayout()
        self.add_alias_button = QPushButton("Add value rule")
        self.remove_alias_button = QPushButton("Remove value rule")
        alias_buttons.addWidget(self.add_alias_button)
        alias_buttons.addWidget(self.remove_alias_button)
        alias_buttons.addStretch(1)
        layout.addLayout(alias_buttons)

        duplicate_row = QHBoxLayout()
        duplicate_row.addWidget(QLabel("When several REF rows match"))
        self.duplicate_combo = QComboBox()
        self.duplicate_combo.addItem("Merge compatible rows only (leave conflicts unmatched)", "merge")
        self.duplicate_combo.addItem("Leave the row unmatched (ambiguous)", "error")
        duplicate_row.addWidget(self.duplicate_combo)
        duplicate_row.addStretch(1)
        layout.addLayout(duplicate_row)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Use configuration")
        layout.addWidget(self.buttons)

        self.add_mapping_button.clicked.connect(self.add_mapping)
        self.remove_mapping_button.clicked.connect(self.remove_mapping)
        self.suggest_button.clicked.connect(self.auto_suggest)
        self.add_alias_button.clicked.connect(self.add_alias)
        self.remove_alias_button.clicked.connect(self.remove_alias)
        self.load_button.clicked.connect(self.load_profile)
        self.save_button.clicked.connect(self.save_profile)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)

    def _combo(self, values, current=""):
        combo = QComboBox()
        combo.addItems([str(value) for value in values])
        if current and str(current) in values:
            combo.setCurrentText(str(current))
        return combo

    def add_mapping(self, mapping: FieldMapping | None = None):
        mapping = mapping or FieldMapping(
            self.left_columns[0] if self.left_columns else "",
            self.right_columns[0] if self.right_columns else "",
            FUZZY,
        )
        row = self.mapping_table.rowCount()
        self.mapping_table.insertRow(row)
        left = self._combo(self.left_columns, mapping.left_column)
        right = self._combo(self.right_columns, mapping.right_column)
        mode = QComboBox()
        mode.addItem("Exact", EXACT)
        mode.addItem("Fuzzy", FUZZY)
        mode.setCurrentIndex(1 if mapping.mode == FUZZY else 0)
        self.mapping_table.setCellWidget(row, 0, left)
        self.mapping_table.setCellWidget(row, 1, right)
        self.mapping_table.setCellWidget(row, 2, mode)
        left.currentTextChanged.connect(self._rebuild_alias_mapping_choices)
        right.currentTextChanged.connect(self._rebuild_alias_mapping_choices)
        self._rebuild_alias_mapping_choices()

    def remove_mapping(self):
        row = self.mapping_table.currentRow()
        if row < 0:
            row = self.mapping_table.rowCount() - 1
        if row < 0:
            return
        self.mapping_table.removeRow(row)
        for alias_row in range(self.alias_table.rowCount() - 1, -1, -1):
            combo = self.alias_table.cellWidget(alias_row, 0)
            index = combo.currentData() if combo is not None else 0
            if index == row:
                self.alias_table.removeRow(alias_row)
            elif index > row:
                combo.setProperty("preferredMapping", index - 1)
        self._rebuild_alias_mapping_choices()

    def add_alias(self, alias: ValueAliasRule | None = None):
        if self.mapping_table.rowCount() == 0:
            self.add_mapping()
        row = self.alias_table.rowCount()
        self.alias_table.insertRow(row)
        combo = QComboBox()
        self.alias_table.setCellWidget(row, 0, combo)
        left = QLineEdit()
        right = QLineEdit()
        left.setPlaceholderText("array")
        right.setPlaceholderText("array1|array(1)")
        self.alias_table.setCellWidget(row, 1, left)
        self.alias_table.setCellWidget(row, 2, right)
        self._rebuild_alias_mapping_choices()
        if alias is not None:
            combo.setCurrentIndex(max(0, min(alias.mapping_index, combo.count() - 1)))
            left.setText("|".join(alias.left_values))
            right.setText("|".join(alias.right_values))

    def remove_alias(self):
        row = self.alias_table.currentRow()
        if row < 0:
            row = self.alias_table.rowCount() - 1
        if row >= 0:
            self.alias_table.removeRow(row)

    def _rebuild_alias_mapping_choices(self):
        for row in range(self.alias_table.rowCount()):
            combo = self.alias_table.cellWidget(row, 0)
            if combo is None:
                continue
            preferred = combo.property("preferredMapping")
            previous = preferred if preferred is not None else combo.currentData()
            combo.setProperty("preferredMapping", None)
            combo.blockSignals(True)
            combo.clear()
            for index in range(self.mapping_table.rowCount()):
                left = self.mapping_table.cellWidget(index, 0).currentText()
                right = self.mapping_table.cellWidget(index, 1).currentText()
                combo.addItem(f"{index + 1}: {left} ↔ {right}", index)
            if isinstance(previous, int) and 0 <= previous < combo.count():
                combo.setCurrentIndex(previous)
            combo.blockSignals(False)

    def auto_suggest(self):
        self._populate(suggest_profile(self.left_columns, self.right_columns))

    def _populate(self, profile: MatchProfile):
        profile = profile.normalised()
        self.name_edit.setText(profile.name)
        self.case_check.setChecked(profile.options.ignore_case)
        self.spaces_check.setChecked(profile.options.ignore_spaces)
        self.separators_check.setChecked(profile.options.ignore_separators)
        self.numeric_check.setChecked(profile.options.numeric_equivalence)
        index = self.duplicate_combo.findData(profile.normalised().duplicate_policy)
        self.duplicate_combo.setCurrentIndex(max(0, index))
        self.mapping_table.setRowCount(0)
        self.alias_table.setRowCount(0)
        for mapping in profile.mappings:
            self.add_mapping(mapping)
        for alias in profile.aliases:
            self.add_alias(alias)
        if not profile.mappings:
            self.add_mapping()

    def selection(self) -> MatchProfile:
        mappings = []
        for row in range(self.mapping_table.rowCount()):
            mappings.append(FieldMapping(
                self.mapping_table.cellWidget(row, 0).currentText(),
                self.mapping_table.cellWidget(row, 1).currentText(),
                self.mapping_table.cellWidget(row, 2).currentData(),
            ))
        aliases = []
        for row in range(self.alias_table.rowCount()):
            aliases.append(ValueAliasRule(
                mapping_index=int(self.alias_table.cellWidget(row, 0).currentData() or 0),
                left_values=split_values(self.alias_table.cellWidget(row, 1).text()),
                right_values=split_values(self.alias_table.cellWidget(row, 2).text()),
            ))
        profile = MatchProfile(
            name=self.name_edit.text(),
            mappings=tuple(mappings),
            aliases=tuple(aliases),
            options=MatchOptions(
                ignore_case=self.case_check.isChecked(),
                ignore_spaces=self.spaces_check.isChecked(),
                ignore_separators=self.separators_check.isChecked(),
                numeric_equivalence=self.numeric_check.isChecked(),
            ),
            duplicate_policy=self.duplicate_combo.currentData(),
        )
        return profile.validate(self.left_columns, self.right_columns)

    def _accept(self):
        try:
            self._profile = self.selection()
        except ValueError as error:
            QMessageBox.warning(self, "Invalid match configuration", str(error))
            return
        self.accept()

    def profile(self) -> MatchProfile:
        return self._profile

    def save_profile(self):
        try:
            profile = self.selection()
        except ValueError as error:
            QMessageBox.warning(self, "Invalid match configuration", str(error))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save match profile", "match_profile.json", "Match profiles (*.json)"
        )
        if not path:
            return
        try:
            save_match_profile(profile, path)
        except OSError as error:
            QMessageBox.critical(self, "Cannot save match profile", str(error))

    def load_profile(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Load match profile", "", "Match profiles (*.json);;All files (*)"
        )
        if not path:
            return
        try:
            profile = load_match_profile(path).validate(self.left_columns, self.right_columns)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Cannot load match profile", str(error))
            return
        self._populate(profile)


__all__ = ["StructuredMatchDialog"]
