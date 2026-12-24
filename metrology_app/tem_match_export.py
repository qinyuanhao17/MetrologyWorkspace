"""Native TEM chart references and Matplotlib output from the same projections."""
from copy import deepcopy
from io import BytesIO
from math import ceil
import numpy as np
from openpyxl.chart import ScatterChart, Series, Reference
from openpyxl.chart.marker import Marker
from openpyxl.chart.series import SeriesLabel
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter as letter

from .tem_export import CustomErrors, error_source
from .tem_radius import draw


def error_bars(series, sheet, start, column, pos, neg, color):
    series.errBars = CustomErrors(errDir="y", errBarType="both", errValType="cust",
        plus=error_source(sheet, start, column, pos), minus=error_source(sheet, start, column+1, neg),
        noEndCap=True, spPr=GraphicalProperties(ln=LineProperties(solidFill=color, w=12500)))


def marker(series, shape, size, color):
    series.marker = Marker(symbol=shape, size=size)
    series.marker.graphicalProperties.solidFill = color
    series.marker.graphicalProperties.line.solidFill = color
    series.graphicalProperties.line = LineProperties(noFill=True)


def trend(chart, data, helper):
    normal = chart.series[-1]
    start = helper.max_row + 2
    mask = data["Excluded"].to_numpy(bool)
    means = data["TEM Mean"].to_numpy(float)
    color = "ED7D31"
    for excluded in (False, True):
        valid = (mask == excluded) & np.isfinite(means)
        if not valid.any():
            continue
        series = normal
        if excluded:
            for i in np.flatnonzero(valid):
                helper.cell(start + int(i), 1, float(means[i]))
            series = deepcopy(normal)
            series.tx = SeriesLabel(v="TEM (Excluded)")
            ref = str(Reference(helper, min_col=1, min_row=start, max_row=start+len(data)-1))
            (series.yVal if isinstance(chart, ScatterChart) else series.val).numRef.f = ref
            marker(series, "x", 11, color)
            chart.series.append(series)
            chart._tem_connect = True
        series.errBars = None
        if data["Show errors"].any() and data.loc[valid, ["PosError", "NegError"]].notna().any().any():
            bars = [np.where(valid, data[k].fillna(0), 0).tolist() for k in ("PosError", "NegError")]
            error_bars(series, helper, start, 4 if excluded else 2, *bars, color)


def trend_bounds(data):
    mean = data["TEM Mean"].to_numpy(float)
    if not data["Show errors"].any():
        return mean
    return np.concatenate([mean + data["PosError"].fillna(0), mean - data["NegError"].fillna(0)])


def plot_trend(axis, rows, data, size, width, label):
    x = np.asarray(rows)
    y = data["TEM Mean"].to_numpy(float)
    excluded = data["Excluded"].to_numpy(bool)
    color = "#ED7D31"
    axis.plot(x[~excluded], y[~excluded], marker="o", markersize=size, color=color,
              linewidth=width, zorder=3, label=label)
    if excluded.any():
        axis.scatter(x[excluded], y[excluded], marker="x", s=80, color=color, zorder=4, label="TEM (Excluded)")
    if data["Show errors"].any():
        axis.errorbar(x, y, yerr=data[["NegError", "PosError"]].fillna(0).to_numpy().T,
                      color=color, fmt="none", linewidth=1)


def figure(model, p):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fig = Figure(figsize=(7, 4.3), layout="constrained")
    FigureCanvasAgg(fig)
    draw(fig.subplots(), model, p)
    return fig


def preview(model, p, _width):
    stream = BytesIO()
    figure(model, p).savefig(stream, format="png", dpi=120)
    return stream.getvalue()


def write_radius(sheet, model, native, images):
    from .excel_export import _embed_figure
    sheet.sheet_view.showGridLines = False
    opts = model.settings
    start = 2 + ceil(len(model.parameters)/2)*24
    addresses = {}
    for kind, field in (("OCD", "die"), ("TEM", "site")):
        sheet.cell(start, 1, kind + " Data").font = Font(bold=True, size=14)
        headers = ["Wafer ID", "Die Seq" if kind == "OCD" else "Site", "X (mm)", "Y (mm)", "Radius (mm)", *model.parameters]
        for j, name in enumerate(headers, 1):
            cell = sheet.cell(start+1, j, name)
            cell.data_type = "s"
            cell.font = Font(bold=True)
            sheet.column_dimensions[letter(j)].width = 15
        points = [pt for pt in model.points if pt["kind"].startswith(kind)]
        rows = {i: start+2+j for j, i in enumerate(sorted({pt["row"] for pt in points}))}
        for pt in points:
            i = rows[pt["row"]]
            for j, key in enumerate(("wafer", field, "x", "y", "radius"), 1):
                cell = sheet.cell(i, j, pt[key])
                if j <= 2:
                    cell.data_type = "s"
            col = 6 + model.parameters.index(pt["parameter"])
            sheet.cell(i, col, pt["value"])
            addresses[id(pt)] = (i, letter(col))
        start += len(rows) + 4
    first = start
    for index, p in enumerate(model.parameters):
        anchor = f"{'A' if index%2 == 0 else 'I'}{1 + index//2*24}"
        if not native:
            _embed_figure(sheet, figure(model, p), anchor, sheet.title + " " + p, images)
            continue
        chart = ScatterChart()
        chart.title, chart.scatterStyle = p, "marker"
        chart.width, chart.height = 17.5, 11
        chart.x_axis.title, chart.y_axis.title = "Radius (mm)", p
        chart.visible_cells_only = False
        chart._tem_grid = opts.get("grid", True)
        if not opts.get("legend", True):
            chart.legend = None
        for axis, limits in ((chart.x_axis, opts.get("xaxis", [0, 150, None])),
                             (chart.y_axis, opts.get("yaxis", {}).get(p, [None]*3))):
            axis.scaling.min, axis.scaling.max, axis.majorUnit = limits
        for title, color, (shape, size), pts in model.series(p):
            color = color.lstrip("#")
            for i, pt in enumerate(pts, first):
                row, col = addresses[id(pt)]
                for j, c in enumerate(("E", col), 1):
                    sheet.cell(i, j, f"=IF(ISNUMBER({c}{row}),{c}{row},NA())")
            x, y = [Reference(sheet, min_col=j, min_row=first, max_row=first+len(pts)-1) for j in (1, 2)]
            series = Series(y, x, title=title)
            marker(series, shape, size, color)
            if opts.get("errors") and any(pt.get("pos") is not None or pt.get("neg") is not None for pt in pts):
                bars = [[pt[k] or 0 for pt in pts] for k in ("pos", "neg")]
                error_bars(series, sheet, first, 3, *bars, color)
            chart.series.append(series)
            first += len(pts)
        if chart.series:
            sheet.add_chart(chart, anchor)
    if first > start:
        sheet.row_dimensions.group(start, first-1, hidden=True)
