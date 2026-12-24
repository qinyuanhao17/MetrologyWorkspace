"""Organize TEM desktop workspace."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath

from PyQt6.QtCore import Qt, QSaveFile, QIODevice, QSize, QTimer
from PyQt6.QtGui import QShortcut, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QMenu,
    QTreeWidgetItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
    QTableWidget,
    QTableWidgetItem,
    QAbstractItemView,
    QHeaderView,
)

from .appearance import fit_window_to_screen
from .floating_editor import _pin_icon
from .settings import apply_theme
from .tem_data import Layer, STATS, number, statistics, recorded
from .tem_entry import BatchEntry
from .workbook_naming import INVALID_FILENAME_CHARACTERS
from .tem_plot import SiteCanvas
from .tem_structure import ParameterTable, SiteTree, confirm_delete
from .tem_widgets import Grid, bar, button, combo, fill, fmt, start_overlay


def dialog(parent, title):
    win = QDialog(parent)
    win.setWindowTitle(title)
    win.setMinimumWidth(410)
    body = QVBoxLayout(win)
    body.setSpacing(12)
    return win, body


def accepted(win, body):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(win.accept)
    buttons.rejected.connect(win.reject)
    body.addWidget(buttons)
    return win.exec()


def choices(box, values, current=None):
    box.blockSignals(True)
    box.clear()
    box.addItems(values)
    if current is not None:
        box.setCurrentText(current)
    box.blockSignals(False)


def page(tabs, name):
    widget = QWidget()
    tabs.addTab(widget, name)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(12)
    return layout


class RawDataCheckBox(QCheckBox):
    """Show the export limitation even when the floating editor has focus."""

    def enterEvent(self, event):
        super().enterEvent(event)
        anchor = self.rect().bottomLeft()
        anchor.setY(self.height() + 5)
        QToolTip.showText(self.mapToGlobal(anchor), self.toolTip(), self, self.rect(), 10000)

    def leaveEvent(self, event):
        if QToolTip.text() == self.toolTip():
            QToolTip.hideText()
        super().leaveEvent(event)


@dataclass
class StructureState:
    layer: Layer
    axes: dict
    enlarged: str | None
    plot_parameter: str
    frame: tuple | None
    node: tuple | None


class TemWindow(QMainWindow):
    def __init__(self, owner=None):
        self.tem_owner = owner
        super().__init__()
        self.setWindowTitle("Organize TEM")
        self.layer = Layer()
        self.path = None
        self.draft_name = ""
        self.dirty = False
        self.history, self.future = [], []
        self.picture = 0
        self.custom = list(STATS[:4])
        self.floating = None
        self.active_site = None
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(15, 12, 15, 8)
        self.identity = QLabel()
        title = QLabel("Organize TEM")
        title.setStyleSheet("font-size:21px; font-weight:650;")
        self.save_button = button("Save", self.save)
        self.export_button = button("Export Excel…", self.export_excel)
        toolbar = bar(
            layout,
            title,
            self.identity,
            None,
            button("New", self.new),
            button("Open…", self.open_file),
            self.save_button,
            self.export_button,
        )
        self.tabs = QTabWidget()
        workspace = QGridLayout()
        layout.addLayout(workspace, 1)
        workspace.addWidget(self.tabs, 0, 0)
        self.overlay = start_overlay(self.new, self.open_file)
        workspace.addWidget(self.overlay, 0, 0)
        self.build_measurement()
        self.build_summary()
        self.build_plot()
        self.tabs.currentChanged.connect(self.refresh_page)
        self.footer = QLabel()
        layout.addWidget(self.footer)
        self.layer_controls = [self.tabs, self.save_button, self.export_button, *self.shortcuts(self)]
        if owner:
            self.save_button.setText("Save to WKB")
            for label, action in (("Save As…", self.save_copy), ("Copy to WKB", owner.copy)):
                control = button(label, action)
                self.layer_controls.append(control)
                toolbar.addWidget(control)
        self.set_layer_active(False)
        self.refresh()
        fit_window_to_screen(self, (1400, 860), minimum=(960, 600))

    def set_layer_active(self, active):
        self.overlay.setVisible(not active)
        self.identity.setVisible(active)
        for control in self.layer_controls:
            control.setEnabled(active)

    def shortcuts(self, window):
        actions = [("Ctrl+S", self.save), ("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo)]
        return [QShortcut(QKeySequence(key), window, activated=action) for key, action in actions]

    def message(self, text):
        QMessageBox.warning(
            self.floating if self.floating and self.floating.isActiveWindow() else self, "Organize TEM", text
        )

    def build_measurement(self):
        body = page(self.tabs, "Measurement")
        self.show_stats = QCheckBox("Show statistics")
        self.show_stats.toggled.connect(self.measurement)
        bar(
            body,
            button("Parameters…", self.parameters),
            button("+ Wafer", self.add_wafer),
            button("+ Site", self.add_site),
            button("+ Picture", self.add_picture),
            None,
            self.show_stats,
            button("Floating Input", self.show_float, True),
        )
        split = QSplitter()
        self.tree = SiteTree()
        self.tree.moved.connect(self.move_node)
        self.tree.removed.connect(self.remove_node)
        self.tree.setHeaderLabel("Wafer  /  Site")
        self.tree.setIndentation(15)
        self.tree.setMinimumWidth(145)
        self.tree.itemClicked.connect(self.locate)
        self.grid = Grid(self, frozen=3)
        header = self.grid.horizontalHeader()
        header.setToolTip("Right-click Pic or # to insert or delete columns across all wafers and sites.")
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self.header_menu)
        self.grid.currentCellChanged.connect(self.grid_position)
        split.addWidget(self.tree)
        split.addWidget(self.grid)
        split.setSizes([180, 1100])
        split.setStretchFactor(1, 1)
        body.addWidget(split)
        self.position = QLabel()
        bar(body, self.position, None, "Shaded cells are unavailable", button("+ Value", self.extend))

    def build_summary(self):
        body = page(self.tabs, "Summary")
        self.mode = combo(["Mean & Error", "Mean Only", "Custom"], self.summary)
        self.sw = combo([], self.summary)
        self.ss = combo([], self.summary)
        bar(
            body,
            "Wafer",
            self.sw,
            "Site",
            self.ss,
            None,
            self.mode,
            button("Statistics…", self.settings),
            button("Copy table", self.copy_table),
        )
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.report = Grid(self, frozen=2)
        self.report.currentCellChanged.connect(self.details)
        self.report.cellDoubleClicked.connect(lambda *_: self.jump())
        splitter.addWidget(self.report)
        lower = QWidget()
        low = QVBoxLayout(lower)
        low.setContentsMargins(0, 6, 0, 0)
        self.detail_label = QLabel(objectName="panelTitle")
        bar(
            low,
            self.detail_label,
            None,
            button("Exclude", lambda: self.exclude(True)),
            button("Include", lambda: self.exclude(False)),
            button("Go to Measurement", self.jump),
        )
        self.detail = Grid(self)
        self.detail.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        low.addWidget(self.detail)
        splitter.addWidget(lower)
        splitter.setSizes([380, 240])
        body.addWidget(splitter)

    def build_plot(self):
        body = page(self.tabs, "Plot")
        self.canvas = SiteCanvas()
        self.plot_mode = combo(["Wafer Group", "Wafer Overlay"], self.plot)
        self.errors = combo(["Min–Max", "±1 Sigma", "±2 Sigma", "±3 Sigma", "None"], self.plot)
        self.raw = RawDataCheckBox("Show Raw Data")
        self.raw.setToolTip("无论软件内部是否勾选 Show Raw Data，Excel 图表均不绘制原始量测点。")
        self.raw.toggled.connect(self.plot)
        self.layout_box = combo(["2 × 2", "1 × 1", "1 × 2", "2 × 1"], self.plot)
        self.pw, self.ps, self.pp = [combo([], self.plot) for _ in range(3)]
        self.paging = QLabel()
        bar(
            body,
            "Wafer",
            self.pw,
            "Site",
            self.ps,
            "Parameter",
            self.pp,
            None,
            button("Plot settings…", self.plot_settings),
            button("Color Palette", self.overlay_palette),
            button("Copy plot", self.copy_plot),
            button("Save PNG…", self.save_plot),
        )
        bar(
            body,
            self.plot_mode,
            "Error bar",
            self.errors,
            self.raw,
            None,
            "Layout",
            self.layout_box,
            button("‹", lambda: self.turn(-1)),
            self.paging,
            button("›", lambda: self.turn(1)),
        )
        body.addWidget(self.canvas, 1)
        self.canvas.mpl_connect("button_press_event", self.zoom)
        body.addWidget(QLabel("Double-click a chart to enlarge or restore it."))

    def refresh(self, *, keep_collapsed=False):
        collapsed = {
            w
            for (w, s), node in getattr(self, "nodes", {}).items()
            if keep_collapsed and s is None and not node.isExpanded()
        }
        self.records = list(self.layer.sites())
        self.params = list(self.layer.parameters)
        self.frames = [
            (w, s, k) for w, s, pics in self.records for k in range(len(pics)) if any(pics[k].values())
        ]
        self.picture = max(0, min(self.picture, len(self.frames) - 1))
        self.tree.clear()
        self.nodes = {}
        for wafer, sites in self.layer.wafers.items():
            node = QTreeWidgetItem(self.tree, [wafer])
            node.key = (wafer, None)
            self.nodes[node.key] = node
            for site, pics in sites.items():
                child = QTreeWidgetItem(node, [site])
                child.key = (wafer, site)
                self.nodes[child.key] = child
                child.setToolTip(0, f"{sum(any(pic.values()) for pic in pics)} pictures")
            node.setExpanded(wafer not in collapsed)
        for box, values in [
            (self.sw, self.layer.wafers),
            (self.pw, self.layer.wafers),
            (self.ss, self.site_ids()),
            (self.ps, self.site_ids()),
            (self.pp, self.params),
        ]:
            choices(box, ["All", *values], box.currentText())
        self.measurement()
        self.refresh_page()
        self.update_float()
        self.status()

    def site_ids(self):
        return list(dict.fromkeys(s for _, s, _ in self.records))

    def status(self):
        if self.tem_owner:
            self.tem_owner.title()
        name = self.path.name if self.path else self.draft_name or "Untitled"
        self.identity.setText(
            ("   DEMO  ·  " if self.layer.demo else "   ") + name + ("  *" if self.dirty else "")
        )
        self.footer.setText(
            f"{len(self.layer.wafers)} wafers     /     {len(self.records)} sites     /     "
            f"{len(self.frames)} pictures     /     {len(self.params)} parameters"
            + ("        ·        Simulated data" if self.layer.demo else "")
        )

    def refresh_page(self):
        if self.tabs.currentIndex() == 1:
            self.summary()
        elif self.tabs.currentIndex() == 2:
            self.plot()

    def measurement(self):
        grid = self.grid
        old = grid.currentRow(), grid.currentColumn()
        self.slots_by_col = {}
        labels = ["Wafer", "Site", "Parameter"]
        widths = [119, 70, 106]
        stats = STATS[:3] if self.show_stats.isChecked() else ()
        labels.extend(stats)
        widths.extend([87] * len(stats))
        for k in range(max((len(pics) for _, _, pics in self.records), default=0)):
            count = max(
                (len(row) for _, _, pics in self.records if k < len(pics) for row in pics[k].values()),
                default=0,
            )
            for j in range(count):
                self.slots_by_col[len(labels)] = k, j
                labels.append(f"Pic {k+1}\n#{j+1}")
                widths.append(65)
        grid.reset_grid(labels, len(self.params) * len(self.records), widths)
        for i, (w, s, pics) in enumerate(self.records):
            for n, p in enumerate(self.params):
                r = i * len(self.params) + n
                for c, v in enumerate([w if not n else "", s if not n else "", p]):
                    fill(grid, r, c, v, band=1 if i % 2 else 0, bold=not n or c == 2)
                if stats:
                    values = statistics([pic[p] for pic in pics])
                    for c, key in enumerate(stats, 3):
                        fill(grid, r, c, fmt(values[key]), band=3)
                for c, (k, j) in self.slots_by_col.items():
                    row = pics[k][p] if k < len(pics) else []
                    if j < len(row) and row[j] is not None:
                        self.value_cell(grid, r, c, row[j], k % 2)
                    else:
                        fill(grid, r, c, "", band=2)
        grid.blockSignals(False)
        if grid.rowCount():
            grid.setCurrentCell(
                *(
                    old
                    if 0 <= old[0] < grid.rowCount() and 0 <= old[1] < grid.columnCount()
                    else (0, next(iter(self.slots_by_col), 2))
                )
            )
            self.grid_position(grid.currentRow(), grid.currentColumn())
        else:
            self.position.setText("Start with Parameters, then add wafers and sites.")

    def value_cell(self, table, r, c, cell, band=0):
        fill(table, r, c, cell[0], cell=cell, band=band)

    def grid_position(self, r, c, *_):
        if r < 0 or not self.params:
            return
        i, n = divmod(r, len(self.params))
        w, s, pics = self.records[i]
        self.active_site = w, s
        k, j = self.slots_by_col.get(c, (0, 0))
        if (w, s, k) in self.frames:
            target = self.frames.index((w, s, k))
            if self.picture != target:
                self.picture = target
                if self.floating and self.floating.isVisible():
                    self.update_float()
        self.position.setText(f"{w}    /    {s}    /    Pic {k+1}    /    {self.params[n]}    /    #{j+1}")

    def locate(self, node, *_):
        w, s = node.key
        self.active_site = w, s
        for i, (wafer, site, _) in enumerate(self.records):
            if w == wafer and s in (site, None):
                if not self.params:
                    return
                self.grid.setCurrentCell(i * len(self.params), next(iter(self.slots_by_col), 2))
                self.grid.scrollToItem(self.grid.currentItem(), QAbstractItemView.ScrollHint.PositionAtTop)
                self.update_float()
                break

    def filtered(self, wafer, site):
        return [
            (w, s, pics)
            for w, s, pics in self.records
            if (not wafer.currentIndex() or w == wafer.currentText())
            and (not site.currentIndex() or s == site.currentText())
        ]

    def summary(self):
        self.filtered_sites = self.filtered(self.sw, self.ss)
        self.columns = [STATS[:3], STATS[:1], self.custom][self.mode.currentIndex()]
        table = self.report
        previous = table.currentRow(), table.currentColumn()
        labels = ["Wafer", "Site"] + [
            p if self.mode.currentIndex() == 1 else f"{p}\n{key}" for p in self.params for key in self.columns
        ]
        table.reset_grid(
            labels, len(self.filtered_sites), [120, 72] + [103 if "Picture" in x else 89 for x in labels[2:]]
        )
        for r, (w, s, pics) in enumerate(self.filtered_sites):
            fill(table, r, 0, w, bold=True)
            fill(table, r, 1, s)
            for n, p in enumerate(self.params):
                values = statistics([pic[p] for pic in pics])
                for j, key in enumerate(self.columns):
                    fill(
                        table,
                        r,
                        2 + n * len(self.columns) + j,
                        fmt(values[key]),
                        band=n % 2,
                        bold=key == "Mean",
                    )
        table.blockSignals(False)
        if table.rowCount():
            table.setCurrentCell(
                max(0, min(previous[0], table.rowCount() - 1)),
                max(2, min(previous[1], table.columnCount() - 1)),
            )
        self.details()

    def details(self, *_):
        r, c = self.report.currentRow(), self.report.currentColumn()
        self.selection = None
        if r < 0 or r >= len(self.filtered_sites) or not self.params:
            self.detail_label.setText("No matching sites")
            self.detail.setRowCount(0)
            return
        w, s, pics = self.filtered_sites[r]
        n = max(c - 2, 0) // len(self.columns)
        p = self.params[n]
        self.selection = w, s, n
        rows = [pic[p] for pic in pics]
        count = max(map(len, rows), default=0)
        table = self.detail
        stats = ["Count", "Mean", "Min", "Max"]
        table.reset_grid(
            ["Picture"] + [f"#{j+1}" for j in range(count)] + stats, len(rows) + 1, [115] + [95] * (count + 4)
        )
        overall = statistics(rows)
        self.detail_label.setText(f"{w}    /    {s}    /    {p}      ·      {overall['Count']} values")
        for i in range(len(rows) + 1):
            total = i == len(rows)
            values = overall if total else statistics([rows[i]])
            fill(table, i, 0, "Overall" if total else f"Pic {i+1}", bold=True, band=3 if total else 0)
            for j in range(count):
                if total or j >= len(rows[i]) or rows[i][j] is None:
                    fill(table, i, j + 1, "", band=3 if total else 2)
                    continue
                cell = rows[i][j]
                v = number(cell[0])
                band = 0
                if v is not None and not cell[1]:
                    band = 4 if v == overall["Max"] else 1 if v == overall["Min"] else 0
                item = fill(table, i, j + 1, cell[0], band=band)
                item.record = cell
                if cell[1]:
                    font = item.font()
                    font.setStrikeOut(True)
                    item.setFont(font)
                    item.setToolTip("Excluded")
            for j, key in enumerate(stats):
                fill(table, i, count + 1 + j, fmt(values[key]), bold=total, band=3 if total else 0)
        table.blockSignals(False)

    def exclude(self, flag):
        cells = [i.record for i in self.detail.selectedItems() if hasattr(i, "record") and i.record[0]]
        if not cells:
            self.message("Select one or more values in the lower table.")
            return
        self.commit([(cell, [cell[0], flag]) for cell in cells])

    def jump(self):
        if self.selection:
            w, s, n = self.selection
            i = next(i for i, (wa, si, _) in enumerate(self.records) if (wa, si) == (w, s))
            self.tabs.setCurrentIndex(0)
            self.grid.setCurrentCell(i * len(self.params) + n, next(iter(self.slots_by_col), 2))

    def copy_table(self):
        table = self.report
        lines = ["\t".join(label.replace("\n", " ") for label in table.labels)]
        for r in range(table.rowCount()):
            lines.append("\t".join(table.item(r, c).text() for c in range(table.columnCount())))
        QApplication.clipboard().setText("\n".join(lines))

    def settings(self):
        win, body = dialog(self, "Statistics")
        boxes = {}
        for key in STATS:
            box = QCheckBox(key)
            box.setChecked(key in self.custom)
            boxes[key] = box
            body.addWidget(box)
        if accepted(win, body):
            self.custom = [k for k, b in boxes.items() if b.isChecked()] or ["Mean"]
            self.mode.setCurrentIndex(2)
            self.summary()

    def plot(self):
        params = [self.pp.currentText()] if self.pp.currentIndex() > 0 else self.params
        self.paging.setText(
            self.canvas.render_sites(
                self.filtered(self.pw, self.ps),
                params,
                self.plot_mode.currentIndex() == 1,
                self.errors.currentText(),
                self.raw.isChecked(),
                self.layout_box.currentText(),
            )
        )

    def overlay_palette(self):
        from .color_palette import choose_palette
        state = choose_palette(self, list(self.layer.wafers), getattr(self.canvas, "palette_state", {}))
        if state:
            self.canvas.palette_state = state
            self.plot()

    def plot_settings(self):
        win, body = dialog(self, "Plot settings")
        win.resize(735, 430)
        checks = {}
        for name, on in self.canvas.options.items():
            check = checks[name] = QCheckBox(name)
            check.setChecked(on)
        bar(body, *checks.values())
        body.addWidget(
            QLabel("Y axis and reference lines    ·    Leave blank for automatic limits or no line.")
        )
        columns = ["Min", "Max", "Step", "Target", "USL", "LSL"]
        table = QTableWidget(len(self.params), len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.setVerticalHeaderLabels(self.params)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for i, p in enumerate(self.params):
            for j, key in enumerate(columns):
                v = self.canvas.axes_settings.get(p, {}).get(key)
                table.setItem(i, j, QTableWidgetItem("" if v is None else str(v)))
        body.addWidget(table)
        if accepted(win, body):
            settings = {}
            try:
                for i, p in enumerate(self.params):
                    axis = settings[p] = {
                        key: number(table.item(i, j).text()) for j, key in enumerate(columns)
                    }
                    lo, hi, step = axis["Min"], axis["Max"], axis["Step"]
                    if lo is not None and hi is not None and lo >= hi:
                        raise ValueError
                    if step is not None and (step <= 0 or lo is None or hi is None or (hi - lo) / step > 100):
                        raise ValueError
            except ValueError:
                self.message(
                    "Use numeric values and Min < Max. A positive Step needs both limits and at most 100 intervals."
                )
                return
            self.canvas.options = {key: box.isChecked() for key, box in checks.items()}
            self.canvas.axes_settings = settings
            self.plot()

    def turn(self, delta):
        self.canvas.focus = None
        self.canvas.page += delta
        self.plot()

    def zoom(self, event):
        if event.dblclick and event.inaxes:
            self.canvas.focus = None if self.canvas.focus else event.inaxes.tem_parameter
            self.plot()

    def copy_plot(self):
        QApplication.clipboard().setPixmap(self.canvas.grab())

    def save_plot(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save plot", "TEM.png", "PNG (*.png)")
        if path:
            try:
                self.canvas.figure.savefig(path, dpi=180, bbox_inches="tight")
            except OSError as error:
                self.message(str(error))

    def show_float(self):
        if not self.frames or not self.params:
            self.message("Define parameters and add a site first.")
            return
        if not self.floating:
            widget = self.floating = QWidget(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
            widget.setWindowTitle("Organize TEM  ·  Floating Input")
            apply_theme(widget)
            body = QVBoxLayout(widget)
            self.fw, self.fs, self.fp = [combo([]) for _ in range(3)]
            self.fw.currentIndexChanged.connect(lambda: self.pick_frame(0))
            self.fs.currentIndexChanged.connect(lambda: self.pick_frame(1))
            self.fp.currentIndexChanged.connect(lambda: self.pick_frame(2))
            self.pin_button = QToolButton()
            self.pin_button.setIcon(_pin_icon())
            self.pin_button.setIconSize(QSize(22, 22))
            self.pin_button.setCheckable(True)
            self.pin_button.setChecked(True)
            self.pin_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.pin_button.setShortcut("Alt+P")
            self.pin_button.toggled.connect(self.pin)
            self.pin_hint(True)
            bar(body, self.pin_button, self.fw, self.fs, self.fp)
            self.fgrid = Grid(self, True)
            header = self.fgrid.horizontalHeader()
            header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            header.customContextMenuRequested.connect(lambda pos: self.header_menu(pos, True))
            self.fgrid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            self.fgrid.horizontalHeader().setMinimumSectionSize(72)
            body.addWidget(self.fgrid)
            self.float_mode = combo(["Enter Right", "Excel Mode"])
            bar(body, self.float_mode, None, button("+ Value", lambda: self.extend(True)))
            self.frame_index = QLabel()
            bar(
                body,
                button("‹ Previous", lambda: self.move_frame(-1)),
                None,
                self.frame_index,
                None,
                button("Next picture  ›", lambda: self.move_frame(1), True),
            )
            self.shortcuts(widget)
            QShortcut(QKeySequence("Ctrl+PgDown"), widget, activated=lambda: self.move_site(1))
            QShortcut(QKeySequence("Ctrl+PgUp"), widget, activated=lambda: self.move_site(-1))
            for key, step in [
                ("Ctrl+Return", 1),
                ("Ctrl+Enter", 1),
                ("Ctrl+Shift+Return", -1),
                ("Ctrl+Shift+Enter", -1),
            ]:
                QShortcut(QKeySequence(key), widget, activated=lambda d=step: self.move_frame(d))
            widget.resize(515, 335)
        self.update_float()
        self.floating.show()
        self.floating.raise_()
        self.floating.activateWindow()
        self.fgrid.setFocus()

    def pin_hint(self, on):
        hint = "Unpin floating input" if on else "Pin above other windows"
        self.pin_button.setAccessibleName(hint)
        self.pin_button.setToolTip(hint + " (Alt+P)")

    def pin(self, on):
        self.finish_input()
        self.pin_hint(on)
        pos = self.floating.pos()
        self.floating.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
        self.floating.move(pos)
        self.floating.show()
        self.fgrid.setFocus()
        # Changing native window flags recreates the handle. Activate it after
        # the platform has processed the previous window's deactivation.
        QTimer.singleShot(0, self.restore_input)

    def restore_input(self):
        if self.floating.isVisible():
            self.floating.activateWindow()
            QApplication.setActiveWindow(self.floating)
            self.fgrid.setFocus()

    def pick_frame(self, level):
        for i, (w, s, k) in enumerate(self.frames):
            if (
                w == self.fw.currentText()
                and (level < 1 or s == self.fs.currentText())
                and (level < 2 or self.fp.currentText() == f"Pic {k+1}")
            ):
                self.picture = i
                self.update_float()
                break

    def move_site(self, delta):
        w, s, _ = self.frames[self.picture]
        sites = list(dict.fromkeys((wafer, site) for wafer, site, _ in self.frames))
        target = sites.index((w, s)) + delta
        if target in range(len(sites)):
            self.move_frame(
                next(i for i, f in enumerate(self.frames) if f[:2] == sites[target]) - self.picture
            )

    def move_frame(self, d):
        # Window shortcuts run before the delegate receives the Enter key.
        # Commit the active value before replacing the picture's table items.
        self.fgrid.setFocus()
        if self.picture + d in range(len(self.frames)):
            self.picture += d
            self.update_float()

    def update_float(self):
        if not self.floating:
            return
        if not self.frames:
            self.floating.hide()
            return
        w, s, k = self.frames[self.picture]
        pics = self.layer.wafers[w][s]
        choices(self.fw, list(dict.fromkeys(a for a, _, _ in self.frames)), w)
        choices(self.fs, list(dict.fromkeys(b for a, b, _ in self.frames if a == w)), s)
        choices(self.fp, [f"Pic {j+1}" for j in range(len(pics)) if any(pics[j].values())], f"Pic {k+1}")
        self.frame_index.setText(f"{self.picture+1} / {len(self.frames)}")
        table = self.fgrid
        width = max(map(len, pics[k].values()))
        table.reset_grid(
            ["Parameter"] + [f"#{i+1}" for i in range(width)], len(self.params), [115] + [75] * width
        )
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(0, 115)
        for r, p in enumerate(self.params):
            fill(table, r, 0, p, bold=True, band=1)
            row = pics[k][p]
            for j in range(width):
                if j < len(row) and row[j] is not None:
                    self.value_cell(table, r, j + 1, row[j])
                else:
                    fill(table, r, j + 1, "", band=2)
        table.blockSignals(False)
        table.start_col = None
        first = next(
            (r, j + 1) for r, p in enumerate(self.params) for j, cell in enumerate(pics[k][p]) if cell
        )
        table.setCurrentCell(*first)
        table.setFocus()

    def extend(self, floating=False):
        if not self.frames:
            return
        if floating:
            w, s, k = self.frames[self.picture]
            n = self.fgrid.currentRow()
        else:
            r, c = self.grid.currentRow(), self.grid.currentColumn()
            if r < 0 or c not in self.slots_by_col:
                self.message("Select the parameter and picture in the measurement grid.")
                return
            i, n = divmod(r, len(self.params))
            w, s, pics = self.records[i]
            k, _ = self.slots_by_col[c]
            if k >= len(pics):
                self.message("Add this picture first.")
                return
        before = self.snapshot()
        row = self.layer.wafers[w][s][k][self.params[n]]
        row.append(["", False])
        self.structure_changed(before, frame=(w, s, k))
        if floating:
            self.fgrid.setCurrentCell(n, len(row))
            self.fgrid.setFocus()

    def edit(self, changes, source):
        try:
            for cell, text in changes:
                number(text)
        except (ValueError, OverflowError):
            self.sync_cells()
            self.message("Enter numbers only. No values were changed.")
            return
        self.commit([(cell, [text, cell[1] if text.strip() else False]) for cell, text in changes])

    def commit(self, changes):
        edits = [(cell, cell.copy(), after) for cell, after in changes if cell != after]
        if edits:
            self.history.append(edits)
            self.future.clear()
            self.apply_edits(edits, 2)

    def apply_edits(self, edits, index):
        for edit in edits:
            edit[0][:] = edit[index]
        self.dirty = True
        self.sync_cells()
        self.refresh_page()
        self.status()

    def sync_cells(self):
        for grid in [self.grid] + ([self.fgrid] if self.floating else []):
            grid.blockSignals(True)
            for r in range(grid.rowCount()):
                for c in range(grid.columnCount()):
                    item = grid.item(r, c)
                    if item and item.source is not None:
                        text, excluded = item.source
                        if item.text() != text:
                            item.setText(text)
                        if item.font().strikeOut() != excluded:
                            font = item.font()
                            font.setStrikeOut(excluded)
                            item.setFont(font)
                            item.setToolTip("Excluded" if excluded else "")
                if grid is self.grid and self.show_stats.isChecked():
                    i, n = divmod(r, len(self.params))
                    stats = statistics([pic[self.params[n]] for pic in self.records[i][2]])
                    for j, key in enumerate(STATS[:3]):
                        grid.item(r, j + 3).setText(fmt(stats[key]))
            grid.blockSignals(False)

    def snapshot(self):
        frame = self.frames[self.picture] if self.frames else None
        node = self.tree.currentItem()
        return StructureState(
            self.layer.copy_structure(),
            self.canvas.axes_settings.copy(),
            self.canvas.focus,
            self.pp.currentText(),
            frame,
            node.key if node else None,
        )

    def restore_structure(self, state):
        self.layer = state.layer
        self.canvas.axes_settings = state.axes
        self.canvas.focus = state.enlarged
        self.refresh_structure(state.frame, state.node, state.plot_parameter)

    def history_step(self, source, target, index):
        self.finish_input()
        if not source:
            return
        entry = source.pop()
        if isinstance(entry, StructureState):
            target.append(self.snapshot())
            self.restore_structure(entry)
        else:
            target.append(entry)
            self.apply_edits(entry, index)

    def undo(self):
        self.history_step(self.history, self.future, 1)

    def redo(self):
        self.history_step(self.future, self.history, 2)

    def structure_changed(self, before, *, frame=None, key=None, parameter=None):
        self.history.append(before)
        self.future.clear()
        self.refresh_structure(frame or before.frame, key or before.node, parameter or before.plot_parameter)

    def refresh_structure(self, frame, key, parameter):
        self.dirty = True
        self.refresh(keep_collapsed=True)
        if parameter in self.params:
            self.pp.setCurrentText(parameter)
        if key in self.nodes:
            self.tree.setCurrentItem(self.nodes[key])
        if frame in self.frames:
            self.picture = self.frames.index(frame)
            w, s, k = frame
            self.active_site = (w, s)
            i = next(i for i, (a, b, _) in enumerate(self.records) if (w, s) == (a, b))
            if self.params:
                row = i * len(self.params) + max(0, self.grid.currentRow()) % len(self.params)
                col = next((c for c, (pic, _) in self.slots_by_col.items() if pic == k), 2)
                self.grid.setCurrentCell(row, col)
            self.update_float()

    def move_node(self, key, destination):
        self.finish_input()
        before = self.snapshot()
        if self.layer.move(key, destination):
            w, s = key
            frame = before.frame
            if not frame or frame[0] != w or s is not None and frame[1] != s:
                frame = next((f for f in self.frames if f[0] == w and s in (None, f[1])), None)
            self.structure_changed(before, key=key, frame=frame)

    def remove_node(self, key):
        self.finish_input()
        w, s = key
        count = sum(
            recorded(row)
            for a, b, pics in self.records
            if a == w and (s is None or b == s)
            for pic in pics
            for row in pic.values()
        )
        name = f"wafer {w} and all its sites" if s is None else f"site {s} on {w}"
        if confirm_delete(self, name, count):
            before = self.snapshot()
            self.layer.delete_node(key)
            self.layer.compact_pictures()
            self.structure_changed(before)

    def header_menu(self, pos, floating=False):
        header = (self.fgrid if floating else self.grid).horizontalHeader()
        column = header.logicalIndexAt(pos.x())
        if floating:
            if column < 1 or not self.frames:
                return
            k, j = self.frames[self.picture][2], column - 1
        else:
            if column not in self.slots_by_col:
                return
            k, j = self.slots_by_col[column]
            if pos.y() < header.group_height:
                j = None
        menu = QMenu(header)
        kind = "Pic" if j is None else "Column"
        menu.addAction(f"Insert {kind} Before")
        right = menu.addAction(f"Insert {kind} After")
        menu.addSeparator()
        remove = menu.addAction(f"Delete {kind}")
        chosen = menu.exec(header.viewport().mapToGlobal(pos))
        menu.deleteLater()
        if chosen:
            self.edit_columns(
                k,
                j,
                "delete" if chosen == remove else "after" if chosen == right else "before",
                self.floating if floating else self,
            )

    def edit_columns(self, k, j, action, parent=None):
        self.finish_input()
        if action == "delete":
            name = f"Pic {k+1}" if j is None else f"Pic {k+1} / #{j+1}"
            count = sum(
                recorded(row if j is None else row[j : j + 1])
                for _, _, pics in self.records
                if k < len(pics)
                for row in pics[k].values()
            )
            if not confirm_delete(parent or self, f"{name} across all wafers, sites and parameters", count):
                return
        before = self.snapshot()
        if action == "delete":
            self.layer.delete_columns(k, j)
        elif j is None:
            k += int(action == "after")
            self.layer.insert_columns(k)
        else:
            self.layer.insert_columns(k, j + int(action == "after"))
        frame = before.frame
        if frame:
            w, s, _ = frame
            last = len(self.layer.wafers[w][s]) - 1
            frame = (w, s, min(k, last))
        self.structure_changed(before, frame=frame)
        if action != "delete":
            slot = 0 if j is None else j + int(action == "after")
            column = next(c for c, position in self.slots_by_col.items() if position == (k, slot))
            self.grid.setCurrentCell(self.grid.currentRow(), column)
            if self.floating and self.floating.isVisible():
                self.fgrid.setCurrentCell(self.fgrid.currentRow(), slot + 1)

    def parameters(self):
        self.finish_input()
        win, body = dialog(self, "Parameters")
        default = QSpinBox()
        default.setRange(1, 999)
        default.setValue(4)
        table = ParameterTable(self.layer)

        def append():
            table.append("", default.value())
            table.setCurrentCell(table.rowCount() - 1, 0)

        def apply_all():
            for i in range(table.rowCount()):
                table.item(i, 1).setText(str(default.value()))

        bar(body, "Default count", default, button("Apply all", apply_all), None, button("+ Add", append))
        if not table.rowCount():
            append()
        body.addWidget(table)
        body.addWidget(QLabel("Right-click a row to move, rename or delete it."))
        if accepted(win, body):
            try:
                result, origins = table.draft()
            except ValueError:
                self.message("Use unique names and counts from 1 to 999.")
                return
            self.apply_parameters(result, origins)

    def apply_parameters(self, result, origins):
        if list(result.items()) == list(self.layer.parameters.items()) and all(
            p == origins[p] for p in result
        ):
            return
        before = self.snapshot()
        old_settings = self.canvas.axes_settings
        self.layer.set_parameters(result, origins)
        if result:
            self.layer.compact_pictures()
        self.canvas.axes_settings = {
            p: old_settings[old] for p, old in origins.items() if old in old_settings
        }
        names = {old: p for p, old in origins.items() if old is not None}
        self.canvas.focus = names.get(self.canvas.focus)
        self.structure_changed(before, parameter=names.get(before.plot_parameter, "All"))

    def add_wafer(self):
        if not self.params:
            self.parameters()
        if not self.params:
            return
        win = BatchEntry(self)
        if win.exec() and win.additions:
            before = self.snapshot()
            for wafer in win.additions:
                self.layer.wafers[wafer] = {}
            self.structure_changed(before)
        win.deleteLater()

    def add_site(self):
        if not self.layer.wafers:
            self.add_wafer()
        if not self.layer.wafers:
            return
        win = BatchEntry(self, sites=True)
        if win.exec() and win.additions:
            before = self.snapshot()
            for wafer, site in win.additions:
                pictures = self.layer.wafers[wafer][site] = []
                for _ in range(win.count.value()):
                    self.layer.add_picture(pictures)
            self.structure_changed(before)
        win.deleteLater()

    def add_picture(self):
        if not self.records:
            self.add_site()
            return
        win, body = dialog(self, "Add pictures")
        scope = combo([f"{w}   /   {s}" for w, s, _ in self.records] + ["All sites"])
        for i, (w, s, _) in enumerate(self.records):
            if (w, s) == self.active_site:
                scope.setCurrentIndex(i)
        count = QSpinBox()
        count.setRange(1, 100)
        bar(body, scope, None, "Pictures", count)
        if accepted(win, body):
            before = self.snapshot()
            for i, (_, _, pics) in enumerate(self.records):
                if scope.currentIndex() in (i, len(self.records)):
                    for _ in range(count.value()):
                        self.layer.add_picture(pics)
            self.structure_changed(before)

    def export_excel(self):
        self.finish_input()
        if not self.frames:
            self.message("Add parameters, sites and pictures before exporting.")
            return
        win, body = dialog(self, "Export Excel")
        mode = combo(["A   ·   Single sheet", "B   ·   Separate sheets"])
        body.addWidget(mode)
        preview = QLabel()
        preview.setStyleSheet("border:1px solid #81899a; border-radius:6px; padding:18px;")
        body.addWidget(preview)

        def update():
            preview.setText(
                (
                    "Sheet 1     Measurement\n                ↓\n                Summary\n                ↓\n                Charts",
                    "Sheet 1     Measurement\n\nSheet 2     Summary\n\nSheet 3     Plot",
                )[mode.currentIndex()]
            )

        mode.currentIndexChanged.connect(update)
        update()
        body.addWidget(QLabel("Measurement and Summary include all sites and parameters."))
        stats = ", ".join(self.custom) if self.mode.currentIndex() == 2 else self.mode.currentText()
        summary_info = QLabel("Summary     " + stats)
        summary_info.setWordWrap(True)
        body.addWidget(summary_info)
        bar(body, "Charts", self.plot_mode.currentText(), "  /  ", self.errors.currentText(), None)
        filtered = QCheckBox("Apply Plot filters to charts only")
        has_filters = any(b.currentIndex() > 0 for b in (self.pw, self.ps, self.pp))
        filtered.setEnabled(has_filters)
        filtered.setChecked(has_filters)
        body.addWidget(filtered)
        bar(body, None, button("Cancel", win.reject), button("Export…", win.accept, True))
        if not win.exec():
            return
        sites = self.filtered(self.pw, self.ps) if filtered.isChecked() else self.records
        if not sites:
            self.message("No sites match the Plot filters.")
            return
        params = (
            [self.pp.currentText()] if filtered.isChecked() and self.pp.currentIndex() > 0 else self.params
        )
        base = self.path or Path(f"{self.draft_name or 'TEM'}.tem.json")
        name = base.stem.removesuffix(".tem").removesuffix(".tem")
        target, _ = QFileDialog.getSaveFileName(
            self, "Export Excel", str(base.with_name(name + ".xlsx")), "Excel workbook (*.xlsx)"
        )
        if not target:
            return
        if Path(target).suffix.lower() != ".xlsx":
            self.message("Choose a file ending in .xlsx.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            from .tem_export import export_layer

            export_layer(
                self.layer,
                target,
                separate=bool(mode.currentIndex()),
                columns=[STATS[:3], STATS[:1], self.custom][self.mode.currentIndex()],
                sites=[(w, s) for w, s, _ in sites],
                parameters=params,
                overlay=bool(self.plot_mode.currentIndex()),
                error=self.errors.currentText(),
                options=dict(self.canvas.options, palette=getattr(self.canvas, "palette_state", {})),
                axes=self.canvas.axes_settings,
                across=int(self.layout_box.currentText().split()[-1]),
            )
        except Exception as error:
            self.message(f"Excel export failed.\n{error}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.statusBar().showMessage(f"Exported   {target}", 12000)

    def finish_input(self):
        focus = QApplication.focusWidget()
        for grid in [self.grid] + ([self.fgrid] if self.floating else []):
            if focus and grid.isAncestorOf(focus):
                grid.setFocus()

    def save(self):
        self.finish_input()
        if self.tem_owner:
            return self.tem_owner.save()
        return self.save_copy()

    def save_copy(self):
        self.finish_input()
        path = self.path
        if not path:
            name, _ = QFileDialog.getSaveFileName(
                self, "Save layer", f"{self.draft_name or 'Layer'}.tem.json", "TEM layer (*.tem.json)"
            )
            if not name:
                return False
            path = Path(name)
        data = json.dumps(asdict(self.layer), ensure_ascii=False).encode("utf-8")
        file = QSaveFile(str(path))
        if (
            not file.open(QIODevice.OpenModeFlag.WriteOnly)
            or file.write(data) != len(data)
            or not file.commit()
        ):
            self.message(file.errorString())
            return False
        if self.tem_owner:
            return True
        self.path = path
        self.dirty = False
        self.status()
        return True

    def confirm(self):
        self.finish_input()
        if not self.dirty:
            return True
        options = QMessageBox.StandardButton
        result = QMessageBox.question(
            self,
            "Organize TEM",
            "Save changes to this layer?",
            options.Save | options.Discard | options.Cancel,
            options.Save,
        )
        return result == options.Discard or (result == options.Save and self.save())

    def replace_layer(self, layer, path=None, *, draft_name=""):
        if self.floating:
            self.floating.hide()
        self.layer, self.path = layer, path
        self.draft_name = draft_name
        self.set_layer_active(True)
        self.picture = 0
        self.tabs.setCurrentIndex(0)
        self.canvas.focus = None
        self.canvas.axes_settings = {}
        self.canvas.palette_state = {}
        self.history.clear()
        self.future.clear()
        self.refresh()
        self.dirty = bool(draft_name)
        self.status()

    def new(self):
        name = ""
        while True:
            name, ok = QInputDialog.getText(self, "New TEM", "TEM name (without extension)", text=name)
            if not ok:
                return
            name = name.strip()
            for suffix in (".tem.json", ".tem"):
                if name.lower().endswith(suffix):
                    name = name[:-len(suffix)].strip()
                    break
            if (name and not name.endswith(".") and not INVALID_FILENAME_CHARACTERS.search(name)
                    and not PureWindowsPath(name).is_reserved()):
                break
            self.message("Enter a valid Windows file name.")
        if self.confirm():
            self.replace_layer(Layer(), draft_name=name)
            self.parameters()

    def open_file(self):
        if not self.confirm():
            return
        name, _ = QFileDialog.getOpenFileName(self, "Open layer", "", "TEM layer (*.tem.json *.json)")
        if not name:
            return
        try:
            raw = json.loads(Path(name).read_text(encoding="utf-8"))
            layer = Layer.from_data(raw)
        except (ValueError, TypeError, AttributeError, OSError):
            self.message("Could not read this TEM layer. Check the file format.")
            return
        if self.tem_owner:
            self.replace_layer(layer, draft_name=Path(name).name.removesuffix(".tem.json"))
        else:
            self.replace_layer(layer, Path(name))

    def closeEvent(self, event):
        if not self.confirm():
            event.ignore()
            return
        if self.floating:
            self.floating.close()
            self.floating.deleteLater()
        if self.tem_owner:
            self.tem_owner.child = None
            self.tem_owner.title()
            self.deleteLater()
        event.accept()
