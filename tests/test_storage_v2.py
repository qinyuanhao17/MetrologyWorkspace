"""Accepted design scenarios through file and document/window operations."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import os
import sqlite3
from contextlib import closing
from time import monotonic

import pandas as pd
from PyQt6.QtCore import QCoreApplication, QDateTime, QEvent, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QLabel, QLineEdit, QMessageBox, QTimeEdit,
)
from metrology_app.matching_window import MatchingWindow
from metrology_app.workspace_store import EXTENSIONS, WorkspaceSnapshot, load_workspace, save_workspace
from metrology_app.window import MainWindow
from tests.match_fixtures import configure_match_fixture

APP = QApplication.instance() or QApplication([])


class StorageV2Tests(unittest.TestCase):
    def test_background_recovery_preserves_each_child_draft_and_its_accepted_basis(self):
        from time import monotonic
        self.match.preview_dynamic_frame = self.match.raw_frame.copy()
        wafer = self.match.open_stage_workspace("preview")
        dynamic = self.match.open_dynamic_workspace("preview")
        self.match.save_workbook(self.folder / "project.mwkb")
        column = dynamic.model.document_frame().columns.get_loc("CD")
        original_value = dynamic.model.document_frame().iloc[0, column]
        dynamic.model.edit({(1, column): "99.0000"})
        wafer.plot_page.font_size.setCurrentText("12")
        self.match.document.recovery_path = self.folder / "draft.mwkb"
        self.match.document.request_recovery()
        deadline = monotonic() + 5
        while self.match.document.recovery_pending and monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(self.match.document.recovery_pending)
        restored = MatchingWindow()
        try:
            restored.document.recover(self.match.document.recovery_path)
            reopened = restored.open_dynamic_workspace("preview")
            self.assertEqual(reopened.model.document_frame().iloc[0, column], "99.0000")
            recovered_wafer = restored.open_stage_workspace("preview")
            self.assertEqual(recovered_wafer.plot_page.font_size.currentText(), "12")
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                reopened.close()
            reopened = restored.open_dynamic_workspace("preview")
            self.assertEqual(reopened.model.document_frame().iloc[0, column], original_value)
            self.assertTrue(recovered_wafer.document.is_dirty(), "Discarding Dynamic must keep the Map draft")
        finally:
            restored.document.force_close = True
            restored.close()
            restored.deleteLater()
            APP.processEvents()

    def test_recovery_interval_updates_managed_and_independent_windows_without_starting_child_writers(self):
        from metrology_app.settings import get_settings, save_settings
        from metrology_app.settings_dialog import SettingsDialog
        before = get_settings()
        child = self.match.open_stage_workspace("preview")
        independent = MainWindow()
        dialog = SettingsDialog()
        try:
            self.match.save_workbook(self.folder / "project.mwkb")
            dialog.recovery_interval.setValue(180)
            dialog.save()
            self.assertEqual(self.match.document.timer.interval(), 180_000)
            self.assertEqual(independent.document.timer.interval(), 180_000)
            self.assertEqual(child.document.timer.interval(), 180_000)
            self.assertTrue(self.match.document.timer.isActive())
            self.assertTrue(independent.document.timer.isActive())
            self.assertFalse(child.document.timer.isActive(), "Only the Workbook owner may write aggregate recovery")
            self.assertFalse(self.match.document.is_dirty(), "Global recovery settings are not document edits")
            self.assertFalse(child.document.is_dirty())
            reopened = MainWindow()
            try:
                self.assertEqual(reopened.document.timer.interval(), 180_000)
            finally:
                reopened.document.force_close = True
                reopened.close()
                reopened.deleteLater()
        finally:
            save_settings(before)
            from metrology_app.workspace_document import apply_recovery_settings
            apply_recovery_settings()
            dialog.deleteLater()
            independent.document.force_close = True
            independent.close()
            independent.deleteLater()
            APP.processEvents()

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.folder = Path(self.scratch.name).resolve()
        self.match = MatchingWindow()
        self.match.set_reference_frame(pd.DataFrame({"CD Reference": [2., 4., 6.]}), "Ref")
        self.match.set_raw_frame(pd.DataFrame({"Wafer ID": ["001"] * 3,
                                             "Die Seq": [1, 2, 3], "CD": [1., 2., 3.]}), "Raw")
        configure_match_fixture(self.match)
        self.match.run_analysis()

    def tearDown(self):
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.match.close()
        self.match.deleteLater()
        APP.processEvents()
        deadline = monotonic() + 5
        while self.match.document.recovery_pending and monotonic() < deadline:
            QTest.qWait(10)
        from metrology_app.recovery import wait_for_recovery
        wait_for_recovery(5)
        self.scratch.cleanup()

    def test_copy_contains_current_child_draft_without_saving_match(self):
        child = self.match.open_stage_workspace("preview")
        original = self.match.save_workbook(self.folder / "project.mwkb")
        accepted = original.read_bytes()
        column = child.model.document_frame().columns.get_loc("CD")
        child.model.edit({(1, column): "9.999"})
        saved = child.export_standalone_copy(self.folder / "copy.wmap")
        copy = load_workspace(saved)
        self.assertEqual(copy.frames["input_data"].iloc[0, column], "9.999")
        self.assertTrue(child.document.is_dirty())
        self.assertEqual(original.read_bytes(), accepted)
        self.assertEqual(self.match.workbook_path, original)
        self.assertNotIn("recovery", copy.states)

    def test_subwindow_has_no_hidden_save_as_shortcut(self):
        child = self.match.open_stage_workspace("preview")
        child.show()
        child.activateWindow()
        APP.processEvents()
        self.assertEqual(child.save_workspace_action.text(), "Save Changes to Workbook")
        self.assertNotIn(child.save_as_workspace_action, child.file_menu.actions())
        self.assertTrue(child.save_as_workspace_action.shortcut().isEmpty())
        with patch.object(QFileDialog, "getSaveFileName") as dialog:
            QTest.keyClick(child, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
            APP.processEvents()
            dialog.assert_not_called()
        self.assertIn("Unsaved Match Workbook", child.ownership_label.text())

    def test_export_keeps_active_cell_input_without_forcing_draw(self):
        child = self.match.open_stage_workspace("preview")
        child.show()
        child.activateWindow()
        APP.processEvents()
        col = child.model.document_frame().columns.get_loc("CD")
        child.sheet.setCurrentIndex(child.model.index(1, col))
        child.sheet.edit(child.model.index(1, col))
        editor = child.sheet.findChild(QLineEdit)
        self.assertIsNotNone(editor)
        editor.setText("2.1000")
        editor.setFocus()
        saved = child.export_standalone_copy(self.folder / "typed.wmap")
        self.assertEqual(load_workspace(saved).frames["input_data"].iloc[0, col], "2.1000")
        self.assertTrue(child.document.is_dirty())
        self.assertFalse(child.plot_page.has_drawn_once)

    def test_copy_cannot_overwrite_owner_or_samefile_alias(self):
        child = self.match.open_stage_workspace("preview")
        original = self.match.save_workbook(self.folder / "project.mwkb")
        before = original.read_bytes()
        alias = self.folder / "alias.wmap"
        os.link(original, alias)
        with patch.object(QMessageBox, "warning") as warning:
            self.assertIsNone(child.export_standalone_copy(alias))
            warning.assert_called_once()
        self.assertEqual(original.read_bytes(), before)

    def test_reopen_same_scope_only_activates_existing_draft(self):
        child = self.match.open_stage_workspace("preview")
        col = child.model.document_frame().columns.get_loc("CD")
        child.model.edit({(1, col): "9.999"})
        child.plot_page.font_size.setCurrentText("14")
        self.assertIs(self.match.open_stage_workspace("preview"), child)
        self.assertEqual(child.model.document_frame().iloc[0, col], "9.999")
        self.assertEqual(child.plot_page.font_size.currentText(), "14")

    def test_local_axis_changes_save_without_updating_workbook_defaults(self):
        child = self.match.open_correlation_workspace()
        path = self.match.save_workbook(self.folder / "project.mwkb")
        default_ratio = self.match.second_axis_ratio
        child.sequence_page.restore_axis_ratio(2.75)
        child.sequence_page.restore_axis_mode("dual")
        self.assertTrue(child.document.is_dirty())
        self.assertEqual(child.save_wkb(), path)
        with patch.object(QMessageBox, "question") as question:
            self.assertTrue(child.close())
            question.assert_not_called()
        reopened = self.match.open_correlation_workspace()
        self.assertEqual(reopened.sequence_page.axis_ratio_limit(), 2.75)
        self.assertEqual(reopened.sequence_page.axis_mode.currentData(), "dual")
        self.assertEqual(self.match.second_axis_ratio, default_ratio)

    def test_failed_child_save_keeps_file_and_discard_baseline(self):
        child = self.match.open_stage_workspace("preview")
        path = self.match.save_workbook(self.folder / "project.mwkb")
        accepted = path.read_bytes()
        old = child.model.document_frame().copy()
        col = old.columns.get_loc("CD")
        child.model.edit({(1, col): "99"})
        real_replace = os.replace
        def fail_formal(source, target):
            if Path(target).resolve() == path:
                raise PermissionError("target in use")
            return real_replace(source, target)
        with patch.object(os, "replace", side_effect=fail_formal), patch.object(QMessageBox, "warning"):
            self.assertIsNone(child.save_wkb())
        self.assertEqual(path.read_bytes(), accepted)
        self.assertTrue(child.document.is_dirty())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            child.close()
        pd.testing.assert_frame_equal(self.match.open_stage_workspace("preview").model.document_frame(), old)

    def test_new_edit_during_atomic_write_is_not_marked_saved(self):
        child = self.match.open_stage_workspace("preview")
        path = self.match.save_workbook(self.folder / "project.mwkb")
        col = child.model.document_frame().columns.get_loc("CD")
        child.model.edit({(1, col): "10"})
        real_replace = os.replace
        def edit_during_replace(source, target):
            if Path(target).resolve() == path:
                child.model.edit({(1, col): "11"})
            return real_replace(source, target)
        with patch.object(os, "replace", side_effect=edit_during_replace):
            self.assertTrue(child.save_wkb())
        self.assertEqual(load_workspace(path).frames["preview_map"].iloc[0, col], "10")
        self.assertEqual(child.model.document_frame().iloc[0, col], "11")
        self.assertTrue(child.document.is_dirty())
        self.assertTrue(self.match.isWindowModified())
        self.assertIn("Unsaved changes remain", self.match.statusBar().currentMessage())

    def test_full_match_save_clears_title_star_after_saving_child_edits(self):
        child = self.match.open_correlation_workspace()
        path = self.match.save_workbook(self.folder / "project.mwkb")
        child.set_reference_table(pd.DataFrame({"CD": ["123.0000"]}))
        self.match.document.refresh_identity()
        self.assertTrue(self.match.isWindowModified())

        self.assertEqual(self.match.save_wkb(), path)

        self.assertFalse(child.isWindowModified())
        self.assertFalse(self.match.isWindowModified())
        self.assertEqual(self.match.statusBar().currentMessage(), f"Saved {path.name}")
        snapshot = load_workspace(path)
        self.assertEqual(snapshot.frames["correlation.preview.reference_data"].iloc[0, 0], "123.0000")

    def test_match_save_includes_pending_automatic_analysis(self):
        path = self.match.save_workbook(self.folder / "project.mwkb")
        self.match.reference_model.replace_matrix([["CD Reference"], ["2.00"], ["4.00"]])

        self.assertEqual(self.match.save_wkb(), path)

        snapshot = load_workspace(path)
        self.assertEqual(snapshot.frames["reference"]["CD Reference"].tolist(), ["2.00", "4.00"])
        self.assertEqual(len(snapshot.frames["raw"]), 3)
        self.assertFalse(snapshot.states["match"]["draft"], "The queued analysis belongs to the edit being saved")
        APP.processEvents()
        self.assertFalse(self.match.document.has_changes())
        self.assertFalse(self.match.isWindowModified())

    @staticmethod
    def _fill_match_filename(dialog):
        fields = ("Project", "Layer", "Site", "Version")
        values = ("Project A", "M2", "FAB1", "v1.2")
        for field, value in zip(fields, values):
            dialog.findChild(QLineEdit, field).setText(value)

    def test_first_match_save_suggests_filename_with_editable_local_date_and_minute(self):
        now = QDateTime.fromString("2026-11-20 08:09:59", "yyyy-MM-dd HH:mm:ss")
        edited = QDateTime.fromString("2026-11-19 14:07:26", "yyyy-MM-dd HH:mm:ss")
        expected = "Project A_M2_FAB1_v1.2_20261119_1407.mwkb"
        observed = []
        previews = []

        def fill_name(dialog):
            date = dialog.findChild(QDateEdit, "workbookDateInput")
            time = dialog.findChild(QTimeEdit, "workbookTimeInput")
            observed.append((date.text(), time.text()))
            date.setDate(edited.date())
            time.setTime(edited.time())
            ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
            observed.append(ok.isEnabled())
            self._fill_match_filename(dialog)
            project = dialog.findChild(QLineEdit, "Project")
            project.setText("A/B")
            observed.append(ok.isEnabled())
            project.setText("Project A")
            date_enabled = dialog.findChild(QCheckBox, "workbookDateEnabled")
            time_enabled = dialog.findChild(QCheckBox, "workbookTimeEnabled")
            preview = next(label for label in dialog.findChildren(QLabel) if label.text().endswith(".mwkb"))
            for include_date, include_time in ((False, False), (True, False), (False, True), (True, True)):
                date_enabled.setChecked(include_date)
                time_enabled.setChecked(include_time)
                previews.append(preview.text())
            ok.click()
            return dialog.result()

        def choose_location(_parent, _title, suggested_path, _filter, *, suffix):
            return str(self.folder / Path(suggested_path).name)

        with (
            patch.object(QDateTime, "currentDateTime", return_value=now),
            patch.object(QDialog, "exec", fill_name),
            patch("metrology_app.file_dialogs.choose_save_file", side_effect=choose_location),
        ):
            saved = self.match.save_wkb()

        self.assertEqual(observed, [("2026-11-20", "08:09"), False, False])
        self.assertEqual(previews, ["Project A_M2_FAB1_v1.2.mwkb", "Project A_M2_FAB1_v1.2_20261119.mwkb",
                                    "Project A_M2_FAB1_v1.2_1407.mwkb", expected])
        self.assertEqual(saved, self.folder / expected)
        self.assertEqual(load_workspace(saved).workspace_type, "match_workbook")
        with patch.object(QDialog, "exec") as naming, patch("metrology_app.file_dialogs.choose_save_file") as location:
            self.assertEqual(self.match.save_wkb(), saved)
        naming.assert_not_called()
        location.assert_not_called()

        fields = {"Project": "Project A", "Layer": "M2", "Site": "FAB1", "Version": "v1.2"}
        self.assertEqual(load_workspace(saved).states["match_ui"]["filename_fields"], fields)
        self.match.load_workbook(saved)
        next_now = QDateTime.fromString("2026-11-23 10:35:00", "yyyy-MM-dd HH:mm:ss")

        def reuse_name(dialog):
            self.assertEqual({name: dialog.findChild(QLineEdit, name).text() for name in fields}, fields)
            self.assertEqual(dialog.findChild(QDateEdit, "workbookDateInput").date(), next_now.date())
            self.assertEqual(dialog.findChild(QTimeEdit, "workbookTimeInput").time(), next_now.time())
            dialog.findChild(QLineEdit, "Version").setText("v2_1")
            dialog.accept()
            return dialog.result()

        with (
            patch.object(QDateTime, "currentDateTime", return_value=next_now),
            patch.object(QDialog, "exec", reuse_name),
            patch("metrology_app.file_dialogs.choose_save_file", side_effect=choose_location),
        ):
            renamed = self.match.save_wkb_dialog()
        self.assertEqual(renamed, self.folder / "Project A_M2_FAB1_v2_1_20261123_1035.mwkb")
        self.assertEqual(load_workspace(renamed).states["match_ui"]["filename_fields"], {**fields, "Version": "v2_1"})

    def test_cancel_match_filename_leaves_workbook_unsaved(self):
        with (
            patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Rejected) as naming,
            patch("metrology_app.file_dialogs.choose_save_file", return_value="") as location,
        ):
            self.assertIsNone(self.match.save_wkb())
        naming.assert_called_once()
        location.assert_not_called()
        self.assertIsNone(self.match.workbook_path)

    def test_match_declining_save_as_replacement_does_not_report_a_failure(self):
        original = self.match.save_workbook(self.folder / "project.mwkb")
        target = self.folder / "existing.mwkb"
        target.write_bytes(original.read_bytes())
        accepted = target.read_bytes()
        self.match.reference_model.edit({(1, 0): "123.0000"})
        def accept_name(dialog):
            self._fill_match_filename(dialog)
            dialog.accept()
            return dialog.result()

        with patch.object(QDialog, "exec", accept_name), \
                patch("metrology_app.file_dialogs.choose_save_file", return_value=str(target)), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm, \
                patch.object(QMessageBox, "warning") as warning:
            self.assertIsNone(self.match.save_wkb_dialog())
        confirm.assert_called_once()
        warning.assert_not_called()
        self.assertEqual(self.match.workbook_path, original)
        self.assertEqual(target.read_bytes(), accepted)
        self.assertTrue(self.match.document.is_dirty())

    def test_match_save_accepts_only_children_captured_before_disk_write(self):
        from PyQt6 import sip
        from metrology_app import workspace_document

        path = self.match.save_workbook(self.folder / "project.mwkb")
        closing_child = self.match.open_correlation_workspace()
        closing_child.document.force_close = True
        self.match.reference_model.edit({(1, 0): "123.0000"})
        opened_after_capture = []
        new_scope = "spectra.final"

        def save_then_handle_child_events(_owner, write, _label):
            saved = write()
            self.assertTrue(closing_child.close())
            closing_child.deleteLater()
            QCoreApplication.sendPostedEvents(closing_child, QEvent.Type.DeferredDelete.value)
            opened_after_capture.append(self.match.open_spectra_workspace(scope=new_scope))
            return saved

        with patch.object(workspace_document, "large_spectra_payload", return_value=True), \
                patch.object(workspace_document, "document_io", side_effect=save_then_handle_child_events), \
                patch.object(QMessageBox, "warning") as warning:
            self.assertEqual(self.match.save_wkb(), path)
        warning.assert_not_called()
        self.assertTrue(sip.isdeleted(closing_child))
        self.assertIs(self.match._spectra_windows[new_scope], opened_after_capture[0])
        snapshot = load_workspace(path)
        self.assertEqual(snapshot.frames["reference"].iloc[0, 0], "123.0000")
        self.assertIn("correlation.preview", snapshot.states)
        self.assertNotIn(new_scope, snapshot.states)
        self.assertTrue(self.match.document.is_dirty(), "The newly opened child is a later change")

    def test_old_tool_wkb_requires_explicit_typed_save_as(self):
        snapshot = WorkspaceSnapshot("wafer_map", {"input_data": pd.DataFrame({"CD": ["2.1000"]})}, {"ui": {}})
        old = save_workspace(self.folder / "old.wmap", snapshot).rename(self.folder / "old.wkb")
        original = old.read_bytes()
        window = MainWindow()
        try:
            window.load_workspace(old)
            window.model.edit({(1, 0): "3.00"})
            with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
                self.assertIsNone(window.save_wkb())
            self.assertEqual(window.workspace_path, old)
            self.assertTrue(window.document.is_dirty())
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.folder / "new.wmap"), "")):
                self.assertEqual(window.save_wkb(), self.folder / "new.wmap")
            self.assertEqual(old.read_bytes(), original)
            self.assertEqual(load_workspace(self.folder / "new.wmap").frames["input_data"].iloc[0, 0], "3.00")
        finally:
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_recovery_uses_version_gate_and_formal_save_removes_recovery_tables(self):
        child = self.match.open_stage_workspace("preview")
        self.match.save_workbook(self.folder / "project.mwkb")
        child.model.edit({(1, child.model.document_frame().columns.get_loc("CD")): "10"})
        self.match.document.recovery_path = self.folder / "recovery.mwkb"
        self.match.document.write_recovery()
        recovery = self.match.document.recovery_path
        with closing(sqlite3.connect(recovery)) as connection:
            self.assertEqual(connection.execute("SELECT state_version FROM workspace_state WHERE scope='recovery'").fetchone()[0], 2)
        restored = MatchingWindow()
        try:
            restored.load_workbook(recovery)
            saved = restored.save_workbook(self.folder / "restored.mwkb")
            snapshot = load_workspace(saved)
            self.assertNotIn("recovery", snapshot.states)
            self.assertFalse(any(name.startswith("__recovery__.") for name in snapshot.frames))
        finally:
            restored.close()
            restored.deleteLater()
            APP.processEvents()

    def test_application_exit_preserves_discard_edits_when_later_save_fails(self):
        from metrology_app.shell import MainWindow as Shell
        shell = Shell()
        try:
            first = shell.open_component("wafer_map")
            second = shell.open_component("dynamic_analysis")
            first.set_table(pd.DataFrame({"CD": ["1"]}), "Raw")
            second.set_table(pd.DataFrame({"Die Seq": [1], "CD": ["2"]}), "Raw")
            with patch.object(QMessageBox, "question", side_effect=[QMessageBox.StandardButton.Discard,
                                                                    QMessageBox.StandardButton.Save]), \
                    patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
                self.assertFalse(shell.close())
            self.assertTrue(first.isVisible())
            self.assertTrue(second.isVisible())
            self.assertEqual(first.model.document_frame().iloc[0, 0], "1")
            self.assertTrue(first.document.is_dirty())
        finally:
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_all_child_copies_are_editable_and_include_full_actual_sources(self):
        from metrology_app.dynamic_window import DynamicWindow
        self.match.preview_dynamic_frame = self.match.raw_frame.copy()
        from metrology_app.correlation_window import CorrelationWindow
        for kind, child, factory in (
            ("wafer_map", self.match.open_stage_workspace("preview"), MainWindow),
            ("dynamic", self.match.open_dynamic_workspace("preview"), DynamicWindow),
            ("correlation_trend", self.match.open_correlation_workspace(), CorrelationWindow),
        ):
            with self.subTest(kind=kind):
                restored = factory()
                try:
                    if kind == "correlation_trend":
                        child.sequence_page.restore_axis_ratio(2.75)
                        child.sequence_page.restore_axis_mode("dual")
                        child.sequence_page.set_overlay("CD", "CD", "Reference", "Raw Data")
                    snapshot = child.workspace_snapshot()
                    saved = child.export_standalone_copy(self.folder / (kind + EXTENSIONS[kind]))
                    restored.load_workspace(saved)
                    for name, frame in snapshot.frames.items():
                        pd.testing.assert_frame_equal(restored.workspace_snapshot().frames[name], frame)
                    if kind == "correlation_trend":
                        self.assertEqual(restored.sequence_page.source_overlay, child.sequence_page.source_overlay)
                        self.assertEqual(restored.sequence_page.axis_ratio_limit(), 2.75)
                        self.assertEqual(restored.sequence_page.axis_mode_value(), "dual")
                    restored.model.edit({(1, restored.model.document_frame().columns.get_loc("CD")): "123"})
                    self.assertTrue(restored.save_wkb())
                    self.assertNotEqual(child.model.document_frame().iloc[0, child.model.document_frame().columns.get_loc("CD")], "123")
                finally:
                    restored.close()
                    restored.deleteLater()
                    APP.processEvents()

    def test_independent_readonly_document_save_requests_new_path(self):
        window = MainWindow()
        try:
            window.set_table(pd.DataFrame({"CD": ["1"]}), "Raw")
            original = window.document.save(self.folder / "readonly.wmap")
            old = original.read_bytes()
            original.chmod(0o444)
            try:
                window.model.edit({(1, 0): "2"})
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.folder / "writable.wmap"), "")) as dialog:
                    self.assertTrue(window.save_wkb())
                    dialog.assert_called_once()
                self.assertEqual(original.read_bytes(), old)
            finally:
                original.chmod(0o666)
        finally:
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_untrusted_old_recovery_requires_whole_save_as_for_local_discard(self):
        child = self.match.open_stage_workspace("preview")
        child.model.edit({(1, child.model.document_frame().columns.get_loc("CD")): "99"})
        flat = self.match.workspace_snapshot(include_drafts=True)
        flat.states["recovery"] = {"original_path": "", "revision": None}
        path = save_workspace(self.folder / "old-recovery.mwkb", flat)
        restored = MatchingWindow()
        try:
            restored.load_workbook(path)
            reopened = restored.open_stage_workspace("preview")
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard), \
                    patch.object(QMessageBox, "warning"):
                self.assertFalse(reopened.close())
            saved = restored.save_workbook(self.folder / "new-baseline.mwkb")
            self.assertFalse(restored.document.untrusted_recovery)
            self.assertTrue(saved.exists())
            reopened.model.edit({(1, reopened.model.document_frame().columns.get_loc("CD")): "100"})
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                self.assertTrue(reopened.close())
        finally:
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                restored.close()
            restored.deleteLater()
            APP.processEvents()

    def test_future_recovery_version_is_rejected_before_changing_window(self):
        self.match.document.recovery_path = self.folder / "recovery.mwkb"
        self.match.document.write_recovery()
        path = self.match.document.recovery_path
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("UPDATE workspace_state SET state_version=3 WHERE scope='recovery'")
        before = self.match.raw_model.document_frame().copy()
        with self.assertRaisesRegex(ValueError, "version"):
            self.match.load_workbook(path)
        pd.testing.assert_frame_equal(self.match.raw_model.document_frame(), before)

    def test_successful_file_is_accepted_even_if_title_update_fails(self):
        child = self.match.open_stage_workspace("preview")
        path = self.match.save_workbook(self.folder / "project.mwkb")
        child.model.edit({(1, child.model.document_frame().columns.get_loc("CD")): "10"})
        with patch.object(child, "setWindowTitle", side_effect=RuntimeError("display unavailable")):
            self.assertTrue(child.save_wkb())
        self.assertFalse(child.document.is_dirty())
        self.assertEqual(load_workspace(path).frames["preview_map"].iloc[0, child.model.document_frame().columns.get_loc("CD")], "10")

    def test_explicit_workbook_data_reset_is_confirmed_and_remains_a_draft(self):
        child = self.match.open_stage_workspace("preview")
        path = self.match.save_workbook(self.folder / "project.mwkb")
        col = child.model.document_frame().columns.get_loc("CD")
        child.model.edit({(1, col): "99"})
        self.assertTrue(child.save_wkb())
        self.match.raw_model.edit({(1, self.match.raw_model.document_frame().columns.get_loc("CD")): "8"})
        self.match.raw_frame = self.match.raw_model.frame()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(self.match.reset_child_to_workbook(child))
        self.assertEqual(child.model.document_frame().iloc[0, col], "99")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(self.match.reset_child_to_workbook(child))
        self.assertEqual(float(child.model.document_frame().iloc[0, col]), 8.)
        self.assertTrue(child.document.is_dirty())
        self.assertTrue(child.save_wkb())
        self.assertFalse(load_workspace(path).states["map.preview"]["data_override"])

    def test_tem_map_explicit_copy_requires_confirmation_and_dynamic_stays_independent(self):
        self.match.match_type.setCurrentText("TEM")
        for stage in ("preview", "final"):
            for opener in (self.match.open_stage_workspace, self.match.open_dynamic_workspace):
                with self.subTest(stage=stage, opener=opener.__name__):
                    child = opener(stage)
                    actions = [action for action in child.file_menu.actions()
                               if action.text() == "Use Workbook Data…"]
                    if child.workspace_type == "dynamic":
                        self.assertEqual(len(actions), 1)
                        self.assertFalse(actions[0].isVisible())
                        self.assertFalse(actions[0].isEnabled())
                    else:
                        self.assertEqual(actions, [])
                        self.assertIn(child.copy_from_wkb_action, child.data_menu.actions())
                        self.assertTrue(child.copy_from_wkb_action.isEnabled())
                    child.set_table(pd.DataFrame({"Wafer ID": ["001", "001"], "Die Seq": [1, 2],
                                                  "CD": ["9.999", "2.1000"]}), "Independent TEM")
                    before = child.workspace_snapshot()
                    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as question:
                        self.assertFalse(self.match.reset_child_to_workbook(child))
                        if child.workspace_type == "dynamic":
                            question.assert_not_called()
                        else:
                            question.assert_called_once()
                    after = child.workspace_snapshot()
                    self.assertEqual(after.states, before.states)
                    for name, frame in before.frames.items():
                        pd.testing.assert_frame_equal(after.frames[name], frame)
                    if child.workspace_type == "wafer_map":
                        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                            self.assertTrue(self.match.reset_child_to_workbook(child))
                        self.assertTrue(child.copy_from_wkb_action.isChecked())
                        self.assertTrue(child.document.is_dirty())

    def test_workbook_data_menu_tracks_match_type_without_reopening_children(self):
        children = [self.match.open_stage_workspace(stage) for stage in ("preview", "final")]
        children += [self.match.open_dynamic_workspace(stage) for stage in ("preview", "final")]
        correlation = self.match.open_correlation_workspace()
        for mode in ("TEM", "NOVA", "KLA", "TEM"):
            self.match.match_type.setCurrentText(mode)
            for child in children + [correlation]:
                with self.subTest(mode=mode, title=child.windowTitle()):
                    actions = [action for action in child.file_menu.actions()
                               if action.text() == "Use Workbook Data…"]
                    if child.workspace_type == "dynamic":
                        self.assertEqual(len(actions), 1)
                        self.assertEqual(actions[0].isVisible(), mode != "TEM")
                        self.assertEqual(actions[0].isEnabled(), mode != "TEM")
                    else:
                        self.assertEqual(actions, [])
                        self.assertIn(child.copy_from_wkb_action, child.data_menu.actions())
                        self.assertTrue(child.copy_from_wkb_action.isEnabled())
                        self.assertTrue(child.workbook_selection_action.isEnabled())
                        self.assertTrue(child.full_data_action.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as question:
            self.assertFalse(self.match.reset_child_to_workbook(correlation))
            question.assert_called_once()

    def test_save_as_cancel_then_success_changes_only_current_path(self):
        window = MainWindow()
        try:
            window.set_table(pd.DataFrame({"CD": ["1"]}), "Raw")
            original = window.document.save(self.folder / "original.wmap")
            old = original.read_bytes()
            window.model.edit({(1, 0): "2"})
            with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
                self.assertIsNone(window.save_wkb_as())
            self.assertEqual(window.workspace_path, original)
            self.assertTrue(window.document.is_dirty())
            target = self.folder / "renamed.wmap"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                self.assertEqual(window.save_wkb_as(), target)
            self.assertFalse(window.document.is_dirty())
            self.assertEqual(original.read_bytes(), old)
        finally:
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_parent_close_prompts_for_child_editor_that_has_not_lost_focus(self):
        child = self.match.open_stage_workspace("preview")
        self.match.save_workbook(self.folder / "project.mwkb")
        child.show()
        child.activateWindow()
        APP.processEvents()
        col = child.model.document_frame().columns.get_loc("CD")
        child.sheet.setCurrentIndex(child.model.index(1, col))
        child.sheet.edit(child.model.index(1, col))
        editor = child.sheet.findChild(QLineEdit)
        editor.setText("9.99")
        editor.setFocus()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as question:
            self.assertFalse(self.match.close())
            question.assert_called_once()
        self.assertEqual(child.model.document_frame().iloc[0, col], "9.99")

    def test_importing_an_independent_workspace_into_child_keeps_match_ownership(self):
        child = self.match.open_stage_workspace("preview")
        original = self.match.save_workbook(self.folder / "project.mwkb")
        imported = save_workspace(self.folder / "import.wmap", WorkspaceSnapshot("wafer_map", {
            "input_data": pd.DataFrame({"Wafer ID": ["001"], "Die Seq": [1], "CD": ["7.00"]})}, {"ui": {}}))
        imported_bytes = imported.read_bytes()
        child.show()
        child.activateWindow()
        APP.processEvents()
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(imported), "")) as dialog:
            QTest.keyClick(child, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier)
            APP.processEvents()
            dialog.assert_called_once()
        self.assertTrue(child.document.is_dirty())
        self.assertIsNone(child.document.path)
        self.assertIn(original.name, child.ownership_label.text())
        self.assertTrue(child.save_wkb())
        self.assertEqual(imported.read_bytes(), imported_bytes)
        self.assertEqual(load_workspace(original).frames["preview_map"].iloc[0, 2], "7.00")

    def test_recovery_keeps_other_child_draft_and_its_discard_baseline(self):
        self.match.preview_dynamic_frame = self.match.raw_frame.copy()
        wafer = self.match.open_stage_workspace("preview")
        dynamic = self.match.open_dynamic_workspace("preview")
        original = self.match.save_workbook(self.folder / "project.mwkb")
        col = dynamic.model.document_frame().columns.get_loc("CD")
        before = dynamic.model.document_frame().copy()
        dynamic.model.edit({(1, col): "99"})
        wafer.plot_page.font_size.setCurrentText("12")
        self.match.document.recovery_path = self.folder / "recovery.mwkb"
        self.assertTrue(wafer.save_wkb())
        self.assertTrue(dynamic.document.is_dirty())
        self.assertTrue(self.match.document.recovery_path.exists())
        restored = MatchingWindow()
        try:
            restored.load_workbook(self.match.document.recovery_path)
            reopened = restored.open_dynamic_workspace("preview")
            self.assertEqual(reopened.model.document_frame().iloc[0, col], "99")
            self.assertTrue(reopened.document.is_dirty())
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                reopened.close()
            reopened = restored.open_dynamic_workspace("preview")
            pd.testing.assert_frame_equal(reopened.model.document_frame(), before)
            self.assertEqual(restored.workbook_path, original)
        finally:
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                restored.close()
            restored.deleteLater()
            APP.processEvents()

