import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import load_workbook
from metrology_app.tem_data import Layer, STATS
from metrology_app.tem_export import export_layer


class TemExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.xlsx"
        self.layer = Layer({"Thickness": 3, "Height": 1})
        for w, sites in (("=01", ["003", "(5,0)"]), ("W2", ["(5,0)"])):
            group = self.layer.wafers[w] = {}
            for s in sites:
                pics = group[s] = []
                self.layer.add_picture(pics)
        self.layer.add_picture(self.layer.wafers["=01"]["003"])
        self.layer.wafers["=01"]["003"][0]["Thickness"] = [["0", False], ["7.00", True], ["", False]]
        self.layer.wafers["=01"]["003"][1]["Thickness"][0][0] = "3"

    def test_single_sheet(self):
        export_layer(self.layer, self.path)
        book = load_workbook(self.path)
        self.assertEqual(book.sheetnames, ["TEM"])
        sheet = book.active
        self.assertEqual(sheet["B6"].data_type, "s")
        self.assertEqual(sheet["C6"].value, "003")
        self.assertEqual(sheet["H6"].value, 0)
        self.assertEqual(sheet["I6"].value, "7.00")
        self.assertTrue(sheet["I6"].font.strike)
        self.assertIsNone(sheet["J6"].value)
        self.assertIn("AVERAGE(H6:M6)", sheet["E6"].value)
        self.assertIn("MAX(H6:M6)-E6", sheet["F6"].value)
        self.assertIn("E6-MIN(H6:M6)", sheet["G6"].value)
        self.assertIn("'TEM'!E6", sheet["D17"].value)
        self.assertEqual(len(sheet._charts), 2)
        series = sheet._charts[0].series[0]
        self.assertIsNotNone(series.cat.multiLvlStrRef)
        self.assertEqual(series.errBars.errValType, "cust")
        self.assertNotEqual(series.errBars.plus.numRef.f, series.errBars.minus.numRef.f)
        with ZipFile(self.path) as archive:
            xml = archive.read("xl/charts/chart1.xml")
            self.assertLess(xml.index(b"<plus>"), xml.index(b"<minus>"))

    def test_overlay_and_optional_statistics(self):
        export_layer(
            self.layer,
            self.path,
            separate=True,
            columns=STATS,
            overlay=True,
            error="±3 Sigma",
            axes={"Thickness": {"Target": 4.5, "Min": 0}},
        )
        book = load_workbook(self.path)
        self.assertEqual(book.sheetnames, ["Measurement", "Summary", "Plot"])
        measurement, summary, plot = book.worksheets
        self.assertIn("'Measurement'!E6", summary["D5"].value)
        self.assertIn("STDEV", measurement["G14"].value)
        self.assertIn("3*G14", measurement["H14"].value)
        chart = plot._charts[0]
        means = [s for s in chart.series if s.errBars]
        self.assertEqual(len(means), 2)
        self.assertEqual(len(chart.series), 3)
        self.assertEqual(chart.y_axis.scaling.min, 0)
        self.assertIsNotNone(chart.legend)
        self.assertEqual([s.tx.v for s in means], ["=01", "W2"])
        for series in means:
            self.assertEqual(series.errBars.errValType, "cust")
            self.assertIsNotNone(series.cat.strRef)
        self.assertTrue(any("*3" in str(c.value) for row in plot.rows for c in row))
        self.assertFalse(any("!I6," in str(c.value) for row in plot.rows for c in row))

    def test_plot_filter_and_disabled_errors_keep_all_inputs(self):
        export_layer(
            self.layer,
            self.path,
            columns=["Count"],
            sites=[("W2", "(5,0)")],
            parameters=["Height"],
            error="None",
        )
        sheet = load_workbook(self.path).active
        self.assertEqual(len(sheet._charts), 1)
        self.assertIsNone(sheet._charts[0].series[0].errBars)
        self.assertEqual(sheet["B6"].value, "=01")
        self.assertEqual(sheet["B11"].value, "W2")
        self.assertEqual(sheet["D16"].value, "Count")

    def test_publish_failure_preserves_previous_report(self):
        self.path.write_bytes(b"previous")
        with patch("metrology_app.xlsx_serialization.save_workbook", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                export_layer(self.layer, self.path)
        self.assertEqual(self.path.read_bytes(), b"previous")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
