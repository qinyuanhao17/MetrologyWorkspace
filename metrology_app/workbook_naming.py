"""Construct a Match Workbook filename from the user's project details."""

from pathlib import Path, PureWindowsPath
import re

from PyQt6.QtCore import QDateTime, Qt
from PyQt6.QtWidgets import (QCheckBox, QDateEdit, QDialog, QDialogButtonBox,
                             QFormLayout, QLabel, QLineEdit, QTimeEdit)


FIELDS = ("Project", "Layer", "Site", "Version")
INVALID_FILENAME_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def legacy_fields(path):
    if path is None:
        return {}
    parts = Path(path).stem.split("_")
    values, suffix = parts[:4], parts[4:]
    if len(values) != 4 or not all(values):
        return {}
    if suffix and not re.fullmatch(r"\d{8}(?:_\d{4})?|\d{4}", "_".join(suffix)):
        return {}
    return dict(zip(FIELDS, values))


def choose_workbook_name(parent, defaults):
    dialog = QDialog(parent, objectName="workbookNameDialog")
    dialog.setWindowTitle("Name Match Workbook")
    dialog.setMinimumWidth(460)
    form = QFormLayout(dialog)
    editors = {}
    for label in FIELDS:
        editor = QLineEdit(defaults.get(label, ""), dialog, objectName=label)
        editors[label] = editor
        form.addRow(label, editor)

    now = QDateTime.currentDateTime()
    date = QDateEdit(now.date(), dialog, objectName="workbookDateInput")
    date.setDisplayFormat("yyyy-MM-dd")
    date.setCalendarPopup(True)
    time = QTimeEdit(now.time(), dialog, objectName="workbookTimeInput")
    time.setDisplayFormat("HH:mm")
    date_enabled = QCheckBox("Date", dialog, objectName="workbookDateEnabled")
    time_enabled = QCheckBox("Time", dialog, objectName="workbookTimeEnabled")
    for toggle, editor in ((date_enabled, date), (time_enabled, time)):
        toggle.setChecked(True)
        toggle.toggled.connect(editor.setEnabled)
        form.addRow(toggle, editor)

    preview = QLabel(dialog)
    preview.setTextFormat(Qt.TextFormat.PlainText)
    preview.setWordWrap(True)
    form.addRow("File Name", preview)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                               QDialogButtonBox.StandardButton.Cancel, parent=dialog)
    proceed = buttons.button(QDialogButtonBox.StandardButton.Ok)
    proceed.setText("Continue")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)

    def values():
        return {label: editor.text().strip() for label, editor in editors.items()}

    def update_preview():
        parts = list(values().values())
        error = ""
        if not all(parts):
            error = "Enter Project, Layer, Site and Version."
        elif any(INVALID_FILENAME_CHARACTERS.search(part) for part in parts):
            error = "Remove characters that Windows does not allow in file names."
        if date_enabled.isChecked():
            parts.append(date.date().toString("yyyyMMdd"))
        if time_enabled.isChecked():
            parts.append(time.time().toString("HHmm"))
        filename = "_".join(parts) + ".mwkb"
        if PureWindowsPath(filename).is_reserved():
            error = "Choose a file name that Windows does not reserve."
        preview.setText(error or filename)
        proceed.setEnabled(not error)

    for editor in editors.values():
        editor.textChanged.connect(update_preview)
    date.dateChanged.connect(update_preview)
    time.timeChanged.connect(update_preview)
    date_enabled.toggled.connect(update_preview)
    time_enabled.toggled.connect(update_preview)
    update_preview()
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return preview.text(), values()
        return None
    finally:
        dialog.deleteLater()
