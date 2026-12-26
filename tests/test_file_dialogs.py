"""Save file names that also exist as folders in the chosen directory."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtWidgets import QFileDialog, QMessageBox

from metrology_app.file_dialogs import choose_save_file


class SaveFileDialogTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(QFileDialog, "exec", side_effect=AssertionError("Use native save picker"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_native_save_preserves_sibling_filename_and_suffix(self):
        for name, suffix in (("Wafer Results", ".mwkb"), ("Wafer Results.v2", ".xlsx")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                stem = Path(folder) / name
                stem.mkdir()
                target = str(stem) + suffix
                pattern = f"Report (*{suffix})"
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(stem), pattern)) as save:
                    path = choose_save_file(None, "Save Report", target, pattern, suffix=suffix)
                save.assert_called_once_with(None, "Save Report", target, pattern)
                self.assertEqual(path, target)

    def test_added_extension_requires_overwrite_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "report.xlsx"
            target.touch()
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target.with_suffix("")), "")), \
                    patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
                self.assertEqual(choose_save_file(None, "Save", target, "*.xlsx", suffix="xlsx"), "")
                confirm.assert_called_once()

    def test_cancel_native_save(self):
        with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
            self.assertEqual(choose_save_file(None, "Save", "file.xlsx", "*.xlsx", suffix="xlsx"), "")
