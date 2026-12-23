"""Selection history and portable point selection never edit checks or samples."""
import json
import unittest
from dataclasses import replace

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from metrology_app.sme_spectra import LoadResult
from metrology_app.spectra_map import SpectraMapWindow
from metrology_app.spectra_viewer import SpectraViewerWindow
from tests.test_spectra_viewer import APP, make_spectrum


class DieMapSelectionTests(unittest.TestCase):
    def viewer(self, sources=None):
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.deleteLater)
        self.addCleanup(viewer.close)
        if sources is None:
            sources = tuple(make_spectrum(i) for i in (1, 2, 3))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        mapping = viewer.open_wafer_map()
        QTest.qWait(40)
        return viewer, mapping, sources

    def test_ctrl_box_adds_dies_and_wheel_keeps_the_full_wafer_in_view(self):
        sources = tuple(replace(make_spectrum(die), x_mm=x) for die, x in enumerate((-20., 0., 20.), 1))
        viewer, mapping, _ = self.viewer(sources)
        plot = next(iter(mapping.wafer_plots.values())).plot
        view = plot.getViewBox()

        def box(source, modifier):
            start, end = [plot.mapFromScene(view.mapViewToScene(QPointF(source.x_mm + offset, offset)))
                          for offset in (-5, 5)]
            QTest.mousePress(plot.viewport(), Qt.MouseButton.LeftButton, modifier, pos=start)
            QTest.mouseMove(plot.viewport(), end, delay=15)
            QTest.mouseRelease(plot.viewport(), Qt.MouseButton.LeftButton, modifier, pos=end)
            APP.processEvents()

        box(sources[0], Qt.KeyboardModifier.NoModifier)
        self.assertEqual(viewer._selected_keys, {sources[0].key})
        original_range = view.viewRange()
        box(sources[1], Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(viewer._selected_keys, {sources[0].key, sources[1].key})
        self.assertEqual(view.viewRange(), original_range)

        center = plot.mapFromScene(view.mapViewToScene(QPointF(0, 0)))
        for modifier in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier):
            wheel = QWheelEvent(QPointF(center), QPointF(plot.viewport().mapToGlobal(center)),
                                QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton, modifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            APP.sendEvent(plot.viewport(), wheel)
            self.assertEqual(view.viewRange(), original_range)

    def test_buttons_and_shortcuts_undo_redo_point_selection_without_document_edits(self):
        viewer, mapping, sources = self.viewer()
        checked, edits = set(viewer._checked_keys), viewer.edit_history.count()
        first, second = sources[0].key, sources[1].key
        mapping._points_selected({first}, Qt.KeyboardModifier.NoModifier)
        mapping._points_selected({second}, Qt.KeyboardModifier.ControlModifier)
        mapping.undo_selection_button.click()
        self.assertEqual(viewer._selected_keys, {first})
        mapping.redo_selection_button.click()
        self.assertEqual(viewer._selected_keys, {first, second})
        mapping.activateWindow()
        plot = next(iter(mapping.wafer_plots.values())).plot
        plot.setFocus()
        QTest.qWait(10)
        QTest.keyClick(plot, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(viewer._selected_keys, {first})
        QTest.keyClick(plot, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(viewer._selected_keys, {first, second})
        mapping._points_selected(set(), Qt.KeyboardModifier.NoModifier)
        mapping.undo_selection_button.click()
        self.assertEqual(viewer._selected_keys, {first, second})
        self.assertEqual(viewer._checked_keys, checked)
        self.assertEqual(viewer.edit_history.count(), edits)
        viewer.set_test_flags({first: 1})
        for _ in range(mapping.selection_history.count() + 1):
            mapping.undo_selection_shortcut_action.trigger()
        self.assertFalse(viewer._selected_keys)
        self.assertEqual(viewer.test_flags, {first: 1})
        mapping.redo_selection_shortcut_action.trigger()
        self.assertEqual(viewer._selected_keys, {first})
        self.assertEqual(viewer.test_flags, {first: 1})

    def test_analysis_die_maps_are_linked_to_only_their_owning_plots_in_red(self):
        import pandas as pd
        from metrology_app.appearance import SELECTION_HIGHLIGHT_COLOR
        from metrology_app.correlation_window import CorrelationWindow
        from metrology_app.window import MainWindow
        from tests.test_wafer_static import finish_graphics

        frame = pd.DataFrame({"Wafer ID": ["W1"] * 4, "Die Seq": [1, 2, 3, 4],
                              "Relative Column": [-1, 1, -1, 1], "Relative Row": [-2, -2, 2, 2],
                              "X(mm)": [-30, 30, -30, 30], "Y(mm)": [-30, -30, 30, 30],
                              "CD": [1., 2., 4., 3.]})
        correlation, wafer = CorrelationWindow(), MainWindow()
        for owner in (correlation, wafer):
            owner.document.force_close = True
            self.addCleanup(owner.deleteLater)
            self.addCleanup(owner.close)
            owner.set_table(frame, "Raw Data")
            owner._set_checked_values(owner.parameter_list, ["CD"])
            owner.update_plan()
            self.assertIs(owner.tabs.cornerWidget(), owner.die_map_button)
            owner.die_map_button.click()
            mapping = owner._analysis_die_map
            mapping.point_label_combo.setCurrentText("Field XY")
            QTest.qWait(30)
            tile = next(iter(mapping.wafer_plots.values()))
            self.assertTrue(mapping.label_font_spin.isVisible())
            mapping.label_font_spin.setValue(8)
            self.assertEqual(next(iter(mapping.wafer_plots.values())).labels[0].textItem.font().pointSize(), 8)
            self.assertEqual(tile.labels[0].toPlainText(), "(-1, -2)")

        trend = correlation.sequence_page
        trend.selector.selectAll()
        trend.draw_plot()
        self.assertTrue(trend.ready, trend.status.text())
        chart = trend.plot_widgets[0]
        map_window = correlation._analysis_die_map
        map_window._points_selected({"source-row:1"}, Qt.KeyboardModifier.NoModifier)
        self.assertEqual(correlation._chart_edits.preview_rows, {1})
        self.assertEqual(len(chart.point_selection.preview.data), 1)
        self.assertEqual(chart.point_selection.preview.opts["pen"].color().name().lower(),
                         SELECTION_HIGHLIGHT_COLOR.lower())
        self.assertFalse(wafer._analysis_die_map._selected_keys)

        page = wafer.plot_page
        page.selector.selectAll()
        page.draw_maps()
        finish_graphics(page)
        wafer._chart_edits.highlight((), rows={2})
        self.assertEqual(wafer._analysis_die_map._selected_keys, {"source-row:2"})
        self.assertEqual(map_window._selected_keys, {"source-row:1"})
        wafer._analysis_die_map._points_selected({"source-row:3"}, Qt.KeyboardModifier.NoModifier)
        self.assertEqual(wafer._chart_edits.preview_rows, {3})
        self.assertTrue(page.scroll.chart_preview_is_selection)
        self.assertTrue(wafer.radius_page.scroll.chart_preview_is_selection)

        correlation.set_sources(pd.DataFrame({"CD": [1., 2., 4., 3.]}), frame, ())
        map_window.refresh_source()
        correlation._chart_edits.highlight((), rows={0})
        self.assertEqual(map_window._selected_keys, {"source-row:4"})
        self.assertEqual(map_window.point_count, 4)

    def test_analysis_die_maps_reopen_with_a_selected_plot_point(self):
        import time
        import pandas as pd
        from metrology_app.correlation_window import CorrelationWindow
        from metrology_app.window import MainWindow
        from tests.test_wafer_static import finish_graphics

        frame = pd.DataFrame({"Wafer ID": ["W1"] * 4, "Die Seq": [1, 2, 3, 4],
                              "X(mm)": [-30, 30, -30, 30], "Y(mm)": [-30, -30, 30, 30],
                              "CD": [1., 2., 4., 3.]})
        for Window in (CorrelationWindow, MainWindow):
            window = Window()
            with self.subTest(window=window.workspace_type):
                self.addCleanup(window.deleteLater)
                window.set_table(frame, "Raw Data")
                window._set_checked_values(window.parameter_list, ["CD"])
                window.update_plan()
                window.show()
                if isinstance(window, CorrelationWindow):
                    page = window.sequence_page
                    window.tabs.setCurrentWidget(page)
                    page.selector.selectAll()
                    page.draw_plot()
                    deadline = time.monotonic() + 5
                    while not page.plot_widgets and time.monotonic() < deadline:
                        QTest.qWait(10)
                    plot = page.plot_widgets[0]
                    APP.processEvents()
                    curve = plot.listDataItems()[0]
                    viewport = plot.viewport()
                    positions = [
                        plot.mapFromScene(plot.getViewBox().mapViewToScene(QPointF(curve.xData[i], curve.yData[i])))
                        for i in (1, 2)
                    ]
                else:
                    page = window.plot_page
                    window.tabs.setCurrentWidget(page)
                    page.selector.selectAll()
                    page.draw_maps()
                    finish_graphics(page)
                    panel = page.map_grid.panels[0]
                    viewport = page.scroll.viewport()
                    positions = [page.scroll.mapFromScene(panel.mapToScene(QPointF(*panel._pixel_positions[i])))
                                 for i in (1, 2)]
                QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=positions[0])
                self.assertEqual(window._chart_edits.preview_rows, {1})
                first = window.open_analysis_die_map()
                self.assertTrue(first.isVisible())
                self.assertEqual(first._selected_keys, {"source-row:1"})
                first.close()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=positions[1])
                self.assertEqual(window._chart_edits.preview_rows, {2})
                reopened = window.open_analysis_die_map()
                self.assertTrue(reopened.isVisible())
                self.assertEqual(reopened._selected_keys, {"source-row:2"})

    def test_analysis_die_map_button_opens_the_page_containing_the_selection(self):
        import time
        import pandas as pd
        from metrology_app.correlation_window import CorrelationWindow
        from metrology_app.window import MainWindow

        frame = pd.DataFrame({"Wafer ID": [f"W{i:02}" for i in range(15)], "Die Seq": 1,
                              "X(mm)": 10., "Y(mm)": 20., "CD": 2.})
        for Window in (CorrelationWindow, MainWindow):
            with self.subTest(window=Window.__name__):
                owner = Window()
                owner.document.force_close = True
                self.addCleanup(owner.deleteLater)
                self.addCleanup(owner.close)
                owner.set_table(frame, "Raw Data")
                owner.show()
                owner._chart_edits.highlight((), rows={14})
                owner.die_map_button.click()
                mapping = owner._analysis_die_map
                self.assertTrue(mapping.isVisible())
                self.assertEqual(mapping.page_index, 1)
                wafer = ("W14", "", "")
                deadline = time.monotonic() + 5
                while wafer not in mapping.wafer_plots and time.monotonic() < deadline:
                    QTest.qWait(10)
                self.assertEqual(mapping.wafer_plots[wafer]._selected_keys, {"source-row:14"})

    def test_opening_and_raising_spectra_die_map_reveals_the_selected_wafer(self):
        sources = tuple(make_spectrum(1, wafer=f"W{index:02}") for index in range(15))
        viewer, mapping, _ = self.viewer(sources)
        self.assertEqual(mapping.page_index, 0)

        viewer.select_spectrum_keys({sources[-1].key})
        self.assertIs(viewer.open_wafer_map(), mapping)
        self.assertEqual(mapping.page_index, 1)
        QTest.qWait(100)
        self.assertEqual(mapping.wafer_plots[("W14", "L1", "P1")]._selected_keys, {sources[-1].key})

        mapping.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        reopened = viewer.open_wafer_map()
        self.assertEqual(reopened.page_index, 1)

    def test_analysis_die_maps_display_applied_groups_in_wafer_titles_and_on_points(self):
        import time
        import pandas as pd
        from metrology_app.correlation_window import CorrelationWindow
        from metrology_app.window import MainWindow

        frame = pd.DataFrame({"Wafer ID": ["W1", "W1"], "Die Seq": [1, 2],
                              "X(mm)": [-10, 10], "Y(mm)": [0, 0], "CD": [1., 2.]})
        for Window in (CorrelationWindow, MainWindow):
            owner = Window()
            owner.document.force_close = True
            self.addCleanup(owner.deleteLater)
            self.addCleanup(owner.close)
            owner.set_table(frame, "Raw Data")
            owner.display_options.controls.restore(
                {"enabled": True, "head_names": {"0": "Tool A", "1": "Tool B"}},
                pd.DataFrame({"TestFlag": [0, 1]}),
            )
            self.assertTrue(owner.display_options.apply_groups())
            owner.resize(1300, 800)
            owner.show()
            APP.processEvents()
            self.assertGreaterEqual(owner.tabs.tabBar().tabRect(0).height(), 44)
            mapping = owner.open_analysis_die_map()
            deadline = time.monotonic() + 5
            while not mapping.wafer_plots and time.monotonic() < deadline:
                QTest.qWait(10)
            plot = next(iter(mapping.wafer_plots.values()))
            self.assertEqual(plot.title_label.text(), "Tool A / Tool B · W1")
            self.assertEqual([spot.data()["groups"] for spot in plot.scatter.points()], [["Tool A"], ["Tool B"]])
            owner.display_options.enabled.setChecked(False)
            self.assertEqual(plot.title_label.text(), "W1")

    def test_read_only_outlier_map_copies_identity_selection_to_all_sme_members(self):
        from metrology_app.bias_die_map import DieMapPoint
        viewer, target, sources = self.viewer()
        duplicate = replace(sources[1], key='second-channel-same-die')
        viewer.apply_load_result(LoadResult((*sources, duplicate), ()), replace=True)
        viewer.check_all_spectra()
        origin = SpectraMapWindow(read_only=True)
        self.addCleanup(origin.close)
        points = tuple(DieMapPoint(f'row-{i}', s.identity, s.x_mm, s.y_mm)
                       for i, s in enumerate(sources))
        origin.set_data(points, checked_keys={'row-1', 'row-2'})
        origin.update_participation({'row-0', 'row-1'})
        QTest.qWait(40)
        origin.select_out_of_range_button.click()
        self.assertEqual(origin._selected_keys, {'row-1'})
        origin.copy_select_button.click()
        payload = APP.clipboard().text()
        self.assertNotIn('row-1', payload)
        self.assertNotIn('checked', payload)
        target.paste_select_button.click()
        self.assertEqual(viewer._selected_keys, {sources[1].key, duplicate.key})
        before = set(viewer._checked_keys)
        target.undo_selection_button.click()
        self.assertFalse(viewer._selected_keys)
        self.assertEqual(viewer._checked_keys, before)

    def test_invalid_or_unmatched_paste_does_not_clear_selection_and_empty_script_can_clear(self):
        viewer, mapping, sources = self.viewer()
        first = sources[0].key
        mapping._points_selected({first}, Qt.KeyboardModifier.NoModifier)
        mapping.copy_select_button.click()
        saved = APP.clipboard().text()
        for text in ('not JSON', saved.replace('W1', 'UNKNOWN_WAFER')):
            APP.clipboard().setText(text)
            mapping.paste_select_button.click()
            self.assertEqual(viewer._selected_keys, {first})
        mapping._points_selected(set(), Qt.KeyboardModifier.NoModifier)
        mapping.copy_select_button.click()
        empty = APP.clipboard().text()
        self.assertEqual(json.loads(empty)['records'], [])
        mapping._points_selected({first}, Qt.KeyboardModifier.NoModifier)
        APP.clipboard().setText(empty)
        mapping.paste_select_button.click()
        self.assertFalse(viewer._selected_keys)

    def test_history_survives_pagination_but_new_source_data_resets_it(self):
        _, mapping, sources = self.viewer()
        mapping._points_selected({sources[0].key}, Qt.KeyboardModifier.NoModifier)
        mapping._change_page_size(1)
        self.assertTrue(mapping.undo_selection_button.isEnabled())
        mapping.set_data((make_spectrum(5),), checked_keys=set())
        self.assertFalse(mapping.undo_selection_button.isEnabled())
        self.assertFalse(mapping.redo_selection_button.isEnabled())
