"""Windows OpenGL thin-plate evaluation experiment. No production or export dispatch."""
from statistics import median
from time import perf_counter

import numpy as np
from scipy.interpolate import RBFInterpolator


DOUBLE_FRAGMENT = """#version 410 core
uniform usampler2D nodes;
out vec4 color;

dvec3 node(int i) {
    uvec4 a = texelFetch(nodes, ivec2(i*2,0), 0);
    uvec2 b = texelFetch(nodes, ivec2(i*2+1,0), 0).xy;
    return dvec3(packDouble2x32(a.xy), packDouble2x32(a.zw), packDouble2x32(b));
}

// GLSL 4.1 has no double log. Reduce to [1/sqrt(2), sqrt(2)]
// then evaluate log(m) = 2 * atanh((m-1)/(m+1)).
double log64(double x) {
    int exponent;
    double m = frexp(x, exponent);
    if (m < 0.7071067811865475244lf) { m *= 2.0lf; --exponent; }
    double t = (m-1.0lf)/(m+1.0lf);
    double p = 0.0lf;
    for(int n=21; n>0; n-=2) p = 1.0lf/double(n) + t*t*p;
    return 2.0lf*t*p + double(exponent)*0.69314718055994530942lf;
}
void main() {
    ivec2 pixel = ivec2(gl_FragCoord.xy);
    dvec2 q = dvec2(pixel.x / 2, pixel.y) * (2.0lf/399.0lf) - 1.0lf;
    dvec3 poly = node(0);
    double v = poly.x + dot(poly.yz, q);
    for (int i=1; i<textureSize(nodes,0).x/2; ++i) {
        dvec3 point = node(i);
        dvec2 d = q - point.xy;
        double rr = dot(d,d);
        if (rr > 0.0lf) v += point.z * 0.5lf * rr * log64(rr);
    }
    uint b = unpackDouble2x32(v)[pixel.x & 1];
    color = vec4((uvec4(b) >> uvec4(16,8,0,24)) & 255u) / 255.;
}"""


def main():
    from argparse import ArgumentParser
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--double", action="store_true")
    double = parser.parse_args().double
    words = 2 if double else 1
    from run_tests import isolate_settings
    isolate_settings()
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtOpenGL import (QOpenGLFramebufferObject, QOpenGLShader,
                                QOpenGLShaderProgram, QOpenGLTexture as Texture)
    from PyQt6 import sip
    from metrology_app.plotting.gl_strokes import _Renderer
    from metrology_app.plot import mirror_across_edge
    app = QApplication.instance() or QApplication([])
    renderer = _Renderer()
    renderer.initialize()
    renderer.vao.bind()
    gl = renderer.gl
    program = QOpenGLShaderProgram()
    shaders = QOpenGLShader.ShaderTypeBit
    for stage, source in [(shaders.Vertex, """#version 410 core
        void main() {
            vec2 a = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
            gl_Position = vec4(2.*a-1.,0.,1.);
        }"""), (shaders.Fragment, """#version 410 core
        uniform sampler2D nodes;
        out vec4 color;
        void main() {
            vec2 q = (gl_FragCoord.xy - .5) * (2./399.) - 1.;
            vec3 poly = texelFetch(nodes, ivec2(0,0), 0).xyz;
            float v = poly.x + dot(poly.yz, q);
            for (int i=1; i<textureSize(nodes,0).x; ++i) {
                vec3 point = texelFetch(nodes, ivec2(i,0), 0).xyz;
                vec2 d = q - point.xy;
                float rr = dot(d,d);
                v += point.z * .5 * rr * log(max(rr,1.e-30));
            }
            uint b = floatBitsToUint(v);
            color = vec4((uvec4(b) >> uvec4(16,8,0,24)) & 255u) / 255.;
        }""")]:
        if double and stage == shaders.Fragment:
            source = DOUBLE_FRAGMENT
        if not program.addShaderFromSourceCode(stage, source):
            raise RuntimeError(program.log())
    if not program.link() or not program.bind():
        raise RuntimeError(program.log())
    frame = QOpenGLFramebufferObject(400 * words, 400)
    gl.glViewport(0, 0, 400 * words, 400)
    gl.glDisable(0x0BD0)  # Dithering would corrupt packed float bits.
    grid = np.linspace(-1, 1, 400)
    query = np.stack(np.meshgrid(grid, grid), axis=-1).reshape(-1, 2)
    for count in (21, 97, 25, 32):
        rng = np.random.default_rng(count)
        angle = rng.uniform(0, 2*np.pi, count)
        points = np.stack([np.cos(angle), np.sin(angle)], axis=1) * np.sqrt(rng.random((count, 1)))
        values = rng.normal(size=(count, 1))
        if count == 25:
            # A symmetric linear ramp has many pixels exactly on colour boundaries.
            axis = np.linspace(-.6, .6, 5)
            points = np.stack(np.meshgrid(axis, axis), axis=-1).reshape(-1, 2)
            values = points.sum(axis=1, keepdims=True)
        elif count == 32:
            # Two close but distinct measurements with different values.
            points[:2] = [[0., 0.], [1.e-6, 0.]]
        xy, y = mirror_across_edge(points, values, (0., 0., 1.))
        model = RBFInterpolator(xy, (y - values.mean()) / np.ptp(values))
        # Benchmark only. Inspect the same SciPy solve for both evaluators.
        coeff = model._coeffs[:, 0]
        poly = coeff[-2:] / model._scale
        data = np.zeros((len(xy) + 1, 4), np.float64 if double else np.float32)
        data[0, :3] = [coeff[-3] - poly @ model._shift, *poly]
        data[1:, :2] = xy
        data[1:, 2] = coeff[:-3]
        tex = Texture(Texture.Target.Target2D)
        tex.setSize(len(data) * words, 1)
        tex.setFormat(Texture.TextureFormat.RGBA32U if double else Texture.TextureFormat.RGBA32F)
        tex.setMinMagFilters(Texture.Filter.Nearest, Texture.Filter.Nearest)
        tex.allocateStorage()

        def draw():
            tex.setData(Texture.PixelFormat.RGBA_Integer if double else Texture.PixelFormat.RGBA,
                        Texture.PixelType.UInt32 if double else Texture.PixelType.Float32,
                        sip.voidptr(data.ctypes.data))
            frame.bind()
            tex.bind(0)
            gl.glDrawArrays(4, 0, 3)
            image = frame.toImage(False)
            frame.release()
            assert not gl.glGetError()
            return np.frombuffer(image.constBits().asstring(image.sizeInBytes()), '<f8' if double else '<f4')

        samples = []
        for _ in range(6):
            t = perf_counter()
            cpu = model(query).ravel()
            u = perf_counter()
            gpu = draw()
            samples.append(((u-t)*1000, (perf_counter()-u)*1000))
        assert np.isfinite(gpu).all()
        def indices(v):
            return np.clip((v + (values.mean()-values.min()) / np.ptp(values))*256, 0, 255).astype(int)
        visible = (query**2).sum(axis=1) <= 1
        print(count, 'CPU/GPU ms', [round(median(a), 3) for a in zip(*samples[1:])],
              'max normalized error', abs(cpu-gpu)[visible].max(),
              'changed colour bins', np.count_nonzero((indices(cpu) != indices(gpu)) & visible),
              'of', visible.sum())
        _measure_map(points, values, data, query, draw)
        tex.destroy()
    program.release()
    del program, frame
    renderer.close()


def _measure_map(points, values, data, query, draw):
    """Compare one complete map including the solve, clipping, colours and Qt paint."""
    from unittest.mock import patch
    import pandas as pd
    from benchmarks.benchmark_chart_controls import show, settle
    from metrology_app.array_plot import ArrayOptions, prepare_array
    from metrology_app.plot_page import PlotPage

    table = pd.DataFrame({"Wafer ID": "W1", "X mm": points[:, 0] * 150,
                          "Y mm": points[:, 1] * 150, "P": values[:, 0]})
    selection = dict(wafer_column="Wafer ID", wafers=["W1"], metrics=["P"])
    options = ArrayOptions("X mm", "Y mm", diameter=300)
    page = PlotPage()
    show(page, 1100, 800)
    settle(page)
    cpu = RBFInterpolator.__call__

    def evaluate(model, grid):
        # The shader is specific to a single 400 x 400 grid and one surface.
        if grid.shape != query.shape or model._coeffs.shape != (len(data) + 2, 1):
            raise ValueError("Unexpected input for GPU benchmark")
        coeff = model._coeffs[:, 0]
        poly = coeff[-2:] / model._scale
        data[0, :3] = [coeff[-3] - poly @ model._shift, *poly]
        data[1:, :2] = model.y
        data[1:, 2] = coeff[:-3]
        return draw().reshape(-1, 1).astype(float)

    times = [[], []]
    pixels = []
    try:
        for cycle in range(6):
            for index, evaluator in enumerate((cpu, evaluate)):
                with patch.object(RBFInterpolator, "__call__", evaluator):
                    start = perf_counter()
                    result = prepare_array(table, selection, options)
                    assert not result["scenes"][0]["error"]
                    page.render_result(result)
                    settle(page)
                    times[index].append((perf_counter() - start) * 1000)
                if cycle == 5:
                    pixels.append(page.map_grid.panels[0].rgba.copy())
        print(len(points), "map CPU/GPU ms", [round(median(t[1:]), 2) for t in times],
              "changed RGBA pixels", np.any(pixels[0] != pixels[1], axis=2).sum())
    finally:
        page.stop()
        page.close()
        page.deleteLater()


if __name__ == '__main__':
    main()
