"""Process lifetime for on-screen curve rasterization only.

Keep this module outside plotting so a spawned worker runs its initializer
before importing pyqtgraph and NumPy.
"""
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os


def _configure_screen_worker():
    # QPainter needs no parallel BLAS scratch buffers. Analysis and export
    # processes retain their own numerical library settings.
    if not any(name in os.environ for name in (
            'OPENBLAS_NUM_THREADS', 'OPENBLAS_DEFAULT_NUM_THREADS', 'GOTO_NUM_THREADS', 'OMP_NUM_THREADS')):
        os.environ['OPENBLAS_NUM_THREADS'] = '1'


def render_limit(preference):
    if type(preference) is int and 1 <= preference <= 8:
        return preference
    limit = min(5, max(1, (os.cpu_count() or 1) // 2))
    if os.name == "nt":
        import ctypes

        # MEMORYSTATUSEX starts with two DWORDs followed by seven DWORD64s.
        status = (ctypes.c_uint64 * 8)()
        status[0] = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            limit = min(limit, max(1, status[2] // (512 * 1024 ** 2)))
    return limit


class ScreenRenderer:
    """Reuse processes during interaction, then release them without blocking Qt."""

    def __init__(self, workers):
        self.workers = workers
        self.executor = None
        self.timer = None

    def submit(self, function, *args):
        if self.workers is None:
            from .settings import get_settings
            preference = get_settings().get("cpu_render_processes")
            if self.executor is not None and preference != self.preference:
                self.release()
            self.preference = preference
        if self.timer is None:
            from PyQt6.QtCore import QTimer
            self.timer = QTimer(singleShot=True, interval=120_000)
            self.timer.timeout.connect(self.release)
        if self.executor is None:
            self.executor = ProcessPoolExecutor(
                max_workers=self.workers or render_limit(self.preference), mp_context=multiprocessing.get_context('spawn'),
                initializer=_configure_screen_worker)
        self.timer.start()
        return self.executor.submit(function, *args)

    def release(self):
        if self.executor is not None:
            self.timer.stop()
            # Already submitted jobs still deliver their images.
            self.executor.shutdown(wait=False)
            self.executor = None
