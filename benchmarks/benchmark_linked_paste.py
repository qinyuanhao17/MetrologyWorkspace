"""Exercise repeated full-width clipboard edits with both linked windows open.

Run in a fresh process, for example
python -m benchmarks.benchmark_linked_paste --case blanks --rounds 14
The clipboard is offscreen. The first iteration is excluded from medians.
"""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import tempfile
from time import perf_counter

from run_tests import isolate_settings


def memory():
    from benchmarks.benchmark_correlation_restore import memory_info
    return {key + '_MiB': round(value / 2**20, 1) if value is not None else None
            for key, value in memory_info().items()}


def measure(args, directory):
    from PyQt6.QtCore import QCoreApplication, QEvent, Qt, QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    from benchmarks.benchmark_memory_storage import fixture, select_and_draw, settle
    from metrology_app.appearance import configure_fonts
    from metrology_app.matching_window import MatchingWindow

    app = QApplication([])
    if app.platformName() != 'offscreen':
        raise RuntimeError('This benchmark requires an isolated offscreen clipboard.')
    app.setStyle('Fusion')
    configure_fonts(app)
    path = fixture(args.rows, args.columns).save(Path(directory) / 'bench.mwkb')
    window = MatchingWindow()
    windows = [window]
    ticks = []
    timer = QTimer(interval=10)
    timer.timeout.connect(lambda: ticks.append(perf_counter()))
    try:
        window.load_workbook(path)
        window.resize(1450, 940)
        window.show()
        settle(app, windows, idle_ms=25)
        wafer = window.open_stage_workspace('preview')
        windows.append(wafer)
        print(json.dumps(select_and_draw(wafer)))
        wafer.tabs.setCurrentWidget(wafer.plot_page)
        correlation = window.open_correlation_workspace()
        windows.append(correlation)
        print(json.dumps(select_and_draw(correlation)))
        correlation.tabs.setCurrentWidget(correlation.correlation_page)
        for child in windows:
            child.document.timer.stop()
        window.activateWindow()
        settle(app, windows, idle_ms=25)
        raw = window.raw_model.document_frame().copy()
        print(json.dumps({'shape': raw.shape, 'case': args.case, **memory()}))
        keys = Qt.KeyboardModifier.ControlModifier
        if args.case == 'replace':
            keys |= Qt.KeyboardModifier.ShiftModifier
        if args.case == 'locks':
            window.raw_model.set_clipboard_locks(['Wafer ID', 'Die Seq'])
        timer.start()
        samples = []
        for i in range(args.rounds):
            for column in raw.columns[6:]:
                raw[column] = [f'{float(v) + .001:.12f}' if v else '' for v in raw[column]]
            if args.case in ('blanks', 'replace', 'toolbar'):
                raw.iat[0, -1] = '' if i % 2 == 0 else '12.0000'
            app.clipboard().setText(raw.to_csv(index=False, sep='\t', lineterminator='\n'))
            view = window.raw_view
            view.setCurrentIndex(view.model().index(0, 0))
            view.setFocus()
            app.processEvents()
            ticks[:] = [perf_counter()]
            if args.case == 'toolbar':
                window.paste_raw()
            else:
                QTest.keyClick(view, Qt.Key.Key_V, keys)
            sent = perf_counter()
            settle(app, windows, idle_ms=25)
            ticks.append(perf_counter())
            assert window._analysis_current
            assert window.raw_model.undo.count() == (0 if args.case == 'toolbar' else i + 1)
            for model in (window.raw_model, wafer.model, correlation.raw_model):
                frame = model.document_frame()
                assert frame['P0'].equals(raw['P0'])
                assert frame[raw.columns[-1]].equals(raw.iloc[:, -1])
            sample = {'dispatch_ms': (sent - ticks[0]) * 1000,
                      'settled_ms': (ticks[-1] - ticks[0]) * 1000,
                      'max_qt_gap_ms': max(b - a for a, b in zip(ticks, ticks[1:])) * 1000}
            samples.append(sample)
            print(json.dumps({'round': i + 1, **sample, **memory()}), flush=True)
        print(json.dumps({'medians': {key: median(row[key] for row in samples[1:])
                                      for key in samples[0]}}))
    finally:
        timer.stop()
        for child in reversed(windows):
            child.document.force_close = True
            child.close()
            child.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=('dense', 'blanks', 'locks', 'replace', 'toolbar'), default='blanks')
    parser.add_argument('--rows', type=int, default=3000)
    parser.add_argument('--columns', type=int, default=20)
    parser.add_argument('--rounds', type=int, default=14)
    args = parser.parse_args()
    if args.rows < 100 or args.columns < 8 or args.rounds < 2:
        parser.error('Use at least 100 rows, 8 columns and 2 rounds.')
    with tempfile.TemporaryDirectory() as directory:
        isolate_settings(directory)
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        measure(args, directory)


if __name__ == '__main__':
    main()
