"""Save file names that also exist as folders in the chosen directory."""

import tempfile
import unittest
from pathlib import Path

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit


APP = QApplication.instance() or QApplication([])


class SaveFileDialogTests(unittest.TestCase):
    def test_typing_a_folder_name_saves_a_sibling_file(self):
        from metrology_app.file_dialogs import choose_save_file

        cases = (("Wafer Results", ".mwkb"), ("Wafer Results.v2", ".xlsx"))
        for name, suffix in cases:
            with self.subTest(name=name, suffix=suffix), tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                (directory / name).mkdir()

                def enter_name():
                    dialog = APP.activeModalWidget()
                    field = dialog.findChild(QLineEdit, "fileNameEdit")
                    field.setFocus()
                    field.selectAll()
                    QTest.keyClicks(field, name)
                    buttons = dialog.findChild(QDialogButtonBox)
                    buttons.button(QDialogButtonBox.StandardButton.Save).click()
                    if dialog.isVisible():
                        dialog.reject()

                QTimer.singleShot(0, enter_name)
                path = choose_save_file(None, "Save Report", str(directory / f"report{suffix}"),
                                        f"Report (*{suffix})", suffix=suffix)
                self.assertEqual(Path(path), directory / f"{name}{suffix}")
