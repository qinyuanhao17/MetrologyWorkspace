"""Prepare chart data for the interactive preview from the detached export report."""
from functools import cache, partial
from typing import NamedTuple, Callable

import numpy as np
import pandas as pd

from .analysis_export import _series, report_plot_layout, resize_report_trend
from .excel_export import (DYNAMIC_WIDTH_CM, MARKER_HEADROOM, MATCH_WIDTH_CM, PANEL_HEIGHT_CM, PARAMETER_PLOT_TOP,
                           RSQ_HEIGHT_CM, RSQ_MATPLOTLIB_HEIGHT_CM, WAFER_MAP_CELL_HEIGHT_CM,
                           _parameter_data, matching_trend_layout, percent_bias,
                           parameter_footer, sequence_layout,
                           fullmap_axis_data, fullmap_trend_plot, identity_captions,
                           parameter_plot_bottom_cm, plot_scale, rsq_plot)
from .native_chart_labels import NATIVE_PLOT_TOP, footer_geometry
from .matching import bias_unit
from .matching.scatter import scatter_series, scatter_color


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


def _matching_plot(result, workbook, parameter, labels, order, show_wafer, key, panel, native, width_cm, *, multi=False):
    data = _parameter_data(result, parameter, key, labels, order=order)
    if data.empty:
        return None
    layout = None
    if panel != 'Match':
        mode = 'die' if order == 'original' else order
        if mode == 'group' and show_wafer is not None:
            data = data.assign(**{'Show wafer': show_wafer})
        if data.attrs.get('mark2'):
            mode = 'mark2'
        panel_widths = None
        if mode == 'die' and result.group_plan.enabled:
            grouped = _parameter_data(result, parameter, labels=labels)
            default = sequence_layout(grouped['Group label'], name='Group')['width']
            panel_widths = default, default
        captions = parameter_footer(None, 0, data, {}, mode) if mode != 'die' else ()
        layout = matching_trend_layout(data, mode, captions=captions, panel_widths=panel_widths,
                                       width_cm=width_cm)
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
                    series=series, width_cm=MATCH_WIDTH_CM, legend=False)
        if multi and key == "all":
            scope = workbook.card_sources[result.result_mode]["scope"]
            parts = scatter_series(result.group_plan, scope, data["Source row"], raw, reference, len(data))
            curves, equations = [], []
            for index, part in enumerate(parts):
                color = scatter_color(index)[1:]
                ix = part.indices
                curves.append(dict(_series(part.label, raw[ix], reference[ix], line=False), color=color))
                if part.card:
                    fit = part.card
                    ends = np.asarray(part.bounds)
                    curves.append(dict(_series("", ends, fit.slope * ends + fit.intercept, markers=False),
                                       color=color))
                equations.append("   ".join((part.label, *part.fit_labels())))
            plot.update(series=curves, notes="\n".join(equations), legend=True)
        if native and valid.any():
            plot.update(x_limits=plot_scale(raw[valid], tight=True)[:2],
                        y_limits=plot_scale(reference[valid], headroom=MARKER_HEADROOM)[:2],
                        x_grid=False)
        return plot

    rows = np.arange(1, len(data) + 1)
    if result.result_mode.lower() == 'final':
        evaluated = raw
    elif card is not None and np.isfinite(card.slope) and np.isfinite(card.intercept):
        evaluated = card.slope * raw + card.intercept
        if 'Mark2 Offset' in data:
            evaluated = evaluated + data['Mark2 Offset'].to_numpy(float)
    else:
        evaluated = np.full(len(raw), np.nan)
    plot = dict(title=parameter, x='Die Seq', y=parameter, dies=data['Die Seq'].tolist(),
                sequence=layout, width_cm=layout['native_width' if native else 'width'],
                align_match_frame=True)
    if native:
        captions = layout.get('native_captions', layout.get('captions', ()))
        if captions:
            layout = dict(layout, captions=captions)
            plot['sequence'] = layout
        plot.update(x_grid=False, frame_height=footer_geometry(captions)[0] - NATIVE_PLOT_TOP)
    else:
        plot['frame_height'] = PARAMETER_PLOT_TOP - parameter_plot_bottom_cm(layout) / PANEL_HEIGHT_CM
    if panel == 'Trend':
        fallback = "TEM Mean" in data and not np.isfinite(evaluated).any()
        if fallback:
            evaluated = raw
        pmish_label = 'PMISH+Card' if native and not fallback and result.result_mode.lower() != 'final' else 'PMISH' 
        plot['series'] = [dict(_series(pmish_label, rows, evaluated), color='5B9BD5'),
                          dict(_series(workbook.match_type, rows, reference), color='ED7D31', reference=True)]
        if 'TEM Mean' in data:
            plot['series'].pop()
            excluded = data['Excluded'].to_numpy(bool)
            for flag in (False, True):
                mask = excluded == flag
                if not mask.any():
                    continue
                points = _series('TEM (Excluded)' if flag else 'TEM', rows[mask],
                                 data['TEM Mean'].to_numpy(float)[mask], line=not flag)
                if data['Show errors'].any():
                    points['errors'] = data.loc[mask, ['NegError', 'PosError']].fillna(0).to_numpy().T
                plot['series'].append(dict(points, color='ED7D31', reference=True, excluded=flag))
    else:
        values = evaluated - reference
        if panel == 'Bias %':
            values = percent_bias(values, reference)
        unit = bias_unit(mapping.reference_column, workbook.workbook_type, unit=mapping.unit) if mapping else ''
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

    @cache
    def values(parameter):
        return parameter_values(result, parameter, index)

    def render(parameter, panel, width_cm):
        return statistics_plot(parameter, panel, values(parameter), options, width_cm, captions=captions)

    return [PreviewChart(f'{parameter} · {label}', True, partial(render, parameter, panel),
                         row=2 * row + panel // 2, column=panel % 2, width_hint_cm=statistics_width(len(index)))
            for row, parameter in enumerate(result.parameter_names)
            for panel, (label, _) in enumerate(PANELS)]


def _picture_charts(pictures, shapes=None):
    rows = max((shape[0] for shape in (shapes or {}).values()), default=1)
    return [PreviewChart(title, False, lambda _width, png=contents: png, is_picture=True,
                         height_cm=max(1, rows) * WAFER_MAP_CELL_HEIGHT_CM)
            for title, contents, _note in pictures]


def _metrics_charts(result, settings):
    from .mark2_export import captions, layout
    from .wafer_metrics import MEAN_BIAS_AUTO_RANGE, METRIC_PLOTS, report_metric_categories

    @cache
    def summary(parameter):
        return result.wafer_summary(parameter, **settings['classification'], value_mode=settings['value_mode'])

    def render(parameter, chart_key, _width):
        frame = summary(parameter)
        fields, values = report_metric_categories(frame, settings['classification'])
        sequence = layout(fields, values, captions(fields, values, lambda _row, _field: ''))
        title, columns, _ = METRIC_PLOTS[chart_key]
        pmish = 'PMISH+Card' if settings['value_mode'] == 'card' else 'PMISH'
        names = (pmish, 'REF') if len(columns) == 2 else columns
        series = [dict(_series(name, sequence['x'], frame[column].to_numpy(float)), color=color)
                  for name, column, color in zip(names, columns, ('5B9BD5', 'ED7D31'))]
        plot = dict(title=f'{parameter} · {title}', x='', y=title, sequence=sequence,
                    width_cm=sequence['width'], series=series, legend=len(series) > 1)
        if columns == ('Mean Bias',):
            bounds = plot_scale(np.r_[frame['Mean Bias'].to_numpy(float), MEAN_BIAS_AUTO_RANGE])
            if bounds:
                plot['y_limits'] = bounds[:2]
        return plot

    return [PreviewChart(f'{parameter} · {METRIC_PLOTS[key][0]}', False, partial(render, parameter, key),
                         row=row, column=column)
            for row, parameter in enumerate(settings['parameters'])
            for column, key in enumerate(settings['charts'])]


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


def preview_charts(sheets, *, plot_labels=None, native=True, scatter_groups=None):
    previews = {}
    for name, (kind, source) in sheets.items():
        charts = []
        if kind == 'tem_radius':
            from .tem_match_export import preview
            charts = [PreviewChart(p, False, partial(preview, source, p), row=i//2, column=i%2,
                                   height_cm=11, width_hint_cm=17.5, is_picture=not native)
                      for i, p in enumerate(source.parameters)]
        elif kind == 'match':
            workbook, result, order, show_wafer, key = source
            for row, parameter in enumerate(result.parameter_names):
                for panel in ('Trend', 'Bias', 'Bias %', 'Match'):
                    charts.append(PreviewChart(
                        f'{parameter} · {panel}', panel != 'Match',
                        partial(_matching_plot, result, workbook, parameter, plot_labels,
                                order, show_wafer, key, panel, native,
                                multi=bool((scatter_groups or {}).get(result.result_mode))), bias_percent=panel == 'Bias %',
                        row=3 * row + {'Trend': 0, 'Bias': 1, 'Bias %': 2, 'Match': 0}[panel],
                        column=int(panel != 'Match'), width_hint_cm=MATCH_WIDTH_CM if panel == 'Match' else 25.))
        elif kind == 'rsq':
            charts.extend(PreviewChart(f'{parameter} R² by Wafer', False,
                                       partial(_rsq_preview, source, parameter),
                                       height_cm=RSQ_HEIGHT_CM if native else RSQ_MATPLOTLIB_HEIGHT_CM,
                                       width_hint_cm=18.)
                          for parameter in source.parameter_names)
        elif kind == 'wafer_statistics':
            charts.extend(_wafer_statistics_charts(*source))
        elif kind == 'metrics':
            charts.extend(_metrics_charts(*source))
        elif kind == 'plots':
            charts.extend(_report_charts(source, native=native))
        elif kind == 'dynamic':
            charts.extend(_dynamic_charts(source, native=native))
        elif kind == 'pictures':
            charts.extend(_picture_charts(*source))
        elif kind == 'fullmap':
            frame, parameters, labels, pictures, include_trends, shapes = source
            if include_trends and isinstance(frame, pd.DataFrame) and not frame.empty:
                charts.extend(PreviewChart(f'{parameter} · Trend', True,
                                           partial(_fullmap_plot, frame, parameter, labels))
                              for parameter in dict.fromkeys(parameters) if parameter in frame)
            charts.extend(chart._replace(column=1 if chart.label.startswith('Wafer Map') else 2)
                          for chart in _picture_charts(pictures, shapes)
                          if chart.label.startswith(('Wafer Map', 'Radius')))
        if charts:
            previews[name] = charts
    return previews
