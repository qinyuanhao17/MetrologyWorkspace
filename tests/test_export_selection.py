"""Selectable report outputs keep their editable calculation dependencies."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import time
import unittest

import pandas as pd
from PIL import Image
from openpyxl import Workbook, load_workbook
from openpyxl.utils.units import cm_to_EMU, pixels_to_EMU
from PyQt6.QtCore import QCoreApplication, QPoint, QPointF, Qt, QTimer
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialogButtonBox

from metrology_app.excel_export import report_sequence_layout, write_fullmap, write_workbook
from metrology_app.export_preview import PreviewChart, preview_charts
from metrology_app.export_sheet_dialog import ExportSheetDialog
from metrology_app.export_sheets import export_sheet_contents, export_sheet_names, select_export_sheets
from tests.match_fixtures import configure_match_fixture
from tests import test_excel_export as fixtures


class ExportSelectionTests(unittest.TestCase):
    tearDown = fixtures.ExcelExportTests.tearDown

    def setUp(self):
        self.window = fixtures.MatchingWindow()
        self.window.set_reference_frame(pd.DataFrame({'CD Reference': [3., 5., 7., 9.]}))
        self.window.set_raw_frame(pd.DataFrame({'Wafer ID': ['W1', 'W1', 'W2', 'W2'],
                                               'Die Seq': ['001', '002'] * 2, 'CD': ['1.000', '2.000', '3.000', '4.000']}))
        configure_match_fixture(self.window)
        self.window.group_controls.restore({'enabled': True, 'head_names': {'0': 'POR', '1': 'New'}},
                                           pd.DataFrame({'TestFlag': [0, 0, 1, 1]}))
        self.window.group_controls.apply_button.click()
        self.window.run_analysis()

    def test_manifest_matches_actual_visible_outputs_with_group_names_and_suffixes(self):
        snapshot = self.window.excel_export_snapshot()
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'manifest.xlsx'
            write_workbook(path, **snapshot)
            book = load_workbook(path)
            try:
                self.assertEqual(export_sheet_names(snapshot, matching=True),
                                 [sheet.title for sheet in book if sheet.sheet_state == 'visible'])
            finally:
                book.close()

    def test_clicking_sheet_limits_preview_without_changing_export_checkboxes(self):
        snapshot = self.window.excel_export_snapshot()
        _workbook, _result, raw, _frames = snapshot['stages'][0]
        with BytesIO() as buffer:
            Image.new('RGB', (24, 24), 'blue').save(buffer, format='PNG')
            png = buffer.getvalue()
        snapshot['reports'] = [('Wafer Map / Radius 1 ', {
            'scope': 'map.preview', 'suffix': ' (WO Card)', 'frames': {'Data': raw},
            'plots': [], 'pictures': [('Wafer Map', png, ''), ('Radius', png, '')],
        })]
        snapshot['extra_frames'] = [('Notes', pd.DataFrame({'Note': ['Data only']}))]
        sheets = export_sheet_contents(snapshot, matching=True)
        names = list(sheets)
        dialog = ExportSheetDialog(names, charts=preview_charts(sheets))
        try:
            dialog.show()
            def click(name):
                row = names.index(name)
                item = dialog.sheets.item(row)
                point = dialog.sheets.visualItemRect(item).center()
                QTest.mouseClick(dialog.sheets.viewport(), Qt.MouseButton.LeftButton, pos=point)
                return [panel.chart.label for panel in dialog.sheet_preview.panels]

            self.assertEqual(click('Match Wafer (WO Card)'), ['CD · Trend', 'CD · Bias', 'CD · Match'])
            self.assertEqual(click('Match POR (WO Card)'), ['CD · Trend', 'CD · Bias', 'CD · Match'])
            trend, bias, match = dialog.sheet_preview.panels
            host = dialog.sheet_preview.widget()
            self.assertLess(match.mapTo(host, QPoint()).x(), trend.mapTo(host, QPoint()).x())
            self.assertEqual(match.mapTo(host, QPoint()).y(), trend.mapTo(host, QPoint()).y())
            self.assertGreater(bias.mapTo(host, QPoint()).y(), trend.mapTo(host, QPoint()).y())
            self.assertEqual(click('RSQ (WO Card)'), ['CD R² by Wafer'])
            self.assertEqual(click('FullMap (WO Card)'), ['Wafer Map', 'Radius'])
            self.assertEqual(click('Notes'), [])
            self.assertFalse(dialog.sheet_preview.panels)
            self.assertEqual(dialog.selected_sheets(), names)
        finally:
            dialog.deleteLater()

    def test_select_all_ungrouped_sheets_accepts_original_without_footer_captions(self):
        self.window.group_controls.enabled.setChecked(False)
        self.window.group_controls.apply_button.click()
        snapshot = self.window.excel_export_snapshot()
        names = export_sheet_names(snapshot, matching=True)
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'all.xlsx'
            write_workbook(path, **snapshot, selected_sheets=names)
            book = load_workbook(path)
            try:
                self.assertEqual([sheet.title for sheet in book if sheet.sheet_state == 'visible'], names)
                self.assertEqual(len(book['Match Original (WO Card)']._charts), 3)
            finally:
                book.close()

    def test_selected_wafer_keeps_required_original_and_card_sources_hidden(self):
        snapshot = self.window.excel_export_snapshot()
        for native in (True, False):
            with self.subTest(native=native), TemporaryDirectory() as folder:
                path = Path(folder) / 'selected.xlsx'
                write_workbook(path, **snapshot, native=native, selected_sheets=['Match Wafer (WO Card)'])
                book = load_workbook(path)
                try:
                    self.assertEqual([sheet.title for sheet in book if sheet.sheet_state == 'visible'], ['Match Wafer (WO Card)'])
                    self.assertEqual(book.active.title, 'Match Wafer (WO Card)')
                    self.assertEqual(set(book.sheetnames), {'Match Wafer (WO Card)', 'Match Original (WO Card)'})
                    original = book['Match Original (WO Card)']
                    self.assertEqual(original.sheet_state, 'hidden')
                    self.assertEqual((len(original._charts), len(original._images)), (0, 0))
                    self.assertEqual(fixtures.source_literal(fixtures.source_cell(original, 'CD', 2)), '1.000')
                    self.assertIn("'Match Original (WO Card)'!", book['Match Wafer (WO Card)']['D4'].value)
                    self.assertEqual(len(book.active._charts if native else book.active._images), 3)
                finally:
                    book.close()

    def test_rsq_only_keeps_original_as_its_formula_source(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'rsq.xlsx'
            write_workbook(path, **self.window.excel_export_snapshot(), selected_sheets=['RSQ (WO Card)'])
            book = load_workbook(path)
            try:
                original = 'Match Original (WO Card)'
                self.assertEqual(book.sheetnames, [original, 'RSQ (WO Card)'])
                self.assertEqual(book[original].sheet_state, 'hidden')
                self.assertEqual(book.active['D2'].value, f"=RSQ('{original}'!$F$4:$F$5,'{original}'!$D$4:$D$5)")
            finally:
                book.close()

    def test_wafer_mean_sigma_exports_numbered_statistics_and_four_plots(self):
        self.window.set_wafer_statistics_plot_type('line')
        snapshot = self.window.excel_export_snapshot()
        title = 'Wafer Mean Sigma (WO Card)'
        contents = export_sheet_contents(snapshot, matching=True)
        self.assertIn(title, contents)
        with TemporaryDirectory() as folder:
            for native in (True, False):
                with self.subTest(native=native):
                    charts = preview_charts(contents, native=native)[title]
                    self.assertEqual([chart.label for chart in charts], [
                        'CD · Wafer Mean', 'CD · Wafer Sigma',
                        'CD · Wafer Mean Bias', 'CD · Wafer Sigma Bias',
                    ])
                    path = Path(folder) / f'wafer-statistics-{native}.xlsx'
                    plot = charts[0].render(30.)
                    self.assertEqual(plot['width_cm'], 30.)
                    self.assertEqual(plot['x_tick_labels'], ['1', '2'])
                    self.assertEqual([series['data']['Y'].iloc[0] for series in plot['series']], [4., 1.5])
                    write_workbook(path, **snapshot, native=native, selected_sheets=[title], trend_width_cm=30.)
                    book = load_workbook(path)
                    try:
                        original = 'Match Original (WO Card)'
                        self.assertEqual(book.sheetnames, [original, title])
                        self.assertEqual(book[original].sheet_state, 'hidden')
                        sheet = book[title]
                        self.assertEqual(sheet.freeze_panes, 'A2')
                        self.assertEqual([cell.value for cell in sheet[1][:3]], ['Row', 'Wafer', 'Group'])
                        self.assertEqual((sheet['A2'].value, sheet['A3'].value), (1, 2))
                        ref, raw = f"'{original}'!$F$4:$F$5", f"'{original}'!$D$4:$D$5"
                        self.assertEqual([cell.value for cell in sheet[2][3:9]], [
                            f'=AVERAGE({ref})', f'=AVERAGE({raw})', f'=_xlfn.STDEV.P({ref})',
                            f'=_xlfn.STDEV.P({raw})', '=E2-D2', '=G2-F2',
                        ])
                        drawings = sheet._charts if native else sheet._images
                        self.assertEqual(len(drawings), 4)
                        self.assertAlmostEqual(drawings[0].anchor.ext.cx, cm_to_EMU(30.), delta=pixels_to_EMU(1))
                        mean, sigma, mean_bias, sigma_bias = [drawing.anchor for drawing in drawings]
                        self.assertEqual(mean.pos.y, sigma.pos.y)
                        self.assertEqual(mean_bias.pos.y, sigma_bias.pos.y)
                        self.assertEqual(mean.pos.x, mean_bias.pos.x)
                        self.assertEqual(sigma.pos.x, sigma_bias.pos.x)
                        self.assertAlmostEqual(sigma.pos.x - (mean.pos.x + mean.ext.cx), cm_to_EMU(1.), delta=1)
                        self.assertAlmostEqual(mean_bias.pos.y - (mean.pos.y + mean.ext.cy), cm_to_EMU(.5), delta=1)
                        if native:
                            from openpyxl.chart import LineChart
                            self.assertIsInstance(sheet._charts[0], LineChart)
                            self.assertEqual(sheet._charts[0].series[0].cat.numRef.f, f"'{title}'!$A$2:$A$3")
                            self.assertEqual(sheet._charts[0].x_axis.tickLblSkip, 1)
                    finally:
                        book.close()

    def test_wafer_mean_sigma_draws_group_captions_with_all_wafer_numbers(self):
        from xml.etree import ElementTree as ET
        from zipfile import ZipFile

        from metrology_app.analysis_export import plot_figure
        from metrology_app.export_figure_view import plot_coordinates

        self.window.group_controls.restore({
            'enabled': True, 'head_names': {'0': 'POR', '1': 'New'},
            'group_order': ['All:1', 'All:0'], 'trend_order': 'groups',
        }, pd.DataFrame({'TestFlag': [0, 0, 1, 1]}))
        self.window.group_controls.apply_button.click()
        snapshot = self.window.excel_export_snapshot()
        title = 'Wafer Mean Sigma (WO Card)'
        contents = export_sheet_contents(snapshot, matching=True)
        spec = preview_charts(contents)[title][0].render(None)
        self.assertEqual([item['text'] for item in spec['sequence']['captions']], ['New', 'POR'])
        self.assertEqual([label for _, label in plot_coordinates(spec)[1]], ['1', '2'])
        figure = plot_figure(spec)
        self.assertEqual([item.get_text() for item in figure.axes[0].texts], ['New', 'POR'])
        self.assertEqual([item.get_text() for item in figure.axes[0].get_xticklabels()], ['1', '2'])
        figure.clear()
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'group-statistics.xlsx'
            write_workbook(path, **snapshot, selected_sheets=[title])
            book = load_workbook(path)
            try:
                self.assertEqual([book[title][cell].value for cell in ('C2', 'C3')], ['New', 'POR'])
                for chart in book[title]._charts:
                    self.assertIn(f"'{title}'!$A$2:$A$3", chart.series[0].cat.numRef.f)
                    self.assertEqual(chart.x_axis.tickLblSkip, 1)
            finally:
                book.close()
            with ZipFile(path) as report:
                ns = {'s': 'http://schemas.openxmlformats.org/drawingml/2006/chartDrawing',
                      'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
                drawings = [ET.fromstring(report.read(name)) for name in report.namelist()
                            if name.startswith('xl/drawings/identity-')]
                self.assertEqual(len(drawings), 4)
                for drawing in drawings:
                    self.assertEqual([item.text for item in drawing.findall('.//a:t', ns) if item.text in ('New', 'POR')],
                                     ['New', 'POR'])
                    names = [item.get('name') for item in drawing.findall('.//s:cNvPr', ns)]
                    self.assertEqual(sum(name.startswith('Group plot divider ') for name in names), 1)

    def test_one_wafer_uses_narrow_bars_and_one_row_title_in_export(self):
        from xml.etree import ElementTree as ET
        from zipfile import ZipFile

        from openpyxl.utils.cell import range_boundaries
        from metrology_app.analysis_export import plot_figure
        from metrology_app.export_figure_view import plot_coordinates

        self.window.set_raw_frame(pd.DataFrame({'Wafer ID': ['W1'] * 4, 'Die Seq': [1, 2, 3, 4],
                                               'TestFlag': [0] * 4, 'CD': [1., 2., 3., 4.]}))
        configure_match_fixture(self.window)
        self.window.set_wafer_statistics_plot_type('bar')
        snapshot = self.window.excel_export_snapshot()
        title = 'Wafer Mean Sigma (WO Card)'
        preview = preview_charts(export_sheet_contents(snapshot, matching=True), native=True)[title][0]
        with TemporaryDirectory() as folder:
            for width in (25., 80.):
                with self.subTest(width=width):
                    path = Path(folder) / f'wafer-{width}.xlsx'
                    write_workbook(path, **snapshot, selected_sheets=[title], trend_width_cm=width)
                    book = load_workbook(path)
                    try:
                        chart = book[title]._charts[0]
                        self.assertIsNone(chart.x_axis.title)
                        series = chart.series[0]
                        ranges = series.val.numRef.f.strip('()').split(',')
                        self.assertIn(f"'{title}'!$D$2", ranges)
                        slots = sum(last_row - first_row + 1 for _, first_row, _, last_row in (
                            range_boundaries(area.rsplit('!', 1)[1]) for area in ranges))
                        plot_px = chart.anchor.ext.cx / pixels_to_EMU(1) * chart.layout.manualLayout.w
                        bar_px = plot_px / slots / (2 - chart.overlap / 100 + chart.gapWidth / 100)
                        self.assertAlmostEqual(bar_px, 20, delta=1)
                        spec = preview.render(width)
                        bars, labels, (low, high) = plot_coordinates(spec)
                        self.assertEqual(labels, [(0, '1')])
                        self.assertAlmostEqual((bars[0][1][0] + bars[1][1][0]) / 2, (low + high) / 2)
                        self.assertAlmostEqual(spec['bar_width'] * plot_px / (high - low), bar_px)
                        figure = plot_figure(spec)
                        try:
                            axis = figure.axes[0]
                            self.assertEqual(axis.get_xlabel(), 'Row')
                            self.assertEqual([label.get_text() for label in axis.get_xticklabels()], ['1'])
                            image_bar_px = axis.patches[0].get_width() * axis.bbox.width * 96 / figure.dpi / (high - low)
                            self.assertAlmostEqual(image_bar_px, bar_px)
                        finally:
                            figure.clear()
                    finally:
                        book.close()
                    with ZipFile(path) as archive:
                        text_nodes = ET.fromstring(archive.read('xl/drawings/identity-1.xml')).findall(
                            './/{http://schemas.openxmlformats.org/drawingml/2006/main}t')
                        labels = [node.text for node in text_nodes]
                        self.assertEqual(labels.count('Row'), 1)
                        self.assertEqual(labels.count('1'), 1)

    def test_wafer_statistics_bar_keeps_every_row_number_and_links_scattered_original_rows(self):
        from openpyxl.chart import BarChart
        from openpyxl.utils.cell import range_boundaries
        from xml.etree import ElementTree as ET
        from zipfile import ZipFile

        from metrology_app.export_figure_view import plot_coordinates

        count = 60
        self.window.set_reference_frame(pd.DataFrame({'CD Reference': [3.] * count + [7.] * count}))
        self.window.set_raw_frame(pd.DataFrame({
            'Wafer ID': [f'W{i + 1}' for i in range(count)] * 2,
            'Die Seq': ['1'] * count + ['2'] * count, 'CD': [1.] * count + [4.] * count,
        }))
        configure_match_fixture(self.window)
        self.window.set_wafer_statistics_plot_type('bar')
        self.window.set_wafer_statistics_zoom_bar_y_axis(True)
        snapshot = self.window.excel_export_snapshot()
        title = 'Wafer Mean Sigma (WO Card)'
        chart = preview_charts(export_sheet_contents(snapshot, matching=True))[title][0]
        spec = chart.render(25.)
        self.assertEqual(spec['x_tick_labels'], [str(row) for row in range(1, count + 1)])
        bars = plot_coordinates(spec)[0]
        self.assertGreater(bars[1][1][0] - bars[0][1][0], spec['bar_width'])
        self.assertGreater(spec['width_cm'], 25.)
        self.assertGreater(spec['y_limits'][0], 0.)
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'scattered.xlsx'
            write_workbook(path, **snapshot, selected_sheets=[title, 'RSQ (WO Card)'], trend_width_cm=25.)
            book = load_workbook(path)
            try:
                original = book['Match Original (WO Card)']
                sheet = book[title]
                chart = sheet._charts[0]
                self.assertIsInstance(chart, BarChart)
                self.assertEqual(chart.grouping, 'clustered')
                self.assertLess(chart.overlap, 0)
                self.assertEqual([item.graphicalProperties.solidFill.srgbClr for item in chart.series],
                                 ['ED7D31', '5B9BD5'])
                self.assertTrue(all(item.graphicalProperties.line.noFill for item in chart.series))
                self.assertEqual(chart.x_axis.tickLblSkip, 1)
                self.assertEqual(chart.series[0].cat.numRef.f, f"'{title}'!$A$2:$A${count + 1}")
                self.assertAlmostEqual(chart.anchor.ext.cx, cm_to_EMU(spec['width_cm']), delta=pixels_to_EMU(1))
                ref_range = sheet['D2'].value.removeprefix('=AVERAGE(').removesuffix(')')
                ref_column, first, _, last = range_boundaries(ref_range.rsplit('!', 1)[1])
                self.assertEqual(last - first + 1, 2)
                ref_letter = next(cell.column_letter for cell in original[3] if cell.value == 'KLA')
                self.assertEqual([original.cell(row, ref_column).value for row in range(first, last + 1)],
                                 [f'=${ref_letter}$4', f'=${ref_letter}${count + 4}'])
                self.assertTrue(book['RSQ (WO Card)']['D2'].value.startswith(f'=RSQ({ref_range},'))
            finally:
                book.close()
            with ZipFile(path) as report:
                ns = {'s': 'http://schemas.openxmlformats.org/drawingml/2006/chartDrawing',
                      'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
                drawings = [name for name in report.namelist() if name.startswith('xl/drawings/identity-')]
                self.assertEqual(len(drawings), 4)
                for name in drawings:
                    drawing = ET.fromstring(report.read(name))
                    labels = [shape.find('.//a:t', ns).text for shape in drawing.findall('.//s:sp', ns)
                              if shape.find('s:nvSpPr/s:cNvPr', ns).get('name').startswith('Row tick ')]
                    self.assertEqual(labels, [str(row) for row in range(1, count + 1)])

    def test_rsq_preview_and_exports_keep_compact_width_with_many_wafers(self):
        wafers = 256
        self.window.set_reference_frame(pd.DataFrame({'CD Reference': [3., 5.] * wafers}))
        self.window.set_raw_frame(pd.DataFrame({
            'Wafer ID': [f'W{index}' for index in range(wafers) for _ in range(2)],
            'Die Seq': ['001', '002'] * wafers, 'CD': [1., 2.] * wafers,
        }))
        snapshot = self.window.excel_export_snapshot()
        sheet_name = 'RSQ (WO Card)'
        contents = export_sheet_contents(snapshot, matching=True)
        with TemporaryDirectory() as folder:
            for native in (True, False):
                with self.subTest(native=native):
                    charts = preview_charts(contents, native=native)
                    dialog = ExportSheetDialog([sheet_name], charts=charts)
                    try:
                        dialog.refresh_preview()
                        dialog.sheet_preview.load_next_visible()
                        preview = dialog.sheet_preview.panels[0]
                        self.assertEqual(preview.width_cm, 18.)
                        self.assertEqual(preview.height(), round((12. if native else 16.5) * 96 / 2.54))
                    finally:
                        dialog.deleteLater()
                    path = Path(folder) / f'rsq-{native}.xlsx'
                    write_workbook(path, **snapshot, native=native, selected_sheets=[sheet_name])
                    book = load_workbook(path)
                    try:
                        sheet = book[sheet_name]
                        drawing = (sheet._charts if native else sheet._images)[0]
                        self.assertAlmostEqual(drawing.anchor.ext.cx, cm_to_EMU(18), delta=pixels_to_EMU(1))
                        self.assertAlmostEqual(drawing.anchor.ext.cy, cm_to_EMU(12 if native else 16.5),
                                               delta=pixels_to_EMU(1))
                        self.assertEqual(sheet.cell(wafers + 1, 1).value, wafers)
                    finally:
                        book.close()

    def test_preview_width_is_applied_to_exported_match_trend_and_bias(self):
        from metrology_app.excel_export import MATCH_WIDTH_CM
        snapshot = self.window.excel_export_snapshot()
        width = 47
        match_width = 22
        for native in (True, False):
            with self.subTest(native=native), TemporaryDirectory() as folder:
                charts = preview_charts(export_sheet_contents(snapshot, matching=True), native=native)
                dialog = ExportSheetDialog(['Match Original (WO Card)', 'Match Wafer (WO Card)'], charts=charts)
                try:
                    self.assertIsNone(dialog.trend_width())
                    self.assertIsNone(dialog.match_width())
                    self.assertEqual(dialog.width_cm.maximum(), 3000)
                    dialog.refresh_preview()
                    dialog.sheet_preview.load_next_visible()
                    self.assertIsNotNone(dialog.sheet_preview.panels[0].view)
                    self.assertEqual([panel.width_cm for panel in dialog.sheet_preview.panels if panel.chart.is_match],
                                     [MATCH_WIDTH_CM])
                    dialog.custom_width.setChecked(True)
                    dialog.width_cm.setValue(width)
                    dialog.custom_match_width.setChecked(True)
                    dialog.match_width_cm.setValue(match_width)
                    dialog.refresh_preview()
                    dialog.sheet_preview.load_next_visible()
                    dialog.sheet_preview.load_next_visible()
                    self.assertTrue(all(panel.width_cm == width for panel in dialog.sheet_preview.panels
                                        if panel.chart.resizable))
                    match_panel, = [panel for panel in dialog.sheet_preview.panels if panel.chart.is_match]
                    self.assertEqual(match_panel.plot_data['width_cm'], match_width)
                    self.assertTrue(all(panel.height() == round(11 * 96 / 2.54)
                                        for panel in dialog.sheet_preview.panels))
                    path = Path(folder) / 'resized.xlsx'
                    write_workbook(path, **snapshot, native=native, selected_sheets=dialog.selected_sheets(),
                                   trend_width_cm=dialog.trend_width(), match_width_cm=dialog.match_width())
                    book = load_workbook(path)
                    try:
                        for name in dialog.selected_sheets():
                            sheet = book[name]
                            panels = sheet._charts if native else sheet._images
                            actual = [panel.anchor.ext.cx for panel in panels]
                            expected = [cm_to_EMU(value) if native else pixels_to_EMU(round(value * 96 / 2.54))
                                        for value in (match_width, width, width)]
                            for left, right in zip(actual, expected, strict=True):
                                self.assertAlmostEqual(left, right, delta=pixels_to_EMU(1))
                            self.assertAlmostEqual(panels[1].anchor.pos.x - panels[0].anchor.pos.x,
                                                   cm_to_EMU(match_width + 1), delta=pixels_to_EMU(1))
                    finally:
                        book.close()
                finally:
                    dialog.deleteLater()

    def test_default_trend_preview_dimensions_match_excel_chart_at_100_percent(self):
        snapshot = self.window.excel_export_snapshot()
        contents = export_sheet_contents(snapshot, matching=True)
        names = ['Match Original (WO Card)', 'Match Group show Wafer(WO Card)']
        for native in (True, False):
            with self.subTest(native=native), TemporaryDirectory() as folder:
                path = Path(folder) / 'default-size.xlsx'
                write_workbook(path, **snapshot, native=native, selected_sheets=names)
                book = load_workbook(path)
                dialog = ExportSheetDialog(names, charts=preview_charts(contents, native=native))
                try:
                    for row, name in enumerate(names):
                        dialog.sheets.setCurrentRow(row)
                        preview = dialog.sheet_preview
                        preview.load_next_visible()
                        panel = preview.panels[0]
                        self.assertIsNotNone(panel.view, panel.placeholder.text())
                        drawing = (book[name]._charts if native else book[name]._images)[1]
                        self.assertAlmostEqual(pixels_to_EMU(panel.width()), drawing.anchor.ext.cx,
                                               delta=pixels_to_EMU(1))
                        self.assertAlmostEqual(pixels_to_EMU(panel.height()), drawing.anchor.ext.cy,
                                               delta=pixels_to_EMU(1))
                finally:
                    dialog.close()
                    dialog.deleteLater()
                    book.close()

    def test_bias_percent_follows_wkb_and_can_be_overridden_for_this_export(self):
        from metrology_app.export_sheet_dialog import choose_export_sheets

        sheet_name = 'Match Original (WO Card)'
        for native in (True, False):
            for initial in (True, False):
                with self.subTest(native=native, initial=initial), TemporaryDirectory() as folder:
                    views = ('absolute', 'percent') if initial else ('absolute',)
                    self.window.percent_bias.setChecked(initial)
                    target = Path(folder) / 'bias.xlsx'
                    observed = []

                    def choose(owner, names, **options):
                        def configure():
                            dialog = owner.findChild(ExportSheetDialog)
                            if dialog is None:
                                return
                            expected = dialog.include_bias_percent()
                            before = any(panel.chart.bias_percent for panel in dialog.sheet_preview.panels)
                            dialog.bias_percent.setChecked(not initial)
                            after = any(panel.chart.bias_percent for panel in dialog.sheet_preview.panels)
                            observed.append((expected, before, after))
                            dialog.custom_match_width.setChecked(True)
                            dialog.match_width_cm.setValue(21)
                            dialog.accept()
                        QTimer.singleShot(0, configure)
                        return choose_export_sheets(owner, names, **options)

                    action = self.window.export_action if native else self.window.images_action
                    with patch('metrology_app.file_dialogs.choose_save_file', return_value=str(target)), \
                            patch('metrology_app.export_job.choose_export_sheets', side_effect=choose), \
                            patch('metrology_app.export_job.show_export_complete'), \
                            patch('metrology_app.export_job.QMessageBox.warning') as warning:
                        action.trigger()
                        deadline = time.monotonic() + 10
                        while self.window._excel_export_job is not None and time.monotonic() < deadline:
                            QTest.qWait(10)
                        self.assertIsNone(self.window._excel_export_job)
                        warning.assert_not_called()
                    self.assertEqual(observed, [(initial, initial, not initial)])
                    self.assertEqual(self.window.workbook.bias_views, views)
                    book = load_workbook(target)
                    try:
                        sheet = book[sheet_name]
                        panels = sheet._charts if native else sheet._images
                        self.assertEqual(len(panels), 3 if initial else 4)
                        self.assertAlmostEqual(panels[0].anchor.ext.cx, cm_to_EMU(21), delta=pixels_to_EMU(1))
                        if not initial:
                            bias, percent = (panel.anchor.pos for panel in panels[-2:])
                            self.assertEqual(percent.x, bias.x)
                            self.assertGreater(percent.y, bias.y)
                    finally:
                        book.close()

    def test_bias_percent_plot_frame_aligns_with_trend_and_bias_at_both_zoom_levels(self):
        self.window.set_reference_frame(pd.DataFrame({'CD Reference': [2.9998, 5.0001, 7.0002, 9.]}))
        self.window.set_raw_frame(self.window.raw_frame.assign(**{'Lot ID': 'LOT-01', 'PAD Name': 'ARRAY'}))
        self.window.run_analysis()
        sheet = 'Match Wafer (WO Card)'
        source = export_sheet_contents(self.window.excel_export_snapshot(), matching=True)
        for native in (True, False):
            with self.subTest(native=native):
                dialog = ExportSheetDialog([sheet], charts=preview_charts(source, native=native), bias_percent=False)
                try:
                    dialog.resize(1500, 1660)
                    dialog.show()
                    dialog.bias_percent.setChecked(True)
                    preview = dialog.sheet_preview
                    original_frames = None
                    for steps in (0, -4, 4):
                        with self.subTest(steps=steps):
                            if steps:
                                viewport = preview.viewport()
                                pos = viewport.rect().center()
                                event = QWheelEvent(QPointF(pos), QPointF(viewport.mapToGlobal(pos)),
                                                    QPoint(), QPoint(0, 120 * steps), Qt.MouseButton.NoButton,
                                                    Qt.KeyboardModifier.ControlModifier,
                                                    Qt.ScrollPhase.NoScrollPhase, False)
                                QCoreApplication.sendEvent(viewport, event)
                            panels = [panel for panel in preview.panels if panel.chart.resizable]
                            self.assertEqual(len(panels), 3)
                            deadline = time.monotonic() + 2
                            while any(panel.view is None for panel in panels) and time.monotonic() < deadline:
                                QTest.qWait(10)
                            QTest.qWait(30)
                            frames = []
                            for panel in panels:
                                self.assertIsNotNone(panel.view)
                                self.assertEqual(panel.height(), round(11 * 96 / 2.54))
                                plot = panel.view.plot
                                frame = plot.view_box.sceneBoundingRect()
                                origin = plot.mapTo(preview.widget(), QPoint())
                                frames.append(frame.translated(origin.x(), origin.y()))
                            for frame in frames[1:]:
                                self.assertAlmostEqual(frame.left(), frames[0].left(), delta=1.)
                                self.assertAlmostEqual(frame.right(), frames[0].right(), delta=1.)
                            if original_frames is None:
                                original_frames = frames
                            self.assertEqual(frames, original_frames)
                            factor = 1.2 ** -4 if steps == -4 else 1.
                            for frame in frames:
                                displayed = preview.mapFromScene(frame).boundingRect()
                                self.assertAlmostEqual(displayed.width(), frame.width() * factor, delta=2.)
                                self.assertAlmostEqual(displayed.height(), frame.height() * factor, delta=2.)
                finally:
                    dialog.close()
                    dialog.deleteLater()

    def test_invalid_or_empty_selection_never_replaces_previous_file(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'existing.xlsx'
            path.write_bytes(b'previous export')
            snapshot = self.window.excel_export_snapshot()
            for choice in ([], ['Unknown sheet']):
                with self.assertRaisesRegex(ValueError, 'at least one available'):
                    write_workbook(path, **snapshot, selected_sheets=choice)
                self.assertEqual(path.read_bytes(), b'previous export')

    def test_cancel_sheet_choice_preserves_existing_target_and_starts_no_writer(self):
        for action in (self.window.export_action, self.window.images_action):
            with TemporaryDirectory() as folder:
                path = Path(folder) / 'existing.xlsx'
                path.write_bytes(b'previous export')
                with patch('metrology_app.file_dialogs.choose_save_file', return_value=str(path)), \
                        patch('metrology_app.export_job.choose_export_sheets', return_value=None) as choose, \
                        patch('metrology_app.export_job.ExportJob.start') as start:
                    action.trigger()
                    deadline = time.monotonic() + 5
                    while self.window._excel_export_job is not None and time.monotonic() < deadline:
                        QTest.qWait(10)
                    self.assertIsNone(self.window._excel_export_job)
                    self.assertIn('Match Wafer (WO Card)', choose.call_args.args[1])
                    start.assert_not_called()
                self.assertEqual(path.read_bytes(), b'previous export')
                self.assertTrue(action.isEnabled())

    def test_owner_close_rejects_sheet_choice_without_waiting_or_writing(self):
        from metrology_app.export_sheet_dialog import choose_export_sheets
        fallback = QTimer()
        fallback.setSingleShot(True)
        timed_out = []
        def release_stuck_dialog():
            timed_out.append(True)
            for dialog in self.window.findChildren(ExportSheetDialog):
                dialog.reject()
        fallback.timeout.connect(release_stuck_dialog)
        def choose(owner, names, **options):
            QTimer.singleShot(0, owner.close)
            fallback.start(1000)
            return choose_export_sheets(owner, names, **options)
        self.window.document.force_close = True
        with TemporaryDirectory() as folder, \
                patch('metrology_app.file_dialogs.choose_save_file', return_value=str(Path(folder) / 'closed.xlsx')), \
                patch('metrology_app.export_job.choose_export_sheets', side_effect=choose), \
                patch('metrology_app.export_job.ExportJob.start') as start:
            try:
                self.window.export_action.trigger()
                deadline = time.monotonic() + 5
                while self.window._excel_export_job is not None and time.monotonic() < deadline:
                    QTest.qWait(10)
                self.assertEqual(timed_out, [])
                self.assertIsNone(self.window._excel_export_job)
                start.assert_not_called()
            finally:
                fallback.stop()


class ExportLayoutChoiceTests(unittest.TestCase):
    def test_dynamic_preview_shows_each_parameter_and_summary_side_by_side(self):
        from metrology_app.analysis_export import _series

        report = {'plots': [
            {'sheet': 'Dynamic', 'title': name, 'kind': 'bar', 'x': 'Die Seq', 'y': '3 Sigma',
             'series': [_series(name, ['D1', 'D2'], [1., 2.])]}
            for name in ('Alpha', 'Beta')
        ]}
        dialog = ExportSheetDialog(['Dynamic'], charts=preview_charts({'Dynamic': ('dynamic', report)}))
        try:
            dialog.show()
            dialog.sheet_preview.load_next_visible()
            dialog.sheet_preview.load_next_visible()
            first, second, summary = dialog.sheet_preview.panels
            host = dialog.sheet_preview.widget()
            self.assertGreater(summary.mapTo(host, QPoint()).x(), first.mapTo(host, QPoint()).x())
            self.assertGreater(second.mapTo(host, QPoint()).y(), first.mapTo(host, QPoint()).y())
            self.assertIsNotNone(first.view, first.placeholder.text())
            self.assertIsNotNone(summary.view, summary.placeholder.text())
            self.assertEqual(len(summary.view.plot.getPlotItem().legend.items), 2)
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_wide_preview_pans_and_zooms_pyqtgraph_without_rasterizing(self):
        from metrology_app.analysis_export import _series

        rows = list(range(7731))
        spec = {'title': 'Wide Trend', 'x': 'Die Seq', 'y': 'CD', 'width_cm': 3000,
                'series': [dict(_series('PMISH', rows, [row % 31 for row in rows]), color='B01638')]}
        chart = PreviewChart('Wide Trend', True, lambda _width: spec)
        dialog = ExportSheetDialog(['Trend'], charts={'Trend': [chart]})
        try:
            dialog.show()
            with patch('matplotlib.figure.Figure.__init__', side_effect=AssertionError('Raster preview used')):
                dialog.refresh_preview()
                dialog.sheet_preview.load_next_visible()
            panel = dialog.sheet_preview.panels[0]
            view = panel.view
            self.assertIsNotNone(view, panel.placeholder.text())
            fixtures.APP.processEvents()
            viewport = view.plot.viewport()
            scrollbar = dialog.sheet_preview.horizontalScrollBar()
            self.assertEqual(panel.width_cm, 3000)
            self.assertGreater(scrollbar.maximum(), 10000)
            self.assertGreaterEqual(view.plot.view_box.viewRange()[0][1], rows[-1])
            scrollbar.setValue(scrollbar.maximum())
            self.assertEqual(scrollbar.value(), scrollbar.maximum())
            fixtures.APP.processEvents()
            raster = dialog.sheet_preview.viewport().grab().toImage()
            self.assertTrue(any(
                (color := raster.pixelColor(x, y)).red() - color.green() > 32
                for y in range(raster.height()) for x in range(raster.width())),
                'The Trend curve should paint at the right end of the wide sheet.')
            center = viewport.rect().center()
            size = panel.size()
            self.assertAlmostEqual(panel.height(), panel.width() * panel.chart.height_cm / panel.width_cm,
                                   delta=1.)
            event = QWheelEvent(QPointF(center), QPointF(viewport.mapToGlobal(center)),
                                QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                                Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False)
            QCoreApplication.sendEvent(viewport, event)
            self.assertEqual(panel.size(), size)
            self.assertAlmostEqual(dialog.sheet_preview.transform().m11(), 1 / 1.2)
            self.assertAlmostEqual(dialog.sheet_preview.transform().m22(), 1 / 1.2)
            self.assertAlmostEqual(panel.height(), panel.width() * panel.chart.height_cm / panel.width_cm,
                                   delta=1.)
            self.assertEqual(panel.width_cm, 3000)
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_control_wheel_zooms_chart_preview_without_changing_export_width(self):
        with BytesIO() as buffer:
            Image.new('RGB', (480, 240), 'blue').save(buffer, format='PNG')
            png = buffer.getvalue()
        dialog = ExportSheetDialog(['Wafer Map'], charts=preview_charts({
            'Wafer Map': ('pictures', ([('Wafer Map', png, '')], {'Wafer Map': (3, 2)})),
        }))
        try:
            dialog.show()
            self.assertIsNone(dialog.image_dpi.currentData())
            dialog.image_dpi.setCurrentIndex(dialog.image_dpi.findData(600))
            self.assertEqual(dialog.image_dpi.currentData(), 600)
            dialog.refresh_preview()
            dialog.sheet_preview.load_next_visible()
            preview = dialog.sheet_preview.panels[0]
            self.assertEqual(preview.height(), round(3 * 8 * 96 / 2.54))
            viewport = dialog.sheet_preview.viewport()
            center = viewport.rect().center()

            def scroll(delta, modifiers):
                event = QWheelEvent(QPointF(center), QPointF(viewport.mapToGlobal(center)),
                                    QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                                    modifiers, Qt.ScrollPhase.NoScrollPhase, False)
                QCoreApplication.sendEvent(viewport, event)

            original = preview.size()
            scroll(120, Qt.KeyboardModifier.NoModifier)
            self.assertEqual(preview.size(), original)
            scroll(120, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(preview.size(), original)
            self.assertAlmostEqual(dialog.sheet_preview.transform().m11(), 1.2)
            self.assertAlmostEqual(dialog.sheet_preview.transform().m22(), 1.2)
            scroll(-120, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(preview.size(), original)
            self.assertIsNone(dialog.trend_width())
        finally:
            dialog.deleteLater()

    def test_child_export_carries_configured_width_from_dialog_to_both_writers(self):
        from metrology_app.analysis_export import _series
        from metrology_app.export_job import start_export
        report = {'frames': {}, 'suffix': '', 'pictures': [], 'plots': [
            {'sheet': 'Trend', 'title': 'CD', 'x': 'Die Seq', 'y': 'CD',
             'series': [_series('Raw', [1, 2, 3], [8, 9, 10])]}
        ]}
        child = fixtures.MainWindow()
        try:
            for native in (True, False):
                with self.subTest(native=native), TemporaryDirectory() as folder:
                    target = Path(folder) / 'trend.xlsx'
                    edited = []
                    from metrology_app.export_sheet_dialog import choose_export_sheets
                    def choose(owner, names, **options):
                        def configure():
                            dialog = owner.findChild(ExportSheetDialog)
                            if dialog is not None:
                                dialog.custom_width.setChecked(True)
                                dialog.width_cm.setValue(42)
                                edited.append(dialog.trend_width())
                                dialog.accept()
                        QTimer.singleShot(0, configure)
                        return choose_export_sheets(owner, names, **options)
                    with patch('metrology_app.export_job.choose_export_sheets', side_effect=choose), \
                            patch('metrology_app.export_job.QMessageBox.warning') as warning:
                        start_export(child, target, report, native=native)
                        deadline = time.monotonic() + 10
                        while child._excel_export_job is not None and time.monotonic() < deadline:
                            QTest.qWait(10)
                        self.assertIsNone(child._excel_export_job)
                        warning.assert_not_called()
                    self.assertEqual(edited, [42])
                    book = load_workbook(target)
                    try:
                        sheet = book['Trend']
                        panel = (sheet._charts if native else sheet._images)[0]
                        self.assertAlmostEqual(panel.anchor.ext.cx, cm_to_EMU(42), delta=pixels_to_EMU(1))
                    finally:
                        book.close()
        finally:
            child.document.force_close = True
            child.close()
            child.deleteLater()

    def test_footer_text_is_painted_after_all_structural_lines(self):
        from xml.etree import ElementTree as ET
        from metrology_app.native_chart_labels import _drawing
        ns = {'d': 'http://schemas.openxmlformats.org/drawingml/2006/chartDrawing'}
        labels = [dict(text='Wafer with a long name', source="'Sheet'!A1", start=0, end=1,
                       center=.5, level=0, role='wafer', show=True),
                  dict(text='Group', source="'Sheet'!B1", start=0, end=1,
                       center=.5, level=1, role='group', show=True)]
        root = ET.fromstring(_drawing(labels))
        text = [i for i, anchor in enumerate(root) if anchor.find('d:sp/d:txBody', ns) is not None]
        lines = [i for i, anchor in enumerate(root) if anchor.find('d:sp/d:txBody', ns) is None]
        self.assertGreater(min(text), max(lines))

    def test_sheet_checkboxes_default_all_and_prevent_empty_acceptance(self):
        dialog = ExportSheetDialog(['Original', 'Wafer', 'FM'])
        try:
            self.assertEqual(dialog.selected_sheets(), ['Original', 'Wafer', 'FM'])
            dialog.set_all(Qt.CheckState.Unchecked)
            self.assertFalse(dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled())
            dialog.sheets.item(1).setCheckState(Qt.CheckState.Checked)
            self.assertEqual(dialog.selected_sheets(), ['Wafer'])
            self.assertTrue(dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled())
        finally:
            dialog.deleteLater()
            fixtures.APP.processEvents()

    def test_long_or_close_labels_expand_width_without_padding_or_dropping_points(self):
        dies = ['001'] * 100
        captions = [dict(text='Long neighboring Group A', center=.90, level=0, show=True),
                    dict(text='Long neighboring Group B', center=.95, level=0, show=True)]
        ordinary = report_sequence_layout(dies)
        wide = report_sequence_layout(dies, captions)
        self.assertGreater(wide['width'], ordinary['width'])
        self.assertEqual(wide['limits'], (.5, 100.5))
        self.assertEqual(len(wide['x']), 100)

    def test_whole_grid_map_scales_to_eight_cm_per_row_without_changing_png_bytes(self):
        buffer = BytesIO()
        Image.new('RGB', (1200, 800), 'white').save(buffer, format='PNG')
        contents = buffer.getvalue()
        frame = pd.DataFrame({'Wafer ID': ['W1'], 'Die Seq': ['001'], 'CD': ['1.000']})
        for native in (True, False):
            book = Workbook()
            write_fullmap(book.active, frame, ['CD'], native=native,
                          pictures=[('Wafer Map', contents, '')], picture_shapes={'Wafer Map': (2, 3)})
            with TemporaryDirectory() as folder:
                path = Path(folder) / 'map.xlsx'
                book.save(path)
                saved = load_workbook(path)
                try:
                    image = saved.active._images[0]
                    self.assertAlmostEqual(image.anchor.ext.cy / 360000 / 2, 8., places=4)
                    self.assertLessEqual(abs(image.anchor.ext.cx - 1.5 * image.anchor.ext.cy), 2)
                    self.assertEqual(image._data(), contents)
                finally:
                    saved.close()

    def test_dependency_names_with_apostrophes_and_unused_sheets_are_safe(self):
        book = Workbook()
        selected = book.active
        selected.title = 'Selected'
        source = book.create_sheet("Source's data")
        source['A1'] = '1.000'
        selected['A1'] = "='Source''s data'!A1*1"
        book.create_sheet('Unused')
        select_export_sheets(book, ['Selected'])
        self.assertEqual(book.sheetnames, ['Selected', "Source's data"])
        self.assertEqual(source.sheet_state, 'hidden')
