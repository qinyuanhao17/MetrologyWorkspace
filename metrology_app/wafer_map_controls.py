"""Compact, collapsible controls for the shared wafer-map renderers."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from .plot import PlotOptions
from .map_style import MAP_PRESENTATION_FIELDS, MAP_STYLE_FIELDS


class MapSettingsPanel(QFrame):
    def __init__(self, page, appearance, coordinates):
        super().__init__(objectName="waferMapSettings")
        self.page = page
        # Reuse the existing widgets and their connections, including saved WKB
        # control names. Discard only the old single-row arrangement and labels.
        for row in (appearance, coordinates):
            while row.count():
                item = row.takeAt(0)
                if isinstance(item.widget(), QLabel) and item.widget() is not page.page_label:
                    item.widget().deleteLater()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        page.map_settings_expanded = QCheckBox("Plot settings")
        page.map_settings_expanded.setToolTip("Expand or collapse the wafer-map drawing settings.")
        layout.addWidget(page.map_settings_expanded)
        self.tabs = QTabWidget(objectName="waferMapSettingsTabs")
        self.tabs.setMinimumHeight(280)
        self.tabs.setMaximumHeight(300)
        layout.addWidget(self.tabs)
        page.map_settings_expanded.toggled.connect(self.tabs.setVisible)
        self.tabs.hide()
        defaults = PlotOptions()

        def combo(name, entries):
            control = QComboBox()
            for title, value in entries:
                control.addItem(title, value)
            control.setCurrentIndex(max(0, control.findData(getattr(defaults, name))))
            setattr(page, name, control)
            return control

        def number(name, low, high, step=1, decimals=None):
            control = QSpinBox() if decimals is None else QDoubleSpinBox()
            if decimals is not None:
                control.setDecimals(decimals)
            control.setRange(low, high)
            control.setSingleStep(step)
            control.setValue(getattr(defaults, name))
            control.setKeyboardTracking(False)
            setattr(page, name, control)
            return control

        combo("interpolation", [("RBF", "rbf"), ("Cubic", "cubic")])
        combo("fill_style", [("Continuous", "smooth"), ("Contour bands", "bands")])
        combo("palette_style", [("Soft colors", "soft"), ("Original colors", "original")])
        number("contour_levels", 5, 30)
        page.contour_levels.setObjectName("mapContourLevels")
        page.page_size.setObjectName("mapPageSize")
        number("contour_width", .1, 3., .1, 1)
        number("contour_opacity", .1, 1., .1, 1)
        combo("contour_color", [("Contrast", "contrast"), ("Match palette", "palette")])
        combo("point_color", [("Black", "black"), ("Match palette", "palette"), ("Red", "red")])
        number("point_size", 1., 100., 1., 1)
        number("point_opacity", .1, 1., .1, 1)
        number("point_linewidth", .1, 3., .1, 1)
        combo("point_edge", [("White", "white"), ("Black", "black")])
        combo("boundary_style", [("Solid", "solid"), ("Dashed", "dashed"), ("Hidden", "hidden")])
        page.grid = QCheckBox("Coordinate grid")
        combo("statistics", [("Min / Max / Mean", "summary"),
                              ("Min / Max / Range / STD", "extended"), ("Hidden", "none")])
        combo("statistics_position", [("Above map", "top"), ("Below map", "bottom")])
        page.statistics.setToolTip("Statistics use measured values. STD is population standard deviation (ddof=0).")
        page.point_size.setToolTip("Marker area in points squared, as in Matplotlib scatter.")
        page.interpolation.setToolTip("RBF supports edge continuation. Cubic leaves the area outside measured samples blank.")

        def tab(title, rows):
            content = QWidget(objectName="waferMapSettingsContent")
            grid = QGridLayout(content)
            grid.setContentsMargins(12, 8, 12, 8)
            grid.setHorizontalSpacing(12)
            for row, pairs in enumerate(rows):
                for column, (label, control) in enumerate(pairs):
                    if label:
                        grid.addWidget(QLabel(label, objectName="muted"), row, column*2)
                    grid.addWidget(control, row, column*2+1,
                                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            grid.setColumnStretch(1, 1)
            grid.setColumnStretch(3, 1)
            grid.setRowStretch(len(rows), 1)
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(content)
            self.tabs.addTab(scroll, title)

        tab("Surface & coordinates", [
            [("X", page.x_column), ("Y", page.y_column)],
            [("Diameter", page.diameter), ("Interpolation", page.interpolation)],
            [("", page.fill_edge), ("", page.shared)],
        ])
        tab("Fill & contours", [
            [("Fill", page.fill_style), ("Levels", page.contour_levels)],
            [("Color", page.color_map), ("Palette", page.palette_style)],
            [("Color range", page.color_range), ("Fill opacity", page.opacity)],
            [("", page.contour), ("", page.scale_bar)],
            [("Line width", page.contour_width), ("Line opacity", page.contour_opacity)],
            [("Line color", page.contour_color)],
        ])
        tab("Measurement points", [
            [("", page.points), ("", page.labels)],
            [("Color", page.point_color), ("Size (pt²)", page.point_size)],
            [("Opacity", page.point_opacity), ("Value decimals", page.point_decimals)],
            [("", page.point_outline), ("Outline width", page.point_linewidth)],
            [("Outline color", page.point_edge)],
        ])
        tab("Layout & statistics", [
            [("Font", page.font_size), ("Export resolution", page.resolution)],
            [("Boundary", page.boundary_style), ("", page.grid)],
            [("Statistics", page.statistics), ("Position", page.statistics_position)],
        ])
        self.navigation = QHBoxLayout()
        self.navigation.addWidget(QLabel("Wafers / page", objectName="muted"))
        for control in (page.page_size, page.page_back, page.page_label, page.page_next):
            self.navigation.addWidget(control)
        self.navigation.addStretch()

        for name in MAP_PRESENTATION_FIELDS:
            control = getattr(page, name)
            if name == "palette_style":
                control.currentIndexChanged.connect(self._palette_changed)
            elif isinstance(control, QComboBox):
                control.currentIndexChanged.connect(page.queue_plot_style)
            elif isinstance(control, QCheckBox):
                control.toggled.connect(page.queue_plot_style)
            else:
                control.valueChanged.connect(page.queue_plot_style)
        page.interpolation.currentIndexChanged.connect(self._algorithm_changed)
        self.defaults = {"map_settings_expanded": False}
        for name in MAP_STYLE_FIELDS:
            control = getattr(page, name)
            self.defaults[name] = (control.currentText() if isinstance(control, QComboBox) else
                                   control.isChecked() if isinstance(control, QCheckBox) else control.value())
        self.refresh_enabled()

    def refresh_enabled(self):
        cubic = self.page.interpolation.currentData() == "cubic"
        self.page.fill_edge.setEnabled(not cubic)
        self.page.fill_edge.setToolTip(
            "Cubic leaves the area outside the measured sample hull blank." if cubic else
            "Estimate the unmeasured edge by mirroring outer samples before interpolation.")

    def _algorithm_changed(self, *_):
        self.refresh_enabled()
        self.page.refresh_fill_edge()

    def _palette_changed(self, *_):
        self.page.change_colormap()
