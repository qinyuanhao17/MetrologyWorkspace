"""Qt OpenGL widget loaded only after the user opts in."""
from PyQt6.QtGui import QOpenGLContext, QPainter, QSurfaceFormat
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import QGraphicsView

GL_SAMPLES = 0x80A9


class PlotViewport(QOpenGLWidget):
    """Keep Qt's painter path for all items, including non-ViewBox scenes.

    Pyqtgraph's native curve shader assumes a ViewBox, which Radius and
    other full-page scenes don't have. A regular GL widget accelerates
    QPainter without replacing the plots' clipping, pens or transforms.
    """

    def has_multisampling(self):
        # Qt allocates samples on the widget's framebuffer. The context's
        # surface format may still report zero even with working MSAA.
        context = self.context()
        if context is None:
            return False
        self.makeCurrent()
        if QOpenGLContext.currentContext() is not context:
            return False
        try:
            from PyQt6.QtOpenGL import QOpenGLFunctions_2_0, QOpenGLFunctions_4_1_Core
            if context.format().profile() == QSurfaceFormat.OpenGLContextProfile.CoreProfile:
                functions = QOpenGLFunctions_4_1_Core()
            else:
                functions = QOpenGLFunctions_2_0()
            return functions.initializeOpenGLFunctions() and functions.glGetIntegerv(GL_SAMPLES) > 1
        except (ImportError, RuntimeError, OSError):
            return False
        finally:
            self.doneCurrent()

    def paintGL(self):
        # QGraphicsView handles normal paint events. Qt may instead request
        # paintGL directly when grabbing a widget or composing a screenshot.
        view = self.parentWidget()
        if isinstance(view, QGraphicsView) and view.viewport() is self:
            painter = QPainter(self)
            try:
                QGraphicsView.render(view, painter)
            finally:
                painter.end()
