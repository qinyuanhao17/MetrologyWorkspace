import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from openpyxl import load_workbook
from PyQt6.QtWidgets import QApplication, QFileDialog
from metrology_app.results_zone_page import ResultsZonePage, read_results_table

APP = QApplication.instance() or QApplication([])


class ExportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.page = ResultsZonePage()
        self.addCleanup(self.page.close)
        self.path = self.root / "data.xlsx"

    def load(self, text):
        source = self.root / "results.csv"
        source.write_text(text)
        self.page.load_results(read_results_table(source), source.name)

    def export(self):
        self.assertTrue(self.page.export_button.isEnabled())
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.path), "")):
            self.page.export_button.click()
        self.assertTrue(self.path.exists(), self.page.status.text())
        book = load_workbook(self.path)
        self.addCleanup(book.close)
        self.assertEqual(book.sheetnames[0], "Results")
        return book

    def test_inline_duplicates_no_similarity_and_text(self):
        self.load("Wafer ID,P,Q,P,Q,Note\n001,5,6,7,8,=2+3\n002,9,,11,12,x\n")
        book = self.export()
        self.assertEqual(list(book["Results"].values), [
            ("Sample #", "Wafer ID", "Note", "P_REF", "P_Result", "Q_REF", "Q_Result"),
            (1, "001", "=2+3", 5, 7, 6, 8), (2, "002", "x", 9, 11, None, 12)])
        self.assertNotIn("REF Source", book.sheetnames)
        self.assertEqual(book["Results Raw"]["A2"].value, "001")
        self.assertEqual(book["Results Raw"]["F2"].data_type, "s")
        self.assertEqual(book["Results Raw"]["D1"].value, "P")

    def test_external_ref_order_exclusion_and_calibration(self):
        self.load("Wafer ID,Die Seq,P,Q,CINDEX\nW,1,1,2,.9\nW,2,3,4,.8\nW,3,5,6,.7\nW,4,7,8,.9\n")
        ref = self.root / "ref.csv"
        ref.write_text("Wafer ID,Die Seq,P,Q,TestFlag\nW,3,11,15,1\nW,1,3,4,0\nW,2,7,9,0\n")
        p = self.page
        self.assertTrue(p.load_reference([ref]))
        p.exclusions["P"] = {2}
        p.fit_scopes["P"] = "Test"
        p.selected = ["P"]
        p._recompute()
        book = self.export()
        headers, *rows = book["Results"].values
        self.assertEqual(headers[:5], ("Sample #", "Wafer ID", "Die Seq", "REF · TestFlag", "CINDEX"))
        self.assertEqual([row[3] for row in rows], ["0", "0", "1", None])
        self.assertEqual([row[5:] for row in rows], [
            (3, 1, 4, 2), (7, 3, 9, 4), (11, 5, 15, 6), (None, 7, None, 8)])
        self.assertAlmostEqual(book["Summary"]["I2"].value, 2)
        self.assertEqual(book["Samples"]["G2"].value, "2")
        self.assertEqual(book["Samples"]["J4"].value, "P")
        self.assertEqual(book["Zones"].max_row, 13)
        self.assertEqual(book["REF Source"]["A2"].value, "W")

    def test_no_match_never_joins_by_position(self):
        self.load("Wafer ID,P,CINDEX\nW,1,.9\nW,2,.8\n")
        ref = self.root / "ref.csv"
        ref.write_text("Wafer ID,P\nW,8\nW,9\n")
        self.page.load_reference([ref])
        book = self.export()
        self.assertEqual(list(book["Results"].values)[1:], [(1, "W", .9, None, 1), (2, "W", .8, None, 2)])

    def test_spectrum_metadata_stays_with_its_measurement(self):
        headers = ("Cur SME File Path", "Wafer ID", "Lot ID", "Tool SN", "PAD Name", "Seq",
                   "X(mm)", "Y(mm)", "FIELD X", "FIELD Y", "Time", "SeqInfo", "Logical ID", "Ref Type")
        fields = ("a.sme", "003", "L1", "T1", "PAD1", "01", "2.0", "1.7",
                  "-3", "0", "20261227124556789", "abc", "0034", "Accuracy")
        self.load(",".join(headers) + ",P,P,SINDEX\n" + ",".join(fields) + ",3,4,.7\n")
        sheet = self.export()["Results"]
        self.assertEqual(list(sheet.values), [
            ("Sample #", *headers, "SINDEX", "P_REF", "P_Result"), (1, *fields, .7, 3, 4)])
