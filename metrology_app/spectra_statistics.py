"""Write derived, reader-compatible SE3 spectra from checked samples."""
import base64
from collections import defaultdict
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory

import numpy as np

from .file_paths import filesystem_path
from .sme_spectra import parse_sme_file
from .spectra_analysis import SpectralSeries, average_series, three_sigma_series
from .spectra_export import _folder_name
from .spectra_info import spectrum_time

VERSIONS = ("SE3.5", "SE3.3")
STATS = {"Mean": average_series, "3Sigma": three_sigma_series}


def aggregate(channels, statistic):
    """Align exact wavelengths. SME cannot encode gaps within a measured vector."""
    first = channels[0]
    if any(c.key != first.key or c.numeric.shape[1] != first.numeric.shape[1] for c in channels):
        raise ValueError("Inconsistent channel layouts.")
    values = {}
    for col in range(1, first.numeric.shape[1]):
        series = [SpectralSeries(c.wavelength, c.numeric[:, col]) for c in channels]
        if not any(np.isfinite(s.values).any() for s in series):
            continue
        values[col] = STATS[statistic](series)
    if not values:
        raise ValueError("No measured data.")
    x = next(iter(values.values())).wavelength
    data = np.full((len(x), first.numeric.shape[1]), np.nan)
    data[:, 0] = x
    valid = np.ones(len(x), dtype=bool)
    for col, series in values.items():
        data[:, col] = series.values
        valid &= np.isfinite(series.values)
    if not valid.any():
        raise ValueError("No common valid wavelengths.")
    return data[valid], int((~valid).sum())


def _u32(value):
    return struct.pack(">I", value)


def _string(value):
    encoded = str(value or "").encode("utf-16-be")
    return _u32(len(encoded)) + encoded


def _array(values=()):
    data = np.asarray(values, dtype=">f8")
    return _u32(data.size) + data.tobytes()


def _channel(channel, data, statistic, xy=()):
    meta = channel.metadata
    kind = channel.spectrum_type
    def vector(i):
        if i >= data.shape[1] or not np.isfinite(data[:, i]).any():
            return _array()
        return _array(data[:, i])
    parts = [
        _u32(int(meta.get("sample_type") or 0)), _string(statistic), _string(channel.instrument),
        _string(meta.get("mode")), struct.pack(">ddd", *(float(meta.get(f"angle_{i}_deg") or 0)
                                                        for i in (1, 2, 3))),
        _string(f"MW:{statistic}:{kind}"), bytes(32), bytes(8), _array(xy),
        vector(6) if kind == "mueller" else _array(), vector(0),
    ]
    if kind == "reflectance":
        parts.extend([_array()] * 6 + [vector(1), _array(), _array(), _array()])
    elif kind in ("mueller", "ellipsometry"):
        parts.extend(vector(i) for i in range(1, 6))
        parts.extend([_array(data[:, 8:]) if kind == "mueller" else _array(),
                      _array(), _array(), _array(), vector(7 if kind == "mueller" else 6)])
    else:
        raise ValueError(f"Unsupported spectrum type {kind}.")
    return b"".join(parts) + bytes(40)


def _write_group(folder, sources, version, statistic):
    source = sources[0]
    identity = source.identity
    if statistic == "3Sigma" and len(sources) < 2:
        raise ValueError("3Sigma requires at least two spectra.")
    if not source.channels or any(len(s.channels) != len(source.channels) for s in sources):
        raise ValueError("Different channel counts.")
    time = min((t for s in sources if re.fullmatch(r"\d{17}", t := spectrum_time(s))),
               default="20000101000000000")
    fields = [identity.wafer, identity.lot, identity.tool_sn, identity.pad]
    prefix = "_".join((value or "Unknown").replace("%", "%25").replace("_", "%5F") for value in fields)
    # Keep derived identities separate from common positive measurement sequences.
    die = 0 if statistic == "Mean" else 999999
    xy = ()
    if statistic == "Rebuilt":
        die = identity.die_seq
        point = (f"Die{die}_C{identity.field_x or 0}_R{identity.field_y or 0}"
                 if die is not None else f"Poi{identity.poi_seq or 0}_X{source.x_mm or 0}_Y{source.y_mm or 0}")
        if source.x_mm is not None and source.y_mm is not None:
            xy = (source.x_mm, source.y_mm)
    else:
        point = f"Die{die}_C0_R0"
    embedded = f"{prefix}_{point}_{statistic}_{time}.sme"
    parts = [_string(version), _u32(len(source.channels)), _string(embedded)]
    expected = []
    omitted = 0
    for channels in zip(*(s.channels for s in sources)):
        if statistic == "Rebuilt":
            data, gaps = channels[0].numeric, 0
        else:
            data, gaps = aggregate(channels, statistic)
        expected.append(data)
        omitted += gaps
        parts.append(_channel(channels[0], data, statistic, xy))
    folder = folder.resolve()
    filesystem_path(folder).mkdir(parents=True, exist_ok=True)
    name = _folder_name(prefix)[:125] + f"_{statistic}_{point}_{time}"
    with TemporaryDirectory(dir=filesystem_path(folder)) as scratch:
        temp = Path(scratch) / "verify.sme"
        temp.write_bytes(b"SE3" + base64.b64encode(b"".join(parts)))
        actual = parse_sme_file(temp)
        if actual.identity.die_seq != die or len(actual.channels) != len(expected) or any(
                c.metadata["version"] != version or not np.array_equal(c.numeric, data, equal_nan=True)
                for c, data in zip(actual.channels, expected)):
            raise ValueError("Reader verification failed.")
        suffix = 0
        while True:
            target = folder / (name + (f"({suffix})" if suffix else "") + ".sme")
            try:
                with filesystem_path(target).open("xb") as stream:
                    try:
                        stream.write(temp.read_bytes())
                    except OSError:
                        stream.close()
                        filesystem_path(target).unlink(missing_ok=True)
                        raise
                return target, omitted
            except FileExistsError:
                suffix += 1


def export_statistics(spectra, destination, statistics=("Mean", "3Sigma"), version="SE3.5",
                      *, labels=None):
    if version not in VERSIONS or not statistics or not set(statistics) <= STATS.keys():
        raise ValueError("Choose a supported SE version and statistics.")
    groups = defaultdict(list)
    for s in spectra:
        i = s.identity
        label = labels[s.key] if labels is not None else ""
        groups[label, i.wafer, i.lot, i.pad, i.tool_sn].append(s)
    outputs, issues = [], []
    for (label, wafer, lot, pad, tool), sources in groups.items():
        folder = Path(destination)
        if label:
            folder /= _folder_name(label)
        for stat in statistics:
            try:
                target, omitted = _write_group(folder / stat, sources, version, stat)
                outputs.append(target)
                if omitted:
                    issues.append(f"{target.name}: omitted {omitted} incomplete wavelength points.")
            except (ValueError, OSError, OverflowError, struct.error) as error:
                issues.append(f"{wafer} / {lot} / {pad} / {tool} / {stat}: {error}")
    return outputs, issues

def rebuild_mark2(spectra, destination, labels):
    outputs, issues = [], []
    for source in spectra:
        folder = (Path(destination) / "Rebuilt" / _folder_name(labels[source.key])
                  / _folder_name(source.identity.wafer))
        try:
            path, _ = _write_group(folder, [source], "SE3.5", "Rebuilt")
            outputs.append(path)
        except (ValueError, OSError, OverflowError, struct.error) as error:
            issues.append(f"{source.path.name}: {error}")
    return outputs, issues


def choose_rebuild(viewer):
    from PyQt6.QtWidgets import QFileDialog
    from .workspace_document import document_io
    sources = tuple(viewer.checked_spectra())
    labels = {s.key: viewer.group_options.mark2_caption(s) for s in sources}
    folder = QFileDialog.getExistingDirectory(viewer, "Rebuild SE3.5 from loaded samples by Mark2")
    if folder:
        result = document_io(viewer, lambda: rebuild_mark2(sources, folder, labels),
                             "Rebuilding and verifying SME files…")
        show_report(viewer, *result)


def choose_export(viewer):
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                                 QFormLayout, QLabel, QMessageBox)
    from .workspace_document import document_io
    sources = tuple(viewer.checked_spectra())
    if not sources:
        QMessageBox.information(viewer, "Statistical spectra", "Check spectra first.")
        return
    dialog = QDialog(viewer)
    dialog.setWindowTitle("Export Statistical Spectra")
    layout = QFormLayout(dialog)
    layout.addRow(QLabel(f"{len(sources)} checked spectra · grouped by Wafer / Lot / PAD / Tool"))
    checks = {}
    for stat in STATS:
        checks[stat] = QCheckBox(stat)
        checks[stat].setChecked(True)
        layout.addRow(checks[stat])
    version = QComboBox()
    version.addItems(VERSIONS)
    layout.addRow("SME version", version)
    by_label = QCheckBox("Separate Mark2 folders and statistics")
    if viewer.group_options.mark2["columns"]:
        layout.addRow(by_label)
    layout.addRow(QLabel("3Sigma uses sample SD (n−1). Insufficient samples are reported."))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)
    if not dialog.exec():
        return
    stats = [name for name, box in checks.items() if box.isChecked()]
    if not stats:
        QMessageBox.warning(viewer, "Statistical spectra", "Choose Mean or 3Sigma.")
        return
    folder = QFileDialog.getExistingDirectory(viewer, "Export Statistical Spectra")
    if not folder:
        return
    labels = ({s.key: viewer.group_options.mark2_caption(s) for s in sources}
              if by_label.isChecked() else None)
    selected_version = version.currentText()
    outputs, issues = document_io(viewer, lambda: export_statistics(
        sources, folder, stats, selected_version, labels=labels), "Writing and verifying SME files…")
    show_report(viewer, outputs, issues)


def show_report(viewer, outputs, issues):
    from PyQt6.QtWidgets import QMessageBox
    report = QMessageBox(viewer)
    report.setWindowTitle("SME export")
    report.setText(f"{len(outputs)} SME files verified and exported. {len(issues)} warnings.")
    if issues:
        report.setDetailedText("\n".join(issues))
    report.exec()

