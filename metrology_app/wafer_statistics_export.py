"""Numbered Wafer Mean / Sigma reports for Excel and export preview."""
from math import ceil

import numpy as np
import pandas as pd
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.chart.series import SeriesLabel
from openpyxl.utils import get_column_letter, quote_sheetname

from .analysis_export import _series
from .excel_export import (
    CHART_HORIZONTAL_GAP_CM, CHART_VERTICAL_GAP_CM, EXCEL_SCREEN_DPI, PANEL_HEIGHT_CM, TREND_WIDTH_CM,
    _fill_title, _match_chart_margins, _row_top_cm, _wafer_label, _write_frame,
    captions_with_x_limits, chart_limits, identity_captions, plot_scale, stage_suffix, style_native_series,
    wafer_source_ranges,
)
from .trend import ZOOMED_Y_AXIS_SUFFIX, wafer_bar_zoom_range


SHEET_TITLE = 'Wafer Mean Sigma'
MEASURES = ('Reference Mean', 'Raw Mean', 'Reference Sigma', 'Raw Sigma', 'Mean Bias', 'Sigma Bias')
BAR_WIDTH_PX = 20
BAR_OVERLAP = -25
MAX_BAR_GAP = 500  # Native Excel gap width, in percent of a single bar.
PANELS = (
    ('Wafer Mean', (0, 1)),
    ('Wafer Sigma', (2, 3)),
    ('Wafer Mean Bias', (4,)),
    ('Wafer Sigma Bias', (5,)),
)


def statistics_index(result, *, trend_order=False):
    if result.parameter_names:
        try:
            group_order = trend_order and result.group_plan.state['trend_order'] == 'groups'
            return result.wafer_statistics_index(group_order=group_order)
        except ValueError:  # A source without Wafer IDs has no measurement groups.
            pass
    return []


def parameter_values(result, parameter, index):
    ref_mean, ref_sigma, raw_mean, raw_sigma = np.asarray(
        list(result.wafer_series_statistics(parameter, [rows for _, _, rows in index])),
        dtype=float).reshape(-1, 4).T
    return (ref_mean, raw_mean, ref_sigma, raw_sigma, raw_mean - ref_mean, raw_sigma - ref_sigma)


def statistics_width(count, width_cm=None, *, bars=False):
    # Leave room for the widest row number plus a gap at Trend's chart font size.
    label_pixels = 8 * (len(str(count)) + 1)
    minimum = 4 + count * label_pixels * 2.54 / EXCEL_SCREEN_DPI
    if bars:
        # Two side-by-side bars and their gaps need space even for short labels.
        category_pixels = BAR_WIDTH_PX * (2 - BAR_OVERLAP / 100) + 12
        minimum = max(minimum, sum(_match_chart_margins(TREND_WIDTH_CM))
                      + count * category_pixels * 2.54 / EXCEL_SCREEN_DPI)
    return max(TREND_WIDTH_CM if width_cm is None else width_cm, minimum)


def statistics_captions(result, index, sheet=None):
    if not result.group_plan.enabled:
        return []
    labels = [group for _, group, _ in index]
    return identity_captions(sheet, 2, labels, labels, 3, limit=None, role='group')


def statistics_plot(parameter, panel, values, options, width_cm=None, *, captions=()):
    label, columns = PANELS[panel]
    bars = options.get('plot_type', 'bar') == 'bar'
    bias = len(columns) == 1
    raw_label = options.get('raw_legend') or 'Raw Data'
    ref_label = 'Reference (Ref)' if raw_label.casefold() == 'reference' else 'Reference'
    names = ('Raw − Ref',) if bias else (ref_label, raw_label)
    colors = ('6B7280',) if bias else ('ED7D31', '5B9BD5')
    count = len(values[0])
    rows = np.arange(1, count + 1)
    data = [values[column] for column in columns]
    zoom = bars and not bias and options.get('zoom_bar_y_axis')
    limits = wafer_bar_zoom_range(data) if zoom else None
    ylabel = label + ZOOMED_Y_AXIS_SUFFIX if limits else label
    if limits is None and (bias or bars):
        bounds = plot_scale(np.concatenate(([0.], *data)), symmetric=bias)
        if bounds is not None:
            lower, upper, _step = bounds
            limits = (0. if bars and not bias and all(not np.any(series < 0) for series in data) else lower, upper)
    ticks = rows - int(bars)
    tick_labels = list(map(str, rows))
    width = statistics_width(count, width_cm, bars=bars)
    plot = dict(title=f'{parameter} · {label}', x='Row', y=ylabel, width_cm=width,
                kind='bar' if bars else 'line', y_limits=limits,
                x_ticks=ticks, x_tick_labels=tick_labels, show_all_x_ticks=True,
                series=[dict(_series(name, rows, series), color=color) for name, series, color in zip(names, data, colors)])
    if bars:
        plot_px = (width - sum(_match_chart_margins(width))) * EXCEL_SCREEN_DPI / 2.54
        # Excel caps the gap. Use empty category slots at both ends of a sparse
        # chart so its actual bars stay centred without filling the whole frame.
        max_slot_px = BAR_WIDTH_PX * (1 + MAX_BAR_GAP / 100)
        padding = max(0, ceil((plot_px / max_slot_px - count) / 2))
        slots = count + 2 * padding
        overlap = BAR_OVERLAP if len(data) > 1 else 0
        group_units = 1 + (len(data) - 1) * (1 - overlap / 100)
        gap = min(MAX_BAR_GAP, max(0, round(100 * (plot_px / slots / BAR_WIDTH_PX - group_units))))
        bar_width = 1 / (group_units + gap / 100)
        plot.update(bar_width=bar_width, bar_step=bar_width * (1 - overlap / 100),
                    bar_gap=gap, bar_overlap=overlap, category_padding=padding,
                    x_limits=(-.5 - padding, count - .5 + padding), align_match_frame=True)
        if captions and padding:
            captions = captions_with_x_limits(captions, count, (.5 - padding, count + .5 + padding))
    if captions:
        plot['sequence'] = dict(x=ticks, limits=plot.get('x_limits', (ticks[0] - .5, ticks[-1] + .5)),
                                ticks=list(zip(ticks, tick_labels)), captions=captions,
                                captions_are_display=True)
    return plot


def _padded_category_range(sheet, column, last, padding, source):
    # A native Excel multi-area reference keeps the real cells editable. The
    # two empty ranges add category positions without inserting worksheet data.
    before = Reference(sheet, min_col=column, min_row=last + 1, max_row=last + padding)
    after = Reference(sheet, min_col=column, min_row=last + padding + 1, max_row=last + 2 * padding)
    return f'({before},{source},{after})'


def write_statistics_sheet(sheet, result, original, index, options, *, native, images, width_cm):
    """One table per stage; each of the four panels references its numeric columns."""
    from .export_rendering import embed_plot

    _fill_title(sheet)
    frame = pd.DataFrame({'Row': range(1, len(index) + 1), 'Wafer': [_wafer_label(item[0]) for item in index],
                          'Group': [item[1] for item in index]})
    statistics = {}
    for parameter in result.parameter_names:
        values = statistics[parameter] = parameter_values(result, parameter, index)
        for measure, series in zip(MEASURES, values):
            frame[f'{parameter} {measure}'] = series
    _write_frame(sheet, frame)
    for position, parameter in enumerate(statistics):
        start_column = 4 + position * len(MEASURES)
        columns = [get_column_letter(start_column + offset) for offset in range(4)]
        for row, (_wafer, _group, rows) in enumerate(index, start=2):
            ref, raw = wafer_source_ranges(original, parameter, rows)
            formulas = (f'=AVERAGE({ref})', f'=AVERAGE({raw})', f'=_xlfn.STDEV.P({ref})', f'=_xlfn.STDEV.P({raw})',
                        f'={columns[1]}{row}-{columns[0]}{row}', f'={columns[3]}{row}-{columns[2]}{row}')
            for offset, formula in enumerate(formulas):
                sheet.cell(row, start_column + offset, formula)
    captions = statistics_captions(result, index, sheet)
    row_ticks = [(row, str(row), f'{quote_sheetname(sheet.title)}!$A${row + 1}')
                 for row in range(1, len(index) + 1)]
    bars = options.get('plot_type', 'bar') == 'bar'
    width = statistics_width(len(index), width_cm, bars=bars)
    top_cm = _row_top_cm(sheet, 5)
    column_step = width + CHART_HORIZONTAL_GAP_CM
    row_step = PANEL_HEIGHT_CM + CHART_VERTICAL_GAP_CM
    for position, (parameter, values) in enumerate(statistics.items()):
        for panel, (_label, columns) in enumerate(PANELS):
            plot = statistics_plot(parameter, panel, values, options, width, captions=captions)
            position_cm = ((panel % 2) * column_step, top_cm + (2 * position + panel // 2) * row_step)
            if not native:
                embed_plot(sheet, plot, 'A5', plot['title'] + stage_suffix(result.result_mode), images,
                           position_cm=position_cm)
                continue
            chart = BarChart() if plot['kind'] == 'bar' else LineChart()
            chart.width, chart.height = width, PANEL_HEIGHT_CM
            # The linked axis drawing places Row below the numbers.
            chart.title, chart.y_axis.title = plot['title'], plot['y']
            chart.y_axis.crossBetween = 'between'
            chart.x_axis.tickLblSkip = chart.x_axis.tickMarkSkip = 1
            chart._identity_captions = plot.get('sequence', {}).get('captions', ())
            chart._identity_axis_overlay = True
            chart._identity_axis_ticks = row_ticks
            padding = plot.get('category_padding', 0)
            chart._identity_axis_range = (.5 - padding, len(index) + .5 + padding)
            chart._identity_axis_title = plot['x']
            chart._identity_keep_all_ticks = True
            if isinstance(chart, BarChart):
                chart.grouping = 'clustered'
                chart.overlap = plot['bar_overlap']
                chart.gapWidth = plot['bar_gap']
            last = len(index) + 1
            for offset, series in zip(columns, plot['series']):
                column = 4 + position * len(MEASURES) + offset
                chart.add_data(Reference(sheet, min_col=column, min_row=2, max_row=last))
                item = chart.series[-1]
                item.tx = SeriesLabel(v=series['name'])
                if isinstance(chart, BarChart):
                    item.graphicalProperties.solidFill = series['color']
                    item.graphicalProperties.line.noFill = True
                    if padding:
                        item.val.numRef.f = _padded_category_range(sheet, column, last, padding, item.val.numRef.f)
                else:
                    style_native_series(item, 0, color=series['color'])
            chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=last))
            if padding:
                for item in chart.series:
                    item.cat.numRef.f = _padded_category_range(sheet, 1, last, padding, item.cat.numRef.f)
            limits = plot['y_limits']
            if limits is None:
                chart_limits(chart, np.concatenate([values[column] for column in columns]))
            else:
                chart_limits(chart, limits)
                chart.y_axis.scaling.min, chart.y_axis.scaling.max = limits
            chart._export_position_cm = position_cm
            sheet.add_chart(chart, 'A5')
