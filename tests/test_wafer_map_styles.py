"""Independent interpolation, shared map styling, and collapsible settings."""
from time import monotonic
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from scipy.interpolate import griddata
from PyQt6.QtTest import QTest
from PyQt6.QtCore import QPointF
from PyQt6.QtWidgets import QApplication

from metrology_app.array_plot import ArrayOptions, draw_array, prepare_array
from metrology_app.map_style import MAP_STYLE_FIELDS
from metrology_app.plot import PlotOptions, interpolate_many, map_levels, map_statistics
from metrology_app.plot_page import PlotPage
from metrology_app.wafer_graphics import WaferMapGrid
from metrology_app.window import MainWindow

APP = QApplication.instance() or QApplication([])


def fixture():
    points = np.array([(x, y) for x in (-70., 0., 70.) for y in (-70., 0., 70.)])
    values = 10 + points[:, 0]*.01 + (points[:, 1]/80)**2
    frame = pd.DataFrame({"Wafer ID": ["W1"]*len(points), "X mm": points[:, 0],
                          "Y mm": points[:, 1], "CD": values, "THK": values*3})
    return frame, {"wafer_column": "Wafer ID", "wafers": ["W1"], "metrics": ["CD", "THK"]}


def wait_page(page):
    deadline = monotonic()+12
    while page.background_render_pending:
        if monotonic() > deadline:
            raise AssertionError(page.status.text())
        QTest.qWait(10)


class WaferMapStyleTests(unittest.TestCase):
    def page(self):
        page = PlotPage()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        return page

    def window(self):
        window = MainWindow()
        window.document.force_close = True
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def test_cubic_matches_scipy_and_leaves_hull_blank_with_shared_parameter_solve(self):
        frame, _ = fixture()
        points, values = frame[["X mm", "Y mm"]].to_numpy(), frame[["CD", "THK"]].to_numpy()
        original = values.copy()
        gx, gy, surfaces, outside = interpolate_many(points, values, (0, 0, 150),
                                                     fill_edge=True, resolution=45, method="cubic")
        expected = griddata(points, values, (gx, gy), method="cubic")
        for index, surface in enumerate(surfaces):
            np.testing.assert_allclose(surface.data, expected[..., index], equal_nan=True)
            self.assertTrue(np.ma.getmaskarray(surface)[22, 40])
        self.assertTrue(outside[22, 40])
        _, _, filled, _ = interpolate_many(points, values, (0, 0, 150), resolution=45)
        self.assertFalse(np.ma.getmaskarray(filled[0])[22, 40])
        np.testing.assert_array_equal(values, original)

    def test_bands_contour_geometry_and_palette_match_export(self):
        frame, selection = fixture()
        settings = ArrayOptions("X mm", "Y mm", diameter=300, interpolation="cubic", fill_style="bands",
                                contour=True, contour_levels=8, contour_width=1.3, contour_opacity=.8,
                                contour_color="palette", cmap="rainbow", palette_style="original",
                                point_color="palette", point_size=30, point_opacity=.7,
                                point_outline=True, point_linewidth=.5, point_edge="black",
                                statistics="extended", statistics_position="bottom", grid=True,
                                boundary_style="dashed", opacity=.6)
        result = prepare_array(frame, selection, settings)
        grid = WaferMapGrid()
        self.addCleanup(grid.deleteLater)
        grid.set_result(result, 10, {"pad": True, "lot": True})
        figure = Figure(figsize=(9.2, 4.5), dpi=100)
        FigureCanvasAgg(figure)
        artists = draw_array(figure, result)
        figure.canvas.draw()
        for panel, (plot, scene) in zip(grid.panels, artists):
            panel._prepare_bands()
            panel._prepare_contours()
            self.assertFalse(panel.image.isVisible())
            np.testing.assert_allclose(plot.image.levels, map_levels(scene["options"], panel.low, panel.high))
            self.assertEqual(len(panel.bands), len(plot.image.get_paths()))
            for (path, colour), exported, face in zip(panel.bands, plot.image.get_paths(), plot.image.get_facecolors()):
                np.testing.assert_allclose(colour[:3], face[:3])
                if len(exported.vertices):
                    np.testing.assert_allclose(path.boundingRect().getRect(),
                        [exported.vertices[:, 0].min(), exported.vertices[:, 1].min(),
                         np.ptp(exported.vertices[:, 0]), np.ptp(exported.vertices[:, 1])])
            np.testing.assert_allclose(plot.point_markers.get_sizes(), [30])
            self.assertEqual(plot.point_markers.get_alpha(), .7)
            np.testing.assert_allclose(plot.point_markers.norm(scene["layer"].value),
                                       panel.norm(scene["layer"].value))
            self.assertEqual(plot.circle.get_linestyle(), "--")
            self.assertEqual(plot.axes._wafer_title_details[1].get_text(), "")
            self.assertTrue(any("Range" in text.get_text() and "STD" in text.get_text()
                                for text in plot.axes.texts))
            self.assertGreater(plot.axes.bbox.y0, 60)
            self.assertEqual(len(panel.contours), len(plot.contours.get_paths()))

    def test_constant_values_and_manual_scale_work_with_bands(self):
        frame, selection = fixture()
        frame["CD"] = 1.
        selection["metrics"] = ["CD"]
        for limits in (None, (.9, 1.1)):
            result = prepare_array(frame, selection, ArrayOptions("X mm", "Y mm", fill_style="bands", limits=limits))
            figure = Figure()
            FigureCanvasAgg(figure)
            draw_array(figure, result)
            figure.canvas.draw()

    def test_lowest_band_includes_the_flat_minimum_created_by_rbf_clipping(self):
        frame, selection = fixture()
        selection["metrics"] = ["CD"]
        result = prepare_array(frame, selection, ArrayOptions("X mm", "Y mm", fill_style="bands"))
        grid = WaferMapGrid()
        self.addCleanup(grid.deleteLater)
        grid.set_result(result, 10, {})
        panel = grid.panels[0]
        panel._prepare_bands()
        self.assertTrue(panel.bands[0][0].contains(QPointF(-70., 0.)))
        figure = Figure()
        FigureCanvasAgg(figure)
        plot, _ = draw_array(figure, result)[0]
        self.assertTrue(plot.image.get_paths()[0].contains_point((-70., 0.)))

    def test_style_options_are_independent_and_do_not_reinterpolate(self):
        page = self.page()
        frame, selection = fixture()
        result = prepare_array(frame, selection, ArrayOptions("X mm", "Y mm"))
        page.render_result(result)
        wait_page(page)
        surfaces = [scene["surface"] for scene in page.result["scenes"]]
        with patch("metrology_app.plot_page.prepare_array", side_effect=AssertionError("Style interpolated data")):
            page.fill_style.setCurrentText("Contour bands")
            page.point_color.setCurrentText("Match palette")
            page.statistics.setCurrentText("Min / Max / Range / STD")
            page.statistics_position.setCurrentText("Below map")
            page.contour_levels.setValue(8)
            page.palette_style.setCurrentText("Original colors")
            page.apply_plot_style()
            wait_page(page)
        self.assertEqual(page.color_range.range(), (0., 1.))
        self.assertEqual(page.result["settings"].interpolation, "rbf")
        self.assertEqual(page.result["settings"].fill_style, "bands")
        for scene, surface in zip(page.result["scenes"], surfaces):
            self.assertIs(scene["surface"], surface)
        self.assertEqual(result["settings"].fill_style, "smooth")
        page.fill_style.setCurrentText("Continuous")
        page.apply_plot_style()
        wait_page(page)
        self.assertTrue(page.map_grid.panels[0].image.isVisible())

    def test_settings_collapse_reclaims_space_and_algorithm_controls_edge_fill(self):
        page = self.page()
        page.resize(1000, 720)
        page.show()
        APP.processEvents()
        self.assertFalse(page.map_settings.tabs.isVisible())
        height = page.stack.height()
        page.map_settings_expanded.click()
        APP.processEvents()
        self.assertTrue(page.map_settings.tabs.isVisible())
        self.assertLess(page.stack.height(), height-150)
        page.interpolation.setCurrentText("Cubic")
        self.assertFalse(page.fill_edge.isEnabled())
        page.interpolation.setCurrentText("RBF")
        self.assertTrue(page.fill_edge.isEnabled())
        page.map_settings_expanded.click()
        APP.processEvents()
        self.assertEqual(page.stack.height(), height)

    def test_new_controls_and_expansion_survive_workspace_restore(self):
        window = self.window()
        frame, _ = fixture()
        window.set_table(frame, "map")
        page = window.plot_page
        page.interpolation.setCurrentText("Cubic")
        page.fill_style.setCurrentText("Contour bands")
        page.contour_levels.setValue(12)
        page.point_color.setCurrentText("Match palette")
        page.point_size.setValue(30)
        page.statistics.setCurrentText("Min / Max / Range / STD")
        page.statistics_position.setCurrentText("Below map")
        page.map_settings_expanded.setChecked(True)
        snapshot = window.workspace_snapshot()
        restored = self.window()
        restored.restore_workspace(snapshot)
        other = restored.plot_page
        self.assertEqual(other._map_style_values(), page._map_style_values())
        self.assertTrue(other.map_settings_expanded.isChecked())
        self.assertFalse(other.map_settings.tabs.isHidden())
        self.assertFalse(other.fill_edge.isEnabled())
        pd.testing.assert_frame_equal(restored.model.document_frame(), window.model.document_frame())
        # Old workbooks have no new controls and must recover the original look.
        for name in (*MAP_STYLE_FIELDS, "map_settings_expanded"):
            snapshot.states["ui"]["pages"]["plot_page"]["controls"].pop(name, None)
        restored.restore_workspace(snapshot)
        self.assertEqual(other.interpolation.currentData(), "rbf")
        self.assertEqual(other.fill_style.currentData(), "smooth")
        self.assertTrue(other.fill_edge.isEnabled())

    def test_algorithm_switch_recomputes_drawn_maps_without_changing_style(self):
        page = self.page()
        frame, selection = fixture()
        page.set_input(frame, selection)
        page.selector.selectAll()
        page.draw_maps()
        wait_page(page)
        first = page.result
        page.fill_style.setCurrentText("Contour bands")
        page.apply_plot_style()
        wait_page(page)
        page.interpolation.setCurrentText("Cubic")
        wait_page(page)
        self.assertIsNot(page.result["scenes"][0]["surface"], first["scenes"][0]["surface"])
        self.assertEqual(page.result["settings"].interpolation, "cubic")
        self.assertEqual(page.result["settings"].fill_style, "bands")
        self.assertFalse(page.result["settings"].fill_edge)
        self.assertTrue(page.result["scenes"][0]["surface"][3].mask.any())

    def test_extended_statistics_use_original_measured_values_and_population_std(self):
        self.assertEqual(map_statistics(np.array([1., 3.]), "extended"),
                         "Min 1   Max 3   Range 2   STD 1")
        for field in MAP_STYLE_FIELDS:
            self.assertEqual(getattr(PlotOptions(), field), getattr(ArrayOptions("X", "Y"), field))
