"""Archive Builder Inner archives: extreme blanking, file naming, config dialog."""

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog  # noqa: E402

from metrology_app.archive_builder import (  # noqa: E402
    N_WL,
    ArchiveEntry,
    load_template,
    read_archive,
    write_archive,
)
from metrology_app.archive_window import (  # noqa: E402
    INNER_FRACTION,
    ArchiveConfigDialog,
    archive_file_stem,
    archive_name_problem,
    blank_extreme_parameters,
)

APP = QApplication.instance() or QApplication([])
WHEN = datetime(2026, 11, 15, 15, 41)


class Stub:
    """Minimal entry: only the parameter side matters for the blanking helper."""

    def __init__(self, values):
        self.parameters = tuple(values)
        self.parameter = self.parameters[0] if self.parameters else None

    def parameter_values(self, count=None):
        return tuple(self.parameters)


class NamingTests(unittest.TestCase):
    def test_inner_name_matches_the_requested_pattern(self):
        stem = archive_file_stem("DDJOB", "M212CMP", "inner", "Test", WHEN)
        self.assertEqual(stem, "DDJOB_M212CMP_Inner_202611151541_Test")

    def test_alldata_name_drops_the_optional_note(self):
        stem = archive_file_stem("DDJOB", "M212CMP", "alldata", "", WHEN)
        self.assertEqual(stem, "DDJOB_M212CMP_Alldata_202611151541")

    def test_naming_fields_reject_spaces_and_chinese(self):
        self.assertIsNone(archive_name_problem("DDJOB", "M212CMP", "Test"))
        self.assertIsNone(archive_name_problem("DDJOB", "M212CMP", ""))
        self.assertIn("Product is required", archive_name_problem("", "M212CMP"))
        self.assertIn("Layer is required", archive_name_problem("DDJOB", "  "))
        self.assertIn("Note", archive_name_problem("DDJOB", "M212CMP", "测试"))
        self.assertIn("Product", archive_name_problem("DD JOB", "M212CMP"))


class BlankingTests(unittest.TestCase):
    def test_hundred_values_lose_the_lowest_and_highest_fifteen(self):
        entries = [Stub([float(value)]) for value in range(1, 101)]
        report = blank_extreme_parameters(entries, [0])
        self.assertEqual(report, [(0, 100, 15)])
        kept = [entry.parameters[0] for entry in entries if entry.parameters[0] is not None]
        self.assertEqual(kept, [float(value) for value in range(16, 86)])
        self.assertEqual(sum(1 for entry in entries if entry.parameters[0] is None), 30)

    def test_small_set_rounds_to_two_per_end(self):
        entries = [Stub([float(value)]) for value in range(1, 11)]
        blank_extreme_parameters(entries, [0])
        kept = sorted(entry.parameters[0] for entry in entries
                      if entry.parameters[0] is not None)
        self.assertEqual(kept, [3.0, 4.0, 5.0, 6.0, 7.0, 8.0])

    def test_duplicate_values_are_cut_by_count_not_by_threshold(self):
        entries = [Stub([5.0]) for _ in range(100)]
        blank_extreme_parameters(entries, [0])
        self.assertEqual(sum(1 for entry in entries if entry.parameters[0] is None), 30)

    def test_only_the_analysed_columns_change(self):
        entries = [Stub([float(index), 100.0 - index, 7.0]) for index in range(50)]
        blank_extreme_parameters(entries, [0, 2])
        self.assertEqual(
            sum(1 for entry in entries if entry.parameters[2] is None), 16
        )
        self.assertEqual(
            [entry.parameters[1] for entry in entries], [100.0 - index for index in range(50)]
        )

    def test_empty_values_are_not_counted_twice(self):
        entries = [Stub([1.0]), Stub([None]), Stub([3.0]), Stub([4.0])]
        report = blank_extreme_parameters(entries, [0])
        self.assertEqual(report, [(0, 3, 0)])
        self.assertIsNone(entries[1].parameters[0])
        self.assertEqual([entry.parameters[0] for entry in entries[:1] + entries[2:]],
                         [1.0, 3.0, 4.0])

    def test_fraction_matches_the_documented_value(self):
        self.assertEqual(INNER_FRACTION, 0.15)


class ConfigDialogTests(unittest.TestCase):
    def setUp(self):
        self.dialog = ArchiveConfigDialog(["DEP01", "DEP02", "DEP03"], when=WHEN)

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()
        APP.processEvents()

    def test_alldata_is_the_default_and_inner_is_disabled(self):
        self.assertEqual(self.dialog.mode, "alldata")
        self.assertTrue(self.dialog.alldata_radio.isChecked())
        self.assertFalse(self.dialog.inner_box.isEnabled())
        self.assertTrue(self.dialog.inner_box.isHidden())
        self.assertEqual(self.dialog.chosen_inner(), ["DEP01", "DEP02", "DEP03"])

    def test_choosing_inner_enables_the_parameter_list(self):
        self.dialog.inner_radio.setChecked(True)
        self.assertEqual(self.dialog.mode, "inner")
        self.assertTrue(self.dialog.inner_box.isEnabled())
        self.assertFalse(self.dialog.inner_box.isHidden())
        self.dialog._set_inner_checks(Qt_Unchecked)
        self.assertEqual(self.dialog.chosen_inner(), [])

    def test_preview_tracks_the_naming_fields(self):
        self.dialog.inner_radio.setChecked(True)
        self.dialog.product_edit.setText("DDJOB")
        self.dialog.layer_edit.setText("M212CMP")
        self.dialog.note_edit.setText("Test")
        self.assertIn("DDJOB_M212CMP_Inner_202611151541_Test.xar", self.dialog.preview.text())

    def test_accept_builds_the_stem_from_the_fields(self):
        self.dialog.inner_radio.setChecked(True)
        self.dialog.product_edit.setText("DDJOB")
        self.dialog.layer_edit.setText("M212CMP")
        self.dialog.note_edit.setText("Test")
        self.dialog._set_inner_checks(Qt_Checked)
        self.dialog._accept()
        self.assertEqual(self.dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(self.dialog.file_stem,
                         "DDJOB_M212CMP_Inner_202611151541_Test")
        self.assertEqual(self.dialog.mode, "inner")


class InnerWriteTests(unittest.TestCase):
    """End to end: real bytes, read back through the archive parser."""

    def test_inner_archive_keeps_records_but_empties_the_ends(self):
        n_wl = N_WL
        wavelength = np.linspace(240.0, 900.0, n_wl).astype("<f8")
        matrix = np.zeros((16, n_wl), dtype="<f8")
        entries = []
        for index in range(20):
            entries.append(ArchiveEntry(
                sme_path=f"C:/tmp/Shape_{index:03d}.sme",
                wafer="W01", lot="L01", tool_sn="TOOL01", pad="PAD", die=str(index),
                field_x=index, field_y=-1,
                timestamp=f"202601010000{index:05d}",
                parameter=float(index + 1),
                wavelength=wavelength.copy(),
                matrix=matrix.copy(),
                ref_type="Accuracy",
                test_flag=1,
                parameters=(float(index + 1),),
            ))
        report = blank_extreme_parameters(entries, [0])
        self.assertEqual(report, [(0, 20, 3)])
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "inner.xar"
            summary = write_archive(target, entries, load_template(),
                                    parameter_names=["DEP01"])
            self.assertEqual(summary.record_count, 20)
            document = read_archive(target)
            values = [sample.parameters[0] for sample in document.samples]
        self.assertEqual(len(values), 20)
        self.assertEqual([value is None for value in values],
                         [True] * 3 + [False] * 14 + [True] * 3)
        finite = [value for value in values if value is not None]
        self.assertEqual(finite, [float(value) for value in range(4, 18)])


# ``Qt.CheckState`` is imported late so the module keeps numpy/PyQt ordering clear.
from PyQt6.QtCore import Qt  # noqa: E402

Qt_Checked = Qt.CheckState.Checked
Qt_Unchecked = Qt.CheckState.Unchecked


if __name__ == "__main__":
    unittest.main()
