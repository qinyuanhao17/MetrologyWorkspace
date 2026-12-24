"""Cell-linked native Match series, sharing one row permutation across parameters."""

from math import ceil
from typing import NamedTuple

import numpy as np
from openpyxl.chart import Reference, Series
from openpyxl.chart.data_source import NumData, NumVal
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.legend import LegendEntry
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.chart.trendline import Trendline, TrendlineLabel
from openpyxl.drawing.line import LineProperties
from openpyxl.utils.cell import quote_sheetname

from .matching.scatter import scatter_color


class _SeriesRange(NamedTuple):
    label: str
    active: bool
    column: int
    first: int
    last: int
    fit: bool
    caches: tuple[NumData, NumData]


class ScatterTable:
    def __init__(self, helper, stage, groups):
        self.helper = helper
        self.groups = groups
        self.ranges = {}
        self.base = max(11, helper.max_column) + 2
        helper.cell(1, self.base, f"{stage} Source row")
        helper.cell(1, self.base + 1, "Series")
        row = 2
        for label, _, rows in groups:
            for source in rows:
                helper.cell(row, self.base, int(source) + 1)
                helper.cell(row, self.base + 1, label).data_type = "s"
                row += 1

    def add_parameter(self, original, parameter, source_rows, raw, reference):
        """Read visible unadjusted PMISH and Reference cells by original row identity."""
        column = self.base + 2 + 2 * len(self.ranges)
        for offset, axis in enumerate(("PMISH", "Reference")):
            self.helper.cell(1, column + offset, f"{parameter} {axis}").data_type = "s"
        positions = {row: i for i, row in enumerate(source_rows)}
        prefix = quote_sheetname(original.title) + "!"
        ranges = self.ranges[parameter] = []
        row = 2
        for label, active, rows in self.groups:
            first = row
            for source in rows:
                key = parameter, int(source)
                x = prefix + original._pmish_cells[key]
                y = prefix + original._reference_cells[key]
                valid = f"AND(ISNUMBER({x}),ISNUMBER({y}))"
                self.helper.cell(row, column, f"=IF({valid},{x},NA())")
                self.helper.cell(row, column + 1, f"=IF({valid},{y},NA())")
                row += 1
            indices = [positions[r] for r in rows]
            x, y = raw[indices], reference[indices]
            valid = np.flatnonzero(np.isfinite(x) & np.isfinite(y))
            fit = len(valid) >= 2 and bool(np.ptp(x[valid]) > 0)
            # Excel needs the initial values to honour hidden trendline legend entries.
            caches = tuple(NumData(ptCount=len(rows), pt=[NumVal(idx=int(i), v=values[i]) for i in valid])
                           for values in (x, y))
            ranges.append(_SeriesRange(label, active, column, first, row - 1, fit, caches))

    def add_series(self, chart, parameter, style):
        ranges = self.ranges[parameter]
        fits = sum(entry.fit for entry in ranges)
        columns = min(2, max(1, fits))
        rows = max(1, ceil(fits / columns))
        step = min(.105, .46 / rows)
        top = .11 + rows * step if fits else .11
        bottom = .76 if len(ranges) <= 6 else .68
        chart.layout = Layout(manualLayout=ManualLayout(
            layoutTarget="inner", xMode="edge", yMode="edge", x=.13, y=top, w=.81, h=bottom - top))
        fit_index = 0
        for index, (label, active, column, first, last, fit, caches) in enumerate(ranges):
            points = Series(Reference(self.helper, min_col=column+1, min_row=first, max_row=last),
                            Reference(self.helper, min_col=column, min_row=first, max_row=last), title=label)
            points.xVal.numRef.numCache, points.yVal.numRef.numCache = caches
            color = scatter_color(index).lstrip("#")
            points.graphicalProperties.line.noFill = True
            style(points, index, color=color, marker_size=5)
            chart.series.append(points)
            if not fit:
                continue
            r, c = divmod(fit_index, columns)
            x = .06 + c * .48 if columns == 2 else .29
            label_layout = ManualLayout(xMode="edge", yMode="edge", x=x, y=.095 + r * step, w=.41, h=step)
            points.trendline = Trendline(trendlineType="linear", dispEq=True, dispRSqr=True,
                spPr=GraphicalProperties(ln=LineProperties(
                    solidFill=color, w=28575 if active else 19050, prstDash="solid")),
                trendlineLbl=TrendlineLabel(layout=Layout(manualLayout=label_layout)))
            # Keep the coloured series keys without redundant Linear(...) entries.
            chart.legend.legendEntry.append(LegendEntry(idx=len(ranges) + fit_index, delete=True))
            fit_index += 1
