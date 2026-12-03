"""Pairwise lmfit analysis and loadable correlation workspace tests."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QKeySequence, QPalette, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QPushButton,
    QWidget,
)

from metrology_app.correlation_page import CorrelationPage, fit_numeric_pair, pairwise_linear_fits
from metrology_app.correlation_window import CorrelationWindow
from metrology_app.matching import ParameterMapping
from metrology_app.appearance import MAX_COPY_PIXELS, configure_fonts
from metrology_app import settings as settings_module
from metrology_app import sequence_page as sequence_module
from metrology_app.settings import get_settings
from metrology_app.window import MainWindow as WaferMapWindow


ROOT = Path(__file__).resolve().parents[1]
APP = QApplication.instance() or QApplication([])
configure_fonts(APP)  # same font registration the launcher installs


def wait_for_correlation_render(page):
    """Assert complete grids after asynchronous construction, never partial lists."""
    if not isinstance(page, CorrelationPage):
        return
    from time import monotonic
    deadline = monotonic() + 8
    while page.background_render_pending:
        if monotonic() > deadline:
            raise AssertionError('Correlation grid did not finish')
        QTest.qWait(5)
    APP.processEvents()


class CorrelationTests(unittest.TestCase):
    def setUp(self):
        self._saved_overlay = get_settings().get("trend_overlay", {})
        self._saved_source_overlay = get_settings().get("trend_source_overlay")
        settings_module._current["trend_overlay"] = {}
        settings_module._current.pop("trend_source_overlay", None)
        self._settings_patch = patch("metrology_app.sequence_page.save_settings")
        self._settings_patch.start()

    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()
        self._settings_patch.stop()
        settings_module._current["trend_overlay"] = self._saved_overlay
        if self._saved_source_overlay is None:
            settings_module._current.pop("trend_source_overlay", None)
        else:
            settings_module._current["trend_source_overlay"] = (
                self._saved_source_overlay
            )

    @staticmethod
    def linear_frame(size=12):
        x = np.linspace(-2, 2, size)
        return pd.DataFrame({"Wafer ID": ["W1"] * size, "A": x, "B": 2 * x + 1, "C": 3 * x - 1})

    @staticmethod
    def select_parameters(window, names):
        tree = window.parameter_list
        tree.blockSignals(True)
        for index in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(index)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(0, Qt.CheckState.Checked if item.text(0) in names
                                   else Qt.CheckState.Unchecked)
        tree.blockSignals(False)
        window.update_plan()

    @staticmethod
    def toolbar_rows(page):
        """Return the horizontal control rows of a workspace page, outermost first."""
        rows = []

        def collect(layout):
            for index in range(layout.count()):
                child = layout.itemAt(index).layout()
                if child is None:
                    continue
                if isinstance(child, QHBoxLayout):
                    rows.append(child)
                collect(child)

        collect(page.layout())
        return rows

    def test_workbook_sources_use_distinct_correlation_pair_colours(self):
        reference = pd.DataFrame({
            "Wafer ID": ["Reference"] * 5,
            "PAD Name": ["Reference PAD"] * 5,
            "Die Seq": [101, 102, 103, 104, 105],
            "DP Ref": [10.0, 11.0, 12.0, 13.0, 14.0],
            "EW Ref": [20.0, 22.0, 24.0, 26.0, 28.0],
        })
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 5,
            "PAD Name": ["P1"] * 5,
            "Die Seq": [1, 2, 3, 4, 5],
            "DP Raw": [9.0, 10.0, 11.0, 12.0, 13.0],
            "EW Raw": [19.0, 20.0, 23.0, 25.0, 27.0],
            "Raw only": [100, 101, 102, 103, 104],
        })
        mappings = (
            ParameterMapping("DP", "DP Ref", "DP Raw"),
            ParameterMapping("EW", "EW Ref", "EW Raw"),
        )
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, mappings, "Preview")

            self.assertEqual(
                [window.tabs.tabText(index) for index in range(window.tabs.count())],
                ["1. Ref Data", "2. Raw Data", "3. Correlation", "4. Trend",
                 "5. Wafer Mean / Sigma"],
            )
            self.assertEqual(tuple(window.raw_model.frame()), tuple(raw))
            self.assertEqual(
                window.reference_model.frame()["Wafer ID"].tolist(),
                raw["Wafer ID"].astype(str).tolist(),
            )
            self.assertEqual(
                window.reference_model.frame()["PAD Name"].tolist(),
                raw["PAD Name"].astype(str).tolist(),
            )
            self.assertEqual(
                window.reference_model.frame()["Die Seq"].tolist(),
                raw["Die Seq"].astype(str).tolist(),
            )
            self.assertEqual(window.selection["metrics"], ["DP Ref", "EW Ref", "DP Raw", "EW Raw"])
            self.assertEqual(len(window.selection["wafers"]), 2)

            window.correlation_page.selector.selectAll()
            window.correlation_page.draw_plot()
            wait_for_correlation_render(window.correlation_page)
            self.assertEqual(len(window.correlation_page.plot_widgets), 6)
            reference_items = {
                item.name(): item
                for item in window.correlation_page.plot_widgets[0]
                .getPlotItem().listDataItems()
            }
            raw_items = {
                item.name(): item
                for item in window.correlation_page.plot_widgets[1]
                .getPlotItem().listDataItems()
            }
            self.assertEqual(
                reference_items["Reference fit"].opts["pen"].color().name(),
                "#b95616",
            )
            self.assertEqual(
                raw_items["Raw Data fit"].opts["pen"].color().name(),
                "#285f9f",
            )

            window.sequence_page.selector.selectAll()
            window.sequence_page.draw_plot()
            self.assertEqual(len(window.sequence_page.plot_widgets), 4)
            self.assertEqual(
                window.sequence_page.plot_widgets[0]
                .getPlotItem().getAxis("bottom").labelText,
                "Die Seq",
            )
            trend_items = {
                item.name(): item
                for item in window.sequence_page.plot_widgets[0]
                .getPlotItem().listDataItems()
            }
            self.assertEqual(
                trend_items["Reference · DP Ref"].opts["pen"].color().name(),
                "#ed7d31",
            )
            raw_trend_items = {
                item.name(): item
                for item in window.sequence_page.plot_widgets[2]
                .getPlotItem().listDataItems()
            }
            self.assertEqual(
                raw_trend_items["Raw Data · DP Raw"].opts["pen"].color().name(),
                "#5b9bd5",
            )
        finally:
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_mapping_refresh_keeps_unchanged_raw_selection_and_original_reference_names(self):
        from PyQt6.QtCore import QItemSelectionModel
        raw = pd.DataFrame({"Wafer ID": ["W001"] * 3, "Die Seq": ["01", "02", "03"],
                            "CD": ["1.123456789000000", "2.000", "3.000"],
                            "Depth": ["4.000", "5.000", "6.000"]})
        reference = pd.DataFrame({"CD Reference": ["3.000", "5.000", "7.000"],
                                  "Depth Reference": ["9.000", "11.000", "13.000"]})
        mappings = [ParameterMapping("CD", "CD Reference", "CD"),
                    ParameterMapping("Depth", "Depth Reference", "Depth")]
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, mappings)
            cell = window.raw_model.index(2, 2)
            window.sheet.setCurrentIndex(cell)
            window.sheet.selectionModel().select(cell, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            reference_cell = window.reference_model.index(2, 2)
            window.reference_sheet.setCurrentIndex(reference_cell)
            window.reference_sheet.selectionModel().select(reference_cell, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            window.set_sources(reference.copy(), raw.copy(), mappings[1:])
            self.assertEqual(window.sheet.currentIndex(), cell)
            self.assertEqual(window.sheet.selectedIndexes(), [cell])
            self.assertEqual(window.reference_sheet.currentIndex(), reference_cell)
            self.assertEqual(window.reference_sheet.selectedIndexes(), [reference_cell])
            pd.testing.assert_frame_equal(window.raw_model.document_frame(), raw)
            self.assertEqual(window.reference_model.document_frame().columns.tolist(),
                             ["Wafer ID", "Die Seq", "CD Reference", "Depth Reference"])
            self.assertEqual(window.reference_model.document_frame()["Depth Reference"].tolist(),
                             ["9.000", "11.000", "13.000"])
            self.assertEqual(window.selected(window.parameter_list), ["Depth"])
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_workbook_raw_parameter_keeps_its_tab_name_in_select_and_compare(self):
        reference = pd.DataFrame({"TEM": [11., 12., 13.]})
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3, "Die Seq": [2, 36, 85],
            "PL_BCD": [10., 11., 12.], "TEM": [100., 200., 300.],
        })
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, (ParameterMapping("TEM", "TEM", "PL_BCD"),))
            self.assertEqual(window.selected(window.parameter_list), ["PL_BCD"])
            for page in (window.correlation_page, window.sequence_page):
                self.assertEqual(page.selector.metrics, ["TEM", "PL_BCD"])
                raw_key = next(key for key in page.selector.wafers if key[0] == "Raw Data")
                reference_key = next(key for key in page.selector.wafers if key[0] == "Reference")
                self.assertIn((raw_key, "PL_BCD"), page.selector.selected_cells())
                self.assertNotIn((reference_key, "PL_BCD"), page.selector.selected_cells())
            page = window.sequence_page
            page.draw_plot()
            wait_for_correlation_render(page)
            self.assertEqual([panel.findChild(QLabel).text() for panel in page.panel_hosts],
                             ["<b>Reference · TEM</b>", "<b>Raw Data · PL_BCD</b>"])
            self.assertTrue(page.set_overlay("TEM", "PL_BCD", primary_source="Reference",
                                             secondary_source="Raw Data"))
            combo = page.panel_hosts[0].side_widget.findChild(QComboBox)
            self.assertEqual(combo.currentText(), "Raw Data · PL_BCD")
            items = page.plot_widgets[0].getPlotItem().listDataItems()
            items += [item for view in page.plot_widgets[0].secondary_views
                      for item in view.addedItems if isinstance(item, pg.PlotDataItem)]
            compared = next(item for item in items if item.name() == "Raw Data · PL_BCD")
            np.testing.assert_array_equal(compared.getData()[1], [10., 11., 12.])
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_trend_uses_independent_explicit_die_columns(self):
        window = CorrelationWindow()
        try:
            reference = pd.DataFrame({"Wafer ID": ["W1"] * 3, "Seq": [1, 2, 3],
                                      "Ref Order": [30, 20, 10], "CD": [100, 200, 300]})
            raw = pd.DataFrame({"Wafer ID": ["W1"] * 3, "Die Seq": [1, 2, 3],
                                "Raw Order": [9, 7, 8], "CD": [1, 2, 3]})
            window.set_sources(reference, raw, [ParameterMapping("CD", "CD", "CD")], align_reference=False)
            self.assertEqual(window.reference_die_picker.currentText(), "Auto (Seq)")
            self.assertEqual(window.die_picker.currentText(), "Auto (Die Seq)")
            window.reference_die_picker.setCurrentText("Ref Order")
            window.die_picker.setCurrentText("Raw Order")
            page = window.sequence_page
            page.selector.selectAll()
            page.draw_plot()
            self.assertTrue(page.ready, page.status.text())
            groups = {group["source"]["name"]: group for group in page.groups}
            self.assertEqual(groups["Reference"]["frame"]["__die"].tolist(), [10, 20, 30])
            self.assertEqual(groups["Raw Data"]["frame"]["__die"].tolist(), [7, 8, 9])
            self.assertEqual(groups["Raw Data"]["frame"]["CD"].tolist(), ["2", "3", "1"])
            self.assertEqual(window.selection_state()["reference"]["die_column"], "Ref Order")
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()

    def test_workbook_trend_appends_wafers_with_real_die_labels_and_tight_limits(self):
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 5 + ["W2"] * 5 + ["W3"] * 5,
            "Die Seq": [2, 36, 50, 66, 85] * 3,
            "TEM": np.arange(15, dtype=float) + 10,
        })
        reference = raw.copy()
        reference["TEM"] += 1
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, (ParameterMapping("TEM", "TEM", "TEM"),))
            page = window.sequence_page
            page.selector.selectAll()
            page.draw_plot()
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(page.wafer_ticks, [(2., "W1"), (7., "W2"), (12., "W3")])
            for widget, offset in zip(page.plot_widgets, (11, 10)):
                plot = widget.getPlotItem()
                self.assertEqual(len(plot.listDataItems()), 1)
                x, y = plot.listDataItems()[0].getData()
                np.testing.assert_array_equal(x, np.arange(15))
                np.testing.assert_array_equal(y, np.arange(15) + offset)
                np.testing.assert_allclose(plot.getViewBox().viewRange()[0], [-.5, 14.5])
                self.assertEqual(
                    plot.getAxis("bottom")._tickLevels[0],
                    list(zip(range(15), ["2", "36", "50", "66", "85"] * 3)),
                )
                self.assertEqual(
                    list(widget.wafer_boundaries.positions),
                    [4.5, 9.5],
                )
                plot.autoBtnClicked()
                np.testing.assert_allclose(plot.getViewBox().viewRange()[0], [-.5, 14.5])
            page.ensure_export_figure()
            page.figure.canvas.draw()
            for axis, source in zip(page.figure.axes, ("Reference", "Raw Data")):
                line = next(line for line in axis.lines if line.get_label() == f"{source} · TEM")
                np.testing.assert_array_equal(line.get_xdata(), np.arange(15))
                np.testing.assert_allclose(axis.get_xlim(), [-.5, 14.5])
                self.assertEqual([text.get_text() for text in axis._wafer_group_labels],
                                 ["W1", "W2", "W3"])
                self.assertEqual([text.get_text() for text in axis.get_xticklabels()],
                                 ["2", "36", "50", "66", "85"] * 3)
                self.assertGreaterEqual(axis.xaxis.label.get_window_extent().y0, 0)
                self.assertTrue(all(text.get_window_extent().y0 >= 0
                                    for text in axis._wafer_group_labels))
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_trend_wafer_labels_fit_visible_spans_and_restore_metadata_on_zoom(self):
        from PyQt6.QtGui import QPainter, QPicture

        frame = pd.DataFrame({
            "Wafer ID": [f"W{i // 5:02}" for i in range(100)],
            "Lot ID": ["LOT-2026-VERY-LONG-IDENTITY"] * 100,
            "PAD Name": ["PAD-2026-VERY-LONG-IDENTITY"] * 100,
            "Die Seq": [100001, 100004, 100008, 100012, 100020] * 20,
            "Depth": np.arange(100, dtype=float),
        })
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Dense wafer identities")
            window.tabs.setCurrentIndex(3)
            window.resize(1180, 760)
            window.show()
            page = window.sequence_page
            page.draw_plot()
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            widget = page.plot_widgets[0]
            axis = widget._wafer_axis
            for limits in ((-.5, 99.5), (-.5, 4.5), (-.5, 99.5)):
                widget.setXRange(*limits, padding=0)
                APP.processEvents()
                ticks = axis._tickLevels[0]
                self.assertTrue(ticks)
                text = "\n".join(label for _, label in ticks)
                self.assertNotIn("Wafer:", text)
                self.assertNotIn("Lot:", text)
                if limits[1] == 4.5:
                    self.assertIn("LOT: LOT-2026-VERY-LONG-IDENTITY", text)
                    self.assertIn("PAD: PAD-2026-VERY-LONG-IDENTITY", text)
                else:
                    self.assertNotIn("LOT:", text)
                    self.assertNotIn("PAD:", text)
                    self.assertNotIn("LOT-", text)
                    self.assertNotIn("PAD-", text)
                picture = QPicture()
                painter = QPainter(picture)
                try:
                    labels = axis.generateDrawSpecs(painter)[2]
                finally:
                    painter.end()
                self.assertTrue(labels)
                for first, second in zip(labels, labels[1:]):
                    self.assertFalse(first[0].intersects(second[0]))
                picture = QPicture()
                painter = QPainter(picture)
                try:
                    die_labels = widget.getAxis("bottom").generateDrawSpecs(painter)[2]
                finally:
                    painter.end()
                self.assertTrue(die_labels)
                if limits[1] == 4.5:
                    self.assertEqual({label for _, _, label in die_labels},
                                     {"100001", "100004", "100008", "100012", "100020"})
                for first, second in zip(die_labels, die_labels[1:]):
                    self.assertFalse(first[0].intersects(second[0]))
            x, y = widget.getPlotItem().listDataItems()[0].getData()
            np.testing.assert_array_equal(x, np.arange(100))
            np.testing.assert_array_equal(y, np.arange(100))
            page.ensure_export_figure()
            page.figure.canvas.draw()
            for exported in page.figure.axes:
                boxes = [text.get_window_extent() for text in exported._wafer_group_labels
                         if text.get_visible() and text.get_text()]
                self.assertTrue(boxes)
                for first, second in zip(boxes, boxes[1:]):
                    self.assertFalse(first.overlaps(second))
                die_boxes = [text.get_window_extent() for text in exported.get_xticklabels()
                             if text.get_visible() and text.get_text()]
                self.assertTrue(die_boxes)
                for first, second in zip(die_boxes, die_boxes[1:]):
                    self.assertFalse(first.overlaps(second))
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_workbook_trend_compacts_drawn_spans_and_aligns_partial_source_compare(self):
        raw = pd.DataFrame({
            "Wafer ID": ["W1", "W1", "W2", "W2", "W3", "W3"],
            "Die Seq": [2, 85] * 3, "TEM": [10., 11., 20., 21., 30., 31.],
        })
        reference = raw.copy()
        reference["TEM"] += 1
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, (ParameterMapping("TEM", "TEM", "TEM"),))
            page = window.sequence_page
            cells = {(key, "TEM") for key in page.selector.wafers
                     if (key[0] == "Reference" and "W3" in key[1])
                     or (key[0] == "Raw Data" and "W2" not in key[1])}
            page.selector.set_selected_cells(cells)
            page.draw_plot()
            self.assertTrue(page.set_overlay("TEM", "TEM", primary_source="Reference",
                                             secondary_source="Raw Data"))
            self.assertEqual(page.wafer_ticks, [(.5, "W1"), (2.5, "W3")])
            items = page.plot_widgets[0].getPlotItem().listDataItems()
            items += [item for view in page.plot_widgets[0].secondary_views
                      for item in view.addedItems if isinstance(item, pg.PlotDataItem)]
            plotted = {item.name(): item.getData() for item in items}
            np.testing.assert_array_equal(plotted["Reference · TEM"][0], [2., 3.])
            np.testing.assert_array_equal(plotted["Raw Data · TEM"][0], [0., 1., 2., 3.])
            np.testing.assert_array_equal(plotted["Raw Data · TEM"][1], [10., 11., 30., 31.])
            np.testing.assert_allclose(page.plot_widgets[0].getPlotItem().getViewBox()
                                       .viewRange()[0], [-.5, 3.5])
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_trend_with_reversed_source_wafers_follows_reference_axis(self):
        reference = pd.DataFrame({
            "Wafer ID": ["W3", "W3", "W2", "W2", "W1", "W1"],
            "Lot ID": ["L1"] * 6, "PAD Name": ["P1"] * 6,
            "Seq": [1, 2] * 3, "CD": [30, 31, 20, 21, 10, 11],
        })
        raw = reference.iloc[[4, 5, 2, 3, 0, 1]].reset_index(drop=True)
        window = CorrelationWindow()
        window.document.force_close = True
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        window.set_reference_table(reference)
        window.set_table(raw, "Raw Data")
        self.assertIn("wafer order differs", window.wafer_warning.text())
        self.assertNotIn("wafer information differs", window.wafer_warning.text())

        page = window.sequence_page
        page.selector.selectAll()
        page.draw_plot()
        self.assertTrue(page.ready, page.status.text())
        self.assertEqual([label for _position, label in page.wafer_ticks], ["W3", "W2", "W1"])
        for widget in page.plot_widgets:
            item = widget.getPlotItem().listDataItems()[0]
            np.testing.assert_array_equal(item.xData, np.arange(6))
            np.testing.assert_array_equal(item.yData, reference["CD"])
        self.assertEqual(window.raw_model.frame()["Wafer ID"].tolist(), raw["Wafer ID"].tolist())
        self.assertEqual(window.reference_model.frame()["Wafer ID"].tolist(), reference["Wafer ID"].tolist())

    def test_ref_and_raw_wafer_warning_reports_full_identity_differences(self):
        reference = pd.DataFrame({
            "Wafer ID": ["W1"], "Lot ID": ["L1"], "PAD Name": ["P1"],
            "Slot": ["01"], "CD": [1.2],
        })
        window = CorrelationWindow()
        window.document.force_close = True
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        window.set_table(reference, "Raw Data")
        window.set_reference_table(reference.rename(columns={
            "Wafer ID": "WaferID", "Lot ID": "Lot_No",
            "PAD Name": "SiteName", "Slot": "Slot_No",
        }))
        self.assertTrue(window.wafer_warning.isHidden())
        for column, value in (("Lot ID", "L2"), ("PAD Name", "P2"), ("Slot", "02"),
                              ("Wafer ID", "W2")):
            with self.subTest(column=column):
                window.set_table(reference.assign(**{column: value}), "Raw Data")
                self.assertFalse(window.wafer_warning.isHidden())
                message = window.wafer_warning.text()
                self.assertIn("wafer information differs", message)
                self.assertIn("Raw only (1)", message)
                self.assertIn(f"{column} {value}", message)
                self.assertNotIn("wafer order differs", message)
        window.set_reference_table(pd.DataFrame())
        self.assertTrue(window.wafer_warning.isHidden())

    def test_workbook_selection_state_restores_and_redraws_both_pages(self):
        reference = pd.DataFrame({
            "Wafer ID": ["W1"] * 5,
            "Die Seq": [1, 2, 3, 4, 5],
            "DP Ref": [10.0, 11.0, 12.0, 13.0, 14.0],
            "EW Ref": [20.0, 22.0, 24.0, 26.0, 28.0],
        })
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 5,
            "Die Seq": [1, 2, 3, 4, 5],
            "DP Raw": [9.0, 10.0, 11.0, 12.0, 13.0],
            "EW Raw": [19.0, 20.0, 23.0, 25.0, 27.0],
        })
        mappings = (
            ParameterMapping("DP", "DP Ref", "DP Raw"),
            ParameterMapping("EW", "EW Ref", "EW Raw"),
        )
        first = CorrelationWindow()
        reopened = CorrelationWindow()
        try:
            first.set_sources(reference, raw, mappings, "Preview")
            raw_ew = next(
                first.parameter_list.topLevelItem(index)
                for index in range(first.parameter_list.topLevelItemCount())
                if first.parameter_list.topLevelItem(index).text(0) == "EW Raw"
            )
            raw_ew.setCheckState(0, Qt.CheckState.Unchecked)

            reference_key = next(
                key for key in first.correlation_page.selector.wafers
                if key[0] == "Reference"
            )
            raw_key = next(
                key for key in first.sequence_page.selector.wafers
                if key[0] == "Raw Data"
            )
            correlation_cells = {
                (reference_key, "DP Ref"), (reference_key, "EW Ref")
            }
            trend_cells = {(raw_key, "DP Raw")}
            first.correlation_page.selector.set_selected_cells(
                correlation_cells
            )
            first.correlation_page.draw_plot()
            wait_for_correlation_render(first.correlation_page)
            first.sequence_page.selector.set_selected_cells(trend_cells)
            first.sequence_page.draw_plot()
            self.assertTrue(first.correlation_page.ready)
            self.assertTrue(first.sequence_page.ready)

            state = first.selection_state()
            reopened.set_sources(reference, raw, mappings, "Preview")
            reopened.restore_selection(state)
            APP.processEvents()

            self.assertEqual(
                reopened.selected(reopened.parameter_list), ["DP Raw"]
            )
            self.assertEqual(
                reopened.correlation_page.selector.selected_cells(),
                correlation_cells,
            )
            self.assertEqual(
                reopened.sequence_page.selector.selected_cells(), trend_cells
            )
            self.assertTrue(
                reopened.correlation_page.ready,
                reopened.correlation_page.status.text(),
            )
            self.assertTrue(
                reopened.sequence_page.ready,
                reopened.sequence_page.status.text(),
            )
        finally:
            for window in (first, reopened):
                window.model.undo.setClean()
                window.reference_model.undo.setClean()
                window.close()
                window.deleteLater()
            APP.processEvents()

    def test_legacy_workbook_raw_draw_aliases_restore_as_source_column_names(self):
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3, "Die Seq": [2, 36, 85],
            "PL_BCD": [10., 11., 12.], "L2": [20., 22., 24.],
        })
        reference = pd.DataFrame({"TEM": [11., 12., 13.], "Ref2": [21., 23., 25.]})
        mappings = (ParameterMapping("TEM", "TEM", "PL_BCD"),
                    ParameterMapping("Ref2", "Ref2", "L2"))
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, mappings)
            state = window.selection_state()
            state.pop("source_parameter_names", None)
            key = state["raw"]["wafers"][0]
            state["reference"]["metrics"] = ()
            for page_name in ("correlation_draw", "trend_draw"):
                state[page_name] = {"enabled": True,
                                    "cells": (("Raw Data", key, "TEM"),
                                              ("Raw Data", key, "Ref2"))}
            window.restore_selection(state)
            APP.processEvents()
            for page in (window.correlation_page, window.sequence_page):
                self.assertTrue(page.ready, page.status.text())
                self.assertEqual(page.selector.selected_cells(),
                                 {(("Raw Data", key), "PL_BCD"), (("Raw Data", key), "L2")})
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_ref_and_raw_tabs_have_independent_real_wafer_choices(self):
        reference = pd.DataFrame({
            "Wafer ID": ["old-ref"] * 6,
            "Die Seq": [11, 12, 13, 21, 22, 23],
            "DP Ref": [1, 2, 3, 4, 5, 6],
            "EW Ref": [2, 4, 6, 8, 10, 12],
        })
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3 + ["W2"] * 3,
            "Die Seq": [1, 2, 3, 1, 2, 3],
            "DP Raw": [1.1, 2.1, 3.1, 4.1, 5.1, 6.1],
            "EW Raw": [2.2, 4.2, 6.2, 8.2, 10.2, 12.2],
            "Raw only": [10, 11, 12, 13, 14, 15],
        })
        mappings = (
            ParameterMapping("DP", "DP Ref", "DP Raw"),
            ParameterMapping("EW", "EW Ref", "EW Raw"),
        )
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, mappings, "Preview")

            def visible_names(tree):
                return [tree.topLevelItem(index).text(0)
                        for index in range(tree.topLevelItemCount())]

            self.assertEqual(visible_names(window.reference_wafer_list), ["W1", "W2"])
            self.assertEqual(visible_names(window.wafer_list), ["W1", "W2"])
            self.assertNotIn("Reference", visible_names(window.reference_wafer_list))
            self.assertNotIn("Raw Data", visible_names(window.wafer_list))
            self.assertEqual(
                set(visible_names(window.reference_parameter_list)),
                {"Wafer ID", "Die Seq", "DP Ref", "EW Ref"},
            )
            self.assertEqual(
                set(visible_names(window.parameter_list)),
                {"Wafer ID", "Die Seq", "DP Raw", "EW Raw", "Raw only"},
            )

            window.reference_wafer_list.topLevelItem(1).setCheckState(
                0, Qt.CheckState.Unchecked
            )
            APP.processEvents()
            self.assertEqual(window.selected(window.reference_wafer_list), [
                window.reference_wafer_list.topLevelItem(0).data(
                    0, Qt.ItemDataRole.UserRole
                )
            ])
            self.assertEqual(len(window.selected(window.wafer_list)), 2)
            self.assertEqual(len(window.selection["wafers"]), 3)
            for index in range(window.reference_parameter_list.topLevelItemCount()):
                item = window.reference_parameter_list.topLevelItem(index)
                if item.text(0) == "EW Ref":
                    item.setCheckState(0, Qt.CheckState.Unchecked)
            APP.processEvents()
            self.assertEqual(
                window.selected(window.reference_parameter_list), ["DP Ref"]
            )
            self.assertEqual(
                window.selected(window.parameter_list), ["DP Raw", "EW Raw"]
            )
            reference_keys = [
                key for key in window.selection["wafers"]
                if key[0] == "Reference"
            ]
            raw_keys = [
                key for key in window.selection["wafers"]
                if key[0] == "Raw Data"
            ]
            self.assertTrue(all(
                (key, "EW Ref") not in window.selection["available_cells"]
                for key in reference_keys
            ))
            self.assertTrue(all(
                (key, "EW Raw") in window.selection["available_cells"]
                for key in raw_keys
            ))
            self.assertTrue(all(
                "Reference" not in item.text(0) and "Raw Data" not in item.text(0)
                for tree in (window.reference_wafer_list, window.wafer_list)
                for item in (tree.topLevelItem(index)
                             for index in range(tree.topLevelItemCount()))
            ))
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_ref_data_table_offers_auto_rename_for_duplicate_headers(self):
        frame = pd.DataFrame(
            [["W1", "1", "2"], ["W2", "3", "4"]],
            columns=["Wafer ID", "DP", "DP"],
        )
        window = CorrelationWindow()
        try:
            window.reference_model.load(frame)
            APP.processEvents()
            banner = window.reference_warning_banner
            self.assertFalse(banner.isHidden())
            self.assertGreaterEqual(banner.minimumHeight(), 44)
            banner.button.click()
            APP.processEvents()
            self.assertEqual(
                window.reference_model.headers(), ["Wafer ID", "DP", "DP_1"]
            )
            self.assertTrue(banner.isHidden())
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_loading_a_regular_table_leaves_workbook_source_mode(self):
        reference = pd.DataFrame({
            "DP Ref": [1.0, 2.0, 3.0],
            "EW Ref": [2.0, 4.0, 6.0],
        })
        raw = pd.DataFrame({
            "DP Raw": [1.1, 2.1, 3.1],
            "EW Raw": [2.2, 4.2, 6.2],
        })
        mappings = (
            ParameterMapping("DP", "DP Ref", "DP Raw"),
            ParameterMapping("EW", "EW Ref", "EW Raw"),
        )
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, mappings, "Preview")
            window.set_table(self.linear_frame(), "standalone.csv")

            self.assertNotIn("sources", window.selection)
            self.assertNotIn("Source", window.model.frame().columns)
        finally:
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_standalone_ref_and_raw_tabs_build_row_aligned_source_plots(self):
        reference = pd.DataFrame({
            "Wafer ID": ["REF1"] * 3,
            "PAD Name": ["REF PAD"] * 3,
            "Die Seq": [90, 91, 92],
            "DP": [1.0, 2.0, 3.0],
            "EW": [2.0, 4.0, 6.0],
        })
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3,
            "PAD Name": ["P1", "P2", "P3"],
            "Die Seq": [1, 2, 3],
            "DP": [1.1, 2.1, 3.1],
            "EW": [2.2, 4.2, 6.2],
            "Raw only": [7, 8, 9],
        })
        window = CorrelationWindow()
        try:
            window.set_reference_table(reference, "reference.csv")
            self.assertEqual(window.reference_footer.text(),
                             "3 rows × 5 columns")
            window.set_table(raw, "raw.csv")
            self.assertIn("Raw only", window.raw_model.frame().columns)
            # Row ordinals pair the sources; manually supplied identities do
            # not need to match and must never be replaced by Raw's labels.
            pd.testing.assert_frame_equal(window.reference_model.document_frame(),
                                          reference.astype(str))
            self.assertEqual([source["name"] for source in window.selection["sources"]],
                             ["Reference", "Raw Data"])
            window.tabs.setCurrentIndex(2)
            window.correlation_page.selector.selectAll()
            window.correlation_page.draw_plot()
            wait_for_correlation_render(window.correlation_page)
            self.assertEqual(len(window.correlation_page.plot_widgets), 10)
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()

    def test_toolbars_fit_the_smallest_window(self):
        """No toolbar control may be overlapped or clipped at the 1180 x 760 minimum."""
        window = CorrelationWindow()
        try:
            window.show()
            window.resize(1180, 760)
            for index in (2, 3):
                window.tabs.setCurrentIndex(index)
                APP.processEvents()
                page = window.tabs.widget(index)
                rows = self.toolbar_rows(page)
                self.assertTrue(rows, page.objectName())
                for row in rows:
                    widgets = [row.itemAt(position).widget() for position in range(row.count())]
                    widgets = [widget for widget in widgets if widget is not None and widget.isVisible()]
                    self.assertLessEqual(row.minimumSize().width(), page.width(),
                                         f"{page.objectName()} toolbar needs "
                                         f"{row.minimumSize().width()} px")
                    spans = [(widget.geometry().x(),
                              widget.geometry().x() + widget.geometry().width())
                             for widget in widgets]
                    for (_, left_end), (right_start, _) in zip(spans, spans[1:]):
                        self.assertLessEqual(left_end, right_start,
                                             f"{page.objectName()} toolbar overlaps")
                    for widget, (_, end) in zip(widgets, spans):
                        self.assertLessEqual(end, page.width(),
                                             f"{page.objectName()} toolbar is clipped")
                        fixed = widget.minimumWidth() == widget.maximumWidth()
                        floor = widget.minimumWidth() if fixed else max(
                            widget.minimumWidth(), widget.minimumSizeHint().width())
                        self.assertGreaterEqual(widget.geometry().width(), floor,
                                                f"{page.objectName()} squeezed a control")
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_plot_guidance_uses_control_tooltips_not_inline_hint_rows(self):
        window = CorrelationWindow()
        try:
            expectations = (
                (window.correlation_page, "Drag to select fits"),
                (window.sequence_page, "Drag to select curves"),
            )
            for page, selection_help in expectations:
                self.assertIn(selection_help, page.select_button.toolTip())
                self.assertIn("Ctrl+scroll to zoom", page.reset_button.toolTip())
                self.assertIn("Ordinary scrolling moves the page", page.reset_button.toolTip())
                labels = [label.text() for label in page.findChildren(QLabel)]
                self.assertFalse(any(
                    text.startswith(selection_help) or text.startswith("Ctrl+scroll to zoom")
                    for text in labels
                ))
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_interactive_grids_fit_their_selected_columns(self):
        """Configured plot columns stay fully visible and keep readable light panel chrome."""
        window = CorrelationWindow()
        try:
            window.show()
            window.resize(1180, 760)
            x = np.linspace(-2, 2, 80)
            frame = pd.DataFrame({"Wafer ID": ["W1"] * len(x),
                                  "Die Seq": np.arange(len(x))})
            for index in range(6):
                frame[f"Measurement {index + 1}"] = (index + 1) * x + index
            window.set_table(frame, "Clipboard")
            window.update_plan()

            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.min_rsq.setValue(0.0)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertEqual(page.columns.currentText(), "3")
            self.assertEqual(page.interactive_scroll.horizontalScrollBar().maximum(), 0)
            for host in page.panel_hosts:
                background = host.palette().color(QPalette.ColorRole.Window)
                self.assertGreater(background.lightness(), 200)

            window.tabs.setCurrentIndex(3)
            page = window.sequence_page
            page.columns.setCurrentText("2")
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertEqual(page.interactive_scroll.horizontalScrollBar().maximum(), 0)
            for host in page.panel_hosts:
                background = host.palette().color(QPalette.ColorRole.Window)
                self.assertGreater(background.lightness(), 200)
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_interactive_grid_zooms_one_plot_and_resets(self):
        """Page scrolling wins unless Ctrl explicitly requests plot zoom."""
        window = CorrelationWindow()
        try:
            window.resize(760, 520)
            window.show()
            window.set_table(self.linear_frame(), "Clipboard")
            window.update_plan()
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.plot_widgets), 3)
            self.assertEqual(len(page.home_views), 3)
            page.plot_host.setMinimumHeight(900)
            APP.processEvents()

            first, second = page.plot_widgets[0], page.plot_widgets[1]
            view = first.getPlotItem().getViewBox()
            drawn = view.viewRange()
            other = second.getPlotItem().getViewBox().viewRange()
            scroll_bar = page.interactive_scroll.verticalScrollBar()
            self.assertGreater(scroll_bar.maximum(), 0)
            scroll_bar.setValue(0)
            center = first.rect().center()
            QTest.mouseMove(first.viewport(), center)
            APP.processEvents()
            page_wheel = QWheelEvent(
                QPointF(center), QPointF(first.mapToGlobal(center)),
                QPoint(0, 0), QPoint(0, -120), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            APP.sendEvent(first.viewport(), page_wheel)
            APP.processEvents()
            self.assertEqual(view.viewRange(), drawn)
            self.assertGreater(scroll_bar.value(), 0)

            scroll = scroll_bar.value()
            zoom_wheel = QWheelEvent(
                QPointF(center), QPointF(first.mapToGlobal(center)),
                QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.ControlModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            APP.sendEvent(first.viewport(), zoom_wheel)
            APP.processEvents()
            self.assertTrue(zoom_wheel.isAccepted())
            self.assertNotEqual(view.viewRange(), drawn)
            self.assertEqual(second.getPlotItem().getViewBox().viewRange(), other)
            self.assertEqual(scroll_bar.value(), scroll)

            page.reset_views()
            APP.processEvents()
            self.assertEqual(view.viewRange(), drawn)
            self.assertEqual(second.getPlotItem().getViewBox().viewRange(), other)

            page.columns.setCurrentText("2")
            QTest.qWait(220)
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets), 3)
            self.assertEqual(len(page.home_views), 3)
            # Two columns: the panels regroup into two draggable rows; the
            # final empty cell reserves the normal panel width.
            grid = page.plot_host
            self.assertEqual([splitter.count() for splitter in grid.row_splitters], [2, 2])
            self.assertIs(grid.row_splitters[1].widget(0), page.panel_hosts[2])
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_box_selection_narrows_the_fits(self):
        """Boxes choose which columns and measurement sets a fit is built from."""
        window = CorrelationWindow()
        try:
            x = np.linspace(-2, 2, 12)
            frame = pd.DataFrame({"Wafer ID": ["W1"] * 6 + ["W2"] * 6, "A": x,
                                  "B": 2 * x + 1, "C": 3 * x - 1, "D": -x + 2})
            window.set_table(frame, "Clipboard")
            window.update_plan()
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            boxes = page.selector
            self.assertEqual((boxes.rowCount(), boxes.columnCount()), (2, 4))
            self.assertEqual(len(boxes.selected_cells()), 8)  # every box starts selected
            page.min_rsq.setValue(.5)

            # Two columns over both measurement sets.
            boxes.clearSelection()
            for row in (0, 1):
                for column in (0, 1):
                    boxes.item(row, column).setSelected(True)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.all_fits), 1)
            self.assertEqual(len(page.all_fits[0].x), 12)
            self.assertIn("4 / 8 selected", page.summary.text())

            # Dropping one measurement set halves the fitted rows.
            boxes.item(1, 0).setSelected(False)
            boxes.item(1, 1).setSelected(False)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.all_fits[0].x), 6)

            # One column cannot be paired up.
            boxes.clearSelection()
            boxes.item(0, 0).setSelected(True)
            page.draw_plot()
            wait_for_correlation_render(page)
            self.assertFalse(page.ready)
            self.assertIn("at least 2 numeric columns", page.status.text())

            # Without any box the page asks for a selection instead of drawing.
            boxes.clearSelection()
            page.draw_plot()
            wait_for_correlation_render(page)
            self.assertIn("Select at least one fit box", page.status.text())
            self.assertIs(page.stack.currentWidget(), page.selector_panel)
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_trend_copy_stays_pasteable_for_a_tall_array(self):
        """Copying fifteen curves must not build a 160 megapixel image."""
        window = CorrelationWindow()
        try:
            window.load_path(ROOT / "sample_data" / "OCD_measurement_data.csv")
            window.check_all(window.parameter_list, True)
            window.check_all(window.wafer_list, True)
            window.update_plan()
            window.tabs.setCurrentIndex(3)
            page = window.sequence_page
            page.selector.selectAll()
            page.draw_plot()
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertGreaterEqual(len(page.metrics), 10)

            # Copy uses the existing PyQtGraph grid and must not build the
            # expensive Matplotlib export mirror.
            self.assertFalse(page.figure.axes)
            page.copy_png()
            copied = APP.clipboard().image()
            self.assertFalse(copied.isNull())
            self.assertLessEqual(copied.width() * copied.height(),
                                 MAX_COPY_PIXELS * 1.02)
            self.assertIn("capped", page.status.text())
            cached = page._copy_image
            page.copy_png()
            self.assertIs(page._copy_image, cached)
            self.assertFalse(page.figure.axes)
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    @staticmethod
    def wait_for_page(page):
        for _ in range(1000):
            if (getattr(page, "worker", None) is None
                    and not page.input_refresh_timer.isActive()
                    and not getattr(page, "pending_input_refresh", False)
                    and not getattr(page, "background_render_pending", False)):
                break
            QTest.qWait(20)
        APP.processEvents()

    def test_parameter_changes_select_every_box_and_wait_for_draw_on_all_pages(self):
        frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4 + ["W2"] * 4,
            "Die Seq": [1, 2, 3, 4] * 2,
            "FIELD X": [-1, 1, -1, 1] * 2, "FIELD Y": [-1, -1, 1, 1] * 2,
            "A": [1., 2., 3., 4., 5., 6., 7., 8.],
            "B": [2., 4., 6., 8., 10., 12., 14., 16.],
            "C": [3., 6., 9., 12., 15., 18., 21., 24.],
        })
        for name in ("plot_page", "radius_page", "correlation_page", "sequence_page"):
            with self.subTest(page=name):
                window = (WaferMapWindow() if name in ("plot_page", "radius_page")
                          else CorrelationWindow())
                try:
                    window.set_table(frame, "Parameter selection fixture")
                    self.select_parameters(window, {"A", "B"})
                    page = getattr(window, name)
                    wafer = page.selector.wafers[0]
                    page.selector.set_selected_cells({(wafer, "A"), (wafer, "B")})
                    page.draw_button.click()
                    self.wait_for_page(page)
                    self.assertTrue(page.has_drawn_once, page.status.text())
                    self.select_parameters(window, {"A", "B", "C"})
                    self.wait_for_page(page)
                    self.assertEqual(len(page.selector.selected_cells()), 6)
                    self.assertIs(page.stack.currentWidget(), page.selector_panel)
                    self.select_parameters(window, {"A", "B"})
                    window.model.edit({(1, 4): "1.5"})
                    window.recognize()
                    self.wait_for_page(page)
                    self.assertEqual(len(page.selector.selected_cells()), 4)
                    self.assertIs(page.stack.currentWidget(), page.selector_panel)
                    self.assertFalse(page.export_button.isEnabled())
                    page.draw_button.click()
                    self.wait_for_page(page)
                    self.assertTrue(page.export_button.isEnabled(), page.status.text())
                finally:
                    window.model.undo.setClean()
                    window.close()
                    window.deleteLater()
                    APP.processEvents()

    def test_box_changes_wait_for_draw_but_only_data_edits_refresh_on_all_pages(self):
        frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4 + ["W2"] * 4,
            "Die Seq": [1, 2, 3, 4] * 2,
            "FIELD X": [-1, 1, -1, 1] * 2, "FIELD Y": [-1, -1, 1, 1] * 2,
            "A": [1., 2., 3., 4., 5., 6., 7., 8.],
            "B": [2., 4., 6., 8., 10., 12., 14., 16.],
        })
        for name in ("plot_page", "radius_page", "correlation_page", "sequence_page"):
            with self.subTest(page=name):
                window = (WaferMapWindow() if name in ("plot_page", "radius_page")
                          else CorrelationWindow())
                try:
                    window.set_table(frame, "Confirmed draw fixture")
                    self.select_parameters(window, {"A", "B"})
                    page = getattr(window, name)
                    wafers = page.selector.wafers
                    original = {(wafers[0], "A"), (wafers[0], "B")}
                    replacement = {(wafers[1], "A"), (wafers[1], "B")}
                    page.selector.set_selected_cells(original)
                    page.draw_button.click()
                    self.wait_for_page(page)
                    page.show_selector()
                    page.selector.set_selected_cells(replacement)
                    QTest.qWait(180)
                    self.assertFalse(page.export_button.isEnabled())
                    self.assertIs(page.stack.currentWidget(), page.selector_panel)
                    window.model.edit({(1, 4): "1.5"})
                    window.recognize()
                    self.wait_for_page(page)
                    self.assertEqual(page.selector.selected_cells(), replacement)
                    self.assertFalse(page.export_button.isEnabled())
                    # Changing back is still an unconfirmed user choice.
                    page.selector.set_selected_cells(original)
                    window.model.edit({(1, 4): "1.8"})
                    window.recognize()
                    self.wait_for_page(page)
                    self.assertFalse(page.export_button.isEnabled())
                    page.draw_button.click()
                    self.wait_for_page(page)
                    self.assertTrue(page.export_button.isEnabled(), page.status.text())
                    # With the boxes confirmed, changing a value refreshes.
                    window.model.edit({(1, 4): "2.2"})
                    window.recognize()
                    self.wait_for_page(page)
                    self.assertTrue(page.export_button.isEnabled(), page.status.text())
                    self.assertEqual(page.selector.selected_cells(), original)
                finally:
                    window.model.undo.setClean()
                    window.close()
                    window.deleteLater()
                    APP.processEvents()

    def test_trend_box_selection_limits_the_curve(self):
        """Boxes choose which parameters and measurement sets a curve is drawn from."""
        window = CorrelationWindow()
        try:
            window.load_path(ROOT / "sample_data" / "OCD_measurement_data.csv")
            self.select_parameters(window, {"OCD_H1", "OCD_H2"})
            window.check_all(window.wafer_list, True)
            window.update_plan()
            window.tabs.setCurrentIndex(3)
            page = window.sequence_page
            boxes = page.selector
            self.assertEqual((boxes.rowCount(), boxes.columnCount()), (6, 2))
            self.assertEqual(len(boxes.selected_cells()), 12)

            boxes.clearSelection()
            for row in (0, 1, 2):  # first three measurement sets, first parameter only
                boxes.item(row, 0).setSelected(True)
            page.draw_plot()
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.plot_widgets), 1)
            x, _values = page.plot_widgets[0].getPlotItem().listDataItems()[0].getData()
            self.assertEqual(len(x), 240)
            self.assertEqual((x[0], x[-1]), (0.0, 239.0))
            self.assertIn("1 of 2 parameters", page.status.text())

            page.show_selector()
            self.assertIs(page.stack.currentWidget(), page.selector_panel)
            boxes.clearSelection()
            page.draw_plot()
            self.assertIn("Select at least one curve box", page.status.text())
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_correlation_copy_uses_the_interactive_grid_and_cache(self):
        window = CorrelationWindow()
        try:
            window.set_table(self.linear_frame(24), "Copy fixture")
            page = window.correlation_page
            page.min_rsq.setValue(0)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertFalse(page.figure.axes)
            page.copy_png()
            self.assertFalse(APP.clipboard().image().isNull())
            cached = page._copy_image
            page.copy_png()
            self.assertIs(page._copy_image, cached)
            self.assertFalse(page.figure.axes)
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_panel_heading_owns_its_space_above_the_plot(self):
        """The two-line heading must not print over the plotting area."""
        window = CorrelationWindow()
        try:
            window.show()
            window.resize(1520, 950)
            x = np.linspace(-2, 2, 12)
            frame = pd.DataFrame({"Wafer ID": ["W1"] * 12, "A": x, "B": 2 * x + 1,
                                  "C": 3 * x - 1, "D": -x + 2})
            window.set_table(frame, "Clipboard")
            window.update_plan()
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.min_rsq.setValue(.5)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertTrue(page.plot_widgets)
            for host, widget in zip(page.panel_hosts, page.plot_widgets):
                title_area = host.layout().itemAt(0).widget()
                heading = title_area.findChild(QLabel, "panelTitle")
                self.assertIn("vs", heading.text())
                self.assertGreaterEqual(title_area.geometry().bottom(),
                                        title_area.sizeHint().height() - 2)
                # The heading sits completely above the plot widget.
                self.assertLessEqual(title_area.geometry().bottom(), widget.geometry().top())
                self.assertGreaterEqual(widget.geometry().height(),
                                        widget.minimumHeight())
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_panel_borders_are_draggable_and_drag_zooms(self):
        """Dragging a panel boundary resizes it; dragging inside a plot box-zooms."""
        window = CorrelationWindow()
        try:
            window.show()
            window.resize(1520, 950)
            x = np.linspace(-2, 2, 12)
            frame = pd.DataFrame({"Wafer ID": ["W1"] * 12, "A": x, "B": 2 * x + 1,
                                  "C": 3 * x - 1, "D": -x + 2})
            window.set_table(frame, "Clipboard")
            window.update_plan()
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.min_rsq.setValue(.5)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets), 6)

            grid = page.plot_host
            # Panels may be pushed completely out of view and dragged back.
            self.assertTrue(grid.childrenCollapsible())
            self.assertEqual([splitter.count() for splitter in grid.row_splitters], [3, 3])

            # Dragging one boundary resizes the panels and keeps rows aligned.
            first, second = page.plot_widgets[0], page.plot_widgets[1]
            row = grid.row_splitters[0]
            row.moveSplitter(600, 1)
            APP.processEvents()
            self.assertNotEqual(row.sizes()[0], row.sizes()[1])
            self.assertEqual(grid.row_splitters[1].sizes(), row.sizes())
            self.assertGreater(first.width(), second.width())

            # Dragging the boundary onto its neighbour hides that panel, and the
            # same boundary brings it back.
            row.moveSplitter(0, 1)
            APP.processEvents()
            self.assertEqual(row.sizes()[0], 0)
            # The panel host collapses to nothing, so the plot is clipped away.
            self.assertEqual(page.panel_hosts[0].width(), 0)
            row.setSizes([460, 460, 460])
            APP.processEvents()
            self.assertGreater(page.panel_hosts[0].width(), 0)

            # A double click on the boundary restores the default layout.
            handle = row.handle(1)
            QTest.mouseDClick(handle, Qt.MouseButton.LeftButton, pos=handle.rect().center())
            APP.processEvents()
            self.assertEqual(len(set(row.sizes())), 1)
            self.assertEqual(grid.row_splitters[1].sizes(), row.sizes())

            # Ctrl+left drag zooms; ordinary left drag owns point selection.
            view = first.getPlotItem().getViewBox()
            self.assertEqual(view.state["mouseMode"], pg.ViewBox.RectMode)
            before = view.viewRange()
            rect = first.rect()
            start = QPoint(int(rect.width() * .3), int(rect.height() * .3))
            end = QPoint(int(rect.width() * .7), int(rect.height() * .7))
            QTest.mousePress(
                first.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.ControlModifier, pos=start,
            )
            QTest.mouseMove(
                first.viewport(), end, delay=20,
            )
            QTest.mouseRelease(
                first.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.ControlModifier, pos=end,
            )
            APP.processEvents()
            zoomed = view.viewRange()
            self.assertLess(zoomed[0][1] - zoomed[0][0], .9 * (before[0][1] - before[0][0]))
            page.reset_views()
            APP.processEvents()
            self.assertEqual(view.viewRange(), before)
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_die_seq_plot_uses_real_missing_sequence_numbers(self):
        """The curve is continuous; wafers are appended and labelled below the axis."""
        window = CorrelationWindow()
        try:
            window.load_path(ROOT / "sample_data" / "OCD_measurement_data.csv")
            self.select_parameters(window, {"OCD_H1", "OCD_H2"})
            window.tabs.setCurrentIndex(3)
            page = window.sequence_page
            page.draw_plot()
            page.ensure_export_figure()   # the export mirror is built on demand
            APP.processEvents()
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.plot_widgets), 2)
            self.assertEqual([wafer for _center, wafer in page.wafer_ticks],
                             ["AIT0137.00-19", "AIT0137.00-19", "AIT0161.00-10",
                              "AIT0161.00-10", "AIT0161.00-11", "AIT0161.00-11"])
            self.assertEqual([center for center, _wafer in page.wafer_ticks],
                             [39.5, 119.5, 199.5, 279.5, 359.5, 439.5])

            first = page.plot_widgets[0]
            x, values = first.getPlotItem().listDataItems()[0].getData()
            self.assertEqual(len(x), 480)
            self.assertEqual(len(values), 480)
            np.testing.assert_allclose(np.diff(x), 1.0)  # one line, no gap between sets
            boundaries = list(first.wafer_boundaries.positions)
            self.assertEqual(boundaries, [79.5, 159.5, 239.5, 319.5, 399.5])

            view = first.getPlotItem().getViewBox()
            drawn = view.viewRange()
            other = page.plot_widgets[1].getPlotItem().getViewBox().viewRange()
            center = first.rect().center()
            QTest.mouseMove(first.viewport(), center)
            APP.processEvents()
            wheel = QWheelEvent(QPointF(center), QPointF(first.mapToGlobal(center)),
                                QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
                                Qt.KeyboardModifier.ControlModifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            APP.sendEvent(first.viewport(), wheel)
            APP.processEvents()
            self.assertNotEqual(view.viewRange(), drawn)
            self.assertEqual(page.plot_widgets[1].getPlotItem().getViewBox().viewRange(), other)
            page.reset_views()
            APP.processEvents()
            self.assertEqual(view.viewRange(), drawn)
            page.copy_png()
            self.assertFalse(APP.clipboard().image().isNull())
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_trend_auto_range_keeps_tight_x_extent_and_visible_right_frame(self):
        """Auto Range must not restore side gaps or collapse the right plot border."""
        window = CorrelationWindow()
        try:
            window.show()
            window.resize(1180, 760)
            window.load_path(ROOT / "sample_data" / "OCD_measurement_data.csv")
            self.select_parameters(window, {"OCD_H1"})
            window.tabs.setCurrentIndex(3)
            page = window.sequence_page
            page.draw_plot()
            APP.processEvents()

            plot = page.plot_widgets[0].getPlotItem()
            view = plot.getViewBox()
            _positions, values = plot.listDataItems()[0].getData()
            midpoint = float(np.nanmean(values))
            view.setYRange(midpoint - .1, midpoint + .1, padding=0)
            plot.autoBtnClicked()
            APP.processEvents()

            x_range = view.viewRange()[0]
            self.assertAlmostEqual(x_range[0], page.x_range[0])
            self.assertAlmostEqual(x_range[1], page.x_range[1])
            y_range = view.viewRange()[1]
            self.assertLessEqual(y_range[0], float(np.nanmin(values)))
            self.assertGreaterEqual(y_range[1], float(np.nanmax(values)))
            right_axis = plot.getAxis("right")
            self.assertTrue(right_axis.isVisible())
            self.assertGreater(right_axis.geometry().width(), 0)
            self.assertGreater(view.border.widthF(), 0)
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_missing_die_sequence_numbers_stay_real(self):
        frame = pd.DataFrame({
            "Wafer ID": ["W1", "W1", "W1", "W2", "W2"],
            "Die Seq": [1, 4, 9, 2, 8],
            "FIELD X": [0, 1, 2, 0, 1], "FIELD Y": [0, 0, 0, 1, 1],
            "Value A": [10, 11, 12, 20, 21], "Value B": [3, 5, 4, 8, 9],
        })
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Missing Die Seq fixture")
            page = window.sequence_page
            page.draw_plot()
            page.ensure_export_figure()   # the export mirror is built on demand
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(page.figure.axes[0]._die_sequence_values, [[1, 4, 9], [2, 8]])
            self.assertEqual(page.figure.axes[0]._wafer_ids, ["W1", "W2"])
            visible_ticks = {text.get_text() for text in page.figure.axes[0].get_xticklabels()}
            self.assertTrue({"1", "4", "9", "2", "8"}.issubset(visible_ticks))
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_first_cell_paste_auto_selects_numeric_columns(self):
        window = CorrelationWindow()
        try:
            window.sheet.setCurrentIndex(window.model.index(0, 0))
            APP.clipboard().setText(
                "Wafer ID\tX(mm)\tY(mm)\tMSE\tGOF\tNGOF\tLBH\tregIter\tCINDEX\tValue A\tValue B\n"
                "W1\t0\t0\t1\t1\t0.9\t0\t10\t1\t10\t30\n"
                "W2\t1\t1\t2\t1\t0.9\t0\t11\t1\t20\t40"
            )
            window.sheet.paste()
            window.recognize()
            self.assertEqual(set(window.selection["metrics"]), {"Value A", "Value B"})
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_fit_report_bookkeeping_columns_are_not_parameters(self):
        """A SME fit report carries OCD model parameters among its bookkeeping."""
        window = CorrelationWindow()
        try:
            window.sheet.setCurrentIndex(window.model.index(0, 0))
            APP.clipboard().setText(
                "Cur SME File Path\tWafer ID\tLot ID\tTool SN\tPAD Name\tDie Seq\t"
                "FIELD X\tFIELD Y\tSeq\tX(mm)\tY(mm)\tLogical ID\tMSE\tGOF\tNGOF\t"
                "LBH\tfitTime\tregIter\tCINDEX\tASi_BCD\tSi_SWA1\tM1_ratio\n"
                "c:/sme/a.csv\tW1\tL1\tT1\tPAD\t1\t0\t0\t1\t0\t0\t1001\t"
                "1.2\t0.99\t0.98\t0\t0.5\t8\t3\t45.5\t80\t0.02"
            )
            window.sheet.paste()
            window.recognize()
            self.assertEqual(
                set(window.selection["metrics"]),
                {"ASi_BCD", "Si_SWA1", "M1_ratio"},
            )
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_module_specific_defaults_for_new_table(self):
        frame = pd.DataFrame({
            "Wafer ID": ["W1", "W2"], "X(mm)": [0, 1], "Y(mm)": [0, 1],
            "MSE": [1, 2], "GOF": [1, 1], "CINDEX": [4, 5],
            "Value A": [10, 20], "Value B": [30, 40],
        })
        wafer, correlation = WaferMapWindow(), CorrelationWindow()
        try:
            wafer.set_table(frame, "Clipboard")
            correlation.set_table(frame, "Clipboard")
            self.assertEqual(len(wafer.selection["wafers"]), 2)
            self.assertEqual(len(correlation.selection["wafers"]), 2)
            self.assertEqual(wafer.selection["metrics"], [])
            self.assertEqual(set(correlation.selection["metrics"]), {"Value A", "Value B"})
        finally:
            for window in (wafer, correlation):
                window.model.undo.setClean()
                window.close()
                window.deleteLater()
            APP.processEvents()

    def test_lmfit_pair_and_rsq_sorting(self):
        x = np.linspace(-5, 5, 31)
        frame = pd.DataFrame({"A": x, "B": 2 * x + 1, "C": x ** 2})
        fit = fit_numeric_pair(frame, "A", "B")
        self.assertAlmostEqual(fit.slope, 2)
        self.assertAlmostEqual(fit.intercept, 1)
        self.assertAlmostEqual(fit.rsquared, 1)
        fits, errors = pairwise_linear_fits(frame, ["A", "B", "C"])
        self.assertFalse(errors)
        self.assertEqual((fits[0].x_name, fits[0].y_name), ("A", "B"))
        self.assertEqual([fit.rsquared for fit in fits],
                         sorted((fit.rsquared for fit in fits), reverse=True))

    def test_invalid_pairs_are_skipped(self):
        frame = pd.DataFrame({"A": [1, 2, 3], "B": [4, 4, 4], "C": [1, None, None]})
        fits, errors = pairwise_linear_fits(frame, ["A", "B", "C"])
        self.assertEqual(fits, [])
        self.assertEqual(len(errors), 3)

    def test_more_than_forty_correlation_columns_keep_every_fit_and_paginate(self):
        names = [f"P{index:02}" for index in range(41)]
        x = np.arange(1., 4.)
        frame = pd.DataFrame({"Wafer ID": ["W1"] * 3,
                              **{name: (index + 1) * x + index for index, name in enumerate(names)}}).astype(str)
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Many parameters")
            self.select_parameters(window, names)
            page = window.correlation_page
            page.selector.selectAll()
            page.draw_plot()
            wait_for_correlation_render(page)
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.all_fits), 41 * 40 // 2)
            self.assertEqual(len(page.plot_widgets), int(page.page_size.currentText()))
            page.set_page(page.page_count() - 1)
            wait_for_correlation_render(page)
            self.assertEqual(len(page.page_fits()), 4)
            self.assertEqual(len(page.plot_widgets), 4)
            self.assertEqual(set(page.parameter_filter.names), set(names))
            pd.testing.assert_frame_equal(window.model.document_frame(), frame)
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_more_than_thirty_trend_parameters_keep_every_curve_and_source_value(self):
        names = [f"P{index:02}" for index in range(31)]
        x = np.arange(1., 4.)
        frame = pd.DataFrame({"Wafer ID": ["W1"] * 3, "Die Seq": [1, 2, 3],
                              **{name: (index + 1) * x + index for index, name in enumerate(names)}}).astype(str)
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Many parameters")
            self.select_parameters(window, names)
            page = window.sequence_page
            page.selector.selectAll()
            page.draw_plot()
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.panel_specs), 31)
            self.assertEqual(len(page.plot_widgets), 31)
            self.assertEqual(set(page.parameter_filter.names), set(names))
            for panel, plot in zip(page.panel_specs, page.plot_widgets):
                np.testing.assert_array_equal(plot.listDataItems()[0].yData, frame[panel["metric"]].astype(float))
            pd.testing.assert_frame_equal(window.model.document_frame(), frame)
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_large_parameter_lists_draw_only_the_selected_boxes(self):
        names = [f"P{index:02}" for index in range(41)]
        x = np.arange(1., 4.)
        frame = pd.DataFrame({"Wafer ID": ["W1"] * 3, "Die Seq": [1, 2, 3],
                              **{name: (index + 1) * x for index, name in enumerate(names)}})
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Many available parameters")
            self.select_parameters(window, names)
            key = window.selection["wafers"][0]
            for page in (window.correlation_page, window.sequence_page):
                with self.subTest(page=type(page).__name__):
                    page.selector.set_selected_cells({(key, names[0]), (key, names[-1])})
                    page.draw_plot()
                    wait_for_correlation_render(page)
                    self.assertTrue(page.ready, page.status.text())
                    if page is window.correlation_page:
                        self.assertEqual(len(page.all_fits), 1)
                        self.assertEqual({page.all_fits[0].x_name, page.all_fits[0].y_name}, {names[0], names[-1]})
                    else:
                        self.assertEqual({panel["metric"] for panel in page.panel_specs}, {names[0], names[-1]})
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_large_ref_raw_parameter_lists_keep_cross_correlations_and_trend_sources(self):
        reference_names = [f"Ref{index:02}" for index in range(20)]
        raw_names = [f"Raw{index:02}" for index in range(21)]
        x = np.arange(1., 4.)
        reference = pd.DataFrame({name: (index + 1) * x for index, name in enumerate(reference_names)}).astype(str)
        raw = pd.DataFrame({"Wafer ID": ["W1"] * 3, "Die Seq": [1, 2, 3],
                            **{name: (index + 1) * x + 1 for index, name in enumerate(raw_names)}}).astype(str)
        mappings = tuple(ParameterMapping(str(index), ref, source)
                         for index, (ref, source) in enumerate(zip(reference_names, raw_names)))
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, mappings)
            self.select_parameters(window, raw_names)
            self.assertEqual(len(window.selection["metrics"]), 41)
            for page in (window.correlation_page, window.sequence_page):
                with self.subTest(page=type(page).__name__):
                    page.selector.selectAll()
                    page.draw_plot()
                    wait_for_correlation_render(page)
                    self.assertTrue(page.ready, page.status.text())
                    if page is window.correlation_page:
                        self.assertEqual(len(page.all_fits), 41 * 40 // 2)
                        self.assertTrue(any(fit.parameter_keys == (("Reference", reference_names[-1]),
                                                                 ("Raw Data", raw_names[-1])) for fit in page.all_fits))
                    else:
                        self.assertEqual(len(page.panel_specs), 41)
                        page.parameter_filter.buttons[("Raw Data", raw_names[-1])].click()
                        self.assertEqual([(panel["source"]["name"], panel["metric"]) for panel in page.display_panel_specs()],
                                         [("Raw Data", raw_names[-1])])
            pd.testing.assert_frame_equal(window.raw_model.document_frame(), raw)
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_more_than_sixteen_selected_columns_can_be_drawn(self):
        x = np.linspace(-2, 2, 12)
        frame = pd.DataFrame({"Wafer ID": ["W1"] * len(x), "A": x, "B": 3 * x + 2})
        for index in range(15):
            frame[f"Constant {index}"] = index
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Clipboard")
            self.assertEqual(len(window.selection["metrics"]), 17)
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.draw_plot()
            wait_for_correlation_render(page)
            page.ensure_export_figure()   # the export mirror is built on demand
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(len(page.all_fits), 1)
            self.assertEqual(len(page.figure.axes), 1)
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_passing_correlation_fits_are_paginated_without_truncation(self):
        x = np.linspace(-2, 2, 12)
        frame = {"Wafer ID": ["W1"] * len(x)}
        for index in range(6):
            frame[f"P{index + 1}"] = (index + 1) * x + index
        window = CorrelationWindow()
        try:
            window.set_table(pd.DataFrame(frame), "Pagination fixture")
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.min_rsq.setValue(0)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()

            self.assertEqual(len(page.fits), 15)
            self.assertEqual(len(page.plot_widgets), 12)
            self.assertEqual(page.page_label.text(), "Page 1 / 2")
            self.assertIn("showing 1–12 of 15", page.status.text())
            self.assertFalse(page.previous_page.isEnabled())
            self.assertTrue(page.next_page.isEnabled())

            page.next_page.click()
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets), 3)
            self.assertEqual(page.page_label.text(), "Page 2 / 2")
            self.assertIn("showing 13–15 of 15", page.status.text())
            heading = page.panel_hosts[0].findChild(QLabel, "panelTitle").text()
            self.assertIn("rank 13", heading)

            page.page_size.setCurrentText("6")
            wait_for_correlation_render(page)
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets), 6)
            self.assertEqual(page.page_label.text(), "Page 1 / 3")
            self.assertIn("showing 1–6 of 15", page.status.text())
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_partial_correlation_page_keeps_the_full_page_panel_size(self):
        """A short final page leaves empty cells instead of stretching its plots."""
        x = np.linspace(-2, 2, 12)
        frame = {"Wafer ID": ["W1"] * len(x)}
        for index in range(6):
            frame[f"P{index + 1}"] = (index + 1) * x + index
        window = CorrelationWindow()
        try:
            window.resize(1500, 950)
            window.show()
            window.set_table(pd.DataFrame(frame), "Partial page fixture")
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.columns.setCurrentText("4")
            page.min_rsq.setValue(0)
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()

            full_page_size = page.panel_hosts[0].size()
            page.next_page.click()
            wait_for_correlation_render(page)
            APP.processEvents()

            self.assertEqual(len(page.panel_hosts), 3)
            for panel in page.panel_hosts:
                self.assertLessEqual(
                    abs(panel.width() - full_page_size.width()), 3,
                    (full_page_size, panel.size(),
                     [row.sizes() for row in page.plot_host.row_splitters]),
                )
                self.assertLessEqual(
                    abs(panel.height() - full_page_size.height()), 3,
                    (full_page_size, panel.size()),
                )
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_all_passing_correlation_pages_can_be_exported(self):
        x = np.linspace(-2, 2, 12)
        frame = {"Wafer ID": ["W1"] * len(x)}
        for index in range(6):
            frame[f"P{index + 1}"] = (index + 1) * x + index
        window = CorrelationWindow()
        try:
            window.set_table(pd.DataFrame(frame), "Export pagination fixture")
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.min_rsq.setValue(0)
            page.resolution.setCurrentText("Standard")
            page.draw_plot()
            wait_for_correlation_render(page)
            APP.processEvents()

            with TemporaryDirectory() as folder:
                target = Path(folder) / "correlation.png"
                with patch.object(
                    QFileDialog, "getSaveFileName",
                    return_value=(str(target), "PNG (*.png)"),
                ):
                    page.export_all_pages()
                self.assertTrue((Path(folder) / "correlation_01.png").exists())
                self.assertTrue((Path(folder) / "correlation_02.png").exists())
            self.assertIn("Exported all 15 fits across 2 pages", page.status.text())
            self.assertEqual(page.page_label.text(), "Page 1 / 2")
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_window_reuses_data_tab_and_draws_ranked_array(self):
        window = CorrelationWindow()
        try:
            window.load_path(ROOT / "sample_data" / "OCD_measurement_data.csv")
            self.assertEqual(window.tabs.count(), 5)
            self.assertEqual(window.tabs.tabText(0), "1. Ref Data")
            self.assertEqual(window.tabs.tabText(1), "2. Raw Data")
            self.assertEqual(window.tabs.tabText(2), "3. Correlation")
            self.assertEqual(window.tabs.tabText(3), "4. Trend")
            self.assertEqual(window.tabs.tabText(4), "5. Wafer Mean / Sigma")
            self.assertGreater(window.sheet.model().rowCount(), 0)
            self.assertEqual(len(window.selection["metrics"]), 15)
            tree = window.parameter_list
            tree.blockSignals(True)
            for index in range(tree.topLevelItemCount()):
                item = tree.topLevelItem(index)
                if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    item.setCheckState(0, Qt.CheckState.Checked if item.text(0) in
                                       {"OCD_H1", "OCD_H2", "OCD_H3"} else Qt.CheckState.Unchecked)
            tree.blockSignals(False)
            window.update_plan()
            window.tabs.setCurrentIndex(2)
            page = window.correlation_page
            page.draw_plot()
            wait_for_correlation_render(page)
            page.ensure_export_figure()   # the export mirror is built on demand
            self.assertTrue(page.ready, page.status.text())
            self.assertEqual(page.copy_shortcut.key(), QKeySequence(QKeySequence.StandardKey.Copy))
            self.assertEqual(page.min_rsq.value(), .5)
            self.assertEqual(len(page.all_fits), 3)
            self.assertEqual(len(page.fits), 1)
            scores = [fit.rsquared for fit in page.fits]
            self.assertEqual(scores, sorted(scores, reverse=True))
            self.assertTrue(all(score > .5 for score in scores))
            self.assertEqual(len(page.figure.axes), 1)
            self.assertIn("vs", page.figure.axes[0].get_title(loc="center"))
            self.assertIn("R² > 0.50", page.status.text())
            self.assertEqual(page.resolution.currentText(), get_settings()["resolution"])
            page.min_rsq.setValue(.1)
            QTest.qWait(220)
            # qWait can finish during a paint with this timer already due.
            # Dispatch the queued event; do not extend the debounce wait.
            APP.processEvents()
            self.assertEqual(len(page.fits), 2,
                             f"threshold={page.min_rsq.value()}, scores={[fit.rsquared for fit in page.all_fits]}, "
                             f"filter pending={page.update_timer.isActive()}")
            page.min_rsq.setValue(.95)
            QTest.qWait(220)
            APP.processEvents()
            self.assertFalse(page.ready)
            self.assertEqual(page.fits, [])
            self.assertEqual(len(page.all_fits), 3)
            self.assertGreaterEqual(page.figure.texts[0].get_fontsize(), 15)
            page.min_rsq.setValue(.5)
            QTest.qWait(220)
            APP.processEvents()
            self.assertTrue(page.ready)
            self.assertEqual(len(page.fits), 1)
            page.copy_png()
            self.assertFalse(APP.clipboard().image().isNull())

            window.tabs.setCurrentIndex(3)
            sequence = window.sequence_page
            sequence.draw_plot()
            wait_for_correlation_render(sequence)
            sequence.ensure_export_figure()   # the export mirror is built on demand
            self.assertTrue(sequence.ready, sequence.status.text())
            self.assertEqual(sequence.wafer_column, "Wafer ID")
            self.assertEqual(sequence.die_column, "Die Seq")
            self.assertEqual(len(sequence.figure.axes), 3)
            self.assertEqual({axis.get_title() for axis in sequence.figure.axes},
                             {"OCD_H1", "OCD_H2", "OCD_H3"})
            self.assertTrue(all(axis._die_sequence_values for axis in sequence.figure.axes))
            self.assertTrue(all(axis._wafer_ids for axis in sequence.figure.axes))
            self.assertTrue(all(axis.get_xlabel() == "Die Seq" for axis in sequence.figure.axes))
            self.assertEqual(sequence.copy_shortcut.key(), QKeySequence(QKeySequence.StandardKey.Copy))
        finally:
            window.model.undo.setClean()
            window.close()
            window.deleteLater()
            APP.processEvents()

    def _overlay_page(self, metrics=("DP [nm]", "EW [V]")):
        frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4 + ["W2"] * 4,
            "Die Seq": [1, 2, 3, 4] * 2,
            "DP [nm]": [1.0, 2.0, np.nan, 4.0, 5.0, 6.0, 7.0, 8.0],
            "EW [V]": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0],
            "TG [nm]": [2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0],
            "UC [s]": [8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0],
        })
        window = CorrelationWindow()
        window.set_table(frame, "Overlay fixture")
        self.select_parameters(window, set(metrics))
        window.tabs.setCurrentIndex(3)
        page = window.sequence_page
        page.overlay = {}
        page.selector.selectAll()
        page.draw_plot()
        wait_for_correlation_render(page)
        APP.processEvents()
        return window, page

    def test_legacy_single_compare_setting_is_normalised_to_a_list(self):
        settings_module._current["trend_overlay"] = {"DP [nm]": "EW [V]"}
        page = sequence_module.SequencePage()
        try:
            self.assertEqual(page.overlay, {"DP [nm]": ["EW [V]"]})
        finally:
            page.deleteLater()
            APP.processEvents()

    def test_source_compare_setting_restores_table_and_parameter_pairs(self):
        settings_module._current["trend_source_overlay"] = {
            "version": 1,
            "panels": [{
                "source": "Reference",
                "metric": "DP",
                "comparisons": [{"source": "Raw Data", "metric": "DP"}],
            }],
        }
        page = sequence_module.SequencePage()
        try:
            self.assertEqual(
                page.source_overlay,
                {("Reference", "DP"): [("Raw Data", "DP")]},
            )
        finally:
            page.deleteLater()
            APP.processEvents()

    def test_trend_right_click_keeps_native_plot_options_only(self):
        window, page = self._overlay_page()
        try:
            widget = page.plot_widgets[0]
            self.assertEqual(widget.contextMenuPolicy(),
                             Qt.ContextMenuPolicy.DefaultContextMenu)
            native = widget.getPlotItem().getViewBox().getMenu(None)
            native.aboutToShow.emit()
            texts = [action.text() for action in native.actions()]
            self.assertNotIn("叠加对比…", texts)
            self.assertNotIn("解除对比", texts)
            self.assertIn("View All", texts)
            self.assertNotIn("Restore all removed points", texts)
            self.assertTrue(native.actions()[texts.index("Restore Removed Selection") + 1].isSeparator())
        finally:
            window.model.undo.setClean()
            window.close()

    def test_trend_overlay_control_sits_beside_the_plot(self):
        window, page = self._overlay_page()
        try:
            window.show()
            APP.processEvents()
            widget, panel = page.plot_widgets[0], page.panel_hosts[0]
            control = panel.side_widget
            self.assertIsInstance(control, QWidget)
            add = next(button for button in control.findChildren(QPushButton)
                       if button.text() == "Add Compare")
            self.assertTrue(add.isEnabled())
            self.assertFalse(control.findChildren(QComboBox))
            self.assertGreaterEqual(
                control.mapTo(panel, QPoint(0, 0)).x(),
                widget.mapTo(panel, QPoint(0, 0)).x() + widget.width(),
            )
            # The control frame spans the plot's height, and its buttons keep
            # their own height at the top of the column.
            self.assertAlmostEqual(control.height(), widget.height(), delta=2)
            self.assertEqual(add.height(), 28)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_single_trend_stays_compact_when_the_window_is_taller(self):
        """A lone Trend leaves space below instead of filling the whole page."""
        window, page = self._overlay_page(("DP [nm]",))
        try:
            window.resize(1500, 1100)
            window.show()
            QTest.qWait(30)
            panel = page.panel_hosts[0]
            self.assertEqual(panel.height(), 320)
            self.assertGreater(page.interactive_scroll.viewport().height(), panel.height() * 2)
            self.assertEqual(panel.mapTo(page.interactive_scroll.viewport(), QPoint(0, 0)).y(), 0)
            page.ensure_export_figure()
            export_size = page.figure.get_size_inches().copy()
            window.resize(1500, 1400)
            QTest.qWait(30)
            self.assertEqual(panel.height(), 320)
            page.ensure_export_figure()
            np.testing.assert_array_equal(page.figure.get_size_inches(), export_size)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_trend_filter_and_columns_keep_compact_rows_without_replacing_curves(self):
        """Fewer visible Trends leave spare space; more Trends scroll below."""
        window, page = self._overlay_page(("DP [nm]", "EW [V]", "TG [nm]", "UC [s]"))
        try:
            window.resize(1500, 1100)
            window.show()
            page.columns.setCurrentText("1")
            QTest.qWait(30)
            self.assertEqual([panel.height() for panel in page.panel_hosts], [320] * 4)
            self.assertGreater(page.interactive_scroll.verticalScrollBar().maximum(), 0)
            source = window.model.document_frame().copy()
            plot = page.plot_widgets[0]
            curves = plot.listDataItems()
            view = plot.getViewBox()
            view.setRange(xRange=(1.5, 6.5), yRange=(1, 7), padding=0)
            zoom = view.viewRange()

            page.parameter_filter.buttons["DP [nm]"].click()
            QTest.qWait(30)
            self.assertEqual([panel.height() for panel in page.panel_hosts if panel.isVisible()], [320])
            self.assertEqual(page.interactive_scroll.verticalScrollBar().maximum(), 0)
            self.assertEqual(plot.listDataItems(), curves)
            self.assertEqual(view.viewRange(), zoom)

            page.parameter_filter.buttons[None].click()
            page.columns.setCurrentText("2")
            window.resize(1500, 1400)
            QTest.qWait(30)
            self.assertEqual([panel.height() for panel in page.panel_hosts], [320] * 4)
            self.assertEqual(view.viewRange(), zoom)
            pd.testing.assert_frame_equal(window.model.document_frame(), source)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_trend_overlay_control_is_disabled_without_a_second_parameter(self):
        window, page = self._overlay_page(("DP [nm]",))
        try:
            add = next(button for button in page.panel_hosts[0].side_widget
                       .findChildren(QPushButton) if button.text() == "Add Compare")
            self.assertFalse(add.isEnabled())
        finally:
            window.model.undo.setClean()
            window.close()

    def test_trend_page_keeps_its_scroll_position_when_a_comparison_is_added(self):
        """Adding a comparison must not throw the panel list back to the top."""
        window, page = self._overlay_page(("DP [nm]", "EW [V]", "TG [nm]"))
        try:
            window.resize(1200, 420)
            window.show()
            APP.processEvents()
            bar = page.interactive_scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
            APP.processEvents()
            scrolled = bar.value()
            self.assertGreater(scrolled, 0)

            page.add_compare("DP [nm]")
            # The offset must already be back before the next paint, otherwise
            # the page visibly jumps to the top and returns.
            self.assertEqual(
                page.interactive_scroll.verticalScrollBar().value(), scrolled
            )
            APP.processEvents()
            self.assertEqual(
                page.interactive_scroll.verticalScrollBar().value(), scrolled
            )
        finally:
            window.model.undo.setClean()
            window.close()

    def test_add_compare_creates_multiple_combo_rows_without_hiding_base_panels(self):
        window, page = self._overlay_page(("DP [nm]", "EW [V]", "TG [nm]"))
        try:
            window.resize(1500, 900)
            window.show()
            APP.processEvents()
            initial_plot_width = page.plot_widgets[0].width()
            initial_control_width = page.panel_hosts[0].side_widget.width()
            control = page.panel_hosts[0].side_widget
            add = next(button for button in control.findChildren(QPushButton)
                       if button.text() == "Add Compare")
            add.click()
            APP.processEvents()
            self.assertEqual(page.overlay, {"DP [nm]": ["EW [V]"]})
            self.assertEqual(len(page.plot_widgets), 3)
            self.assertEqual(page.plot_widgets[0].width(), initial_plot_width)
            self.assertEqual(page.panel_hosts[0].side_widget.width(),
                             initial_control_width)
            control = page.panel_hosts[0].side_widget
            boxes = control.findChildren(QComboBox)
            self.assertEqual([box.currentText() for box in boxes], ["EW [V]"])
            add = next(button for button in control.findChildren(QPushButton)
                       if button.text() == "Add Compare")
            add.click()
            APP.processEvents()
            self.assertEqual(page.overlay,
                             {"DP [nm]": ["EW [V]", "TG [nm]"]})
            self.assertEqual(len(page.plot_widgets), 3)
            self.assertEqual(page.plot_widgets[0].width(), initial_plot_width)
            self.assertEqual(page.panel_hosts[0].side_widget.width(),
                             initial_control_width)
            boxes = page.panel_hosts[0].side_widget.findChildren(QComboBox)
            self.assertEqual([box.currentText() for box in boxes],
                             ["EW [V]", "TG [nm]"])
            heading = page.panel_hosts[0].findChild(QLabel)
            self.assertIn("DP [nm]", heading.text())
            self.assertNotIn("+", heading.text())
        finally:
            window.model.undo.setClean()
            window.close()

    def test_compare_combo_wheel_switch_is_debounced_and_keeps_row(self):
        window, page = self._overlay_page(
            ("DP [nm]", "EW [V]", "TG [nm]", "UC [s]")
        )
        try:
            page.set_overlay("DP [nm]", "EW [V]")
            combo = page.panel_hosts[0].side_widget.findChild(QComboBox)
            self.assertEqual(combo.focusPolicy(), Qt.FocusPolicy.StrongFocus)
            combo.setFocus()
            event = QWheelEvent(
                QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.ScrollUpdate, False,
            )
            QApplication.sendEvent(combo, event)
            QApplication.sendEvent(combo, event)
            self.assertEqual(combo.currentText(), "UC [s]")
            QTest.qWait(180)
            APP.processEvents()
            self.assertEqual(page.overlay, {"DP [nm]": ["UC [s]"]})
            self.assertEqual(len(page.panel_hosts[0].side_widget.findChildren(QComboBox)), 1)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_copy_png_leaves_the_overlay_control_out_of_the_image(self):
        window, page = self._overlay_page()
        try:
            seen = []
            real = sequence_module.widget_to_qimage

            def spy(widget, scale, max_pixels, *, regions):
                control = page.panel_hosts[0].side_widget
                control_rect = control.rect().translated(control.mapTo(widget, QPoint()))
                seen.append(all(not source.intersects(control_rect) for source, _ in regions))
                return real(widget, scale, max_pixels, regions=regions)

            with patch("metrology_app.sequence_page.widget_to_qimage", side_effect=spy):
                page.copy_png()
            self.assertEqual(seen, [True])
            self.assertFalse(page.panel_hosts[0].side_widget.isHidden())
            self.assertFalse(APP.clipboard().image().isNull())
        finally:
            window.model.undo.setClean()
            window.close()

    def test_overlay_keeps_all_panels_and_adds_two_axes_to_primary(self):
        window, page = self._overlay_page()
        try:
            self.assertTrue(page.set_overlay("DP [nm]", "EW [V]"))
            self.assertEqual(len(page.plot_widgets), 2)
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 1)
            heading = page.panel_hosts[0].findChild(QLabel)
            self.assertIn("DP [nm]", heading.text())
            self.assertNotIn("+", heading.text())
        finally:
            window.model.undo.setClean()
            window.close()

    def test_overlay_uses_the_same_measurement_sets_for_both_parameters(self):
        window, page = self._overlay_page()
        try:
            page.set_overlay("DP [nm]", "EW [V]")
            widget = page.plot_widgets[0]
            primary_x = widget.getPlotItem().listDataItems()[0].getData()[0]
            secondary_x = widget.secondary_views[0].addedItems[0].getData()[0]
            np.testing.assert_array_equal(primary_x, secondary_x)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_same_unit_distant_scales_use_auto_second_axis(self):
        """The automatic ratio threshold can split distant same-unit curves."""
        frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4,
            "Seq": [1, 2, 3, 4],
            "ASi_BCD": [1000.0, 1100.0, 1200.0, 1150.0],
            "M1_BCDoff": [0.50, 0.60, 0.55, 0.62],
        })
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Scale fixture")
            self.select_parameters(window, {"ASi_BCD", "M1_BCDoff"})
            window.tabs.setCurrentIndex(3)
            page = window.sequence_page
            self.assertEqual(page.die_column, 'Seq')
            page.overlay = {}
            page.selector.selectAll()
            page.draw_plot()
            APP.processEvents()

            self.assertTrue(page.set_overlay("ASi_BCD", "M1_BCDoff"))
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 1)
            self.assertIn("第二根 Y 轴", page.status.text())
        finally:
            window.model.undo.setClean()
            window.close()

    def test_trend_axis_mode_and_decimal_ratio_are_saved(self):
        """Both the mode and decimal threshold follow saved selections."""
        frame = pd.DataFrame({
            "Wafer ID": ["W1"] * 4,
            "Die Seq": [1, 2, 3, 4],
            "ASi_BCD": [80.0, 100.0, 90.0, 95.0],
            "M1_BCDoff": [10.0, 12.0, 11.0, 11.5],
        })
        window = CorrelationWindow()
        try:
            window.set_table(frame, "Ratio fixture")
            self.select_parameters(window, {"ASi_BCD", "M1_BCDoff"})
            window.tabs.setCurrentIndex(3)
            page = window.sequence_page
            page.overlay = {}
            page.selector.selectAll()
            page.draw_plot()
            APP.processEvents()

            self.assertEqual(page.axis_mode_value(), "auto")
            self.assertEqual(page.axis_ratio_limit(), 1.0)
            self.assertTrue(page.set_overlay("ASi_BCD", "M1_BCDoff"))
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 1)
            page.axis_ratio.setValue(10)
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 0)

            page.axis_ratio.setValue(2.75)
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 1)
            page.axis_mode.setCurrentIndex(page.axis_mode.findData("single"))
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 0)

            state = window.selection_state()
            self.assertEqual(state["trend_axis_mode"], "single")
            self.assertEqual(state["trend_axis_ratio"], 2.75)
            window.sequence_page.restore_axis_mode("auto")
            window.sequence_page.restore_axis_ratio(10.0)
            self.assertEqual(page.axis_mode_value(), "auto")
            window.restore_selection(state)
            self.assertEqual(page.axis_mode_value(), "single")
            self.assertEqual(page.axis_ratio_limit(), 2.75)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_forced_single_axis_labels_mixed_units_on_screen_and_export(self):
        window, page = self._overlay_page(("DP [nm]", "EW [V]"))
        try:
            page.restore_axis_mode("single")
            self.assertTrue(page.set_overlay("DP [nm]", "EW [V]"))
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 0)
            self.assertIn("不同单位", page.status.text())
            self.assertIn(
                "Mixed units",
                page.plot_widgets[0].getPlotItem().getAxis("left").label.toPlainText(),
            )
            page.build_export_figure(page.panel_specs, page.view_groups)
            self.assertIn("Mixed units", page.figure.axes[0].get_ylabel())
        finally:
            window.model.undo.setClean()
            window.close()

    def test_remove_compare_keeps_one_panel_per_parameter(self):
        window, page = self._overlay_page()
        try:
            page.set_overlay("DP [nm]", "EW [V]")
            self.assertTrue(page.remove_overlay("DP [nm]", "EW [V]"))
            self.assertEqual(len(page.plot_widgets), 2)
            self.assertFalse(page.overlay)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_multiple_parameter_overlay_uses_additional_axes_and_new_colours(self):
        window, page = self._overlay_page(("DP [nm]", "EW [V]", "TG [nm]"))
        try:
            page.restore_axis_ratio(10)
            self.assertTrue(page.set_overlay("DP [nm]", "EW [V]"))
            self.assertTrue(page.set_overlay("DP [nm]", "TG [nm]"))
            self.assertEqual(page.overlay,
                             {"DP [nm]": ["EW [V]", "TG [nm]"]})
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 1)
            items = page.plot_widgets[0].getPlotItem().listDataItems()
            colours = {item.opts["pen"].color().name() for item in items}
            self.assertNotIn("#ed7d31", colours)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_multiple_different_units_receive_multiple_linked_y_axes(self):
        window, page = self._overlay_page(("DP [nm]", "EW [V]", "UC [s]"))
        try:
            self.assertTrue(page.set_overlay("DP [nm]", "EW [V]"))
            self.assertTrue(page.set_overlay("DP [nm]", "UC [s]"))
            self.assertEqual(len(page.plot_widgets), 3)
            self.assertEqual(len(page.plot_widgets[0].secondary_views), 2)
            self.assertEqual(len(page.plot_widgets[0].secondary_axes), 2)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_separate_panel_mode_still_renders_one_widget_per_parameter(self):
        window, page = self._overlay_page()
        try:
            self.assertEqual(len(page.plot_widgets), 2)
            self.assertFalse(page.overlay)
        finally:
            window.model.undo.setClean()
            window.close()

    def test_export_figure_mirrors_the_overlay_and_keeps_wafer_labels(self):
        window, page = self._overlay_page()
        try:
            page.set_overlay("DP [nm]", "EW [V]")
            page.ensure_export_figure()
            self.assertEqual(len(page.figure.axes), 3)
            for axis in page.figure.axes:
                self.assertTrue(axis._die_sequence_values)
                self.assertTrue(axis._wafer_ids)
                self.assertTrue(hasattr(axis, "_wafer_group_labels"))
        finally:
            window.model.undo.setClean()
            window.close()

    def test_large_trend_export_fonts_keep_titles_and_wafer_metadata_in_separate_rows(self):
        window, page = self._overlay_page()
        try:
            frame = window.model.frame()
            frame["Lot ID"], frame["PAD Name"] = "LOT001", "ARRAY"
            window.set_table(frame, "Three-line wafer labels")
            self.select_parameters(window, {"DP [nm]", "EW [V]"})
            page.selector.selectAll()
            page.draw_plot()
            wait_for_correlation_render(page)
            self.assertTrue(page.set_overlay("DP [nm]", "EW [V]"))
            for size in (8, 16, 20):
                page.font_size.setCurrentText(str(size))
                page.ensure_export_figure()
                page.figure.canvas.draw()
                axes = [axis for axis in page.figure.axes if axis.get_title()]
                self.assertEqual(len(axes), 2)
                height = page.figure.bbox.height
                renderer = page.figure.canvas.get_renderer()
                for axis in axes:
                    title = axis.title.get_window_extent(renderer)
                    self.assertGreaterEqual(title.y0, 0)
                    self.assertLessEqual(title.y1, height)
                    for text in axis._wafer_group_labels:
                        if text.get_visible():
                            box = text.get_window_extent(renderer)
                            self.assertGreaterEqual(box.y0, 0)
                            self.assertLessEqual(box.y1, height)
                next_title = axes[1].title.get_window_extent(renderer)
                self.assertTrue(all(text.get_window_extent(renderer).y0 > next_title.y1 + 4
                                    for text in axes[0]._wafer_group_labels if text.get_visible()))
                lines = [line for axis in page.figure.axes for line in axis.lines
                         if line.get_label() in {"DP [nm]", "EW [V]"}]
                self.assertTrue(lines)
                self.assertTrue(all(len(line.get_xdata()) == 8 for line in lines))
        finally:
            window.document.force_close = True
            window.close()
            window.deleteLater()
            APP.processEvents()

    def test_workbook_compare_keeps_source_parameter_labels_and_base_colours(self):
        reference = pd.DataFrame({
            "Wafer ID": ["old"] * 3, "Die Seq": [1, 2, 3],
            "DP Ref": [1.0, 2.0, 3.0], "EW Ref": [3.0, 4.0, 5.0],
        })
        raw = pd.DataFrame({
            "Wafer ID": ["W1"] * 3, "Die Seq": [1, 2, 3],
            "DP Raw": [1.2, 2.2, 3.2], "EW Raw": [3.2, 4.2, 5.2],
        })
        mappings = (
            ParameterMapping("DP", "DP Ref", "DP Raw"),
            ParameterMapping("EW", "EW Ref", "EW Raw"),
        )
        window = CorrelationWindow()
        try:
            window.set_sources(reference, raw, mappings, "Preview")
            page = window.sequence_page
            page.selector.selectAll()
            page.draw_plot()
            window.refresh_timer.stop()
            page.input_refresh_timer.stop()
            reference_control = page.panel_hosts[0].side_widget
            add = next(button for button in reference_control.findChildren(QPushButton)
                       if button.text() == "Add Compare")
            add.click()
            reference_selector = page.panel_hosts[0].side_widget.findChild(QComboBox)
            available = {
                reference_selector.itemData(index): reference_selector.itemText(index)
                for index in range(reference_selector.count())
            }
            self.assertEqual(available[("Reference", "EW Ref")], "Reference · EW Ref")
            self.assertEqual(available[("Raw Data", "DP Raw")], "Raw Data · DP Raw")
            self.assertEqual(available[("Raw Data", "EW Raw")], "Raw Data · EW Raw")
            reference_selector.setCurrentIndex(
                next(index for index in range(reference_selector.count())
                     if reference_selector.itemData(index) == ("Raw Data", "DP Raw"))
            )
            QTest.qWait(180)
            APP.processEvents()
            self.assertEqual(len(page.plot_widgets), 4, page.status.text())
            reference_selector = page.panel_hosts[0].side_widget.findChild(QComboBox)
            self.assertEqual(reference_selector.currentText(), "Raw Data · DP Raw")
            self.assertEqual(reference_selector.currentData(), ("Raw Data", "DP Raw"))
            self.assertTrue(all(
                reference_selector.itemText(index).startswith(
                    ("Reference · ", "Raw Data · ")
                )
                for index in range(reference_selector.count())
            ))
            self.assertFalse(page.panel_hosts[2].side_widget.findChildren(QComboBox))
            def all_items(widget):
                items = list(widget.getPlotItem().listDataItems())
                items.extend(
                    item for view in widget.secondary_views
                    for item in view.addedItems if isinstance(item, pg.PlotDataItem)
                )
                return {item.name(): item for item in items}

            reference_items = all_items(page.plot_widgets[0])
            raw_items = all_items(page.plot_widgets[2])
            self.assertIn("Reference · DP Ref", reference_items)
            self.assertIn("Raw Data · DP Raw", reference_items)
            self.assertEqual(reference_items["Reference · DP Ref"]
                             .opts["pen"].color().name(), "#ed7d31")
            self.assertEqual(reference_items["Raw Data · DP Raw"]
                             .opts["pen"].color().name(), "#5b9bd5")
            _x, compared_values = reference_items["Raw Data · DP Raw"].getData()
            np.testing.assert_allclose(compared_values, [1.2, 2.2, 3.2])
            self.assertIn("Raw Data · DP Raw", raw_items)
            self.assertEqual(raw_items["Raw Data · DP Raw"]
                             .opts["pen"].color().name(), "#5b9bd5")
            page.ensure_export_figure()
            export_labels = {
                text.get_text()
                for text in page.figure.axes[0].get_legend().get_texts()
            }
            self.assertEqual(
                export_labels, {"Reference · DP Ref", "Raw Data · DP Raw"}
            )
            exported = page.export_plot_data()[0]['series']
            self.assertEqual([(item['name'], item.get('source')) for item in exported],
                             [('Reference · DP Ref', 'Reference'), ('Raw Data · DP Raw', 'Raw Data')])
        finally:
            window.raw_model.undo.setClean()
            window.reference_model.undo.setClean()
            window.close()


if __name__ == "__main__":
    unittest.main()
