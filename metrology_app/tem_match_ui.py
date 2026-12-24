"""Workbook-owned TEM editor and explicit summary transfer."""
from copy import deepcopy
from dataclasses import asdict

import pandas as pd
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QMenu, QMessageBox

from .widgets import ScrollSafeComboBox
from .tem_data import Layer
from .tem_match import digest, summary, identities, parameters, error_columns


def counts(frame):
    keys = identities(frame)
    return f"{len({w for w, _ in keys})} wafers / {len(keys)} sites / {len(parameters(frame))} parameters"


class TemController:
    def __init__(self, window):
        self.owner = window
        self.child = None
        self.state = {}
        self.marked = set()
        self.negative = ""
        self.saving_other = False

    @property
    def active(self):
        return self.owner.workbook_type == "type2" and self.owner.match_type.currentText() == "TEM"

    def reset(self, state):
        if self.child:
            self.child.dirty = False
            self.child.close()
        self.state = deepcopy(state)
        self.negative = ""
        self.marked.clear()

    def snapshot(self):
        state = deepcopy(self.state)
        if self.child and self.child.tabs.isEnabled() and not self.saving_other:
            state["layer"] = asdict(self.child.layer)
            state["name"] = self.child.draft_name
            canvas = self.child.canvas
            state["layer_plot"] = dict(overlay=bool(self.child.plot_mode.currentIndex()),
                                       error=self.child.errors.currentText(),
                                       options=dict(canvas.options, palette=deepcopy(getattr(canvas, "palette_state", {}))),
                                       axes=deepcopy(canvas.axes_settings))
        return state

    def open(self):
        if not self.child:
            from .tem_window import TemWindow
            from .settings import apply_theme
            child = self.child = TemWindow(self)
            apply_theme(child)
            if "layer" in self.state:
                child.replace_layer(Layer(**deepcopy(self.state["layer"])))
                child.draft_name = self.state.get("name", "")
                plot = self.state.get("layer_plot", {})
                options = deepcopy(plot.get("options", {}))
                child.canvas.palette_state = options.pop("palette", {})
                child.canvas.options.update(options)
                child.canvas.axes_settings = deepcopy(plot.get("axes", {}))
                child.plot_mode.setCurrentIndex(int(plot.get("overlay", False)))
                child.errors.setCurrentText(plot.get("error", "Min–Max"))
                child.status()
        self.title()
        if self.child.isMinimized():
            self.child.showNormal()
        else:
            self.child.show()
        self.child.raise_()
        self.child.activateWindow()
        return self.child

    def save(self):
        w = self.owner
        try:
            if not w.workbook_path or w.document.untrusted_recovery:
                return bool(w.save_wkb_dialog(capture_children=False))
            return bool(w.save_workbook(w.workbook_path, capture_children=False))
        except Exception as exc:
            QMessageBox.warning(self.child, "Cannot save WKB", str(exc))
            return False

    def accepted(self, state):
        self.state = deepcopy(state)
        if self.child:
            self.child.dirty = False
            self.child.status()
        self.title()

    def title(self):
        w = self.owner
        if self.child:
            name = w.workbook_path.name if w.workbook_path else "Untitled WKB"
            self.child.setWindowTitle("Organize TEM · " + name)
            if hasattr(w, "document"):
                w.document.identity_timer.start()
        labels = ["TEM Data"]
        if "copied" in self.state:
            if self.state.get("manual"):
                labels.append("Manually edited")
            source = asdict(self.child.layer) if self.child else self.state.get("layer")
            if digest(source) != self.state["copied"]:
                labels.append("Source updated")
            if len(labels) == 1:
                labels.append("Copied from Organize TEM")
        w.reference_title.setText(" · ".join(labels) if self.active else "Reference")

    def copy(self):
        self.child.finish_input()
        try:
            frame = summary(self.child.layer)
            self.owner._validate_input_frame(frame, "TEM Data")
        except ValueError as exc:
            self.child.message(str(exc))
            return
        w = self.owner
        old = w.reference_model.document_frame()
        if len(old.columns):
            box = QMessageBox(self.child)
            box.setWindowTitle("Replace TEM Data?")
            box.setText("Replace the entire TEM Data table with Site Summary, including manual edits?\n"
                        f"Existing   {counts(old)}\nIncoming  {counts(frame)}")
            replace = box.addButton("Replace", QMessageBox.ButtonRole.AcceptRole)
            box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
            box.exec()
            if box.clickedButton() != replace:
                return
        from .sheet import TableReplace
        command = TableReplace(w.reference_model, [list(frame)] + frame.values.tolist())
        command.tem_copy = digest(asdict(self.child.layer))
        w.reference_model.undo.push(command)
        if w.run_action.isEnabled() and not w._auto_run_enabled and not w.group_controls.pending:
            w._auto_run_enabled = True
            w._queue_auto_analysis()

    def table_state(self):
        return ({key: deepcopy(self.state[key]) for key in ("excluded", "errors", "copied", "manual")
                 if key in self.state}, self.owner._mapping_state())

    def restore_table(self, saved):
        state, mappings = saved
        for key in ("excluded", "errors", "copied", "manual"):
            self.state.pop(key, None)
        self.state.update(deepcopy(state))
        self.refresh()
        self.owner._populate_mappings(mappings)
        self.owner._analysis_input_changed()

    def refresh(self, edited=False):
        w = self.owner
        self.marked.clear()
        if self.active:
            frame = w.reference_frame
            if edited and "copied" in self.state:
                self.state["manual"] = True
            keys = identities(frame)
            names = parameters(frame)
            error_names = {column for p in names for column in error_columns(frame, p, self.state) if column in frame}
            invalid = sorted(c for c in error_names if (pd.to_numeric(frame[c], errors="coerce") < 0).any())
            self.negative = ("Negative TEM errors ignored: " + ", ".join(invalid)) if invalid else ""
            valid = set(keys)
            excluded = {tuple(key) for key in self.state.get("excluded", [])
                        if tuple(key[:2]) in valid and key[2] in names}
            if "excluded" in self.state:
                self.state["excluded"] = [list(k) for k in sorted(excluded)]
            if "errors" in self.state:
                self.state["errors"] = {p: v for p, v in self.state["errors"].items() if p in names}
            for row, key in enumerate(keys):
                for p in names:
                    if (*key, p) in excluded:
                        self.marked.add((row + 1, frame.columns.get_loc(p)))
            w.reference_model.layoutChanged.emit()
        self.title()

    def toggle(self, cells, exclude):
        frame = self.owner.reference_frame
        keys = identities(frame)
        records = set(map(tuple, self.state.get("excluded", [])))
        for row, p in cells:
            if 0 <= row < len(keys) and p in parameters(frame) and all(keys[row]):
                (records.add if exclude else records.discard)((*keys[row], p))
        if records == set(map(tuple, self.state.get("excluded", []))):
            return
        self.state["excluded"] = [list(k) for k in sorted(records)]
        self.refresh()
        self.owner.document.identity_timer.start()
        self.owner._analysis_input_changed()

    def menu(self, menu, cells):
        frame = self.owner.reference_frame
        eligible = set(parameters(frame))
        cells = [(row, p) for row, p in cells if p in eligible and 0 <= row < len(frame)]
        for label, flag in [("Exclude", True), ("Include", False)]:
            menu.addAction(label + (" from Fitting" if flag else " in Fitting"),
                           lambda checked=False, f=flag: self.toggle(cells, f)).setEnabled(bool(cells))

    def table_menu(self, pos):
        w = self.owner
        if not self.active:
            return
        menu = QMenu(w.reference_view)
        cells = []
        for i in w.reference_view.selectedIndexes():
            if i.model() is not w.reference_model:
                i = i.model().mapToSource(i)
            if i.row() > 0 and i.column() < len(w.reference_frame.columns):
                cells.append((i.row() - 1, w.reference_frame.columns[i.column()]))
        self.menu(menu, cells)
        menu.addSeparator()
        index = w.reference_view.indexAt(pos)
        if index.isValid():
            for title, axis, insert in (("Insert row", 0, True), ("Delete row", 0, False),
                                        ("Insert column", 1, True), ("Delete column", 1, False)):
                at = index.column() if axis else index.row()
                limit = len(w.reference_frame.columns) if axis else len(w.reference_frame) + 1
                if (axis or at > 0) and at < limit + int(insert):
                    menu.addAction(title, lambda _, a=axis, i=at, add=insert: self.structure(a, i, add))
        menu.exec(w.reference_view.viewport().mapToGlobal(pos))

    def structure(self, axis, at, insert):
        model = self.owner.reference_model
        frame = model.document_frame()
        matrix = [list(frame)] + frame.fillna("").values.tolist()
        if axis:
            for row in matrix:
                if insert:
                    row.insert(at, "")
                else:
                    row.pop(at)
        elif insert:
            matrix.insert(at, [""] * len(frame.columns))
        else:
            matrix.pop(at)
        model.replace_matrix(matrix)

    def error_choices(self):
        frame = self.owner.reference_frame
        return [c for c in frame if c.endswith((" PosError", " NegError"))
                or pd.to_numeric(frame[c], errors="coerce").notna().any()]

    def error_picker(self, parameter, side, choices, column):
        picker = ScrollSafeComboBox()
        picker.addItem("None", "")
        for name in choices:
            picker.addItem(name, name)
        selected = error_columns(self.owner.reference_frame, parameter, self.state)[side]
        picker.setCurrentIndex(max(0, picker.findData(selected)))
        picker.setToolTip("Optional non-negative errors from TEM Data. Shared by mappings of the same TEM column.")
        picker.currentIndexChanged.connect(
            lambda: self.set_error_column(parameter, side, picker, column))
        return picker

    def set_error_column(self, parameter, side, picker, column):
        columns = list(error_columns(self.owner.reference_frame, parameter, self.state))
        columns[side] = picker.currentData()
        self.state.setdefault("errors", {})[parameter] = columns
        # A TEM measurement can be mapped to several Raw Data columns.
        table = self.owner.mapping_table
        for row in range(table.rowCount()):
            if table.item(row, 2).text() == parameter:
                other = table.cellWidget(row, column)
                if other is not None and other is not picker:
                    with QSignalBlocker(other):
                        other.setCurrentIndex(picker.currentIndex())
        self.refresh()
        self.owner.document.identity_timer.start()
        self.owner._analysis_input_changed()

    def set_show_errors(self, checked):
        self.state["show_errors"] = checked
        self.owner.document.identity_timer.start()
        self.owner._analysis_input_changed()


def decorate_trend(plot, data, rows):
    import numpy as np
    import pyqtgraph as pg
    for item in getattr(plot, "_tem_extras", []):
        plot.removeItem(item)
    plot._tem_extras = []
    color = "#ed7d31"
    x = np.arange(1, len(data) + 1, dtype=float)
    y = data["TEM Mean"].to_numpy(float)
    removed = data["Excluded"].to_numpy(bool)
    for curve in plot.listDataItems():
        if curve.name() == "TEM":
            curve._tem_reading = True
            curve.setData(x[~removed], y[~removed], connect="finite")
            plot.set_point_rows(curve.scatter, np.asarray(rows)[~removed])
    if removed.any():
        cross = plot.plot(x[removed], y[removed], pen=None, symbol="x", symbolSize=11,
                          symbolBrush=color, symbolPen=color, name="TEM (Excluded)")
        cross._tem_reading = True
        plot.set_point_rows(cross.scatter, np.asarray(rows)[removed])
        plot._tem_extras.append(cross)
    mask = np.isfinite(y) & data["Show errors"].to_numpy(bool) & data[["PosError", "NegError"]].notna().any(axis=1).to_numpy()
    if mask.any():
        errors = pg.ErrorBarItem(x=x[mask], y=y[mask], beam=.15, pen=pg.mkPen(color),
                                 top=data["PosError"].fillna(0).to_numpy()[mask],
                                 bottom=data["NegError"].fillna(0).to_numpy()[mask])
        plot.addItem(errors)
        plot._tem_extras.append(errors)
