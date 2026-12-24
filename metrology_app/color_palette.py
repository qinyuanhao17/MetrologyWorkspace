"""Wafer colors shared by interactive plots and exported series."""
from math import cos, sin, radians

DEFAULT = ("#306BC9", "#DB713B", "#00897B", "#885AB9", "#B34369")


def palette(count, lightness=.70, chroma=.10, hue=15):
    def linear(c, angle):
        a, b = c*cos(angle), c*sin(angle)
        l = (lightness + .3963377774*a + .2158037573*b)**3
        m = (lightness - .1055613458*a - .0638541728*b)**3
        s = (lightness - .0894841775*a - 1.291485548*b)**3
        return (4.0767416621*l-3.3077115913*m+.2309699292*s,
                -1.2684380046*l+2.6097574011*m-.3413193965*s,
                -.0041960863*l-.7034186147*m+1.707614701*s)

    angles = [radians(hue + 360*i/count) for i in range(count)]
    low, high = 0, chroma
    for _ in range(22):
        mid = (low+high)/2
        if all(0 <= v <= 1 for angle in angles for v in linear(mid, angle)):
            low = mid
        else:
            high = mid

    def channel(v):
        return int(.5 + 255*(12.92*v if v <= .0031308 else 1.055*v**(1/2.4)-.055))
    return ["#" + "".join(f"{channel(v):02X}" for v in linear(low, angle)) for angle in angles]


def colors(wafers, state):
    ids = list(dict.fromkeys(wafers))
    mode = state.get("mode", "Default")
    generated = (palette(len(ids), state.get("light", 70)/100, state.get("chroma", 10)/100, state.get("hue", 15))
                 if mode == "Auto Palette" else [DEFAULT[i % len(DEFAULT)] for i in range(len(ids))])
    saved = state.get("colors", {})
    if mode == "Custom" or set(ids) == set(saved):
        return {w: saved.get(w, color) for w, color in zip(ids, generated)}
    return dict(zip(ids, generated))


def choose_palette(parent, wafers, current):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QFormLayout, QSlider, QComboBox, QPushButton,
                                 QLabel, QColorDialog, QCheckBox, QDialogButtonBox, QTableWidget)
    dialog = QDialog(parent)
    dialog.setWindowTitle("Color Palette")
    dialog.resize(480, 470)
    body = QVBoxLayout(dialog)
    form = QFormLayout()
    body.addLayout(form)
    mode = QComboBox()
    mode.addItems(["Default", "Auto Palette", "Custom"])
    mode.setCurrentText(current.get("mode", "Default"))
    form.addRow("Mode", mode)
    sliders = {}
    for key, title, lo, hi, default in (("light", "Lightness", 35, 90, 70),
                                        ("chroma", "Chroma", 3, 16, 10), ("hue", "Start Hue", 0, 359, 15)):
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(lo, hi)
        slider.setValue(current.get(key, default))
        sliders[key] = (slider, title, default)
        form.addRow(title, slider)
    dark = QCheckBox("Dark preview")
    strip = QLabel()
    table = QTableWidget(len(wafers), 2)
    table.setHorizontalHeaderLabels(["Wafer ID", "HEX / RGB"])
    table.horizontalHeader().setStretchLastSection(True)
    for widget in (dark, strip, table):
        body.addWidget(widget)
    state = {"colors": colors(wafers, current)}

    def edit(w):
        color = QColorDialog.getColor(QColor(state["colors"][w]), dialog)
        if color.isValid():
            mode.setCurrentText("Custom")
            state["colors"][w] = color.name().upper()
            refresh()

    def refresh():
        state["mode"] = mode.currentText()
        for key, (slider, title, _) in sliders.items():
            v = state[key] = slider.value()
            slider.setEnabled(state["mode"] == "Auto Palette")
            suffix = f"{v}%" if key == "light" else f"{v/100:.2f}" if key == "chroma" else f"{v}°"
            form.labelForField(slider).setText(title + "  " + suffix)
        if state["mode"] != "Custom":
            state.pop("colors", None)
        state["colors"] = colors(wafers, state)
        background = "#222631" if dark.isChecked() else "#ffffff"
        strip.setStyleSheet(f"background:{background};font-size:22px")
        strip.setText("".join(f'<span style="color:{c}">██</span>' for c in state["colors"].values()))
        for i, (w, c) in enumerate(state["colors"].items()):
            label = QLabel(w)
            label.setStyleSheet(f"background:{background};color:{c};padding-left:8px")
            table.setCellWidget(i, 0, label)
            button = QPushButton(c)
            button.setStyleSheet(f"background:{c};color:{'black' if QColor(c).lightness()>130 else 'white'}")
            button.clicked.connect(lambda _, key=w: edit(key))
            table.setCellWidget(i, 1, button)

    def reset():
        for slider, _, default in sliders.values():
            slider.setValue(default)
        mode.setCurrentIndex(0)
        refresh()

    for slider, _, _ in sliders.values():
        slider.valueChanged.connect(refresh)
    mode.currentTextChanged.connect(refresh)
    dark.toggled.connect(refresh)
    buttons = QDialogButtonBox()
    for title, role, action in (("Reset Defaults", "ResetRole", reset), ("Cancel", "RejectRole", dialog.reject),
                                ("Apply", "AcceptRole", dialog.accept)):
        buttons.addButton(title, getattr(QDialogButtonBox.ButtonRole, role)).clicked.connect(action)
    body.addWidget(buttons)
    refresh()
    if dialog.exec():
        return state
