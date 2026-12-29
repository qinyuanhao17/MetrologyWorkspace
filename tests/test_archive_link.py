"""Offline checks for the Reference Summary -> Archive Builder bridge."""

import tempfile
import unittest
from pathlib import Path

from metrology_app.archive_link import (
    MATCH_ORDER_LABELS,
    load_reference_files,
    match_spectra,
    reference_parameter_value,
)


def spectrum(wafer, pad, die, timestamp="20000101000002394"):
    return {
        "wafer": wafer, "lot": "L1", "tool_sn": "T1", "pad": pad, "die": die,
        "field_x": 0, "field_y": 0, "timestamp": timestamp,
    }


def write_csv(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


class LoadReferenceTests(unittest.TestCase):
    def test_vendor_columns_become_identity_and_parameters(self):
        with tempfile.TemporaryDirectory() as folder:
            source = write_csv(
                Path(folder) / "pmish.csv",
                "WaferID,LotID,PadName,DieSeq,RefDieCol,RefDieRow,Recipe,"
                "Metrology unit,AzimuthAngle,DEP03,LBH,Note\n"
                "W1,L1,P1,2,3,4,R,UVSE,45,10.5,0,ok\n"
                "W2,L1,P2,3,5,6,R,UVSE,45,20.5,1,ok\n",
            )
            table = load_reference_files([source])
            self.assertEqual(table.parameter_columns, ("DEP03",))
            self.assertEqual(table.rows[0]["wafer"], "W1")
            self.assertEqual(table.rows[0]["pad"], "P1")
            self.assertEqual(table.rows[0]["die"], "2")
            self.assertEqual(table.rows[0]["field_x"], "3")
            self.assertAlmostEqual(reference_parameter_value(table.rows[0], "DEP03"), 10.5)

    def test_two_channel_files_get_distinct_parameter_prefixes(self):
        with tempfile.TemporaryDirectory() as folder:
            first = write_csv(
                Path(folder) / "a.csv",
                "WaferID,PadName,Recipe,DEP03\nW1,P1,R1,10\n",
            )
            second = write_csv(
                Path(folder) / "b.csv",
                "WaferID,PadName,Recipe,DEP02\nW1,P1,R2,20\n",
            )
            table = load_reference_files([first, second])
            self.assertEqual(
                table.parameter_columns, ("R1|DEP03", "R2|DEP02")
            )
            self.assertEqual(len(table.rows), 2)


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.table = load_reference_files([write_csv(
            Path(self.folder.name) / "ref.csv",
            "WaferID,LotID,PadName,DieSeq,DEP03\n"
            "W1,L1,P1,1,10\n"
            "W1,L1,P2,2,20\n",
        )])

    def test_auto_falls_back_to_identity_when_no_timestamp_exists(self):
        spectra = [spectrum("W1", "P1", "1"), spectrum("W1", "P2", "2")]
        report = match_spectra(spectra, self.table, MATCH_ORDER_LABELS[0])
        self.assertEqual(report.matched, 2)
        self.assertEqual(report.counts, {"Wafer+Lot+PAD+Die": 2})
        self.assertEqual(reference_parameter_value(report.hits[0]["row"], "DEP03"), 10.0)

    def test_time_only_mode_reports_unmatched_instead_of_guessing(self):
        spectra = [spectrum("W1", "P1", "1")]
        report = match_spectra(spectra, self.table, "Time only")
        self.assertEqual(report.matched, 0)
        self.assertIn("no reference row", report.reasons[0])

    def test_wafer_pad_key_ignores_padded_die_text(self):
        spectra = [spectrum("w1", "p1", "")]
        report = match_spectra(spectra, self.table, "Wafer + PAD")
        self.assertEqual(report.counts, {"Wafer+PAD": 1})

    def test_same_key_in_two_tables_merges_the_cells(self):
        with tempfile.TemporaryDirectory() as folder:
            first = write_csv(
                Path(folder) / "a.csv", "WaferID,PadName,DEP03\nW1,P1,10\n")
            second = write_csv(
                Path(folder) / "b.csv", "WaferID,PadName,DEP02\nW1,P1,20\n")
            table = load_reference_files([first, second])
            report = match_spectra([spectrum("W1", "P1", "")], table, "Wafer + PAD")
            self.assertEqual(report.merged, 1)
            row = report.hits[0]["row"]
            self.assertEqual(reference_parameter_value(row, table.parameter_columns[0]), 10.0)
            self.assertEqual(reference_parameter_value(row, table.parameter_columns[1]), 20.0)


if __name__ == "__main__":
    unittest.main()
