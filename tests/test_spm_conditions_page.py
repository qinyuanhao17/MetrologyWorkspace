"""Conditions / Validate pages read their bounds from the Results analyses."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import numpy as np  # noqa: E402
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from metrology_app.results_bias import analyse_parameter, six_limits  # noqa: E402
from metrology_app.results_zone_page import ResultsZonePage  # noqa: E402
from metrology_app.spm_conditions_page import ConditionsPage, ValidatePage  # noqa: E402

APP = QApplication.instance() or QApplication([])


def page_with_analysis() -> ResultsZonePage:
    page = ResultsZonePage()
    page.sindex_combo.addItems(["SINDEX", "CINDEX"])
    page.sindex_combo.setCurrentText("SINDEX")
    ref = np.arange(20, dtype=float) + 1.0
    model = ref + np.linspace(-1.0, 1.0, 20)
    sindex = np.linspace(0.80, 0.99, 20)
    page.analyses = {
        "DEP03": analyse_parameter("DEP03", ref, model, sindex, spec=1.0),
        "DEP04": analyse_parameter("DEP04", ref * 2, model * 2, sindex, spec=1.0),
    }
    page.parameters = ("DEP03", "DEP04")
    return page


class ConditionsPageTests(unittest.TestCase):
    def setUp(self):
        self.results = page_with_analysis()
        self.page = ConditionsPage(self.results)
        self.page.refresh_from_results()

    def tearDown(self):
        self.page.deleteLater()
        self.results.deleteLater()

    def test_conditions_use_current_results_column(self):
        self.assertFalse(hasattr(self.page, "sname_edit"))
        self.results.sindex_combo.setCurrentText("CINDEX")
        self.page.generate()
        self.assertIn("CINDEX<", self.page.output.toPlainText())
        self.results.sindex_combo.setCurrentText("SINDEX")
        self.page.generate()
        self.assertNotIn("CINDEX<", self.page.output.toPlainText())

    def test_defaults_to_all_parameters(self):
        self.assertEqual(self.page.param_list.count(), 2)
        self.assertEqual(len(self.page._selected_names()), 2)
        self.assertEqual(self.page.bounds_table.rowCount(), 2)
        self.assertEqual(self.page.bounds_table.columnCount(), 10)

    def test_generate_uses_inner_bounds_from_results(self):
        self.page.generate()
        analysis = self.results.analyses["DEP03"]
        expected = six_limits(analysis.range("inner").bounds)
        self.assertEqual(self.page.last_generation.parameters["DEP03"].bounds, expected)
        self.assertIn("DEP03", self.page.output.toPlainText())

    def test_all_mode_uses_all_bounds(self):
        self.page.mode_combo.setCurrentText("All")
        self.page.generate()
        analysis = self.results.analyses["DEP03"]
        expected = six_limits(analysis.range("all").bounds)
        self.assertEqual(self.page.last_generation.parameters["DEP03"].bounds, expected)

    def test_auto_limits_come_from_each_results_parameter(self):
        self.page.generate()
        stats = self.results.analyses["DEP03"].range("inner").stats
        expected = tuple(
            0.0 if stat.threshold is None else float(stat.threshold)
            for stat in stats
        )
        self.assertEqual(
            self.page.last_generation.parameters["DEP03"].thresholds, expected
        )
        self.assertEqual(
            self.page.last_generation.parameters["DEP04"].thresholds,
            tuple(
                0.0 if stat.threshold is None else float(stat.threshold)
                for stat in self.results.analyses["DEP04"].range("inner").stats
            ),
        )

    def test_manual_key_overrides_only_the_limit_cells(self):
        self.page.set_manual(True)
        self.assertFalse(self.page.auto_button.isChecked())
        self.assertTrue(self.page.manual_button.isChecked())
        item = self.page.bounds_table.item(0, 1)
        self.assertTrue(item.flags() & Qt.ItemFlag.ItemIsEditable)
        item.setText("0.1234")
        APP.processEvents()
        self.page.generate()
        self.assertAlmostEqual(
            self.page.last_generation.parameters["DEP03"].thresholds[0], 0.1234
        )

    def test_unchecked_parameter_is_skipped(self):
        self.page.none_button.click()
        self.page.generate()
        self.assertIsNone(self.page.last_generation)


class ValidatePageTests(unittest.TestCase):
    def test_values_are_evaluated_against_results_bounds(self):
        results = page_with_analysis()
        page = ValidatePage(results)
        page.refresh_from_results()
        page.parameter_combo.setCurrentText("DEP03")
        page.values_edit.setText("2 10 18")
        page.extra_edit.setText("SINDEX=0.90")
        page.validate_values()
        self.assertEqual(page.check_table.rowCount(), 3)
        self.assertEqual(page.check_table.columnCount(), 9)
        page.deleteLater()
        results.deleteLater()


class WindowTabsTests(unittest.TestCase):
    def test_help_tab_is_gone_and_conditions_is_self_contained(self):
        from metrology_app.spm_toolbox_window import SPMToolboxWindow

        window = SPMToolboxWindow()
        try:
            labels = [window.tabs.tabText(i) for i in range(window.tabs.count())]
            self.assertEqual(labels, ["Results", "Conditions", "Validate"])
            self.assertFalse(hasattr(window, "left_panel"))
        finally:
            window.deleteLater()


if __name__ == "__main__":
    unittest.main()
