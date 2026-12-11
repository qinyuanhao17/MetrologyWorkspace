"""Acceptance checks for docs/todos/Todolist/20261019 Todo List.md."""
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

import pandas as pd
from openpyxl import Workbook, load_workbook
from PIL import Image

from tests import test_excel_export as fixtures
from metrology_app.excel_export import write_fullmap
from metrology_app.analysis_export import append_report
from tests.match_fixtures import configure_match_fixture


class ReleaseExportTests(unittest.TestCase):
    tearDown = fixtures.ExcelExportTests.tearDown

    def setUp(self):
        from metrology_app.matching_window import MatchingWindow
        self.window = MatchingWindow()
        self.window.match_type.setCurrentText('NOVA')
        self.raw = pd.DataFrame({'Wafer ID': ['W2', 'W1'] * 3,
            'Die Seq': ['10', '10', '17', '17', '23', '23'],
            'CD': ['1.000', '8.000', '2.000', '9.000', '3.000', '10.000']})
        self.window.set_reference_frame(pd.DataFrame({'CD Reference': [3, 17, 5.2, 19, 7, 21.3]}))
        self.window.set_raw_frame(self.raw)
        configure_match_fixture(self.window)
        self.window.set_preview_frame(self.raw.copy())
        self.window.group_controls.restore({'enabled': True,
            'head_names': {'0': 'Old MM1', '1': 'New MM2'}},
            pd.DataFrame({'TestFlag': [0, 1, 0, 1, 0, 1]}))
        self.window.group_controls.apply_button.click()

    def test_match_views_and_group_names_without_redundant_sheets(self):
        with tempfile.TemporaryDirectory() as folder:
            for native in (True, False):
                with self.subTest(native=native):
                    book = load_workbook(self.window.export_excel(Path(folder) / f'{native}.xlsx', native=native))
                    for name in ('Match Original', 'Match Group', 'Match Wafer', 'Match Old MM1', 'Match New MM2'):
                        self.assertIn(name + ' (WO Card)', book.sheetnames)
                    for name in ('Original', 'Match', 'All Trend', 'Group Fits', 'Order'):
                        self.assertNotIn(name + ' (WO Card)', book.sheetnames)
                    original = book['Match Original (WO Card)']
                    self.assertEqual([fixtures.source_literal(fixtures.source_cell(original, 'CD', row)) for row in range(2, 8)], self.raw['CD'].tolist())
                    self.assertFalse(book['FullMap (WO Card)']._charts)
                    self.assertFalse(book['FullMap (WO Card)']._images)

    def test_native_die_group_and_wafer_axes_and_symmetric_bias(self):
        with tempfile.TemporaryDirectory() as folder:
            book = load_workbook(self.window.export_excel(Path(folder) / 'axes.xlsx'))
            original = book['Match Original (WO Card)']
            group = book['Match Group (WO Card)']
            wafer = book['Match Wafer (WO Card)']
            self.assertEqual(len(original._charts), 3)
            self.assertEqual(len(group._charts), 3)
            self.assertEqual(len(wafer._charts), 3)
            original_cat = original._charts[1].series[0].cat
            self.assertIsNone(original_cat.multiLvlStrRef)
            self.assertIsNotNone(original_cat.strRef)
            for sheet, cells in ((group, '$A$4:$B$9'), (wafer, '$B$4:$C$9')):
                for chart in sheet._charts[1:]:
                    self.assertEqual(chart.y_axis.crossBetween, 'between')
                    self.assertFalse(chart.x_axis.delete)
                    for series in chart.series:
                        categories = series.cat.multiLvlStrRef
                        self.assertEqual(categories.f, f"'{sheet.title}'!{cells}")
                        self.assertEqual([point.v for point in categories.multiLvlStrCache.lvl[0].pt],
                                         ['10', '17', '23'] * 2)
                        self.assertTrue(series.val.numRef.f.startswith(f"'{sheet.title}'!"))
            for sheet in book:
                for chart in sheet._charts:
                    if chart.x_axis.delete or any(s.cat and s.cat.multiLvlStrRef for s in chart.series):
                        self.assertIsNone(chart.x_axis.majorTickMark)
                    else:
                        self.assertEqual(chart.x_axis.majorTickMark, 'out')
                    self.assertEqual(chart.y_axis.majorTickMark, 'out')
                if sheet.title.startswith('Match '):
                    for chart in sheet._charts[2:]:
                        self.assertAlmostEqual(chart.y_axis.scaling.min, -chart.y_axis.scaling.max)
            self.assertAlmostEqual(original._charts[1].anchor.ext.cx / 360000, 25)
            self.assertEqual(group._charts[1].anchor.ext.cx,
                             group._charts[2].anchor.ext.cx)
            self.assertEqual(wafer._charts[1].anchor.ext.cx,
                             wafer._charts[2].anchor.ext.cx)
            self.assertGreaterEqual(group._charts[1].anchor.ext.cx,
                                    original._charts[1].anchor.ext.cx)
            self.assertGreaterEqual(wafer._charts[1].anchor.ext.cx,
                                    original._charts[1].anchor.ext.cx)
            points, = original._charts[0].series
            self.assertIsNotNone(points.trendline)
            self.assertTrue(points.xVal.numRef.f.startswith("'Match Original (WO Card)'!"))
            self.assertFalse(any(d.hidden for d in original.row_dimensions.values()))

    def test_single_wafer_metrics_exposes_the_plotted_row_number(self):
        self.window.results_tabs.setCurrentIndex(1)
        fixtures.APP.processEvents()
        group = self.window.plot_groups['CD']
        frame = group['wafer_model'].frame
        self.assertIn('Row', frame)
        self.assertEqual(frame['Row'].tolist(), list(range(1, len(frame) + 1)))

    def test_fullmap_software_images_have_fixed_physical_height(self):
        buffer = BytesIO()
        Image.new('RGB', (640, 320), 'white').save(buffer, format='PNG')
        contents = buffer.getvalue()
        book = Workbook()
        write_fullmap(book.active, self.raw, ['CD'], pictures=[
            ('Wafer Map CD', contents, ''), ('Radius CD', contents, '')])
        self.assertEqual(len(book.active._images), 2)
        heights = [picture.height for picture in book.active._images]
        for height, expected in zip(heights, (8, 8)):
            self.assertAlmostEqual(height, expected * 96 / 2.54)
        self.assertTrue(all(picture.width <= 72 * 96 / 2.54 for picture in book.active._images))
        self.assertNotEqual(book.active._images[0].anchor, book.active._images[1].anchor)

    def test_dynamic_raw_pivots_parameter_charts_and_summary_share_one_sheet(self):
        from metrology_app.dynamic import dynamic_pivot, prepare_dynamic_frame
        from metrology_app.analysis_export import _series
        raw = pd.DataFrame({'Wafer ID': ['W1'] * 6, 'Die Seq': [1, 2] * 3,
            'DP': ['1.000', '2.000', '3.000', '4.000', '5.000', '6.000'],
            'EW': ['2.000', '3.000', '3.000', '4.000', '4.000', '5.000']})
        prepared = prepare_dynamic_frame(raw)
        frames, plots = {'Data': raw}, []
        for parameter in ('DP', 'EW'):
            pivot = dynamic_pivot(prepared, parameter)
            frames[f'Pivot {parameter}'] = pivot.reset_index()
            plots.append({'sheet': 'Dynamic', 'title': parameter + ' 3 Sigma', 'kind': 'bar',
                'x': 'Die Seq', 'y': '3 Sigma', 'series': [
                    _series(parameter, list(pivot.columns), pivot.loc['3 Sigma'].to_numpy(float))]})
        with tempfile.TemporaryDirectory() as folder:
            for native in (True, False):
                book = Workbook()
                book.remove(book.active)
                append_report(book, set(), {'frames': frames, 'plots': plots, 'pictures': [],
                    'suffix': '', 'kind': 'dynamic', 'pivot_sources': {
                        parameter: {(i // 2, i % 2): (i + 1, raw.columns.get_loc(parameter)) for i in range(6)}
                        for parameter in ('DP', 'EW')}}, native=native)
                self.assertEqual(book.sheetnames, ['Dynamic'])
                sheet = book['Dynamic']
                self.assertEqual(sheet['C2'].value, '1.000')
                panels = sheet._charts if native else sheet._images
                self.assertEqual(len(panels), 3)
                for panel in panels:
                    width = panel.width if native else panel.width * 2.54 / 96
                    self.assertAlmostEqual(width, 18, places=2)
                formulas = [cell.value for cells in sheet for cell in cells if cell.data_type == 'f']
                self.assertIn('=IFERROR(VALUE(C2&""),"")', formulas)
                self.assertTrue(any('3*STDEV(' in formula for formula in formulas))
                anchors = [panel.anchor for panel in panels]
                self.assertNotEqual(anchors[0], anchors[1])
                path = Path(folder) / f'dynamic-{native}.xlsx'
                book.save(path)
                self.assertEqual(load_workbook(path).sheetnames, ['Dynamic'])

    def test_nearly_equal_sigma_values_use_zero_based_bar_tick_spacing(self):
        from openpyxl.chart import BarChart
        from metrology_app.excel_export import chart_limits
        from metrology_app.analysis_export import plot_figure, _series
        values = [.03, .030000000000001]
        chart = BarChart()
        chart_limits(chart, values, bars=True)
        self.assertEqual(chart.y_axis.scaling.min, 0)
        self.assertLess(chart.y_axis.scaling.max / chart.y_axis.majorUnit, 20)
        figure = plot_figure({'title': '3 Sigma', 'kind': 'bar', 'x': 'Die Seq', 'y': '3 Sigma',
            'series': [_series('DP', [1, 2], values)]})
        try:
            figure.canvas.draw()
            self.assertLess(len(figure.axes[0].get_yticks()), 20)
        finally:
            figure.clear()

    def test_dynamic_export_keeps_selected_second_sets_exact_source_cells(self):
        from metrology_app.dynamic_window import DynamicWindow
        from metrology_app.analysis_export import capture_window
        from openpyxl.utils import get_column_letter
        window = DynamicWindow()
        try:
            window.set_table(pd.DataFrame({'Wafer ID': ['W1'] * 6 + ['W2'] * 6,
                'Die Seq': ['01', '02'] * 6,
                'DP': ['10', '20', '12', '22', '14', '24', '100', '200', '120', '220', '140', '240']}), 'QA')
            fixtures.APP.processEvents()
            window.refresh_timer.stop()
            raw = window.model.document_frame()
            window.dynamic_page.set_input(raw, {'metrics': ['DP'], 'wafers': ['second'],
                'groups': {'second': list(range(6, 12))}})
            report = capture_window(window)
            book = Workbook()
            book.remove(book.active)
            append_report(book, set(), report)
            sheet = book['Dynamic']
            column = get_column_letter(raw.columns.get_loc('DP') + 1)
            formula = f'=IFERROR(VALUE({column}8&""),"")'
            self.assertEqual(float(report['frames']['Pivot DP'].iloc[0, 1]), 100)
            formulas = [cell.value for row in sheet for cell in row if cell.data_type == 'f']
            self.assertIn(formula, formulas)
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()
            fixtures.APP.processEvents()

    def test_dynamic_source_derived_labels_starting_with_equals_remain_literal(self):
        from metrology_app.dynamic import dynamic_pivot, prepare_dynamic_frame
        raw = pd.DataFrame({'Die Seq': ['=1+1', '02'] * 3, '=DP': range(6)})
        pivot = dynamic_pivot(prepare_dynamic_frame(raw), '=DP').reset_index()
        book = Workbook()
        book.remove(book.active)
        append_report(book, set(), {'frames': {'Data': raw, 'Pivot =DP': pivot},
            'plots': [], 'pictures': [], 'suffix': '', 'kind': 'dynamic'})
        for label in ('=1+1', '=DP'):
            cells = [cell for row in book.active for cell in row if cell.value == label]
            self.assertGreater(len(cells), 1)
            self.assertTrue(all(cell.data_type == 's' for cell in cells))

    def test_native_category_labels_do_not_duplicate_as_chart_shapes(self):
        from zipfile import ZipFile
        from xml.etree import ElementTree as ET
        from metrology_app.excel_export import write_workbook

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'captions.xlsx'
            write_workbook(path, **self.window.excel_export_snapshot(),
                           selected_sheets=['Match Group (WO Card)'])
            with ZipFile(path) as archive:
                names = [name for name in archive.namelist() if name.startswith('xl/drawings/identity-')]
                self.assertTrue(names)
                ns = {'cdr': 'http://schemas.openxmlformats.org/drawingml/2006/chartDrawing',
                      'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
                dividers = []
                for name in names:
                    root = ET.fromstring(archive.read(name))
                    self.assertFalse(root.findall('.//cdr:sp[@textlink]', ns))
                    dividers.extend(root.findall('.//a:prstDash[@val="dash"]', ns))
                self.assertTrue(dividers)

    def test_native_caption_write_failure_or_cancellation_keeps_previous_report(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'existing.xlsx'
            self.window.export_excel(path)
            previous = path.read_bytes()
            for error in (OSError('drawing write failed'), InterruptedError('Export cancelled')):
                with self.subTest(error=type(error).__name__):
                    with patch('metrology_app.native_chart_labels._drawing', side_effect=error):
                        with self.assertRaises(type(error)):
                            self.window.export_excel(path)
                    self.assertEqual(path.read_bytes(), previous)
                    self.assertEqual(list(Path(folder).glob('.export-*')), [])

    def test_short_neighboring_groups_keep_all_names_in_the_excel_category_level(self):
        flags = [0] * 20 + [1] * 3 + [2] * 2 + [3]
        names = ['Old MM1', 'Old MM2', 'New MM1', "New MM2's long name"]
        self.window.set_reference_frame(pd.DataFrame({'CD Reference': [2 * i + 1 for i in range(26)]}))
        self.window.set_raw_frame(pd.DataFrame({'Wafer ID': ['W1'] * 26, 'Die Seq': range(26), 'CD': range(26)}))
        configure_match_fixture(self.window)
        self.window.group_controls.restore({'enabled': True, 'head_names': {str(i): name for i, name in enumerate(names)}},
            pd.DataFrame({'TestFlag': flags}))
        self.window.group_controls.apply_button.click()
        with tempfile.TemporaryDirectory() as folder:
            path = self.window.export_excel(Path(folder) / 'short-groups.xlsx')
            book = load_workbook(path)
            try:
                level = book['Match Group (WO Card)']._charts[1].series[0].cat.multiLvlStrRef.multiLvlStrCache.lvl[-1]
                self.assertEqual([point.v for point in level.pt], names)
                self.assertEqual([point.idx for point in level.pt], [0, 20, 23, 25])
            finally:
                book.close()
