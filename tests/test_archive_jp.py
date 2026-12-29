"""Synthetic JP5.2 layout checks. No field data from customer archives."""
from dataclasses import replace
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from metrology_app.archive_builder import (
    ArchiveError, DEFAULT_JP_VERSION, JP_VERSIONS, build_archive_bytes,
    load_template, parse_archive_bytes, read_archive, write_archive,
)
from metrology_app.archive_multi import build_multi_archive_bytes, load_multi_template
from tests.test_archive_codec import sample


def pack(fmt, *values):
    return struct.pack("<" + fmt, *values)


def one_column(version="JP5.2", *, split=True):
    entries = [replace(sample(i, [45]), parameters=(float(i),)) for i in (2, 4, 9)]
    return build_archive_bytes(entries, load_template(), parameter_name="P",
                               split=split, jp_version=version)[0]


def legacy_append():
    """Simulate a compact instrument grid and an optional GPR model object."""
    data = bytearray(one_column())
    # JP5.2: 20-byte prefix, 28-byte control, 4-byte marker, instrument
    # descriptor, UVSE family / index / label, then settings with no padding.
    settings = 2437
    data[settings + 189:settings + 193] = pack("I", 2)
    gpr = (pack("IQ", 0x80000001, 17) + b"PMISH::GPR_Params"
           + pack("II", 0x80000001, 2) + bytes(48)
           + pack("QQ3d", 1, 3, 2.25, 1.75, 0.875)
           + pack("QQ2d", 1, 2, 0.0625, 0.125)
           + pack("QdQd", 1, 0.75, 1, -0.25))
    data[settings + 203:settings + 223] = gpr
    data[121:121 + 8 + 281 * 8] = pack("Q", 73) + np.linspace(360, 720, 73, dtype="<f8").tobytes()
    # The file header rounds AOI, every sample retains its actual precision.
    ctrl = bytes(data[20:48])
    data = data.replace(ctrl, ctrl[:4] + pack("d", 61.234543) + ctrl[12:])
    data[24:32] = pack("d", 61.2345)
    return replace_means(data, 5., 3.)


def replace_means(data, old, new):
    field = b"Mean" + pack("Qd", 1, old)
    assert data.count(field) == 4
    return bytes(data.replace(field, b"Mean" + pack("Qd", 1, new)))


class ArchiveJPCodecTests(unittest.TestCase):
    def test_wire_layout_and_default(self):
        self.assertEqual(DEFAULT_JP_VERSION, "JP6.1")
        self.assertIn("JP5.2", JP_VERSIONS)
        current = one_column(None, split=False)
        self.assertEqual(struct.unpack_from("<IIQI", current), (6, 7, 1, 4))
        self.assertEqual(parse_archive_bytes(current).jp_version, "JP6.1")
        legacy = one_column(split=False)
        self.assertEqual(struct.unpack_from("<IIQI", legacy), (6, 5, 1, 3))
        self.assertEqual(struct.unpack_from("<II", legacy, 2437), (1, 30))
        self.assertEqual(struct.unpack_from("<Q", legacy, 2693 - 33), (1,))
        self.assertEqual(struct.unpack_from("<Q", legacy, 2693 - 16), (3,))
        self.assertEqual(legacy.index(b"C:/"), 2693 + 8)
        control = legacy[20:48]
        self.assertIn(pack("QI", 1, 2) + control + pack("Q", 64), legacy)
        self.assertIn(b"UVSE_0_45.00" + pack("Q", 2) + b"L2", legacy)
        self.assertEqual(len(current) - len(legacy), 40 + 3 * 8)
        with self.assertRaisesRegex(ArchiveError, "Unsupported JP"):
            one_column("JP0.0")

    def test_compact_grid_gpr_rounded_aoi_and_preserved_statistics(self):
        data = legacy_append()
        doc = parse_archive_bytes(data)
        self.assertEqual(data.index(b"C:/"), 1198 + 8)
        self.assertEqual((doc.jp_version, doc.train_count, doc.parameter_mean), ("JP5.2", 3, 5.))
        self.assertTrue(all(r.aoi == 61.234543 for r in doc.records))
        entries = doc.entries()
        self.assertEqual(build_archive_bytes(entries, doc.layout, parameter_name="P")[0], data)
        unsplit = build_archive_bytes(entries, doc.layout, parameter_name="P", split=False)[0]
        self.assertEqual(parse_archive_bytes(unsplit).split_state, 1)
        entries[-1].parameters = (15.,)
        entries[-1].test_flag = 0
        edited = build_archive_bytes(entries, doc.layout, parameter_name="P")[0]
        self.assertEqual(edited[:doc.layout.ref_offset], data[:doc.layout.ref_offset])
        self.assertEqual(edited.count(b"Mean" + pack("Qd", 1, 7.)), 4)
        self.assertEqual(parse_archive_bytes(edited).test_count, 1)

    def test_corrupt_metadata_controls_echo_and_stats_are_not_accepted(self):
        data = legacy_append()
        for pos in (16, 121, data.index(b"PMISH::"), data.index(b"C:/") - 8 - 33,
                    data.rindex(pack("d", 61.234543)), data.rindex(pack("d", 9.))):
            with self.subTest(offset=pos), self.assertRaises(ArchiveError):
                parse_archive_bytes(data[:pos] + bytes([data[pos] ^ 1]) + data[pos+1:])
        for bad in (replace_means(data, 3., 3.25),
                    data.replace(b"Mean" + pack("Qd", 1, 3.), b"Mean" + pack("Qd", 1, 5.), 1),
                    replace_means(one_column("JP6.1"), 5., 3.),
                    replace_means(one_column(split=False), 5., 3.)):
            with self.assertRaisesRegex(ArchiveError, "Inconsistent"):
                parse_archive_bytes(bad)
        with self.assertRaises(ArchiveError):
            parse_archive_bytes(data[:-1])

    def test_append_requires_matching_model_settings_but_allows_split_change(self):
        header = parse_archive_bytes(one_column()).layout.header
        unsplit = parse_archive_bytes(one_column(split=False)).layout.header
        self.assertTrue(header.compatible_for_append(unsplit))
        gpr = parse_archive_bytes(legacy_append()).layout.header
        other = replace(header, settings=gpr.settings)
        self.assertFalse(header.compatible_for_append(other))

    def test_failed_mapped_verification_releases_file_before_cleanup(self):
        def fail(document, *args):
            self.assertGreater(document.size_bytes, 32 * 1024 * 1024)
            raise ArchiveError("verification error")

        entry = replace(sample(1, [45]), channels=(), wavelength=np.arange(8192.),
                        matrix=np.ones((16, 8192)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "output.xar"
            path.write_bytes(b"old")
            with patch("metrology_app.archive_codec.verify", fail):
                with self.assertRaisesRegex(ArchiveError, "verification error"):
                    write_archive(path, [entry] * 31, load_template(),
                                  parameter_names=("P1", "P2"), jp_version="JP5.2")
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(path.read_bytes(), b"old")

    def test_multi_channel_sparse_flags_conversion_and_unknown_target(self):
        entries = [sample(i, [45, 90], ("UVSE", "IRSE")) for i in range(3)]
        names = ("P1", "P2")
        data, _ = build_multi_archive_bytes(entries, load_multi_template(),
                                             parameter_names=names, jp_version="JP5.2")
        source = parse_archive_bytes(data)
        self.assertEqual((source.channel_count, source.test_count), (2, 1))
        self.assertEqual([r.parameters for r in source.samples], [e.parameters for e in entries])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "converted.xar"
            summary = source.save_as(path, jp_version="JP6.1")
            self.assertEqual(summary.jp_version, "JP6.1")
            current = read_archive(path)
            self.assertEqual(current.jp_version, "JP6.1")
            self.assertEqual(current.samples[1].parameters, (1., None))
            for a, b in zip(source.records, current.records, strict=True):
                np.testing.assert_array_equal(a.matrix, b.matrix)
                np.testing.assert_array_equal(a.wavelength, b.wavelength)
            output = path.with_name("back.xar")
            current.save_as(output, jp_version="JP5.2")
            self.assertEqual(output.read_bytes(), data)
            with self.assertRaises(ArchiveError):
                write_archive(output, entries, load_template(), parameter_names=names,
                              jp_version="invalid")
            self.assertEqual(output.read_bytes(), data)
