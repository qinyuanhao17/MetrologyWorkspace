"""Tests for the Results tab logic and its two-pane page."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QTableWidgetItem  # noqa: E402

from metrology_app.archive_link import load_reference_files  # noqa: E402
from metrology_app.results_bias import (  # noqa: E402
    ALL_FRACTION,
    INNER_FRACTION,
    SIGMA_FRACTION,
    Bounds,
    all_bounds,
    analyse_parameter,
    build_hierarchy,
    identity_records,
    inner_bounds,
    plan_columns,
    read_results_table,
    six_limits,
    zone_of,
    zone_points,
)
from metrology_app.results_zone_page import (  # noqa: E402
    EXPORT_DPI,
    EXPORT_SCALE,
    SPEC_DEFAULT,
    ResultsZonePage,
)

APP = QApplication.instance() or QApplication([])

REF_TEXT = "\n".join(
    ["Lot ID,Wafer ID,Die Seq,P1,P2"]
    + [f"L1,W1,{index + 1},{index + 1},{(index + 1) * 2}" for index in range(20)]
) + "\n"


def results_frame(size: int = 20) -> pd.DataFrame:
    values = np.arange(1, size + 1, dtype=float)
    frame = pd.DataFrame({
        "LotID": ["L1"] * size,
        "WaferID": ["W1"] * size,
        "Die Seq": [str(index + 1) for index in range(size)],
        "P1": values,
        "P2": values * 2,
        "SINDEX": np.linspace(0.80, 0.95, size),
        "CINDEX": np.linspace(0.70, 0.90, size),
        "P1_Model": values + 0.3,
        "P2_Model": values * 2 - 0.4,
    })
    return frame


class ColumnPlanTests(unittest.TestCase):
    def test_names_and_model_block(self):
        frame = results_frame(5)
        plan = plan_columns(frame, ("P1", "P2"))
        self.assertEqual(plan.ref_columns, ("P1", "P2"))
        self.assertEqual(plan.model_columns, ("P1_Model", "P2_Model"))
        self.assertEqual(plan.similarity_columns, ("SINDEX", "CINDEX"))
        self.assertEqual(plan.missing, ())
        self.assertEqual(plan.positional, ())
        self.assertTrue(all(plan.matched_by_name))

    def test_positional_fallback_and_identity_exclusion(self):
        frame = pd.DataFrame({
            "WaferID": ["W1"] * 3,
            "Die Seq": ["1", "2", "3"],
            "first": [1.0, 2.0, 3.0],
            "second": [4.0, 5.0, 6.0],
            "SINDEX": [0.9, 0.8, 0.7],
            "m1": [1.1, 2.1, 3.1],
            "m2": [4.1, 5.1, 6.1],
        })
        plan = plan_columns(frame, ("A", "B"))
        self.assertEqual(plan.ref_columns, ("first", "second"))
        self.assertEqual(plan.positional, ("A", "B"))
        self.assertEqual(plan.missing, ())

    def test_missing_parameter_and_extras(self):
        frame = pd.DataFrame({"WaferID": ["W"] * 2, "only": [1.0, 2.0],
                              "SINDEX": [0.9, 0.8], "m1": [1.1, 2.1],
                              "m2": [2.1, 3.1]})
        plan = plan_columns(frame, ("P1", "P2"))
        self.assertIn("P2", plan.missing)
        self.assertEqual(plan.ref_columns[0], "only")
        self.assertIn("WaferID", plan.extras)
        self.assertIn("SINDEX", plan.similarity_columns)


class ResultsFileImportTests(unittest.TestCase):
    def test_duplicate_headers_are_paired_even_with_other_trailing_outputs(self):
        raw = pd.DataFrame([[10, 20, 21, 13, .9, .4, 999]],
                           columns=["A", "B", "B", "A", "SINDX", "CIDENX", "Extra"])
        with tempfile.TemporaryDirectory() as folder:
            for suffix in (".csv", ".xlsx"):
                path = Path(folder) / ("results" + suffix)
                if suffix == ".csv":
                    raw.to_csv(path, index=False)
                else:
                    raw.to_excel(path, index=False)
                page = ResultsZonePage()
                try:
                    page.load_results(read_results_table(path))
                    self.assertEqual(page.parameters, ("A", "B"))
                    self.assertEqual(page.plan.model_columns, ("A.1", "B.1"))
                    self.assertEqual(page.analyses["A"].bias[0], 3)
                    self.assertEqual(page.analyses["B"].bias[0], 1)
                    self.assertEqual(page.sindex_combo.currentText(), "SINDX")
                    page.sindex_combo.setCurrentText("CIDENX")
                    self.assertEqual(page.analyses["A"].sindex[0], .4)
                    self.assertFalse(page.match_button.isEnabled())
                    ref = Path(folder) / "ref.csv"
                    ref.write_text(REF_TEXT)
                    self.assertTrue(page.load_reference([ref]))
                    self.assertIsNone(page.frame)
                    self.assertFalse(page.analyses)
                    self.assertFalse(page.match_button.isEnabled())
                    page.load_results(results_frame())
                    self.assertTrue(page.match_button.isEnabled())
                    self.assertEqual(page._ref_match_report.matched, 20)
                finally:
                    page.close()

    def test_external_results_first_do_not_use_model_as_ref(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "results.csv"
            path.write_text("Wafer ID,Die Seq,P,P.1,CIDENX,Extra\n001,2,12,888,.9,99\n001,1,21,888,.8,99\n")
            ref = Path(folder) / "ref.csv"
            ref.write_text("Wafer ID,Die Seq,P\n001,1,20\n001,2,10\n")
            page = ResultsZonePage()
            try:
                page.load_results(read_results_table(path))
                self.assertEqual(page.parameters, ())
                self.assertEqual(page.frame.iloc[0, 0], "001")
                self.assertTrue(page.load_reference([ref]))
                np.testing.assert_allclose(page.analyses["P"].bias, [2, 1])
                page.load_results(pd.DataFrame({"P": [1, 2], "SINDEX": [.8, .9]}))
                self.assertTrue(np.isnan(page.analyses["P"].bias).all())
            finally:
                page.close()

    def test_quality_headers_and_mixed_results_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mixed.csv"
            path.write_text("Wafer ID,Die Seq,GOF,GOF,DP,DP,EW,SINDEX\nW,1,1,.9,10,11,8,.9\n")
            frame = read_results_table(path)
            self.assertEqual(frame.attrs["embedded_pairs"], {"DP": "DP.1"})
            ref = Path(folder) / "REF.csv"
            ref.write_text("Wafer ID,Die Seq,DP,EW\nW,1,10,7\n")
            page = ResultsZonePage()
            try:
                page.load_reference([ref])
                page.load_results(frame)
                self.assertEqual(page.parameters, ("DP", "EW"))
                self.assertEqual(page.plan.model_columns, ("", "EW"))
                self.assertEqual(page.analyses["EW"].bias[0], 1)
                page.source_mode.setCurrentIndex(1)
                self.assertEqual(page.parameters, ("DP",))
                self.assertEqual(page.analyses["DP"].bias[0], 1)
                page.source_mode.setCurrentIndex(2)
                self.assertEqual(page.parameters, ("DP", "EW"))
                self.assertTrue(np.isnan(page.analyses["DP"].bias[0]))
            finally:
                page.close()

    def test_results_first_can_use_external_ref_without_losing_similarity(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mixed.csv"
            path.write_text("Wafer ID,Die Seq,DP,DP,EW,SINDEX,NGOF\nW,1,10,11,8,.9,.7\n")
            ref = Path(folder) / "REF.csv"
            ref.write_text("Wafer ID,Die Seq,DP,EW\nW,1,10,7\n")
            page = ResultsZonePage()
            try:
                page.load_results(read_results_table(path))
                page.sindex_combo.setCurrentText("NGOF")
                page.load_reference([ref])
                self.assertEqual(page.parameters, ("DP", "EW"))
                self.assertEqual(page.sindex_combo.currentText(), "NGOF")
                self.assertEqual(page.analyses["EW"].bias[0], 1)
                page.source_mode.setCurrentIndex(1)
                page.load_results(read_results_table(path))
                page.source_mode.setCurrentIndex(2)
                self.assertIsNone(page.reference)
            finally:
                page.close()

    def test_three_occurrences_are_ambiguous(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "results.csv"
            path.write_text("P,P,P,SINDEX\n1,2,3,.9\n")
            with self.assertRaisesRegex(ValueError, "More than two"):
                read_results_table(path)


    def test_csv_and_xlsx_can_supply_both_ref_and_results(self):
        for suffix in (".csv", ".xlsx"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / f"combined{suffix}"
                original = results_frame(8)
                if suffix == ".csv":
                    original.to_csv(source, index=False, encoding="utf-8-sig")
                else:
                    original.to_excel(source, index=False)

                reference = load_reference_files([source])
                self.assertEqual(reference.parameter_columns, ("P1", "P2"))
                self.assertEqual(reference.source_columns, tuple(original.columns))
                frame = read_results_table(source)
                self.assertEqual(list(frame.columns), list(original.columns))
                self.assertEqual(len(frame), len(original))

                page = ResultsZonePage()
                try:
                    self.assertTrue(page.load_reference([source]))
                    page.load_results(frame, source.name)
                    self.assertEqual(page.parameters, ("P1", "P2"))
                    self.assertEqual(page.plan.model_columns, ("P1_Model", "P2_Model"))
                    self.assertEqual(page.sindex_combo.currentText(), "SINDEX")
                    np.testing.assert_allclose(page.arrays["P1"][0], original["P1"])
                    np.testing.assert_allclose(page.arrays["P1"][1], original["P1_Model"])
                    np.testing.assert_allclose(page.arrays["P1"][2], original["SINDEX"])
                finally:
                    page.close()


class BoundsTests(unittest.TestCase):
    def test_inner_quantiles_and_sigma(self):
        bounds = inner_bounds(np.arange(1, 101))
        self.assertAlmostEqual(bounds.lower, 15.85, places=6)
        self.assertAlmostEqual(bounds.upper, 85.15, places=6)
        self.assertEqual(bounds.middle_count, 70)
        expected = float(np.std(np.arange(2, 100), ddof=1))
        self.assertAlmostEqual(bounds.sigma, expected, places=9)
        self.assertEqual(bounds.sigma_count, 98)
        self.assertEqual(bounds.removed_count, 2)

    def test_all_drops_half_percent_each_end(self):
        bounds = all_bounds(np.arange(1, 101))
        self.assertAlmostEqual(bounds.lower, 1.495, places=6)
        self.assertAlmostEqual(bounds.upper, 99.505, places=6)
        self.assertEqual(bounds.middle_count, 98)
        expected = float(np.std(np.arange(2, 100), ddof=1))
        self.assertAlmostEqual(bounds.sigma, expected, places=9)
        self.assertEqual(ALL_FRACTION, 0.005)
        self.assertEqual(INNER_FRACTION, 0.15)
        self.assertEqual(SIGMA_FRACTION, 0.005)

    def test_six_limits_order(self):
        limits = six_limits(Bounds(10.0, 20.0, 1.0, 0))
        self.assertEqual(limits, (8.0, 9.0, 10.0, 20.0, 21.0, 22.0))


class ZoneTests(unittest.TestCase):
    def setUp(self):
        self.bounds = Bounds(10.0, 20.0, 1.0, 0)

    def test_zone_of_three_zones_only(self):
        self.assertEqual(zone_of(10.0, self.bounds), 0)
        self.assertEqual(zone_of(20.0, self.bounds), 0)
        self.assertEqual(zone_of(9.5, self.bounds), 1)
        self.assertEqual(zone_of(20.5, self.bounds), 1)
        self.assertEqual(zone_of(8.5, self.bounds), 2)
        self.assertEqual(zone_of(21.5, self.bounds), 2)
        self.assertEqual(zone_of(7.9, self.bounds), -1)
        self.assertEqual(zone_of(22.1, self.bounds), -1)
        self.assertEqual(zone_of(float("nan"), self.bounds), -1)

    def test_zone_points_vector(self):
        zones = zone_points([8.5, 9.5, 10.0, 20.0, 20.5, 21.5, 22.5], self.bounds)
        self.assertEqual(zones.tolist(), [2, 1, 0, 0, 1, 2, -1])

    def test_zero_sigma_only_middle(self):
        bounds = Bounds(10.0, 10.0, 0.0, 0)
        self.assertEqual(zone_of(10.0, bounds), 0)
        self.assertEqual(zone_of(10.1, bounds), -1)


class AnalysisTests(unittest.TestCase):
    def test_bias_direction_and_zone_threshold(self):
        ref = np.array([10.0, 12.0, 18.0, 9.5, 8.5, 30.0])
        model = ref + np.array([1.0, -1.0, 1.0, 2.0, 2.0, 2.0])
        sindex = np.array([0.90, 0.91, 0.92, 0.95, 0.96, 0.99])
        bounds = Bounds(10.0, 20.0, 1.0, 0)
        with unittest.mock.patch("metrology_app.results_bias.inner_bounds",
                                 return_value=bounds), \
                unittest.mock.patch("metrology_app.results_bias.all_bounds",
                                    return_value=bounds):
            analysis = analyse_parameter("P1", ref, model, sindex, 0.5)
        self.assertTrue(np.allclose(analysis.bias[:3], [1.0, -1.0, 1.0]))
        inner = analysis.inner
        self.assertEqual(inner.zones[5], -1)
        thresholds = [stat.threshold for stat in inner.stats]
        # zone0 keeps the largest SINDEX among the flagged middle samples.
        self.assertAlmostEqual(thresholds[0], 0.92)
        self.assertAlmostEqual(thresholds[1], 0.95)
        self.assertAlmostEqual(thresholds[2], 0.96)
        self.assertEqual([stat.count for stat in inner.stats], [3, 1, 1])
        self.assertEqual(analysis.sample_count(), 5)

    def test_spec_change_adds_and_removes_limit(self):
        ref = np.array([10.0, 10.5, 11.0])
        model = ref + 0.4
        sindex = np.array([0.9, 0.91, 0.92])
        tight = analyse_parameter("P1", ref, model, sindex, 0.2)
        loose = analyse_parameter("P1", ref, model, sindex, 0.8)
        self.assertIsNotNone(tight.inner.stats[0].threshold)
        self.assertIsNone(loose.inner.stats[0].threshold)

    def test_fallback_retreats_highest_sindex_failure(self):
        ref = np.array([10.0, 11.0, 12.0, 13.0, 14.0])
        model = ref + 1.0
        sindex = np.array([0.92, 0.94, 0.95, 0.97, 0.99])
        bounds = Bounds(10.0, 20.0, 1.0, 0)
        with unittest.mock.patch("metrology_app.results_bias.inner_bounds",
                                 return_value=bounds), \
                unittest.mock.patch("metrology_app.results_bias.all_bounds",
                                    return_value=bounds):
            original = analyse_parameter("P1", ref, model, sindex, 0.5)
            retreated = analyse_parameter("P1", ref, model, sindex, 0.5, fallback=1)
        self.assertAlmostEqual(original.inner.stats[0].threshold, 0.99)
        self.assertAlmostEqual(retreated.inner.stats[0].threshold, 0.97)
        self.assertEqual(retreated.inner.stats[0].fallback, 1)
        self.assertEqual(retreated.inner.stats[0].flagged, 5)
        self.assertEqual(retreated.inner.stats[0].blocked, 3)
        self.assertEqual(retreated.inner.fallback_mask.tolist(),
                         [False, False, False, False, True])
        self.assertEqual(retreated.inner.zones.tolist(), original.inner.zones.tolist())

    def test_fallback_greater_than_failures_removes_limit(self):
        ref = np.array([10.0, 11.0, 12.0])
        model = ref + 1.0
        sindex = np.array([0.92, 0.97, 0.99])
        bounds = Bounds(10.0, 20.0, 1.0, 0)
        with unittest.mock.patch("metrology_app.results_bias.inner_bounds",
                                 return_value=bounds), \
                unittest.mock.patch("metrology_app.results_bias.all_bounds",
                                    return_value=bounds):
            analysis = analyse_parameter("P1", ref, model, sindex, 0.5, fallback=5)
        self.assertIsNone(analysis.inner.stats[0].threshold)
        self.assertEqual(analysis.inner.stats[0].fallback, 3)
        self.assertEqual(analysis.inner.stats[0].blocked, 0)
        self.assertEqual(int(analysis.inner.fallback_mask.sum()), 3)

    def test_inner_and_all_share_bias_but_different_ranges(self):
        values = np.arange(1, 101, dtype=float)
        analysis = analyse_parameter("P1", values, values + 0.01, values / 200, 0.5)
        self.assertAlmostEqual(analysis.inner.bounds.lower, 15.85, places=6)
        self.assertAlmostEqual(analysis.all.bounds.lower, 1.495, places=6)
        self.assertGreater(analysis.inner.stats[0].count, 0)
        self.assertGreater(analysis.all.stats[0].count, analysis.inner.stats[0].count)


class HierarchyTests(unittest.TestCase):
    def test_runs_and_die_ticks(self):
        records = [
            {"lot": "L1", "wafer": "W1", "die": "1"},
            {"lot": "L1", "wafer": "W1", "die": "2"},
            {"lot": "L2", "wafer": "W2", "die": "5"},
            {"lot": "L2", "wafer": "W2", "die": "6"},
        ]
        hierarchy = build_hierarchy(records, 4)
        self.assertEqual([(g.start, g.stop, g.label) for g in hierarchy.lot_groups],
                         [(0, 2, "L1"), (2, 4, "L2")])
        self.assertEqual([g.label for g in hierarchy.wafer_groups], ["W1", "W2"])
        self.assertEqual(hierarchy.die_ticks, ((0, "1"), (1, "2"), (2, "5"), (3, "6")))

    def test_identity_records_from_results_frame(self):
        records = identity_records(results_frame(2))
        self.assertEqual(records[0]["lot"], "L1")
        self.assertEqual(records[1]["wafer"], "W1")
        self.assertEqual(records[1]["die"], "2")


class PageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        ref_path = Path(self.temp.name) / "REF.csv"
        ref_path.write_text(REF_TEXT, encoding="utf-8")
        self.page = ResultsZonePage()
        self.page.resize(1300, 820)
        self.assertTrue(self.page.load_reference([str(ref_path)]))
        self.page.load_results(results_frame(20), "frame")

    def tearDown(self):
        self.page.close()
        self.temp.cleanup()

    def test_similarity_defaults_and_switches_to_any_results_header(self):
        frame = results_frame(20)
        frame.insert(7, "QualityScore", np.linspace(0.1, 0.9, 20))
        self.page.load_results(frame, "custom similarity")

        items = [self.page.sindex_combo.itemText(index)
                 for index in range(self.page.sindex_combo.count())]
        self.assertEqual(self.page.sindex_combo.currentText(), "SINDEX")
        for column in frame.columns:
            self.assertIn(column, items)

        self.page.sindex_combo.setCurrentText("QualityScore")
        APP.processEvents()
        self.assertEqual(self.page._select_sindex_column(), "QualityScore")
        np.testing.assert_allclose(self.page.arrays["P1"][2], frame["QualityScore"])
        np.testing.assert_allclose(self.page.analyses["P1"].sindex, frame["QualityScore"])

        # Model and REF columns are valid explicit choices too.
        self.page.sindex_combo.setCurrentText("P2_Model")
        APP.processEvents()
        np.testing.assert_allclose(self.page.arrays["P1"][2], frame["P2_Model"])

        # Rebuilding the choices must not reset a valid manual selection.
        self.page._fill_similarity_choices()
        self.assertEqual(self.page.sindex_combo.currentText(), "P2_Model")

    def test_cindex_is_the_fallback_default(self):
        frame = results_frame(20).drop(columns=["SINDEX"])
        self.page.load_results(frame)
        self.assertEqual(self.page.sindex_combo.currentText(), "CINDEX")
        np.testing.assert_allclose(self.page.arrays["P1"][2], frame["CINDEX"])

    def test_custom_similarity_requires_a_choice_when_no_index_header_exists(self):
        frame = results_frame(20).drop(columns=["SINDEX", "CINDEX"])
        self.page.load_results(frame)
        self.assertEqual(self.page.sindex_combo.currentText(), "—")
        self.assertTrue(self.page.sindex_combo.isEnabled())
        self.assertEqual(self.page.analyses, {})

        self.page.sindex_combo.setCurrentText("P1_Model")
        APP.processEvents()
        self.assertEqual(self.page._select_sindex_column(), "P1_Model")
        np.testing.assert_allclose(self.page.arrays["P1"][2], frame["P1_Model"])

    def test_columns_dialog_only_lists_checked_parameters_and_preserves_hidden_mappings(self):
        item = self.page.parameter_list.item(1)
        item.setCheckState(item.checkState().Unchecked)
        self.assertEqual(self.page.selected, ["P1"])

        dialog = unittest.mock.MagicMock()
        dialog.exec.return_value = 1  # QDialog.DialogCode.Accepted
        dialog.selection.return_value = ("P2_Model",)
        with unittest.mock.patch(
            "metrology_app.results_zone_page.ModelColumnDialog", return_value=dialog
        ) as dialog_type:
            self.page.choose_model_columns()

        positional = dialog_type.call_args.args
        self.assertEqual(positional[0], ("P1",))
        self.assertEqual(positional[1], ("P1",))
        self.assertEqual(positional[2], ("P1_Model",))
        self.assertEqual(self.page.plan.model_columns, ("P2_Model", "P2_Model"))

        # Re-checking P2 restores its row; its original mapping was not cleared.
        item.setCheckState(item.checkState().Checked)
        second = unittest.mock.MagicMock()
        second.exec.return_value = 0
        with unittest.mock.patch(
            "metrology_app.results_zone_page.ModelColumnDialog", return_value=second
        ) as dialog_type:
            self.page.choose_model_columns()
        self.assertEqual(dialog_type.call_args.args[0], ("P1", "P2"))
        self.assertEqual(dialog_type.call_args.args[2], ("P2_Model", "P2_Model"))

    def test_columns_dialog_does_not_open_when_every_parameter_is_unchecked(self):
        self.page._set_all_checked(False)
        with unittest.mock.patch(
            "metrology_app.results_zone_page.ModelColumnDialog"
        ) as dialog_type:
            self.page.choose_model_columns()
        dialog_type.assert_not_called()

    def test_table_has_two_rows_per_parameter(self):
        self.assertEqual(self.page.table.rowCount(), 4)
        self.assertEqual(self.page.table.item(0, 0).text(), "P1")
        self.assertEqual(self.page.table.item(0, 2).text(), "Inner")
        self.assertEqual(self.page.table.item(1, 2).text(), "All")
        self.assertEqual(self.page.table.rowSpan(0, 0), 2)
        limits_inner = [self.page.table.item(0, column).text() for column in range(3, 9)]
        limits_all = [self.page.table.item(1, column).text() for column in range(3, 9)]
        self.assertTrue(all(value.replace(".", "").replace("-", "").isdigit()
                            for value in limits_inner))
        self.assertNotEqual(limits_inner, limits_all)

    def test_cards_and_hierarchy(self):
        self.assertEqual(len(self.page.cards), 2)
        for entry in self.page.cards.values():
            self.assertEqual(len(entry["plots"]), 6)
            self.assertEqual(len(entry["axes"]), 6)
            self.assertEqual(len(entry["bias_plots"]), 3)
            self.assertEqual(len(entry["sim_plots"]), 3)
        self.assertEqual(self.page.hierarchy.lot_groups[0].label, "L1")
        self.assertEqual(self.page.hierarchy.wafer_groups[0].label, "W1")

    def test_uncheck_parameter_removes_rows_and_card(self):
        item = self.page.parameter_list.item(1)
        item.setCheckState(item.checkState().Unchecked)
        self.assertEqual(self.page.table.rowCount(), 2)
        self.assertEqual(len(self.page.cards), 1)
        self.assertNotIn("P2", self.page.cards)

    def test_spec_edit_updates_analysis(self):
        item = self.page.table.item(0, 1)
        item.setText("0.2000")
        APP.processEvents()
        self.assertAlmostEqual(self.page.specs["P1"], 0.2)
        self.assertAlmostEqual(self.page.analyses["P1"].spec, 0.2)
        self.assertEqual(self.page.table.item(0, 1).text(), "0.2000")

    def test_apply_all_sets_every_spec(self):
        self.page.spec_spin.setValue(0.75)
        self.page.apply_default_spec()
        self.assertEqual(self.page.specs, {"P1": 0.75, "P2": 0.75})
        self.assertAlmostEqual(self.page.analyses["P2"].spec, 0.75)
        self.assertEqual(self.page.table.item(2, 1).text(), "0.7500")

    def test_range_switch_redraws_without_rebuild(self):
        before = len(self.page.chart_host.findChildren(type(self.page.cards["P1"]["plots"][0])))
        self.page.range_combo.setCurrentText("All")
        APP.processEvents()
        after = len(self.page.chart_host.findChildren(type(self.page.cards["P1"]["plots"][0])))
        self.assertEqual(before, after)
        self.assertEqual(len(self.page.cards), 2)

    def test_spec_default_is_one(self):
        self.assertEqual(SPEC_DEFAULT, 1.0)

    def test_rules_are_configurable_and_redraw_six_charts(self):
        self.page.inner_spin.setValue(10.0)
        self.page.sigma_spin.setValue(1.0)
        self.page.apply_rules()
        self.assertAlmostEqual(self.page.rules.inner_fraction, 0.10)
        self.assertAlmostEqual(self.page.rules.sigma_fraction, 0.01)
        for entry in self.page.cards.values():
            self.assertEqual(len(entry["plots"]), 6)

    def test_point_exclusion_recalculates_one_parameter(self):
        before = self.page.analyses["P1"].sample_count()
        self.page.exclusions["P1"] = {0}
        self.page._recompute()
        self.assertLess(self.page.analyses["P1"].sample_count(), before)
        self.assertEqual(self.page.analyses["P2"].sample_count(), before)

    def test_fallback_button_state_and_red_diamonds(self):
        self.page.specs["P1"] = 0.1
        self.page._analyse_one("P1")
        self.page.set_fallback("P1", 1)
        active = self.page.analyses["P1"].range("inner")
        self.assertEqual(self.page.fallbacks["P1"], (1, 0, 0))
        self.assertEqual(sum(stat.fallback for stat in active.stats),
                         int(active.fallback_mask.sum()))
        self.assertGreater(active.fallback_mask.sum(), 0)
        self.assertIn("1 / 0 / 0", self.page.cards["P1"]["fallback_button"].text())
        markers = [
            item for plot in self.page.cards["P1"]["sim_plots"]
            for item in plot.getPlotItem().items
            if type(item).__name__ == "ScatterPlotItem"
        ]
        self.assertTrue(markers)
        self.page.set_fallback("P1", 0)
        self.assertNotIn("P1", self.page.fallbacks)

    def test_one_parameter_keeps_proportion_and_one_copy(self):
        page = self.page
        page.show()
        page.fit_width.setChecked(True)
        APP.processEvents()
        page.parameter_list.item(1).setCheckState(Qt.CheckState.Unchecked)
        page.resize(1300, 1100)
        APP.processEvents()
        card = page.cards["P1"]["widget"]
        self.assertLess(card.height(), card.width())
        self.assertLessEqual(abs(card.height() - .75 * card.width()), 45)
        from PyQt6.QtWidgets import QPushButton
        actions = [b.text() for b in page.findChildren(QPushButton) if b.isVisible()]
        self.assertEqual([s for s in actions if "Copy" in s or "PNG" in s], ["Copy"])

    def test_independent_fallback_updates_only_one_zone(self):
        page = self.page
        page.apply_default_spec()
        page.specs["P1"] = .1
        page._recompute()
        old = page.analyses["P1"].inner.stats
        page.set_fallback("P1", 2, zone=0)
        current = page.analyses["P1"].inner.stats
        self.assertEqual(current[0].fallback, 2)
        self.assertEqual(current[1:], old[1:])
        page.set_fallback("P1", 1, zone=1)
        self.assertEqual(page.fallbacks["P1"], (2, 1, 0))
        self.assertEqual(page.analyses["P1"].inner.stats[0], current[0])
        self.assertEqual(page.analyses["P1"].inner.stats[2], current[2])
        self.assertTrue(all(s.fallback == 0 for s in page.analyses["P2"].inner.stats))

    def test_threshold_line_and_label_follow_each_zone(self):
        import pyqtgraph as pg
        page = self.page
        page.specs["P1"] = .1
        page._recompute()
        plot = page.cards["P1"]["sim_plots"][0]
        threshold = page.analyses["P1"].inner.stats[0].threshold
        line, = [item for item in plot.items() if isinstance(item, pg.InfiniteLine)
                 and item.angle == 0]
        self.assertEqual(line.value(), threshold)
        self.assertIn(f"{threshold:.7g}", line.label.toPlainText())
        page.set_fallback("P1", 100, zone=0)
        self.assertFalse(any(isinstance(item, pg.InfiniteLine) and item.angle == 0
                             for item in plot.items()))

    def test_width_tracks_results_and_exports_beyond_viewport(self):
        page = self.page
        page.show()
        APP.processEvents()
        narrow = page.chart_host.width()
        page.load_results(results_frame(240))
        APP.processEvents()
        wide = page.chart_host.width()
        self.assertGreater(wide, narrow)
        self.assertGreater(page.scroll.horizontalScrollBar().maximum(), 0)
        card = page.cards["P1"]
        widths = [plot.width() for plot in card["plots"]]
        self.assertLessEqual(max(widths) - min(widths), 1)
        self.assertGreater(min(widths), 320)
        page.scroll.horizontalScrollBar().setValue(100)
        image = page._export_image(card["widget"])
        self.assertEqual(image.width(), card["widget"].width() * EXPORT_SCALE)
        self.assertGreater(image.width(), page.scroll.viewport().width() * EXPORT_SCALE)
        page.fit_width.setChecked(True)
        APP.processEvents()
        self.assertLess(page.chart_host.width(), wide)
        page.fit_width.setChecked(False)
        APP.processEvents()
        self.assertEqual(page.chart_host.width(), wide)
        page.load_results(results_frame(20))
        APP.processEvents()
        self.assertEqual(page.chart_host.width(), narrow)

    def test_export_is_four_x_300_dpi_and_restores_fonts(self):
        card = self.page.cards["P1"]["widget"]
        plot = self.page.cards["P1"]["plots"][0]
        axis = plot.getAxis("left")
        title = plot.getPlotItem().titleLabel
        original_size = card.size()
        original_axis_width = axis.fixedWidth
        original_title_size = title.font().pointSizeF()
        self.page.export_font_combo.setCurrentText("115%")
        image = self.page._export_image(card)
        self.assertFalse(image.isNull())
        self.assertEqual(image.width(), original_size.width() * EXPORT_SCALE)
        self.assertEqual(image.height(), original_size.height() * EXPORT_SCALE)
        self.assertEqual(EXPORT_SCALE, 4)
        self.assertEqual(EXPORT_DPI, 300)
        self.assertEqual(image.dotsPerMeterX(), round(300 / 0.0254))
        self.assertEqual(image.dotsPerMeterY(), round(300 / 0.0254))
        self.assertEqual(axis.fixedWidth, original_axis_width)
        self.assertAlmostEqual(title.font().pointSizeF(), original_title_size)
        self.assertEqual(card.size(), original_size)


if __name__ == "__main__":
    unittest.main()
