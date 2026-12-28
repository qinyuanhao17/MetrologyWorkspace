"""Regression tests for configurable Results/Spectra ↔ REF matching."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from metrology_app.archive_link import (  # noqa: E402
    align_rows_to_reference,
    duplicate_details,
    match_spectra,
    load_reference_files,
    match_spectra_structured,
)
from metrology_app.structured_match import (  # noqa: E402
    EXACT,
    FUZZY,
    FieldMapping,
    MatchOptions,
    MatchProfile,
    ValueAliasRule,
    load_match_profile,
    match_rows,
    normalise_value,
    save_match_profile,
)


class StructuredMatchTests(unittest.TestCase):
    def test_composite_fuzzy_alias_numeric_and_unmatched(self):
        left = [
            {"甲": "lot a", "乙": "01", "丙": "array", "value": 20},
            {"甲": "LOT A", "乙": "2", "丙": "array(1)", "value": 10},
            {"甲": "LOT A", "乙": "3", "丙": "array2", "value": 30},
            {"甲": "LOT A", "乙": "", "丙": "array", "value": 99},
        ]
        right = [
            {"A": "LOT A", "B": "1", "C": "array1", "P": 10},
            {"A": "lot a", "B": "02", "C": "array(1)", "P": 20},
            {"A": "Lot A", "B": "3", "C": "array2", "P": 30},
        ]
        profile = MatchProfile(
            name="Composite",
            mappings=(
                FieldMapping("甲", "A", FUZZY),
                FieldMapping("乙", "B", FUZZY),
                FieldMapping("丙", "C", FUZZY),
            ),
            aliases=(ValueAliasRule(2, ("array", "array(1)"),
                                    ("array1", "array(1)")),),
            options=MatchOptions(numeric_equivalence=True),
        )
        report = match_rows(left, right, profile)
        self.assertEqual(report.matched, 3)
        self.assertEqual(report.unmatched, 1)
        self.assertEqual(report.selected[0], (0,))
        self.assertEqual(report.selected[1], (1,))
        self.assertEqual(report.selected[2], (2,))
        self.assertIn("empty match key", report.reasons[3])

    def test_exact_does_not_apply_fuzzy_transformations(self):
        profile = MatchProfile(mappings=(FieldMapping("left", "right", EXACT),))
        report = match_rows([{"left": "Array_01"}], [{"right": "array 1"}], profile)
        self.assertEqual(report.matched, 0)
        self.assertIn("no REF row", report.reasons[0])

    def test_duplicate_error_and_legacy_first_reject_duplicates(self):
        left = [{"key": "W1"}]
        right = [{"key": "W1", "P": 1}, {"key": "W1", "P": 2}]
        error_profile = MatchProfile(
            mappings=(FieldMapping("key", "key"),), duplicate_policy="error"
        )
        report = match_rows(left, right, error_profile)
        self.assertEqual(report.ambiguous, 1)
        self.assertEqual(report.selected[0], ())
        first_profile = MatchProfile(
            mappings=(FieldMapping("key", "key"),), duplicate_policy="first"
        )
        self.assertEqual(match_rows(left, right, first_profile).selected[0], ())

    def test_excel_float_representation_does_not_change_exact_text_rules(self):
        options = MatchOptions()
        self.assertEqual(normalise_value(1.0, EXACT, options), "1")
        self.assertEqual(normalise_value("1.0", EXACT, options), "1.0")
        self.assertEqual(normalise_value("01", EXACT, options), "01")

    def test_json_round_trip(self):
        profile = MatchProfile(
            name="Example",
            mappings=(FieldMapping("甲", "A", FUZZY),),
            aliases=(ValueAliasRule(0, ("array",), ("array1", "array(1)")),),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profile.json"
            save_match_profile(profile, path)
            loaded = load_match_profile(path)
        self.assertEqual(loaded.name, "Example")
        self.assertEqual(loaded.mappings, profile.mappings)
        self.assertEqual(loaded.aliases[0].right_values, ("array1", "array(1)"))


class ApplicationAdapterTests(unittest.TestCase):
    def test_shared_duplicate_resolution(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "REF.csv"
            path.write_text(
                "Wafer ID,PAD Name,Die Seq,P1,P2\n"
                "W1,A,1,10,\nW1,A,2,,20\n"
                "W2,A,1,10,\nW2,A,1,11,20\n"
                "W3,A,1,10,\nW3,A,1,,20\n"
                "W4,A,1,10,20\nW4,A,1,10,20\n"
            )
            ref = load_reference_files([str(path)])
        spectra = [dict(wafer=w, pad="A") for w in ("W1", "W2", "W3", "W4")]
        left = [{"Wafer ID": s["wafer"], "PAD Name": "A"} for s in spectra]
        profile = MatchProfile(tuple(FieldMapping(k, k, EXACT) for k in left[0]))
        generic, aligned = align_rows_to_reference(left, ref, profile)
        self.assertEqual(generic.matched, 2)
        self.assertEqual(generic.selected[:2], [(), ()])
        self.assertIn("Die=", generic.reasons[0])
        self.assertIn("parameter", generic.reasons[1])
        self.assertEqual(aligned[:2], [None, None])
        for row in aligned[2:]:
            self.assertEqual((float(row["P1"]), float(row["P2"])), (10, 20))
        for report in (match_spectra(spectra, ref, "Wafer + PAD"),
                       match_spectra_structured(spectra, ref, profile)):
            self.assertEqual((report.matched, report.ambiguous, report.merged), (2, 2, 2))
            self.assertEqual([hit and hit["row"] for hit in report.hits], aligned)
            self.assertEqual(report.rejected_duplicates, {0: (0, 1), 1: (2, 3)})
            details = duplicate_details(ref, report.rejected_duplicates, ref.parameter_columns)
            self.assertIn("样本 2 → REF 3, 4", details)
            self.assertIn("P1  10 / 11", details)
            self.assertIn("17 位 Time", details)

    def test_common_numeric_identity_is_not_a_parameter(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "REF.csv"
            path.write_text("Lot Code,Wafer No,Die No,PADNAME,P1\nL1,W1,1,array,10\n",
                            encoding="utf-8-sig")
            reference = load_reference_files([str(path)])
        self.assertEqual(reference.parameter_columns, ("P1",))

    def test_archive_custom_headers_and_out_of_order_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "REF.csv"
            path.write_text(
                "批次,圆片,PADNAME,P1\n"
                "L1,W02,array(1),20\n"
                "L1,W01,array1,10\n",
                encoding="utf-8-sig",
            )
            reference = load_reference_files([str(path)])
        spectra = [
            {"lot": "L1", "wafer": "W01", "pad": "array", "die": "1",
             "field_x": 0, "field_y": 0},
            {"lot": "L1", "wafer": "W02", "pad": "array(1)", "die": "2",
             "field_x": 0, "field_y": 0},
        ]
        profile = MatchProfile(
            mappings=(
                FieldMapping("Lot ID", "批次", FUZZY),
                FieldMapping("Wafer ID", "圆片", FUZZY),
                FieldMapping("PAD Name", "PADNAME", FUZZY),
            ),
            aliases=(ValueAliasRule(2, ("array",), ("array1", "array(1)")),),
        )
        report = match_spectra_structured(spectra, reference, profile)
        self.assertEqual(report.counts.get("Custom"), 2)
        self.assertEqual(float(report.hits[0]["row"]["P1"]), 10.0)
        self.assertEqual(float(report.hits[1]["row"]["P1"]), 20.0)

    def test_results_page_uses_matched_rows_not_positions(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.results_zone_page import ResultsZonePage

        app = QApplication.instance() or QApplication([])
        frame = pd.DataFrame({
            "批次": ["L1", "L1", "L1", "L1"],
            "晶圆": ["W02", "W01", "W03", "W09"],
            "焊盘": ["ARRAY", "array(1)", "array2", "array"],
            "SINDEX": [0.9, 0.8, 0.7, 0.6],
            "模型P1": [200.0, 100.0, 300.0, 999.0],
        })
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "REF.csv"
            path.write_text(
                "Lot Code,Wafer No,PADNAME,P1\n"
                "L1,W01,array1,10\n"
                "L1,W02,array(1),20\n"
                "L1,W03,array2,30\n",
                encoding="utf-8-sig",
            )
            page = ResultsZonePage()
            try:
                self.assertTrue(page.load_reference([str(path)]))
                page.load_results(frame)
                profile = MatchProfile(
                    mappings=(
                        FieldMapping("批次", "Lot Code", FUZZY),
                        FieldMapping("晶圆", "Wafer No", FUZZY),
                        FieldMapping("焊盘", "PADNAME", FUZZY),
                    ),
                    aliases=(ValueAliasRule(2, ("array", "array(1)"),
                                            ("array1", "array(1)")),),
                )
                page._apply_reference_profile(profile)
                np.testing.assert_allclose(
                    page.arrays["P1"][0], [20.0, 10.0, 30.0, np.nan]
                )
                np.testing.assert_allclose(page.arrays["P1"][1], [200.0, 100.0, 300.0, 999.0])
                self.assertEqual(page._ref_match_report.matched, 3)
                self.assertEqual(page._ref_match_report.unmatched, 1)
                # Switching to a weak key must clear previous values, even
                # when the REF and Results tables have similar row orders.
                page._apply_reference_profile(MatchProfile((profile.mappings[0],)))
                self.assertEqual(page._ref_match_report.matched, 0)
                self.assertTrue(np.isnan(page.arrays["P1"][0]).all())
                self.assertIn("conflicting reference rows", page.match_button.toolTip())
                self.assertFalse(page.duplicate_button.isHidden())
                page._apply_reference_profile(profile)
                self.assertTrue(page.duplicate_button.isHidden())
            finally:
                page.close()


if __name__ == "__main__":
    unittest.main()
