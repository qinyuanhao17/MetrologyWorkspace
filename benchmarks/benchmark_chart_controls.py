"""Measure parameter and palette switches with isolated preferences and synthetic data."""
from argparse import ArgumentParser
from statistics import median
from time import perf_counter

import numpy as np
import pandas as pd
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication


def show(page, width, height):
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    page.resize(width, height)
    page.show()


def settle(page):
    deadline = perf_counter() + 30
    QApplication.processEvents()
    while page.background_render_pending:
        if perf_counter() >= deadline:
            raise TimeoutError(page.status.text())
        QTest.qWait(3)
    QApplication.processEvents()


def measure(page, action):
    start = perf_counter()
    action()
    settle(page)
    return round(1000 * (perf_counter() - start), 1)


def parameters():
    from metrology_app.correlation_page import CorrelationPage
    from metrology_app.sequence_page import SequencePage

    k = np.arange(7731)
    names = [f"P{i}" for i in range(8)]
    frame = pd.DataFrame({"Wafer ID": [f"W{i // 100}" for i in k], "Die Seq": k % 100 + 1,
                          **{name: np.sin(k / 200) + .1 * np.cos(k / (40 + i))
                             for i, name in enumerate(names)}})
    groups = {w: tuple(g.index) for w, g in frame.groupby("Wafer ID", sort=False)}
    for cls in (CorrelationPage, SequencePage):
        page = cls()
        show(page, 1650, 945)
        page.set_input(frame, dict(wafer_column="Wafer ID", wafers=list(groups), groups=groups, metrics=names))
        page.selector.selectAll()
        page.draw_button.click()
        settle(page)
        QTest.qWait(400)
        samples = []
        for key in ["P0", "P1", None] * 4:
            samples.append(measure(page, page.parameter_filter.buttons[key].click))
            assert page.ready
            QTest.qWait(200)
        print(cls.__name__, "warm median ms", median(samples[3:]), "ALL", median(samples[5::3]), samples)
        page.close()
        page.deleteLater()
        QApplication.processEvents()


def palettes():
    from metrology_app.array_plot import ArrayOptions, prepare_array
    from metrology_app.plot_page import PlotPage
    from tests.test_wafer_static import map_fixture

    for n in (2, 10):
        page = PlotPage()
        show(page, 1100, 800)
        page.render_result(prepare_array(*map_fixture(n, 5), ArrayOptions("X mm", "Y mm")))
        settle(page)
        for control, values in [(page.color_map, ["viridis", "turbo"]), (page.opacity, [70, 100])]:
            samples = []
            for value in values * 3:
                index = control.findData(value)
                assert index >= 0
                samples.append(measure(page, lambda: control.setCurrentIndex(index)))
                assert not page.dirty
            print(n * 5, "maps", values, "median ms", median(samples), samples)
        page.stop()
        page.close()
        page.deleteLater()
        QApplication.processEvents()


if __name__ == "__main__":
    if not __package__:
        raise SystemExit("Run with python -m benchmarks.benchmark_chart_controls")
    from metrology_app.settings import save_settings
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--gpu", action="store_true")
    args = parser.parse_args()
    app = QApplication([])
    save_settings({"gpu_acceleration": args.gpu})
    try:
        parameters()
        palettes()
    finally:
        if args.gpu:
            from metrology_app.plotting import gl_strokes
            gl_strokes.release()
