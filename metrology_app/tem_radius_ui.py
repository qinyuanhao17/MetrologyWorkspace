"""Type2 TEM Radius page and transactional settings dialogs."""
from copy import deepcopy
from math import ceil

from PyQt6.QtCore import Qt, QSignalBlocker
from PyQt6.QtGui import QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
                             QLabel, QMenu, QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
                             QToolTip, QVBoxLayout, QWidget)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure

from .color_palette import choose_palette
from .tem_radius import MARKERS, STYLES, coordinates, dies, distance, draw, number, project, wafers


def button(layout, label, action):
    control = QPushButton(label)
    control.clicked.connect(lambda: action())
    layout.addWidget(control)
    return control


def combo(layout, choices):
    box = QComboBox()
    box.addItems(choices)
    layout.addWidget(box)
    return box


def bar(layout):
    line = QHBoxLayout()
    layout.addLayout(line)
    return line


def finish(dialog, layout, apply):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Apply)
    buttons.rejected.connect(dialog.reject)
    buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(apply)
    layout.addWidget(buttons)


class CoordinateDialog(QDialog):
    def __init__(self, parent, raw, config):
        super().__init__(parent)
        self.setWindowTitle("Coordinate Settings")
        self.resize(760, 550)
        self.raw = raw
        self.config = deepcopy(config)
        self.rows = self.config.get("rows", [])
        self.history, self.future = [], []
        layout = QVBoxLayout(self)
        line = bar(layout)
        self.mode = combo(line, ["Raw Data Columns", "Manual Input"])
        self.mode.setCurrentIndex(int(config.get("manual", False)))
        self.fields = []
        for k in ("x", "y"):
            box = combo(line, [k.upper() + " (mm)…", *raw.columns])
            box.setCurrentIndex(max(0, box.findText(config.get(k, ""))))
            self.fields.append(box)
        self.paste_button = button(line, "Paste X/Y", self.paste)
        self.clear_button = button(line, "Clear", lambda: self.change([]))
        layout.addWidget(QLabel("Use physical coordinates in mm. Manual rows must follow Raw Data order, even when counts match."))
        self.table = QTableWidget()
        layout.addWidget(self.table)
        self.table.cellChanged.connect(self.changed)
        self.status = QLabel()
        layout.addWidget(self.status)
        for box in [self.mode, *self.fields]:
            box.currentIndexChanged.connect(self.refresh)
        for key, action in [("Paste", self.paste), ("Undo", lambda: self.move(self.history, self.future)),
                            ("Redo", lambda: self.move(self.future, self.history))]:
            QShortcut(QKeySequence(getattr(QKeySequence.StandardKey, key)), self.table, activated=action)
        finish(self, layout, self.accept)
        self.refresh()

    def refresh(self):
        manual = bool(self.mode.currentIndex())
        self.config.update(manual=manual, rows=self.rows)
        for key, box in zip(("x", "y"), self.fields):
            box.setVisible(not manual)
            self.config[key] = box.currentText() if box.currentIndex() else ""
        self.clear_button.setVisible(manual)
        self.paste_button.setVisible(manual)
        data = coordinates(self.raw, self.config)
        headers = ["Row"] + ([] if manual else ["Wafer ID", "Die Seq"]) + ["X (mm)", "Y (mm)", "Radius"]
        with QSignalBlocker(self.table):
            self.table.clear()
            self.table.setColumnCount(len(headers))
            self.table.setHorizontalHeaderLabels(headers)
            self.table.verticalHeader().hide()
            self.table.setRowCount(len(data) + int(manual))
            labels, seq = wafers(self.raw), dies(self.raw)
            missing = []
            for i in range(self.table.rowCount()):
                row = data[i] if i < len(data) else ["", ""]
                r = distance(row)
                if r is None and i < len(data):
                    missing.append(i+1)
                cells = [i+1] + ([] if manual else [labels[i], seq[i]]) + list(row) + ["" if r is None else f"{r:.6g}"]
                for j, v in enumerate(cells):
                    item = QTableWidgetItem(str(v))
                    if manual and j in (1, 2):
                        item.setBackground(QColor(60, 160, 215, 60))
                    else:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(i, j, item)
        self.status.setText(f"{len(data)-len(missing)}/{len(data)} valid · {len(missing)} skipped · Raw Data {len(self.raw)}")
        if missing:
            self.status.setToolTip("Invalid rows: " + ", ".join(map(str, missing)))
            self.table.scrollToItem(self.table.item(missing[0]-1, 0))

    def change(self, rows):
        self.history.append(self.rows)
        self.future.clear()
        self.rows = rows
        self.refresh()

    def move(self, source, target):
        if self.mode.currentIndex() and source:
            target.append(self.rows)
            self.rows = source.pop()
            self.refresh()

    def changed(self, i, j):
        if self.mode.currentIndex() and j in (1, 2):
            rows = deepcopy(self.rows)
            if i == len(rows):
                rows.append(["", ""])
            rows[i][j-1] = self.table.item(i, j).text()
            self.change(rows)

    def paste(self):
        if not self.mode.currentIndex():
            return
        rows = [line.split("\t") for line in QApplication.clipboard().text().splitlines()]
        if not rows or any(len(row) != 2 for row in rows):
            QMessageBox.warning(self, "Paste X/Y", "Copy two columns from Excel.")
            return
        self.change(rows)


class RadiusPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.page, self.focus, self.model = 0, None, None
        layout = QVBoxLayout(self)
        line = bar(layout)
        button(line, "Coordinate Settings", self.coordinates)
        self.count = QLabel(objectName="coordinateStatus")
        line.addWidget(self.count)
        button(line, "Plot Settings", self.settings)
        line.addWidget(QLabel("Data Source"))
        self.source = combo(line, ["Full Data", "Match Workbook Selection"])
        line.addStretch()
        line = bar(layout)
        self.filters = {k: button(line, k.title(), lambda key=k: self.filter(key)) for k in ("wafers", "parameters")}
        self.layout_box = combo(line, ["2 × 2", "1 × 1", "1 × 2", "2 × 1"])
        self.checks = {}
        for k in ("tem", "legend"):
            check = self.checks[k] = QCheckBox("Show TEM" if k == "tem" else "Show Legend")
            line.addWidget(check)
            check.toggled.connect(self.changed)
        self.source.currentIndexChanged.connect(self.changed)
        self.layout_box.currentIndexChanged.connect(self.changed)
        line.addStretch()
        self.canvas = FigureCanvasQTAgg(Figure(layout="constrained"))
        self.canvas.mpl_connect("button_press_event", self.zoom)
        self.canvas.mpl_connect("motion_notify_event", self.hover)
        self.message = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.message, 1, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        self.action = button(layout, "Coordinate Settings", self.coordinates)
        layout.addWidget(self.canvas, 10)
        self.spacer = QWidget()
        layout.addWidget(self.spacer, 1)
        line = bar(layout)
        self.status = QLabel()
        line.addWidget(self.status, 1)
        button(line, "‹", lambda: self.turn(-1))
        self.pages = QLabel()
        line.addWidget(self.pages)
        button(line, "›", lambda: self.turn(1))

    @property
    def opts(self):
        return self.window.tem.state.get("radius", {})

    def update_options(self, options):
        self.window.tem.state["radius"] = options
        self.window.document.identity_timer.start()
        self.page, self.focus = 0, None
        self.refresh()

    def changed(self):
        self.update_options(dict(self.opts, selection=bool(self.source.currentIndex()),
                                 layout=self.layout_box.currentIndex(), **{k: v.isChecked() for k, v in self.checks.items()}))

    def coordinates(self):
        w = self.window
        stage = w.result_mode.currentText().lower()
        configs = w.tem.state.get("coordinates", {})
        config = configs.get(stage, next(iter(configs.values()), {}))
        dialog = CoordinateDialog(self, w._active_raw_frame(), config)
        if dialog.exec():
            w.tem.state.setdefault("coordinates", {})[stage] = dialog.config
            w.document.identity_timer.start()
            self.refresh()

    def filter(self, key):
        w = self.window
        choices = (list(dict.fromkeys(wafers(w._active_raw_frame()))) if key == "wafers"
                   else list(w.result.parameter_names) if w.result else [])
        opts = dict(self.opts)
        menu = QMenu(self)
        all_action = menu.addAction("All")
        actions = {}
        for name in choices:
            action = actions[name] = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name in opts.get(key, choices))
        chosen = menu.exec(self.filters[key].mapToGlobal(self.filters[key].rect().bottomLeft()))
        if chosen:
            if chosen is all_action:
                opts.pop(key, None)
            else:
                opts[key] = [n for n, a in actions.items() if a.isChecked()]
            self.update_options(opts)

    def settings(self):
        opts = deepcopy(self.opts)
        dialog = QDialog(self)
        dialog.setWindowTitle("Plot Settings")
        dialog.resize(600, 485)
        layout = QVBoxLayout(dialog)
        labels = list(dict.fromkeys(wafers(self.window._active_raw_frame())))

        def palette():
            state = choose_palette(dialog, labels, opts.get("palette", {}))
            if state:
                opts["palette"] = state

        line = bar(layout)
        button(line, "Color Palette", palette)
        checks = {}
        for key, label in (("grid", "Grid"), ("excluded", "Show excluded TEM"), ("errors", "Show TEM Error Bars")):
            check = checks[key] = QCheckBox(label)
            check.setChecked(opts.get(key, key != "errors"))
            line.addWidget(check)
        markers = {}
        for kind, default in STYLES.items():
            line = bar(layout)
            line.addWidget(QLabel(kind))
            shape = combo(line, list(MARKERS))
            size = QSpinBox()
            size.setRange(2, 72)
            line.addWidget(size)
            markers[kind] = shape, size
            shape.setCurrentText(opts.get(kind, default)[0])
            size.setValue(opts.get(kind, default)[1])
        names = list(self.window.result.parameter_names) if self.window.result else []
        table = QTableWidget(len(names)+1, 3)
        table.setHorizontalHeaderLabels(["Min", "Max", "Step"])
        table.setVerticalHeaderLabels(["Radius (mm)", *names])
        layout.addWidget(QLabel("Clear limits for automatic scaling."))
        layout.addWidget(table)

        def fill():
            for i, limits in enumerate([opts.get("xaxis", [0, 150, None])] +
                                       [opts.get("yaxis", {}).get(p, [None]*3) for p in names]):
                for j, v in enumerate(limits):
                    table.setItem(i, j, QTableWidgetItem("" if v is None else str(v)))

        def reset():
            for key in ("xaxis", "yaxis", "palette"):
                opts.pop(key, None)
            for k, (shape, size) in markers.items():
                shape.setCurrentText(STYLES[k][0])
                size.setValue(STYLES[k][1])
            for k, c in checks.items():
                c.setChecked(k != "errors")
            fill()

        def apply():
            axes = []
            for i in range(table.rowCount()):
                texts = [table.item(i, j).text().strip() for j in range(3)]
                lo, hi, step = map(number, texts)
                if (any(t and number(t) is None for t in texts) or (step is not None and step <= 0)
                        or (lo is not None and hi is not None and hi <= lo)):
                    QMessageBox.warning(dialog, "Axis", "Enter finite limits, Max above Min and a positive Step.")
                    return
                axes.append([lo, hi, step])
            opts.update(xaxis=axes[0], yaxis=dict(zip(names, axes[1:])))
            opts.update({k: c.isChecked() for k, c in checks.items()})
            opts.update({k: [s.currentText(), n.value()] for k, (s, n) in markers.items()})
            dialog.accept()

        fill()
        button(layout, "Reset Defaults", reset)
        finish(dialog, layout, apply)
        if dialog.exec():
            self.update_options(opts)

    def turn(self, delta):
        self.page += delta
        self.refresh()

    def zoom(self, event):
        if event.dblclick and event.inaxes:
            self.focus = None if self.focus else event.inaxes.get_title()
            self.refresh()

    def hover(self, event):
        if event.inaxes:
            for artist in reversed(event.inaxes.collections):
                if hasattr(artist, "tem_points"):
                    hit, info = artist.contains(event)
                    if hit:
                        pt = artist.tem_points[info["ind"][0]]
                        text = "\n".join(f"{k.title()}  {v}" for k, v in pt.items()
                                         if k != "row" and v is not None)
                        QToolTip.showText(self.canvas.cursor().pos(), text, self.canvas)
                        return
        QToolTip.hideText()

    def refresh(self, *_):
        w = self.window
        if not w.tem.active or w.results_tabs.currentWidget() is not self:
            return
        opts = self.opts
        for k, check in self.checks.items():
            with QSignalBlocker(check):
                check.setChecked(opts.get(k, True))
        for control, index in ((self.source, int(opts.get("selection", False))), (self.layout_box, opts.get("layout", 0))):
            with QSignalBlocker(control):
                control.setCurrentIndex(index)
        for k, b in self.filters.items():
            b.setText(k.title() + " · " + (str(len(opts[k])) if k in opts else "All"))
        fig = self.canvas.figure
        fig.clear()
        self.model = None
        raw = w._active_raw_frame()
        config = w.tem.state.get("coordinates", {}).get(w.result_mode.currentText().lower(), {})
        rows = coordinates(raw, config)
        valid = sum(distance(row) is not None for row in rows)
        skipped = len(rows) - valid
        mismatch = len(rows) != len(raw)
        self.count.setText(f"{len(rows)} coordinates / {len(raw)} Raw Data rows" if mismatch
                           else f"{valid}/{len(rows)} valid · {skipped} skipped")
        status = "mismatch" if mismatch else "partial" if skipped else "valid" if valid else "empty"
        if self.count.property("status") != status:
            self.count.setProperty("status", status)
            self.count.style().unpolish(self.count)
            self.count.style().polish(self.count)
        message = ""
        if len(rows) != len(raw):
            message = f"Raw Data: {len(raw)} rows · Manual coordinates: {len(rows)} rows\nCoordinates retained."
        elif not w._analysis_current or not w.result or not w.workbook:
            message = "Waiting for matching data."
        else:
            from copy import copy
            book = copy(w.workbook)
            book.tem = w.tem.state
            self.model = project(book, w.result)
            message = self.model.message
            if not self.model.parameters:
                message = "Select at least one parameter."
        self.spacer.setVisible(bool(message))
        self.action.setVisible(self.model is None or bool(self.model.message))
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.canvas.setVisible(not message)
        self.pages.clear()
        self.status.clear()
        if message:
            return
        model = self.model
        h, width = map(int, self.layout_box.currentText().split(" × "))
        count = h*width
        pages = max(1, ceil(len(model.parameters)/count))
        self.page = min(max(0, self.page), pages-1)
        names = model.parameters[self.page*count:(self.page+1)*count]
        if self.focus in names:
            names, h, width = [self.focus], 1, 1
        for i, p in enumerate(names):
            draw(fig.add_subplot(h, width, i+1), model, p)
        self.canvas.draw_idle()
        self.pages.setText(f"{self.page+1} / {pages}")
        ocd = {pt["row"] for pt in model.points if pt["kind"] == "OCD"}
        tem = {pt["row"] for pt in model.points if pt["kind"] != "OCD"}
        self.status.setText(f"{len({pt['wafer'] for pt in model.points})} wafers · {len(ocd)} OCD · {len(tem)} TEM"
                            + (" · Cannot apply Card: " + ", ".join(model.unavailable) if model.unavailable else ""))
