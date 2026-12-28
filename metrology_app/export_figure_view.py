"""Interactive PyQtGraph charts for the export preview."""
from collections import defaultdict
from math import ceil

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QLabel, QScrollBar, QVBoxLayout, QWidget

from .analysis_export import _series_color
from .excel_export import EXCEL_SCREEN_DPI, _match_chart_margins, _trend_x_limits, footer_boundaries, plot_scale
from .plotting.interactive import InteractivePlotWidget, place_legend_above_frame
from .plotting.gpu import watch_viewport
from .plotting.sequence_axis import DieSequenceAxis, SpanLabelAxis


def scaled_preview_font(font, scale):
    font = QFont(font)
    if scale == 1.:
        return font
    if font.pixelSize() > 0:
        font.setPixelSize(max(1, round(font.pixelSize() * scale)))
    else:
        font.setPointSizeF(max(1., font.pointSizeF() * scale))
    return font


def plot_coordinates(spec):
    """Use the same X coordinates and row labels as the exported selection."""
    sequence = spec.get('sequence')
    bars = spec.get('kind') == 'bar'
    series = []
    ticks = []
    for index, item in enumerate(spec['series']):
        data = item['data']
        if bars:
            count = len(spec['series'])
            centers = np.arange(len(data))
            x = centers + (index - (count - 1) / 2) * spec.get('bar_step', .8 / count)
            ticks = list(zip(centers, data['X'].astype(str)))
        else:
            x = data['X'].to_numpy(float)
            if sequence is not None and len(sequence['x']):
                positions = sequence['x']
                x = np.interp(x, np.arange(1, len(positions) + 1), positions)
        series.append((item, x, data['Y'].to_numpy(float), '#' + _series_color(item, index)))

    if sequence is not None and len(sequence['x']):
        positions = sequence['x']
        dies = spec.get('dies')
        if 'x_tick_labels' in spec:
            ticks = list(zip(spec['x_ticks'], spec['x_tick_labels']))
        elif 'x_ticks' in spec:
            ticks = spec['x_ticks']
        else:
            ticks = list(zip(positions, map(str, dies))) if dies else sequence['ticks']
        width = spec['width_cm']
        plot_px = (width - sum(_match_chart_margins(width))) * EXCEL_SCREEN_DPI / 2.54
        bounds = _trend_x_limits(positions, sequence['limits'], plot_px)
    else:
        finite_x = [x[np.isfinite(x) & np.isfinite(y)] for _, x, y, _ in series]
        if 'x_ticks' in spec:
            labels = spec.get('x_tick_labels', map(str, spec['x_ticks']))
            ticks = list(zip(spec['x_ticks'], labels))
            finite_x.append(np.asarray(spec['x_ticks'], dtype=float))
        if bars and ticks:
            bounds = (-.5, len(series[0][1]) - .5)
        else:
            scale = plot_scale(np.concatenate(finite_x) if finite_x else [], tight=True)
            bounds = scale[:2] if scale else (0., 1.)
    return series, ticks, spec.get('x_limits', bounds)


class ExportFigureView(QWidget):
    BASE_DPI = EXCEL_SCREEN_DPI
    vertical_wheel = pyqtSignal(int)
    zoom_wheel = pyqtSignal(int)

    def __init__(self, *, sheet_canvas=False):
        super().__init__()
        self.setToolTip('Drag horizontally to pan. Hold Ctrl and scroll to zoom.')
        self.plot = None
        self.frame_margins = None
        self.frame_height = None
        self.sheet_canvas = sheet_canvas
        self.curves = []
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.heading.setWordWrap(True)
        self.content.addWidget(self.heading)
        self.base_spacing = self.content.spacing()
        self.scrollbar = QScrollBar(Qt.Orientation.Horizontal)
        self.scrollbar.valueChanged.connect(self._scroll)
        self.content.addWidget(self.scrollbar)
        self.scrollbar.setVisible(not sheet_canvas)

    def clear(self):
        if self.plot is not None:
            widget, self.plot = self.plot, None
            widget.viewport().removeEventFilter(self)
            widget.view_box.sigXRangeChanged.disconnect(self._sync_scrollbar)
            widget.view_box.sigResized.disconnect(self._resize_plot)
            for curve in self.curves:
                # A removed item can briefly see its widget instead of a ViewBox.
                curve.setClipToView(False)
            self.curves.clear()
            self.content.removeWidget(widget)
            widget.close()
            widget.deleteLater()
        self.scrollbar.setRange(0, 0)
        self.heading.clear()

    def show_chart(self, spec, *, layout_scale=1.):
        self.clear()
        self.layout_scale = layout_scale
        font = scaled_preview_font(self.font(), layout_scale)
        self.heading.setFont(font)
        self.content.setSpacing(round(self.base_spacing * layout_scale))
        series, ticks, self.bounds = plot_coordinates(spec)
        title = spec['title']
        width_cm = spec['width_cm']
        self.export_pixels = width_cm / 2.54 * self.BASE_DPI
        self.frame_margins = (tuple(margin / width_cm for margin in _match_chart_margins(width_cm))
                              if spec.get('align_match_frame') else None)
        self.frame_height = spec.get('frame_height')
        self.zoom = 1.
        axes = {}
        if ticks and spec.get('show_all_x_ticks'):
            axis = pg.AxisItem(orientation='bottom')
            axis.enableAutoSIPrefix(False)
            axis.setTicks([ticks])
            axes['bottom'] = axis
        elif ticks:
            axes['bottom'] = DieSequenceAxis(ticks)
        # Sheet charts are children of a QGraphicsProxyWidget. A nested
        # OpenGL viewport would disappear when the outer scene paints them.
        self.plot = InteractivePlotWidget(axisItems=axes, background='white', embedded=self.sheet_canvas)
        box = self.plot.view_box
        box.sigXRangeChanged.connect(self._sync_scrollbar)
        box.sigResized.connect(self._resize_plot)
        self.plot.set_auto_x_range(self.bounds)
        self.plot.setMouseEnabled(x=not self.sheet_canvas, y=False)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        label_style = {'color': '#334155'}
        if layout_scale != 1.:
            label_style['font-size'] = (f'{font.pixelSize()}px' if font.pixelSize() > 0
                                        else f'{font.pointSizeF():.2f}pt')
        self.plot.setLabel('bottom', spec['x'], **label_style)
        self.plot.setLabel('left', spec['y'], **label_style)
        self.plot.showGrid(x=spec.get('x_grid', True), y=True, alpha=.20)
        item = self.plot.getPlotItem()
        for name in ('bottom', 'left', 'top', 'right'):
            axis = item.getAxis(name)
            axis.setPen('#595959')
            axis.setTextPen('#334155')
            if layout_scale != 1.:
                axis.setStyle(tickFont=font)

        details = spec.get('notes')
        self.heading.setText(f'{title}\n{details}' if details else title)
        self.content.insertWidget(1, self.plot, 1)
        self._set_frame_margins()
        legend = None
        if spec.get('legend', True) and series:
            # The heading is a separate label. Give the legend the unused
            # title cell and let the layout position it above the axes.
            item.layout.removeItem(item.titleLabel)
            legend = self.plot.addLegend(offset=None, labelTextColor='#334155')
        views = self._add_series(series, spec)
        if legend is not None:
            place_legend_above_frame(self.plot, columns=min(4, len(series)),
                                     preserve_frame_width=self.frame_margins is not None or layout_scale != 1.)
            if layout_scale != 1.:
                legend.setScale(layout_scale)
                item.layout.setRowFixedHeight(0, ceil(legend.preferredSize().height() * layout_scale))
        self._add_spans(spec.get('sequence'))
        for y, color in spec.get('guides', ()):
            self.plot.addItem(pg.InfiniteLine(pos=y, angle=0, pen=pg.mkPen(color, style=Qt.PenStyle.DashLine)))
        for view in views:
            view.disableAutoRange()
        watch_viewport(self.plot, self)
        self._set_x_start(self.bounds[0])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._set_frame_margins()

    def _set_frame_margins(self):
        if self.plot is None or self.frame_margins is None:
            return
        left, right = self.frame_margins
        width = self.width()
        # Reserve the same room for different Y label widths at every zoom.
        label_space = min(round(68 * self.layout_scale), round(width * .4))
        self.plot.getAxis('left').setWidth(max(label_space, round(width * left)))
        self.plot.getAxis('right').setWidth(round(width * right))
        if self.frame_height is not None:
            self.plot.getPlotItem().layout.setRowFixedHeight(2, round(self.height() * self.frame_height))

    def _add_series(self, series, spec):
        primary = self.plot.view_box
        views = {}
        values = defaultdict(list)
        bars = spec.get('kind') == 'bar'
        for data, x, y, color in series:
            view = primary
            if data.get('secondary'):
                label = data.get('axis_label', data.get('unit', data['name']))
                if label not in views:
                    views[label] = self.plot.add_secondary_axis(label, color, above_primary=True)
                view = views[label]
            values[view].append(y)
            if bars:
                plot_item = pg.BarGraphItem(x=x, height=y, width=spec.get('bar_width', .8 / len(series)),
                                            brush=color, pen=None)
            else:
                dash = Qt.PenStyle.DashLine if data.get('dash') == 'dash' else Qt.PenStyle.SolidLine
                pen = pg.mkPen(color, width=2 * self.layout_scale, style=dash) if data.get('line', True) else None
                plot_item = pg.PlotDataItem(x, y, pen=pen, connect='finite', symbolPen=None,
                                           symbol='o' if data.get('markers', True) else None,
                                           symbolBrush=color, symbolSize=6 * self.layout_scale)
                self.curves.append(plot_item)
            plot_item.setZValue(3 if data.get('reference') or data.get('source') == 'Reference' else 2)
            view.addItem(plot_item)
            if not bars and len(x) and np.all(x[:-1] <= x[1:]):
                plot_item.setClipToView(True)
            if self.plot.getPlotItem().legend is not None:
                self.plot.getPlotItem().legend.addItem(plot_item, data['name'])
        guides = [y for y, _color in spec.get('guides', ())]
        if guides:
            values[primary].append(np.asarray(guides))
        for view, arrays in values.items():
            ys = np.concatenate(arrays)
            if view is primary and spec.get('y_limits') is not None:
                lower, upper = spec['y_limits']
            else:
                scale = plot_scale(np.r_[0., ys] if bars else ys,
                                   symmetric=view is primary and spec.get('symmetric', False), headroom=.03)
                lower, upper = scale[:2] if scale else (0., 1.)
                if bars:
                    lower = 0.
            view.setYRange(lower, upper, padding=0)
        return [primary, *views.values()]

    def _add_spans(self, sequence):
        if sequence is None or not sequence.get('captions'):
            return
        captions = [item for item in sequence['captions'] if item.get('show', True)]
        low, high = sequence['limits']
        def position(fraction):
            if sequence.get('captions_are_display'):
                return low + fraction * (high - low)
            return float(np.interp(.5 + fraction * len(sequence['x']), sequence['source'], sequence['display']))
        for level in sorted({item['level'] for item in captions}):
            spans = [(position(item['start']), position(item['end']), item['text'])
                     for item in captions if item['level'] == level]
            lines = max(label.count('\n') + 1 for _, _, label in spans)
            axis = SpanLabelAxis(spans, optional_fields=False, show_boundaries=True,
                                 font=self.heading.font() if self.layout_scale != 1. else None,
                                 reserve_lines=lines)
            axis.setTextPen('#334155')
            self.plot.getPlotItem().layout.addItem(axis, 4 + level, 1)
            axis.linkToView(self.plot.view_box)
        edges = footer_boundaries(sequence['captions'])
        group_edges = set(edges['group'])
        for positions, color in ((sorted(set(edges['wafer']) - group_edges), '#C8C8C8'),
                                 (edges['group'], '#000000')):
            self.plot.add_vertical_boundaries([position(value) for value in positions],
                                              pg.mkPen(color, style=Qt.PenStyle.DashLine))

    def horizontalScrollBar(self):
        return self.scrollbar

    def _range_size(self):
        available = max(1., self.plot.view_box.width())
        pixels = max(self.export_pixels, available) * self.zoom
        span = self.bounds[1] - self.bounds[0]
        if self.sheet_canvas:
            return span, available, available
        return min(span, span * available / pixels), pixels, available

    def _resize_plot(self):
        if self.plot is not None:
            self._set_x_start(self.plot.view_box.viewRange()[0][0])

    def _sync_scrollbar(self):
        if self.plot is None:
            return
        _, pixels, available = self._range_size()
        span = self.bounds[1] - self.bounds[0]
        start = self.plot.view_box.viewRange()[0][0]
        with QSignalBlocker(self.scrollbar):
            self.scrollbar.setPageStep(ceil(available))
            self.scrollbar.setRange(0, max(0, ceil(pixels - available)))
            self.scrollbar.setValue(round((start - self.bounds[0]) / span * pixels))

    def _set_x_start(self, start):
        size, _, _ = self._range_size()
        lower, upper = self.bounds
        start = min(max(start, lower), upper - size)
        self.plot.setXRange(start, start + size, padding=0)
        self._sync_scrollbar()

    def _scroll(self, value):
        if self.plot is not None:
            _, pixels, _ = self._range_size()
            self._set_x_start(self.bounds[0] + value / pixels * (self.bounds[1] - self.bounds[0]))

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel or self.plot is None:
            return super().eventFilter(watched, event)
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if self.sheet_canvas:
                self.zoom_wheel.emit(event.angleDelta().y())
                event.accept()
                return True
            box = self.plot.view_box
            cursor = box.mapSceneToView(self.plot.mapToScene(event.position().toPoint())).x()
            left, right = box.viewRange()[0]
            ratio = min(1., max(0., (cursor - left) / (right - left)))
            self.zoom = min(4., max(.25, self.zoom * 1.2 ** (event.angleDelta().y() / 120)))
            size, _, _ = self._range_size()
            self._set_x_start(cursor - ratio * size)
        else:
            delta = event.angleDelta()
            if delta.x() and not self.sheet_canvas:
                self.scrollbar.setValue(self.scrollbar.value() - delta.x())
            else:
                self.vertical_wheel.emit(delta.y())
        event.accept()
        return True
