import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PyQt6.QtCore import QPointF, Qt, QTimer
from PyQt6.QtGui import QSurfaceFormat
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QGraphicsView, QWidget

from metrology_app.settings import DEFAULTS, load_settings, save_settings
from metrology_app.settings_dialog import SettingsDialog

APP = QApplication.instance() or QApplication([])


class TestViewport(QWidget):
    """Exercise real viewport replacement even on headless CI."""

    def __init__(self):
        super().__init__()
        self.surface = QSurfaceFormat()

    def format(self):
        return QSurfaceFormat(self.surface)

    def setFormat(self, surface):
        self.surface = surface

    def has_multisampling(self):
        return self.surface.samples() > 1

    def isValid(self):
        return True


class GpuRenderingTests(unittest.TestCase):
    def setUp(self):
        factory = patch("metrology_app.plotting.gpu._new_gl_viewport", side_effect=TestViewport)
        self.create = factory.start()
        self.addCleanup(factory.stop)

    def test_map_outline_antialiasing_survives_reenabling_gpu(self):
        from metrology_app.plotting.gpu import refresh_viewports
        from metrology_app.wafer_graphics import StaticMapView
        prefs = {"gpu_acceleration": True}
        with patch("metrology_app.plotting.gpu.get_settings", return_value=prefs), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True):
            view = StaticMapView()
            self.addCleanup(view.deleteLater)
            self.assertEqual(view.viewport().format().samples(), 8)
            for enabled in (False, True):
                prefs["gpu_acceleration"] = enabled
                refresh_viewports([view])
            self.assertEqual(view.viewport().format().samples(), 8)

    def test_map_falls_back_if_a_valid_driver_ignores_multisampling(self):
        from metrology_app.wafer_graphics import StaticMapView
        with patch("metrology_app.plotting.gpu.get_settings", return_value={"gpu_acceleration": True}), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True), \
                patch.object(TestViewport, "has_multisampling", return_value=False):
            view = StaticMapView()
            self.addCleanup(view.deleteLater)
            view.show()
            QTest.qWait(20)
            self.assertIs(type(view.viewport()), QWidget)

    def test_shell_save_updates_open_and_new_plots_cancel_does_nothing(self):
        from metrology_app.plotting.interactive import InteractivePlotWidget
        from metrology_app.shell import MainWindow

        shell = MainWindow()
        self.addCleanup(shell.deleteLater)
        self.addCleanup(shell.close)
        plots = [InteractivePlotWidget()]
        self.addCleanup(plots[0].deleteLater)

        def set_preference(checked, accept=True):
            def edit_dialog():
                dialog = APP.activeModalWidget()
                dialog.gpu_acceleration.setChecked(checked)
                if accept:
                    dialog.save()
                else:
                    dialog.reject()
            QTimer.singleShot(0, edit_dialog)
            shell.open_settings()

        with patch("metrology_app.plotting.gpu.opengl_available", return_value=True), \
                patch.object(QApplication, "allWidgets", return_value=plots):
            set_preference(True, accept=False)
            self.create.assert_not_called()
            set_preference(True)
            plots.append(InteractivePlotWidget())
            self.addCleanup(plots[-1].deleteLater)
            self.assertTrue(all(isinstance(p.viewport(), TestViewport) for p in plots))
            self.assertTrue(load_settings()["gpu_acceleration"])
            set_preference(False)
            self.assertTrue(all(type(p.viewport()) is QWidget for p in plots))
            self.assertFalse(load_settings()["gpu_acceleration"])

    def test_viewport_that_fails_on_first_show_falls_back_without_changing_preference(self):
        from metrology_app.plotting.gpu import configure_viewport
        from metrology_app.plotting.interactive import InteractivePlotWidget

        class InvalidViewport(QWidget):
            def isValid(self):
                return False

        plot = InteractivePlotWidget()
        self.addCleanup(plot.deleteLater)
        prefs = {"gpu_acceleration": True}
        self.create.side_effect = InvalidViewport
        with patch("metrology_app.plotting.gpu.get_settings", return_value=prefs), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True):
            configure_viewport(plot)
            APP.processEvents()
            self.assertIsInstance(plot.viewport(), InvalidViewport)
            plot.show()
            QTest.qWait(20)
            self.assertIs(type(plot.viewport()), QWidget)
            self.create.assert_called_once()
            self.assertTrue(prefs["gpu_acceleration"])

    def test_open_plots_keep_mouse_keyboard_and_axis_controls_on_each_switch(self):
        from metrology_app.plotting.gpu import refresh_viewports
        from metrology_app.plotting.interactive import InteractivePlotWidget
        from metrology_app.plotting.selection import BoxDrag
        from metrology_app.spectra_plots import SpectrumPlotPanel

        panel = SpectrumPlotPanel("N")
        plot = InteractivePlotWidget()
        plot.plot([0, 1, 2], [5, 7, 6])
        uncheck = Mock()
        panel.uncheckRequested.connect(uncheck)
        for widget in (plot, panel):
            self.addCleanup(widget.deleteLater)
            widget.resize(680, 360)
            widget.show()
        APP.processEvents()
        prefs = {"gpu_acceleration": True}
        drag = plot.findChild(BoxDrag)
        with patch("metrology_app.plotting.gpu.get_settings", return_value=prefs), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True), \
                patch("metrology_app.plotting.axis_range.edit_axis_range", return_value=(2., 10.)) as edit:
            for enabled in (True, False):
                prefs["gpu_acceleration"] = enabled
                refresh_viewports([plot, panel.plot])
                APP.processEvents()
                QTest.keyClick(panel.plot.viewport(), Qt.Key.Key_U)
                uncheck.assert_called_once()
                uncheck.reset_mock()
                box = plot.view_box.sceneBoundingRect()
                axis = plot.mapFromScene(QPointF(box.left() - 12, box.center().y()))
                QTest.mouseDClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=axis)
                edit.assert_called_once()
                edit.reset_mock()
                self.assertEqual(plot.view_box.viewRange()[1], [2., 10.])
                center = plot.mapFromScene(box.center())
                offset = plot.mapFromScene(box.center() + QPointF(80, 40))
                with patch.object(drag, "select") as select:
                    QTest.mousePress(plot.viewport(), Qt.MouseButton.LeftButton, pos=center)
                    QTest.mouseRelease(plot.viewport(), Qt.MouseButton.LeftButton, pos=offset)
                    select.assert_called_once()
                for method, point in ((QTest.mousePress, center), (QTest.mouseRelease, offset)):
                    method(plot.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier, point)
                low, high = plot.view_box.viewRange()[1]
                self.assertLess(high - low, 8.)

    def test_sheet_preview_uses_one_viewport_without_nested_opengl_widgets(self):
        import pandas as pd
        from metrology_app.export_preview import PreviewChart
        from metrology_app.export_sheet_dialog import SheetPreview
        from metrology_app.plotting.gpu import refresh_viewports

        data = {"x": "Die Seq", "y": "nm", "title": "Depth", "width_cm": 12,
                "series": [{"name": "Raw", "data": pd.DataFrame({"X": [1, 2], "Y": [8, 9]})}]}
        with patch("metrology_app.plotting.gpu.get_settings", return_value={"gpu_acceleration": True}), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True):
            sheet = SheetPreview()
            self.addCleanup(sheet.deleteLater)
            sheet.set_charts([PreviewChart("Depth", False, lambda _: data)], 12)
            panel = sheet.panels[0]
            panel.load()
            self.assertIsNotNone(panel.view, panel.placeholder.text())
            refresh_viewports([sheet, panel.view.plot])
            self.assertIsInstance(sheet.viewport(), TestViewport)
            self.assertIs(type(panel.view.plot.viewport()), QWidget)
            self.create.assert_called_once()
            self.assertEqual(panel.view.curves[0].getData()[1].tolist(), [8, 9])
            sheet.resize(800, 500)
            sheet.show()
            APP.processEvents()
            item = panel.view.plot.getPlotItem()
            self.assertLessEqual(item.legend.sceneBoundingRect().bottom(), item.vb.sceneBoundingRect().top())

    def test_scrolling_repaints_deferred_plot_and_copy_includes_offscreen_rows(self):
        from metrology_app.plotting.interactive import InteractivePlotWidget, PlotScrollArea
        from metrology_app.appearance import widget_to_qimage
        from PyQt6.QtWidgets import QVBoxLayout

        scroll = PlotScrollArea()
        self.addCleanup(scroll.deleteLater)
        scroll.resize(400, 240)
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.addSpacing(400)
        plot = InteractivePlotWidget(background="red")
        plot.setFixedSize(300, 180)
        layout.addWidget(plot)
        scroll.setWidget(host)
        scroll.show()
        APP.processEvents()
        self.assertTrue(scroll.defer_if_outside(plot))
        image, _ = widget_to_qimage(host, 1)
        self.assertGreater(image.pixelColor(plot.x() + 180, plot.y() + 90).red(), 200)
        self.assertLess(image.pixelColor(plot.x() + 180, plot.y() + 90).green(), 80)
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        APP.processEvents()
        self.assertFalse(scroll.defer_if_outside(plot))
        self.assertNotIn(plot, scroll.deferred_plots)

    def test_dense_spectra_share_stroke_renderer_and_follow_settings(self):
        from metrology_app.plotting.gpu import refresh_viewports
        from metrology_app.spectra_viewer import SpectraViewerWindow
        from dataclasses import replace
        from tests.test_spectra_viewer import make_spectrum, LoadResult
        import numpy as np

        prefs = {"gpu_acceleration": True}
        with patch("metrology_app.plotting.gpu.get_settings", return_value=prefs), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True):
            viewer = SpectraViewerWindow()
            viewer.document.force_close = True
            self.addCleanup(viewer.deleteLater)
            self.addCleanup(viewer.close)
            spectrum = make_spectrum(1)
            channel = spectrum.channels[0]
            x = np.arange(50001, dtype=float)
            data = np.tile(channel.numeric[0], (len(x), 1))
            data[:, 0] = x
            dense = replace(spectrum, channels=(replace(channel, numeric=data, wavelength=x),))
            viewer.apply_load_result(LoadResult((dense,), ()), replace=True)
            plots = [panel.plot for panel in viewer.mueller_panel.mij_plots.values()]
            for enabled in (True, False, True):
                prefs["gpu_acceleration"] = enabled
                refresh_viewports(plots)
                self.assertTrue(all(p._gpu_strokes == enabled for p in plots))
                self.assertFalse(any(isinstance(p.viewport(), TestViewport) for p in plots))
            viewer.apply_load_result(LoadResult((spectrum,), ()), replace=True)
            self.assertTrue(all(isinstance(p.viewport(), TestViewport) for p in plots))

    def test_multicolour_gpu_ranges_follow_clipped_spectrum_boundaries(self):
        from PyQt6.QtGui import QColor
        import numpy as np
        from metrology_app.spectra_plots import CurveGroup, CurveSegment, _MulticolorViewportCurve

        x = np.arange(100.)
        segments = tuple(CurveSegment(str(i), x, np.sin(x + i)) for i in range(3))
        groups = (CurveGroup("a", QColor("red"), segments[:2]),
                  CurveGroup("b", QColor("blue"), segments[2:]))
        curve = _MulticolorViewportCurve(groups, width=1.8)
        self.assertEqual([n for n, _ in curve.stroke_runs()], [202, 101])
        curve._clip_indices = ((5, 45), (0, 0), (10, 20))
        self.assertEqual(curve.stroke_runs(), tuple((len(xx), pen.color().getRgbF())
                                                    for xx, _, pen in curve._components()))

    def test_stroke_coverage_compensation_only_for_dense_overlaps(self):
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QTransform
        import numpy as np
        import pyqtgraph as pg
        from metrology_app.plotting import gl_strokes

        x = np.tile(np.r_[np.arange(100.), np.nan], 40)
        pen = pg.mkPen("b", width=1.8)
        def submit(y):
            return gl_strokes.submit(x, y, QRect(0, 0, 100, 100), QTransform(), pen)
        with patch.object(gl_strokes, "_renderer") as renderer:
            renderer.failed = False
            self.assertIsNone(submit(np.ones_like(x)))
            self.assertIsNone(submit(x * .1))
            submit(x)
            self.assertAlmostEqual(renderer.worker.submit.call_args.args[-2], 2.2)
            x = np.linspace(0., 100., 4096)
            submit(x)
            self.assertAlmostEqual(renderer.worker.submit.call_args.args[-2], 1.8)

    def test_spectra_worker_uses_full_bounds_only_before_zoom(self):
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QTransform
        import numpy as np
        import pyqtgraph as pg
        from metrology_app.plotting import gl_strokes
        from metrology_app.spectra_plots import CurveSegment, _ViewportCurve

        x = np.linspace(200., 900., 3000)
        y = np.sin(x)
        y[100:105] = np.nan
        pen = pg.mkPen("b", width=1.8)
        curve = _ViewportCurve([CurveSegment("a", x, y)] * 16, pen=pen)
        view = pg.PlotWidget()
        self.addCleanup(view.deleteLater)
        view.addItem(curve)
        view.setXRange(200, 900, padding=0)
        rect = QRect(0, 0, 320, 200)
        transform = QTransform(.4, 0., 0., -80., -80., 100.)
        with patch.object(gl_strokes, "_renderer") as renderer:
            renderer.failed = False
            gl_strokes.submit(curve.xData, curve.yData, rect, transform, pen)
            native = renderer.worker.submit.call_args.args
            gl_strokes.submit(curve.xData, curve.yData, rect, transform, pen,
                              geometry=curve.stroke_geometry())
            worker, *args = renderer.worker.submit.call_args.args
            self.assertFalse(args[0].flags.writeable)
            view.setXRange(250, 270, padding=0)
            self.assertIsNone(curve.stroke_geometry())
            curve.release_source()
            with patch.object(gl_strokes.np, "isfinite", wraps=np.isfinite) as scan:
                worker(*args)
                scan.assert_not_called()
            packed = renderer.render.call_args.args
            np.testing.assert_array_equal(packed[0], native[1])
            self.assertEqual(packed[1:], native[2:])

    def test_failed_gpu_stroke_retries_same_curve_on_cpu(self):
        from concurrent.futures import Future
        import numpy as np
        import pyqtgraph as pg
        from metrology_app.plotting.curve import cache_curve_image
        from metrology_app.plotting.interactive import InteractivePlotWidget

        plot = InteractivePlotWidget()
        self.addCleanup(plot.deleteLater)
        plot.show()
        plot._gpu_enabled = True
        curve = pg.PlotCurveItem(np.arange(2500, dtype=float), pen=pg.mkPen("b"),
                                 antialias=True, connect="finite")
        plot.addItem(curve)
        cache = cache_curve_image(curve)
        self.addCleanup(cache.dispose)
        failed = Future()
        failed.set_exception(RuntimeError("Driver refused multisampling"))
        with patch("metrology_app.plotting.gl_strokes.submit", return_value=failed) as gpu, \
                patch("metrology_app.plotting.curve._RENDERER.submit", return_value=Future()) as cpu:
            cache._request()
            cache._finish()
            gpu.assert_called_once()
            cpu.assert_called_once()
            self.assertFalse(cache._failed)
            self.assertIs(cache._future, cpu.return_value)

    def test_switched_spectra_keep_cache_repaints_and_range_notifications(self):
        from PyQt6.QtGui import QShowEvent
        import numpy as np
        import pyqtgraph as pg
        from metrology_app.plotting.curve import cache_curve_image
        from metrology_app.plotting.gpu import refresh_viewports
        from metrology_app.plotting.interactive import InteractivePlotWidget

        plot = InteractivePlotWidget()
        self.addCleanup(plot.deleteLater)
        curve = pg.PlotCurveItem(np.arange(2500, dtype=float), pen=pg.mkPen("b"))
        plot.addItem(curve)
        cache = cache_curve_image(curve)
        self.addCleanup(cache.dispose)
        connections = plot.view_box.receivers(plot.view_box.sigRangeChanged)
        prefs = {"gpu_acceleration": True}
        with patch("metrology_app.plotting.gpu.get_settings", return_value=prefs), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True):
            for enabled in (True, False, True, False):
                prefs["gpu_acceleration"] = enabled
                refresh_viewports([plot])
                with patch.object(cache, "_request_later") as request:
                    APP.sendEvent(plot.viewport(), QShowEvent())
                    request.assert_called()
                cache._request()
                self.assertEqual(plot.view_box.receivers(plot.view_box.sigRangeChanged), connections)

    def test_die_batch_refresh_preserves_highlight_and_selection(self):
        from metrology_app.spectra_map import WaferPointPlot
        from tests.test_spectra_viewer import make_spectrum
        die = WaferPointPlot("W1")
        self.addCleanup(die.deleteLater)
        spectra = [make_spectrum(i) for i in range(20)]
        selected = {spectra[0].key}
        die.set_data(spectra, selected)
        die.set_highlighted(selected)
        with patch.object(die.scatter, 'updateSpots', wraps=die.scatter.updateSpots) as updates:
            die.set_checked(set())
            self.assertLessEqual(updates.call_count, 1)
        self.assertEqual(die._selected_keys, selected)
        self.assertTrue(die.scatter.points()[0].data()['highlighted'])
        self.assertTrue(all(p.data()['state'] == 'Unchecked' for p in die.scatter.points()))

    def test_open_die_map_and_wafer_map_switch_both_ways_and_keep_drag_band(self):
        from metrology_app.plotting.gpu import refresh_viewports
        from metrology_app.plotting.selection import BoxDrag
        from metrology_app.spectra_map import WaferPointPlot
        from metrology_app.wafer_graphics import StaticMapView
        prefs = {"gpu_acceleration": False}
        with patch("metrology_app.plotting.gpu.get_settings", return_value=prefs), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True):
            die = WaferPointPlot("W1")
            self.addCleanup(die.deleteLater)
            maps = StaticMapView()
            self.addCleanup(maps.deleteLater)
            drag = maps.findChild(BoxDrag)
            for view in (die.plot, maps):
                tracking = view.viewport().hasMouseTracking()
                for enabled in (True, False):
                    prefs["gpu_acceleration"] = enabled
                    refresh_viewports([view])
                    self.assertIs(type(view.viewport()), TestViewport if enabled else QWidget)
                    self.assertEqual(view.viewport().hasMouseTracking(), tracking)
                    self.assertIs(drag.band.parent(), maps.viewport())

    def test_main_settings_opt_in_round_trip(self):
        dialog = SettingsDialog()
        self.addCleanup(dialog.deleteLater)
        dialog._update_from(DEFAULTS)
        self.assertEqual(dialog.cpu_processes.currentData(), "auto")
        dialog.cpu_processes.setCurrentIndex(dialog.cpu_processes.findData(3))
        self.assertFalse(dialog.gpu_acceleration.isChecked())
        dialog.gpu_acceleration.setChecked(True)
        saved = dialog._collect()
        self.assertIs(saved["gpu_acceleration"], True)
        self.addCleanup(load_settings)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.yaml"
            save_settings(saved, path)
            dialog._update_from(load_settings(path))
        self.assertEqual(dialog.cpu_processes.currentData(), 3)
        self.assertEqual(saved["cpu_render_processes"], 3)
        self.assertTrue(dialog.gpu_acceleration.isChecked())

    def test_off_skips_probe_and_on_enables_only_the_new_view(self):
        from metrology_app.plotting.gpu import configure_viewport
        first, second = QGraphicsView(), QGraphicsView()
        self.addCleanup(first.deleteLater)
        self.addCleanup(second.deleteLater)
        prefs = {"gpu_acceleration": False}
        with patch("metrology_app.plotting.gpu.get_settings", return_value=prefs), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True) as probe:
            configure_viewport(first)
            probe.assert_not_called()
            prefs["gpu_acceleration"] = True
            configure_viewport(second)
        self.assertIs(type(first.viewport()), QWidget)
        self.assertIsInstance(second.viewport(), TestViewport)
        self.assertEqual(second.viewportUpdateMode(), QGraphicsView.ViewportUpdateMode.FullViewportUpdate)

    def test_native_viewport_failure_restores_default_renderer(self):
        from metrology_app.plotting.gpu import configure_viewport
        view = QGraphicsView()
        self.addCleanup(view.deleteLater)
        original = view.viewport()
        self.create.side_effect = RuntimeError("OpenGL unavailable")
        with patch("metrology_app.plotting.gpu.get_settings", return_value={"gpu_acceleration": True}), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=True):
            configure_viewport(view)
        self.create.assert_called_once()
        self.assertIs(view.viewport(), original)

    def test_new_views_fall_back_when_opengl_is_unavailable(self):
        from metrology_app.plotting.interactive import InteractivePlotWidget
        from metrology_app.spectra_plots import SpectrumPlotPanel
        from metrology_app.wafer_graphics import StaticMapView
        with patch("metrology_app.plotting.gpu.get_settings", return_value={"gpu_acceleration": True}), \
                patch("metrology_app.plotting.gpu.opengl_available", return_value=False) as probe:
            spectrum = SpectrumPlotPanel("N")
            self.addCleanup(spectrum.deleteLater)
            charts = InteractivePlotWidget()
            self.addCleanup(charts.deleteLater)
            maps = StaticMapView()
            self.addCleanup(maps.deleteLater)
            for view in (spectrum.plot, charts, maps):
                self.assertIs(type(view.viewport()), QWidget)
            self.assertEqual(probe.call_count, 3)
