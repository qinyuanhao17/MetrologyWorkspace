"""PyQtGraph navigation and frame rules shared by interactive plots."""

from decimal import Decimal
from math import ceil, isfinite

import pyqtgraph as pg
from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QAbstractScrollArea, QApplication
from .curve import ResponsivePlotDataItem
from .selection import CurveSelection


class _VerticalBoundaries(pg.GraphicsObject):
    """Full-height reference lines in one item, excluded from data auto-range."""
    def __init__(self, positions, pen, halo=None):
        super().__init__()
        self.positions = tuple(positions)
        self.pen = pg.mkPen(pen)
        self.pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        self.halo = pg.mkPen(halo) if halo is not None else None

    def boundingRect(self):
        rect = self.viewRect()
        return QRectF(rect) if rect is not None else QRectF()

    def viewTransformChanged(self):
        self.prepareGeometryChange()
        super().viewTransformChanged()
        self.update()

    def paint(self, painter, *args):
        rect = self.boundingRect()
        lines = [QLineF(x, rect.top(), x, rect.bottom())
                 for x in self.positions if rect.left() <= x <= rect.right()]
        if self.halo is not None:
            painter.setPen(self.halo)
            painter.drawLines(lines)
        painter.setPen(self.pen)
        painter.drawLines(lines)


def place_legend_above_frame(plot, *, columns=2):
    """Host this plot's legend in the reserved header row, never over the data.

    PyQtGraph anchors legends inside the ViewBox by default, where they cover
    the curves. Sharing the title row keeps every plot's frame aligned while
    the entries sit above it. Call this before plotting so the entries
    register, and once more after the curves are drawn so the final entry
    widths are in place.
    """
    item = plot.getPlotItem()
    legend = item.legend
    if legend is None:
        legend = item.addLegend(offset=None)
    legend.setColumnCount(max(1, int(columns)))
    if legend.parentItem() is not item:
        legend.setParentItem(item)
    caption = getattr(plot, "title_label", None)
    alignment = (Qt.AlignmentFlag.AlignBottom if caption is not None
                 else Qt.AlignmentFlag.AlignVCenter)
    if getattr(plot, "_legend_in_header", None) is not legend:
        item.layout.addItem(
            legend, 0, 1,
            Qt.AlignmentFlag.AlignLeft | alignment,
        )
        plot._legend_in_header = legend
    if legend.items:
        # Keep the entries side by side: a stretched legend would push the last
        # entry to the far edge, away from the one it belongs to.
        legend.setMaximumWidth(int(legend.preferredSize().width()))
        legend.setMaximumHeight(ceil(legend.preferredSize().height()))
    if caption is not None:
        # Overlay captions and graphics legends need distinct vertical space,
        # especially when a narrow plot cannot separate them horizontally.
        plot._caption_header_height = max(46, ceil(caption.fontMetrics().height() + 4
                                                  + legend.preferredSize().height() + 4))
        item.layout.setRowFixedHeight(0, plot._caption_header_height)
    item.layout.invalidate()
    return legend


class _PlotViewBox(pg.ViewBox):
    """Auto-range Y while keeping an optional, meaningful X extent."""

    def __init__(self, auto_x_range=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._fixed_auto_x_range = None
        self.set_auto_x_range(auto_x_range)

    def set_auto_x_range(self, x_range):
        if x_range is None:
            self._fixed_auto_x_range = None
            return
        left, right = map(float, x_range)
        if right <= left:
            raise ValueError("auto X range must increase from left to right")
        self._fixed_auto_x_range = (left, right)
        # PyQtGraph's Auto Scale button enables continuous auto-range instead
        # of calling autoRange() directly. Limits keep that path honest too:
        # Y still fits the data while X cannot grow into empty margins.
        self.setLimits(xMin=left, xMax=right)

    def autoRange(self, padding=None, items=None, item=None):
        """Honor PyQtGraph Auto Range without adding blank X margins."""
        super().autoRange(padding=padding, items=items, item=item)
        if self._fixed_auto_x_range is not None:
            self.setXRange(*self._fixed_auto_x_range, padding=0)

    def enableAutoRange(self, *args, **kwargs):
        super().enableAutoRange(*args, **kwargs)
        # A scrolled-out card may not paint yet; Auto Scale must still take effect.
        if getattr(self, "_autoRangeNeedsUpdate", False) and hasattr(self, "addedItems"):
            self.updateAutoRange()


class _ValueAxis(pg.AxisItem):
    """Unscaled Y axes show complete values, even on a large narrow range."""
    value_decimals = None

    def tickStrings(self, values, scale, spacing):
        step = abs(spacing * scale)
        if self.autoSIPrefix or not isfinite(step) or step == 0:
            return super().tickStrings(values, scale, spacing)
        if self.value_decimals is not None:
            from .annotations import value_formatter
            scientific = step < 10 ** -self.value_decimals
            return [value_formatter(value * scale, self.value_decimals, scientific=scientific)
                    for value in values]
        # A 0.25 or 2.5 tick step needs its fractional digit too. Ignore only
        # floating-point noise in the step, never round the source observations.
        places = min(324, max(0, -Decimal(f"{step:.12g}").as_tuple().exponent))
        labels = [f"{value * scale:.{places}f}" for value in values]
        return [label.removeprefix("-") if float(label) == 0 else label for label in labels]


class InteractivePlotWidget(pg.PlotWidget):
    """A four-sided PyQtGraph plot with predictable Auto Range behavior."""
    point_double_clicked = pyqtSignal(int)

    def __init__(self, *, auto_x_range=None, frame_tick_length=0, **kwargs):
        view_box = _PlotViewBox(auto_x_range=auto_x_range)
        axes = dict(kwargs.pop("axisItems", {}))
        for name in ("left", "right"):
            axes.setdefault(name, _ValueAxis(orientation=name))
        super().__init__(viewBox=view_box, axisItems=axes, **kwargs)
        self.plot = self._plot_data
        self.secondary_views = []
        self.secondary_axes = []
        self._selectable_points = []
        # Graphics items are not QWidget parents. Their unparented native menus
        # otherwise outlive a deleted plot through Qt signal connections.
        for menu in (self.getPlotItem().getMenu(), view_box.getMenu(None)):
            if menu is not None:
                menu.setParent(self, menu.windowFlags())
        # AxisItems own the four frame lines. A second ViewBox border would
        # overlap them and make some edges appear heavier than others.
        self.view_box.setBorder(None)
        self._frame_axes(frame_tick_length)
        self.point_selection = CurveSelection(self)
        self.point_selection.add_menu(view_box.getMenu(None))

    def set_point_rows(self, scatter, rows):
        if not hasattr(scatter, "_selection_rows"):
            self._selectable_points.append(scatter)
        scatter._selection_rows = rows
        parent = scatter.parentItem()
        item = parent if isinstance(parent, pg.PlotDataItem) else scatter
        self.point_selection.apply_saved(item)
        edits = self.point_selection.data
        if edits is not None and (edits.preview_keys or edits.preview_rows):
            self.point_selection.update_preview()

    def mouseDoubleClickEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.point_selection.view_at(event.position().toPoint()) is not None
                and self.point_selection.double_click(event.position().toPoint(), event.modifiers())):
            event.accept()
            return
        if (event.button() == Qt.MouseButton.LeftButton and self._selectable_points
                and event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            position = event.position().toPoint()
            cursor = self.mapToScene(position)
            if self.view_box.sceneBoundingRect().contains(cursor):
                closest = None
                for scatter in self._selectable_points:
                    rows = scatter._selection_rows
                    if rows is None or not scatter.isVisible():
                        continue
                    for point in scatter.pointsAt(scatter.mapFromScene(cursor)):
                        index = point.index()
                        if index >= len(rows):
                            continue
                        delta = self.mapFromScene(scatter.mapToScene(point.pos())) - position
                        distance = delta.x() ** 2 + delta.y() ** 2
                        if closest is None or distance < closest[0]:
                            closest = distance, int(rows[index])
                if closest is not None:
                    event.accept()
                    self.point_double_clicked.emit(closest[1])
                    return
        super().mouseDoubleClickEvent(event)

    def add_secondary_axis(self, label, color):
        """Add an X-linked Y view; later axes are placed further right."""
        plot = self.getPlotItem()
        index = len(self.secondary_views)
        if index == 0:
            axis = plot.getAxis("right")
            plot.showAxis("right")
        else:
            axis = _ValueAxis(orientation="right")
            plot.layout.addItem(axis, 2, 2 + index)
        axis.setStyle(showValues=True, tickLength=-5, autoExpandTextSpace=True)
        axis.setWidth(None)
        axis.setMinimumWidth(70)
        axis.setPen(pg.mkPen(color))
        axis.setTextPen(pg.mkPen(color))
        axis.setLabel(label, color=color)
        axis.enableAutoSIPrefix(False)
        view = _PlotViewBox(auto_x_range=self.view_box._fixed_auto_x_range)
        menu = view.getMenu(None)
        if menu is not None:
            menu.setParent(self, menu.windowFlags())
        view.setBorder(None)
        plot.scene().addItem(view)
        axis.linkToView(view)
        view.setXLink(self.view_box)
        self.secondary_views.append(view)
        self.point_selection.add_menu(menu)
        self.secondary_axes.append(axis)

        def sync_geometry():
            view.setGeometry(self.view_box.sceneBoundingRect())
            view.linkedViewChanged(self.view_box, view.XAxis)

        self.view_box.sigResized.connect(sync_geometry)
        sync_geometry()
        return view

    @property
    def view_box(self):
        return self.getPlotItem().getViewBox()

    def set_auto_x_range(self, x_range):
        self.view_box.set_auto_x_range(x_range)

    def _plot_data(self, *args, **kwargs):
        if kwargs.get('clear', False):
            self.clear()
        item = ResponsivePlotDataItem(*args, **kwargs)
        self.getPlotItem().addItem(item, params=kwargs.get('params') or {})
        item.rendering_changed.connect(self._render_status_changed)
        return item

    def add_vertical_boundaries(self, positions, pen, *, halo=None):
        """Draw every wafer edge without adding hundreds of scene objects."""
        item = _VerticalBoundaries(positions, pen, halo)
        item.setZValue(-10)
        self.getPlotItem().addItem(item, ignoreBounds=True)
        return item

    def _render_status_changed(self):
        items = self.listDataItems() + [item for view in self.secondary_views for item in view.addedItems]
        pending = any(getattr(item, 'render_pending', False) for item in items)
        if pending:
            self.viewport().setCursor(Qt.CursorShape.BusyCursor)
        else:
            self.viewport().unsetCursor()

    def wheelEvent(self, event):
        """Leave ordinary wheel navigation to the enclosing page."""
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            parent = self.parentWidget()
            while parent is not None and not isinstance(
                parent, QAbstractScrollArea
            ):
                parent = parent.parentWidget()
            if parent is None:
                event.ignore()
                return
            viewport = parent.viewport()
            local_position = viewport.mapFromGlobal(
                event.globalPosition().toPoint()
            )
            forwarded = QWheelEvent(
                QPointF(local_position), event.globalPosition(),
                event.pixelDelta(), event.angleDelta(), event.buttons(),
                event.modifiers(), event.phase(), event.inverted(),
            )
            QApplication.sendEvent(viewport, forwarded)
            event.setAccepted(forwarded.isAccepted())
            return
        super().wheelEvent(event)

    def _frame_axes(self, tick_length):
        """Reserve enough layout space for the top and right frame lines."""
        extent = max(1, abs(int(tick_length)) + 1)
        plot = self.getPlotItem()
        for name in ("top", "right"):
            axis = plot.getAxis(name)
            axis.setStyle(showValues=False, tickLength=tick_length,
                          autoExpandTextSpace=False)
            axis.setPen(pg.mkPen("#30343b"))
            axis.setTextPen(pg.mkPen("#30343b"))
            plot.showAxis(name)
            if name == "right":
                axis.setWidth(extent)
            else:
                axis.setHeight(extent)
