"""Offline checks for the SPM flag condition generator."""

import unittest

from metrology_app.spm_flag import (
    build_conditions,
    evaluate,
    fmt,
    parse_block,
    to_python,
    zone_index,
)

BOUNDS = [19.933, 21.133, 22.333, 24.555, 25.755, 26.955]
LIMITS = (0.70, 0.95, 0.98)


class ParseBlockTests(unittest.TestCase):
    def test_row_with_parameter_name_and_six_bounds(self):
        rows, errors = parse_block("DEP03\t22.1\t23.2\t24.3\t25.4\t26.5\t27.6")
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][0], "DEP03")
        self.assertEqual(rows[0][1], [22.1, 23.2, 24.3, 25.4, 26.5, 27.6])

    def test_six_numbers_only_leave_the_name_empty(self):
        rows, errors = parse_block("19.9 21.1 22.3 24.5 25.7 26.9")
        self.assertEqual(errors, [])
        self.assertIsNone(rows[0][0])

    def test_vertical_layout(self):
        text = "\n".join(["DEP07"] + [fmt(value) for value in BOUNDS])
        rows, errors = parse_block(text)
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][0], "DEP07")
        self.assertEqual(len(rows[0][1]), 6)

    def test_short_row_is_reported_not_guessed(self):
        rows, errors = parse_block("DEP01\t1\t2\t3")
        self.assertEqual(rows, [])
        self.assertTrue(errors)

    def test_extra_parameter_column_is_kept(self):
        rows, errors = parse_block("DEP01\t22.1\t23.2\t24.3\t25.4\t26.5\t27.6\tSINDEX2")
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][2], "SINDEX2")


class ZoneTests(unittest.TestCase):
    def test_bands(self):
        self.assertEqual(zone_index(23.0, BOUNDS), 0)
        self.assertEqual(zone_index(21.8, BOUNDS), 1)
        self.assertEqual(zone_index(20.5, BOUNDS), 2)
        self.assertEqual(zone_index(19.0, BOUNDS), 3)

    def test_exact_bound_falls_outside(self):
        self.assertEqual(zone_index(22.333, BOUNDS), 3)


class GenerateTests(unittest.TestCase):
    def test_numbering_and_warning_line(self):
        result = build_conditions([("DEP01", BOUNDS, "")], thresholds=LIMITS)
        lines = result.text.splitlines()
        self.assertTrue(lines[0].startswith("Flag1 = if("))
        self.assertTrue(lines[3].startswith("Flag4 = if("))
        self.assertEqual(lines[-1], "warning = Flag1|Flag2|Flag3|Flag4")
        self.assertEqual(result.flag_count, 4)

    def test_two_parameters_continue_the_numbering(self):
        result = build_conditions(
            [("DEP01", BOUNDS, ""), ("DEP02", BOUNDS, "")], start_index=5, thresholds=LIMITS,
        )
        self.assertEqual(result.flag_count, 8)
        self.assertEqual(list(result.parameters["DEP02"].flags), ["Flag9", "Flag10", "Flag11", "Flag12"])
        self.assertTrue(result.text.splitlines()[-1].startswith("warning = Flag5|Flag6"))

    def test_comments_are_optional(self):
        plain = build_conditions([("DEP01", BOUNDS, "")], thresholds=LIMITS, comments=False)
        verbose = build_conditions([("DEP01", BOUNDS, "")], thresholds=LIMITS, comments=True)
        self.assertNotIn("#", plain.text)
        self.assertIn("# Parameter DEP01", verbose.text)


class EvaluateTests(unittest.TestCase):
    def setUp(self):
        self.info = build_conditions(
            [("DEP01", BOUNDS, "")], thresholds=LIMITS,
        ).parameters["DEP01"]

    def test_low_sindex_inside_a_band_raises_exactly_one_flag(self):
        row = evaluate([23.0], self.info, {"SINDEX": 0.60})[0]
        self.assertEqual(row.flags, {"Flag1": 1, "Flag2": 0, "Flag3": 0, "Flag4": 0})
        self.assertEqual(row.warning, 1)

    def test_sindex_above_every_limit_is_clean(self):
        row = evaluate([23.0], self.info, {"SINDEX": 0.99})[0]
        self.assertEqual(sum(row.flags.values()), 0)
        self.assertEqual(row.warning, 0)

    def test_beyond_two_sigma_alarms_without_sindex(self):
        row = evaluate([29.0], self.info, {"SINDEX": 0.99})[0]
        self.assertEqual(row.flags["Flag4"], 1)
        self.assertEqual(row.warning, 1)
        self.assertIsNone(row.band_threshold)

    def test_missing_sindex_reports_an_error_instead_of_warning(self):
        row = evaluate([23.0], self.info, {})[0]
        self.assertTrue(row.error)

    def test_translation_keeps_meaning(self):
        expression = "if((DEP01>1)&(DEP01<2),1,0)"
        self.assertEqual(to_python(expression), "IF((DEP01>1) and (DEP01<2),1,0)")


if __name__ == "__main__":
    unittest.main()
