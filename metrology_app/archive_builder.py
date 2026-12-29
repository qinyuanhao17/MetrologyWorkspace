"""Public Archive Builder API. See archive_codec for the XAR wire format."""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import struct
import tempfile
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np


# First revision per JP release is the default for newly built archives.
# Editing an existing document keeps its exact revision.
JP_REVISIONS = {"JP6.1": (7, 8), "JP5.2": (5,)}
JP_VERSIONS = tuple(JP_REVISIONS)
DEFAULT_JP_VERSION = JP_VERSIONS[0]

N_WL = 903               # historical template assumption, not a format rule
N_CH = 16
N_MATRIX = N_WL * N_CH

# Every record states its own point count, so the archive accepts any length
# in this range; the 903 above is only the template's own sample count.
N_WL_MIN = 64
N_WL_MAX = 8192

TEMPLATE_FILENAME = "archive_template.bin"
TEMPLATE_MAGIC = b"MWARCTPL"

# What the vendor tool writes into the echo block for a sample whose REF value
# is empty: 0x7FF0000000000001, not the canonical quiet NaN of math.nan.
EMPTY_VALUE_BITS = 0x7FF0000000000001

MAX_PARAMETERS = 64

REFERENCE_COLUMNS = (
    "Wafer ID", "Lot ID", "Tool SN", "PAD Name",
    "Die Seq", "FIELD X", "FIELD Y", "Time",
)

# Mueller columns inside SpectrumChannel.numeric (0 is wavelength).
MUELLER_SLICE = slice(8, 24)


class ArchiveError(ValueError):
    """An archive request that cannot be satisfied from the supplied inputs."""


# --------------------------------------------------------------------------- template

@dataclass(frozen=True, slots=True)
class ArchiveTemplate:
    """Fixed byte regions borrowed from a vendor-written archive."""

    record0_meta: bytes
    record1_meta: bytes
    tail: bytes
    version: int = 1

    @property
    def record0_head(self) -> bytes:
        return self.record0_meta[0:0x0AAD]

    @property
    def record0_tail(self) -> bytes:
        return self.record0_meta[0x0B91:]

    @property
    def record_constant(self) -> dict[str, Any]:
        fields = parse_meta(self.record1_meta)
        if fields is None:
            raise ArchiveError("Bundled archive template has no usable record metadata")
        return fields


def default_template_path() -> Path:
    return Path(__file__).with_name("assets") / TEMPLATE_FILENAME


def load_template(path: str | Path | None = None) -> ArchiveTemplate:
    source = Path(path) if path is not None else default_template_path()
    try:
        blob = source.read_bytes()
    except OSError as error:
        raise ArchiveError(f"Cannot read archive template: {source}") from error
    if blob[:8] != TEMPLATE_MAGIC:
        raise ArchiveError(f"Not an archive template: {source}")
    version = struct.unpack_from("<I", blob, 8)[0]
    offset = 12
    pieces = []
    for _ in range(3):
        if offset + 4 > len(blob):
            raise ArchiveError("Truncated archive template")
        size = struct.unpack_from("<I", blob, offset)[0]
        offset += 4
        pieces.append(blob[offset:offset + size])
        offset += size
    record0, record1, tail = pieces
    if len(record0) < 0x0B91 or len(record1) < 200 or len(tail) < 512:
        raise ArchiveError("Archive template regions are implausibly short")
    return ArchiveTemplate(record0, record1, tail, version)


# --------------------------------------------------------------------------- reference

@dataclass(frozen=True, slots=True)
class ReferenceTable:
    columns: tuple[str, ...]
    rows: tuple[dict[str, str], ...]

    @property
    def parameter_columns(self) -> tuple[str, ...]:
        return tuple(name for name in self.columns
                     if name and name not in REFERENCE_COLUMNS)

    def parameter_values(self, name: str) -> list[float | None]:
        return [_to_float(row.get(name, "")) for row in self.rows]


def read_reference_file(path: str | Path) -> ReferenceTable:
    """Use the same CSV quoting and encoding rules as the GUI."""
    from .archive_link import _read_table
    header, rows = _read_table(Path(path))
    return ReferenceTable(tuple(header), tuple(dict(zip(header, row)) for row in rows))


def timestamp_digits(value: Any) -> str:
    """Normalise a timestamp to the 17 digit yyyyMMddHHmmssmmm used as the key."""
    return re.sub(r"[^0-9]", "", str(value or ""))


def _to_float(value: Any) -> float | None:
    from .archive_link import reference_parameter_value
    number = reference_parameter_value({"REF": value}, "REF")
    return None if math.isnan(number) else number


# --------------------------------------------------------------------------- metadata

def _u64(value: int) -> bytes:
    return struct.pack("<Q", value)


def _qstring(text: str) -> bytes:
    try:
        encoded = text.encode("gb18030")
    except UnicodeError as error:
        raise ArchiveError("Unencodable XAR string") from error
    if len(encoded) > 65536:
        raise ArchiveError("Oversized XAR string")
    return _u64(len(encoded)) + encoded


def sample_position(metadata: dict) -> bytes:
    """Use the embedded position fields observed in tagged SME/XAR pairs."""
    tag = str(metadata.get("embedded_common_hex_id") or "")
    if not re.fullmatch(r"[a-fA-F0-9]{32}", tag):
        return b""
    try:
        x = float(metadata.get("X_filename"))
        y = float(metadata.get("Y_filename"))
    except (TypeError, ValueError):
        return b""
    radius = math.hypot(x, y)
    if not math.isfinite(radius):
        return b""
    return _qstring(tag) + struct.pack("<ddd", x, y, radius) + bytes(24)


def _value_bytes(value: float | None) -> bytes:
    if value is None:
        return struct.pack("<Q", EMPTY_VALUE_BITS)
    return struct.pack("<d", float(value))


def _variance_mean(values: Sequence[float]) -> float:
    """The vendor's mean: naive left-to-right sum, then one division."""
    total = 0.0
    for value in values:
        total += float(value)
    return total / len(values) if len(values) else 0.0


def parse_meta(meta: bytes) -> dict[str, Any] | None:
    """Decode the 452 byte (record 1..N) metadata block."""
    if len(meta) < 200:
        return None
    offset = 0

    def take(fmt: str) -> Any:
        nonlocal offset
        value = struct.unpack_from(fmt, meta, offset)[0]
        offset += struct.calcsize(fmt)
        return value

    def take_string() -> str:
        nonlocal offset
        size = take("<Q")
        if offset + size > len(meta):
            raise ArchiveError("Metadata string overruns its block")
        value = meta[offset:offset + size].decode("gb18030")
        offset += size
        return value

    fields: dict[str, Any] = {}
    fields["a"] = take("<Q")
    fields["b"] = take("<I")
    fields["c"] = take("<I")
    fields["dd"] = take("<I")
    offset += 4
    fields["magic"] = meta[offset - 4:offset].decode("latin-1")
    if fields["magic"] not in ("UVSE", "IRSE"):
        return None
    fields["config"] = take_string()
    fields["pad1"] = take("<Q")
    fields["recipe2"] = take_string()
    fields["step"] = take_string()
    fields["e"] = take("<i")
    fields["f"] = take("<i")
    fields["ts"] = take_string()
    fields["g"] = take("<Q")
    fields["h"] = take("<i")
    fields["path"] = take_string()
    fields["recipe1"] = take_string()
    fields["cell"] = take_string()
    fields["die"] = take_string()
    fields["rest"] = meta[offset:]
    return fields


def build_meta(fields: dict[str, Any]) -> bytes:
    out = bytearray()
    out += struct.pack("<Q", fields["a"])
    out += struct.pack("<III", fields["b"], fields["c"], fields["dd"])
    out += fields["magic"].encode("latin-1")
    out += _qstring(fields["config"])
    out += struct.pack("<Q", fields["pad1"])
    out += _qstring(fields["recipe2"])
    out += _qstring(fields["step"])
    out += struct.pack("<Ii", int(fields["e"]) & 0xFFFFFFFF, int(fields["f"]))
    out += _qstring(fields["ts"])
    out += struct.pack("<Q", fields["g"])
    out += struct.pack("<i", fields["h"])
    out += _qstring(fields["path"])
    out += _qstring(fields["recipe1"])
    out += _qstring(fields["cell"])
    out += _qstring(fields["die"])
    out += fields["rest"]
    return bytes(out)


# --------------------------------------------------------------------------- entries

@dataclass(frozen=True, slots=True)
class ArchiveChannel:
    """One spectral channel of a sample (single-channel samples have one)."""

    instrument: str
    label: str
    wavelength: np.ndarray
    matrix: np.ndarray
    aoi: float | None = None
    azi: float | None = None
    padding: tuple[bytes, bytes] = (bytes(8), bytes(8))


@dataclass(slots=True)
class ArchiveEntry:
    """One spectrum and its parameters, ready to be written into an archive.

    ``parameters`` carries one value per REF parameter; ``None`` (or NaN, which
    the window code produces for an unmatched row) means the REF value is empty
    for this sample.  ``parameter`` is the single-parameter shorthand kept for
    callers that only ever write one column.
    """

    sme_path: str
    wafer: str
    lot: str
    tool_sn: str
    pad: str
    die: str
    field_x: int
    field_y: int
    timestamp: str
    parameter: float | None
    wavelength: np.ndarray
    matrix: np.ndarray
    ref_type: str = "Accuracy"
    test_flag: int = 1
    channels: tuple = ()
    parameters: tuple | None = None
    sample_metadata: bytes = b""
    separator: bytes = b""
    split_extra: int = 0

    def parameter_values(self, count: int | None = None) -> tuple[float | None, ...]:
        """One value per parameter; NaN is treated as an empty REF value."""
        raw = tuple(self.parameters) if self.parameters is not None else (self.parameter,)
        values: list[float | None] = []
        for value in raw:
            if value is None:
                values.append(None)
                continue
            number = float(value)
            values.append(None if math.isnan(number) else number)
        if count is not None and len(values) != count:
            raise ArchiveError(
                f"{Path(self.sme_path).name}: {len(values)} parameter values, "
                f"but the archive has {count} parameter columns"
            )
        return tuple(values)

    def validate(self) -> None:
        channels = self.channels or (self,)
        for channel in channels:
            wavelength = np.asarray(channel.wavelength)
            matrix = np.asarray(channel.matrix)
            count = int(wavelength.size)
            if not (N_WL_MIN <= count <= N_WL_MAX):
                raise ArchiveError(
                    f"{Path(self.sme_path).name}: wavelength has {count} points, "
                    f"outside the supported range {N_WL_MIN}..{N_WL_MAX}"
                )
            if wavelength.shape != (count,):
                raise ArchiveError(f"{Path(self.sme_path).name}: wavelength must be one dimensional")
            if matrix.shape != (N_CH, count):
                raise ArchiveError(
                    f"{Path(self.sme_path).name}: matrix is {matrix.shape}, "
                    f"expected {(N_CH, count)}"
                )
            if not np.all(np.diff(wavelength) > 0):
                raise ArchiveError(f"{self.sme_path}: wavelengths must increase")
            if not np.isfinite(wavelength).all() or not np.isfinite(matrix).all():
                raise ArchiveError(f"{Path(self.sme_path).name}: non-finite spectral values")
        for value in self.parameter_values():
            if value is not None and not math.isfinite(value):
                raise ArchiveError(f"{Path(self.sme_path).name}: parameter is not a finite number")


def sort_key(entry: ArchiveEntry) -> tuple:
    """Vendor order: wafer, then timestamp."""
    return (entry.wafer, entry.timestamp)


# --------------------------------------------------------------------------- build

@dataclass(frozen=True, slots=True)
class ArchiveSummary:
    path: Path
    size_bytes: int
    record_count: int
    parameter_name: str
    parameter_mean: float
    train_count: int
    test_count: int
    sha256: str
    parameter_names: tuple[str, ...] = ()
    parameter_means: tuple[float, ...] = ()
    jp_version: str = DEFAULT_JP_VERSION

    @property
    def column_count(self) -> int:
        return len(self.parameter_names) or (1 if self.parameter_name else 0)


def _parameter_names(
    parameter_name: str | None, parameter_names: Sequence[str] | None
) -> tuple[str, ...]:
    if parameter_names is not None:
        names = tuple(str(name) for name in parameter_names)
    elif parameter_name:
        names = (str(parameter_name),)
    else:
        raise ArchiveError("An archive needs at least one parameter name")
    if not names or len(names) > MAX_PARAMETERS:
        raise ArchiveError(f"An archive cannot carry {len(names)} parameter columns")
    if any(not name.strip() for name in names):
        raise ArchiveError("A parameter column needs a non-empty name")
    if len(set(names)) != len(names):
        raise ArchiveError("Duplicate REF parameter names")
    return names


def build_archive_bytes(
    entries: Sequence[ArchiveEntry],
    template: ArchiveTemplate,
    *,
    parameter_name: str | None = None,
    parameter_names: Sequence[str] | None = None,
    split: bool | None = None,
    jp_version: str | None = None,
) -> tuple[bytes, int, float]:
    """Encode a uniform sequence of samples, with one REF row per sample."""
    from .archive_codec import emit
    names = _parameter_names(parameter_name, parameter_names)
    buffer = io.BytesIO()
    _, means = emit(buffer, entries, template, names, split, jp_version)
    return buffer.getvalue(), len(entries), means[0]


# --------------------------------------------------------------------------- read

_TS17 = re.compile(r"\d{17}")


def filename_timestamp(path: str) -> str:
    """The 17 digit timestamp carried by the .sme file name."""
    matches = _TS17.findall(Path(str(path)).name)
    return matches[-1] if matches else ""


@dataclass(slots=True)
class ArchiveRecordView:
    """One decoded record, enough to rebuild the table the vendor tool shows."""

    index: int
    path: str
    wafer: str
    lot: str
    tool_sn: str
    pad: str
    die: str
    field_x: int
    field_y: int
    chained_timestamp: str
    wavelength: np.ndarray
    matrix: np.ndarray
    parameter: float | None = None
    ref_type: str = ""
    test_flag: int = 1
    channel_index: int = 0
    parameters: tuple = ()
    instrument: str = ""
    label: str = ""
    aoi: float | None = None
    azi: float | None = None
    sample_metadata: bytes = b""
    channel_padding: tuple = ()
    separator: bytes = b""

    @property
    def sme_name(self) -> str:
        return Path(self.path).name

    @property
    def time_text(self) -> str:
        return self.chained_timestamp or filename_timestamp(self.path)


@dataclass(frozen=True, slots=True)
class ArchiveDocument:
    path: Path
    size_bytes: int
    records: tuple[ArchiveRecordView, ...]
    parameter_name: str
    split_state: int
    flag_count: int
    parameter_names: tuple[str, ...] = ()
    layout: Any = None

    @property
    def jp_version(self) -> str:
        return self.layout.header.jp_version

    def save_as(self, path, *, entries=None, parameter_names=None, split=None, jp_version=None):
        """Export an edited copy, preserving the source layout and unknown fields."""
        if self.path.name and Path(path).resolve() == self.path.resolve():
            raise ArchiveError("Choose a different file to preserve the source archive")
        return write_archive(path, self.entries() if entries is None else entries,
                             self.layout, parameter_names=self.columns if parameter_names is None
                             else parameter_names, split=split, jp_version=jp_version)

    def entries(self):
        """Return editable labels and flags with shared, read-only spectral arrays."""
        from .archive_codec import document_entries
        return document_entries(self)

    @property
    def samples(self) -> tuple[ArchiveRecordView, ...]:
        """One representative record per sample (the first channel)."""
        return tuple(record for record in self.records if record.channel_index == 0)

    @property
    def sample_count(self) -> int:
        return len(self.samples)

    @property
    def channel_count(self) -> int:
        return max((record.channel_index for record in self.records), default=-1) + 1

    @property
    def train_count(self) -> int:
        return sum(1 for record in self.samples if record.test_flag == 1)

    @property
    def test_count(self) -> int:
        return sum(1 for record in self.samples if record.test_flag == 0)

    @property
    def parameter_mean(self) -> float | None:
        values = [record.parameter for record in self.samples
                  if record.parameter is not None and np.isfinite(record.parameter)]
        return _variance_mean(values) if values else None

    @property
    def columns(self) -> tuple[str, ...]:
        return self.parameter_names or ((self.parameter_name,) if self.parameter_name else ())


@dataclass(frozen=True, slots=True)
class ArchiveInventory:
    """User-facing counts and unique identities decoded from an archive."""

    path: Path
    size_bytes: int
    sample_count: int
    spectrum_count: int
    channel_count: int
    channel_histogram: tuple[tuple[int, int], ...]
    tool_sns: tuple[str, ...]
    lots: tuple[str, ...]
    wafers: tuple[str, ...]
    pads: tuple[str, ...]
    parameter_names: tuple[str, ...]
    ref_type_counts: tuple[tuple[str, int], ...]
    train_count: int
    test_count: int
    empty_value_count: int
    wavelength_points: tuple[int, ...]


def summarize_archive(document: ArchiveDocument) -> ArchiveInventory:
    """Summarize samples separately from their per-channel spectral records."""
    samples = document.samples

    def identities(field: str) -> tuple[str, ...]:
        values = {
            str(getattr(sample, field)).strip()
            for sample in samples
            if str(getattr(sample, field)).strip()
        }
        return tuple(sorted(values, key=lambda value: (value.casefold(), value)))

    channels_per_sample: list[int] = []
    for record in document.records:
        if record.channel_index == 0:
            channels_per_sample.append(0)
        if channels_per_sample:
            channels_per_sample[-1] += 1
    histogram: dict[int, int] = {}
    for count in channels_per_sample:
        histogram[count] = histogram.get(count, 0) + 1

    ref_types: dict[str, int] = {}
    for sample in samples:
        name = str(sample.ref_type).strip("\x00 ") or "(empty)"
        ref_types[name] = ref_types.get(name, 0) + 1

    return ArchiveInventory(
        path=document.path,
        size_bytes=document.size_bytes,
        sample_count=len(samples),
        spectrum_count=len(document.records),
        channel_count=document.channel_count,
        channel_histogram=tuple(sorted(histogram.items())),
        tool_sns=identities("tool_sn"),
        lots=identities("lot"),
        wafers=identities("wafer"),
        pads=identities("pad"),
        parameter_names=tuple(document.columns),
        ref_type_counts=tuple(sorted(
            ref_types.items(), key=lambda item: (item[0].casefold(), item[0])
        )),
        train_count=document.train_count,
        test_count=document.test_count,
        empty_value_count=sum(
            value is None for sample in samples for value in sample.parameters
        ),
        wavelength_points=tuple(sorted({
            int(record.wavelength.size) for record in document.records
        })),
    )


def parse_archive_bytes(data: bytes) -> ArchiveDocument:
    from .archive_codec import read_document
    return read_document(data)


def read_archive(path: str | Path) -> ArchiveDocument:
    from .archive_codec import read_document
    source = Path(path)
    # NumPy views keep the read-only mapping alive for the lifetime of the
    # spectral arrays. Small files use immutable bytes to avoid extra handles.
    data = (np.memmap(source, dtype=np.uint8, mode="r")
            if source.stat().st_size >= 32 * 1024 * 1024 else source.read_bytes())
    return read_document(data, source)


def write_archive(
    path: str | Path,
    entries: Sequence[ArchiveEntry],
    template: ArchiveTemplate,
    *,
    parameter_name: str | None = None,
    parameter_names: Sequence[str] | None = None,
    split: bool | None = None,
    jp_version: str | None = None,
) -> ArchiveSummary:
    """Stream to a sibling file, independently parse and compare before replacement."""
    from .archive_codec import emit, verify
    names = _parameter_names(parameter_name, parameter_names)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".xar-", delete=False) as stream:
            temporary = Path(stream.name)
            header, means = emit(stream, entries, template, names, split, jp_version)
            stream.flush()
            os.fsync(stream.fileno())
        # Keep large files mapped only through verification. On Windows even
        # an exception's local NumPy views can prevent deleting the temp file.
        try:
            verify(read_archive(temporary), entries, names, header)
        except Exception as error:
            traceback.clear_frames(error.__traceback__)
            raise
        size = temporary.stat().st_size
        hasher = hashlib.sha256()
        with temporary.open("rb") as check:
            for chunk in iter(lambda: check.read(1024 * 1024), b""):
                hasher.update(chunk)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return ArchiveSummary(
        path=target,
        size_bytes=size,
        record_count=sum(len(entry.channels) or 1 for entry in entries),
        parameter_name=names[0],
        parameter_mean=means[0] if means else 0.0,
        train_count=sum(1 for entry in entries if int(entry.test_flag) == 1),
        test_count=sum(1 for entry in entries if int(entry.test_flag) == 0),
        sha256=hasher.hexdigest(),
        jp_version=header.jp_version,
        parameter_names=names,
        parameter_means=means,
    )


__all__ = [
    "DEFAULT_JP_VERSION",
    "JP_VERSIONS",
    "ArchiveChannel",
    "ArchiveDocument",
    "ArchiveEntry",
    "ArchiveError",
    "ArchiveInventory",
    "ArchiveRecordView",
    "ArchiveSummary",
    "ArchiveTemplate",
    "EMPTY_VALUE_BITS",
    "MAX_PARAMETERS",
    "N_CH",
    "N_MATRIX",
    "N_WL",
    "N_WL_MAX",
    "N_WL_MIN",
    "REFERENCE_COLUMNS",
    "build_archive_bytes",
    "default_template_path",
    "filename_timestamp",
    "load_template",
    "parse_archive_bytes",
    "parse_meta",
    "read_archive",
    "read_reference_file",
    "sample_position",
    "summarize_archive",
    "timestamp_digits",
    "write_archive",
]
