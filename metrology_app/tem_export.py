"""Native TEM reports using the same workbook writer as Match Workbook."""

from dataclasses import dataclass
from math import ceil

from openpyxl.chart.error_bar import ErrorBars
from openpyxl.chart.axis import ChartLines
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.chart.label import DataLabelList
from openpyxl.utils.cell import quote_sheetname

from .excel_export import (
    Alignment,
    Font,
    LineChart,
    Marker,
    NumDataSource,
    NumRef,
    PatternFill,
    Reference,
    Series,
    Workbook,
    get_column_letter as col,
    save_atomic,
)
from .mark2_export import native_categories
from .tem_data import STATS, number

PALETTE = ("306BC9", "DB713B", "00897B", "885AB9", "B34369")
LINES = {"Target": "138670", "USL": "C74D55", "LSL": "C74D55"}


class CustomErrors(ErrorBars):
    # CT_ErrBars places positive values before negative values.
    __nested__ = ErrorBars.__nested__
    __elements__ = ("errDir", "errBarType", "errValType", "noEndCap", "plus", "minus", "val", "spPr")


@dataclass
class Source:
    mean: str
    positive: str
    negative: str
    sigma: str


def label(sheet, row, column, value, *, fill="E4EFFA", color="193655", span=1):
    if span > 1:
        sheet.merge_cells(start_row=row, end_row=row, start_column=column, end_column=column + span - 1)
    cell = sheet.cell(row, column, str(value))
    cell.data_type = "s"
    cell.font = Font(name="Calibri", size=10, bold=True, color=color)
    cell.fill = PatternFill("solid", fgColor=fill)
    cell.alignment = Alignment(horizontal="center", vertical="center")
    return cell


def band(sheet, row, title, span):
    label(sheet, row, 2, title, span=span, fill="203D60", color="FFFFFF")
    sheet.row_dimensions[row].height = 23


def calc(sheet, row, column, expr, *, count=False, shade="F1F6FC"):
    cell = sheet.cell(row, column, "=" + expr)
    cell.number_format = "0" if count else "0.000"
    cell.font = Font(name="Calibri", size=10, color="142F50")
    cell.fill = PatternFill("solid", fgColor=shade)
    cell.alignment = Alignment(horizontal="center")
    return cell.coordinate


def link(sheet, coordinate):
    return f"{quote_sheetname(sheet.title)}!{coordinate}"


def measures(sheet, records, params):
    # Reserve contiguous slots per picture. A missing picture has no editable cells.
    widths = [
        max(len(pics[k][p]) for _, _, pics in records if len(pics) > k for p in params)
        for k in range(max(len(pics) for _, _, pics in records))
    ]
    last = 7 + sum(widths)
    if last == 7:
        raise ValueError("Add a picture before exporting.")
    if last > 16384:
        raise ValueError("Too many picture columns for Excel.")
    band(sheet, 2, "Measurement", last - 1)
    label(
        sheet,
        3,
        2,
        "Blue numbers are inputs. Crossed-out text is excluded. Leave gray cells empty.",
        span=last - 1,
        fill="EFF4F8",
    )
    for c, key in enumerate(("Wafer", "Site", "Parameter", *STATS[:3]), 2):
        label(sheet, 5, c, key)
    start = 8
    for k, width in enumerate(widths):
        label(sheet, 4, start, f"Pic {k+1}", span=width, fill="246E78" if k % 2 else "33618D", color="FFFFFF")
        for j in range(width):
            label(sheet, 5, start + j, j + 1, fill="DCF0ED" if k % 2 else "E4EFFA")
        start += width
    row = 6
    sources = {}
    for i, (w, s, pics) in enumerate(records):
        for p in params:
            for c, value in enumerate((w, s, p), 2):
                label(sheet, row, c, value, fill="EEF4FA" if i % 2 else "F8FAFD")
            picture_counts = []
            start = 8
            for k, width in enumerate(widths):
                cells = pics[k][p] if k < len(pics) else []
                for j in range(width):
                    cell = sheet.cell(row, start + j)
                    if j >= len(cells) or cells[j] is None:
                        cell.fill = PatternFill("solid", fgColor="E2E5EA")
                        continue
                    text, excluded = cells[j]
                    cell.value = number(text)
                    cell.font = Font(
                        name="Calibri", size=10, strike=excluded, color="8C7176" if excluded else "1A60A9"
                    )
                    cell.fill = PatternFill(
                        "solid", fgColor="FCEBEA" if excluded else ("F2FAF9" if k % 2 else "F3F8FF")
                    )
                    cell.alignment = Alignment(horizontal="center")
                    # Text remains visible and auditable, but is ignored by COUNT, STDEV, etc.
                    if excluded:
                        cell.value = text
                        cell.data_type = "s"
                if cells:
                    picture_counts.append(f"IF(COUNT({col(start)}{row}:{col(start+len(cells)-1)}{row}),1,0)")
                start += width
            values = f"H{row}:{col(last)}{row}"
            n = f"COUNT({values})"
            mean = calc(sheet, row, 5, f'IF({n},AVERAGE({values}),"")')
            plus = calc(sheet, row, 6, f'IF({n},MAX({values})-{mean},"")')
            minus = calc(sheet, row, 7, f'IF({n},{mean}-MIN({values}),"")')
            formulas = {
                "Mean": mean,
                "PosError": plus,
                "NegError": minus,
                "Count": n,
                "Picture Count": "+".join(picture_counts) or "0",
            }
            for key, fn in (("Min", "MIN"), ("Max", "MAX"), ("Median", "MEDIAN")):
                formulas[key] = f'IF({n},{fn}({values}),"")'
            formulas["Range"] = f'IF({n},{plus}+{minus},"")'
            formulas["STD"] = f'IF({n}>1,STDEV({values}),"")'
            # Expand summary expressions on the source sheet only once.
            sources[w, s, p] = formulas
            row += 1
    return sources, row, last


def summary(sheet, measurement, top, records, params, columns, sources):
    last = 3 + len(params) * len(columns)
    if last == 7:
        raise ValueError("Add a picture before exporting.")
    if last > 16384:
        raise ValueError("Too many summary columns for Excel.")
    band(sheet, top, "Site Summary", last - 1)
    label(sheet, top + 2, 2, "Wafer")
    label(sheet, top + 2, 3, "Site")
    for j, p in enumerate(params):
        start = 4 + j * len(columns)
        label(
            sheet,
            top + 1,
            start,
            p,
            span=len(columns),
            fill="33618D" if j % 2 == 0 else "246E78",
            color="FFFFFF",
        )
        for k, key in enumerate(columns):
            label(sheet, top + 2, start + k, key, fill="DCF0ED" if j % 2 else "E4EFFA")
    results = {}
    for i, (w, s, _) in enumerate(records):
        row = top + 3 + i
        for c, value in enumerate((w, s), 2):
            label(sheet, row, c, value, fill="EEF4FA" if i % 2 else "F8FAFD")
        for j, p in enumerate(params):
            formulas = sources[w, s, p]
            refs = {}
            for k, key in enumerate(columns):
                origin = link(measurement, formulas[key])
                expr = f'IF(ISNUMBER({origin}),{origin},"")'
                addr = calc(
                    sheet,
                    row,
                    4 + j * len(columns) + k,
                    expr,
                    count="Count" in key,
                    shade="F3F8FF" if j % 2 == 0 else "F2FAF9",
                )
                refs[key] = link(sheet, addr)

            def stat(key):
                return refs.get(key, link(measurement, formulas[key]))

            results[w, s, p] = Source(stat("Mean"), stat("PosError"), stat("NegError"), stat("STD"))
    return results, top + 3 + len(records), last


def write_statistics(sheet, sources, start, columns):
    # Put optional calculations below the input block, not between picture columns.
    extra = [key for key in STATS[3:] if key in columns or key == "STD"]
    for offset, formulas in enumerate(sources.values()):
        row = start + offset
        for c, key in enumerate(extra, 2):
            expr = (
                f'IF(ISNUMBER({formulas["STD"]}),3*{formulas["STD"]},"")'
                if key == "3 Sigma"
                else formulas[key]
            )
            if len(expr) > 8190:
                raise ValueError("Too many pictures for one Excel formula.")
            formulas[key] = calc(sheet, row, c, expr, count="Count" in key)
    sheet.row_dimensions.group(start, start + len(sources) - 1, hidden=True)


def series_for(chart, sheet, categories, first, c, values, title, color, *, markers=None, line=True):
    for i, v in enumerate(values):
        if v is not None:
            sheet.cell(first + i, c, v).number_format = "0.000"
    label(sheet, first - 1, c, title)
    ref = Reference(sheet, min_col=c, min_row=first, max_row=first + len(values) - 1)
    series = Series(ref, title=title)
    series.cat = categories
    if markers:
        series.marker = Marker(symbol=markers, size=6 if line else 5)
        series.marker.graphicalProperties.solidFill = color
        series.marker.graphicalProperties.line.solidFill = color
    else:
        series.marker = Marker(symbol="none")
    if line:
        series.graphicalProperties.line.solidFill = color
        series.graphicalProperties.line.width = 19050
    else:
        series.graphicalProperties.line.noFill = True
    series.smooth = False
    chart.series.append(series)
    return series


def error_source(sheet, first, c, values):
    for i, v in enumerate(values):
        sheet.cell(first + i, c, v)
    ref = Reference(sheet, min_col=c, min_row=first, max_row=first + len(values) - 1)
    return NumDataSource(numRef=NumRef(f=str(ref)))


def point(addr):
    return f"=IF(ISNUMBER({addr}),{addr},NA())"


def plot(sheet, first, sites, p, results, *, overlay, error, options, axis):
    chart = LineChart()
    chart.title = f"{p}   ·   {error}" if error != "None" else p
    chart.title.overlay = False
    chart.roundedCorners = False
    chart.varyColors = False
    chart.width, chart.height = 17, 10
    chart.display_blanks = "gap"
    chart.visible_cells_only = False
    chart.x_axis.delete = chart.y_axis.delete = False
    chart.x_axis.axPos = "b"
    chart.x_axis.noMultiLvlLbl = False
    chart.x_axis.tickLblSkip = 1
    chart.y_axis.axPos = "l"
    chart.y_axis.tickLblPos = "low"
    chart.y_axis.majorGridlines = ChartLines(
        spPr=GraphicalProperties(ln=LineProperties(solidFill="DCE5EE", w=8500))
    )
    chart.x_axis.tickLblPos = "low"
    chart.y_axis.numFmt = "0.000"
    chart.y_axis.scaling.min = axis.get("Min")
    chart.y_axis.scaling.max = axis.get("Max")
    chart.y_axis.majorUnit = axis.get("Step")
    if not options.get("Horizontal grid", True):
        chart.y_axis.majorGridlines = None
    ids = list(dict.fromkeys(s for _, s in sites))
    wafers = list(dict.fromkeys(w for w, _ in sites))
    labels = [(s,) for s in ids] if overlay else sites
    cats = native_categories(sheet, first, 2, ["Site"] if overlay else ["Wafer", "Site"], labels)
    keys = set(sites)
    c = 4
    refs = [(key, axis[key]) for key in LINES if axis.get(key) is not None]
    if not overlay and not refs:
        chart.legend = None
    else:
        chart.legend.position = "b"
        chart.legend.overlay = False
    for index, w in enumerate(wafers if overlay else [None]):
        rows = [(w, s) for s in ids] if overlay else sites
        data = [results[a, b, p] if (a, b) in keys else None for a, b in rows]
        color = PALETTE[index % len(PALETTE)]
        if overlay and options.get("palette"):
            color = options["palette"]["colors"].get(w, color).lstrip("#")
        series = series_for(
            chart,
            sheet,
            cats,
            first,
            c,
            [point(d.mean) if d else None for d in data],
            w if overlay else "Mean",
            color,
            markers=("circle", "square", "triangle", "diamond", "star")[index % 5],
            line=options.get("Connect points", True),
        )
        if options.get("Show mean values"):
            series.dLbls = DataLabelList(
                showVal=True,
                dLblPos=("t", "b", "l", "r")[index % 4],
                showLegendKey=False,
                showCatName=False,
                showSerName=False,
                showPercent=False,
                showBubbleSize=False,
                numFmt="0.000",
            )
        c += 1
        if error != "None":
            ranges = []
            for attr in ("positive", "negative"):
                values = []
                for d in data:
                    if d is None:
                        values.append(0)
                    else:
                        addr = getattr(d, attr) if error == "Min–Max" else d.sigma
                        scale = 1 if error == "Min–Max" else int(error[1])
                        values.append(f"=IF(ISNUMBER({addr}),{addr}*{scale},0)")
                ranges.append(error_source(sheet, first, c, values))
                c += 1
            series.errBars = CustomErrors(
                errDir="y",
                errBarType="both",
                errValType="cust",
                plus=ranges[0],
                minus=ranges[1],
                noEndCap=not options.get("Error bar caps", True),
                spPr=GraphicalProperties(ln=LineProperties(solidFill=color, w=12500)),
            )
    for key, value in refs:
        ref = series_for(chart, sheet, cats, first, c, [value] * len(labels), key, LINES[key])
        ref.graphicalProperties.line.prstDash = "dash"
        c += 1
    if len(chart.series) > 255:
        raise ValueError("Excel supports at most 255 series. Filter the plot to fewer wafers.")
    return chart, len(labels)


def export_layer(
    layer,
    path,
    *,
    separate=False,
    columns=STATS[:3],
    sites=None,
    parameters=None,
    overlay=False,
    error="Min–Max",
    options=None,
    axes=None,
    across=2,
    target_book=None,
):
    """Export all source rows. Only the charts honor the optional Plot filters."""
    records = list(layer.sites())
    params = list(layer.parameters)
    if sites is None:
        sites = [(w, s) for w, s, _ in records]
    if parameters is None:
        parameters = params
    if not sites or not parameters or not records:
        raise ValueError("There are no sites or parameters to export.")
    book = Workbook() if target_book is None else target_book
    book.calculation.calcMode = "auto"
    book.calculation.fullCalcOnLoad = True
    prefix = "" if target_book is None else "TEM "
    data = book.active if target_book is None else book.create_sheet()
    data.title = prefix + "Measurement" if separate else "TEM"
    report = book.create_sheet(prefix + "Summary") if separate else data
    charts = book.create_sheet(prefix + "Plot") if separate else data
    sources, end, last = measures(data, records, params)
    summary_top = 2 if separate else end + 2
    top = 2 if separate else summary_top + 5 + len(records)
    bottom = top + 3 + ceil(len(parameters) / across) * 21
    source_start = end + 2 if separate else bottom
    write_statistics(data, sources, source_start, columns)
    results, _, summary_last = summary(report, data, summary_top, records, params, columns, sources)
    band(charts, top, "Wafer Overlay" if overlay else "Wafer Group", 8 * across)
    for sheet in {data, report, charts}:
        sheet.sheet_view.showGridLines = False
        sheet.sheet_format.defaultRowHeight = 16
        sheet.sheet_view.zoomScale = 90
        sheet.column_dimensions["A"].width = 2.5
        for j in range(2, max(last, summary_last, 8 * across + 1) + 1):
            sheet.column_dimensions[col(j)].width = 15 if j <= 7 else 13
        sheet.column_dimensions["B"].width = max(18, max(len(w) for w, _, _ in records) + 3)
        sheet.column_dimensions["C"].width = max(13, max(len(s) for _, s, _ in records) + 3)
        sheet.column_dimensions["D"].width = max(16, max(map(len, params)) + 3)
    data.freeze_panes = "E6" if separate else "B2"
    if separate:
        report.freeze_panes = "D5"
    # Keep helper rows outside both the visible tables and the chart footprints.
    first = bottom + 2 if separate else source_start + len(sources) + 2
    for i, p in enumerate(parameters):
        chart, rows = plot(
            charts,
            first,
            sites,
            p,
            results,
            overlay=overlay,
            error=error,
            options=options or {},
            axis=(axes or {}).get(p, {}),
        )
        x, y = 2 + (i % across) * 8, top + 2 + (i // across) * 21
        charts.add_chart(chart, f"{col(x)}{y}")
        charts.row_dimensions.group(first - 1, first + rows - 1, hidden=True)
        first += rows + 1
    if target_book is None:
        return save_atomic(book, path)
