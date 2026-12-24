"""Compact interactive legend shared by the Match panel and its larger view."""

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel,
                             QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .annotations import attach_point_hover
from .interactive import InteractivePlotWidget
from ..matching.scatter import scatter_color


class ScatterLegend(QWidget):
    def __init__(self, plot, *, enlarged=False):
        super().__init__(plot)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(1)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        bar.addWidget(self.title, 1)
        if not enlarged:
            expand = QToolButton()
            expand.setText("Enlarge")
            expand.clicked.connect(self.enlarge)
            bar.addWidget(expand)
        self.table = QTreeWidget()
        self.table.setAccessibleName("Scatter series, equations and R²")
        self.table.setHeaderLabels(["Series", "Linear fit", "R²"])
        self.table.setHeaderHidden(not enlarged)
        if not enlarged:
            self.table.setStyleSheet("QTreeWidget::item { height: 21px; padding: 1px 0; }")
        self.table.header().setMinimumSectionSize(76)
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.header().setStretchLastSection(False)
        if enlarged:
            self.table.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        else:
            self.table.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for column in (1, 2):
                self.table.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemChanged.connect(self._toggle)
        layout.addWidget(self.table)
        self.curves = []

    def _toggle(self, item, column):
        visible = item.checkState(0) == Qt.CheckState.Checked
        for curve in self.curves[self.table.indexOfTopLevelItem(item)]:
            curve.setVisible(visible)

    def draw(self, plot, title, series, raw, reference, rows, dies):
        self.title.setText(title)
        self.table.clear()
        self.curves = []
        for index, part in enumerate(series):
            color = scatter_color(index)
            curves = []
            ix = part.indices
            if len(ix):
                fill = QColor(color)
                fill.setAlpha(175)
                dots = plot.plot(raw[ix], reference[ix], name=part.label, pen=None, symbol="o",
                                 symbolSize=5, symbolBrush=fill, symbolPen=None)
                attach_point_hover(dots, dies[ix])
                plot.set_point_rows(dots.scatter, rows[ix])
                curves.append(dots)
            card = part.card
            equation, score = "Fit N/A", "R² N/A"
            if card:
                x = np.asarray(part.bounds)
                line = plot.plot(x, card.slope * x + card.intercept, antialias=True,
                                 pen=pg.mkPen(color, width=3 if part.active else 1.6))
                line.setZValue(1)
                curves.append(line)
                equation = f"y = {card.slope:.6g}x {'+' if card.intercept >= 0 else '−'} {abs(card.intercept):.6g}"
                if np.isfinite(card.r_squared):
                    score = f"R² {card.r_squared:.6g}"
            self.curves.append(curves)
            item = QTreeWidgetItem([part.label, equation, score])
            swatch = QPixmap(10, 10)
            swatch.fill(QColor(color))
            item.setIcon(0, QIcon(swatch))
            item.setCheckState(0, Qt.CheckState.Checked)
            if part.active:
                font = item.font(0)
                font.setBold(True)
                item.setFont(0, font)
            count = part.valid_pairs
            tip = part.label + (" · Card source" if part.active else "") + f" · {count} pairs\n{equation}   {score}"
            for column in range(3):
                item.setToolTip(column, tip)
            item.setData(0, Qt.ItemDataRole.UserRole, count)
            self.table.addTopLevelItem(item)

    def enlarge(self):
        parent = self.parentWidget()
        dialog = QDialog(parent)
        dialog.setWindowTitle(self.title.text())
        dialog.resize(960, 680)
        layout = QVBoxLayout(dialog)
        plot = InteractivePlotWidget(background=None, frame_tick_length=3)
        plot.showGrid(x=True, y=True, alpha=.18)
        for side in ("bottom", "left"):
            plot.setLabel(side, parent.getAxis(side).labelText)
        legend = ScatterLegend(plot, enlarged=True)
        layout.addWidget(legend)
        layout.addWidget(plot, 1)
        for index, curves in enumerate(self.curves):
            copies = []
            for curve in curves:
                opts = {key: curve.opts[key] for key in ("pen", "symbol", "symbolSize", "symbolBrush", "symbolPen")}
                copied = plot.plot(curve.xData, curve.yData, antialias=True, **opts)
                copied.setZValue(curve.zValue())
                if opts["symbol"]:
                    attach_point_hover(copied, curve.opts["data"])
                copies.append(copied)
            legend.curves.append(copies)
            item = self.table.topLevelItem(index).clone()
            count = item.data(0, Qt.ItemDataRole.UserRole)
            item.setText(0, f"{item.text(0)}  ·  n = {count}")
            legend.table.addTopLevelItem(item)
            legend._toggle(item, 0)
        legend.title.setText(self.title.text())
        legend.setFixedHeight(70 + min(5, len(self.curves)) * legend.table.sizeHintForRow(0))
        dialog.exec()
        dialog.deleteLater()
