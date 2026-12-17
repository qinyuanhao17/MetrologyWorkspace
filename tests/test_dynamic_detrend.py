import unittest

import numpy as np
import pandas as pd

from metrology_app.dynamic_detrend import detrend


class DynamicDetrendTests(unittest.TestCase):
    def test_zero_disables_quality_filters_but_requires_enough_measurements(self):
        raw = pd.DataFrame({"A": [1., 5., 2., 4., 1., 5.]})
        self.assertFalse(detrend(raw, "linear")["A"].valid)
        self.assertTrue(detrend(raw, "linear", min_r_squared=0)["A"].valid)
        self.assertFalse(detrend(raw.iloc[:2], "linear", min_r_squared=0)["A"].valid)

    def test_configured_rsquared_threshold_changes_fit_acceptance(self):
        raw = pd.DataFrame({'CD': [10., 12., 13., 17., 17., 24.]}, index=range(1, 7))
        accepted = detrend(raw, 'linear', min_r_squared=.5)['CD']
        rejected = detrend(raw, 'linear', min_r_squared=1.)['CD']
        self.assertTrue(accepted.valid)
        self.assertFalse(rejected.valid)
        self.assertEqual(rejected.r_squared, accepted.r_squared)
        self.assertEqual(rejected.status, 'Fit R² below 1.00')

    def test_linear_uses_actual_cycles_and_preserves_first_and_missing_values(self):
        cycles = [1, 2, 4, 7, 9, 12]
        raw = pd.DataFrame({"A": [14, 18, np.nan, 38, 46, 58]}, index=cycles)
        before = raw.copy(deep=True)
        fit = detrend(raw, "linear")["A"]

        self.assertTrue(fit.valid, fit.status)
        self.assertAlmostEqual(fit.raw_sigma, 3 * raw["A"].std(ddof=1))
        self.assertAlmostEqual(fit.sigma, 0)
        self.assertAlmostEqual(fit.parameters["slope"], 4)
        self.assertAlmostEqual(fit.amplitude, 44)
        self.assertAlmostEqual(fit.corrected[0], raw["A"].iloc[0])
        self.assertTrue(np.isnan(fit.corrected[2]))
        pd.testing.assert_frame_equal(raw, before)

    def test_exponential_fits_saturation_and_rejects_an_ordinary_linear_ramp(self):
        x = np.arange(1, 13, dtype=float)
        true_curve = 8000 - 25 * (-np.expm1(-(x - 1) / 2.5))
        noise = np.resize([.08, -.05, .01], len(x))
        raw = pd.DataFrame({"Saturation": true_curve + noise, "Linear": 100 + x * 4}, index=x)

        result = detrend(raw, "exponential")

        self.assertTrue(result["Saturation"].valid, result["Saturation"].status)
        self.assertAlmostEqual(result["Saturation"].parameters["tau"], 2.5, delta=.1)
        self.assertLess(result["Saturation"].sigma, .3)
        self.assertEqual(result["Saturation"].corrected[0], raw["Saturation"].iloc[0])
        self.assertFalse(result["Linear"].valid)
        self.assertIsNone(result["Linear"].sigma)

    def test_drift_uses_endpoints_and_cycle_position_without_fit_gates(self):
        raw = pd.DataFrame({"A": [10, 70, np.nan, 11, 12, 8, 9, 12, 13, 28],
                            "B": [30, 29, 28, 27, 26, 25, 24, 23, 22, 21]})
        before = raw.copy()
        for method, steps in (("drift", (2., -1.)), ("mean_drift", (.5, .5))):
            fits = detrend(raw, method, min_r_squared=1.)
            for die, step in zip(raw, steps):
                fit = fits[die]
                self.assertTrue(fit.valid, fit.status)
                self.assertIsNone(fit.r_squared)
                self.assertAlmostEqual(fit.amplitude, 9 * step)
                expected = raw[die] - step * np.arange(10)
                np.testing.assert_allclose(fit.corrected, expected)
                self.assertAlmostEqual(fit.sigma, 3 * expected.std())
        pd.testing.assert_frame_equal(raw, before)

    def test_drift_requires_endpoints_and_retains_missing_positions(self):
        raw = pd.DataFrame({"A": [np.nan, 5, 6, 8], "B": [2, 4, 6, 8]})
        self.assertFalse(detrend(raw, "drift")["A"].valid)
        np.testing.assert_allclose(detrend(raw, "mean_drift")["A"].corrected, [np.nan, 3, 2, 2])
        self.assertFalse(detrend(raw.iloc[:1], "mean_drift")["B"].valid)

    def test_mean_fits_use_all_dies_and_preserve_first_cycle(self):
        x = np.arange(1, 13, dtype=float)
        for method, drift in (("common_linear", 2 * x),
                              ("common_exponential", 20 * (-np.expm1(-(x - 1) / 2)))):
            with self.subTest(method=method):
                raw = pd.DataFrame({"A": 100 + 3 * drift, "B": 51 + drift,
                                    "Opposite": 14 - drift}, index=x)
                fits = detrend(raw, method)
                for die, fit in fits.items():
                    self.assertTrue(fit.valid, fit.status)
                    self.assertAlmostEqual(fit.r_squared, 1.)
                    np.testing.assert_allclose(fit.corrected, raw[die] - (drift - drift[0]), atol=1e-6)
                    np.testing.assert_allclose(fit.fitted - fit.fitted[0], drift - drift[0], atol=1e-6)

    def test_insufficient_or_flat_data_have_raw_results_only(self):
        raw = pd.DataFrame({"Short": [12, 13, np.nan, np.nan, np.nan],
                            "Flat": [5, 5, 5, 5, 5]}, index=range(1, 6))

        for method in ("linear", "exponential", "common_linear", "common_exponential"):
            with self.subTest(method=method):
                # A mixture of short and flat Dies can have a non-flat Cycle mean.
                result = {die: detrend(raw[[die]], method)[die] for die in raw}
                self.assertTrue(all(not fit.valid and fit.sigma is None for fit in result.values()))
                self.assertAlmostEqual(result["Short"].raw_sigma, 3 * np.std([12, 13], ddof=1))
                self.assertEqual(result["Flat"].raw_sigma, 0)
        self.assertEqual(detrend(raw, "raw"), {})
