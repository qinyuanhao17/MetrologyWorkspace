"""Editable Excel category ranges on the Match report tables."""
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pandas as pd
from openpyxl import load_workbook
from openpyxl.chart import LineChart, ScatterChart
from openpyxl.utils.cell import range_boundaries

from tests import test_excel_export as fixtures
from tests.match_fixtures import configure_match_fixture


class NativeDieCategoryTests(unittest.TestCase):
    tearDown = fixtures.ExcelExportTests.tearDown

    def setUp(self):
        self.window = fixtures.MatchingWindow()
        self.window.match_type.setCurrentText('NOVA')
        self.raw = pd.DataFrame({
            'Wafer ID': [f'G{g}W{w}' for g in range(2) for w in range(2) for _ in range(3)],
            'Die Seq': ['001', '007', '003'] * 4,
            'CD': [f'{i}.0000' for i in range(1, 13)],
            'EW': [f'{i + 20}.0000' for i in range(1, 13)],
        })
        self.window.set_reference_frame(pd.DataFrame({
            'CD Reference': [i * 2 + 1 for i in range(1, 13)],
            'EW Reference': [i * 3 + 2 for i in range(1, 13)],
        }))
        self.window.set_raw_frame(self.raw.copy())
        configure_match_fixture(self.window)

    def groups(self, shown=()):
        self.window.group_controls.restore({
            'enabled': True,
            'head_names': {'0': 'Old MM1', '1': 'New MM2'},
            'show_wafer_groups': list(shown),
        }, pd.DataFrame({'TestFlag': [0] * 6 + [1] * 6}))
        self.window.group_controls.apply_button.click()
        self.window.percent_bias.setChecked(True)
        self.window.run_analysis()

    def assert_native_ranges(self, sheet, levels):
        self.assertEqual(len(sheet._charts), 8)
        for parameter_index in range(2):
            start = parameter_index * 4
            self.assertIsInstance(sheet._charts[start], ScatterChart)
            for chart in sheet._charts[start + 1:start + 4]:
                self.assertTrue(isinstance(chart, LineChart), type(chart).__name__)
                self.assertEqual(chart.y_axis.crossBetween, 'between')
                self.assertFalse(chart.visible_cells_only)
                self.assertFalse(chart.x_axis.delete)
                for series in chart.series:
                    reference = series.cat.multiLvlStrRef
                    self.assertTrue(reference.f.startswith(f"'{sheet.title}'!"))
                    low_col, low_row, high_col, high_row = range_boundaries(reference.f.split('!', 1)[1])
                    self.assertEqual(high_col - low_col + 1, len(levels))
                    self.assertEqual([sheet.cell(low_row - 1, c).value for c in range(low_col, high_col + 1)], levels)
                    dies = [c.column for c in sheet[3] if c.value == 'Die Seq']
                    self.assertEqual(high_col, dies[parameter_index])
                    points = reference.multiLvlStrCache.lvl[0].pt
                    self.assertEqual([p.v for p in points], [sheet.cell(r, high_col).value
                                                             for r in range(low_row, high_row + 1)])
                    self.assertIsNotNone(series.val.numRef)

    def test_uniform_reports_bind_each_parameter_own_die_range_in_both_stages(self):
        self.groups()
        with tempfile.TemporaryDirectory() as directory:
            for stage, suffix in (('Preview', 'WO Card'), ('Final', 'W Card')):
                self.window.result_mode.setCurrentText(stage)
                self.window.set_raw_frame(self.raw.copy())
                self.groups()
                book = load_workbook(self.window.export_excel(Path(directory) / f'{stage}.xlsx'))
                try:
                    for title in ('Match Group', 'Match Wafer', 'Match Old MM1', 'Match New MM2'):
                        levels = (['Group', 'Die Seq'] if title == 'Match Group' else
                                  ['Wafer', 'Die Seq'] if title == 'Match Wafer' else
                                  ['Group', 'Wafer', 'Die Seq'])
                        self.assert_native_ranges(book[f'{title} ({suffix})'], levels)
                finally:
                    book.close()

    def test_group_show_wafer_uses_die_even_when_ui_expands_only_one_group(self):
        with tempfile.TemporaryDirectory() as directory:
            for shown in (('All:0', 'All:1'), ('All:1',)):
                self.groups(shown)
                book = load_workbook(self.window.export_excel(Path(directory) / f'{len(shown)}.xlsx'))
                try:
                    title = next(name for name in book.sheetnames if name.startswith('Match Group show Wafer'))
                    sheet = book[title]
                    self.assert_native_ranges(sheet, ['Group', 'Wafer', 'Die Seq'])
                finally:
                    book.close()

    def test_group_divider_appears_only_between_groups(self):
        self.groups()
        with tempfile.TemporaryDirectory() as directory:
            path = self.window.export_excel(Path(directory) / 'dividers.xlsx')
            with ZipFile(path) as report:
                ns = {'s': 'http://schemas.openxmlformats.org/drawingml/2006/chartDrawing'}
                group_counts = []
                for name in report.namelist():
                    if name.startswith('xl/drawings/identity-'):
                        document = ET.fromstring(report.read(name))
                        dividers = [shape for shape in document.findall('.//s:cNvPr', ns)
                                    if shape.get('name', '').startswith('Group plot divider ')]
                        self.assertLessEqual(len(dividers), 1, name)
                        group_counts.append(len(dividers))
                self.assertIn(1, group_counts)
        pd.testing.assert_frame_equal(self.window.raw_model.document_frame(), self.raw)

    def test_dense_group_preview_and_native_export_share_axis_geometry(self):
        from metrology_app.excel_export import write_workbook
        from metrology_app.export_figure_view import plot_coordinates
        from metrology_app.export_preview import preview_charts
        from metrology_app.export_sheets import export_sheet_contents

        count = 600
        self.window.set_reference_frame(pd.DataFrame({'CD Reference': [2 * i + 1 for i in range(count)]}))
        self.window.set_raw_frame(pd.DataFrame({
            'Wafer ID': ['W1'] * 300 + ['W2'] * 300, 'Die Seq': range(1, count + 1), 'CD': range(count),
        }))
        configure_match_fixture(self.window)
        self.window.group_controls.restore({'enabled': True, 'head_names': {'0': 'Old', '1': 'New'}},
                                           pd.DataFrame({'TestFlag': [0] * 300 + [1] * 300}))
        self.window.group_controls.apply_button.click()
        self.window.run_analysis()
        snapshot = self.window.excel_export_snapshot()
        sheet_name = 'Match Group (WO Card)'
        previews = preview_charts(export_sheet_contents(snapshot, matching=True), native=True)
        spec = next(chart.render(25) for chart in previews[sheet_name] if chart.label.endswith(' · Trend'))
        series, ticks, bounds = plot_coordinates(spec)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dense.xlsx'
            write_workbook(path, **snapshot, selected_sheets=[sheet_name], trend_width_cm=25)
            book = load_workbook(path)
            try:
                sheet = book[sheet_name]
                chart = sheet._charts[1]
                self.assertTrue(chart.x_axis.delete)
                self.assertEqual(bounds, (chart.x_axis.scaling.min, chart.x_axis.scaling.max))
                x_ref = chart.series[0].xVal.numRef.f
                x_sheet, address = x_ref.rsplit('!', 1)
                self.assertEqual(x_sheet, f"'{sheet_name}'")
                self.assertEqual(address, '$C$4:$C$603')
                self.assertEqual(series[0][1].tolist(), [row[0].value for row in sheet[address]])
                self.assertEqual(chart.series[1].xVal.numRef.f, x_ref)
                self.assertFalse(sheet.column_dimensions[sheet[address][0][0].column_letter].hidden)
                self.assertEqual([cell.value for cell in sheet[3][:7]],
                                 ['Group', 'Die Seq', 'Row No', 'Wafer', 'PMISH', 'PMISH+Card', 'NOVA'])
                self.assertEqual(chart.series[0].yVal.numRef.f, f"'{sheet_name}'!$F$4:$F$603")
                self.assertEqual(chart.series[1].yVal.numRef.f, f"'{sheet_name}'!$G$4:$G$603")
                self.assertEqual([item.tx.strRef.f if item.tx.strRef else None for item in chart.series],
                                 [f"'{sheet_name}'!F3", f"'{sheet_name}'!G3"])
                self.assertEqual(spec['series'][0]['name'], sheet['F3'].value)
                self.assertNotIn('_Plot data', book.sheetnames)
            finally:
                book.close()
            with ZipFile(path) as report:
                ns = {'d': 'http://schemas.openxmlformats.org/drawingml/2006/chartDrawing',
                      'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
                drawing = ET.fromstring(report.read('xl/drawings/identity-2.xml'))
                anchors = list(drawing)
                names = [anchor.find('d:sp/d:nvSpPr/d:cNvPr', ns).get('name') for anchor in anchors]
                self.assertEqual(sum(name.startswith('Group plot divider ') for name in names), 1)
                die_labels = [anchor.find('.//a:t', ns).text for anchor, name in zip(anchors, names)
                              if name.startswith('Die Seq tick ')]
                self.assertEqual(die_labels, [label for _, label in ticks])
