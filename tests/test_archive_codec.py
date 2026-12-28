"""Public XAR contracts, with no vendor files or operator data in the repo."""
from dataclasses import replace
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from metrology_app.archive_builder import (
    ArchiveChannel, ArchiveEntry, ArchiveError, build_archive_bytes,
    load_template, parse_archive_bytes, read_archive, write_archive,
)
from metrology_app.archive_multi import load_multi_template


def sample(i, angles=(0, 45, 90, 180, 225, 270), family="UVSE"):
    channels = []
    for j, azi in enumerate(angles):
        instrument = family if isinstance(family, str) else family[j]
        waves = np.arange(64 + j) + (1000.0 if instrument == "IRSE" else 200.0)
        matrix = np.arange(16 * waves.size).reshape(16, -1) + i + j / 10
        channels.append(ArchiveChannel(instrument, f"{instrument}_0_{azi:.2f}", waves,
                                       matrix, 65.0, azi))
    return ArchiveEntry(
        f"C:/路径/六通道/{i}.sme", "晶圆", f"L{i}", f"T{i}", "PAD", str(i), i, -i,
        str(20000101000000648 + i), float(i), channels[0].wavelength, channels[0].matrix,
        ref_type="Accuracy" if i % 2 else "Precision", test_flag=int(i != 0),
        channels=tuple(channels), parameters=(float(i), None if i % 2 else -i),
    )


def encode(entries):
    return build_archive_bytes(entries, load_template(), parameter_names=("厚度", "P2"))[0]


class ArchiveCodecTests(unittest.TestCase):
    def test_six_angles_chinese_multiple_samples_split_and_sparse(self):
        entries = [sample(i) for i in range(3)]
        data = encode(entries)
        self.assertIn("六通道".encode("gbk"), data)
        doc = parse_archive_bytes(data)
        self.assertEqual((doc.sample_count, doc.channel_count, doc.train_count), (3, 6, 2))
        self.assertEqual(doc.columns, ("厚度", "P2"))
        for i, row in enumerate(entries):
            for j, channel in enumerate(row.channels):
                record = doc.records[i*6+j]
                self.assertEqual(record.parameters, row.parameters)
                self.assertEqual((record.tool_sn, record.lot, record.field_x, record.field_y,
                                  record.chained_timestamp, record.test_flag),
                                 (f"T{i}", f"L{i}", i, -i, row.timestamp, row.test_flag))
                self.assertEqual((record.label, record.azi), (channel.label, channel.azi))
                np.testing.assert_array_equal(record.wavelength, channel.wavelength)
                np.testing.assert_array_equal(record.matrix, channel.matrix)
        self.assertEqual(build_archive_bytes(doc.entries(), doc.layout,
                                             parameter_names=doc.columns)[0], data)

    def test_small_split_all_counts_and_independent_flag_location(self):
        for count in range(1, 11):
            entries = [sample(i, [90]) for i in range(count)]
            data = encode(entries)
            flags = bytes([0] + [1] * (count - 1))
            self.assertEqual(data[-192-count*2:-192-count], flags)
            doc = parse_archive_bytes(data)
            self.assertEqual(bytes(s.test_flag for s in doc.samples), flags)
            self.assertEqual(doc.records[0].label, "UVSE_0_90.00")

    def test_version_eight_dynamic_offsets_and_preservation(self):
        data = bytearray(encode([sample(i) for i in range(3)]))
        header_end = data.index("C:/路径".encode("gbk")) - 8
        data[4] = 8
        data[header_end-16:header_end-16] = bytes(4)
        data[header_end-51:header_end-51] = bytes(8)
        doc = parse_archive_bytes(bytes(data))
        self.assertEqual(doc.split_state, 3)
        self.assertEqual(doc.train_count, 2)
        entries = doc.entries()
        entries[0].parameters = (None, 0.25, 1.5)
        for e in entries[1:]:
            e.parameters += (None,)
        new = build_archive_bytes(entries, doc.layout, parameter_names=(*doc.columns, "P3"))[0]
        self.assertEqual(new[:doc.layout.ref_offset], data[:doc.layout.ref_offset])
        self.assertEqual(parse_archive_bytes(new).samples[0].parameters, (None, 0.25, 1.5))

    def test_ir_only_and_multiple_dual_samples(self):
        self.assertEqual(load_multi_template().channel_labels, ("UVSE_0_45.00", "IRSE_0_45.00"))
        for families in [("IRSE",), ("UVSE", "IRSE")]:
            doc = parse_archive_bytes(encode([sample(i, [45]*len(families), families) for i in range(4)]))
            self.assertEqual(doc.records[-1].instrument, "IRSE")
            self.assertEqual(doc.sample_count, 4)
            self.assertEqual(doc.samples[0].sample_metadata, bytes(56))

    def test_corrupt_length_echo_flags_and_channel_label_are_rejected(self):
        data = encode([sample(0), sample(1)])
        for offset in (8, data.rindex(b"UVSE_0_270.00"), len(data)-196, len(data)-196-8-28-1):
            bad = bytearray(data)
            bad[offset] = 255
            with self.assertRaises(ArchiveError):
                parse_archive_bytes(bytes(bad))
        for bad in (data[:-1], data + bytes(1), data[:120]):
            with self.assertRaises(ArchiveError):
                parse_archive_bytes(bad)

    def test_error_never_replaces_existing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "out.xar"
            path.write_bytes(b"existing")
            with self.assertRaises(ArchiveError):
                write_archive(path, [sample(0), sample(1, [0])], load_template(), parameter_names=("a","b"))
            with patch("metrology_app.archive_codec.verify", side_effect=ArchiveError("invalid")):
                with self.assertRaises(ArchiveError):
                    write_archive(path, [sample(0)], load_template(), parameter_names=("a","b"))
            self.assertEqual(path.read_bytes(), b"existing")
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_selected_channels_and_samples_renumber_cleanly(self):
        doc = parse_archive_bytes(encode([sample(0), sample(1), sample(2)]))
        rows = [replace(e, channels=e.channels[1:3]) for e in doc.entries()[1:]]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "subset.xar"
            doc.save_as(path, entries=rows)
            part = read_archive(path)
            self.assertEqual([r.azi for r in part.records], [45, 90, 45, 90])
            self.assertEqual([s.die for s in part.samples], ["1", "2"])
            self.assertEqual(part.split_state, 3)
