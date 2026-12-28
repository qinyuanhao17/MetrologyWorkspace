"""Edit plot bounds from the axis tick labels."""

from math import isfinite

import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit

from .gpu import watch_viewport


def edit_axis_range(parent, name, limits):
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"{name} axis range")
    layout = QFormLayout(dialog)
    low, high = (QLineEdit(repr(float(bound))) for bound in limits)
    layout.addRow("Upper limit", high)
    layout.addRow("Lower limit", low)
    error = QLabel("Enter two finite numbers with the lower limit below the upper limit.")
    error.setWordWrap(True)
    error.setObjectName("hint")
    error.hide()
    layout.addRow(error)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    layout.addRow(buttons)

    def bounds():
        try:
            return float(low.text()), float(high.text())
        except ValueError:
            return None

    def accept():
        values = bounds()
        if values is None or not all(map(isfinite, values)) or not 0 < values[1] - values[0] < float("inf"):
            error.show()
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    high.setFocus()
    high.selectAll()
    try:
        return bounds() if dialog.exec() == QDialog.DialogCode.Accepted else None
    finally:
        dialog.deleteLater()


class ManualRangeAxis(pg.AxisItem):
    """Highlight the endpoints of a Y range entered in the tick editor."""

    _TICK_COLOR = "#7c3aed"
    _TICK_LENGTH = 5
    _manual_y_bounds = None
    _manual_tick_width = 0

    def set_manual_y_ticks(self, limits):
        if limits != self._manual_y_bounds:
            self._manual_y_bounds = limits
            self.picture = None
            self.update()

    def setRange(self, mn, mx):
        if self._manual_y_bounds != (min(mn, mx), max(mn, mx)):
            self._manual_y_bounds = None
        super().setRange(mn, mx)

    def _manual_tick_labels(self):
        if self._manual_y_bounds is None or not self.style["showValues"]:
            return ()
        limits = self._manual_y_bounds
        scale = self.autoSIPrefixScale * self.scale
        if scale != 1:
            return tuple(f"{bound * scale:.15g}" for bound in limits)
        return tuple(repr(float(bound)).removesuffix(".0") for bound in limits)

    def generateDrawSpecs(self, painter):
        labels = self._manual_tick_labels()
        self._manual_tick_width = max((painter.fontMetrics().horizontalAdvance(label) + 2
                                       for label in labels), default=0)
        return super().generateDrawSpecs(painter)

    def _updateMaxTextSize(self, size):
        if self._manual_tick_width:
            extra = max(0, self._TICK_LENGTH - max(0, self.style["tickLength"]))
            size = max(size, self._manual_tick_width + extra)
        super()._updateMaxTextSize(size)

    def drawPicture(self, painter, axis_spec, tick_specs, text_specs):
        labels = self._manual_tick_labels()
        if not labels:
            super().drawPicture(painter, axis_spec, tick_specs, text_specs)
            return
        bounds = self.mapRectFromParent(self.geometry())
        height = painter.fontMetrics().height()
        left = self.orientation == "left"
        offset = max(self._TICK_LENGTH, self.style["tickLength"]) + self.style["tickTextOffset"][0]
        edge = bounds.right() if left else bounds.left()
        width = self._manual_tick_width
        x = edge - offset - width if left else edge + offset
        top = QRectF(x, bounds.top(), width, height)
        bottom = QRectF(x, bounds.bottom() - height, width, height)
        # Give the manual labels priority over regular ticks at the edges.
        visible = [label for label in text_specs if label[0].top() >= top.bottom()
                   and label[0].bottom() <= bottom.top()]
        super().drawPicture(painter, axis_spec, tick_specs, visible)

        painter.setPen(pg.mkPen(self._TICK_COLOR, width=2))
        tick_end = edge + (-self._TICK_LENGTH if left else self._TICK_LENGTH)
        for y in (bounds.top(), bounds.bottom() - 1):
            painter.drawLine(QPointF(edge, y), QPointF(tick_end, y))
        if self.range[0] < self.range[1]:
            labels = labels[::-1]
        align = Qt.AlignmentFlag.AlignRight if left else Qt.AlignmentFlag.AlignLeft
        painter.setPen(pg.mkPen(self._TICK_COLOR))
        for rect, label in zip((top, bottom), labels):
            painter.drawText(rect, int(align | Qt.AlignmentFlag.AlignVCenter), label)


class PlotAxisRangeEditor(QObject):
    """Keep axis double-clicks separate from existing data selection gestures."""

    def __init__(self, plot):
        super().__init__(plot)
        watch_viewport(plot, self)

    def _axes(self):
        plot = self.parent()
        item = plot.getPlotItem()
        return [*(item.getAxis(side) for side in ("bottom", "top", "left", "right")),
                *getattr(plot, "secondary_axes", ())[1:]]

    def clear_y_ticks(self):
        for axis in self._axes():
            if isinstance(axis, ManualRangeAxis):
                axis.set_manual_y_ticks(None)

    def manual_y_ticks(self):
        return tuple(axis._manual_y_bounds for axis in self._axes() if isinstance(axis, ManualRangeAxis))

    def eventFilter(self, watched, event):
        if (event.type() != QEvent.Type.MouseButtonDblClick or event.button() != Qt.MouseButton.LeftButton
                or event.modifiers() != Qt.KeyboardModifier.NoModifier):
            return False
        plot = self.parent()
        item = plot.getPlotItem()
        center = item.getViewBox().sceneBoundingRect()
        point = plot.mapToScene(event.position().toPoint())
        if center.contains(point):
            return False
        for axis in self._axes():
            view = axis.linkedView()
            if (view is None or not axis.isVisible() or not axis.style["showValues"]
                    or not axis.sceneBoundingRect().contains(point)):
                continue
            horizontal = axis.orientation in ("bottom", "top")
            if ((horizontal and not center.left() <= point.x() <= center.right())
                    or (not horizontal and not center.top() <= point.y() <= center.bottom())
                    or (axis.label.isVisible() and axis.label.sceneBoundingRect().contains(point))):
                continue
            index = 0 if horizontal else 1
            name = "X" if horizontal else ("Right Y" if axis.orientation == "right" else "Y")
            limits = edit_axis_range(plot, name, view.viewRange()[index])
            if limits is not None:
                # Auto-fit limits on dense or zoomed charts can otherwise clamp a
                # manually entered range. Keep constraints that still contain it.
                low, high = view.state["limits"]["xLimits" if horizontal else "yLimits"]
                if (low is not None and limits[0] < low) or (high is not None and limits[1] > high):
                    view.setLimits(**({"xMin": None, "xMax": None} if horizontal
                                      else {"yMin": None, "yMax": None}))
                (view.setXRange if horizontal else view.setYRange)(*limits, padding=0)
                if not horizontal and isinstance(axis, ManualRangeAxis):
                    axis.set_manual_y_ticks(tuple(view.viewRange()[1]))
            event.accept()
            return True
        return False
