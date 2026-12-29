"""Archive workspace: pair SME spectra with reference parameters and export .xar.

The window is deliberately a thin shell over :mod:`metrology_app.archive_builder`,
which owns every byte-level decision.  What the user can do here is:

* import SME spectra (a folder or individual files) using the same parser as
  the Spectra Viewer, so SE3.3 and SE3.5 files are read identically;
* import a REF CSV export and pick which numeric columns become the parameters
  (every parameter column is ticked right after the import);
* keep every spectrum in the train set until it is moved to the test set, then
  tick any number of rows in either table and act on them from the row menu:
  move them across sets, change their Ref Type, or drop them;
* tick several groups at once through ``Check By`` (Wafer ID / Lot ID / Tool SN /
  PAD Name / Die Seq / Relative Column / Relative Row), which opens a small
  checkable list instead of closing the menu on the first click;
* write either an Alldata archive (every REF value kept) or an Inner archive
  (the lowest and highest 15% of the analysed parameters become empty), named
  ``Product_Layer_Alldata|Inner_yyyyMMddHHmm[_Note]``;
* get a read-back verification report before the file is kept.
"""

from __future__ import annotations

import re
import struct
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QColor, QFont, QPalette
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QInputDialog,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .archive_report import archive_report, save_report
from .archive_builder import (
    DEFAULT_JP_VERSION,
    JP_VERSIONS,
    N_WL_MAX,
    N_WL_MIN,
    ArchiveChannel,
    ArchiveEntry,
    ArchiveError,
    filename_timestamp,
    load_template,
    read_archive,
    summarize_archive,
    sample_position,
    timestamp_digits,
    write_archive,
)
from .control_help import context_help
from .archive_link import (
    MATCH_ORDER_LABELS,
    duplicate_details,
    load_reference_files,
    match_spectra,
    match_spectra_structured,
    reference_match_columns,
    reference_parameter_value,
    spectra_match_columns,
)
from .structured_match_ui import StructuredMatchDialog
from .archive_multi import load_multi_template
from .archive_editor import archive_task, match_parameters
from .sme_spectra import SpectrumFile, load_folder, parse_sme_file

def _notice(parent, title, text, *, question=False, report=False):
    """Use an ordinary Qt dialog without the system message sound."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    if report:
        view = QPlainTextEdit(dialog)
        view.setReadOnly(True)
        view.setPlainText(text)
        layout.addWidget(view)
        dialog.resize(800, 460)
    else:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        label.setMinimumWidth(360)
        label.setText(text)
        layout.addWidget(label)
    buttons = QDialogButtonBox()
    if question:
        buttons.setStandardButtons(QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.No)
        buttons.button(QDialogButtonBox.StandardButton.No).setDefault(True)
    else:
        buttons.setStandardButtons(QDialogButtonBox.StandardButton.Ok)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    dialog.deleteLater()
    return accepted


CUSTOM_MATCH_LABEL = "Custom structured"


def _channel_label(channel, index: int) -> str:
    """Vendor style label: instrument, channel ordinal and AZI in degrees."""
    key = getattr(channel, "key", None)
    azi = getattr(key, "azi_deg", None) if key is not None else None
    if azi is None:
        return ""
    family = str(channel.instrument).split("_")[0].upper()
    return f"{family}_0_{azi:.2f}"


COLUMNS = (
    "✓",
    "Wafer ID",
    "Lot ID",
    "Tool SN",
    "PAD Name",
    "Die Seq",
    "Relative Column",
    "Relative Row",
    "Time",
    "Match",
    "Ref Type",
    "SME Name",
)

HEADER_TIPS = {
    "✓": "Tick rows to act on them from the right-click menu.\n"
         "Tick several rows (or several groups via Check By) before you act.",
    "Wafer ID": "RECIPE1: wafer / recipe file the spectrum came from.",
    "Lot ID": "RECIPE2: lot the measurement belongs to.",
    "Tool SN": "STEP / tool serial number.",
    "PAD Name": "CELL: measurement site (PAD) name.",
    "Die Seq": "DIE: die index on the wafer.",
    "Relative Column": "FIELD X: relative column of the die inside the field.",
    "Relative Row": "FIELD Y: relative row of the die inside the field.",
    "Time": "17 digit timestamp: yyyyMMddHHmmssmmm.",
    "Match": "Which key paired this spectrum with a reference row:\n"
             "Time / Wafer+PAD+Die / Wafer+PAD …; empty means no reference row.",
    "Ref Type": "Reference type written into the archive tail per record:\n"
                "Accuracy or T2T.",
    "SME Name": "Source .sme file name (the identity the archive record points at).",
}

GROUP_KEYS = (
    ("Wafer ID", "wafer"),
    ("Lot ID", "lot"),
    ("Tool SN", "tool_sn"),
    ("PAD Name", "pad"),
    ("Die Seq", "die"),
    ("Relative Column", "field_x"),
    ("Relative Row", "field_y"),
)
REF_TYPE_CHOICES = (
    "Accuracy",
    "Precision",
    "T2T",
    "T2T-BSL",
    "WiW",
    "W2W",
    "Pseudo",
)
DEFAULT_REF_TYPE = "Accuracy"
COLUMN_WIDTHS = {
    0: 34,
    1: 150,
    2: 128,
    3: 96,
    4: 108,
    5: 76,
    6: 112,
    7: 104,
    8: 148,
    9: 118,
    10: 92,
}
PARAMETER_WIDTH = 96
ROW_ROLE = Qt.ItemDataRole.UserRole + 1

INNER_FRACTION = 0.15
NAME_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
NAME_RULE = "English letters, digits, '_', '-' and '.' only"


def archive_file_stem(product: str, layer: str, mode: str, note: str = "",
                      when: datetime | None = None) -> str:
    """Vendor style file name: Product_Layer_Alldata|Inner_yyyyMMddHHmm[_Note]."""
    stamp = (when or datetime.now()).strftime("%Y%m%d%H%M")
    kind = "Inner" if str(mode).strip().lower() == "inner" else "Alldata"
    parts = [str(product).strip(), str(layer).strip(), kind, stamp]
    if str(note or "").strip():
        parts.append(str(note).strip())
    return "_".join(parts)


def archive_name_problem(product: str, layer: str, note: str = "") -> str | None:
    """Why the three naming fields cannot be used, or None when they can."""
    for label, value, required in (
        ("Product", product, True), ("Layer", layer, True), ("Note", note, False),
    ):
        text = str(value or "").strip()
        if not text:
            if required:
                return f"{label} is required."
            continue
        if not NAME_TOKEN.fullmatch(text):
            return f"{label} may only use {NAME_RULE}; no spaces, no Chinese."
    return None


def blank_extreme_parameters(entries, indexes, fraction: float = INNER_FRACTION):
    """Empty the lowest and highest ``fraction`` of each analysed parameter.

    Every spectrum keeps its record; only the analysed REF cells become empty.
    Ties at the cut are resolved by sort order, so exactly ``cut`` cells per end
    are cleared.  Returns ``[(column index, counted values, cleared per end)]``.
    """
    report = []
    for index in indexes:
        cells = []
        for position, entry in enumerate(entries):
            row = entry.parameter_values()
            if index < len(row) and row[index] is not None:
                cells.append((float(row[index]), position))
        cells.sort(key=lambda cell: (cell[0], cell[1]))
        count = len(cells)
        cut = min(int(round(fraction * count)), count // 2)
        targets = set()
        if cut:
            targets = {position for _, position in cells[:cut]}
            targets |= {position for _, position in cells[count - cut:]}
        cleared = 0
        for position in sorted(targets):
            entry = entries[position]
            row = list(entry.parameter_values())
            if index >= len(row) or row[index] is None:
                continue
            row[index] = None
            entry.parameters = tuple(row)
            cleared += 1
        report.append((index, count, cut))
    return report


class GroupCheckDialog(QDialog):
    """A checkable list: tick as many values as needed, then press OK once."""

    def __init__(self, title: str, values, parent=None, checked=False,
                 show_counts: bool = True, filterable: bool = False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(420 if filterable else 360)
        layout = QVBoxLayout(self)
        hint = QLabel("Tick the values to check. Nothing is applied until you press OK.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.filter_edit = None
        if filterable:
            self.filter_edit = QLineEdit(self)
            self.filter_edit.setPlaceholderText("Filter the list…")
            self.filter_edit.setClearButtonEnabled(True)
            self.filter_edit.textChanged.connect(self._apply_filter)
            layout.addWidget(self.filter_edit)
        self.list = QListWidget(self)
        for text, count in values:
            label = f"{text}    ({count} spectra)" if show_counts else str(text)
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, text)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            if checked is True:
                item.setCheckState(Qt.CheckState.Checked)
            elif checked and str(text) in checked:
                item.setCheckState(Qt.CheckState.Checked)
            else:
                item.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(item)
        layout.addWidget(self.list, 1)
        quick = QHBoxLayout()
        all_button = QPushButton("Select All")
        all_button.clicked.connect(self._select_all)
        none_button = QPushButton("Select None")
        none_button.clicked.connect(self._select_none)
        quick.addWidget(all_button)
        quick.addWidget(none_button)
        quick.addStretch(1)
        layout.addLayout(quick)
        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def _apply_filter(self, text: str = ""):
        needle = text.strip().lower()
        for index in range(self.list.count()):
            item = self.list.item(index)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _select_all(self):
        for index in range(self.list.count()):
            item = self.list.item(index)
            if not item.isHidden():
                item.setCheckState(Qt.CheckState.Checked)

    def _select_none(self):
        for index in range(self.list.count()):
            item = self.list.item(index)
            if not item.isHidden():
                item.setCheckState(Qt.CheckState.Unchecked)

    def chosen(self) -> list:
        return [
            self.list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.list.count())
            if self.list.item(index).checkState() == Qt.CheckState.Checked
        ]


class ArchiveConfigDialog(QDialog):
    """Choose the target JP version, archive type and output name."""

    def __init__(self, names, parent=None, when=None, *, jp_version=DEFAULT_JP_VERSION,
                 source_jp_version=None):
        super().__init__(parent)
        self.setWindowTitle("Archive configuration")
        self.setModal(True)
        self.setMinimumWidth(500)
        self.when = when
        self.mode = "alldata"
        self.product = ""
        self.layer = ""
        self.note = ""
        self.file_stem = ""
        self.source_jp_version = source_jp_version
        layout = QVBoxLayout(self)

        versions = QHBoxLayout()
        versions.addWidget(QLabel("Output version"))
        self.jp_version_tabs = QTabBar()
        self.jp_version_tabs.setAccessibleName("JP output version")
        self.jp_version_tabs.setExpanding(False)
        for version in JP_VERSIONS:
            self.jp_version_tabs.addTab(version)
        self.jp_version_tabs.setCurrentIndex(JP_VERSIONS.index(jp_version))
        context_help(self.jp_version_tabs,
                     f"选择读取此 Archive 的 JP 软件版本。新建默认 {DEFAULT_JP_VERSION}，"
                     "导入后默认沿用原版本。跨版本另存采用目标版本的默认设置，保留光谱。"
                     "Inner 模式仍会清空所选参数两端的 REF 值。")
        versions.addWidget(self.jp_version_tabs, 1)
        layout.addLayout(versions)

        hint = QLabel(
            "Alldata keeps every REF value. Inner empties the lowest 15% and the "
            "highest 15% of each ticked parameter, so only the middle of that "
            "parameter range stays; every spectrum still keeps its record."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        kind_box = QGroupBox("Archive type")
        kind_layout = QVBoxLayout(kind_box)
        self.alldata_radio = QRadioButton("Alldata archive (keep every REF value)")
        self.inner_radio = QRadioButton(
            "Inner archive (blank the low 15% and the high 15% of the ticked parameters)"
        )
        self.alldata_radio.setChecked(True)
        kind_layout.addWidget(self.alldata_radio)
        kind_layout.addWidget(self.inner_radio)
        layout.addWidget(kind_box)

        self.inner_box = QGroupBox("Parameters to blank at both ends")
        inner_layout = QVBoxLayout(self.inner_box)
        self.inner_list = QListWidget(self.inner_box)
        for name in names:
            item = QListWidgetItem(str(name))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable
                          | Qt.ItemFlag.ItemIsEnabled)
            item.setCheckState(Qt.CheckState.Checked)
            self.inner_list.addItem(item)
        inner_layout.addWidget(self.inner_list, 1)
        quick = QHBoxLayout()
        all_button = QPushButton("Select All")
        all_button.clicked.connect(
            lambda: self._set_inner_checks(Qt.CheckState.Checked)
        )
        none_button = QPushButton("Select None")
        none_button.clicked.connect(
            lambda: self._set_inner_checks(Qt.CheckState.Unchecked)
        )
        quick.addWidget(all_button)
        quick.addWidget(none_button)
        quick.addStretch(1)
        inner_layout.addLayout(quick)
        layout.addWidget(self.inner_box, 1)

        name_box = QGroupBox("Archive name")
        form = QFormLayout(name_box)
        self.product_edit = QLineEdit()
        self.product_edit.setPlaceholderText("Product, English, for example DDJOB")
        self.layer_edit = QLineEdit()
        self.layer_edit.setPlaceholderText("Layer, English, for example M212CMP")
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("Note, optional, English")
        form.addRow("Product:", self.product_edit)
        form.addRow("Layer:", self.layer_edit)
        form.addRow("Note:", self.note_edit)
        layout.addWidget(name_box)

        self.preview = QLabel()
        self.preview.setWordWrap(True)
        layout.addWidget(self.preview)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        box.accepted.connect(self._accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

        self.jp_version_tabs.currentChanged.connect(self._update_preview)
        self.alldata_radio.toggled.connect(self._update_mode)
        for edit in (self.product_edit, self.layer_edit, self.note_edit):
            edit.textChanged.connect(self._update_preview)
        self._update_mode()

    def _update_mode(self, *_args):
        inner = self.inner_radio.isChecked()
        self.mode = "inner" if inner else "alldata"
        self.inner_box.setEnabled(inner)
        self.inner_box.setVisible(inner)
        self.adjustSize()
        self._update_preview()

    def _set_inner_checks(self, state):
        for index in range(self.inner_list.count()):
            self.inner_list.item(index).setCheckState(state)

    def chosen_inner(self) -> list:
        return [
            self.inner_list.item(index).text()
            for index in range(self.inner_list.count())
            if self.inner_list.item(index).checkState() == Qt.CheckState.Checked
        ]

    @property
    def jp_version(self) -> str:
        return JP_VERSIONS[self.jp_version_tabs.currentIndex()]

    def _update_preview(self, *_args):
        version = f"Output: {self.jp_version}"
        if self.source_jp_version and self.source_jp_version != self.jp_version:
            version = f"Convert {self.source_jp_version} → {self.jp_version} using target defaults.\n"
            version += ("Spectra are preserved. Inner still blanks extreme REF values."
                        if self.mode == "inner" else "Spectra and selected REF values are preserved.")
        self.preview.setText(version + "\nFile name: " + archive_file_stem(
            self.product_edit.text() or "Product",
            self.layer_edit.text() or "Layer",
            self.mode,
            self.note_edit.text(),
            self.when,
        ) + ".xar")

    def _accept(self):
        product = self.product_edit.text().strip()
        layer = self.layer_edit.text().strip()
        note = self.note_edit.text().strip()
        problem = archive_name_problem(product, layer, note)
        if problem:
            _notice(self, "Archive name", problem)
            return
        if self.inner_radio.isChecked() and not self.chosen_inner():
            _notice(
                self, "Inner archive",
                "Tick at least one parameter to blank at both ends.",
            )
            return
        self.mode = "inner" if self.inner_radio.isChecked() else "alldata"
        self.product, self.layer, self.note = product, layer, note
        self.file_stem = archive_file_stem(product, layer, self.mode, note, self.when)
        self.accept()


class ArchiveWindow(QMainWindow):
    """Build a .xar archive from SME spectra plus a reference table."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("archiveWorkspace")
        self.setWindowTitle("Archive")
        self.resize(1320, 860)
        self._dirty = False
        self._sources = set()
        self._split = False
        self._spool: list[dict] = []
        self._reference = None
        self._parameters: list[str] = []
        self._parameter_columns: list[str] = []
        self._issues: list[tuple[str, str]] = []
        self._match_summary = ""
        self._match_profile = None
        self._last_match_report = None
        self._archive_document = None
        self._archive_inventory = None
        self._fitted = False
        self._create_ui()
        self._sync_state()

    # ------------------------------------------------------------------ ui

    def _create_ui(self):
        central = QWidget(objectName="archiveCentral")
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        title = QLabel("Archive Builder")
        title.setObjectName("pageTitle")
        font = QFont(title.font())
        font.setPointSize(font.pointSize() + 3)
        font.setBold(True)
        title.setFont(font)
        heading = QHBoxLayout()
        heading.addWidget(title)
        heading.addStretch()
        self.reference_label = QLabel("No reference loaded")
        self.reference_label.setTextFormat(Qt.TextFormat.PlainText)
        self.reference_label.setWordWrap(True)
        self.reference_label.setObjectName("pageHint")
        heading.addWidget(self.reference_label, 1)
        self.reference_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(heading)

        buttons = QHBoxLayout()
        self.folder_button = QPushButton("Import Spectra Folder…")
        self.folder_button.clicked.connect(self.import_folder)
        self.files_button = QPushButton("Add Spectra Files…")
        self.files_button.clicked.connect(self.import_files)
        self.reference_button = QPushButton("Import Reference…")
        self.reference_button.clicked.connect(self.import_reference)
        self.archive_button = QPushButton("Import Archive…")
        self.archive_button.setToolTip(
            "Inspect or edit an existing archive and save a verified copy."
        )
        self.archive_button.clicked.connect(self.import_archive)
        self.restore_button = QPushButton("Restore…")
        self.restore_button.clicked.connect(self.restore)
        context_help(self.restore_button, "将当前全部样本及选中的通道、参数导出为 SME 和 REF.xlsx。仅重建 Archive 保存的光谱数据。")
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self._request_clear)
        for button in (self.folder_button, self.files_button, self.reference_button, self.archive_button):
            buttons.addWidget(button)
        buttons.addWidget(self.restore_button)
        buttons.addStretch(1)
        buttons.addWidget(self.clear_button)
        layout.addLayout(buttons)

        options = QHBoxLayout()
        options.addWidget(QLabel("Parameter columns"))
        self.parameter_button = QToolButton(self)
        self.parameter_button.setObjectName("parameterColumns")
        self.parameter_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.parameter_button.setArrowType(Qt.ArrowType.DownArrow)
        self.parameter_button.setMinimumWidth(186)
        self.parameter_button.setText("No reference loaded")
        self.parameter_button.setToolTip(
            "Every numeric column of the reference table is ticked after the import; "
            "press this button to tick or untick several columns at once."
        )
        self.parameter_button.clicked.connect(self.choose_parameters)
        options.addWidget(self.parameter_button)
        options.addSpacing(16)
        options.addWidget(QLabel("Default Ref Type"))
        self._applied_default = DEFAULT_REF_TYPE
        self.ref_type_combo = QComboBox()
        self.ref_type_combo.addItems(REF_TYPE_CHOICES)
        self.ref_type_combo.setCurrentText(DEFAULT_REF_TYPE)
        self.ref_type_combo.setMaximumWidth(160)
        self.ref_type_combo.setToolTip(
            "Ref Type given to newly imported rows; change existing rows with "
            "the row menu (Set Ref Type)."
        )
        self.ref_type_combo.currentTextChanged.connect(self._on_default_ref_type)
        options.addWidget(self.ref_type_combo)
        self.apply_ref_button = QPushButton("Apply to all rows")
        self.apply_ref_button.setToolTip(
            "Write the selected Ref Type into every loaded spectrum, including rows "
            "that were already given another type."
        )
        self.apply_ref_button.clicked.connect(self._apply_default_ref_type_to_all)
        options.addWidget(self.apply_ref_button)
        options.addStretch(1)

        match_row = QHBoxLayout()
        match_row.addWidget(QLabel("Match by"))
        self.match_combo = QComboBox()
        self.match_combo.addItems(list(MATCH_ORDER_LABELS) + [CUSTOM_MATCH_LABEL])
        self.match_combo.setCurrentText(MATCH_ORDER_LABELS[0])
        self.match_combo.setMinimumWidth(250)
        self.match_combo.setToolTip(
            "How each spectrum is paired with a reference row. Auto tries the exact "
            "timestamp (seconds or milliseconds) first, then wafer/PAD/die identity keys, so a "
            "Reference Summary output (which carries no timestamp) still matches."
        )
        self.match_combo.currentTextChanged.connect(self._on_match_mode_changed)
        match_row.addWidget(self.match_combo)
        self.custom_match_button = QPushButton("Custom Match…")
        self.custom_match_button.setToolTip(
            "Map Spectra columns to the original REF headers, choose exact/fuzzy "
            "per field, configure value equivalences, and save/load JSON profiles."
        )
        self.custom_match_button.clicked.connect(self.choose_structured_match)
        match_row.addWidget(self.custom_match_button)
        self.match_button = QPushButton("Match report")
        self.match_button.setToolTip(
            "Show which key paired every spectrum and which spectra have no reference row."
        )
        self.match_button.clicked.connect(self._show_match_report)
        match_row.addWidget(self.match_button)
        match_row.addStretch(1)
        self.match_summary_label = QLabel()
        match_row.addWidget(self.match_summary_label)
        self.match_controls = QWidget()
        match_row.setContentsMargins(0, 0, 0, 0)
        self.match_controls.setLayout(match_row)
        layout.addWidget(self.match_controls)
        layout.addLayout(options)

        tools = QHBoxLayout()
        self.channels_button = QPushButton("Channels")
        self.channel_menu = QMenu(self)
        self.channels_button.setMenu(self.channel_menu)
        options.addWidget(self.channels_button)
        self.add_parameter_button = QPushButton("Add parameter…")
        self.add_parameter_button.clicked.connect(self.add_parameter)
        options.addWidget(self.add_parameter_button)
        self.row_hint = QLabel("Check rows to move or export. Double-click a parameter or Ref Type to edit.")
        self.row_hint.setObjectName("pageHint")
        self.row_hint.setWordWrap(True)
        tools.addWidget(self.row_hint, 1)
        self.move_buttons = []
        for label, action in (
            ("Move checked to Train", lambda: self._move_rows(self._checked_rows(self.test_table), 1)),
            ("Move checked to Test", lambda: self._move_rows(self._checked_rows(self.train_table), 0)),

        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            self.move_buttons.append(button)
            tools.addWidget(button)
        self.export_button = QPushButton("Export checked…")
        self.export_button.clicked.connect(lambda: self.build_archive(True))
        tools.addWidget(self.export_button)
        layout.addLayout(tools)

        self.train_box = QGroupBox("Train set")
        train_layout = QVBoxLayout(self.train_box)
        self.train_table = self._make_table()
        train_layout.addWidget(self.train_table)
        self.test_box = QGroupBox("Test set")
        test_layout = QVBoxLayout(self.test_box)
        self.test_table = self._make_table()
        test_layout.addWidget(self.test_table)
        sets = QSplitter(Qt.Orientation.Vertical)
        sets.setChildrenCollapsible(False)
        sets.setHandleWidth(6)
        sets.addWidget(self.train_box)
        sets.addWidget(self.test_box)
        sets.setSizes([360, 240])
        layout.addWidget(sets, 1)

        footer = QHBoxLayout()
        self.status = QLabel("Import spectra and a reference table to begin.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName("pageHint")
        footer.addWidget(self.status, 1)
        self.save_details = QPushButton("Last save details")
        self.save_details.hide()
        self.save_details.clicked.connect(
            lambda: _notice(self, "Saved and verified", self._save_report, report=True))
        footer.addWidget(self.save_details)
        self.count_label = QLabel("0 spectra")
        footer.addWidget(self.count_label)
        self.jp_version_label = QLabel()
        self.jp_version_label.setToolTip("Choose the JP version in Archive configuration.")
        self._set_jp_version(DEFAULT_JP_VERSION)
        footer.addWidget(self.jp_version_label)
        self.build_button = QPushButton("Build Archive…")
        self.build_button.setObjectName("primary")
        self.build_button.setDefault(True)
        self.build_button.clicked.connect(self.build_archive)
        footer.addWidget(self.build_button)
        layout.addLayout(footer)

        context_help(self.folder_button, "读取文件夹内的 SME 光谱，之后导入 REF 进行匹配。")
        context_help(self.files_button, "追加选中的 SME 光谱文件，已导入的同一路径不会重复添加。")
        context_help(self.reference_button, "按匹配规则载入 REF。编辑已有 Archive 时，替换前须全部匹配成功。")
        context_help(self.archive_button, "打开已有 Archive，或合并结构兼容的文件。保存时请另选文件名。")
        context_help(self.parameter_button, "勾选要显示和写入的参数。建档时只校验所选的 REF 参数。")
        context_help(self.custom_match_button, "选择光谱与 REF 的对应字段、匹配方式和别名，也可以保存或加载匹配配置。")
        context_help(self.match_button, "查看匹配成功、未匹配和候选冲突的原因。检查未匹配的行后再建档。")
        context_help(self.export_button, "仅导出打勾的光谱。勾选本身不会改变训练集和测试集归属。")
        context_help(self.move_buttons[0], "把测试表中打勾的光谱移到训练集，TestFlag 设为 1。")
        context_help(self.move_buttons[1], "把训练表中打勾的光谱移到测试集，TestFlag 设为 0。")
        context_help(self.build_button, "选择 JP 输出版本，将可用光谱和所选参数写入新 Archive，完成后自动回读校验。")
        self.setCentralWidget(central)

    def _make_table(self) -> QTableWidget:
        table = QTableWidget(0, len(COLUMNS))
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(
            lambda position, table=table: self._show_table_menu(table, position)
        )
        table.itemChanged.connect(lambda item, table=table: self._on_item_changed(table, item))
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(len(COLUMNS) - 1,
                                    QHeaderView.ResizeMode.Stretch)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for column, width in COLUMN_WIDTHS.items():
            table.setColumnWidth(column, width)
        return table

    def _fit_once(self):
        if self._fitted:
            return
        self._fitted = True
        try:
            from .appearance import fit_window_to_screen
            fit_window_to_screen(self)
        except Exception:
            pass

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_once()

    # -------------------------------------------------------------- import

    def import_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Spectrum Folder", "")
        if not folder:
            return
        self._load_folder(Path(folder))

    def import_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add Spectrum Files", "", "SME spectra (*.sme);;All files (*)"
        )
        if not paths:
            return
        added, failed = [], []
        def read_files():
            for path in paths:
                try:
                    added.append(parse_sme_file(Path(path)))
                except Exception as error:
                    failed.append((path, str(error)))

        archive_task(self, "Reading SME spectra…", read_files)
        self._absorb(added, failed)

    def _load_folder(self, folder: Path):
        self.status.setText(f"Reading {folder.name}…")
        QApplication.processEvents()
        try:
            result = archive_task(self, "Reading spectra folder…", lambda: load_folder(folder))
        except Exception as error:
            _notice(self, "Cannot read spectra", str(error))
            self.status.setText(f"Failed: {error}")
            return
        self._absorb(list(result.spectra),
                     [(str(issue.path), issue.error) for issue in result.issues])

    def _absorb(self, spectra: list[SpectrumFile], failed: list[tuple[str, str]]):
        if self._archive_document:
            self.status.setText("Clear the archive before starting a new SME build.")
            return
        known = {row["file"].path for row in self._spool}
        fresh = [spectrum for spectrum in spectra if spectrum.path not in known]
        for spectrum in fresh:
            self._spool.append(self._make_row(spectrum))
        self._issues = failed
        self._recompute_parameters()
        self.parameter_button.setEnabled(bool(self._reference))
        self._refresh_table()
        text = f"{len(self._spool)} spectra loaded"
        if fresh:
            text += f" ({len(fresh)} new)"
        if failed:
            text += f"; {len(failed)} could not be read"
        if self._match_summary:
            text += " · " + self._match_summary
        self.status.setText(text)
        self._sync_state()

    def import_reference(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import Reference", "", "Reference tables (*.csv *.txt *.xlsx *.xlsm *.xls);;All files (*)"
        )
        if not paths:
            return
        self.preset_reference(paths)


    def import_archive(self) -> bool:
        path, _ = QFileDialog.getOpenFileName(self, "Import Archive", "", "Archive files (*.xar)")
        if not path:
            return False
        try:
            doc = archive_task(self, "Reading archive…", lambda: read_archive(path))
            self.load_document(doc)
        except (ArchiveError, OSError, ValueError, IndexError, struct.error) as error:
            _notice(self, "Cannot read archive", str(error))
            return False
        return True

    def load_document(self, doc):
        current = self._archive_document
        if self._spool and not current:
            raise ArchiveError("Clear the current SME build before importing an archive.")
        if current and doc.jp_version != current.jp_version:
            raise ArchiveError(f"Cannot merge {doc.jp_version} into {current.jp_version}. "
                               "Save a copy using the same JP version first.")
        entries = doc.entries()
        if current:
            if (doc.path.resolve() in self._sources or doc.columns != tuple(self._parameter_columns)
                    or not current.layout.header.compatible_for_append(doc.layout.header)
                    or doc.layout.tail.suffix != current.layout.tail.suffix
                    or any(doc.layout.tail.split_extra)):
                raise ArchiveError("Choose a different compatible archive or clear the current table.")
            keys = [(e.wafer, e.lot, e.tool_sn, e.pad, e.die, e.field_x, e.field_y, e.timestamp)
                    for e in [r["file"] for r in self._spool] + entries]
            if len(set(keys)) != len(keys):
                raise ArchiveError("Duplicate sample identities. No samples added.")
        else:
            self.clear_all()
            self._archive_document = doc
            self._set_jp_version(doc.jp_version)
            self._rebuild_parameter_menu(doc.columns)
            self.reference_label.setText(doc.path.name)
        self._dirty |= bool(current)
        self._sources.add(doc.path.resolve())
        self._split |= doc.split_state == 3
        self._archive_inventory = summarize_archive(doc)
        for e in entries:
            self._spool.append(dict(
                file=e, path=e.sme_path, sme_name=Path(e.sme_path.replace(chr(92), "/")).name,
                wafer=e.wafer, lot=e.lot, tool_sn=e.tool_sn, pad=e.pad, die=e.die,
                field_x=e.field_x, field_y=e.field_y, timestamp=e.timestamp,
                matched=True, match="Archive", match_note=doc.path.name, problem="",
                parameters=dict(zip(doc.columns, e.parameters)), parameter=e.parameter,
                ref_type=e.ref_type, flag=e.test_flag, checked=False, matrix=e.matrix,
                wavelength=e.wavelength, channels=e.channels, sample_metadata=e.sample_metadata))
        self._refresh_table()
        self._sync_state()
        self.reference_label.setToolTip(
            f"{len(self._archive_inventory.wafers)} wafers · {len(self._archive_inventory.lots)} lots · "
            f"{len(self._archive_inventory.tool_sns)} tools · {self._archive_inventory.empty_value_count} empty values")
        self.status.setText(f"Loaded {doc.path.name}: {doc.sample_count} samples, "
                            f"{len(doc.records)} spectral records · {doc.jp_version} · XAR v{doc.layout.header.version}")

    def add_parameter(self):
        name, ok = QInputDialog.getText(self, "Add parameter", "Parameter name")
        if not ok:
            return
        name = name.strip()
        if not name or name in self._parameter_columns or len(self._parameter_columns) >= 64:
            _notice(self, "Invalid column", "Use a unique name. Maximum 64 parameters.")
            return
        self._dirty = True
        self._parameter_columns.append(name)
        self._parameters.append(name)
        for row in self._spool:
            row["parameters"][name] = None
        self._update_parameter_button()
        self._refresh_table()
        for table in (self.train_table, self.test_table):
            if table.rowCount():
                table.scrollToItem(table.item(0, table.columnCount() - 1))

    def preset_reference(self, paths, label: str | None = None) -> bool:
        """Load one or several reference tables, e.g. a Reference Summary output."""
        try:
            table = archive_task(self, "Reading references…", lambda: load_reference_files(paths))
            if self._archive_document:
                rows = match_parameters([row["file"] for row in self._spool], table)
                if not _notice(self, "Replace REF", "Replace all current parameters with matched REF values?", question=True):
                    return False
                self._dirty = True
                self._rebuild_parameter_menu(table.parameter_columns)
                for row, values in zip(self._spool, rows):
                    row.update(parameters=dict(zip(table.parameter_columns, values)), parameter=values[0], match="REF")
                self.reference_label.setText(label or Path(paths[0]).name)
                self._refresh_table()
                return True
        except (ArchiveError, OSError, ValueError, ImportError) as error:
            _notice(self, "Cannot read reference", str(error))
            return False
        if label:
            text = label
        elif len(paths) == 1:
            text = Path(paths[0]).name
        else:
            text = f"{len(paths)} reference tables"
        self._apply_reference(table, text)
        return True

    def preset_spectra_folder(self, folder) -> None:
        """Load a spectra folder without the file dialog (used by the bridge)."""
        self._load_folder(Path(folder))

    def _apply_reference(self, table, source_name: str):
        """Install a reference table and rebuild the parameter column choices."""
        self._reference = table
        for row in self._spool:
            row.pop("edited_values", None)
        self._match_profile = None
        if self.match_combo.currentText() == CUSTOM_MATCH_LABEL:
            self.match_combo.blockSignals(True)
            self.match_combo.setCurrentText(MATCH_ORDER_LABELS[0])
            self.match_combo.blockSignals(False)
        columns = table.parameter_columns
        self.reference_label.setText(f"{source_name}: {len(table.rows)} rows")
        self._rebuild_parameter_menu(columns)
        self.parameter_button.setEnabled(bool(columns))
        self._recompute_parameters()
        self._refresh_table()
        self._sync_state()
        if self._match_summary:
            self.status.setText(
                f"{self._match_summary} · {len(table.rows)} reference rows"
            )

    def _confirm_discard(self):
        return not self._dirty or _notice(
            self, "Unsaved changes", "Discard edits to the current archive?", question=True)

    def closeEvent(self, event):
        if self._confirm_discard():
            super().closeEvent(event)
        else:
            event.ignore()

    def _request_clear(self):
        if self._confirm_discard():
            self.clear_all()

    def clear_all(self):
        self._dirty = False
        self._row_ids = {}
        self.save_details.hide()
        self._sources.clear()
        self._split = False
        self._spool.clear()
        self._reference = None
        self.reference_label.setToolTip("")
        self._issues = []
        self.reference_label.setText("No reference loaded")
        self._parameters = []
        self._parameter_columns = []
        self._match_summary = ""
        self._match_profile = None
        self._last_match_report = None
        self._archive_document = None
        self._archive_inventory = None
        self._set_jp_version(DEFAULT_JP_VERSION)
        self.parameter_button.setText("No reference loaded")
        self.parameter_button.setToolTip("No reference loaded.")
        self.save_details.hide()
        self._refresh_table()
        self.count_label.setText("0 spectra")
        self.status.setText("Import spectra and a reference table to begin.")
        self._sync_state()

    # --------------------------------------------------------- row helpers

    def _make_row(self, spectrum: SpectrumFile) -> dict:
        identity = spectrum.identity
        stamp = filename_timestamp(spectrum.path.name) or timestamp_digits(identity.timestamp)
        row = {
            "file": spectrum,
            "path": str(spectrum.path),
            "sme_name": spectrum.path.name,
            "wafer": identity.wafer or "",
            "lot": identity.lot or "",
            "tool_sn": identity.tool_sn or "",
            "pad": identity.pad or "",
            "die": "" if identity.die_seq is None else str(identity.die_seq),
            "field_x": int(identity.field_x or 0),
            "field_y": int(identity.field_y or 0),
            "timestamp": stamp,
            "matched": False,
            "match": "",
            "match_note": "",
            "parameter": float("nan"),
            "parameters": {},
            "ref_type": self.ref_type_combo.currentText() or DEFAULT_REF_TYPE,
            "flag": 1,
            "checked": False,
            "matrix": None,
            "wavelength": None,
            "channels": [],
            "sample_metadata": sample_position(spectrum.channels[0].metadata) if spectrum.channels else b"",
            "problem": "",
        }
        channels: list[ArchiveChannel] = []
        for index, channel in enumerate(spectrum.channels, 1):
            if channel.spectrum_type != "mueller" or channel.key.azi_deg is None:
                row["problem"] = f"channel {index}: Mueller data and an explicit AZI are required"
                channels = []
                break
            numeric = channel.numeric
            if numeric.ndim != 2 or numeric.shape[1] < 24:
                row["problem"] = f"channel {index}: layout is not 24 columns"
                channels = []
                break
            points = int(numeric.shape[0])
            if not (N_WL_MIN <= points <= N_WL_MAX):
                row["problem"] = (
                    f"channel {index}: {points} wavelength points, "
                    f"outside {N_WL_MIN}..{N_WL_MAX}"
                )
                channels = []
                break
            channels.append(ArchiveChannel(
                instrument=str(channel.instrument),
                label=_channel_label(channel, index),
                aoi=channel.key.aoi_deg, azi=channel.key.azi_deg,
                wavelength=np.asarray(numeric[:, 0], dtype="<f8"),
                matrix=np.asarray(numeric[:, 8:24].T, dtype="<f8"),
            ))
        if not channels:
            row["problem"] = row["problem"] or "no spectral channel"
        else:
            row["channels"] = channels
            row["wavelength"] = channels[0].wavelength
            row["matrix"] = channels[0].matrix
        return row

    def _rebuild_parameter_menu(self, columns):
        """Remember every reference column and start with all of them ticked."""
        self._parameter_columns = [str(name) for name in columns]
        self._parameters = list(self._parameter_columns)
        self._update_parameter_button()

    def _update_parameter_button(self):
        total = len(self._parameter_columns)
        ticked = len(self._parameters)
        if not total:
            self.parameter_button.setText("No reference loaded")
            self.parameter_button.setToolTip("No reference loaded.")
            return
        if ticked == total:
            self.parameter_button.setText(f"All {total} parameters")
        elif not ticked:
            self.parameter_button.setText(f"0 of {total} parameters")
        else:
            self.parameter_button.setText(f"{ticked} of {total} parameters")
        if self._parameters:
            shown = "\n".join(self._parameters[:24])
            more = len(self._parameters) - 24
            if more > 0:
                shown += f"\n... and {more} more"
            self.parameter_button.setToolTip("Ticked columns:\n" + shown)
        else:
            self.parameter_button.setToolTip("No parameter column is ticked.")

    def choose_parameters(self):
        """Open a checkable list so many columns can be ticked in one pass."""
        if not self._parameter_columns:
            self.status.setText("Import a reference table first.")
            return
        dialog = GroupCheckDialog(
            "Parameter columns",
            [(name, 0) for name in self._parameter_columns],
            self,
            checked=set(self._parameters),
            show_counts=False,
            filterable=True,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._apply_parameter_choice(dialog.chosen())

    def _apply_parameter_choice(self, selected) -> bool:
        """Write one batch of ticked columns back and refresh the tables."""
        chosen = {str(name) for name in selected}
        ordered = [name for name in self._parameter_columns if name in chosen]
        if ordered == self._parameters:
            self.status.setText(f"{len(ordered)} parameter column(s) selected")
            return False
        self._parameters = ordered
        if self._reference is not None and not self._archive_document:
            self._recompute_parameters()
        self._update_parameter_button()
        self._refresh_table()
        self.status.setText(
            f"{len(ordered)} of {len(self._parameter_columns)} parameter column(s) selected"
        )
        return True

    def _selected_parameters(self) -> tuple:
        return tuple(self._parameters)

    def _on_default_ref_type(self, text: str = ""):
        """A new default also retypes rows that still carry the previous default."""
        chosen = text or self.ref_type_combo.currentText()
        previous = getattr(self, "_applied_default", None) or DEFAULT_REF_TYPE
        self._applied_default = chosen
        moved = [row for row in self._spool if row["ref_type"] == previous]
        if not self._spool:
            self.status.setText(f'New rows will use Ref Type "{chosen}"')
            return
        self._dirty |= bool(moved)
        for row in moved:
            row["ref_type"] = chosen
        self._refresh_table()
        if moved:
            self.status.setText(
                f'Ref Type default changed to "{chosen}": {len(moved)} row(s) still on '
                f'"{previous}" were updated; other rows keep their own type'
            )
        else:
            self.status.setText(
                f'Ref Type default changed to "{chosen}"; no row was on "{previous}"'
            )

    def _apply_default_ref_type_to_all(self):
        self._set_ref_type(list(self._spool), self.ref_type_combo.currentText())

    def _match_mode(self) -> str:
        if hasattr(self, "match_combo"):
            return self.match_combo.currentText()
        return MATCH_ORDER_LABELS[0]

    def _on_match_mode_changed(self, _text: str = ""):
        if _text == CUSTOM_MATCH_LABEL and self._match_profile is None:
            self.choose_structured_match()
            return
        self._recompute_parameters()
        self._refresh_table()
        self.status.setText(self._match_summary or "Match mode changed")

    def choose_structured_match(self):
        if not self._spool or self._reference is None:
            self.status.setText("Import spectra and a REF table before configuring Custom Match.")
            if self.match_combo.currentText() == CUSTOM_MATCH_LABEL:
                self.match_combo.blockSignals(True)
                self.match_combo.setCurrentText(MATCH_ORDER_LABELS[0])
                self.match_combo.blockSignals(False)
            return
        dialog = StructuredMatchDialog(
            spectra_match_columns(),
            reference_match_columns(self._reference),
            left_title="Spectra",
            right_title="REF",
            profile=self._match_profile,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            if self._match_profile is None and self.match_combo.currentText() == CUSTOM_MATCH_LABEL:
                self.match_combo.blockSignals(True)
                self.match_combo.setCurrentText(MATCH_ORDER_LABELS[0])
                self.match_combo.blockSignals(False)
            return
        self._match_profile = dialog.profile()
        self.match_combo.blockSignals(True)
        self.match_combo.setCurrentText(CUSTOM_MATCH_LABEL)
        self.match_combo.blockSignals(False)
        self._recompute_parameters()
        self._refresh_table()
        self.status.setText(self._match_summary)

    def _recompute_parameters(self, *_ignored):
        """Pair every spectrum with a reference row and fill the ticked columns.

        The pairing goes through :mod:`metrology_app.archive_link`, so a Reference
        Summary table (which has no timestamp) can still be matched by
        wafer/PAD/die.  An empty or unparsable REF cell becomes NaN, which the
        builder writes as the vendor's empty slot.
        """
        names = self._selected_parameters()
        blank = {name: float("nan") for name in names}
        for row in self._spool:
            row.pop("duplicate_refs", None)
        if self._archive_document:
            return
        if self._reference is None:
            self._match_summary = ""
            for row in self._spool:
                row["matched"] = False
                row["parameter"] = float("nan")
                row["parameters"] = dict(blank)
                row["match"] = ""
                row["match_note"] = ""
            return
        # Restrict both duplicate merging and numeric checks to active outputs.
        reference = replace(self._reference, parameter_columns=names)
        if self._match_mode() == CUSTOM_MATCH_LABEL:
            if self._match_profile is None:
                self._match_summary = "Custom Match is not configured"
                for row in self._spool:
                    row.update(matched=False, parameter=float("nan"),
                               parameters=dict(blank), match="",
                               match_note="click Custom Match… to configure field mappings")
                return
            report = match_spectra_structured(
                self._spool, reference, self._match_profile
            )
        else:
            report = match_spectra(self._spool, reference, self._match_mode())
        self._last_match_report = report
        for ix, (row, hit, reason) in enumerate(zip(self._spool, report.hits, report.reasons)):
            if hit is None:
                row["matched"] = False
                row["parameter"] = float("nan")
                row["parameters"] = dict(blank)
                row["match"] = ""
                row["match_note"] = reason
                if ix in report.rejected_duplicates:
                    row["duplicate_refs"] = report.rejected_duplicates[ix]
                continue
            # Never mutate the input identity when switching match modes.
            try:
                values = {name: reference_parameter_value(hit["row"], name) for name in names}
            except ArchiveError as error:
                report.counts[hit["key"]] -= 1
                report.hits[ix], report.reasons[ix] = None, str(error)
                row.update(matched=False, parameters=dict(blank), parameter=float("nan"),
                           match="", match_note=str(error))
                continue
            row["matched"] = True
            values.update(row.get("edited_values", {}))
            row["parameters"] = values
            row["parameter"] = values[names[0]] if names else float("nan")
            row["match"] = hit["key"]
            row["match_note"] = hit["note"] or f"paired by {hit['key']}"

        self._match_summary = report.summary()

    # -------------------------------------------------------------- table

    def _refresh_table(self):
        self._row_ids = {id(r): r for r in self._spool}
        names = self._selected_parameters()
        train_rows = sorted(
            (row for row in self._spool if row["flag"] == 1),
            key=lambda row: (row["wafer"], row["timestamp"]),
        )
        test_rows = sorted(
            (row for row in self._spool if row["flag"] == 0),
            key=lambda row: (row["wafer"], row["timestamp"]),
        )
        for table, rows in ((self.train_table, train_rows), (self.test_table, test_rows)):
            palette = table.palette()
            base = palette.color(QPalette.ColorRole.Base)
            alternate = (
                base.lighter(118) if base.lightness() < 128 else base.darker(106)
            )
            palette.setColor(QPalette.ColorRole.AlternateBase, alternate)
            table.setPalette(palette)
            table.blockSignals(True)
            table.setColumnCount(len(COLUMNS) + len(names))
            table.setHorizontalHeaderLabels(
                list(COLUMNS) + [f"Parm {name}" for name in names]
            )
            for offset in range(len(names)):
                logical = len(COLUMNS) + offset
                table.setColumnWidth(logical, PARAMETER_WIDTH)
                header = table.horizontalHeader()
                header.moveSection(header.visualIndex(logical), COLUMNS.index("Die Seq") + 1 + offset)
            for column, text in enumerate(COLUMNS):
                item = table.horizontalHeaderItem(column)
                if item is not None:
                    item.setToolTip(HEADER_TIPS.get(text, text))
            table.setRowCount(len(rows))
            for index, row in enumerate(rows):
                self._fill_row(table, index, row)
            table.blockSignals(False)
        self.train_box.setTitle(f"Train set  ·  {len(train_rows)}")
        self.test_box.setTitle(f"Test set  ·  {len(test_rows)}")
        self._update_actions()

    def _update_actions(self):
        self.count_label.setText(self._flag_summary())
        train = any(r["checked"] and r["flag"] == 1 for r in self._spool)
        test = any(r["checked"] and r["flag"] == 0 for r in self._spool)
        self.move_buttons[0].setEnabled(test)
        self.move_buttons[1].setEnabled(train)
        matched = sum(r["matched"] for r in self._spool)
        actions = self.channel_menu.actions()
        ready = bool(self._parameters and matched and (not actions or any(a.isChecked() for a in actions)))
        self.build_button.setEnabled(ready)
        self.export_button.setEnabled(ready and any(r["checked"] and r["matched"] for r in self._spool))
        self.match_button.setEnabled(bool(self._spool and self._reference))
        self.custom_match_button.setEnabled(bool(self._spool and self._reference))
        if not self._spool or not self._reference:
            text = "Import spectra and REF to match"
        elif not self._parameters:
            text = "Select parameters"
        else:
            text = f"{matched}/{len(self._spool)} matched"
            if matched < len(self._spool):
                text += f" · {len(self._spool) - matched} excluded"
        duplicates = sum(bool(row.get("duplicate_refs")) for row in self._spool)
        self.match_button.setText(f"一对多 {duplicates} · 查看原因" if duplicates else "Match report")
        self.match_summary_label.setText(text)
        self.match_summary_label.setToolTip(self._match_summary)

    def _fill_row(self, table: QTableWidget, index: int, row: dict):
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                       | Qt.ItemFlag.ItemIsSelectable)
        check.setCheckState(Qt.CheckState.Checked if row["checked"] else Qt.CheckState.Unchecked)
        check.setData(ROW_ROLE, id(row))
        table.setItem(index, 0, check)
        values = (
            row["wafer"], row["lot"], row["tool_sn"], row["pad"], row["die"],
            str(row["field_x"]), str(row["field_y"]), row["timestamp"],
            row.get("match") or "—",
            row["ref_type"] or "Accuracy", row["sme_name"],
        )
        for column, value in enumerate(values, 1):
            item = QTableWidgetItem(str(value))
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if COLUMNS[column] == "Ref Type":
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            if COLUMNS[column] == "Match":
                item.setToolTip(row.get("match_note") or "no reference row matched")
            table.setItem(index, column, item)
        stored = row.get("parameters") or {}
        for offset, name in enumerate(self._selected_parameters()):
            value = stored.get(name, float("nan"))
            filled = value is not None and np.isfinite(value)
            text = str(value) if filled else ""
            item = QTableWidgetItem(text)
            if not row["matched"]:
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if not filled or row["problem"]:
                item.setBackground(QColor(150, 90, 40, 90))
                tooltip = row["problem"] or "empty REF value: kept as an empty slot"
                item.setToolTip(tooltip)
            table.setItem(index, len(COLUMNS) + offset, item)

    def _row_at(self, table: QTableWidget, index: int) -> dict | None:
        item = table.item(index, 0)
        if item is None:
            return None
        return self._row_ids.get(item.data(ROW_ROLE))

    def _rows_in(self, table: QTableWidget) -> list:
        return [row for row in (self._row_at(table, index)
                                for index in range(table.rowCount())) if row is not None]

    def _checked_rows(self, table: QTableWidget) -> list:
        rows = []
        for index in range(table.rowCount()):
            item = table.item(index, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            row = self._row_at(table, index)
            if row is not None:
                rows.append(row)
        return rows

    def _on_item_changed(self, table: QTableWidget, item: QTableWidgetItem):
        if item.column() == COLUMNS.index("Ref Type"):
            row = self._row_at(table, item.row())
            value = item.text().strip()
            if value and value != row["ref_type"]:
                row["ref_type"] = value
                self._dirty = True
                self.count_label.setText(self._flag_summary())
            table.blockSignals(True)
            item.setText(row["ref_type"])
            table.blockSignals(False)
            return
        if item.column() >= len(COLUMNS):
            row = self._row_at(table, item.row())
            name = self._parameters[item.column() - len(COLUMNS)]
            try:
                v = reference_parameter_value({name: item.text()}, name)
                row["parameters"][name] = None if np.isnan(v) else v
                if not self._archive_document:
                    row.setdefault("edited_values", {})[name] = row["parameters"][name]
                self._dirty = True
            except ArchiveError as error:
                self.status.setText(str(error))
            table.blockSignals(True)
            value = row["parameters"].get(name)
            filled = value is not None and np.isfinite(value)
            item.setText(str(value) if filled else "")
            item.setBackground(QColor() if filled else QColor(150, 90, 40, 90))
            item.setToolTip("" if filled else "Empty REF value")
            table.blockSignals(False)
            return
        if item.column() != 0:
            return
        row = self._row_at(table, item.row())
        if row is None:
            return
        row["checked"] = item.checkState() == Qt.CheckState.Checked
        self._update_actions()

    def _flag_summary(self) -> str:
        train = sum(1 for row in self._spool if row["flag"] == 1)
        test = len(self._spool) - train
        checked = sum(1 for row in self._spool if row["checked"])
        text = f"{len(self._spool)} spectra · {train} training · {test} testing"
        if checked:
            text += f" · {checked} ticked"
        kinds = sorted({row["ref_type"] for row in self._spool if row["ref_type"]})
        if len(kinds) > 1:
            parts = " / ".join(
                "%s %d" % (kind, sum(1 for row in self._spool if row["ref_type"] == kind))
                for kind in kinds
            )
            text += " · " + parts
        return text

    # -------------------------------------------------- grouping and bulk edits

    @staticmethod
    def _group_text(row: dict, key: str) -> str:
        value = row.get(key)
        if key in ("field_x", "field_y"):
            return str(int(value or 0))
        return str(value or "")

    def _set_checked(self, table: QTableWidget, rows, checked: bool) -> None:
        targets = {id(row) for row in rows}
        table.blockSignals(True)
        for index in range(table.rowCount()):
            row = self._row_at(table, index)
            item = table.item(index, 0)
            if row is None or item is None or id(row) not in targets:
                continue
            row["checked"] = checked
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        table.blockSignals(False)
        self._update_actions()

    def _move_rows(self, rows, flag: int) -> None:
        self._dirty |= bool(rows)
        for row in rows:
            row["flag"] = int(flag)
            row["checked"] = False
        self._refresh_table()
        label = "train set" if flag == 1 else "test set"
        self.status.setText(f"{len(rows)} spectra moved to the {label}")

    def _set_ref_type(self, rows, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        self._dirty |= bool(rows)
        for row in rows:
            row["ref_type"] = text
        self._refresh_table()
        self.status.setText('Ref Type "%s" applied to %d spectra' % (text, len(rows)))

    def _drop_rows(self, rows) -> None:
        self._dirty |= bool(rows)
        removed = {id(r) for r in rows}
        self._spool = [r for r in self._spool if id(r) not in removed]
        self._refresh_table()
        self._sync_state()

    def _open_group_dialog(self, table: QTableWidget, title: str, key: str) -> None:
        rows = self._rows_in(table)
        counts = {}
        for row in rows:
            value = self._group_text(row, key)
            counts[value] = counts.get(value, 0) + 1
        dialog = GroupCheckDialog(
            f"Check By {title}", [(value, counts[value]) for value in sorted(counts)], self
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._apply_group_checks(table, key, dialog.chosen())

    def _apply_group_checks(self, table: QTableWidget, key: str, chosen) -> None:
        """Tick every row of the chosen group values (called after the dialog)."""
        picked = {str(value) for value in chosen}
        if not picked:
            return
        targets = [row for row in self._rows_in(table) if self._group_text(row, key) in picked]
        self._set_checked(table, targets, True)
        title = next((name for name, name_key in GROUP_KEYS if name_key == key), key)
        self.status.setText(f"{len(targets)} spectra ticked by {title}")

    def _targets(self, table: QTableWidget, rows) -> list:
        checked = self._checked_rows(table)
        if checked:
            return checked
        return self._rows_at(table, rows)

    def _rows_at(self, table: QTableWidget, indexes) -> list:
        rows = []
        for index in indexes:
            row = self._row_at(table, index)
            if row is not None:
                rows.append(row)
        return rows

    def _show_table_menu(self, table: QTableWidget, position):
        clicked = table.rowAt(position.y())
        selected = sorted({index.row() for index in table.selectionModel().selectedRows()})
        if clicked >= 0 and clicked not in selected:
            selected.append(clicked)
        selected.sort()
        if not selected:
            return
        menu = QMenu(self)
        for text, slot in (
            ("Check All", lambda: self._set_checked(table, self._rows_in(table), True)),
            ("Uncheck All", lambda: self._set_checked(table, self._rows_in(table), False)),
            ("Check Selected", lambda: self._set_checked(table, self._rows_at(table, selected), True)),
            ("Uncheck Selected", lambda: self._set_checked(table, self._rows_at(table, selected), False)),
        ):
            action = QAction(text, self)
            action.triggered.connect(slot)
            menu.addAction(action)
        check_by = menu.addMenu("Check By")
        for title, key in GROUP_KEYS:
            action = check_by.addAction(title)
            action.triggered.connect(
                lambda _checked=False, title=title, key=key:
                self._open_group_dialog(table, title, key)
            )
        menu.addSeparator()

        targets = self._targets(table, selected)
        if table is self.train_table:
            move = QAction("Set as Test Set (%d)" % len(targets), self)
            move.triggered.connect(lambda: self._move_rows(targets, 0))
        else:
            move = QAction("Set as Train Set (%d)" % len(targets), self)
            move.triggered.connect(lambda: self._move_rows(targets, 1))
        menu.addAction(move)

        ref = menu.addMenu("Set Ref Type (%d)" % len(targets))
        for choice in self._ref_type_choices():
            action = QAction(choice, ref)
            action.triggered.connect(
                lambda _checked=False, choice=choice: self._set_ref_type(targets, choice)
            )
            ref.addAction(action)
        everything = menu.addAction("Apply default Ref Type to all rows")
        everything.triggered.connect(
            lambda: self._set_ref_type(
                list(self._spool), self.ref_type_combo.currentText()
            )
        )
        menu.addSeparator()
        drop = QAction("Remove from list", self)
        drop.triggered.connect(lambda: self._drop_rows(targets))
        menu.addAction(drop)
        menu.exec(table.viewport().mapToGlobal(position))

    def _ref_type_choices(self) -> list:
        """The vendor's Select Type list; the dropdown replaces free typing."""
        return list(REF_TYPE_CHOICES)

    def _show_match_report(self):
        lines = []
        if self._reference is None:
            lines.append("No reference table loaded.")
        else:
            names = self._selected_parameters()
            hits = [row for row in self._spool if row["matched"]]
            misses = [row for row in self._spool if not row["matched"]]
            lines.append(
                f"{len(hits)} paired / {len(misses)} unmatched of {len(self._spool)} spectra "
                f"({self._match_mode()})"
            )
            if self._match_mode() == CUSTOM_MATCH_LABEL and self._match_profile is not None:
                lines.append("Profile: " + self._match_profile.label())
                lines.append(
                    f"Value rules: {len(self._match_profile.aliases)}; "
                    f"duplicate policy: {self._match_profile.duplicate_policy}"
                )
            rejected = {i: row["duplicate_refs"] for i, row in enumerate(self._spool)
                        if row.get("duplicate_refs")}
            if rejected:
                strict = (self._match_mode() == CUSTOM_MATCH_LABEL
                          and self._match_profile.duplicate_policy == "error")
                lines.append(duplicate_details(self._reference, rejected, names, strict=strict))
            for row in hits[:400]:
                values = ", ".join(
                    f"{name}={row['parameters'].get(name)}"
                    for name in names[:4]
                )
                lines.append(f"OK    {row['sme_name']}  [{row['match']}]  {values}")
            for row in misses[:400]:
                lines.append(f"MISS  {row['sme_name']}  {row['match_note']}")
        _notice(self, "Match report", "\n".join(lines), report=True)

    # -------------------------------------------------------------- build

    def _sync_state(self):
        imported = self._archive_document is not None
        ready = bool(self._spool) and (imported or bool(self._reference))
        self.parameter_button.setEnabled(imported or bool(self._reference))
        for widget in (self.match_combo, self.custom_match_button, self.match_button,
                       self.files_button, self.folder_button):
            widget.setEnabled(not imported)
        self.restore_button.setEnabled(imported and ready)
        self.archive_button.setText("Merge Archive…" if imported else "Import Archive…")
        self.build_button.setText("Save Archive As…" if imported else "Build Archive…")
        self.add_parameter_button.setEnabled(ready)
        checks = [a.isChecked() for a in self.channel_menu.actions()]
        self.channel_menu.clear()
        channels = self._spool[0]["channels"] if self._spool else ()
        for i, channel in enumerate(channels):
            action = self.channel_menu.addAction(channel.label)
            action.setToolTip(f"AOI {channel.aoi}° · AZI {channel.azi}° · {len(channel.wavelength)} points")
            action.setCheckable(True)
            action.setChecked(checks[i] if len(checks) == len(channels) else True)
            action.toggled.connect(self._channel_count)
        self.channel_menu.setToolTipsVisible(True)
        self._channel_count()
        self.match_controls.setVisible(not imported)
        self.reference_button.setText("Replace REF…" if imported else "Import Reference…")
        self.train_box.setEnabled(bool(self._spool))
        self.test_box.setEnabled(bool(self._spool))

    def _channel_count(self):
        actions = self.channel_menu.actions()
        self.channels_button.setEnabled(bool(actions))
        self._update_actions()
        self.channels_button.setText(f"Channels ({sum(a.isChecked() for a in actions)}/{len(actions)})")

    def _collect_entries(self, checked_only=False) -> tuple[list[ArchiveEntry], list[str]]:
        """Turn the table into builder entries; empty REF cells stay empty."""
        entries, blockers = [], []
        names = self._selected_parameters()
        if not names:
            return [], ["tick at least one parameter column"]
        actions = self.channel_menu.actions()
        if actions and not any(a.isChecked() for a in actions):
            return [], ["Select at least one channel"]
        for row in self._spool:
            if checked_only and not row["checked"]:
                continue
            name = row["sme_name"]
            if row["matrix"] is None or row["wavelength"] is None:
                blockers.append(f"{name}: {row.get('problem') or 'spectrum could not be decoded'}")
                continue
            count = int(row["matrix"].shape[1])
            if not (N_WL_MIN <= count <= N_WL_MAX):
                blockers.append(f"{name}: {count} wavelength points are not supported")
                continue
            if not row["matched"]:
                blockers.append(f"{name}: {row.get('match_note') or 'no reference row matches'}")
                continue
            stored = row.get("parameters") or {}
            values = []
            for column in names:
                value = stored.get(column, float("nan"))
                values.append(None if value is None or not np.isfinite(value) else float(value))
            channels = tuple(row.get("channels") or ())
            if actions and not all(a.isChecked() for a in actions):
                if [c.label for c in channels] != [a.text() for a in actions]:
                    return [], ["Channel lists differ between samples"]
                channels = tuple(c for c, a in zip(channels, actions) if a.isChecked())
            entries.append(ArchiveEntry(
                sme_path=row["path"] if self._archive_document else row["path"].replace("\\", "/"),
                wafer=row["wafer"], lot=row["lot"], tool_sn=row["tool_sn"],
                pad=row["pad"], die=row["die"],
                field_x=row["field_x"], field_y=row["field_y"],
                timestamp=row["timestamp"],
                parameter=values[0],
                parameters=tuple(values),
                wavelength=np.asarray(row["wavelength"], dtype="<f8"),
                matrix=np.asarray(row["matrix"], dtype="<f8"),
                ref_type=row["ref_type"],
                test_flag=int(row["flag"]),
                channels=channels,
                separator=getattr(row.get("file"), "separator", b""),
                split_extra=getattr(row.get("file"), "split_extra", 0),
                sample_metadata=row.get("sample_metadata", b""),
            ))
        if not self._archive_document:
            entries.sort(key=lambda entry: (entry.wafer, entry.timestamp))
        return entries, blockers

    def restore(self):
        from .archive_restore import restore_archive
        if not self._archive_document:
            return
        entries, blockers = self._collect_entries()
        if blockers or not entries:
            _notice(self, "Restore", "\n".join(blockers[:8]) or "No spectra")
            return
        parent = QFileDialog.getExistingDirectory(self, "Restore · 选择输出位置")
        if not parent:
            return
        base = Path(parent) / (self._archive_document.path.stem + "_Restore")
        target = base
        number = 1
        while target.exists():
            number += 1
            target = base.with_name(f"{base.name}_{number}")
        names = self._selected_parameters()
        try:
            archive_task(self, "Restoring and verifying SME files…",
                         lambda: restore_archive(target, entries, names))
        except Exception as error:
            _notice(self, "Restore failed", str(error))
            return
        self.status.setText(f"已恢复 {len(entries)} 个 SME 和 REF.xlsx · {target}")

    def _set_jp_version(self, version):
        self._jp_version = version
        self.jp_version_label.setText(f"Output · {version}")

    def build_archive(self, checked_only=False):
        entries, blockers = self._collect_entries(checked_only)
        if not entries:
            _notice(self, "Nothing to write", "\n".join(blockers[:10])
                                or "No usable spectrum.")
            return
        if blockers:
            sample = "\n".join(blockers[:8])
            more = "" if len(blockers) <= 8 else f"\n… and {len(blockers) - 8} more"
            answer = _notice(
                self, "Some spectra are not usable",
                f"{len(blockers)} spectra will be skipped:\n{sample}{more}\n\n"
                f"Write the remaining {len(entries)} spectra?", question=True,
            )
            if not answer:
                return
        names = self._selected_parameters()
        source_version = self._archive_document.jp_version if self._archive_document else None
        config = ArchiveConfigDialog(names, self, jp_version=self._jp_version,
                                     source_jp_version=source_version)
        if config.exec() != QDialog.DialogCode.Accepted:
            return
        jp_version = config.jp_version
        suggested = f"{config.file_stem}.xar"
        path, _ = QFileDialog.getSaveFileName(
            self, f"Save Archive · {jp_version}", suggested, "Archive files (*.xar);;All files (*)"
        )
        if not path:
            return
        if Path(path).resolve() in self._sources:
            _notice(self, "Cannot overwrite source", "Choose a new archive name.")
            return
        report_path = Path(path).with_suffix(".txt")
        if Path(path).suffix.lower() == ".txt":
            _notice(self, "Save Archive", "请选择 .xar 文件名，.txt 用于保存统计报告。")
            return
        if report_path.exists() and not _notice(
                self, "覆盖统计报告？", f"{report_path} 已存在。是否覆盖该报告并继续保存 Archive？", question=True):
            return
        blank_report = []
        if config.mode == "inner":
            positions = [names.index(name) for name in config.chosen_inner()]
            blank_report = blank_extreme_parameters(entries, positions)
        try:
            multi = any(len(entry.channels) > 1 for entry in entries if entry.channels)
            template = (self._archive_document.layout if self._archive_document else
                        load_multi_template() if multi else load_template())
            summary = archive_task(
                self, f"Writing and verifying {jp_version} archive…",
                lambda: write_archive(path, entries, template, parameter_names=names,
                                      split=True if self._split else None, jp_version=jp_version))
        except (ArchiveError, OSError, ValueError, struct.error) as error:
            _notice(self, "Cannot write archive", str(error))
            self.status.setText(f"Failed: {error}")
            return
        self._set_jp_version(summary.jp_version)
        if (not checked_only and not blockers and config.mode == "alldata"
                and len(names) == len(self._parameter_columns)
                and all(a.isChecked() for a in self.channel_menu.actions())):
            self._dirty = False
        kinds = {}
        for entry in entries:
            kinds[entry.ref_type] = kinds.get(entry.ref_type, 0) + 1
        ref_text = " / ".join(
            "%s %d" % (name, count) for name, count in sorted(kinds.items())
        ) or "—"
        empties = sum(
            1 for entry in entries
            for value in entry.parameter_values(len(names))
            if value is None
        )
        inner_text = ""
        if blank_report:
            inner_text = " Inner: " + "; ".join(
                f"{names[index]} {cut} low + {cut} high of {count}"
                for index, count, cut in blank_report
            ) + "."
        self.status.setText(
            f"✓ Saved {summary.path.name} · {jp_version}: {summary.record_count} records, "
            f"{summary.size_bytes:,} bytes, {summary.train_count} training / "
            f"{summary.test_count} testing, Ref Type {ref_text}, "
            f"{len(names)} parameter column(s), {empties} empty value(s)."
            f"{inner_text} "
            "Read-back verification passed."
        )
        self._save_report = archive_report(
            summary, entries, mode="Inner" if config.mode == "inner" else "All Data",
            blank_report=blank_report, skipped=len(blockers))
        try:
            save_report(report_path, self._save_report)
            self.status.setText(self.status.text() + f"  Report: {report_path.name}")
        except OSError as error:
            self.status.setText(f"Archive 已保存，统计报告写入失败：{error}")
            _notice(self, "统计报告写入失败", f"Archive 已保存。可从保存详情复制报告。\n{error}")
        self.save_details.show()
