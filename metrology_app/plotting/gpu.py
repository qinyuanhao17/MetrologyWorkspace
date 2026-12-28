"""Opt-in OpenGL viewports for interactive charts, independent of exports."""
from functools import lru_cache
from weakref import WeakKeyDictionary

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QTimer
from PyQt6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext
from PyQt6.QtWidgets import QGraphicsView, QWidget

from ..settings import get_settings


@lru_cache(maxsize=1)
def opengl_available():
    # Probe once, on the GUI thread, before allocating a viewport per chart.
    if QGuiApplication.platformName() in {"offscreen", "minimal"}:
        return False
    try:
        from PyQt6.QtOpenGLWidgets import QOpenGLWidget
        context = QOpenGLContext()
        if not context.create():
            return False
        surface = QOffscreenSurface()
        surface.setFormat(context.format())
        surface.create()
        if not surface.isValid() or not context.makeCurrent(surface):
            return False
        context.doneCurrent()
        return True
    except (ImportError, RuntimeError, OSError):
        return False


def watch_viewport(view, observer):
    """Reinstall chart interactions when Qt replaces the viewport."""
    if "_viewport_observers" not in vars(view):
        view._viewport_observers = WeakKeyDictionary()
    view._viewport_observers[observer] = None
    view.viewport().installEventFilter(observer)


def refresh_viewports(widgets):
    for view in widgets:
        if isinstance(view, QGraphicsView) and "_gpu_enabled" in vars(view) and not sip.isdeleted(view):
            configure_viewport(view, samples=view._gpu_samples)


class _FirstShowCheck(QObject):
    """A driver can pass the probe but fail to allocate a particular surface."""
    def __init__(self, viewport):
        super().__init__(viewport)
        viewport.installEventFilter(self)
        self._schedule(viewport)

    def eventFilter(self, viewport, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.Resize):
            self._schedule(viewport)
        return False

    def _schedule(self, viewport):
        if viewport.isVisible() and not viewport.size().isEmpty():
            viewport.removeEventFilter(self)
            # Let Qt finish initializeGL before asking the widget for its status.
            QTimer.singleShot(0, self._check)

    def _check(self):
        if sip.isdeleted(self):
            return
        viewport = self.parent()
        view = viewport.parentWidget()
        if view is not None and view.viewport() is viewport:
            if not viewport.isValid() or (view._gpu_samples and not viewport.has_multisampling()):
                _set_backend(view, False)
                return
        self.deleteLater()


def configure_viewport(view, *, samples=0, shared_strokes=None):
    view._gpu_samples = samples
    if shared_strokes is not None:
        view._shared_strokes = shared_strokes
    enabled = get_settings().get("gpu_acceleration") is True and opengl_available()
    # A dense spectra matrix already rasterizes into a shared GL framebuffer.
    # Creating another GL context per image stalls the first show on Windows.
    shared = vars(view).get("_shared_strokes", False)
    previous = vars(view).get("_gpu_strokes", False)
    view._gpu_strokes = enabled and shared
    _set_backend(view, enabled and not shared)
    if previous != view._gpu_strokes:
        view.viewport().update()


def _new_gl_viewport():
    from .opengl_viewport import PlotViewport
    return PlotViewport()


def _set_backend(view, enabled):
    active = vars(view).setdefault("_gpu_enabled", False)
    if active == enabled:
        return
    if enabled:
        try:
            viewport = _new_gl_viewport()
            if view._gpu_samples:
                surface = viewport.format()
                surface.setSamples(view._gpu_samples)
                viewport.setFormat(surface)
        except (ImportError, RuntimeError, OSError):
            return  # Leave the working CPU surface and its observers intact.
        view._cpu_update_mode = view.viewportUpdateMode()
    else:
        viewport = QWidget()
    tracking = view.viewport().hasMouseTracking()
    view.setViewport(viewport)
    viewport.setMouseTracking(tracking)
    view._gpu_enabled = enabled
    view.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate
                               if enabled else view._cpu_update_mode)
    for observer in vars(view).get("_viewport_observers", ()):
        if not sip.isdeleted(observer):
            if hasattr(observer, "reset_drag_band"):
                observer.reset_drag_band()
            viewport.installEventFilter(observer)
    if enabled:
        _FirstShowCheck(viewport)
