import unittest
from metrology_app.archive_link import LinkedReference, match_spectra, reference_parameter_value
from metrology_app.archive_builder import ArchiveError


class MatchingSafety(unittest.TestCase):
    def setUp(self):
        self.s = dict(wafer="W", pad="P", die="1", lot="B", timestamp="20000101000002394")
        self.r = dict(wafer="W", pad="P", die="1", lot="B", time=self.s["timestamp"], REF="20")

    def match(self, *rows, mode=None):
        return match_spectra([self.s], LinkedReference((), ("REF",), rows), mode)

    def test_seconds_are_not_discarded_when_merging(self):
        from metrology_app.archive_link import align_rows_to_reference
        from metrology_app.structured_match import MatchProfile, FieldMapping
        one = dict(self.r, time="20000101000002")
        two = dict(self.r, time="20000101000003", REF="", Q="5")
        ref = LinkedReference((), ("REF", "Q"), (one, two))
        self.assertFalse(match_spectra([self.s], ref, "Wafer + PAD").matched)
        profile = MatchProfile((FieldMapping("W", "Wafer ID"),))
        report, rows = align_rows_to_reference([{"W": "W"}], ref, profile)
        self.assertEqual((report.matched, rows), (0, [None]))
        self.assertEqual(self.match(one, mode="Time only").matched, 1)
        self.assertFalse(self.match(two).matched)
        self.assertFalse(self.match(one, dict(one, time="20000101000002394"),
                                    mode="Wafer + PAD").matched)

    def test_time_and_lot(self):
        other = dict(self.r, lot="A", time="20000101000002393", REF="10")
        for mode in (None, "Time only"):
            hit = self.match(other, self.r, mode=mode).hits[0]
            self.assertEqual((hit["key"], hit["row"]["REF"]), ("Time", "20"))
        self.s.pop("timestamp")
        self.assertEqual(self.match(other, self.r).hits[0]["row"]["REF"], "20")
        self.assertFalse(self.match(other).matched)

    def test_conflict_is_not_a_label(self):
        self.assertFalse(self.match(self.r, dict(self.r, REF="11")).matched)
        self.assertFalse(self.match(dict(self.r, lot="other")).matched)
        self.assertFalse(self.match(dict(self.r, time="20000101000002393")).matched)
        with self.assertRaises(ArchiveError):
            reference_parameter_value({"REF": "12x"}, "REF")

    def test_weak_key_finds_candidates_but_not_unique_dies(self):
        rows = [dict(wafer="W", lot="L", pad="P", die=str(i), REF=str(i)) for i in range(29)]
        spectra = [dict(row) for row in rows]
        ref = LinkedReference((), ("REF",), tuple(rows))
        weak = match_spectra(spectra, ref, "Wafer + PAD")
        self.assertEqual((weak.matched, weak.ambiguous), (0, 29))
        self.assertIn("29 conflicting reference rows", weak.reasons[0])
        self.assertIn("Die=", weak.reasons[0])
        strict = "Wafer + Lot + PAD + Die"
        self.assertEqual(match_spectra(spectra, ref, strict).matched, 29)
        for row in spectra[-2:]:
            row["lot"] = "other"
        self.assertEqual(match_spectra(spectra, ref, strict).matched, 27)
        self.assertEqual(match_spectra(spectra, ref, "Wafer + PAD").matched, 0)
