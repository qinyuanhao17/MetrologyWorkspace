import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QInputDialog
from metrology_app.archive_builder import ArchiveError, read_archive
from metrology_app.archive_window import ArchiveWindow, COLUMNS
from tests.test_archive_codec import sample, encode

APP = QApplication.instance() or QApplication([])


class EditingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "original.xar"
        self.original = encode([sample(i) for i in range(10)])
        self.path.write_bytes(self.original)
        self.w = ArchiveWindow()
        self.addCleanup(self.w.deleteLater)
        self.w.load_document(read_archive(self.path))

    def test_save_companion_counts_samples_separately_from_channels(self):
        from PyQt6.QtWidgets import QDialog
        target = self.path.with_name("export.xar")
        report = target.with_suffix(".txt")
        with patch("metrology_app.archive_window.ArchiveConfigDialog") as config, \
             patch("metrology_app.archive_window.QFileDialog.getSaveFileName", return_value=(str(target), "")), \
             patch("metrology_app.archive_window._notice", return_value=False) as notice:
            config.return_value.exec.return_value = QDialog.DialogCode.Accepted
            config.return_value.mode = "alldata"
            config.return_value.jp_version = "JP6.1"
            self.w.build_archive()
            notice.assert_not_called()
            text = report.read_text(encoding="utf-8-sig")
            self.assertIn("JP6.1", text)
            self.assertIn("Train 9    Test 1", text)
            self.assertIn("光谱样本 9    通道记录 54", text)
            self.assertIn("T1    合计 1    Accuracy 1", text)
            self.assertIn("T0    合计 1    Precision 1", text)
            self.assertIn("厚度", text)
            report.write_text("keep")
            self.w.build_archive()
            self.assertEqual(report.read_text(), "keep")
            notice.assert_called_once()

    def test_tick_is_not_train_and_move_is_explicit(self):
        w = self.w
        self.assertEqual((w.train_table.rowCount(), w.test_table.rowCount()), (9, 1))
        w.test_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        entries, errors = w._collect_entries(True)
        self.assertFalse(errors)
        self.assertEqual([e.test_flag for e in entries], [0])
        w._move_rows(w._checked_rows(w.test_table), 1)
        self.assertEqual(w.train_table.rowCount(), 10)
        self.assertFalse(w._checked_rows(w.train_table))

    def test_edit_columns_and_export_copy(self):
        w = self.w
        with patch.object(QInputDialog, "getText", return_value=("New", True)):
            w.add_parameter()
        w.test_table.item(0, len(COLUMNS)+2).setText("0.125")
        w._apply_parameter_choice(["New"])
        entries, errors = w._collect_entries()
        self.assertFalse(errors)
        self.assertEqual(entries[0].parameters, (0.125,))
        w._archive_document.save_as(self.path.with_name("copy.xar"), entries=entries, parameter_names=["New"])
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_subset_and_merge(self):
        w = self.w
        other = self.path.with_name("second.xar")
        other.write_bytes(encode([sample(11)]))
        w.load_document(read_archive(other))
        self.assertEqual(len(w._spool), 11)
        with self.assertRaises(ArchiveError):
            w.load_document(read_archive(other))
        w.channel_menu.actions()[0].setChecked(False)
        self.assertEqual(len(w._collect_entries()[0][0].channels), 5)

    def test_original_protected_and_no_op_roundtrip(self):
        doc = self.w._archive_document
        with self.assertRaises(ArchiveError):
            doc.save_as(self.path)
        target = self.path.with_name("copy.xar")
        doc.save_as(target, entries=self.w._collect_entries()[0])
        self.assertEqual(target.read_bytes(), self.original)

    def test_ref_replacement_requires_complete_match(self):
        w = self.w
        ref = self.path.with_suffix(".csv")
        ref.write_text("Time,Depth\n20000101000000648,1\n")
        with patch("metrology_app.archive_window._notice"):
            self.assertFalse(w.preset_reference([ref]))
        self.assertEqual(w._selected_parameters(), ("厚度", "P2"))
        ref.write_text("Time,Depth\n" + "".join(f"{r['timestamp']},{i}\n" for i, r in enumerate(w._spool)))
        with patch("metrology_app.archive_window._notice", return_value=True):
            self.assertTrue(w.preset_reference([ref]))
        self.assertEqual([e.parameters for e in w._collect_entries()[0]], [(float(i),) for i in range(10)])

    def test_type_channel_and_missing_value_survive_refresh(self):
        w = self.w
        w.channel_menu.actions()[0].setChecked(False)
        w.test_table.item(0, COLUMNS.index("Ref Type")).setText("New type")
        w.test_table.item(0, len(COLUMNS)).setText("")
        w._drop_rows([w._spool[-1]])
        entries, errors = w._collect_entries()
        self.assertFalse(errors)
        self.assertEqual(len(entries), 9)
        self.assertEqual(len(entries[0].channels), 5)
        self.assertEqual(entries[0].ref_type, "New type")
        self.assertIsNone(entries[0].parameters[0])
        with patch("metrology_app.archive_window._notice", return_value=False):
            self.assertFalse(w._confirm_discard())

    def test_restore_from_window_exports_all_channels_and_ref_without_overwriting(self):
        from openpyxl import load_workbook
        from metrology_app.sme_spectra import parse_sme_file
        import numpy as np

        self.assertTrue(self.w.restore_button.isEnabled())
        with patch("metrology_app.archive_window.QFileDialog.getExistingDirectory",
                   return_value=str(self.path.parent)):
            self.w.restore_button.click()
            self.w.restore_button.click()
        root = self.path.parent / "original_Restore"
        self.assertTrue((self.path.parent / "original_Restore_2" / "REF.xlsx").is_file())
        rows = list(load_workbook(root / "REF.xlsx").active.values)
        self.assertEqual(len(rows), 11)
        self.assertEqual(len(list((root / "Spectra").glob("*.sme"))), 10)
        for row, entry in zip(rows[1:], read_archive(self.path).entries()):
            self.assertEqual(row[7], entry.timestamp)
            self.assertEqual(row[9:], (entry.test_flag, entry.ref_type, *entry.parameters))
            spectrum = parse_sme_file(root / "Spectra" / row[8])
            self.assertEqual(len(spectrum.channels), 6)
            for actual, expected in zip(spectrum.channels, entry.channels):
                np.testing.assert_array_equal(actual.numeric[:, 8:].T, expected.matrix)
        self.w.clear_all()
        self.assertFalse(self.w.restore_button.isEnabled())

    def test_failed_restore_cleans_partial_spectra(self):
        from metrology_app.archive_restore import restore_archive
        target = self.path.parent / "restore"
        doc = read_archive(self.path)
        with patch("metrology_app.archive_restore.parse_sme_file", side_effect=ValueError("bad SME")):
            with self.assertRaises(ValueError):
                restore_archive(target, doc.entries(), doc.columns)
        self.assertFalse(target.exists())
        self.assertEqual(self.path.read_bytes(), self.original)
