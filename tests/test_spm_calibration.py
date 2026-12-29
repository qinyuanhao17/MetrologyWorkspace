"""Results calibration, aligned flags and presentation charts."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
import pandas as pd
from PyQt6.QtWidgets import QApplication

from metrology_app.results_bias import analyse_parameter
from metrology_app.results_zone_page import ResultsZonePage

APP = QApplication.instance() or QApplication([])


class FitTests(unittest.TestCase):
    def test_test_fit_corrects_all_rows_without_touching_inputs(self):
        raw = np.array([1., 2., 3., 4.])
        args = ("P", [5, 7, 12, 10], raw, [.9, .8, .7, .6], 1)
        signed = analyse_parameter(*args, calibration="Test", flags=[0, 0, 1, 1])
        absolute = analyse_parameter(*args, calibration="Test", flags=[0, 0, 1, 1],
                                     absolute=True)
        fit = signed.calibration
        self.assertEqual((fit.slope, fit.intercept, fit.count), (2, 3, 2))
        np.testing.assert_equal(raw, [1, 2, 3, 4])
        np.testing.assert_equal(signed.model, [5, 7, 9, 11])
        np.testing.assert_equal(signed.bias, [0, 0, -3, 1])
        np.testing.assert_equal(absolute.bias, [0, 0, 3, 1])
        self.assertEqual(absolute.all.stats, signed.all.stats)
        self.assertEqual(signed.all.stats[signed.all.zones[2]].threshold, .7)

    def test_rsq_uses_fitted_rows_only_and_handles_constant_reference(self):
        args = dict(sindex=[.8]*4, model=[1, 2, 3, 4], spec=1,
                    flags=[0, 0, 0, 1], calibration="Test")
        fit = analyse_parameter("P", ref=[1, 3, 2, 50], **args).calibration
        self.assertAlmostEqual(fit.rsq, .25)
        flat = analyse_parameter("P", ref=[3, 3, 3, 50], **args).calibration
        self.assertIsNone(flat.rsq)

    def test_inner_test_and_intersection(self):
        x = np.arange(20.)
        y = x * 3 + 1
        y[-1] = 200
        for scope, count in (("Inner", 14), ("Inner + Test", 7), ("Test", 10), ("All", 20)):
            a = analyse_parameter("P", y, x, np.ones(20), 1, calibration=scope,
                                  flags=x % 2, test_value=1)
            self.assertEqual(a.calibration.count, count)
            if "Inner" in scope:
                self.assertAlmostEqual(a.calibration.slope, 3)
                self.assertAlmostEqual(a.calibration.intercept, 1)

    def test_invalid_and_missing_inputs_do_not_silently_use_raw_values(self):
        for x in ([1, 1, 1], [1, np.nan, np.nan]):
            with self.assertRaises(ValueError):
                analyse_parameter("P", [1, 2, 3], x, [.5] * 3, 1, calibration="All")
        with self.assertRaisesRegex(ValueError, "TestFlag"):
            analyse_parameter("P", [1, 2, 3], [1, 2, 3], [.5] * 3, 1, calibration="Test")


class CalibrationPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.page = ResultsZonePage()
        self.addCleanup(self.page.close)
        self.results = pd.DataFrame({"Wafer ID": ["W"] * 4, "Die Seq": [1, 2, 3, 4],
                                     "P": [1, 2, 3, 4], "Q": [3, 4, 5, 6],
                                     "CINDEX": [.7, .8, .6, .9]})
        self.ref = pd.DataFrame({"Wafer ID": ["W"] * 4, "Die Seq": [4, 3, 2, 1],
                                 "P": [10, 12, 7, 5], "Q": [6, 5, 4, 2]})

    def load(self):
        path = Path(self.tmp.name) / "ref.csv"
        self.ref.to_csv(path, index=False)
        self.page.load_results(self.results)
        self.assertTrue(self.page.load_reference([path]))
        self.page.fit_table.cellWidget(0, 1).setCurrentText("Test")

    def test_ref_flag_follows_match_and_parameters_are_independent(self):
        self.ref["TestFlag"] = [1, 1, 0, 0]
        self.load()
        p = self.page
        self.assertEqual(p.parameters, ("P", "Q"))
        np.testing.assert_equal(p.analyses["P"].bias, [0, 0, -3, 1])
        self.assertIsNone(p.analyses["Q"].calibration)
        p.bias_mode.setCurrentIndex(1)
        np.testing.assert_equal(p.analyses["P"].bias, [0, 0, 3, 1])
        np.testing.assert_equal(p.arrays["P"][1], [1, 2, 3, 4])
        p.exclusions["P"] = {0}
        p._recompute()
        self.assertNotIn("P", p.analyses)
        self.assertIn("P", p.fit_errors)
        p.fit_table.cellWidget(0, 1).setCurrentText("Off")
        self.assertIsNone(p.analyses["P"].calibration)

    def test_conflict_requires_source_selection(self):
        self.ref["TestFlag"] = [0, 0, 1, 1]
        self.results["Test Flag"] = [0, 0, 1, 1]
        self.load()
        self.assertIn("Conflicting", self.page.fit_errors["P"])
        self.page.flag_source.setCurrentText("Results")
        self.assertEqual(self.page.analyses["P"].calibration.slope, 2)
        self.page.flag_source.setCurrentText("REF")
        self.assertEqual(self.page.analyses["P"].calibration.slope, -2)

    def test_axis_switch_and_copy_caption(self):
        from unittest.mock import patch
        from PyQt6.QtGui import QFontMetrics, QImage
        self.ref["TestFlag"] = [1, 1, 0, 0]
        self.load()
        p = self.page
        card = p.cards["P"]
        p.axis_mode.setCurrentIndex(1)
        self.assertTrue(all(axis.mode == 1 for axis in card["axes"]))
        p.axis_mode.setCurrentIndex(2)
        for axis in card["axes"]:
            self.assertEqual(axis.mode, 2)
            self.assertEqual(list(axis.sample_ticks(500, QFontMetrics(axis._font))), [0, 1, 2, 3])
        for plot in card["sim_plots"]:
            self.assertNotIn("Blocked", plot.getPlotItem().titleLabel.text)
        def check(widget):
            header = widget.layout().itemAt(0).layout()
            self.assertEqual(header.itemAt(0).widget().text(), "P")
            self.assertTrue(header.itemAt(1).widget().isHidden())
            return QImage()
        with patch.object(p, "_export_image", side_effect=check) as export:
            for fit in (False, True):
                p.fit_width.setChecked(fit)
                p.copy_png("P")
                self.assertIn("RSQ", card["title"].text())
                self.assertFalse(card["spec_label"].isHidden())
            self.assertEqual(export.call_count, 2)

    def test_full_series_stays_connected_only_over_adjacent_rows(self):
        p = self.page
        n = 600
        frame = pd.DataFrame({"Wafer ID": ["W1"] * 300 + ["W2"] * 300,
                              "P": np.arange(n), "P.1": np.arange(n) + .2,
                              "CINDEX": np.ones(n) * .9})
        frame.attrs["embedded_pairs"] = {"P": "P.1"}
        p.load_results(frame)
        p.exclusions["P"] = {250}
        p._recompute()
        p.point_size.setValue(5)
        p.line_size.setValue(1.8)
        for plot in p.cards["P"]["plots"][:2]:
            line = plot.listDataItems()[0]
            self.assertEqual(line.opts["connect"], "finite")
            self.assertAlmostEqual(line.opts["pen"].widthF(), 1.8)
            self.assertEqual(line.opts["symbolSize"], 5)
            self.assertTrue(np.isnan(line.yData[[250, 300]]).all())
        before = p.cards["P"]["widget"].size()
        image = p._ppt_image("P")
        self.assertEqual((image.width(), image.height()), (4480, 3360))
        self.assertEqual(p.cards["P"]["widget"].size(), before)
