"""Responsive export menus; only detached Python data crosses to the worker."""
from pathlib import Path
from threading import Event

from PyQt6.QtCore import QCoreApplication, QEventLoop, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import QLabel, QMessageBox, QProgressDialog

from .export_sheet_dialog import choose_export_sheets


def default_export_path(window, fallback):
    owner = getattr(window, '_managed_owner', None) or window
    path = owner.document.path
    return str(Path(path).with_suffix('.xlsx')) if path else fallback


def _write_export(path, snapshot, matching, native, cancelled, progress):
    from .analysis_export import append_report
    from .excel_export import save_atomic, style_workbook, write_workbook
    if matching:
        write_workbook(path, native=native, cancelled=cancelled, progress=progress, **snapshot)
    else:
        from openpyxl import Workbook
        from .export_rendering import rendering_session
        book = Workbook()
        book._export_cancelled, book._export_progress = cancelled, progress
        with rendering_session(book, native=native):
            book.remove(book.active)
            append_report(book, set(), snapshot, native=native, trend_width_cm=snapshot.get('trend_width_cm'))
            from .export_sheets import select_export_sheets
            select_export_sheets(book, snapshot.get('selected_sheets'))
            style_workbook(book, excel_auto_axes=native and snapshot.get('excel_auto_axes', False))
            save_atomic(book, path, cancelled=cancelled)


def _export_process(path, snapshot, matching, native, cancelled, messages, settings):
    """Only owned data and an IPC endpoint enter this non-GUI process."""
    import gc
    collecting = gc.isenabled()
    # This one-shot process owns the report until it exits. Repeatedly scanning
    # millions of still-live cells costs seconds but collects almost nothing.
    # Keep the GUI, small in-process exports and Agg workers on their normal GC
    # policies; reference-counted cleanup and all cancellation checks still run.
    gc.disable()
    try:
        import tempfile
        tempfile.tempdir = str(Path(path).parent)
        import matplotlib
        matplotlib.rcParams.update(settings)
        _write_export(path, snapshot, matching, native, cancelled.is_set,
                      lambda value: messages.send(('status', value)))
        messages.send(('success', str(path)))
    except InterruptedError:
        messages.send(('failed', 'Export cancelled'))
    except Exception as error:
        messages.send(('failed', str(error)))
    finally:
        try:
            messages.close()
        finally:
            if collecting:
                gc.enable()


class ExportJob(QThread):
    exported = pyqtSignal(str)
    failed = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self, path, snapshot, *, matching, native, parent):
        super().__init__(parent)
        self.path, self.snapshot = Path(path).with_suffix(".xlsx"), snapshot
        self.matching, self.native = matching, native
        self.cancelled = Event()

    def run(self):
        try:
            if self.cancelled.is_set():
                raise InterruptedError('Export cancelled')
            if self.matching:
                cost = sum(len(raw) * len(result.parameter_names)
                           for _book, result, raw, _frames in self.snapshot['stages'])
            else:
                cost = sum(len(frame) for frame in self.snapshot['frames'].values()) * max(1, len(self.snapshot.get('plots', ())))
            if cost >= 10000:
                self._run_process()
                return
            _write_export(self.path, self.snapshot, self.matching, self.native,
                          self.cancelled.is_set, self.status.emit)
            self.exported.emit(str(self.path))
        except InterruptedError:
            self.failed.emit("Export cancelled")
        except Exception as error:
            self.failed.emit(str(error))

    def _run_process(self):
        import os
        from shutil import copyfileobj
        from tempfile import NamedTemporaryFile, TemporaryDirectory
        # The owner can remove this worker's partial files even after a native
        # crash. Never scan/delete another export's temporary siblings.
        with TemporaryDirectory(prefix='.export-job-', dir=self.path.parent) as folder:
            candidate = Path(folder) / self.path.name
            kind, value = self._collect_process(candidate)
            if kind != 'success':
                self.failed.emit(value)
                return
            if self.cancelled.is_set():
                raise InterruptedError('Export cancelled')
            # A file moved from a private Windows temp directory keeps its ACL.
            # Create the publishing file beside the target so it inherits the
            # destination directory's access rules before the atomic replace.
            output = NamedTemporaryFile(prefix='.export-', suffix='.xlsx', dir=self.path.parent, delete=False)
            temporary = Path(output.name)
            try:
                with output, candidate.open('rb') as source:
                    copyfileobj(source, output)
                if self.cancelled.is_set():
                    raise InterruptedError('Export cancelled')
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
        self.exported.emit(str(self.path))

    def _collect_process(self, candidate):
        import matplotlib
        import multiprocessing
        context = multiprocessing.get_context('spawn')
        cancelled = context.Event()
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_export_process,
            args=(candidate, self.snapshot, self.matching, self.native, cancelled, sender, dict(matplotlib.rcParams)))
        outcome = None
        started = False
        try:
            process.start()
            started = True
            sender.close()
            while outcome is None:
                if self.cancelled.is_set():
                    cancelled.set()
                try:
                    if receiver.poll(.05):
                        kind, value = receiver.recv()
                        if kind == 'status':
                            self.status.emit(value)
                        else:
                            outcome = kind, value
                    elif not process.is_alive():
                        break
                except EOFError:
                    break
                except OSError as error:
                    if getattr(error, 'winerror', None) not in (109, 232, 233):
                        raise
                    break
            process.join()
            if outcome is None:
                raise RuntimeError(f'Export worker exited without a result (code {process.exitcode})')
            return outcome
        finally:
            cancelled.set()
            if started:
                process.join()
                process.close()
            receiver.close()
            sender.close()


def scatter_sizes(snapshot):
    groups = snapshot.get("scatter_groups", {})
    return [(stage.result_mode, len(raw), len(groups[stage.result_mode]))
            for stage, _, raw, _ in snapshot.get("stages", ()) if groups.get(stage.result_mode)]


def confirm_multi_scatter(window, sizes):
    large = [f"{mode.title()} · {rows:,} Raw Data rows · {count} series"
             for mode, rows, count in sizes if rows > 3000 or count > 5]
    if not large:
        return True
    message = ("Multi-series scatter plots are not recommended above 3,000 Raw Data rows "
               "or 5 series. Excel may respond slowly and trendline equations may overlap.\n\n"
               + "\n".join(large) + "\n\nContinue exporting with multi-series scatter plots?")
    return QMessageBox.question(window, "Export Excel", message,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


def start_export(window, path, snapshot, *, matching=False, native=True, sheet_plan=None):
    """Paint progress before preparing a detached snapshot on the GUI thread."""
    if getattr(window, "_excel_export_job", None) is not None:
        return
    progress = QProgressDialog("Preparing export data…",
                               "Cancel", 0, 0, window)
    progress.setFixedWidth(480)
    label = progress.findChild(QLabel)
    progress.setWindowModality(Qt.WindowModality.ApplicationModal)
    progress.setMinimumDuration(0)
    job = ExportJob(path, None, matching=matching, native=native, parent=window)
    window._excel_export_job = job
    actions = (window.export_action, window.images_action) if matching else (window.export_excel_action, window.export_matplotlib_action)
    for action in actions:
        action.setEnabled(False)
    def cancel():
        job.cancelled.set()
        window.statusBar().showMessage('Cancelling export… Finishing the current step safely.')
    progress.canceled.connect(cancel)
    def update(message):
        if not job.cancelled.is_set():
            label.setToolTip(message)
            progress.setLabelText(label.fontMetrics().elidedText(
                message, Qt.TextElideMode.ElideRight, label.contentsRect().width()))
    job.status.connect(update)
    def success(path):
        progress.close()
        window.statusBar().showMessage(f"Exported {Path(path).name}")
        if matching:
            window.result_status.setText(f"Exported {Path(path).name}")
    def failure(message):
        progress.close()
        if message == "Export cancelled":
            window.statusBar().showMessage(message)
        else:
            QMessageBox.warning(window, "Cannot export", message)
    def finished():
        for action in actions:
            action.setEnabled(True)
        window._excel_export_job = None
        progress.deleteLater()
        job.deleteLater()
    def prepare():
        try:
            if job.cancelled.is_set() or progress.wasCanceled():
                raise InterruptedError("Export cancelled")
            # Qt widgets and child plot captures belong to the GUI thread.
            # Only the resulting detached data may enter the writer thread.
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            progress.repaint()
            if job.cancelled.is_set() or progress.wasCanceled():
                raise InterruptedError("Export cancelled")
            from .export_preview import preview_charts
            from .export_sheets import export_sheet_contents
            if sheet_plan is None:
                job.snapshot = snapshot() if callable(snapshot) else snapshot
                contents = export_sheet_contents(job.snapshot, matching=matching, native=native)
                names = list(contents)
                charts = preview_charts(contents, plot_labels=job.snapshot.get('plot_labels'), native=native)
                stages = job.snapshot.get('stages', ()) if matching else ()
                bias = any('percent' in stage.bias_views for stage, *_ in stages) if stages else None
                preview = dict(charts=charts, bias_percent=bias,
                               fullmap_sheets={n for n, (kind, _) in contents.items() if kind == 'fullmap'})
            else:
                names, capture, charts, pending, load, bias, fullmaps = sheet_plan(native=native, preview=True)
                preview = dict(charts=charts, bias_percent=bias, pending_sheets=pending,
                               load_sheet=lambda name: load(name, job.cancelled.is_set),
                               may_have_pictures=bool(fullmaps), fullmap_sheets=fullmaps)
            preview['tem_excel'] = matching and native and getattr(getattr(window, "tem", None), "active", False)
            if job.cancelled.is_set() or progress.wasCanceled():
                raise InterruptedError("Export cancelled")
            progress.hide()
            options = choose_export_sheets(window, names, show_excel_axis_option=native, **preview)
            if options is None or job.cancelled.is_set():
                raise InterruptedError("Export cancelled")
            selected, width_cm, bias_percent, image_dpi, excel_auto_axes = options
            progress.show()
            if sheet_plan is not None:
                update("Preparing selected reports…")
                progress.repaint()
                job.snapshot = capture(selected, job.cancelled.is_set, image_dpi=image_dpi)
            elif image_dpi is not None and callable(snapshot) and any(
                    chart.is_picture for name in selected for chart in charts.get(name, ())):
                job.snapshot = snapshot(image_dpi=image_dpi)
            if job.cancelled.is_set() or progress.wasCanceled():
                raise InterruptedError("Export cancelled")
            job.snapshot = dict(job.snapshot, selected_sheets=selected, trend_width_cm=width_cm,
                                excel_auto_axes=excel_auto_axes)
            if matching and native and job.snapshot.get("scatter_groups"):
                progress.hide()
                if not confirm_multi_scatter(window, scatter_sizes(job.snapshot)):
                    raise InterruptedError("Export cancelled")
                progress.show()
            if matching:
                job.snapshot['bias_percent'] = bias_percent
            update("Exporting Excel charts…" if native else "Exporting Matplotlib…")
        except InterruptedError:
            failure("Export cancelled")
            finished()
            return
        except Exception as error:
            failure(str(error))
            finished()
            return
        job.start()
    job.exported.connect(success)
    job.failed.connect(failure)
    job.finished.connect(finished)
    progress.show()
    # Return to Qt before the potentially expensive capture. Explicit repaint
    # also covers an immediately queued preparation before the first paint.
    QTimer.singleShot(0, prepare)


def finish_export_before_close(window, event):
    """Allow a cancelling writer to close its own temporary file safely."""
    from .export_sheet_dialog import ExportSheetDialog
    jobs = [getattr(owner, "_excel_export_job", None)
            for owner in (window, *getattr(window, "_stage_windows", ()))]
    jobs = [job for job in jobs if job is not None]
    if not jobs:
        return False
    for job in jobs:
        job.cancelled.set()
        for chooser in job.parent().findChildren(ExportSheetDialog):
            chooser.reject()
        requested = getattr(job, "close_requested", set())
        if id(window) not in requested:
            requested.add(id(window))
            job.close_requested = requested
            if job.isRunning():
                job.finished.connect(window.close)
            else:
                QTimer.singleShot(0, window.close)
    event.ignore()
    return True
