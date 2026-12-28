"""Recover measured Mueller channels and reference values from XAR samples."""
import base64
import re
import struct
import tempfile
from pathlib import Path

import numpy as np
from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.utils import get_column_letter

from .archive_builder import ArchiveError
from .sme_spectra import parse_sme_file


def _string(text):
    data = str(text).encode("utf-16-be")
    return struct.pack(">I", len(data)) + data


def _vector(values):
    data = np.asarray(values, dtype=">f8")
    return struct.pack(">I", data.size) + data.tobytes()


def _position(entry):
    # Only the tagged XAR layout has a verified position block.
    metadata = entry.sample_metadata
    if len(metadata) == 88 and metadata[:8] == struct.pack("<Q", 32):
        tag = metadata[8:40]
        if re.fullmatch(b"[0-9a-fA-F]{32}", tag):
            x, y = struct.unpack_from("<dd", metadata, 40)
            if np.isfinite([x, y]).all():
                return (x, y), tag.decode("ascii")
    return (), ""


def _sme(entry, path, stem):
    coords, tag = _position(entry)
    embedded = stem
    if coords:
        embedded = stem.removesuffix("_" + entry.timestamp)
        embedded += f"_X{coords[0]}_Y{coords[1]}_{entry.timestamp}_{tag}"
    data = bytearray(_string("SE3.3") + struct.pack(">I", len(entry.channels)))
    data += _string(embedded + ".sme")
    for channel in entry.channels:
        if channel.aoi is None or channel.azi is None:
            raise ArchiveError(f"{path.name}: missing AOI or AZI")
        data += struct.pack(">I", 1) + _string("") + _string(channel.instrument)
        data += _string(channel.instrument.split("_")[0])
        data += struct.pack(">ddd", channel.aoi, 0., channel.azi)
        data += _string(channel.label) + bytes(32 + 8)
        data += _vector(coords)
        # Compact SE3. Empty counted vectors denote unavailable ancillary data.
        data += bytes(4) + _vector(channel.wavelength)
        data += bytes(5 * 4) + _vector(channel.matrix.T)
        data += bytes(4 * 4 + 40)
    path.write_bytes(b"SE3" + base64.b64encode(data))
    spectrum = parse_sme_file(path)
    if len(spectrum.channels) != len(entry.channels):
        raise ArchiveError(f"{path.name}: channel count mismatch")
    for actual, expected in zip(spectrum.channels, entry.channels):
        if (actual.instrument != expected.instrument or actual.key.azi_deg != expected.azi
                or actual.key.aoi_deg != expected.aoi
                or not np.array_equal(actual.wavelength, expected.wavelength)
                or not np.array_equal(actual.numeric[:, 8:24].T, expected.matrix)):
            raise ArchiveError(f"{path.name}: spectrum verification failed")


def _append(sheet, values):
    cells = []
    for value in values:
        cell = Cell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        cells.append(cell)
    sheet.append(cells)


def restore_archive(target, entries, names):
    """Publish only after all samples have passed SME read-back."""
    target = Path(target)
    if not entries or not names:
        raise ArchiveError("Select at least one spectrum and parameter.")
    if target.exists():
        raise FileExistsError(str(target))
    book = Workbook()
    sheet = book.active
    sheet.title = "REF"
    sheet.freeze_panes = "B2"
    headers = ["Wafer ID", "Lot ID", "Tool SN", "PAD Name", "Die Seq", "FIELD X",
               "FIELD Y", "Time", "File Name", "TestFlag", "Ref Type", *names]
    if len(set(headers)) != len(headers):
        raise ArchiveError("A parameter name conflicts with a REF identity column.")
    _append(sheet, headers)
    for index, header in enumerate(headers, 1):
        width = 42 if header == "File Name" else max(22, len(header) + 3)
        sheet.column_dimensions[get_column_letter(index)].width = width
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        root = Path(temporary) / "restore"
        folder = root / "Spectra"
        folder.mkdir(parents=True)
        used = set()
        for index, entry in enumerate(entries, 1):
            stem = (f"{entry.wafer}_{entry.lot}_{entry.tool_sn}_{entry.pad}"
                    f"_Die{entry.die}_C{entry.field_x}_R{entry.field_y}_{entry.timestamp}")
            # Never reuse an archive-supplied directory. A serial also protects
            # samples with identical names on case-insensitive file systems.
            safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", stem)
            filename = safe + ".sme"
            if len(filename.encode("utf-8")) > 220:
                filename = f"Sample_{index:06d}.sme"
            if filename.casefold() in used:
                filename = f"{filename[:-4]}_{index:06d}.sme"
            while filename.casefold() in used:
                filename = "_" + filename
            used.add(filename.casefold())
            _sme(entry, folder / filename, stem)
            _append(sheet, [entry.wafer, entry.lot, entry.tool_sn, entry.pad, entry.die,
                            entry.field_x, entry.field_y, str(entry.timestamp), filename,
                            entry.test_flag, entry.ref_type, *entry.parameter_values(len(names))])
        sheet.auto_filter.ref = sheet.dimensions
        book.save(root / "REF.xlsx")
        if target.exists():
            raise FileExistsError(str(target))
        root.rename(target)
    return target
