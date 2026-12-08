import tempfile
import unittest
from pathlib import Path

import pandas as pd
import numpy as np
from openpyxl import Workbook

from metrology_app.mark2 import bind_labels, config, hierarchy, import_excel, labels_for_raw, ordered_rows


HEADERS = ["Cur SME File Path", "Wafer ID", "Lot ID", "Tool SN", "PAD Name", "Die Seq", "FIELD X", "FIELD Y"]


def fixture():
    rows = [["a", "03", "L", "T", "P", "1", "0", "0"],
            ["b", "03", "L", "T", "P", "2", "0", "1"],
            ["c", "04", "L", "T", "P", "1", "0", "0"]]
    state = config({"identity_columns": HEADERS, "columns": ["Product", "Slot", "Die"],
                    "selected": ["Product", "Slot", "Die"], "order_mode": "hierarchy",
                    "records": [{"identity": r, "values": v} for r, v in zip(rows, [
                        ["B", "03", "1"], ["A", "11", "2"], ["A", "2", "1"]])]})
    return pd.DataFrame(rows, columns=HEADERS), state


class Mark2Tests(unittest.TestCase):
    def test_pasted_labels_validate_every_cell_and_bind_to_raw_identity(self):
        raw, previous = fixture()
        labels = pd.DataFrame({"Product": ["B", "A", "C"], "Tool": ["01", 0, "02"]})
        state = bind_labels(raw, labels, previous)
        self.assertEqual(labels_for_raw(raw.iloc[[2, 0, 1]], state),
                         (("C", "02"), ("B", "01"), ("A", "0")))
        self.assertEqual(state["order_mode"], previous["order_mode"])
        with self.assertRaisesRegex(ValueError, "2 label rows.*3 rows"):
            bind_labels(raw, labels.iloc[:2])
        with self.assertRaisesRegex(ValueError, '"Tool" is empty at Raw Data row 2'):
            bind_labels(raw, labels.assign(Tool=["01", "   ", "02"]))
        with self.assertRaisesRegex(ValueError, "distinct, non-empty label names"):
            bind_labels(raw, labels.set_axis(["Tool", "Tool"], axis=1))
        with self.assertRaisesRegex(ValueError, "row 3 has a duplicate"):
            bind_labels(raw.iloc[[0, 1, 0]], labels)

    def test_source_identity_survives_reordering_and_preserves_leading_zeros(self):
        raw, state = fixture()
        raw = raw.iloc[[2, 0, 1]].reset_index(drop=True)
        labels = labels_for_raw(raw, state)
        self.assertEqual(labels[1], ("B", "03", "1"))
        self.assertEqual(ordered_rows(range(3), labels, state), [0, 2, 1])
        state["order_mode"] = "source"
        self.assertEqual(ordered_rows([2, 0, 1], labels, state), [0, 1, 2])
        raw.loc[1, "Wafer ID"] = "3"
        self.assertEqual(labels_for_raw(raw, state)[1], ("", "", ""))

    def test_ambiguous_or_missing_identities_have_empty_labels(self):
        raw, state = fixture()
        raw = pd.concat([raw, raw.iloc[[0]]], ignore_index=True)
        self.assertEqual(labels_for_raw(raw, state)[0], ("", "", ""))
        self.assertEqual(labels_for_raw(raw, state)[3], ("", "", ""))

    def test_nested_spans_follow_parent_prefixes_and_contiguous_runs(self):
        spans = hierarchy(["Product", "Slot"], [["A", "1"], ["A", "2"], ["B", "2"], ["A", "1"]])
        self.assertEqual([(s["start"], s["end"]) for s in spans if s["level"] == 1],
                         [(.5, 2.5), (2.5, 3.5), (3.5, 4.5)])
        self.assertEqual(len([s for s in spans if s["level"] == 0]), 4)

    def test_import_ignores_empty_formatted_columns_and_rejects_duplicates(self):
        raw, _state = fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "labels.xlsx"
            book = Workbook()
            sheet = book.active
            sheet.append(HEADERS + [None, "Product", "Slot"])
            for row in raw.itertuples(index=False, name=None):
                sheet.append([*row, None, "A", "03"])
            sheet.cell(4, 34).number_format = "0.00"
            book.save(path)
            imported = import_excel(path)
            self.assertEqual(imported["columns"], ["Product", "Slot"])
            self.assertEqual(labels_for_raw(raw, imported)[0], ("A", "03"))
            sheet.append([*raw.iloc[0].tolist(), None, "B", "04"])
            book.save(path)
            with self.assertRaisesRegex(ValueError, "duplicate"):
                import_excel(path)

    def test_legacy_state_defaults_off_and_mark2_is_exclusive(self):
        from metrology_app.match_groups import group_state
        self.assertFalse(group_state({})["mark2_enabled"])
        state = group_state({"mark2_enabled": True, "enabled": True, "mark_enabled": True})
        self.assertFalse(state["enabled"])
        self.assertFalse(state["mark_enabled"])

    def test_product_codes_are_text_while_slots_and_die_sort_numerically(self):
        from metrology_app.mark2 import natural_key
        self.assertEqual(sorted(["0E69", "0CM2", "0EYB"], key=natural_key), ["0CM2", "0E69", "0EYB"])
        self.assertEqual(sorted(["11", "03", "2"], key=natural_key), ["2", "03", "11"])

    def test_rebinding_numeric_values_reuses_labels_but_identity_changes_cannot(self):
        from metrology_app.match_groups import GroupPlan
        raw, state = fixture()
        raw = raw.rename(columns={"FIELD X": "Field X"})
        raw["CD"] = ["1", "2", "3"]
        reference = pd.DataFrame(index=range(3))
        plan = GroupPlan(raw, state={"mark2_enabled": True, "mark2": state}, reference=reference)
        numeric = raw.copy()
        numeric.loc[0, "CD"] = "4"
        self.assertIsNotNone(plan.rebind_sources(numeric, reference))
        numeric.loc[0, "Field X"] = "123"
        self.assertIsNone(plan.rebind_sources(numeric, reference))


class Mark2IntegrationTests(unittest.TestCase):
    def setUp(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.matching_window import MatchingWindow
        self.app = QApplication.instance() or QApplication([])
        self.window = MatchingWindow()
        self.window.apply_analysis_settings({"workbook_type": "type2"}, refresh=False)
        raw, self.state = fixture()
        raw["CD"] = ["1.000", "2.000", "3.000"]
        ref = raw.iloc[[1, 0]][["Wafer ID", "Die Seq"]].copy()
        ref["CD"] = ["5.0000", "3.0000"]
        self.window.set_reference_frame(ref)
        self.window.set_raw_frame(raw)
        self.window.set_matching_keys({"reference": ["Wafer ID", "Die Seq"], "raw": ["Wafer ID", "Die Seq"]})
        controls = self.window.group_controls
        controls.change("mark2", self.state)
        controls.mark2_enabled.setChecked(True)
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()

    def tearDown(self):
        for child in self.window._stage_windows:
            child.document.force_close = True
            child.close()
        self.window.document.force_close = True
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_mark2_table_paste_is_a_draft_until_confirmed(self):
        from unittest.mock import patch
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QLabel
        window = self.window
        controls = window.group_controls
        self.assertIs(window.order_stack.currentWidget(), window.mark2_card)
        title = next(label for label in window.mark2_card.findChildren(QLabel) if label.text() == "Mark2")
        self.assertIn("Confirm binding", title.toolTip())
        self.assertIn("Manage groups Mark2", title.toolTip())
        self.app.clipboard().setText("Product\tTool\nX\t01\nY\t0\nZ\t")
        window.mark2_view.paste(replace=True)
        self.assertEqual(controls.state["mark2"]["records"], self.state["records"])
        window._refresh_group_projection()
        self.assertEqual(window.mark2_model.document_frame()["Product"].tolist(), ["X", "Y", "Z"])
        with patch("metrology_app.matching_window.QMessageBox.warning") as warning:
            window.confirm_mark2_button.click()
        self.assertIn('"Tool" is empty at Raw Data row 3', warning.call_args.args[2])
        self.assertEqual(controls.state["mark2"]["records"], self.state["records"])

        model = window.mark2_model
        self.assertTrue(model.setData(model.index(3, 1), "02", Qt.ItemDataRole.EditRole))
        window.confirm_mark2_button.click()
        self.assertEqual(window.result.group_plan.mark2_labels,
                         (("X", "01"), ("Y", "0"), ("Z", "02")))
        self.assertTrue(model.undo.isClean())
        with tempfile.TemporaryDirectory() as directory:
            saved = window.save_workbook(Path(directory) / "mark2.mwkb")
            window.load_workbook(saved)
        self.assertEqual(window.mark2_model.document_frame()["Tool"].tolist(), ["01", "0", "02"])
        controls.mark2_enabled.setChecked(False)
        self.assertIs(window.order_stack.currentWidget(), window.order_card)
        title = next(label for label in window.order_card.findChildren(QLabel) if label.text() == "Order")
        self.assertIn("-1 = Unknown", title.toolTip())

    def test_group_settings_applies_mark2_before_any_labels_are_imported(self):
        from unittest.mock import patch
        from metrology_app.mark2 import config

        window = self.window
        controls = window.group_controls
        controls.mark2_enabled.setChecked(False)
        controls.change("mark2", config())
        window.run_analysis()
        window.open_group_settings()
        controls.mark2_enabled.setChecked(True)
        self.assertTrue(controls.apply_button.isEnabled())
        with patch("metrology_app.matching_window.QMessageBox.warning") as warning:
            controls.apply_button.click()
            warning.assert_not_called()
        self.assertFalse(window.group_settings_dialog.isVisible())
        self.assertTrue(controls.state["applied"]["mark2_enabled"])
        self.assertIs(window.order_stack.currentWidget(), window.mark2_card)
        self.assertIsNone(window.result)
        self.assertIn("Confirm binding", window.status.text())

        with tempfile.TemporaryDirectory() as directory:
            saved = window.save_workbook(Path(directory) / "unbound-mark2.mwkb")
            window.load_workbook(saved)
        self.assertTrue(controls.state["applied"]["mark2_enabled"])
        self.assertIs(window.order_stack.currentWidget(), window.mark2_card)

        self.app.clipboard().setText("Product\tTool\nX\t01\nY\t02\nZ\t03")
        window.mark2_view.paste(replace=True)
        window.confirm_mark2_button.click()
        self.assertEqual(window.result.group_plan.mark2_labels,
                         (("X", "01"), ("Y", "02"), ("Z", "03")))

    def test_import_excel_replaces_mark2_draft_and_displays_all_labels_in_raw_order(self):
        from unittest.mock import patch
        window = self.window
        controls = window.group_controls
        self.app.clipboard().setText("Draft\nold\nold\nold")
        window.mark2_view.paste(replace=True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "labels.xlsx"
            book = Workbook()
            sheet = book.active
            sheet.append([*HEADERS, None, "Product", "Tool"])
            raw, _ = fixture()
            for index in (2, 0):
                sheet.append([*raw.iloc[index].tolist(), None, f"P{index}", f"0{index}"])
            book.save(path)
            book.close()
            with patch("metrology_app.match_group_ui.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                controls.mark2_import_button.click()
        expected = pd.DataFrame({"Product": ["P0", "", "P2"], "Tool": ["00", "", "02"]})
        pd.testing.assert_frame_equal(window.mark2_model.document_frame(), expected)
        state = controls.state["mark2"]
        controls.change("mark2", {**state, "selected": ["Product"]})
        pd.testing.assert_frame_equal(window.mark2_model.document_frame(), expected)

    def test_custom_classification_allows_at_most_four_fields(self):
        from PyQt6.QtCore import Qt
        from metrology_app.mark2_ui import MetricsClassificationDialog

        dialog = MetricsClassificationDialog(["Product", "Lot", "SLOT", "Die"], ())
        try:
            for index in range(1, dialog.fields.count()):
                dialog.fields.item(index).setCheckState(Qt.CheckState.Checked)
            self.assertEqual(dialog.fields.selection(), [None, "Product", "Lot", "SLOT"])
            self.assertIn("Uncheck a field", dialog.status.text())
        finally:
            dialog.deleteLater()

    def test_mark2_statistics_use_paired_means_and_overall_card(self):
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtTest import QTest

        window = self.window
        raw_data = window.raw_model.document_frame().reset_index(drop=True)
        raw_data.loc[3] = ["d", "04", "L", "T", "P", "2", "0", "1", "5.000"]
        ref_data = window.reference_model.document_frame().reset_index(drop=True)
        ref_data.loc[2] = ["04", "2", "11.0000"]
        window.set_raw_frame(raw_data)
        window.set_reference_frame(ref_data)
        records = [*self.state["records"],
                   {"identity": raw_data.loc[3, HEADERS].tolist(), "values": ["A", "2", "2"]}]
        window.group_controls.change("mark2", {**self.state, "records": records})
        window.run_analysis()
        window.metrics_group_combo.setCurrentIndex(window.metrics_group_combo.findData("Product"))
        window.results_tabs.setCurrentWidget(window.wafer_groups_widget)
        for action in window.metrics_chart_actions.values():
            action.setChecked(True)
        window.resize(1150, 750)
        window.show()
        self.app.processEvents()
        group = window.plot_groups["CD"]
        raw = group["wafer_summary"].set_index("Wafer")
        stats = ["Mean", "Reference Mean", "Mean Bias", "STD", "Reference STD"]
        np.testing.assert_allclose(raw.loc["A", stats].astype(float), [3.5, 8, -4.5, np.sqrt(4.5), np.sqrt(18)])
        self.assertTrue(raw.loc["B", ["STD", "Reference STD"]].isna().all())
        std_plot = group["wafer_std"]
        for curve, column in zip(std_plot.listDataItems()[:2], ("STD", "Reference STD"), strict=True):
            np.testing.assert_allclose(curve.yData, group["wafer_summary"][column])
        mean_plot = group["wafer_mean"]
        self.assertEqual(mean_plot.getAxis("bottom")._tickLevels[0],
                         list(enumerate(group["wafer_summary"]["Wafer"])))
        curves = mean_plot.listDataItems()
        self.assertTrue(all(curve.opts["pen"] is not None for curve in curves[:2]))
        scroll = group["wafer_scroll"]
        scrollbar = scroll.horizontalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        old_x = mean_plot.mapTo(scroll.viewport(), QPoint()).x()
        scrollbar.setValue(mean_plot.x())
        self.assertLess(mean_plot.mapTo(scroll.viewport(), QPoint()).x(), old_x)
        QTest.mouseDClick(mean_plot.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(70, 80))
        dialog, enlarged = group["wafer_popouts"]["wafer_mean"]
        try:
            self.assertTrue(dialog.isVisible())
            self.assertFalse(dialog.isModal())
            dialog.resize(650, 400)
            self.app.processEvents()
            self.assertGreater(enlarged.width(), mean_plot.width())
            window.metrics_value_combo.setCurrentIndex(window.metrics_value_combo.findData("card"))
            card = group["wafer_summary"].set_index("Wafer")
            np.testing.assert_allclose(card.loc["A", stats].astype(float), [8, 8, 0, np.sqrt(18), np.sqrt(18)])
            pd.testing.assert_frame_equal(raw[["Slope", "R²"]], card[["Slope", "R²"]])
            np.testing.assert_allclose(enlarged.listDataItems()[0].yData, group["wafer_summary"]["Mean"])
        finally:
            dialog.close()

    def test_window_axes_pairing_and_saved_recovery(self):
        from metrology_app.mark2_plotting import HierarchyAxis
        from metrology_app.matching_window import MatchingWindow
        controls = self.window.group_controls
        self.assertFalse(controls.enabled.isEnabled())
        self.assertFalse(controls.mark_enabled.isChecked())
        self.assertFalse(controls.order.isEnabled())
        data = self.window._parameter_plot_data("CD")
        self.assertEqual(data["Source row"].tolist(), [2, 1, 0])
        np.testing.assert_allclose(data["Reference"], [np.nan, 5, 3], equal_nan=True)
        plots = self.window.plot_groups["CD"]["plots"]
        for panel in ("trend", "bias", "bias-percent"):
            self.assertIsInstance(plots[panel].getAxis("bottom"), HierarchyAxis)
        self.assertGreater(self.window.plot_groups["CD"]["plot_area"].plot_height, 330)
        with tempfile.TemporaryDirectory() as folder:
            path = self.window.save_workbook(Path(folder) / "mark2.mwkb")
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                self.assertEqual(reopened.group_controls.state["mark2"], self.state)
                self.assertEqual(reopened._parameter_plot_data("CD")["Source row"].tolist(), [2, 1, 0])
                self.assertFalse(reopened.document.is_dirty())
                self.assertFalse(reopened.group_controls.order.isEnabled())
                self.window.matching_settings_toggle.setChecked(False)
                self.window.document.recovery_path = Path(folder) / "recovery.mwkb"
                self.window.document.write_recovery()
                reopened.document.recover(self.window.document.recovery_path)
                self.assertTrue(reopened.group_controls.state["mark2_enabled"])
            finally:
                reopened.document.force_close = True
                reopened.close()
                reopened.deleteLater()
        controls.mark2_enabled.setChecked(False)
        self.window.run_analysis()
        self.assertTrue(controls.enabled.isEnabled())
        self.assertTrue(controls.order.isEnabled())
        self.assertNotIsInstance(self.window.plot_groups["CD"]["plots"]["trend"].getAxis("bottom"), HierarchyAxis)

    def test_source_mode_reordering_and_single_wafer_keep_labels_on_their_rows(self):
        from metrology_app.match_groups import GroupPlan
        raw, state = fixture()
        for mode, expected in (("source", [0, 1, 2]), ("hierarchy", [2, 1, 0])):
            state["order_mode"] = mode
            plan = GroupPlan(raw, state={"mark2_enabled": True, "mark2": state})
            self.assertEqual(plan.trend_spans()[0]["rows"], expected)
        scoped = self.window.result.plot_scope([0, 2], label="Wafers")
        self.assertEqual(scoped.group_series("CD", trend=True)["Source row"].tolist(), [2, 0])
        from metrology_app.mark2_plotting import HierarchyAxis
        self.window._wafer_checked("CD", 0, True)
        details = self.window.plot_groups["CD"]["wafer_details"]
        self.assertEqual(len(details), 1)
        detail = next(iter(details.values()))
        for panel in ("trend", "bias", "bias-percent"):
            self.assertIsInstance(detail["plots"][panel].getAxis("bottom"), HierarchyAxis)
        self.assertEqual(detail["result"].group_series("CD", trend=True)["Raw"].tolist(), [2, 1])

    def test_changing_order_applies_to_curves_without_refitting_or_modifying_sources(self):
        from metrology_app.mark2_ui import Mark2Dialog
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QDialogButtonBox
        raw_before = self.window.raw_model.document_frame().copy()
        ref_before = self.window.reference_model.document_frame().copy()
        card_before = self.window.result.card("CD")
        state = {**self.state, "order_mode": "source"}
        self.window.group_controls.change("mark2", state)
        self.assertEqual(self.window._parameter_plot_data("CD")["Source row"].tolist(), [2, 1, 0])
        self.window.run_analysis()
        self.assertEqual(self.window._parameter_plot_data("CD")["Source row"].tolist(), [0, 1, 2])
        self.assertEqual(self.window.result.card("CD"), card_before)
        pd.testing.assert_frame_equal(self.window.raw_model.document_frame(), raw_before)
        pd.testing.assert_frame_equal(self.window.reference_model.document_frame(), ref_before)
        dialog = Mark2Dialog(state)
        try:
            item = dialog.fields.takeItem(0)
            dialog.fields.addItem(item)
            self.assertEqual(dialog.settings()["selected"], ["Slot", "Die", "Product"])
            for i in range(dialog.fields.count()):
                dialog.fields.item(i).setCheckState(Qt.CheckState.Unchecked)
            self.assertFalse(dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled())
        finally:
            dialog.deleteLater()

    def test_manage_mark2_ok_applies_and_refreshes_existing_plots_without_apply(self):
        from PyQt6.QtCore import QTimer, Qt
        from PyQt6.QtWidgets import QDialogButtonBox
        from metrology_app.mark2_ui import Mark2Dialog
        from metrology_app.mark2_plotting import HierarchyAxis
        raw_before = self.window.raw_model.document_frame().copy()
        self.window._wafer_checked("CD", 0, True)
        child = self.window.open_correlation_workspace()
        page = child.sequence_page
        page.draw_plot()
        errors = []

        def accept_settings():
            dialog = self.app.activeModalWidget()
            try:
                self.assertIsInstance(dialog, Mark2Dialog)
                dialog.fields.item(0).setCheckState(Qt.CheckState.Unchecked)
                dialog.order.setCurrentIndex(dialog.order.findData("source"))
                dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).click()
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, accept_settings)
        self.window.group_controls.manage_mark2()
        self.assertEqual(errors, [])
        self.window.finish_linked_updates()
        page.finish_background_draw()
        self.app.processEvents()
        self.assertFalse(self.window.group_controls.pending)
        self.assertEqual(self.window._parameter_plot_data("CD")["Source row"].tolist(), [0, 1, 2])
        main = self.window.plot_groups["CD"]
        detail = next(iter(main["wafer_details"].values()))
        for block in (main, detail):
            for name in ("trend", "bias", "bias-percent"):
                axis = block["plots"][name].getAxis("bottom")
                self.assertIsInstance(axis, HierarchyAxis)
                self.assertEqual(axis.columns, ("Slot", "Die"))
        self.assertEqual(page.selection["mark2"]["columns"], ["Slot", "Die"])
        self.assertEqual(page.selection["mark2"]["order"], [0, 1, 2])
        from PyQt6.QtTest import QTest
        QTest.qWait(250)
        self.assertTrue(page.ready, page.status.text())
        self.assertTrue(page.plot_widgets)
        self.assertTrue(all(w.getAxis("bottom").columns == ("Slot", "Die") for w in page.plot_widgets))
        pd.testing.assert_frame_equal(self.window.raw_model.document_frame(), raw_before)

    def test_manage_mark2_cancel_keeps_settings_and_plots(self):
        from PyQt6.QtCore import QTimer
        before = self.window._parameter_plot_data("CD").copy()
        applied = self.window.result.group_plan
        QTimer.singleShot(0, lambda: self.app.activeModalWidget().reject())
        self.window.group_controls.manage_mark2()
        self.assertIs(self.window.result.group_plan, applied)
        self.assertFalse(self.window.group_controls.pending)
        pd.testing.assert_frame_equal(self.window._parameter_plot_data("CD"), before)

    def test_linked_trend_uses_same_mark2_domain_with_missing_reference(self):
        from metrology_app.mark2_plotting import HierarchyAxis
        child = self.window.open_correlation_workspace()
        child.update_plan()
        page = child.sequence_page
        self.assertIn("mark2", page.selection)
        page.draw_plot()
        self.assertTrue(page.ready, page.status.text())
        self.assertEqual(page._mark2_values, [("A", "2", "1"), ("A", "11", "2"), ("B", "03", "1")])
        self.assertTrue(all(isinstance(w.getAxis("bottom"), HierarchyAxis) for w in page.plot_widgets))
        page.build_export_figure(page.display_panel_specs(), page.view_groups)
        self.assertIn("A", [t.get_text() for a in page.figure.axes for t in a.texts])
        self.assertTrue(all("mark2" in plot for plot in page.export_plot_data()))
        from zipfile import ZipFile
        with tempfile.TemporaryDirectory() as folder:
            native = self.window.export_excel(Path(folder) / "linked.xlsx")
            with ZipFile(native) as archive:
                footers = [archive.read(n).decode("utf-8") for n in archive.namelist()
                           if "identity-" in n and n.endswith(".xml")]
            self.assertTrue(any("Correlation and Tre" in xml and "Mark2 caption" in xml for xml in footers))
            image_report = self.window.export_excel(Path(folder) / "images.xlsx", native=False)
            with ZipFile(image_report) as archive:
                self.assertTrue(any(n.startswith("xl/media/") for n in archive.namelist()))

    def test_native_and_matplotlib_export_share_mark2_fields_and_ordinals(self):
        from metrology_app.excel_export import _parameter_data, parameter_figure
        from metrology_app.mark2_export import layout
        from openpyxl import load_workbook
        from openpyxl.chart import LineChart, ScatterChart
        from zipfile import ZipFile
        data = _parameter_data(self.window.result, "CD", order="original")
        self.assertEqual(data["Source row"].tolist(), [2, 1, 0])
        values = data[["Mark2 · " + c for c in self.state["selected"]]].values.tolist()
        figure = parameter_figure("CD", data, self.window.result.card("CD"), "Preview", "All", panel="Bias %",
                                 sequence=layout(self.state["selected"], values, []))
        self.assertIn("A", [t.get_text() for t in figure.axes[0].texts])
        with tempfile.TemporaryDirectory() as folder:
            path = self.window.export_excel(Path(folder) / "mark2.xlsx")
            book = load_workbook(path)
            for sheet in (s for s in book if s.title.startswith(("Match Original", "Match Wafer"))):
                self.assertEqual([sheet.cell(2, col).value for col in range(1, 5)],
                                 ["Product", "Slot", "Die", "Die Seq"])
                self.assertEqual([sheet.cell(row, 4).value for row in range(3, 6)],
                                 [sheet.cell(row, 7).value for row in range(3, 6)])
                match, *sequence_charts = sheet._charts
                self.assertIsInstance(match, ScatterChart)
                self.assertTrue(sequence_charts)
                for chart in sequence_charts:
                    self.assertIsInstance(chart, LineChart)
                    self.assertFalse(chart.x_axis.noMultiLvlLbl)
                    self.assertIsNone(chart.x_axis.majorTickMark)
                    self.assertEqual(chart.x_axis.spPr.ln.solidFill.srgbClr, "D9D9D9")
                    self.assertEqual(chart.x_axis.spPr.ln.w, 9525)
                    for series in chart.series:
                        self.assertEqual(series.marker.symbol, "circle")
                        categories = series.cat.multiLvlStrRef
                        self.assertEqual(categories.f, f"'{sheet.title}'!$A$3:$D$5")
            with ZipFile(path) as archive:
                for name in archive.namelist():
                    if name.startswith("xl/charts/chart") and name.endswith(".xml"):
                        chart_xml = archive.read(name)
                        if b"multiLvlStrRef" in chart_xml:
                            self.assertNotIn(b"userShapes", chart_xml)
            self.assertTrue(any("Mark2 · Product" == cell.value for sheet in book for row in sheet for cell in row))
            book.close()

    def test_export_preview_keeps_mark2_captions_in_both_renderers(self):
        from metrology_app.export_figure_view import ExportFigureView
        for native in (True, False):
            with self.subTest(native=native):
                _, _, charts, _, _, _, _ = self.window.excel_export_sheet_plan(native=native, preview=True)
                chart = next(chart for chart in charts['Match Original (WO Card)'] if chart.label == 'CD · Bias')
                plot = chart.render(47)
                self.assertEqual(plot['width_cm'], 47)
                self.assertIn('A', [item['text'] for item in plot['sequence']['captions']])
                view = ExportFigureView()
                try:
                    view.show_chart(plot)
                    self.assertEqual(len(view.curves), 1)
                    self.assertEqual(view.curves[0].xData.tolist(), [1.0, 2.0, 3.0])
                finally:
                    view.close()

    def test_metrics_sheet_shares_hierarchy_across_parameters_and_selected_charts(self):
        from openpyxl import load_workbook
        from openpyxl.chart import LineChart
        from metrology_app.excel_export import write_workbook
        from metrology_app.export_sheets import export_sheet_names
        from metrology_app.matching import ParameterMapping

        window = self.window
        raw = window.raw_model.document_frame().copy()
        reference = window.reference_model.document_frame().copy()
        raw["CD2"] = ["10", "20", "30"]
        reference["CD2"] = ["50", "30"]
        window.set_raw_frame(raw)
        window.set_reference_frame(reference)
        window._populate_mappings([ParameterMapping(name, name, name) for name in ("CD", "CD2")])
        records = [{**record, "values": [product, *record["values"][1:]]}
                   for product, record in zip(("A", "A", "B"), self.state["records"])]
        window.group_controls.change("mark2", {**self.state, "records": records})
        window.run_analysis()
        window._metrics_custom_fields = ("Product", None)
        window._metrics_custom_enabled = True
        window._sync_metrics_group_choices()
        for key, action in window.metrics_chart_actions.items():
            action.setChecked(key in {"wafer_mean", "wafer_std"})
        window.metrics_value_combo.setCurrentIndex(window.metrics_value_combo.findData("card"))

        snapshot = window.excel_export_snapshot()
        self.assertIn("Mean&STD", export_sheet_names(snapshot, matching=True))
        self.assertNotIn("Mean&STD", export_sheet_names(snapshot, matching=True, native=False))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.xlsx"
            write_workbook(path, **snapshot, selected_sheets=["Mean&STD"])
            report = load_workbook(path)
            try:
                self.assertEqual(report.sheetnames, ["Mean&STD"])
                sheet = report.active
                self.assertEqual([cell.value for cell in sheet[2][:6]],
                                 ["Product", "Wafer", "PMISH+Card Mean", "REF Mean", "PMISH+Card STD", "REF STD"])
                self.assertEqual([sheet["C1"].value, sheet["H1"].value], ["CD", "CD2"])
                self.assertEqual([cell.value for cell in sheet[3][:4]], ["A", "03", 4, 4])
                self.assertAlmostEqual(sheet["E3"].value, np.sqrt(2))
                self.assertAlmostEqual(sheet["J3"].value, np.sqrt(200))
                self.assertEqual([cell.value for cell in sheet[4][:4]], ["B", "04", None, None])
                self.assertEqual(len(sheet._charts), 4)
                for chart in sheet._charts:
                    self.assertIsInstance(chart, LineChart)
                    self.assertEqual(chart.x_axis.tickLblPos, "nextTo")
                    self.assertIsNone(chart.x_axis.tickLblSkip)
                    self.assertEqual(chart.x_axis.txPr.bodyPr.rot, -60_000_000)
                    self.assertEqual(chart.x_axis.txPr.bodyPr.wrap, "square")
                    self.assertEqual(chart.x_axis.txPr.p[0].pPr.defRPr.sz, 900)
                    self.assertEqual([series.tx.v for series in chart.series], ["PMISH+Card", "REF"])
                    self.assertTrue(all(series.marker.symbol == "circle" for series in chart.series))
                    self.assertTrue(all(series.cat.multiLvlStrRef.f == "'Mean&STD'!$A$3:$B$4"
                                        for series in chart.series))
                    self.assertTrue(all([point.v for point in series.cat.multiLvlStrRef.multiLvlStrCache.lvl[0].pt]
                                        == ["03", "04"] for series in chart.series))
                self.assertEqual(sheet._charts[2].series[0].val.numRef.f, "'Mean&STD'!$H$3:$H$4")
            finally:
                report.close()

    def test_multiple_parameter_export_keeps_label_blocks_and_literal_source_separate(self):
        import re
        from metrology_app.matching import MatchWorkbook, ParameterMapping
        from metrology_app.excel_export import write_workbook
        from openpyxl import load_workbook
        raw = self.window.raw_model.document_frame().copy()
        ref = self.window.reference_model.document_frame().copy()
        raw["CD2"] = ["10.000", "20.000", "30.000"]
        ref["CD2"] = ["50.0000", "30.0000"]
        domain = MatchWorkbook(ref, raw, [ParameterMapping("CD", "CD", "CD"), ParameterMapping("CD2", "CD2", "CD2")],
                               workbook_type="type2", matching_keys=self.window.matching_keys,
                               grouping_state=self.window.group_controls.state)
        with tempfile.TemporaryDirectory() as folder:
            path = write_workbook(Path(folder) / "multiple.xlsx", reference=ref,
                                  stages=[(domain, domain.analyze(), raw, ())])
            report = load_workbook(path)
            try:
                helper = report["_Plot data"]
                self.assertEqual(helper.sheet_state, "hidden")
                ref_rows = list(helper.iter_rows(max_row=len(ref) + 1, max_col=len(ref.columns), values_only=True))
                self.assertEqual(ref_rows, [tuple(ref.columns), *ref.itertuples(index=False, name=None)])
                self.assertTrue(all(value is None for row in helper.iter_rows(
                    min_row=len(ref) + 2, max_col=4, values_only=True) for value in row))
                sheet = next(s for s in report if s.title.startswith("Match Original"))
                self.assertEqual(sheet.cell(1, 6).value, "CD")
                self.assertEqual(sheet.cell(1, 17).value, "CD2")
                first_source = re.search(r"!\$(\w+)\$(\d+)", sheet.cell(3, 11).value)
                second_source = re.search(r"!\$(\w+)\$(\d+)", sheet.cell(3, 22).value)
                self.assertEqual(sheet[f"{first_source[1]}{first_source[2]}"].value, "3.000")
                self.assertEqual(sheet[f"{second_source[1]}{second_source[2]}"].value, "30.000")
                for column, expected in ((12, [2.0, 1.0]), (23, [2.0, 10.0])):
                    rows = re.findall(r"'_Plot data'!\$K\$(\d+)", sheet.cell(3, column).value)
                    np.testing.assert_allclose([helper.cell(int(row), 11).value for row in rows], expected)
                self.assertEqual(sheet.cell(3, 8).value, "A")
                self.assertEqual(sheet.cell(3, 19).value, "A")
                category_refs = {series.cat.multiLvlStrRef.f
                                 for chart in sheet._charts for series in chart.series
                                 if series.cat is not None}
                self.assertEqual(category_refs, {f"'{sheet.title}'!$A$3:$D$5"})
            finally:
                report.close()

    def test_type2_without_mark2_keeps_numeric_x_for_native_wafer_charts(self):
        from openpyxl import load_workbook
        from openpyxl.chart import ScatterChart

        window = self.window
        window.group_controls.mark2_enabled.setChecked(False)
        # Give the two-point wafer more width than its point count would allocate.
        wafer_ids = {"03": "Long wafer ID " * 10}
        raw = window.raw_model.document_frame().replace({"Wafer ID": wafer_ids})
        reference = window.reference_model.document_frame().replace({"Wafer ID": wafer_ids})
        window.set_reference_frame(reference)
        window.set_raw_frame(raw)
        window.run_analysis()
        with tempfile.TemporaryDirectory() as folder:
            path = window.export_excel(Path(folder) / "wafer.xlsx")
            report = load_workbook(path)
            try:
                sheet = report["Match Wafer (WO Card)"]
                trend = sheet._charts[1]
                self.assertIsInstance(trend, ScatterChart)
                x = trend.series[0].xVal.numRef
                sheet_name, cells = x.f.split("!", 1)
                self.assertEqual(sheet_name, "'_Plot data'")
                helper = report["_Plot data"]
                x_cells = [cell for (cell,) in helper[cells.replace("$", "")]]
                self.assertTrue(all(cell.column == 3 for cell in x_cells))
                self.assertEqual([cell.value for cell in x_cells], [point.v for point in x.numCache.pt])
                self.assertTrue(all(value is None for row in helper.iter_rows(
                    min_row=len(reference) + 2, max_col=2, values_only=True) for value in row))
            finally:
                report.close()
            path = window.export_excel(Path(folder) / "wafer-images.xlsx", native=False)
            report = load_workbook(path)
            try:
                self.assertTrue(all(value is None for row in report["_Plot data"].iter_rows(
                    min_row=len(reference) + 2, max_col=4, values_only=True) for value in row))
            finally:
                report.close()


if __name__ == "__main__":
    unittest.main()
