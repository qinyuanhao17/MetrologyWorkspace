"""Group identity, shared flags and plot-local spectrum actions."""
import unittest

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from metrology_app.sme_spectra import LoadResult
from tests.test_spectra_viewer import APP, make_spectrum


class SpectraGroupInteractionTests(unittest.TestCase):
    def test_baseline_and_plot_mode_shortcuts_from_main_and_floating_plot(self):
        from PyQt6.QtCore import QPointF

        viewer, sources = self.viewer()
        viewer.show()
        viewer.activateWindow()
        viewer.set_spectrum_checks({sources[1].key: False})
        APP.processEvents()
        panel = viewer.plot_panels["S"]
        plot = panel.plot
        point = plot.getViewBox().mapViewToScene(QPointF(300, .8))
        QTest.mouseClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=plot.mapFromScene(point))
        self.assertEqual(viewer._selected_keys, {sources[0].key})
        QTest.keyClick(plot, Qt.Key.Key_B)
        self.assertIs(viewer.baseline_spectrum, sources[0])
        self.assertEqual(viewer.analysis_mode, "residual")
        viewer.wavelength_start_edit.setFocus()
        QTest.keyClicks(viewer.wavelength_start_edit, "bc")
        self.assertEqual(viewer.wavelength_start_edit.text(), "bc")
        self.assertIs(viewer.baseline_spectrum, sources[0])
        viewer.wavelength_start_edit.clear()
        viewer.check_all_spectra()
        plot.setFocus()
        for key, mode in ((Qt.Key.Key_O, "original"), (Qt.Key.Key_A, "average"),
                          (Qt.Key.Key_S, "3sigma"), (Qt.Key.Key_R, "residual")):
            QTest.keyClick(plot, key, Qt.KeyboardModifier.AltModifier)
            self.assertEqual(viewer.analysis_mode, mode)
            self.assertTrue(viewer.analysis_actions[mode].isChecked())
        floating = viewer.open_plot_window(panel)
        APP.processEvents()
        QTest.keyClick(floating.panel.plot, Qt.Key.Key_C)
        self.assertIsNone(viewer.baseline_spectrum)
        self.assertEqual(viewer.analysis_mode, "original")
        QTest.keyClick(floating.panel.plot, Qt.Key.Key_R, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(viewer.analysis_mode, "original")
        QTest.keyClick(floating.panel.plot, Qt.Key.Key_A, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(viewer.analysis_mode, "average")

    def test_residual_skips_only_the_baseline_even_when_another_source_matches_exactly(self):
        viewer, (baseline, other) = self.viewer()
        viewer.set_color_mode("sme")
        main = viewer.plot_panels["S"]
        floating = viewer.open_plot_window(main)
        checked = viewer.checked_spectra()
        viewer.set_baseline(baseline.key)
        for panel in (main, floating.panel):
            segments = [segment for group in panel.groups for segment in group.segments]
            self.assertEqual([segment.spectrum_key for segment in segments], [other.key])
            self.assertTrue((segments[0].y == 0).all())
        self.assertEqual(viewer.legends["NCS"].count(), 1)
        self.assertEqual(viewer.checked_spectra(), checked)
        viewer.set_baseline(other.key)
        self.assertEqual(main.groups[0].segments[0].spectrum_key, baseline.key)
        viewer.set_spectrum_checks({baseline.key: False})
        self.assertFalse(main.groups)
        self.assertFalse(floating.panel.groups)
        viewer.set_analysis_mode("original")
        self.assertEqual(main.groups[0].segments[0].spectrum_key, other.key)

    def test_spectrum_palette_has_sixteen_presets_and_eight_reusable_custom_slots(self):
        from PyQt6.QtGui import QColor
        from metrology_app.spectra_color_dialog import SpectrumColorDialog

        viewer, _ = self.viewer()
        dialog = SpectrumColorDialog(QColor("#112233"), viewer)
        dialog.show()
        APP.processEvents()
        self.assertEqual(len(dialog.swatches), 24)
        self.assertEqual(len({b.y() for b in dialog.swatches}), 3)
        self.assertTrue(all(button.isVisible() for button in dialog.swatches))
        presets = []
        for button in dialog.swatches[:16]:
            button.click()
            presets.append(dialog.currentColor().name())
        self.assertEqual(len(set(presets)), 16)
        self.assertEqual(viewer.custom_colors, [None] * 8)
        dialog.setCurrentColor(QColor("#123456"))
        dialog.add_color.click()
        self.assertEqual(viewer.custom_colors[0], "#123456")
        dialog.swatches[19].click()
        dialog.setCurrentColor(QColor("#abcdef"))
        dialog.add_color.click()
        dialog.reject()
        reopened = SpectrumColorDialog(QColor("white"), viewer)
        for index, expected in ((16, "#123456"), (19, "#abcdef"), (0, presets[0])):
            reopened.swatches[index].click()
            self.assertEqual(reopened.currentColor().name(), expected)

    def test_picker_marks_only_colors_of_visible_curves(self):
        from PyQt6.QtGui import QColor
        from metrology_app.spectra_color_dialog import SpectrumColorDialog, PRESETS

        viewer, _ = self.viewer()
        viewer.set_color_mode("sme")
        first, second = viewer.plot_panels["S"].groups
        viewer.toggle_channel(second.key)
        viewer.custom_colors[0] = first.color.name()
        dialog = SpectrumColorDialog(first.color, viewer)
        for index, color in enumerate((*PRESETS, *viewer.custom_colors)):
            used = bool(color and QColor(color) == first.color)
            self.assertEqual(not dialog.swatches[index].icon().isNull(), used)
        self.assertIn(first.key.sme_name, dialog.swatches[16].toolTip())
        self.assertIn("In use", dialog.usage.text())
        dialog.setCurrentColor(second.color)
        self.assertIn("Available", dialog.usage.text())
        self.assertTrue(dialog.swatches[16].isEnabled())

    def test_double_click_legend_swatch_updates_curves_and_saved_palette(self):
        from unittest.mock import patch
        from PyQt6.QtCore import QPoint
        from PyQt6.QtGui import QColor
        from metrology_app.spectra_color_dialog import SpectrumColorDialog

        viewer, _ = self.viewer()
        viewer.show()
        APP.processEvents()
        panel = viewer.plot_panels["S"]
        floating = viewer.open_plot_window(panel)
        legend = viewer.legends["NCS"]
        item = legend.item(0)
        rect = legend.visualItemRect(item)
        swatch = QPoint(rect.left() + 10, rect.center().y())
        color = QColor("#294dbc")
        with patch.object(SpectrumColorDialog, "pick", side_effect=[color, QColor()]) as choose:
            for _ in range(2):
                QTest.mouseDClick(legend.viewport(), Qt.MouseButton.LeftButton, pos=swatch)
                self.assertEqual(panel.groups[0].color, color)
                self.assertEqual(floating.panel.groups[0].color, color)
                self.assertFalse(viewer.channel_hidden(panel.groups[0].key))
                self.assertEqual(item.icon().pixmap(24, 14).toImage().pixelColor(10, 2), color)
            self.assertEqual(choose.call_count, 2)
        snapshot = viewer.workspace_snapshot()
        viewer.restore_workspace(snapshot)
        self.assertEqual(panel.groups[0].color, color)
        key = panel.groups[0].key
        text = swatch + QPoint(60, 0)
        QTest.mouseClick(legend.viewport(), Qt.MouseButton.LeftButton, pos=text)
        QTest.mouseDClick(legend.viewport(), Qt.MouseButton.LeftButton, pos=text)
        self.assertTrue(viewer.channel_hidden(key))

    def test_chart_flags_apply_to_viewer_group_and_undo_together(self):
        from PyQt6.QtWidgets import QMenu
        viewer, sources = self.viewer()
        key = sources[0].key
        viewer.select_spectrum_keys({key})
        groups = viewer.group_options
        dialog = groups.open_settings()
        groups.controls.set_test_flags([1], "7")
        menu = viewer.build_tree_menu(menu=QMenu(viewer))
        flags = next(a.menu() for a in menu.actions() if a.text() == "Set Test Flag")
        next(a for a in flags.actions() if a.text() == "1").trigger()
        self.assertEqual(groups.applied_test_flags(), {key: 1})
        self.assertEqual(viewer.test_flags, {key: 1})
        self.assertEqual(groups.controls.flags_frame().TestFlag.tolist(), ["1", "7"])
        dialog.reject()
        self.assertEqual(groups.controls.flags_frame().TestFlag.tolist(), ["1", "0"])
        viewer.edit_history.undo()
        self.assertEqual(viewer.test_flags, {})
        self.assertEqual(groups.applied_test_flags(), {})
        viewer.edit_history.redo()
        self.assertEqual(groups.applied_test_flags(), {key: 1})
        viewer.open_wafer_map().test_flags_changed.emit({key: 0})
        self.assertEqual(groups.applied_test_flags(), {key: 0})
        self.assertEqual(viewer.test_flags, {})

    def test_data_selection_order_uses_applied_group_flags_before_report_flags(self):
        viewer, sources = self.viewer()
        first, second = (source.key for source in sources)

        def order_flags():
            selection = viewer._data_selection_dialog()
            self.addCleanup(selection.deleteLater)
            return selection.model.frame["Order / TestFlag"].tolist()

        viewer.set_test_flags({first: 7, second: -1})
        self.assertEqual(order_flags(), [7, -1])
        viewer.group_options.apply_test_flags({first: 0})
        self.assertEqual(order_flags(), [0, -1])
        viewer.group_options.apply_test_flags({first: 1, second: 2})
        self.assertEqual(order_flags(), [1, 2])
        self.assertEqual(viewer.test_flags, {first: 7, second: -1})
        viewer.edit_history.undo()
        self.assertEqual(order_flags(), [0, -1])
        viewer.edit_history.redo()
        viewer.restore_workspace(viewer.workspace_snapshot())
        self.assertEqual(order_flags(), [1, 2])

    def test_group_settings_follow_data_selection_without_overwriting_hidden_flags(self):
        from unittest.mock import patch
        from metrology_app.spectra_info_ui import TestFlagDialog
        viewer, sources = self.viewer()
        viewer.show()
        groups = viewer.group_options
        viewer.set_test_flags({sources[0].key: -1})
        dialog = groups.open_settings()
        model = dialog.table.model()
        selection = viewer._data_selection_dialog()
        selection.search.setText("Die1.sme")
        selection.check_visible(False)
        selection.hide_excluded.setChecked(True)
        with patch.object(viewer, "_data_selection_dialog", return_value=selection), \
                patch.object(selection, "exec", return_value=selection.DialogCode.Accepted):
            viewer.open_data_selection()
        QTest.qWait(20)
        self.assertEqual(len(viewer.checked_spectra()), 1)
        self.assertEqual(viewer.spectra_group_rows(), (1,))
        self.assertTrue(dialog.isVisible())
        self.assertEqual(groups.controls.table_rows, (1,))
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model.source_row(0), 1)
        self.assertIn("1 / 2", groups.controls.status.text())

        def rename_zero(editor):
            editor.values.topLevelItem(0).setText(0, "2")
            return editor.DialogCode.Accepted

        with patch.object(TestFlagDialog, "exec", rename_zero):
            dialog.set_flags_button.click()
        self.assertEqual(model.index(0, 4).data(), "2")
        self.assertEqual(viewer.test_flags, {sources[0].key: -1})
        self.assertTrue(model.setData(model.index(0, 4), "1"))
        groups.controls.apply_button.click()
        self.assertEqual(viewer.test_flags, {sources[0].key: -1, sources[1].key: 1})
        groups.open_settings()
        self.assertEqual(model.rowCount(), 1)
        viewer.uncheck_all_spectra()
        QTest.qWait(20)
        self.assertEqual(model.rowCount(), 0)
        viewer.check_all_spectra()
        QTest.qWait(20)
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.index(0, 4).data(), "-1")

    def test_group_flag_editor_needs_outer_apply(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QDialogButtonBox
        from metrology_app.spectra_info_ui import TestFlagDialog
        viewer, sources = self.viewer()
        groups = viewer.group_options
        dialog = groups.open_settings()
        history = viewer.edit_history.index()
        original = list(viewer.test_flag_values)

        def edit(editor):
            editor.add_flag()
            return editor.DialogCode.Accepted

        with patch.object(TestFlagDialog, 'exec', edit):
            dialog.set_flags_button.click()
            dialog.table.selectColumn(4)
            QTest.keyClick(dialog.table, Qt.Key.Key_2)
            self.assertEqual(viewer.test_flags, {})
            self.assertEqual(viewer.test_flag_values, original)
            self.assertEqual(groups.controls.flags_frame()["TestFlag"].tolist(), ["2", "2"])
            buttons = dialog.findChild(QDialogButtonBox)
            buttons.button(QDialogButtonBox.StandardButton.Cancel).click()
            self.assertFalse(dialog.isVisible())
            self.assertEqual(viewer.edit_history.index(), history)
            self.assertEqual(groups.applied_test_flags(), {})
            groups.open_settings()
            self.assertEqual(groups.controls.flags_frame()["TestFlag"].tolist(), ["0", "0"])
            dialog.set_flags_button.click()
            dialog.table.selectColumn(4)
            QTest.keyClick(dialog.table, Qt.Key.Key_2)
            groups.controls.apply_button.click()
        expected = {s.key: 2 for s in sources}
        self.assertEqual(viewer.test_flags, expected)
        self.assertEqual(groups.applied_test_flags(), expected)
        groups.open_settings()
        groups.controls.set_test_flag_assignments({0: 1})
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        groups.open_settings()
        self.assertEqual(groups.controls.flags_frame()["TestFlag"].tolist(), ["2", "2"])
        groups.controls.set_test_flag_assignments({1: -1})
        dialog.close()
        self.assertEqual(groups.controls.flags_frame()["TestFlag"].tolist(), ["2", "2"])
        self.assertEqual(viewer.test_flags, expected)

    def test_group_settings_flag_button_and_script_share_assignments(self):
        viewer, sources = self.viewer()
        dialog = viewer.group_options.open_settings()
        viewer.set_test_flags({sources[0].key: 12, sources[1].key: -12})
        controls = viewer.group_options.controls
        script = controls.group_script()
        viewer.set_test_flags({source.key: 0 for source in sources})
        controls.apply_group_script(script)
        controls.apply_button.click()
        self.assertEqual(viewer.test_flags, {sources[0].key: 12, sources[1].key: -12})
        self.assertFalse(dialog.isVisible())

    def test_folder_colors_follow_immediate_children_of_saved_folder_level(self):
        from dataclasses import replace
        from pathlib import Path, PureWindowsPath
        from tempfile import TemporaryDirectory
        from time import monotonic
        from unittest.mock import patch

        viewer, _ = self.viewer()
        viewer.apply_load_result(LoadResult((), ()), replace=True, allow_empty_replace=True)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            left, right = root / "L1" / "First" / "Run", root / "L1" / "Second" / "Run"
            for subfolder in (left, right):
                subfolder.mkdir(parents=True)
                (subfolder / "measurement.sme").touch()

            def parse(path):
                return replace(make_spectrum(1 if path.parent == left else 2),
                               path=path, key=str(path).casefold())

            with patch("metrology_app.sme_spectra.parse_sme_file", side_effect=parse) as reader:
                viewer.start_loading([left, right, root], replace=True)
                deadline = monotonic() + 5
                while viewer._loader is not None and monotonic() < deadline:
                    QTest.qWait(5)
                self.assertIsNone(viewer._loader)
                self.assertEqual(reader.call_count, 2)
            viewer.check_all_spectra()
            viewer.group_by_combo.setCurrentIndex(viewer.group_by_combo.findData("folder"))
            viewer.set_color_mode("folder")
            shared = PureWindowsPath(str(root.resolve() / "L1"))
            expected_path = str(shared)
            combo = viewer.folder_level_combo
            self.assertEqual([combo.itemText(i) for i in range(combo.count())],
                             list(map(str, (shared, *shared.parents))))
            self.assertEqual(viewer.tree.topLevelItemCount(), 2)
            first, second = (viewer.tree.topLevelItem(i) for i in range(2))
            self.assertEqual([first.text(0), second.text(0)], ["First", "Second"])
            self.assertEqual(first.toolTip(0), str(shared / "First"))
            first.setExpanded(True)
            self.assertEqual(first.childCount(), 1)
            first.setCheckState(0, Qt.CheckState.Unchecked)
            self.assertEqual([s.path.parent for s in viewer.checked_spectra()], [right])
            first.setCheckState(0, Qt.CheckState.Checked)
            panel = viewer.plot_panels["S"]
            colors = {group.key.category_value: group.color.name() for group in panel.groups}
            self.assertEqual(set(colors), {str(shared / name) for name in ("First", "Second")})
            self.assertEqual(len(set(colors.values())), 2)

            floating = viewer.open_plot_window(panel)
            combo.setCurrentIndex(1)
            self.assertEqual(viewer.tree.topLevelItemCount(), 1)
            self.assertEqual(viewer.tree.topLevelItem(0).text(0), "L1")
            for plot in (panel, floating.panel):
                self.assertEqual([group.key.category_value for group in plot.groups], [expected_path])
                self.assertEqual(len(plot.groups[0].segments), 2)
            snapshot = viewer.workspace_snapshot()
            combo.setCurrentIndex(0)
            self.assertEqual({group.key.category_value: group.color.name() for group in panel.groups}, colors)
            viewer.restore_workspace(snapshot)
            self.assertEqual(combo.currentData(), str(shared.parent))
            self.assertEqual([group.key.category_value for group in panel.groups], [expected_path])
            combo.setCurrentIndex(0)
            self.assertEqual(combo.currentData(), expected_path)
            self.assertEqual(viewer.tree.topLevelItem(0).text(0), "First")
            self.assertEqual({group.key.category_value: group.color.name() for group in panel.groups}, colors)
            sources = viewer.catalog.spectra[:1]
            viewer.apply_load_result(LoadResult(sources, ()), replace=True, folders=(left,))
            single = PureWindowsPath(str(left.resolve()))
            self.assertEqual([combo.itemText(i) for i in range(combo.count())],
                             list(map(str, (single, *single.parents))))

    def test_folder_choices_include_every_single_child_until_branch_or_leaf(self):
        from dataclasses import replace
        from pathlib import Path, PureWindowsPath

        viewer, _ = self.viewer()
        root = Path.cwd() / "batch"
        end = root / "Only" / "Nested" / "Run"
        viewer.group_by_combo.setCurrentIndex(viewer.group_by_combo.findData("folder"))
        viewer.set_color_mode("folder")
        combo = viewer.folder_level_combo
        for paths in ((end / "one.sme",), (root / "root.sme", end / "A/one.sme", end / "B/two.sme")):
            sources = tuple(replace(make_spectrum(i), path=path) for i, path in enumerate(paths, 1))
            viewer.apply_load_result(LoadResult(sources, ()), replace=True, folders=(root,))
            viewer.check_all_spectra()
            levels = [str(PureWindowsPath(str(folder))) for folder in (end, *end.parents)]
            self.assertEqual([combo.itemData(i) for i in range(combo.count())], levels)
            for index in (3, 2, 1, 0):
                combo.setCurrentIndex(index)
                self.assertEqual(len(viewer.checked_spectra()), len(paths))
                self.assertEqual({viewer.tree.topLevelItem(i).toolTip(0)
                                  for i in range(viewer.tree.topLevelItemCount())},
                                 {group.key.category_value for group in viewer.plot_panels["S"].groups})
            self.assertEqual(combo.currentData(), levels[0])
            if len(paths) > 1:
                self.assertEqual(viewer.tree.topLevelItemCount(), 3)

    def test_folder_color_is_shared_across_channels_and_root_files_stay_separate(self):
        from dataclasses import replace
        from pathlib import Path, PureWindowsPath

        viewer, _ = self.viewer()
        root = Path("D:/spectra")
        sources = []
        for index, name in enumerate(("root.sme", "A/one.sme", "A/deeper/two.sme", "B/three.sme"), 1):
            source = make_spectrum(index)
            channel = source.channels[0]
            if index == 3:
                channel = replace(channel, metadata={**channel.metadata, "channel_id": 2})
            sources.append(replace(source, path=root / name, channels=(channel,)))
        viewer.apply_load_result(LoadResult(tuple(sources), ()), replace=True, folders=(root,))
        viewer.check_all_spectra()
        viewer.set_color_mode("folder")
        self.assertFalse(viewer.folder_level_combo.isHidden())
        colors = {}
        for group in viewer.plot_panels["S"].groups:
            colors.setdefault(PureWindowsPath(group.key.category_value).name, []).append(group.color.name())
        self.assertEqual(set(colors), {"spectra", "A", "B"})
        self.assertEqual(len(colors["A"]), 2)
        self.assertEqual(colors["A"][0], colors["A"][1])
        self.assertEqual(len({values[0] for values in colors.values()}), 3)
        from unittest.mock import patch
        from PyQt6.QtGui import QColor
        from metrology_app.spectra_color_dialog import SpectrumColorDialog
        groups = viewer.plot_panels["S"].groups
        key = next(g.key for g in groups if PureWindowsPath(g.key.category_value).name == "A")
        with patch.object(SpectrumColorDialog, "pick", return_value=QColor("#124589")):
            viewer._choose_legend_color(key)
        for group in viewer.plot_panels["S"].groups:
            folder = PureWindowsPath(group.key.category_value).name
            self.assertEqual(group.color.name(), "#124589" if folder == "A" else colors[folder][0])

    def test_click_point_then_enter_multi_digit_flag_and_reject_invalid_prefix(self):
        from PyQt6.QtCore import QPointF
        viewer, sources = self.viewer()
        viewer.apply_load_result(LoadResult(sources[:1],()),replace=True)
        viewer.test_flag_values = [0,1,-1,12,-12]
        window = viewer.open_wafer_map()
        APP.processEvents()
        plot = next(iter(window.wafer_plots.values())).plot
        scene = plot.getViewBox().mapViewToScene(QPointF(sources[0].x_mm,sources[0].y_mm))
        QTest.mouseClick(plot.viewport(),Qt.MouseButton.LeftButton,pos=plot.mapFromScene(scene))
        self.assertEqual(viewer._selected_keys,{sources[0].key})
        QTest.keyClicks(plot,'12')
        QTest.keyClick(plot,Qt.Key.Key_Return)
        self.assertEqual(viewer.test_flags,{sources[0].key:12})
        QTest.keyClicks(plot,'191')
        QTest.keyClick(plot,Qt.Key.Key_Return)
        self.assertEqual(viewer.test_flags,{sources[0].key:12})
        QTest.keyClicks(plot,'-12')
        QTest.keyClick(plot,Qt.Key.Key_Return)
        self.assertEqual(viewer.test_flags,{sources[0].key:-12})
        QTest.keyClicks(plot,'0')
        QTest.qWait(750)
        self.assertEqual(viewer.test_flags,{})
        QTest.keyClicks(plot,'1')
        viewer.select_spectrum_keys(set())
        QTest.qWait(750)
        self.assertEqual(viewer.test_flags,{})
        self.assertEqual(viewer.test_flag_values,[0,1,-1,12,-12])

    def test_color_by_folder_and_flag_groups_sources_and_survives_save_restore(self):
        from dataclasses import replace
        from pathlib import Path
        import numpy as np
        viewer, _ = self.viewer()
        sources = (make_spectrum(1), make_spectrum(2,wafer='W2'),
                   replace(make_spectrum(3),path=Path('C:/other/fixtures/W1.sme'),key='other'))
        viewer.apply_load_result(LoadResult(sources,()),replace=True)
        viewer.check_all_spectra()
        self.assertGreaterEqual(viewer.color_by_combo.findData('folder'),0)
        self.assertGreaterEqual(viewer.color_by_combo.findData('testflag'),0)
        viewer.set_color_mode('folder')
        panel = viewer.plot_panels['S']
        self.assertEqual(sorted(len(g.segments) for g in panel.groups),[1,2])
        self.assertTrue(all('Folder:' in g.key.legend_label for g in panel.groups))
        viewer.set_test_flags({sources[0].key:1,sources[1].key:1})
        viewer.set_color_mode('testflag')
        self.assertEqual(sorted(len(g.segments) for g in panel.groups),[1,2])
        self.assertTrue(any('TestFlag: 0' in g.key.legend_label for g in panel.groups))
        window = viewer.open_plot_window(panel)
        viewer.set_test_flags({sources[1].key:-1})
        self.assertEqual(len(panel.groups),3)
        self.assertEqual(len(window.panel.groups),3)
        for group in panel.groups:
            for segment in group.segments:
                np.testing.assert_array_equal(segment.y,[.7,.8,.9])
        viewer.undo_action.trigger()
        self.assertEqual(len(panel.groups),2)
        draft = viewer.workspace_snapshot()
        viewer.set_color_mode('wafer')
        viewer.restore_workspace(draft)
        self.assertEqual(viewer.color_mode,'testflag')
        self.assertEqual(len(panel.groups),2)
        viewer.set_analysis_mode('3sigma')
        self.assertEqual(viewer.color_mode,'wafer')
        viewer.set_analysis_mode('original')
        self.assertEqual(viewer.color_mode,'testflag')

    def test_color_by_group_uses_applied_head_and_mark_in_main_and_floating_plots(self):
        viewer, sources = self.viewer()
        choice = viewer.color_by_combo.findData("group")
        self.assertGreaterEqual(choice, 0)
        viewer.color_by_combo.setCurrentIndex(choice)
        panel = viewer.plot_panels["S"]
        floating = viewer.open_plot_window(panel)
        self.assertEqual([group.key.category_value for group in panel.groups], ["Unassigned"])

        viewer.group_options.assign_mark({sources[1].key}, "POR+")
        viewer.set_test_flags({sources[0].key: 1, sources[1].key: -1})
        viewer.select_spectrum_keys({sources[1].key})
        viewer.group_options.open_settings()
        controls = viewer.group_options.controls
        controls.enabled.setChecked(True)
        controls.change("head_names", {"0": "Default", "1": "Head A", "-1": "Head B"})

        def assignments(plot):
            return {group.key.category_value: {segment.spectrum_key for segment in group.segments}
                    for group in plot.groups}

        marks = {"POR": {sources[0].key}, "POR+": {sources[1].key}}
        groups = {"POR Head A": {sources[0].key}, "POR+ Head B": {sources[1].key}}
        self.assertEqual(assignments(panel), marks)
        controls.apply_button.click()
        selection = viewer._data_selection_dialog()
        self.addCleanup(selection.deleteLater)
        order = selection.model.frame
        self.assertEqual(order["Order / Head"].tolist(), ["Head A", "Head B"])
        self.assertEqual(order["Order / Mark"].tolist(), ["POR", "POR+"])
        self.assertEqual(order["Order / Group"].tolist(), ["POR Head A", "POR+ Head B"])
        self.assertEqual(assignments(panel), groups)
        self.assertEqual(assignments(floating.panel), groups)
        self.assertEqual(len({group.color.name() for group in panel.groups}), 2)
        self.assertTrue(all(group.key.legend_label.startswith("Group: ") for group in panel.groups))
        self.assertEqual(tuple(viewer.checked_spectra()), sources)
        self.assertEqual(viewer._selected_keys, {sources[1].key})

        viewer.undo_action.trigger()
        self.assertEqual(assignments(panel), marks)
        viewer.redo_action.trigger()
        self.assertEqual(assignments(panel), groups)
        draft = viewer.workspace_snapshot()
        viewer.set_color_mode("wafer")
        viewer.restore_workspace(draft)
        self.assertEqual(viewer.color_mode, "group")
        self.assertEqual(assignments(panel), groups)
        self.assertEqual(assignments(floating.panel), groups)

    def test_group_color_mark_level_merges_and_splits_hierarchical_marks(self):
        viewer, sources = self.viewer()
        marks = viewer.group_options
        marks.add_named_mark({source.key for source in sources}, "DOE")
        marks.add_named_mark({sources[0].key}, "POR", append=True)
        marks.add_named_mark({sources[1].key}, "POR-", append=True)
        viewer.set_color_mode("group")
        panel = viewer.plot_panels["S"]
        floating = viewer.open_plot_window(panel)
        self.assertEqual({group.key.category_value for group in panel.groups}, {"DOE/POR", "DOE/POR-"})

        levels = viewer.group_color_level_combo
        levels.setCurrentIndex(levels.findData(1))
        group, = panel.groups
        self.assertEqual(group.key.category_value, "DOE")
        self.assertEqual({segment.spectrum_key for segment in group.segments}, {source.key for source in sources})
        self.assertEqual([curve.key for curve in floating.panel.groups], [group.key])
        snapshot = viewer.workspace_snapshot()

        levels.setCurrentIndex(levels.findData(2))
        self.assertEqual({curve.key.category_value for curve in panel.groups}, {"DOE/POR", "DOE/POR-"})
        self.assertEqual(len({curve.color.name() for curve in panel.groups}), 2)
        viewer.restore_workspace(snapshot)
        self.assertEqual(levels.currentData(), 1)
        self.assertEqual([curve.key.category_value for curve in panel.groups], ["DOE"])

    def test_clicking_a_folder_or_group_legend_selects_its_checked_spectra(self):
        from dataclasses import replace
        from pathlib import Path, PureWindowsPath

        viewer, _ = self.viewer()
        sources = tuple(replace(make_spectrum(die), path=Path(f"C:/batch/{folder}/{die}.sme"))
                        for die, folder in enumerate(("First", "First", "Second", "First"), start=1))
        first, second, other, unchecked = sources
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        viewer.set_spectrum_checks({unchecked.key: False})
        marks = viewer.group_options
        marks.add_named_mark({first.key, second.key, unchecked.key}, "DOE")
        marks.add_named_mark({first.key}, "POR", append=True)
        marks.add_named_mark({second.key}, "POR-", append=True)
        viewer.show()
        panel = viewer.plot_panels["S"]
        floating = viewer.open_plot_window(panel)
        legend = viewer.legends["NCS"]

        for mode, category in (("folder", str(PureWindowsPath("C:/batch/First"))), ("group", "DOE")):
            with self.subTest(mode=mode):
                viewer.set_color_mode(mode)
                if mode == "group":
                    levels = viewer.group_color_level_combo
                    levels.setCurrentIndex(levels.findData(1))
                viewer.select_spectrum_keys({other.key})
                item = next(legend.item(i) for i in range(legend.count())
                            if legend.item(i).data(Qt.ItemDataRole.UserRole).category_value == category)
                legend.scrollToItem(item)
                APP.processEvents()
                QTest.mouseClick(legend.viewport(), Qt.MouseButton.LeftButton,
                                 pos=legend.visualItemRect(item).center())
                selected = {first.key, second.key}
                self.assertEqual(panel.selected_keys, selected)
                self.assertEqual(floating.panel.selected_keys, selected)
                self.assertCountEqual(viewer.tree.selectedItems(), [viewer.spectrum_items[key] for key in selected])
                self.assertTrue(item.isSelected())
                self.assertTrue(item.font().bold())
                self.assertEqual({source.key for source in viewer.checked_spectra()}, selected | {other.key})
                key = item.data(Qt.ItemDataRole.UserRole)
                self.assertFalse(viewer.channel_hidden(key))
                QTest.mouseDClick(legend.viewport(), Qt.MouseButton.LeftButton,
                                  pos=legend.visualItemRect(item).center())
                self.assertTrue(viewer.channel_hidden(key))
                QTest.mouseDClick(legend.viewport(), Qt.MouseButton.LeftButton,
                                  pos=legend.visualItemRect(item).center())
                self.assertFalse(viewer.channel_hidden(key))

    def test_die_map_menu_and_flag_entry_obey_configured_values(self):
        viewer, sources = self.viewer()
        viewer.select_spectrum_keys({sources[0].key})
        window = viewer.open_wafer_map()
        APP.processEvents()
        menu = window.build_selection_menu(('W1','L1','P1'))
        self.assertEqual([a.text() for a in menu.actions() if not a.isSeparator()], [
            "Check All Spectra", "Uncheck All Spectra",
            "Check Selected", "Uncheck Selected", "Check Unselected", "Uncheck Unselected",
            "Restore Unchecked Selection", "Apply Check To Similar Wafer",
            "Remove Selection", "Restore Removed Selection",
            "Apply Remove to Uncheck", "Restore Applied Unchecks",
            "Set as BSL", "Clear BSL", "Highlight", "Clear Highlight", "Set Mark", "Set Test Flag",
            "Export Checked Spectra…",
        ])
        next(a for a in menu.actions() if a.text() == 'Highlight').trigger()
        self.assertEqual(viewer.highlighted_keys, {sources[0].key})
        plot = next(iter(window.wafer_plots.values())).plot
        QTest.keyClicks(plot, '1')
        QTest.keyClick(plot, Qt.Key.Key_Return)
        self.assertEqual(viewer.test_flags, {sources[0].key:1})
        QTest.keyClicks(plot, '9')
        QTest.keyClick(plot, Qt.Key.Key_Return)
        self.assertEqual(viewer.test_flags, {sources[0].key:1})
        QTest.keyClicks(plot, '-1')
        QTest.keyClick(plot, Qt.Key.Key_Return)
        self.assertEqual(viewer.test_flags, {sources[0].key:-1})
        viewer.undo_action.trigger()
        self.assertEqual(viewer.test_flags, {sources[0].key:1})
        QTest.keyClicks(window.page_size_spin, '2')
        self.assertEqual(viewer.test_flags, {sources[0].key:1})

    def viewer(self):
        from metrology_app.spectra_viewer import SpectraViewerWindow
        viewer = SpectraViewerWindow()
        viewer.document.force_close = True
        self.addCleanup(viewer.deleteLater)
        self.addCleanup(viewer.close)
        sources = (make_spectrum(1), make_spectrum(2))
        viewer.apply_load_result(LoadResult(sources, ()), replace=True)
        viewer.check_all_spectra()
        return viewer, sources

    def test_default_marks_append_replace_and_undo(self):
        viewer, sources = self.viewer()
        options = viewer.group_options
        self.assertEqual([s['name'] for s in options.saved['definition']['mark_values']],
                         ['POR', 'POR+', 'POR-'])
        keys = {sources[0].key}
        options.add_named_mark(keys, 'Old', append=False)
        options.add_named_mark(keys, 'POR', append=True)
        self.assertEqual(options.labels()[sources[0].key]['mark'], 'Old/POR')
        self.assertIn('Old/POR', [s['name'] for s in options.saved['definition']['mark_values']])
        viewer.undo_action.trigger()
        self.assertEqual(options.labels()[sources[0].key]['mark'], 'Old')
        viewer.redo_action.trigger()
        options.add_named_mark(keys, 'POR', append=False)
        self.assertEqual(options.labels()[sources[0].key]['mark'], 'POR')
        self.assertEqual(options.labels()[sources[1].key]['mark'], 'POR')

    def test_group_details_keep_applied_flags_when_info_changes(self):
        viewer, sources = self.viewer()
        options = viewer.group_options
        viewer.set_test_flags({sources[0].key: 1})
        options.open_settings()
        model = options.details_model
        self.assertEqual(model.data(model.index(0, 0)), 'W1')
        self.assertEqual(model.data(model.index(0, 4)), '1')
        self.assertTrue(model.setData(model.index(1, 4), '-1', Qt.ItemDataRole.EditRole))
        options.controls.apply_button.click()
        self.assertEqual(viewer.test_flags, {sources[0].key: 1, sources[1].key: -1})
        viewer.set_test_flags({sources[0].key: -1})
        self.assertEqual(viewer.test_flags[sources[0].key], -1)
        self.assertEqual(model.data(model.index(0, 4)), '1')
        viewer.undo_action.trigger()
        self.assertEqual(viewer.test_flags[sources[0].key], 1)
        self.assertEqual(model.data(model.index(0, 4)), '1')

    def test_highlight_survives_selection_clear_and_restore_without_curve_rebuild(self):
        viewer, sources = self.viewer()
        panel = viewer.plot_panels['S']
        items = tuple(panel._curve_items)
        bounds = panel.plot.getViewBox().viewRange()
        viewer.select_spectrum_keys({sources[0].key})
        action = next(a for a in viewer.build_tree_menu().actions() if a.text() == 'Highlight')
        action.trigger()
        viewer.select_spectrum_keys(set())
        self.assertEqual(viewer.highlighted_keys, {sources[0].key})
        self.assertTrue(panel._emphasis_items)
        self.assertEqual(panel._emphasis_items[0].core_pen.color().name(), '#ff3d00')
        self.assertEqual(tuple(panel._curve_items), items)
        self.assertEqual(panel.plot.getViewBox().viewRange(), bounds)
        draft = viewer.workspace_snapshot()
        viewer.restore_workspace(draft)
        self.assertEqual(viewer.highlighted_keys, {sources[0].key})
        viewer.apply_load_result(LoadResult(sources,()),replace=True)
        viewer.check_all_spectra()
        self.assertFalse(viewer.highlighted_keys)
        self.assertFalse(panel._emphasis_items)

    def test_highlight_hidden_channels_and_batched_sme_colours_preserve_samples(self):
        viewer, sources = self.viewer()
        from metrology_app.spectra_plots import CurveGroup, CurveSegment, SpectrumPlotPanel
        from PyQt6.QtGui import QColor
        import numpy as np
        panel = SpectrumPlotPanel("Dual", dual=True, parent=viewer)
        groups = [CurveGroup(i,QColor('#0077bb'),(CurveSegment(str(i),np.arange(4.),np.arange(4.)+i),))
                  for i in range(40)]
        panel.set_curves(groups,secondary=groups)
        originals = tuple(panel._curve_items)
        panel.set_emphasized_keys({'2'})
        self.assertEqual(len(panel._emphasis_items),2)
        panel.set_hidden_keys({2})
        self.assertFalse(panel._emphasis_items)
        panel.set_hidden_keys(set())
        self.assertEqual(tuple(panel._curve_items),originals)
        self.assertEqual(len(panel._emphasis_items),2)
        panel.set_emphasized_keys(set())
        self.assertFalse(panel._emphasis_items)

    def test_u_unchecks_selected_curve_in_main_and_floating_plot(self):
        viewer, sources = self.viewer()
        viewer.resize(1000, 700)
        viewer.show()
        panel = viewer.plot_panels['S']
        viewer.select_spectrum_keys({sources[0].key})
        panel.plot.setFocus()
        QTest.keyClick(panel.plot, Qt.Key.Key_U)
        self.assertNotIn(sources[0], viewer.checked_spectra())
        viewer.check_all_spectra()
        window = viewer.open_plot_window(panel)
        viewer.select_spectrum_keys({sources[1].key})
        QTest.keyClick(window.panel.plot, Qt.Key.Key_U)
        self.assertNotIn(sources[1], viewer.checked_spectra())
        viewer.check_all_spectra()
        from PyQt6.QtWidgets import QLineEdit
        editor = QLineEdit(viewer)
        QTest.keyClick(editor,Qt.Key.Key_U)
        self.assertEqual(editor.text(),'u')
        self.assertEqual(viewer.checked_spectra(),sources)


if __name__ == '__main__':
    unittest.main()
