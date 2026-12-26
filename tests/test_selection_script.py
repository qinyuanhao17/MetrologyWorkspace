"""Portable selection recipes retain conditions and source participation."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from PyQt6.QtCore import QPoint, QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from metrology_app.selection_script import export_script, import_script
from metrology_app.data_selection import FrameSelectionDialog
from metrology_app.match_group_ui import ColumnFilterDialog
from metrology_app.spectra_export import export_spectra

APP = QApplication.instance() or QApplication([])


def pool_values(pool):
    return [pool.item(row).data(Qt.ItemDataRole.UserRole)
            for row in range(pool.count()) if not pool.item(row).isHidden()]


class SelectionScriptTests(unittest.TestCase):
    def test_selection_csv_includes_filtered_rows_and_matches_reordered_points(self):
        frame = pd.DataFrame({"Wafer ID": ["001", "001", "002"], "Lot ID": ["009"] * 3,
                              "Die Seq": ["01", "01", "02"], "FIELD X": ["0", "0", "1"]})
        dialog = FrameSelectionDialog(frame, prefix_raw=True)
        self.addCleanup(dialog.deleteLater)
        first, second, third = dialog.model.ids
        dialog.model.replace_checks({first, third})
        dialog.search.setText("002")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "selection.csv"
            dialog.export_selection_csv(path)
            data = pd.read_csv(path, dtype=str, keep_default_na=False)
            self.assertEqual(data["Selection"].tolist(), ["1", "0", "1"])
            self.assertEqual(data["Wafer ID"].tolist(), ["001", "001", "002"])
            self.assertEqual(data["FIELD X"].tolist(), ["0", "0", "1"])
            dialog.model.replace_checks({second})
            data.iloc[::-1].to_csv(path, index=False)
            dialog.load_selection_csv(path)
            self.assertEqual(dialog.model.checked, {first, third})
            dialog.model.history.undo()
            self.assertEqual(dialog.model.checked, {second})
            for column, value in (("Selection", "2"), ("Wafer ID", "wrong")):
                data.assign(**{column: value}).to_csv(path, index=False)
                with self.assertRaises(ValueError):
                    dialog.load_selection_csv(path)
                self.assertEqual(dialog.model.checked, {second})

    def test_selection_csv_uses_raw_coordinates_and_reads_legacy_files(self):
        raw = pd.DataFrame({"Wafer ID": ["W"], "Relative Column": ["01"], "Relative Row": ["-2"],
                            "X(mm)": ["3.100"], "Y(mm)": ["-4.00"], "Time": ["12"], "Type": ["Accuracy"]})
        dialog = FrameSelectionDialog(raw, extra_frames=[("Reference", raw.assign(**{"X(mm)": ["99"]}))])
        self.addCleanup(dialog.deleteLater)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "selection.csv"
            dialog.export_selection_csv(path)
            data = pd.read_csv(path, dtype=str, keep_default_na=False)
            self.assertEqual(list(data.columns[-5:]), ["FIELD X", "FIELD Y", "X(mm)", "Y(mm)", "Selection"])
            self.assertEqual(data.iloc[0, -5:].tolist(), ["01", "-2", "3.100", "-4.00", "1"])
            legacy = data.rename(columns={"FIELD X": "Relative Column", "FIELD Y": "Relative Row"})
            legacy.drop(columns=["X(mm)", "Y(mm)"]).assign(Time="12", Type="Accuracy", Selection="0").to_csv(
                path, index=False)
            dialog.load_selection_csv(path)
            self.assertFalse(dialog.model.checked)

    def test_selection_script_confirms_short_and_long_imports_without_resetting_unmatched_checks(self):
        from PyQt6.QtWidgets import QMessageBox
        frame = pd.DataFrame({"Wafer ID": ["W1", "W2"]})
        for wafers in (["W2"], ["W3", "W2", "W1"], ["W3", "W2"]):
            with self.subTest(wafers=wafers):
                dialog = FrameSelectionDialog(frame)
                self.addCleanup(dialog.close)
                dialog.show()
                dialog.check_visible(False)
                panel = dialog.script_panel
                text = export_script(pd.DataFrame({"Wafer ID": wafers}),
                                     {"checked": [wafers.index("W2")], "search": "W2"})
                panel.editor.setPlainText(text)
                with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Cancel) as ask:
                    panel.apply_button.click()
                ask.assert_called_once()
                self.assertEqual(panel.editor.toPlainText(), text)
                self.assertEqual(dialog.search.text(), "")
                self.assertFalse(dialog.model.checked)
                with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok):
                    panel.apply_button.click()
                self.assertEqual(dialog.model.checked, {dialog.model.ids[1]})
                self.assertEqual(dialog.search.text(), "W2")
                panel.copy_button.click()
                records = json.loads(APP.clipboard().text())["records"]
                self.assertEqual([(r["wafer_id"], r["use"]) for r in records], [("W1", False), ("W2", True)])
                panel.undo_button.click()
                panel.apply_button.click()
                self.assertFalse(dialog.model.checked)
                self.assertEqual(dialog.search.text(), "")

    def test_data_selection_shows_raw_keys_then_reference_then_other_raw_columns(self):
        raw = pd.DataFrame({"Time": ["T1", "T2"], "Field Y": [-1, 2], "CD": ["1.200", "2.300"],
                            "Die Seq": [10, 2], "PAD Name": ["P", "P"], "Wafer ID": ["W2", "W1"],
                            "Lot ID": ["L", "L"], "Field X": [3, 4]})
        reference = pd.DataFrame({"CD": ["5.000", "6.000"], "Wafer ID": ["R1", "R2"]})
        order = pd.DataFrame({"TestFlag": [1, 0]})
        dialog = FrameSelectionDialog(raw, extra_frames=[("Order", order), ("Reference", reference)])
        self.addCleanup(dialog.deleteLater)
        model = dialog.model
        headers = ["Use", "Raw Data / Wafer ID", "Raw Data / Lot ID", "Raw Data / PAD Name",
                   "Raw Data / Die Seq", "Raw Data / Field X", "Raw Data / Field Y",
                   "Reference / CD", "Reference / Wafer ID", "Raw Data / Time", "Raw Data / CD",
                   "Order / TestFlag"]
        self.assertEqual(model.headers, headers)
        self.assertEqual([model.index(0, i).data() for i in range(1, model.columnCount())],
                         ["W2", "L", "P", "10", "3", "-1", "5.000", "R1", "T1", "1.200", "1"])
        dialog.table.sortByColumn(headers.index("Raw Data / Die Seq"), Qt.SortOrder.AscendingOrder)
        self.assertEqual(model.rows, [1, 0])
        dialog.apply_selection_script(dialog.selection_script())
        self.assertEqual(model.headers, headers)
        self.assertEqual(model.index(0, 1).data(), "W1")
        dialog.table.selectRow(0)
        QTest.keyClick(dialog.table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(APP.clipboard().text(), "\tW1\tL\tP\t2\t4\t2\t6.000\tR2\tT2\t2.300\t0\n")
        dialog.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.assertEqual(model.rows, [0, 1])

    def test_unprefixed_selection_prioritizes_available_field_coordinates(self):
        dialog = FrameSelectionDialog(pd.DataFrame({"CD": ["1.200"], "Relative Row": [1],
                                                    "Wafer ID": ["W"], "Relative Column": [-2]}))
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.model.headers, ["Use", "Wafer ID", "Relative Column", "Relative Row",
                                                "CD", "Order / TestFlag"])

    def test_applied_history_is_scoped_by_source_and_includes_hide_rows(self):
        from PyQt6.QtWidgets import QWidget
        from metrology_app.data_selection import record_chart_checks

        owner = QWidget()
        self.addCleanup(owner.deleteLater)
        frame = pd.DataFrame({"Wafer ID": ["W1", "W2"], "Die Seq": [1, 2]})
        first = FrameSelectionDialog(frame, parent=owner)
        keys = first.model.ids
        first.model.change_checks(keys[:1], False)
        first.hide_excluded.click()
        first.accept()
        first.deleteLater()
        record_chart_checks(owner, keys, (), keys[1:])
        ref = FrameSelectionDialog(frame, parent=owner, history_slot="ref")
        self.assertFalse(ref.undo_button.isEnabled())
        raw = FrameSelectionDialog(frame, keys, owner, hide_excluded=True)
        raw.undo_button.click()
        self.assertEqual(raw.model.checked, {keys[1]})
        raw.undo_button.click()
        self.assertFalse(raw.hide_excluded.isChecked())
        raw.accept()
        reopened = FrameSelectionDialog(frame, raw.excluded, owner)
        reopened.redo_button.click()
        self.assertTrue(reopened.hide_excluded.isChecked())
        reopened.redo_button.click()
        self.assertFalse(reopened.model.checked)
        replaced = FrameSelectionDialog(frame.assign(**{"Wafer ID": ["W3", "W4"]}), parent=owner)
        self.assertFalse(replaced.undo_button.isEnabled())

    def test_data_selection_undo_redo_uses_source_ids_and_one_batch_per_click(self):
        dialog = FrameSelectionDialog(pd.DataFrame({"Die Seq": ["3", "1", "2"]}), set())
        self.addCleanup(dialog.deleteLater)
        self.assertIn("Order / TestFlag", dialog.model.headers)
        self.assertFalse(dialog.undo_button.isEnabled())
        self.assertFalse(dialog.redo_button.isEnabled())
        dialog.model.setData(dialog.model.index(0, 0), Qt.CheckState.Unchecked,
                             Qt.ItemDataRole.CheckStateRole)
        initial = set(dialog.model.ids)
        after_first = initial - {dialog.model.ids[0]}
        self.assertEqual(dialog.model.checked, after_first)
        dialog.table.sortByColumn(dialog.model.headers.index("Die Seq"), Qt.SortOrder.DescendingOrder)
        dialog.check_visible(False)
        self.assertFalse(dialog.model.checked)
        dialog.undo_button.click()
        self.assertEqual(dialog.model.checked, after_first)
        dialog.undo_button.click()
        self.assertEqual(dialog.model.checked, initial)
        dialog.redo_button.click()
        self.assertEqual(dialog.model.checked, after_first)
        dialog.redo_button.click()
        self.assertFalse(dialog.model.checked)

    def test_spectra_data_selection_can_filter_by_the_assigned_test_flag(self):
        from metrology_app.sme_spectra import LoadResult
        from metrology_app.spectra_viewer import SpectraViewerWindow
        from tests.test_spectra_viewer import make_spectrum

        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.deleteLater)
        self.addCleanup(viewer.close)
        first, second = make_spectrum(1), make_spectrum(2)
        viewer.apply_load_result(LoadResult((first, second), ()), replace=True)
        viewer.check_all_spectra()
        viewer.set_test_flags({first.key: -1, second.key: 1})
        dialog = viewer._data_selection_dialog()
        self.assertIn("Order / TestFlag", dialog.model.frame)
        self.assertEqual(dialog.model.frame["Order / TestFlag"].tolist(), [-1, 1])
        dialog.filter_groups = [[{"column": "Order / TestFlag", "values": ["-1"]}]]
        dialog.show_rows.setCurrentIndex(dialog.show_rows.findData("filtered"))
        self.assertEqual(dialog.model.rows, [0])
        dialog.check_visible(False)
        self.assertNotIn(dialog.model.ids[0], dialog.model.checked)
        self.assertIn(dialog.model.ids[1], dialog.model.checked)

    def test_find_values_limits_only_available_pool_and_clears_after_move(self):
        values = pd.Series(["A17", "B28", "A99", "MiXeD", ""])
        dialog = ColumnFilterDialog("Wafer ID", values, {"values": ["B28", "A99"]}, None)
        self.addCleanup(dialog.deleteLater)
        for query, expected in (("a17 B28", ["A17"]), (" a17, mixed， , b28 ", ["A17", "MiXeD"]),
                                (" , ， ", ["A17", "MiXeD", ""]), ("unmatched,z", []),
                                ("28", []), ("", ["A17", "MiXeD", ""])):
            dialog.search.setText(query)
            self.assertEqual(pool_values(dialog.available_pool), expected)
            self.assertEqual(pool_values(dialog.filter_pool), ["B28", "A99"])
        dialog.search.setText("a17,mixed")
        dialog.available_pool.selectAll()
        dialog.to_filter.click()
        self.assertEqual(dialog.search.text(), "")
        self.assertEqual(pool_values(dialog.available_pool), [""])
        self.assertEqual(dialog.specification(), {"values": ["A17", "B28", "A99", "MiXeD"]})

    def test_pool_moves_multiple_values_by_drop_and_single_values_by_double_click(self):
        dialog = ColumnFilterDialog("Wafer ID", pd.Series(["A", "B", "C", "D"]), {}, None)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        APP.processEvents()
        available, filtered = dialog.available_pool, dialog.filter_pool
        self.assertEqual(pool_values(filtered), [])
        self.assertEqual(dialog.specification(), {})
        available.item(0).setSelected(True)
        available.item(2).setSelected(True)
        drop = Mock()
        drop.source.return_value = available
        filtered.dropEvent(drop)
        drop.acceptProposedAction.assert_called_once()
        self.assertEqual(pool_values(filtered), ["A", "C"])
        self.assertEqual(pool_values(available), ["B", "D"])
        item_at = filtered.visualItemRect(filtered.item(0)).center()
        QTest.mouseClick(filtered.viewport(), Qt.MouseButton.LeftButton, pos=item_at)
        QTest.mouseDClick(filtered.viewport(), Qt.MouseButton.LeftButton, pos=item_at)
        self.assertEqual(pool_values(filtered), ["C"])
        self.assertEqual(pool_values(available), ["A", "B", "D"])
        filtered.selectAll()
        dialog.to_available.click()
        self.assertEqual(pool_values(available), ["A", "B", "C", "D"])
        self.assertEqual(dialog.specification(), {})

    def test_rule_populates_filter_pool_and_manual_move_uses_exact_values(self):
        values = pd.Series(["1", "2", "12", "27", "A2", ""])
        dialog = ColumnFilterDialog("CD", values, {}, None)
        self.addCleanup(dialog.deleteLater)
        dialog.query.setText("2")
        self.assertEqual(pool_values(dialog.filter_pool), ["2", "12", "27", "A2"])
        dialog.minimum.setText("3")
        dialog.maximum.setText("20")
        self.assertEqual(pool_values(dialog.filter_pool), ["12"])
        self.assertEqual(dialog.specification(), {"query": "2", "minimum": 3, "maximum": 20})
        dialog.search.setText("27")
        dialog.available_pool.selectAll()
        dialog.to_filter.click()
        self.assertEqual(pool_values(dialog.filter_pool), ["12", "27"])
        self.assertEqual(dialog.specification(), {"values": ["12", "27"]})

    def test_swap_exchanges_entire_filter_pools_and_preserves_empty_filter(self):
        dialog = ColumnFilterDialog("Wafer ID", pd.Series(["W1", "W2", "", "W2"]), {"query": "W1"}, None)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.swap_pools.text(), "Swap")
        dialog.search.setText("W2")
        dialog.swap_pools.click()
        self.assertEqual(dialog.search.text(), "")
        self.assertEqual(pool_values(dialog.available_pool), ["W1"])
        self.assertEqual(pool_values(dialog.filter_pool), ["W2", ""])
        self.assertEqual(dialog.specification(), {"values": ["W2", ""]})
        dialog.swap_pools.click()
        self.assertEqual(dialog.specification(), {"values": ["W1"]})
        dialog.available_pool.selectAll()
        dialog.to_filter.click()
        dialog.swap_pools.click()
        self.assertEqual(dialog.specification(), {"values": []})
        self.assertEqual(pool_values(dialog.available_pool), ["W1", "W2", ""])

    def test_find_values_uses_exact_commas_and_substring_spaces(self):
        values = ["3", "5", "6", "13", "23", "35", "60", "7", "03", "Wafer A"]
        dialog = ColumnFilterDialog("Die Seq", pd.Series(values), {}, None)
        self.addCleanup(dialog.deleteLater)
        for query, expected in (("3", ["3", "13", "23", "35", "03"]),
                                ("3 5 6", ["3", "5", "6", "13", "23", "35", "60", "03"]),
                                ("3，", ["3"]), (" 6, wafer a ", ["6", "Wafer A"]),
                                ("3，5, 6", ["3", "5", "6"])):
            with self.subTest(query=query):
                dialog.search.setText(query)
                self.assertEqual(pool_values(dialog.available_pool), expected)
        dialog.available_pool.selectAll()
        dialog.to_filter.click()
        self.assertEqual(dialog.specification(), {"values": ["3", "5", "6"]})

    def test_dragging_up_or_down_selects_a_range_without_starting_transfer(self):
        dialog = ColumnFilterDialog("Wafer ID", pd.Series(["A", "B", "C", "D", "E"]), {}, None)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        APP.processEvents()
        available, filtered = dialog.available_pool, dialog.filter_pool

        def drag(pool, first, last):
            start = pool.visualItemRect(pool.item(first)).center()
            end = pool.visualItemRect(pool.item(last)).center()
            QTest.mousePress(pool.viewport(), Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(pool.viewport(), end)
            QTest.mouseRelease(pool.viewport(), Qt.MouseButton.LeftButton, pos=end)

        drag(available, 1, 4)
        self.assertEqual(available.selected_values(), {"B", "C", "D", "E"})
        with patch.object(available, "startDrag") as start_drag:
            start = available.visualItemRect(available.item(2)).center()
            end = start + QPoint(40, 0)
            QTest.mousePress(available.viewport(), Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(available.viewport(), end)
            start_drag.assert_called_once_with(Qt.DropAction.MoveAction)
            self.assertEqual(available.selected_values(), {"B", "C", "D", "E"})
            QTest.mouseRelease(available.viewport(), Qt.MouseButton.LeftButton, pos=end)
        drag(available, 1, 4)
        dialog.to_filter.click()
        self.assertEqual(pool_values(filtered), ["B", "C", "D", "E"])
        drag(filtered, 2, 0)
        self.assertEqual(filtered.selected_values(), {"B", "C", "D"})
        dialog.to_available.click()
        self.assertEqual(pool_values(filtered), ["E"])

    def test_multiple_found_values_apply_and_transfer_as_a_selection_filter(self):
        frame = pd.DataFrame({'Wafer ID':['W1','W2','W3']})
        dialog = FrameSelectionDialog(frame)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        def choose():
            finder = APP.activeModalWidget()
            finder.search.setText('W1 W3')
            finder.available_pool.selectAll()
            finder.to_filter.click()
            finder.accept()
        QTimer.singleShot(0,choose)
        dialog.add_filter('Wafer ID')
        self.assertEqual(dialog.model.rows,[0,2])
        recipe = dialog.selection_script()
        self.assertEqual(json.loads(recipe)['filters'][0][0]['values'],['W1','W3'])
        target = FrameSelectionDialog(frame.iloc[::-1].reset_index(drop=True))
        self.addCleanup(target.close)
        self.addCleanup(target.deleteLater)
        target.apply_selection_script(recipe)
        self.assertEqual(target.model.rows,[0,2])
        pd.testing.assert_frame_equal(dialog.model.frame[frame.columns], frame)

        def clear_pool():
            finder = APP.activeModalWidget()
            finder.filter_pool.selectAll()
            finder.to_available.click()
            finder.accept()

        QTimer.singleShot(0, clear_pool)
        dialog.edit_filter("Wafer ID")
        self.assertEqual(dialog.model.rows, [0, 1, 2])
        self.assertEqual(dialog.filter_groups, [])

    def test_checked_row_modes_retain_filters_and_refresh_after_bulk_edits(self):
        frame = pd.DataFrame({"Wafer ID": ["W1", "W2", "W3"]})
        filters = [[{"column": "Wafer ID", "values": ["W1"]}]]
        dialog = FrameSelectionDialog(frame, filters=filters, row_bools=[[]])
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.apply_selection_script(export_script(frame, {"checked": [0, 2], "filters": filters,
                                                            "row_bools": [[]], "show": "unchecked"}))
        self.assertEqual(dialog.model.rows, [1])
        dialog.check_visible(True)
        self.assertEqual(dialog.model.rows, [])
        self.assertTrue(all(row["use"] for row in json.loads(dialog.selection_script())["records"]))
        dialog.show_rows.setCurrentIndex(dialog.show_rows.findData("checked"))
        self.assertEqual(dialog.model.rows, [0, 1, 2])
        dialog.search.setText("W3")
        self.assertEqual(dialog.model.rows, [2])
        dialog.search.clear()
        dialog.show_rows.setCurrentIndex(dialog.show_rows.findData("filtered"))
        self.assertEqual(dialog.model.rows, [0])
        self.assertEqual(json.loads(dialog.selection_script())["filters"], filters)

    def test_unfiltered_view_complements_filter_expression_and_round_trips(self):
        frame = pd.DataFrame({"Wafer ID": ["W1", "W2", "W3", "W4"], "CD": [1, 2, 3, 4]})
        filters = [[{"column": "Wafer ID", "values": ["W1"]}], [{"column": "CD", "minimum": 4}]]
        dialog = FrameSelectionDialog(frame, filters=filters, row_bools=[[], []], group_bools=["or"])
        self.addCleanup(dialog.deleteLater)
        dialog.show_rows.setCurrentIndex(dialog.show_rows.findData("filtered"))
        self.assertEqual(dialog.model.rows, [0, 3])
        dialog.show_rows.setCurrentIndex(dialog.show_rows.findData("unfiltered"))
        self.assertEqual(dialog.model.rows, [1, 2])
        dialog.search.setText("W3")
        dialog.check_visible(False)
        recipe = dialog.selection_script()
        target = FrameSelectionDialog(frame)
        self.addCleanup(target.deleteLater)
        target.apply_selection_script(recipe)
        self.assertEqual(target.show_rows.currentData(), "unfiltered")
        self.assertEqual(target.model.rows, [2])
        self.assertEqual([row["use"] for row in json.loads(recipe)["records"]], [True, True, False, True])
        target.search.clear()
        self.assertEqual(target.model.rows, [1, 2])

    def test_script_search_retains_values_from_source_columns_missing_in_target(self):
        source = pd.DataFrame({"Raw Data / Wafer ID": ["W1", "W2"], "Reference / CD": ["851.195", "840.921"]})
        target = FrameSelectionDialog(source[["Raw Data / Wafer ID"]])
        self.addCleanup(target.close)
        self.addCleanup(target.deleteLater)
        target.apply_selection_script(export_script(source, {"checked": [0, 1], "show": "filtered", "search": "851.195"}))
        self.assertEqual(target.model.rows, [0])
        self.assertEqual(target.model.frame["Reference / CD"].tolist(), ["851.195", "840.921"])

    def test_copied_filter_alias_does_not_replace_the_targets_source_identity(self):
        from metrology_app.selection_script import context_frame
        source = pd.DataFrame({"Raw Data / Wafer": ["W1", "W2"]})
        target = pd.DataFrame({"Raw Data / Wafer ID": ["W1", "W9"]})
        text = export_script(source, {"checked": [0], "filters": [[{"column": "Raw Data / Wafer", "query": "W"}]],
                                      "row_bools": [[]]})
        copied = import_script(target, text, allow_partial=True, current_checked={1})
        exported = json.loads(export_script(context_frame(target, copied), copied))
        self.assertEqual([record["wafer_id"] for record in exported["records"]], ["W1", "W9"])

    def test_all_workbook_child_types_copy_the_complete_script_as_independent_selection(self):
        from copy import deepcopy
        from PyQt6.QtCore import QTimer
        from metrology_app.matching_window import MatchingWindow
        from metrology_app.match_groups import row_ids
        from tests.test_case_switching import paste_case
        owner = MatchingWindow()
        owner.document.force_close = True
        try:
            owner.match_type.setCurrentText("NOVA")
            paste_case(owner, "CD", 6)
            children = (owner.open_stage_workspace("preview"), owner.open_correlation_workspace(),
                        owner.open_dynamic_workspace("preview"))
            correlation = children[1]
            with patch("metrology_app.correlation_window.RefColumnsDialog.exec", return_value=1):
                correlation.copy_reference_from_wkb_action.setChecked(True)
            reference = correlation.reference_model.document_frame().copy()
            self.assertEqual(len(reference), 6)
            children[-1].set_table(owner.raw_frame.copy(), "Independent Dynamic measurements")
            view = {"filters": [[{"column": "Reference / CD Reference", "minimum": 11}],
                                [{"column": "Raw Data / Wafer ID", "query": "CD"}]],
                    "row_bools": [[], []], "group_bools": ["or"],
                    "show": "filtered", "search": "CD", "hide_excluded": True}
            selection = {"records": [{"key": key, "id": str(i)} for i, key in enumerate(row_ids(owner.raw_frame))],
                         "excluded": ["1", "4"], "view_filter_groups": view["filters"],
                         "view_filter_row_bools": view["row_bools"], "view_filter_group_bools": view["group_bools"],
                         "view_show": view["show"], "view_search": view["search"], "hide_excluded": True}
            for state in (owner.group_controls.state, owner.group_controls.state["applied"]):
                state["data_selection"] = deepcopy(selection)
            for child in children:
                with self.subTest(workspace=child.workspace_type):
                    before = child.model.frame().copy()
                    action = next(a for a in child.data_menu.actions() if a.text() == "Copy WKB Selection")
                    with patch("metrology_app.window.QMessageBox.warning") as warning:
                        action.trigger()
                    self.assertFalse(warning.called, str(warning.call_args))
                    pd.testing.assert_frame_equal(child.model.frame(), before)
                    self.assertEqual(child.participating_positions(child.model.frame()), {0, 2, 3, 5},
                                     f"{child.model.frame().to_dict('list')} / {child._local_selection_excluded} / {child._workbook_selection_applies}")
                    self.assertFalse(child._workbook_selection_applies)
                    self.assertTrue(child.full_data_action.isChecked())
                    if child is correlation:
                        for sheet in (child.raw_sheet, child.reference_sheet):
                            model = sheet.model()
                            self.assertEqual(model.rowCount(), 5)  # Header and four participating rows.
                            self.assertEqual([model.source_row(i) for i in range(1, 5)], [1, 3, 4, 6])
                        pd.testing.assert_frame_equal(child.reference_model.document_frame(), reference)
                    for name, value in view.items():
                        self.assertEqual(child._local_view[name], value)
                    errors = []
                    def inspect():
                        dialog = APP.activeModalWidget()
                        try:
                            self.assertEqual(dialog.filter_groups, view["filters"])
                            self.assertTrue(dialog.hide_excluded.isChecked())
                            self.assertEqual(json.loads(dialog.selection_script())["filters"], view["filters"])
                        except Exception as error:
                            errors.append(error)
                        finally:
                            dialog.reject()
                    QTimer.singleShot(0, inspect)
                    child.data_selection_action.trigger()
                    self.assertEqual(errors, [])
            self.assertEqual(owner.group_controls.state["data_selection"], selection)
            for state in (owner.group_controls.state, owner.group_controls.state["applied"]):
                state["data_selection"]["hide_excluded"] = False
            correlation.copy_wkb_selection_action.trigger()
            self.assertIs(correlation.reference_sheet.model(), correlation.reference_model)
            self.assertIs(correlation.raw_sheet.model(), correlation.raw_model)
            self.assertEqual(correlation.participating_positions(correlation.raw_model.frame()), {0, 2, 3, 5})
        finally:
            owner.close()
            owner.deleteLater()
            APP.processEvents()

    def test_script_application_updates_filter_controls_and_copied_reference_values(self):
        frame = pd.DataFrame({"Raw Data / Wafer ID": ["W1", "W2"], "Reference / CD": ["1.200", "2.300"]})
        view = {"filters": [[{"column": "Reference / CD", "minimum": 2}]],
                "row_bools": [[]], "group_bools": [], "show": "filtered", "search": "W", "hide_excluded": True}
        text = export_script(frame, {"checked": [1], **view})
        dialog = FrameSelectionDialog(frame[["Raw Data / Wafer ID"]].iloc[::-1].reset_index(drop=True))
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.apply_selection_script(text)
        self.assertEqual(dialog.filter_groups, view["filters"])
        self.assertEqual(dialog.show_rows.currentData(), "filtered")
        self.assertTrue(dialog.hide_excluded.isChecked())
        self.assertEqual(dialog.search.text(), "W")
        self.assertEqual(dialog.model.frame["Reference / CD"].tolist(), ["2.300", "1.200"])
        self.assertEqual(dialog.model.rows, [0])
        self.assertTrue(dialog.view_state()["context"])
        frame["Reference / CD"] = ["9.900", "0.100"]
        dialog.apply_selection_script(export_script(frame, {"checked": [1], **view}))
        self.assertEqual(dialog.model.frame["Reference / CD"].tolist(), ["0.100", "9.900"])
        self.assertEqual(dialog.model.rows, [1])

    def test_script_copies_conditions_and_missing_filter_data_by_identity(self):
        from metrology_app.selection_script import context_frame
        source = pd.DataFrame({"Raw Data / Wafer ID": ["W1", "W2", "W3"],
                               "Reference / CD": ["1.200", "2.300", "3.400"]})
        view = {"filters": [[{"column": "Reference / CD", "minimum": 2}],
                            [{"column": "Raw Data / Wafer ID", "values": ["W2"]}]],
                "row_bools": [[], []], "group_bools": ["or"],
                "show": "filtered", "search": "W", "hide_excluded": True}
        text = export_script(source, {"checked": [0, 2], **view})
        target = pd.DataFrame({"Raw Data / Wafer ID": ["W3", "W1", "W9"]})
        copied = import_script(target, text, allow_partial=True, current_checked={2})
        self.assertEqual(copied["checked"], [0, 1, 2])
        self.assertEqual((copied["matched"], copied["unmatched"]), (2, 1))
        for name, value in view.items():
            self.assertEqual(copied[name], value)
        self.assertEqual(context_frame(target, copied)["Reference / CD"].tolist(), ["3.400", "1.200", ""])
        self.assertNotIn("Reference / CD", target)

    def test_copy_workbook_checks_matches_four_fields_and_keeps_unmatched_spectra(self):
        source = pd.DataFrame({"Wafer ID": ["W1", "W1", "W1"], "Lot ID": ["L1"] * 3,
                               "PAD Name": ["P1"] * 3, "Die Seq": ["001", "002", "001"],
                               "Cur SME File Path": ["old1.sme", "old2.sme", "old3.sme"]})
        target = pd.DataFrame({"Wafer ID": ["W1", "W1", "W9"], "Lot ID": ["L1"] * 3,
                               "PAD Name": ["P1"] * 3, "Die Seq": [2., 1., 1.],
                               "SME Name": ["new1.sme", "new2.sme", "new3.sme"]})
        state = import_script(target, export_script(source, {"checked": [0, 2]}),
                              allow_partial=True, current_checked={0, 2})
        self.assertEqual(state["checked"], [1, 2])
        self.assertEqual((state["matched"], state["unmatched"]), (2, 1))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            export_script(source, {"checked": [0]})
        with self.assertRaisesRegex(ValueError, "No .*match"):
            import_script(target, export_script(source.iloc[:0], {"checked": []}), allow_partial=True)

    def test_live_conflict_is_reported_without_copying_a_stale_script(self):
        frame = pd.DataFrame({"Wafer ID": ["W1", "W1"], "Die Seq": [1, 1]})
        dialog = FrameSelectionDialog(frame)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        QApplication.clipboard().setText("retain clipboard")
        dialog.model.setData(dialog.model.index(0, 0), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
        panel = dialog.script_panel
        self.assertFalse(panel.isWindow())
        self.assertIs(panel.parentWidget(), dialog.table.parentWidget())
        self.assertEqual(panel.parentWidget().indexOf(panel), 0)
        self.assertEqual(panel.parentWidget().indexOf(dialog.table), 1)
        self.assertIn("conflicting", panel.message.text())
        self.assertFalse(panel.copy_button.isEnabled())
        self.assertEqual(panel.editor.toPlainText(), "")
        panel.copy_button.click()
        self.assertEqual(QApplication.clipboard().text(), "retain clipboard")
        dialog.check_visible(False)
        self.assertTrue(panel.copy_button.isEnabled())
        self.assertFalse(json.loads(panel.editor.toPlainText())["records"][0]["use"])

    def test_selection_matches_four_fields_despite_changed_names_paths_and_die_format(self):
        source = pd.DataFrame({"Raw Data / Cur SME File Path": [
            "C:/OldComputer/measurements/W1_Die1.sme", "C:/OldComputer/measurements/W1_Die2.sme"],
            "Raw Data / Wafer ID": ["W1", "W1"], "Raw Data / Lot ID": ["L1"] * 2,
            "Raw Data / PAD Name": ["P1"] * 2, "Raw Data / Die Seq": ["001", "002"]})
        target = pd.DataFrame({"Raw Data / Cur SME File Path": [
            "D:/Current/renamedA.sme", "D:/Current/renamedB.sme"],
            "Raw Data / Wafer ID": ["W1", "W1"], "Raw Data / Lot ID": ["L1"] * 2,
            "Raw Data / PAD Name": ["P1"] * 2, "Raw Data / Die Seq": [2.0, 1.0]})
        script = export_script(source, {"checked": [1]})
        self.assertEqual(import_script(target, script)["checked"], [0])
        self.assertTrue(source.iloc[0, 0].startswith("C:/OldComputer"))
        self.assertTrue(target.iloc[0, 0].startswith("D:/Current"))

    def test_repeated_measurement_identity_shares_one_state_and_rejects_conflicts(self):
        source = pd.DataFrame({"Wafer ID": ["W1", "W1"], "Die Seq": [1, 1]})
        with self.assertRaisesRegex(ValueError, "conflicting"):
            export_script(source, {"checked": [0]})
        script = export_script(source, {"checked": []})
        self.assertEqual(len(json.loads(script)["records"]), 1)
        self.assertEqual(import_script(source, script)["checked"], [])

    def test_recipe_transfers_all_conditions_and_checks_after_source_reordering(self):
        frame = pd.DataFrame({"Raw Data / Wafer ID": ["W1", "W1", "W2"],
                              "Raw Data / Die Seq": ["001", "002", "001"],
                              "Raw Data / CD": ["1.200", "2.300", "3.400"]})
        view = {"filters": [[{"column": "Raw Data / Wafer ID", "values": ["W1"]},
                              {"column": "Raw Data / CD", "minimum": 1.2, "maximum": 3.0}],
                             [{"column": "Raw Data / Die Seq", "query": "001"}]],
                "row_bools": [["or"], []], "group_bools": ["and"],
                "show": "unchecked", "search": "W1", "hide_excluded": True}
        script = export_script(frame, {"checked": [0, 2], **view})
        self.assertEqual(json.loads(script)["version"], 2)
        target = frame.iloc[[2, 0, 1]].reset_index(drop=True)
        restored = import_script(target, script)
        self.assertEqual(restored, {"checked": [0, 1], **view})
        self.assertEqual(frame.iloc[0, 2], "1.200")

    def test_selection_csv_buttons_fit_above_script_title(self):
        from PyQt6.QtWidgets import QLabel, QPushButton
        dialog = FrameSelectionDialog(pd.DataFrame({"Wafer ID": ["W1"]}))
        self.addCleanup(dialog.close)
        panel = dialog.script_panel
        buttons = {button.text(): button for button in panel.findChildren(QPushButton)}
        load, export = buttons["Load CSV…"], buttons["Export CSV…"]
        title = panel.findChild(QLabel, "scriptTitle")
        dialog.show()
        for width in (1360, 820):
            dialog.resize(width, 520)
            APP.processEvents()
            self.assertEqual(load.y(), export.y())
            self.assertLess(load.geometry().right(), export.x())
            self.assertLessEqual(abs(load.width() - export.width()), 1)
            self.assertEqual(load.x(), panel.editor.x())
            self.assertEqual(export.geometry().right(), panel.editor.geometry().right())
            for button in (load, export):
                self.assertLess(button.geometry().bottom(), title.y())
                self.assertGreaterEqual(button.width(), button.sizeHint().width())

    def test_selection_toolbar_wraps_on_small_screens(self):
        dialog = FrameSelectionDialog(pd.DataFrame({"Wafer ID": ["W1"], "Die Seq": ["1"]}))
        self.addCleanup(dialog.close)
        dialog.resize(1700, 650)
        dialog.show()
        APP.processEvents()
        self.assertLess(abs(dialog.search.geometry().center().y() -
                            dialog.undo_button.geometry().center().y()), 4)
        dialog.resize(820, 520)
        APP.processEvents()
        self.assertLessEqual(dialog.width(), 820)
        self.assertGreater(dialog.undo_button.y(), dialog.search.geometry().bottom())
        self.assertTrue(dialog.search.isClearButtonEnabled())

    def test_table_refresh_keeps_unapplied_script_until_reload(self):
        dialog = FrameSelectionDialog(pd.DataFrame({"Wafer ID": ["W1"], "Die Seq": ["1"]}))
        self.addCleanup(dialog.close)
        dialog.show()
        panel = dialog.script_panel
        APP.clipboard().setText("unfinished draft")
        panel.paste_button.click()
        dialog.check_visible(False)
        self.assertEqual(panel.editor.toPlainText(), "unfinished draft")
        self.assertTrue(panel.reload_button.isVisible())
        panel.reload_button.click()
        self.assertEqual(panel.editor.toPlainText(), dialog.selection_script())
        self.assertFalse(panel.reload_button.isVisible())

    def test_selection_script_buttons_undo_and_redo_whole_clipboard_paste(self):
        dialog = FrameSelectionDialog(pd.DataFrame({"Wafer ID": ["W1"], "Die Seq": ["1"]}))
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        script = dialog.script_panel
        before = script.editor.toPlainText()
        replacement = json.loads(before)
        replacement["records"][0]["use"] = False
        pasted = json.dumps(replacement, indent=2)
        self.assertFalse(script.undo_button.isEnabled())
        self.assertFalse(script.redo_button.isEnabled())
        self.assertFalse(script.undo_button.icon().isNull())
        self.assertEqual(script.undo_button.size(), dialog.undo_button.size())

        APP.clipboard().setText(pasted)
        script.paste_button.click()
        self.assertEqual(script.editor.toPlainText(), pasted)
        script.undo_button.click()
        self.assertEqual(script.editor.toPlainText(), before)
        self.assertTrue(dialog.model.checked)
        script.redo_button.click()
        self.assertEqual(script.editor.toPlainText(), pasted)
        script.apply_button.click()
        self.assertTrue(script.isVisible())
        self.assertFalse(dialog.model.checked)

    def test_selection_script_can_restore_an_applied_version(self):
        frame = pd.DataFrame({"Wafer ID": ["W1"], "Die Seq": ["1"]})
        dialog = FrameSelectionDialog(frame)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        script = dialog.script_panel
        before = script.editor.toPlainText()
        replacement = export_script(frame, {
            "checked": [], "filters": [[{"column": "Wafer ID", "values": ["W1"]}]],
            "row_bools": [[]], "show": "filtered", "search": "W1", "hide_excluded": True,
        })

        APP.clipboard().setText(replacement)
        script.paste_button.click()
        script.apply_button.click()
        after = dialog.selection_script()
        self.assertNotEqual(after, before)

        dialog.show()
        self.assertTrue(script.undo_button.isEnabled())
        script.undo_button.click()
        self.assertEqual(script.editor.toPlainText(), before)
        self.assertEqual(dialog.selection_script(), after)
        script.redo_button.click()
        self.assertEqual(script.editor.toPlainText(), after)
        script.undo_button.click()
        script.apply_button.click()
        self.assertEqual(dialog.selection_script(), before)

        dialog.show()
        self.assertTrue(script.redo_button.isEnabled())
        script.redo_button.click()
        self.assertEqual(script.editor.toPlainText(), after)
        self.assertEqual(dialog.selection_script(), before)
        script.apply_button.click()
        self.assertEqual(dialog.selection_script(), after)

    def test_selection_script_button_copies_live_edits_and_pastes_into_another_dialog(self):
        frame = pd.DataFrame({"Wafer ID": ["W1", "W2"], "Die Seq": ["001", "002"]})
        source = FrameSelectionDialog(frame)
        target = FrameSelectionDialog(frame.iloc[::-1].reset_index(drop=True))
        for dialog in (source, target):
            self.addCleanup(dialog.deleteLater)
            self.addCleanup(dialog.close)
        source.show()
        editor = source.script_panel
        source.search.setText("W1")
        source.check_visible(False)
        source.hide_excluded.setChecked(True)
        recipe = json.loads(editor.editor.toPlainText())
        self.assertEqual([r["use"] for r in recipe["records"]], [False, True])
        self.assertEqual(recipe["search"], "W1")
        self.assertTrue(recipe["hide_excluded"])
        editor.copy_button.click()
        target.show()
        target.script_panel.paste_button.click()
        target.script_panel.apply_button.click()
        self.assertEqual(target.model.checked, {target.model.ids[0]})
        self.assertEqual(target.search.text(), "W1")
        self.assertTrue(target.hide_excluded.isChecked())
        before = target.selection_script()
        target.script_panel.editor.setPlainText('{"version":999}')
        target.script_panel.apply_button.click()
        self.assertEqual(target.selection_script(), before)
        self.assertIn("Unsupported", target.script_panel.message.text())

    def test_invalid_recipes_are_rejected_before_selection_is_changed(self):
        frame = pd.DataFrame({"Wafer ID": ["W1", "W2"]})
        script = export_script(frame, {"checked": [1]})
        for change in (
                {"version": 1}, {"hide_excluded": "true"},
                {"filters": None},
                {"records": [{"key": "unknown", "use": False}]},
                {"filters": [[{"column": "Missing", "values": ["W1"]}]], "row_bools": [[]]},
                {"filters": [[{"column": "Wafer ID", "minimum": float("inf")}]], "row_bools": [[]]},
                {"filters": [[{"column": "Wafer ID"}]], "row_bools": [["xor"]]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                import_script(frame, json.dumps({**json.loads(script), **change}))
        self.assertEqual(import_script(frame, script)["checked"], [1])

    def test_export_preflight_and_cancellation_keep_existing_files_and_sources(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            paths = [root / "sources" / folder / "same.sme" for folder in ("A", "B")]
            for index, path in enumerate(paths):
                path.parent.mkdir(parents=True)
                path.write_bytes(bytes([index]) * 1024)
            target = root / "export"
            outputs = export_spectra(paths, target)
            self.assertEqual([p.relative_to(target).as_posix() for p in outputs],
                             ["A/same.sme", "B/same.sme"])
            with self.assertRaisesRegex(ValueError, "overwrite"):
                export_spectra(paths, target)
            self.assertEqual(outputs[0].read_bytes(), paths[0].read_bytes())
            with self.assertRaisesRegex(ValueError, "unavailable"):
                export_spectra([paths[0], root / "missing.sme"], root / "missing-output")
            self.assertFalse((root / "missing-output").exists())
            cancelled = []
            with self.assertRaises(InterruptedError):
                export_spectra(paths, root / "cancelled", cancelled=lambda: bool(cancelled),
                               progress=lambda *_: cancelled.append(True))
            self.assertEqual(list((root / "cancelled").rglob("*.sme")), [])
            self.assertTrue(all(p.exists() for p in paths))
