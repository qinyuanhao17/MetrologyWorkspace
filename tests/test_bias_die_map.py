"""Out-of-range maps retain analysis row identities and measured millimetres."""
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import json

import pandas as pd
import pyqtgraph as pg
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDoubleSpinBox

from metrology_app.appearance import SELECTION_LINKED_COLOR
from metrology_app.bias_die_map import die_map_points, out_of_range_rows
from metrology_app.matching_window import MatchingWindow
from metrology_app.sme_spectra import LoadResult
from metrology_app.spectra_viewer import SpectraViewerWindow
from tests.match_fixtures import configure_match_fixture
from tests.test_spectra_viewer import APP, make_spectrum


class BiasDieMapTests(unittest.TestCase):
    def test_workbook_die_map_shortcuts_use_live_participation_and_test_flags(self):
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        owner.result_mode.setCurrentText("Final")
        owner.set_reference_frame(pd.DataFrame({"CD Reference": [0, 1, 2, 3]}))
        owner.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["W1"] * 4, "Die Seq": [1, 2, 3, 4],
            "X(mm)": [0, 20, 40, 60], "Y(mm)": [0, 10, 20, 30],
            "CD": [0, 1.1, 4.5, 3.2],
        }))
        configure_match_fixture(owner)
        owner.run_analysis()
        mapping = owner.show_bias_die_map(0)
        QTest.qWait(30)
        self.assertTrue(mapping.label_font_spin.isVisible())
        mapping.label_font_spin.setValue(8)
        self.assertEqual(next(iter(mapping.wafer_plots.values())).labels[0].textItem.font().pointSize(), 8)
        mapping.point_label_combo.setCurrentText("Absolute XY (mm)")
        self.assertEqual(next(iter(mapping.wafer_plots.values())).labels[1].toPlainText(), "(20.0, 10.0)")
        plot = next(iter(mapping.wafer_plots.values())).plot
        mapping._points_selected({"source-row:1"}, Qt.KeyboardModifier.NoModifier)
        QTest.keyClick(plot, Qt.Key.Key_1)
        QTest.keyClick(plot, Qt.Key.Key_Return)
        self.assertEqual(owner.group_controls.flags_frame()["TestFlag"].iloc[1], 1)
        self.assertEqual(owner.result.group_plan.flags[1], "1")
        self.assertFalse(owner.group_controls.pending)
        self.assertEqual(mapping._test_flags["source-row:1"], 1)
        QTest.keyClick(plot, Qt.Key.Key_U)
        self.assertNotIn(1, owner.result.source_rows)
        self.assertNotIn("source-row:1", mapping._participating_keys)
        self.assertIn("source-row:2", mapping._checked_keys)

    def test_chart_and_workbook_die_map_share_red_die_selection(self):
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 4,
            "Lot ID": ["L1"] * 4,
            "PAD Name": ["P1"] * 4,
            "Seq": [1, 2, 3, 4],
            "XY (mm)": ['X0 Y0', 'X20 Y10', 'X40 Y20', 'X60 Y30'],
            "CD": [0, 1.1, 4.5, 3.2],
        })
        owner.set_reference_frame(pd.DataFrame({"CD Reference": [0, 1, 2, 3]}))
        owner.result_mode.setCurrentText("Final")
        owner.set_raw_frame(raw)
        configure_match_fixture(owner)
        owner.run_analysis()
        owner.resize(1500, 950)
        owner.show()
        APP.processEvents()

        map_window = owner.show_bias_die_map(0)
        QTest.qWait(80)
        map_plot = next(iter(map_window.wafer_plots.values()))
        chart = owner.plot_groups["CD"]["plots"]["match"]
        curve = chart.listDataItems()[0]
        point = curve.scatter.points()[1]
        source_row = int(curve.scatter._selection_rows[1])
        position = chart.mapFromScene(curve.scatter.mapToScene(point.pos()))
        QTest.mouseClick(chart.viewport(), Qt.MouseButton.LeftButton, pos=position)
        APP.processEvents()

        self.assertEqual(owner._chart_edits.preview_rows, {source_row})
        self.assertEqual(map_window._selected_keys, {f"source-row:{source_row}"})
        self.assertEqual(len(map_plot.selection.data), 1)
        self.assertFalse(any(
            len(item.data) for item in map_plot.plot.getViewBox().addedItems
            if isinstance(item, pg.ScatterPlotItem)
            and pg.mkPen(item.opts["pen"]).color().name().lower() == SELECTION_LINKED_COLOR.lower()
        ))

        die = next(p for p in map_plot.scatter.points() if "source-row:2" in p.data()["keys"])
        position = map_plot.plot.mapFromScene(map_plot.scatter.mapToScene(die.pos()))
        QTest.mouseClick(map_plot.plot.viewport(), Qt.MouseButton.LeftButton, pos=position)
        APP.processEvents()
        self.assertEqual(map_window._selected_keys, {"source-row:2"})
        self.assertEqual(owner._chart_edits.preview_rows, {2})

    def test_bias_die_map_opens_on_selected_wafer_outside_the_first_page(self):
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        owner.result_mode.setCurrentText("Final")
        owner.set_reference_frame(pd.DataFrame({"CD Reference": range(15)}))
        owner.set_raw_frame(pd.DataFrame({"Wafer ID": [f"W{i:02}" for i in range(15)], "Die Seq": 1,
                                          "X(mm)": 10., "Y(mm)": 20., "CD": [*range(1, 15), 14]}))
        configure_match_fixture(owner)
        owner.run_analysis()
        mapping = owner.show_bias_die_map(0)
        self.assertEqual(mapping.point_count, 15)
        owner._chart_edits.highlight((), rows={14})
        mapping = owner.show_bias_die_map(0)
        self.assertNotIn("source-row:14", mapping._checked_keys)
        self.assertEqual(mapping.page_index, 1)
        QTest.qWait(100)
        self.assertEqual(mapping.wafer_plots[("W14", "", "")]._selected_keys, {"source-row:14"})

    def test_closed_deferred_spectra_supply_metadata_coordinates_without_opening_viewer(self):
        from metrology_app.workspace_store import WorkspaceSnapshot, save_workspace, load_workspace
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        raw = pd.DataFrame({'Wafer ID':['W1']*3, 'Lot ID':['L1']*3, 'PAD Name':['P1']*3,
                            'Die Seq':[1,2,3], 'CD':[0,1.1,3.5]})
        ref = pd.DataFrame({'CD Reference':[0,1,2]})
        owner.set_reference_frame(ref)
        owner.result_mode.setCurrentText('Final')
        owner.set_raw_frame(raw)
        configure_match_fixture(owner)
        metadata = [json.dumps({'identity':{'wafer':'W1','lot':'L1','pad':'P1','die_seq':die},
                                'x_mm':die*10, 'y_mm':die*-5}) for die in (1,2,3)]
        frame = pd.DataFrame({'source':['a','b','c'], 'metadata':metadata,
                              'samples':['This is not a decodable sample payload']*3})
        with TemporaryDirectory() as directory:
            path = save_workspace(Path(directory)/'cached.mwkb', WorkspaceSnapshot('match_workbook',
                {'raw':raw,'reference':ref,'spectra.preview.spectra':frame}, {'match':{}}))
            draft = load_workspace(path, defer_spectra=True)
            owner._workspace_frames['spectra.preview.spectra'] = draft.frames['spectra.preview.spectra']
            owner.run_analysis()
            window = owner.show_bias_die_map(0)
            self.assertIsNotNone(window)
            QTest.qWait(80)
            self.assertEqual(window.point_count, 3)
            self.assertEqual(owner._spectra_windows, {})
            points = next(iter(window.wafer_plots.values())).scatter.points()
            self.assertEqual(sorted((point.pos().x(),point.pos().y()) for point in points),
                             [(10,-5),(20,-10),(30,-15)])

    def test_data_selection_excluded_gray_outlier_red_normal_blue_and_incremental_refresh(self):
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        owner.set_reference_frame(pd.DataFrame({'CD Reference':[0,1,2,3,4]}))
        owner.result_mode.setCurrentText('Final')
        owner.set_raw_frame(pd.DataFrame({'Wafer ID':['W1']*5, 'Lot ID':['L1']*5, 'PAD Name':['P1']*5,
            'Die Seq':[1,2,3,4,5], 'X(mm)':[0,20,40,60,80], 'Y(mm)':[0,10,20,30,40],
            'CD':[0,1.1,4.5,3.2,6.5]}))
        configure_match_fixture(owner)
        owner.run_analysis()
        window = owner.show_bias_die_map(0)
        QTest.qWait(80)
        plot = next(iter(window.wafer_plots.values()))
        plot.grab()
        ranges = plot.plot.getViewBox().viewRange()
        scatter = plot.scatter
        errors = []
        def exclude():
            dialog = APP.activeModalWidget()
            try:
                dialog.model.checked.discard(dialog.model.ids[2])
                dialog.hide_excluded.setChecked(True)
                dialog.accept()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, exclude)
        owner.select_analysis_data()
        self.assertEqual(errors, [])
        QTest.qWait(30)
        self.assertNotIn(2, owner.result.source_rows)
        self.assertEqual(window.point_count, 5)
        self.assertIs(next(iter(window.wafer_plots.values())), plot)
        self.assertIs(plot.scatter, scatter)
        self.assertEqual(plot.plot.getViewBox().viewRange(), ranges)
        colors = {key:point.brush().color().name() for point in plot.scatter.points()
                  for key in point.data()['keys']}
        self.assertEqual(colors, {'source-row:0':'#3e8bd8', 'source-row:1':'#3e8bd8',
                                  'source-row:2':'#d6d9de', 'source-row:3':'#3e8bd8', 'source-row:4':'#dc2626'})
        self.assertIn('Gray: excluded', window.statusBar().currentMessage())

    def test_tree_headers_sort_numeric_fields_and_double_click_restores_default(self):
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.close)
        sources = (replace(make_spectrum(2), identity=replace(make_spectrum(2).identity, field_x=1)),
                   replace(make_spectrum(10), identity=replace(make_spectrum(10).identity, field_x=-2)))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.set_spectrum_checks({sources[0].key: True})
        viewer.unfold_tree()
        QTest.qWait(50)
        viewer.select_spectrum_keys({sources[1].key})
        viewer.plot_panels["S"].plot.setXRange(230, 350, padding=0)
        limits = viewer.plot_panels["S"].plot.getViewBox().viewRange()[0]
        group = viewer.tree.topLevelItem(0).child(0).child(0)
        viewer.tree.header().sectionClicked.emit(6)
        APP.processEvents()
        self.assertEqual([group.child(i).text(5) for i in range(2)], ["10", "2"])
        viewer.tree.header().sectionClicked.emit(6)
        APP.processEvents()
        self.assertEqual([group.child(i).text(5) for i in range(2)], ["2", "10"])
        viewer.tree.header().sectionDoubleClicked.emit(1)
        APP.processEvents()
        group = viewer.tree.topLevelItem(0).child(0).child(0)
        self.assertEqual([group.child(i).text(5) for i in range(2)], ["2", "10"])
        self.assertEqual(viewer.checked_spectra(), (sources[0],))
        self.assertEqual(viewer._selected_keys, {sources[1].key})
        self.assertFalse(viewer.tree.header().isSortIndicatorShown())
        self.assertEqual(viewer.plot_panels["S"].plot.getViewBox().viewRange()[0], limits)
        viewer.apply_load_result(LoadResult((make_spectrum(1, wafer="W1", lot="Z"),
                                             make_spectrum(1, wafer="W2", lot="A")), ()), replace=True)
        viewer.tree.header().sectionClicked.emit(2)
        APP.processEvents()
        self.assertEqual([viewer.tree.topLevelItem(i).text(0) for i in range(2)], ["W2", "W1"])
        self.assertEqual(viewer.tree.topLevelItem(0).child(0).child(0).childCount(), 0)

    def test_mapping_button_uses_strict_absolute_bias_and_reuses_the_map_on_limit_changes(self):
        owner = MatchingWindow()
        owner.document.force_close = True
        self.addCleanup(owner.close)
        owner.set_reference_frame(pd.DataFrame({"CD Reference": [0, 1, 2, 3]}))
        owner.result_mode.setCurrentText("Final")
        owner.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 4, "Lot ID": ["L1"] * 4,
            "PAD Name": ["P1"] * 4, "Die Seq": [1, 2, 3, 4], "FIELD X": [0, 1, 0, 1],
            "FIELD Y": [0, 0, 1, 1], "X (mm)": [0, 20, 0, 20], "Y (mm)": [0, 0, 30, 30],
            "CD": [0, 1.5, 3, "NaN"]}))
        configure_match_fixture(owner)
        button = owner.mapping_table.cellWidget(0, 12)
        self.assertEqual(button.text(), "Show Die Map")
        self.assertFalse(button.isEnabled())
        owner.run_analysis()
        self.assertTrue(button.isEnabled())
        self.assertEqual(out_of_range_rows(owner.result, "CD"), {2})
        button.click()
        window = owner._bias_die_maps["CD"]
        QTest.qWait(80)
        self.assertEqual(window._checked_keys, {"source-row:2"})
        self.assertEqual(window.point_count, 4)
        plot = next(iter(window.wafer_plots.values()))
        self.assertIn("1 out of range", plot.summary_label.text())
        outlier = next(point for point in plot.scatter.points() if 'source-row:2' in point.data()['keys'])
        self.assertEqual(outlier.brush().color().name(),'#dc2626')
        self.assertIn('Red: out of range',window.statusBar().currentMessage())
        self.assertGreaterEqual(owner.mapping_table.rowHeight(0),44)
        self.assertEqual((plot.pad_layout.width_mm, plot.pad_layout.height_mm), (20, 30))
        owner.mapping_table.cellWidget(0, 10).findChild(QDoubleSpinBox).setValue(.6)
        QTest.qWait(20)
        self.assertIs(next(iter(window.wafer_plots.values())), plot)
        self.assertEqual(window._checked_keys, {"source-row:2"})
        owner.mapping_table.cellWidget(0, 10).findChild(QDoubleSpinBox).setValue(1)
        self.assertEqual(window.point_count, 4)
        self.assertFalse(window._checked_keys)
        self.assertIn("0 out-of-range rows", window.statusBar().currentMessage())

    def test_coordinate_join_uses_identity_not_filename_and_rejects_missing_or_ambiguous_xy(self):
        raw = pd.DataFrame({"Wafer ID": ["W1"], "Lot ID": ["L1"], "PAD Name": ["P1"], "Die Seq": ["2.0"]})
        metadata = {"path": "unrelated-name.sme", "identity": {"wafer": "W1", "lot": "L1", "pad": "P1", "die_seq": 2},
                    "x_mm": 24.17, "y_mm": -28.53}
        metadata["identity"].update(field_x=-2, field_y=0)
        points, issues = die_map_points(raw, [0], [metadata])
        self.assertFalse(issues)
        self.assertEqual((points[0].identity.field_x, points[0].identity.field_y), (-2, 0))
        conflict = {**metadata, "identity": {**metadata["identity"], "field_x": 3}}
        ambiguous, _ = die_map_points(raw, [0], [metadata, conflict])
        self.assertIsNone(ambiguous[0].identity.field_x)
        self.assertEqual((points[0].x_mm, points[0].y_mm), (24.17, -28.53))
        self.assertTrue(die_map_points(raw, [0])[1])
        self.assertTrue(die_map_points(raw, [0], [metadata, {**metadata, "x_mm": 50}])[1])
