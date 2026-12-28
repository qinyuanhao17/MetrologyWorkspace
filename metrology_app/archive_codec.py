"""Sequential XAR codec for the observed version 7 and 8 layouts.

Opaque settings belong to the original document. Keep those bytes when
editing. New documents use instrument defaults, never a template wafer's
identity or position. All offsets below are relative to their own section.
"""
from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from .archive_builder import (
    ArchiveChannel, ArchiveDocument, ArchiveEntry, ArchiveError, ArchiveRecordView,
    MAX_PARAMETERS, N_CH, N_WL_MAX, N_WL_MIN, _parameter_names,
    _qstring, _u64, _value_bytes, _variance_mean,
)


def require(condition, message):
    if not condition:
        raise ArchiveError(message)


class Reader:
    def __init__(self, data):
        self.data = memoryview(data)
        self.pos = 0

    def take(self, size):
        start = self.pos
        require(0 <= size <= len(self.data) - start, f"Truncated XAR field at {start}")
        self.pos += size
        return self.data[start:self.pos]

    def unpack(self, fmt):
        return struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))

    def number(self, fmt="Q"):
        return self.unpack(fmt)[0]

    def expect(self, expected, name, fmt="Q"):
        value = self.number(fmt)
        require(value == expected, f"Invalid {name} at {self.pos}: {value}, expected {expected}")

    def string(self):
        size = self.number()
        require(size <= 65536, f"Oversized string at {self.pos}")
        raw = bytes(self.take(size))
        try:
            return raw.decode("gb18030")
        except UnicodeError as error:
            raise ArchiveError(f"Invalid string encoding at {self.pos - size}") from error

    def doubles(self, size):
        return np.frombuffer(self.take(size * 8), dtype="<f8")


@dataclass(frozen=True)
class Descriptor:
    family: str
    label: str
    control: bytes
    config: bytes
    reserved: bytes

    @property
    def angles(self):
        return struct.unpack_from("<dd", self.control, 4)


@dataclass(frozen=True)
class Header:
    prefix: bytes
    descriptors: tuple[Descriptor, ...]
    first_extra: bytes
    settings: bytes
    count: int
    split: int

    @property
    def version(self):
        return self.prefix[4]


def read_header(r):
    prefix = bytes(r.take(20))
    magic, version, channels = struct.unpack_from("<IIQ", prefix)
    require(magic == 6 and version in (7, 8), f"Unsupported XAR signature/version {magic}/{version}")
    require(0 < channels <= len(r.data) // 2400, "Invalid channel count")
    descriptors = []
    for index in range(channels):
        control = bytes(r.take(28))
        if index == 0:
            extra = bytes(r.take(4))
        # Both template families have the same size instrument configuration.
        config = bytes(r.take(2349))
        family = r.string()
        r.expect(index + 1, "descriptor index", "I")
        label = r.string()
        desc = Descriptor(family, label, control, config, bytes(r.take(8)))
        require(all(map(math.isfinite, desc.angles)), "Non-finite channel angles")
        descriptors.append(desc)
    settings = bytes(r.take(288 if version == 7 else 300))
    split = struct.unpack_from("<Q", settings, -45 if version == 7 else -49)[0]
    require(split in (1, 3), f"Unknown split state {split}")
    count = struct.unpack_from("<Q", settings, len(settings) - 16)[0]
    require(count > 0, "No samples")
    return Header(prefix, tuple(descriptors), extra, settings, count, split)


def header_bytes(header):
    out = bytearray(header.prefix)
    struct.pack_into("<Q", out, 8, len(header.descriptors))
    for i, desc in enumerate(header.descriptors):
        out += desc.control
        if not i:
            out += header.first_extra
        out += desc.config
        out += _qstring(desc.family) + struct.pack("<I", i + 1)
        out += _qstring(desc.label) + desc.reserved
    settings = bytearray(header.settings)
    struct.pack_into("<Q", settings, -45 if header.version == 7 else -49, header.split)
    struct.pack_into("<Q", settings, -16, header.count)
    return out + settings


def read_stats(r, width):
    start = r.pos
    groups = []
    for group in range(6):
        if group == 0:
            r.take(8)
        elif group == 1:
            r.take(40)
        size = r.number()
        require(0 < size <= 64, "Invalid statistics group")
        fields = []
        for _ in range(size):
            name = r.string()
            count = r.number()
            require(count == (1 if group == 1 else width), f"Invalid statistics width for {name}")
            offset = r.pos - start
            fields.append((name, offset, tuple(r.doubles(count))))
        groups.append(fields)
    return bytes(r.data[start:r.pos]), groups


@dataclass(frozen=True)
class Tail:
    prefix: bytes
    index_gap: bytes
    stats: bytes
    echo_gap: bytes
    suffix: bytes
    names: tuple
    rows: tuple
    types: tuple
    flags: bytes
    split_extra: bytes


@dataclass(frozen=True)
class Layout:
    header: Header
    tail: Tail
    ref_offset: int
    first_marker: bytes


def read_tail(r, n, split):
    prefix = bytes(r.take(8))
    width = r.number()
    require(1 <= width <= MAX_PARAMETERS, f"Invalid REF width {width}")
    names = _parameter_names(None, tuple(r.string() for _ in range(width)))
    r.expect(width, "value columns")
    columns = []
    for _ in names:
        count = r.number()
        require(count <= n, "Too many REF values")
        values = r.doubles(count)
        require(np.isfinite(values).all(), "Non-finite sparse value")
        columns.append(values)
    r.expect(width, "index columns")
    rows = [[None] * width for _ in range(n)]
    for j, values in enumerate(columns):
        r.expect(len(values), "sparse index count")
        for value in values:
            index = r.number("i")
            require(0 <= index < n and rows[index][j] is None, "Invalid or repeated REF index")
            rows[index][j] = float(value)
    gap = bytes(r.take(16))
    r.expect(n, "Ref Type count")
    types = tuple(r.string() for _ in rows)
    stats, groups = read_stats(r, width)
    for group in groups[2:]:
        for name, _, values in group:
            if name.endswith("Mean"):
                for j, value in enumerate(values):
                    if len(columns[j]):
                        require(math.isclose(value, _variance_mean(columns[j]), rel_tol=1e-11, abs_tol=1e-12),
                                f"Inconsistent {name} for {names[j]}")
    r.expect(n, "echo count")
    for row in rows:
        r.expect(width, "echo width")
        require(r.take(width * 8) == b"".join(map(_value_bytes, row)), "REF echo disagrees with index")
    echo_gap = bytes(r.take(28))
    r.expect(n, "TestFlag count")
    flags = bytes(r.take(n))
    require(set(flags) <= {0, 1}, "Invalid TestFlag")
    require(split == 3 or 0 not in flags, "Unsplit header contains test rows")
    suffix = bytes(r.take(176))
    r.expect(n if split == 3 else 0, "split array size")
    extra = bytes(r.take(n)) if split == 3 else b""
    suffix += bytes(r.take(8))
    require(r.pos == len(r.data), "Unexpected data after XAR suffix")
    return Tail(prefix, gap, stats, echo_gap, suffix, names, tuple(map(tuple, rows)), types, flags, extra)


def read_document(data, path=Path("")):
    r = Reader(data)
    header = read_header(r)
    n = header.count
    channels = len(header.descriptors)
    require(n * channels <= len(data) // (136 * N_WL_MIN), "Implausible sample count")
    records = []
    for sample in range(n):
        start = len(records)
        identity = tuple(r.string() for _ in range(4))
        meta_start = r.pos
        r.string()  # measured position identifier
        r.take(24 + 24)  # X, Y, radius and reserved words
        meta = bytes(r.data[meta_start:r.pos])
        r.expect(channels, "sample channel count")
        if not sample:
            marker = bytes(r.take(4))
        for index, desc in enumerate(header.descriptors):
            ctrl = bytes(r.take(28))
            require(ctrl == desc.control, f"Channel control disagrees with header at sample {sample}, channel {index}")
            points = r.number()
            require(N_WL_MIN <= points <= N_WL_MAX, f"Unsupported wavelength count {points}")
            wave = r.doubles(points)
            r.expect(points * N_CH, "Mueller count")
            matrix = r.doubles(points * N_CH).reshape(N_CH, points)
            require(np.isfinite(wave).all() and np.all(np.diff(wave) > 0)
                    and np.isfinite(matrix).all(), f"Invalid spectrum at sample {sample}, channel {index}")
            lead = bytes(r.take(8))
            r.expect(index + 1, "channel end index", "I")
            require((r.string(), r.string()) == (desc.family, desc.label), "Channel label mismatch")
            trail = bytes(r.take(8))
            records.append(ArchiveRecordView(
                len(records), identity[0], identity[1], "", "", identity[2], identity[3],
                0, 0, "", wave, matrix, channel_index=index, instrument=desc.family,
                label=desc.label, aoi=desc.angles[0], azi=desc.angles[1],
                sample_metadata=meta, channel_padding=(lead, trail)))
        lot, tool = r.string(), r.string()
        y, x = r.unpack("ii")
        timestamp = r.string()
        separator = bytes(r.take(12)) if sample + 1 < n else b""
        for record in records[start:]:
            record.lot, record.tool_sn = lot, tool
            record.field_x, record.field_y = x, y
            record.chained_timestamp = timestamp
            record.separator = separator
    offset = r.pos
    tail = read_tail(r, n, header.split)
    for i, record in enumerate(records):
        j = i // channels
        record.parameters = tail.rows[j]
        record.parameter = tail.rows[j][0]
        record.ref_type = tail.types[j]
        record.test_flag = tail.flags[j]
    return ArchiveDocument(path, len(data), tuple(records), tail.names[0], header.split,
                           sum(tail.flags), tail.names, Layout(header, tail, offset, marker))


def document_entries(doc):
    entries = []
    count = len(doc.layout.header.descriptors)
    for i, s in enumerate(doc.samples):
        channels = tuple(ArchiveChannel(r.instrument, r.label, r.wavelength, r.matrix,
                                        r.aoi, r.azi, r.channel_padding)
                         for r in doc.records[s.index:s.index + count])
        entries.append(ArchiveEntry(
            s.path, s.wafer, s.lot, s.tool_sn, s.pad, s.die, s.field_x, s.field_y,
            s.chained_timestamp, s.parameter, s.wavelength, s.matrix, s.ref_type,
            s.test_flag, channels, s.parameters, s.sample_metadata, s.separator,
            doc.layout.tail.split_extra[i] if doc.layout.tail.split_extra else 0))
    return entries


def template_layout(template):
    if isinstance(template, Layout):
        return template
    r = Reader(getattr(template, "record0", None) or template.record0_meta)
    header = read_header(r)
    r = Reader(template.tail)
    r.take(12)
    r.string()
    r.string()
    r.take(8)
    r.string()
    r.string()
    r.take(8)
    r.string()
    tail = read_tail(r, header.count, header.split)
    return Layout(header, tail, 0, struct.pack("<I", 3))


def channels_of(entry):
    return entry.channels or (ArchiveChannel("UVSE", "UVSE_0_45.00",
                                             entry.wavelength, entry.matrix),)


def channel_identity(channel):
    family = next((f for f in ("UVSE", "IRSE") if channel.instrument.upper().startswith(f)), None)
    require(family, f"Unsupported instrument {channel.instrument}")
    match = re.search(r"_([-+]?\d+(?:\.\d+)?)$", channel.label)
    azi = channel.azi
    if azi is None and match:
        azi = float(match[1])
    require(azi is not None and math.isfinite(azi), "Missing or invalid azimuth")
    require(channel.aoi is None or math.isfinite(channel.aoi), "Invalid incidence angle")
    label = f"{family}_0_{azi:.2f}"
    return family, label, channel.aoi, azi


def make_header(source, channels, n, split, editing):
    base = source.header
    descriptors = []
    for i, channel in enumerate(channels):
        family, label, aoi, azi = channel_identity(channel)
        if editing:
            choices = [d for d in base.descriptors if d.family == family and d.label == channel.label
                       and d.angles == (aoi, azi)]
            require(choices, "Cannot substitute a new channel into an existing instrument layout")
            desc = choices[0]
        else:
            desc = next((d for d in base.descriptors if d.family == family), None)
            if desc is None:
                from .archive_multi import load_multi_template
                desc = next(d for d in template_layout(load_multi_template()).header.descriptors
                            if d.family == family)
            ctrl = bytearray(desc.control)
            struct.pack_into("<dd", ctrl, 4, desc.angles[0] if aoi is None else aoi, azi)
            desc = replace(desc, control=bytes(ctrl), label=label)
        config = bytearray(desc.config)
        struct.pack_into("<I", config, 0, int(i == 0))
        descriptors.append(replace(desc, config=bytes(config)))
    return replace(base, descriptors=tuple(descriptors), count=n, split=3 if split else 1)


def statistics(tail, names, rows, means, editing):
    # Non-mean entries are calibration settings. Keep them by parameter name.
    # Only new columns inherit the bundled settings.
    if editing and names == tail.names and rows == tail.rows:
        return tail.stats
    _, groups = read_stats(Reader(tail.stats), len(tail.names))
    if editing:
        from .archive_builder import load_template
        default = template_layout(load_template()).tail
        _, defaults = read_stats(Reader(default.stats), 1)
    else:
        defaults = groups
    out = bytearray()
    pos = 0
    for i, group in enumerate(groups):
        if i == 1:
            continue
        for j, (key, offset, values) in enumerate(group):
            out += tail.stats[pos:offset - 8] + _u64(len(names))
            if key.endswith("Mean"):
                updated = means
            else:
                fallback = defaults[i][j][2][0]
                updated = [values[tail.names.index(name)] if editing and name in tail.names else fallback
                           for name in names]
            out += struct.pack(f"<{len(names)}d", *updated)
            pos = offset + len(values) * 8
    return bytes(out) + tail.stats[pos:]


def make_tail(tail, entries, names, rows, split, editing):
    n, width = len(rows), len(names)
    out = bytearray(tail.prefix + _u64(width))
    for name in names:
        out += _qstring(name)
    indices = bytearray(_u64(width))
    out += _u64(width)
    means = []
    for j in range(width):
        idx = [i for i, row in enumerate(rows) if row[j] is not None]
        values = [rows[i][j] for i in idx]
        means.append(_variance_mean(values))
        out += _u64(len(idx)) + np.asarray(values, dtype="<f8").tobytes()
        indices += _u64(len(idx)) + np.asarray(idx, dtype="<i4").tobytes()
    out += indices + tail.index_gap + _u64(n)
    for entry in entries:
        out += _qstring(entry.ref_type)
    out += statistics(tail, names, rows, means, editing)
    out += _u64(n)
    for row in rows:
        out += _u64(width) + b"".join(map(_value_bytes, row))
    out += tail.echo_gap + _u64(n) + bytes(e.test_flag for e in entries)
    out += tail.suffix[:-8]
    out += (_u64(n) + bytes(e.split_extra for e in entries)) if split else _u64(0)
    out += tail.suffix[-8:]
    return out, tuple(means)


def emit(stream, entries, template, names, split):
    require(entries, "No spectra to write")
    editing = isinstance(template, Layout)
    source = template_layout(template)
    has_test = any(e.test_flag == 0 for e in entries)
    if split is None:
        split = has_test or (editing and source.header.split == 3)
    require(split or not has_test, "Test samples require a split archive")
    first = channels_of(entries[0])
    signature = tuple(map(channel_identity, first))
    header = make_header(source, first, len(entries), split, editing)
    stream.write(header_bytes(header))
    rows = []
    for i, entry in enumerate(entries):
        entry.validate()
        require(entry.test_flag in (0, 1), "Invalid TestFlag")
        require(all(-(2**31) <= v < 2**31 for v in (entry.field_x, entry.field_y)), "Invalid field index")
        rows.append(entry.parameter_values(len(names)))
        channels = channels_of(entry)
        require(tuple(map(channel_identity, channels)) == signature,
                f"Sample {i + 1} has a different channel count, order, instrument or angle")
        for value in (entry.sme_path, entry.wafer, entry.pad, entry.die):
            stream.write(_qstring(value))
        # No measured position is preferable to copying a donor wafer's position.
        stream.write(entry.sample_metadata or bytes(56))
        stream.write(_u64(len(channels)))
        if not i:
            stream.write(source.first_marker)
        for j, (channel, desc) in enumerate(zip(channels, header.descriptors)):
            stream.write(desc.control)
            for arr in (channel.wavelength, channel.matrix):
                values = np.ascontiguousarray(arr, dtype="<f8")
                stream.write(_u64(values.size))
                stream.write(memoryview(values).cast("B"))
            stream.write(channel.padding[0] + struct.pack("<I", j + 1) +
                         _qstring(desc.family) + _qstring(desc.label) + channel.padding[1])
        stream.write(_qstring(entry.lot) + _qstring(entry.tool_sn))
        stream.write(struct.pack("<ii", entry.field_y, entry.field_x) + _qstring(entry.timestamp))
        if i + 1 < len(entries):
            stream.write(entry.separator or struct.pack("<Qi", 0, -1))
    tail, means = make_tail(source.tail, entries, names, tuple(rows), split, editing)
    stream.write(tail)
    return header, means


def verify(document, entries, names, header):
    require(document.columns == names and document.sample_count == len(entries), "REF schema mismatch")
    require(header_bytes(document.layout.header) == header_bytes(header), "Header mismatch")
    for i, (sample, entry) in enumerate(zip(document.samples, entries)):
        actual = (sample.path, sample.wafer, sample.pad, sample.die, sample.lot, sample.tool_sn,
                  sample.field_x, sample.field_y, sample.chained_timestamp, sample.ref_type,
                  sample.test_flag, sample.parameters, sample.sample_metadata)
        expected = (entry.sme_path, entry.wafer, entry.pad, entry.die, entry.lot, entry.tool_sn,
                    entry.field_x, entry.field_y, entry.timestamp, entry.ref_type,
                    entry.test_flag, entry.parameter_values(len(names)), entry.sample_metadata or bytes(56))
        require(actual == expected, f"Sample {i + 1} identity, REF or split mismatch")
        for j, channel in enumerate(channels_of(entry)):
            record = document.records[sample.index + j]
            family, label, aoi, azi = channel_identity(channel)
            require(record.instrument == family and record.label == label and record.azi == azi
                    and (aoi is None or record.aoi == aoi)
                    and record.channel_padding == channel.padding
                    and np.array_equal(record.wavelength, channel.wavelength)
                    and np.array_equal(record.matrix, channel.matrix),
                    f"Sample {i + 1} channel {j + 1} mismatch")
