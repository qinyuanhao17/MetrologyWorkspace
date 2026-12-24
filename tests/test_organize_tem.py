import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QPushButton, QToolTip

from metrology_app.module_registry import create_default_registry
from metrology_app.tem_data import Layer, statistics

APP = QApplication.instance() or QApplication([])


class TemStartupTests(unittest.TestCase):
    def test_start_empty(self):
        window = create_default_registry().create("organize_tem")
        self.addCleanup(window.deleteLater)
        self.assertEqual(window.layer, Layer())
        self.assertEqual(window.grid.rowCount(), 0)
        self.assertFalse(window.dirty)

    def test_only_new_and_open_until_layer_created(self):
        w = create_default_registry().create("organize_tem")
        self.addCleanup(w.deleteLater)
        w.show()
        APP.processEvents()
        buttons = {b.text(): b for b in w.findChildren(QPushButton) if b.isEnabled()}
        self.assertEqual(set(buttons), {"New", "Open…", "+  New TEM", "Open TEM…"})
        self.assertTrue(w.overlay.isVisible())
        self.assertEqual(w.overlay.geometry(), w.tabs.geometry())
        self.assertTrue(w.identity.isHidden())
        with patch.object(QInputDialog, "getText", return_value=("", False)):
            buttons["New"].click()
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")):
            buttons["Open…"].click()
        self.assertFalse(any(c.isEnabled() for c in w.layer_controls))
        self.assertTrue(w.overlay.isVisible())
        with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")) as save:
            QTest.keyClick(w, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
            save.assert_not_called()
        with patch.object(QInputDialog, "getText", return_value=("Lot", True)), patch.object(w, "parameters"):
            buttons["+  New TEM"].click()
        self.assertTrue(all(c.isEnabled() for c in w.layer_controls))
        self.assertTrue(w.overlay.isHidden())
        self.assertFalse(w.identity.isHidden())

    def test_open_empty_file_activates_controls(self):
        w = create_default_registry().create("organize_tem")
        self.addCleanup(w.deleteLater)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.tem.json"
            path.write_text('{"parameters": {}, "wafers": {}}', encoding="utf-8")
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                buttons = {b.text(): b for b in w.overlay.findChildren(QPushButton)}
                buttons["Open TEM…"].click()
        self.assertTrue(w.overlay.isHidden())
        self.assertTrue(all(c.isEnabled() for c in w.layer_controls))


class TemTests(unittest.TestCase):
    def test_equal_weight_and_exclusion(self):
        rows = [[["0", False], ["", False], ["900", True]], [["3", False], ["6", False]]]
        result = statistics(rows)
        self.assertEqual(
            [result[k] for k in ("Count", "Mean", "STD", "PosError", "NegError")], [3, 3, 3, 3, 3]
        )
        self.assertIsNone(statistics(rows[:1])["STD"])
        self.assertIsNone(statistics([])["Mean"])

    def setUp(self):
        self.win = create_default_registry().create("organize_tem")
        self.win.replace_layer(Layer.example())
        self.win.show()
        APP.processEvents()

    def tearDown(self):
        self.win.dirty = False
        self.win.close()
        self.win.deleteLater()
        APP.processEvents()

    def test_new_tem_name_and_first_save(self):
        w = self.win
        with (
            patch.object(QInputDialog, "getText", side_effect=[("A/B", True), ("Lot.2.tem.json", True)]),
            patch.object(w, "message") as warning,
            patch.object(w, "parameters") as parameters,
        ):
            w.new()
        warning.assert_called_once()
        parameters.assert_called_once()
        self.assertEqual(w.identity.text().strip(), "Lot.2  *")
        self.assertIsNone(w.path)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Renamed.tem.json"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")) as save:
                self.assertTrue(w.save())
            self.assertEqual(save.call_args.args[2], "Lot.2.tem.json")
            self.assertEqual(w.identity.text().strip(), path.name)

    def test_cancel_new_preserves_layer(self):
        w = self.win
        original = w.layer
        w.dirty = True
        with patch.object(QInputDialog, "getText", return_value=("", False)):
            w.new()
        self.assertIs(w.layer, original)
        self.assertTrue(w.dirty)

    def test_summary_and_save(self):
        w = self.win
        w.grid.item(0, 3).setText("0.00")
        w.tabs.setCurrentIndex(1)
        w.detail.setCurrentCell(0, 1)
        w.exclude(True)
        self.assertTrue(w.grid.item(0, 3).font().strikeOut())
        w.undo()
        self.assertFalse(w.grid.item(0, 3).font().strikeOut())
        w.redo()
        with tempfile.TemporaryDirectory() as tmp:
            w.path = Path(tmp) / "test.tem.json"
            self.assertTrue(w.save())
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(w.path), "")):
                w.open_file()
            self.assertEqual(w.grid.item(0, 3).source, ["0.00", True])
            w.replace_layer(Layer())
            self.assertEqual(w.grid.rowCount(), 0)

    def test_float_navigation(self):
        w = self.win
        w.show_float()
        APP.processEvents()
        grid = w.fgrid

        def enter(text, key):
            QTest.keyClicks(grid, text[0])
            APP.processEvents()
            editor = APP.focusWidget()
            self.assertIsNot(editor, grid)
            QTest.keyClicks(editor, text[1:])
            QTest.keyClick(editor, key)
            APP.processEvents()

        enter("7.42", Qt.Key.Key_Return)
        self.assertEqual(w.grid.item(0, 3).text(), "7.42")
        self.assertEqual(grid.currentColumn(), 2)
        grid.setCurrentCell(1, 3)
        enter("24", Qt.Key.Key_Return)
        self.assertEqual((grid.currentRow(), grid.currentColumn()), (2, 1))
        w.float_mode.setCurrentIndex(1)
        enter("12", Qt.Key.Key_Tab)
        enter("16", Qt.Key.Key_Return)
        self.assertEqual((grid.currentRow(), grid.currentColumn()), (3, 1))
        QTest.keyClick(grid, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        APP.processEvents()
        self.assertEqual(w.picture, 1)

    def test_pushpin_toggles_topmost_and_restores_grid_focus(self):
        w = self.win
        w.show_float()
        APP.processEvents()
        self.assertFalse(w.pin_button.icon().isNull())
        for enabled in (False, True):
            w.pin_button.click()
            QTest.qWaitForWindowActive(w.floating, 500)
            QTest.qWait(20)
            self.assertEqual(w.pin_button.isChecked(), enabled)
            self.assertEqual(bool(w.floating.windowFlags() & Qt.WindowType.WindowStaysOnTopHint), enabled)
            self.assertIs(APP.focusWidget(), w.fgrid)

    def test_excel_dialog_commits_active_editor_and_exports_all_sites(self):
        from openpyxl import load_workbook

        w = self.win
        w.grid.setFocus()
        w.grid.setCurrentCell(0, 3)
        QTest.keyClick(w.grid, Qt.Key.Key_7)
        APP.processEvents()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "layer.xlsx"
            with patch("metrology_app.tem_window.QDialog.exec", return_value=1), patch.object(
                QFileDialog, "getSaveFileName", return_value=(str(path), "")
            ):
                w.export_excel()
            book = load_workbook(path)
            self.assertEqual(book.sheetnames, ["TEM"])
            self.assertEqual(book.active["H6"].value, 7)
            self.assertEqual(len(book.active._charts), len(w.params))

    def test_tab_without_editor(self):
        w = self.win
        w.grid.setFocus()
        w.grid.setCurrentCell(1, 5)
        QTest.keyClick(w.grid, Qt.Key.Key_Tab)
        self.assertIs(APP.focusWidget(), w.grid)
        self.assertEqual(w.grid.currentColumn(), 7)
        QTest.keyClick(w.grid, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(w.grid.currentColumn(), 5)
        w.show_float()
        APP.processEvents()
        grid = w.fgrid
        for mode in (0, 1):
            w.float_mode.setCurrentIndex(mode)
            grid.setFocus()
            grid.setCurrentCell(0, 1)
            QTest.keyClick(grid, Qt.Key.Key_Tab)
            self.assertIs(APP.focusWidget(), grid)
            self.assertEqual((grid.currentRow(), grid.currentColumn()), (0, 2))
            QTest.keyClick(grid, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
            self.assertEqual(grid.currentColumn(), 1)
            grid.setCurrentCell(1, 3)
            QTest.keyClick(grid, Qt.Key.Key_Tab)
            self.assertEqual((grid.currentRow(), grid.currentColumn()), (2, 1))

    def test_raw_data_hover_shows_export_hint(self):
        w = self.win
        w.tabs.setCurrentIndex(2)
        APP.processEvents()
        for x in (6, w.raw.width() - 10):
            QTest.mouseMove(w.plot_mode)
            QTest.qWait(350)
            QTest.mouseMove(w.raw, QPoint(x, w.raw.height() // 2))
            QTest.qWait(50)
            self.assertTrue(QToolTip.isVisible())
            self.assertIn("Excel 图表均不绘制原始量测点", QToolTip.text())
        QToolTip.hideText()

    def test_overlay(self):
        w = self.win
        w.tabs.setCurrentIndex(2)
        w.plot_mode.setCurrentIndex(1)
        w.raw.setChecked(True)
        w.errors.setCurrentIndex(3)
        APP.processEvents()
        self.assertEqual(len(w.canvas.figure.axes), 4)
        self.assertEqual(len(w.canvas.figure.axes[0].get_xticks()), 4)
        self.assertEqual(len(w.canvas.figure.axes[0].get_legend().texts), 2)

    def test_picture_shortcut_preserves_last_entry(self):
        w = self.win
        w.show_float()
        APP.processEvents()
        QTest.keyClick(w.fgrid, Qt.Key.Key_7)
        APP.processEvents()
        QTest.keyClick(APP.focusWidget(), Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        APP.processEvents()
        self.assertEqual(w.picture, 1)
        self.assertEqual(w.grid.item(0, 3).text(), "7")

    def test_pinned_columns_and_paste(self):
        w = self.win
        w.resize(980, 660)
        APP.processEvents()
        w.grid.setCurrentCell(0, 3)
        QApplication.clipboard().setText("0\t1.234\n3\t4")
        QTest.keyClick(w.grid, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(w.grid.item(1, 4).text(), "4")
        w.undo()
        self.assertNotEqual(w.grid.item(1, 4).text(), "4")
        w.grid.horizontalScrollBar().setValue(150)
        APP.processEvents()
        self.assertTrue(w.grid.pinned.isVisible())
        self.assertEqual(w.grid.pinned.columnViewportPosition(0), 0)
