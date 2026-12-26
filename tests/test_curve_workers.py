"""Screen-only raster processes release idle resources and can start again."""
import os
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

from metrology_app.curve_workers import ScreenRenderer, _configure_screen_worker


APP = QApplication.instance() or QApplication([])


class ScreenRendererTests(unittest.TestCase):
    def test_idle_pool_restarts_without_cancelling_submitted_painting(self):
        renderer = ScreenRenderer(2)
        with patch('metrology_app.curve_workers.ProcessPoolExecutor') as factory:
            renderer.submit(abs, -1)
            renderer.submit(abs, -2)
            factory.assert_called_once()
            self.assertEqual(factory.return_value.submit.call_count, 2)
            self.assertTrue(renderer.timer.isActive())
            self.assertEqual(renderer.timer.interval(), 120_000)
            renderer.timer.timeout.emit()
            factory.return_value.shutdown.assert_called_once_with(wait=False)
            renderer.submit(abs, -3)
            self.assertEqual(factory.call_count, 2)
            renderer.release()

    def test_worker_default_honours_explicit_thread_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            _configure_screen_worker()
            self.assertEqual(os.environ['OPENBLAS_NUM_THREADS'], '1')
        for name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'GOTO_NUM_THREADS',
                     'OPENBLAS_DEFAULT_NUM_THREADS'):
            with self.subTest(name=name), patch.dict(os.environ, {name: '4'}, clear=True):
                _configure_screen_worker()
                self.assertEqual(dict(os.environ), {name: '4'})
