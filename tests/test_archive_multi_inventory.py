"""Multi-channel parameter tails and imported Archive inventory tests."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QFileDialog  # noqa: E402

from metrology_app.archive_builder import (  # noqa: E402
    ArchiveChannel,
    ArchiveEntry,
    ArchiveError,
    build_archive_bytes,
    load_template,
    parse_archive_bytes,
    summarize_archive,
    write_archive,
)
from metrology_app.archive_multi import load_multi_template  # noqa: E402
from metrology_app.archive_window import ArchiveWindow  # noqa: E402

APP = QApplication.instance() or QApplication([])


def multi_entry(values):
    channels = []
    for instrument, points, start in (("UVSE", 64, 200.0), ("IRSE", 65, 1000.0)):
        wavelength = np.linspace(start, start + points - 1, points)
        matrix = np.zeros((16, points))
        matrix[0] = 1.0
        channels.append(ArchiveChannel(instrument, instrument + "_0_45.00", wavelength, matrix))
    return ArchiveEntry(
        sme_path="C:/Test/W01_L1_TOOL01_STI_Die1_C0_R0_20000101000000648.sme",
        wafer="W01", lot="L1", tool_sn="TOOL01", pad="STI", die="1",
        field_x=0, field_y=0, timestamp="20000101000000648",
        parameter=values[0], wavelength=channels[0].wavelength,
        matrix=channels[0].matrix, channels=tuple(channels), parameters=tuple(values),
    )


def build_multi(values, names):
    return build_archive_bytes(
        [multi_entry(values)], load_multi_template(), parameter_names=names,
    )[0]


class MultiChannelParameterTests(unittest.TestCase):
    def test_one_parameter_output_is_byte_compatible(self):
        entry = multi_entry([233.22])
        template = load_multi_template()
        # Synthetic tagged position block, independent of any source instrument.
        entry.sample_metadata = (32).to_bytes(8, "little") + b"0" * 32 + bytes(48)
        data = build_archive_bytes([entry], template, parameter_name="Parm")[0]
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            "eab39a4f7377c99e086e8033179ab82d481ce8fd16d25080cdd82e394861c3d9",
        )

    def test_multiple_parameters_accept_mixed_empty_values(self):
        values = (10.5, None, -2.25, None)
        names = ("DEP01", "DEP02", "TCD", "RES01")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "multi.xar"
            summary = write_archive(
                target, [multi_entry(values)], load_multi_template(),
                parameter_names=names,
            )
            self.assertEqual(summary.parameter_names, names)
            self.assertEqual(summary.parameter_means, (10.5, 0.0, -2.25, 0.0))
            document = parse_archive_bytes(target.read_bytes())
            self.assertEqual(document.samples[0].parameters, values)

    def test_all_parameter_values_can_be_empty(self):
        document = parse_archive_bytes(build_multi([None, None], ["P1", "P2"]))
        self.assertEqual(document.samples[0].parameters, (None, None))
        self.assertEqual(document.columns, ("P1", "P2"))

    def test_parameter_limit_is_checked(self):
        document = parse_archive_bytes(build_multi(
            [float(index) if index % 2 == 0 else None for index in range(64)],
            [f"P{index}" for index in range(64)],
        ))
        self.assertEqual(len(document.columns), 64)
        with self.assertRaises(ArchiveError):
            build_multi([1.0] * 65, [f"P{index}" for index in range(65)])


class ArchiveInventoryTests(unittest.TestCase):
    def test_dual_channel_inventory_separates_samples_and_spectra(self):
        document = parse_archive_bytes(build_multi([1.0, None], ["P1", "P2"]))
        inventory = summarize_archive(document)
        self.assertEqual(inventory.sample_count, 1)
        self.assertEqual(inventory.spectrum_count, 2)
        self.assertEqual(inventory.channel_histogram, ((2, 1),))
        self.assertEqual(inventory.tool_sns, ("TOOL01",))
        self.assertEqual(inventory.lots, ("L1",))
        self.assertEqual(inventory.wafers, ("W01",))
        self.assertEqual(inventory.empty_value_count, 1)

    def test_single_channel_inventory_counts_unique_identities(self):
        entries = []
        source = multi_entry([1.0, None])
        identities = (
            ("W01", "L1", "TOOL01"),
            ("W01", "L2", "TOOL02"),
            ("W02", "L2", "TOOL02"),
        )
        for index, (wafer, lot, tool) in enumerate(identities):
            source_values = (float(index + 1), None if index == 1 else 10.0)
            entries.append(ArchiveEntry(
                sme_path=f"C:/Test/{wafer}_{lot}_{tool}_STI_Die{index + 1}_C0_R0_2000010100000064{index}.sme",
                wafer=wafer, lot=lot, tool_sn=tool, pad="STI", die=str(index + 1),
                field_x=0, field_y=0, timestamp=f"2000010100000064{index}",
                parameter=source_values[0], parameters=source_values,
                wavelength=source.wavelength, matrix=source.matrix,
            ))
        data = build_archive_bytes(
            entries, load_template(), parameter_names=["P1", "P2"],
        )[0]
        inventory = summarize_archive(parse_archive_bytes(data))
        self.assertEqual(inventory.sample_count, 3)
        self.assertEqual(inventory.spectrum_count, 3)
        self.assertEqual(inventory.channel_histogram, ((1, 3),))
        self.assertEqual(inventory.tool_sns, ("TOOL01", "TOOL02"))
        self.assertEqual(inventory.lots, ("L1", "L2"))
        self.assertEqual(inventory.wafers, ("W01", "W02"))
        self.assertEqual(inventory.empty_value_count, 1)


class ArchiveInventoryWorkflowTests(unittest.TestCase):
    def test_import_archive_populates_tables_and_window_status(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "inspection.xar"
            target.write_bytes(build_multi([2.0, None], ["P1", "P2"]))
            window = ArchiveWindow()
            try:
                with patch.object(
                    QFileDialog, "getOpenFileName",
                    return_value=(str(target), "Archive files (*.xar)"),
                ):
                    self.assertTrue(window.import_archive())
                self.assertEqual(window.train_table.rowCount(), 1)
                self.assertEqual(window._archive_inventory.spectrum_count, 2)
                self.assertEqual(window._archive_inventory.tool_sns, ("TOOL01",))
                self.assertIn("1 samples, 2 spectral records", window.status.text())
            finally:
                window.close()
                window.deleteLater()
                APP.processEvents()


if __name__ == "__main__":
    unittest.main()
