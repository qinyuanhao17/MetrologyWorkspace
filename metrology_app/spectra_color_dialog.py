"""Spectrum legend color picker with a viewer-local custom palette."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, qGray
from PyQt6.QtWidgets import QColorDialog, QGridLayout, QLabel, QPushButton, QToolButton, QVBoxLayout, QWidget


# Tableau Category10 (Matplotlib tab10), in its standard categorical order.
# https://matplotlib.org/stable/gallery/color/named_colors.html
CHANNEL_COLORS = (
    "#1F77B4", "#FF7F0E", "#2CA02C", "#D62728", "#9467BD",
    "#8C564B", "#E377C2", "#7F7F7F", "#BCBD22", "#17BECF",
)
PRESETS = CHANNEL_COLORS + ("#003F5C", "#00856A", "#D4A017", "#A51C59", "#7047EB", "#151515")


class SpectrumColorDialog(QColorDialog):
    def __init__(self, current, viewer):
        super().__init__(current, viewer)
        self.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog)
        self.setWindowTitle("Spectrum color")
        self.used = viewer.visible_color_labels()
        self.custom_colors = viewer.custom_colors
        self.slot = next((i for i, color in enumerate(self.custom_colors) if color is None), 0)
        self.swatches = []
        palette = QWidget()
        grid = QGridLayout(palette)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setSpacing(5)
        for index, color in enumerate((*PRESETS, *self.custom_colors)):
            button = QToolButton()
            button.setFixedSize(22, 18)
            button.clicked.connect(lambda _, i=index: self._select(i))
            grid.addWidget(button, index // 8, index % 8)
            self.swatches.append(button)
            self._paint_swatch(index, color)
        self.usage = QLabel()
        self.usage.setTextFormat(Qt.TextFormat.PlainText)
        grid.addWidget(self.usage, 3, 0, 1, 8)
        self.currentColorChanged.connect(self._show_usage)
        self._show_usage(self.currentColor())
        self.add_color = QPushButton("Add to Custom Colors")
        self.add_color.setAutoDefault(False)
        self.add_color.clicked.connect(self._store)
        self._install_palette(palette)

    def _install_palette(self, palette):
        # Qt's fixed 16-slot well is shared across dialogs. Replace only the
        # custom section, leaving Basic colors and the color editor intact.
        wells = [label for label in self.findChildren(QLabel)
                 if label.buddy() is not None and label.buddy().inherits("QColorWell")]
        if len(wells) == 2:
            label = wells[-1]
            well = label.buddy()
            for layout in self.findChildren(QVBoxLayout):
                index = layout.indexOf(well)
                if 0 <= index < layout.count() - 1:
                    add = layout.itemAt(index + 1).widget()
                    if isinstance(add, QPushButton):
                        well.hide()
                        add.hide()
                        layout.insertWidget(index, palette)
                        layout.insertWidget(index + 1, self.add_color)
                        label.setBuddy(self.swatches[0])
                        return
        # Keep the palette usable if a future Qt release changes the layout.
        self.layout().insertWidget(1, palette)
        self.layout().insertWidget(2, self.add_color)

    def _show_usage(self, color):
        labels = self.used.get(color.name(), ())
        status = f"In use ({len(labels)})" if labels else "Available"
        self.usage.setText(f"{color.name().upper()}   {status}")
        self.usage.setToolTip("\n".join(labels))

    def _paint_swatch(self, index, color):
        button = self.swatches[index]
        name = f"Preset {index + 1}" if index < 16 else f"Custom {index - 15}"
        labels = self.used.get(QColor(color).name(), ()) if color else ()
        text = f"{name}  {color or 'Select slot, then add a color'}"
        if labels:
            text += "  In use"
            mark = QPixmap(14, 12)
            mark.fill(Qt.GlobalColor.transparent)
            painter = QPainter(mark)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            ink = "#101010" if qGray(QColor(color).rgb()) > 145 else "#ffffff"
            painter.setPen(QPen(QColor(ink), 2.2))
            painter.drawLine(2, 6, 5, 9)
            painter.drawLine(5, 9, 12, 2)
            painter.end()
            button.setIcon(QIcon(mark))
        else:
            button.setIcon(QIcon())
        button.setAccessibleName(text)
        button.setToolTip("\n".join([text, *labels]))
        button.setStyleSheet(
            "QToolButton { background: " + (color or "#ffffff") + "; border: 1px solid #aeafb6; }"
            "QToolButton:hover, QToolButton:focus { border: 2px solid palette(highlight); }")

    def _select(self, index):
        if index < len(PRESETS):
            color = PRESETS[index]
        else:
            self.slot = index - len(PRESETS)
            color = self.custom_colors[self.slot]
        if color:
            self.setCurrentColor(QColor(color))

    def _store(self):
        color = self.currentColor().name()
        self.custom_colors[self.slot] = color
        self._paint_swatch(len(PRESETS) + self.slot, color)
        self.slot = (self.slot + 1) % len(self.custom_colors)

    @classmethod
    def pick(cls, current, viewer):
        dialog = cls(current, viewer)
        try:
            return dialog.currentColor() if dialog.exec() else QColor()
        finally:
            dialog.deleteLater()
