"""Prepare chart data for the interactive preview from the detached export report."""
from functools import cache, partial
from typing import NamedTuple, Callable

import numpy as np
import pandas as pd

from .analysis_export import _series, report_plot_layout, resize_report_trend
from .excel_export import (DYNAMIC_WIDTH_CM, MARKER_HEADROOM, MATCH_WIDTH_CM, PANEL_HEIGHT_CM, PARAMETER_PLOT_TOP,
                           RSQ_HEIGHT_CM, RSQ_MATPLOTLIB_HEIGHT_CM, WAFER_MAP_CELL_HEIGHT_CM,
                           _parameter_data, evaluate_pmish, original_trend_layout, percent_bias,
                           parameter_footer, sequence_export_layout, sequence_layout,
                           fullmap_axis_data, fullmap_trend_plot, identity_captions,
                           native_match_tick_indices, native_match_x_limits, parameter_plot_bottom_cm, plot_scale, rsq_plot)
from .native_chart_labels import NATIVE_PLOT_TOP, footer_geometry


class PreviewChart(NamedTuple):
    label: str
    resizable: bool
    render: Callable
    bias_percent: bool = False
    row: int = 0
    column: int = 0
    is_picture: bool = False
    height_cm: float = PANEL_HEIGHT_CM
    width_hint_cm: float = 25.
    is_match: bool = False


def _matching_plot(result, workbook, parameter, labels, order, show_wafer, key, panel, native, width_cm):
    data = _parameter_data(result, parameter, key, labels, order=order)
    if data.empty:
        return None
    layout = None
    if panel != 'Match':
        original_layout = None
        if order == 'original' or width_cm is None:
            panel_widths = None
            if width_cm is None and result.group_plan.enabled:
                grouped = _parameter_data(result, parameter, labels=labels)
                shared_width = sequence_layout(grouped['Group label'], name='Group')['width']
                panel_widths = (shared_width, shared_width)
            original_data = data if order == 'original' else _parameter_data(result, parameter, labels=labels, order='original')
            original_layout = original_trend_layout(original_data, panel_widths=panel_widths, width_cm=width_cm)
        if order == 'original':
            layout = original_layout
        else:
            if order == 'group':
                data = data.assign(**{'Show wafer': show_wafer})
            captions = parameter_footer(None, 0, data, {}, order)
            minimum = original_layout['native_width' if native else 'width'] if original_layout is not None else 0.
            layout = sequence_export_layout(data, mode=order, captions=captions, width_cm=width_cm,
                                            minimum_width_cm=minimum)
            if native:
                layout = dict(layout, x=np.arange(1, len(data) + 1), limits=(.5, len(data) + .5),
                              captions=layout['native_captions'])
    mapping = next((item for item in workbook.mappings if item.name == parameter), None)
    card = result.group_card(parameter, key) if key != 'all' else None
    if card is None:
        card = result.card(parameter)
    raw, reference = data['Raw'].to_numpy(float), data['Reference'].to_numpy(float)
    if panel == 'Match':
        valid = np.isfinite(raw) & np.isfinite(reference)
        series = [dict(_series(workbook.match_type, raw[valid], reference[valid], line=False), color='4F8BD6')]
        notes = ''
        if valid.any() and card is not None and np.isfinite(card.slope) and np.isfinite(card.intercept):
            ends = np.array([raw[valid].min(), raw[valid].max()])
            series.append(dict(_series('Fit', ends, card.slope * ends + card.intercept, markers=False), color='E09F3E'))
            notes = f'y = {card.slope:.6g}x {card.intercept:+.6g}   R² = {card.r_squared:.6g}'
        plot = dict(title=parameter, x='PMISH', y=workbook.match_type, notes=notes,
                    series=series, width_cm=MATCH_WIDTH_CM if width_cm is None else width_cm,
                    legend=False)
        if native and valid.any():
            plot.update(x_limits=plot_scale(raw[valid], tight=True)[:2],
                        y_limits=plot_scale(reference[valid], headroom=MARKER_HEADROOM)[:2],
                        x_grid=False)
        return plot

    rows = np.arange(1, len(data) + 1)
    evaluated = evaluate_pmish(raw, card, result.result_mode)
    plot = dict(title=parameter, x='Die Seq', y=parameter, dies=data['Die Seq'].tolist(),
                sequence=layout, width_cm=layout['native_width' if native else 'width'],
                align_match_frame=True)
    if native:
        limits = native_match_x_limits(len(data), plot['width_cm'])
        ticks = native_match_tick_indices(len(data), plot['width_cm'], limits, multi_level=order != 'original')
        plot.update(x_limits=limits, x_ticks=[(index + 1, plot['dies'][index]) for index in ticks],
                    x_grid=False, frame_height=footer_geometry(layout.get('captions', ()))[0] - NATIVE_PLOT_TOP)
    else:
        plot['frame_height'] = PARAMETER_PLOT_TOP - parameter_plot_bottom_cm(layout) / PANEL_HEIGHT_CM
    if panel == 'Trend':
        pmish_label = 'PMISH+Card' if native and result.result_mode.lower() != 'final' else 'PMISH'
        plot['series'] = [dict(_series(pmish_label, rows, evaluated), color='5B9BD5'),
                          dict(_series(workbook.match_type, rows, reference), color='ED7D31', reference=True)]
    else:
        values = evaluated - reference
        if panel == 'Bias %':
            values = percent_bias(values, reference)
        unit = mapping.effective_unit if mapping else ''
        ylabel = f'Bias ({unit})' if panel == 'Bias' and unit and unit != '1' else panel
        guides = [] if native else [(0., '#8A8F98')]
        if panel == 'Bias' and mapping and mapping.show_bias_limit and mapping.bias_limit is not None:
            limit = abs(float(mapping.bias_limit))
            guides += [(-limit, '#DC2626'), (limit, '#DC2626')]
        plot.update(title=panel, y=ylabel, series=[dict(_series(panel, rows, values), color='4F8BD6')],
                    guides=guides, symmetric=True, legend=False)
    return plot


def _report_plot(plot, width_cm):
    plot = resize_report_trend(plot, width_cm)
    sequence, width = report_plot_layout(plot)
    return dict(plot, sequence=sequence, width_cm=width)


def _fullmap_plot(frame, parameter, plot_labels, width_cm):
    captions, dies, keys = fullmap_axis_data(frame, plot_labels)
    footer = identity_captions(None, 2, captions, keys, 1, limit=4)
    values = pd.to_numeric(frame[parameter], errors='coerce').to_numpy(float)
    return _report_plot(fullmap_trend_plot(parameter, values, captions, dies, footer), width_cm)


def _rsq_preview(result, parameter, _width_cm):
    try:
        summary = result.wafer_summary(parameter)
    except ValueError:
        return None
    return _report_plot(rsq_plot(parameter, summary), None) if len(summary) else None


def _wafer_statistics_charts(result, index, options):
    from .wafer_statistics_export import PANELS, parameter_values, statistics_captions, statistics_plot, statistics_width

    captions = statistics_captions(result, index)
    default_width = statistics_width(len(index), bars=options.get('plot_type', 'bar') == 'bar')

    @cache
    def values(parameter):
        return parameter_values(result, parameter, index)

    def render(parameter, panel, width_cm):
        return statistics_plot(parameter, panel, values(parameter), options, width_cm, captions=captions)

    return [PreviewChart(f'{parameter} · {label}', True, partial(render, parameter, panel),
                         row=2 * row + panel // 2, column=panel % 2, width_hint_cm=default_width)
            for row, parameter in enumerate(result.parameter_names)
            for panel, (label, _) in enumerate(PANELS)]


def _picture_charts(pictures, shapes=None):
    rows = max((shape[0] for shape in (shapes or {}).values()), default=1)
    return [PreviewChart(title, False, lambda _width, png=contents: png, is_picture=True,
                         height_cm=max(1, rows) * WAFER_MAP_CELL_HEIGHT_CM)
            for title, contents, _note in pictures]


def _dynamic_charts(report, *, native):
    plots = [dict(plot, width_cm=DYNAMIC_WIDTH_CM, legend=not native) for plot in report['plots']]
    charts = [PreviewChart(plot['title'], False, partial(_report_plot, plot)) for plot in plots]
    if plots:
        dies = list(dict.fromkeys(die for plot in plots for series in plot['series'] for die in series['data']['X']))
        series = [_series(item['name'], dies, item['data'].set_index('X')['Y'].reindex(dies).to_numpy(float))
                  for plot in plots for item in plot['series']]
        summary = dict(plots[0], title='3 Sigma Summary', series=series, legend=True)
        charts.append(PreviewChart(summary['title'], False, partial(_report_plot, summary), column=1))
    return charts


def _report_charts(plots, *, native):
    charts = []
    for row, plot in enumerate(plots):
        secondary = {}
        for series in plot['series']:
            if series.get('secondary'):
                label = series.get('axis_label', series.get('unit', 'Secondary axis'))
                secondary.setdefault(label, []).append(series)
        if native and len(secondary) > 1:
            primary = [series for series in plot['series'] if not series.get('secondary')]
            panels = [dict(plot, title=f"{plot['title']} / {label}", series=primary + series)
                      for label, series in secondary.items()]
        else:
            panels = [plot]
        charts.extend(PreviewChart(panel['title'], panel['sheet'] == 'Trend', partial(_report_plot, panel),
                                   row=row, column=column) for column, panel in enumerate(panels))
    return charts


def preview_charts(sheets, *, plot_labels=None, native=True):
    previews = {}
    for name, (kind, source) in sheets.items():
        charts = []
        if kind == 'match':
            workbook, result, order, show_wafer, key = source
            for row, parameter in enumerate(result.parameter_names):
                for panel in ('Trend', 'Bias', 'Bias %', 'Match'):
                    charts.append(PreviewChart(
                        f'{parameter} · {panel}', panel != 'Match',
                        partial(_matching_plot, result, workbook, parameter, plot_labels,
                                order, show_wafer, key, panel, native), bias_percent=panel == 'Bias %',
                        row=row, column=int(panel != 'Match'), width_hint_cm=MATCH_WIDTH_CM if panel == 'Match' else 25.,
                        is_match=panel == 'Match'))
        elif kind == 'rsq':
            charts.extend(PreviewChart(f'{parameter} R² by Wafer', False,
                                       partial(_rsq_preview, source, parameter),
                                       height_cm=RSQ_HEIGHT_CM if native else RSQ_MATPLOTLIB_HEIGHT_CM,
                                       width_hint_cm=18.)
                          for parameter in source.parameter_names)
        elif kind == 'wafer_statistics':
            charts.extend(_wafer_statistics_charts(*source))
        elif kind == 'plots':
            charts.extend(_report_charts(source, native=native))
        elif kind == 'dynamic':
            charts.extend(_dynamic_charts(source, native=native))
        elif kind == 'pictures':
            charts.extend(_picture_charts(*source))
        elif kind == 'fullmap':
            frame, parameters, labels, pictures, include_trends, shapes = source
            if include_trends and not frame.empty:
                charts.extend(PreviewChart(f'{parameter} · Trend', True,
                                           partial(_fullmap_plot, frame, parameter, labels))
                              for parameter in dict.fromkeys(parameters) if parameter in frame)
            charts.extend(chart._replace(column=1 if chart.label.startswith('Wafer Map') else 2)
                          for chart in _picture_charts(pictures, shapes)
                          if chart.label.startswith(('Wafer Map', 'Radius')))
        if charts:
            previews[name] = charts
    return previews
