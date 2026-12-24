from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
from PyQt6.QtWidgets import QApplication, QMessageBox
from metrology_app.matching import MatchWorkbook, ParameterMapping
from metrology_app.matching_window import MatchingWindow
from metrology_app.tem_data import Layer
from metrology_app.tem_match import summary

APP = QApplication.instance() or QApplication([])
KEYS = {"reference": ["Wafer ID", "Site"], "raw": ["Wafer ID", "Die Seq"]}


def fixture():
    layer = Layer({"CD": 2, "Depth": 1})
    rows = []
    for w in ("W01", "W02", "W03"):
        sites = layer.wafers[w] = {}
        for i in range(90):
            rows.append([w, str(i), str(i), str(i + 1), str(i), "3"])
            if i < 5:
                sites[str(i)] = [{"CD": [[str(i*2), False], [str(i*2+2), False]],
                                  "Depth": [[str(i), False]]}]
    return layer, pd.DataFrame(rows, columns=["Wafer ID", "Die Seq", "CD", "Depth", "X", "Y"])


def book(frame, raw, **kw):
    return MatchWorkbook(frame, raw, [ParameterMapping(p, p, p) for p in ("CD", "Depth")],
                         workbook_type="type2", match_type="TEM", matching_keys=KEYS, **kw)


class TemTests(TestCase):
    def test_pair_scope(self):
        layer, raw = fixture()
        frame = summary(layer)
        frame.loc[0, "CD"] = ""
        state = {"excluded": [["W02", "1", "CD"]]}
        full = book(frame, raw, tem=state)
        result = full.analyze()
        small = book(frame, raw[raw["Die Seq"].astype(int) < 5].reset_index(drop=True), tem=state)
        self.assertEqual(result.card("CD"), small.analyze().card("CD"))
        self.assertEqual(result.card("CD").valid_pairs, 13)
        self.assertEqual(result.card("Depth").valid_pairs, 15)
        data = result.group_series("CD", trend=True)
        self.assertEqual(len(data), 15)
        self.assertEqual(data["TEM Mean"].count(), 14)
        self.assertEqual(data["Bias"].count(), 13)
        self.assertEqual(len(full.stage_frame("preview")), 270)

    def test_inline_error_mapping_and_inactive_arrow(self):
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtTest import QTest
        w, restored = MatchingWindow(), MatchingWindow()
        try:
            w.apply_analysis_settings({"workbook_type": "type2", "match_type": "TEM"}, refresh=False)
            layer, raw = fixture()
            frame = summary(layer)
            frame["Upper"] = "2.5"
            w.set_reference_frame(frame)
            w.set_raw_frame(raw)
            w.set_matching_keys(KEYS)
            table = w.mapping_table
            header = table.horizontalHeader()
            pos, neg = [header.logicalIndex(i) for i in (4, 5)]
            self.assertEqual([table.horizontalHeaderItem(i).text() for i in (pos, neg)],
                             ["PosError", "NegError"])
            self.assertEqual(table.cellWidget(0, pos).currentData(), "CD PosError")
            with patch("metrology_app.matching_window.QInputDialog.getItem", return_value=("CD", True)):
                w.add_parameter_mapping()
            table.cellWidget(0, pos).setCurrentText("Upper")
            table.cellWidget(0, neg).setCurrentText("None")
            self.assertEqual(table.cellWidget(table.rowCount()-1, pos).currentData(), "Upper")
            self.assertEqual(table.cellWidget(table.rowCount()-1, neg).currentData(), "")
            w.tem_errors.click()
            data = w.run_analysis().series("CD")
            self.assertTrue(data["PosError"].eq(2.5).all())
            self.assertTrue(data["NegError"].isna().all())
            self.assertFalse(data["Show errors"].any())
            with TemporaryDirectory() as tmp:
                restored.load_workbook(w.save_workbook(Path(tmp) / "inline.mwkb"))
                self.assertFalse(restored.tem_errors.isChecked())
                self.assertEqual(restored.mapping_table.cellWidget(0, pos).currentData(), "Upper")
                self.assertEqual(restored.mapping_table.cellWidget(0, neg).currentData(), "")
            button = w.organize_tem
            button.resize(button.sizeHint())
            QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=QPoint(button.width()-7, button.height()//2))
            self.assertIsNone(w.tem.child)
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.assertIsNotNone(w.tem.child)
        finally:
            for window in (w, restored):
                window.document.force_close = True
                window.close()
                window.deleteLater()
            APP.processEvents()

    def test_save_copy(self):
        w, reopened = MatchingWindow(), MatchingWindow()
        try:
            w.apply_analysis_settings({"workbook_type": "type2", "match_type": "TEM"}, refresh=False)
            child = w.tem.open()
            self.assertIs(child, w.tem.open())
            layer, raw = fixture()
            child.replace_layer(layer, draft_name="Test")
            w.tem.copy()
            self.assertEqual(len(w.reference_frame), 15)
            w.set_raw_frame(raw.iloc[:15])
            w.matching_conditions.by_row.click()
            w.tem.toggle([(0, "CD")], True)
            self.assertEqual(w.run_analysis().card("CD").valid_pairs, 14)
            layer.wafers["W01"]["0"][0]["CD"][0][0] = "12"
            child.dirty = True
            with TemporaryDirectory() as folder:
                path = w.save_workbook(Path(folder) / "test.mwkb")
                reopened.load_workbook(path)
                self.assertTrue(reopened.tem.active)
                self.assertIn("Source updated", reopened.reference_title.text())
                self.assertEqual(float(reopened.reference_frame.iloc[0]["CD"]), 1)
                self.assertEqual(reopened.tem.open().layer.wafers, layer.wafers)
                self.assertEqual(reopened.result.card("CD").valid_pairs, 14)
                with patch.object(QMessageBox, "exec", lambda b: b.buttons()[0].click()), patch.object(
                        QMessageBox, "clickedButton", lambda b: next(i for i in b.buttons() if i.text()=="Replace")):
                    reopened.tem.copy()
                self.assertEqual(float(reopened.reference_frame.iloc[0]["CD"]), 7)
                reopened.reference_model.undo.undo()
                self.assertEqual(float(reopened.reference_frame.iloc[0]["CD"]), 1)
                self.assertEqual(reopened.tem.state["excluded"], [["W01", "0", "CD"]])
        finally:
            for window in (w, reopened):
                window.document.force_close = True
                window.close()
                window.deleteLater()
            APP.processEvents()

    def test_radius_and_excel(self):
        from openpyxl import load_workbook
        from metrology_app.tem_radius import project
        from metrology_app.excel_export import write_workbook
        from metrology_app.export_sheets import export_sheet_names
        from dataclasses import asdict
        layer, raw = fixture()
        state = {"layer": asdict(layer), "excluded": [["W02", "1", "CD"]],
                 "coordinates": {"preview": {"manual": True, "rows": raw[["X", "Y"]].values.tolist()},
                                 "final": {"x": "X", "y": "Y"}},
                 "radius": {"errors": True}}
        ref = summary(layer)
        small = book(ref, raw.iloc[:15], tem=state)
        self.assertIn("retained", project(small, small.analyze()).message)
        stages = []
        for stage in ("preview", "final"):
            b = book(ref, raw, tem=state, result_mode=stage, final_match_raw=raw)
            result = b.analyze()
            model = project(b, result)
            series = list(model.series("CD"))
            self.assertEqual(len(series), 7)
            self.assertEqual(sum(len(s[-1]) for s in series), 285)
            self.assertEqual(series[0][-1][0]["value"] if stage == "final" else round(series[0][-1][0]["value"]), int(stage=="preview"))
            stages.append((b, result, raw, []))
        snapshot = dict(stages=stages, reference=ref)
        names = export_sheet_names(snapshot, matching=True)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"TEM.xlsx"
            write_workbook(path, **snapshot, selected_sheets=names)
            report = load_workbook(path)
            for suffix in (" (WO Card)", " (W Card)"):
                radius = report["TEM Radius"+suffix]._charts[0]
                self.assertEqual(len(radius.series), 7)
                self.assertEqual(radius.series[-1].marker.symbol, "x")
                self.assertIsNotNone(radius.series[-1].errBars.plus.numRef)
                trend = report["Match Original"+suffix]._charts[1]
                self.assertEqual(trend.series[-1].tx.v, "TEM (Excluded)")
                self.assertIsNotNone(trend.series[-1].errBars.minus.numRef)
                # Excel rejects a line containing both noFill and solidFill.
                for chart in (radius, trend):
                    line = chart.series[-1].graphicalProperties.line
                    self.assertTrue(line.noFill)
                    self.assertIsNone(line.solidFill)
            self.assertIn("TEM Plot", report.sheetnames)
            report.close()

    def test_live_radius_and_selection(self):
        from metrology_app.tem_radius_ui import CoordinateDialog
        from metrology_app.appearance import set_theme_palette
        from metrology_app.workbook_startup import WorkbookStartupDialog
        from metrology_app.tem_radius import project
        from metrology_app.match_groups import row_ids
        layer, raw = fixture()
        frame = summary(layer)
        dialog = WorkbookStartupDialog(new=True)
        dialog.workbook_type.setCurrentIndex(dialog.workbook_type.findData("type2"))
        self.assertEqual(dialog.type2_mode.currentText(), "Baseline")
        dialog.type2_mode.setCurrentText("TEM")
        w = MatchingWindow()
        try:
            w.apply_analysis_settings(dialog.settings(), refresh=False)
            w.set_reference_frame(frame)
            w.set_raw_frame(raw)
            w.set_matching_keys(KEYS)
            page = w.tem_radius
            from PyQt6.QtWidgets import QLabel
            self.assertIsInstance(page.count, QLabel)
            xy = CoordinateDialog(page, raw, {})
            xy.mode.setCurrentIndex(1)
            APP.clipboard().setText(raw[["X", "Y"]].to_csv(sep="\t", header=False, index=False))
            xy.paste()
            self.assertEqual(len(xy.rows), 270)
            xy.move(xy.history, xy.future)
            self.assertEqual(xy.rows, [])
            xy.move(xy.future, xy.history)
            w.tem.state["coordinates"] = {"preview": xy.config}
            w.tem.toggle([(5, "CD")], True)
            w.run_analysis()
            w.results_tabs.setCurrentWidget(page)
            for theme in ("light", "dark"):
                set_theme_palette(theme)
                page.refresh()
                page.canvas.draw()
                self.assertEqual(page.count.property("status"), "valid")
                self.assertEqual(len(page.canvas.figure.axes), 2)
                self.assertEqual(len(list(page.model.series("CD"))), 7)
            self.assertTrue(w._workspace_data_follows_workbook())
            self.assertIn("TEM Radius (WO Card)", w.excel_export_sheet_plan(native=True)[0])
            w.set_raw_frame(raw[raw["Die Seq"].astype(int)<5].reset_index(drop=True))
            w.run_analysis()
            self.assertEqual(len(page.canvas.figure.axes), 0)
            self.assertEqual(page.count.property("status"), "mismatch")
            self.assertIn("270 coordinates / 15 Raw Data rows", page.count.text())
            self.assertNotIn("TEM Radius (WO Card)", w.excel_export_sheet_plan(native=True)[0])
            w.set_raw_frame(raw.iloc[::-1].reset_index(drop=True))
            w.run_analysis()
            self.assertEqual(w.result.card("CD").valid_pairs, 14)
            self.assertEqual(len(list(page.model.series("CD"))), 7)
            self.assertEqual(w.tem.state["coordinates"]["preview"]["rows"], xy.rows)
            records = [{"key": key, "id": str(i)} for i, key in enumerate(row_ids(raw))]
            selection = {"records": records, "excluded": [str(i) for i in range(20)]}
            b = book(frame, raw, tem=w.tem.state, grouping_state={"data_selection": selection})
            result = b.analyze()
            self.assertEqual(result.card("CD").valid_pairs, 9)
            b.tem["radius"] = {"selection": True}
            model = project(b, result)
            self.assertEqual(sum(pt["kind"] == "OCD" for pt in model.points), 500)
            self.assertEqual(model.points[0]["x"], 20)
        finally:
            dialog.deleteLater()
            w.document.force_close = True
            w.close()
            w.deleteLater()
            APP.processEvents()

    def test_single_wafer_and_map(self):
        from PyQt6.QtWidgets import QMenu
        layer, raw = fixture()
        w = MatchingWindow()
        try:
            w.apply_analysis_settings({"workbook_type": "type2", "match_type": "TEM"}, refresh=False)
            w.set_reference_frame(summary(layer))
            w.set_raw_frame(raw)
            w.set_matching_keys(KEYS)
            w.run_analysis()
            w.results_tabs.setCurrentWidget(w.wafer_groups_widget)
            w._wafer_checked("CD", 1, True)
            details = w.plot_groups["CD"]["wafer_details"]
            detail = next(iter(details.values()))
            self.assertEqual(detail["result"].source_rows, tuple(range(90,95)))
            menu = QMenu()
            detail["plots"]["trend"].point_selection.tem_menu(menu, {90})
            menu.actions()[0].trigger()
            self.assertEqual(w.tem.state["excluded"], [["W02", "0", "CD"]])
            w.run_analysis()
            self.assertEqual(w.result.card("CD").valid_pairs, 14)
            child = w.open_stage_workspace("preview")
            self.assertTrue(child.copy_from_wkb_action.isChecked())
            self.assertEqual(len(child.model.document_frame()), 270)
            w._change_chart_checks({1}, False)
            selected = w.result.group_plan.state["data_selection"]
            self.assertEqual(len(selected["excluded"]), 1)
            self.assertEqual(w.result.card("CD").valid_pairs, 13)
            self.assertEqual(w.result.card("Depth").valid_pairs, 14)
        finally:
            w.document.force_close = True
            w.close()
            w.deleteLater()
            APP.processEvents()

    def test_matplotlib_and_manual_errors(self):
        from metrology_app.excel_export import write_workbook, parameter_figure
        from metrology_app.export_preview import preview_charts
        from metrology_app.export_sheets import export_sheet_contents
        from openpyxl import load_workbook
        layer, raw = fixture()
        ref = summary(layer)
        ref.loc[1, "CD PosError"] = "-1"
        b = book(ref, raw, tem={"excluded": [["W02", "2", "CD"]], "errors": {"CD": ["CD PosError", ""]},
                               "coordinates": {"preview": {"x":"X", "y":"Y"}}})
        result = b.analyze()
        data = result.series("CD")
        self.assertTrue(pd.isna(data.iloc[1]["PosError"]))
        self.assertTrue(data["NegError"].isna().all())
        snapshot = dict(reference=ref, stages=[(b, result, raw, [])])
        preview = preview_charts(export_sheet_contents(snapshot, matching=True, native=False), native=False)
        series = preview["Match Original (WO Card)"][0].render(None)["series"]
        self.assertEqual(series[-1]["name"], "TEM (Excluded)")
        self.assertEqual(len(series[-1]["data"]), 1)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "charts.xlsx"
            write_workbook(path, **snapshot, native=False)
            report = load_workbook(path)
            self.assertEqual(len(report["TEM Radius (WO Card)"]._images), 2)
            self.assertGreater(len(report["Match Original (WO Card)"]._images), 2)
            report.close()

    def test_blank_sites_incomplete_fit_group_and_final(self):
        from metrology_app.tem_radius import project
        layer, raw = fixture()
        for w, site, pictures in layer.sites():
            pictures[0]["CD"] = [["0", True], ["", False]]
        layer.wafers["W03"]["4"] = []
        layer.wafers["W01"]["0"][0]["CD"] = [["0", False]]
        frame = summary(layer)
        self.assertEqual(frame.iloc[-1]["CD"], "")
        self.assertEqual(frame.iloc[-1]["Depth"], "")
        self.assertEqual(float(frame.iloc[0]["CD"]), 0)
        for mode in ("preview", "final"):
            b = book(frame, raw, result_mode=mode, final_match_raw=raw, grouping_state={"enabled": True,
                     "mark_enabled": True}, tem={"coordinates": {mode: {"x": "X", "y": "Y"}}})
            result = b.analyze()
            self.assertEqual(result.card("CD").valid_pairs, 1)
            self.assertTrue(pd.isna(result.card("CD").slope))
            self.assertEqual(result.card("Depth").valid_pairs, 14)
            self.assertEqual(len(result.group_series("CD", trend=True)), 15)
            model = project(b, result)
            if mode == "final":
                self.assertEqual(sum(len(s[-1]) for s in model.series("CD")), 271)
            else:
                self.assertIn("CD", model.unavailable)

    def test_child_import_save_as_discard_and_cancel(self):
        from PyQt6.QtWidgets import QFileDialog
        from metrology_app.workspace_store import load_workspace
        from dataclasses import asdict
        import json
        layer, raw = fixture()
        w = MatchingWindow()
        try:
            w.apply_analysis_settings({"workbook_type": "type2", "match_type": "TEM"}, refresh=False)
            with TemporaryDirectory() as tmp:
                source, target = Path(tmp)/"source.tem.json", Path(tmp)/"copy.tem.json"
                source.write_text(json.dumps(asdict(layer)), encoding="utf8")
                child = w.tem.open()
                with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
                    child.open_file()
                self.assertTrue(child.dirty)
                self.assertIsNone(child.path)
                self.assertTrue(w.reference_frame.empty)
                child.edit([(child.layer.wafers["W01"]["0"][0]["CD"][0], "007.000")], None)
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                    child.save_copy()
                self.assertTrue(child.dirty)
                self.assertNotEqual(source.read_bytes(), target.read_bytes())
                self.assertEqual(asdict(layer), json.loads(source.read_text()))
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(Path(tmp)/"New.mwkb"), "")):
                    self.assertTrue(child.save())
                self.assertFalse(child.dirty)
                self.assertTrue(load_workspace(w.workbook_path).frames["reference"].empty)
                child.edit([(child.layer.wafers["W01"]["0"][0]["CD"][0], "10.0")], None)
                w.tem.copy()
                self.assertTrue(child.dirty)
                self.assertEqual(float(w.reference_frame.iloc[0]["CD"]), 6)
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
                    self.assertFalse(child.close())
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                    self.assertTrue(child.close())
                self.assertIn("Source updated", w.reference_title.text())
                self.assertEqual(float(w.reference_frame.iloc[0]["CD"]), 6)
                self.assertEqual(w.tem.open().layer.wafers["W01"]["0"][0]["CD"][0][0], "007.000")
        finally:
            w.document.force_close = True
            w.close()
            w.deleteLater()
            APP.processEvents()

    def test_manual_replacement_and_undo(self):
        layer, raw = fixture()
        w = MatchingWindow()
        try:
            w.apply_analysis_settings({"workbook_type": "type2", "match_type": "TEM"}, refresh=False)
            w.tem.open().replace_layer(layer, draft_name="original")
            w.tem.copy()
            w.tem.toggle([(0, "CD"), (7, "Depth")], True)
            w.reference_model.edit({(1, 2): "100.00"})
            w.tem.child.edit([(layer.wafers["W01"]["0"][0]["CD"][0], "1")], None)
            self.assertIn("Manually edited · Source updated", w.reference_title.text())
            with patch.object(QMessageBox, "exec", return_value=0):
                w.tem.copy()
            self.assertEqual(w.reference_frame.iloc[0]["CD"], "100.00")
            frame = summary(layer).iloc[::-1][["Site", "CD", "Wafer ID"]]
            w.reference_model.replace_matrix([list(frame)] + frame.values.tolist())
            self.assertEqual(w.tem.state["excluded"], [["W01", "0", "CD"]])
            self.assertIn((15, 1), w.tem.marked)
            w.reference_model.undo.undo()
            self.assertEqual(len(w.tem.state["excluded"]), 2)
            w.reference_model.undo.redo()
            self.assertIn((15, 1), w.tem.marked)
            w.tem.toggle([(14, "CD")], False)
            self.assertEqual(w.tem.marked, set())
        finally:
            w.document.force_close = True
            w.close()
            w.deleteLater()
            APP.processEvents()

    def test_palette_color_binding_and_invalid_coordinates(self):
        from metrology_app.color_palette import palette, colors
        from metrology_app.tem_radius import project
        layer, raw = fixture()
        auto = {"mode": "Auto Palette"}
        auto["colors"] = colors(layer.wafers, auto)
        self.assertEqual(palette(3), ["#D5848A", "#83AD6D", "#73A1DC"])
        self.assertEqual(colors(reversed(layer.wafers), auto), auto["colors"])
        coords = raw[["X", "Y"]].values.tolist()
        coords[1] = ["", "15"]
        state = {"coordinates": {"preview": {"manual": True, "rows": coords}},
                 "radius": {"palette": auto, "wafers": ["W01", "W03"]}}
        b = book(summary(layer), raw, tem=state)
        restored = MatchWorkbook.from_snapshot(b.to_snapshot())
        model = project(restored, restored.analyze())
        self.assertEqual(model.invalid, [2])
        self.assertEqual([s[1] for s in model.series("CD")], ["#D5848A", "#73A1DC"]*2)
        self.assertEqual(model.points[4]["x"], 3)
        self.assertNotIn(1, [pt["row"] for pt in model.points])

    def test_mapping_order_and_group_exclusion(self):
        layer, raw = fixture()
        frame = summary(layer)
        state = {"excluded": [["W02","3","CD"]], "show_errors": False}
        b = book(frame, raw, tem=state, grouping_state={"enabled":True, "mark_enabled":True})
        result = b.analyze()
        scoped = result.plot_scope(range(90, 180), local_card=True)
        self.assertEqual(scoped.card("CD").valid_pairs, 4)
        self.assertEqual(scoped.card("Depth").valid_pairs, 5)
        self.assertEqual(scoped.series("CD")["TEM Mean"].count(), 5)
        self.assertFalse(scoped.series("CD")["Show errors"].any())
        self.assertTrue(pd.isna(scoped.series("CD").iloc[3]["Bias %"]))
        self.assertEqual(scoped.id_alignment.reference_rows[93], 8)
        self.assertEqual(len(scoped.group_series("CD", trend=True)), 5)
