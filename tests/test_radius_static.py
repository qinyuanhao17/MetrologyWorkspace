"""Static pyqtgraph radius presentation and unchanged numerical/export semantics."""
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from metrology_app.radius_page import RadiusPage

APP = QApplication.instance() or QApplication([])


class StaticRadiusTests(unittest.TestCase):
    def page(self):
        page = RadiusPage()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        self.addCleanup(page.stop)
        frame = pd.DataFrame({"Wafer ID": ["W1"]*5, "X(mm)": ["-3", "0", "4", "bad", "1"],
                              "Y(mm)": ["4", "5", "3", "1", "2"],
                              "P": ["10.000", "12.000", "15.000", "7", "bad"]})
        page.set_input(frame, {"wafers": ["W1"], "metrics": ["P"], "wafer_column": "Wafer ID"})
        return page, frame

    def test_draw_is_pyqtgraph_without_an_eager_matplotlib_export(self):
        page, frame = self.page()
        original = frame.copy(deep=True)
        with patch("matplotlib.figure.Figure.subplots", side_effect=AssertionError("Eager Matplotlib")):
            page.draw_plot()
            self.assertTrue(page.ready, page.status.text())
            self.assertIsNone(page._canvas)
            panel = page.radius_grid.panels[0]
            self.assertTrue(panel.scatter.opts["antialias"])
            np.testing.assert_array_equal(panel.source["radius"], [-5, 0, 5])
            np.testing.assert_array_equal(panel.source["value"], [10, 12, 15])
        pd.testing.assert_frame_equal(frame, original)

    def test_window_resize_changes_only_display_not_scientific_coordinates(self):
        page, _frame = self.page()
        page.draw_plot()
        page.show()
        APP.processEvents()
        before = page.radius_grid.panels[0].source["radius"].copy()
        page.resize(page.width()+180, page.height()+90)
        APP.processEvents()
        transform = page.scroll.transform()
        event = QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, 120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                            Qt.ScrollPhase.ScrollUpdate, False)
        APP.sendEvent(page.scroll.viewport(), event)
        self.assertGreater(page.scroll.transform().m11(), transform.m11())
        np.testing.assert_array_equal(before, page.radius_grid.panels[0].source["radius"])

    def test_wafer_columns_reflow_without_recomputing_or_resetting_axes(self):
        page, frame = self.page()
        wafers = [f"W{i}" for i in range(5)]
        frame = pd.concat([frame.assign(**{"Wafer ID": w}, Q=2, R=3) for w in wafers],
                          ignore_index=True)
        page.set_input(frame, {"wafers": wafers, "metrics": ["P", "Q", "R"], "wafer_column": "Wafer ID"})
        page.page_size.setValue(4)
        page.selector.selectAll()
        page.draw_plot()
        self.assertEqual(page.wafers_per_column.value(), 1)
        self.assertEqual(page._shape, (4, 3))
        panels = list(page.radius_grid.panels)
        panels[0].manual_limits["X"] = (-7., 7.)
        with patch("metrology_app.radius_page.signed_radius", side_effect=AssertionError("Recomputed")):
            page.wafers_per_column.setValue(2)
            self.assertEqual(page._shape, (2, 6))
            self.assertEqual(page.radius_grid.panels, panels)
            self.assertEqual(panels[0].box.top(), panels[5].box.top())
            self.assertGreater(panels[6].box.top(), panels[5].box.top())
            self.assertEqual(page.radius_grid.boundingRect().width(), 6 * 460)
            page.wafers_per_column.setValue(3)
            self.assertEqual(page._shape, (2, 9))
            self.assertEqual(page.figure.axes[0].get_xlim(), (-7., 7.))
            self.assertTrue(all(not ax.axison for ax in page.figure.axes[12:]))
        page.page_next.click()
        self.assertEqual(page._shape, (1, 3))
        self.assertEqual(page.plot_sources[0]["wafer"], "W4")
        page.wafers_per_column.setValue(1)
        self.assertEqual(page.page_index, 1)
        page.page_back.click()
        self.assertEqual(page._shape, (4, 3))

    def test_draw_all_paginates_more_than_120_selected_radius_plots(self):
        page, _frame = self.page()
        wafers = ["W1", "W2", "W3"]
        metrics = [f"CD{index}" for index in range(61)]
        frame = pd.DataFrame({"Wafer ID": wafers, "X(mm)": [3, 2, 1], "Y(mm)": [4, 5, 6],
                              **{metric: [1, 2, 3] for metric in metrics}})
        page.page_size.setValue(12)
        page.set_input(frame, {"wafers": wafers, "metrics": metrics, "wafer_column": "Wafer ID"})
        page.selector.selectAll()
        page.draw_plot()
        for index, wafer in enumerate(wafers):
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(page.page_label.text(), f"Page {index + 1} / 3")
            self.assertEqual([(source["wafer"], source["metric"]) for source in page.plot_sources],
                             [(wafer, metric) for metric in metrics])
            if index + 1 < len(wafers):
                page.page_next.click()
        self.assertFalse(page.page_next.isEnabled())
        self.assertEqual(len(page.drawn_cells), len(wafers) * len(metrics))

    def test_scatter_data_limits_and_geometry_match_matplotlib_export(self):
        page, _frame = self.page()
        page.draw_plot()
        figure = page.figure
        figure.canvas.draw()
        panel = page.radius_grid.panels[0]
        axes = figure.axes[0]
        np.testing.assert_array_equal(axes.collections[0].get_offsets(),
                                     np.column_stack([panel.source["radius"], panel.source["value"]]))
        np.testing.assert_allclose(panel.y_limits, axes.get_ylim())
        scale = figure.dpi/100
        bounds = axes.bbox
        np.testing.assert_allclose(panel.box.getRect(), [bounds.x0/scale, page.base_size[1]-bounds.y1/scale,
                                                        bounds.width/scale, bounds.height/scale])

    def test_tick_double_click_changes_chart_and_export_bounds(self):
        page, _frame = self.page()
        page.draw_plot()
        page.resize(900, 650)
        page.show()
        APP.processEvents()
        panel = page.radius_grid.panels[0]
        with patch("metrology_app.radius_page.edit_axis_range", return_value=(-4.0, 2.0)) as dialog:
            point = QPointF(panel.box.center().x(), panel.box.bottom() + 12)
            QTest.mouseDClick(page.scroll.viewport(), Qt.MouseButton.LeftButton,
                             pos=page.scroll.mapFromScene(panel.mapToScene(point)))
        dialog.assert_called_once()
        self.assertEqual(panel.axis_limits("X"), (-4.0, 2.0))
        self.assertEqual(page.figure.axes[0].get_xlim(), (-4.0, 2.0))
        np.testing.assert_array_equal(panel.source["radius"], [-5, 0, 5])
