"""Literal coordinate readouts and finite-observation summaries for plots."""
from html import unescape
from weakref import ref

import numpy as np
import pyqtgraph as pg


def statistics_text(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if not len(values):
        return "Mean: N/A · σ: N/A · Min: N/A · Max: N/A"
    sigma = f"{np.std(values, ddof=1):.6g}" if len(values) > 1 else "N/A"
    return (f"Mean: {np.mean(values):.6g} · σ: {sigma} · "
            f"Min: {np.min(values):.6g} · Max: {np.max(values):.6g}")


def series_statistics(series):
    return "\n".join(f"{name}: {statistics_text(values)}" for name, values in series)


def set_plot_statistics(widget, series, enabled=True):
    """Default empty-space tooltip; point readouts always take precedence."""
    widget._statistics_series = tuple(series)
    widget._statistics_text = series_statistics(widget._statistics_series)
    _set_hover_text(widget, widget._statistics_text)
    curves = widget.listDataItems() + [item for view in widget.secondary_views
                                     for item in view.addedItems if isinstance(item, pg.PlotDataItem)]
    widget._statistics_scatters = tuple(dict.fromkeys(
        item.scatter for item in curves if hasattr(getattr(item, "scatter", None), "_statistics_point_tip")
    ))
    # Native scatter hover writes one tooltip per curve, so overlapping series
    # need one decision for the plot, including any secondary axes.
    for scatter in widget._statistics_scatters:
        scatter.opts["hoverable"] = False
    if widget._statistics_scatters and not getattr(widget, "_statistics_hover_connected", False):
        owner = ref(widget)

        def hovered(position):
            if (plot := owner()) is not None:
                _set_hover_text(plot, _hover_point_text(plot, position) or plot._statistics_text)

        widget.scene().sigMouseMoved.connect(hovered)
        widget._statistics_hover_connected = True


def _set_hover_text(widget, text):
    if widget.toolTip() != text:
        widget.setToolTip(text)
    for view in (widget.getViewBox(), *widget.secondary_views):
        if view.toolTip() != text:
            view.setToolTip(text)


def _hover_point_text(widget, position):
    if not widget.getViewBox().sceneBoundingRect().contains(position):
        return None
    scene = widget.scene()
    hits = []
    for scatter in widget._statistics_scatters:
        if (scatter.scene() is not scene or not scatter.isVisible() or scatter.effectiveOpacity() <= 0
                or not scatter.sceneBoundingRect().contains(position)):
            continue
        for point in scatter.pointsAt(scatter.mapFromScene(position)):
            delta = scatter.mapToScene(point.pos()) - position
            hits.append((delta.x() ** 2 + delta.y() ** 2, scatter, point))
    if not hits:
        return None
    distance, scatter, point = min(hits, key=lambda hit: hit[0])
    tied = {}
    for other_distance, other_scatter, other_point in hits:
        if other_distance <= distance + 1e-9:
            tied.setdefault(other_scatter, other_point)
    if len(tied) > 1:
        for item in scene.items(position):
            if item in tied:
                scatter, point = item, tied[item]
                break
    formatter = scatter._statistics_point_tip
    text = formatter(point.pos().x(), point.pos().y(), point.data())
    if formatter is point_tip and len(widget._statistics_scatters) > 1:
        name = unescape(scatter.parentItem().name() or "")
        if name:
            return f"{name}\n{text}"
    return text


def point_tip(x, y, data):
    die = data if data not in (None, "") else "N/A"
    return f"Die: {die}\nX: {x:.12g}\nY: {y:.12g}"


def attach_point_hover(item, dies, *, tip=point_tip):
    """Keep die labels aligned with the actual full-resolution point arrays."""
    dies = list(dies)
    if item.xData is None and not dies:
        return
    if item.xData is None or len(dies) != len(item.xData):
        raise ValueError("Die labels must match plotted observations.")
    item.opts["data"] = dies
    item.scatter.opts["hoverable"] = True
    item.scatter.opts["tip"] = tip
    item.scatter._statistics_point_tip = tip
    item.scatter.setPointData(dies)


def value_formatter(value, decimals, *, scientific=False):
    text = f"{value:.{decimals}{'e' if scientific else 'f'}}"
    return text.removeprefix("-") if float(text) == 0 else text


def plain_y_axes(widget, decimals=None):
    for name in ("left", "right"):
        axis = widget.getAxis(name)
        axis.enableAutoSIPrefix(False)
        axis.value_decimals = decimals
    for axis in widget.secondary_axes:
        axis.enableAutoSIPrefix(False)
        axis.value_decimals = decimals


def plain_matplotlib_y(axis, decimals=None):
    if decimals is None:
        axis.ticklabel_format(axis="y", style="plain", useOffset=False)
        return
    from matplotlib.ticker import FuncFormatter

    def format_tick(value, _position):
        locations = axis.yaxis.get_majorticklocs()
        step = abs(locations[1] - locations[0]) if len(locations) > 1 else 0
        return value_formatter(value, decimals, scientific=0 < step < 10 ** -decimals)
    axis.yaxis.set_major_formatter(FuncFormatter(format_tick))
