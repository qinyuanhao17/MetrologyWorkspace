"""Offscreen OpenGL stroke rendering. One context, owned by one worker thread."""
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PyQt6.QtCore import QCoreApplication, QTimer, Qt
from PyQt6.QtGui import QImage, QOffscreenSurface, QOpenGLContext, QSurfaceFormat
from PyQt6.QtOpenGL import (
    QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
    QOpenGLFunctions_4_1_Core, QOpenGLShader, QOpenGLShaderProgram, QOpenGLVertexArrayObject,
)


# Each instance draws a segment and its bevel join. Non-finite vertices
# separate independent curves, including breaks within a spectrum.
VS = """#version 410 core
layout(location=0) in vec2 before;
layout(location=1) in vec2 first;
layout(location=2) in vec2 last;
layout(location=3) in vec2 after;
uniform vec2 size;
uniform float radius;
bool missing(vec2 p){return any(isnan(p)) || any(isinf(p));}
void main(){
    gl_Position=vec4(2,2,0,1);
    if(missing(first) || missing(last)) return;
    vec2 a=first;
    vec2 b=last;
    vec2 delta=b-a;
    if(dot(delta,delta)<1e-16) return;
    vec2 t=normalize(delta)*radius;
    vec2 n=vec2(-t.y,t.x);
    int i=gl_VertexID;
    vec2 p;
    if (i<6){
        if(missing(before)) a-=t;
        if(missing(after)) b+=t;
        p=(i==0||i==1||i==4)?a:b;
        p+=(i==0||i==2||i==3)?n:-n;
    } else {
        if(missing(after)) return;
        vec2 next=(after-last);
        if(dot(next,next)<1e-16) return;
        next=normalize(next)*radius;
        float side=sign(t.y*next.x-t.x*next.y);
        p=b;
        if (i==7) p+=side*n;
        if (i==8) p+=side*vec2(-next.y,next.x);
    }
    gl_Position=vec4(p/size*vec2(2,-2)+vec2(-1,1),0,1);
}
"""
FS = """#version 410 core
uniform vec4 ink;
out vec4 finalColor;
void main() { finalColor = ink; }
"""


class _Renderer:
    def __init__(self):
        self.surface = QOffscreenSurface()
        self.surface.create()
        if not self.surface.isValid():
            raise RuntimeError("OpenGL surface unavailable")
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chart-gl")
        self.context = None
        self.frame = None
        self.failed = False
        self.idle = QTimer(singleShot=True, interval=120_000)
        self.idle.timeout.connect(release)
        QCoreApplication.instance().aboutToQuit.connect(release)

    def initialize(self):
        fmt = self.surface.format()
        fmt.setVersion(4, 1)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        self.context = QOpenGLContext()
        self.context.setFormat(fmt)
        if not self.context.create() or not self.context.makeCurrent(self.surface):
            raise RuntimeError("Cannot initialize OpenGL 4.1")
        self.gl = QOpenGLFunctions_4_1_Core()
        if not self.gl.initializeOpenGLFunctions():
            raise RuntimeError("Missing OpenGL functions")
        self.format = QOpenGLFramebufferObjectFormat()
        self.format.setSamples(8)
        self.program = QOpenGLShaderProgram()
        kinds = QOpenGLShader.ShaderTypeBit
        for kind, source in ((kinds.Vertex, VS), (kinds.Fragment, FS)):
            if not self.program.addShaderFromSourceCode(kind, source):
                raise RuntimeError(self.program.log())
        if not self.program.link():
            raise RuntimeError(self.program.log())
        self.vao = QOpenGLVertexArrayObject()
        self.buffer = QOpenGLBuffer()
        if not self.vao.create() or not self.buffer.create():
            raise RuntimeError("Cannot allocate chart buffers")
        self.gl.glEnable(0x809D)  # GL_MULTISAMPLE

    def render(self, xy, width, height, line, ink):
        if self.failed:
            raise RuntimeError("GPU rendering unavailable")
        try:
            if self.context is None:
                self.initialize()
            return self.draw(xy, width, height, line, ink)
        except Exception:
            self.failed = True
            raise

    def draw(self, xy, width, height, line, ink):
        gl, program = self.gl, self.program
        if self.frame is None or (self.frame.width(), self.frame.height()) != (width, height):
            self.frame = QOpenGLFramebufferObject(width, height, self.format)
        frame = self.frame
        if not frame.isValid() or frame.format().samples() < 4 or not frame.bind():
            raise RuntimeError("Multisampled framebuffer unavailable")
        gl.glViewport(0, 0, width, height)
        gl.glClearColor(0, 0, 0, 0)
        gl.glClear(0x4000)  # GL_COLOR_BUFFER_BIT
        if not program.bind():
            raise RuntimeError(program.log())
        self.vao.bind()
        if not self.buffer.bind():
            raise RuntimeError("Cannot bind vertex buffer")
        self.buffer.allocate(memoryview(xy), xy.nbytes)
        for j in range(4):
            program.enableAttributeArray(j)
            gl.glVertexAttribDivisor(j, 1)
        location = program.uniformLocation("ink")
        gl.glUniform2f(program.uniformLocation("size"), width, height)
        gl.glUniform1f(program.uniformLocation("radius"), line * 0.5)
        offset = 0
        for count, color in ink:
            if count > 1:
                for j in range(4):
                    program.setAttributeBuffer(j, 0x1406, 8 * (offset + j), 2, 8)
                gl.glUniform4f(location, *color)
                gl.glDrawArraysInstanced(4, 0, 9, count - 1)  # GL_TRIANGLES
            offset += count
        self.vao.release()
        self.buffer.release()
        program.release()
        image = frame.toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        frame.release()
        if gl.glGetError() or image.isNull():
            raise RuntimeError("Chart readback failed")
        return image.constBits().asstring(image.sizeInBytes())

    def close(self):
        self.frame = self.program = self.buffer = self.vao = self.gl = None
        if self.context is not None:
            self.context.doneCurrent()
            self.context = None


_renderer = None


def release():
    global _renderer
    current, _renderer = _renderer, None
    if current is not None:
        current.idle.stop()
        current.worker.submit(current.close).result()
        current.worker.shutdown()
        current.surface.destroy()


def _vertices(x, y, matrix):
    # Rebase in double precision before narrowing to screen pixels.
    sx, sy, dx, dy = matrix
    xy = np.empty((len(x) + 2, 2), dtype=np.float32)
    xy[0] = xy[-1] = np.nan
    xy[1:-1, 0] = x * sx + dx
    xy[1:-1, 1] = y * sy + dy
    # The vertex shader breaks a line if either coordinate is non-finite.
    return xy


def _render_source(x, y, matrix, render, *args):
    return render(_vertices(x, y, matrix), *args)


def submit(x, y, rect, transform, pen, runs=None, *, geometry=None):
    """Return None for unsupported strokes, constant lines and extreme zoom."""
    global _renderer
    if (_renderer is not None and _renderer.failed or pen.color().alpha() != 255
            or pen.capStyle() != Qt.PenCapStyle.SquareCap or pen.joinStyle() != Qt.PenJoinStyle.BevelJoin
            or transform.m12() or transform.m21() or len(x) > 4_000_000):
        return None
    if runs is not None and (sum(size for size, _ in runs) != len(x)
                             or any(color[3] != 1 for _, color in runs)):
        return None
    matrix = transform.m11(), transform.m22(), transform.dx(), transform.dy()
    deferred = geometry is not None and not x.flags.writeable and not y.flags.writeable
    if deferred:
        # Full spectra already have finite paired bounds. Only the four
        # endpoints are needed on the UI thread to choose GL vs CPU.
        (xmin, xmax), (ymin, ymax), dense = geometry
        sx, sy, dx, dy = matrix
        low, high = sorted((np.float32(ymin * sy + dy), np.float32(ymax * sy + dy)))
        max_x = np.float32(max(abs(xmin * sx + dx), abs(xmax * sx + dx)))
    else:
        xy = _vertices(x, y, matrix)
        valid = np.isfinite(xy[:, 0]) & np.isfinite(xy[:, 1])
        if not valid.any():
            return None
        low = xy[:, 1].min(where=valid, initial=np.inf)
        high = xy[:, 1].max(where=valid, initial=-np.inf)
        max_x = np.abs(xy[:, 0]).max(where=valid, initial=0.)
        dense = np.count_nonzero(valid[1:] & ~valid[:-1]) >= 16
    if high - low < 1 or max(abs(low), abs(high), max_x) > 1e6:
        return None
    # Repeated CPU antialiasing covers more edge pixels than a single MSAA
    # resolve. Compensate only for dense superposed traces, in device pixels.
    line = pen.widthF()
    if len(x) >= rect.width() * 32 and dense:
        if high - low < 16:
            return None
        line += 0.24 if runs is not None else 0.4
    if _renderer is None:
        _renderer = _Renderer()
    _renderer.idle.start()
    args = rect.width(), rect.height(), line, runs or ((len(x), pen.color().getRgbF()),)
    if deferred:
        return _renderer.worker.submit(_render_source, x, y, matrix, _renderer.render, *args)
    return _renderer.worker.submit(_renderer.render, xy, *args)
