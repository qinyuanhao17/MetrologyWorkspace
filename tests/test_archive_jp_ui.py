"""JP output selection through Build Archive and Save Archive As."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QFileDialog

from metrology_app.archive_builder import ArchiveError, load_template, read_archive, write_archive
from metrology_app.archive_window import ArchiveConfigDialog, ArchiveWindow
from tests.test_archive_codec import sample

APP = QApplication.instance() or QApplication([])


class ArchiveJPTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.window = ArchiveWindow()
        self.addCleanup(self.window.deleteLater)

    def save(self, filename, initial_version, selected_version):
        def configure(dialog):
            tabs = dialog.jp_version_tabs
            self.assertEqual(tabs.tabText(tabs.currentIndex()), initial_version)
            self.assertTrue(tabs.whatsThis())
            labels = [tabs.tabText(i) for i in range(tabs.count())]
            tabs.setCurrentIndex(labels.index(selected_version))
            dialog.product_edit.setText("Product")
            dialog.layer_edit.setText("Layer")
            self.assertIn(selected_version, dialog.preview.text())
            if initial_version != selected_version and self.window._archive_document:
                self.assertIn(initial_version, dialog.preview.text())
                dialog.inner_radio.setChecked(True)
                self.assertIn("Inner", dialog.preview.text())
                dialog.alldata_radio.setChecked(True)
                self.assertNotIn("Inner", dialog.preview.text())
            dialog._accept()
            return dialog.result()

        target = self.root / filename
        with patch.object(ArchiveConfigDialog, "exec", configure), \
                patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")), \
                patch("metrology_app.archive_window._notice") as notice:
            self.window.build_archive()
            notice.assert_not_called()
        self.assertIn(selected_version, self.window.status.text())
        self.assertEqual(read_archive(target).jp_version, selected_version)
        return target

    def test_new_build_uses_default_and_writes_selected_version(self):
        self.window._rebuild_parameter_menu(["P1", "P2"])
        with patch.object(self.window, "_collect_entries", return_value=([sample(2, [45])], [])):
            self.save("default.xar", "JP6.1", "JP6.1")
            self.save("legacy.xar", "JP6.1", "JP5.2")
        self.window.clear_all()
        self.assertIn("JP6.1", self.window.jp_version_label.text())

    def test_import_preserves_version_and_conversion_does_not_change_source(self):
        source = self.root / "source.xar"
        write_archive(source, [sample(2, [45])], load_template(),
                      parameter_names=["P1", "P2"], jp_version="JP5.2")
        original = source.read_bytes()
        self.window.load_document(read_archive(source))
        self.assertIn("JP5.2", self.window.status.text())
        self.save("copy.xar", "JP5.2", "JP5.2")
        other = self.save("converted.xar", "JP5.2", "JP6.1")
        self.assertEqual(source.read_bytes(), original)
        with self.assertRaisesRegex(ArchiveError, "JP"):
            self.window.load_document(read_archive(other))
        self.assertEqual(self.window.train_table.rowCount(), 1)

    def test_cancelling_version_change_leaves_selection_alone(self):
        def cancel(dialog):
            dialog.jp_version_tabs.setCurrentIndex(1)
            dialog.reject()
            return dialog.result()

        self.window._rebuild_parameter_menu(["P1", "P2"])
        with patch.object(self.window, "_collect_entries", return_value=([sample(2, [45])], [])), \
                patch.object(ArchiveConfigDialog, "exec", cancel), \
                patch.object(QFileDialog, "getSaveFileName") as save:
            self.window.build_archive()
            save.assert_not_called()
        self.assertIn("JP6.1", self.window.jp_version_label.text())

    def test_cancel_filename_or_failed_write_keeps_imported_version(self):
        source = self.root / "source.xar"
        write_archive(source, [sample(2, [45])], load_template(),
                      parameter_names=["P1", "P2"], jp_version="JP5.2")
        self.window.load_document(read_archive(source))

        def convert(dialog):
            self.assertEqual(dialog.jp_version, "JP5.2")
            dialog.jp_version_tabs.setCurrentIndex(0)
            dialog.product_edit.setText("Product")
            dialog.layer_edit.setText("Layer")
            dialog._accept()
            return dialog.result()

        with patch.object(ArchiveConfigDialog, "exec", convert), \
                patch.object(QFileDialog, "getSaveFileName", side_effect=[
                    ("", ""), (str(self.root / "new.xar"), "")]), \
                patch("metrology_app.archive_window.archive_task", side_effect=OSError("failed")), \
                patch("metrology_app.archive_window._notice") as notice:
            self.window.build_archive()
            self.window.build_archive()
            notice.assert_called_once()
        self.assertIn("JP5.2", self.window.jp_version_label.text())
