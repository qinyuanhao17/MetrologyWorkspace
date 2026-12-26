"""Spectra Info pairs measured files to original Workbook source rows."""
from dataclasses import replace
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from tests.test_spectra_viewer import make_spectrum
from metrology_app.spectra_info import INFO_COLUMNS, build_spectra_info
from tests.test_spectra_viewer import APP
from metrology_app.spectra_viewer import SpectraViewerWindow
from metrology_app.sme_spectra import LoadResult
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QMessageBox
from PyQt6.QtCore import QPoint, Qt, QTimer


class SpectraInfoTests(unittest.TestCase):
    def sources(self):
        a, b = make_spectrum(1), make_spectrum(2)
        a = replace(a, identity=replace(a.identity, timestamp="2026-04-08 11:32:09.026"))
        b = replace(b, identity=replace(b.identity, timestamp="2026-04-08 11:32:11.126"))
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 2, "Lot ID": ["L1"] * 2, "PAD Name": ["P1"] * 2,
                            "Die Seq": [2, 1], "FIELD X": [-1, -1], "FIELD Y": [5, 5],
                            "Cur SME File Path": ["C:/old/b_20260408113211126.sme", "C:/old/a_20260408113209026.sme"]})
        return raw, (a, b)

    def test_ocd_padding_in_spectra_info_and_group_test_flags(self):
        from metrology_app.spectra_info import group_test_flags_from_csv, load_spectra_info_csv

        raw, spectra = self.sources()
        report = build_spectra_info(raw, pd.DataFrame(), spectra, checked_keys={s.key for s in spectra})
        data = report.with_flags.iloc[::-1].rename(columns={"Test Flag": "TestFlag"}).copy()
        data["TestFlag"] = ["-1", "+7"]
        data["Depth"] = ["003.100", "004.200"]
        data["Note"] = ['A,  "B"\tC', "D\nE"]
        raw["Cur SME File Path"] = raw["Cur SME File Path"].map(lambda path: f" \t{path}\t  ")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "padded.csv"
            for quoted in (True, False):
                def padded(value):
                    text = f" \t {value}\t  "
                    if quoted or any(c in text for c in ',"\n'):
                        return ' \t "' + text.replace('"', '""') + '"\t  '
                    return text

                records = [data.columns, *data.itertuples(index=False, name=None)]
                path.write_text(" \t\n" + "\n \t\n".join(",".join(map(padded, row)) for row in records),
                                encoding="utf-8-sig")
                flags, ignored = group_test_flags_from_csv(path, raw)
                loaded, skipped = load_spectra_info_csv(path, report)
                self.assertEqual((ignored, skipped), (0, 0))
                self.assertEqual(flags, {0: 7, 1: -1})
                self.assertEqual(loaded["Test Flag"].tolist(), [7, -1])
                self.assertEqual(loaded["Depth"].tolist(), ["004.200", "003.100"])
                self.assertEqual(loaded["Note"].str.replace("\r\n", "\n").tolist(), ["D\nE", 'A,  "B"\tC'])

    def test_ocd_extra_trailing_comma_is_not_a_measurement_column(self):
        from metrology_app.spectra_info import group_test_flags_from_csv, load_spectra_info_csv

        raw, spectra = self.sources()
        report = build_spectra_info(raw, pd.DataFrame(), spectra, checked_keys={s.key for s in spectra})
        data = report.with_flags.copy()
        data["Test Flag"] = [3, -1]
        data["Note"] = ["quoted,", ""]
        lines = data.to_csv(index=False, lineterminator="\n").splitlines()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ocd.csv"
            for suffixes in ((",", ",", ","), ("", ", \t", ""), (",", "", "")):
                with self.subTest(suffixes=suffixes):
                    path.write_text("\n".join(line + tail for line, tail in zip(lines, suffixes)), encoding="utf-8-sig")
                    self.assertEqual(group_test_flags_from_csv(path, raw), ({0: 3, 1: -1}, 0))
                    loaded, _ = load_spectra_info_csv(path, report)
                    self.assertEqual(loaded["Note"].tolist(), ["quoted,", ""])
                    self.assertEqual(list(loaded), list(data.drop(columns=list(INFO_COLUMNS))))
            path.write_text(lines[0] + ",\n" + lines[1] + ",extra", encoding="utf-8-sig")
            with self.assertRaisesRegex(ValueError, "wrong number of fields"):
                load_spectra_info_csv(path, report)

    def test_selection_csv_uses_sme_until_copy_wkb_selection(self):
        from metrology_app.selection_script import export_script
        raw, sources = self.sources()
        raw["X(mm)"] = ["20.00", "10.00"]
        raw["Y(mm)"] = ["-2.00", "-1.00"]
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.set_spectra_info_source(lambda: (raw, pd.DataFrame()))
        viewer.set_workbook_selection_source(lambda: export_script(raw, {"checked": [0, 1]}))

        def coordinates():
            dialog = viewer._data_selection_dialog()
            self.addCleanup(dialog.deleteLater)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "selection.csv"
                dialog.export_selection_csv(path)
                dialog.load_selection_csv(path)
                return pd.read_csv(path, dtype=str)[["X(mm)", "Y(mm)"]].values.tolist()

        self.assertEqual(coordinates(), [["1.0", "0.0"], ["2.0", "0.0"]])
        self.assertTrue(viewer.copy_wkb_selection())
        raw["X(mm)"] = "changed"
        expected = [["10.00", "-1.00"], ["20.00", "-2.00"]]
        self.assertEqual(coordinates(), expected)
        viewer.restore_workspace(viewer.workspace_snapshot())
        self.assertEqual(coordinates(), expected)

    def test_export_csv_by_lot_preserves_active_tab_order_and_existing_files(self):
        raw, (a, b) = self.sources()
        raw.loc[1, "Lot ID"] = "L/2"
        a = replace(a, identity=replace(a.identity, lot="L/2"))
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        viewer.set_spectra_info_source(lambda: (raw, pd.DataFrame({"Depth": ["8.100", "9.200"]})))
        viewer.apply_load_result(LoadResult((a, b), ()), replace=True)
        viewer.check_all_spectra()
        viewer.info_columns_configured = True
        info = viewer.open_spectra_info()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            existing = folder / "Spectra_Info_L1.csv"
            existing.write_text("keep")
            for tab in range(3):
                info.tabs.setCurrentIndex(tab)
                paths = info.export_csv_by_lot(folder)
                self.assertEqual(len(paths), 2)
                self.assertTrue(paths[1].name.startswith("Spectra_Info_L_2"))
                single = folder / "single.csv"
                info.export_csv(single)
                for output in [single, *paths]:
                    for line in output.read_text(encoding="utf-8-sig").splitlines():
                        self.assertFalse(line.endswith(","), line)
                expected = pd.read_csv(single, dtype=str, keep_default_na=False)
                for lot, path in zip(("L1", "L/2"), paths):
                    actual = pd.read_csv(path, dtype=str, keep_default_na=False)
                    pd.testing.assert_frame_equal(actual, expected[expected["Lot ID"] == lot].reset_index(drop=True))
            self.assertEqual(existing.read_text(), "keep")
            with patch("metrology_app.spectra_info_ui.QFileDialog.getSaveFileName",
                       return_value=(str(folder / "Report.v2.csv"), "CSV (*.csv)")):
                info.choose_export_by_lot()
                info.choose_export_by_lot()
            self.assertEqual(sorted(p.name for p in folder.glob("Report*")),
                             ["Report.v2_L1.csv", "Report.v2_L1_2.csv",
                              "Report.v2_L_2.csv", "Report.v2_L_2_2.csv"])
            viewer.set_spectrum_checks({a.key: False})
            self.assertEqual(len(info.export_csv_by_lot(folder)), 1)

    def test_original_row_order_sme_metadata_reference_columns_and_flag_position(self):
        raw, spectra = self.sources()
        reference = pd.DataFrame({"Wafer ID": ["Other", "Other"], "Ref WaferID": ["Ref1", "Ref1"],
                                  "Field X": [2, 3], "Test Flag": [7, 7],
                                  "Ref A": ["8.100", "9.200"], "Ref B": ["3.400", "4.500"]})
        result = build_spectra_info(raw, reference,
                                    spectra, checked_keys={s.key for s in spectra}, flags={spectra[0].key: -1})
        self.assertEqual(result.issues, ())
        self.assertEqual(result.source_rows, (0, 1))
        self.assertEqual(result.with_flags.columns.tolist(), ["Wafer ID", "Lot ID", "Tool SN", "PAD Name", "Die Seq",
                         "Relative Column", "Relative Row", "Time", "Type", "Ref A", "Ref B", "Test Flag"])
        self.assertEqual(result.with_flags["Wafer ID"].tolist(), ["W1", "W1"])
        self.assertEqual(result.with_flags["Die Seq"].tolist(), [2, 1])
        self.assertEqual(result.with_flags["Relative Column"].tolist(), [-1, -1])
        self.assertEqual(result.with_flags["Relative Row"].tolist(), [5, 5])
        self.assertEqual(result.with_flags["Time"].tolist(), ["20260408113211126", "20260408113209026"])
        self.assertEqual(result.with_flags["Ref A"].tolist(), ["8.100", "9.200"])
        self.assertEqual(result.with_flags["Ref B"].tolist(), ["3.400", "4.500"])
        self.assertEqual(result.with_flags["Test Flag"].tolist(), [0, -1])
        self.assertEqual(result.with_flags["Type"].tolist(), ["Accuracy", "Accuracy"])
        self.assertNotIn("Test Flag", result.without_flags)

    def test_extra_or_ambiguous_checked_sources_and_timestamp_mismatches_are_reported(self):
        raw, spectra = self.sources()
        extra = make_spectrum(3, wafer="Extra")
        result = build_spectra_info(raw, pd.DataFrame(), (*spectra, extra), checked_keys={extra.key}, visible_keys={extra.key})
        self.assertTrue(any("Extra" in issue for issue in result.issues))
        raw.loc[0, "Cur SME File Path"] = "renamed_20260408113211127.sme"
        result = build_spectra_info(raw, pd.DataFrame(), spectra, checked_keys={s.key for s in spectra})
        self.assertTrue(any("timestamp" in issue.lower() for issue in result.issues))
        result = build_spectra_info(raw, pd.DataFrame(), spectra, checked_keys={s.key for s in spectra}, verify_timestamp=False)
        self.assertEqual(result.issues, ())
        duplicated = pd.concat([raw, raw.iloc[[0]]], ignore_index=True)
        result = build_spectra_info(duplicated, pd.DataFrame(), spectra, checked_keys={s.key for s in spectra}, verify_timestamp=False)
        self.assertTrue(any("ambiguous" in issue.lower() for issue in result.issues))

    def test_hidden_rows_never_enter_tables_but_hidden_checked_extras_still_report(self):
        raw, spectra = self.sources()
        extra = make_spectrum(3, wafer="Extra")
        result = build_spectra_info(raw, pd.DataFrame(), (*spectra, extra),
                                    checked_keys={s.key for s in spectra}, visible_keys={spectra[1].key})
        self.assertEqual(result.issues, ())
        self.assertEqual(result.with_flags["Die Seq"].tolist(), [2])
        self.assertEqual(result.source_rows, (0,))
        result = build_spectra_info(raw, pd.DataFrame(), (*spectra, extra),
                                    checked_keys={extra.key}, visible_keys=set())
        self.assertTrue(result.issues)


class SpectraInfoWorkflowTests(unittest.TestCase):
    def test_sync_only_applied_viewer_group_flags_with_undo_redo(self):
        from metrology_app.matching_window import MatchingWindow

        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw, sources = SpectraInfoTests().sources()
        owner.set_raw_frame(raw)
        owner.set_reference_frame(pd.DataFrame({"Depth": ["8", "9"]}))
        owner.group_controls.set_test_flags([0], 1)
        viewer = owner.open_spectra_workspace()
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        viewer.info_columns_configured = True
        info = viewer.open_spectra_info()
        info.tabs.setCurrentIndex(1)
        viewer.select_spectrum_keys({sources[0].key})
        menu = viewer.build_tree_menu()
        flags = next(a.menu() for a in menu.actions() if a.text() == "Set Test Flag")
        next(a for a in flags.actions() if a.text() == "1").trigger()
        self.assertEqual(info.table_frame()["Test Flag"].tolist(), [0, 1])
        groups = viewer.group_options
        self.assertEqual(groups.applied_test_flags(), {sources[0].key: 1})
        self.assertTrue(info.flag_warning.isHidden())
        self.assertEqual(owner.group_controls.flags_frame()["TestFlag"].tolist(), ["1", "0"])
        info.undo_button.click()
        self.assertEqual(groups.applied_test_flags(), {})
        self.assertEqual(viewer.test_flags, {})
        info.redo_button.click()
        self.assertEqual(groups.applied_test_flags(), viewer.test_flags)
        self.assertEqual(info.table_frame()["Test Flag"].tolist(), [0, 1])
        viewer.set_test_flags({sources[0].key: 0})
        self.assertEqual(groups.applied_test_flags(), {sources[0].key: 0})
        self.assertEqual(owner.group_controls.flags_frame()["TestFlag"].tolist(), ["1", "0"])

    def test_legacy_unapplied_flags_can_still_be_reconciled(self):
        raw, sources = SpectraInfoTests().sources()
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        viewer.set_spectra_info_source(lambda: (raw, pd.DataFrame({"Depth": ["8", "9"]})))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        viewer.info_columns_configured = True
        viewer.test_flags = {sources[0].key: 1}
        info = viewer.open_spectra_info()
        info.tabs.setCurrentIndex(1)
        self.assertFalse(info.from_group_button.isEnabled())
        self.assertIn("1 without an applied Group value", info.flag_warning.text())
        self.assertIn("No applied Group values", info.from_group_button.toolTip())
        self.assertEqual(info.row_summary.text(), "2 total rows · 2 visible")
        groups = viewer.group_options
        groups.open_settings()
        model = groups.details_model
        self.assertTrue(model.setData(model.index(1, 4), "-1"))
        groups.controls.apply_button.click()
        viewer.test_flags = {source.key: 1 for source in sources}
        info.refresh()
        self.assertEqual(info.table_frame()["Test Flag"].tolist(), [1, 1])
        self.assertFalse(info.flag_warning.isHidden())
        self.assertIn("2", info.flag_warning.text())
        self.assertTrue(info.from_group_button.isEnabled())
        self.assertIn("2 TestFlag mismatches", info.flag_warning.text())
        groups.open_settings()
        self.assertEqual(model.index(1, 4).data(), "-1")
        self.assertTrue(model.setData(model.index(1, 4), "0"))
        info.from_group_button.click()
        self.assertEqual(info.models[1].frame["Test Flag"].tolist(), [0, -1])
        self.assertTrue(info.flag_warning.isHidden())
        self.assertEqual(model.index(1, 4).data(), "0")
        info.undo_button.click()
        self.assertEqual(info.table_frame()["Test Flag"].tolist(), [1, 1])
        info.redo_button.click()
        self.assertEqual(info.table_frame()["Test Flag"].tolist(), [0, -1])
        info.undo_button.click()
        viewer.set_spectrum_checks({sources[0].key: False})
        info.refresh()
        self.assertEqual(info.row_summary.text(), "2 total rows · 1 visible")
        info.to_group_button.click()
        self.assertEqual(groups.applied_test_flags(), {sources[0].key: -1, sources[1].key: 1})
        self.assertEqual(model.index(1, 4).data(), "0")
        self.assertTrue(info.flag_warning.isHidden())
        info.undo_button.click()
        APP.processEvents()
        self.assertEqual(groups.applied_test_flags()[sources[1].key], 0)
        self.assertFalse(info.flag_warning.isHidden())
        info.redo_button.click()
        self.assertEqual(groups.applied_test_flags()[sources[1].key], 1)

    def test_load_spectra_info_matches_shuffled_csv_and_preserves_flags_when_absent(self):
        raw, sources = SpectraInfoTests().sources()
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        reference = pd.DataFrame({"Depth": ["8.100", "9.200"]})
        viewer.set_spectra_info_source(lambda: (raw, reference))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        viewer.info_columns_configured = True
        info = viewer.open_spectra_info()
        info.tabs.setCurrentIndex(1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shuffled.csv"
            info.export_csv(path)
            rows = pd.read_csv(path, dtype=str, keep_default_na=False).iloc[::-1].copy()
            rows["Test Flag"] = ["7", "-1"]
            rows["Depth"] = ["21.300", "22.400"]
            rows["Extra"] = ["NA", "003"]
            rows.to_csv(path, index=False, encoding="utf-8-sig")
            with patch.object(QMessageBox, "exec") as warning:
                info.load_csv(path)
                warning.assert_not_called()
            self.assertEqual(info.table_frame()["Die Seq"].tolist(), [2, 1])
            self.assertEqual(info.table_frame()["Test Flag"].tolist(), [-1, 7])
            self.assertEqual(info.table_frame()["Depth"].tolist(), ["22.400", "21.300"])
            self.assertEqual(info.table_frame()["Extra"].tolist(), ["003", "NA"])
            self.assertEqual(viewer.test_flags, {sources[0].key: 7, sources[1].key: -1})
            self.assertEqual(viewer.group_options.applied_test_flags(), viewer.test_flags)
            viewer.edit_history.undo()
            self.assertEqual(viewer.test_flags, {})
            self.assertEqual(viewer.group_options.applied_test_flags(), {})
            self.assertEqual(info.table_frame()["Depth"].tolist(), ["8.100", "9.200"])
            self.assertNotIn("Extra", info.table_frame())
            viewer.edit_history.redo()
            self.assertEqual(viewer.group_options.applied_test_flags(), viewer.test_flags)
            rows["Depth"] = ["31.300", "32.400"]
            rows.drop(columns="Test Flag").to_csv(path, index=False)
            info.load_csv(path)
            self.assertEqual(info.table_frame()["Depth"].tolist(), ["32.400", "31.300"])
            self.assertEqual(viewer.spectra_info().with_flags["Test Flag"].tolist(), [-1, 7])
            self.assertEqual(reference["Depth"].tolist(), ["8.100", "9.200"])
            for invalid, message in ((pd.concat([rows, rows]), "Duplicate"),
                                     (rows.assign(Time=["wrong", ""]), "No CSV rows"),
                                     (rows.assign(**{"Test Flag": ["1", "invalid"]}), "integer")):
                invalid.to_csv(path, index=False)
                with self.assertRaisesRegex(ValueError, message):
                    info.load_csv(path)
                self.assertEqual(viewer.spectra_info().with_flags["Test Flag"].tolist(), [-1, 7])
            rows.iloc[:1].rename(columns={"Test Flag": "TestFlag"}).assign(TestFlag=0).to_csv(path, index=False)
            history = viewer.edit_history.index()
            before = info.table_frame().copy()
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Cancel) as warning:
                info.load_csv(path)
                warning.assert_called_once()
            self.assertEqual(viewer.edit_history.index(), history)
            pd.testing.assert_frame_equal(info.table_frame(), before)
            self.assertEqual(viewer.spectra_info().with_flags["Test Flag"].tolist(), [-1, 7])
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok):
                info.load_csv(path)
            self.assertEqual(viewer.spectra_info().with_flags["Test Flag"].tolist(), [-1, 0])

            extra = rows.assign(**{"Wafer ID": "Other", "Test Flag": ""})
            pd.concat([extra, rows]).to_csv(path, index=False)
            prompts = []

            def respond(box):
                prompts.append(box.text() + box.informativeText())
                return QMessageBox.StandardButton.Cancel if len(prompts) == 1 else QMessageBox.StandardButton.Ok

            history = viewer.edit_history.index()
            with patch.object(QMessageBox, "exec", respond):
                info.load_csv(path)
                self.assertEqual(viewer.edit_history.index(), history)
                self.assertIn("All 2 checked spectra matched", prompts[-1])
                self.assertIn("2 CSV rows have no match", prompts[-1])
                info.load_csv(path)
                self.assertEqual(info.table_frame()["Test Flag"].tolist(), [-1, 7])
                self.assertEqual(info.table_frame()["Depth"].tolist(), ["32.400", "31.300"])
                viewer.edit_history.undo()
                pd.concat([extra, rows.iloc[:1].assign(Depth="42.000")]).to_csv(path, index=False)
                info.load_csv(path)
                self.assertIn("1 has no match in the CSV", prompts[-1])
                self.assertIn("CSV rows (3)", prompts[-1])
                self.assertIn("Checked spectra (2)", prompts[-1])
                self.assertIn("2 CSV rows have no match", prompts[-1])
                self.assertEqual(info.table_frame()["Depth"].tolist(), ["32.400", "42.000"])
                viewer.edit_history.undo()
                self.assertEqual(info.table_frame()["Test Flag"].tolist(), [-1, 0])

    def test_workbook_report_uses_checked_reference_mappings_and_updates_live(self):
        from PyQt6.QtWidgets import QTabWidget
        from metrology_app.matching import ParameterMapping
        from metrology_app.matching_window import MatchingWindow

        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw, sources = SpectraInfoTests().sources()
        owner.set_raw_frame(raw.assign(OCD_DEPTH1=['8.0', '9.0'], OCD_FULL1=['3.0', '4.0']))
        owner.set_reference_frame(pd.DataFrame({
            'Wafer ID': ['W1', 'W1'], 'Ref WaferID': ['R1', 'R1'], 'Field X': [-1, -1],
            'OCD_DEPTH1': ['8.100', '9.200'], 'OCD_FULL1': ['3.400', '4.500'],
        }))
        owner._populate_mappings([ParameterMapping(name, name, name) for name in ('OCD_DEPTH1', 'OCD_FULL1')])
        depth, full = (owner.mapping_table.item(row, 0) for row in range(2))
        full.setCheckState(Qt.CheckState.Unchecked)
        viewer = owner.open_spectra_workspace()
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        viewer.info_columns_configured = True
        info = viewer.open_spectra_info()
        self.assertEqual(list(info.models[0].frame), [*INFO_COLUMNS, 'OCD_DEPTH1'])
        self.assertEqual(list(info.models[1].frame), [*INFO_COLUMNS, 'OCD_DEPTH1', 'Test Flag'])
        self.assertEqual(info.models[0].frame['OCD_DEPTH1'].tolist(), ['8.100', '9.200'])
        info.copy_table()
        self.assertEqual(APP.clipboard().text().splitlines()[0].split('\t'), [*INFO_COLUMNS, 'OCD_DEPTH1'])

        info.columns_button.click()
        picker = info.column_picker
        choices = picker.findChild(QTabWidget).widget(0)
        items = {choices.item(row).text(): choices.item(row) for row in range(choices.count())}
        self.assertEqual(list(items), [*INFO_COLUMNS, 'OCD_DEPTH1', 'OCD_FULL1'])
        self.assertEqual(items['OCD_DEPTH1'].checkState(), Qt.CheckState.Checked)
        self.assertEqual(items['OCD_FULL1'].checkState(), Qt.CheckState.Unchecked)
        picker.accept()  # Unchanged defaults should keep following Match mappings.

        full.setCheckState(Qt.CheckState.Checked)
        depth.setCheckState(Qt.CheckState.Unchecked)
        for _ in range(20):
            if not viewer._info_refresh_timer.isActive():
                break
            QTest.qWait(20)
        self.assertEqual(list(info.models[0].frame), [*INFO_COLUMNS, 'OCD_FULL1'])
        self.assertEqual(info.models[0].frame['OCD_FULL1'].tolist(), ['3.400', '4.500'])

        info.columns_button.click()
        picker = info.column_picker
        choices = picker.findChild(QTabWidget).widget(0)
        items = {choices.item(row).text(): choices.item(row) for row in range(choices.count())}
        self.assertEqual(items['OCD_DEPTH1'].checkState(), Qt.CheckState.Unchecked)
        items['OCD_DEPTH1'].setCheckState(Qt.CheckState.Checked)
        picker.accept()
        expected = [*INFO_COLUMNS, 'OCD_DEPTH1', 'OCD_FULL1']
        self.assertEqual(list(info.models[0].frame), expected)
        self.assertEqual(list(info.models[1].frame), [*expected, 'Test Flag'])
        info.undo_action.trigger()
        self.assertEqual(list(info.models[0].frame), [*INFO_COLUMNS, 'OCD_FULL1'])
        info.redo_action.trigger()
        self.assertEqual(list(info.models[0].frame), expected)

        with tempfile.TemporaryDirectory() as folder:
            saved = owner.save_workbook(Path(folder) / 'spectra_columns.mwkb')
            reopened = MatchingWindow()
            reopened.document.force_close = True
            self.addCleanup(reopened.close)
            reopened.load_workbook(saved)
            restored = reopened.open_spectra_workspace().open_spectra_info()
            self.assertEqual(list(restored.models[0].frame), expected)

    def test_group_settings_matches_raw_order_copies_columns_and_updates_info_flags(self):
        from metrology_app.matching_window import MatchingWindow

        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw, sources = SpectraInfoTests().sources()
        owner.set_raw_frame(raw)
        owner.set_reference_frame(pd.DataFrame({"Depth": ["8.100", "9.200"]}))
        viewer = owner.open_spectra_workspace()
        extra = make_spectrum(1, wafer="A")
        viewer.apply_load_result(LoadResult((*sources, extra), ()), replace=True)
        viewer.set_spectrum_checks({s.key: True for s in sources})
        viewer.info_columns_configured = True
        info = viewer.open_spectra_info()
        options = viewer.group_options
        dialog = options.open_settings()
        table, model = dialog.table, options.details_model
        APP.processEvents()

        def column(index):
            return [model.index(row, index).data() for row in range(model.rowCount())]

        self.assertEqual(column(0), ["W1", "W1", "A"])
        self.assertEqual(column(3), ["2", "1", "1"])
        self.assertEqual(info.models[1].frame["Die Seq"].tolist(), [2, 1])
        viewer._data_selection_view["hide_excluded"] = True
        viewer.set_spectrum_checks({sources[0].key: False})
        QTest.qWait(30)
        self.assertEqual(column(3), ["2"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "visible.csv"
            viewer.spectra_info().with_flags.assign(**{"Test Flag": 1}).to_csv(path, index=False)
            from metrology_app.spectra_info_ui import TestFlagDialog
            def load(editor):
                editor.load_test_flags(path)
                return editor.DialogCode.Accepted
            with patch.object(TestFlagDialog, "exec", load):
                dialog.set_flags_button.click()
            standalone = TestFlagDialog(viewer)
            standalone.load_test_flags(path)
            self.assertEqual(standalone.assignments, {sources[1].key: 1})
            standalone.reject()
            self.assertEqual(viewer.test_flags, {})
        self.assertEqual(column(4), ["1"])
        self.assertEqual(options.controls.flags_frame()["TestFlag"].tolist(), ["0", "0", "1"])
        options.controls.order_model.undo.undo()
        viewer._data_selection_view["hide_excluded"] = False
        viewer.set_spectrum_checks({sources[0].key: True})
        QTest.qWait(30)
        viewer.set_test_flags({sources[0].key: -1})
        self.assertEqual(column(4), ["0", "-1", "0"])
        viewer.test_flag_values.append(7)
        self.assertTrue(model.setData(model.index(0, 4), "7"))
        table.scrollTo(model.index(0, 4))
        header = table.horizontalHeader()
        position = QPoint(header.sectionViewportPosition(4) + 10, header.height() // 2)
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.keyClick(table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(APP.clipboard().text().splitlines(), ["TestFlag", "7", "-1", "0"])
        options.controls.apply_button.click()
        QTest.qWait(20)
        self.assertEqual(info.models[1].frame["Test Flag"].tolist(), [7, -1])

        options.open_settings()
        owner.set_raw_frame(raw.iloc[::-1].reset_index(drop=True))
        QTest.qWait(20)
        self.assertEqual(column(3), ["1", "2", "1"])
        self.assertEqual(column(4), ["-1", "7", "0"])
        viewer.set_spectra_info_source(None)
        QTest.qWait(20)
        self.assertEqual(column(0), ["A", "W1", "W1"])

    def test_open_info_tracks_workbook_reference_edits_without_manual_refresh(self):
        from metrology_app.matching_window import MatchingWindow
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw, sources = SpectraInfoTests().sources()
        owner.set_raw_frame(raw)
        owner.set_reference_frame(pd.DataFrame({"Depth": ["8.100", "9.200"]}))
        viewer = owner.open_spectra_workspace()
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        info = viewer.open_spectra_info()
        QTest.qWait(20)
        self.assertEqual(info.models[0].frame["Depth"].tolist(), ["8.100", "9.200"])

        self.assertTrue(owner.reference_model.setData(owner.reference_model.index(1, 0), "18.2500"))
        QTest.qWait(20)
        for model in info.models[:2]:
            self.assertEqual(model.frame["Depth"].tolist(), ["18.2500", "9.200"])

        self.assertTrue(owner.reference_model.setData(owner.reference_model.index(0, 0), "Revised Depth"))
        QTest.qWait(20)
        for model in info.models[:2]:
            self.assertIn("Revised Depth", model.frame)
            self.assertNotIn("Depth", model.frame)

    def test_open_info_tracks_raw_pairing_repairs_and_preview_final_switches(self):
        from metrology_app.matching_window import MatchingWindow
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw, sources = SpectraInfoTests().sources()
        owner.set_raw_frame(raw)
        owner.set_reference_frame(pd.DataFrame({"Depth": ["8.100", "9.200"]}))
        viewer = owner.open_spectra_workspace()
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        info = viewer.open_spectra_info()
        QTest.qWait(20)

        self.assertTrue(owner.raw_model.setData(owner.raw_model.index(1, 3), "99"))
        QTest.qWait(20)
        self.assertTrue(info.problems)
        self.assertFalse(info.copy_button.isEnabled())
        self.assertFalse(info.export_button.isEnabled())
        owner.raw_model.undo.undo()
        QTest.qWait(20)
        self.assertFalse(info.problems)
        self.assertTrue(info.copy_button.isEnabled())
        self.assertTrue(info.export_button.isEnabled())

        owner.result_mode.setCurrentText("Final")
        owner.set_raw_frame(raw.iloc[::-1].reset_index(drop=True))
        QTest.qWait(20)
        self.assertEqual(info.models[0].frame["Die Seq"].tolist(), [1, 2])
        owner.result_mode.setCurrentText("Preview")
        QTest.qWait(20)
        self.assertEqual(info.models[0].frame["Die Seq"].tolist(), [2, 1])
        self.assertEqual({s.key for s in viewer.checked_spectra()}, {s.key for s in sources})

    def test_open_info_tracks_reloaded_metadata_and_exports_current_values(self):
        from metrology_app.matching_window import MatchingWindow
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw, sources = SpectraInfoTests().sources()
        owner.set_raw_frame(raw)
        owner.set_reference_frame(pd.DataFrame({"Depth": ["8.100", "9.200"]}))
        viewer = owner.open_spectra_workspace()
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        info = viewer.open_spectra_info()
        QTest.qWait(20)

        updated = replace(sources[0], mtime_ns=2,
                          identity=replace(sources[0].identity, tool_sn="Updated Tool",
                                           timestamp="2026-04-08 11:32:09.999"))
        viewer.apply_load_result(LoadResult((updated,), ()), replace=False)
        QTest.qWait(20)
        self.assertTrue(info.problems)
        self.assertFalse(info.export_button.isEnabled())
        owner.raw_model.setData(owner.raw_model.index(2, 6), "C:/new/a_20260408113209999.sme")
        owner.set_reference_frame(pd.DataFrame({"Revised Depth": ["18.2500", "19.7500"]}))
        viewer.set_test_flags({updated.key: -1})
        QTest.qWait(20)
        self.assertFalse(info.problems)
        for model in info.models[:2]:
            self.assertEqual(model.frame["Tool SN"].tolist(), ["A03-090", "Updated Tool"])
            self.assertEqual(model.frame["Time"].tolist(), ["20260408113211126", "20260408113209999"])
            self.assertEqual(model.frame["Revised Depth"].tolist(), ["18.2500", "19.7500"])
        self.assertEqual(info.models[1].frame["Test Flag"].tolist(), [0, -1])
        info.tabs.setCurrentIndex(1)
        info.copy_button.click()
        copied = pd.read_csv(StringIO(APP.clipboard().text()), sep="\t", dtype=str)
        self.assertEqual(copied["Revised Depth"].tolist(), ["18.2500", "19.7500"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "latest.csv"
            info.export_csv(path)
            exported = pd.read_csv(path, dtype=str)
            self.assertEqual(exported["Time"].tolist(), ["\t20260408113211126", "\t20260408113209999"])
            self.assertEqual(exported["Test Flag"].tolist(), ["0", "-1"])
        table = info.tables[1]
        table.selectAll()
        QTest.keyClick(table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        shortcut = pd.read_csv(StringIO(APP.clipboard().text()), sep="\t", dtype=str)
        pd.testing.assert_frame_equal(shortcut, exported)
        pd.testing.assert_frame_equal(copied, exported)
        column = info.models[1].frame.columns.get_loc("Time")
        table.clearSelection()
        menu = info.build_column_menu(1, column, header=True)
        next(action for action in menu.actions() if action.text() == "Copy Column").trigger()
        times = pd.read_csv(StringIO(APP.clipboard().text()), sep="\t", dtype=str)
        pd.testing.assert_frame_equal(times, exported[["Time"]])
        table.setCurrentIndex(table.model().index(1, column))
        QTest.keyClick(table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(APP.clipboard().text().strip("\r\n"), '"\t20260408113209999"')
        self.assertEqual(table.currentIndex().data(), "20260408113209999")
        viewer.set_spectrum_checks({updated.key: False})
        QTest.qWait(20)
        self.assertEqual(info.models[0].frame["Die Seq"].tolist(), [2])

    def test_copy_wkb_editor_filters_do_not_hide_participating_info_rows(self):
        from metrology_app.selection_script import export_script
        from metrology_app.sme_spectra import file_metadata_dataframe
        raw, sources = SpectraInfoTests().sources()
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.set_spectra_info_source(lambda: (raw, pd.DataFrame()))
        frame = file_metadata_dataframe(sources).rename(columns=lambda c: f"Raw Data / {c}")
        view = {"filters": [[{"column": "Raw Data / Die Seq", "values": ["1"]}]],
                "row_bools": [[]], "show": "filtered", "hide_excluded": True, "search": "Die1"}
        viewer.set_workbook_selection_source(lambda: export_script(frame, {"checked": [1], **view}))
        self.assertTrue(viewer.copy_wkb_selection())
        result = viewer.spectra_info()
        self.assertEqual(result.with_flags["Die Seq"].tolist(), [2])
        self.assertEqual(result.source_rows, (0,))
        self.assertEqual(viewer._data_selection_view["filters"], view["filters"])
        self.assertEqual(viewer.spectra_info_button.objectName(), "primary")

    def test_map_similar_wafer_action_changes_checks_without_flags(self):
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        sources = tuple(replace(make_spectrum(die, wafer=wafer), x_mm=float(die) + (.399 if wafer == "Near" else .4 if wafer == "Edge" else 0))
                        for wafer in ("W1", "Near", "Edge") for die in (1, 2))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.set_spectrum_checks({s.key: True for s in sources})
        viewer.set_spectrum_checks({sources[1].key: False})
        viewer.set_test_flags({sources[0].key: 1, sources[3].key: -1, sources[4].key: -1})
        maps = viewer.open_wafer_map()
        actions = {a.text(): a for a in maps.build_selection_menu(("W1", "L1", "P1")).actions()}
        self.assertNotIn("Apply Flag to Similar Wafer", actions)
        flags = dict(viewer.test_flags)
        actions["Apply Check To Similar Wafer"].trigger()
        self.assertEqual(viewer.test_flags, flags)
        self.assertEqual({s.key for s in viewer.checked_spectra()}, {sources[i].key for i in (0, 2, 4, 5)})

    def test_flag_editor_only_manages_values(self):
        from metrology_app.spectra_info_ui import TestFlagDialog
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        sources = (make_spectrum(1), make_spectrum(2))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.set_test_flags({sources[0].key: 1})
        flags = TestFlagDialog(viewer)
        self.addCleanup(flags.close)
        self.assertFalse(hasattr(flags, "group_picker"))
        self.assertFalse(hasattr(flags, "table"))
        self.assertTrue(flags.values.isHeaderHidden())
        default = flags.values.topLevelItem(0)
        self.assertEqual(default.text(0), "0")
        self.assertEqual(flags.values.itemDelegate().displayText(default.text(0), flags.locale()), "0 (Fallback)")
        self.assertTrue(default.flags() & Qt.ItemFlag.ItemIsEditable)
        flags.values.setCurrentItem(default)
        self.assertFalse(flags.delete_flag_button.isEnabled())
        self.assertTrue(flags.values.topLevelItem(1).flags() & Qt.ItemFlag.ItemIsEditable)
        flags.add_flag_button.click()
        self.assertEqual(flags.flag_values(), [0, 1, -1, 2])
        item = flags.values.topLevelItem(1)
        item.setText(0, "7")
        self.assertEqual(flags.assignments[sources[0].key], 7)
        flags.values.setCurrentItem(item)
        flags.delete_flag_button.click()
        self.assertEqual(flags.flag_values(), [0, -1, 2])
        self.assertEqual(flags.assignments[sources[0].key], 0)
        self.assertEqual(viewer.test_flags, {sources[0].key: 1})

    def test_double_click_zero_updates_implicit_flags_only_after_apply(self):
        from PyQt6.QtWidgets import QLineEdit
        from metrology_app.spectra_info_ui import TestFlagDialog
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        sources = (make_spectrum(1), make_spectrum(2))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        viewer.set_test_flags({sources[0].key: 1})
        dialog = TestFlagDialog(viewer)
        self.addCleanup(dialog.close)
        dialog.show()
        APP.processEvents()
        tree = dialog.values
        point = tree.visualItemRect(tree.topLevelItem(0)).center()
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseDClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
        editor = tree.findChild(QLineEdit)
        self.assertIsNotNone(editor)
        self.assertEqual(editor.text(), "0")
        editor.selectAll()
        QTest.keyClicks(editor, "2")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        APP.processEvents()
        self.assertEqual(dialog.assignments, {sources[0].key: 1, sources[1].key: 2})
        self.assertEqual(dialog.flag_values().count(0), 1)
        self.assertTrue(dialog.delete_flag_button.isEnabled())
        self.assertEqual(viewer.test_flags, {sources[0].key: 1})
        with patch.object(TestFlagDialog, "exec", return_value=dialog.DialogCode.Accepted), \
                patch("metrology_app.spectra_info_ui.TestFlagDialog", return_value=dialog):
            viewer.open_test_flags()
        self.assertEqual(viewer.test_flags, {sources[0].key: 1, sources[1].key: 2})
        self.assertEqual(viewer.group_options.applied_test_flags(), viewer.test_flags)
        viewer.edit_history.undo()
        self.assertEqual(viewer.test_flags, {sources[0].key: 1})

    def test_workbook_info_filters_copy_export_flags_and_spec_restore(self):
        from metrology_app.matching_window import MatchingWindow
        from metrology_app.selection_script import export_script
        from metrology_app.sme_spectra import file_metadata_dataframe
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw, sources = SpectraInfoTests().sources()
        owner.set_raw_frame(raw)
        owner.set_reference_frame(pd.DataFrame({"First": ["8.100", "9.200"], "Second": ["3.400", "4.500"]}))
        viewer = owner.open_spectra_workspace()
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        self.assertTrue(viewer.spectra_info_button.isEnabled())
        self.assertTrue(viewer.verify_spectra_time_action.isChecked())
        self.assertIn(viewer.verify_spectra_time_action, viewer.options_menu.actions())
        frame = file_metadata_dataframe(sources).rename(columns=lambda c: f"Raw Data / {c}")
        script = export_script(frame, {"checked": [1], "filters": [[{"column": "Raw Data / Die Seq", "values": ["2"]}]],
                                       "row_bools": [[]], "show": "filtered", "hide_excluded": True})
        errors = []
        def choose():
            dialog = APP.activeModalWidget()
            try:
                dialog.apply_selection_script(script)
                dialog.accept()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, choose)
        viewer.data_selection_action.trigger()
        self.assertEqual(errors, [])
        self.assertIn("1 checked · 1 hidden", viewer.tree_summary.text())
        info = viewer.open_spectra_info()
        self.assertFalse(info.problems)
        self.assertEqual(info.tabs.count(), 3)
        self.assertNotIn("Test Flag", info.table_frame())
        self.assertEqual(info.table_frame()["Die Seq"].tolist(), [2])
        self.assertEqual(info.result.source_rows, (0,))
        viewer.set_test_flags({sources[1].key: 1})
        QTest.qWait(20)
        def configure_flags():
            dialog = APP.activeModalWidget()
            try:
                dialog.add_flag_button.click()
                dialog.accept()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, configure_flags)
        viewer.test_flag_action.trigger()
        self.assertEqual(errors, [])
        info.tabs.setCurrentIndex(1)
        self.assertEqual(info.table_frame()["Test Flag"].tolist(), [1])
        info.copy_button.click()
        copied = pd.read_csv(StringIO(APP.clipboard().text()), sep="\t", dtype=str)
        self.assertEqual(copied["Die Seq"].tolist(), ["2"])
        self.assertEqual(copied["Second"].tolist(), ["3.400"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "info.csv"
            info.export_csv(path)
            exported = pd.read_csv(path, dtype=str)
            self.assertEqual(exported["Time"].tolist(), ["\t20260408113211126"])
            self.assertEqual(exported["Test Flag"].tolist(), ["1"])
            viewer.verify_spectra_time_action.setChecked(False)
            saved = viewer.save_spec(Path(directory) / "flags.spec")
            restored = SpectraViewerWindow()
            restored.document.force_close = True
            self.addCleanup(restored.close)
            restored.load_workspace(saved)
            self.assertEqual(restored.test_flags, {sources[1].key: 1})
            self.assertEqual(restored.group_options.applied_test_flags(), restored.test_flags)
            self.assertEqual(restored.test_flag_values, [0, 1, -1, 2])
            self.assertEqual(restored.test_flag_grouping, viewer.test_flag_grouping)
            self.assertFalse(restored.verify_spectra_time_action.isChecked())

    def test_info_blocks_export_for_extra_checked_spectra_and_flag_dialog_has_local_cancel(self):
        from metrology_app.spectra_info_ui import SpectraInfoWindow, TestFlagDialog
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        raw, sources = SpectraInfoTests().sources()
        extra = make_spectrum(3, wafer="Extra")
        viewer.apply_load_result(LoadResult((*sources, extra), ()), replace=True)
        viewer.check_all_spectra()
        viewer.set_spectra_info_source(lambda: (raw, pd.DataFrame()))
        info = SpectraInfoWindow(viewer)
        self.addCleanup(info.close)
        self.assertTrue(info.problems)
        self.assertFalse(info.export_button.isEnabled())
        self.assertFalse(info.copy_button.isEnabled())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.csv"
            with self.assertRaises(ValueError):
                info.export_csv(path)
            self.assertFalse(path.exists())
        flags = TestFlagDialog(viewer)
        self.addCleanup(flags.close)
        flags.add_flag()
        flags.reject()
        self.assertEqual(viewer.test_flags, {})
        self.assertNotIn(2, viewer.test_flag_values)

    def test_die_map_sets_flags_without_replacing_maps_or_changing_checks(self):
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        self.addCleanup(viewer.deleteLater)
        sources = (make_spectrum(1), make_spectrum(2))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.set_spectrum_checks({sources[0].key: True})
        maps = viewer.open_wafer_map()
        QTest.qWait(100)
        plot = next(iter(maps.wafer_plots.values()))
        # Capture the rendered view after Qt resolves its aspect-locked layout.
        plot.grab()
        ranges = plot.plot.getViewBox().viewRange()
        viewer.select_spectrum_keys({sources[1].key})
        menu = maps.build_selection_menu(("W1", "L1", "P1"))
        flags = next(a.menu() for a in menu.actions() if a.text() == "Set Test Flag")
        next(a for a in flags.actions() if a.text() == "1").trigger()
        self.assertEqual(viewer.test_flags, {sources[1].key: 1})
        self.assertEqual(len(plot.flag_markers.points()), 1)
        self.assertEqual(plot.flag_markers.points()[0].brush().color().name(), "#15803d")
        viewer.select_spectrum_keys({sources[0].key})
        next(a for a in flags.actions() if a.text() == "-1").trigger()
        self.assertEqual(len(plot.flag_markers.points()), 2)
        self.assertEqual({p.brush().color().name() for p in plot.flag_markers.points()}, {"#15803d", "#dc2626"})
        from PyQt6.QtGui import QImage
        import numpy as np
        image = plot.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), dtype=np.uint8).reshape(image.height(), -1, 4)
        self.assertTrue(np.any(np.all(pixels[:, :, :3] == [21, 128, 61], axis=2)), "Green flag must be painted")
        self.assertTrue(np.any(np.all(pixels[:, :, :3] == [220, 38, 38], axis=2)), "Red flag must be painted")
        viewer.test_flag_values.append(2)
        viewer.set_test_flags({sources[0].key: 2})
        maps.update_test_flags(viewer.test_flags, flag_values=viewer.test_flag_values)
        self.assertEqual({p.brush().color().name() for p in plot.flag_markers.points()},
                         {"#15803d", "#7c3aed"})
        image = plot.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), dtype=np.uint8).reshape(image.height(), -1, 4)
        self.assertTrue(np.any(np.all(pixels[:, :, :3] == [124, 58, 237], axis=2)),
                        "A newly added TestFlag must use a different flag colour")
        self.assertIs(next(iter(maps.wafer_plots.values())), plot)
        self.assertEqual(plot.plot.getViewBox().viewRange(), ranges)
        self.assertEqual(viewer.checked_spectra(), (sources[0],))
        next(a for a in flags.actions() if a.text() == "0 (Fallback)").trigger()
        self.assertEqual(viewer.test_flags, {sources[1].key: 1})


if __name__ == "__main__":
    unittest.main()
