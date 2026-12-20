"""Grouping and input protection shared by analytical workspaces."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

from metrology_app.correlation_window import CorrelationWindow
from metrology_app.matching import ParameterMapping
from tests.match_fixtures import configure_match_fixture

APP = QApplication.instance() or QApplication([])


class WorkspaceGroupParityTests(unittest.TestCase):
    def test_new_workbook_uses_spectra_marks_without_replacing_saved_groups(self):
        from metrology_app.matching_window import MatchingWindow
        from metrology_app.spectra_groups import empty_groups

        window = self.window(MatchingWindow)
        window.set_raw_frame(pd.DataFrame({"Wafer ID": ["W1"], "Die Seq": [1], "CD": ["1.00"]}))
        controls = window.open_group_settings().controls
        expected = empty_groups()["definition"]["mark_values"]
        self.assertEqual([m["name"] for m in expected], ["POR", "POR+", "POR-"])
        self.assertEqual(controls.state["mark_values"], expected)
        self.assertEqual(controls.state["applied"]["mark_values"], expected)
        self.assertFalse(controls.mark_enabled.isChecked())
        self.assertFalse(controls.pending)
        controls.mark_enabled.setChecked(True)
        self.assertEqual(controls.plan.labels, ("POR",))
        controls.restore({"mark_enabled": True, "mark_names": {"Old": "Previous", "New": "Current"}})
        self.assertEqual(controls.plan.labels, ("Previous",))
        from metrology_app.workbook_startup import WorkbookStartupDialog
        with patch.object(WorkbookStartupDialog, "exec", return_value=WorkbookStartupDialog.DialogCode.Accepted), \
                patch.object(window.document, "confirm_close", return_value=True):
            window.start_workbook(new=True)
        self.assertEqual(controls.state["mark_values"], expected)
        self.assertFalse(controls.mark_enabled.isChecked())
        self.assertFalse(controls.pending)

    def test_first_chart_flag_works_before_group_apply_and_cancel_keeps_only_that_point(self):
        from PyQt6.QtWidgets import QDialogButtonBox
        from metrology_app.window import MainWindow

        raw = pd.DataFrame({"Wafer ID": ["W1"] * 4, "Die Seq": [1, 2, 3, 4],
                            "X": [0, 1, 0, 1], "Y": [0, 0, 1, 1], "CD": [1, 2, 3, 4]})
        for cls in (MainWindow, CorrelationWindow):
            with self.subTest(window=cls.__name__):
                window = self.window(cls)
                window.set_table(raw, "Raw")
                options = window.display_options
                dialog = options.open_groups()
                controls = options.controls
                controls.set_test_flags([1], "7")
                controls.mark_enabled.setChecked(True)
                window._write_chart_flags({2}, "1")
                self.assertEqual(options.context(None)["flags"], ["0", "0", "1", "0"])
                self.assertEqual(controls.flags_frame().TestFlag.tolist(), ["0", "7", "1", "0"])
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
                self.assertFalse(controls.mark_enabled.isChecked())
                self.assertFalse(controls.pending)
                self.assertEqual(controls.flags_frame().TestFlag.tolist(), ["0", "0", "1", "0"])
                options.open_groups()
                controls.set_test_flags([0], "-1")
                dialog.close()
                self.assertEqual(controls.flags_frame().TestFlag.tolist(), ["0", "0", "1", "0"])

    def test_load_testflag_and_spectra_info_match_the_same_csv_rows(self):
        from metrology_app.spectra_info import build_spectra_info, group_test_flags_from_csv, load_spectra_info_csv
        from tests.test_spectra_info import SpectraInfoTests

        raw, spectra = SpectraInfoTests().sources()
        report = build_spectra_info(raw, pd.DataFrame(), spectra, checked_keys={s.key for s in spectra})
        data = report.with_flags.iloc[::-1].copy()
        data["Test Flag"] = ["-1", "+7"]
        data["Time"] = pd.to_datetime(data["Time"], format="%Y%m%d%H%M%S%f").astype(str)
        extra = data.assign(Type="Other", **{"Test Flag": ""})
        with TemporaryDirectory() as directory:
            path = Path(directory) / "flags.csv"
            pd.concat([extra, data]).to_csv(path, index=False)
            flags, ignored = group_test_flags_from_csv(path, raw)
            loaded, skipped = load_spectra_info_csv(path, report)
            self.assertEqual((ignored, skipped), (2, 2))
            self.assertEqual(flags, {0: 7, 1: -1})
            self.assertEqual(flags, dict(zip(report.source_rows, loaded["Test Flag"].map(int))))
            with self.assertRaisesRegex(ValueError, "exactly one"):
                group_test_flags_from_csv(path, pd.concat([raw, raw]))

    def test_load_testflag_from_spectra_info_in_every_group_dialog(self):
        from metrology_app.matching_window import MatchingWindow
        from metrology_app.sme_spectra import LoadResult
        from metrology_app.window import MainWindow
        from tests.test_spectra_info import SpectraInfoTests

        raw, spectra = SpectraInfoTests().sources()
        raw = raw.assign(CD=["3.100", "4.200"])
        owner = self.window(MatchingWindow)
        owner.set_reference_frame(pd.DataFrame({"CD": [3, 4]}))
        owner.set_raw_frame(raw)
        viewer = owner.open_spectra_workspace()
        viewer.apply_load_result(LoadResult(spectra, ()), replace=True)
        viewer.check_all_spectra()
        viewer.info_columns_configured = True
        info = viewer.open_spectra_info()
        info.tabs.setCurrentIndex(1)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "flags.csv"
            info.export_csv(path)
            data = pd.read_csv(path, dtype=str, keep_default_na=False).iloc[::-1].copy()
            data["Test Flag"] = ["-1", "7"]
            data.to_csv(path, index=False, encoding="utf-8-sig")
            dialogs = [owner.open_group_settings(), viewer.group_options.open_settings()]
            for cls in (CorrelationWindow, MainWindow):
                child = self.window(cls)
                child.set_table(raw, "Raw")
                dialogs.append(child.display_options.open_groups())
            from metrology_app.spectra_info_ui import TestFlagDialog

            def load(group, *, accept=True, button=False):
                def edit(editor):
                    before = group.controls.flags_frame().copy()
                    if button:
                        with patch("PyQt6.QtWidgets.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                            editor.load_flags_button.click()
                        self.assertIn(7, editor.flag_values())
                    else:
                        editor.load_test_flags(path)
                    pd.testing.assert_frame_equal(group.controls.flags_frame(), before)
                    return editor.DialogCode.Accepted if accept else editor.DialogCode.Rejected

                with patch.object(TestFlagDialog, "exec", edit):
                    group.choose_test_flag()

            for dialog in dialogs:
                with self.subTest(title=dialog.windowTitle()):
                    model = dialog.table.model()
                    self.assertFalse(hasattr(dialog, "load_flags_button"))
                    load(dialog, accept=False, button=True)
                    self.assertEqual([model.index(i, 4).data() for i in range(2)], ["0", "0"])
                    load(dialog, button=True)
                    self.assertEqual([model.index(i, 4).data() for i in range(2)], ["7", "-1"])
                    dialog.controls.order_model.undo.undo()
                    self.assertEqual([model.index(i, 4).data() for i in range(2)], ["0", "0"])
            self.assertEqual(viewer.test_flags, {})
            load(dialogs[1])
            dialogs[1].controls.apply_button.click()
            self.assertEqual(viewer.test_flags, {spectra[0].key: -1, spectra[1].key: 7})
            self.assertEqual(owner.raw_frame["CD"].tolist(), ["3.100", "4.200"])
            group = dialogs[0]
            subset = data.iloc[:1].rename(columns={"Test Flag": "TestFlag"})
            subset.to_csv(path, index=False)
            history = group.controls.order_model.undo.index()
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Cancel) as warning:
                load(group)
                warning.assert_called_once()
            self.assertEqual(group.controls.order_model.undo.index(), history)
            self.assertEqual(group.controls.flags_frame()["TestFlag"].tolist(), ["0", "0"])
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok):
                load(group)
            self.assertEqual(group.controls.flags_frame()["TestFlag"].tolist(), ["0", "-1"])
            extra = data.assign(**{"Wafer ID": "Other", "Test Flag": ""})
            pd.concat([data, extra]).to_csv(path, index=False)
            prompts = []

            def respond(box):
                prompts.append(box.text() + box.informativeText())
                return QMessageBox.StandardButton.Cancel if len(prompts) == 1 else QMessageBox.StandardButton.Ok

            undo = group.controls.order_model.undo
            history = undo.index()
            with patch.object(QMessageBox, "exec", respond):
                load(group)
                self.assertIn("All 2 Group rows matched", prompts[-1])
                self.assertIn("2 CSV rows have no match", prompts[-1])
                self.assertEqual(undo.index(), history)
                self.assertEqual(group.controls.flags_frame()["TestFlag"].tolist(), ["0", "-1"])
                load(group)
                self.assertEqual(group.controls.flags_frame()["TestFlag"].tolist(), ["7", "-1"])
                undo.undo()
                self.assertEqual(group.controls.flags_frame()["TestFlag"].tolist(), ["0", "-1"])
                pd.concat([extra, data.iloc[1:]]).to_csv(path, index=False)
                load(group)
                self.assertIn("1 has no match in the CSV", prompts[-1])
                self.assertIn("CSV rows (3)", prompts[-1])
                self.assertIn("Group rows (2)", prompts[-1])
                self.assertIn("2 CSV rows have no match", prompts[-1])
                self.assertEqual(group.controls.flags_frame()["TestFlag"].tolist(), ["7", "-1"])
                undo.undo()
            for bad, message in ((data.drop(columns="Test Flag"), "Missing Test Flag"),
                                 (pd.concat([data, data]), "Duplicate"),
                                 (data.assign(**{"Test Flag": ["1", "bad"]}), "integer"),
                                 (extra, "No CSV rows")):
                bad.to_csv(path, index=False)
                with self.assertRaisesRegex(ValueError, message):
                    load(group)
                self.assertEqual(group.controls.flags_frame()["TestFlag"].tolist(), ["0", "-1"])

    def test_wafer_group_snapshot_and_clean_baseline_do_not_alias_workbook_context(self):
        from metrology_app.matching_window import MatchingWindow
        owner = self.window(MatchingWindow)
        raw = pd.DataFrame({'Wafer ID':['W1']*2,'Die Seq':['1','2'],'CD':['1.00','2.00']})
        owner.set_reference_frame(pd.DataFrame({'CD':['2.00','4.00']}))
        owner.set_raw_frame(raw)
        configure_match_fixture(owner, ParameterMapping("CD", "CD", "CD"))
        from metrology_app.match_groups import row_ids
        owner.group_controls.restore({'enabled':True,'data_selection':{
            'records':[{'key':key,'id':str(i)} for i,key in enumerate(row_ids(raw))],
            'excluded':[]}},pd.DataFrame({'TestFlag':[0,1]}))
        owner.group_controls.accept_changes()
        owner.run_analysis()
        child = owner.open_stage_workspace('preview')
        child.document.force_close = True
        self.assertFalse(child.document.is_dirty())
        exported = child.workspace_snapshot()
        context = exported.states['wafer_groups']['workbook_context']
        context['flags'][0] = '99'
        context['grouping']['head_names']['0'] = 'Changed copy'
        context['grouping']['mark_values'][0]['name'] = 'Changed copy'
        current = child.workspace_snapshot().states['wafer_groups']['workbook_context']
        self.assertEqual(current['flags'],['0','1'])
        self.assertEqual(current['grouping']['head_names']['0'],'TestFlag 0')
        self.assertEqual(current['grouping']['mark_values'][0]['name'],'Old')
        self.assertEqual(current['grouping']['data_selection'],{'records':[],'excluded':[]})
        self.assertEqual([record['id'] for record in owner.group_controls.state['data_selection']['records']],['0','1'])
        self.assertFalse(child.document.is_dirty())
        pd.testing.assert_frame_equal(owner.raw_model.document_frame(),raw)

    def window(self, cls=CorrelationWindow):
        window = cls()
        window.document.force_close = True
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def test_correlation_ref_and_raw_offer_persistent_metadata_locks(self):
        window = self.window()
        raw = pd.DataFrame({'Wafer ID':['W1','W1'],'Die Seq':['01','02'],'CD':['1.00','2.00']})
        window.set_table(raw,'Raw')
        window.set_reference_table(raw)
        for model,view in ((window.raw_model,window.raw_sheet),(window.reference_model,window.reference_sheet)):
            self.assertTrue(view.metadata_locks_enabled)
            view.toggle_column_lock(model.index(0,0))
            self.assertEqual(model.clipboard_locks,{'Wafer ID'})
            model.paste_cells({(1,0):'Changed',(1,2):'9.00'})
            self.assertEqual(model.document_frame().iloc[0].tolist(),['W1','01','9.00'])
            model.undo.undo()
            self.assertEqual(model.document_frame().iloc[0].tolist(),['W1','01','1.00'])
        restored = self.window()
        restored.restore_workspace(deepcopy(window.workspace_snapshot()))
        self.assertEqual(restored.raw_model.clipboard_locks,{'Wafer ID'})
        self.assertEqual(restored.reference_model.clipboard_locks,{'Wafer ID'})

    def test_match_workbook_remembers_input_locks_and_protects_clipboard_paste(self):
        from metrology_app.matching_window import MatchingWindow

        window = self.window(MatchingWindow)
        frame = pd.DataFrame({'Wafer ID': ['W1'] * 3, 'Die Seq': ['01', '02', '03'],
                              'X': ['1', '2', '3'], 'CD': ['10', '20', '30']})
        window.set_reference_frame(frame)
        window.set_raw_frame(frame)
        window.document.mark_clean()
        self.assertTrue(window.reference_view.toggle_column_lock(window.reference_model.index(0, 2)))
        self.assertTrue(window.raw_view.toggle_column_lock(window.raw_model.index(0, 0)))
        self.assertTrue(window.document.is_dirty())

        clipboard = QApplication.clipboard()
        clipboard.setText('Wafer ID\tDie Seq\tX\tCD\nW2\t01\t9\t40\nW2\t02\t9\t50\nW2\t03\t9\t60')
        window.paste_reference()
        window.paste_raw()
        self.assertEqual(window.reference_model.document_frame().iloc[0].tolist(), ['W2', '01', '1', '40'])
        self.assertEqual(window.raw_model.document_frame().iloc[0].tolist(), ['W1', '01', '9', '40'])

        window.result_mode.setCurrentText('Final')
        window.set_raw_frame(frame)
        self.assertTrue(window.raw_view.toggle_column_lock(window.final_raw_model.index(0, 1)))
        window.result_mode.setCurrentText('Preview')
        restored = self.window(MatchingWindow)
        restored.restore_workspace(window.workspace_snapshot())
        self.assertEqual(restored.reference_model.clipboard_locks, {'X'})
        self.assertEqual(restored.raw_model.clipboard_locks, {'Wafer ID'})
        restored.result_mode.setCurrentText('Final')
        self.assertEqual(restored.raw_view.model().clipboard_locks, {'Die Seq'})

        configure_match_fixture(window, ParameterMapping('CD', 'CD', 'CD'))
        window.run_analysis()
        snapshot = window.workspace_snapshot()
        self.assertFalse(snapshot.states['match']['draft'])
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'Locked inputs.mwkb'
            window.save_workbook(path)
            restored.load_workbook(path)
        self.assertEqual(restored.reference_model.clipboard_locks, {'X'})
        self.assertEqual(restored.raw_model.clipboard_locks, {'Wafer ID'})
        self.assertEqual(restored.final_raw_model.clipboard_locks, {'Die Seq'})

    def test_linked_correlation_raw_refresh_retains_locked_metadata(self):
        from metrology_app.matching import ParameterMapping
        window = self.window()
        raw = pd.DataFrame({'Wafer ID':['W1','W1'],'Die Seq':['01','02'],'X':['1.000','2.000'],'CD':['4.00','5.00']})
        reference = pd.DataFrame({'Reference CD':['4.00','5.00']})
        mappings = [ParameterMapping('CD','Reference CD','CD')]
        window.set_sources(reference,raw,mappings)
        window.raw_sheet.toggle_column_lock(window.raw_model.index(0,2))
        updated = raw.copy()
        updated['X'] = ['8.000','9.000']
        updated['CD'] = ['6.00','7.00']
        window.set_workbook_sources(updated,mappings)
        self.assertEqual(window.raw_model.frame()['X'].tolist(),['1.000','2.000'])
        self.assertEqual(window.raw_model.frame()['CD'].tolist(),['6.00','7.00'])

    def test_all_parameters_are_paginated_within_the_map_budget(self):
        from metrology_app.plot_page import PlotPage
        page = PlotPage()
        self.addCleanup(page.deleteLater)
        page.page_size.setValue(12)
        wafers = [str(i) for i in range(90)]
        page.selection = {'metrics':[f'Parameter {i}' for i in range(24)]}
        first,index,pages = page.paginate_wafers(wafers)
        self.assertEqual(first,wafers[:5])
        self.assertEqual(pages,18)
        page.page_index = pages-1
        last,_,_ = page.paginate_wafers(wafers)
        self.assertEqual(last,wafers[-5:])

    def test_wafer_groups_are_captions_and_persist_without_splitting_rows(self):
        from metrology_app.window import MainWindow
        window = self.window(MainWindow)
        raw = pd.DataFrame({'Wafer ID':['W1']*4,'Lot ID':['L1']*4,'PAD Name':['P1']*4,
                            'Die Seq':['1','2','3','4'],'X':[0,1,0,1],'Y':[0,0,1,1],'CD':[1,2,3,4]})
        window.set_table(raw,'Raw')
        before = {k:tuple(v) for k,v in window.selection['groups'].items()}
        window.group_settings_action.trigger()
        controls = window.group_controls
        self.assertEqual([s['name'] for s in controls.state['mark_values']],['POR','POR+','POR-'])
        controls.mark_enabled.setChecked(True)
        controls.apply_button.click()
        self.assertEqual(window.selection['groups'],before)
        self.assertEqual(list(window.selection['labels'].values()),['POR · W1 · L1 · P1'])
        restored = self.window(MainWindow)
        restored.restore_workspace(deepcopy(window.workspace_snapshot()))
        self.assertEqual(list(restored.selection['labels'].values()),['POR · W1 · L1 · P1'])
        restored.groups_enabled_action.setChecked(False)
        self.assertEqual(list(restored.selection['labels'].values()),['W1 · L1 · P1'])

    def test_correlation_default_marks_and_compact_identity_table(self):
        window = self.window()
        raw = pd.DataFrame({'Wafer ID':['W1'],'Lot ID':['L1'],'PAD Name':['P1'],'Die Seq':[1],'CD':[2]})
        window.set_table(raw,'Raw')
        dialog = window.display_options.open_groups()
        self.assertEqual([s['name'] for s in window.group_controls.state['mark_values']],['POR','POR+','POR-'])
        self.assertEqual(dialog.table.model().data(dialog.table.model().index(0,0)),'W1')

    def test_group_table_assigns_a_composite_mark(self):
        window = self.window()
        raw = pd.DataFrame({'Wafer ID':['W1'],'Lot ID':['L1'],'PAD Name':['P1'],'Die Seq':[1],'CD':[2]})
        window.set_table(raw,'Raw')
        controls = window.group_controls
        controls.restore({'mark_enabled':True,'mark_values':[{'id':'Old','name':'Old'},{'id':'POR','name':'POR'}]})
        controls.set_sources(pd.DataFrame(),raw)
        controls.change("mark_values", [*controls.state["mark_values"], {"id": "both", "name": "Old/POR"}])
        controls.set_marks([0], "both")
        self.assertIn('Old/POR',[s['name'] for s in controls.state['mark_values']])
        controls.apply_button.click()
        self.assertEqual(window._group_plan.labels,('Old/POR',))

    def test_group_caption_repaint_retains_prepared_maps_and_adds_measured_sigma(self):
        from metrology_app.plot_page import PlotPage
        from metrology_app.array_plot import ArrayOptions,prepare_array
        from tests.test_wafer_static import finish_graphics
        frame = pd.DataFrame({'W':['W1']*4,'X':[0,1,0,1],'Y':[0,0,1,1],'CD':[1,2,3,4]})
        selection = {'wafer_column':'W','wafers':['W1'],'metrics':['CD'],'labels':{'W1':'W1'}}
        page = PlotPage()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.stop)
        page.set_input(frame,selection)
        page.render_result(prepare_array(frame,selection,ArrayOptions('X','Y')))
        finish_graphics(page)
        panels = tuple(page.map_grid.panels)
        surface = page.result['scenes'][0]['surface']
        page.set_input(frame,{**selection,'labels':{'W1':'POR · W1 · L1 · P1'}})
        self.assertEqual(tuple(page.map_grid.panels),panels)
        self.assertIs(page.result['scenes'][0]['surface'],surface)
        self.assertEqual(panels[0].source['label'],'POR · W1 · L1 · P1')
        page._ensure_export()
        details = page._figure.axes[0]._wafer_title_details
        self.assertEqual(details[0].get_text(),'POR · W1 · L1 · P1')
        self.assertIn('Sigma 1.118',details[1].get_text())
        artists = tuple(page.artists)
        page.set_input(frame,{**selection,'labels':{'W1':'POR · W1 · L1 · P1'}})
        self.assertEqual(tuple(page.artists),artists)

    def test_wafer_workbook_groups_can_be_copied_once_and_restored_independently(self):
        from metrology_app.matching_window import MatchingWindow
        from metrology_app.window import MainWindow
        owner = self.window(MatchingWindow)
        raw = pd.DataFrame({'Wafer ID':['W1']*4,'Lot ID':['L1']*4,'PAD Name':['P1']*4,
                            'Die Seq':[1,2,3,4],'X':[0,1,0,1],'Y':[0,0,1,1],'CD':[1,2,3,4]})
        owner.set_reference_frame(pd.DataFrame({'CD':[1,2,3,4]}))
        owner.set_raw_frame(raw)
        configure_match_fixture(owner, ParameterMapping("CD", "CD", "CD"))
        owner.group_controls.restore({'mark_enabled':True},pd.DataFrame({'TestFlag':[0]*4}))
        owner.group_controls.accept_changes()
        owner.run_analysis()
        child = owner.open_stage_workspace('preview')
        self.assertTrue(child.display_options.copy_groups())
        self.assertFalse(child.follow_workbook_groups_action.isChecked())
        self.assertTrue(all(c.startswith('Old · ') for c in child.selection['labels'].values()))
        state = deepcopy(owner.group_controls.state)
        state['applied']['mark_values'][0]['name'] = 'Parent changed'
        owner.group_controls.restore(state,pd.DataFrame({'TestFlag':[0]*4}))
        owner.run_analysis()
        self.assertTrue(all(c.startswith('Old · ') for c in child.selection['labels'].values()))
        restored = self.window(MainWindow)
        restored.restore_workspace(deepcopy(child.workspace_snapshot()))
        self.assertEqual(restored.selection['labels'],child.selection['labels'])


if __name__ == '__main__':
    unittest.main()
