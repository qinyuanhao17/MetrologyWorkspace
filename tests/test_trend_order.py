"""Source-order presentation through analysis, visible controls and WKB storage."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from copy import deepcopy

import pandas as pd

from metrology_app.correlation_window import CorrelationWindow
from metrology_app.match_groups import GroupPlan, participation_ids, row_ids
from metrology_app.matching_window import MatchingWindow
from tests.match_fixtures import assert_copied_workbook_raw, configure_match_fixture
from PyQt6.QtWidgets import QApplication


APP = QApplication.instance() or QApplication([])


def interleaved_sources():
    raw = pd.DataFrame({
        "Wafer ID": ["W1", "W2", "W1", "W1", "W2", "W1", "W1", "W3"],
        "Lot ID": ["L1", "L3", "L2", "L1", "L3", "L2", "L1", "L4"],
        "PAD Name": ["ARRAY", "ARRAY", "ARRAY", "CELL", "ARRAY", "ARRAY", "ARRAY", "ARRAY"],
        "Die Seq": ["4", "5", "9", "2", "1", "2", "1", "8"],
        "P": ["1.000", "2.000", "3.000", "4.000", "5.000", "6.000", "7.000", "8.000"],
    })
    reference = pd.DataFrame({"P Reference": [3., 5., 7., 9., 11., 13., 15., 17.]})
    return reference, raw


class TrendOrderTests(unittest.TestCase):
    def test_original_wafer_radius_uses_the_selected_coordinates_and_preserves_row_order_mode(self):
        _, raw = interleaved_sources()
        raw["FIELD X"] = [3, 1, 1, 4, 5, -1, 1, 1]
        raw["FIELD Y"] = [4, 0, 0, 0, 0, 0, 1, 0]
        raw["X(mm)"] = [1, 9, "missing", 1, 3, 1, 9, 1]
        raw["Y(mm)"] = [0, 0, 0, 0, 0, 0, 0, 0]

        def rows(order, basis, *, collect=False):
            plan = GroupPlan(raw, state={"trend_order": order, "radius_order": True,
                                         "radius_basis": basis})
            return [row for span in plan.trend_spans(collect_wafers=collect) for row in span["rows"]]

        self.assertEqual(rows("wafers", "field"), [6, 0, 1, 4, 2, 5, 3, 7])
        self.assertEqual(rows("wafers", "absolute"), [0, 6, 4, 1, 5, 2, 3, 7])
        self.assertEqual(rows("original", "field"), list(range(8)))
        self.assertEqual(rows("original", "field", collect=True), [0, 6, 1, 4, 2, 5, 3, 7])

    def test_radius_uses_common_units_and_updates_after_editing_coordinates(self):
        raw = pd.DataFrame({"Wafer ID": ["W1", "W1"], "X(mm)": [0, 3], "Y(µm)": [5000, 0]})
        plan = GroupPlan(raw, state={"trend_order": "wafers", "radius_order": True})
        self.assertEqual(plan.trend_spans()[0]["rows"], [1, 0])
        updated = plan.rebind_sources(raw.assign(**{"Y(µm)": [1000, 0]}), plan.reference)
        self.assertEqual(updated.trend_spans()[0]["rows"], [0, 1])

    def test_independent_correlation_applies_radius_from_local_group_settings(self):
        window = CorrelationWindow()
        # Destroy the hidden chart's Qt layout before Python collects its legend labels.
        from PyQt6.QtCore import QCoreApplication, QEvent
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(window.deleteLater)
        window.document.force_close = True
        self.addCleanup(window.close)
        ref, raw = interleaved_sources()
        raw["Absolute X"] = [3, 1, 1, 4, 5, -1, 1, 1]
        raw["Absolute Y"] = [4, 0, 0, 0, 0, 0, 1, 0]
        window.set_table(raw, "Raw")
        window.set_reference_table(ref)
        window._set_checked_values(window.parameter_list, ["P"])
        controls = window.group_controls
        controls.order.setCurrentIndex(controls.order.findData("wafers"))
        controls.radius_order.setChecked(True)
        self.assertTrue(window.display_options.apply_groups())
        page = window.sequence_page
        window.tabs.setCurrentWidget(page)
        page.selector.selectAll()
        page.draw_plot()
        self.assertTrue(page.ready, page.status.text())
        self.assertEqual([plot.listDataItems()[0].yData.tolist() for plot in page.plot_widgets],
                         [[15., 3., 5., 11., 7., 13., 9., 17.], [7., 1., 2., 5., 3., 6., 4., 8.]])

    def test_original_wafer_order_collects_lot_and_pad_in_first_source_order(self):
        _, raw = interleaved_sources()
        original = raw.copy(deep=True)
        plan = GroupPlan(raw, state={"trend_order": "wafers"})
        self.assertEqual(
            [row for span in plan.trend_spans() for row in span["rows"]],
            [0, 6, 1, 4, 2, 5, 3, 7],
        )
        self.assertFalse(plan.enabled)
        self.assertEqual(plan.included_rows, tuple(range(8)))
        pd.testing.assert_frame_equal(raw, original)

    def test_excluding_first_rows_does_not_change_original_wafer_order(self):
        _, raw = interleaved_sources()
        identifiers = participation_ids(raw, None)
        selection = {"records": [{"key": key, "id": identifier}
                                 for key, identifier in zip(row_ids(raw), identifiers)],
                     "excluded": [identifiers[0]]}
        plan = GroupPlan(raw, state={"trend_order": "wafers", "data_selection": selection})
        self.assertEqual([row for span in plan.trend_spans() for row in span["rows"]],
                         [6, 1, 4, 2, 5, 3, 7])
        self.assertEqual(plan.included_rows, (1, 2, 3, 4, 5, 6, 7))

    def test_missing_wafer_column_falls_back_to_original_rows(self):
        plan = GroupPlan(pd.DataFrame({"Lot ID": ["L2", "L1", "L2"], "P": [1, 2, 3]}),
                         state={"trend_order": "wafers"})
        self.assertEqual([row for span in plan.trend_spans() for row in span["rows"]], [0, 1, 2])


class TrendOrderWindowTests(unittest.TestCase):
    def setUp(self):
        self.window = MatchingWindow()
        self.window.document.confirm_close = lambda: True
        self.reference, self.raw = interleaved_sources()
        self.window.set_reference_frame(self.reference)
        self.window.set_raw_frame(self.raw)
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.reference = self.window.reference_model.frame().copy(deep=True)

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()

    def test_radius_order_reaches_match_bias_and_linked_trend(self):
        window = self.window
        self.raw["FIELD X"] = [3, 1, 1, 4, 5, -1, 1, 1]
        self.raw["FIELD Y"] = [4, 0, 0, 0, 0, 0, 1, 0]
        window.set_raw_frame(self.raw)
        window.run_analysis()
        bias = window.result.series("P")["Bias"]
        controls = window.group_controls
        self.assertFalse(controls.radius_order.isEnabled())
        controls.order.setCurrentIndex(controls.order.findData("wafers"))
        controls.radius_order.setChecked(True)
        controls.radius_basis.setCurrentIndex(controls.radius_basis.findData("field"))
        controls.apply_button.click()
        order = [6, 0, 1, 4, 2, 5, 3, 7]
        plots = window.plot_groups["P"]["plots"]
        self.assertEqual(plots["trend"]._match_trend_curves[1].yData.tolist(),
                         self.reference["P Reference"].astype(float).iloc[order].tolist())
        self.assertEqual(plots["bias"].listDataItems()[0].yData.tolist(), bias.iloc[order].tolist())
        child = window.open_correlation_workspace()
        child.set_reference_table(self.reference, "Manual Reference")
        page = child.sequence_page
        child.tabs.setCurrentWidget(page)
        page.selector.selectAll()
        page.draw_plot()
        self.assertTrue(page.ready, page.status.text())
        self.assertEqual([plot.listDataItems()[0].yData.tolist() for plot in page.plot_widgets],
                         [[15., 3., 5., 11., 7., 13., 9., 17.], [7., 1., 2., 5., 3., 6., 4., 8.]])
        pd.testing.assert_frame_equal(self.raw.astype(str), window.raw_model.frame())

    def test_match_trend_dual_y_axes_move_only_reference_and_survive_reopen(self):
        window = self.window
        action = window.trend_dual_y_axes_action
        self.assertIn(action, window.analysis_menu.actions())
        for grouped in (False, True):
            window.group_controls.enabled.setChecked(grouped)
            window.group_controls.apply_button.click()
            plot = window.plot_groups["P"]["plots"]["trend"]
            raw, ref = plot._match_trend_curves
            action.setChecked(True)
            right = plot.secondary_views[0]
            self.assertIs(raw.getViewBox(), plot.view_box)
            self.assertIs(ref.getViewBox(), right)
            self.assertIs(plot.getAxis("right").linkedView(), right)
            self.assertIs(right.linkedView(right.XAxis), plot.view_box)
            self.assertEqual(tuple(right.addedItems), (ref,))
            stacking = plot.scene().items()
            self.assertLess(stacking.index(ref), stacking.index(raw))
            self.assertLess(stacking.index(ref.scatter), stacking.index(raw.scatter))
            plot.card_checkbox.toggle()
            self.assertEqual(tuple(right.addedItems), (plot._match_trend_curves[1],))
            raw, ref = plot._match_trend_curves
            stacking = plot.scene().items()
            self.assertLess(stacking.index(ref), stacking.index(raw))
            action.setChecked(False)
            self.assertEqual(right.addedItems, [])
            self.assertFalse(plot.getAxis("right").style["showValues"])
            self.assertIs(plot._match_trend_curves[1].getViewBox(), plot.view_box)
        action.setChecked(True)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "dual-axis.mwkb"
            window.save_workbook(path)
            action.setChecked(False)
            window.load_workbook(path)
        self.assertTrue(action.isChecked())
        plot = window.plot_groups["P"]["plots"]["trend"]
        self.assertIs(plot._match_trend_curves[1].getViewBox(), plot.secondary_views[0])

    def test_grouped_radius_preserves_group_and_wafer_order_in_the_drawn_trend(self):
        window = self.window
        raw = self.raw.assign(**{"FIELD X": [1, 2, 4, 3, 6, 8, 7, 9], "FIELD Y": 0})
        window.set_raw_frame(raw)
        controls = window.group_controls
        controls.restore({"enabled": True, "group_order": ["All:1", "All:0"]},
                         pd.DataFrame({"TestFlag": [1, 0, 1, 0, 0, 1, 1, 0]}))
        window.run_analysis()
        previous = window.result.group_plan.trend_spans()
        self.assertTrue(controls.radius_order.isEnabled())
        self.assertEqual(controls.order.currentText(), "Group → Wafer → Die Seq")
        controls.radius_order.setChecked(True)
        controls.radius_basis.setCurrentIndex(controls.radius_basis.findData("field"))
        controls.apply_button.click()
        self.assertEqual(controls.order.currentText(), "Group → Wafer → Radius")
        spans = window.result.group_plan.trend_spans()
        self.assertEqual([(span["group"], span["label"], set(span["rows"])) for span in spans],
                         [(span["group"], span["label"], set(span["rows"])) for span in previous])
        expected = {frozenset({0, 6}): [0, 6], frozenset({2, 5}): [2, 5], frozenset({1, 4}): [1, 4]}
        rows = [row for span in previous for row in expected.get(frozenset(span["rows"]), span["rows"])]
        plots = window.plot_groups["P"]["plots"]
        self.assertEqual(plots["trend"]._match_trend_curves[1].yData.tolist(),
                         self.reference["P Reference"].astype(float).iloc[rows].tolist())
        self.assertEqual(plots["bias"].listDataItems()[0].yData.tolist(),
                         window.result.series("P")["Bias"].iloc[rows].tolist())
        controls.order.setCurrentIndex(controls.order.findData("original"))
        self.assertFalse(controls.radius_order.isEnabled())
        controls.apply_button.click()
        self.assertEqual([row for span in window.result.group_plan.trend_spans() for row in span["rows"]],
                         list(range(len(raw))))

    def test_grouped_controls_offer_only_group_and_original_order(self):
        controls = self.window.group_controls
        order = controls.order
        self.assertEqual([order.itemText(i) for i in range(order.count())],
                         ["Original row order", "Original Wafer order"])
        order.setCurrentIndex(order.findData("wafers"))
        controls.enabled.setChecked(True)
        self.assertEqual([order.itemText(i) for i in range(order.count())],
                         ["Group → Wafer → Die Seq", "Original row order"])
        self.assertEqual(order.currentData(), "groups")
        controls.mark_enabled.setChecked(True)
        controls.enabled.setChecked(False)
        self.assertEqual([order.itemData(i) for i in range(order.count())], ["groups", "original"])
        controls.mark_enabled.setChecked(False)
        self.assertEqual([order.itemData(i) for i in range(order.count())], ["original", "wafers"])
        self.assertEqual(order.currentData(), "original")
        order.setCurrentIndex(order.findData("wafers"))
        controls.apply_button.click()
        self.assertEqual(self.window.current_workbook().grouping_state["applied"]["trend_order"], "wafers")

    def test_ungrouped_trend_and_bias_collect_identities_without_changing_sources(self):
        window = self.window
        before = window.result.series("P")
        card = window.result.card("P")
        controls = window.group_controls
        controls.order.setCurrentIndex(controls.order.findData("wafers"))
        controls.apply_button.click()
        trend = window.plot_groups["P"]["plots"]["trend"]
        reference = next(curve for curve in trend.listDataItems() if curve.name() != "PMISH")
        self.assertEqual(reference.yData.tolist(), [3., 15., 5., 11., 7., 13., 9., 17.])
        self.assertEqual([(start, end) for start, end, _ in trend._wafer_axis.spans],
                         [(.5, 2.5), (2.5, 4.5), (4.5, 6.5), (6.5, 7.5), (7.5, 8.5)])
        bias = window.plot_groups["P"]["plots"]["bias"].listDataItems()[0]
        self.assertEqual(bias.yData.tolist(), before["Bias"].iloc[[0, 6, 1, 4, 2, 5, 3, 7]].tolist())
        self.assertEqual(window.result.card("P"), card)
        pd.testing.assert_frame_equal(window.result.series("P"), before)
        pd.testing.assert_frame_equal(window.raw_model.frame(), self.raw)
        pd.testing.assert_frame_equal(window.reference_model.frame(), self.reference)
        controls.order.setCurrentIndex(controls.order.findData("original"))
        controls.apply_button.click()
        trend = window.plot_groups["P"]["plots"]["trend"]
        self.assertEqual(next(curve for curve in trend.listDataItems() if curve.name() != "PMISH").yData.tolist(),
                         [3., 5., 7., 9., 11., 13., 15., 17.])

    def test_linked_trend_preserves_original_rows_inside_each_wafer_identity(self):
        controls = self.window.group_controls
        controls.order.setCurrentIndex(controls.order.findData("wafers"))
        controls.apply_button.click()
        child = self.window.open_correlation_workspace()
        child.set_reference_table(self.reference, "Manual Reference")
        page = child.sequence_page
        child.tabs.setCurrentWidget(page)
        child.resize(1600, 850)
        child.show()
        page.selector.selectAll()
        page.draw_plot()
        APP.processEvents()
        self.assertTrue(page.ready, page.status.text())
        self.assertEqual([plot.listDataItems()[0].yData.tolist() for plot in page.plot_widgets],
                         [[3., 15., 5., 11., 7., 13., 9., 17.], [1., 7., 2., 5., 3., 6., 4., 8.]])
        for plot in page.plot_widgets:
            self.assertEqual([(start, end) for start, end, _ in plot._wafer_axis.spans],
                             [(-.5, 1.5), (1.5, 3.5), (3.5, 5.5), (5.5, 6.5), (6.5, 7.5)])
            self.assertEqual([label for _, _, label in plot._wafer_axis.spans],
                             [label for _, _, label in self.window.plot_groups["P"]["plots"]["trend"]._wafer_axis.spans])
        assert_copied_workbook_raw(child.raw_model.frame(), self.raw)

    def test_reordering_redraws_nonconstant_bias_and_bias_percent(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"P Reference": [3., 5., 8., 9., 12., 13., 14., 17.]}))
        window.percent_bias.setChecked(True)
        window.run_analysis()
        before = window.result.series("P")
        window.group_controls.order.setCurrentIndex(window.group_controls.order.findData("wafers"))
        window.group_controls.apply_button.click()
        for plot_name, column in (("bias", "Bias"), ("bias-percent", "Bias %")):
            curve = window.plot_groups["P"]["plots"][plot_name].listDataItems()[0]
            self.assertEqual(curve.yData.tolist(), before[column].iloc[[0, 6, 1, 4, 2, 5, 3, 7]].tolist())
        window.group_controls.order.setCurrentIndex(window.group_controls.order.findData("original"))
        window.group_controls.apply_button.click()
        for plot_name, column in (("bias", "Bias"), ("bias-percent", "Bias %")):
            curve = window.plot_groups["P"]["plots"][plot_name].listDataItems()[0]
            self.assertEqual(curve.yData.tolist(), before[column].tolist())

    def test_group_scopes_migrate_legacy_wafer_order_to_group_order(self):
        controls = self.window.group_controls
        controls.restore({"enabled": True, "mark_enabled": False, "trend_order": "wafers",
                          "head_names": {"0": "Head A", "1": "Head B"},
                          "show_wafer_groups": ["All:0", "All:1"]},
                         pd.DataFrame({"TestFlag": [0, 1, 0, 1, 1, 0, 0, 1]}))
        self.window.run_analysis()
        self.assertEqual(self.window.result.group_plan.group_keys, ("All:0", "All:1"))
        self.assertEqual(controls.state['trend_order'], 'groups')
        for key, values in (("All:0", [15., 3., 13., 7.]), ("All:1", [11., 5., 9., 17.])):
            block = self.window.group_plot_page.plot_groups[(key, "P")]
            trend = block["plots"]["trend"]
            curve = next(curve for curve in trend.listDataItems() if curve.name() != "PMISH")
            self.assertEqual(curve.yData.tolist(), values)
            self.assertTrue(trend._group_axis.isVisible())
            self.assertEqual({text for _, _, text in trend._group_tick_data[1]},
                             {"Head A" if key == "All:0" else "Head B"})
        pd.testing.assert_frame_equal(self.window.raw_model.frame(), self.raw)

    def test_selected_child_keeps_full_source_first_appearance_after_exclusion(self):
        controls = self.window.group_controls
        state = deepcopy(controls.state)
        state.pop("applied", None)
        state["trend_order"] = "wafers"
        state["data_selection"]["excluded"] = [state["data_selection"]["records"][0]["id"]]
        controls.restore(state)
        self.window.run_analysis()
        child = self.window.open_correlation_workspace()
        child.set_reference_table(self.reference, "Manual Reference")
        child.tabs.setCurrentWidget(child.sequence_page)
        child.sequence_page.selector.selectAll()
        child.sequence_page.draw_plot()
        APP.processEvents()
        self.assertEqual([plot.listDataItems()[0].yData.tolist() for plot in child.sequence_page.plot_widgets],
                         [[15., 5., 11., 7., 13., 9., 17.], [7., 2., 5., 3., 6., 4., 8.]])
        assert_copied_workbook_raw(child.raw_model.frame(), self.raw)

    def test_wkb_round_trip_retains_wafer_order_and_linked_plot_choices(self):
        controls = self.window.group_controls
        controls.order.setCurrentIndex(controls.order.findData("wafers"))
        controls.apply_button.click()
        child = self.window.open_correlation_workspace()
        child.set_reference_table(self.reference, "Manual Reference")
        child.tabs.setCurrentWidget(child.sequence_page)
        child.sequence_page.selector.selectAll()
        child.sequence_page.draw_plot()
        APP.processEvents()
        expected = [[3., 15., 5., 11., 7., 13., 9., 17.], [1., 7., 2., 5., 3., 6., 4., 8.]]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "wafer-order.mwkb"
            for _ in range(2):
                self.window.save_workbook(path)
                self.window.load_workbook(path)
                self.assertEqual(self.window.group_controls.order.currentData(), "wafers")
                page = self.window.open_correlation_workspace().sequence_page
                self.assertTrue(page.ready, page.status.text())
                self.assertTrue(page.selector.selected_cells())
                self.assertEqual([plot.listDataItems()[0].yData.tolist() for plot in page.plot_widgets], expected)
                pd.testing.assert_frame_equal(self.window.raw_model.frame(), self.raw)

    def test_linked_original_row_order_does_not_collect_interleaved_identities(self):
        controls = self.window.group_controls
        controls.order.setCurrentIndex(controls.order.findData("original"))
        controls.apply_button.click()
        child = self.window.open_correlation_workspace()
        child.set_reference_table(self.reference, "Manual Reference")
        child.tabs.setCurrentWidget(child.sequence_page)
        child.sequence_page.selector.selectAll()
        child.sequence_page.draw_plot()
        APP.processEvents()
        self.assertEqual([plot.listDataItems()[0].yData.tolist() for plot in child.sequence_page.plot_widgets],
                         [[3., 5., 7., 9., 11., 13., 15., 17.], [1., 2., 3., 4., 5., 6., 7., 8.]])
