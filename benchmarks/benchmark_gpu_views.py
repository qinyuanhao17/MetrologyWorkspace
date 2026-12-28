"""Compare native Qt viewport repaint cost and outputs with GPU off and on.

Run with python -m benchmarks.benchmark_gpu_views --output .cache/gpu.json
on a desktop Qt platform. Hidden windows use real viewports. Timings cover
paint dispatch through Qt and exclude framebuffer readback and file writing.
"""
import argparse
import gc
import hashlib
from io import BytesIO
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np
import pandas as pd
from PyQt6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QGraphicsView

from benchmarks.benchmark_correlation_restore import memory_info


def build(name):
    if name == 'spectra':
        from metrology_app.sme_spectra import M_COLS
        from metrology_app.spectra_plots import CurveGroup, CurveSegment, MuellerPanel
        matrix = MuellerPanel()
        matrix.apply_theme(matrix.palette())
        x = np.linspace(200, 900, 3001)
        groups = {}
        for i, metric in enumerate(M_COLS):
            groups[metric] = []
            for j in range(24):
                y = np.sin(x / (40 + i) + j / 18) + j * .025
                y[500:530] = np.nan
                key = str(j)
                groups[metric].append(CurveGroup(key, QColor.fromHsv(j * 15, 200, 180),
                                                  (CurveSegment(key, x, y),)))
        return matrix, lambda: matrix.set_curves(groups, set())
    if name == 'radius':
        from metrology_app.radius_page import RadiusPage
        from tests.test_wafer_static import map_fixture
        page = RadiusPage()
        page.set_input(*map_fixture(3, 4))
        page.selector.selectAll()
        return page, page.draw_plot
    if name == 'die':
        from dataclasses import replace
        from metrology_app.spectra_map import WaferPointPlot
        from tests.test_spectra_viewer import make_spectrum
        page = WaferPointPlot("W1")
        spectra = [replace(make_spectrum(i), x_mm=float(i % 11 - 5), y_mm=float(i // 11 - 5))
                   for i in range(121)]
        return page, lambda: page.set_data(spectra, {spectra[0].key})
    if name == 'statistics':
        from tests.test_match_wafer_statistics import MatchWaferStatisticsTests
        from metrology_app.match_wafer_statistics_page import MatchWaferStatisticsPage
        fixture = MatchWaferStatisticsTests()
        fixture.setUp()
        try:
            fixture.load(second=False)
            fixture.window.run_analysis()
            page = MatchWaferStatisticsPage()
            page.set_result(fixture.window.result)
        finally:
            fixture.tearDown()
        return page, page.render
    if name == 'maps':
        from metrology_app.array_plot import ArrayOptions, prepare_array
        from metrology_app.plot_page import PlotPage
        from tests.test_wafer_static import map_fixture
        page = PlotPage()
        result = prepare_array(*map_fixture(3, 4), ArrayOptions('X mm', 'Y mm', shared_scale=True))
        return page, lambda: page.render_result(result)
    if name == 'preview':
        from metrology_app.export_preview import PreviewChart
        from metrology_app.export_sheet_dialog import SheetPreview
        sheet = SheetPreview()
        x = np.arange(200)
        data = {'title': 'OCD depth', 'width_cm': 14, 'x': 'Die Seq', 'y': 'nm',
                'series': [{'name': 'Raw', 'data': pd.DataFrame({'X': x, 'Y': np.sin(x / 12)})}]}
        charts = [PreviewChart(str(i), False, lambda _: data, row=i // 2, column=i % 2,
                               width_hint_cm=14, height_cm=8) for i in range(4)]
        return sheet, lambda: sheet.set_charts(charts, 14)
    names = [f'P{i}' for i in range(6)]
    rng = np.random.default_rng(4571)
    latent = rng.normal(size=3000)
    frame = pd.DataFrame({key: 10 + i + latent + rng.normal(0, .1 + i / 8, 3000)
                          for i, key in enumerate(names)})
    frame['Wafer ID'] = np.repeat([f'W{i}' for i in range(30)], 100)
    frame['Die Seq'] = np.tile(np.arange(100), 30)
    groups = {w: tuple(g.index) for w, g in frame.groupby('Wafer ID', sort=False)}
    selection = dict(wafer_column='Wafer ID', wafers=list(groups), groups=groups, metrics=names)
    if name == 'trend':
        from metrology_app.sequence_page import SequencePage
        page = SequencePage()
        page.overlay = {}
        page.source_overlay = {}
        page.set_input(frame, selection)
        page.selector.selectAll()
        return page, page.draw_plot
    from metrology_app.correlation_page import CorrelationPage, source_pairwise_linear_fits
    page = CorrelationPage()
    selection['sources'] = ({'name': 'Raw Data', 'rows': tuple(range(len(frame))), 'color': '#4472c4'},)
    page.set_input(frame, selection)
    page.input_refresh_timer.stop()
    page.all_fits = page.fits = source_pairwise_linear_fits(frame, names, selection['sources'], groups,
                                                       {(w, m) for w in groups for m in names})[0]
    page.drawn_metrics = names
    page.ready = page.has_drawn_once = True
    page.page_index = page.user_page = 0
    page.stack.setCurrentWidget(page.interactive_scroll)
    return page, page.render_fits


def settle(page):
    deadline = perf_counter() + 45
    QTest.qWait(100)
    while (getattr(page, 'background_render_pending', False)
           or any(panel.render_pending for panel in getattr(page, 'mij_plots', {}).values())
           or any(getattr(item, 'render_pending', False) for widget in getattr(page, 'plot_widgets', [])
                  for item in widget.listDataItems())
           or any(not panel.loaded for panel in getattr(page, 'panels', []))):
        if perf_counter() > deadline:
            raise RuntimeError(f'{page} did not finish painting')
        QTest.qWait(10)
    QTest.qWait(40)


class PaintCount(QObject):
    count = 0

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Paint:
            self.count += 1
        return False


def capture(views):
    for view in views:
        viewport = view.viewport()
        if isinstance(viewport, QOpenGLWidget):
            assert viewport.isValid()
        image = viewport.grab().toImage()
        assert not image.isNull()
        image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        pixels = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
        yield pixels.reshape(image.height(), image.width(), 4)[:, :, :3]


def export_digest(page):
    if hasattr(page, 'ensure_export_figure'):
        page.ensure_export_figure()
    elif hasattr(page, '_ensure_export'):
        page._ensure_export()
    else:
        return None
    output = BytesIO()
    page.figure.savefig(output, format='png', dpi=72)
    return hashlib.sha256(output.getvalue()).hexdigest()


def memory():
    return {k: round(v / 1048576, 1) for k, v in memory_info().items() if v is not None}


def measure(app, name, loops, frames):
    from metrology_app.plotting.gpu import refresh_viewports
    from metrology_app.settings import save_settings
    save_settings({'gpu_acceleration': False})
    page, draw = build(name)
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    page.resize(1400, 960)
    page.show()
    draw()
    settle(page)
    views = [page] if name == 'preview' else [v for v in page.findChildren(QGraphicsView)
                                               if v.isVisible() and not v.viewport().visibleRegion().isEmpty()]
    assert views, name
    if name == 'preview':
        assert all(p.view is not None for p in page.panels)
    baseline = None
    report = []
    for iteration in range(2 * loops + 1):
        enabled = bool(iteration % 2)
        save_settings({'gpu_acceleration': enabled})
        start = perf_counter()
        refresh_viewports(app.allWidgets())
        app.processEvents()
        switch = (perf_counter() - start) * 1000
        settle(page)
        gl_views = sum(isinstance(v.viewport(), QOpenGLWidget) for v in views)
        assert gl_views == (len(views) if enabled else 0), (name, gl_views, enabled)
        counter = PaintCount()
        for view in views:
            view.viewport().installEventFilter(counter)
        times = []
        for _ in range(frames + 2):
            start = perf_counter()
            for view in views:
                view.viewport().repaint()
            app.processEvents()
            times.append((perf_counter() - start) * 1000)
        for view in views:
            view.viewport().removeEventFilter(counter)
        assert counter.count >= frames * len(views), (counter.count, len(views))
        pixels = list(capture(views))
        if baseline is None:
            baseline = pixels
        errors = []
        for a, b in zip(pixels, baseline):
            assert max(abs(x - y) for x, y in zip(a.shape, b.shape)) <= 1
            h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
            errors.append(float(np.abs(a[:h, :w].astype(float) - b[:h, :w]).mean()))
        colour_pixels = sum(int((np.ptp(p, axis=2) > 55).sum()) for p in pixels)
        if iteration:
            # Different antialiasing is expected. Reject blank/mostly missing series.
            assert colour_pixels > report[0]['colour_pixels'] / 2, (name, colour_pixels)
        report.append(dict(gpu=enabled, views=len(views), gl_views=gl_views,
            colour_pixels=colour_pixels, paints=counter.count,
            switch_ms=round(switch, 2), repaint_ms=round(median(times[2:]), 2),
            max_mean_pixel_error=round(max(errors), 3), memory=memory(),
            export=export_digest(page) if iteration <= 1 else None))
        print(name, report[-1], flush=True)
        if iteration == 1:
            assert report[0]['export'] == report[1]['export'], name
    for panel in getattr(page, 'mij_plots', {}).values():
        panel.cancel_rendering()
    page.close()
    page.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return report


def main():
    if not __package__:
        raise SystemExit("Run with python -m benchmarks.benchmark_gpu_views")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    choices = ['spectra', 'maps', 'correlation', 'trend', 'preview', 'radius', 'die', 'statistics']
    parser.add_argument('--views', nargs='+', default=choices, choices=choices)
    parser.add_argument('--loops', type=int, default=2)
    parser.add_argument('--frames', type=int, default=8)
    args = parser.parse_args()
    if args.frames < 1 or args.loops < 1:
        parser.error('--frames and --loops must both be positive')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    from metrology_app.plotting.gpu import opengl_available
    if not opengl_available():
        parser.error('Requires a desktop platform with working OpenGL.')
    result = {}
    for name in args.views:
        result[name] = measure(app, name, args.loops, args.frames)
        gc.collect()
        app.processEvents()
        result[name + '_closed'] = memory()
        args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
