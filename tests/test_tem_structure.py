import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox, QFileDialog, QMenu
from openpyxl import load_workbook
from metrology_app.tem_window import TemWindow
from metrology_app.tem_entry import BatchEntry
from metrology_app.tem_structure import ParameterTable
from metrology_app.tem_data import Layer


APP = QApplication.instance() or QApplication([])
YES = QMessageBox.StandardButton.Yes


class StructureTests(unittest.TestCase):
    def setUp(self):
        self.w = TemWindow()
        self.w.show()
        self.w.replace_layer(
            Layer(
                {"P": 3, "Q": 2},
                {
                    "w1": {
                        "003": [
                            {
                                "P": [["0", False], ["42.00", True], ["1", False]],
                                "Q": [["2", False], ["4", False]],
                            },
                            {"P": [["5", False]], "Q": [["6", False]]},
                        ],
                        "S2": [{"P": [["11", False]], "Q": [["88", False]]}],
                    },
                    "w2": {"003": [{"P": [["7", False], ["0", True]], "Q": [["8", False]]}]},
                },
            )
        )
        APP.processEvents()

    def tearDown(self):
        self.w.dirty = False
        self.w.close()
        self.w.deleteLater()
        APP.processEvents()

    def test_wafer_entry_navigation_paste_and_undo(self):
        def fill(d):
            d.show()
            APP.processEvents()
            first = d.table.cellWidget(0, 0)
            QTest.keyClicks(first, "003")
            QTest.keyClick(first, Qt.Key.Key_Return)
            self.assertTrue(d.table.cellWidget(1, 0).hasFocus())
            d.paste(1, "w1\n003\n w3 \n\nw4")
            self.assertEqual(d.additions, ["003", "w3", "w4"])
            d.focus_row(7)
            QTest.keyClick(d.table.cellWidget(7, 0), Qt.Key.Key_Return)
            self.assertTrue(d.table.cellWidget(8, 0).hasFocus())
            d.accept()
            return d.result()

        with patch.object(BatchEntry, "exec", fill):
            self.w.add_wafer()
        self.assertEqual(list(self.w.layer.wafers), ["w1", "w2", "003", "w3", "w4"])
        self.w.undo()
        self.assertEqual(list(self.w.layer.wafers), ["w1", "w2"])

    def test_site_entry_scope_and_duplicates(self):
        def fill(d):
            d.paste(0, "003\nS2\n(5,0)\nS2")
            self.assertEqual(
                [d.table.item(row, 1).text() for row in range(3)],
                ["Already exists", "1 new, 1 exists", "2 new"],
            )
            self.assertEqual(d.additions, [("w2", "S2"), ("w1", "(5,0)"), ("w2", "(5,0)")])
            d.scope.setCurrentIndex(1)
            self.assertFalse(d.submit.isEnabled())
            d.selected.item(1).setSelected(True)
            d.count.setValue(2)
            self.assertEqual(d.additions, [("w2", "S2"), ("w2", "(5,0)")])
            return 1

        with patch.object(BatchEntry, "exec", fill):
            self.w.add_site()
        wafers = self.w.layer.wafers
        self.assertNotIn("(5,0)", wafers["w1"])
        self.assertEqual(len(wafers["w2"]["003"]), 1)
        self.assertEqual(len(wafers["w2"]["(5,0)"]), 2)
        self.w.undo()
        self.assertEqual(list(self.w.layer.wafers["w2"]), ["003"])

    def test_header_bands_insert_before_and_delete_all(self):
        w = self.w
        head = w.grid.horizontalHeader()

        def select(action, pos):
            with patch.object(
                QMenu, "exec", lambda menu, _: next(a for a in menu.actions() if a.text() == action)
            ):
                head.customContextMenuRequested.emit(pos)

        x = head.sectionViewportPosition(4) + 5
        select("Insert Pic Before", QPoint(x, 9))
        for _, _, pics in w.records:
            self.assertEqual(pics[0], {"P": [["", False], ["", False]], "Q": [["", False], ["", False]]})
        self.assertEqual(w.grid.item(0, 6).source, ["42.00", True])
        with patch.object(QMessageBox, "question", return_value=YES):
            select("Delete Pic", QPoint(x, 9))
            select("Delete Column", QPoint(x, 37))
        self.assertEqual(w.records[0][2][0]["P"], [["0", False], ["1", False]])
        self.assertEqual(w.records[0][2][0]["Q"], [["2", False]])
        self.assertEqual(w.records[1][2][0]["P"], [["11", False]])
        self.assertEqual(w.records[2][2][0]["P"], [["7", False]])
        self.assertEqual(w.grid.item(0, 5).text(), "5")
        w.undo()
        self.assertEqual(w.grid.item(0, 4).source, ["42.00", True])
        w.redo()
        self.assertEqual(w.grid.item(0, 4).source, ["1", False])

    def test_mixed_history_keeps_original_values_and_exclusions(self):
        w = self.w
        w.grid.item(0, 3).setText("7.123")
        w.edit_columns(0, 0, "after")
        w.grid.item(0, 4).setText("19")
        with patch.object(QMessageBox, "question", return_value=YES):
            w.remove_node(("w1", "003"))
        for _ in range(4):
            w.undo()
        self.assertEqual(w.grid.item(0, 3).source, ["0", False])
        self.assertEqual(w.grid.item(0, 4).source, ["42.00", True])
        for _ in range(4):
            w.redo()
        w.undo()
        self.assertEqual([w.grid.item(0, c).text() for c in range(3, 7)], ["7.123", "19", "42.00", "1"])
        self.assertTrue(w.grid.item(0, 5).source[1])

    def test_parameter_dialog_rename_reorder_delete_and_cancel(self):
        w = self.w
        w.canvas.axes_settings = {"P": {"Min": 0}, "Q": {"Max": 6}}
        w.edit_columns(0, None, "after")

        def draft(win, body):
            table = win.findChild(ParameterTable)
            with patch("metrology_app.tem_structure.QInputDialog.getText", return_value=("T", True)):
                table.run_action(0, "Rename…")
            table.run_action(0, "Move Down")
            return True

        with patch("metrology_app.tem_window.accepted", side_effect=draft):
            w.parameters()
        self.assertEqual(w.params, ["Q", "T"])
        self.assertEqual(w.canvas.axes_settings["T"], {"Min": 0})
        self.assertEqual(w.grid.item(1, 4).source, ["42.00", True])
        self.assertEqual(len(w.records[0][2][1]["T"]), 2)

        def remove(win, body):
            table = win.findChild(ParameterTable)
            table.run_action(1, "Delete Parameter")
            return ok

        with patch("metrology_app.tem_window.accepted", side_effect=remove), patch.object(
            QMessageBox, "question", return_value=YES
        ):
            for ok in (False, True):
                w.parameters()
                self.assertEqual(w.params, ["Q"] if ok else ["Q", "T"])
        self.assertNotIn("T", w.canvas.axes_settings)
        w.undo()
        self.assertEqual(w.grid.item(1, 4).source, ["42.00", True])
        w.undo()
        self.assertEqual(w.params, ["P", "Q"])

    def test_drag_targets_and_node_deletion(self):
        w = self.w
        t = w.tree
        t.drag_key = ("w1", "003")

        def below(key):
            rect = t.visualItemRect(w.nodes[key])
            return QPoint(rect.center().x(), rect.bottom() - 1)

        self.assertIsNone(t.target(below(("w2", "003"))))
        self.assertIsNone(t.target(below(("w2", None))))
        index, _ = t.target(below(("w1", "S2")))
        t.moved.emit(t.drag_key, index)
        self.assertEqual(w.records[0][:2], ("w1", "S2"))
        t.moved.emit(("w2", None), 0)
        self.assertEqual(w.records[0][:2], ("w2", "003"))
        self.assertEqual(w.grid.item(0, 3).text(), "7")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            t.removed.emit(("w2", None))
        self.assertEqual(len(w.records), 3)
        with patch.object(QMessageBox, "question", return_value=YES):
            t.removed.emit(("w1", None))
        self.assertEqual(len(w.records), 1)
        w.undo()
        self.assertEqual(w.records[2][:2], ("w1", "003"))
        w.tabs.setCurrentIndex(1)
        self.assertEqual(w.report.item(0, 0).text(), "w2")
        self.assertEqual(w.report.item(1, 1).text(), "S2")

    def test_empty_site_and_last_column_roundtrip(self):
        w = self.w
        w.show_float()
        with patch.object(QMessageBox, "question", return_value=YES):
            w.edit_columns(0, None, "delete")
        self.assertEqual(w.grid.item(0, 3).text(), "5")
        self.assertEqual(len(w.frames), 1)
        w.tabs.setCurrentIndex(1)
        w.report.setCurrentCell(1, 2)
        self.assertEqual(w.detail.rowCount(), 1)
        with tempfile.TemporaryDirectory() as tmp:
            w.path = Path(tmp) / "a.tem.json"
            self.assertTrue(w.save())
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(w.path), "")):
                w.open_file()
            self.assertEqual(len(w.frames), 1)
            self.assertEqual(len(w.records[1][2]), 0)
        with patch.object(QMessageBox, "question", return_value=YES):
            w.edit_columns(0, 0, "delete")
        self.assertFalse(w.frames)
        self.assertFalse(w.floating.isVisible())
        w.undo()
        self.assertEqual(w.grid.item(0, 3).text(), "5")

    def test_excel_never_draws_raw_points(self):
        w = self.w
        w.tabs.setCurrentIndex(2)
        w.plot_mode.setCurrentIndex(1)
        w.raw.setChecked(True)
        self.assertIn("Excel", w.raw.toolTip())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.xlsx"
            with patch("metrology_app.tem_window.QDialog.exec", return_value=1), patch.object(
                QFileDialog, "getSaveFileName", return_value=(str(path), "")
            ):
                w.export_excel()
            chart = load_workbook(path).active._charts[0]
            self.assertEqual([s.tx.v for s in chart.series], ["w1", "w2"])
            self.assertIsNotNone(chart.legend)
            self.assertTrue(w.raw.isChecked())

    def test_after_inserts_one_column_without_enabling_unavailable_gaps(self):
        w = self.w
        w.show_float()
        w.edit_columns(0, 2, "after")
        self.assertEqual(w.records[1][2][0]["P"], [["11", False], None, None, ["", False]])
        self.assertIsNone(w.grid.item(2, 5).source)
        self.assertIsNotNone(w.grid.item(2, 6).source)
        w.grid.item(2, 6).setText("33")
        w.tabs.setCurrentIndex(1)
        w.report.setCurrentCell(1, 2)
        self.assertEqual(w.report.item(1, 2).text(), "22.000")
        with tempfile.TemporaryDirectory() as tmp:
            w.path = Path(tmp) / "sparse.tem.json"
            self.assertTrue(w.save())
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(w.path), "")):
                w.open_file()
            self.assertIsNone(w.grid.item(2, 5).source)
            self.assertEqual(w.grid.item(2, 6).text(), "33")
        with patch.object(QMessageBox, "question", return_value=YES):
            w.edit_columns(0, 3, "delete")
        self.assertEqual(w.records[1][2][0]["P"], [["11", False]])

    def test_mouse_drag_respects_parent_and_order(self):
        w = self.w
        tree = w.tree

        def drag(source, destination):
            view = tree.viewport()
            rect = tree.visualItemRect(w.nodes[destination])
            start = tree.visualItemRect(w.nodes[source]).center()
            end = QPoint(rect.center().x(), rect.bottom() - 1)
            QTest.mousePress(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
            QTest.mouseMove(view, end)
            visible = tree.line.isVisible()
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
            APP.processEvents()
            return visible

        self.assertFalse(drag(("w1", "003"), ("w2", "003")))
        self.assertEqual(list(w.layer.wafers["w1"]), ["003", "S2"])
        self.assertTrue(drag(("w1", "003"), ("w1", "S2")))
        self.assertEqual(list(w.layer.wafers["w1"]), ["S2", "003"])
        self.assertTrue(drag(("w1", None), ("w2", None)))
        self.assertEqual(list(w.layer.wafers), ["w2", "w1"])
        w.undo()
        self.assertEqual(list(w.layer.wafers), ["w1", "w2"])

    def test_all_parameters_removed_then_undo_and_restore_all(self):
        w = self.w
        w.show_float()
        w.apply_parameters({}, {})
        self.assertEqual(w.params, [])
        self.assertEqual(w.grid.rowCount(), 0)
        w.tabs.setCurrentIndex(1)
        w.tabs.setCurrentIndex(2)
        w.undo()
        self.assertEqual(w.params, ["P", "Q"])
        self.assertEqual(w.grid.item(0, 4).source, ["42.00", True])
