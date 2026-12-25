"""User-visible Card Matching workflow tests."""

import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PyQt6.QtCore import QCoreApplication, QEvent, QItemSelection, QItemSelectionModel, QPoint, QPointF, Qt, QTimer
from PyQt6.QtGui import QContextMenuEvent, QFontMetrics, QImage, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSplitter, QTabBar, QTableView, QTabWidget, QToolButton,
)

from metrology_app.correlation_window import CorrelationWindow
from metrology_app.matching import MatchWorkbook
from metrology_app.matching_window import DataFrameModel, MatchingWindow
from metrology_app.module_registry import create_default_registry
from metrology_app.sheet import SheetModel, SheetView
from tests.match_fixtures import configure_match_fixture


APP = QApplication.instance() or QApplication([])


class MatchingWindowTests(unittest.TestCase):
    def test_draw_correlation_from_two_nonadjacent_raw_columns(self):
        self.window.set_raw_frame(pd.DataFrame({
            "CD": [1, 2, 3, 4], "Wafer ID": ["W1"] * 4, "Depth": [3, "", 7, 9],
        }))
        self.window.show()
        APP.processEvents()
        view = self.window.raw_view
        header = view.horizontalHeader()
        points = [QPoint(header.sectionViewportPosition(column) + header.sectionSize(column) // 2,
                         header.height() // 2) for column in (0, 2)]
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=points[0])
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.ControlModifier, points[1])

        def choose_draw(menu, _position):
            return next(action for action in menu.actions() if action.text() == "Draw Correlation")

        with patch.object(QMenu, "exec", choose_draw):
            APP.sendEvent(header.viewport(), QContextMenuEvent(
                QContextMenuEvent.Reason.Mouse, points[1], header.viewport().mapToGlobal(points[1])))

        dialogs = [dialog for dialog in self.window.findChildren(QDialog)
                   if dialog.isVisible() and dialog.windowTitle() == "Correlation · CD vs Depth"]
        self.assertEqual(len(dialogs), 1)
        plot = dialogs[0].findChild(pg.PlotWidget).getPlotItem()
        self.assertEqual(plot.getAxis("bottom").labelText, "CD")
        self.assertEqual(plot.getAxis("left").labelText, "Depth")
        scatter = next(item for item in plot.items if isinstance(item, pg.ScatterPlotItem))
        x, y = scatter.getData()
        np.testing.assert_array_equal(x, [1, 3, 4])
        np.testing.assert_array_equal(y, [3, 7, 9])
        self.assertFalse(view.cut())
        self.assertEqual(view.model().document_frame().iloc[0, 1], "W1")
        dialogs[0].close()

    def test_draw_correlation_from_reference_cell_range(self):
        self.window.set_reference_frame(pd.DataFrame({
            "CD": [10, 20, 30, 40, 50], "Depth": [99, 41, 61, 81, 800],
        }))
        self.window.show()
        APP.processEvents()
        view = self.window.reference_view
        model = view.model()
        selection = view.selectionModel()
        block = QItemSelection(model.index(2, 0), model.index(4, 1))
        selection.select(block, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        point = view.visualRect(model.index(2, 0)).center()

        def choose_draw(menu, _position):
            return next(action for action in menu.actions() if action.text() == "Draw Correlation")

        with patch.object(QMenu, "exec", choose_draw):
            APP.sendEvent(view.viewport(), QContextMenuEvent(
                QContextMenuEvent.Reason.Mouse, point, view.viewport().mapToGlobal(point)))

        dialogs = [dialog for dialog in self.window.findChildren(QDialog)
                   if dialog.isVisible() and dialog.windowTitle() == "Correlation · CD vs Depth"]
        self.assertEqual(len(dialogs), 1)
        plot = dialogs[0].findChild(pg.PlotWidget).getPlotItem()
        scatter = next(item for item in plot.items if isinstance(item, pg.ScatterPlotItem))
        x, y = scatter.getData()
        np.testing.assert_array_equal(x, [20, 30, 40])
        np.testing.assert_array_equal(y, [41, 61, 81])
        self.assertTrue(any("R² = 1" in label.text() for label in dialogs[0].findChildren(QLabel)))
        dialogs[0].close()

    def test_mark_only_groups_ignore_stored_heads_and_restore_them_when_reenabled(self):
        """Disabling Head groups hides Heads, not their source TestFlags or Marks."""
        from metrology_app.match_groups import row_ids

        window = self.window
        raw = pd.DataFrame({"Wafer ID": [f"W{i // 3}" for i in range(12)],
                            "Die Seq": [1, 2, 3] * 4, "CD": [1., 2., 3.] * 4})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 4}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        controls = window.group_controls
        controls.restore({"enabled": True, "mark_enabled": True,
                          "head_names": {"0": "Head A", "1": "Head B"},
                          "mark_names": {"Old": "Previous", "New": "Current"},
                          "new_rows": row_ids(raw)[6:]},
                         pd.DataFrame({"TestFlag": ([0] * 3 + [1] * 3) * 2}))
        window.run_analysis()
        saved_flags = controls.flags_frame().copy()
        saved_marks = controls.state["mark_rows"].copy()
        window.resize(1720, 900)
        window.show()
        controls.enabled.setChecked(False)
        controls.apply_button.click()
        APP.processEvents()

        self.assertEqual(window.result.group_plan.group_keys, ("Old:", "New:"))
        self.assertEqual([controls.order_model.data(controls.order_model.index(row, 1))
                          for row in range(1, 13)], [""] * 12)
        self.assertEqual([controls.order_model.data(controls.order_model.index(row, 3))
                          for row in range(1, 13)], ["Previous"] * 6 + ["Current"] * 6)
        window.results_tabs.setCurrentWidget(window.group_plot_page)
        APP.processEvents()
        self.assertEqual(set(window.group_plot_page.plot_groups), {("Old:", "CD"), ("New:", "CD")})
        self.assertGreaterEqual(window.results_tabs.indexOf(window.group_plot_page), 0)
        self.assertTrue(window.group_plot_page.use_group_card.isEnabled())
        for name in ("trend", "bias"):
            plot = window.plot_groups["CD"]["plots"][name]
            self.assertEqual(plot.getAxis("bottom").labelText, "Die Seq")
            self.assertEqual([label for _, label in plot._group_axis._tickLevels[0]],
                             ["Previous", "Current"])
        pd.testing.assert_frame_equal(controls.flags_frame(), saved_flags)
        self.assertEqual(controls.state["mark_rows"], saved_marks)

        child = window.open_correlation_workspace()
        try:
            child.tabs.setCurrentIndex(3)
            child.resize(1180, 760)
            child.show()
            APP.processEvents()
            page = child.sequence_page
            page.selector.selectAll()
            page.draw_plot()
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            for plot in page.plot_widgets:
                self.assertEqual(plot.getAxis("bottom").labelText, "Die Seq")
                self.assertEqual([label for _, label in plot._wafer_axis._tickLevels[0]],
                                 ["Previous", "Current"])
        finally:
            child.document.confirm_close = lambda: True
            child.close()
            child.deleteLater()
            APP.processEvents()

        controls.enabled.setChecked(True)
        controls.apply_button.click()
        APP.processEvents()
        self.assertEqual(window.result.group_plan.group_keys, ("Old:0", "Old:1", "New:0", "New:1"))
        self.assertEqual([controls.order_model.data(controls.order_model.index(row, 1))
                          for row in range(1, 13)], (["Head A"] * 3 + ["Head B"] * 3) * 2)
        self.assertEqual(window.plot_groups["CD"]["wafer_model"].frame["Group"].tolist(),
                         ["Previous Head A", "Previous Head B", "Current Head A", "Current Head B"])

        controls.mark_enabled.setChecked(False)
        controls.apply_button.click()
        APP.processEvents()
        self.assertEqual(window.result.group_plan.group_keys, ("All:0", "All:1"))
        controls.enabled.setChecked(False)
        controls.apply_button.click()
        APP.processEvents()
        self.assertEqual(window.results_tabs.indexOf(window.group_plot_page), -1)
        self.assertEqual(window.plot_groups["CD"]["wafer_model"].frame["Group"].tolist(), ["Not grouped"] * 4)
        self.assertEqual([controls.order_model.data(controls.order_model.index(row, 3))
                          for row in range(1, 13)], [""] * 12)
        pd.testing.assert_frame_equal(controls.flags_frame(), saved_flags)
        self.assertEqual(controls.state["mark_rows"], saved_marks)

    def test_all_parameter_wafer_axes_hide_metadata_when_narrow_and_restore_it(self):
        from PyQt6.QtGui import QPainter, QPicture

        window = self.window
        count = 60
        window.set_reference_frame(pd.DataFrame({"Depth Reference": list(range(10, 10 + count))}))
        window.set_raw_frame(pd.DataFrame({
            "Wafer ID": [f"W{i // 3:02}" for i in range(count)],
            "Lot ID": ["LOT-2026-VERY-LONG-IDENTITY"] * count,
            "PAD Name": ["PAD-2026-VERY-LONG-IDENTITY"] * count,
            "Die Seq": [1, 4, 8] * 20, "Depth": list(range(1, count + 1)),
        }))
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.group_controls.enabled.setChecked(False)
        window.run_analysis()
        window.resize(1180, 760)
        window.show()
        APP.processEvents()
        for name in ("trend", "bias", "bias-percent"):
            plot = window.plot_groups["Depth"]["plots"][name]
            self.assertEqual(plot.getAxis("bottom").labelText, "Die Seq")
            axis = plot._wafer_axis
            for limits in ((.5, count + .5), (.5, 3.5), (.5, count + .5)):
                # Typed captions are wider; give each of the three plots room
                # for the full metadata, while keeping the dense view narrow.
                window.resize(2200 if limits[1] == 3.5 else 1180, 760)
                plot.setXRange(*limits, padding=0)
                APP.processEvents()
                text = "\n".join(label for _, label in axis._tickLevels[0])
                self.assertTrue(text)
                self.assertNotIn("Lot:", text)
                if limits[1] == 3.5:
                    self.assertIn("LOT: LOT-2026-VERY-LONG-IDENTITY", text)
                    self.assertIn("PAD: PAD-2026-VERY-LONG-IDENTITY", text)
                else:
                    self.assertNotIn("LOT:", text)
                    self.assertNotIn("PAD:", text)
                    self.assertNotIn("LOT-", text)
                    self.assertNotIn("PAD-", text)
                picture = QPicture()
                painter = QPainter(picture)
                try:
                    labels = axis.generateDrawSpecs(painter)[2]
                finally:
                    painter.end()
                self.assertTrue(labels)
                for first, second in zip(labels, labels[1:]):
                    self.assertFalse(first[0].intersects(second[0]))
                bottoms = [widget.mapFromScene(widget.getViewBox().sceneBoundingRect().bottomRight()).y()
                           for widget in window.plot_groups["Depth"]["plots"].values()]
                self.assertLessEqual(max(bottoms) - min(bottoms), 1)

    def test_mark_only_keeps_blank_source_rows_aligned_when_editing_raw_data(self):
        """Clearing one raw row must not shift the retained Mark/TestFlag rows."""
        from metrology_app.match_groups import row_ids

        window = self.window
        raw = pd.DataFrame({"Wafer ID": [f"W{i // 3}" for i in range(12)],
                            "Die Seq": [1, 2, 3] * 4, "CD": [1., 2., 3.] * 4})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 4}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        controls = window.group_controls
        controls.restore({"enabled": False, "mark_enabled": True,
                          "new_rows": row_ids(raw)[6:]},
                         pd.DataFrame({"TestFlag": ([0] * 3 + [1] * 3) * 2}))
        window.run_analysis()
        saved_flags = controls.flags_frame().copy()
        window.raw_model.edit({(2, column): "" for column in range(3)})
        APP.processEvents()
        self.assertEqual(len(window.raw_frame), 12)
        self.assertEqual(window.raw_frame.iloc[1].tolist(), ["", "", ""])
        pd.testing.assert_frame_equal(controls.flags_frame(), saved_flags)
        self.assertEqual(window.result.group_plan.rows("New:"), tuple(range(6, 12)))
        self.assertEqual(window.result.card("CD").valid_pairs, 11)

    def test_cancel_before_first_apply_restores_loaded_flags_and_discards_script_edits(self):
        window = self.window
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W2"], "TestFlag": ["7", "-1"],
                                           "Die Seq": [1, 1], "CD": [1., 2.]}))
        dialog = window.open_group_settings()
        controls = window.group_controls
        controls.set_test_flags([0, 1], "0")
        dialog.script_panel.editor.insertPlainText("draft")
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        self.assertFalse(controls.pending)
        self.assertEqual(controls.flags_frame().TestFlag.tolist(), ["7", "-1"])
        window.open_group_settings()
        self.assertEqual(dialog.script_panel.editor.toPlainText(), controls.group_script())

    def test_chart_flags_apply_immediately_and_survive_group_cancel(self):
        from PyQt6.QtWidgets import QDialogButtonBox

        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 9.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 4, "Die Seq": [1, 2, 3, 4],
                                           "CD": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        controls = window.group_controls
        controls.enabled.setChecked(True)
        window.run_analysis()
        window._chart_edits.set_flag({1, 3}, "1")
        self.assertEqual(window.result.group_plan.flags, ("0", "1", "0", "1"))
        self.assertFalse(controls.pending)
        dialog = window.open_group_settings()
        controls.enabled.setChecked(False)
        controls.set_test_flags([0], "7")
        window._chart_edits.set_flag({1}, "0")
        self.assertEqual(window.result.group_plan.flags, ("0", "0", "0", "1"))
        self.assertTrue(window.result.group_plan.enabled)
        self.assertEqual(controls.flags_frame().TestFlag.tolist(), ["7", "0", "0", "1"])
        self.assertTrue(dialog.isVisible())
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
        self.assertFalse(controls.pending)
        self.assertTrue(controls.enabled.isChecked())
        self.assertEqual(controls.flags_frame().TestFlag.tolist(), ["0", "0", "0", "1"])

    def test_order_table_shares_test_flags_from_group_settings_and_plots(self):
        window = self.window
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W2", "W2"], "CD": [1., 2., 3.]}))
        dialog = window.open_group_settings()
        table = dialog.table
        model = table.model()
        self.assertEqual(window.inputs_splitter.count(), 3)
        self.assertTrue(dialog.isAncestorOf(table))
        self.assertEqual(model.headers, ("Wafer ID", "Lot ID", "PAD Name", "Die Seq",
                                         "TestFlag", "Head", "Mark", "Group"))
        self.assertEqual(dialog.set_flags_button.text(), "Set Test Flag…")
        self.assertIsNone(dialog.set_flags_button.menu())
        self.assertEqual([model.index(row, 4).data() for row in range(model.rowCount())],
                         ["0", "0", "0"])
        window.group_controls.change("sort", [{"table": "raw", "column": "Wafer ID", "descending": True}])
        self.assertEqual([model.index(row, 0).data() for row in range(3)], ["W1", "W2", "W2"])
        window._set_chart_flags({1}, "7")
        self.assertEqual(model.index(1, 4).data(), "7")
        def choose_flag():
            from metrology_app.spectra_info_ui import TestFlagDialog
            choice = APP.activeModalWidget()
            self.assertIsInstance(choice, TestFlagDialog)
            self.assertEqual(choice.flag_values(), [0, 1, -1, 7])
            choice.add_flag()
            choice.accept()
        QTimer.singleShot(0, choose_flag)
        dialog.set_flags_button.click()
        self.assertTrue(model.setData(model.index(0, 4), "2"))
        self.assertTrue(model.setData(model.index(0, 4), "1"))
        self.assertEqual([model.index(row, 4).data() for row in range(3)], ["1", "7", "0"])
        table.setCurrentIndex(model.index(0, 4))
        table.selectionModel().select(model.index(1, 4), QItemSelectionModel.SelectionFlag.Select)
        APP.clipboard().setText("7\n-1")
        QTest.keyClick(table, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(window.group_controls.flags_frame()["TestFlag"].tolist(), ["7", "-1", "0"])

    def test_group_details_identity_filters_keep_source_rows_and_can_be_cleared(self):
        window = self.window
        window.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["W1", "W1", "W2", "W2"],
            "Lot ID": ["L1", "L2", "L1", "L2"],
            "PAD Name": ["P1", "P1", "P2", "P2"],
            "Die Seq": [1, 10, 2, 11],
            "CD": [1., 2., 3., 4.],
        }))
        dialog = window.open_group_settings()
        table = dialog.table
        model = dialog.table.model()
        self.assertEqual(model.distinct_values(3), ("1", "2", "10", "11"))
        model.set_column_filter(0, {"W2"})
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual([model.index(row, 0).data() for row in range(2)], ["W2", "W2"])
        dialog.table.selectColumn(4)
        QTest.keyClick(dialog.table, Qt.Key.Key_1)
        self.assertEqual(window.group_controls.flags_frame()["TestFlag"].tolist(),
                         ["0", "0", "1", "1"])
        model.set_column_filter(1, {"L2"})
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model.source_row(0), 3)
        self.assertEqual(model.index(0, 3).data(), "11")
        dialog.table.selectColumn(4)
        QTest.keyClick(dialog.table, Qt.Key.Key_0)
        self.assertEqual(window.group_controls.flags_frame()["TestFlag"].tolist(),
                         ["0", "0", "1", "0"])
        with patch.object(QMessageBox, "warning") as warning:
            QTest.keyClick(dialog.table, Qt.Key.Key_5)
        warning.assert_called_once()
        self.assertEqual(window.group_controls.flags_frame()["TestFlag"].tolist(),
                         ["0", "0", "1", "0"])
        dialog.header_filters.position_buttons()
        self.assertTrue(dialog.header_filters.buttons[0].isVisible())
        model.clear_filters()
        self.assertEqual(model.rowCount(), 4)
        self.assertIsNone(model.filter_for(0))
        table.selectColumn(0)
        APP.clipboard().clear()
        QTest.keyClick(table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(APP.clipboard().text().splitlines(),
                         ["Wafer ID", "W1", "W1", "W2", "W2"])

    def test_enter_in_testflag_editor_does_not_open_head_names(self):
        window = self.window
        window.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["W1"] * 2, "Lot ID": ["L1"] * 2,
            "PAD Name": ["P1"] * 2, "Die Seq": [1, 2], "CD": [1., 2.],
        }))
        dialog = window.open_group_settings()
        dialog.show()
        APP.processEvents()
        table = dialog.table
        index = table.model().index(0, 4)
        table.setCurrentIndex(index)
        table.openPersistentEditor(index)
        APP.processEvents()
        editor = table.findChild(QLineEdit)
        self.assertIsNotNone(editor)
        opened = []
        def close_modal():
            modal = APP.activeModalWidget()
            if modal is not None:
                opened.append(modal.windowTitle())
                modal.reject()
        QTimer.singleShot(100, close_modal)
        QTest.keyClick(editor, Qt.Key.Key_Return)
        QTest.qWait(120)
        self.assertEqual(opened, [])

    def test_ctrl_wheel_links_input_tables_and_open_group_settings(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"Reference": range(60)}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 60, "CD": range(60)}))
        window.resize(1200, 800)
        window.show()
        window.open_group_settings()
        APP.processEvents()
        views = (window.reference_view, window.raw_view, window.order_view)
        bars = [view.verticalScrollBar() for view in views]
        viewport = views[0].viewport()
        position = viewport.rect().center()

        def wheel(modifiers):
            APP.sendEvent(viewport, QWheelEvent(QPointF(position), QPointF(viewport.mapToGlobal(position)),
                QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton, modifiers,
                Qt.ScrollPhase.NoScrollPhase, False))

        self.assertTrue(all(bar.maximum() > 0 for bar in bars))
        wheel(Qt.KeyboardModifier.NoModifier)
        self.assertGreater(bars[0].value(), 0)
        self.assertEqual([bar.value() for bar in bars[1:]], [0, 0])
        wheel(Qt.KeyboardModifier.ControlModifier)
        fraction = bars[0].value() / bars[0].maximum()
        self.assertGreater(fraction, 0)
        self.assertEqual([bar.value() for bar in bars[1:]], [round(fraction * bar.maximum()) for bar in bars[1:]])

    def test_ctrl_wheel_keeps_unequal_tables_on_the_same_row(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"Reference": range(30)}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W"] * 240, "CD": range(240)}))
        window.resize(1200, 800)
        window.show()
        APP.processEvents()
        left, right = window.reference_view, window.raw_view
        short, long = left.verticalScrollBar(), right.verticalScrollBar()
        self.assertLess(short.maximum(), long.maximum())

        def wheel(view, delta):
            viewport = view.viewport()
            point = viewport.rect().center()
            APP.sendEvent(viewport, QWheelEvent(QPointF(point), QPointF(viewport.mapToGlobal(point)),
                QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                Qt.ScrollPhase.NoScrollPhase, False))

        wheel(right, -120)
        self.assertGreater(short.value(), 0)
        self.assertEqual(short.value(), long.value())
        wheel(left, -120)
        self.assertEqual(short.value(), long.value())
        short.setValue(short.maximum())
        long.setValue(short.maximum())
        wheel(left, -120)
        self.assertGreater(long.value(), short.maximum())
        previous = long.value()
        wheel(left, 120)
        self.assertLess(long.value(), previous)
        self.assertEqual(short.value(), min(short.maximum(), long.value()))

    def test_linked_correlation_trend_names_each_group_once_without_wafer_metadata(self):
        window = self.window
        count = 120
        window.set_reference_frame(pd.DataFrame({"Depth Reference": list(range(10, 10 + count))}))
        window.set_raw_frame(pd.DataFrame({
            "Wafer ID": [f"W{i // 6:02}" for i in range(count)],
            "Lot ID": ["LOT-ONE"] * count, "PAD Name": ["ARRAY"] * count,
            "Die Seq": [1, 4, 8, 12, 16, 20] * 20,
            "Depth": list(range(1, count + 1)),
        }))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False,
                                       "head_names": {"0": "Optical A", "1": "Optical B"}},
                                      pd.DataFrame({"TestFlag": [0] * 60 + [1] * 60}))
        window.run_analysis()
        window.resize(1720, 900)
        window.show()
        APP.processEvents()
        for name in ("trend", "bias"):
            plot = window.plot_groups["Depth"]["plots"][name]
            self.assertEqual([label for _, label in plot._group_axis._tickLevels[0]],
                             ["Optical A", "Optical B"])
        child = window.open_correlation_workspace()
        try:
            page = child.sequence_page
            child.tabs.setCurrentIndex(3)
            child.resize(1180, 760)
            child.show()
            APP.processEvents()
            page.selector.selectAll()
            page.draw_plot()
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            for widget in page.plot_widgets:
                for limits, expected in (((-.5, 119.5), ["Optical A", "Optical B"]),
                                         ((-.5, 29.5), ["Optical A"])):
                    widget.setXRange(*limits, padding=0)
                    APP.processEvents()
                    self.assertEqual([label for _, label in widget._wafer_axis._tickLevels[0]], expected)
                    self.assertEqual(widget.getAxis("bottom").labelText, "Die Seq")
            page.ensure_export_figure()
            page.figure.canvas.draw()
            for ax in page.figure.axes:
                self.assertEqual([text.get_text() for text in ax._wafer_group_labels],
                                 ["Optical A", "Optical B"])
        finally:
            child.document.confirm_close = lambda: True
            child.close()
            child.deleteLater()
            APP.processEvents()

    def test_group_plot_page_never_floats_over_the_menu_bar(self):
        window = self.window
        window.resize(1200, 800)
        window.show()
        APP.processEvents()
        self.assertEqual(window.results_tabs.indexOf(window.group_plot_page), -1)
        self.assertFalse(window.group_plot_page.isVisible())
        window.set_reference_frame(self.reference())
        window.set_raw_frame(self.raw())
        window.group_controls.restore({"enabled": False}, pd.DataFrame({"TestFlag": [0, 0, 0]}))
        APP.processEvents()
        self.assertEqual(window.results_tabs.indexOf(window.group_plot_page), -1)
        self.assertFalse(window.group_plot_page.isVisible())
        window.group_controls.enabled.setChecked(True)
        APP.processEvents()
        self.assertGreaterEqual(window.results_tabs.indexOf(window.group_plot_page), 0)
        window.results_tabs.setCurrentWidget(window.group_plot_page)
        APP.processEvents()
        self.assertTrue(window.group_plot_page.isVisible())

    def test_group_plots_nests_groups_in_draggable_parameter_sections_without_redraw(self):
        from PyQt6.QtCore import QMimeData
        from PyQt6.QtGui import QDragEnterEvent, QDropEvent
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.],
                                                "Thickness Reference": [10., 20., 30.] * 2}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                         "CD": [1., 2., 3.] * 2, "Thickness": [5., 10., 15.] * 2}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 3 + [1] * 3}))
        window.run_analysis()
        page = window.group_plot_page
        window.results_tabs.setCurrentWidget(page)
        window.resize(1720, 1000)
        window.show()
        APP.processEvents()
        self.assertEqual(page.plots.count(), 2)
        self.assertEqual(set(page.parameter_sections), {"CD", "Thickness"})
        blocks = dict(page.plot_groups)
        curves = {key: block["plots"]["trend"].listDataItems()[0] for key, block in blocks.items()}
        for (key, parameter), block in blocks.items():
            self.assertTrue(page.parameter_sections[parameter].isAncestorOf(block["card"]))
        target = page.parameter_sections["CD"]
        self.assertTrue(target.acceptDrops())
        handle = target.findChild(QLabel, "parameterDragHandle")
        self.assertEqual(handle.text(), "⋮⋮  CD")
        mime = QMimeData()
        mime.setData("application/x-metrology-match-parameter", b"Thickness")
        entered = QDragEnterEvent(QPoint(20, 4), Qt.DropAction.MoveAction, mime,
                                 Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        APP.sendEvent(target, entered)
        self.assertTrue(entered.isAccepted())
        dropped = QDropEvent(QPointF(20, 4), Qt.DropAction.MoveAction, mime,
                             Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        APP.sendEvent(target, dropped)
        self.assertEqual(window.parameter_order(), ("Thickness", "CD"))
        self.assertIs(page.plots.itemAt(0).widget(), page.parameter_sections["Thickness"])
        for key, block in blocks.items():
            self.assertIs(page.plot_groups[key], block)
            self.assertIs(block["plots"]["trend"].listDataItems()[0], curves[key])
        page.move_parameter(blocks[("All:1", "CD")]["storage_key"], blocks[("All:0", "Thickness")]["storage_key"])
        self.assertTrue(page.parameter_sections["CD"].isAncestorOf(blocks[("All:1", "CD")]["card"]))
        # Dropping an outer parameter onto any inner Group card still moves the whole section.
        inner = blocks[("All:0", "Thickness")]["card"]
        mime.setData("application/x-metrology-match-parameter", b"CD")
        entered = QDragEnterEvent(QPoint(20, 4), Qt.DropAction.MoveAction, mime,
                                 Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        APP.sendEvent(inner, entered)
        dropped = QDropEvent(QPointF(20, 4), Qt.DropAction.MoveAction, mime,
                             Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        APP.sendEvent(inner, dropped)
        self.assertEqual(window.parameter_order(), ("CD", "Thickness"))
        window.restore_workspace(window.workspace_snapshot())
        self.assertIs(page.plots.itemAt(0).widget(), page.parameter_sections["CD"])

    def test_single_wafer_parameter_sections_can_be_dragged_with_their_selected_plots(self):
        from PyQt6.QtCore import QMimeData
        from PyQt6.QtGui import QDragEnterEvent, QDropEvent
        window = self.window
        window.set_reference_frame(self.reference())
        window.set_raw_frame(self.raw().assign(**{"Wafer ID": ["W1"] * 3}))
        configure_match_fixture(window)
        window.run_analysis()
        window.results_tabs.setCurrentIndex(1)
        window.resize(1900, 1000)
        window.show()
        APP.processEvents()
        block = window.plot_groups["SPA"]
        model = block["wafer_model"]
        model.setData(model.index(0, model.frame.columns.get_loc("Draw")), Qt.CheckState.Checked,
                      Qt.ItemDataRole.CheckStateRole)
        section = window.plot_groups["CD_Bot"]["wafer_card"]
        self.assertTrue(section.acceptDrops())
        self.assertIsNotNone(section.findChild(QLabel, "parameterDragHandle"))
        detail = next(iter(block["wafer_details"].values()))
        mime = QMimeData()
        mime.setData("application/x-metrology-match-parameter", b"SPA")
        entered = QDragEnterEvent(QPoint(20, 4), Qt.DropAction.MoveAction, mime,
                                 Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        APP.sendEvent(section, entered)
        self.assertTrue(entered.isAccepted())
        dropped = QDropEvent(QPointF(20, 4), Qt.DropAction.MoveAction, mime,
                             Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        APP.sendEvent(section, dropped)
        self.assertTrue(dropped.isAccepted())
        self.assertEqual(window.parameter_order(), ("SPA", "CD_Bot"))
        self.assertIs(window.wafer_groups_layout.itemAt(0).widget(), block["wafer_card"])
        self.assertTrue(block["wafer_card"].isAncestorOf(detail["card"]))
        self.assertIs(window.plot_groups["SPA"], block)
        self.assertTrue(model.frame["Draw"].iloc[0])

    def test_analysis_menu_edits_metric_highlighting_without_recalculating_or_changing_draw(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"Slope Reference": [2., 4., 6., 8.],
                                                "RSQ Reference": [2., 1., 2., 5.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 4, "Die Seq": [1, 2, 3, 4],
                                         "Slope": [1., 2., 3., 4.], "RSQ": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        window.run_analysis()
        result = window.result
        blocks = dict(window.plot_groups)
        model = blocks["Slope"]["wafer_model"]
        model.setData(model.index(0, model.frame.columns.get_loc("Draw")), Qt.CheckState.Checked,
                      Qt.ItemDataRole.CheckStateRole)
        before = window.workspace_snapshot().frames
        action = next((a for a in window.analysis_menu.actions() if a.text() == "Metric highlighting…"), None)
        self.assertIsNotNone(action)
        errors = []
        def edit(accepted):
            dialog = APP.activeModalWidget()
            try:
                low = dialog.findChild(QDoubleSpinBox, "slopeHighlightMinimum")
                high = dialog.findChild(QDoubleSpinBox, "slopeHighlightMaximum")
                rsq = dialog.findChild(QDoubleSpinBox, "rsqHighlightMinimum")
                self.assertEqual((low.value(), high.value(), rsq.value()), (.9, 1.1, .9))
                high.setValue(2.)
                rsq.setValue(.5)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == ("Apply" if accepted else "Cancel")).click()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, lambda: edit(False))
        action.trigger()
        self.assertEqual(errors, [])
        self.assertNotEqual(window.mapping_table.item(0, 4).background().style(), Qt.BrushStyle.NoBrush)
        QTimer.singleShot(0, lambda: edit(True))
        action.trigger()
        self.assertEqual(errors, [])
        self.assertIs(window.result, result)
        for row in range(2):
            for column in (4, 6):
                self.assertEqual(window.mapping_table.item(row, column).background().style(), Qt.BrushStyle.NoBrush)
        self.assertIsNone(model.data(model.index(0, model.frame.columns.get_loc("Slope")), Qt.ItemDataRole.BackgroundRole))
        self.assertTrue(model.frame["Draw"].iloc[0])
        for parameter, block in blocks.items():
            self.assertIs(window.plot_groups[parameter], block)
            for column in ("Slope", "R²"):
                summary_column = window.summary_model.frame.columns.get_loc(column)
                self.assertIsNone(window.summary_model.data(window.summary_model.index(
                    list(blocks).index(parameter), summary_column), Qt.ItemDataRole.BackgroundRole))
        for name, frame in before.items():
            pd.testing.assert_frame_equal(frame, window.workspace_snapshot().frames[name])
        snapshot = window.workspace_snapshot()
        window.restore_workspace(snapshot)
        self.assertEqual(window.metric_highlighting, {"slope_min": .9, "slope_max": 2., "rsq_min": .5})
        self.assertEqual(window.mapping_table.item(0, 4).background().style(), Qt.BrushStyle.NoBrush)
        restored_model = window.plot_groups["Slope"]["wafer_model"]
        self.assertIsNone(restored_model.data(restored_model.index(0, restored_model.frame.columns.get_loc("Slope")),
                                             Qt.ItemDataRole.BackgroundRole))
        del snapshot.states["match_ui"]["metric_highlighting"]
        window.restore_workspace(snapshot)
        self.assertNotEqual(window.mapping_table.item(0, 4).background().style(), Qt.BrushStyle.NoBrush)

    def test_metric_highlighting_dialog_rejects_reversed_slope_range_and_cancel_preserves_settings(self):
        window = self.window
        errors = []
        def edit():
            dialog = APP.activeModalWidget()
            try:
                low = dialog.findChild(QDoubleSpinBox, "slopeHighlightMinimum")
                high = dialog.findChild(QDoubleSpinBox, "slopeHighlightMaximum")
                rsq = dialog.findChild(QDoubleSpinBox, "rsqHighlightMinimum")
                apply = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Apply")
                low.setValue(2.)
                self.assertFalse(apply.isEnabled())
                self.assertTrue(any("must not exceed" in label.text() for label in dialog.findChildren(QLabel)))
                high.setValue(2.)
                self.assertTrue(apply.isEnabled(), "An equal lower and upper bound is valid")
                self.assertEqual((rsq.minimum(), rsq.maximum()), (0, 1))
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Cancel").click()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, edit)
        window.metric_highlighting_action.trigger()
        self.assertEqual(errors, [])
        self.assertEqual(window.metric_highlighting, {"slope_min": .9, "slope_max": 1.1, "rsq_min": .9})
        snapshot = window.workspace_snapshot()
        snapshot.states["match_ui"]["metric_highlighting"] = {"slope_min": float("nan")}
        with self.assertRaisesRegex(ValueError, "Slope minimum"):
            window.restore_workspace(snapshot)
        self.assertEqual(window.metric_highlighting, {"slope_min": .9, "slope_max": 1.1, "rsq_min": .9})


    def test_show_wafer_values_above_single_group_label_and_hide_secondary_values_when_narrow(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": list(range(10, 22))}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 6 + ["W2"] * 6,
            "Lot ID": ["LOT-ONE"] * 6 + ["LOT-TWO"] * 6,
            "PAD Name": ["ARRAY"] * 12, "Die Seq": list(range(1, 7)) * 2, "CD": list(range(1, 13))}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False,
            "head_names": {"0": "Head A"}, "show_wafer_groups": ["All:0"]},
            pd.DataFrame({"TestFlag": [0] * 12}))
        window.run_analysis()
        window.results_tabs.setCurrentWidget(window.group_plot_page)
        window.resize(1900, 1000)
        window.show()
        APP.processEvents()
        plot = window.group_plot_page.plot_groups[("All:0", "CD")]["plots"]["trend"]
        plot._refresh_group_axis()
        self.assertEqual([text for _, text in plot._group_axis._tickLevels[0]], ["Head A"])
        self.assertEqual([text for _, text in plot._wafer_axis._tickLevels[0]],
                         ["W1\nLOT: LOT-ONE\nPAD: ARRAY", "W2\nLOT: LOT-TWO\nPAD: ARRAY"])
        self.assertLess(plot._wafer_axis.sceneBoundingRect().top(), plot._group_axis.sceneBoundingRect().top())
        self.assertEqual(plot._wafer_axis.boundary_width, 2)
        self.assertEqual(plot._group_axis.boundary_width, 2)
        for axis in (plot._wafer_axis, plot._group_axis):
            image = QImage(1900, 1000, QImage.Format.Format_ARGB32)
            from PyQt6.QtGui import QPainter
            painter = QPainter(image)
            specs = axis.generateDrawSpecs(painter)
            painter.end()
            boxes = [rect for rect, _, _ in specs[2]]
            for i, rect in enumerate(boxes):
                self.assertFalse(any(rect.intersects(other) for other in boxes[i + 1:]))
        # Same data, narrow individual wafer spans: preserve ID and omit long metadata.
        plot.getViewBox().setLimits(xMin=None, xMax=None)
        plot.getViewBox().setXRange(.5, .5 + plot.getViewBox().sceneBoundingRect().width() * 6 / 35, padding=0)
        plot._refresh_group_axis()
        self.assertEqual([text for _, text in plot._wafer_axis._tickLevels[0]], ["W1", "W2"])
        self.assertEqual(plot.listDataItems()[0].xData.tolist(), list(range(1, 13)))

    def test_group_curves_connect_across_wafers_and_groups_without_bridging_missing_values(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 9., 11., 13., 15., float("nan"), 19.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3 + ["W3"] * 3,
            "Die Seq": [1, 2, 3] * 3, "CD": [1., 2., 3., 4., float("nan"), 6., 7., 8., 9.]}))
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.group_controls.restore({"enabled": True, "mark_enabled": False,
            "combined_groups": [{"id": "combined:ab", "name": "A+B", "members": ["All:0", "All:1"]}]},
            pd.DataFrame({"TestFlag": [0] * 6 + [1] * 3}))
        window.run_analysis()
        for block in (window.plot_groups["CD"], window.group_plot_page.plot_groups[("combined:ab", "CD")]):
            for name in ("trend", "bias", "bias-percent"):
                plot = block["plots"][name]
                curves = plot.listDataItems()
                self.assertEqual(len(curves), 2 if name == "trend" else 1)
                for curve in curves:
                    self.assertEqual(curve.xData.tolist(), list(range(1, 10)))
                    path = curve.curve.getPath()
                    segments = {(path.elementAt(i - 1).x, path.elementAt(i).x)
                                for i in range(1, path.elementCount()) if path.elementAt(i).type.value == 1}
                    self.assertIn((3., 4.), segments, "Connect across a wafer boundary")
                    self.assertIn((6., 7.), segments, "Connect across a Group boundary")
                    if curve.name() != "PMISH":
                        self.assertNotIn((7., 9.), segments)
                    else:
                        self.assertNotIn((4., 6.), segments)

    def test_switching_order_updates_axes_even_when_point_order_is_unchanged(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 9.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W1", "W2", "W2"],
            "Die Seq": [1, 2, 1, 2], "CD": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 4}))
        window.run_analysis()
        for order in ("original", "groups", "original"):
            window.group_controls.order.setCurrentIndex(window.group_controls.order.findData(order))
            window.group_controls.apply_button.click()
            APP.processEvents()
            for block in (window.plot_groups["CD"], window.group_plot_page.plot_groups[("All:0", "CD")]):
                for name in ("trend", "bias"):
                    plot = block["plots"][name]
                    self.assertEqual(plot._group_axis.isVisible(), order == "groups")
                    self.assertEqual([line.value() for line in plot._group_boundaries], [] if order == "groups" else [2.5])

    def test_trend_order_offers_source_orders_and_preserves_legacy_rows(self):
        """The removed table order no longer appears and loads as original rows."""
        window = self.window
        order = window.group_controls.order
        self.assertEqual(
            [order.itemData(index) for index in range(order.count())],
            ["original", "wafers"],
        )
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 9.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W1", "W2", "W2"],
            "Die Seq": [1, 2, 1, 2], "CD": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        window.group_controls.restore(
            {"enabled": True, "mark_enabled": False, "trend_order": "table"},
            pd.DataFrame({"TestFlag": [0] * 4}))
        self.assertEqual(window.group_controls.state["trend_order"], "original")
        self.assertEqual([order.itemData(index) for index in range(order.count())],
                         ["groups", "original"])
        self.assertEqual(order.currentData(), "original")
        window.run_analysis()
        trend = window.plot_groups["CD"]["plots"]["trend"]
        self.assertEqual([line.value() for line in trend._group_boundaries], [2.5])

    def test_original_row_order_shows_die_only_with_real_wafer_boundaries(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": list(range(10, 18))}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 4 + ["W2"] * 4,
            "Die Seq": [3, 1, 4, 2] * 2, "CD": list(range(1, 9))}))
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.group_controls.restore({"enabled": True, "mark_enabled": False, "trend_order": "original",
            "head_names": {"0": "Head A", "1": "Head B"},
            "show_wafer_groups": ["All:0", "All:1"],
            "combined_groups": [{"id": "combined:ab", "name": "A+B", "members": ["All:0", "All:1"]}]},
            pd.DataFrame({"TestFlag": [0, 0, 1, 1] * 2}))
        window.run_analysis()
        page = window.group_plot_page
        window.results_tabs.setCurrentWidget(page)
        window.resize(1720, 980)
        window.show()
        for block in (window.plot_groups["CD"], page.plot_groups[("combined:ab", "CD")]):
            trend = block["plots"]["trend"]
            self.assertEqual(next(curve for curve in trend.listDataItems() if curve.name() != "PMISH").yData.tolist(),
                             list(range(10, 18)))
            for name in ("trend", "bias", "bias-percent"):
                with self.subTest(plot=name, scope=block["label"] if "label" in block else "all"):
                    plot = block["plots"][name]
                    self.assertEqual(plot.getAxis("bottom").labelText, "Die Seq")
                    self.assertTrue(all(text in ("1", "2", "3", "4") for _, text in plot.getAxis("bottom")._tickLevels[0]))
                    self.assertFalse(plot._group_axis.isVisible())
                    self.assertEqual(plot._group_axis._tickLevels[0], [])
                    self.assertEqual([line.value() for line in plot._group_boundaries], [4.5])
                    for line in plot._group_boundaries:
                        self.assertEqual(line.pen.color().name(), "#929292")
                        self.assertEqual(line.pen.widthF(), 1)
                        self.assertEqual(line.pen.style(), Qt.PenStyle.DashLine)
        window.group_controls.order.setCurrentIndex(window.group_controls.order.findData("groups"))
        window.group_controls.apply_button.click()
        APP.processEvents()
        self.assertTrue(page.plot_groups[("combined:ab", "CD")]["plots"]["trend"]._group_axis.isVisible())
        self.assertIn("Wafer ID: W1", page.plot_groups[("combined:ab", "CD")]["plots"]["trend"]._wafer_axis.toolTip())

    def test_input_table_footers_only_report_the_table_size(self):
        """The Reference and Raw footers show the size; Order lives in Group settings."""
        window = self.window
        window._refresh_group_projection()
        self.assertEqual(window.order_view.model().rowCount(), 0)
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.]}), "Clipboard")
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3, "CD": [1., 2., 3.]}), "Clipboard")
        configure_match_fixture(window)
        self.assertEqual(window.order_view.model().rowCount(), 3)
        self.assertEqual(window.reference_source.text(), "3 rows × 1 columns")
        self.assertEqual(window.raw_source.text(), "3 rows × 2 columns")
        self.assertEqual(window.mapping_size.text(), "1 rows × 14 columns")
        self.assertNotIn("Clipboard", window.reference_source.text())
        self.assertNotIn("Clipboard", window.raw_source.text())

    def test_double_clicking_a_row_header_reveals_the_same_row_in_the_other_table(self):
        window = self.window
        rows = 120
        window.set_reference_frame(pd.DataFrame({"Reference": range(rows)}))
        window.set_raw_frame(pd.DataFrame({
            "Wafer ID": [f"W{row // 3:03d}" for row in range(rows)],
            "Die Seq": [row % 3 + 1 for row in range(rows)],
            "CD": range(rows),
        }))
        window.resize(1500, 850)
        window.show()
        APP.processEvents()

        window.raw_view.verticalHeader().sectionDoubleClicked.emit(70)
        APP.processEvents()
        self.assertEqual(window.reference_view.currentIndex().row(), 70)
        self.assertEqual(window.raw_view.currentIndex().row(), 70)
        self.assertEqual([index.row() for index in window.reference_view.selectionModel().selectedRows()], [70])
        self.assertEqual([index.row() for index in window.raw_view.selectionModel().selectedRows()], [70])
        self.assertEqual(
            window.reference_view.verticalHeader().sectionViewportPosition(70),
            window.raw_view.verticalHeader().sectionViewportPosition(70),
        )
        self.assertTrue(window.reference_view.visualRect(
            window.reference_view.model().index(70, 0)).intersects(
                window.reference_view.viewport().rect()))

        window.reference_view.verticalHeader().sectionDoubleClicked.emit(25)
        APP.processEvents()
        self.assertEqual(window.raw_view.currentIndex().row(), 25)
        self.assertEqual(window.reference_view.currentIndex().row(), 25)
        self.assertEqual([index.row() for index in window.reference_view.selectionModel().selectedRows()], [25])
        self.assertEqual([index.row() for index in window.raw_view.selectionModel().selectedRows()], [25])
        self.assertEqual(
            window.reference_view.verticalHeader().sectionViewportPosition(25),
            window.raw_view.verticalHeader().sectionViewportPosition(25),
        )
        self.assertTrue(window.raw_view.visualRect(
            window.raw_view.model().index(25, 0)).intersects(
                window.raw_view.viewport().rect()))

    def test_paired_table_header_right_click_sorts_and_clears_without_crashing(self):
        """The header context menu runs from the event filter, not Qt's signal."""
        from PyQt6.QtGui import QContextMenuEvent
        from PyQt6.QtWidgets import QMenu
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 9., 11., 13.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                           "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 3 + [1] * 3}))
        window.run_analysis()
        window.resize(1400, 950)
        window.show()
        window.open_group_settings()
        APP.processEvents()

        def choose(index):
            return patch.object(QMenu, "exec", lambda self, *args, **kwargs: self.actions()[index])

        def right_click(header, column=0):
            point = QPoint(header.sectionViewportPosition(column) + 10, 5)
            return QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, header.mapToGlobal(point))

        expected = []
        for table, view, name in (("order", window.order_view, "TestFlag"),
                                  ("reference", window.reference_view, "CD Reference"),
                                  ("raw", window.raw_view, "Wafer ID")):
            header = view.horizontalHeader()
            with choose(0):
                APP.sendEvent(header, right_click(header, 4 if table == "order" else 0))
                APP.processEvents()
            expected.append({"table": table, "column": name, "descending": False})
            self.assertEqual(window.group_controls.state["sort"], expected)

        window.group_controls.change(
            "filters", [{"table": "order", "column": "TestFlag", "values": ["0"]}])
        with choose(3):
            APP.sendEvent(window.order_view.horizontalHeader(),
                          right_click(window.order_view.horizontalHeader(), 4))
            APP.processEvents()
        self.assertEqual(window.group_controls.state["filters"], [])
        self.assertEqual(window.group_controls.state["sort"], expected)

    def test_mark_group_show_wafer_applies_to_overview_trend_and_bias(self):
        from PyQt6.QtWidgets import QTreeWidget

        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                            "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 2}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": False, "mark_enabled": True,
                                       "mark_names": {"Old": "POR"}}, pd.DataFrame())
        window.run_analysis()
        window.resize(1720, 980)
        window.show()
        APP.processEvents()
        self.assertEqual(window.result.group_plan.group_keys, ("Old:",))
        original_bias = window.plot_groups["CD"]["plots"]["bias"].listDataItems()[0].yData.copy()
        errors = []

        def enable_show_wafer():
            dialog = APP.activeModalWidget()
            try:
                tree = dialog.findChild(QTreeWidget, "combinedGroupMembers")
                item = tree.topLevelItem(0)
                self.assertEqual(item.text(0), "POR")
                point = QPoint(tree.columnWidth(0) + tree.columnWidth(1) // 2,
                               tree.visualItemRect(item).center().y())
                QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(item.checkState(1), Qt.CheckState.Checked)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Apply").click()
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, enable_show_wafer)
        window.manage_groups_action.trigger()
        APP.processEvents()
        self.assertEqual(errors, [])
        self.assertEqual(window.result.group_plan.state["show_wafer_groups"], ["Old:"])
        for name in ("trend", "bias"):
            with self.subTest(plot=name):
                plot = window.plot_groups["CD"]["plots"][name]
                self.assertEqual([label for _, label in plot._group_axis._tickLevels[0]], ["POR"])
                wafer_axis = getattr(plot, "_wafer_axis", None)
                self.assertIsNotNone(wafer_axis, "Show Wafer must display wafer captions in grouped overview plots")
                self.assertEqual([label.split("\n")[0] for _, label in wafer_axis._tickLevels[0]], ["W1", "W2"])
        self.assertEqual(window.plot_groups["CD"]["plots"]["bias"].listDataItems()[0].yData.tolist(),
                         original_bias.tolist())
        pd.testing.assert_frame_equal(window.raw_frame, raw)

    def test_head_and_mark_show_wafer_keeps_per_group_visibility_and_caption_options(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": [f"W{i // 3 + 1}" for i in range(12)],
                            "Lot ID": ["L1"] * 12, "PAD Name": ["ARRAY"] * 12,
                            "Die Seq": [1, 2, 3] * 4, "CD": [1., 2., 3.] * 4}).astype(str)
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 4}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.group_controls.restore({"enabled": True, "mark_enabled": True,
            "mark_names": {"Old": "POR"}, "head_names": {"0": "Head A", "1": "Head B"},
            "show_wafer_groups": ["Old:1"]}, pd.DataFrame({"TestFlag": [0] * 6 + [1] * 6}))
        window.run_analysis()
        window.resize(1720, 980)
        window.show()
        APP.processEvents()
        plots = window.plot_groups["CD"]["plots"]
        data = window.result.group_series("CD", trend=True).copy()

        def check_captions(expected):
            for name in ("trend", "bias", "bias-percent"):
                with self.subTest(plot=name, captions=expected):
                    plot = plots[name]
                    self.assertEqual([text for _, _, text in plot._group_tick_data[1]],
                                     ["POR\nHead A", "POR\nHead B"])
                    self.assertEqual([text for _, _, text in plot._group_tick_data[2]], expected)

        check_captions(["W3\nLOT: L1\nPAD: ARRAY", "W4\nLOT: L1\nPAD: ARRAY"])
        curves = {name: plot.listDataItems() for name, plot in plots.items()}
        window.plot_label_checks["trend"]["lot"].click()
        check_captions(["W3\nPAD: ARRAY", "W4\nPAD: ARRAY"])
        for name, items in curves.items():
            self.assertEqual(plots[name].listDataItems(), items)
        window.plot_label_checks["trend"]["pad"].click()
        check_captions(["W3", "W4"])
        plots["trend"].card_checkbox.click()
        check_captions(["W3", "W4"])
        window.restore_workspace(window.workspace_snapshot())
        plots = window.plot_groups["CD"]["plots"]
        check_captions(["W3", "W4"])
        pd.testing.assert_frame_equal(window.result.group_series("CD", trend=True), data)
        pd.testing.assert_frame_equal(window.raw_frame, raw)

    def test_manage_groups_show_wafer_is_independent_per_group_and_apply_cancel_controls_labels(self):
        from PyQt6.QtWidgets import QTreeWidget
        window = self.window
        reference = pd.DataFrame({"CD Reference": [3., 5., 7.] * 3})
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3 + ["W3"] * 3,
            "Lot ID": ["L1"] * 9, "PAD Name": ["ARRAY"] * 9, "Die Seq": [1, 2, 3] * 3,
            "CD": [1., 2., 3.] * 3})
        window.set_reference_frame(reference)
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.group_controls.restore({"enabled": True, "mark_enabled": False,
            "head_names": {"0": "Head A", "1": "Head B"},
            "combined_groups": [{"id": "combined:ab", "name": "A+B", "members": ["All:0", "All:1"]}]},
            pd.DataFrame({"TestFlag": [0] * 6 + [1] * 3}))
        window.run_analysis()
        page = window.group_plot_page
        window.results_tabs.setCurrentWidget(page)
        window.resize(1720, 980)
        window.show()
        APP.processEvents()
        original_block = page.plot_groups[("All:0", "CD")]
        bias = original_block["plots"]["bias"].listDataItems()[0].yData.copy()
        errors = []
        def edit_visibility(accepted, expected, toggle):
            def edit():
                dialog = APP.activeModalWidget()
                try:
                    members = dialog.findChild(QTreeWidget, "combinedGroupMembers")
                    boxes = {members.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole):
                             (members, members.topLevelItem(i))
                             for i in range(members.topLevelItemCount())}
                    self.assertEqual(set(boxes), {"All:0", "All:1"})
                    self.assertEqual({key for key, (_, item) in boxes.items() if item.checkState(1) == Qt.CheckState.Checked}, expected)
                    self.assertEqual(dialog.findChild(QTreeWidget, "combinedGroupsList").columnCount(), 1,
                                     "Combined Groups have no Show Wafer control")
                    before = [members.topLevelItem(i).checkState(0) for i in range(members.topLevelItemCount())]
                    for key in toggle:
                        tree, item = boxes[key]
                        rect = tree.visualItemRect(item)
                        point = QPoint(tree.columnWidth(0) + tree.columnWidth(1) // 2, rect.center().y())
                        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
                    self.assertEqual([members.topLevelItem(i).checkState(0) for i in range(members.topLevelItemCount())], before,
                                     "Show wafer must not toggle combined Group membership")
                    if accepted:
                        next(b for b in dialog.findChildren(QPushButton) if b.text() == "Apply").click()
                    else:
                        dialog.reject()
                except Exception as error:
                    errors.append(error)
                    dialog.reject()
            QTimer.singleShot(0, edit)
            window.manage_groups_action.trigger()
            self.assertEqual(errors, [])
            APP.processEvents()
        edit_visibility(False, set(), ["All:0"])
        self.assertNotIn("W1", original_block["plots"]["trend"]._group_axis.toolTip())
        self.assertEqual(window.plot_groups["CD"]["plots"]["trend"]._group_tick_data[2], [])
        edit_visibility(True, set(), ["All:0"])
        self.assertIs(page.plot_groups[("All:0", "CD")], original_block)
        for name in ("trend", "bias", "bias-percent"):
            plot = page.plot_groups[("All:0", "CD")]["plots"][name]
            for text in ("Wafer ID: W1", "Lot ID: L1", "PAD Name: ARRAY"):
                self.assertIn(text, plot._wafer_axis.toolTip())
            combined_plot = page.plot_groups[("combined:ab", "CD")]["plots"][name]
            self.assertIn("Wafer ID: W1", combined_plot._wafer_axis.toolTip())
            self.assertNotIn("W3", combined_plot._wafer_axis.toolTip())
        self.assertEqual(page.plot_groups[("All:1", "CD")]["plots"]["trend"]._group_axis.toolTip(), "Groups: Head B")
        self.assertEqual(original_block["plots"]["bias"].listDataItems()[0].yData.tolist(), bias.tolist())
        for plot in window.plot_groups["CD"]["plots"].values():
            if hasattr(plot, "_group_axis"):
                self.assertNotIn("Wafer ID", plot._group_axis.toolTip())
                self.assertEqual([text.split("\n")[0] for _, _, text in plot._group_tick_data[2]], ["W1", "W2"])
        pd.testing.assert_frame_equal(window.reference_frame, reference)
        pd.testing.assert_frame_equal(window.raw_frame, raw)
        original_block["plots"]["trend"].card_checkbox.setChecked(False)
        self.assertIn("Wafer ID: W1", original_block["plots"]["trend"]._wafer_axis.toolTip())
        window.restore_workspace(window.workspace_snapshot())
        edit_visibility(False, {"All:0"}, ["All:0"])
        edit_visibility(True, {"All:0"}, [])
        plot = page.plot_groups[("All:0", "CD")]["plots"]["trend"]
        self.assertEqual(plot._group_axis.toolTip(), "Groups: Head A")
        overview = window.plot_groups["CD"]["plots"]["trend"]
        self.assertEqual([text.split("\n")[0] for _, _, text in overview._group_tick_data[2]],
                         ["W1", "W2"])
        self.assertIn("Wafer ID: W1", page.plot_groups[("combined:ab", "CD")]["plots"]["trend"]._wafer_axis.toolTip())

    def test_group_plots_default_axes_show_only_group_names_and_sparse_die_seq(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 3}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3 + ["W3"] * 3,
            "Lot ID": ["L1"] * 9, "PAD Name": ["ARRAY"] * 9, "Die Seq": [1, 2, 3] * 3,
            "CD": [1., 2., 3.] * 3}))
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.group_controls.restore({"enabled": True, "mark_enabled": False,
            "head_names": {"0": "Head A", "1": "Head B"}},
            pd.DataFrame({"TestFlag": [0] * 6 + [1] * 3}))
        window.run_analysis()
        page = window.group_plot_page
        window.results_tabs.setCurrentWidget(page)
        window.resize(1720, 980)
        window.show()
        APP.processEvents()
        for name in ("trend", "bias", "bias-percent"):
            with self.subTest(plot=name):
                plot = page.plot_groups[("All:0", "CD")]["plots"][name]
                self.assertEqual([text for _, text in plot._group_axis._tickLevels[0]], ["Head A"])
                self.assertEqual(plot._group_axis.boundaries, [.5, 6.5])
                self.assertEqual(plot._group_boundaries, [])
                self.assertEqual(plot.getAxis("bottom").labelText, "Die Seq")
                self.assertTrue(all(text in ("1", "2", "3") for _, text in plot.getAxis("bottom")._tickLevels[0]))

    def test_manage_groups_adds_editable_rows_and_loads_their_checkbox_members(self):
        from PyQt6.QtWidgets import QComboBox, QLineEdit, QTreeWidget
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 3}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": [f"W{i}" for i in range(3) for _ in range(3)],
                                          "CD": [1., 2., 3.] * 3}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [i for i in range(3) for _ in range(3)]}))
        window.run_analysis()
        errors = []
        def edit_groups():
            dialog = APP.activeModalWidget()
            try:
                self.assertFalse(dialog.findChildren(QComboBox), "Choose combined Groups by row, not a combo box")
                members = dialog.findChild(QTreeWidget, "combinedGroupMembers")
                rows = dialog.findChild(QTreeWidget, "combinedGroupsList")
                self.assertIsNotNone(rows)
                self.assertEqual(rows.topLevelItemCount(), 0)
                self.assertTrue(all(not members.topLevelItem(i).flags() & Qt.ItemFlag.ItemIsEditable for i in range(members.topLevelItemCount())))
                add = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Add")
                def rename(name):
                    point = rows.visualItemRect(rows.currentItem()).center()
                    QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, pos=point)
                    QTest.mouseDClick(rows.viewport(), Qt.MouseButton.LeftButton, pos=point)
                    APP.processEvents()
                    editor = next(e for e in rows.findChildren(QLineEdit) if e.isVisible())
                    QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
                    QTest.keyClicks(editor, name)
                    QTest.keyClick(editor, Qt.Key.Key_Return)
                def check(row):
                    QTest.mouseClick(members.viewport(), Qt.MouseButton.LeftButton,
                                     pos=members.visualItemRect(members.topLevelItem(row)).center())
                add.click()
                rename("Heads A+B")
                check(0)
                check(1)
                add.click()
                rename("Heads A+C")
                self.assertTrue(all(members.topLevelItem(i).checkState(0) == Qt.CheckState.Unchecked for i in range(3)))
                check(0)
                check(2)
                QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, pos=rows.visualItemRect(rows.topLevelItem(0)).center())
                self.assertEqual([members.topLevelItem(i).checkState(0) for i in range(3)],
                                 [Qt.CheckState.Checked, Qt.CheckState.Checked, Qt.CheckState.Unchecked])
                members.topLevelItem(0).setCheckState(1, Qt.CheckState.Checked)
                state = [tuple(members.topLevelItem(i).checkState(column) for column in (0, 1))
                         for i in range(3)]
                for target, blank in ((rows.viewport(), rows.viewport().rect().bottomLeft()),
                                      (members.viewport(), members.viewport().rect().bottomLeft()),
                                      (dialog, QPoint(1, 1))):
                    members.setCurrentItem(members.topLevelItem(1))
                    rows.setCurrentItem(rows.topLevelItem(0))
                    self.assertTrue(members.selectedItems())
                    self.assertTrue(rows.selectedItems())
                    QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=blank)
                    self.assertEqual(members.selectedItems(), [])
                    self.assertEqual(rows.selectedItems(), [])
                    self.assertFalse(dialog.delete_button.isEnabled())
                    self.assertEqual([tuple(members.topLevelItem(i).checkState(column) for column in (0, 1))
                                      for i in range(3)], state)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Apply").click()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, edit_groups)
        window.manage_groups_action.trigger()
        self.assertEqual(errors, [])
        plan = window.result.group_plan
        self.assertEqual(plan.state["show_wafer_groups"], ["All:0"])
        keys = {plan.label(key): key for key in plan.plot_group_keys}
        self.assertEqual(plan.rows(keys["Heads A+B"]), tuple(range(6)))
        self.assertEqual(plan.rows(keys["Heads A+C"]), (0, 1, 2, 6, 7, 8))
        self.assertNotIn("Manage groups…", [b.text() for b in window.group_plot_page.findChildren(QPushButton)])

    def test_manage_groups_validation_cancel_and_apply_preserve_existing_group_ids(self):
        from PyQt6.QtWidgets import QDialogButtonBox, QLineEdit, QTreeWidget
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 3}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": [f"W{i}" for i in range(3) for _ in range(3)],
                                          "CD": [1., 2., 3.] * 3}))
        configure_match_fixture(window)
        original = [{"id": "combined:ab", "name": "AB", "members": ["All:0", "All:1"]},
                    {"id": "combined:bc", "name": "BC", "members": ["All:1", "All:2"]}]
        window.group_controls.restore({"enabled": True, "mark_enabled": False, "combined_groups": original},
                                      pd.DataFrame({"TestFlag": [i for i in range(3) for _ in range(3)]}))
        window.run_analysis()
        page = window.group_plot_page
        block = page.plot_groups[("combined:ab", "CD")]
        errors = []
        def cancel_drafts():
            dialog = APP.activeModalWidget()
            try:
                rows = dialog.findChild(QTreeWidget, "combinedGroupsList")
                rows.setCurrentItem(rows.topLevelItem(1))
                rows.currentItem().setText(0, "BC draft")
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Delete Group").click()
                self.assertTrue(dialog.isVisible(), "Delete is a draft change until Apply")
                self.assertEqual(rows.topLevelItemCount(), 1)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Add").click()
                apply = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Apply")
                apply.click()
                self.assertTrue(dialog.isVisible(), "A row needs at least two base Groups")
                members = dialog.findChild(QTreeWidget, "combinedGroupMembers")
                members.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
                members.topLevelItem(1).setCheckState(0, Qt.CheckState.Checked)
                for name in ("AB", " ", members.topLevelItem(0).text(0)):
                    rows.currentItem().setText(0, name)
                    apply.click()
                    self.assertTrue(dialog.isVisible(), "Duplicate, blank and base Group names are invalid")
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, cancel_drafts)
        window.manage_groups_action.trigger()
        self.assertEqual(errors, [])
        self.assertEqual(window.result.group_plan.state["combined_groups"], original)
        self.assertEqual(window.group_controls.state["combined_groups"], original)
        def apply_rename_and_delete():
            dialog = APP.activeModalWidget()
            try:
                rows = dialog.findChild(QTreeWidget, "combinedGroupsList")
                self.assertEqual([rows.topLevelItem(i).text(0) for i in range(rows.topLevelItemCount())], ["AB", "BC"])
                rows.setCurrentItem(rows.topLevelItem(1))
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Delete Group").click()
                point = rows.visualItemRect(rows.topLevelItem(0)).center()
                QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, pos=point)
                QTest.mouseDClick(rows.viewport(), Qt.MouseButton.LeftButton, pos=point)
                APP.processEvents()
                editor = next(e for e in rows.findChildren(QLineEdit) if e.isVisible())
                QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
                QTest.keyClicks(editor, "AB renamed")
                # Applying directly must commit the active name editor too.
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Apply").click()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, apply_rename_and_delete)
        window.manage_groups_action.trigger()
        self.assertEqual(errors, [])
        self.assertEqual(window.result.group_plan.state["combined_groups"],
                         [{"id": "combined:ab", "name": "AB renamed", "members": ["All:0", "All:1"]}])
        self.assertEqual(window.result.group_plan.rows("combined:ab"), tuple(range(6)))
        self.assertIs(page.plot_groups[("combined:ab", "CD")], block)
        self.assertIn("AB renamed", block["card"].findChild(QLabel, "parameterDragHandle").text())
        self.assertEqual(block["plots"]["trend"]._scope_title, "CD")

    def test_group_plots_status_is_at_the_top_right_beside_card_options(self):
        window = self.window
        window.set_reference_frame(self.reference())
        window.set_raw_frame(self.raw())
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0, 0, 0]}))
        window.run_analysis()
        page = window.group_plot_page
        window.results_tabs.setCurrentWidget(page)
        window.show()
        for width in (1720, 1180):
            window.resize(width, 1000)
            APP.processEvents()
            self.assertIn("plot blocks", page.status.text())
            self.assertTrue(page.status.alignment() & Qt.AlignmentFlag.AlignRight)
            center = page.card.geometry().center().y()
            self.assertLessEqual(page.status.geometry().top(), center)
            self.assertGreaterEqual(page.status.geometry().bottom(), center)
            self.assertGreater(page.status.geometry().left(), page.use_group_card.geometry().right())
            self.assertLessEqual(page.status.geometry().right(), page.width())

    def test_group_plots_automatically_draws_all_groups_without_selection_or_pagination(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 6}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": [f"W{i}" for i in range(6) for _ in range(3)],
                                          "CD": [1., 2., 3.] * 6}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [i for i in range(6) for _ in range(3)]}))
        window.run_analysis()
        page = window.group_plot_page
        window.results_tabs.setCurrentWidget(page)
        window.show()
        APP.processEvents()
        removed = {"Select plots", "Draw selected", "Export page PNG…", "Copy PNG", "Previous", "Next"}
        self.assertTrue(removed.isdisjoint(button.text() for button in page.findChildren(QPushButton)))
        self.assertNotIn("Include single-wafer plots", [check.text() for check in page.findChildren(QCheckBox) if check.isVisible()])
        self.assertFalse(any(label.text() == "Per page" for label in page.findChildren(QLabel)))
        expected = {(f"All:{i}", "CD") for i in range(6)}
        self.assertEqual(set(page.plot_groups), expected)
        self.assertNotIn("Select group plots…", [action.text() for action in window.groups_menu.actions()])
        self.assertTrue(all(block["card"].isVisible() for block in page.plot_groups.values()))
        self.assertNotIn("Page", page.status.text())
        self.assertGreater(page.scroll.verticalScrollBar().maximum(), 0)
        snapshot = window.workspace_snapshot()
        snapshot.states["match_ui"]["group_plots"].update(
            page=1, per_page="4", selected=[["All:0", "CD"]], drawn=[],
            has_drawn=False, pending=True, single_wafer=True)
        window.restore_workspace(snapshot)
        APP.processEvents()
        self.assertEqual(set(window.group_plot_page.plot_groups), expected)
        self.assertNotIn("page", window.group_plot_page.selection_state())
        self.assertNotIn("per_page", window.group_plot_page.selection_state())

    def test_group_plots_tracks_enabled_parameters_and_preserves_surviving_blocks(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.],
                                                 "Thickness Reference": [10., 20., 30.] * 2}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                          "CD": [1., 2., 3.] * 2, "Thickness": [5., 10., 15.] * 2}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 3 + [1] * 3}))
        window.run_analysis()
        page = window.group_plot_page
        self.assertEqual(set(page.plot_groups), {("All:0", "CD"), ("All:1", "CD"),
                                                ("All:0", "Thickness"), ("All:1", "Thickness")})
        block = page.plot_groups[("All:0", "CD")]
        area = block["plot_area"]
        area.moveDock(area.docks["bias"], "bottom", area.docks["trend"])
        layout = area.saveState()
        second = page.plot_groups[("All:1", "CD")]
        page.move_parameter(second["storage_key"], block["storage_key"], before=True)
        self.assertIs(page.parameter_sections["CD"].layout().itemAt(1).widget(), second["card"])
        row = next(i for i in range(window.mapping_table.rowCount()) if window.mapping_table.item(i, 1).text() == "Thickness")
        window.mapping_table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
        window.run_analysis()
        self.assertEqual(set(page.plot_groups), {("All:0", "CD"), ("All:1", "CD")})
        self.assertIs(page.plot_groups[("All:0", "CD")], block)
        self.assertEqual(area.saveState(), layout)
        window.mapping_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
        window.run_analysis()
        self.assertEqual(set(page.plot_groups), {("All:0", "CD"), ("All:1", "CD"),
                                                ("All:0", "Thickness"), ("All:1", "Thickness")})
        window.match_type.setCurrentText("TEM")
        self.assertGreaterEqual(window.results_tabs.indexOf(page), 0)

    def test_single_wafer_draw_indicators_are_centred_and_rows_are_blue_in_both_themes(self):
        from metrology_app.settings import apply_theme
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                          "CD": [1., 2., 3.] * 2}))
        configure_match_fixture(window)
        window.run_analysis()
        window.resize(1950, 950)
        window.results_tabs.setCurrentIndex(1)
        window.show()
        APP.processEvents()
        view = window.plot_groups["CD"]["wafer_view"]
        model = view.model()
        cell = model.index(0, model.frame.columns.get_loc("Draw"))
        view.scrollTo(cell)
        for theme, selected_colour, border in (("light", "#dbeafe", "#94a3b8"),
                                               ("dark", "#1e3a5f", "#9b8ea8")):
            apply_theme(window, theme)
            view.selectRow(0)
            APP.processEvents()
            view.scrollTo(cell)
            APP.processEvents()
            image = view.viewport().grab().toImage()
            wafer_rect = view.visualRect(model.index(0, 0))
            self.assertEqual(image.pixelColor(wafer_rect.right() - 16, wafer_rect.center().y()).name(), selected_colour)
            rect = view.visualRect(cell)
            self.assertTrue(image.rect().contains(rect), (theme, image.rect(), rect))
            pixels = [(x, y) for y in range(rect.top(), rect.bottom()) for x in range(rect.left(), rect.right())
                      if image.pixelColor(x, y).name() == border]
            self.assertGreater(len(pixels), 10, theme)
            self.assertAlmostEqual((min(x for x, _ in pixels) + max(x for x, _ in pixels)) / 2, rect.center().x(), delta=1)
            self.assertAlmostEqual((min(y for _, y in pixels) + max(y for _, y in pixels)) / 2, rect.center().y(), delta=1)

    def test_single_wafer_draw_cell_click_keyboard_and_uncheck_all(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                          "CD": [1., 2., 3.] * 2}))
        configure_match_fixture(window)
        window.run_analysis()
        window.resize(1950, 950)
        window.results_tabs.setCurrentIndex(1)
        window.show()
        APP.processEvents()
        window._resize_results_for_plot_groups()
        APP.processEvents()
        QTest.qWait(20)
        group = window.plot_groups["CD"]
        view, model = group["wafer_view"], group["wafer_model"]
        column = model.frame.columns.get_loc("Draw")
        cell = model.index(0, column)
        view.scrollTo(cell)
        APP.processEvents()
        rect = view.visualRect(cell)
        # The entire cell is a hit target, including well outside the indicator.
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.right() - 8, rect.center().y()))
        self.assertEqual(model.data(cell, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        self.assertEqual(len(group["wafer_details"]), 1)
        self.assertEqual(view.visualRect(cell), rect)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        self.assertEqual(model.data(cell, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Unchecked)
        self.assertEqual(group["wafer_details"], {})
        view.setCurrentIndex(cell)
        QTest.keyClick(view, Qt.Key.Key_Space)
        self.assertEqual(model.data(cell, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(model.index(1, column)).center())
        self.assertEqual(len(group["wafer_details"]), 2)
        button = view.findChild(QToolButton, "waferUncheckAll")
        self.assertIsNotNone(button, "Uncheck all belongs in the Draw header, not above the plots")
        self.assertEqual(button.accessibleName(), "Uncheck all")
        self.assertIn("Uncheck all", button.toolTip())
        self.assertLessEqual(button.width(), 22)
        self.assertLessEqual(button.height(), 22)
        header = view.horizontalHeader()
        for wafer_width in (320, 420):
            header.resizeSection(model.frame.columns.get_loc('Wafer'), wafer_width)
            APP.processEvents()
            view.scrollTo(cell)
            APP.processEvents()
            self.assertTrue(button.isVisible(), (wafer_width, header.viewport().rect(), button.geometry(),
                                               header.sectionViewportPosition(column), view.horizontalScrollBar().value()))
            centre = button.mapTo(header.viewport(), button.rect().center())
            self.assertEqual(header.logicalIndexAt(centre), column)
            self.assertTrue(header.viewport().rect().contains(button.geometry()))
        view.horizontalScrollBar().setValue(view.horizontalScrollBar().maximum())
        APP.processEvents()
        self.assertTrue(button.isHidden(), "Do not leave a clipped header button outside Draw")
        view.scrollTo(cell)
        APP.processEvents()
        self.assertFalse(any(b.text() == "Uncheck all" for b in group["wafer_card"].findChildren(QPushButton)))
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertFalse(model.frame["Draw"].any())
        self.assertEqual(group["wafer_details"], {})
        self.assertFalse(button.isEnabled())
        self.assertFalse(any(b.text() == "Check all" for b in group["wafer_card"].findChildren(QPushButton)))

    def test_single_wafer_highlight_can_be_cleared_without_changing_draw(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                          "CD": [1., 2., 3.] * 2}))
        configure_match_fixture(window)
        window.run_analysis()
        window.resize(1780, 950)
        window.results_tabs.setCurrentIndex(1)
        window.show()
        APP.processEvents()
        group = window.plot_groups["CD"]
        model = group["wafer_model"]
        model.setData(model.index(0, model.frame.columns.get_loc("Draw")), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        APP.processEvents()
        plot = group["wafer_r2"]
        curve = plot.listDataItems()[0]
        position = plot.mapFromScene(curve.scatter.mapToScene(curve.scatter.points()[1].pos()))
        QTest.mouseClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=position)
        self.assertEqual(group["wafer_view"].selectionModel().selectedRows()[0].row(), 1)
        QTest.mouseClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=position)
        self.assertEqual(group["wafer_view"].selectionModel().selectedRows(), [])
        for highlight in group["wafer_highlights"].values():
            self.assertEqual(len(highlight.points()), 0)
        QTest.mouseClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.keyClick(plot, Qt.Key.Key_Escape)
        self.assertEqual(group["wafer_view"].selectionModel().selectedRows(), [])
        view = group["wafer_view"]
        view.selectRow(0)
        self.assertEqual(len(group["wafer_highlights"]["wafer_r2"].points()), 1)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(20, view.viewport().height() - 20))
        self.assertEqual(view.selectionModel().selectedRows(), [])
        self.assertEqual(group["wafer_model"].frame["Draw"].tolist(), [True, False])
        self.assertEqual(len(group["wafer_details"]), 1)

    def test_single_wafer_draw_uncheck_restores_compact_metrics_layout(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                          "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2}))
        configure_match_fixture(window)
        window.run_analysis()
        window.resize(1780, 950)
        window.results_tabs.setCurrentIndex(1)
        window.show()
        APP.processEvents()
        group = window.plot_groups["CD"]
        view, card = group["wafer_view"], group["wafer_card"]
        baseline = (card.height(), view.mapTo(card, QPoint()).y())
        model = view.model()
        column = model.frame.columns.get_loc("Draw")
        for _ in range(3):
            model.setData(model.index(0, column), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
            APP.processEvents()
            detail = next(iter(group["wafer_details"].values()))
            detail["plot_area"].moveDock(detail["plot_area"].docks["bias"], "bottom", detail["plot_area"].docks["trend"])
            APP.processEvents()
            model.setData(model.index(0, column), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
            self.assertTrue(detail["card"].isHidden())
            APP.processEvents()
            self.assertEqual(group["wafer_details"], {})
            self.assertEqual((card.height(), view.mapTo(card, QPoint()).y()), baseline)
            self.assertEqual(
                group["wafer_plot_area"].mapTo(card, QPoint()).y(),
                view.mapTo(card, QPoint()).y(),
            )

    def test_display_filter_does_not_remove_participating_points_in_original_row_order(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3, "CD": [1., 2., 3.] * 2})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False, "trend_order": "original",
            "filters": [{"table": "raw", "column": "Wafer ID", "values": ["W1"]}],
            "data_selection": {"records": [], "excluded": []}}, pd.DataFrame({"TestFlag": [0] * 6}))
        window.run_analysis()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [6])
        trend = window.plot_groups["CD"]["plots"]["trend"]
        self.assertEqual(next(curve for curve in trend.listDataItems() if curve.name() != "PMISH").yData.tolist(), [3., 5., 7., 8., 11., 14.])
        self.assertEqual(window.group_controls.plan.display_rows, (0, 1, 2))

    def test_data_selection_filters_sort_click_range_and_cancel_are_view_only(self):
        from metrology_app.data_selection import DataSelectionDialog
        from metrology_app.match_groups import GroupPlan
        raw = pd.DataFrame({"Wafer ID": ["W1", "W2", "W3", "W4"], "CD": [1., 2., 3., 4.]})
        reference = pd.DataFrame({"Ref": [3., 5., 7., 9.]})
        state = {"data_selection": {"records": [], "excluded": []}}
        dialog = DataSelectionDialog(GroupPlan(raw, pd.DataFrame({"TestFlag": [2, 2, 3, 3]}), state, reference), self.window)
        dialog.show()
        APP.processEvents()
        dialog.show_rows.setCurrentIndex(dialog.show_rows.findData("filtered"))
        self.assertTrue(all(name in dialog.model.frame for name in ("Order / TestFlag", "Reference / Ref", "Raw Data / CD")))
        self.assertIn("4 rows × 7 columns", dialog.status.text())
        def filter_reference():
            column_filter = APP.activeModalWidget()
            column_filter.minimum.setText("5")
            column_filter.accept()
        QTimer.singleShot(0, filter_reference)
        dialog.edit_filter("Reference / Ref")
        self.assertEqual(dialog.model.rows, [1, 2, 3])
        self.assertEqual(len(dialog.model.checked), 4)
        dialog.clear_filters()
        dialog.table.sortByColumn(dialog.model.headers.index("Raw Data / CD"), Qt.SortOrder.DescendingOrder)
        self.assertEqual(dialog.model.rows, [3, 2, 1, 0])
        def click(row, modifier=Qt.KeyboardModifier.NoModifier):
            point = dialog.table.visualRect(dialog.model.index(row, 1)).center()
            QTest.mouseClick(dialog.table.viewport(), Qt.MouseButton.LeftButton, modifier, point)
        click(0)
        click(2, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(dialog.model.checked, {dialog.model.ids[0]})
        dialog.show_rows.setCurrentIndex(dialog.show_rows.findData("checked"))
        self.assertEqual(dialog.model.rowCount(), 1)
        click(0)
        APP.processEvents()
        self.assertEqual(dialog.model.rowCount(), 0)
        dialog.reject()
        self.assertEqual(state["data_selection"]["excluded"], [])
        self.assertEqual(raw["CD"].tolist(), [1., 2., 3., 4.])
        dialog.deleteLater()

    def test_data_selection_adds_and_connects_filter_rows_with_and_or(self):
        from metrology_app.data_selection import DataSelectionDialog
        from metrology_app.match_groups import GroupPlan
        raw = pd.DataFrame({"Wafer ID": ["W1", "W2", "W3", "W4"], "CD": [1., 2., 3., 4.]})
        reference = pd.DataFrame({"Ref": [3., 5., 7., 9.]})
        state = {"data_selection": {"records": [], "excluded": []}}
        dialog = DataSelectionDialog(GroupPlan(raw, pd.DataFrame({"TestFlag": [2, 2, 3, 3]}), state, reference), self.window)
        dialog.show()
        APP.processEvents()
        try:
            def answer(query="", minimum=""):
                column_filter = APP.activeModalWidget()
                column_filter.query.setText(query)
                column_filter.minimum.setText(minimum)
                column_filter.accept()

            self.assertEqual(dialog.filter_groups, [])
            self.assertEqual(dialog.filter_row_bools, [])
            self.assertEqual(dialog.filter_group_bools, [])
            self.assertEqual(dialog.filter_rows.count(), 0)
            self.assertEqual(dialog.show_rows.currentData(), "all")
            QTimer.singleShot(0, lambda: answer(query="W1"))
            dialog.add_filter("Raw Data / Wafer ID")
            self.assertEqual(dialog.show_rows.currentData(), "filtered")
            self.assertEqual([[spec["column"] for spec in row] for row in dialog.filter_groups],
                             [["Raw Data / Wafer ID"]])
            self.assertEqual(dialog.filter_row_bools, [[]])
            self.assertEqual(dialog.model.rows, [0])

            QTimer.singleShot(0, lambda: answer(minimum="8"))
            dialog.add_filter("Reference / Ref")
            self.assertEqual([[spec["column"] for spec in row] for row in dialog.filter_groups],
                             [["Raw Data / Wafer ID", "Reference / Ref"]])
            self.assertEqual(dialog.filter_row_bools, [["and"]])
            self.assertEqual(dialog.model.rows, [])
            self.assertIn("Raw Data / Wafer ID", dialog.status.text())
            within_row = dialog.filter_bool_combos[0]
            within_row.setCurrentIndex(within_row.findData("or"))
            self.assertEqual(dialog.filter_row_bools, [["or"]])
            self.assertEqual(dialog.model.rows, [0, 3])
            self.assertIn("OR", dialog.status.text())

            QTimer.singleShot(0, lambda: answer(minimum="2"))
            dialog.add_row("Raw Data / CD")
            self.assertEqual([[spec["column"] for spec in row] for row in dialog.filter_groups],
                             [["Raw Data / Wafer ID", "Reference / Ref"], ["Raw Data / CD"]])
            self.assertEqual(dialog.filter_group_bools, ["and"])
            self.assertEqual(dialog.model.rows, [3])
            between_rows = dialog.filter_group_combos[0]
            between_rows.setCurrentIndex(between_rows.findData("or"))
            self.assertEqual(dialog.filter_group_bools, ["or"])
            self.assertEqual(dialog.model.rows, [0, 1, 2, 3])

            dialog.remove_filter("Raw Data / Wafer ID")
            self.assertEqual([[spec["column"] for spec in row] for row in dialog.filter_groups],
                             [["Reference / Ref"], ["Raw Data / CD"]])
            self.assertEqual(dialog.filter_group_bools, ["or"])
            self.assertEqual(dialog.model.rows, [1, 2, 3])

            dialog.clear_filters()
            self.assertEqual(dialog.filter_groups, [])
            self.assertEqual(dialog.filter_rows.count(), 0)
            self.assertEqual(dialog.model.rows, [0, 1, 2, 3])
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_data_selection_filter_bools_persist_and_migrate_the_old_mode(self):
        from metrology_app.data_selection import DataSelectionDialog
        from metrology_app.match_groups import GroupPlan
        raw = pd.DataFrame({"Wafer ID": ["W1", "W2", "W3", "W4"], "CD": [1., 2., 3., 4.]})
        reference = pd.DataFrame({"Ref": [3., 5., 7., 9.]})
        state = {"data_selection": {
            "records": [], "excluded": [],
            "view_filter_groups": [
                [{"column": "Raw Data / CD", "minimum": 3}],
                [{"column": "Reference / Ref", "minimum": 8}],
            ],
            "view_filter_row_bools": [[], []],
            "view_filter_group_bools": ["or"],
            "view_show": "filtered",
        }}
        dialog = DataSelectionDialog(
            GroupPlan(raw, pd.DataFrame({"TestFlag": [2, 2, 3, 3]}), state, reference),
            self.window)
        try:
            self.assertEqual(dialog.filter_group_bools, ["or"])
            self.assertEqual(dialog.model.rows, [2, 3])
            dialog.accept()
            self.assertEqual(dialog.selection["view_filter_group_bools"], ["or"])
        finally:
            dialog.deleteLater()
            APP.processEvents()
        legacy_flat = DataSelectionDialog(
            GroupPlan(raw, pd.DataFrame({"TestFlag": [2, 2, 3, 3]}), {
                "data_selection": {"records": [], "excluded": [],
                                   "view_filters": [{"column": "Raw Data / CD", "minimum": 3},
                                                    {"column": "Reference / Ref", "minimum": 8}],
                                   "view_filter_bools": ["or"], "view_show": "filtered"}},
                reference),
            self.window)
        try:
            self.assertEqual(legacy_flat.filter_row_bools, [["or"]])
            self.assertEqual(legacy_flat.model.rows, [2, 3])
        finally:
            legacy_flat.deleteLater()
            APP.processEvents()
        legacy_mode = DataSelectionDialog(
            GroupPlan(raw, pd.DataFrame({"TestFlag": [2, 2, 3, 3]}), {
                "data_selection": {"records": [], "excluded": [],
                                   "view_filters": [{"column": "Raw Data / CD", "minimum": 3},
                                                    {"column": "Reference / Ref", "minimum": 8}],
                                   "view_filter_mode": "any", "view_show": "filtered"}},
                reference),
            self.window)
        try:
            self.assertEqual(legacy_mode.filter_row_bools, [["or"]])
            self.assertEqual(legacy_mode.model.rows, [2, 3])
        finally:
            legacy_mode.deleteLater()
            APP.processEvents()

    def test_hidden_rows_match_visible_paste(self):
        from metrology_app.data_selection import DataSelectionDialog
        window = self.window
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 100, "Die Seq": range(1, 101),
                                           "CD": range(1, 101)}))
        for hidden in (range(80, 100), range(20), range(40, 60), range(0, 100, 5)):
            visible = tuple(i for i in range(100) if i not in hidden)

            def choose(dialog):
                dialog.model.replace_checks({dialog.model.ids[i] for i in visible})
                dialog.hide_excluded.setChecked(True)
                dialog.accept()
                return dialog.DialogCode.Accepted

            with patch.object(DataSelectionDialog, "exec", choose):
                window.select_analysis_data()
            view = window.reference_view
            self.assertEqual(view.model().rowCount(), 81)
            before = dict(window.reference_model.cells)
            values = [str(2 * (i + 1) + 1) for i in visible]
            if not before:
                APP.clipboard().setText("\n".join(["CD Reference", *values]))
                window.paste_reference()
            else:
                view.setCurrentIndex(view.model().index(1, 0))
                APP.clipboard().setText("\n".join(values))
                view.paste()
            for i in hidden:
                self.assertEqual(window.reference_model.cells.get((i + 1, 0)), before.get((i + 1, 0)))
            configure_match_fixture(window)
            window.run_analysis()
            self.assertEqual(window.result.source_rows, visible)
            self.assertEqual(window.result.summary["Valid pairs"].tolist(), [80])
            self.assertAlmostEqual(window.result.card("CD").slope, 2.)

    def test_data_selection_excludes_visible_rows_without_removing_source_tables(self):
        from PyQt6.QtWidgets import QLineEdit, QPushButton
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                            "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2})
        reference = pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]})
        window.set_reference_frame(reference)
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()
        self.assertTrue(hasattr(window, "data_selection_action"))
        self.assertIn(window.data_selection_action,window.data_menu.actions())
        self.assertNotIn(window.data_selection_action,window.groups_menu.actions())
        errors = []
        def choose():
            dialog = APP.activeModalWidget()
            try:
                self.assertEqual(dialog.model.rowCount(), 6)
                self.assertTrue(any("Reference / CD Reference" == text for text in dialog.model.headers))
                dialog.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
                self.assertEqual(dialog.model.rowCount(), 3)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Uncheck Visible").click()
                dialog.findChild(QLineEdit, "dataSelectionSearch").clear()
                self.assertEqual(dialog.model.rowCount(), 6)
                dialog.accept()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, choose)
        window.data_selection_action.trigger()
        self.assertEqual(errors, [])
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])
        self.assertEqual(window.reference_frame.to_dict("list"), reference.to_dict("list"))
        self.assertEqual(window.raw_frame.to_dict("list"), raw.to_dict("list"))
        self.assertEqual(window.plot_groups["CD"]["plots"]["match"].listDataItems()[0].xData.tolist(), [1., 2., 3.])
        child = window.open_stage_workspace("preview")
        self.assertEqual(len(child.model.frame()), 6)
        self.assertEqual(len(child.participating_positions(child.model.frame())), 3)
        window.restore_workspace(window.workspace_snapshot())
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])

    def test_applied_data_selection_survives_raw_data_replacement(self):
        from PyQt6.QtWidgets import QLineEdit, QPushButton
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                           "Die Seq": [1, 2, 3] * 2,
                                           "CD": [1., 2., 3., 4., 5., 6.]}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 3 + [1] * 3}))
        window.run_analysis()

        def exclude_w2():
            dialog = APP.activeModalWidget()
            dialog.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
            next(button for button in dialog.findChildren(QPushButton)
                 if button.text() == "Uncheck Visible").click()
            dialog.accept()

        QTimer.singleShot(0, exclude_w2)
        window.data_selection_action.trigger()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])

        # A same-length replacement with new identities keeps the selection.
        window.set_reference_frame(pd.DataFrame({"CD Reference": [1., 2., 3., 4., 5., 6.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["X1"] * 3 + ["X2"] * 3,
                                           "Die Seq": [1, 2, 3] * 2,
                                           "CD": [9., 8., 7., 6., 5., 4.]}))
        window.run_analysis()
        APP.processEvents()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])

        # A shorter replacement keeps the same rows' participation by position.
        window.set_reference_frame(pd.DataFrame({"CD Reference": [1., 2., 3., 4., 5.]}))
        window.group_controls.restore(window.group_controls.state,
                                      pd.DataFrame({"TestFlag": [0, 0, 1, 1, 1]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["Y1"] * 2 + ["Y2"] * 3,
                                           "Die Seq": [1, 2, 1, 2, 3],
                                           "CD": [1., 2., 3., 4., 5.]}))
        window.run_analysis()
        APP.processEvents()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])

    def test_data_selection_groups_and_test_flags_survive_stage_switch_and_reopen(self):
        from copy import deepcopy
        from PyQt6.QtWidgets import QLineEdit, QPushButton
        from metrology_app.match_groups import applied_state

        window = self.window
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3 + ["W2"] * 3,
            "Die Seq": [1, 2, 3] * 2,
            "CD": [1., 2., 3., 4., 5., 6.],
        })
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(raw)
        final_data = raw.copy()
        final_data.loc[:, "CD"] += 10
        window.final_match_frame = final_data
        window._load_input_sheet(window.final_raw_model, final_data)
        configure_match_fixture(window)
        window.run_analysis()

        dialog = window.open_group_settings()
        dialog.show()
        APP.processEvents()
        controls = window.group_controls
        controls.enabled.setChecked(True)
        table = dialog.table
        model = table.model()

        def set_test_flags(rows, key):
            table.setCurrentIndex(model.index(rows[0], 4))
            table.clearSelection()
            for row in rows:
                table.selectionModel().select(
                    model.index(row, 4),
                    QItemSelectionModel.SelectionFlag.Select,
                )
            QTest.keyClick(table, key)

        set_test_flags((0, 1, 2), Qt.Key.Key_1)
        set_test_flags((3, 4, 5), Qt.Key.Key_0)
        controls.apply_button.click()
        APP.processEvents()
        self.assertFalse(dialog.isVisible())
        expected_flags = ["1", "1", "1", "0", "0", "0"]
        self.assertEqual(controls.flags_frame().iloc[:, 0].tolist(), expected_flags)

        def choose_data():
            chooser = APP.activeModalWidget()
            chooser.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
            next(button for button in chooser.findChildren(QPushButton)
                 if button.text() == "Uncheck Visible").click()
            chooser.accept()

        QTimer.singleShot(0, choose_data)
        window.data_selection_action.trigger()
        APP.processEvents()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])
        expected_selection = deepcopy(applied_state(controls.state)["data_selection"])
        self.assertEqual(len(expected_selection["excluded"]), 3)
        self.assertEqual(window.result.group_plan.group_keys, ("All:1",))

        window.result_mode.setCurrentText("Final")
        APP.processEvents()
        self.assertEqual(window.result.result_mode, "final")
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])
        self.assertEqual(
            sorted(window.result.series("CD")["Raw"].dropna().tolist()),
            [11., 12., 13.],
        )
        self.assertTrue(controls.enabled.isChecked())
        self.assertEqual(controls.flags_frame().iloc[:, 0].tolist(), expected_flags)
        self.assertEqual(applied_state(controls.state)["data_selection"], expected_selection)
        self.assertEqual(window.result.group_plan.group_keys, ("All:1",))

        # Re-running and opening an analysis child must not regenerate the
        # selection or TestFlags from row counts.
        window.run_analysis()
        child = window.open_stage_workspace("final")
        try:
            self.assertEqual(len(child.participating_positions(child.model.frame())), 3)
            self.assertEqual(controls.flags_frame().iloc[:, 0].tolist(), expected_flags)
            self.assertEqual(applied_state(controls.state)["data_selection"], expected_selection)
        finally:
            child.document.force_close = True
            child.close()
            child.deleteLater()
            APP.processEvents()

        path = Path(self._documents.name) / "selection-groups-flags.mwkb"
        window.save_workbook(path)
        restored = MatchingWindow()
        try:
            restored.load_workbook(path)
            self.assertEqual(restored.result_mode.currentText().lower(), "final")
            self.assertEqual(restored.result.summary["Valid pairs"].tolist(), [3])
            self.assertEqual(restored.group_controls.flags_frame().iloc[:, 0].tolist(), expected_flags)
            self.assertTrue(restored.group_controls.enabled.isChecked())
            self.assertEqual(applied_state(restored.group_controls.state)["data_selection"],
                             expected_selection)
            self.assertEqual(restored.result.group_plan.group_keys, ("All:1",))

            reopened_child = restored.open_stage_workspace("final")
            try:
                self.assertEqual(
                    len(reopened_child.participating_positions(reopened_child.model.frame())),
                    3,
                )
            finally:
                reopened_child.document.force_close = True
                reopened_child.close()
                reopened_child.deleteLater()
                APP.processEvents()

            restored.result_mode.setCurrentText("Preview")
            APP.processEvents()
            self.assertEqual(restored.result.result_mode, "preview")
            self.assertEqual(restored.result.summary["Valid pairs"].tolist(), [3])
            self.assertEqual(restored.group_controls.flags_frame().iloc[:, 0].tolist(), expected_flags)
            self.assertTrue(restored.group_controls.enabled.isChecked())
            self.assertEqual(applied_state(restored.group_controls.state)["data_selection"],
                             expected_selection)
            self.assertEqual(restored.result.group_plan.group_keys, ("All:1",))
        finally:
            restored.document.force_close = True
            restored.close()
            restored.deleteLater()
            APP.processEvents()

    def test_pending_group_and_test_flags_survive_reopen_then_apply_on_stage_switch(self):
        from PyQt6.QtWidgets import QLineEdit, QPushButton
        from metrology_app.match_groups import applied_state

        window = self.window
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3 + ["W2"] * 3,
            "Die Seq": [1, 2, 3] * 2,
            "CD": [1., 2., 3., 4., 5., 6.],
        })
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(raw)
        final_data = raw.copy()
        final_data.loc[:, "CD"] += 10
        window.final_match_frame = final_data
        window._load_input_sheet(window.final_raw_model, final_data)
        configure_match_fixture(window)
        window.run_analysis()

        controls = window.group_controls
        controls.enabled.setChecked(True)
        controls.set_test_flags({0, 1, 2}, "1")
        controls.set_test_flags({3, 4, 5}, "0")
        self.assertTrue(controls.pending)

        def choose_data():
            chooser = APP.activeModalWidget()
            chooser.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
            next(button for button in chooser.findChildren(QPushButton)
                 if button.text() == "Uncheck Visible").click()
            chooser.accept()

        QTimer.singleShot(0, choose_data)
        window.data_selection_action.trigger()
        APP.processEvents()
        expected_flags = ["1", "1", "1", "0", "0", "0"]
        expected_selection = applied_state(controls.state)["data_selection"]

        path = Path(self._documents.name) / "pending-selection-groups-flags.mwkb"
        window.save_workbook(path)
        restored = MatchingWindow()
        try:
            restored.load_workbook(path)
            self.assertEqual(restored.group_controls.flags_frame().iloc[:, 0].tolist(), expected_flags)
            self.assertTrue(restored.group_controls.enabled.isChecked())
            self.assertTrue(restored.group_controls.pending)
            self.assertEqual(applied_state(restored.group_controls.state)["enabled"], False)
            self.assertEqual(applied_state(restored.group_controls.state)["data_selection"],
                             expected_selection)

            restored.result_mode.setCurrentText("Final")
            APP.processEvents()
            two = restored.group_controls
            self.assertFalse(two.pending)
            self.assertEqual(two.flags_frame().iloc[:, 0].tolist(), expected_flags)
            self.assertEqual(applied_state(two.state)["enabled"], True)
            self.assertEqual(applied_state(two.state)["data_selection"], expected_selection)
            self.assertEqual(restored.result.summary["Valid pairs"].tolist(), [3])
            self.assertEqual(restored.result.group_plan.group_keys, ("All:1",))
        finally:
            restored.document.force_close = True
            restored.close()
            restored.deleteLater()
            APP.processEvents()

    def test_changed_selection_columns_ask_for_a_new_selection(self):
        from PyQt6.QtWidgets import QLineEdit, QPushButton
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W2", "W3", "W4"],
                                           "Tool SN": ["P1", "P2", "P1", "P2"],
                                           "CD": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0, 0, 1, 1]}))
        window.run_analysis()

        def add_filter_row():
            dialog = APP.activeModalWidget()

            def answer_filter():
                column_filter = APP.activeModalWidget()
                column_filter.query.setText("P1")
                column_filter.accept()

            QTimer.singleShot(0, answer_filter)
            dialog.add_row("Raw Data / Tool SN")
            dialog.accept()

        QTimer.singleShot(0, add_filter_row)
        window.data_selection_action.trigger()
        self.assertEqual(window._selection_columns_missing, set())

        # Renaming the filtered column invalidates the saved filter.
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W2", "W3", "W4"],
                                           "Tool": ["P1", "P2", "P1", "P2"],
                                           "CD": [1., 2., 3., 4.]}))
        APP.processEvents()
        self.assertEqual(window._selection_columns_missing, {"Raw Data / Tool SN"})
        self.assertIn("Tool SN", window.status.text())
        self.assertFalse(window.status.isHidden())

        def reselect():
            APP.activeModalWidget().accept()

        QTimer.singleShot(0, reselect)
        window.data_selection_action.trigger()
        self.assertEqual(window._selection_columns_missing, set())

    def test_data_selection_applies_to_correlation_without_head_groups_and_can_exclude_every_row(self):
        from PyQt6.QtWidgets import QPushButton, QLineEdit
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                            "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()
        child = window.open_correlation_workspace()
        self.assertTrue(child.reference_model.document_frame().empty)
        errors = []
        def exclude_second():
            dialog = APP.activeModalWidget()
            try:
                dialog.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Uncheck Visible").click()
                dialog.accept()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, exclude_second)
        window.data_selection_action.trigger()
        self.assertEqual(errors, [])
        rows = sorted({row for values in child.correlation_page.selection["groups"].values() for row in values})
        # Only copied Raw supplies rows; Reference stays manually empty.
        self.assertEqual(rows, [0, 1, 2])
        self.assertEqual(len(child.raw_model.frame()), 6)
        self.assertEqual(len(child.participating_positions(child.raw_model.frame())), 3)
        self.assertRegex(child.reference_footer.text(), r"^\d[\d,]* rows × \d+ columns$")
        def exclude_all():
            dialog = APP.activeModalWidget()
            dialog.findChild(QLineEdit, "dataSelectionSearch").clear()
            next(b for b in dialog.findChildren(QPushButton) if b.text() == "Uncheck Visible").click()
            dialog.accept()
        QTimer.singleShot(0, exclude_all)
        window.data_selection_action.trigger()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [0])
        self.assertEqual(len(window.raw_frame), 6)
        self.assertFalse(any(child.correlation_page.selection["groups"].values()))

    def test_child_map_data_selection_context_lists_order_and_reference(self):
        from PyQt6.QtWidgets import QLineEdit, QPushButton
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W2", "W3", "W4"],
                                           "Die Seq": [1, 2, 3, 4],
                                           "CD": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0, 0, 1, 1]}))
        window.run_analysis()

        def exclude_w2():
            dialog = APP.activeModalWidget()
            dialog.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
            next(button for button in dialog.findChildren(QPushButton)
                 if button.text() == "Uncheck Visible").click()
            dialog.accept()

        QTimer.singleShot(0, exclude_w2)
        window.data_selection_action.trigger()
        child = window.open_stage_workspace("preview")
        self.assertEqual(len(child.model.frame()), 4)
        context = window.child_selection_context(child)
        self.assertEqual([name for name, _frame in context], ["Order", "Reference"])
        self.assertEqual(len(context[0][1]), 4)
        self.assertEqual(len(context[1][1]), 4)

    def test_child_scope_switch_reloads_selected_and_full_data(self):
        from PyQt6.QtWidgets import QLineEdit, QPushButton
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                           "Die Seq": [1, 2, 3] * 2,
                                           "CD": [1., 2., 3.] * 2}))
        configure_match_fixture(window)
        window.run_analysis()

        def exclude_w2():
            dialog = APP.activeModalWidget()
            dialog.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
            next(button for button in dialog.findChildren(QPushButton)
                 if button.text() == "Uncheck Visible").click()
            dialog.accept()

        QTimer.singleShot(0, exclude_w2)
        window.data_selection_action.trigger()
        child = window.open_stage_workspace("preview")
        self.assertEqual(len(child.model.frame()), 6)
        self.assertEqual(len(child.participating_positions(child.model.frame())), 3)
        self.assertTrue(child.workbook_selection_action.isChecked())

        child.full_data_action.trigger()
        APP.processEvents()
        self.assertEqual(len(child.model.frame()), 6)
        self.assertFalse(child._workbook_selection_applies)

        child.workbook_selection_action.trigger()
        APP.processEvents()
        self.assertEqual(len(child.model.frame()), 6)
        self.assertEqual(len(child.participating_positions(child.model.frame())), 3)
        self.assertTrue(child._workbook_selection_applies)

    def test_excluded_record_stays_excluded_after_source_identity_edit_and_undo(self):
        from PyQt6.QtWidgets import QPushButton, QLineEdit
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                            "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()
        def exclude():
            dialog = APP.activeModalWidget()
            dialog.findChild(QLineEdit, "dataSelectionSearch").setText("W2")
            next(b for b in dialog.findChildren(QPushButton) if b.text() == "Uncheck Visible").click()
            dialog.accept()
        QTimer.singleShot(0, exclude)
        window.data_selection_action.trigger()
        window.raw_model.setData(window.raw_model.index(4, 0), "W2 renamed")
        window.run_analysis()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])
        window.raw_model.undo.undo()
        window.run_analysis()
        self.assertEqual(window.result.summary["Valid pairs"].tolist(), [3])

    def test_user_can_create_combined_group_and_automatically_plot_its_new_card(self):
        from PyQt6.QtWidgets import QDialog, QTreeWidget
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3 + ["W3"] * 3,
                            "Die Seq": [1, 2, 3] * 3, "CD": [1., 2., 3.] * 3})
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14., 100., 120., 140.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 3 + [1] * 3 + [2] * 3}))
        window.run_analysis()
        errors = []
        def create():
            dialog = APP.activeModalWidget()
            try:
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "Add").click()
                dialog.findChild(QTreeWidget, "combinedGroupsList").currentItem().setText(0, "Heads A+B")
                members = dialog.findChild(QTreeWidget, "combinedGroupMembers")
                members.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
                members.topLevelItem(1).setCheckState(0, Qt.CheckState.Checked)
                dialog.accept()
            except Exception as error:
                errors.append(error)
                dialog.reject()
        QTimer.singleShot(0, create)
        window.manage_groups_action.trigger()
        self.assertEqual(errors, [])
        page = window.group_plot_page
        key = next(key for key in page.scopes if page.scope_label(key) == "Heads A+B")
        overview = window.plot_groups["CD"]["plots"]["trend"]
        self.assertEqual([label for _, _, label in overview._group_tick_data[1]],
                         ["TestFlag 0", "TestFlag 1", "TestFlag 2"])
        self.assertEqual([label for _, label in overview._combined_group_axis._tickLevels[0]],
                         ["Heads A+B"])
        self.assertEqual(len(overview.listDataItems()[0].xData), len(raw))
        page.use_group_card.setChecked(True)
        trend = page.plot_groups[(key, "CD")]["plots"]["trend"]
        self.assertEqual([label for _, _, label in trend._group_tick_data[1]],
                         ["TestFlag 0", "TestFlag 1"])
        self.assertEqual([label for _, label in trend._combined_group_axis._tickLevels[0]],
                         ["Heads A+B"])
        values = [float(value) for curve in trend.listDataItems()
                  if curve.name() == "PMISH" or curve.name() is None for value in curve.yData]
        self.assertEqual(values, [5.5, 8., 10.5, 5.5, 8., 10.5])
        self.assertEqual(page.plot_groups[(key, "CD")]["plots"]["bias"].listDataItems()[0].opts["connect"], "finite")
        self.assertNotAlmostEqual(page.plot_groups[(key, "CD")]["result"].card("CD").slope,
                                  window.result.card("CD").slope)
        self.assertEqual(set(page.plot_groups), {("All:0", "CD"), ("All:1", "CD"), ("All:2", "CD"), (key, "CD")})

    def test_group_plots_reuses_plot_blocks_and_switches_local_or_overall_card(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                            "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 3 + [1] * 3}))
        window.run_analysis()
        page = window.group_plot_page
        self.assertEqual(window.results_tabs.tabText(window.results_tabs.indexOf(page)), "Group plots")
        self.assertFalse(window.group_settings_dialog.isAncestorOf(page.use_group_card))
        self.assertTrue(page.isAncestorOf(page.use_group_card))
        self.assertNotIn("all", page.scopes)
        block = page.plot_groups[("All:0", "CD")]
        trend = block["plots"]["trend"]
        def drawn_values():
            return [float(value) for curve in trend.listDataItems()
                    if curve.name() == "PMISH" for value in curve.yData]
        self.assertEqual(drawn_values(), [5.5, 8., 10.5])
        page.use_group_card.setChecked(True)
        block = page.plot_groups[("All:0", "CD")]
        trend = block["plots"]["trend"]
        self.assertEqual(drawn_values(), [3., 5., 7.])
        self.assertEqual(block["plots"]["bias"].listDataItems()[0].yData.tolist(), [0., 0., 0.])
        self.assertIsNone(block["plots"]["match"].getPlotItem().legend)
        window.resize(1180, 900)
        window.show()
        APP.processEvents()
        self.assertEqual(trend.title_label.toolTip(), trend._scope_title)
        self.assertLessEqual(QFontMetrics(trend.title_label.font()).horizontalAdvance(trend.title_label.text()),
                             max(40, trend.width() - 2 * trend.card_checkbox.width() - 100))
        area = block["plot_area"]
        area.moveDock(area.docks["bias"], "bottom", area.docks["trend"])
        self.assertTrue(block["card"].isAncestorOf(block["plots"]["bias"]))
        trend.card_checkbox.setChecked(False)
        page.use_group_card.setChecked(False)
        self.assertFalse(trend.card_checkbox.isChecked())
        window.restore_workspace(window.workspace_snapshot())
        page = window.group_plot_page
        self.assertFalse(page.use_group_card.isChecked())
        restored = page.plot_groups[("All:0", "CD")]
        self.assertFalse(restored["plots"]["trend"].card_checkbox.isChecked())
        self.assertTrue(restored["card"].isAncestorOf(restored["plots"]["bias"]))
        window.result_mode.setCurrentText("Final")
        window.set_raw_frame(raw)
        window.run_analysis()
        window.results_tabs.setCurrentWidget(page)
        APP.processEvents()
        final_block = page.plot_groups[("All:0", "CD")]
        self.assertEqual(final_block["trend_card_key"][0], "final")
        self.assertFalse(final_block["plots"]["trend"].card_checkbox.isChecked())
        self.assertEqual(final_block["plots"]["bias"].listDataItems()[0].yData.tolist(), [-2., -3., -4.])

    def test_single_wafer_points_link_to_rows_and_checked_rows_have_local_plot_blocks(self):
        window = self.window
        reference = pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]})
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                            "PAD Name": ["ARRAY"] * 6, "Lot ID": ["L1"] * 6,
                            "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2})
        window.set_reference_frame(reference)
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()
        window.resize(1180, 900)
        window.results_tabs.setCurrentIndex(1)
        window.show()
        APP.processEvents()
        group = window.plot_groups["CD"]
        self.assertEqual(group["wafer_model"].frame.columns[0], "Draw")
        self.assertEqual(group["wafer_view"].columnWidth(1), 320)
        window._resize_results_for_plot_groups()
        APP.processEvents()
        QTest.qWait(20)
        view = group["wafer_view"]
        self.assertEqual(view.height(), 280)
        table_position = view.mapTo(group["wafer_card"], QPoint())
        plot_position = group["wafer_plot_area"].mapTo(group["wafer_card"], QPoint())
        self.assertEqual(table_position.y(), plot_position.y())
        self.assertGreater(plot_position.x(), table_position.x() + view.width())
        self.assertEqual(view.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        for key in ("wafer_r2", "wafer_slope"):
            view.clearSelection()
            plot = group[key]
            self.assertGreaterEqual(plot.width(), 200)
            self.assertEqual(plot.height(), 280)
            curve = plot.listDataItems()[0]
            point = curve.scatter.points()[1]
            position = plot.mapFromScene(curve.scatter.mapToScene(point.pos()))
            QTest.mouseClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=position)
            self.assertEqual(group["wafer_view"].currentIndex().row(), 1)
            self.assertEqual(group["wafer_selected_row"], 1)
            self.assertEqual([point.pos().x() for point in group["wafer_highlights"][key].points()], [1.])
        model = group["wafer_model"]
        self.assertTrue(model.setData(model.index(0, model.frame.columns.get_loc("Draw")), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
        APP.processEvents()
        detail = next(iter(group["wafer_details"].values()))
        self.assertGreater(detail["card"].mapTo(group["wafer_card"], QPoint()).y(),
                           group["wafer_r2"].mapTo(group["wafer_card"], QPoint()).y() + 280)
        self.assertGreaterEqual(group["wafer_card"].height(),
                                detail["card"].mapTo(group["wafer_card"], QPoint()).y() + detail["card"].height())
        self.assertEqual(len(detail["result"].series("CD")), 3)
        self.assertAlmostEqual(detail["result"].card("CD").slope, 2.)
        self.assertIsNone(detail["plots"]["match"].getPlotItem().legend)
        trend = detail["plots"]["trend"]
        pmish = next(curve for curve in trend.listDataItems() if curve.name() == "PMISH")
        self.assertEqual(pmish.yData.tolist(), [3., 5., 7.])
        for key in ("trend", "bias"):
            detail["plots"][key].getViewBox().autoRange()
            self.assertEqual(detail["plots"][key].getViewBox().viewRange()[0], [.5, 3.5])
        cell = window.mapping_table.cellWidget(0, 10)
        cell.findChild(QDoubleSpinBox).setValue(.75)
        cell.findChild(QCheckBox).setChecked(True)
        self.assertEqual(sorted(line.value() for line in detail["plots"]["bias"]._bias_limit_lines), [-.75, .75])
        detail["plot_area"].moveDock(detail["plot_area"].docks["bias"], "bottom", detail["plot_area"].docks["trend"])
        self.assertTrue(group["wafer_card"].isAncestorOf(detail["plots"]["bias"]))
        saved_layout = detail["plot_area"].saveState()
        state = window.workspace_snapshot()
        window.restore_workspace(state)
        restored = next(iter(window.plot_groups["CD"]["wafer_details"].values()))
        restored_layout = restored["plot_area"].saveState()
        self.assertEqual(restored_layout["main"][1][1][0], "vertical")
        self.assertEqual([node[1] for node in restored_layout["main"][1][1][1]], ["trend", "bias"])
        old_sizes, sizes = saved_layout["main"][2]["sizes"], restored_layout["main"][2]["sizes"]
        self.assertAlmostEqual(sizes[0] / sum(sizes), old_sizes[0] / sum(old_sizes), places=2)
        group = window.plot_groups["CD"]
        model = group["wafer_model"]
        self.assertTrue(model.setData(model.index(0, model.frame.columns.get_loc("Draw")), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole))
        self.assertEqual(group["wafer_details"], {})
        window.result_mode.setCurrentText("Final")
        window.set_raw_frame(raw)
        window.run_analysis()
        group = window.plot_groups["CD"]
        model = group["wafer_model"]
        model.setData(model.index(0, model.frame.columns.get_loc("Draw")), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        detail = next(iter(group["wafer_details"].values()))
        self.assertFalse(detail["plots"]["trend"].card_checkbox.isChecked())
        self.assertEqual(detail["plots"]["bias"].listDataItems()[0].yData.tolist(), [-2., -3., -4.])
        self.assertEqual([text for _, text in detail["plots"]["trend"].getAxis("bottom")._tickLevels[0]], ["1", "2", "3"])
        detail["plots"]["trend"].card_checkbox.setChecked(True)
        self.assertEqual(detail["plots"]["bias"].listDataItems()[0].yData.tolist(), [-2., -3., -4.])

    def test_trend_plots_share_parameter_title_y_label_and_off_frame_legend(self):
        """Every Trend names the mapped Parameter and keeps the legend off the data."""
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                            "PAD Name": ["ARRAY"] * 6, "Lot ID": ["L1"] * 6,
                            "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True, "mark_enabled": False},
                                      pd.DataFrame({"TestFlag": [0] * 6}))
        window.run_analysis()
        window.resize(1180, 900)
        window.show()
        APP.processEvents()

        trends = {
            "all parameter plots": window.plot_groups["CD"]["plots"]["trend"],
            "group plots": window.group_plot_page.plot_groups[("All:0", "CD")]["plots"]["trend"],
        }
        model = window.plot_groups["CD"]["wafer_model"]
        model.setData(model.index(0, model.frame.columns.get_loc("Draw")),
                      Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        APP.processEvents()
        detail = next(iter(window.plot_groups["CD"]["wafer_details"].values()))
        trends["single-wafer detail"] = detail["plots"]["trend"]

        for surface, trend in trends.items():
            with self.subTest(surface=surface):
                for curve in trend.listDataItems():
                    self.assertEqual(curve.opts["symbol"], "o")
                    self.assertEqual(curve.opts["symbolSize"], 6)
                    self.assertEqual(curve.opts["pen"].style(), Qt.PenStyle.SolidLine)
                    self.assertEqual(curve.opts["pen"].widthF(), 2.5)
                self.assertEqual(trend.getAxis("left").labelText, "CD")
                self.assertTrue(trend.getAxis("left").label.isVisible())
                self.assertEqual(trend.title_label.text(), "CD")
                self.assertEqual(
                    sorted(curve.name() for curve in trend.listDataItems()),
                    ["KLA", "PMISH"],
                )
                legend = trend.getPlotItem().legend
                self.assertIsNotNone(legend)
                self.assertIsNot(legend.parentItem(), trend.getViewBox())
                self.assertLessEqual(
                    legend.sceneBoundingRect().bottom(),
                    trend.getViewBox().sceneBoundingRect().top() + 1,
                    "legend must stay above the plot frame",
                )
                for checked in (False, True):
                    trend.card_checkbox.setChecked(checked)
                    APP.processEvents()
                    title_rect = trend.title_label.geometry()
                    legend_top = trend.mapFromScene(legend.sceneBoundingRect().topLeft()).y()
                    self.assertLessEqual(title_rect.bottom(), legend_top,
                                         "Trend title and legend need separate header rows after Card toggles")

    def test_all_match_trends_use_parameter_titles_and_instrument_legends(self):
        """Trends label the Reference curve with the selected match type."""
        window = self.window
        reference = pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]})
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3, "Die Seq": [1, 2, 3] * 2,
                            "CD": [1., 2., 3.] * 2})
        flags = pd.DataFrame({"TestFlag": [0] * 3 + [1] * 3})
        for match_type in ("KLA", "NOVA", "TEM", "PMISH"):
            for grouped in (False, True):
                with self.subTest(match_type=match_type, grouped=grouped):
                    window.match_type.setCurrentText(match_type)
                    window.result_mode.setCurrentText("Preview")
                    window.set_reference_frame(reference)
                    window.set_raw_frame(raw)
                    configure_match_fixture(window)
                    window.group_controls.restore(
                        {"enabled": grouped and match_type != "TEM",
                         "mark_enabled": False}, flags)
                    window.run_analysis()
                    APP.processEvents()
                    trend = window.plot_groups["CD"]["plots"]["trend"]
                    self.assertEqual(trend.title_label.text(), "CD")
                    self.assertEqual(trend.getAxis("left").labelText, "CD")
                    self.assertEqual(
                        sorted(curve.name() for curve in trend.listDataItems()),
                        sorted(["PMISH (Reference)" if match_type == "PMISH" else match_type, "PMISH"]),
                    )

    def test_raw_legend_menu_updates_existing_pmish_match_plots_and_reopens(self):
        from PyQt6.QtWidgets import QInputDialog
        from metrology_app.workbook_startup import WorkbookStartupDialog

        window = self.window
        startup = WorkbookStartupDialog(new=True)
        self.addCleanup(startup.deleteLater)
        startup.match_type.setCurrentText("PMISH")
        self.assertEqual(startup.settings()["match_type"], "PMISH")
        window.match_type_actions["PMISH"].trigger()
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7., 8., 11., 14.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 3,
                                          "Die Seq": [1, 2, 3] * 2, "CD": [1., 2., 3.] * 2}))
        configure_match_fixture(window)
        window.group_controls.restore({"enabled": True}, pd.DataFrame({"TestFlag": [0] * 6}))
        window.run_analysis()
        blocks = [window.plot_groups["CD"], window.group_plot_page.plot_groups[("All:0", "CD")]]
        trend = blocks[0]["plots"]["trend"]
        curves = trend.listDataItems()
        self.assertEqual({curve.name() for curve in curves}, {"PMISH", "PMISH (Reference)"})
        with patch.object(QInputDialog, "getText", return_value=("Source CD", True)):
            window.raw_legend_action.trigger()
        self.assertEqual(trend.listDataItems(), curves)
        for block in blocks:
            plot = block["plots"]["trend"]
            self.assertEqual({entry.text for _, entry in plot.getPlotItem().legend.items}, {"Source CD", "PMISH"})
            self.assertEqual(block["plots"]["match"].getAxis("bottom").labelText, "Source CD")
        window.match_statistics_page.render()
        mean = window.match_statistics_page.plots_by_parameter["CD"][0]
        self.assertEqual({entry.text for _, entry in mean.getPlotItem().legend.items}, {"Source CD", "Reference"})

        reopened = MatchingWindow()
        self.addCleanup(reopened.deleteLater)
        self.addCleanup(reopened.close)
        path = window.save_workbook(Path(self._documents.name) / "pmish.mwkb")
        reopened.load_workbook(path)
        self.assertTrue(reopened.match_type_actions["PMISH"].isChecked())
        plot = reopened.plot_groups["CD"]["plots"]["trend"]
        self.assertEqual({curve.name() for curve in plot.listDataItems()}, {"Source CD", "PMISH"})
        with patch.object(QInputDialog, "getText", return_value=("", True)):
            reopened.raw_legend_action.trigger()
        self.assertEqual({curve.name() for curve in plot.listDataItems()}, {"PMISH", "PMISH (Reference)"})

    def test_single_wafer_matrix_follows_applied_group_order_and_keeps_draw_with_wafer(self):
        window = self.window
        source_order = ["W9", "W7", "W2", "W3"]
        raw = pd.DataFrame({"Wafer ID": np.repeat(source_order, 3),
                            "Die Seq": [1, 2, 3] * 4, "CD": [1., 2., 3.] * 4})
        window.set_reference_frame(pd.DataFrame({
            "CD Reference": [2., 4., 6., 3., 6., 9., 4., 8., 12., 5., 10., 15.],
        }))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()
        group = window.plot_groups["CD"]
        model = group["wafer_model"]
        self.assertEqual(model.frame["Wafer"].tolist(), source_order)
        self.assertTrue(model.setData(model.index(0, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))

        state = {"enabled": True, "group_order": ["All:0", "All:1"], "trend_order": "original"}
        flags = pd.DataFrame({"TestFlag": [1] * 3 + [0] * 3 + [1] * 3 + [0] * 3})
        window.group_controls.restore(state, flags)
        window.run_analysis()
        group = window.plot_groups["CD"]
        frame = group["wafer_model"].frame
        self.assertEqual(frame["Wafer"].tolist(), ["W7", "W3", "W9", "W2"])
        self.assertEqual(frame["Row"].tolist(), [1, 2, 3, 4])
        self.assertEqual(frame.loc[frame["Draw"], "Wafer"].tolist(), ["W9"])
        slope = group["wafer_slope"].listDataItems()[0]
        np.testing.assert_allclose(slope.yData, [3., 5., 2., 4.])
        self.assertEqual(tuple(slope.scatter._selection_rows), (
            (3, 4, 5), (9, 10, 11), (0, 1, 2), (6, 7, 8),
        ))
        detail = group["wafer_details"]["W9"]
        self.assertEqual(detail["source_raw"]["Wafer ID"].tolist(), ["W9"] * 3)
        self.assertEqual(detail["source_reference"]["CD Reference"].astype(float).tolist(), [2., 4., 6.])
        statistics = window.match_statistics_page
        statistics.render()
        ticks = statistics.plots_by_parameter["CD"][0].getAxis("bottom").ticks
        self.assertEqual([label for _, label in ticks], ["3", "1", "4", "2"])

        state["group_order"].reverse()
        window.group_controls.restore(state, flags)
        window.run_analysis()
        frame = window.plot_groups["CD"]["wafer_model"].frame
        self.assertEqual(frame["Wafer"].tolist(), ["W9", "W2", "W7", "W3"])
        self.assertEqual(frame.loc[frame["Draw"], "Wafer"].tolist(), ["W9"])

        state["enabled"] = False
        window.group_controls.restore(state, flags)
        window.run_analysis()
        self.assertEqual(window.plot_groups["CD"]["wafer_model"].frame["Wafer"].tolist(), source_order)

    def test_single_wafer_table_shows_applied_group_membership_after_filtering(self):
        from metrology_app.match_groups import row_ids
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W0"] * 3 + ["W1"] * 3 + ["W2"] * 3,
                            "Lot ID": ["L1"] * 9, "PAD Name": ["ARRAY"] * 9,
                            "Die Seq": [1, 2, 3] * 3, "CD": [1., 2., 3.] * 3})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3., 5., 7.] * 3}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        flags = pd.DataFrame({"TestFlag": [7, 7, 7, 7, 7, 8, 8, 8, 8]})
        state = {"enabled": True, "head_names": {"7": "Optical A", "8": "Optical B"},
                 "new_rows": row_ids(raw)[4:],
                 "filters": [{"table": "raw", "column": "Wafer ID", "values": ["W1", "W2"]}]}
        window.group_controls.restore(state, flags)
        window.run_analysis()
        model = window.plot_groups["CD"]["wafer_model"]
        self.assertEqual(model.frame.columns.tolist(),
                         ["Draw", "Wafer", "Group", "Row", "Slope", "Intercept", "R²", "Valid pairs"])
        self.assertEqual(model.frame['Row'].tolist(), [1, 2])
        self.assertEqual(model.data(model.index(0, 2)),
                         "Mixed: Old Optical A / New Optical A / New Optical B")
        self.assertEqual(model.data(model.index(1, 2)), "New Optical B")
        self.assertEqual(model.data(model.index(0, 2), Qt.ItemDataRole.ToolTipRole),
                         "Mixed: Old Optical A / New Optical A / New Optical B")
        state["filters"] = [{"table": "order", "column": "Group", "values": ["New Optical B"]}]
        window.group_controls.restore(state, flags)
        window.run_analysis()
        model = window.plot_groups["CD"]["wafer_model"]
        self.assertEqual(model.frame["Group"].tolist(), ["New Optical B", "New Optical B"])
        state["enabled"] = False
        state["mark_enabled"] = False
        state["filters"] = []
        window.group_controls.restore(state, flags)
        window.run_analysis()
        model = window.plot_groups["CD"]["wafer_model"]
        self.assertEqual(model.frame["Group"].tolist(), ["Not grouped"] * 3)

    def test_invalid_plot_layout_does_not_replace_the_open_workbook(self):
        window = self.window
        window.set_reference_frame(self.reference())
        window.set_raw_frame(self.raw())
        configure_match_fixture(window)
        result = window.run_analysis()
        snapshot = window.workspace_snapshot()
        snapshot.states["match_ui"]["plot_layouts"] = {"preview": {"CD_Bot": {
            "match|trend|bias": {"main": ["dock", "unknown", {}], "float": []}}}}
        with self.assertRaisesRegex(ValueError, "plot"):
            window.restore_workspace(snapshot)
        self.assertIs(window.result, result)
        self.assertEqual(tuple(window.plot_groups), ("CD_Bot", "SPA"))

    def test_plot_docking_stays_with_parameter_and_survives_refresh_and_wkb(self):
        window = self.window
        window.set_reference_frame(self.reference())
        window.set_raw_frame(self.raw())
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.run_analysis()
        window.resize(1600, 900)
        window.show()
        APP.processEvents()
        group = window.plot_groups["CD_Bot"]
        area = group["plot_area"]
        area.moveDock(area.docks["bias"], "bottom", area.docks["trend"])
        area.moveDock(area.docks["bias-percent"], "right", area.docks["bias"])
        APP.processEvents()
        state = area.saveState()
        data = window.result.series("CD_Bot").copy()
        window.percent_bias.setChecked(False)
        window.run_analysis()
        APP.processEvents()
        self.assertLess(window.plot_groups["CD_Bot"]["plot_area"].height(), 500)
        window.percent_bias.setChecked(True)
        window.run_analysis()
        APP.processEvents()
        self.assertEqual(window.plot_groups["CD_Bot"]["plot_area"].saveState(), state)
        window.result_mode.setCurrentText("Final")
        window.set_raw_frame(self.raw())
        window.run_analysis()
        APP.processEvents()
        self.assertLess(window.plot_groups["CD_Bot"]["plot_area"].height(), 500)
        window.result_mode.setCurrentText("Preview")
        window.run_analysis()
        APP.processEvents()
        self.assertEqual(window.plot_groups["CD_Bot"]["plot_area"].saveState(), state)
        window.move_parameter("SPA", "CD_Bot", before=True)
        window.run_analysis()
        APP.processEvents()
        area = window.plot_groups["CD_Bot"]["plot_area"]
        self.assertEqual(area.saveState(), state)
        self.assertTrue(window.plot_groups["CD_Bot"]["card"].isAncestorOf(area))
        pd.testing.assert_frame_equal(window.result.series("CD_Bot"), data)
        with tempfile.TemporaryDirectory() as folder:
            path = window.save_workbook(Path(folder) / "plot-layout.mwkb")
            self.assertFalse(window.document.has_changes())
            reopened = MatchingWindow()
            reopened.document.confirm_close = lambda: True
            try:
                reopened.load_workbook(path)
                reopened.resize(1600, 900)
                reopened.show()
                APP.processEvents()
                restored = reopened.plot_groups["CD_Bot"]["plot_area"]
                self.assertEqual(restored.saveState()["main"][0], "horizontal")
                trend = reopened.plot_groups["CD_Bot"]["plots"]["trend"]
                bias = reopened.plot_groups["CD_Bot"]["plots"]["bias"]
                self.assertGreater(bias.mapTo(restored, QPoint()).y(), trend.mapTo(restored, QPoint()).y())
                self.assertEqual(reopened.parameter_order(), ("SPA", "CD_Bot"))
                self.assertFalse(reopened.document.has_changes())
                restored.moveDock(restored.docks["bias"], "right", restored.docks["trend"])
                self.assertTrue(reopened.document.has_changes())
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_bias_plot_can_copy_its_data_as_one_pasteable_column(self):
        from metrology_app.sheet import clipboard_rows

        window = self.window
        window.result_mode.setCurrentText("Final")
        window.set_reference_frame(pd.DataFrame({"CD Reference": ["0", "5", "10"]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"] * 3, "Die Seq": [1, 2, 3],
                                           "CD": ["1", "6", "12"]}))
        configure_match_fixture(window)
        window.percent_bias.setChecked(True)
        window.run_analysis()

        for key, expected in (
            ("bias", [["CD Bias"], ["1.0"], ["1.0"], ["2.0"]]),
            ("bias-percent", [["CD Bias %"], [""], ["20.0"], ["20.0"]]),
        ):
            chart = window.plot_groups["CD"]["plots"][key]
            menu = chart.getViewBox().getMenu(None)
            menu.aboutToShow.emit()
            action = next(action for action in menu.actions() if action.text() == "Copy Data Column")
            self.assertTrue(action.isEnabled())
            action.trigger()
            self.assertEqual(clipboard_rows(APP.clipboard().text()), expected)

    def test_parameter_mapping_unit_updates_bias_and_survives_reopen(self):
        window = self.window
        window.set_reference_frame(self.reference(), "Clipboard")
        window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(window)
        window.run_analysis()

        def unit_picker(owner):
            table = owner.mapping_table
            column = next(i for i in range(table.columnCount())
                          if table.horizontalHeaderItem(i).text() == "Unit")
            self.assertEqual(table.horizontalHeader().visualIndex(column), 4)
            return table.cellWidget(0, column)

        picker = unit_picker(window)
        self.assertEqual(picker.currentData(), None)
        self.assertEqual([picker.itemData(i) for i in range(picker.count())],
                         [None, "nm", "Å", "degree"])
        before = window.result.series("CD_Bot")["Bias"].copy()
        picker.setCurrentIndex(picker.findData("Å"))
        self.assertEqual(window.mapping_table.cellWidget(0, 10).findChild(QDoubleSpinBox).suffix(), " Å")
        window.run_analysis()
        self.assertEqual(window.result.summary["Bias unit"].tolist(), ["Å", "nm"])
        self.assertEqual(window.plot_groups["CD_Bot"]["plots"]["bias"].getAxis("left").labelText, "Bias (Å)")
        pd.testing.assert_series_equal(before, window.result.series("CD_Bot")["Bias"])
        with tempfile.TemporaryDirectory() as folder:
            from openpyxl import load_workbook

            from tests.test_export_source_layout import title_text

            report = load_workbook(window.export_excel(Path(folder) / "units.xlsx"))
            try:
                labels = {title_text(chart.y_axis.title)
                          for chart in report["Match Original (WO Card)"]._charts}
                self.assertTrue({"Bias (Å)", "Bias (nm)"} <= labels)
            finally:
                report.close()
            path = window.save_workbook(Path(folder) / "units.mwkb")
            reopened = MatchingWindow()
            reopened.document.force_close = True
            try:
                reopened.load_workbook(path)
                self.assertEqual(unit_picker(reopened).currentData(), "Å")
                self.assertEqual(reopened.result.summary["Bias unit"].tolist(), ["Å", "nm"])
            finally:
                reopened.close()
                reopened.deleteLater()

    def test_bias_limit_updates_mapping_count_without_redrawing_and_reopens(self):
        window = self.window
        window.match_type.setCurrentText("TEM")
        window.set_reference_frame(pd.DataFrame({"CD Reference": [10., 20., 30., 40.],
                                                 "SPA Reference": [10., 20., 30., 40.]}))
        raw = pd.DataFrame({"CD": [10.5, 19.5, 30.6, 39.4], "SPA": [10.5, 19.5, 30.6, 39.4]})
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.result_mode.setCurrentText("Final")
        window.set_raw_frame(raw)
        window.percent_bias.setChecked(True)
        window.run_analysis()
        self.assertEqual(window.mapping_table.horizontalHeaderItem(10).text(), "Bias limit ±")
        self.assertEqual(window.mapping_table.item(0, 11).text(), "2")
        self.assertIn("0.5 nm", window.mapping_table.item(0, 11).toolTip())
        cell = window.mapping_table.cellWidget(0, 10)
        limit = cell.findChild(QDoubleSpinBox)
        show = cell.findChild(QCheckBox)
        other_limit = window.mapping_table.cellWidget(1, 10).findChild(QDoubleSpinBox)
        self.assertFalse(show.isChecked())
        bias_plot = window.plot_groups["CD"]["plots"]["bias"]
        def red_lines(plot):
            return [item for item in plot.getPlotItem().items
                    if isinstance(item, pg.InfiniteLine) and item.pen.color().name() == "#dc2626"]
        self.assertEqual(red_lines(bias_plot), [])
        show.setChecked(True)
        self.assertEqual(sorted(line.value() for line in red_lines(bias_plot)), [-.5, .5])
        self.assertTrue(all(line.pen.style() == Qt.PenStyle.DashLine for line in red_lines(bias_plot)))
        self.assertEqual(red_lines(window.plot_groups["CD"]["plots"]["bias-percent"]), [])
        result = window.result
        curves = tuple(window.plot_groups["CD"]["plots"]["trend"].listDataItems())
        limit.setValue(.75)
        self.assertEqual(window.mapping_table.item(0, 11).text(), "0")
        self.assertEqual(window.mapping_table.item(1, 11).text(), "2")
        self.assertEqual(other_limit.value(), .5)
        self.assertEqual(sorted(line.value() for line in red_lines(bias_plot)), [-.75, .75])
        self.assertIs(window.result, result)
        self.assertEqual(tuple(window.plot_groups["CD"]["plots"]["trend"].listDataItems()), curves)
        self.assertEqual(window.summary_model.frame["Bias limit"].tolist(), [.75, .5])
        show.setChecked(False)
        self.assertEqual(red_lines(bias_plot), [])
        show.setChecked(True)
        with tempfile.TemporaryDirectory() as folder:
            path = window.save_workbook(Path(folder) / "bias-limit.mwkb")
            self.assertFalse(window.document.has_changes())
            limit.setValue(.125)
            self.assertTrue(window.document.has_changes())
            restored = MatchingWindow()
            restored.document.confirm_close = lambda: True
            try:
                restored.load_workbook(path)
                restored_cell = restored.mapping_table.cellWidget(0, 10)
                self.assertEqual(restored_cell.findChild(QDoubleSpinBox).value(), .75)
                self.assertTrue(restored_cell.findChild(QCheckBox).isChecked())
                self.assertEqual(restored.mapping_table.item(0, 11).text(), "0")
                self.assertEqual(sorted(line.value() for line in red_lines(restored.plot_groups["CD"]["plots"]["bias"])), [-.75, .75])
            finally:
                restored.close()
                restored.deleteLater()
                APP.processEvents()

    def setUp(self):
        self._recent_patchers = (
            patch(
                "metrology_app.matching_window.recent_wkb_paths",
                return_value=(),
            ),
            patch(
                "metrology_app.matching_window.remember_recent_wkb",
                side_effect=lambda path: (Path(path).resolve(),),
            ),
            patch(
                "metrology_app.matching_window.forget_recent_wkb",
                return_value=(),
            ),
        )
        for patcher in self._recent_patchers:
            patcher.start()
        self.window = MatchingWindow()
        self._documents = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()
        for patcher in reversed(self._recent_patchers):
            patcher.stop()
        self._documents.cleanup()

    def save_child_and_close(self, child):
        """An explicit Save decision replaces the old silent close-and-save."""
        if self.window.workbook_path is None:
            self.window.save_workbook(Path(self._documents.name) / "workspace.mwkb")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Save):
            self.assertTrue(child.close())

    def reference(self):
        return pd.DataFrame({
            "Wafer ID": ["W1", "W2", "W3"],
            "CD_Bot Reference": [12.0, 22.0, 32.0],
            "SPA Reference": [5.0, 7.0, 9.0],
        })

    def raw(self):
        return pd.DataFrame({
            "Wafer ID": ["W1", "W2", "W3"],
            "CD_Bot": [1.0, 2.0, 3.0],
            "SPA": [2.0, 3.0, 4.0],
        })

    def test_reference_and_raw_inputs_are_editable_spreadsheet_grids(self):
        self.assertIsInstance(self.window.reference_model, SheetModel)
        self.assertIsInstance(self.window.raw_model, SheetModel)
        self.assertIsInstance(self.window.reference_view, SheetView)
        self.assertIsInstance(self.window.raw_view, SheetView)
        self.assertGreaterEqual(self.window.reference_model.rowCount(), 100)
        self.assertGreaterEqual(self.window.reference_model.columnCount(), 26)
        self.assertGreaterEqual(self.window.raw_model.rowCount(), 100)
        self.assertGreaterEqual(self.window.raw_model.columnCount(), 26)

        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        self.window.reference_model.setData(
            self.window.reference_model.index(1, 1),
            "14.5",
        )
        self.window.raw_model.setData(
            self.window.raw_model.index(1, 1),
            "1.5",
        )

        self.assertEqual(self.window.reference_frame.iloc[0, 1], "14.5")
        self.assertEqual(self.window.raw_frame.iloc[0, 1], "1.5")
        self.assertIsNone(self.window.result)

        self.window.raw_model.undo.undo()
        self.assertEqual(self.window.raw_frame.iloc[0, 1], "1.0")

    def test_mapping_follows_header_and_values_pasted_together(self):
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [3, 5, 7]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W"] * 3, "CD": [1, 2, 3]}))
        configure_match_fixture(window)
        window.run_analysis()
        model = window.raw_view.model()
        model.paste_cells({(0, 1): "Depth", (1, 1): "1.00"}, bounds=(0, 1, 1, 1))
        self.assertEqual(window._mapping_state()[0]["raw_column"], "Depth")
        window.raw_model.undo.undo()
        self.assertEqual(window._mapping_state()[0]["raw_column"], "CD")
        window.raw_model.undo.redo()
        self.assertEqual(window._mapping_state()[0]["raw_column"], "Depth")
        window.run_analysis()
        self.assertIsNotNone(window.result)

    def test_editable_match_tables_offer_auto_rename_for_duplicate_headers(self):
        duplicate = pd.DataFrame(
            [["W1", "1", "2"], ["W2", "3", "4"]],
            columns=["Wafer ID", "DP", "DP"],
        )
        self.window.reference_model.load(duplicate)
        self.window.raw_model.load(duplicate)
        APP.processEvents()

        for banner in (
            self.window.reference_duplicate_banner,
            self.window.raw_duplicate_banner,
        ):
            self.assertFalse(banner.isHidden())
            self.assertGreaterEqual(banner.minimumHeight(), 44)
            self.assertEqual(banner.button.text(), "Auto rename")

        before = {
            key: value for key, value in self.window.reference_model.cells.items()
            if key[0] > 0
        }
        self.window.reference_duplicate_banner.button.click()
        APP.processEvents()
        self.assertEqual(
            self.window.reference_model.headers(), ["Wafer ID", "DP", "DP_1"]
        )
        self.assertEqual(
            {key: value for key, value in self.window.reference_model.cells.items()
             if key[0] > 0},
            before,
        )
        self.assertTrue(self.window.reference_duplicate_banner.isHidden())

        self.window.result_mode.setCurrentText("Final")
        self.window.final_raw_model.load(duplicate)
        APP.processEvents()
        self.assertFalse(self.window.raw_duplicate_banner.isHidden())
        self.window.raw_duplicate_banner.button.click()
        APP.processEvents()
        self.assertEqual(
            self.window.final_raw_model.headers(), ["Wafer ID", "DP", "DP_1"]
        )
        self.assertTrue(self.window.raw_duplicate_banner.isHidden())

    def test_match_wafers_use_raw_for_participation_and_die_labels(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3 + ["W2"] * 2,
                            "Die Seq": [1, 2, 3, 1, 2], "Site": ["A", "B", "C", "D", "E"],
                            "CD": [1., 2., 3., 4., 5.]})
        ref = pd.DataFrame({"Wafer ID": ["Ref-only"] * 5, "Seq": [5, 4, 3, 2, 1],
                            "CD Reference": [2., 4., 6., 8., 10.]})
        window.set_reference_frame(ref)
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()
        panel = window.wafer_panel
        self.assertIs(window.inputs_splitter.widget(2), panel)
        items = [panel.wafer_list.topLevelItem(i) for i in range(panel.wafer_list.topLevelItemCount())]
        self.assertEqual([(item.text(0), item.text(1)) for item in items], [("W1", "3"), ("W2", "2")])

        panel.die_picker.setCurrentIndex(panel.die_picker.findData("Site"))
        self.assertEqual(window.result.die_column, "Site")
        self.assertEqual(window.plot_groups["CD"]["annotation_data"][1], list("ABCDE"))
        items[1].setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(window.result.source_rows, (0, 1, 2))
        panel.all_button.click()
        self.assertEqual(window.result.source_rows, (0, 1, 2, 3, 4))
        panel.min_records.setValue(2)
        self.assertTrue(panel.wafer_list.topLevelItem(1).isHidden())
        panel.none_button.click()
        self.assertEqual(window.result.source_rows, ())
        panel.all_button.click()
        self.assertEqual(window.result.source_rows, (0, 1, 2))
        self.assertEqual(window.raw_frame["Die Seq"].tolist(), raw["Die Seq"].tolist())
        self.assertEqual(window.reference_frame["Wafer ID"].tolist(), ref["Wafer ID"].tolist())

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wafer-selection.mwkb"
            window.save_workbook(path)
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                self.assertEqual(reopened.wafer_panel.die_picker.currentData(), "Site")
                self.assertEqual(reopened.wafer_panel.min_records.value(), 2)
                self.assertEqual(reopened.result.source_rows, (0, 1, 2))
                export_stages = reopened.excel_export_snapshot()["stages"]
                self.assertEqual(export_stages[0][1].die_column, "Site")
                reopened.wafer_panel.min_records.setValue(0)
                self.assertEqual(reopened.result.source_rows, (0, 1, 2, 3, 4))
            finally:
                reopened.document.force_close = True
                reopened.close()

    def test_partial_data_selection_survives_reopen_and_wafer_row_height_refresh(self):
        from metrology_app.match_groups import applied_state

        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 13, "Die Seq": range(1, 14), "CD": range(1, 14)})
        window.set_reference_frame(pd.DataFrame({"CD Reference": range(2, 28, 2)}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()

        def choose():
            dialog = APP.activeModalWidget()
            model = dialog.model
            for row in (3, 8):
                model.setData(model.index(row, 0), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
            dialog.accept()

        QTimer.singleShot(0, choose)
        window.data_selection_action.trigger()
        expected = tuple(row for row in range(13) if row not in (3, 8))
        self.assertEqual(window.result.source_rows, expected)
        saved_selection = applied_state(window.group_controls.state)["data_selection"]
        path = window.save_workbook(Path(self._documents.name) / "partial-wafer.mwkb")
        reopened = MatchingWindow()
        try:
            reopened.load_workbook(path)
            tree = reopened.wafer_panel.wafer_list
            wafer = tree.topLevelItem(0)
            self.assertEqual(wafer.checkState(0), Qt.CheckState.PartiallyChecked)
            font = tree.font()
            font.setPointSize(font.pointSize() + 2)
            tree.setFont(font)
            APP.processEvents()
            self.assertEqual(reopened.result.source_rows, expected)
            self.assertEqual(applied_state(reopened.group_controls.state)["data_selection"], saved_selection)
            self.assertEqual(wafer.checkState(0), Qt.CheckState.PartiallyChecked)
            self.assertFalse(reopened.isWindowModified())
            wafer.setCheckState(0, Qt.CheckState.Unchecked)
            self.assertEqual(reopened.result.source_rows, ())
            self.assertEqual(applied_state(reopened.group_controls.state)["data_selection"], saved_selection)
            paused_path = reopened.save_workbook(Path(self._documents.name) / "paused-wafer.mwkb")
            self.assertEqual(MatchWorkbook.load(paused_path).analyze().source_rows, ())
            reopened.load_workbook(paused_path)
            wafer = reopened.wafer_panel.wafer_list.topLevelItem(0)
            self.assertEqual(wafer.checkState(0), Qt.CheckState.Unchecked)
            wafer.setCheckState(0, Qt.CheckState.Checked)
            self.assertEqual(reopened.result.source_rows, expected)
            self.assertEqual(wafer.checkState(0), Qt.CheckState.PartiallyChecked)
        finally:
            reopened.document.force_close = True
            reopened.close()
            reopened.deleteLater()
            APP.processEvents()

    def test_wafer_row_click_preserves_point_choices_and_blank_clears_highlight(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 4 + ["W2"] * 4, "CD": range(1, 9)})
        window.set_reference_frame(pd.DataFrame({"CD Reference": range(2, 18, 2)}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.run_analysis()
        window._change_chart_checks([1, 5], False)
        window.show()
        APP.processEvents()

        tree = window.wafer_panel.wafer_list
        item = tree.topLevelItem(0)
        row_point = tree.visualItemRect(item).center()
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=row_point)
        self.assertEqual(item.checkState(0), Qt.CheckState.Unchecked)
        self.assertEqual(window.result.source_rows, (4, 6, 7))
        self.assertTrue(tree.selectedItems())
        blank = QPoint(row_point.x(), tree.visualItemRect(tree.topLevelItem(1)).bottom() + 3)
        self.assertIsNone(tree.itemAt(blank))
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=blank)
        self.assertEqual(tree.selectedItems(), [])
        self.assertFalse(tree.currentIndex().isValid())

        def accept_off_wafer():
            dialog = APP.activeModalWidget()
            model = dialog.model
            for row in range(4):
                self.assertEqual(model.index(row, 0).data(Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Unchecked)
            dialog.check_visible(True)
            self.assertEqual(model.index(0, 0).data(Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Unchecked)
            model.setData(model.index(5, 0), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
            dialog.accept()

        QTimer.singleShot(0, accept_off_wafer)
        window.select_analysis_data()
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=row_point)
        self.assertEqual(item.checkState(0), Qt.CheckState.PartiallyChecked)
        self.assertEqual(window.result.source_rows, (0, 2, 3, 4, 6, 7))

        def check_all(menu, _point):
            action = next(action for action in menu.actions() if action.text() == "Check All")
            action.trigger()

        with patch.object(QMenu, "exec", check_all):
            tree.customContextMenuRequested.emit(row_point)
        self.assertEqual(item.checkState(0), Qt.CheckState.Checked)
        self.assertEqual(window.result.source_rows, (0, 1, 2, 3, 4, 6, 7))
        window.wafer_panel.none_button.click()
        self.assertEqual(window.result.source_rows, ())
        window.wafer_panel.all_button.click()
        self.assertEqual(window.result.source_rows, (0, 1, 2, 3, 4, 6, 7))
        self.assertEqual(tree.topLevelItem(1).checkState(0), Qt.CheckState.PartiallyChecked)

    def test_match_wafer_picks_preserve_unapplied_group_settings(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1", "W1", "W2", "W2", "W3", "W3"],
                            "CD": [1., 2., 3., 4., 5., 6.]})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [2., 4., 6., 8., 10., 12.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.group_controls.restore({"data_selection": None}, None)
        window.run_analysis()
        window.group_controls.change("filters", [{"table": "raw", "column": "Wafer ID", "values": ["W2"]}])

        tree = window.wafer_panel.wafer_list
        self.assertEqual(tree.topLevelItem(2).checkState(0), Qt.CheckState.Checked)
        tree.topLevelItem(2).setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(window.result.source_rows, (0, 1, 2, 3))
        self.assertTrue(window.group_controls.pending)

    def test_match_wafer_panel_can_collapse_and_reopen_with_its_divider(self):
        window = self.window
        window.show()
        APP.processEvents()
        inputs = window.inputs_splitter
        self.assertGreater(inputs.sizes()[2], 0)
        inputs.moveSplitter(inputs.width(), 2)
        self.assertEqual(inputs.sizes()[2], 0)
        self.assertGreater(min(inputs.sizes()[:2]), 0)
        inputs.moveSplitter(inputs.width() - 260, 2)
        self.assertGreater(inputs.sizes()[2], 0)

    def test_match_wafer_picks_follow_active_raw_across_stages(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["P1", "P1", "P2", "P2"], "CD": [1., 2., 3., 4.]})
        window.set_reference_frame(pd.DataFrame({"CD Reference": [2., 4., 6., 8.]}))
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        window.result_mode.setCurrentText("Final")
        window.set_raw_frame(raw.assign(**{"Wafer ID": ["F1", "F1", "F2", "F2"]}))
        window.result_mode.setCurrentText("Preview")
        window.run_analysis()

        tree = window.wafer_panel.wafer_list
        tree.topLevelItem(1).setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(window.result.source_rows, (0, 1))
        window.result_mode.setCurrentText("Final")
        self.assertEqual(tree.topLevelItem(0).text(0), "F1")
        self.assertEqual(window.result.result_mode, "final")
        self.assertEqual(window.result.source_rows, (0, 1, 2, 3))
        tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(window.result.source_rows, (2, 3))
        window.result_mode.setCurrentText("Preview")
        self.assertEqual(tree.topLevelItem(0).text(0), "P1")
        self.assertEqual(window.result.source_rows, (0, 1))

    def test_match_warns_on_die_order_without_reordering_pairs(self):
        window = self.window
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3, "Die Seq": [1, 2, 3], "CD": [1., 2., 3.]})
        ref = pd.DataFrame({"Wafer ID": ["W1"] * 3, "Seq": [3, 2, 1], "CD Reference": [30., 20., 10.]})
        window.set_reference_frame(ref)
        window.set_raw_frame(raw)
        configure_match_fixture(window)
        self.assertFalse(window.wafer_warning.isHidden())
        self.assertIn("die order differs", window.wafer_warning.text().lower())
        window.run_analysis()
        self.assertEqual(window.result.series("CD")["Reference"].tolist(), [30., 20., 10.])
        window.set_reference_frame(ref.assign(Seq=[1.0, 2.0, float("nan")]))
        self.assertTrue(window.wafer_warning.isHidden())
        window.set_reference_frame(ref.drop(columns="Seq"))
        self.assertTrue(window.wafer_warning.isHidden())

    def test_match_warns_when_ref_and_raw_wafer_order_differs(self):
        reference = pd.DataFrame({
            "Wafer ID": ["W1", "W1", "W2", "W2"],
            "Lot ID": ["L1"] * 4, "PAD Name": ["P1"] * 4, "Slot": ["1", "1", "2", "2"],
            "Die Seq": [1, 2] * 2, "CD": [20., 21., 25., 26.],
        })
        raw = reference.iloc[[2, 3, 0, 1]].reset_index(drop=True)
        self.window.set_reference_frame(reference)
        self.window.set_raw_frame(raw)
        self.assertFalse(self.window.wafer_warning.isHidden())
        self.assertIn("wafer order differs", self.window.wafer_warning.text())
        self.assertEqual(self.window.raw_model.frame()["Wafer ID"].tolist(), raw["Wafer ID"].tolist())
        workspace = self.window.open_correlation_workspace()
        try:
            workspace.copy_reference_from_wkb_action.trigger()
            self.assertIn("Workbook Ref and Raw wafer order differs", workspace.wafer_warning.text())
            self.assertNotIn("wafer information differs", workspace.wafer_warning.text())
        finally:
            workspace.close()
            workspace.deleteLater()
            APP.processEvents()
        self.window.set_raw_frame(reference)
        self.assertTrue(self.window.wafer_warning.isHidden())

    def test_correlation_button_opens_active_reference_and_raw_sources(self):
        class FakeCorrelationWorkspace:
            def __init__(self):
                self.inputs = None
                self.shown = False
                self.title = ""

            def set_sources(self, reference, raw, mappings, mode):
                self.inputs = (
                    reference.copy(), raw.copy(), tuple(mappings), mode
                )

            def setWindowTitle(self, title):
                self.title = title

            def show(self):
                self.shown = True

        opened = []
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.window = MatchingWindow(
            correlation_window_factory=lambda: opened.append(
                FakeCorrelationWorkspace()
            ) or opened[-1]
        )
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)

        workspace = self.window.open_correlation_workspace()

        self.assertFalse(self.window.correlation_button.isHidden())
        self.assertTrue(self.window.correlation_button.isEnabled())
        self.assertTrue(workspace.shown)
        restored_reference, restored_raw, mappings, mode = workspace.inputs
        self.assertTrue(restored_reference.empty, "Reference starts manual, not copied from WKB")
        raw = self.raw()
        pd.testing.assert_frame_equal(restored_raw.loc[:, raw.columns], raw)
        self.assertEqual(list(restored_raw.columns[len(raw.columns):]), [
            "CD_Bot Bias", "CD_Bot Bias %", "SPA Bias", "SPA Bias %",
        ])
        result = self.window._analysis_workspace_workbook().analyze()
        for parameter in ("CD_Bot", "SPA"):
            for metric in ("Bias", "Bias %"):
                np.testing.assert_allclose(pd.to_numeric(restored_raw[f"{parameter} {metric}"]),
                                           result.series(parameter)[metric])
        self.assertEqual(
            [mapping.name for mapping in mappings], ["CD_Bot", "SPA"]
        )
        self.assertEqual(mode, "Preview")
        self.assertIn("Preview", workspace.title)

    def test_default_correlation_button_reuses_the_standard_tool(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")

        workspace = self.window.open_correlation_workspace()
        try:
            self.assertIsInstance(workspace, CorrelationWindow)
            self.assertEqual(
                [
                    workspace.tabs.tabText(index)
                    for index in range(workspace.tabs.count())
                ],
                ["1. Ref Data", "2. Raw Data", "3. Correlation", "4. Trend",
                 "5. Wafer Mean / Sigma"],
            )
            self.assertEqual(list(workspace.raw_model.frame().columns),
                             list(self.raw().columns))
            self.assertTrue(workspace.reference_model.document_frame().empty)
        finally:
            workspace.close()
            workspace.deleteLater()
            APP.processEvents()

    def test_drawn_correlation_and_trend_restore_after_window_and_wkb_reopen(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "drawn-correlation-state.mwkb"
            self.window.save_workbook(path)
            first = self.window.open_correlation_workspace()
            first.set_reference_table(self.reference(), "Manual Reference")
            raw_spa = next(
                first.parameter_list.topLevelItem(index)
                for index in range(first.parameter_list.topLevelItemCount())
                if first.parameter_list.topLevelItem(index).text(0) == "SPA"
            )
            raw_spa.setCheckState(0, Qt.CheckState.Unchecked)
            reference_keys = [
                key for key in first.correlation_page.selector.wafers
                if key[0] == "Reference"
            ]
            trend_key = next(
                key for key in first.sequence_page.selector.wafers
                if key[0] == "Reference"
            )
            correlation_cells = {
                (key, metric)
                for key in reference_keys for metric in ("CD_Bot Reference", "SPA Reference")
            }
            trend_cells = {(trend_key, "CD_Bot Reference")}
            first.correlation_page.selector.set_selected_cells(
                correlation_cells
            )
            first.correlation_page.draw_plot()
            first.sequence_page.selector.set_selected_cells(trend_cells)
            first.sequence_page.draw_plot()
            self.assertTrue(first.correlation_page.ready)
            self.assertTrue(first.sequence_page.ready)
            self.save_child_and_close(first)
            first.deleteLater()
            APP.processEvents()

            second = self.window.open_correlation_workspace()
            try:
                self.assertEqual(second.selected(second.parameter_list), ["CD_Bot"])
                self.assertEqual(
                    second.correlation_page.selector.selected_cells(),
                    correlation_cells,
                )
                self.assertEqual(
                    second.sequence_page.selector.selected_cells(), trend_cells
                )
                self.assertTrue(second.correlation_page.ready)
                self.assertTrue(second.sequence_page.ready)
            finally:
                second.close()
                second.deleteLater()
                APP.processEvents()

            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                restored = reopened.open_correlation_workspace()
                self.assertEqual(
                    restored.selected(restored.parameter_list), ["CD_Bot"]
                )
                self.assertEqual(
                    restored.correlation_page.selector.selected_cells(),
                    correlation_cells,
                )
                self.assertEqual(
                    restored.sequence_page.selector.selected_cells(), trend_cells
                )
                self.assertTrue(restored.correlation_page.ready)
                self.assertTrue(restored.sequence_page.ready)
                restored.close()
                restored.deleteLater()
                APP.processEvents()
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_keyboard_undo_restores_replaced_reference_and_raw_tables(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.show()

        self.window.raw_view.setCurrentIndex(self.window.raw_model.index(0, 0))
        self.window.raw_view.setFocus()
        APP.clipboard().setText(
            "Wafer ID\tCD_Bot\tSPA\nW1\t101\t201\nW2\t102\t202\nW3\t103\t203"
        )
        QTest.keyClick(
            self.window.raw_view,
            Qt.Key.Key_V,
            Qt.KeyboardModifier.ControlModifier,
        )
        QTest.keyClick(
            self.window.raw_view,
            Qt.Key.Key_Z,
            Qt.KeyboardModifier.ControlModifier,
        )
        self.assertEqual(
            self.window.raw_frame[["CD_Bot", "SPA"]].astype(float).values.tolist(),
            [[1.0, 2.0], [2.0, 3.0], [3.0, 4.0]],
        )

        self.window.reference_view.setCurrentIndex(
            self.window.reference_model.index(0, 0)
        )
        self.window.reference_view.setFocus()
        APP.clipboard().setText(
            "Wafer ID\tCD_Bot Reference\tSPA Reference\n"
            "W1\t112\t205\nW2\t122\t207\nW3\t132\t209"
        )
        QTest.keyClick(
            self.window.reference_view,
            Qt.Key.Key_V,
            Qt.KeyboardModifier.ControlModifier,
        )
        QTest.keyClick(
            self.window.reference_view,
            Qt.Key.Key_Z,
            Qt.KeyboardModifier.ControlModifier,
        )
        self.assertEqual(
            self.window.reference_frame[
                ["CD_Bot Reference", "SPA Reference"]
            ].astype(float).values.tolist(),
            [[12.0, 5.0], [22.0, 7.0], [32.0, 9.0]],
        )
        self.assertEqual(self.window.mapping_table.rowCount(), 2)

    def test_keyboard_undo_restores_deleted_reference_and_raw_tables(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.show()

        for view, frame_name in (
            (self.window.raw_view, "raw_frame"),
            (self.window.reference_view, "reference_frame"),
        ):
            view.setFocus()
            QTest.keyClick(
                view,
                Qt.Key.Key_A,
                Qt.KeyboardModifier.ControlModifier,
            )
            QTest.keyClick(view, Qt.Key.Key_Delete)
            self.assertTrue(getattr(self.window, frame_name).empty)
            QTest.keyClick(
                view,
                Qt.Key.Key_Z,
                Qt.KeyboardModifier.ControlModifier,
            )
            self.assertFalse(getattr(self.window, frame_name).empty)

        self.assertEqual(self.window.mapping_table.rowCount(), 2)

    def test_group_apply_reuses_fitted_cards_and_raw_edits_refit_them(self):
        """Group labels reuse the Cards; editing Raw Data always refits."""
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [2., 4., 6., 8.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W1", "W2", "W2"],
                                           "Die Seq": [1, 2, 1, 2],
                                           "CD": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        window.run_analysis()
        first = window.result
        card = first.card("CD")

        window.group_controls.restore(
            {"enabled": True, "head_names": {"0": "Old", "1": "New"}},
            pd.DataFrame({"TestFlag": [0, 0, 1, 1]}),
        )
        window.group_controls.apply_button.click()

        self.assertIs(window.result, first)
        self.assertIs(window.result.card("CD"), card)
        self.assertEqual(set(window.result.group_plan.labels), {"Old", "New"})

        window.raw_model.edit({(1, 2): "5"})
        window.run_analysis()
        self.assertIsNot(window.result, first)
        self.assertNotAlmostEqual(window.result.card("CD").slope, card.slope)

    def test_stage_switch_reuses_each_stages_fitted_cards(self):
        """Preview and Final keep one fitted result each while inputs are intact."""
        window = self.window
        window.set_reference_frame(pd.DataFrame({"CD Reference": [2., 4., 6., 8.]}))
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W1", "W2", "W2"],
                                           "Die Seq": [1, 2, 1, 2],
                                           "CD": [1., 2., 3., 4.]}))
        configure_match_fixture(window)
        window.run_analysis()
        preview = window.result
        self.assertAlmostEqual(preview.card("CD").slope, 2)

        window.result_mode.setCurrentText("Final")
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1", "W1", "W2", "W2"],
                                           "Die Seq": [1, 2, 1, 2],
                                           "CD": [2., 4., 6., 8.]}))
        window.run_analysis()
        final = window.result
        self.assertIsNot(final, preview)
        self.assertAlmostEqual(final.card("CD").slope, 1)

        window.result_mode.setCurrentText("Preview")
        self.assertIs(window.result, preview)
        window.result_mode.setCurrentText("Final")
        self.assertIs(window.result, final)

    def test_reference_then_raw_enables_analysis_without_locking_raw_input(self):
        self.assertTrue(self.window.raw_view.isEnabled())
        self.assertFalse(self.window.analyze_button.isEnabled())

        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.assertTrue(self.window.raw_view.isEnabled())
        self.assertFalse(self.window.analyze_button.isEnabled())

        self.window.set_raw_frame(self.raw(), "Clipboard")
        self.assertEqual(self.window.mapping_table.rowCount(), 0)
        self.assertFalse(self.window.analyze_button.isEnabled())
        configure_match_fixture(self.window)
        self.assertEqual(self.window.mapping_table.rowCount(), 2)
        self.assertTrue(self.window.analyze_button.isEnabled())

        result = self.window.run_analysis()
        self.assertEqual(result.parameter_names, ("CD_Bot", "SPA"))
        self.assertEqual(self.window.summary_model.rowCount(), 2)

    def test_save_again_overwrites_current_wkb_without_asking_for_a_path(self):
        self.assertEqual(self.window.save_action.shortcut().toString(), "Ctrl+S")
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "current.mwkb"
            with (
                patch("metrology_app.matching_window._match_save_filename", return_value=("match.mwkb", {})),
                patch("metrology_app.file_dialogs.choose_save_file", return_value=str(path)) as first_prompt,
            ):
                self.window.save_action.trigger()

            first_prompt.assert_called_once()
            self.assertEqual(self.window.workbook_path, path.resolve())

            self.window.match_type.setCurrentText("TEM")
            with patch(
                "metrology_app.file_dialogs.choose_save_file",
                side_effect=AssertionError("Save again must not ask for a path"),
            ) as repeated_prompt:
                self.window.save_action.trigger()

            repeated_prompt.assert_not_called()
            self.assertEqual(MatchWorkbook.load(path).match_type, "TEM")

    def test_opened_wkb_becomes_the_target_for_save(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "opened.mwkb"
            self.window.save_workbook(path)

            reopened = MatchingWindow()
            self.addCleanup(reopened.deleteLater)
            reopened.load_workbook(path)
            reopened.match_type.setCurrentText("TEM")
            with patch(
                "metrology_app.file_dialogs.choose_save_file",
                side_effect=AssertionError("An opened WKB already has a path"),
            ) as prompt:
                reopened.save_action.trigger()

            prompt.assert_not_called()
            self.assertEqual(reopened.workbook_path, path.resolve())
            self.assertEqual(MatchWorkbook.load(path).match_type, "TEM")
            reopened.close()

    def test_match_naming_uses_the_main_window_calendar_and_minute_time(self):
        from PyQt6.QtCore import QDate, QTime
        from PyQt6.QtWidgets import QDateEdit, QDialogButtonBox, QTimeEdit
        from metrology_app.matching_window import _match_save_filename

        errors = []

        def select():
            dialog = APP.activeModalWidget()
            try:
                product = dialog.findChild(QLineEdit, "Project")
                self.assertEqual(dialog.layout().labelForField(product).text(), "Product")
                date = dialog.findChild(QDateEdit, "workbookDateInput")
                time = dialog.findChild(QTimeEdit, "workbookTimeInput")
                self.assertIsNotNone(date)
                self.assertIsNotNone(time)
                calendar = date.calendarWidget()
                self.assertEqual(calendar.firstDayOfWeek(), Qt.DayOfWeek.Monday)
                self.assertEqual(calendar.locale().monthName(11), "November")
                self.assertGreaterEqual(calendar.minimumWidth(), 330)
                self.assertGreaterEqual(calendar.minimumHeight(), 280)
                self.assertEqual(time.displayFormat(), "HH:mm")
                self.assertEqual([dialog.findChild(QLineEdit, field).text()
                                  for field in ("Project", "Layer", "Site", "Version")],
                                 ["P0", "L0", "S0", "V0"])
                for field, value in zip(("Project", "Layer", "Site", "Version"), ("P", "L", "S", "V")):
                    dialog.findChild(QLineEdit, field).setText(value)
                date.setDate(QDate(2026, 11, 22))
                time.setTime(QTime(14, 33))
                include_date = dialog.findChild(QCheckBox, "workbookDateEnabled")
                include_time = dialog.findChild(QCheckBox, "workbookTimeEnabled")
                for day, minute, suffix in ((True, True, "_20261122_1433"), (False, True, "_1433"),
                                            (True, False, "_20261122"), (False, False, "")):
                    include_date.setChecked(day)
                    include_time.setChecked(minute)
                    self.assertEqual(date.isEnabled(), day)
                    self.assertEqual(time.isEnabled(), minute)
                    self.assertIn(f"P_L_S_V{suffix}.mwkb",
                                  [label.text() for label in dialog.findChildren(QLabel)])
                include_date.setChecked(True)
                include_time.setChecked(True)
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, select)
        with patch.object(self.window, "workbook_path", Path("P0_L0_S0_V0_20251101_0305.mwkb")):
            filename, fields = _match_save_filename(self.window)
        self.assertEqual(errors, [])
        self.assertEqual(filename, "P_L_S_V_20261122_1433.mwkb")
        self.assertEqual(fields, {"Project": "P", "Layer": "L", "Site": "S", "Version": "V"})

    def test_save_as_selects_a_new_current_wkb_for_later_saves(self):
        self.assertEqual(
            self.window.save_as_action.shortcut().toString(),
            "Ctrl+Shift+S",
        )
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / "original.mwkb"
            renamed = Path(folder) / "renamed.mwkb"
            self.window.save_workbook(original)

            self.window.match_type.setCurrentText("TEM")
            with (
                patch("metrology_app.matching_window._match_save_filename", return_value=("match.mwkb", {})),
                patch("metrology_app.file_dialogs.choose_save_file", return_value=str(renamed)),
            ):
                self.window.save_as_action.trigger()

            self.assertEqual(self.window.workbook_path, renamed.resolve())
            self.assertEqual(MatchWorkbook.load(original).match_type, "KLA")
            self.assertEqual(MatchWorkbook.load(renamed).match_type, "TEM")

            self.window.match_type.setCurrentText("NOVA")
            with patch(
                "metrology_app.file_dialogs.choose_save_file",
                side_effect=AssertionError("Save must reuse the Save As path"),
            ) as repeated_prompt:
                self.window.save_action.trigger()

            repeated_prompt.assert_not_called()
            self.assertEqual(MatchWorkbook.load(renamed).match_type, "NOVA")

    def test_parameter_use_toggles_once_when_clicked_anywhere_in_its_cell(self):
        window = self.window
        window.set_reference_frame(self.reference(), "Clipboard")
        window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(window)
        window.show()
        window.setup_scroll.ensureWidgetVisible(window.mapping_table)
        APP.processEvents()
        table = window.mapping_table
        item = table.item(0, 0)
        rect = table.visualItemRect(item)
        blank = QPoint(rect.right() - 4, rect.center().y())
        self.assertEqual(item.checkState(), Qt.CheckState.Checked)
        for point, expected in ((blank, Qt.CheckState.Unchecked),
                                (blank, Qt.CheckState.Checked),
                                (rect.center(), Qt.CheckState.Unchecked),
                                (rect.center(), Qt.CheckState.Checked)):
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(item.checkState(), expected)
        QTest.mouseClick(table.viewport(), Qt.MouseButton.RightButton, pos=blank)
        self.assertEqual(item.checkState(), Qt.CheckState.Checked)
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                         pos=table.visualItemRect(table.item(0, 1)).center())
        self.assertEqual(item.checkState(), Qt.CheckState.Checked)
        self.assertTrue(window.select_all_mappings.isChecked())
        table.setCurrentItem(item)
        for expected in (Qt.CheckState.Unchecked, Qt.CheckState.Checked):
            QTest.keyClick(table, Qt.Key.Key_Space)
            self.assertEqual(item.checkState(), expected)
            self.assertEqual(window.select_all_mappings.isChecked(), expected == Qt.CheckState.Checked)

    def test_select_all_mappings_checks_every_added_row(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window._populate_mappings([
            {"reference_column": "CD_Bot Reference"}, {"reference_column": "SPA Reference"},
        ])

        self.assertFalse(self.window.select_all_mappings.isChecked())
        self.window.select_all_mappings.click()

        self.assertTrue(all(
            self.window.mapping_table.item(row, 0).checkState()
            == Qt.CheckState.Checked
            for row in range(self.window.mapping_table.rowCount())
        ))
        self.assertTrue(self.window.select_all_mappings.isChecked())

    def test_raw_column_picker_ignores_the_mouse_wheel(self):
        """A wheel over the mapping table must not remap the parameter."""
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.show()
        APP.processEvents()
        picker = self.window.mapping_table.cellWidget(0, 3)
        picker.setFocus()
        APP.processEvents()
        self.assertTrue(picker.hasFocus())
        chosen = picker.currentText()
        index = picker.currentIndex()
        center = picker.rect().center()

        for delta in (-120, 120):
            event = QWheelEvent(
                QPointF(center), QPointF(picker.mapToGlobal(center)),
                QPoint(0, 0), QPoint(0, delta), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            APP.sendEvent(picker, event)
            APP.processEvents()
            # Checked after each notch: a plain combo box would step the index.
            self.assertEqual(picker.currentIndex(), index)
            self.assertEqual(picker.currentText(), chosen)

    def test_clearing_raw_data_keeps_mappings_and_prompts_for_columns(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.show()
        self.window.raw_view.setFocus()
        QTest.keyClick(
            self.window.raw_view,
            Qt.Key.Key_A,
            Qt.KeyboardModifier.ControlModifier,
        )
        QTest.keyClick(self.window.raw_view, Qt.Key.Key_Delete)

        self.assertTrue(self.window.raw_frame.empty)
        self.assertEqual(self.window.mapping_table.rowCount(), 2)
        self.assertTrue(all(
            self.window.mapping_table.item(row, 0).checkState()
            == Qt.CheckState.Checked
            for row in range(self.window.mapping_table.rowCount())
        ))

        self.window.raw_view.setCurrentIndex(self.window.raw_model.index(0, 0))
        APP.clipboard().setText(
            "Wafer ID\tDifferent\nW1\t1\nW2\t2\nW3\t3"
        )
        QTest.keyClick(
            self.window.raw_view,
            Qt.Key.Key_V,
            Qt.KeyboardModifier.ControlModifier,
        )

        self.assertTrue(all(
            self.window.mapping_table.item(row, 0).checkState()
            == Qt.CheckState.Checked
            for row in range(self.window.mapping_table.rowCount())
        ))
        self.assertEqual([self.window.mapping_table.cellWidget(row, 3).currentText()
                          for row in range(self.window.mapping_table.rowCount())], ["CD_Bot", "SPA"])
        self.assertIn("Check the source columns", self.window.status.text())
        self.assertEqual(self.window.status.objectName(), "warning")
        self.assertTrue(self.window.status.wordWrap())
        self.assertFalse(self.window.analyze_button.isEnabled())

    def test_single_wafer_plots_use_the_table_row_numbers_as_ticks(self):
        """Full wafer names would collide, so the axis uses the table index."""
        reference = pd.DataFrame({
            "Wafer ID": ["W1"] * 3 + ["W2"] * 3 + ["W3"] * 3,
            "CD Reference": [3.0, 5.0, 7.0, 1.0, 4.0, 7.0, 2.0, 4.0, 6.0],
        })
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3 + ["W2"] * 3 + ["W3"] * 3,
            "CD": [1.0, 2.0, 3.0, 1.0, 2.0, 3.0, 1.0, 2.0, 3.0],
        })
        self.window.set_reference_frame(reference, "Clipboard")
        self.window.set_raw_frame(raw, "Clipboard")
        configure_match_fixture(self.window)
        self.window.match_type.setCurrentText("NOVA")
        self.window.run_analysis()
        APP.processEvents()

        group = self.window.plot_groups["CD"]
        expected = [[(0.0, "1"), (1.0, "2"), (2.0, "3")]]
        for name in ("wafer_r2", "wafer_slope"):
            self.assertEqual(group[name].getAxis("bottom")._tickLevels, expected)

    def test_single_wafer_ticks_thin_out_when_the_rows_do_not_fit(self):
        """Dense plots show every nth row number instead of overlapping."""
        wafers = [f"W{index:03d}" for index in range(1, 151)]
        reference = pd.DataFrame({
            "Wafer ID": [wafer for wafer in wafers for _ in range(2)],
            "CD Reference": [12.0, 22.0] * len(wafers),
        })
        raw = pd.DataFrame({
            "Wafer ID": [wafer for wafer in wafers for _ in range(2)],
            "CD": [1.0, 2.0] * len(wafers),
        })
        self.window.set_reference_frame(reference, "Clipboard")
        self.window.set_raw_frame(raw, "Clipboard")
        configure_match_fixture(self.window)
        self.window.match_type.setCurrentText("NOVA")
        self.window.run_analysis()
        APP.processEvents()

        group = self.window.plot_groups["CD"]
        levels = group["wafer_r2"].getAxis("bottom")._tickLevels[0]
        labels = [int(text) for _position, text in levels]
        step = labels[1] - labels[0]
        self.assertGreater(step, 1)
        self.assertLess(len(labels), len(wafers))
        self.assertEqual(labels, list(range(1, len(wafers) + 1, step)))
        self.assertEqual(
            group["wafer_slope"].getAxis("bottom")._tickLevels[0],
            levels,
        )

    def test_single_wafer_tick_step_scales_with_the_plot_width(self):
        """A narrower plot keeps fewer row-number labels than a wide one."""

        class _Box:
            def __init__(self, width):
                self._width = width

            def width(self):
                return self._width

        class _Item:
            def __init__(self, width):
                self._box = _Box(width)

            def getViewBox(self):
                return self._box

        class _Plot:
            def __init__(self, width):
                self._item = _Item(width)

            def font(self):
                return APP.font()

            def getPlotItem(self):
                return self._item

        narrow = MatchingWindow._wafer_row_tick_levels(
            {"wafer_r2": _Plot(320)}, 121
        )
        wide = MatchingWindow._wafer_row_tick_levels(
            {"wafer_r2": _Plot(1400)}, 121
        )
        narrow_step = int(narrow[1][1]) - int(narrow[0][1])
        wide_step = int(wide[1][1]) - int(wide[0][1])
        self.assertGreaterEqual(wide_step, 1)
        self.assertGreater(narrow_step, wide_step)

    def test_single_wafer_table_keeps_the_identity_column_compact(self):
        """Wafer identities remain readable without stretching across the window."""
        self.window.set_reference_frame(pd.DataFrame({
            "Wafer ID": ["AH06836.00-01", "AH06836.00-02", "AH06836.00-03"],
            "CD_Bot Reference": [12.0, 22.0, 32.0],
        }), "Clipboard")
        self.window.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["AH06836.00-01", "AH06836.00-02", "AH06836.00-03"],
            "CD_Bot": [1.0, 2.0, 3.0],
        }), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        APP.processEvents()

        card = self.window.plot_groups["CD_Bot"]["wafer_card"]
        view = card.findChild(QTableView)
        header = view.horizontalHeader()
        self.assertEqual(
            header.sectionResizeMode(1), QHeaderView.ResizeMode.Interactive
        )
        for column in (0,*range(2, view.model().columnCount())):
            self.assertEqual(
                header.sectionResizeMode(column),
                QHeaderView.ResizeMode.Fixed,
            )
        view.resize(900, 200)
        APP.processEvents()
        self.assertGreater(header.sectionSize(1), header.sectionSize(0))
        self.assertLessEqual(header.sectionSize(1), 380)

    def test_single_wafer_table_joins_the_identity_lines_with_slashes(self):
        """The Wafer cell shows the whole a/b/c identity instead of eliding."""
        self.window.set_reference_frame(pd.DataFrame({
            "CD Reference": [12.0, 22.0, 32.0, 42.0],
        }), "Clipboard")
        self.window.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["AH06836.00-01"] * 4,
            "Lot ID": ["L1", "L1", "L2", "L2"],
            "PAD Name": ["ARRAY", "ARRAY", "CELL", "CELL"],
            "Die Seq": [1, 2, 1, 2],
            "CD": [1.0, 2.0, 3.0, 4.0],
        }), "Clipboard")
        configure_match_fixture(self.window)
        self.window.match_type.setCurrentText("NOVA")
        self.window.run_analysis()
        APP.processEvents()

        view = self.window.plot_groups["CD"]["wafer_view"]
        model = view.model()
        texts = [
            model.data(model.index(row, model.frame.columns.get_loc('Wafer')), Qt.ItemDataRole.DisplayRole)
            for row in range(model.rowCount())
        ]
        self.assertEqual(texts, [
            "AH06836.00-01/PAD: ARRAY/Lot: L1",
            "AH06836.00-01/PAD: CELL/Lot: L2",
        ])
        self.assertTrue(all("\n" not in text for text in texts))

    def test_dynamic_windows_start_empty_until_the_workbook_has_its_own_table(self):
        """Dynamic never copies Raw/Map data; Preview and Final open blank."""
        for match_type in ("KLA", "NOVA", "TEM"):
            with self.subTest(match_type=match_type):
                self.window.match_type.setCurrentText(match_type)
                self.window.set_reference_frame(self.reference(), "Clipboard")
                self.window.set_raw_frame(self.raw(), "Clipboard")
                configure_match_fixture(self.window)
                self.window.run_analysis()
                for stage in ("preview", "final"):
                    workspace = self.window.open_dynamic_workspace(stage)
                    self.assertEqual(
                        len(workspace.model.frame().columns), 0,
                        f"{match_type} {stage} copied workbook data",
                    )
                self.window._close_stage_windows()
                APP.processEvents()

    def test_unchecking_every_bias_view_hides_its_plots(self):
        """Unchecking Bias or Bias % removes exactly that plot."""
        # The window asks about its unsaved draft on close; this test only
        # checks the plot layout, so answer it up front.
        self.window.document.confirm_close = lambda: True
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()
        APP.processEvents()

        plots = lambda: tuple(self.window.plot_groups["CD_Bot"]["plots"])
        self.assertEqual(plots(), ("match", "trend", "bias", "bias-percent"))

        self.window.percent_bias.setChecked(False)
        APP.processEvents()
        self.assertEqual(plots(), ("match", "trend", "bias"))

        self.window.absolute_bias.setChecked(False)
        APP.processEvents()
        self.assertEqual(plots(), ("match", "trend"))
        self.assertFalse(self.window.absolute_bias.isChecked())

        # The workbook still has a primary Bias mode, so analysis keeps working.
        self.window.run_analysis()
        APP.processEvents()
        self.assertEqual(plots(), ("match", "trend"))
        self.assertTrue(self.window.mapping_table.item(0, 7).text())

    def test_analysis_results_share_the_scrollable_setup_workspace(self):
        self.assertIn("Match Workbook", self.window.windowTitle())
        self.assertIn("Untitled", self.window.windowTitle())
        self.assertFalse(any(
            label.text() == "Match Workbook"
            for label in self.window.findChildren(QLabel)
        ))
        self.assertEqual(
            [action.text() for action in self.window.menuBar().actions()],
            ["File", "Data", "Analysis", "Groups"],
        )
        self.assertEqual(
            [action.text() for action in self.window.file_menu.actions()],
            [
                "New Workbook…",
                "Open Workbook…",
                "Open Recent WKB",
                "Reveal Workbook in Folder",
                "Save Workbook",
                "Save Workbook As…",
                "Export Excel",
                "Export Matplotlib",
                "Recover Workbook Draft…",
            ],
        )
        self.assertFalse(self.window.reveal_wkb_action.isEnabled())
        self.assertEqual(
            [action.text() for action in self.window.match_type_menu.actions()],
            ["KLA", "NOVA", "TEM", "PMISH"],
        )
        self.assertEqual(
            [action.text() for action in self.window.bias_menu.actions()],
            ["Bias", "Bias %"],
        )
        self.assertIsInstance(self.window.mode_tabs, QTabBar)
        self.assertEqual(self.window.mode_tabs.count(), 2)
        self.assertEqual(self.window.mode_tabs.tabText(0), "Preview")
        self.assertEqual(self.window.mode_tabs.tabText(1), "Final")
        self.assertFalse(hasattr(self.window, "reference_paste_button"))
        self.assertFalse(hasattr(self.window, "raw_paste_button"))
        self.assertFalse(hasattr(self.window, "fullmap_page"))
        self.assertFalse(self.window.preview_open_button.isHidden())
        self.assertTrue(self.window.final_open_button.isHidden())
        self.assertFalse(self.window.preview_dynamic_button.isHidden())
        self.assertTrue(self.window.final_dynamic_button.isHidden())
        self.assertNotIn(
            "Paste a Reference table to begin.",
            [label.text() for label in self.window.findChildren(QLabel)],
        )
        self.assertFalse(self.window.status.isHidden())
        self.assertEqual(self.window.status.objectName(), "warning")
        self.assertTrue(self.window.correlation_button.isEnabled())
        self.assertTrue(self.window.preview_open_button.isEnabled())
        self.assertTrue(self.window.preview_dynamic_button.isEnabled())
        self.assertFalse(hasattr(self.window, "reset_order_button"))
        self.assertIsInstance(self.window.setup_scroll, QScrollArea)
        self.assertIsInstance(self.window.setup_splitter, QSplitter)
        self.assertEqual(
            self.window.setup_splitter.orientation(), Qt.Orientation.Vertical
        )
        self.assertFalse(hasattr(self.window, "parameter_picker"))
        self.assertFalse(hasattr(self.window, "primary_plot_splitter"))
        self.assertFalse(hasattr(self.window, "plot_scroll"))
        self.assertFalse(hasattr(self.window, "result_plots"))
        self.assertFalse(hasattr(self.window, "linear_fit"))
        self.assertTrue(self.window.absolute_bias.isChecked())
        self.assertFalse(self.window.percent_bias.isChecked())
        self.window.absolute_bias.setChecked(False)
        # Bias plots are optional; the checkbox no longer springs back.
        self.assertFalse(self.window.absolute_bias.isChecked())
        self.window.absolute_bias.setChecked(True)
        self.assertTrue(self.window.absolute_bias.isChecked())

        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()

        headers = [
            self.window.mapping_table.horizontalHeaderItem(column).text()
            for column in range(self.window.mapping_table.columnCount())
        ]
        self.assertEqual(headers, [
            "Use", "Parameter", "Reference column", "Raw Data column",
            "Slope", "Intercept", "R²", "Valid pairs", "Match type", "Result mode",
            "Bias limit ±", "Bias out of range", "Die Map", "Unit",
        ])
        self.assertEqual(self.window.mapping_table.item(0, 7).text(), "3")
        self.assertEqual(self.window.mapping_table.item(0, 8).text(), "KLA")
        self.assertEqual(self.window.mapping_table.item(0, 9).text(), "Preview")
        self.assertEqual(tuple(self.window.plot_groups), ("CD_Bot", "SPA"))
        cd_plots = self.window.plot_groups["CD_Bot"]["plots"]
        spa_plots = self.window.plot_groups["SPA"]["plots"]
        self.assertEqual(
            tuple(cd_plots), ("match", "trend", "bias", "bias-percent")
        )
        self.assertIsNone(cd_plots["match"].getPlotItem().legend)
        self.assertTrue(all(plot.minimumHeight() == 330 for plot in cd_plots.values()))
        self.assertEqual(cd_plots["match"].minimumWidth(), 0)
        self.assertGreater(cd_plots["match"].maximumWidth(), 340)
        self.assertTrue(cd_plots["bias"].listDataItems())
        self.assertTrue(cd_plots["bias-percent"].listDataItems())
        self.assertTrue(spa_plots["match"].listDataItems())

        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        self.assertGreater(self.window.setup_scroll.verticalScrollBar().maximum(), 0)
        first_card = self.window.plot_groups["CD_Bot"]["card"]
        second_card = self.window.plot_groups["SPA"]["card"]
        self.assertLessEqual(first_card.geometry().bottom(), second_card.geometry().top())
        plot_area = self.window.plot_groups["CD_Bot"]["plot_area"]
        rectangles = {name: plot.geometry().translated(plot.parentWidget().mapTo(plot_area, QPoint()))
                      for name, plot in cd_plots.items()}
        self.assertTrue(rectangles["match"].intersected(rectangles["trend"]).isEmpty())
        self.assertTrue(rectangles["match"].intersected(rectangles["bias"]).isEmpty())
        self.assertEqual(
            {plot.geometry().top() for plot in cd_plots.values()},
            {cd_plots["match"].geometry().top()},
        )
        self.assertTrue(all(
            plot_area.contentsRect().contains(rectangle)
            for rectangle in rectangles.values()
        ))

        self.window.mode_tabs.setCurrentIndex(1)
        self.assertEqual(self.window.result_mode.currentText(), "Final")
        self.assertTrue(self.window.preview_open_button.isHidden())
        self.assertFalse(self.window.final_open_button.isHidden())
        self.assertTrue(self.window.preview_dynamic_button.isHidden())
        self.assertFalse(self.window.final_dynamic_button.isHidden())

    def test_section_guidance_is_available_from_titles_not_inline_comments(self):
        labels = self.window.findChildren(QLabel)
        titles = {label.text(): label for label in labels}
        expected_help = {
            "Reference": (
                "Paste the prepared table first.\n"
                "Row 1 = headers · Ctrl+V paste · Ctrl+Shift+V replace table"
                " · Ctrl+Z undo.\nClick a metadata lock icon or press Ctrl+L to toggle protection."
            ),
            "Raw Data": (
                "Rows are matched to Reference from top to bottom.\n"
                "Row 1 = headers · Ctrl+V paste · Ctrl+Shift+V replace table"
                " · Ctrl+Z undo.\nClick a metadata lock icon or press Ctrl+L to toggle protection."
            ),
            "Parameter mapping": (
                "Numeric Reference columns are listed; “Reference” suffix "
                "columns pair by name."
            ),
        }

        for title, help_text in expected_help.items():
            self.assertIn(title, titles)
            self.assertEqual(titles[title].toolTip(), help_text)

        visible_text = {label.text() for label in labels}
        for help_text in expected_help.values():
            for line in help_text.splitlines():
                self.assertNotIn(line, visible_text)

    def test_raw_table_paste_auto_runs_after_first_manual_run(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)

        self.window.analyze_button.click()
        self.assertIsNotNone(self.window.result)

        APP.clipboard().setText(
            "Wafer ID\tCD_Bot\tSPA\nW1\t2\t3\nW2\t3\t4\nW3\t4\t5"
        )
        self.window.raw_view.setCurrentIndex(self.window.raw_model.index(0, 0))
        self.window.raw_view.paste()
        APP.processEvents()

        self.assertIsNotNone(self.window.result)
        self.assertEqual(
            self.window.result.series("CD_Bot")["Raw"].tolist(),
            [2.0, 3.0, 4.0],
        )

    def test_raw_mapping_change_auto_runs_and_preserves_layout(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window._run_analysis_clicked()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        self.window.setup_splitter.setSizes([500, 260, 900])
        APP.processEvents()
        sizes = tuple(self.window.setup_splitter.sizes()[:2])

        self.window.mapping_table.cellWidget(0, 3).setCurrentText("SPA")
        APP.processEvents()

        self.assertIsNotNone(self.window.result)
        self.assertEqual(
            self.window.result.summary.loc[0, "Raw column"],
            "SPA",
        )
        self.assertEqual(tuple(self.window.setup_splitter.sizes()[:2]), sizes)

    def test_reference_raw_and_mapping_edits_auto_refresh_without_clearing_results(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window._run_analysis_clicked()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        self.window.setup_splitter.setSizes([510, 250, 900])
        APP.processEvents()
        sizes = tuple(self.window.setup_splitter.sizes()[:2])

        self.window.reference_model.setData(
            self.window.reference_model.index(1, 1), "14"
        )
        self.assertIsNotNone(self.window.result)
        APP.processEvents()
        self.assertEqual(
            self.window.result.series("CD_Bot")["Reference"].iloc[0], 14.0
        )

        self.window.raw_model.setData(self.window.raw_model.index(1, 1), "1.5")
        self.assertIsNotNone(self.window.result)
        APP.processEvents()
        self.assertEqual(
            self.window.result.series("CD_Bot")["Raw"].iloc[0], 1.5
        )

        self.window.mapping_table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        self.assertIsNotNone(self.window.result)
        APP.processEvents()
        QTest.qWait(1)
        APP.processEvents()
        self.assertEqual(self.window.result.parameter_names, ("SPA",))
        self.assertEqual(tuple(self.window.setup_splitter.sizes()[:2]), sizes)

    def test_selected_primary_plots_share_one_horizontal_row(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()

        plots = self.window.plot_groups["CD_Bot"]["plots"]
        self.assertEqual(tuple(plots), ("match", "trend", "bias"))
        self.assertEqual(
            {plots[name].geometry().top() for name in plots},
            {plots["match"].geometry().top()},
        )
        plot_area = self.window.plot_groups["CD_Bot"]["plot_area"]
        positions = {name: plot.mapTo(plot_area, QPoint()).x() for name, plot in plots.items()}
        self.assertLess(positions["match"] + plots["match"].width(), positions["trend"])
        self.assertLess(positions["trend"] + plots["trend"].width(), positions["bias"])
        self.assertEqual(plots["match"].width(), 340)
        self.assertAlmostEqual(
            plots["trend"].width(), plots["bias"].width(), delta=1
        )

    def test_four_primary_plots_fit_without_horizontal_scrolling(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()

        plots = self.window.plot_groups["CD_Bot"]["plots"]
        self.assertEqual(
            tuple(plots), ("match", "trend", "bias", "bias-percent")
        )
        self.assertEqual(
            self.window.setup_scroll.horizontalScrollBar().maximum(), 0
        )
        self.assertEqual(
            {plot.geometry().top() for plot in plots.values()},
            {plots["match"].geometry().top()},
        )
        flexible_widths = [
            plots[name].width() for name in ("trend", "bias", "bias-percent")
        ]
        self.assertLessEqual(max(flexible_widths) - min(flexible_widths), 1)
        plot_container = self.window.plot_groups["CD_Bot"]["plot_area"]
        self.assertTrue(all(
            plot_container.contentsRect().contains(
                plot.geometry().translated(plot.parentWidget().mapTo(plot_container, QPoint()))
            ) for plot in plots.values()
        ))

    def test_a_single_parameter_plot_card_stays_at_the_top_of_results(self):
        self.window.set_reference_frame(
            self.reference()[["Wafer ID", "CD_Bot Reference"]], "Clipboard"
        )
        self.window.set_raw_frame(
            self.raw()[["Wafer ID", "CD_Bot"]], "Clipboard"
        )
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()

        card = self.window.plot_groups["CD_Bot"]["card"]
        self.assertLessEqual(card.geometry().top(), 4)

    def test_primary_plot_height_is_fixed_for_single_and_multiple_parameters(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        multiple_heights = {
            plot.height()
            for group in self.window.plot_groups.values()
            for plot in group["plots"].values()
        }

        single = MatchingWindow()
        try:
            single.set_reference_frame(
                self.reference()[["Wafer ID", "CD_Bot Reference"]], "Clipboard"
            )
            single.set_raw_frame(
                self.raw()[["Wafer ID", "CD_Bot"]], "Clipboard"
            )
            configure_match_fixture(single)
            single.run_analysis()
            single.resize(1600, 900)
            single.show()
            APP.processEvents()
            single_heights = {
                plot.height()
                for group in single.plot_groups.values()
                for plot in group["plots"].values()
            }
        finally:
            single.close()

        self.assertEqual(multiple_heights, {330})
        self.assertEqual(single_heights, {330})
        self.assertEqual(
            self.window.plot_groups["CD_Bot"]["plots"]["match"].width(), 340
        )
        self.assertEqual(self.window.plot_groups_layout.spacing(), 8)

    def test_match_plot_shows_fit_equation_to_the_right_of_its_title(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        group = self.window.plot_groups["CD_Bot"]
        match_widget = group["plots"]["match"]
        match = match_widget.getPlotItem()
        annotations = [item for item in match.items if isinstance(item, pg.TextItem)]
        self.assertEqual(annotations, [])
        self.assertEqual(group["match_title"].text(), "CD_Bot")
        self.assertEqual(group["match_formula"].text(), "y = 10x + 2\nR² = 1")
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        title_rect = group["match_title"].geometry()
        formula_rect = group["match_formula"].geometry()
        self.assertLessEqual(title_rect.right(), formula_rect.left())
        self.assertLessEqual(formula_rect.right(), match_widget.width())
        view_top = match_widget.mapFromScene(
            match.getViewBox().sceneBoundingRect().topLeft()
        ).y()
        self.assertLessEqual(formula_rect.bottom(), view_top)

    def test_result_plots_show_four_sided_frames_and_use_box_zoom_mode(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()

        plots = self.window.plot_groups["CD_Bot"]["plots"]
        for plot_widget in plots.values():
            plot = plot_widget.getPlotItem()
            view = plot.getViewBox()
            self.assertEqual(view.state["mouseMode"], pg.ViewBox.RectMode)
            self.assertEqual(view.border.style(), Qt.PenStyle.NoPen)
            widths = []
            for axis_name in ("top", "right", "bottom", "left"):
                axis = plot.getAxis(axis_name)
                self.assertTrue(axis.isVisible())
                widths.append(axis.pen().widthF())
            self.assertEqual(len(set(widths)), 1)
            self.assertGreater(plot.getAxis("top").geometry().height(), 0)
            self.assertGreater(plot.getAxis("right").geometry().width(), 0)

    def test_primary_plot_frames_align_and_omit_the_wafer_axis_title(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()

        plots = self.window.plot_groups["CD_Bot"]["plots"]
        view_rects = []
        for widget in plots.values():
            scene_rect = widget.getPlotItem().getViewBox().sceneBoundingRect()
            top_left = widget.mapFromScene(scene_rect.topLeft())
            bottom_right = widget.mapFromScene(scene_rect.bottomRight())
            view_rects.append((top_left.y(), bottom_right.y()))
        self.assertLessEqual(max(top for top, _ in view_rects) - min(
            top for top, _ in view_rects
        ), 1)
        self.assertLessEqual(max(bottom for _, bottom in view_rects) - min(
            bottom for _, bottom in view_rects
        ), 1)
        for name in ("trend", "bias"):
            self.assertEqual(plots[name].getAxis("bottom").labelText.strip(), "")

    def test_mapping_results_flag_out_of_range_slope_and_r_squared(self):
        reference = pd.DataFrame({
            "Slope Reference": [2.0, 4.0, 6.0, 8.0],
            "RSQ Reference": [2.0, 1.0, 2.0, 5.0],
        })
        raw = pd.DataFrame({
            "Slope": [1.0, 2.0, 3.0, 4.0],
            "RSQ": [1.0, 2.0, 3.0, 4.0],
        })
        self.window.set_reference_frame(reference, "Clipboard")
        self.window.set_raw_frame(raw, "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        slope_bad = self.window.mapping_table.item(0, 4)
        r_squared_good = self.window.mapping_table.item(0, 6)
        slope_good = self.window.mapping_table.item(1, 4)
        r_squared_bad = self.window.mapping_table.item(1, 6)

        self.assertNotEqual(
            slope_bad.background().style(), Qt.BrushStyle.NoBrush
        )
        self.assertIn("0.9–1.1", slope_bad.toolTip())
        self.assertEqual(
            r_squared_good.background().style(), Qt.BrushStyle.NoBrush
        )
        self.assertEqual(
            slope_good.background().style(), Qt.BrushStyle.NoBrush
        )
        self.assertNotEqual(
            r_squared_bad.background().style(), Qt.BrushStyle.NoBrush
        )
        self.assertIn("below 0.9", r_squared_bad.toolTip())

    def test_single_wafer_table_flags_the_same_quality_thresholds(self):
        model = DataFrameModel(pd.DataFrame({
            "Slope": [0.89, 1.0],
            "R²": [0.95, 0.89],
        }))

        self.assertIsNotNone(model.data(model.index(0, 0), Qt.ItemDataRole.BackgroundRole))
        self.assertIsNone(model.data(model.index(1, 0), Qt.ItemDataRole.BackgroundRole))
        self.assertIsNone(model.data(model.index(0, 1), Qt.ItemDataRole.BackgroundRole))
        self.assertIsNotNone(model.data(model.index(1, 1), Qt.ItemDataRole.BackgroundRole))

    def test_trend_legend_visibility_survives_data_refresh(self):
        from unittest.mock import Mock

        window = self.window
        window.set_reference_frame(self.reference(), "Clipboard")
        window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(window)
        window.match_type.setCurrentText("TEM")
        window.run_analysis()

        def trend(parameter="CD_Bot"):
            return window.plot_groups[parameter]["plots"]["trend"]

        def sample(name, parameter="CD_Bot"):
            return next(s for s, _ in trend(parameter).getPlotItem().legend.items
                        if s.item.name() == name)

        click = Mock()
        click.button.return_value = Qt.MouseButton.LeftButton
        sample("PMISH").mouseClickEvent(click)
        self.assertFalse(sample("PMISH").item.isVisible())
        window.raw_model.edit({(1, 1): ""})
        window.run_analysis()
        self.assertFalse(sample("PMISH").item.isVisible())
        self.assertTrue(sample("TEM").item.isVisible())
        self.assertTrue(sample("PMISH", "SPA").item.isVisible())

        window.raw_model.edit({(1, 1): "1.5"})
        window.run_analysis()
        trend().card_checkbox.setChecked(False)
        self.assertFalse(sample("PMISH").item.isVisible())
        sample("PMISH").mouseClickEvent(click)
        self.assertEqual(sample("PMISH").item.yData.tolist(), [1.5, 2., 3.])
        sample("TEM").mouseClickEvent(click)
        trend().card_checkbox.setChecked(True)
        self.assertTrue(sample("PMISH").item.isVisible())
        self.assertFalse(sample("TEM").item.isVisible())

    def test_trend_and_bias_use_visible_point_lines(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.match_type.setCurrentText("TEM")
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()

        plots = self.window.plot_groups["CD_Bot"]["plots"]
        trend_items = {
            item.name(): item for item in plots["trend"].listDataItems()
        }
        self.assertEqual(set(trend_items), {"PMISH", "TEM"})
        self.assertEqual(
            trend_items["TEM"].opts["pen"].color().name(),
            "#ed7d31",
        )
        self.assertEqual(
            trend_items["PMISH"].opts["pen"].color().name(),
            "#5b9bd5",
        )
        for item in trend_items.values():
            self.assertEqual(item.opts["pen"].style(), Qt.PenStyle.SolidLine)
            self.assertEqual(item.opts["pen"].widthF(), 2.5)
            self.assertEqual(item.opts["symbol"], "o")
            self.assertEqual(item.opts["symbolSize"], 6)

        bias_item = plots["bias"].listDataItems()[0]
        self.assertEqual(bias_item.opts["symbol"], "o")
        self.assertEqual(bias_item.opts["pen"].widthF(), 2.5)
        self.assertEqual(bias_item.opts["symbolSize"], 6)
        bias_percent_item = plots["bias-percent"].listDataItems()[0]
        self.assertEqual(bias_percent_item.opts["symbol"], "o")
        self.assertEqual(bias_percent_item.opts["pen"].widthF(), 2.5)
        self.assertEqual(bias_percent_item.opts["symbolSize"], 6)
        self.assertEqual(plots["match"].getAxis("bottom").labelText, "PMISH")
        self.assertEqual(plots["match"].getAxis("left").labelText, "TEM")
        self.assertEqual(plots["trend"].getAxis("left").labelText, "CD_Bot")
        self.assertEqual(plots["bias"].getAxis("left").labelText, "Bias (nm)")
        self.assertEqual(
            plots["bias-percent"].getAxis("left").labelText,
            "Bias (%)",
        )
        self.assertFalse(plots["bias"].getAxis("left").autoSIPrefix)
        self.assertFalse(plots["bias-percent"].getAxis("left").autoSIPrefix)
        self.assertEqual(
            plots["trend"]._wafer_axis._tickLevels,
            [[(1.0, "W1"), (2.0, "W2"), (3.0, "W3")]],
        )

    def test_clicking_a_match_point_previews_the_same_row_across_match_and_bias(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1500, 950)
        self.window.show()
        APP.processEvents()
        plots = self.window.plot_groups["CD_Bot"]["plots"]
        match = plots["match"]
        point = match.listDataItems()[0].scatter.points()[1]
        position = match.mapFromScene(match.listDataItems()[0].scatter.mapToScene(point.pos()))
        QTest.mouseClick(match.viewport(), Qt.MouseButton.LeftButton, pos=position)
        APP.processEvents()
        for plot in plots.values():
            self.assertGreater(len(plot.point_selection.preview.data)
                               + len(plot.point_selection.highlight.data), 0)
        self.assertTrue(match.point_selection.selected)
        menu = plots["bias"].getViewBox().getMenu(None)
        menu.aboutToShow.emit()
        actions = {action.text(): action for action in menu.actions()}
        self.assertFalse(actions["Remove Selection"].isEnabled())
        self.assertTrue(actions["Uncheck Selection"].isEnabled())
        self.assertFalse(actions["Set Test Flag"].isEnabled())
        match_menu = match.getViewBox().getMenu(None)
        match_menu.aboutToShow.emit()
        match_actions = {action.text(): action for action in match_menu.actions()}
        self.assertTrue(match_actions["Remove Selection"].isEnabled())
        self.assertTrue(match_actions["Set Test Flag"].isEnabled())

        blank = match.getViewBox().mapViewToScene(QPointF(0.1, 0.1))
        QTest.mouseClick(match.viewport(), Qt.MouseButton.LeftButton,
                         pos=match.mapFromScene(blank))
        APP.processEvents()
        self.assertFalse(match.point_selection.selected)
        self.assertEqual(len(plots["match"].point_selection.preview.data), 0)
        self.assertEqual(len(plots["bias"].point_selection.preview.data), 0)

    def test_remove_selection_hides_markers_without_breaking_wkb_trend_line(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1500, 950)
        self.window.show()
        APP.processEvents()
        trend = self.window.plot_groups["CD_Bot"]["plots"]["trend"]
        source_curve = trend.listDataItems()[0]
        point = source_curve.scatter.points()[1]
        position = trend.mapFromScene(source_curve.scatter.mapToScene(point.pos()))
        QTest.mouseClick(trend.viewport(), Qt.MouseButton.LeftButton, pos=position)
        APP.processEvents()
        curve, removed_index = next(iter(trend.point_selection.selected))
        y_data = curve.yData.copy()
        x_data = curve.xData.copy()
        menu = trend.getViewBox().getMenu(None)
        menu.aboutToShow.emit()
        actions = {action.text(): action for action in menu.actions()}
        actions["Remove Selection"].trigger()
        APP.processEvents()
        np.testing.assert_equal(curve.yData, np.delete(y_data, removed_index))
        np.testing.assert_equal(curve.xData, np.delete(x_data, removed_index))
        self.assertEqual(len(curve.scatter.points()), len(y_data) - 1)

    def test_final_bias_axes_fit_measurements_not_the_zero_reference_line(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.result_mode.setCurrentText("Final")
        raw = self.raw()
        raw["CD_Bot"] = [9, 19.1, 29.2]
        raw["SPA"] = [8, 10.1, 12.2]
        self.window.set_raw_frame(raw, "Final Clipboard")
        configure_match_fixture(self.window)
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()
        self.window.resize(1500, 900)
        self.window.show()
        APP.processEvents()
        for parameter, negative in (("CD_Bot", True), ("SPA", False)):
            for name in ("bias", "bias-percent"):
                with self.subTest(parameter=parameter, plot=name):
                    plot = self.window.plot_groups[parameter]["plots"][name]
                    view = plot.getViewBox()
                    values = plot.listDataItems()[0].getData()[1]
                    lines = [item for item in plot.getPlotItem().items if isinstance(item, pg.InfiniteLine)]
                    self.assertEqual(len(lines), 1)
                    self.assertEqual(lines[0].value(), 0)
                    # Check both first draw and the native Auto Scale path after zoom.
                    for reset in (False, True):
                        if reset:
                            view.setYRange(-100, 100, padding=0)
                            view.enableAutoRange(axis=pg.ViewBox.YAxis, enable=True)
                            APP.processEvents()
                        low, high = view.viewRange()[1]
                        self.assertLess(low, min(values))
                        self.assertGreater(high, max(values))
                        if negative:
                            self.assertLess(high, 0)
                        else:
                            self.assertGreater(low, 0)

    def test_bias_auto_range_keeps_zero_crossings_and_constant_values_visible(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.result_mode.setCurrentText("Final")
        raw = self.raw()
        raw["CD_Bot"] = [11, 22, 33]
        raw["SPA"] = [5, 7, 9]
        self.window.set_raw_frame(raw, "Final Clipboard")
        configure_match_fixture(self.window)
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()
        for parameter in ("CD_Bot", "SPA"):
            for name in ("bias", "bias-percent"):
                with self.subTest(parameter=parameter, plot=name):
                    plot = self.window.plot_groups[parameter]["plots"][name]
                    plot.getViewBox().autoRange()
                    low, high = plot.getViewBox().viewRange()[1]
                    values = plot.listDataItems()[0].getData()[1]
                    self.assertLess(low, min(values))
                    self.assertGreater(high, max(values))
                    self.assertLess(low, 0)
                    self.assertGreater(high, 0)

    def test_trend_card_checkbox_switches_between_raw_and_carded_values(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        group = self.window.plot_groups["CD_Bot"]
        checkbox = group["plots"]["trend"].findChild(
            QCheckBox, "trendCardToggle"
        )
        self.assertIsNotNone(checkbox)
        self.assertEqual(checkbox.text(), "Calibration")
        self.assertTrue(checkbox.isChecked())
        pmish = {
            item.name(): item for item in group["plots"]["trend"].listDataItems()
        }["PMISH"]
        self.assertEqual(pmish.yData.tolist(), [12.0, 22.0, 32.0])

        checkbox.setChecked(False)
        APP.processEvents()

        pmish = {
            item.name(): item for item in group["plots"]["trend"].listDataItems()
        }["PMISH"]
        self.assertEqual(pmish.yData.tolist(), [1.0, 2.0, 3.0])

    def test_run_analysis_preserves_the_setup_scroll_position(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        scroll_bar = self.window.setup_scroll.verticalScrollBar()
        scroll_bar.setValue(0)

        self.window.analyze_button.click()
        APP.processEvents()

        self.assertEqual(scroll_bar.value(), 0)

    def test_run_analysis_preserves_the_dragged_setup_splitter_layout(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        self.window.setup_splitter.setSizes([520, 280, 760])
        APP.processEvents()
        dragged_sizes = self.window.setup_splitter.sizes()

        self.window.run_analysis()
        APP.processEvents()

        self.assertEqual(
            self.window.setup_splitter.sizes()[:2],
            dragged_sizes[:2],
        )

    def test_wkb_restores_the_saved_setup_splitter_layout(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        self.window.setup_splitter.setSizes([320, 520, 1600])
        APP.processEvents()
        saved_sizes = tuple(self.window.setup_splitter.sizes())

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "layout.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow()
            try:
                reopened.resize(1600, 900)
                reopened.show()
                APP.processEvents()
                reopened.load_workbook(path)
                APP.processEvents()
                self.assertEqual(
                    tuple(reopened.setup_splitter.sizes()[:2]),
                    saved_sizes[:2],
                )
                self.assertEqual(
                    reopened.setup_scroll.verticalScrollBar().value(), 0
                )
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_wkb_paths_are_sent_to_the_diagnostic_log(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "diagnostic.mwkb"
            with self.assertLogs("metrology_workspace", level="INFO") as captured:
                self.window.save_workbook(path)
                self.window.load_workbook(path)

        messages = "\n".join(captured.output)
        self.assertIn(f"WKB saved: {path.resolve()}", messages)
        self.assertIn(f"WKB opened: {path.resolve()}", messages)

    def test_recent_wkb_menu_reopens_a_persisted_workbook(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "recent-analysis.mwkb"
            self.window.save_workbook(path)
            with (
                patch(
                    "metrology_app.matching_window.recent_wkb_paths",
                    create=True,
                    return_value=(path.resolve(),),
                ),
                patch(
                    "metrology_app.matching_window.remember_recent_wkb",
                    create=True,
                    return_value=(path.resolve(),),
                ),
            ):
                reopened = MatchingWindow()
                try:
                    recent_action = reopened.open_recent_menu.actions()[0]
                    self.assertIn(path.name, recent_action.text())
                    self.assertEqual(recent_action.toolTip(), str(path.resolve()))

                    recent_action.trigger()

                    self.assertEqual(reopened.workbook_path, path.resolve())
                finally:
                    reopened.close()
                    reopened.deleteLater()
                    APP.processEvents()

    def test_opening_a_wkb_remembers_it_in_the_recent_menu(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "remember-opened.mwkb"
            self.window.save_workbook(path)
            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    return_value=(str(path), "Matching Workbook (*.mwkb)"),
                ),
                patch(
                    "metrology_app.matching_window.remember_recent_wkb",
                    return_value=(path.resolve(),),
                ) as remember,
            ):
                self.window.open_wkb_dialog()

            remember.assert_called_once_with(path.resolve())
            self.assertEqual(
                self.window.open_recent_menu.actions()[0].toolTip(),
                str(path.resolve()),
            )

    def test_unavailable_recent_settings_do_not_fail_wkb_save(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "still-saved.mwkb"
            self.window.save_workbook(path)
            with (
                patch(
                    "metrology_app.matching_window.remember_recent_wkb",
                    side_effect=PermissionError("settings unavailable"),
                ),
                patch.object(QMessageBox, "warning") as warning,
            ):
                saved = self.window.save_wkb()

            self.assertEqual(saved, path.resolve())
            self.assertTrue(path.is_file())
            warning.assert_not_called()

    def test_reveal_wkb_action_selects_the_current_workbook(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "locate-this.mwkb"
            self.window.save_workbook(path)
            self.assertTrue(self.window.reveal_wkb_action.isEnabled())

            with patch(
                "metrology_app.matching_window.reveal_path_in_folder",
                create=True,
            ) as reveal:
                self.window.reveal_wkb_action.trigger()

            reveal.assert_called_once_with(path.resolve())

    def test_parameter_plot_order_survives_run_and_wkb(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        card = self.window.plot_groups["CD_Bot"]["card"]
        self.assertTrue(card.acceptDrops())
        self.assertIsNotNone(card.findChild(QLabel, "parameterDragHandle"))
        self.window.move_parameter("SPA", "CD_Bot", before=True)

        self.assertEqual(self.window.parameter_order(), ("SPA", "CD_Bot"))
        self.window.run_analysis()
        self.assertEqual(self.window.parameter_order(), ("SPA", "CD_Bot"))

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "order.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                self.assertEqual(reopened.parameter_order(), ("SPA", "CD_Bot"))
                self.assertFalse(hasattr(reopened, "reset_order_button"))
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_numeric_reference_columns_without_suffix_can_be_mapped_manually(self):
        reference = pd.DataFrame({
            "Wafer ID": ["slot16", "", "slot17"],
            "Die Seq": ["2", "36", "2"],
            "PMISH": ["1.1", "2.1", "3.1"],
            "TEM": ["2.0", "4.0", "6.0"],
            "BIAS": ["0.9", "1.9", "2.9"],
        })
        raw = pd.DataFrame({
            "Cur SME File Path": ["a", "b", "c"],
            "Wafer ID": ["W1", "W1", "W2"],
            "Lot ID": ["L1", "L1", "L1"],
            "Tool SN": ["T1", "T1", "T1"],
            "PAD Name": ["P1", "P1", "P1"],
            "OCD CD": ["1.0", "2.0", "3.0"],
        })

        self.window.set_reference_frame(reference, "Clipboard")
        self.window.set_raw_frame(raw, "Clipboard")
        self.assertEqual(self.window.mapping_table.rowCount(), 0)
        for column in ("PMISH", "TEM", "BIAS"):
            with patch("metrology_app.matching_window.QInputDialog.getItem", return_value=(column, True)) as dialog:
                self.window.add_parameter_mapping()
            self.assertEqual(dialog.call_args.args[3], ["PMISH", "TEM", "BIAS"])

        reference_columns = [
            self.window.mapping_table.item(row, 2).text()
            for row in range(self.window.mapping_table.rowCount())
        ]
        self.assertEqual(reference_columns, ["PMISH", "TEM", "BIAS"])
        self.assertTrue(all(
            self.window.mapping_table.item(row, 0).checkState() == Qt.CheckState.Unchecked
            for row in range(self.window.mapping_table.rowCount())
        ))

        tem_row = reference_columns.index("TEM")
        self.window.mapping_table.cellWidget(tem_row, 3).setCurrentText("OCD CD")
        self.window.mapping_table.item(tem_row, 0).setCheckState(Qt.CheckState.Checked)

        self.assertTrue(self.window.analyze_button.isEnabled())
        result = self.window.run_analysis()
        self.assertEqual(result.parameter_names, ("TEM",))
        self.assertEqual(result.card("TEM").slope, 2.0)

    def test_final_mode_keeps_evaluated_values_equal_to_raw_data(self):
        reference = pd.DataFrame({"CD Reference": [10.0, 20.0, 30.0]})
        raw = pd.DataFrame({"CD": [11.0, 19.0, 31.0]})
        self.window.set_reference_frame(reference, "Clipboard")
        self.window.set_raw_frame(raw, "Clipboard")
        configure_match_fixture(self.window)
        self.window.result_mode.setCurrentText("Final")
        self.window.set_raw_frame(raw, "Final clipboard")

        result = self.window.run_analysis()

        self.assertEqual(result.series("CD")["Evaluated Value"].tolist(), [11.0, 19.0, 31.0])

    def test_preview_and_final_fullmap_open_in_the_existing_wafer_workspace(self):
        opened = []

        class FakeWaferWorkspace:
            def __init__(self):
                self.cards = {}

            def set_parameter_cards(self, cards):
                self.cards = dict(cards)

            def set_table(self, frame, source):
                self.frame = frame
                self.source = source

            def show(self):
                opened.append(self)

        self.window.close()
        self.window.deleteLater()
        self.window = MatchingWindow(wafer_window_factory=FakeWaferWorkspace)
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.set_preview_frame(pd.DataFrame({
            "Wafer ID": ["P1", "P1"],
            "X": [-1.0, 1.0],
            "Y": [0.0, 0.0],
            "CD_Bot": [4.0, 5.0],
            "SPA": [5.0, 6.0],
        }), "Preview clipboard")
        final = pd.DataFrame({
            "Wafer ID": ["F1", "F1"],
            "X": [-1.0, 1.0],
            "Y": [0.0, 0.0],
            "CD_Bot": [41.0, 51.0],
            "SPA": [11.0, 13.0],
        })
        self.window.set_final_frame(final, "Final clipboard")
        self.window.run_analysis()

        preview_workspace = self.window.open_stage_workspace("preview")
        final_workspace = self.window.open_stage_workspace("final")

        self.assertEqual(len(opened), 2)
        self.assertIn("Preview", preview_workspace.source)
        self.assertIn("Final", final_workspace.source)
        # The workspace gets the pasted values plus the Cards; applying them is
        # the workspace's own Card option, so nothing is carded up front.
        self.assertEqual(preview_workspace.frame["CD_Bot"].tolist(), [4.0, 5.0])
        self.assertEqual(
            sorted(preview_workspace.cards), ["CD_Bot", "SPA"]
        )
        pd.testing.assert_frame_equal(final_workspace.frame, final)

    def test_kla_map_edits_are_saved_in_wkb_and_not_regenerated(self):
        opened = []

        class FakeWaferWorkspace:
            def __init__(self):
                self.model = SheetModel()

            def set_table(self, frame, source):
                self.source = source
                self.model.load(frame)

            def show(self):
                opened.append(self)

        self.window.close()
        self.window.deleteLater()
        self.window = MatchingWindow(wafer_window_factory=FakeWaferWorkspace)
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        workspace = self.window.open_stage_workspace("preview")
        generated = workspace.model.frame()
        # Preview hands over the raw values; the Card is an opt-in in the
        # workspace Data tab, so the saved snapshot keeps the raw numbers.
        self.assertEqual(generated["CD_Bot"].astype(float).tolist(), [1.0, 2.0, 3.0])
        edited = generated.copy()
        edited.loc[0, "CD_Bot"] = 999.0
        workspace.model.load(edited)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "edited-map.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow(wafer_window_factory=FakeWaferWorkspace)
            try:
                reopened.load_workbook(path)
                restored_workspace = reopened.open_stage_workspace("preview")
                restored = restored_workspace.model.frame()
                self.assertEqual(float(restored.loc[0, "CD_Bot"]), 999.0)
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_preview_and_final_dynamic_edits_are_saved_independently_in_wkb(self):
        opened = []

        class FakeDynamicWorkspace:
            def __init__(self):
                self.model = SheetModel()

            def set_table(self, frame, source):
                self.source = source
                self.model.load(frame)

            def setWindowTitle(self, title):
                self.title = title

            def show(self):
                opened.append(self)

        self.window.close()
        self.window.deleteLater()
        self.window = MatchingWindow(
            dynamic_window_factory=FakeDynamicWorkspace
        )
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        preview_workspace = self.window.open_dynamic_workspace("preview")
        final_workspace = self.window.open_dynamic_workspace("final")
        preview_dynamic = pd.DataFrame({
            "Wafer ID": ["P1", "P1"],
            "Die Seq": [1, 2],
            "Cycle": [1, 1],
            "CD_Bot": [12.1, 12.2],
        })
        final_dynamic = pd.DataFrame({
            "Wafer ID": ["F1", "F1"],
            "Die Seq": [1, 2],
            "Cycle": [1, 1],
            "CD_Bot": [11.8, 11.9],
        })
        preview_workspace.model.load(preview_dynamic)
        final_workspace.model.load(final_dynamic)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dynamic-edits.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow(
                dynamic_window_factory=FakeDynamicWorkspace
            )
            try:
                reopened.load_workbook(path)
                restored_preview = reopened.open_dynamic_workspace(
                    "preview"
                ).model.frame()
                restored_final = reopened.open_dynamic_workspace(
                    "final"
                ).model.frame()
                pd.testing.assert_frame_equal(
                    restored_preview.astype(str), preview_dynamic.astype(str)
                )
                pd.testing.assert_frame_equal(
                    restored_final.astype(str), final_dynamic.astype(str)
                )
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_closing_managed_wafer_map_saves_after_explicit_save_decision(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "managed-map.mwkb"
            self.window.save_workbook(path)
            workspace = self.window.open_stage_workspace("preview")
            try:
                column = workspace.model.frame().columns.get_loc("CD_Bot")
                workspace.model.edit({(1, column): "999"})
                with patch.object(
                    QMessageBox,
                    "question",
                    return_value=QMessageBox.StandardButton.Save,
                ) as discard_prompt:
                    closed = workspace.close()

                self.assertTrue(closed)
                discard_prompt.assert_called_once()
                saved = MatchWorkbook.load(path)
                self.assertEqual(float(saved.preview_map.loc[0, "CD_Bot"]), 999.0)
            finally:
                workspace.model.undo.setClean()
                workspace.close()
                workspace.deleteLater()
                APP.processEvents()

    def test_closing_managed_dynamic_saves_after_explicit_save_decision(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.preview_dynamic_frame = pd.DataFrame({
            "Wafer ID": ["W1", "W1", "W1", "W1"],
            "Die Seq": [1, 2, 1, 2],
            "Cycle": [1, 1, 2, 2],
            "CD_Bot": [10.0, 20.0, 11.0, 22.0],
        })

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "managed-dynamic.mwkb"
            self.window.save_workbook(path)
            workspace = self.window.open_dynamic_workspace("preview")
            try:
                column = workspace.model.frame().columns.get_loc("CD_Bot")
                workspace.model.edit({(1, column): "777"})
                with patch.object(
                    QMessageBox,
                    "question",
                    return_value=QMessageBox.StandardButton.Save,
                ) as discard_prompt:
                    closed = workspace.close()

                self.assertTrue(closed)
                discard_prompt.assert_called_once()
                saved = MatchWorkbook.load(path)
                self.assertEqual(
                    float(saved.preview_dynamic.loc[0, "CD_Bot"]), 777.0
                )
            finally:
                workspace.model.undo.setClean()
                workspace.close()
                workspace.deleteLater()
                APP.processEvents()

    def test_kla_refresh_keeps_each_windows_plot_view(self):
        """A data refresh repaints plots in place: zoom, scroll and page stay."""
        from tests.test_wafer_static import finish_graphics
        parameters = [f"P{i}" for i in range(6)]
        xs = [-2.0, -1.0, 0.0, 1.0, 2.0, 0.0]
        ys = [0.0, 1.0, 2.0, 0.0, -1.0, -2.0]
        reference_rows, raw_rows = [], []
        for wafer in range(4):
            for die in range(6):
                value = float(wafer * 6 + die)
                reference_rows.append({
                    "Wafer ID": f"W{wafer}",
                    "Die Seq": die + 1,
                    "FIELD X": xs[die],
                    "FIELD Y": ys[die],
                    **{
                        f"{name} Reference": value + offset
                        for offset, name in enumerate(parameters)
                    },
                })
                raw_rows.append({
                    "Wafer ID": f"W{wafer}",
                    "Die Seq": die + 1,
                    "FIELD X": xs[die],
                    "FIELD Y": ys[die],
                    **{
                        name: value + offset - 1.0
                        for offset, name in enumerate(parameters)
                    },
                })
        self.window.set_reference_frame(
            pd.DataFrame(reference_rows), "Clipboard"
        )
        self.window.set_raw_frame(pd.DataFrame(raw_rows), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        map_window = self.window.open_stage_workspace("preview")
        correlation_window = self.window.open_correlation_workspace()

        try:
            map_page = map_window.plot_page
            correlation_window.set_reference_table(self.window.reference_model.frame(), "Manual Reference")
            map_window.tabs.setCurrentIndex(1)
            map_window.check_all(map_window.wafer_list, True)
            map_window.check_all(map_window.parameter_list, True)
            map_page.selector.selectAll()
            map_page.draw_maps()
            finish_graphics(map_page)
            APP.processEvents()
            self.assertIsNotNone(map_page.result)
            map_page.zoom.setCurrentText("150%")
            APP.processEvents()
            map_page.scroll.horizontalScrollBar().setValue(70)
            map_page.scroll.verticalScrollBar().setValue(90)
            map_page.show_selector()

            correlation_page = correlation_window.correlation_page
            correlation_window.tabs.setCurrentIndex(2)
            correlation_page.selector.selectAll()
            correlation_page.draw_plot()
            APP.processEvents()
            self.assertTrue(correlation_page.ready)
            self.assertGreater(correlation_page.page_count(), 1)
            correlation_page.set_page(1)
            correlation_page.show_selector()

            trend_page = correlation_window.sequence_page
            correlation_window.tabs.setCurrentIndex(3)
            trend_page.selector.selectAll()
            trend_page.draw_plot()
            APP.processEvents()
            trend_page.show_selector()

            replacement = self.window.raw_model.frame().copy()
            column = replacement.columns.get_loc("P0")
            replacement.iloc[0, column] = "400"
            self.window.raw_model.edit({(1, column): "400"})
            APP.processEvents()
            self.window.run_analysis()
            QTest.qWait(800)
            APP.processEvents()

            self.assertIs(map_page.stack.currentWidget(), map_page.selector_panel)
            self.assertEqual(map_page.zoom.currentText(), "150%")
            # The new canvas may clamp an offset by a pixel or two; what matters
            # is that the view did not snap back to the top-left corner.
            self.assertAlmostEqual(
                map_page.scroll.horizontalScrollBar().value(), 70, delta=3
            )
            self.assertAlmostEqual(
                map_page.scroll.verticalScrollBar().value(), 90, delta=3
            )
            self.assertIs(
                correlation_page.stack.currentWidget(),
                correlation_page.selector_panel,
            )
            self.assertEqual(correlation_page.page_index, 1)
            self.assertIs(
                trend_page.stack.currentWidget(), trend_page.selector_panel
            )
        finally:
            self.window._close_stage_windows()
            APP.processEvents()

    def test_correlation_analysis_menu_owns_separate_axis_policies(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        workspace = self.window.open_correlation_workspace()
        menus = {action.text(): action.menu() for action in workspace.analysis_menu.actions() if action.menu()}
        self.assertEqual(set(menus), {"Wafer Mean / Sigma Plot Type", "Trend Y Axes", "Mean/Sigma Y Axes"})
        bar, line = [action for action in menus["Wafer Mean / Sigma Plot Type"].actions()
                     if action.actionGroup()]
        self.assertTrue(bar.isChecked())
        line.trigger()
        self.assertNotIn("Trend Y axes", [action.text() for action in self.window.analysis_menu.actions()])
        trend, stats = workspace.sequence_page, workspace.wafer_statistics_page
        self.assertTrue(trend.axis_mode.isHidden())
        self.assertEqual(trend.axis_ratio.decimals(), 3)
        trend.axis_ratio.setValue(2.75)
        stats.axis_ratio.setValue(4.125)
        for label, choice in (("Trend Y Axes", "Always one"), ("Mean/Sigma Y Axes", "Always two")):
            next(action for action in menus[label].actions() if choice in action.text()).trigger()
        workspace.plot_decimal_places.setValue(4)
        self.assertEqual((trend.axis_mode_value(), stats.axis_mode_value()), ("single", "dual"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "second-axis.mwkb"
            self.window.save_workbook(path)
            self.window._close_stage_windows()
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                restored = reopened.open_correlation_workspace()
                self.assertEqual(restored.sequence_page.axis_mode_value(), "single")
                self.assertEqual(restored.sequence_page.axis_ratio_limit(), 2.75)
                self.assertEqual(restored.wafer_statistics_page.axis_mode_value(), "dual")
                self.assertEqual(restored.wafer_statistics_page.axis_ratio_limit(), 4.125)
                self.assertEqual(restored.wafer_statistics_page.plot_type, "line")
                self.assertEqual(restored.plot_decimal_places.value(), 4)
                reopened._close_stage_windows()
            finally:
                reopened.document.force_close = True
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_standalone_correlation_window_uses_the_analysis_menu(self):
        workspace = CorrelationWindow()
        try:
            self.assertTrue(workspace.sequence_page.axis_mode.isHidden())
            self.assertEqual(workspace.sequence_page.axis_mode_value(), "auto")
            self.assertEqual(workspace.plot_decimal_places.value(), 3)
            self.assertEqual(
                [action.text() for action in workspace.analysis_menu.actions() if action.menu()],
                ["Wafer Mean / Sigma Plot Type", "Trend Y Axes", "Mean/Sigma Y Axes"],
            )
        finally:
            workspace.document.force_close = True
            workspace.close()
            workspace.deleteLater()
            APP.processEvents()

    def test_stage_selection_cannot_override_shared_axis_settings(self):
        """Opening a stage cannot overwrite the workbook menu's policy."""
        workspace = CorrelationWindow()
        try:
            self.window.set_trend_axis_mode("dual")
            self.window._correlation_selection_states["preview"] = {
                "trend_axis_ratio": 2.75,
            }
            self.window._offer_second_axis_settings(workspace)
            self.assertEqual(self.window.trend_axis_mode, "dual")
            self.assertEqual(workspace.sequence_page.axis_mode_value(), "dual")
            self.assertEqual(workspace.sequence_page.axis_ratio_limit(), 1.0)
        finally:
            workspace.close()
            workspace.deleteLater()
            APP.processEvents()

    def test_axis_settings_are_independent_between_preview_and_final(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Preview clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.set_second_axis_ratio(2.75)
        self.window.set_trend_axis_mode("dual")
        preview = self.window.open_correlation_workspace()
        self.window.result_mode.setCurrentText("Final")
        self.window.set_raw_frame(self.raw(), "Final clipboard")
        final = self.window.open_correlation_workspace()
        for workspace in (preview, final):
            self.assertEqual(workspace.sequence_page.axis_ratio_limit(), 2.75)
            self.assertEqual(workspace.sequence_page.axis_mode_value(), "dual")
        final.sequence_page.restore_axis_mode("single")
        final.sequence_page.restore_axis_ratio(4.125)
        self.window.result_mode.setCurrentText("Preview")
        self.assertEqual(preview.sequence_page.axis_mode_value(), "dual")
        self.assertEqual(final.sequence_page.axis_mode_value(), "single")
        self.assertEqual(final.sequence_page.axis_ratio_limit(), 4.125)
        self.window._close_stage_windows()

    def test_workspace_card_checkbox_applies_the_parameter_cards(self):
        """The Data tab offers the workbook Card; off until the engineer asks."""
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        workspace = self.window.open_stage_workspace("preview")
        try:
            self.assertTrue(workspace.card_check.isEnabled())
            self.assertFalse(workspace.card_check.isChecked())
            plotted = lambda: pd.to_numeric(
                workspace.plot_page.frame["CD_Bot"], errors="coerce"
            ).tolist()
            self.assertEqual(plotted(), [1.0, 2.0, 3.0])

            workspace.card_check.setChecked(True)
            APP.processEvents()
            self.assertEqual(plotted(), [12.0, 22.0, 32.0])
            # The table keeps the loaded values; only the plots use the Card.
            self.assertEqual(
                pd.to_numeric(
                    workspace.model.frame()["CD_Bot"], errors="coerce"
                ).tolist(),
                [1.0, 2.0, 3.0],
            )

            workspace.card_check.setChecked(False)
            APP.processEvents()
            self.assertEqual(plotted(), [1.0, 2.0, 3.0])
        finally:
            workspace.close()
            workspace.deleteLater()
            APP.processEvents()

    def test_dynamic_workspace_card_checkbox_applies_the_parameter_cards(self):
        self.window.set_reference_frame(pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "CD_Bot Reference": [12.0, 22.0, 32.0, 42.0, 52.0, 62.0],
        }), "Clipboard")
        self.window.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "CD_Bot": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        }), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        # Dynamic only opens with the table the workbook saved for it.
        self.window.preview_dynamic_frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "CD_Bot": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        })
        workspace = self.window.open_dynamic_workspace("preview")
        try:
            self.assertTrue(workspace.card_check.isEnabled())
            self.assertFalse(workspace.card_check.isChecked())
            self.assertEqual(
                pd.to_numeric(
                    workspace.dynamic_page.frame["CD_Bot"], errors="coerce"
                ).tolist(),
                [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
            )

            workspace.card_check.setChecked(True)
            APP.processEvents()
            self.assertEqual(
                pd.to_numeric(
                    workspace.dynamic_page.frame["CD_Bot"], errors="coerce"
                ).tolist(),
                [12.0, 22.0, 32.0, 42.0, 52.0, 62.0],
            )
        finally:
            workspace.model.undo.setClean()
            workspace.close()
            workspace.deleteLater()
            APP.processEvents()

    def test_refreshing_analysis_windows_keeps_their_active_tab(self):
        """Workbook refresh preserves views and never replaces manual Ref."""
        self.window.set_reference_frame(pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "CD_Bot Reference": [12.0, 22.0, 32.0, 42.0, 52.0, 62.0],
            "SPA Reference": [2.0, 3.0, 4.0, 5.0, 6.0, 7.0],
        }), "Clipboard")
        self.window.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "CD_Bot": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
            "SPA": [9.0, 8.0, 7.0, 6.0, 5.0, 4.0],
        }), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        map_window = self.window.open_stage_workspace("preview")
        dynamic_window = self.window.open_dynamic_workspace("preview")
        correlation_window = self.window.open_correlation_workspace()
        correlation_window.set_reference_table(self.window.reference_model.frame(), "Manual Reference")
        manual_reference = correlation_window.reference_model.document_frame().copy()

        def assert_views_kept():
            self.assertEqual(map_window.tabs.currentIndex(), 2)
            self.assertEqual(dynamic_window.tabs.currentIndex(), 2)
            self.assertEqual(correlation_window.tabs.currentIndex(), 3)
            self.assertEqual(
                (
                    map_window.sheet.currentIndex().row(),
                    map_window.sheet.currentIndex().column(),
                ),
                (3, 1),
            )
            self.assertIs(
                correlation_window.sequence_page.stack.currentWidget(),
                correlation_window.sequence_page.selector_panel,
            )

        try:
            map_window.tabs.setCurrentIndex(2)          # Radius Plot
            dynamic_window.tabs.setCurrentIndex(2)      # Trend
            correlation_window.tabs.setCurrentIndex(3)  # Trend
            map_window.sheet.setCurrentIndex(
                map_window.sheet.model().index(3, 1)
            )
            # Draw once, then go back to the curve boxes: a later refresh must
            # not yank the engineer out of the selector.
            trend = correlation_window.sequence_page
            trend.selector.selectAll()
            trend.draw_plot()
            trend.show_selector()
            APP.processEvents()

            replacement = pd.DataFrame({
                "Wafer ID": ["W1"] * 6,
                "Die Seq": [1, 2, 1, 2, 1, 2],
                "CD_Bot": [40.0, 2.0, 3.0, 4.0, 5.0, 6.0],
                "SPA": [9.0, 8.0, 7.0, 6.0, 5.0, 4.0],
            })
            self.window.set_raw_frame(replacement, "Clipboard")
            APP.processEvents()
            self.window.run_analysis()
            APP.processEvents()

            assert_views_kept()
            self.assertEqual(
                pd.to_numeric(
                    correlation_window.raw_model.frame()["CD_Bot"],
                    errors="coerce",
                ).tolist(),
                replacement["CD_Bot"].tolist(),
            )

            # Workbook Reference edits refresh dependent analyses, not manual Ref.
            reference = pd.DataFrame({
                "Wafer ID": ["W1"] * 6,
                "Die Seq": [1, 2, 1, 2, 1, 2],
                "CD_Bot Reference": [15.0, 25.0, 35.0, 45.0, 55.0, 65.0],
                "SPA Reference": [2.0, 3.0, 4.0, 5.0, 6.0, 7.0],
            })
            self.window.set_reference_frame(reference, "Clipboard")
            APP.processEvents()
            self.window.run_analysis()
            APP.processEvents()

            assert_views_kept()
            self.assertEqual(
                pd.to_numeric(
                    correlation_window.reference_model.frame()["CD_Bot Reference"],
                    errors="coerce",
                ).tolist(),
                pd.to_numeric(manual_reference["CD_Bot Reference"]).tolist(),
            )

            # Changing a parameter mapping must not rebuild the windows either.
            self.window.mapping_table.cellWidget(0, 3).setCurrentText("SPA")
            APP.processEvents()
            self.window.run_analysis()
            APP.processEvents()

            assert_views_kept()
        finally:
            self.window._close_stage_windows()
            APP.processEvents()

    def test_tem_keeps_one_analysis_window_per_button(self):
        """TEM opens each of the three windows once, not one window in total."""
        self.window.match_type.setCurrentText("TEM")
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        correlation = self.window.open_correlation_workspace()
        map_window = self.window.open_stage_workspace("preview")
        dynamic_window = self.window.open_dynamic_workspace("preview")
        try:
            self.assertEqual(
                self.window._stage_windows,
                [correlation, map_window, dynamic_window],
            )
            self.assertTrue(correlation.isVisible())
            self.assertEqual(
                self.window._stage_window_context[map_window],
                ("map", "preview"),
            )

            # Each button reuses its own window instead of opening a second one.
            repeated = self.window.open_stage_workspace("preview")
            self.assertIs(repeated, map_window)
            self.assertEqual(len(self.window._stage_windows), 3)
            self.assertEqual(
                self.window._stage_windows.count(map_window), 1
            )
        finally:
            self.window._close_stage_windows()
            APP.processEvents()

    def test_kla_and_nova_keep_all_three_analysis_windows_open(self):
        for match_type in ("KLA", "NOVA"):
            with self.subTest(match_type=match_type):
                self.window.match_type.setCurrentText(match_type)
                self.window.set_reference_frame(self.reference(), "Clipboard")
                self.window.set_raw_frame(self.raw(), "Clipboard")
                configure_match_fixture(self.window)
                self.window.run_analysis()
                windows = [
                    self.window.open_stage_workspace("preview"),
                    self.window.open_dynamic_workspace("preview"),
                    self.window.open_correlation_workspace(),
                ]
                try:
                    self.assertEqual(len(self.window._stage_windows), 3)
                    self.assertTrue(
                        all(window.isVisible() for window in windows)
                    )
                finally:
                    self.window._close_stage_windows()
                    APP.processEvents()

    def test_kla_raw_edits_refresh_every_analysis_window(self):
        """KLA/NOVA refresh Map and Correlation; Dynamic keeps its own table."""
        reference = pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "CD_Bot Reference": [12.0, 22.0, 32.0, 42.0, 52.0, 62.0],
        })
        self.window.set_reference_frame(reference, "Clipboard")
        self.window.set_raw_frame(pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "CD_Bot": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        }), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        map_window = self.window.open_stage_workspace("preview")
        dynamic_window = self.window.open_dynamic_workspace("preview")
        correlation_window = self.window.open_correlation_workspace()
        try:
            column = "CD_Bot"
            before_map = pd.to_numeric(
                map_window.model.frame()[column], errors="coerce"
            ).tolist()
            # Dynamic never copies the workbook: it starts empty and stays so.
            self.assertEqual(len(dynamic_window.model.frame().columns), 0)

            replacement = pd.DataFrame({
                "Wafer ID": ["W1"] * 6,
                "Die Seq": [1, 2, 1, 2, 1, 2],
                # A non-affine change: a plain offset would be absorbed by the
                # refitted Card and the derived Map/Dynamic tables would look
                # unchanged even though they did follow the workbook.
                "CD_Bot": [40.0, 2.0, 3.0, 4.0, 5.0, 6.0],
            })
            self.window.set_raw_frame(replacement, "Clipboard")
            APP.processEvents()
            self.window.run_analysis()
            APP.processEvents()

            self.assertEqual(
                pd.to_numeric(
                    correlation_window.raw_model.frame()[column], errors="coerce"
                ).tolist(),
                replacement[column].tolist(),
            )
            self.assertNotEqual(
                pd.to_numeric(
                    map_window.model.frame()[column], errors="coerce"
                ).tolist(),
                before_map,
            )
            self.assertEqual(len(dynamic_window.model.frame().columns), 0)
        finally:
            self.window._close_stage_windows()
            APP.processEvents()

    def test_tem_correlation_window_follows_raw_edits(self):
        self.window.match_type.setCurrentText("TEM")
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        correlation_window = self.window.open_correlation_workspace()
        try:
            replacement = self.raw().copy()
            replacement["CD_Bot"] = replacement["CD_Bot"] + 5
            self.window.set_raw_frame(replacement, "Clipboard")
            APP.processEvents()
            self.window.run_analysis()
            APP.processEvents()

            self.assertEqual(
                pd.to_numeric(
                    correlation_window.raw_model.frame()["CD_Bot"],
                    errors="coerce",
                ).tolist(),
                replacement["CD_Bot"].tolist(),
            )
        finally:
            self.window._close_stage_windows()
            APP.processEvents()

    def test_tem_map_data_stays_independent_of_raw_edits(self):
        self.window.match_type.setCurrentText("TEM")
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        independent = pd.DataFrame({
            "Wafer ID": ["W1", "W1"],
            "PAD Name": ["P1", "P1"],
            "Die Seq": [1, 2],
            "CD_Bot": [42.0, 43.0],
        })
        self.window.preview_map_frame = independent.copy()
        map_window = self.window.open_stage_workspace("preview")
        try:
            self.assertEqual(
                pd.to_numeric(
                    map_window.model.frame()["CD_Bot"], errors="coerce"
                ).tolist(),
                [42.0, 43.0],
            )

            replacement = self.raw().copy()
            replacement["CD_Bot"] = replacement["CD_Bot"] + 5
            self.window.set_raw_frame(replacement, "Clipboard")
            APP.processEvents()
            self.window.run_analysis()
            APP.processEvents()

            self.assertEqual(
                pd.to_numeric(
                    map_window.model.frame()["CD_Bot"], errors="coerce"
                ).tolist(),
                [42.0, 43.0],
            )
        finally:
            self.window._close_stage_windows()
            APP.processEvents()

    def test_closing_match_workbook_saves_and_closes_all_analysis_workspaces(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.preview_dynamic_frame = pd.DataFrame({
            "Wafer ID": ["W1", "W1", "W1", "W1"],
            "Die Seq": [1, 2, 1, 2],
            "Cycle": [1, 1, 2, 2],
            "CD_Bot": [10.0, 20.0, 11.0, 22.0],
        })

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "close-with-analysis-windows.mwkb"
            self.window.save_workbook(path)
            map_workspace = self.window.open_stage_workspace("preview")
            dynamic_workspace = self.window.open_dynamic_workspace("preview")
            correlation_workspace = self.window.open_correlation_workspace()
            try:
                map_column = map_workspace.model.frame().columns.get_loc("CD_Bot")
                dynamic_column = (
                    dynamic_workspace.model.frame().columns.get_loc("CD_Bot")
                )
                map_workspace.model.edit({(1, map_column): "999"})
                dynamic_workspace.model.edit({(1, dynamic_column): "777"})
                APP.processEvents()

                with patch.object(QMessageBox, "warning") as warning, patch.object(
                    QMessageBox, "question", return_value=QMessageBox.StandardButton.Save
                ):
                    self.assertTrue(self.window.close())
                    APP.processEvents()

                warning.assert_not_called()
                for workspace in (
                    map_workspace, dynamic_workspace, correlation_workspace
                ):
                    try:
                        visible = workspace.isVisible()
                    except RuntimeError as error:
                        self.assertIn("has been deleted", str(error))
                        visible = False
                    self.assertFalse(visible)
                saved = MatchWorkbook.load(path)
                self.assertEqual(float(saved.preview_map.loc[0, "CD_Bot"]), 999.0)
                self.assertEqual(
                    float(saved.preview_dynamic.loc[0, "CD_Bot"]), 777.0
                )
            finally:
                for workspace in (
                    map_workspace, dynamic_workspace, correlation_workspace
                ):
                    try:
                        workspace.close()
                        workspace.deleteLater()
                    except RuntimeError as error:
                        self.assertIn("has been deleted", str(error))
                APP.processEvents()

    def test_reopening_preview_dynamic_restores_its_parameter_selection(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.preview_dynamic_frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 6,
            "Die Seq": [1, 2, 1, 2, 1, 2],
            "Cycle": [1, 1, 2, 2, 3, 3],
            "CD_Bot": [10.0, 20.0, 11.0, 22.0, 12.0, 24.0],
            "SPA": [5.0, 7.0, 6.0, 9.0, 7.0, 11.0],
        })

        first = self.window.open_dynamic_workspace("preview")
        for index in range(first.parameter_list.topLevelItemCount()):
            item = first.parameter_list.topLevelItem(index)
            if item.text(0) in {"CD_Bot", "SPA"}:
                item.setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(first.selection["metrics"], ["CD_Bot", "SPA"])
        self.save_child_and_close(first)
        first.deleteLater()
        APP.processEvents()

        second = self.window.open_dynamic_workspace("preview")
        try:
            self.assertEqual(second.selection["metrics"], ["CD_Bot", "SPA"])
            self.assertEqual(
                list(second.dynamic_page.parameter_models), ["CD_Bot", "SPA"]
            )
        finally:
            second.close()
            second.deleteLater()
            APP.processEvents()

    def test_preview_and_final_wafer_quality_metrics_survive_wkb_reopen(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        frame = pd.DataFrame({
            "Wafer ID": ["W1", "W1"], "X": [-1, 1], "Y": [0, 0],
            "CD_Bot": [4, 5], "SPA": [5, 6],
            "MSE": [0.1, 0.2], "GOF": [0.9, 0.8], "NGOF": [0.8, 0.7],
            "LBH": [1, 2], "CINDEX": [3, 4], "fitTime": [10, 11],
            "regIter": [5, 6],
        })
        self.window.set_preview_frame(frame, "Preview FullMap")
        self.window.set_final_frame(frame, "Final FullMap")
        self.window.run_analysis()
        quality = ["MSE", "GOF", "NGOF", "LBH", "CINDEX"]
        for stage in ("preview", "final"):
            workspace = self.window.open_stage_workspace(stage)
            items = {workspace.parameter_list.topLevelItem(i).text(0):
                     workspace.parameter_list.topLevelItem(i)
                     for i in range(workspace.parameter_list.topLevelItemCount())}
            for column in quality:
                with self.subTest(stage=stage, column=column):
                    self.assertEqual(items[column].text(1), "NUMERIC")
                    self.assertTrue(items[column].flags() & Qt.ItemFlag.ItemIsUserCheckable)
                    self.assertEqual(items[column].checkState(0), Qt.CheckState.Unchecked)
                    items[column].setCheckState(0, Qt.CheckState.Checked)
            self.assertEqual(workspace.plot_page.selection["metrics"], quality)
            for column in ("fitTime", "regIter"):
                self.assertEqual(items[column].text(1), "METADATA")
            self.save_child_and_close(workspace)
            workspace.deleteLater()
            APP.processEvents()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "quality.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                for stage in ("preview", "final"):
                    workspace = reopened.open_stage_workspace(stage)
                    self.assertEqual(workspace.selection["metrics"], quality)
                    self.assertEqual(workspace.plot_page.selection["metrics"], quality)
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_reopening_preview_wafer_map_restores_its_parameter_selection(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        first = self.window.open_stage_workspace("preview")
        parameter = next(
            first.parameter_list.topLevelItem(index)
            for index in range(first.parameter_list.topLevelItemCount())
            if first.parameter_list.topLevelItem(index).text(0) == "CD_Bot"
        )
        parameter.setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(first.selection["metrics"], ["CD_Bot"])
        self.save_child_and_close(first)
        first.deleteLater()
        APP.processEvents()

        second = self.window.open_stage_workspace("preview")
        try:
            self.assertEqual(second.selection["metrics"], ["CD_Bot"])
            self.assertEqual(second.plot_page.selection["metrics"], ["CD_Bot"])
        finally:
            second.close()
            second.deleteLater()
            APP.processEvents()

    def test_drawn_wafer_map_auto_restores_after_window_and_wkb_reopen(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.preview_map_frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4,
            "FIELD X": [0, 1, 0, 1],
            "FIELD Y": [0, 0, 1, 1],
            "CD_Bot": [10.0, 11.0, 12.0, 13.0],
        })

        def wait_for_plot(workspace):
            deadline = time.monotonic() + 25
            page = workspace.plot_page
            while time.monotonic() < deadline:
                QTest.qWait(20)
                if (
                    page.worker is None
                    and not page.input_refresh_timer.isActive()
                    and page.result is not None
                ):
                    return
            self.fail(f"Wafer Map did not render: {page.status.text()}")

        first = self.window.open_stage_workspace("preview")
        parameter = next(
            first.parameter_list.topLevelItem(index)
            for index in range(first.parameter_list.topLevelItemCount())
            if first.parameter_list.topLevelItem(index).text(0) == "CD_Bot"
        )
        parameter.setCheckState(0, Qt.CheckState.Checked)
        selected_cell = (first.plot_page.selector.wafers[0], "CD_Bot")
        first.plot_page.selector.set_selected_cells({selected_cell})
        first.plot_page.draw_maps()
        wait_for_plot(first)
        self.save_child_and_close(first)
        first.deleteLater()
        APP.processEvents()

        second = self.window.open_stage_workspace("preview")
        try:
            wait_for_plot(second)
            self.assertEqual(second.plot_page.drawn_cells, {selected_cell})
        finally:
            second.close()
            second.deleteLater()
            APP.processEvents()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "drawn-map-state.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                restored = reopened.open_stage_workspace("preview")
                wait_for_plot(restored)
                self.assertEqual(
                    restored.plot_page.drawn_cells, {selected_cell}
                )
                restored.close()
                restored.deleteLater()
                APP.processEvents()
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_drawn_radius_plot_auto_restores_after_window_and_wkb_reopen(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.preview_map_frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4,
            "FIELD X": [0, 1, 0, 1],
            "FIELD Y": [0, 0, 1, 1],
            "CD_Bot": [10.0, 11.0, 12.0, 13.0],
        })

        def wait_for_radius(workspace):
            deadline = time.monotonic() + 5
            page = workspace.radius_page
            while time.monotonic() < deadline:
                QTest.qWait(20)
                if not page.input_refresh_timer.isActive() and page.ready:
                    return
            self.fail(f"Radius Plot did not render: {page.status.text()}")

        first = self.window.open_stage_workspace("preview")
        parameter = next(
            first.parameter_list.topLevelItem(index)
            for index in range(first.parameter_list.topLevelItemCount())
            if first.parameter_list.topLevelItem(index).text(0) == "CD_Bot"
        )
        parameter.setCheckState(0, Qt.CheckState.Checked)
        selected_cell = (first.radius_page.selector.wafers[0], "CD_Bot")
        first.radius_page.selector.set_selected_cells({selected_cell})
        first.radius_page.draw_plot()
        self.assertTrue(first.radius_page.ready, first.radius_page.status.text())
        self.save_child_and_close(first)
        first.deleteLater()
        APP.processEvents()

        second = self.window.open_stage_workspace("preview")
        try:
            wait_for_radius(second)
            self.assertEqual(second.radius_page.drawn_cells, {selected_cell})
        finally:
            second.close()
            second.deleteLater()
            APP.processEvents()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "drawn-radius-state.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                restored = reopened.open_stage_workspace("preview")
                wait_for_radius(restored)
                self.assertEqual(
                    restored.radius_page.drawn_cells, {selected_cell}
                )
                restored.close()
                restored.deleteLater()
                APP.processEvents()
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_reopened_wkb_restores_map_and_dynamic_sidebar_selections(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.preview_dynamic_frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4 + ["W2"] * 4,
            "Die Seq": [1, 2, 1, 2] * 2,
            "Cycle": [1, 1, 2, 2] * 2,
            "CD_Bot": [10, 20, 11, 22, 30, 40, 31, 42],
            "SPA": [5, 7, 6, 9, 15, 17, 16, 19],
        })

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sidebar-selections.mwkb"
            self.window.save_workbook(path)
            map_workspace = self.window.open_stage_workspace("preview")
            dynamic_workspace = self.window.open_dynamic_workspace("preview")

            for index in range(map_workspace.wafer_list.topLevelItemCount()):
                item = map_workspace.wafer_list.topLevelItem(index)
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked if "W2" in item.text(0)
                    else Qt.CheckState.Unchecked,
                )
            for index in range(map_workspace.parameter_list.topLevelItemCount()):
                item = map_workspace.parameter_list.topLevelItem(index)
                if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    item.setCheckState(
                        0,
                        Qt.CheckState.Checked
                        if item.text(0) == "CD_Bot"
                        else Qt.CheckState.Unchecked,
                    )

            for index in range(dynamic_workspace.wafer_list.topLevelItemCount()):
                item = dynamic_workspace.wafer_list.topLevelItem(index)
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked if "W2" in item.text(0)
                    else Qt.CheckState.Unchecked,
                )
            for index in range(
                dynamic_workspace.parameter_list.topLevelItemCount()
            ):
                item = dynamic_workspace.parameter_list.topLevelItem(index)
                if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    item.setCheckState(
                        0,
                        Qt.CheckState.Checked
                        if item.text(0) == "SPA"
                        else Qt.CheckState.Unchecked,
                    )
            APP.processEvents()

            self.save_child_and_close(map_workspace)
            self.save_child_and_close(dynamic_workspace)
            map_workspace.deleteLater()
            dynamic_workspace.deleteLater()
            APP.processEvents()

            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                restored_map = reopened.open_stage_workspace("preview")
                restored_dynamic = reopened.open_dynamic_workspace("preview")

                self.assertEqual(restored_map.selection["metrics"], ["CD_Bot"])
                self.assertEqual(len(restored_map.selection["wafers"]), 1)
                self.assertIn("W2", restored_map.selection["wafers"][0])
                self.assertEqual(restored_dynamic.selection["metrics"], ["SPA"])
                self.assertEqual(len(restored_dynamic.selection["wafers"]), 1)
                self.assertIn("W2", restored_dynamic.selection["wafers"][0])
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_tem_map_starts_empty_and_saved_map_is_restored(self):
        class FakeWaferWorkspace:
            def __init__(self):
                self.model = SheetModel()

            def set_table(self, frame, source):
                self.model.load(frame)

            def show(self):
                pass

        self.window.close()
        self.window.deleteLater()
        self.window = MatchingWindow(wafer_window_factory=FakeWaferWorkspace)
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.match_type.setCurrentText("TEM")
        self.window.run_analysis()

        workspace = self.window.open_stage_workspace("preview")
        self.assertTrue(workspace.model.frame().empty)
        tem_map = pd.DataFrame({
            "Wafer ID": ["TEM-MAP", "TEM-MAP"],
            "FIELD X": [-1, 1],
            "FIELD Y": [0, 0],
            "CD_Bot": [201.0, 202.0],
            "SPA": [31.0, 32.0],
        })
        workspace.model.load(tem_map)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tem-map.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow(wafer_window_factory=FakeWaferWorkspace)
            try:
                reopened.load_workbook(path)
                restored = reopened.open_stage_workspace("preview").model.frame()
                pd.testing.assert_frame_equal(
                    restored.astype(str), tem_map.astype(str)
                )
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_pasting_fullmap_after_analysis_keeps_match_results_interactive(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()

        self.window.set_preview_frame(pd.DataFrame({
            "Wafer ID": ["P1", "P1"],
            "CD_Bot": [4.0, 5.0],
            "SPA": [5.0, 6.0],
        }), "Preview clipboard")

        self.assertIsNotNone(self.window.workbook)
        self.assertIsNotNone(self.window.result)
        self.assertIn("SPA", self.window.plot_groups)
        self.assertTrue(
            self.window.plot_groups["SPA"]["plots"]["trend"].listDataItems()
        )

    def test_replacing_reference_keeps_raw_data_and_refreshes_mappings(self):
        self.window.set_reference_frame(self.reference(), "First Reference")
        self.window.set_raw_frame(self.raw(), "First Raw")
        configure_match_fixture(self.window)
        self.assertTrue(self.window.analyze_button.isEnabled())

        replacement = self.reference().assign(**{"CD_Bot Reference": [13.0, 23.0, 33.0]})
        self.window.set_reference_frame(replacement, "Replacement Reference")

        pd.testing.assert_frame_equal(self.window.raw_frame, self.raw())
        self.assertTrue(self.window.raw_model.cells)
        self.assertTrue(self.window.analyze_button.isEnabled())

    def test_switching_preview_and_final_keeps_results_and_layout(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window._run_analysis_clicked()
        self.window.resize(1600, 900)
        self.window.show()
        APP.processEvents()
        self.window.setup_splitter.setSizes([480, 260, 900])
        APP.processEvents()
        sizes = tuple(self.window.setup_splitter.sizes()[:2])
        self.assertTrue(self.window.export_button.isEnabled())

        self.window.result_mode.setCurrentText("Final")
        APP.processEvents()

        self.assertIsNotNone(self.window.result)
        # The last valid Preview stays visible until independent Final data arrives.
        self.assertEqual(self.window.result.result_mode, "preview")
        self.assertTrue(self.window.export_button.isEnabled())
        self.assertEqual(self.window.summary_model.rowCount(), 2)
        self.assertEqual(tuple(self.window.setup_splitter.sizes()[:2]), sizes)
        self.assertFalse(self.window.reference_card.isHidden())
        self.assertFalse(self.window.raw_card.isHidden())
        self.assertFalse(self.window.raw_view.model().cells)
        self.assertFalse(self.window.mapping_card.isHidden())

        final_raw = self.raw().assign(CD_Bot=[11.0, 19.0, 31.0])
        self.window.set_raw_frame(final_raw, "Final clipboard")
        APP.processEvents()
        self.assertEqual(self.window.result.result_mode, "final")
        self.assertEqual(
            self.window.result.series("CD_Bot")["Raw"].tolist(),
            [11.0, 19.0, 31.0],
        )

        self.window.result_mode.setCurrentText("Preview")
        APP.processEvents()

        self.assertIsNotNone(self.window.result)
        self.assertEqual(self.window.result.result_mode, "preview")
        self.assertFalse(self.window.raw_card.isHidden())
        self.assertEqual(
            self.window.raw_model.frame()["CD_Bot"].astype(float).tolist(),
            [1.0, 2.0, 3.0],
        )

        self.window.result_mode.setCurrentText("Final")
        APP.processEvents()
        self.assertEqual(
            self.window.final_raw_model.frame()["CD_Bot"].astype(float).tolist(),
            [11.0, 19.0, 31.0],
        )

    def test_results_panel_omits_the_mode_parameter_status_line(self):
        self.assertTrue(self.window.result_status.isHidden())

    def test_wkb_restores_independent_preview_and_final_raw_data(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Preview clipboard")
        configure_match_fixture(self.window)
        self.window.result_mode.setCurrentText("Final")
        final_raw = self.raw().assign(CD_Bot=[11.0, 19.0, 31.0])
        self.window.set_raw_frame(final_raw, "Final clipboard")
        self.window.run_analysis()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "independent-modes.mwkb"
            self.window.save_workbook(path)
            reopened = MatchingWindow()
            try:
                reopened.load_workbook(path)
                self.assertEqual(reopened.result_mode.currentText(), "Final")
                self.assertEqual(
                    reopened.raw_view.model().frame()["CD_Bot"].astype(float).tolist(),
                    [11.0, 19.0, 31.0],
                )
                reopened.result_mode.setCurrentText("Preview")
                APP.processEvents()
                self.assertEqual(
                    reopened.raw_view.model().frame()["CD_Bot"].astype(float).tolist(),
                    [1.0, 2.0, 3.0],
                )
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_nova_and_tem_show_single_wafer_slope_and_r_squared(self):
        reference = pd.DataFrame({
            "Wafer ID": ["W1"] * 3 + ["W2"] * 3,
            "CD Reference": [3.0, 5.0, 7.0, 1.0, 4.0, 7.0],
        })
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3 + ["W2"] * 3,
            "CD": [1.0, 2.0, 3.0, 1.0, 2.0, 3.0],
        })
        self.window.set_reference_frame(reference, "Clipboard")
        self.window.set_raw_frame(raw, "Clipboard")
        configure_match_fixture(self.window)
        self.window.match_type.setCurrentText("NOVA")
        self.window.run_analysis()

        self.assertIsInstance(self.window.results_tabs, QTabWidget)
        self.assertEqual(self.window.results_tabs.count(), 3)
        self.assertEqual(self.window.results_tabs.tabText(0), "All parameter plots")
        self.assertEqual(self.window.results_tabs.tabText(1), "Single-Wafer metrics")
        self.assertEqual(self.window.results_tabs.tabText(2), "Wafer Mean / Sigma")
        group = self.window.plot_groups["CD"]
        self.assertFalse(group["wafer_card"].isHidden())
        self.assertEqual(group["wafer_model"].rowCount(), 2)

        self.window.match_type.setCurrentText("TEM")
        self.window.run_analysis()
        self.assertGreaterEqual(
            self.window.results_tabs.indexOf(self.window.wafer_groups_widget), 0
        )
        tem_group = self.window.plot_groups["CD"]
        self.assertFalse(tem_group["wafer_card"].isHidden())
        self.assertEqual(tem_group["wafer_model"].rowCount(), 2)

    def test_exports_native_excel_and_excel_with_embedded_matplotlib_after_analysis(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.set_preview_frame(self.raw().assign(**{
            "Wafer ID": ["P1", "P2", "P3"],
        }), "Preview clipboard")
        final = pd.DataFrame({
            "Wafer ID": ["F1", "F2", "F3"],
            "CD_Bot": [12.0, 22.0, 32.0],
            "SPA": [5.0, 7.0, 9.0],
        })
        self.window.set_final_frame(final, "Final clipboard")
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()
        preview_window = self.window.open_stage_workspace("preview")
        final_window = self.window.open_stage_workspace("final")
        expected_preview = preview_window.model.document_frame()
        expected_final = final_window.model.document_frame()
        with tempfile.TemporaryDirectory() as folder:
            excel_path = Path(folder) / "result.xlsx"
            image_folder = Path(folder) / "images"
            self.window.export_excel(excel_path)
            image_workbook = self.window.save_plot_images(image_folder)

            with pd.ExcelFile(excel_path, engine="openpyxl") as book:
                self.assertEqual(book.sheet_names, [
                    "Match Original (WO Card)", "Match Wafer (WO Card)",
                    "RSQ (WO Card)", "Wafer Mean Sigma (WO Card)", "FullMap (WO Card)", "FullMap (W Card)",
                    "Wafer Map   Radius 1 F (W Card)",
                ])
            from openpyxl import load_workbook
            exported = load_workbook(excel_path)
            preview = exported["Match Original (WO Card)"]
            # FM starts with the editable formula report, not literal Raw Data.
            # openpyxl/pandas cannot calculate its formula caches. Verify both
            # the untouched source table and every prepared parameter link.
            fullmaps = []
            for title in ("FullMap (WO Card)", "FullMap (W Card)"):
                sheet = exported[title]
                self.assertEqual(sheet["A1"].value, "Wafer")
                source_column = next(cell.column for cell in sheet[1] if cell.value == "Wafer ID")
                values = [[sheet.cell(row, source_column + offset).value
                           for offset in range(len(final.columns))] for row in range(2, 5)]
                fullmaps.append(pd.DataFrame(values, columns=final.columns))
                for offset, parameter in enumerate(("CD_Bot", "SPA"), 2):
                    source_offset = list(final.columns).index(parameter)
                    for row in range(2, 5):
                        source = sheet.cell(row, source_column + source_offset).coordinate
                        self.assertEqual(sheet.cell(row, offset + 1).value,
                                         f'=IFERROR(IF({source}="",NA(),{source}*1),NA())')
            preview_fullmap, final_fullmap = fullmaps
            exported_values = [cell.value for row in preview for cell in row]
            self.assertIn("CD_Bot", exported_values)
            self.assertIn("SPA", exported_values)
            self.assertIn("PMISH+Card", exported_values)
            self.assertIn("Bias", exported_values)
            pd.testing.assert_frame_equal(preview_fullmap, expected_preview[list(final.columns)], check_dtype=False)
            final_source = expected_final.loc[:, final.columns].copy()
            for parameter in ("CD_Bot", "SPA"):
                final_source[parameter] = pd.to_numeric(final_source[parameter])
            pd.testing.assert_frame_equal(final_fullmap, final_source, check_dtype=False)
            exported.close()
            self.assertTrue(image_workbook.is_file())
            self.assertEqual(list(image_folder.glob("*.png")), [])
            from openpyxl import load_workbook
            self.assertTrue(load_workbook(image_workbook)["Match Original (WO Card)"]._images)

    def test_match_image_export_uses_matplotlib_instead_of_widget_capture(self):
        self.window.set_reference_frame(self.reference(), "Clipboard")
        self.window.set_raw_frame(self.raw(), "Clipboard")
        configure_match_fixture(self.window)
        self.window.run_analysis()
        self.window.show()
        APP.processEvents()
        match_plot = self.window.plot_groups["CD_Bot"]["plots"]["match"]

        with tempfile.TemporaryDirectory() as folder:
            path = self.window.save_plot_images(folder)
            from openpyxl import load_workbook
            picture = load_workbook(path)["Match Original (WO Card)"]._images[0]
            match_image = QImage.fromData(picture._data())

        self.assertFalse(match_image.isNull())
        self.assertGreater(match_image.width(), match_plot.width())
        self.assertIn("Matplotlib", match_image.text("Software"))
        self.assertIn("CD_Bot", match_image.text("Title"))

    def test_default_registry_exposes_a_multi_instance_matching_tool(self):
        registry = create_default_registry()
        spec = registry.get("card_matching")
        first = registry.create("card_matching")
        second = registry.create("card_matching")
        try:
            self.assertEqual(spec.title, "Match Workbook")
            self.assertIsInstance(first, MatchingWindow)
            self.assertIsNot(first, second)
        finally:
            first.close()
            second.close()
            first.deleteLater()
            second.deleteLater()
            APP.processEvents()


if __name__ == "__main__":
    unittest.main()
