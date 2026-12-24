"""Derived spectra, original Wafer IDs and local Mark2 round trips."""
from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from metrology_app.sme_spectra import LoadResult, parse_sme_file
from metrology_app.spectra_mark2 import project, caption
from metrology_app.spectra_statistics import export_statistics, rebuild_mark2
from metrology_app.spectra_viewer import SpectraViewerWindow
from metrology_app.spectra_workbook import snapshot, restore
from tests.test_spectra_viewer import make_spectrum
from tests.test_type2_v51_integration import sources
from tests.test_wafer_id_mapping import fixtures
from metrology_app.matching_window import MatchingWindow


class DerivedSpectraTests(unittest.TestCase):
    def test_two_channels_zero_variance_and_exclusive_output(self):
        first = make_spectrum(1)
        ch = first.channels[0]
        extra = replace(ch, metadata={**ch.metadata, "channel_id": 2},
                        spectrum_type="reflectance", numeric=ch.numeric[:, :2])
        spectra = [replace(make_spectrum(d), channels=(ch, extra)) for d in (1, 2)]
        with TemporaryDirectory() as folder:
            for version in ("SE3.3", "SE3.5"):
                paths, issues = export_statistics(spectra, folder, version=version)
                self.assertEqual(issues, [])
                mean, sigma = map(parse_sme_file, paths)
                self.assertEqual(mean.channels[0].metadata["version"], version)
                np.testing.assert_equal(mean.channels[0].numeric, ch.numeric)
                self.assertEqual(sigma.channels[0].spectrum_type, "mueller")
                np.testing.assert_equal(sigma.channels[0].numeric[:, 8:], 0)
                np.testing.assert_equal(sigma.channels[1].numeric[:, 1], 0)
                self.assertNotEqual(mean.identity.die_seq, sigma.identity.die_seq)
            self.assertEqual(len(list(paths[0].parent.glob("*.sme"))), 2)

    def test_single_observation_does_not_invent_sigma(self):
        with TemporaryDirectory() as folder:
            files, warnings = export_statistics([make_spectrum(1)], folder)
            self.assertEqual(len(files), 1)
            self.assertIn("3Sigma", warnings[0])

    def test_rebuilt_samples_preserve_identity_coordinates_and_channel_values(self):
        source = make_spectrum(1, wafer="W_A", pad="First_PAD")
        with TemporaryDirectory() as folder:
            outputs, warnings = rebuild_mark2([source], folder, {source.key: "Tool / A"})
            self.assertFalse(warnings)
            result = parse_sme_file(outputs[0])
            self.assertEqual(result.identity.wafer, "W_A")
            self.assertEqual(result.identity.pad, "First_PAD")
            self.assertEqual((result.x_mm, result.y_mm), (source.x_mm, source.y_mm))
            np.testing.assert_equal(result.channels[0].numeric, source.channels[0].numeric)

    def test_conflicting_labels_cannot_be_resolved_by_table_order(self):
        from copy import deepcopy
        _, _, labels, spectra = sources()
        other = deepcopy(labels["records"][0])
        other["identity"][0] = "unrelated.sme"
        other["values"][0] = "Other"
        labels["records"][0]["identity"][0] = "first.sme"
        labels["records"].append(other)
        with self.assertRaisesRegex(ValueError, "Conflicting Mark2"):
            project(labels, spectra)

    def test_exact_wavelength_sigma_reports_omitted_points(self):
        first, second = make_spectrum(1), make_spectrum(2)
        ch = second.channels[0]
        numeric = ch.numeric.copy()
        numeric[0, 0] = 210
        numeric[:, 8] += 2
        second = replace(second, channels=(replace(ch, wavelength=numeric[:, 0], numeric=numeric),))
        with TemporaryDirectory() as folder:
            files, warnings = export_statistics([first, second], folder, ("3Sigma",))
            self.assertIn("omitted 2", warnings[0])
            sigma = parse_sme_file(files[0]).channels[0]
            np.testing.assert_equal(sigma.wavelength, [300, 400])
            np.testing.assert_allclose(sigma.numeric[:, 8], 3 * np.sqrt(2))

    def test_mark2_excel_menu_exports_template_and_all_fields_for_unchecked_spectra(self):
        from pathlib import Path
        from unittest.mock import patch
        from openpyxl import load_workbook
        from metrology_app.mark2 import import_excel
        from PyQt6.QtWidgets import QFileDialog, QMessageBox
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        action = viewer.group_options.export_mark2
        self.assertFalse(action.isEnabled())
        _, _, _, spectra = sources()
        viewer.apply_load_result(LoadResult(spectra, ()), replace=True)
        viewer.uncheck_all_spectra()
        self.assertTrue(action.isEnabled())
        with TemporaryDirectory() as folder:
            path = Path(folder) / "Mark2.xlsx"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                action.trigger()
                book = load_workbook(path)
                sheet = book["Mark2"]
                self.assertEqual(sheet.max_row, 7)
                self.assertEqual(sheet["A2"].value, str(spectra[0].path))
                self.assertIsNone(sheet["I1"].value)
                self.assertEqual(sheet["J1"].value, "Mark2")
                self.assertIsNone(sheet["J2"].value)
                sheet["J1"], sheet["K1"] = "Tool", "Slot"
                for row in range(2, 8):
                    sheet.cell(row, 10, "A")
                    sheet.cell(row, 11, f"{row:02d}")
                book.save(path)
                book.close()
                with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                     patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    viewer.group_options.import_mark2.trigger()
                viewer.group_options.mark2["selected"] = ["Tool"]
                action.trigger()
                table = import_excel(path)
                self.assertEqual(table["columns"], ["Tool", "Slot"])
                self.assertEqual(table["records"][0]["values"], ["A", "02"])
                self.assertEqual(len(table["records"]), 6)

    def test_mark2_projection_and_restore(self):
        _, _, labels, spectra = sources()
        state = project(labels, spectra)
        self.assertEqual(caption(state, spectra[0].key), "A / 1")
        viewer = SpectraViewerWindow()
        restored = SpectraViewerWindow()
        for window in (viewer, restored):
            window.document.force_close = True
            self.addCleanup(window.close)
        viewer.apply_load_result(LoadResult(spectra, ()), replace=True)
        viewer.check_all_spectra()
        viewer.group_options.commit(viewer.group_options.saved, "Import Mark2", mark2=state)
        viewer.group_by_combo.setCurrentIndex(viewer.group_by_combo.findData("mark2"))
        viewer.set_analysis_mode("mark2_average")
        restore(restored, snapshot(viewer))
        self.assertEqual(restored.group_options.mark2, state)
        self.assertEqual(restored.color_mode, "mark2")
        self.assertEqual(restored.tree.topLevelItemCount(), len({caption(state, s.key) for s in spectra}))
        self.assertEqual(len(restored.plot_panels["S"].groups), 3)
        restored.group_options.commit(restored.group_options.saved, "Choose fields",
                                      mark2={**state, "selected": ["Product"]})
        self.assertEqual(restored.tree.topLevelItemCount(), 2)
        self.assertEqual(len(restored.plot_panels["S"].groups), 2)
        self.assertEqual(len(restored.checked_spectra()), 6)
        restored.edit_history.undo()
        self.assertEqual(restored.group_options.mark2, state)

    def test_original_and_mapped_sme_names_both_export_literal_raw_ids(self):
        raw, ref, labels, spectra, mapping = fixtures()
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        owner.apply_analysis_settings({"workbook_type": "type2"}, refresh=False)
        owner.set_raw_frame(raw)
        owner.set_reference_frame(ref)
        owner.set_matching_keys({"reference": ["Ref Wafer", "Ref Die"], "raw": ["Wafer ID", "Die Seq"]})
        owner.set_wafer_id_mapping(mapping)
        viewer = owner.open_spectra_workspace()
        mixed = tuple(replace(s, identity=replace(s.identity, wafer="OLD-" + s.identity.wafer))
                      if i % 2 else s for i, s in enumerate(spectra))
        viewer.apply_load_result(LoadResult(mixed, ()), replace=True)
        viewer.check_all_spectra()
        self.assertNotIn("New Wafer ID", viewer.spectra_info().with_flags)
        viewer.info_included_columns.add("New Wafer ID")
        info = viewer.spectra_info()
        self.assertFalse(info.issues)
        self.assertEqual(info.with_flags["Wafer ID"].tolist(), raw["Wafer ID"].tolist())
        self.assertEqual(info.with_flags["New Wafer ID"].tolist(), ["W1"] * 3 + ["W2"] * 3)
        self.assertEqual(info.with_flags["REF CD"].tolist(), ["3.0000","5.0000","7.0000","9.0000","11.0000",""])

