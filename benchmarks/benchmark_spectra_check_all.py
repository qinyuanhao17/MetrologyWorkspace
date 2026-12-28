"""Time Check All through the final screen cache, excluding file parsing."""
import argparse
from pathlib import Path
from statistics import median
from time import perf_counter


def main():
    if not __package__:
        raise SystemExit("Run with python -m benchmarks.benchmark_spectra_check_all")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="SME folder or Match Workbook containing a Spectra Viewer")
    parser.add_argument("--scope", default="spectra.preview", help="Saved viewer to read from a Match Workbook")
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--color-by", choices=("wafer", "sme"), default="wafer")
    parser.add_argument("--cycles", type=int, default=3, help="Repetitions after the first draw")
    parser.add_argument("--check-idle", action="store_true", help="Observe memory and wait for renderers to retire")
    parser.add_argument("--append-repeats", type=int, default=0,
                        help="Re-import the unchanged folder and check packed sample ownership")
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("--cycles must be positive")

    if args.append_repeats < 0:
        parser.error("--append-repeats cannot be negative")
    if args.source.is_file() and args.append_repeats:
        parser.error("--append-repeats requires a folder")

    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    from metrology_app.settings import save_settings
    from metrology_app.spectra_viewer import SpectraViewerWindow

    app = QApplication([])
    save_settings({"gpu_acceleration": args.gpu})
    viewer = SpectraViewerWindow()
    viewer.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    viewer.resize(1700, 1000)
    viewer.show()

    def settle():
        deadline = perf_counter() + 120
        app.processEvents()
        while viewer.plot_render_pending:
            if perf_counter() > deadline:
                raise TimeoutError("Rendering did not finish")
            QTest.qWait(2)
        app.processEvents()

    def resources():
        from multiprocessing import active_children
        from os import getpid
        from benchmarks.benchmark_gpu_views import memory
        from metrology_app.plotting import curve, gl_strokes
        packed = sum(len(record[2]) for record in viewer._workbook_samples.values())
        state = dict(pid=getpid(), children=len(active_children()), packed_mib=round(packed / 1048576, 1),
                     gl_worker=gl_strokes._renderer is not None,
                     cpu_pool=curve._RENDERER.executor is not None, **memory())
        print(state, flush=True)
        return state

    def load(replace):
        # Follow the UI path so embedded samples are packed by the loader,
        # not synchronously on the first automatic recovery during idle.
        if args.source.is_file():
            # Use the saved spectra only. A fresh viewer prevents saved check
            # states, colors or zoom levels from prewarming any screen caches.
            from metrology_app.workspace_store import load_workspace, WorkspaceSnapshot
            from metrology_app.workspace_frames import StoredFrame
            from metrology_app.spectra_workbook import decode_sources
            from metrology_app.sme_spectra import LoadResult
            book = load_workspace(args.source, expected_type="match_workbook", defer_spectra=True)
            frame = book.frames.get(f"{args.scope}.spectra")
            if frame is None:
                parser.error(f"No spectra saved for {args.scope}")
            rows = frame.load() if isinstance(frame, StoredFrame) else frame
            draft = WorkspaceSnapshot("spectra_viewer", {"spectra": rows}, {"ui": book.states[args.scope]["ui"]})
            sources, packed, missing, issues = decode_sources(draft)
            if missing or not sources:
                parser.error(f"Loaded {len(sources)} spectra, {len(missing)} unavailable")
            viewer.apply_load_result(LoadResult(tuple(sources), tuple(issues)), replace=True)
            viewer._workbook_samples = packed
            return
        viewer.start_loading(args.source, replace=replace)
        loader = viewer._loader
        if loader is None:
            raise RuntimeError("Folder import did not start")
        from PyQt6.QtTest import QSignalSpy
        completed = QSignalSpy(loader.completed)
        deadline = perf_counter() + 300
        while viewer._loader is not None:
            if perf_counter() > deadline:
                viewer.cancel_loading()
                viewer._loader.wait()
                raise TimeoutError("Import did not finish")
            QTest.qWait(10)
        if not completed or not completed[0][0].spectra or not viewer.catalog.spectra:
            parser.error(viewer.status.text() or "No readable spectra")

    try:
        load(True)
        if args.check_idle or args.append_repeats:
            resources()
        if args.append_repeats:
            versions = {(s.key, id(s)) for s in viewer.catalog.spectra}
            for _ in range(args.append_repeats):
                load(False)
                resources()
                if set(viewer._workbook_samples) != versions:
                    raise AssertionError("Expected one packed record per unchanged spectrum")
        viewer.set_color_mode(args.color_by)
        settle()
        times = []
        for cycle in range(args.cycles + 1):
            viewer.uncheck_all_spectra()
            settle()
            start = perf_counter()
            viewer.check_all_spectra()
            dispatched = perf_counter() - start
            settle()
            times.append(perf_counter() - start)
            panels = (*viewer.plot_panels.values(), *viewer.mueller_panel.mij_plots.values())
            caches = [item.screen_cache for panel in panels for item in panel._curve_items]
            gpu = sum(bool(getattr(cache, "_gpu_job", False)) for cache in caches)
            print(f"{cycle}: {times[-1]:.3f}s, dispatch {dispatched * 1000:.1f}ms, "
                  f"{len(viewer.checked_spectra())} spectra, "
                  f"{gpu}/{len(caches)} GPU caches")
            if not cycle:
                axes = [item._source_x for panel in panels for item in panel._curve_items]
                shared = {id(x): x.nbytes for x in axes}
                print(f"Joined wavelength arrays: {len(shared)} unique, {sum(shared.values()) / 1048576:.1f} MiB "
                      f"({sum(x.nbytes for x in axes) / 1048576:.1f} MiB if copied for every curve)")
                del axes
            if args.check_idle and cycle % 5 == 0:
                resources()
        print(f"Repeat median: {median(times[1:]):.3f}s")
        if args.check_idle:
            state = resources()
            if args.gpu and not state["gl_worker"]:
                raise RuntimeError("GPU renderer not exercised")
            if not args.gpu and not state["cpu_pool"]:
                raise RuntimeError("CPU pool not exercised")
            QTest.qWait(135_000)
            state = resources()
            if state["children"] or state["gl_worker"] or state["cpu_pool"]:
                raise RuntimeError("Idle renderer did not retire")
    finally:
        if args.gpu:
            from metrology_app.plotting import gl_strokes
            gl_strokes.release()
        viewer.hide()
        viewer.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    main()
