"""Archive Builder parameter column picking: batch ticking, all, none, filter."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from metrology_app.archive_window import COLUMNS, ArchiveWindow, GroupCheckDialog  # noqa: E402

APP = QApplication.instance() or QApplication([])
NAMES = [f"DEP{index:02d}" for index in range(1, 21)]


class GroupCheckDialogTests(unittest.TestCase):
    def test_every_value_starts_ticked(self):
        dialog = GroupCheckDialog(
            "Parameter columns", [(name, 0) for name in NAMES],
            checked=True, show_counts=False, filterable=True,
        )
        self.assertEqual(dialog.chosen(), NAMES)

    def test_select_none_then_select_all_in_one_pass(self):
        dialog = GroupCheckDialog(
            "Parameter columns", [(name, 0) for name in NAMES],
            checked=True, show_counts=False, filterable=True,
        )
        dialog._select_none()
        self.assertEqual(dialog.chosen(), [])
        dialog._select_all()
        self.assertEqual(dialog.chosen(), NAMES)

    def test_filter_only_changes_visible_rows(self):
        dialog = GroupCheckDialog(
            "Parameter columns", [(name, 0) for name in NAMES],
            checked=True, show_counts=False, filterable=True,
        )
        dialog._apply_filter("DEP1")
        visible = [
            dialog.list.item(index).text()
            for index in range(dialog.list.count())
            if not dialog.list.item(index).isHidden()
        ]
        self.assertEqual(visible, ["DEP10", "DEP11", "DEP12", "DEP13", "DEP14",
                                   "DEP15", "DEP16", "DEP17", "DEP18", "DEP19"])
        dialog._select_none()
        self.assertEqual(dialog.chosen(), [name for name in NAMES
                                           if not name.startswith("DEP1")])

    def test_bulk_buttons_ignore_hidden_rows_after_clearing_the_filter(self):
        dialog = GroupCheckDialog(
            "Parameter columns", [(name, 0) for name in NAMES],
            checked=True, show_counts=False, filterable=True,
        )
        dialog._apply_filter("DEP2")
        dialog._select_none()
        dialog._apply_filter("")
        self.assertEqual(dialog.chosen(), [name for name in NAMES if not name.startswith("DEP2")])


class ArchiveParameterChoiceTests(unittest.TestCase):
    def setUp(self):
        self.window = ArchiveWindow()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()

    def test_unselected_invalid_parameter_does_not_block_matching(self):
        from metrology_app.archive_link import LinkedReference
        w = self.window
        w._reference = LinkedReference((), ("P", "Q"),
                                       (dict(wafer="W", pad="A", P="2", Q="bad"),))
        w._rebuild_parameter_menu(["P", "Q"])
        w._spool = [dict(wafer="W", pad="A", flag=1, timestamp="")]
        from unittest.mock import patch
        with patch.object(w, "_refresh_table"):
            w._recompute_parameters()
            self.assertFalse(w._spool[0]["matched"])
            w._apply_parameter_choice(["P"])
            self.assertTrue(w._spool[0]["matched"])
            self.assertEqual(w._spool[0]["parameters"]["P"], 2)
            w._apply_parameter_choice(["P", "Q"])
            self.assertFalse(w._spool[0]["matched"])

    def test_import_ticks_every_reference_column(self):
        self.window._rebuild_parameter_menu(NAMES)
        self.assertEqual(self.window._parameters, NAMES)
        self.assertIn("All 20 parameters", self.window.parameter_button.text())

    def test_one_batch_keeps_only_the_chosen_columns(self):
        self.window._rebuild_parameter_menu(NAMES)
        changed = self.window._apply_parameter_choice(["DEP19", "DEP03", "DEP11"])
        self.assertTrue(changed)
        self.assertEqual(self.window._parameters, ["DEP03", "DEP11", "DEP19"])
        self.assertEqual(
            self.window.train_table.columnCount(), len(COLUMNS) + 3
        )
        self.assertEqual(
            self.window.train_table.horizontalHeaderItem(len(COLUMNS) + 2).text(),
            "Parm DEP19",
        )
        self.assertIn("3 of 20 parameters", self.window.parameter_button.text())

    def test_unticking_everything_is_allowed(self):
        self.window._rebuild_parameter_menu(NAMES)
        changed = self.window._apply_parameter_choice([])
        self.assertTrue(changed)
        self.assertEqual(self.window._parameters, [])
        self.assertIn("0 of 20 parameters", self.window.parameter_button.text())

    def test_same_choice_twice_is_a_no_op(self):
        self.window._rebuild_parameter_menu(NAMES)
        self.window._apply_parameter_choice(["DEP02"])
        self.assertFalse(self.window._apply_parameter_choice(["DEP02"]))

    def test_clear_resets_the_column_list(self):
        self.window._rebuild_parameter_menu(NAMES)
        self.window.clear_all()
        self.assertEqual(self.window._parameter_columns, [])
        self.assertEqual(self.window._parameters, [])
        self.assertEqual(self.window.parameter_button.text(), "No reference loaded")


if __name__ == "__main__":
    unittest.main()
