"""PyQtGraph navigation and frame rules shared by interactive plots."""

from decimal import Decimal
from html import unescape
from math import ceil, isfinite
from weakref import WeakSet

from PyQt6 import sip

import pyqtgraph as pg
from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QAbstractScrollArea, QApplication, QGraphicsWidget, QScrollArea, QWidgetAction
from .axis_range import ManualRangeAxis, PlotAxisRangeEditor
from .curve import ResponsivePlotDataItem
from .gpu import configure_viewport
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


def place_legend_above_frame(plot, *, columns=2, preserve_frame_width=False):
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
    caption = getattr(plot, "title_label", None)
    alignment = (Qt.AlignmentFlag.AlignBottom if caption is not None
                 else Qt.AlignmentFlag.AlignVCenter)
    if getattr(plot, "_legend_in_header", None) is not legend:
        if preserve_frame_width:
            # Keep long comparison names from widening just one plot column.
            header = QGraphicsWidget(item)
            legend.setParentItem(header)
            item.layout.addItem(header, 0, 1)
        else:
            legend.setParentItem(item)
            item.layout.addItem(legend, 0, 1, Qt.AlignmentFlag.AlignLeft | alignment)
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
    elif preserve_frame_width:
        item.layout.setRowFixedHeight(0, ceil(legend.preferredSize().height()))
    item.layout.invalidate()
    return legend


class _PlotViewBox(pg.ViewBox):
    """Auto-range Y while keeping an optional, meaningful X extent."""

    def __init__(self, auto_x_range=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A hover can arrive before the next paint updates the secondary axis.
        self.sigYRangeChanged.connect(self._sync_y_transform)
        self._fixed_auto_x_range = None
        self.set_auto_x_range(auto_x_range)

    def _sync_y_transform(self, *_):
        self.updateMatrix()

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
            low, high = self._fixed_auto_x_range
            self.setLimits(xMin=low, xMax=high)
            self.setXRange(low, high, padding=0)

    def enableAutoRange(self, axis=None, enable=True, x=None, y=None):
        if (getattr(self, "_fixed_auto_x_range", None) is not None
                and x is None and y is None and enable
                and axis in (None, self.XYAxes, self.XAxis, "xy", "x")):
            low, high = self._fixed_auto_x_range
            self.setLimits(xMin=low, xMax=high)
        super().enableAutoRange(axis, enable, x, y)
        # A scrolled-out card may not paint yet; Auto Scale must still take effect.
        if getattr(self, "_autoRangeNeedsUpdate", False) and hasattr(self, "addedItems"):
            self.updateAutoRange()


class _ValueAxis(ManualRangeAxis):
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


class PlotScrollArea(QScrollArea):
    """Avoid full GL repaints for plots below the visible page."""

    def __init__(self):
        super().__init__()
        self.deferred_plots = WeakSet()

    def defer_if_outside(self, plot):
        viewport = self.viewport()
        rect = plot.rect().translated(plot.mapTo(viewport, plot.rect().topLeft()))
        if not viewport.rect().intersects(rect):
            self.deferred_plots.add(plot)
            return True
        self.deferred_plots.discard(plot)
        return False

    def _refresh_exposed(self):
        for plot in tuple(self.deferred_plots):
            if sip.isdeleted(plot) or not self.viewport().isAncestorOf(plot):
                self.deferred_plots.discard(plot)
            elif not self.defer_if_outside(plot):
                plot.viewport().update()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self._refresh_exposed()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_exposed()


class InteractivePlotWidget(pg.PlotWidget):
    """A four-sided PyQtGraph plot with predictable Auto Range behavior."""
    point_double_clicked = pyqtSignal(int)

    def __init__(self, *, auto_x_range=None, frame_tick_length=0, embedded=False, **kwargs):
        view_box = _PlotViewBox(auto_x_range=auto_x_range)
        axes = dict(kwargs.pop("axisItems", {}))
        for name in ("left", "right"):
            axes.setdefault(name, _ValueAxis(orientation=name))
        super().__init__(viewBox=view_box, axisItems=axes, **kwargs)
        if not embedded:
            configure_viewport(self)
        self.plot = self._plot_data
        self.secondary_views = []
        self.secondary_axes = []
        self._selectable_points = []
        # Graphics items are not QWidget parents. Their unparented native menus
        # otherwise outlive a deleted plot through Qt signal connections.
        for menu in (self.getPlotItem().getMenu(), view_box.getMenu(None)):
            if menu is not None:
                menu.setParent(self, menu.windowFlags())
        self._connect_view_all(view_box.getMenu(None))
        # AxisItems own the four frame lines. A second ViewBox border would
        # overlap them and make some edges appear heavier than others.
        self.view_box.setBorder(None)
        self._frame_axes(frame_tick_length)
        self.point_selection = CurveSelection(self)
        self.point_selection.add_menu(view_box.getMenu(None))
        self._hidden_point_series = set()
        self._connect_points_menu()
        self.axis_range_editor = PlotAxisRangeEditor(self)

    def paintEvent(self, event):
        # Explicit captures must include rows outside the scroll viewport.
        if (event.spontaneous() and vars(self).get("_gpu_enabled")
                and not vars(self).get("_capturing_grid")):
            parent = self.parentWidget()
            while parent is not None and not isinstance(parent, QAbstractScrollArea):
                parent = parent.parentWidget()
            if isinstance(parent, PlotScrollArea) and parent.defer_if_outside(self):
                return
        super().paintEvent(event)

    def _connect_view_all(self, menu):
        if menu is not None:
            menu.viewAll.triggered.disconnect(menu.autoRange)
            menu.viewAll.triggered.connect(self._view_all)

    def _view_all(self):
        self.axis_range_editor.clear_y_ticks()
        primary = self.view_box
        primary.autoRange()
        for view in self.secondary_views:
            bounds = view.childrenBounds()[1]
            if bounds is not None:
                view.setYRange(*bounds)
            view.linkedViewChanged(primary, view.XAxis)

    def _connect_points_menu(self):
        plot = self.getPlotItem()
        for action in plot.getMenu().actions():
            menu = action.menu()
            if menu is None:
                continue
            for control in menu.actions():
                if isinstance(control, QWidgetAction) and control.defaultWidget() is plot.ctrl.pointsGroup:
                    menu.removeAction(control)
                    menu.aboutToShow.connect(lambda target=menu: self._populate_points_menu(target))
                    return

    def _point_series(self):
        items = dict.fromkeys(item for view in (self.view_box, *self.secondary_views) for item in view.addedItems)
        counts = {}
        for item in items:
            if isinstance(item, pg.PlotDataItem) and item.opts.get("symbol") is not None:
                name, markers = unescape(item.name() or ""), item.scatter
            elif isinstance(item, pg.ScatterPlotItem) and hasattr(item, "_selection_rows"):
                name, markers = "", item
            else:
                continue
            counts[name] = count = counts.get(name, 0) + 1
            label = name if count == 1 else f"{name} ({count})"
            yield (name, count), label if name else f"Series {count}", markers

    def _populate_points_menu(self, menu):
        menu.clear()
        for key, label, _ in self._point_series():
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(key not in self._hidden_point_series)
            action.toggled.connect(lambda visible, series=key: self._set_series_points(series, visible))
        if not menu.actions():
            menu.addAction("No point markers").setEnabled(False)

    def _set_series_points(self, key, visible):
        if visible:
            self._hidden_point_series.discard(key)
        else:
            self._hidden_point_series.add(key)
        for series, _, markers in self._point_series():
            if series == key:
                markers.setOpacity(float(visible))
                break

    def _restore_series_points(self):
        if self._hidden_point_series:
            for key, _, markers in self._point_series():
                markers.setOpacity(float(key not in self._hidden_point_series))

    def set_point_rows(self, scatter, rows):
        if not hasattr(scatter, "_selection_rows"):
            self._selectable_points.append(scatter)
        scatter._selection_rows = rows
        self._restore_series_points()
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

    def add_secondary_axis(self, label, color, *, above_primary=False):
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
        view = _PlotViewBox()
        menu = view.getMenu(None)
        if menu is not None:
            menu.setParent(self, menu.windowFlags())
        self._connect_view_all(menu)
        view.setBorder(None)
        if above_primary:
            # Sibling ViewBoxes can be stacked independently of their curves.
            view.setParentItem(plot)
            view.setZValue(self.view_box.zValue() + 1)
        else:
            plot.scene().addItem(view)
        axis.linkToView(view)
        view.setXLink(self.view_box)
        self.secondary_views.append(view)
        self.point_selection.add_menu(menu)
        self.secondary_axes.append(axis)

        def sync_geometry():
            bounds = self.view_box.mapRectToScene(self.view_box.rect())
            view.setGeometry(plot.mapRectFromScene(bounds) if above_primary else bounds)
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
        self._restore_series_points()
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
