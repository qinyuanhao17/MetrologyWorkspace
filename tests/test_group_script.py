"""Copyable grouping recipes shared by analytical windows and Spectra."""
import unittest
import json
from unittest.mock import patch

import pandas as pd
from PyQt6.QtWidgets import QApplication, QMessageBox

from metrology_app.match_group_ui import GroupControls
from metrology_app.match_groups import row_ids

APP = QApplication.instance() or QApplication([])


class GroupScriptTests(unittest.TestCase):
    def test_group_script_extra_only_short_only_and_no_match(self):
        raw = pd.DataFrame({"Wafer ID": ["W", "W"], "Die Seq": [1, 2]})
        target = self.controls(raw)
        panel = target.settings.script_panel
        for dies, expected in (([3, 2, 1], ("1", "1")), ([2], ("7", "1")), ([3], ("7", "8"))):
            with self.subTest(dies=dies):
                target.set_test_flag_assignments({0: 7, 1: 8})
                source = self.controls(pd.DataFrame({"Wafer ID": "W", "Die Seq": dies}))
                source.set_test_flags(range(len(dies)), "1")
                panel.editor.setPlainText(source.group_script())
                with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok) as ask:
                    panel.apply_button.click()
                self.assertEqual(target.plan.flags, expected)
                if dies == [3]:
                    ask.assert_not_called()
                    self.assertIn("Nothing was imported", panel.message.text())
                else:
                    ask.assert_called_once()

    def test_partial_group_script_confirms_both_sides_and_keeps_unmatched_flags_and_marks(self):
        raw = pd.DataFrame({"Wafer ID": ["W", "W"], "Die Seq": [1, 2]})
        target = self.controls(raw)
        target.restore({"mark_enabled": True, "mark_values": [{"id": "Local", "name": "Local"}]},
                       pd.DataFrame({"TestFlag": ["7", "8"]}))
        target.accept_changes()
        before = target.group_script()
        source = self.controls(raw.assign(**{"Die Seq": [2, 3]}))
        source.set_test_flags([0], "-1")
        text = source.group_script()
        panel = target.settings.script_panel
        panel.editor.setPlainText(text)
        messages = []
        def cancel(box):
            messages.append(box.text())
            return QMessageBox.StandardButton.Cancel
        with patch.object(QMessageBox, "exec", cancel):
            panel.apply_button.click()
        self.assertIn("Import 1 matched row?", messages[0])
        self.assertIn("Current Group rows (2)", messages[0])
        self.assertIn("1 has no match in the Group Script", messages[0])
        self.assertIn("Group Script records (2)", messages[0])
        self.assertIn("1 script record has no match", messages[0])
        self.assertEqual(target.group_script(), before)
        self.assertEqual(panel.editor.toPlainText(), text)
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok):
            panel.apply_button.click()
        self.assertEqual(target.plan.flags, ("7", "-1"))
        self.assertEqual(tuple(target.plan.marks), ("Local", "Old"))
        self.assertEqual(target.state["applied"]["flags"], ["7", "8"])
        panel.copy_button.click()
        records = json.loads(APP.clipboard().text())["records"]
        self.assertEqual([(r["identity"][-1], r["flag"], r["mark"]) for r in records],
                         [("1", "7", "Local"), ("2", "-1", "Old")])
        panel.undo_button.click()
        panel.apply_button.click()
        self.assertEqual(target.group_script(), before)

    def test_group_script_undo_and_redo_preserve_text_and_wait_for_apply(self):
        controls = self.controls(pd.DataFrame({"Wafer ID": ["W1"], "Die Seq": ["1"]}))
        dialog = controls.settings.script_panel
        self.assertFalse(dialog.isWindow())
        splitter = controls.settings.table.parentWidget()
        self.assertIs(splitter.widget(0), dialog)
        self.assertIs(splitter.widget(1), controls.settings.table)
        start = dialog.editor.toPlainText()
        pasted = json.loads(start)
        pasted["records"][0]["flag"] = "1"
        pasted = json.dumps(pasted, indent=2)
        self.assertFalse(dialog.undo_button.isEnabled())
        self.assertFalse(dialog.redo_button.isEnabled())
        self.assertFalse(dialog.redo_button.icon().isNull())
        self.assertEqual(dialog.redo_button.width(), 32)

        APP.clipboard().setText(pasted)
        dialog.paste_button.click()
        dialog.undo_button.click()
        self.assertEqual(dialog.editor.toPlainText(), start)
        self.assertEqual(list(controls.plan.flags), ["0"])
        dialog.redo_button.click()
        self.assertEqual(dialog.editor.toPlainText(), pasted)
        dialog.apply_button.click()
        self.assertEqual(list(controls.plan.flags), ["1"])
        self.assertTrue(controls.pending)

    def test_group_script_can_restore_an_applied_version(self):
        controls = self.controls(pd.DataFrame({"Wafer ID": ["W1"], "Die Seq": ["1"]}))
        dialog = controls.settings.script_panel
        before = dialog.editor.toPlainText()
        replacement = json.loads(before)
        replacement["records"][0]["flag"] = "1"
        replacement["definition"]["enabled"] = True
        replacement["definition"]["head_names"]["1"] = "Accuracy"

        APP.clipboard().setText(json.dumps(replacement))
        dialog.paste_button.click()
        dialog.apply_button.click()
        after = controls.group_script()
        self.assertNotEqual(after, before)

        self.assertTrue(dialog.undo_button.isEnabled())
        dialog.undo_button.click()
        self.assertEqual(dialog.editor.toPlainText(), before)
        self.assertEqual(controls.group_script(), after)
        dialog.apply_button.click()
        self.assertEqual(controls.group_script(), before)

        self.assertTrue(dialog.redo_button.isEnabled())
        dialog.redo_button.click()
        self.assertEqual(dialog.editor.toPlainText(), after)
        self.assertEqual(controls.group_script(), before)
        dialog.apply_button.click()
        self.assertEqual(controls.group_script(), after)

    def test_flag_only_script_is_pending_until_group_apply(self):
        raw = pd.DataFrame({'Wafer ID':['W1'],'Die Seq':['1']})
        target = self.controls(raw)
        target.apply_group_script(target.group_script())
        target.accept_changes()
        script = json.loads(target.group_script())
        script['records'][0]['flag'] = '1'
        target.apply_group_script(json.dumps(script))
        self.assertEqual(list(target.plan.flags),['1'])
        self.assertTrue(target.pending)

    def test_invalid_or_unmatched_recipes_leave_the_group_draft_unchanged(self):
        from copy import deepcopy
        raw = pd.DataFrame({'Wafer ID':['W1'],'Die Seq':['1']})
        controls = self.controls(raw)
        script = json.loads(controls.group_script())
        before = deepcopy(controls.state)
        for text in ('invalid', json.dumps({**script,'records':[]}),
                     json.dumps({**script,'records':script['records'] + [
                         {**script['records'][0],'flag':'1'}]}),
                     json.dumps({**script,'records':[{**script['records'][0],'flag':'1.5'}]})):
            with self.subTest(text=text), self.assertRaises(ValueError):
                controls.apply_group_script(text)
            self.assertEqual(controls.state,before)
            self.assertEqual(list(controls.plan.flags),['0'])

    def test_script_replaces_existing_mark_definitions_without_changing_live_spectra_until_apply(self):
        from tests.test_spectra_group_interactions import SpectraGroupInteractionTests
        from metrology_app.sme_spectra import file_metadata_dataframe
        fixture = SpectraGroupInteractionTests()
        viewer, sources = fixture.viewer()
        self.addCleanup(fixture.doCleanups)
        options = viewer.group_options
        options.assign_mark({sources[0].key},'POR+')
        raw = file_metadata_dataframe(sources)
        source = self.controls(raw)
        source.restore({'enabled':True,'mark_enabled':True,
                        'mark_rows':{'New':[row_ids(raw)[0]]}},pd.DataFrame({'TestFlag':[1,-1]}))
        options.open_settings()
        checked = viewer.checked_spectra()
        options.controls.apply_group_script(source.group_script())
        self.assertEqual(options.labels()[sources[0].key]['mark'],'POR+')
        options.controls.apply_button.click()
        self.assertEqual(options.labels()[sources[0].key]['mark'],'New')
        self.assertEqual(viewer.test_flags,{sources[0].key:1,sources[1].key:-1})
        self.assertEqual(viewer.checked_spectra(),checked)
        viewer.undo_action.trigger()
        self.assertEqual(options.labels()[sources[0].key]['mark'],'POR+')
        self.assertEqual(viewer.test_flags,{})

    def controls(self, raw):
        from metrology_app.group_settings_ui import GroupSettingsDialog
        controls = GroupControls()
        controls.settings = GroupSettingsDialog(None, controls, "Group settings")
        self.addCleanup(controls.settings.deleteLater)
        self.addCleanup(controls.settings.close)
        controls.set_sources(pd.DataFrame(), raw)
        controls.settings.set_rows(raw)
        controls.settings.show()
        return controls

    def test_clipboard_recipe_maps_classification_by_identity_and_keeps_selection(self):
        raw = pd.DataFrame({'Wafer ID':['W1','W1'], 'Lot ID':['L1','L1'],
                            'PAD Name':['P1','P1'], 'Die Seq':['01','02'], 'CD':['1.00','2.00']})
        source = self.controls(raw)
        source.restore({'enabled':True,'mark_enabled':True,
                        'head_names':{'1':'Accuracy'}, 'mark_rows':{'New':[row_ids(raw)[0]]},
                        'combined_groups':[{'id':'combined:both','name':'Both','members':['New:1','Old:-1']}],
                        'show_wafer_groups':['combined:both']},
                       pd.DataFrame({'TestFlag':['1','-1']}))
        source.settings.script_panel.copy_button.click()
        target_raw = raw.iloc[::-1].reset_index(drop=True)
        target = self.controls(target_raw)
        selection = target.state['data_selection'].copy()
        target.settings.script_panel.paste_button.click()
        target.settings.script_panel.apply_button.click()
        self.assertEqual(list(target.plan.flags), ['-1','1'])
        self.assertEqual(list(target.plan.labels), ['Old Unknown','New Accuracy'])
        self.assertEqual(list(target.plan.rows('combined:both')),[0,1])
        self.assertEqual(target.state['show_wafer_groups'],['combined:both'])
        self.assertEqual(target.state['data_selection'], selection)
        self.assertTrue(target.pending)
        self.assertEqual(raw['CD'].tolist(), ['1.00','2.00'])


if __name__ == '__main__':
    unittest.main()
