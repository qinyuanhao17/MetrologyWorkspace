"""Wafer-level Mean and Sigma charts for Correlation and Trend."""
from html import escape
from math import ceil

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import QCheckBox, QSizePolicy, QWidget

from .appearance import TREND_LINE_WIDTH, TREND_MARKER_SIZE, panel_title_label
from .measurements import wafer_identity_labels
from .plotting import InteractivePlotWidget, PanelGrid, PlotPanel, place_legend_above_frame
from .plotting.annotations import attach_point_hover, plain_matplotlib_y, plain_y_axes, set_plot_statistics
from .sequence_page import COMPARE_CONTROL_WIDTH, LINE_COLOR, SequencePage
from .trend import (
    DEFAULT_WAFER_STATISTICS_PLOT_TYPE, ZOOMED_Y_AXIS_SUFFIX, overlay_spec, wafer_bar_zoom_range,
)


class _StatisticBars(pg.BarGraphItem):
    def __init__(self, **opts):
        self._show_values = False
        self._value_labels = []
        super().__init__(**opts)

    def setOpts(self, **opts):
        super().setOpts(**opts)
        if self._show_values and ("x" in opts or "height" in opts):
            self._update_value_labels()

    def show_values(self, enabled):
        self._show_values = enabled
        self._update_value_labels()

    def _update_value_labels(self):
        values = list(zip(self.opts["x"], self.opts["height"])) if self._show_values else []
        while len(self._value_labels) < len(values):
            label = pg.TextItem(color=self.opts["brush"].color())
            label.setParentItem(self)
            self._value_labels.append(label)
        for label, (x, value) in zip(self._value_labels, values):
            label.setText(f"{value:.8g}")
            label.setAnchor((.5, 1 if value >= 0 else 0))
            label.setPos(x, value)
            label.show()
        for label in self._value_labels[len(values):]:
            label.hide()


class WaferStatisticsPage(SequencePage):
    """Wafer Mean/Sigma rows plus one pairwise Bias row per comparison."""

    STATISTICS = (("mean", "Wafer Mean"), ("sigma", "Wafer Sigma"))
    BAR_WIDTH = .18
    BAR_STEP = .22
    BAR_WIDTH_PIXELS = 22
    BAR_STEP_PIXELS = 27
    BIAS_COLOR = "#6b7280"

    def __init__(self):
        self.plot_type = DEFAULT_WAFER_STATISTICS_PLOT_TYPE
        self.zoom_bar_y_axis = False
        super().__init__(defer_initial_input=True)
        self.setObjectName("waferStatisticsPage")
        self.select_button.setToolTip("Select parameters whose wafer statistics should be drawn")
        self.columns.clear()
        self.columns.addItem("2")
        self.columns.setFixedWidth(54)
        self.columns.setEnabled(False)
        self.expand_wafer_ids.setToolTip(
            "Increase horizontal spacing when many wafers produce crowded labels."
        )
        self.show_bar_values = QCheckBox("Show bar values", objectName="showWaferBarValues")
        self.show_bar_values.toggled.connect(self._toggle_bar_values)
        self.plot_options.insertWidget(self.plot_options.indexOf(self.wafer_width) + 1, self.show_bar_values)

    def _toggle_bar_values(self, enabled):
        for widget in self.plot_widgets:
            for bar in widget._statistic_bars:
                bar.show_values(enabled)
        self._export_dirty = True
        self._copy_image = None

    def set_plot_type(self, plot_type, *, redraw=True):
        if self.plot_type != plot_type:
            self.plot_type = plot_type
            self.show_bar_values.setEnabled(plot_type == "bar")
            self._export_dirty = True
            if redraw and (self.ready or self.background_render_pending):
                self.draw_plot()

    def set_identity_labels(self, options):
        if self.identity_labels != options:
            self.identity_labels = dict(options)
            if self.ready:
                self.draw_plot()

    def set_zoom_bar_y_axis(self, enabled, *, redraw=True):
        if self.zoom_bar_y_axis != enabled:
            self.zoom_bar_y_axis = enabled
            if self.plot_type == "bar":
                self._export_dirty = True
                if redraw and (self.ready or self.background_render_pending):
                    self.draw_plot()

    def _panel_specs(self, metrics, groups):
        base = super()._panel_specs(metrics, groups)
        statistics = [
            {**panel, "statistic": statistic, "statistic_label": title}
            for panel in base
            for statistic, title in self.STATISTICS
        ]
        biases = [
            {
                **panel,
                "statistic": statistic,
                "statistic_label": title,
                "plot_kind": "bias",
                "comparison": comparison,
                "comparison_index": comparison_index,
            }
            for panel in base
            for comparison_index, comparison in enumerate(
                panel.get("comparisons", ())
            )
            for statistic, title in self.STATISTICS
        ]
        return statistics + biases

    def _single_curve_geometry(self, *_args):
        return None

    def _numeric_column(self, metric):
        if metric not in self._numeric_columns:
            from .data import number

            self._numeric_columns[metric] = number(self.frame[metric]).to_numpy(float)
        return self._numeric_columns[metric]

    def statistic_values(self, metric, statistic, groups):
        values = []
        numeric = self._numeric_column(metric)
        for group in groups:
            if group is None:
                values.append(np.nan)
                continue
            rows = np.asarray(group["source_positions"], dtype=int)
            sample = numeric[rows]
            sample = sample[np.isfinite(sample)]
            if not len(sample):
                values.append(np.nan)
            elif statistic == "mean":
                values.append(float(sample.mean()))
            else:
                values.append(float(sample.std(ddof=0)))
        return np.asarray(values, dtype=float)

    @staticmethod
    def _groups_by_span(groups):
        result = {}
        for group in groups:
            result.setdefault(group["span_key"], group)
        return result

    @staticmethod
    def _category_label(group):
        return str(group.get("wafer") or group.get("group_label") or group.get("key") or "")

    def _aligned_panel(self, panel, metric, groups):
        """Return category labels plus primary/compare groups aligned by Wafer."""
        primary = self._chosen_groups(panel, groups)
        comparisons = []
        for comparison in panel.get("comparisons", ()):
            source, name = self._comparison_series(panel, comparison)
            comparisons.append((source, name, self._groups_by_span(
                self._series_groups(source, name, groups))))
        primary_by_span = self._groups_by_span(primary)
        keys = list(primary_by_span)
        for _source, _name, mapping in comparisons:
            keys.extend(key for key in mapping if key not in keys)
        labels = []
        primary_groups, comparison_groups = [], [[] for _ in comparisons]
        for key in keys:
            primary_group = primary_by_span.get(key)
            group = primary_group or next(mapping[key] for _, _, mapping in comparisons if key in mapping)
            labels.append(self._category_label(group))
            primary_groups.append(primary_group)
            for target, (_source, _name, mapping) in zip(comparison_groups, comparisons):
                target.append(mapping.get(key))
        return labels, primary_groups, comparison_groups

    @staticmethod
    def _paired_rows(primary, comparison):
        rows = []
        for first, second in zip(primary, comparison):
            members = set()
            if first is not None:
                members.update(np.asarray(
                    first["source_positions"], dtype=int
                ).tolist())
            if second is not None:
                members.update(np.asarray(
                    second["source_positions"], dtype=int
                ).tolist())
            rows.append(tuple(sorted(members)))
        return rows

    def _bar_caption_spans(self, primary, comparisons, x):
        groups = [group or next((values[i] for values in comparisons if values[i] is not None), None)
                  for i, group in enumerate(primary)]
        pairs = [(group, (position - .5, position + .5)) for position, group in zip(x, groups)
                 if group is not None]
        if not pairs:
            return [], [], []
        if not self.selection.get("show_group_labels"):
            labels = wafer_identity_labels(
                self.frame, [group["source_positions"] for group, _ in pairs], self.wafer_column,
                show_pad=self.identity_labels["pad"], show_lot=self.identity_labels["lot"])
            return [(start, end, label or self._category_label(group))
                    for (group, (start, end)), label in zip(pairs, labels)], [], []
        bases = []
        for group, (start, end) in pairs:
            label = group["group_label"]
            if bases and bases[-1][1:] == (start, label):
                bases[-1] = (bases[-1][0], end, label)
            else:
                bases.append((start, end, label))
        wafers, combined = self._classification_spans(*zip(*pairs))
        return wafers, bases, combined

    def _append_interactive_panel(self, panel, groups, grid, _label_spans, panel_height, base):
        metric, source, statistic = panel["metric"], panel["source"], panel["statistic"]
        statistic_label = panel["statistic_label"]
        plot_kind = panel.get("plot_kind", "statistic")
        comparisons = tuple(panel.get("comparisons", ()))
        comparison_colours = self._comparison_colours(panel)
        title_name = self._legend_label(source, metric)
        title = f"{metric} · {statistic_label}"
        labels, primary_groups, comparison_groups = self._aligned_panel(panel, metric, groups)
        compare_source = compare_metric = compare_groups = None
        if plot_kind == "bias":
            comparison_index = panel["comparison_index"]
            compare_source, compare_metric = self._comparison_series(
                panel, panel["comparison"]
            )
            compare_groups = comparison_groups[comparison_index]
            title = f"{metric} · {statistic_label} Bias"
        x = np.arange(1, len(labels) + 1, dtype=float)
        widget = InteractivePlotWidget(background="w")
        widget.setMinimumSize(420, 280)
        widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        widget.point_selection.set_data(
            getattr(self, "data_point_edits", None), ("Wafer Statistics",),
        )
        widget._statistic_category_count = len(labels)
        plot = widget.getPlotItem()
        bottom = pg.AxisItem(orientation="bottom")
        bottom.setStyle(tickLength=0, showValues=False, tickFont=widget.font())
        bottom.setHeight(0)
        bottom.setPen(pg.mkPen("#30343b"))
        bottom.setTextPen(pg.mkPen("#30343b"))
        plot.setAxisItems({"bottom": bottom})
        plot.setLabel("bottom", "")
        plot.setLabel("left", title, color="#30343b")
        plot.setTitle(None)
        plot.showGrid(x=False, y=True, alpha=.16)
        heading = panel_title_label(f"<b>{escape(title)}</b>", base + 1)
        if plot_kind == "bias":
            side = QWidget()
            side.setFixedWidth(COMPARE_CONTROL_WIDTH)
        else:
            side = self.build_overlay_control(metric, comparisons, source)
        container = PlotPanel(heading, widget, side_widget=side)
        container.setFixedHeight(panel_height)

        primary_values = self.statistic_values(metric, statistic, primary_groups)
        base_color = (source["color"] if source is not None and self.selection.get("sources")
                      else LINE_COLOR)
        bar_definitions = []
        if plot_kind == "bias":
            compare_values = self.statistic_values(
                compare_metric, statistic, compare_groups
            )
            bar_definitions.append({
                "values": compare_values - primary_values,
                "color": self.BIAS_COLOR,
                "label": f"{statistic_label} Bias",
                "rows": self._paired_rows(primary_groups, compare_groups),
                "specification": None,
            })
        else:
            bar_definitions.append({
                "values": primary_values,
                "color": base_color,
                "label": title_name,
                "rows": [
                    tuple(np.asarray(group["source_positions"], dtype=int))
                    if group is not None else ()
                    for group in primary_groups
                ],
                "specification": None,
            })
            for index, (comparison, selected) in enumerate(
                    zip(comparisons, comparison_groups)):
                compare_source, compare_metric = self._comparison_series(
                    panel, comparison
                )
                values = self.statistic_values(
                    compare_metric, statistic, selected
                )
                bar_definitions.append({
                    "values": values,
                    "color": comparison_colours[index],
                    "label": self._legend_label(
                        compare_source, compare_metric
                    ),
                    "comparison_index": index,
                    "rows": [
                        tuple(np.asarray(group["source_positions"], dtype=int))
                        if group is not None else ()
                        for group in selected
                    ],
                    "specification": overlay_spec(
                        metric, compare_metric, primary_values, values,
                        ratio_limit=self.axis_ratio_limit(),
                        axis_mode=self.axis_mode_value(),
                    ),
                })
        offsets = (
            np.arange(len(bar_definitions))
            - (len(bar_definitions) - 1) / 2
        ) * self.BAR_STEP
        legend_columns = min(3, len(bar_definitions))
        legend = plot.addLegend(offset=None, colCount=legend_columns)
        legend.setLabelTextColor("#30343b")
        widget._statistic_bars = []
        all_statistics = []
        secondary_views = []
        by_view = {}
        for definition, offset in zip(bar_definitions, offsets):
            values = definition["values"]
            color = definition["color"]
            series_label = definition["label"]
            target = plot
            specification = definition["specification"]
            if (specification is not None
                    and specification["kind"] == "second-axis"):
                compare_source, compare_metric = self._comparison_series(
                    panel, comparisons[definition["comparison_index"]]
                )
                target = widget.add_secondary_axis(
                    self._legend_label(
                        compare_source,
                        self._axis_label(
                            compare_metric, specification["secondary_unit"]
                        ),
                    ),
                    color,
                )
                secondary_views.append(target)
            if self.plot_type == "line":
                item = pg.PlotDataItem(x, values, connect="finite", pen=pg.mkPen(color, width=TREND_LINE_WIDTH),
                                       symbol="o", symbolSize=TREND_MARKER_SIZE, symbolBrush=color, symbolPen=None)
                target.addItem(item)
                item.opts["name"] = series_label
                attach_point_hover(item, labels,
                                   tip=lambda _x, value, wafer: f"{wafer}\nValue: {value:.12g}")
                widget.set_point_rows(item.scatter, definition["rows"])
            else:
                finite = np.isfinite(values)
                item = _StatisticBars(x=x[finite] + offset, height=values[finite],
                                      width=self.BAR_WIDTH, brush=pg.mkBrush(color), pen=pg.mkPen(color))
                target.addItem(item)
                widget.set_point_rows(item, tuple(rows for rows, valid in zip(definition["rows"], finite) if valid))
                item._statistic_bases = x[finite]
                item._statistic_offset = float(offset)
                item.show_values(self.show_bar_values.isChecked())
                widget._statistic_bars.append(item)
            legend.addItem(item, series_label)
            all_statistics.append((series_label, values))
            view = widget.getViewBox() if target is plot else target
            by_view.setdefault(view, []).append(values)
            zero = pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen(
                color, width=1, style=Qt.PenStyle.DotLine))
            target.addItem(zero, ignoreBounds=True)
        place_legend_above_frame(widget, columns=legend_columns, preserve_frame_width=True)
        plain_y_axes(widget, self.plot_decimals)
        wafers, bases, combined = self._bar_caption_spans(primary_groups, comparison_groups, x)
        widget.group_boundaries = widget.add_vertical_boundaries(
            [start for start, _, _ in bases[1:]], pg.mkPen("#000000", width=2, style=Qt.PenStyle.DashLine))
        widget._statistic_caption_axes = {}
        for row, (kind, spans) in enumerate(zip(("wafer", "base", "combined"), (wafers, bases, combined)), 4):
            if spans:
                widget._statistic_caption_axes[kind] = self._add_caption_axis(
                    widget, spans, row, optional_fields=row == 4, show_boundaries=True)
        left = plot.getAxis("left")
        left_width = QFontMetrics(widget.font()).horizontalAdvance("-0." + "0" * self.plot_decimals + "e-00") + 34
        left.setWidth(left_width)
        if secondary_views:
            left.setPen(pg.mkPen(base_color))
            left.setTextPen(pg.mkPen(base_color))
            left.setLabel(title, color=base_color)
        set_plot_statistics(widget, all_statistics, True)
        view = plot.getViewBox()
        view.setMouseMode(pg.ViewBox.RectMode)
        view.setXRange(.4, len(labels) + .6, padding=0)
        view.enableAutoRange(axis=pg.ViewBox.YAxis)
        if widget._statistic_bars:
            view.sigResized.connect(lambda *_args, target=widget: self._sync_statistic_bar_geometry(target))
            view.sigXRangeChanged.connect(lambda *_args, target=widget: self._sync_statistic_bar_geometry(target))
        for secondary in secondary_views:
            secondary.setMouseMode(pg.ViewBox.RectMode)
            secondary.setXLink(view)
            secondary.enableAutoRange(axis=pg.ViewBox.YAxis)
        if widget._statistic_bars and self.zoom_bar_y_axis and plot_kind != "bias":
            for target, axis in zip((view, *secondary_views), (left, *widget.secondary_axes)):
                limits = wafer_bar_zoom_range(by_view[target])
                if limits is not None:
                    axis.setLabel(axis.labelText + ZOOMED_Y_AXIS_SUFFIX)
                    axis.value_decimals = None
                    target.setLimits(yMin=limits[0], yMax=limits[1])
                    target.setYRange(*limits, padding=0)
        widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        grid.add_panel(container)
        self.plot_widgets.append(widget)
        self.panel_hosts.append(container)
        if widget._statistic_bars:
            timer = QTimer(widget, interval=0, singleShot=True)
            timer.timeout.connect(lambda target=widget: self._sync_statistic_bar_geometry(target))
            timer.start()
            widget._bar_sync_timer = timer

    def _sync_statistic_bar_geometry(self, widget):
        """Keep bar width and centre spacing fixed in screen pixels."""
        view = widget.getViewBox()
        width = float(view.sceneBoundingRect().width())
        low, high = view.viewRange()[0]
        if width <= 1 or high <= low:
            return
        per_unit = width / (high - low)
        bar_width = self.BAR_WIDTH_PIXELS / per_unit
        bar_step = self.BAR_STEP_PIXELS / per_unit
        for bar in getattr(widget, "_statistic_bars", ()):
            offset = getattr(bar, "_statistic_offset", 0.0)
            bases = getattr(bar, "_statistic_bases", None)
            centers = bases + offset * bar_step
            mask = widget.point_selection.masks.get(bar)
            if mask is not None:
                _, values, hidden, remaining = mask
                widget.point_selection.masks[bar] = centers, values, hidden, remaining
                centers = np.delete(centers, sorted(hidden))
            bar.setOpts(x=centers, width=bar_width)

    def expand_layout(self, *_args):
        if self.plot_host is None or not self.plot_widgets:
            return
        count = max((getattr(widget, "_statistic_category_count", 1)
                     for widget in self.plot_widgets), default=1)
        expanded = self.expand_wafer_ids.isChecked()
        wafer_width = self.wafer_width.value()
        widths = []
        for host, widget in zip(self.panel_hosts, self.plot_widgets):
            width = 420
            if expanded:
                if wafer_width:
                    width = self._fitted_wafer_plot_width(width) + wafer_width * count
                else:
                    width = max(width, min(1800, 80 * count))
            widget.setMinimumWidth(width)
            host.setMinimumWidth(width + COMPARE_CONTROL_WIDTH + 4 if expanded else 0)
            host.layout().invalidate()
            host.layout().activate()
            if host in self.plot_host.panels:
                widths.append(host.minimumWidth())
        self._expand_grid_width(widths)

    def _finish_interactive(self, grid, previous_scroll, geometry, panels, finished):
        super()._finish_interactive(
            grid, previous_scroll, geometry, panels, finished
        )
        if self.plot_host is not grid:
            return
        right_count = max((len(widget.secondary_axes) for widget in self.plot_widgets), default=0)
        for widget in self.plot_widgets:
            width = QFontMetrics(widget.font()).horizontalAdvance("-0." + "0" * self.plot_decimals + "e-00") + 34
            layout = widget.getPlotItem().layout
            for index in range(right_count):
                layout.setColumnFixedWidth(2 + index, width)
                if index < len(widget.secondary_axes):
                    widget.secondary_axes[index].setWidth(width)
        for splitter in self.plot_host.row_splitters:
            for index in range(splitter.count()):
                splitter.setStretchFactor(index, 1)
            splitter.setSizes([1] * splitter.count())

    def export_plot_data(self):
        from .analysis_export import _series

        plots = []
        lines = self.plot_type == "line"
        groups = self.view_groups or self.groups
        for panel in self.display_panel_specs():
            metric, source, statistic = panel["metric"], panel["source"], panel["statistic"]
            labels, primary_groups, comparison_groups = self._aligned_panel(panel, metric, groups)
            series = []
            x = np.arange(1, len(labels) + 1) if lines else labels
            metadata = {"Wafer": labels} if lines else {}
            plot_kind = panel.get("plot_kind", "statistic")
            if plot_kind == "bias":
                comparison_index = panel["comparison_index"]
                compare_source, compare_metric = self._comparison_series(
                    panel, panel["comparison"]
                )
                compare_groups = comparison_groups[comparison_index]
                primary_values = self.statistic_values(
                    metric, statistic, primary_groups
                )
                compare_values = self.statistic_values(
                    compare_metric, statistic, compare_groups
                )
                title = f"{metric} · {panel['statistic_label']} Bias"
                series.append(dict(_series(
                    title, x, compare_values - primary_values,
                    line=lines, markers=lines, **metadata,
                ), color=self.BIAS_COLOR))
                y_column = "Bias"
            else:
                primary_color = (
                    source["color"]
                    if source is not None and self.selection.get("sources")
                    else LINE_COLOR
                )
                candidates = [(
                    source, metric, primary_groups, primary_color
                )]
                colours = self._comparison_colours(panel)
                for index, (comparison, selected) in enumerate(
                        zip(panel.get("comparisons", ()), comparison_groups)):
                    owner, name = self._comparison_series(panel, comparison)
                    candidates.append((
                        owner, name, selected,
                        colours[index],
                    ))
                for owner, name, selected, color in candidates:
                    values = self.statistic_values(name, statistic, selected)
                    series.append(dict(_series(
                        self._legend_label(owner, name), x, values,
                        line=lines, markers=lines, **metadata,
                    ), color=color))
                title = f"{metric} · {panel['statistic_label']}"
                y_column = statistic.title()
            plots.append({"sheet": "Wafer Mean and Sigma", "title": title,
                          "kind": self.plot_type, "x": "Wafer", "y": y_column,
                          "series": series})
            if lines:
                plots[-1]["labels"] = labels
            elif self.zoom_bar_y_axis and plot_kind != "bias":
                limits = wafer_bar_zoom_range([entry["data"]["Y"] for entry in series])
                if limits is not None:
                    plots[-1].update(y=y_column + ZOOMED_Y_AXIS_SUFFIX, y_limits=limits)
        return plots

    def build_export_figure(self, panels, groups):
        columns = min(2, len(panels))
        rows = ceil(len(panels) / columns)
        base = int(self.font_size.currentText())
        width, height = self.base_size
        height = max(height, rows * 390 + 30)
        self.figure.clear()
        self.figure.set_size_inches(width / 100, height / 100, forward=False)
        axes = self.figure.subplots(rows, columns, squeeze=False)
        captions = []
        max_secondary = 0
        for axis, panel in zip(axes.flat, panels):
            metric, source, statistic = panel["metric"], panel["source"], panel["statistic"]
            labels, primary_groups, comparison_groups = self._aligned_panel(panel, metric, groups)
            x = np.arange(len(labels), dtype=float)
            plot_kind = panel.get("plot_kind", "statistic")
            if plot_kind == "bias":
                comparison_index = panel["comparison_index"]
                compare_source, compare_metric = self._comparison_series(
                    panel, panel["comparison"]
                )
                compare_groups = comparison_groups[comparison_index]
                values = (
                    self.statistic_values(
                        compare_metric, statistic, compare_groups
                    )
                    - self.statistic_values(
                        metric, statistic, primary_groups
                    )
                )
                title = (
                    f"{panel['statistic_label']} Bias · "
                    f"{self._legend_label(compare_source, compare_metric)} − "
                    f"{self._legend_label(source, metric)}"
                )
                bars = [(title, values, self.BIAS_COLOR)]
            else:
                primary_color = (
                    source["color"]
                    if source is not None and self.selection.get("sources")
                    else LINE_COLOR
                )
                bars = [(
                    self._legend_label(source, metric),
                    self.statistic_values(metric, statistic, primary_groups),
                    primary_color,
                )]
                colours = self._comparison_colours(panel)
                for index, (comparison, selected) in enumerate(
                        zip(panel.get("comparisons", ()), comparison_groups)):
                    owner, name = self._comparison_series(panel, comparison)
                    bars.append((
                        self._legend_label(owner, name),
                        self.statistic_values(name, statistic, selected),
                        colours[index],
                    ))
                title = (
                    f"{self._legend_label(source, metric)} · "
                    f"{panel['statistic_label']}"
                )
            offsets = (
                np.arange(len(bars)) - (len(bars) - 1) / 2
            ) * self.BAR_STEP
            handles, secondary_axes = [], []
            by_axis = {}
            for index, ((label, values, color), offset) in enumerate(zip(bars, offsets)):
                target = axis
                if index > 0:
                    _source, compare_metric = self._comparison_series(panel, panel["comparisons"][index - 1])
                    spec = overlay_spec(metric, compare_metric, bars[0][1], values,
                                        ratio_limit=self.axis_ratio_limit(), axis_mode=self.axis_mode_value())
                    if spec["kind"] == "second-axis":
                        target = axis.twinx()
                        target.spines.right.set_position(("axes", 1 + .12 * len(secondary_axes)))
                        target.set_ylabel(label, color=color, fontsize=max(7, base - 1))
                        target.tick_params(axis="y", colors=color)
                        secondary_axes.append(target)
                if self.plot_type == "line":
                    handle, = target.plot(x, values, color=color, label=label, marker="o",
                                          linewidth=TREND_LINE_WIDTH, markersize=TREND_MARKER_SIZE)
                else:
                    handle = target.bar(x + offset, np.nan_to_num(values, nan=0.0),
                                        width=self.BAR_WIDTH, color=color, label=label)
                    if self.show_bar_values.isChecked():
                        target.bar_label(handle, labels=[f"{value:.8g}" if np.isfinite(value) else "" for value in values],
                                         color=color, fontsize=max(6, base - 2), padding=2)
                handles.append(handle)
                by_axis.setdefault(target, []).append(values)
            max_secondary = max(max_secondary, len(secondary_axes))
            axis.set_title(title, fontsize=base + 1, fontweight="semibold")
            axis.set_ylabel(title, fontsize=max(7, base - 1))
            zoom = self.plot_type == "bar" and self.zoom_bar_y_axis and plot_kind != "bias"
            for target, values in by_axis.items():
                limits = wafer_bar_zoom_range(values) if zoom else None
                plain_matplotlib_y(target, None if limits is not None else self.plot_decimals)
                if limits is not None:
                    target.set_ylim(*limits)
                    target.yaxis.label.set_text(target.get_ylabel() + ZOOMED_Y_AXIS_SUFFIX)
            axis.set_xticks([])
            axis.tick_params(axis="x", bottom=False, labelbottom=False)
            axis.grid(axis="y", color="#d6d8dc", linewidth=.7)
            axis.set_axisbelow(True)
            if len(bars) > 1:
                axis.legend(handles=handles, fontsize=max(6, base - 2), frameon=False,
                            ncol=min(3, len(bars)))
            spans = self._bar_caption_spans(primary_groups, comparison_groups, x)
            captions.append((axis, spans))
            if any(spans):
                axis.set_xlim(-.6, len(labels) - .4)
            for start, _, _ in spans[1][1:]:
                axis.axvline(start, color="#000000", linestyle="--", linewidth=2, zorder=0)
            for spine in axis.spines.values():
                spine.set_color("#c9ccd1")
        for axis in axes.flat[len(panels):]:
            axis.set_axis_off()
        has_captions = any(any(layers) for _, layers in captions)
        self.figure.subplots_adjust(left=.07, right=.91 if max_secondary else .98,
                                    top=.94, bottom=.21 if has_captions else .12,
                                    hspace=.52 if has_captions else .34,
                                    wspace=.36 if max_secondary else .2)
        for axis, layers in captions:
            offset = base + 8
            for layer, spans in enumerate(layers):
                if spans:
                    self._add_export_caption_row(axis, spans, offset, base, wafer=layer == 0)
                    offset += (base + 3) * max(label.count("\n") + 1 for _, _, label in spans) + 5
