"""Independent, source-keyed Mark2 assignments for the spectra workspace."""
from collections import defaultdict
from copy import deepcopy
from pathlib import PureWindowsPath

from .match_groups import normalized
from .selection_script import canonical_die
from .spectra_info import spectrum_time, _filename_time


def validate(state):
    if state is None:
        return {"columns": [], "selected": [], "records": {}}
    if not isinstance(state, dict):
        raise ValueError("Invalid Spectra Mark2 state.")
    names, fields, rows = (state.get(k) for k in ("columns", "selected", "records"))
    if (not all(isinstance(x, list) and all(isinstance(v, str) and v.strip() for v in x)
                and len(set(x)) == len(x) for x in (names, fields))
            or not set(fields) <= set(names) or bool(names) != bool(fields)
            or not isinstance(rows, dict)
            or any(not isinstance(k, str) or not isinstance(v, list) or len(v) != len(names)
                   or not all(isinstance(s, str) for s in v) for k, v in rows.items())):
        raise ValueError("Invalid Spectra Mark2 columns or values.")
    return deepcopy(state)


def project(config, spectra):
    columns = [normalized(c) for c in config["identity_columns"]]
    required = ["waferid", "lotid", "padname", "dieseq"]
    if "seq" in columns and "dieseq" not in columns:
        columns[columns.index("seq")] = "dieseq"
    if not set(required) <= set(columns):
        raise ValueError("Mark2 needs Wafer ID, Lot ID, PAD Name and Die Seq.")
    index = defaultdict(list)
    for record in config["records"]:
        row = dict(zip(columns, record["identity"]))
        key = tuple(row[c].strip() for c in required[:3]) + (canonical_die(row["dieseq"]),)
        index[key].append((row, record["values"]))
    result = {}
    for s in spectra:
        i = s.identity
        key = (i.wafer.strip(), i.lot.strip(), i.pad.strip(), canonical_die(i.point_id if i.point_id is not None else ""))
        candidates = index.get(key, ())
        for name, value in (("toolsn", i.tool_sn), ("fieldx", i.field_x), ("fieldy", i.field_y)):
            if name in columns and value is not None and str(value).strip():
                clean = str.strip if name == "toolsn" else canonical_die
                candidates = [(r, v) for r, v in candidates if not r[name].strip()
                              or clean(r[name]) == clean(str(value))]
        if len(candidates) > 1:
            exact = [(r, v) for r, v in candidates
                     if PureWindowsPath(r.get("cursmefilepath", "")) == PureWindowsPath(s.path)]
            candidates = exact or candidates
        if len(candidates) > 1:
            timestamp = spectrum_time(s)
            timed = [(r, v) for r, v in candidates if timestamp
                     and _filename_time(r.get("cursmefilepath", "")) == timestamp]
            candidates = timed or candidates
        labels = {tuple(v) for _, v in candidates}
        if len(labels) > 1:
            raise ValueError("Conflicting Mark2 labels for " + s.path.name)
        if labels:
            result[s.key] = list(labels.pop())
    if not result:
        raise ValueError("No spectra matched the Mark2 identities.")
    return validate(dict(columns=config["columns"], selected=config["selected"] or config["columns"],
                         records=result))


def caption(state, key):
    values = state["records"].get(key)
    if values is None:
        return "Unassigned"
    parts = [values[state["columns"].index(c)] for c in state["selected"]]
    # Preserve distinct paths when a label itself contains the separator.
    def display(value):
        if not value:
            return "(blank)"
        if value in {"(blank)", "Unassigned"} or " / " in value or '"' in value:
            import json
            return json.dumps(value, ensure_ascii=False)
        return value
    return " / ".join(display(x) for x in parts) or "Unassigned"


def export_state(state, spectra, raw=None, *, verify_timestamp=True):
    """One row per loaded SME, preserving WKB identity strings when available."""
    from .mark2 import text
    from .spectra_info import _raw_pairs
    columns = ["Cur SME File Path", "Wafer ID", "Lot ID", "Tool SN", "PAD Name",
               "Die Seq", "FIELD X", "FIELD Y"]
    fields = state["columns"] or ["Mark2"]
    positions = {}
    if raw is not None and not raw.empty and raw.columns.is_unique:
        original = list(raw.columns[:8])
        if {normalized(c) for c in original} == {normalized(c) for c in columns}:
            columns = original
            pairs, _ = _raw_pairs(raw, spectra, {s.key for s in spectra}, verify_timestamp)
            positions = {matches[0].key: row for row, matches in pairs if len(matches) == 1}
    records = []
    for source in sorted(spectra, key=lambda s: positions.get(s.key, len(raw) if raw is not None else 0)):
        if source.key in positions:
            values = raw.iloc[positions[source.key], :8]
        else:
            i = source.identity
            metadata = dict(cursmefilepath=str(source.path), waferid=i.wafer, lotid=i.lot,
                            toolsn=i.tool_sn, padname=i.pad, dieseq=i.point_id,
                            fieldx=i.field_x, fieldy=i.field_y)
            values = [metadata[normalized(c)] for c in columns]
        records.append({"identity": [text(v) for v in values],
                        "values": state["records"].get(source.key, [""] * len(fields))})
    return {"identity_columns": columns, "columns": fields, "records": records, "selected": fields}


def export_labels(options):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox
    from .mark2 import export_excel
    viewer = options.owner
    path, _ = QFileDialog.getSaveFileName(viewer, "Export Mark2 labels", "Mark2.xlsx",
                                          "Excel workbook (*.xlsx)")
    if not path:
        return
    try:
        owner = getattr(viewer, "_spectra_workbook_owner", None)
        raw = owner._active_raw_frame() if owner is not None else None
        config = export_state(options.mark2, viewer.workbook_spectra(), raw,
                              verify_timestamp=viewer.verify_spectra_time_action.isChecked())
        saved = export_excel(path, config)
        viewer.status.setText(f"Exported {len(config['records'])} spectra to {saved}")
    except Exception as error:
        QMessageBox.warning(viewer, "Cannot export Mark2", str(error))


def import_labels(options):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox
    from .mark2 import import_excel
    owner = options.owner
    try:
        path, _ = QFileDialog.getOpenFileName(owner, "Import Mark2", "", "Mark2 Excel (*.xlsx)")
        if not path:
            return
        config = import_excel(path)
        spectra = owner.catalog.spectra
        state = project(config, owner.workbook_spectra())
        message = f"Matched {len(state['records'])} of {len(spectra)} spectra. Replace current Mark2 labels?"
        if QMessageBox.question(owner, "Import Mark2", message) == QMessageBox.StandardButton.Yes:
            options.commit(options.saved, "Import Mark2", mark2=state)
    except Exception as error:
        QMessageBox.warning(owner, "Cannot import Mark2", str(error))


def configure(options):
    from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QListWidget,
                                 QListWidgetItem, QVBoxLayout, QMessageBox, QAbstractItemView)
    from PyQt6.QtCore import Qt
    state = deepcopy(options.mark2)
    dialog = QDialog(options.owner)
    dialog.setWindowTitle("Mark2 settings")
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("Check fields for grouping and color. Drag to reorder."))
    fields = QListWidget()
    fields.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
    layout.addWidget(fields)
    for name in dict.fromkeys(state["selected"] + state["columns"]):
        item = QListWidgetItem(name, fields)
        item.setCheckState(Qt.CheckState.Checked if name in state["selected"] else Qt.CheckState.Unchecked)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    def accept():
        state["selected"] = [fields.item(i).text() for i in range(fields.count())
                             if fields.item(i).checkState() == Qt.CheckState.Checked]
        if not state["selected"]:
            QMessageBox.warning(dialog, "Mark2", "Choose at least one field.")
            return
        options.commit(options.saved, "Mark2 settings", mark2=state)
        dialog.accept()
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()
