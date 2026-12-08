"""Two export renderers over the already prepared data of an analysis window.

No parent Workbook inputs, fitting, or surface interpolation occur here. Map
and Radius pictures come from their existing, successfully drawn figures.
"""
from io import BytesIO
from pathlib import Path
from copy import deepcopy

import numpy as np
import pandas as pd
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference, ScatterChart, Series
from openpyxl.chart.marker import Marker
from openpyxl.drawing.image import Image

from .excel_export import (PLOT_COLORS, _value, _write_frame, chart_limits, plot_legend,
    plot_axis_limits, save_atomic, set_export_font, sheet_title, stage_suffix,
    style_native_series, style_plot_axis, style_workbook, sequence_layout,
    PANEL_HEIGHT_CM, MATCH_WIDTH_CM, TREND_WIDTH_CM, DYNAMIC_WIDTH_CM)
from .appearance import TREND_LINE_WIDTH, TREND_MARKER_SIZE


def _series(name, x, y, *, line=True, markers=True, **metadata):
    return {"name": str(name), "line": line, "markers": markers, "data": pd.DataFrame({"X": x, "Y": y, **metadata})}


def window_report_outline(window):
    """Sheet inputs visible from an open child without copying tables or plots."""
    kind = window.workspace_type
    report = {"kind": kind, "frames": {"Data": None}, "plots": [], "pictures": []}
    if kind == "correlation_trend":
        report["frames"] = {"Ref Data": None, "Raw Data": None}
        correlation = window.correlation_page
        if correlation.ready and correlation.display_fits():
            report["plots"].append({"sheet": "Correlation"})
        trend = window.sequence_page
        if trend.ready and trend.display_panel_specs():
            report["plots"].append({"sheet": "Trend"})
        statistics = window.wafer_statistics_page
        if statistics.ready and statistics.export_plot_data():
            report["plots"].append({"sheet": "Wafer Mean and Sigma"})
    return report


def capture_window(window, *, image_dpi=None):
    """Detach source tables and successful plot choices without changing the UI."""
    owner = getattr(window, "_managed_owner", None)
    finish_sources = getattr(owner, "finish_linked_updates", None)
    if callable(finish_sources):
        finish_sources()
    if getattr(window, "_source_refresh_pending", False):
        raise ValueError("The Workbook source update has not completed.")
    for name in ("correlation_page", "sequence_page", "wafer_statistics_page"):
        page = getattr(window, name, None)
        finish = getattr(page, "finish_background_draw", None)
        if callable(finish):
            finish()
    if window.refresh_timer.isActive():
        window.recognize()
    scope = str(getattr(window, "_managed_scope", ""))
    stage = next((part for part in scope.split(".") if part in ("preview", "final")), None)
    report = {"frames": {"Data": window.model.document_frame().copy(deep=True)},
              "plots": [], "pictures": [], "suffix": stage_suffix(stage) if stage else "",
              "title": window.windowTitle(), "kind": window.workspace_type}
    if window.workspace_type == "correlation_trend":
        report["frames"] = {"Ref Data": window.reference_model.document_frame().copy(deep=True),
                            "Raw Data": window.model.document_frame().copy(deep=True)}
        page = window.correlation_page
        _check_draw(page)
        if page.ready:
            from .correlation_page import correlation_colors
            for fit in page.display_fits():
                fit = page.oriented_fit(fit)
                point_color, fit_color = correlation_colors(fit)
                sources = fit.sources if hasattr(fit, "sources") else (None,)
                series, notes = [], []
                for source in sources:
                    values = source.fit if source else fit
                    label = source.name if source else "Measurements"
                    series.append(dict(_series(label, values.x.copy(), values.y.copy(), line=False), color=point_color))
                    order = np.argsort(values.x, kind="stable")
                    series.append(dict(_series(f"{label} fit", values.x[order], values.predicted[order], markers=False), color=fit_color))
                    notes.append(f"{label}: slope={values.slope:.8g}, intercept={values.intercept:.8g}, R²={values.rsquared:.8g}")
                report["plots"].append({"sheet": "Correlation", "title": f"{fit.y_name} vs {fit.x_name}",
                    "x": fit.x_name, "y": fit.y_name, "series": series, "notes": "; ".join(notes)})
        page = window.sequence_page
        _check_draw(page)
        if page.ready:
            report["plots"].extend(page.export_plot_data())
        page = window.wafer_statistics_page
        _check_draw(page)
        if page.ready:
            report["plots"].extend(page.export_plot_data())
    elif window.workspace_type == "dynamic":
        page = window.dynamic_page
        report['pivot_sources'] = {}
        for parameter, model in page.parameter_models.items():
            pivot = model.frame.copy(deep=True)
            report['pivot_sources'][parameter] = dict(model.cell_sources)
            report["frames"][f"Pivot {parameter}"] = pivot.reset_index()
            report["plots"].append({"sheet": "Dynamic",
                "title": f"{max(0, len(pivot) - 1)} Cycles Dynamic of {parameter} (nm)",
                "kind": "bar", "x": "Die Seq", "y": "3 Sigma", "series": [
                    _series(parameter, list(pivot.columns), pivot.loc["3 Sigma"].to_numpy(float))]})
    else:
        for label, page in (("Wafer Map", window.plot_page), ("Radius", window.radius_page)):
            _check_draw(page)
            if (getattr(page, "worker", None) is not None
                    or getattr(page, "background_render_pending", False)):
                raise ValueError("Wait for the Wafer Map drawing to finish before exporting.")
            ready = (page.result is not None and bool(page.artists)
                     if label == "Wafer Map" else page.ready)
            if not ready:
                continue
            if label == 'Wafer Map':
                report.setdefault('picture_shapes', {})[label] = tuple(page.result['shape'])
            contents = page.png_bytes() if image_dpi is None else page.png_bytes(dpi=image_dpi)
            report["pictures"].append((label, contents,
                f"Page {page.page_index + 1}; current Copy PNG grid"))
    return report


def _check_draw(page):
    if getattr(page, "overlay_timer", None) is not None and page.overlay_timer.isActive():
        page.overlay_timer.stop()
        page.apply_overlay_visibility()
    if getattr(page, "has_drawn_once", False) and page.selector.pending_draw:
        raise ValueError("Click Draw selected to apply pending plot choices before exporting.")
    if getattr(page, "input_refresh_timer", None) is not None and page.input_refresh_timer.isActive():
        page.refresh_previous_selection()


def capture_saved_window(kind, frame, *, scope, saved, selection, workbook, parameters, image_dpi=None):
    """Reconstruct an export-only view, without attaching or accepting a draft.

    A closed child has no figure cache. Use its ordinary restore/draw pipeline
    on detached frames, rather than inventing a second map or Dynamic engine.
    """
    from copy import deepcopy
    from time import monotonic
    from PyQt6.QtCore import QEventLoop
    from PyQt6.QtWidgets import QApplication
    ui = saved.get("ui")
    # Explicit saved empty selections need only the literal Data sheet.
    # Older snapshots without selection state still use normal tool defaults.
    if ui is not None and "selection" in ui and len(frame.columns) and str(frame.columns[-1]):
        chosen = ui["selection"]
        if ((kind == "dynamic" and chosen.get("metrics") in ([], ()))
                or (kind == "map" and not any(chosen.get(field, {}).get("enabled")
                                              for field in ("map_draw", "radius_draw")))):
            document = frame.fillna("").astype(str).reset_index(drop=True)
            document.columns = list(map(str, document.columns))
            return {"kind": "dynamic" if kind == "dynamic" else "wafer_map",
                    "frames": {"Data": document}, "plots": [], "pictures": [],
                    "suffix": stage_suffix(scope.rsplit(".", 1)[-1]), "title": ""}
    if kind == 'dynamic':
        from .dynamic_window import DynamicWindow
        window = DynamicWindow()
    else:
        from .window import MainWindow
        window = MainWindow()
    try:
        window._managed_scope = scope
        # Install the exact saved sheet. Import-time Cycle inference must not
        # replace a saved column or change the source-row identities.
        snapshot = window.workspace_snapshot()
        snapshot.frames['input_data'] = frame.copy(deep=True)
        if 'ui' in saved:
            snapshot.states = deepcopy(saved.get('analysis_states', snapshot.states))
            snapshot.states['ui'] = deepcopy(saved['ui'])
        else:
            # Initial empty-page boxes/grouping are not legacy saved choices.
            ui = snapshot.states['ui'] = {}
            ui['selection'] = deepcopy(selection) if selection is not None else {'metrics': [p for p in parameters if p in frame]}
            # No stored wafer choice means use the normal recognised defaults.
            if 'wafers' not in ui['selection']:
                window.set_table(frame.copy(deep=True), 'Saved analysis export')
                ui['selection']['wafers'] = list(window.selection_state()['wafers'])
        window.set_workbook_participation(workbook)
        snapshot.states['workbook_participation'] = {'excluded': sorted(window._participation_excluded)}
        snapshot.states.setdefault('data_selection', {})['hide_workbook_excluded'] = window._hide_workbook_excluded
        window.restore_workspace(snapshot)
        if kind == 'map':
            _check_draw(window.plot_page)
            _check_draw(window.radius_page)
            if (window.plot_page.has_drawn_once and window.plot_page.result is None
                    and not window.plot_page.background_render_pending):
                window.plot_page.draw_maps()
        deadline = monotonic() + 60
        while (getattr(window.plot_page, 'worker', None) is not None
               or getattr(window.plot_page, 'background_render_pending', False)):
            if monotonic() >= deadline:
                raise ValueError(f'Wait for saved {scope} Wafer Map drawing to finish before exporting.')
            # Deliver worker completion, not user edits to the live workbook.
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 20)
        for field, page, ready in (
                ('map_draw', window.plot_page, getattr(window.plot_page, 'result', None) is not None),
                ('radius_draw', window.radius_page, window.radius_page.ready)):
            requested = snapshot.states['ui'].get('selection', {}).get(field, {}).get('enabled')
            if kind == 'map' and requested and not ready:
                raise ValueError(f'Cannot restore saved {scope} {field}: {page.empty.text()} {page.status.text()}')
        return capture_window(window, image_dpi=image_dpi)
    finally:
        window.document.force_close = True
        window.close()
        window.deleteLater()


def _series_color(series, index):
    if series.get("color"):
        return series["color"].removeprefix("#")
    source_index = {"Raw Data": 0, "Reference": 1}.get(series.get("source"), index)
    return PLOT_COLORS[source_index % len(PLOT_COLORS)]


def report_plot_layout(plot):
    """Share report coordinates and physical sizing with the export preview."""
    sequence = plot.get('sequence')
    if sequence is None and plot.get('labels'):
        if 'captions' in plot:
            from .excel_export import report_sequence_layout
            sequence = report_sequence_layout(plot.get('dies', plot['labels']), plot['captions'])
        else:
            sequence = sequence_layout(plot['labels'])
    default_width = MATCH_WIDTH_CM if plot.get('sheet') == 'Correlation' else TREND_WIDTH_CM
    width = sequence.get('width', default_width) if sequence else default_width
    return sequence, plot.get('width_cm', width)


def plot_figure(plot):
    """Render a report panel with Matplotlib, preserving all selected values."""
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    sequence, width = report_plot_layout(plot)
    custom_width = 'width_cm' in plot
    height = plot.get('height_cm', PANEL_HEIGHT_CM)
    figure = Figure(figsize=(width / 2.54, height / 2.54), facecolor="white")
    FigureCanvasAgg(figure)
    axis = figure.subplots()
    second_axes = {}
    values_by_axis = {}
    y_limits = plot.get("y_limits")
    for index, series in enumerate(plot["series"]):
        color = "#" + _series_color(series, index)
        target = axis
        if series.get("secondary"):
            key = series.get("axis_label", series.get("unit", series["name"]))
            if key not in second_axes:
                secondary = axis.twinx()
                position = (('outward', 0.9 * 72 / 2.54 * len(second_axes)) if custom_width
                            else ('axes', 1 + .15 * len(second_axes)))
                secondary.spines["right"].set_position(position)
                secondary.set_ylabel(key)
                second_axes[key] = secondary
            target = second_axes[key]
        data = series["data"]
        x = (np.interp(data["X"].to_numpy(float), np.arange(1, len(sequence["x"]) + 1), sequence["x"])
             if sequence else data["X"])
        values_by_axis.setdefault(target, []).extend(data["Y"].to_numpy(float))
        if plot.get("kind") == "bar":
            count = len(plot['series'])
            target.bar(np.arange(len(data)) + (index - (count - 1) / 2) * .8 / count,
                       data["Y"], label=series["name"], color=color, width=plot.get('bar_width', .8 / count))
            target.set_xticks(np.arange(len(data)), data["X"].astype(str))
            if y_limits is None:
                target.set_ylim(bottom=0)
        elif series.get("line", True):
            trend = plot.get("sheet") != "Correlation"
            target.plot(x, data["Y"],
                marker=("o" if trend else "o" if index % 2 == 0 else "s")
                       if series.get("markers", True) else None,
                markersize=TREND_MARKER_SIZE if trend else 5.5,
                linewidth=TREND_LINE_WIDTH if trend else 2.4,
                linestyle="--" if series.get('dash') == 'dash' else "-",
                color=color, label=series["name"],
                zorder=3 if series.get("reference") or series.get("source") == "Reference" else 2)
        else:
            target.scatter(x, data["Y"], s=25, color=color, edgecolors="none", label=series["name"])
    style_plot_axis(axis, title=plot["title"], xlabel=plot["x"], ylabel=plot["y"])
    for target, values in values_by_axis.items():
        if target is axis and y_limits is not None:
            plot_axis_limits(target, y_limits)
            target.set_ylim(*y_limits)
        else:
            plot_axis_limits(target, values, bars=plot.get("kind") == "bar" and y_limits is None)
        if target is not axis:
            target.ticklabel_format(axis="y", style="plain", useOffset=False)
            target.tick_params(labelsize=10, colors="#334155")
    if plot.get("kind") != "bar" and plot["series"]:
        plot_axis_limits(axis, (), _plotted_positions(plot))
    if sequence:
        axis.set_xticks([position for position, _ in sequence["ticks"]],
                        [label for _, label in sequence["ticks"]], fontsize=10)
        axis.set_xlim(sequence["limits"])
    elif 'x_ticks' in plot:
        ticks = plot['x_ticks']
        axis.set_xticks(ticks, plot.get('x_tick_labels', [str(tick) for tick in ticks]), fontsize=10)
    lines, labels = [], []
    for target in (axis, *second_axes.values()):
        handles, names = target.get_legend_handles_labels()
        lines.extend(handles)
        labels.extend(names)
    if lines:
        columns = max(1, int(width / 6))
        plot_legend(axis, lines, labels, columns=columns)
        legend_rows = int(np.ceil(len(labels) / columns))
        axis.title.set_position((.5, 1.))
        axis.set_title(plot["title"], pad=14 * legend_rows + 12, fontsize=16, fontweight="bold")
    else:
        legend_rows = 0
    if plot.get("notes"):
        figure.suptitle(plot["notes"].replace("; ", "\n"), fontsize=9, color="#475569")
    lines = max((len(label.splitlines()) for _, label in sequence["ticks"]), default=1) if sequence else 1
    bottom = .9 + .45 * lines + (.9 if plot.get('dies') else 0)
    if sequence is not None and 'captions' in sequence:
        from .excel_export import footer_margin
        bottom = footer_margin(sequence['captions'])
    if plot.get("mark2"):
        bottom = .5 + (55 + 25 * (len(plot["mark2"]["columns"]) - 1)) * 2.54 / 96
    right_margin = .7 + .9 * len(second_axes)
    if custom_width:
        right_margin = min(right_margin, width / 2)
    figure.subplots_adjust(left=2.0 / width, right=1 - right_margin / width,
                           bottom=bottom / height,
                           top=min(.79, 1 - (1.1 + .5 * legend_rows) / height) if not plot.get("notes") else .70)
    if sequence is not None and (plot.get('dies') or plot.get('show_all_x_ticks')):
        from .excel_export import draw_sequence_axis
        if plot.get('show_all_x_ticks'):
            draw_sequence_axis(axis, sequence, plot['x_tick_labels'], show_all_ticks=True, axis_title=plot['x'])
        else:
            draw_sequence_axis(axis, sequence, plot['dies'])
    set_export_font(figure)
    if plot.get("mark2"):
        from .mark2_plotting import draw_hierarchy
        domain = plot["mark2"]
        axis.set_xlim(domain.get("origin", 1) - .5,
                      domain.get("origin", 1) + max(1, len(domain["values"])) - .5)
        draw_hierarchy(axis, **domain)
    set_export_font(figure)
    return figure


def _plotted_positions(plot):
    """Axis extent only: keep missing observations in the exported source data."""
    return np.concatenate([data.loc[np.isfinite(data['X'].to_numpy(float)) &
                                    np.isfinite(data['Y'].to_numpy(float)), 'X'].to_numpy(float)
                           for data in (series['data'] for series in plot['series'])])


def resize_report_trend(plot, width_cm):
    if width_cm is not None and plot['sheet'] == 'Trend':
        return dict(plot, width_cm=width_cm)
    return plot


def append_report(book, used, report, *, native=True, images=None, prefix="", trend_width_cm=None):
    """Add one window's detached tables, native charts or Matplotlib pictures."""
    suffix = report["suffix"]
    def create(title):
        sheet = book.create_sheet(sheet_title(prefix + title, used, suffix))
        sheet.freeze_panes = "A2"
        return sheet
    if report.get("omitted"):
        from .export_sheets import report_sheet_bases
        for title in report_sheet_bases(report):
            sheet_title(prefix + title, used, suffix)
        return
    if report.get('kind') == 'dynamic' or any(name.startswith('Pivot ') for name in report['frames']):
        write_dynamic_report(create('Dynamic'), report, native=native, images=images)
        return
    if "fullmap_parameters" in report:
        from .excel_export import write_fullmap
        write_fullmap(create("FullMap"), report["frames"]["Data"], report["fullmap_parameters"],
                      native=native, images=images, plot_labels=report.get("plot_labels"), pictures=report["pictures"],
                      include_trends=report.get('include_fullmap_trends', True),
                      picture_shapes=report.get('picture_shapes', {}), trend_width_cm=trend_width_cm)
        return
    for title, frame in report["frames"].items():
        _write_frame(create(title), frame)
    sheets, cursors = {}, {}
    for plot in report["plots"]:
        plot = resize_report_trend(plot, trend_width_cm)
        title = plot["sheet"]
        if title not in sheets:
            sheets[title], cursors[title] = create(title), 1
        sheet, start = sheets[title], cursors[title]
        sheet.cell(row=start, column=1, value=plot["title"])
        sheet.cell(row=start + 1, column=1, value=plot.get("notes", ""))
        chart = BarChart() if plot.get("kind") == "bar" else ScatterChart()
        chart.title, chart.x_axis.title, chart.y_axis.title = plot["title"], plot["x"], plot["y"]
        chart.width, chart.height = (MATCH_WIDTH_CM if title == "Correlation" else TREND_WIDTH_CM), PANEL_HEIGHT_CM
        row = start + 3
        secondary_axes = {}
        values_by_chart = {}
        reference_series = set()
        for index, series in enumerate(plot["series"]):
            data = series["data"]
            sheet.cell(row=row, column=1, value=series["name"])
            for column, name in enumerate(data.columns, 1):
                sheet.cell(row=row + 1, column=column, value=str(name))
            first = row + 2
            for offset, values in enumerate(data.itertuples(index=False, name=None), first):
                for column, value in enumerate(values, 1):
                    cell = sheet.cell(row=offset, column=column, value=_value(value))
                    if isinstance(value, str):
                        cell.data_type = "s"
            last = first + len(data) - 1
            if len(data):
                y = Reference(sheet, min_col=2, min_row=first, max_row=last)
                if plot.get("kind") == "bar":
                    chart.add_data(Reference(sheet, min_col=2, min_row=first - 1, max_row=last), titles_from_data=True)
                    chart.set_categories(Reference(sheet, min_col=1, min_row=first, max_row=last))
                else:
                    item = Series(y, Reference(sheet, min_col=1, min_row=first, max_row=last), title=series["name"])
                    item.marker = Marker(symbol="circle", size=4)
                    if not series.get("line", True):
                        item.graphicalProperties.line.noFill = True
                    target = chart
                    if series.get("secondary"):
                        unit = series.get("axis_label", series.get("unit", "Secondary axis"))
                        if unit not in secondary_axes:
                            second = ScatterChart()
                            second.y_axis.axId = 200
                            second.y_axis.title = unit
                            second.y_axis.crosses = "max"
                            secondary_axes[unit] = second
                        target = secondary_axes[unit]
                    target.series.append(item)
                    style_native_series(
                        item, index, markers=series.get("markers", True),
                        color=_series_color(series, index),
                        marker_size=(TREND_MARKER_SIZE if plot.get("sheet") == "Trend" else 4),
                        line_width=(int(TREND_LINE_WIDTH * 12700)
                                    if plot.get("sheet") == "Trend" else 22860))
                    if series.get("reference") or series.get("source") == "Reference":
                        reference_series.add(id(item))
                values_by_chart.setdefault(target if plot.get("kind") != "bar" else chart, []).extend(data["Y"].to_numpy(float))
            row = last + 3
        for target, values in values_by_chart.items():
            # Excel paints later series above earlier ones. Only the drawing
            # order changes; the detached source tables retain their row order.
            target.series.sort(key=lambda item: id(item) in reference_series)
            chart_limits(target, values, bars=plot.get("kind") == "bar")
        if plot.get("kind") != "bar" and plot["series"]:
            chart_limits(chart, values_by_chart.get(chart, []),
                         _plotted_positions(plot))
        if plot.get("mark2"):
            from openpyxl.utils import get_column_letter, quote_sheetname
            from .mark2_export import captions, attach_native
            domain = plot["mark2"]
            fields, values = domain["columns"], domain["values"]
            for col, field in enumerate(fields, 1):
                sheet.cell(row, col, f"Mark2 · {field}")
            first_labels = row + 1
            for offset, labels in enumerate(values, first_labels):
                for col, label in enumerate(labels, 1):
                    sheet.cell(offset, col, str(label)).data_type = "s"
            footer = captions(fields, values, lambda n, field:
                              f"{quote_sheetname(sheet.title)}!${get_column_letter(fields.index(field) + 1)}${first_labels + n}")
            origin = domain.get("origin", 1)
            attach_native(chart, footer, (origin - .5, origin + max(1, len(values)) - .5))
            row = first_labels + len(values) + 2
        if native:
            if secondary_axes:
                from openpyxl.utils import get_column_letter
                for index, (unit, second) in enumerate(secondary_axes.items()):
                    panel = deepcopy(chart)
                    second.x_axis = deepcopy(panel.x_axis)
                    if len(secondary_axes) > 1:
                        panel.title = f"{plot['title']} / {unit}"
                    panel += second
                    sheet.add_chart(panel, f"{get_column_letter(8 + index * 18)}{start}")
            else:
                sheet.add_chart(chart, f"H{start}")
        else:
            from .export_rendering import embed_plot
            embed_plot(sheet, plot, f"H{start}", prefix + plot["title"] + suffix, images, window=True)
        cursors[title] = max(row, start + 25)
    from .export_rendering import flush_pictures
    flush_pictures(book)
    for title, contents, note in report["pictures"]:
        sheet = create(title)
        sheet["A1"], sheet["A2"] = title, note
        image = Image(BytesIO(contents))
        from .excel_export import picture_ratio
        ratio = picture_ratio(title, image, report.get('picture_shapes', {}))
        image.width, image.height = image.width * ratio, image.height * ratio
        sheet.add_image(image, "A5")
        if images is not None:
            images.append((prefix + title + suffix, contents))


def write_dynamic_report(sheet, report, *, native=True, images=None):
    """One Dynamic view: literal sources, vertical pivots, local charts and summary."""
    from openpyxl.utils import get_column_letter
    from openpyxl.styles import Font, Alignment
    from openpyxl.chart.series import SeriesLabel
    from .excel_export import _next_plot_column, EXPORT_FONT
    from .export_rendering import embed_plot, flush_pictures
    raw = report['frames'].get('Data', pd.DataFrame())
    _write_frame(sheet, raw)
    def literal(row, column, value):
        cell = sheet.cell(row, column, _value(value))
        if isinstance(value, str):
            cell.data_type = 's'
        return cell
    table_column = len(raw.columns) + 2
    pivots = [(name.removeprefix('Pivot '), frame) for name, frame in report['frames'].items()
              if name.startswith('Pivot ')]
    table_width = max((len(frame.columns) for _, frame in pivots), default=1)
    for column in range(table_column, table_column + table_width):
        sheet.column_dimensions[get_column_letter(column)].width = 15
    plot_column = table_column + table_width + 1
    summary_column = _next_plot_column(sheet, plot_column, DYNAMIC_WIDTH_CM * 96 / 2.54)
    row, sigma_cells, dies = 1, {}, []
    for parameter, pivot in pivots:
        source_cells = report.get('pivot_sources', {}).get(parameter, {})
        literal(row, table_column, parameter).font = Font(name=EXPORT_FONT, size=14, bold=True)
        for offset, name in enumerate(pivot.columns):
            cell = literal(row + 1, table_column + offset, name)
            cell.font = Font(name=EXPORT_FONT, bold=True)
            cell.alignment = Alignment(horizontal='center')
        for offset, values in enumerate(pivot.itertuples(index=False, name=None), row + 2):
            for column, value in enumerate(values, table_column):
                if column > table_column and str(values[0]) == '3 Sigma':
                    letter = get_column_letter(column)
                    cells = f'{letter}{row + 2}:{letter}{offset - 1}'
                    value = f'=IF(COUNT({cells})>1,3*STDEV({cells}),NA())'
                elif column > table_column:
                    source_cell = source_cells.get((offset - row - 2, column - table_column - 1))
                    if source_cell is not None:
                        source_row, source_column = source_cell
                        source = f'{get_column_letter(source_column + 1)}{source_row + 1}'
                        value = f'=IF({source}="","",IFERROR({source}*1,""))'
                if column == table_column:
                    literal(offset, column, value)
                else:
                    sheet.cell(offset, column, _value(value))
        sigma_index = next((index for index, value in enumerate(pivot.iloc[:, 0])
                            if str(value) == '3 Sigma'), None)
        if sigma_index is not None:
            sigma_row = row + 2 + sigma_index
            for index, die in enumerate(pivot.columns[1:], table_column + 1):
                if die not in dies:
                    dies.append(die)
                sigma_cells[parameter, die] = sheet.cell(sigma_row, index).coordinate
            if native:
                chart = BarChart()
                chart.title = f'{max(0, len(pivot) - 1)} Cycles Dynamic of {parameter} (nm)'
                chart.x_axis.title, chart.y_axis.title = 'Die Seq', '3 Sigma'
                chart.height, chart.width = PANEL_HEIGHT_CM, DYNAMIC_WIDTH_CM
                chart.add_data(Reference(sheet, min_col=table_column + 1,
                    max_col=table_column + len(pivot.columns) - 1, min_row=sigma_row, max_row=sigma_row),
                    from_rows=True)
                chart.series[0].tx = SeriesLabel(v=parameter)
                chart.set_categories(Reference(sheet, min_col=table_column + 1,
                    max_col=table_column + len(pivot.columns) - 1, min_row=row + 1, max_row=row + 1))
                chart_limits(chart, pivot.iloc[sigma_index, 1:].to_numpy(float), bars=True)
                chart.legend = None
                sheet.add_chart(chart, f'{get_column_letter(plot_column)}{row}')
            else:
                plot = {'title': f'{max(0, len(pivot) - 1)} Cycles Dynamic of {parameter} (nm)',
                    'kind': 'bar', 'x': 'Die Seq', 'y': '3 Sigma', 'width_cm': DYNAMIC_WIDTH_CM,
                    'series': [_series(parameter, list(pivot.columns[1:]), pivot.iloc[sigma_index, 1:].to_numpy(float))]}
                embed_plot(sheet, plot, f'{get_column_letter(plot_column)}{row}',
                           sheet.title + ' ' + plot['title'], images)
        row += max(len(pivot) + 4, 26)
    summary_row = 1
    summary_chart_column = summary_column + len(pivots) + 2
    for offset, name in enumerate(['Die Seq', *(parameter for parameter, _ in pivots)], summary_column):
        literal(summary_row, offset, name).font = Font(name=EXPORT_FONT, bold=True)
        sheet.column_dimensions[get_column_letter(offset)].width = 15
    for offset, die in enumerate(dies, summary_row + 1):
        literal(offset, summary_column, die)
        for column, (parameter, _pivot) in enumerate(pivots, summary_column + 1):
            source = sigma_cells.get((parameter, die))
            sheet.cell(offset, column, f'={source}' if source else '=NA()')
    if pivots and dies:
        if native:
            chart = BarChart()
            chart.title = (f'{max(0, max(len(frame) for _, frame in pivots) - 1)} Cycles Dynamic of '
                           f'{", ".join(parameter for parameter, _ in pivots)} (nm)')
            chart.x_axis.title, chart.y_axis.title = 'Die Seq', '3 Sigma'
            chart.height, chart.width = PANEL_HEIGHT_CM, DYNAMIC_WIDTH_CM
            chart.add_data(Reference(sheet, min_col=summary_column + 1,
                max_col=summary_column + len(pivots), min_row=summary_row, max_row=summary_row + len(dies)),
                titles_from_data=True)
            chart.set_categories(Reference(sheet, min_col=summary_column,
                min_row=summary_row + 1, max_row=summary_row + len(dies)))
            chart_limits(chart, [float(frame.iloc[-1, column]) for _, frame in pivots
                for column in range(1, len(frame.columns))], bars=True)
            sheet.add_chart(chart, f'{get_column_letter(summary_chart_column)}1')
        else:
            curves = []
            for parameter, pivot in pivots:
                values = dict(zip(pivot.columns[1:], pivot.iloc[-1, 1:].to_numpy(float)))
                curves.append(_series(parameter, dies, [values.get(die, np.nan) for die in dies]))
            plot = {'title': (f'{max(0, max(len(frame) for _, frame in pivots) - 1)} Cycles Dynamic of '
                              f'{", ".join(parameter for parameter, _ in pivots)} (nm)'),
                    'kind': 'bar', 'x': 'Die Seq', 'y': '3 Sigma', 'series': curves,
                    'width_cm': DYNAMIC_WIDTH_CM}
            embed_plot(sheet, plot, f'{get_column_letter(summary_chart_column)}1', sheet.title + ' Summary', images)
    if native:
        for root in sheet._charts:
            for chart in root._charts:
                # Native Dynamic charts are an editable analysis, not a fixed
                # screenshot: Excel must refit the range after source edits.
                chart.y_axis.scaling.min = 0 if isinstance(chart, BarChart) else None
                chart.y_axis.scaling.max = chart.y_axis.majorUnit = None
                if isinstance(chart, ScatterChart):
                    chart.x_axis.scaling.min = chart.x_axis.scaling.max = None
                    chart.x_axis.majorUnit = None
    flush_pictures(sheet.parent)


def write_window(window, path, *, native=True, images=None):
    report = capture_window(window)
    book = Workbook()
    from .export_rendering import rendering_session
    with rendering_session(book, native=native):
        book.remove(book.active)
        append_report(book, set(), report, native=native, images=images)
        style_workbook(book)
        return save_atomic(book, Path(path).with_suffix(".xlsx"))
