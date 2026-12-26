from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
import pandas as pd
from PyQt6.QtWidgets import QApplication

from metrology_app.reference_alignment import (AlignmentColumns, infer_alignment_columns, wafer_groups,
    wafer_row_order, coordinate_row_order, coordinate_bias, load_alignment_output)

APP = QApplication.instance() or QApplication([])


class ReferenceAlignmentTests(unittest.TestCase):
    def test_ref_data_waits_without_blocking_and_respects_the_current_tab(self):
        from threading import Event
        from time import monotonic
        from unittest.mock import patch
        from PyQt6.QtTest import QTest
        from metrology_app import reference_summary_window as ui

        release = Event()
        with patch.object(ui, "_prepare_analysis_backend", side_effect=lambda *_: release.wait(5)):
            window = ui.ReferenceSummaryWindow()
            window.document.force_close = True
            self.addCleanup(window.close)
            self.addCleanup(release.set)
            page = window.alignment
            frame = pd.DataFrame({"Wafer ID": ["W1"], "X(mm)": [1], "Y(mm)": [2], "CD": ["2.00"]})
            page.ref.set_frame(frame)
            page.raw.set_frame(frame)
            page.link_aligned()
            page.draw()
            self.assertTrue(window._analysis_loader.busy)
            window.tabs.setCurrentIndex(3)
            self.assertIsNone(window._analysis)
            window.tabs.setCurrentIndex(2)
            release.set()
            deadline = monotonic() + 5
            while window._analysis_loader.busy and monotonic() < deadline:
                QTest.qWait(10)
            self.assertFalse(window._analysis_loader.busy)
            self.assertIsNone(window._analysis)
            self.assertEqual(window.tabs.currentIndex(), 2)
            window.tabs.setCurrentIndex(3)
            self.assertIsNotNone(window._analysis)
            self.assertEqual(window.analysis.reference_model.document_frame()["CD"].tolist(), ["2.00"])

    def filter_wafers(self, widget, query="", *, cancel=False):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QDialog, QPushButton
        from metrology_app.match_group_ui import ColumnFilterDialog

        def edit(dialog):
            if not query and dialog.findChild(QPushButton, "removeColumnFilter"):
                dialog.findChild(QPushButton, "removeColumnFilter").click()
            else:
                dialog.query.setText(query)
            return QDialog.DialogCode.Rejected if cancel else QDialog.DialogCode.Accepted

        with patch.object(ColumnFilterDialog, "exec", edit):
            widget.filter_button.click()

    def test_wafer_filter_starts_full_and_remembers_partial_and_empty_selections(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QDialog
        from metrology_app.match_group_ui import ColumnFilterDialog
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage

        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(page.close)
        for sheet, widget in ((page.ref, page.ref_wafers), (page.raw, page.raw_wafers)):
            sheet.set_frame(pd.DataFrame({"Wafer ID": ["A", "B"]}))

            def edit(dialog):
                pool = dialog.filter_pool
                self.assertEqual([pool.item(i).text() for i in range(pool.count())], expected)
                self.assertEqual(dialog.available_pool.count(), 2 - len(expected))
                if expected:
                    pool.item(0).setSelected(True)
                    dialog.to_available.click()
                else:
                    dialog.swap_pools.click()
                return QDialog.DialogCode.Accepted

            self.filter_wafers(widget)
            self.assertEqual(sheet.wafer_filter, {})
            with patch.object(ColumnFilterDialog, "exec", edit):
                for expected, remaining in ((["A", "B"], ["B"]), (["B"], []), ([], ["A", "B"])):
                    page._edit_wafer_filter(widget)
                    self.assertEqual([key[0] for key in widget.visible_keys() if key], remaining)
            self.assertEqual(sheet.wafer_filter, {})

    def test_wafer_filters_refresh_all_analysis_tabs_and_survive_reopen(self):
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        window = ReferenceSummaryWindow()
        window.document.force_close = True
        self.addCleanup(window.close)
        page = window.alignment
        for sheet, prefix in ((page.ref, "R"), (page.raw, "D")):
            sheet.set_frame(pd.DataFrame({"Wafer ID": [prefix + n for n in "123"],
                                          "Die Seq": [1, 1, 1], "X(mm)": [1, 2, 3],
                                          "Y(mm)": [0, 0, 0], "CD": ["1.00", "2.10", "3"]}))
        page.link_aligned()
        links = page.links.copy()
        page.draw()
        analysis = window.analysis

        def check(ids):
            self.assertEqual(page.links, links)
            self.assertEqual([raw[0] for _, raw, _ in page.results], ids)
            self.assertEqual([raw[0] for _, raw, _ in window.trend_page._results], ids)
            if ids:
                analysis.copy_reference(["Wafer ID"])
                self.assertEqual(QApplication.clipboard().text().splitlines(), ["Wafer ID", *ids])
            for model in (analysis.reference_model, analysis.raw_model):
                self.assertEqual(model.document_frame().get("Wafer ID", pd.Series(dtype=str)).tolist(), ids)
            for chart in (analysis.correlation_page, analysis.sequence_page,
                          analysis.plot_page, analysis.radius_page):
                expected = ids * 2 if chart in (analysis.correlation_page, analysis.sequence_page) else ids
                self.assertEqual(chart.frame.get("Wafer ID", pd.Series(dtype=str)).tolist(), expected)

        check(["D1", "D2", "D3"])
        self.filter_wafers(page.ref_wafers, "R2", cancel=True)
        check(["D1", "D2", "D3"])
        self.filter_wafers(page.ref_wafers, "R2")
        check(["D2"])
        page.draw()
        check(["D2"])
        self.filter_wafers(page.raw_wafers, "D3")
        check([])
        self.filter_wafers(page.ref_wafers)
        check(["D3"])
        snapshot = window.workspace_snapshot()
        window.restore_workspace(snapshot)
        check(["D3"])
        self.filter_wafers(page.raw_wafers)
        check(["D1", "D2", "D3"])
        self.assertEqual(page.ref.frame()["CD"].tolist(), ["1.00", "2.10", "3"])

    def test_independent_source_selections_remember_filtered_rows(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QDialog
        from metrology_app.data_selection import DataSelectionDialog
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        window = ReferenceSummaryWindow()
        window.document.force_close = True
        self.addCleanup(window.close)
        page = window.alignment
        for sheet, prefix in ((page.ref, "R"), (page.raw, "D")):
            sheet.set_frame(pd.DataFrame({"Wafer ID": [prefix + n for n in "1213"],
                                          "Die Seq": [1, 1, 2, 1], "X(mm)": [0, 1, 2, 3],
                                          "Y(mm)": [0] * 4, "CD": [1, 2, 3, 4]}))
        page.link_aligned()
        page.draw()
        self.filter_wafers(page.raw_wafers, "D1")

        def edit(dialog):
            raw = dialog.windowTitle() == "Raw Data Selection"
            self.assertEqual(dialog.plan.raw["Wafer ID"].tolist(), [("D" if raw else "R") + n for n in "1213"])
            self.assertEqual(list(dialog.model.rows), list(range(4)))
            dialog.check_visible(True)
            ids = dialog.model.ids
            self.assertEqual(dialog.model.checked, {ids[0], ids[2]} if raw else set(ids))
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "selection.csv"
                dialog.export_selection_csv(path)
                self.assertEqual(pd.read_csv(path)["Selection"].tolist(), [1, 0, 1, 0] if raw else [1] * 4)
            dialog.hide_excluded.setChecked(raw)
            dialog.model.checked.remove(ids[0 if raw else 2])
            dialog.accept()
            return QDialog.DialogCode.Accepted

        with patch.object(DataSelectionDialog, "exec", new=edit):
            window.open_data_selection("raw")
            window.open_data_selection("ref")
        self.assertEqual(window.analysis.participating_positions(window._aligned_raw), set())
        self.filter_wafers(page.raw_wafers)
        self.assertEqual(window.analysis.participating_positions(window._aligned_raw), {1, 3})
        for sheet in (page.raw, page.ref):
            self.assertEqual(sheet.view.model().rowCount(), 3)
        with tempfile.TemporaryDirectory() as folder:
            window.load_workspace(window.save_reference(Path(folder) / "both.ref"))
            self.assertEqual(window.analysis.participating_positions(window._aligned_raw), {1, 3})
        window.change_analysis_rows({0, 2}, True)
        self.assertEqual(window.analysis.participating_positions(window._aligned_raw), set(range(4)))

    def test_old_deleted_wafer_reopens_as_a_reversible_filter(self):
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        window = ReferenceSummaryWindow()
        window.document.force_close = True
        self.addCleanup(window.close)
        page = window.alignment
        page.ref.set_frame(pd.DataFrame({"Wafer ID": ["A", "B"]}))
        page.raw.set_frame(pd.DataFrame({"Wafer ID": ["X", "Y"]}))
        page.link_aligned()
        original = page.links.copy()
        snapshot = window.workspace_snapshot()
        entry = snapshot.states["ui"]["outputs"][0]
        pair = entry["links"].pop(0)
        entry["ref"].pop("wafer_filter")
        entry["ref"]["deleted_wafers"] = [pair[0]]
        entry["suspended_links"] = [pair]
        window.restore_workspace(snapshot)
        self.assertEqual([key[0] for key in page.ref_wafers.visible_keys()], ["B"])
        self.filter_wafers(page.ref_wafers)
        self.assertEqual(page.ref_wafers.visible_keys(), list(original))
        self.assertEqual(page.links, original)

    def test_wafer_views_sort_and_filter_without_rewriting_sources(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        window = ReferenceSummaryWindow()
        window.document.force_close = True
        self.addCleanup(window.close)
        page = window.alignment
        for sheet, prefix in ((page.ref, "R"), (page.raw, "D")):
            sheet.set_frame(pd.DataFrame({"Wafer ID": [prefix + n for n in ("10", "10", "2", "3")],
                                          "Lot ID": ["L", "L", "L", "M"], "CD": ["1.00", "2.10", "3", "4"]}))
        page.link_aligned()
        original = dict(page.links)
        ref, raw = page.ref_wafers, page.raw_wafers
        ref.sort_by.setCurrentIndex(1)
        self.filter_wafers(ref, "L")
        self.assertEqual([key[0] for key in ref.visible_keys()], ["R2", "R10"])
        self.assertEqual(page.ref.view.model().rows, (3, 1, 2))
        ref.setCurrentRow(1)
        QTest.keyClick(ref, Qt.Key.Key_Delete)
        self.assertEqual(page.links, original)
        self.assertEqual([key[0] for key in ref.visible_keys()], ["R2", "R10"])
        self.assertEqual(page.ref.frame()["CD"].tolist(), ["1.00", "2.10", "3", "4"])
        self.filter_wafers(ref)
        ref.sort_by.setCurrentIndex(0)
        self.assertIs(page.ref.view.model(), page.ref.model)
        self.assertEqual(page.ref.source_rows, [2, 3, 4, 5])

    def test_import_previous_nine_column_csv_and_report_malformed_row(self):
        from metrology_app.reference_alignment import plan_wafer_import

        a, b = ("01", "", ""), ("02", "", "")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.csv"
            text = ("Ref Wafer ID,Ref Lot ID,Ref PAD / Slot,Raw Wafer ID,Raw Lot ID,Raw PAD / Slot,"
                    "Link,Ref Filter,Raw Filter\n01,,,02,,,0,-1,0\n02,,,01,,,1,0,0\n")
            path.write_text(text, encoding="utf-8-sig")
            plan = plan_wafer_import(path, [a, b], [a, b])
            self.assertEqual((plan.links, plan.ref_hidden, plan.raw_hidden), ({b: a}, {a}, set()))
            path.write_text(text + '"03,,', encoding="utf-8-sig")
            with self.assertRaisesRegex(ValueError, "Row 4"):
                plan_wafer_import(path, [a, b], [a, b])

    def test_partial_csv_keeps_missing_partners_and_skips_dependent_rows(self):
        from metrology_app.reference_alignment import export_wafer_links, plan_wafer_import

        a, b, c, d, x, y, z, w = [(name, "", "") for name in "ABCD1234"]
        current = {a: x, b: y, c: z}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "partial.csv"
            # Missing x protects A, then y protects B, including its filter.
            export_wafer_links(path, [a, b, c, d], [y, z, w], {a: y, b: z, d: w}, ref_hidden={b})
            plan = plan_wafer_import(path, [a, b, c, d], [x, y, z, w], current=current, raw_hidden={y})
            self.assertEqual(plan.links, {**current, d: w})
            self.assertEqual((plan.ref_hidden, plan.raw_hidden), (set(), {y}))
            self.assertEqual(plan.protected_rows, (2, 3, 4))
            export_wafer_links(path, [a], [y], {a: y})
            with self.assertRaisesRegex(ValueError, "partner"):
                plan_wafer_import(path, [a, b, c, d], [x, y, z, w], current=current)
            # A complete swap of two known pairs is allowed.
            export_wafer_links(path, [a, b], [x, y], {a: y, b: x})
            plan = plan_wafer_import(path, [a, b, c, d], [x, y, z, w], current=current)
            self.assertEqual(plan.links, {a: y, b: x, c: z})

    def test_mixed_id_headers_report_the_selected_column_and_do_not_merge_sources(self):
        frame = pd.DataFrame({"WaferID": ["A", "", ""], "Wafer_ID": ["", "B", ""]})
        columns = infer_alignment_columns(frame, "NOVA")
        with self.assertRaisesRegex(ValueError, "Wafer_ID.*WaferID"):
            wafer_groups(frame, columns)
        with self.assertRaisesRegex(ValueError, "WaferID.*Wafer_ID"):
            wafer_groups(frame, replace(columns, wafer="WaferID"))

    def test_invalid_export_keeps_previous_csv(self):
        from metrology_app.reference_alignment import export_wafer_links

        a, b, x, y = [(name, "", "") for name in "AB12"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "alignment.csv"
            path.write_bytes(b"previous")
            for links in ({a: x, b: x}, {a: y}, {y: x}):
                with self.subTest(links=links), self.assertRaises(ValueError):
                    export_wafer_links(path, [a, b], [x], links)
                self.assertEqual(path.read_bytes(), b"previous")

    def test_alignment_csv_restores_filters_and_unlinks_hidden_wafers(self):
        import csv
        from unittest.mock import patch
        from metrology_app import reference_alignment_ui as ui

        page = ui.ReferenceAlignmentPage(ui.CoordinateTrendPage())
        self.addCleanup(page.close)
        for sheet in (page.ref, page.raw):
            sheet.set_frame(pd.DataFrame({"Wafer ID": ["01", "02", "03"], "Lot ID": ["L"] * 3}))
        page.link_aligned()
        page.ref_wafers.setCurrentRow(0)
        page.unlink_selected()
        self.filter_wafers(page.ref_wafers, "02")
        self.filter_wafers(page.raw_wafers, "01")
        expected = page.links.copy()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "alignment.csv"
            with patch.object(ui, "choose_save_file", return_value=str(path)):
                page.export_csv()
            with path.open(encoding="utf-8-sig", newline="") as stream:
                header, *rows = csv.reader(stream)
            self.assertEqual(header, ["Ref Filter", "Ref Wafer ID", "Ref Lot ID", "Ref PAD / Slot",
                                      "Raw Filter", "Raw Wafer ID", "Raw Lot ID", "Raw PAD / Slot", "Link"])
            self.assertEqual([(r[1], r[5], r[8], r[0], r[4]) for r in rows], [
                ("01", "01", "0", "-1", "0"), ("02", "02", "0", "0", "-1"),
                ("03", "03", "0", "-1", "-1")])
            self.assertEqual(page.links, expected)
            for widget in (page.ref_wafers, page.raw_wafers):
                self.filter_wafers(widget)
            page.link_aligned()
            with patch.object(ui.QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                    patch.object(ui.QMessageBox, "question", return_value=ui.QMessageBox.StandardButton.No) as confirm:
                page.import_links()
                self.assertIn("remove 3", confirm.call_args.args[2])
                self.assertEqual(len(page.links), 3)
                self.assertEqual(len(page.ref_wafers.visible_keys()), 3)
                confirm.return_value = ui.QMessageBox.StandardButton.Yes
                page.import_links()
            self.assertEqual(page.links, {})
            self.assertEqual(page.ref_wafers.visible_keys(), [("02", "L", "")])
            self.assertEqual(page.raw_wafers.visible_keys(), [("01", "L", "")])
            for widget in (page.ref_wafers, page.raw_wafers):
                self.filter_wafers(widget)
            self.assertEqual(page.links, {})

    def test_csv_one_sided_wafers_and_invalid_flags(self):
        import csv
        from metrology_app.reference_alignment import export_wafer_links, plan_wafer_import
        a, b, c = (("001", "L", "A"), ("001", "L", "B"), ("002", "L", "A"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "alignment.csv"
            export_wafer_links(path, [a, b], [c], {}, ref_hidden={a}, raw_hidden={c})
            with path.open(encoding="utf-8-sig", newline="") as stream:
                header, *rows = csv.reader(stream)
            self.assertEqual([[r[8], r[0], r[4]] for r in rows], [["0", "-1", ""], ["0", "0", ""], ["0", "", "-1"]])
            plan = plan_wafer_import(path, [a, b], [c])
            self.assertEqual((plan.links, plan.ref_hidden, plan.raw_hidden), ({}, {a}, {c}))
            for flags in (["1", "0", ""], ["0", "0", "-1"], ["2", "0", ""], ["0", "1", ""], ["0", "", ""]):
                with self.subTest(flags=flags):
                    with path.open("w", encoding="utf-8-sig", newline="") as stream:
                        row = rows[0].copy()
                        row[8], row[0], row[4] = flags
                        csv.writer(stream).writerows([header, row])
                    with self.assertRaisesRegex(ValueError, "Row 2"):
                        plan_wafer_import(path, [a, b], [c])

    def test_filter_only_import_changes_only_known_rows_and_supports_an_empty_side(self):
        from unittest.mock import patch
        from metrology_app import reference_alignment_ui as ui

        page = ui.ReferenceAlignmentPage(ui.CoordinateTrendPage())
        self.addCleanup(page.close)
        page.ref.set_frame(pd.DataFrame({"Wafer ID": ["A", "B", "C"]}))
        a, b, c = page.ref_wafers.keys()
        self.filter_wafers(page.ref_wafers, "A")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "partial.csv"
            with patch.object(ui, "choose_save_file", return_value=str(path)):
                page.export_csv()
            self.assertEqual(len(path.read_text(encoding="utf-8-sig").splitlines()), 4)
            ui.export_wafer_links(path, [a, b], [], {}, ref_hidden={a})
            with patch.object(ui.QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                    patch.object(ui.QMessageBox, "question", return_value=ui.QMessageBox.StandardButton.No) as ask:
                page.import_links()
                ask.assert_called_once()
                self.assertEqual(page.ref_wafers.visible_keys(), [a])
                ask.return_value = ui.QMessageBox.StandardButton.Yes
                page.import_links()
                self.assertEqual(page.ref_wafers.visible_keys(), [b])
                self.assertFalse(page.links)

    def test_invalid_link_filter_rows_warn_without_changing_alignment(self):
        import csv
        from unittest.mock import patch
        from metrology_app import reference_alignment_ui as ui

        page = ui.ReferenceAlignmentPage(ui.CoordinateTrendPage())
        self.addCleanup(page.close)
        for sheet in (page.ref, page.raw):
            sheet.set_frame(pd.DataFrame({"Wafer ID": ["01", "02", "03", "04"]}))
        page.link_aligned()
        self.filter_wafers(page.ref_wafers, "01")
        original = page.links.copy()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "alignment.csv"
            with patch.object(ui, "choose_save_file", return_value=str(path)):
                page.export_csv()
            with path.open(encoding="utf-8-sig", newline="") as stream:
                header, *rows = csv.reader(stream)
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(header)
                writer.writerow(["-1", *rows[0][1:8], "0"])
                for row, flags in zip(rows[1:], [("-1", "0"), ("0", "-1"), ("-1", "-1")]):
                    writer.writerow([flags[0], *row[1:4], flags[1], *row[5:8], "1"])
            with patch.object(ui.QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                    patch.object(ui.QMessageBox, "warning") as warn, patch.object(ui.QMessageBox, "question") as ask:
                page.import_links()
                ask.assert_not_called()
                warn.assert_called_once()
                self.assertIn("3, 4, 5", warn.call_args.args[2])
                self.assertIn("Link must be 0", warn.call_args.args[2])
            self.assertEqual(page.links, original)
            self.assertEqual(page.ref_wafers.visible_keys(), [("01", "", "")])
            self.assertEqual(len(page.raw_wafers.visible_keys()), 4)

    def test_filter_sort_link_and_csv_round_trip_preserve_source_rows(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication, QFileDialog
        from metrology_app import reference_alignment_ui as ui

        app = QApplication.instance() or QApplication([])
        page = ui.ReferenceAlignmentPage(ui.CoordinateTrendPage())
        self.addCleanup(page.close)
        page.ref.set_frame(pd.DataFrame({"Wafer ID": ["R10", "R2", "R3"], "Lot ID": ["01", "01", "02"]}))
        page.raw.set_frame(pd.DataFrame({"Wafer ID": ["D2", "D10", "D3"], "PAD": ["P,1", "P,1", "P2"]}))
        ref, raw = page.ref_wafers, page.raw_wafers
        refs, raws = ref.keys(), raw.keys()
        page.set_link(refs[2], raws[2])
        self.filter_wafers(ref, "01")
        self.filter_wafers(raw, "p,1")
        ref.sort_by.setCurrentIndex(1)
        self.assertEqual(ref.visible_keys(), [refs[1], refs[0]])
        page.link_aligned()
        expected = {refs[1]: raws[0], refs[0]: raws[1], refs[2]: raws[2]}
        self.assertEqual(page.links, expected)
        self.assertEqual(ref.visible_keys(), [refs[1], refs[0]])
        self.assertEqual(page.ref.source_rows, [2, 3, 4])
        self.assertEqual(ref.keys(), refs)
        self.filter_wafers(ref, "r10")
        self.filter_wafers(raw, "p,1")
        self.assertEqual(ref.visible_keys(), [refs[0]])
        self.assertEqual(raw.visible_keys(), raws[:2])
        page.link_aligned()
        self.assertEqual(page.links, expected)
        self.assertIn("hidden partner", page.status.text())
        with tempfile.TemporaryDirectory() as directory:
            import csv
            path = Path(directory) / "links.csv"
            with patch.object(ui, "choose_save_file", return_value=str(path)):
                page.export_csv()
            with path.open(encoding="utf-8-sig", newline="") as stream:
                header, *rows = csv.reader(stream)
            self.assertEqual([(r[1], r[5], r[8], r[0], r[4]) for r in rows], [
                ("R2", "D2", "0", "-1", "0"), ("R3", "D3", "0", "-1", "-1"),
                ("R10", "D10", "1", "0", "0")])
            self.assertEqual(page.links, expected)
            self.filter_wafers(ref)
            self.filter_wafers(raw)
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                    patch.object(ui.QMessageBox, "question", return_value=ui.QMessageBox.StandardButton.Yes) as confirm:
                page.import_links()
                confirm.assert_called_once()
                expected = {refs[0]: raws[1]}
                self.assertEqual(page.links, expected)
                self.assertEqual(ref.visible_keys(), [refs[0]])
                self.assertEqual(raw.visible_keys(), raws[:2])
                self.assertEqual(page.ref.source_rows, [2, 3, 4])
            # A smaller file changes only the covered wafer filters.
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                csv.writer(stream).writerows([header, [*rows[2][:4], "-1", *rows[2][5:8], "0"]])
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                    patch.object(ui.QMessageBox, "question", return_value=ui.QMessageBox.StandardButton.Yes) as confirm:
                page.import_links()
                confirm.assert_called_once()
                self.assertEqual(raw.visible_keys(), [raws[0]])
                self.assertFalse(page.links)
                with path.open("a", encoding="utf-8", newline="") as stream:
                    csv.writer(stream).writerow(rows[2])
                with patch.object(ui.QMessageBox, "warning") as warning:
                    page.import_links()
                    self.assertIn("duplicate", warning.call_args.args[2])
                self.assertFalse(page.links)
                self.assertEqual(raw.visible_keys(), [raws[0]])

    def test_partial_alignment_import_skips_whole_unknown_pairs_and_preserves_unrelated_links(self):
        from unittest.mock import patch
        from metrology_app import reference_alignment_ui as ui

        page = ui.ReferenceAlignmentPage(ui.CoordinateTrendPage())
        self.addCleanup(page.close)
        page.ref.set_frame(pd.DataFrame({"Wafer ID": ["A", "B", "C"]}))
        page.raw.set_frame(pd.DataFrame({"Wafer ID": ["1", "2", "3"]}))
        a, b, c = page.ref_wafers.keys()
        one, two, three = page.raw_wafers.keys()
        page.set_link(b, two)
        page.set_link(c, three)
        other = ("unknown", "", "")
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(ui.QFileDialog, "getOpenFileName", return_value=(folder + "/pairs.csv", "")), \
                patch.object(ui.QMessageBox, "question", return_value=ui.QMessageBox.StandardButton.No) as ask:
            path = Path(folder) / "pairs.csv"
            ui.export_wafer_links(path, [a, b], [one, other], {a: one, b: other})
            page.import_links()
            ask.assert_called_once()
            self.assertIn("Ref", ask.call_args.args[2])
            self.assertIn("Raw", ask.call_args.args[2])
            self.assertEqual(page.links, {b: two, c: three})
            ask.return_value = ui.QMessageBox.StandardButton.Yes
            page.import_links()
            self.assertEqual(page.links, {a: one, b: two, c: three})
            self.assertIn("Skipped 1", page.status.text())
            ui.export_wafer_links(path, [a], [other], {a: other})
            with patch.object(ui.QMessageBox, "warning"):
                page.import_links()
            self.assertIn("No matching", page.status.text())
            self.assertEqual(page.links, {a: one, b: two, c: three})
            for extra in ([], [other]):
                with self.subTest(extra=extra):
                    page.clear_links()
                    incoming = dict(zip([a, b, c] + extra, [one, two, other] + ([three] if extra else [])))
                    ui.export_wafer_links(path, list(incoming), list(incoming.values()), incoming)
                    ask.reset_mock()
                    page.import_links()
                    ask.assert_called_once()
                    self.assertEqual(page.links, {a: one, b: two})

    def test_alignment_xlsx_and_legacy_csv_validate_unpaired_and_unknown_wafers(self):
        from metrology_app.reference_alignment import import_wafer_links, plan_wafer_import

        refs = [("001", "A", ""), ("001", "B", "")]
        raws = [("D", "", "01"), ("D", "", "02")]
        links = {refs[1]: raws[0]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairs.xlsx"
            from openpyxl import Workbook
            book = Workbook()
            book.active.title = "All wafers"
            book.active.append(["Ref Wafer ID", "Ref Lot ID", "Ref PAD / Slot",
                                "Raw Wafer ID", "Raw Lot ID", "Raw PAD / Slot"])
            book.active.append(refs[1] + raws[0])
            book.active.append(refs[0] + ("", "", ""))
            book.active.append(("", "", "") + raws[1])
            book.save(path)
            plan = plan_wafer_import(path, refs, raws, ref_hidden={refs[0]}, raw_hidden={raws[1]})
            self.assertEqual((plan.links, plan.ref_hidden, plan.raw_hidden), (links, {refs[0]}, {raws[1]}))
            path = Path(directory) / "legacy.csv"
            path.write_text("Ref Wafer ID,Ref Lot ID,Ref PAD / Slot,Raw Wafer ID,Raw Lot ID,Raw PAD / Slot\n"
                            "001,B,,D,,01\n001,A,,,,\n,,,D,,02\n", encoding="utf-8-sig")
            plan = plan_wafer_import(path, refs, raws, ref_hidden={refs[0]}, raw_hidden={raws[1]})
            self.assertEqual((plan.links, plan.ref_hidden, plan.raw_hidden), (links, {refs[0]}, {raws[1]}))
            with self.assertRaisesRegex(ValueError, "unknown"):
                import_wafer_links(path, refs, raws[:1])

    def test_wafer_alignment_tables_share_excel_selection_rows_and_ctrl_scroll(self):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_alignment_ui import CoordinateTrendPage, ReferenceAlignmentPage

        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        rows = 120
        frame = pd.DataFrame({
            "Wafer ID": [f"W{row // 3:03d}" for row in range(rows)],
            "Die Seq": [row % 3 + 1 for row in range(rows)],
            "X(mm)": [row / 10 for row in range(rows)],
            "Y(mm)": [row / 20 for row in range(rows)],
        })
        page.ref.set_frame(frame)
        page.raw.set_frame(frame)
        page.resize(1400, 900)
        page.show()
        app.processEvents()

        ref, raw = page.ref.view, page.raw.view
        ref.setCurrentIndex(ref.model().index(10, 0))
        QTest.keyClick(
            ref,
            Qt.Key.Key_Right,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        ranges = ref.selectionModel().selection()
        self.assertEqual(len(ranges), 1)
        self.assertEqual(
            (ranges[0].top(), ranges[0].left(), ranges[0].bottom(), ranges[0].right()),
            (10, 0, 10, 3),
        )

        raw.verticalHeader().sectionDoubleClicked.emit(70)
        app.processEvents()
        self.assertEqual(ref.currentIndex().row(), 70)
        self.assertEqual(raw.currentIndex().row(), 70)
        self.assertEqual([index.row() for index in ref.selectionModel().selectedRows()], [70])
        self.assertEqual([index.row() for index in raw.selectionModel().selectedRows()], [70])
        self.assertEqual(
            ref.verticalHeader().sectionViewportPosition(70),
            raw.verticalHeader().sectionViewportPosition(70),
        )
        self.assertTrue(ref.visualRect(ref.model().index(70, 0)).intersects(ref.viewport().rect()))
        self.assertTrue(raw.visualRect(raw.model().index(70, 0)).intersects(raw.viewport().rect()))

        assert ref.verticalScrollBar().maximum() > 0
        assert raw.verticalScrollBar().maximum() > 0
        point = ref.viewport().rect().center()
        event = QWheelEvent(
            QPointF(point),
            QPointF(ref.viewport().mapToGlobal(point)),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        app.sendEvent(ref.viewport(), event)
        app.processEvents()
        self.assertGreater(ref.verticalScrollBar().value(), 0)
        self.assertEqual(raw.verticalScrollBar().value(), ref.verticalScrollBar().value())

        ref.verticalScrollBar().setValue(0)
        raw.verticalScrollBar().setValue(0)
        point = raw.viewport().rect().center()
        event = QWheelEvent(
            QPointF(point),
            QPointF(raw.viewport().mapToGlobal(point)),
            QPoint(),
            QPoint(0, -240),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        app.sendEvent(raw.viewport(), event)
        app.processEvents()
        self.assertGreater(raw.verticalScrollBar().value(), 0)
        self.assertEqual(ref.verticalScrollBar().value(), raw.verticalScrollBar().value())
        page.close()
        page.deleteLater()
        app.processEvents()

    def test_ctrl_wheel_syncs_ref_and_raw_wafer_list_progress(self):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage

        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(page.close)
        page.resize(1100, 700)
        page.ref.set_frame(pd.DataFrame({'Wafer ID': [f'R{i}' for i in range(24)]}))
        page.raw.set_frame(pd.DataFrame({'Wafer ID': [f'D{i}' for i in range(40)]}))
        page.show()
        app.processEvents()
        ref, raw = page.ref_wafers, page.raw_wafers
        left, right = ref.verticalScrollBar(), raw.verticalScrollBar()
        self.assertGreater(left.maximum(), 0)
        self.assertEqual(left.maximum(), right.maximum())

        def wheel(view, delta, modifiers):
            viewport = view.viewport()
            point = viewport.rect().center()
            event = QWheelEvent(QPointF(point), QPointF(viewport.mapToGlobal(point)),
                                QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                                modifiers, Qt.ScrollPhase.NoScrollPhase, False)
            app.sendEvent(viewport, event)

        wheel(ref, -120, Qt.KeyboardModifier.NoModifier)
        self.assertGreater(left.value(), 0)
        self.assertEqual(right.value(), 0)
        control = Qt.KeyboardModifier.ControlModifier
        previous = left.value()
        wheel(ref, -120, control)
        self.assertGreater(left.value(), previous)
        self.assertEqual(right.value(), left.value())
        previous = left.value(), right.value()
        wheel(raw, 120, control)
        self.assertLess(left.value(), previous[0])
        self.assertLess(right.value(), previous[1])
        self.assertEqual(left.value(), right.value())

        self.filter_wafers(ref, "R1")
        app.processEvents()
        self.assertLess(left.maximum(), right.maximum())
        left.setValue(0)
        right.setValue(0)
        wheel(raw, -120, control)
        self.assertEqual(left.value(), min(right.value(), left.maximum()))
        left.setValue(left.maximum())
        right.setValue(left.maximum())
        wheel(ref, -120, control)
        self.assertGreater(right.value(), left.maximum())
        self.assertEqual(left.value(), left.maximum())

    def test_bias_converts_reference_into_raw_units(self):
        ref = pd.DataFrame({'Wafer ID':['R'],'X(mm)':['1.00'],'Y(mm)':['-2.00']})
        raw = pd.DataFrame({'Wafer ID':['D'],'X(µm)':['1200'],'Y(µm)':['-2300']})
        result = coordinate_bias(ref,raw,infer_alignment_columns(ref),infer_alignment_columns(raw),{('R','',''):('D','','')})[0][2]
        self.assertAlmostEqual(result['Bias X (µm)'].iloc[0],200)
        self.assertAlmostEqual(result['Bias Y (µm)'].iloc[0],-300)
        self.assertEqual(result.attrs['unit'],'µm')

    def test_combined_xy_field_supplies_both_bias_axes_with_the_labelled_unit(self):
        ref = pd.DataFrame({'WaferID': ['R'], 'XY(mm)': ['X0.15 Y-0.16']})
        raw = pd.DataFrame({'WaferID': ['D'], 'XY(mm)': ['X0.18 Y-0.10']})
        ref_columns, raw_columns = infer_alignment_columns(ref), infer_alignment_columns(raw)
        self.assertEqual((ref_columns.x, ref_columns.y, ref_columns.unit), ('XY(mm)', 'XY(mm)', 'mm'))
        result = coordinate_bias(ref, raw, ref_columns, raw_columns, {('R', '', ''): ('D', '', '')})[0][2]
        self.assertAlmostEqual(result['Bias X (mm)'].iloc[0], .03)
        self.assertAlmostEqual(result['Bias Y (mm)'].iloc[0], .06)
        self.assertEqual(ref.loc[0, 'XY(mm)'], 'X0.15 Y-0.16')

    def test_pasted_raw_table_keeps_na_identity_and_sorts_fields_without_faking_xy(self):
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QKeySequence
        from PyQt6.QtTest import QTest
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage
        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(lambda app=app: page.close())
        text = ('Cur SME File Path\tWafer ID\tLot ID\tTool SN\tPAD Name\tDie Seq\tFIELD X\tFIELD Y\tSeq\tX(mm)\tY(mm)\tLogical ID\tMSE\n'
                'C:/test/b.sme\tLP200001.10\tLP200001\tNA\tNA\t17\t4\t3\tNA\tNA\tNA\t\t16.455\n'
                'C:/test/a.sme\tLP200001.10\tLP200001\tNA\tNA\t10\t7\t2\tNA\tNA\tNA\t\t16.049\n')
        app.clipboard().setText(text)
        QTest.keySequence(page.raw.view,QKeySequence.StandardKey.Paste)
        raw = page.raw.frame()
        self.assertEqual(len(raw),2)
        self.assertEqual(raw['PAD Name'].tolist(),['NA','NA'])
        self.assertEqual(raw['X(mm)'].tolist(),['NA','NA'])
        self.assertEqual(coordinate_row_order(raw,page.raw.columns()),[0,1])
        self.assertFalse(any(b.text()=='Paste Raw Data' for b in page.findChildren(QPushButton)))
        ref = pd.DataFrame({'Wafer ID':['R','R'],'X(mm)':[1,2],'Y(mm)':[3,4]})
        with self.assertRaisesRegex(ValueError,'missing/non-finite'):
            coordinate_bias(ref,raw,infer_alignment_columns(ref),page.raw.columns(),{('R','',''):('LP200001.10','LP200001','NA')})

    def test_trends_default_three_columns_scroll_without_zoom_and_ctrl_zoom(self):
        from PyQt6.QtCore import Qt, QPoint, QPointF
        from PyQt6.QtGui import QWheelEvent
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from metrology_app.reference_alignment_ui import CoordinateTrendPage
        app = QApplication.instance() or QApplication([])
        page = CoordinateTrendPage()
        self.addCleanup(lambda app=app: page.close())
        page.resize(1000, 500)
        frame = pd.DataFrame({'Point':[1,2,3], 'Bias X (mm)':[.1,.2,.1], 'Bias Y (mm)':[-.1,0,.1]})
        page.show_results([(('Ref',str(i),''),('Raw',f'D{i}',''),frame) for i in range(6)])
        page.show(); app.processEvents()
        self.assertEqual(page.columns.currentText(),'3')
        first_title = page.panels[0].findChild(QLabel).text()
        self.assertIn('Raw · D0', first_title)
        self.assertNotIn('Ref', first_title)
        self.assertNotIn('↔', first_title)
        first, second = page.plots[:2]
        self.assertEqual(first.mapTo(page, first.rect().topLeft()).y(),second.mapTo(page,second.rect().topLeft()).y())
        self.assertGreater(second.mapTo(page,second.rect().topLeft()).x(),first.mapTo(page,first.rect().topLeft()).x())
        self.assertFalse(any('Compare' in b.text() for b in page.findChildren(QPushButton)))
        first.grab(); app.processEvents()
        view = first.getViewBox()
        initial = view.viewRange()
        scroll = page.scroll.verticalScrollBar()
        self.assertGreater(scroll.maximum(),0)
        center = first.rect().center()
        def wheel(modifiers, delta):
            event = QWheelEvent(QPointF(center),QPointF(first.mapToGlobal(center)),QPoint(),QPoint(0,delta),
                Qt.MouseButton.NoButton,modifiers,Qt.ScrollPhase.NoScrollPhase,False)
            app.sendEvent(first.viewport(),event); app.processEvents()
        wheel(Qt.KeyboardModifier.NoModifier,-120)
        self.assertEqual(view.viewRange(),initial)
        self.assertGreater(scroll.value(),0)
        scroll.setValue(0); app.processEvents()
        wheel(Qt.KeyboardModifier.ControlModifier,120)
        self.assertNotEqual(view.viewRange(),initial)
        self.assertEqual(scroll.value(),0)
        page.reset_views(); app.processEvents()
        import numpy as np
        np.testing.assert_allclose(view.viewRange(),initial,rtol=0,atol=1e-14)
        curves = first.listDataItems()
        width = first.width()
        page.columns.setCurrentText('1'); app.processEvents()
        self.assertIs(page.plots[0],first)
        self.assertEqual(first.listDataItems(),curves)
        self.assertEqual(first.width(), width)

    def test_xy_bias_shared_point_preview_updates_synchronously_by_source_row(self):
        from unittest.mock import Mock
        from PyQt6.QtWidgets import QApplication
        from metrology_app.plotting.selection import DataPointEdits
        from metrology_app.reference_alignment_ui import CoordinateTrendPage

        app = QApplication.instance() or QApplication([])
        page = CoordinateTrendPage()
        self.addCleanup(page.close)
        records = Mock(return_value=("first", "second"))
        edits = DataPointEdits(lambda rows, _checked: rows, records=records)
        page.data_point_edits = edits
        frame = pd.DataFrame({
            "Point": [1, 2],
            "Raw source row": [2, 3],
            "Bias X (mm)": [0.1, 0.2],
            "Bias Y (mm)": [-0.1, 0.1],
        })
        page.show_results([
            (("Ref", "R1", ""), ("Raw", "D1", ""), frame),
            (("Ref", "R2", ""), ("Raw", "D2", ""), frame.copy()),
        ])
        page.show()
        app.processEvents()
        edits.highlight({"first"}, None, rows={0})
        self.assertEqual([len(plot.point_selection.preview.data) for plot in page.plots], [2, 2])
        records.assert_not_called()

    def test_xy_bias_die_map_uses_wafer_cards_and_keeps_layer_state_across_pages(self):
        from PyQt6.QtCore import QEvent
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_alignment_ui import CoordinateTrendPage

        app = QApplication.instance() or QApplication([])
        pairs = [(f"W{index}", "L", "P") for index in range(1, 5)]
        common = {"Wafer ID": [wafer for wafer, _, _ in pairs for _ in range(3)],
                  "Lot ID": ["L"] * 12, "PAD Name": ["P"] * 12,
                  "Die Seq": [11, 12, 13] * 4,
                  "Field X": [0, 1, 0] * 4, "Field Y": [0, 0, 1] * 4}
        ref = pd.DataFrame({**common, "X(mm)": [0, 120, 0] * 4, "Y(mm)": [0, 0, 120] * 4})
        raw = pd.DataFrame({**common, "X(um)": [0, 120100, 0] * 4, "Y(um)": [0, 0, 120000] * 4})
        results = coordinate_bias(ref, raw, infer_alignment_columns(ref),
                                  infer_alignment_columns(raw), {wafer: wafer for wafer in pairs})
        page = CoordinateTrendPage()

        def close_page():
            page.clear()
            page.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(close_page)
        page.show_results(results, defer=True)
        page.open_die_map()
        window = page._die_map

        def wait_for_cards(count):
            for _ in range(50):
                if len(window.wafer_plots) == count:
                    break
                QTest.qWait(20)

        window.page_size_spin.setValue(3)
        wait_for_cards(3)
        self.assertEqual(tuple(window.wafer_plots), tuple(pairs[:3]))
        self.assertEqual([window.grid.getItemPosition(i)[:2] for i in range(3)],
                         [(0, 0), (0, 1), (0, 2)])
        wafer = window.wafer_plots[pairs[0]]
        self.assertEqual(wafer.title_label.text(), "W1 · L · P")
        self.assertEqual(wafer.wafer_diameter, 300)
        self.assertEqual({label.toPlainText() for label in wafer.labels}, {"11", "12", "13"})
        self.assertTrue(window.label_font_spin.isVisible())
        window.label_font_spin.setValue(8)
        self.assertEqual(next(iter(window.wafer_plots.values())).labels[0].textItem.font().pointSize(), 8)
        window.point_label_combo.setCurrentText("Field XY")
        self.assertEqual({label.toPlainText() for label in wafer.labels}, {"(0, 0)", "(1, 0)", "(0, 1)"})
        window.point_label_combo.setCurrentText("Absolute XY (mm)")
        self.assertEqual({label.toPlainText() for label in wafer.labels},
                         {"(0.0, 0.0)", "(120.0, 0.0)", "(120.1, 0.0)", "(0.0, 120.0)"})
        self.assertEqual(wafer.plot.getAxis("bottom").labelText, "X (mm)")
        coincident = next(point for point in wafer.scatter.points() if point.pos().isNull())
        self.assertIn("Field XY: (0, 0)", wafer.scatter.opts["tip"](0, 0, coincident.data()))
        self.assertEqual(set(coincident.data()["keys"]), {"Raw:0", "Ref:0"})
        raw_marker = next(point for point in wafer.raw_markers.points() if point.pos().isNull())
        self.assertEqual(coincident.size(), 16)
        self.assertGreater(coincident.size(), raw_marker.size())
        self.assertEqual(raw_marker.size(), wafer.scatter.opts["size"])
        self.assertEqual(coincident.brush().color().name(), "#e67722")
        self.assertEqual(raw_marker.brush().color().name(), "#2878bd")
        scene_items = wafer.plot.scene().items()
        self.assertLess(scene_items.index(wafer.raw_markers), scene_items.index(wafer.scatter))

        window.sources["Raw"].click()
        self.assertEqual({point.brush().color().name() for point in wafer.scatter.points()}, {"#e67722"})
        self.assertEqual(len(wafer.raw_markers.points()), 0)
        window.sources["Raw"].click()

        window.sources["Ref"].click()
        window.next.click()
        wait_for_cards(1)
        self.assertEqual(tuple(window.wafer_plots), (pairs[3],))
        self.assertEqual(window.page_label.text(), "Page 2 / 2")
        self.assertEqual([point.pos().x() for point in window.wafer_plots[pairs[3]].scatter.points()],
                         [0, 0, 120.1])
        window.sources["Raw"].click()
        self.assertEqual(len(window.wafer_plots[pairs[3]].scatter.points()), 0)
        self.assertEqual(window.point_count, 0)
        window._populate_wafer_menu()
        actions = {action.text(): action for action in window.wafers_button.menu().actions()}
        actions["Hide All"].trigger()
        self.assertEqual(window.wafer_count, 0)
        window.sources["Ref"].click()
        actions["Show All"].trigger()
        app.processEvents()
        self.assertEqual(window.wafer_count, 4)
        self.assertEqual(window.point_count, 12)

    def test_xy_bias_die_map_remove_and_uncheck_use_spectrum_gestures(self):
        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        app = QApplication.instance() or QApplication([])
        window = ReferenceSummaryWindow()
        window.document.force_close = True
        self.addCleanup(lambda app=app: window.close())
        alignment = window.alignment
        coordinates = {"X(mm)": [-90, 0, 40], "Y(mm)": [0, 0, 80]}
        alignment.ref.set_frame(pd.DataFrame({"Wafer ID": ["R"] * 3, **coordinates}))
        alignment.raw.set_frame(pd.DataFrame({"Wafer ID": ["D"] * 3, **coordinates}))
        alignment.link_aligned()
        alignment.draw()
        window.show()
        window.trend_page.open_die_map()
        die_map = window.trend_page._die_map
        QTest.qWait(100)
        wafer, plot = next(iter(die_map.wafer_plots.items()))
        target = plot.plot.mapFromScene(plot.plot.getViewBox().mapViewToScene(QPointF(-90, 0)))
        x_curve, y_curve = window.trend_page.plots[0].listDataItems()

        def double_click(modifiers=Qt.KeyboardModifier.NoModifier):
            QTest.qWait(20)
            QTest.mouseDClick(plot.plot.viewport(), Qt.MouseButton.LeftButton, modifiers, pos=target)
            QTest.mouseRelease(plot.plot.viewport(), Qt.MouseButton.LeftButton, modifiers, pos=target)
            app.processEvents()

        def run_menu_action(label):
            menu = die_map.build_selection_menu(wafer)
            action = next(action for action in menu.actions() if action.text() == label)
            self.assertTrue(action.isEnabled(), label)
            action.trigger()

        double_click()
        self.assertEqual(die_map.point_count, 2)
        self.assertEqual(x_curve.xData.tolist(), [1, 2, 3])
        self.assertEqual(y_curve.xData.tolist(), [1, 2, 3])
        double_click()
        self.assertEqual(die_map.point_count, 3)
        double_click()
        run_menu_action("Restore Removed Selection")
        self.assertEqual(die_map.point_count, 3)

        double_click(Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(die_map.point_count, 2)
        self.assertEqual(x_curve.xData.tolist(), [2, 3])
        self.assertEqual(y_curve.xData.tolist(), [2, 3])
        self.assertEqual(window.trend_page.data_point_edits.unchecked, {0})
        double_click(Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(die_map.point_count, 3)
        self.assertEqual(x_curve.xData.tolist(), [1, 2, 3])
        self.assertEqual(y_curve.xData.tolist(), [1, 2, 3])
        double_click(Qt.KeyboardModifier.ShiftModifier)
        run_menu_action("Restore Unchecked Selection")
        self.assertEqual(die_map.point_count, 3)
        self.assertEqual(x_curve.xData.tolist(), [1, 2, 3])

        run_menu_action("Remove Selection")
        run_menu_action("Apply Remove to Uncheck")
        self.assertEqual(x_curve.xData.tolist(), [2, 3])
        run_menu_action("Restore Applied Unchecks")
        self.assertEqual(die_map.point_count, 2)
        run_menu_action("Restore Removed Selection")
        self.assertEqual(die_map.point_count, 3)
        run_menu_action("Uncheck Selection")
        self.assertEqual(x_curve.xData.tolist(), [2, 3])

    def test_xy_bias_gestures_and_die_map_share_aligned_rows(self):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        app = QApplication.instance() or QApplication([])
        window = ReferenceSummaryWindow()
        self.addCleanup(lambda app=app: window.close())
        window.document.force_close = True
        alignment = window.alignment
        alignment.ref.set_frame(pd.DataFrame({
            "Wafer ID": ["R"] * 4, "X(mm)": [0, 1, 2, 3], "Y(mm)": [0] * 4,
        }))
        alignment.raw.set_frame(pd.DataFrame({
            "Wafer ID": ["D"] * 4, "X(mm)": [.2, 1.2, 2.2, 3.2], "Y(mm)": [-.2] * 4,
        }))
        alignment.link_aligned()
        alignment.draw()
        window.show()
        app.processEvents()
        self.assertIsNone(window._analysis)
        trend = window.trend_page
        plot = trend.plots[0]
        selection = plot.point_selection
        x_curve, y_curve = plot.listDataItems()
        view = plot.getViewBox()

        def at(x, y):
            return plot.mapFromScene(view.mapViewToScene(QPointF(x, y)))

        def drag(point, modifiers):
            start, end = point - QPoint(12, 12), point + QPoint(12, 12)
            QTest.mousePress(plot.viewport(), Qt.MouseButton.LeftButton, modifiers, start)
            QTest.mouseMove(plot.viewport(), end, 25)
            QTest.mouseRelease(plot.viewport(), Qt.MouseButton.LeftButton, modifiers, end)
            app.processEvents()

        ranges = view.viewRange()
        drag(at(1, .2), Qt.KeyboardModifier.NoModifier)
        drag(at(3, .2), Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(selection.data_keys(selection.selected), {0, 2})
        self.assertEqual(view.viewRange(), ranges)
        QTest.mouseClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=at(2, 0))
        self.assertFalse(selection.selected)
        self.assertFalse(selection.data.preview_rows)
        drag(at(1, .2), Qt.KeyboardModifier.NoModifier)
        content = trend.scroll.widget()
        blank = content.rect().bottomRight() - QPoint(4, 4)
        self.assertIsNone(content.childAt(blank))
        QTest.mouseClick(content, Qt.MouseButton.LeftButton, pos=blank)
        self.assertFalse(selection.selected)
        self.assertFalse(selection.data.preview_rows)

        trend.die_map_button.click()
        app.processEvents()
        die_map = trend._die_map
        wafer = next(iter(die_map.wafer_plots.values()))

        def plotted_x(source):
            return [point.pos().x() for point in wafer.scatter.points()
                    if any(key.startswith(f"{source}:") for key in point.data()["keys"])]

        self.assertEqual(plotted_x("Ref"), [0, 1, 2, 3])
        self.assertEqual(plotted_x("Raw"), [.2, 1.2, 2.2, 3.2])
        die_map.sources["Ref"].click()
        self.assertEqual(plotted_x("Ref"), [])
        self.assertEqual(plotted_x("Raw"), [.2, 1.2, 2.2, 3.2])
        die_map.sources["Ref"].click()
        die_map.sources["Raw"].click()
        self.assertEqual(plotted_x("Ref"), [0, 1, 2, 3])
        self.assertEqual(plotted_x("Raw"), [])
        die_map.sources["Raw"].click()
        die_map.close()

        QTest.mouseDClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=at(2, .2))
        self.assertEqual(x_curve.xData.tolist(), [1, 3, 4])
        self.assertEqual(y_curve.xData.tolist(), [1, 2, 3, 4])
        self.assertTrue(selection.removed())
        QTest.mouseDClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=at(2, .2))
        self.assertEqual(x_curve.xData.tolist(), [1, 2, 3, 4])
        QTest.mouseDClick(plot.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, at(2, .2))
        for curve in (x_curve, y_curve):
            self.assertEqual(curve.xData.tolist(), [1, 3, 4])
            self.assertFalse(pd.isna(curve.yData).any())
        self.assertEqual(plotted_x("Ref"), [0, 2, 3])
        self.assertEqual(plotted_x("Raw"), [.2, 2.2, 3.2])
        self.assertEqual(selection.data.unchecked, {1})
        QTest.mouseDClick(plot.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, at(2, .2))
        self.assertEqual(x_curve.xData.tolist(), [1, 2, 3, 4])
        self.assertFalse(selection.data.unchecked)
        window.tabs.setCurrentIndex(1)
        with tempfile.TemporaryDirectory() as folder:
            saved = window.save_reference(Path(folder) / "bias.ref")
            reopened = ReferenceSummaryWindow()
            self.addCleanup(reopened.close)
            reopened.load_workspace(saved)
            self.assertIsNone(reopened._analysis)
            self.assertEqual(reopened.trend_page.plots, [])
            reopened.show()
            reopened.tabs.setCurrentIndex(2)
            app.processEvents()
            self.assertEqual(len(reopened.trend_page.plots), 1)

    def test_sparse_trend_layout_keeps_panels_left_aligned_and_fixed_size(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_alignment_ui import CoordinateTrendPage
        app = QApplication.instance() or QApplication([])
        page = CoordinateTrendPage()
        self.addCleanup(page.close)
        page.resize(1300, 850)
        page.show()
        frame = pd.DataFrame({'Point':[1], 'Bias X (mm)':[.1], 'Bias Y (mm)':[.2]})
        results = [(('Ref', str(i), ''), ('Raw', str(i), ''), frame) for i in range(4)]
        page.show_results(results)
        app.processEvents()
        for columns in ('3', '2', '1'):
            page.columns.setCurrentText(columns)
            app.processEvents()
            first, last = page.panels[0], page.panels[-1]
            self.assertEqual(last.size(), first.size())
            self.assertEqual(last.x(), 0 if columns != '2' else first.width() + 6)
        page.show_results(results[:1])
        app.processEvents()
        self.assertLess(page.panels[0].width(), page.scroll.viewport().width() // 2)
        self.assertLess(page.panels[0].height(), page.scroll.viewport().height())

    def test_tab1_transfer_clipboard_drag_sort_and_linked_only_trends(self):
        from PyQt6.QtCore import QModelIndex
        from PyQt6.QtWidgets import QApplication, QAbstractItemView
        from metrology_app.reference_summary_window import ReferenceSummaryWindow, ReferenceSummaryRequest, run_reference_summary
        app = QApplication.instance() or QApplication([])
        window = ReferenceSummaryWindow()
        self.addCleanup(window.close)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'ref.csv'
            source.write_text('WaferID,LotID,SiteName,Col/X,Row/Y,MpointX,MpointY\n'
                'R1,L,P,1,0,2000,4000\nR1,L,P,0,0,1000,3000\n'
                'R2,L,P,0,0,5000,1000\nR2,L,P,1,0,6000,2000\n')
            window._completed(run_reference_summary(ReferenceSummaryRequest('NOVA',(source,),root)))
            page = window.alignment
            self.assertEqual(window.tabs.count(), 9)
            self.assertEqual(len(page.ref.frame()),4)
            self.assertEqual(page.ref.columns().unit,'')
            page.ref.pickers['unit'].setCurrentIndex(page.ref.pickers['unit'].findData('µm'))
            raw = pd.DataFrame({'Wafer ID':['D1','D1','D2','D2','D3','D3'], 'Lot ID':['L']*6,
                'PAD Name':['P']*6,'FIELD X':[0,1,0,1,0,1],'FIELD Y':[0]*6,
                'X (mm)':[5.1,6.2,1.2,2.3,100,200], 'Y (mm)':[1,2,2.9,4.4,10,20]})
            app.clipboard().setText(raw.to_csv(sep='\t',index=False))
            page.paste_raw()
            self.assertEqual(page.raw_wafers.dragDropMode(),QAbstractItemView.DragDropMode.NoDragDrop)
            self.assertEqual(page.links,{})
            raw_before = page.raw.frame().copy()
            self.assertTrue(page.ref_wafers.model().moveRows(QModelIndex(),0,1,QModelIndex(),2))
            self.assertEqual(page.ref.frame()['WaferID'].tolist(),['R2','R2','R1','R1'])
            self.assertEqual(page.links,{('R1','L','P'):('D2','L','P')})
            pd.testing.assert_frame_equal(page.raw.frame(),raw_before)
            page.set_link(('R2','L','P'),('D1','L','P'))
            with self.assertRaisesRegex(ValueError,'one-to-one'):
                page.set_link(('R2','L','P'),('D2','L','P'))
            page.apply_sort()
            self.assertEqual(page.ref.frame()['MpointX'].tolist(),['5000','6000','1000','2000'])
            page.draw()
            self.assertEqual(window.tabs.currentIndex(),2)
            self.assertEqual(len(page.results),2)
            self.assertEqual(len(window.trend_page.plots),2)
            result = next(frame for ref,raw,frame in page.results if ref[0]=='R1')
            self.assertAlmostEqual(result['Bias X (mm)'].iloc[0],.2)
            self.assertAlmostEqual(result['Bias Y (mm)'].iloc[0],-.1)
            self.assertEqual(result['Ref source row'].tolist(),[3,2])
            self.assertEqual(result['Raw source row'].tolist(),[4,5])
            page.raw.set_frame(raw.iloc[[0,2,3,4,5]])
            page.draw()
            self.assertEqual(len(page.results), 2)
            self.assertEqual(len(window.trend_page.plots), 2)
            self.assertIn('Comparing 1 uniquely matched Field X/Y points', page.status.toolTip())
            d1 = next(frame for _, raw_key, frame in page.results if raw_key[0] == 'D1')
            self.assertEqual(d1['Ref source row'].tolist(), [4])

    def test_analysis_data_waits_for_plot_and_copies_reference_in_raw_input_order(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.matching_window import clipboard_frame
        from metrology_app.reference_summary_window import ReferenceSummaryWindow
        from tests.test_wafer_static import finish_graphics

        app = QApplication.instance() or QApplication([])
        window = ReferenceSummaryWindow()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        alignment = window.alignment
        alignment.ref.set_frame(pd.DataFrame({
            'WaferID': ['R1', 'R1', 'R1', 'R2'],
            'FIELD X': [2, 0, 1, 0], 'FIELD Y': [0] * 4,
            'X(mm)': [20, 0, 10, 99], 'Y(mm)': [0] * 4,
            'Die Seq': [80, 81, 82, 83],
            'CD': ['002.00', '000.00', '001.00', '999.00'],
            'Depth': ['12', '10', '11', '99'],
        }))
        alignment.raw.set_frame(pd.DataFrame({
            'Wafer ID': ['D1', 'D2', 'D1', 'D1'],
            'Lot ID': ['L'] * 4, 'Tool SN': ['T'] * 4, 'PAD Name': ['P'] * 4,
            'Seq': ['02', '01', '03', '01'], 'Site Order': [30, 98, 10, 20],
            'FIELD X': [1, 0, 2, 0], 'FIELD Y': [0] * 4,
            'X(mm)': ['X12', 'X99', 'X23', 'X1'], 'Y(mm)': ['Y1', 'Y99', 'Y2', 'Y3'],
            'CD': ['7.10', '999', '8.20', '6.00'], 'Width': ['21', '99', '22', '20'],
        }))
        alignment.set_link(('R1', '', ''), ('D1', 'L', 'P'))
        alignment.apply_sort()
        self.assertTrue(window.raw_data_selection_action.isEnabled())
        self.assertTrue(window.ref_data_selection_action.isEnabled())
        self.assertTrue(window.analysis.model.document_frame().empty)
        self.assertTrue(window.analysis.reference_model.document_frame().empty)
        alignment.draw()

        for order, expected in (('raw', [2, 3, 1]), ('ref', [3, 1, 2]), ('sorted', [1, 2, 3])):
            window.trend_page.order_buttons[order].click()
            curve = window.trend_page.plots[0].listDataItems()[0]
            self.assertEqual(list(curve.yData), expected)

        analysis = window.analysis
        self.assertEqual([window.tabs.tabText(index) for index in range(3, 9)],
                         ['4. Ref Data', '5. Raw Data', '6. Correlation', '7. Trend', '8. Ref WaferMap', '9. Ref Radius Plot'])
        data = analysis.reference_model.document_frame()
        raw_data = analysis.raw_model.document_frame()
        self.assertEqual(data.columns.tolist()[:9], ['Wafer ID', 'Lot ID', 'Tool SN', 'PAD Name',
                         'Die Seq', 'FIELD X', 'FIELD Y', 'X(mm)', 'Y(mm)'])
        self.assertEqual(data['Wafer ID'].tolist(), ['D1'] * 3)
        self.assertEqual(data['CD'].tolist(), ['001.00', '002.00', '000.00'])
        self.assertEqual(data['Ref Die Seq'].tolist(), ['82', '80', '81'])
        self.assertEqual(data['Ref X(mm)'].tolist(), ['10', '20', '0'])
        self.assertEqual(raw_data.columns.tolist(), alignment.raw.frame().columns.tolist())
        self.assertEqual(raw_data['Wafer ID'].tolist(), ['D1'] * 3)
        self.assertEqual(raw_data['Seq'].tolist(), ['02', '03', '01'])
        self.assertEqual(raw_data['CD'].tolist(), ['7.10', '8.20', '6.00'])
        for page in (analysis.correlation_page, analysis.sequence_page):
            self.assertEqual(page.frame['CD'].tolist(), data['CD'].tolist() + raw_data['CD'].tolist())
            self.assertIn('CD', page.selection['metrics'])
            self.assertEqual({key[0] for key, metric in page.selection['available_cells'] if metric == 'CD'},
                             {'Reference', 'Raw Data'})
        for page in (analysis.plot_page, analysis.radius_page):
            self.assertEqual(page.frame['CD'].tolist(), data['CD'].tolist())
            self.assertEqual(page.frame['Wafer ID'].tolist(), ['D1'] * 3)
            self.assertEqual(page.frame['Die Seq'].tolist(), ['02', '03', '01'])
            self.assertEqual(page.frame['X(mm)'].tolist(), ['X12', 'X23', 'X1'])
            self.assertNotIn('Width', page.selection['metrics'])
            self.assertEqual({key[0] for key, _ in page.selection['available_cells']}, {'Reference'})
        self.assertEqual(analysis.plot_page.x_column.currentData(), 'X(mm)')
        self.assertEqual(analysis.radius_page.y_column.currentData(), 'Y(mm)')
        for page in (analysis.plot_page, analysis.radius_page):
            self.assertFalse(page.x_column.isEnabled())
            self.assertFalse(page.y_column.isEnabled())
        self.assertFalse(analysis.reference_die_picker.isEnabled())
        analysis.die_picker.setCurrentText("Site Order")
        self.assertEqual(analysis.reference_die_picker.currentText(), "Raw · Site Order")
        for page in (analysis.correlation_page, analysis.sequence_page, analysis.plot_page, analysis.radius_page):
            window.tabs.setCurrentWidget(page)
            page.selector.selectAll()
            if page is analysis.plot_page:
                page.draw_maps()
                finish_graphics(page)
                self.assertIsNotNone(page.result, page.empty.text() or page.status.text())
                self.assertEqual(page.result['scenes'][0]['layer']['x'].tolist(), [12, 23, 1])
                self.assertEqual({scene['wafer'][0] for scene in page.result['scenes'] if not scene.get('skip')},
                                 {'Reference'})
            else:
                page.draw_plot()
                self.assertTrue(page.ready, page.status.text())
                if page is analysis.sequence_page:
                    self.assertEqual({group['source']['name'] for group in page.groups}, {'Reference', 'Raw Data'})
                    for group in page.groups:
                        self.assertEqual(group["coordinate_label"], "Site Order")
                        self.assertEqual(group["frame"]["__die"].tolist(), [10, 20, 30])
                elif page is analysis.radius_page:
                    self.assertEqual({plot['wafer'][0] for plot in page.plot_sources if not plot.get('skip')},
                                     {'Reference'})
        for requested in (['CD'], ['CD', 'Depth']):
            window.analysis.copy_reference(requested)
            copied = clipboard_frame(app.clipboard().text())
            self.assertEqual(list(copied.columns), requested)
            self.assertEqual(copied['CD'].tolist(), ['001.00', '', '002.00', '000.00'])
        columns = ["Wafer ID", "Die Seq", "Ref Die Seq", "FIELD X", "CD"]
        analysis.copy_reference(columns)
        copied = clipboard_frame(app.clipboard().text())
        self.assertEqual(copied.columns.tolist(), columns)
        self.assertEqual(copied["Die Seq"].tolist(), ["02", "", "03", "01"])
        self.assertEqual(copied["Ref Die Seq"].tolist(), ["82", "", "80", "81"])

        alignment.clear_links()
        self.assertTrue(window.raw_data_selection_action.isEnabled())
        self.assertTrue(window.ref_data_selection_action.isEnabled())
        self.assertTrue(window.analysis.model.document_frame().empty)
        self.assertTrue(window.analysis.reference_model.document_frame().empty)

    def test_copy_reference_dialog_can_clear_and_restore_all_column_checks(self):
        from unittest.mock import patch

        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QDialog, QListWidget, QPushButton
        from metrology_app.matching_window import clipboard_frame
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        app = QApplication.instance() or QApplication([])
        window = ReferenceSummaryWindow()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        window.analysis.reference_values = pd.DataFrame({'CD': ['001.00'], 'Depth': ['002.00']})

        def choose_columns(dialog):
            columns = dialog.findChild(QListWidget)
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            copy = buttons['Copy']
            self.assertTrue(copy.isEnabled())

            buttons['None'].click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
            self.assertFalse(copy.isEnabled())
            self.assertTrue(all(columns.item(row).checkState() == Qt.CheckState.Unchecked
                                for row in range(columns.count())))

            columns.item(1).setCheckState(Qt.CheckState.Checked)
            self.assertTrue(copy.isEnabled())
            buttons['All'].click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
            self.assertTrue(all(columns.item(row).checkState() == Qt.CheckState.Checked
                                for row in range(columns.count())))
            copy.click()
            return dialog.result()

        with patch.object(QDialog, 'exec', choose_columns):
            window.analysis.choose_reference_columns()

        copied = clipboard_frame(app.clipboard().text())
        self.assertEqual(list(copied.columns), ['CD', 'Depth'])
        self.assertEqual(copied.iloc[0].tolist(), ['001.00', '002.00'])

    def test_reference_trend_y_axes_menu_updates_plot_and_survives_reopen(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        app = QApplication.instance() or QApplication([])
        self.addCleanup(app.processEvents)
        window, reopened = ReferenceSummaryWindow(), ReferenceSummaryWindow()
        for item in (window, reopened):
            item.document.force_close = True
            self.addCleanup(item.deleteLater)
            self.addCleanup(item.close)
        window.show()
        plot = window.analysis.sequence_page
        alignment = window.alignment
        xy = {'X(mm)': [0, 1, 2], 'Y(mm)': [0, 0, 0]}
        measures = {'CD [nm]': [90, 100, 110], 'Depth [nm]': [19, 20, 21]}
        alignment.ref.set_frame(pd.DataFrame({'WaferID': ['R'] * 3, **xy, **measures}))
        alignment.raw.set_frame(pd.DataFrame({'WaferID': ['D'] * 3, 'Die Seq': [1, 2, 3], **xy, **measures}))
        alignment.set_link(('R', '', ''), ('D', '', ''))
        alignment.draw()
        window.tabs.setCurrentWidget(plot)
        app.processEvents()
        plot.selector.selectAll()
        plot.draw_plot()
        self.assertTrue(plot.ready, plot.status.text())
        self.assertTrue(plot.set_overlay('CD [nm]', 'Depth [nm]', 'Reference'), plot.status.text())

        self.assertIn(window.analysis_menu.menuAction(), window.menuBar().actions())
        menu = window.analysis_menu.actions()[0].menu()
        self.assertEqual(menu.title(), 'Trend Y Axes')
        actions = {action.text(): action for action in menu.actions() if action.isCheckable()}
        self.assertTrue(actions['Auto (median ratio)'].isChecked())
        self.assertEqual(plot.axis_ratio_limit(), 1.0)
        self.assertTrue(any(widget.secondary_views for widget in plot.plot_widgets))
        plot.axis_ratio.setValue(10)
        self.assertFalse(any(widget.secondary_views for widget in plot.plot_widgets))
        plot.axis_ratio.setValue(2.75)
        self.assertTrue(any(widget.secondary_views for widget in plot.plot_widgets))

        actions['Always one Y axis'].trigger()
        self.assertFalse(any(widget.secondary_views for widget in plot.plot_widgets))
        actions['Always two Y axes'].trigger()
        self.assertTrue(any(widget.secondary_views for widget in plot.plot_widgets))
        actions['Always one Y axis'].trigger()
        self.assertFalse(plot.axis_ratio.isEnabled())

        with tempfile.TemporaryDirectory() as folder:
            path = window.save_reference(Path(folder) / 'trend.ref')
            reopened.load_workspace(path)
            restored = reopened.analysis.sequence_page
            self.assertEqual((restored.axis_mode_value(), restored.axis_ratio_limit()), ('single', 2.75))
            menu = reopened.analysis_menu.actions()[0].menu()
            self.assertTrue(next(action for action in menu.actions() if action.text() == 'Always one Y axis').isChecked())

    def test_replacement_reference_rows_use_their_own_test_flags(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        app = QApplication.instance() or QApplication([])
        window = ReferenceSummaryWindow()
        window.document.force_close = True
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        page = window.alignment
        xy = {"X(mm)": [0, 1, 2, 3], "Y(mm)": [0, 0, 0, 0]}
        page.ref.set_frame(pd.DataFrame({"WaferID": ["Ref"] * 4, "CD": [1, 2, 3, 4], **xy}))
        options = window.analysis.display_options

        def plot(flags):
            page.raw.set_frame(pd.DataFrame({
                "WaferID": ["Raw"] * 4, "Die Seq": [1, 2, 3, 4],
                "CD": [2, 3, 4, 5], "TestFlag": flags, **xy,
            }))
            page.link_aligned()
            page.draw()
            app.processEvents()

        plot([0, 0, 1, 1])
        options.controls.enabled.setChecked(True)
        self.assertTrue(options.apply_groups())
        self.assertEqual(window.analysis._match_groups["flags"], ["0", "0", "1", "1"])
        plot([1, 1, 0, 0])
        self.assertEqual(window.analysis._match_groups["flags"], ["1", "1", "0", "0"])
        options.controls.set_test_flags([0], "7")
        self.assertTrue(options.apply_groups())
        plot([1, 0, 0, 0])
        self.assertEqual(window.analysis._match_groups["flags"], ["7", "0", "0", "0"])

    def test_invalid_saved_group_options_leave_current_reference_document_intact(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_summary_window import ReferenceSummaryWindow
        from metrology_app.workspace_store import save_workspace

        app = QApplication.instance() or QApplication([])
        current, candidate = ReferenceSummaryWindow(), ReferenceSummaryWindow()
        for window in (current, candidate):
            window.document.force_close = True
            self.addCleanup(window.deleteLater)
            self.addCleanup(window.close)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            current.alignment.ref.set_frame(pd.DataFrame({"WaferID": ["Current"], "CD": [1]}))
            original = current.save_reference(root / "current.ref")
            candidate.alignment.ref.set_frame(pd.DataFrame({"WaferID": ["Other"], "CD": [2]}))
            saved = candidate.workspace_snapshot()
            saved.states["ui"]["analysis_options"]["flags"] = "invalid saved format"
            path = save_workspace(root / "invalid.ref", saved)
            with self.assertRaises(ValueError):
                current.load_workspace(path)
            self.assertEqual(current.document.path, original)
            self.assertEqual(current.alignment.ref.frame()["WaferID"].tolist(), ["Current"])
        app.processEvents()

    def test_reference_group_settings_survive_workspace_reopen(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        app = QApplication.instance() or QApplication([])
        window, reopened = ReferenceSummaryWindow(), ReferenceSummaryWindow()
        for item in (window, reopened):
            item.document.force_close = True
        xy = {'X(mm)': [0, 1, 2, 3], 'Y(mm)': [0, 0, 0, 0]}
        values = {'CD [nm]': [90, 100, 110, 120]}
        page = window.alignment
        page.ref.set_frame(pd.DataFrame({
            'WaferID': ['R'] * 4, 'PAD Name': ['P'] * 4, **xy, **values,
        }))
        page.raw.set_frame(pd.DataFrame({
            'WaferID': ['D'] * 4, 'PAD Name': ['P'] * 4, 'Die Seq': [1, 2, 3, 4],
            'TestFlag': [0, 0, 1, 1], **xy, **values,
        }))
        page.link_aligned()
        page.draw()
        controls = window.analysis.display_options.controls
        controls.enabled.setChecked(True)
        self.assertTrue(window.analysis.display_options.apply_groups())
        plan = window.analysis._group_plan
        self.assertEqual(plan.group_keys, ('All:0', 'All:1'))
        shown = plan.group_keys[0]
        controls.set_display_groups([], [shown])
        window.analysis.display_options._context_cache = None
        window.analysis.display_options.refresh()

        with tempfile.TemporaryDirectory() as folder:
            window.analysis.die_picker.setCurrentText("X(mm)")
            path = window.save_reference(Path(folder) / 'groups.ref')
            reopened.load_workspace(path)
        self.assertEqual(reopened.analysis.die_picker.currentData(), "X(mm)")
        restored = reopened.analysis._group_plan
        self.assertIsNotNone(restored)
        self.assertTrue(restored.enabled)
        self.assertEqual(restored.state['show_wafer_groups'], [shown])
        app.processEvents()
        window.close()
        reopened.close()
        app.processEvents()

    def test_data_menu_applies_match_workbook_selection_to_analysis_and_xy_bias(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication, QDialog
        from metrology_app.data_selection import DataSelectionDialog
        from metrology_app.matching_window import clipboard_frame
        from metrology_app.reference_summary_window import ReferenceSummaryWindow

        app = QApplication.instance() or QApplication([])
        window, reopened = ReferenceSummaryWindow(), ReferenceSummaryWindow()
        for item in (window, reopened):
            item.document.force_close = True
            self.addCleanup(item.deleteLater)
            self.addCleanup(item.close)
        xy = {'X(mm)': [0, 1, 2], 'Y(mm)': [0, 0, 0]}
        page = window.alignment
        page.ref.set_frame(pd.DataFrame({'WaferID': ['R'] * 3, 'CD': [1, 2, 3], **xy}))
        page.raw.set_frame(pd.DataFrame({'WaferID': ['D'] * 3, 'Die Seq': [1, 2, 3], 'CD': [4, 5, 6], **xy}))
        page.link_aligned()
        page.draw()
        self.assertIn(window.data_menu.menuAction(), window.menuBar().actions())

        def exclude_middle(dialog):
            self.assertEqual(len(dialog.plan.raw), 3)
            self.assertIn('CD', dialog.plan.raw)
            dialog.model.checked.remove(dialog.model.ids[1])
            dialog.hide_excluded.setChecked(True)
            dialog.accept()
            return QDialog.DialogCode.Accepted

        with patch.object(DataSelectionDialog, 'exec', new=exclude_middle):
            window.raw_data_selection_action.trigger()
        analysis = window.analysis
        self.assertEqual(analysis.participating_positions(analysis.raw_model.document_frame()), {0, 2})
        self.assertEqual(analysis.sheet.model().rowCount(), 3)  # header and two participating rows
        self.assertEqual(analysis.reference_sheet.model().rowCount(), 3)
        rows = {row for positions in analysis.selection['groups'].values() for row in positions}
        self.assertEqual(rows, {0, 2, 3, 5})
        for plot in (analysis.plot_page, analysis.radius_page):
            self.assertEqual({row for positions in plot.selection['groups'].values() for row in positions}, {0, 2})
        curve = window.trend_page.plots[0].listDataItems()[0]
        self.assertEqual(curve.xData.tolist(), [1, 3])
        self.assertFalse(pd.isna(curve.yData).any())
        for sheet, values in ((page.ref, ['1', '3']), (page.raw, ['4', '6'])):
            model = sheet.view.model()
            column = sheet.frame().columns.get_loc('CD')
            self.assertEqual(model.rowCount(), 3)
            self.assertEqual([model.index(row, column).data() for row in (1, 2)], values)
            self.assertEqual(sheet.source_rows, [2, 3, 4])
        for columns in (['CD'], ['Wafer ID', 'CD']):
            analysis.copy_reference(columns)
            self.assertEqual(clipboard_frame(app.clipboard().text())['CD'].tolist(), ['1', '3'])

        with tempfile.TemporaryDirectory() as folder:
            reopened.load_workspace(window.save_reference(Path(folder) / 'selection.ref'))
            restored = reopened.analysis
            self.assertEqual(restored.participating_positions(restored.raw_model.document_frame()), {0, 2})
            self.assertEqual(reopened.alignment.ref.view.model().rowCount(), 3)
            self.assertEqual(reopened.alignment.raw.view.model().rowCount(), 3)

        def show_excluded(dialog):
            dialog.hide_excluded.setChecked(False)
            dialog.accept()
            return QDialog.DialogCode.Accepted

        with patch.object(DataSelectionDialog, 'exec', new=show_excluded):
            window.raw_data_selection_action.trigger()
        for sheet in (page.ref, page.raw):
            self.assertIs(sheet.view.model(), sheet.model)
        analysis.copy_reference(['Wafer ID', 'CD'])
        self.assertEqual(clipboard_frame(app.clipboard().text())['CD'].tolist(), ['1', '', '3'])
        window.change_analysis_rows({1}, True)
        analysis.copy_reference(['Wafer ID', 'CD'])
        self.assertEqual(clipboard_frame(app.clipboard().text())['CD'].tolist(), ['1', '2', '3'])

    def test_loaded_outputs_preserve_raw_edits_and_trends_when_either_tab_switches(self):
        from PyQt6.QtWidgets import QApplication, QLabel
        from metrology_app.reference_summary_window import ReferenceSummaryWindow
        app = QApplication.instance() or QApplication([])
        window = ReferenceSummaryWindow()
        self.addCleanup(lambda app=app: window.close())
        page, trend = window.alignment, window.trend_page
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = []
            for name, wafer in [('A', 'R1'), ('B', 'R2')]:
                target = root / name
                target.mkdir()
                path = target / 'NOVA_merged.csv'
                path.write_text(f'WaferID,X(mm),Y(mm)\n{wafer},1.000,2.500\n')
                paths.append(path.resolve())
            page.add_output_files(paths)
            self.assertEqual(trend.output_picker.count(), 2)
            self.assertEqual([page.output_picker.itemText(i) for i in range(2)], list(map(str, paths)))
            common = {'X(mm)': ['1.100'], 'Y(mm)': ['2.550']}
            page.raw.set_frame(pd.DataFrame({'Wafer ID': ['D1'], **common}))
            page.raw.model.edit({(1, 1): '1.3000'})
            page.link_aligned()
            page.draw()
            self.assertIn('D1', trend.panels[0].findChild(QLabel).text())
            self.assertEqual(window.analysis.model.document_frame()['Wafer ID'].tolist(), ['D1'])
            first_raw = page.raw
            page.output_picker.setCurrentIndex(1)
            self.assertEqual(trend.output_picker.currentData(), str(paths[1]))
            self.assertEqual(page.ref.frame().WaferID.tolist(), ['R2'])
            self.assertTrue(page.raw.frame().empty)
            self.assertEqual(trend.plots, [])
            self.assertTrue(window.analysis.model.document_frame().empty)
            page.raw.set_frame(pd.DataFrame({'Wafer ID': ['D2'], **common}))
            page.link_aligned()
            page.draw()
            trend.output_picker.setCurrentIndex(0)
            self.assertEqual(page.output_picker.currentData(), str(paths[0]))
            self.assertIs(page.raw, first_raw)
            self.assertEqual(page.raw.frame()['X(mm)'].tolist(), ['1.3000'])
            self.assertIn('D1', trend.panels[0].findChild(QLabel).text())
            self.assertEqual(window.analysis.model.document_frame()['Wafer ID'].tolist(), ['D1'])
            page.raw.model.undo.undo()
            self.assertEqual(page.raw.frame()['X(mm)'].tolist(), ['1.100'])
            self.assertEqual(trend.plots, [])
            trend.output_picker.setCurrentIndex(1)
            self.assertEqual(page.raw.frame()['Wafer ID'].tolist(), ['D2'])
            self.assertIn('D2', trend.panels[0].findChild(QLabel).text())
            self.assertEqual(window.analysis.model.document_frame()['Wafer ID'].tolist(), ['D2'])

    def test_sqlite_session_reopens_plot_state_mappings_and_cached_outputs(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_summary_window import ReferenceSummaryWindow
        from metrology_app.workspace_store import save_workspace, workspace_kind

        app = QApplication.instance() or QApplication([])
        original, restored = ReferenceSummaryWindow(), ReferenceSummaryWindow()
        for window in (original, restored):
            window.document.force_close = True
            self.addCleanup(window.deleteLater)
            self.addCleanup(window.close)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = [root / f'NOVA_{number}.csv' for number in (1, 2, 3)]
            for index, path in enumerate(paths, 1):
                path.write_text(f'WaferID,X(mm),Y(mm),Field X,Field Y,CD\nR{index},2,0,2,0,002.50\nR{index},1,0,1,0,001.50\n')
            original.set_source_files(paths[:2])
            from PyQt6.QtCore import Qt
            original.source_list.item(1).setCheckState(Qt.CheckState.Unchecked)
            page = original.alignment
            page.add_output_files(paths)
            page.raw.set_frame(pd.DataFrame({'Wafer ID': ['D1', 'D1'], 'X(mm)': ['1.50', '2.50'],
                                           'Y(mm)': ['0', '1'], 'Field X': ['1', '2'], 'Field Y': ['0', '0']}))
            page.primary.setCurrentIndex(page.primary.findData('y'))
            page.x_order.setCurrentIndex(page.x_order.findData(False))
            page.apply_sort()
            page.link_aligned()
            page.draw()
            original.trend_page.set_order('ref')
            original.trend_page.columns.setCurrentText('2')
            original.tabs.setCurrentWidget(original.analysis.raw_page)
            expected = original.analysis.reference_model.document_frame()
            page.output_picker.setCurrentIndex(1)
            page.raw.set_frame(pd.DataFrame({'Wafer ID': ['D2'], 'X(mm)': ['2.00'], 'Y(mm)': ['0']}))
            page.link_aligned()
            page.output_picker.setCurrentIndex(0)
            paths[2].unlink()  # Unvisited output is already in the import snapshot.
            saved = original.save_reference(root / 'alignment')
            old_snapshot = original.workspace_snapshot()
            old_snapshot.states['ui'].update(version=1, tab=5)
            legacy = save_workspace(root / 'legacy.ref', old_snapshot)
            self.assertEqual(saved.suffix, '.ref')
            self.assertEqual(workspace_kind(saved), 'reference_summary')
            for path in paths[:2]:
                path.unlink()
            restored.load_workspace(saved)
            restored_page = restored.alignment
            self.assertEqual(restored.selected_source_files(), (paths[0],))
            self.assertIs(restored.tabs.currentWidget(), restored.analysis.raw_page)
            self.assertEqual(restored.trend_page.columns.currentText(), '2')
            self.assertEqual(restored.trend_page._order, 'ref')
            self.assertEqual(restored_page.raw.source_rows, page.raw.source_rows)
            self.assertEqual(restored_page.links, page.links)
            self.assertEqual(restored_page.primary.currentData(), 'y')
            self.assertEqual(restored_page.x_order.currentData(), False)
            pd.testing.assert_frame_equal(restored.analysis.reference_model.document_frame(), expected)
            self.assertFalse(restored.document.is_dirty())
            restored.trend_page.output_picker.setCurrentIndex(1)
            self.assertEqual(restored_page.raw.frame()['Wafer ID'].tolist(), ['D2'])
            self.assertTrue(restored.analysis.model.document_frame().empty)
            restored_page.output_picker.setCurrentIndex(2)
            self.assertEqual(restored_page.ref.frame()['WaferID'].tolist(), ['R3', 'R3'])
            restored_page.output_picker.setCurrentIndex(0)
            pd.testing.assert_frame_equal(restored.analysis.reference_model.document_frame(), expected)
            self.assertEqual(restored_page.raw.source_rows, [3, 2])
            links = restored_page.links.copy()
            restored_page.recover_sort()
            self.assertEqual(restored_page.links, links)
            self.assertEqual(restored_page.raw.source_rows, [2, 3])
            self.assertEqual(restored_page.raw.frame()['X(mm)'].tolist(), ['1.50', '2.50'])
            self.assertFalse(restored_page.results)
            restored.load_workspace(legacy)
            self.assertIs(restored.tabs.currentWidget(), restored.analysis.sequence_page)

    def test_loading_output_folders_adds_only_checked_summary_csvs(self):
        from unittest.mock import patch
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QDialog, QListWidget
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage
        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(lambda app=app: page.close())
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / 'NOVA_batch'
            output.mkdir()
            for name in ('NOVA_merged.csv', 'NOVA_other.csv', '_issues.csv'):
                (output / name).write_text('WaferID,X(mm),Y(mm)\nR,1.00,2.00\n')

            def accept_checked(dialog):
                choices = dialog.findChild(QListWidget)
                self.assertEqual(choices.count(), 2)
                choices.item(1).setCheckState(Qt.CheckState.Unchecked)
                return QDialog.DialogCode.Accepted

            with patch('metrology_app.reference_alignment_ui.choose_folders', return_value=(root, output)), \
                    patch.object(QDialog, 'exec', new=accept_checked):
                page.choose_output_folders()
            self.assertEqual(page.output_picker.count(), 1)
            self.assertEqual(page.output_picker.currentData(), str(output.resolve() / 'NOVA_merged.csv'))
            self.assertEqual(page.ref.frame()['X(mm)'].tolist(), ['1.00'])

    def test_axis_sort_directions_keep_their_labels_when_y_is_primary(self):
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage
        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(lambda app=app: page.close())
        frame = pd.DataFrame({'Wafer ID': ['W'] * 4, 'Field X': [1, 2, 2, 1],
                              'Field Y': [0, 0, 1, 1], 'tag': ['A', 'B', 'C', 'D']})
        self.assertEqual(page.status.text(), '')
        self.assertFalse(any(button.text() == 'Reset views' for button in page.trend_page.findChildren(QPushButton)))
        page.show()
        app.processEvents()
        for label in page.findChildren(QLabel):
            if label.text() in ("X", "Y"):
                gap = label.buddy().mapToGlobal(label.buddy().rect().topLeft()).x() - label.mapToGlobal(label.rect().topRight()).x()
                self.assertLessEqual(gap, 8)
                self.assertGreaterEqual(gap, 0)
        for sheet in (page.ref, page.raw):
            sheet.set_frame(frame)
        self.assertTrue({'X', 'Y'} <= {label.text() for label in page.findChildren(QLabel)})
        page.primary.setCurrentIndex(page.primary.findData('y'))
        page.x_order.setCurrentIndex(page.x_order.findData(False))
        page.apply_sort()
        self.assertEqual(page.ref.frame().tag.tolist(), ['B', 'A', 'C', 'D'])
        self.assertEqual(page.raw.frame().tag.tolist(), ['B', 'A', 'C', 'D'])

    def test_cdsem_pivot_transfer_retains_mp_coordinate_names(self):
        from tests.test_reference_summary import synthetic_cdsem
        from metrology_app.reference_summary_window import ReferenceSummaryRequest, run_reference_summary
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'cd.xlsx'
            synthetic_cdsem(path)
            report = run_reference_summary(ReferenceSummaryRequest('CDSEM1',(path,),Path(folder)))
            output = next(path for path in report.output_files if path.suffix=='.xlsx')
            frame = load_alignment_output(output)
            self.assertEqual(frame['Wafer_ID'].tolist(),['W01'])
            self.assertEqual(frame['MP-A / Wafer_X'].tolist(),['100'])
            self.assertEqual(frame['MP-B / Wafer_X'].tolist(),['111'])
            self.assertEqual(infer_alignment_columns(frame,'CDSEM1').unit,'')
            from PyQt6.QtWidgets import QApplication
            from metrology_app.reference_alignment_ui import AlignmentSheet
            app = QApplication.instance() or QApplication([])
            sheet = AlignmentSheet('Ref')
            self.addCleanup(lambda app=app: sheet.close())
            sheet.set_frame(frame,'CDSEM1')
            sheet.coordinate_pair.setCurrentIndex(sheet.coordinate_pair.findData('MP-B'))
            self.assertEqual((sheet.columns().x,sheet.columns().y),('MP-B / Wafer_X','MP-B / Wafer_Y'))
            self.assertEqual(sheet.columns().unit,'')

    def test_vendor_aliases_and_units_are_explicit(self):
        nova = infer_alignment_columns(pd.DataFrame(columns=['WaferID','LotID','SiteName','Col/X','Row/Y','MpointX','MpointY']), 'NOVA')
        self.assertEqual((nova.pad, nova.field_x, nova.x, nova.unit), ('SiteName','Col/X','MpointX',''))
        kla = infer_alignment_columns(pd.DataFrame(columns=['WaferID','LotID','Slot','X (mm)','Y (mm)']), 'KLA')
        self.assertEqual((kla.pad, kla.unit), ('Slot','mm'))
        micron = infer_alignment_columns(pd.DataFrame(columns=['WaferID','X (µm)','Y (µm)']))
        self.assertEqual(micron.unit,'µm')
        cd = infer_alignment_columns(pd.DataFrame(columns=['Wafer_ID','Lot_ID','Chip_X','Chip_Y','MP1 / Wafer_X','MP1 / Wafer_Y']), 'CDSEM1')
        self.assertEqual((cd.wafer, cd.field_x, cd.x, cd.unit), ('Wafer_ID','Chip_X',None,''))

    def test_sort_and_wafer_move_preserve_literal_rows_and_stable_duplicates(self):
        f = pd.DataFrame({'Wafer ID':['B','A','B','A'], 'Lot ID':['L']*4, 'PAD Name':['P']*4,
                          'FIELD X':['2','-1','1','-1'], 'FIELD Y':['0','2','0','1'], 'value':['1.00','2.00','3.00','4.00']})
        c = infer_alignment_columns(f)
        self.assertEqual(wafer_row_order(f,c,[('A','L','P'),('B','L','P')]), [1,3,0,2])
        order = coordinate_row_order(f,c)
        self.assertEqual(order,[2,0,3,1])
        indexed = f.copy(); indexed.index = [10,20,30,40]
        self.assertEqual(coordinate_row_order(indexed,c),order)
        self.assertEqual(f.iloc[order]['value'].tolist(),['3.00','1.00','4.00','2.00'])
        self.assertEqual(f['value'].tolist(),['1.00','2.00','3.00','4.00'])

    def test_raw_order_button_reorders_linked_ref_rows_and_preserves_ambiguous_points(self):
        from PyQt6.QtWidgets import QApplication, QPushButton
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage

        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(lambda app=app: page.close())
        page.ref.set_frame(pd.DataFrame({
            'Wafer ID': ['R1', 'R1', 'Unlinked', 'R2', 'R2'],
            'Field X': ['0', '1', '0', '0', '1'], 'Field Y': ['0'] * 5,
            'Value': ['10.00', '11.01', '99.90', '20.00', '21.02'],
        }))
        page.raw.set_frame(pd.DataFrame({
            'Wafer ID': ['D2', 'D2', 'D1', 'D1'],
            'Field X': ['1', '0', '1', '1'], 'Field Y': ['0'] * 4,
        }))
        page.set_link(('R1', '', ''), ('D1', '', ''))
        page.set_link(('R2', '', ''), ('D2', '', ''))
        links = page.links.copy()
        raw = page.raw.frame()
        raw_rows = page.raw.source_rows.copy()

        next(button for button in page.findChildren(QPushButton) if button.text() == 'Raw order').click()

        self.assertEqual(page.ref.frame()['Value'].tolist(), ['21.02', '20.00', '10.00', '11.01', '99.90'])
        self.assertEqual(page.ref.source_rows, [6, 5, 2, 3, 4])
        self.assertEqual([key[0] for key in page.ref_wafers.keys() if key], ['R2', 'R1', 'Unlinked'])
        self.assertEqual(page.links, links)
        pd.testing.assert_frame_equal(page.raw.frame(), raw)
        self.assertEqual(page.raw.source_rows, raw_rows)

    def test_ref_order_button_reorders_raw_and_success_messages_stay_hidden(self):
        from PyQt6.QtWidgets import QApplication, QPushButton
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage

        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(lambda app=app: page.close())
        page.ref.set_frame(pd.DataFrame({
            'Wafer ID': ['R1', 'R1', 'R2', 'R2'], 'Field X': ['0', '2', '1', '0'], 'Field Y': ['0'] * 4,
        }))
        page.raw.set_frame(pd.DataFrame({
            'Wafer ID': ['D2', 'D2', 'Unlinked', 'D1', 'D1'],
            'Field X': ['0', '1', '0', '2', '0'], 'Field Y': ['0'] * 5,
            'Value': ['20.00', '21.02', '99.90', '12.02', '10.00'],
        }))
        buttons = {button.text(): button for button in page.findChildren(QPushButton)}
        buttons['Ref Order'].click()
        self.assertFalse(page.status.isHidden())
        self.assertIn('Link at least one', page.status.text())
        page.set_link(('R1', '', ''), ('D1', '', ''))
        page.set_link(('R2', '', ''), ('D2', '', ''))
        links = page.links.copy()
        ref = page.ref.frame()

        buttons['Ref Order'].click()

        self.assertEqual(page.raw.frame()['Value'].tolist(), ['10.00', '12.02', '21.02', '20.00', '99.90'])
        self.assertEqual(page.raw.source_rows, [6, 5, 3, 2, 4])
        self.assertEqual([key[0] for key in page.raw_wafers.keys() if key], ['D1', 'D2', 'Unlinked'])
        self.assertEqual(page.links, links)
        pd.testing.assert_frame_equal(page.ref.frame(), ref)
        self.assertTrue(page.status.isHidden())
        buttons['Recover order'].click()
        self.assertEqual(page.raw.source_rows, [2, 3, 4, 5, 6])
        self.assertEqual([key[0] for key in page.raw_wafers.keys() if key], ['D2', 'Unlinked', 'D1'])
        self.assertTrue(page.status.isHidden())

    def test_raw_order_pairs_ambiguous_fields_by_numeric_field_xy_before_restoring_raw(self):
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage

        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(page.close)
        page.ref.set_frame(pd.DataFrame({
            "Wafer ID": ["R"] * 4, "Field X": [10, 2, -3, 2], "Field Y": [0, 9, 0, -1],
            "X(mm)": ["10", "2", "-3", "2"], "Y(mm)": ["0", "9", "0", "-1"],
            "Value": ["10.00", "2.90", "-3.00", "2.01"],
        }))
        page.raw.set_frame(pd.DataFrame({
            "Wafer ID": ["D"] * 4, "Field X": [2, -3, 2, 11], "Field Y": [-1, 0, 9, 0],
            "X(mm)": ["12.1", "-2.9", "2.1", "10.1"], "Y(mm)": ["-1", "0", "9", "0"],
        }))
        page.link_aligned()
        original = page.raw.frame()
        page.raw.reorder([2, 0, 3, 1])
        page.apply_raw_order()
        pd.testing.assert_frame_equal(page.raw.frame(), original)
        self.assertEqual(page.ref.source_rows, [5, 4, 3, 2])
        self.assertEqual(page.ref.frame()["Value"].tolist(), ["2.01", "-3.00", "2.90", "10.00"])
        page.draw()
        result = page.results[0][2]
        self.assertEqual(result["Raw source row"].tolist(), [2, 3, 4, 5])
        self.assertEqual(result["Ref source row"].tolist(), [5, 4, 3, 2])
        self.assertEqual(result["Bias X (mm)"].round(6).tolist(), [10.1, 0.1, 0.1, 0.1])
        self.assertEqual(result["Bias Y (mm)"].tolist(), [0] * 4)

    def test_linked_order_keeps_field_priority_and_requires_two_complete_xy_sets(self):
        from metrology_app.reference_alignment import linked_row_order

        ref = pd.DataFrame({"Wafer ID": ["R"] * 3, "Field X": [1, 2, 3], "Field Y": [0] * 3,
                            "X(mm)": [1, 2, 3], "Y(mm)": [0] * 3})
        raw = ref.assign(**{"Wafer ID": "D", "Field X": [3, 1, 2]})
        links = {("R", "", ""): ("D", "", "")}

        def order():
            return linked_row_order(ref, raw, infer_alignment_columns(ref),
                                    infer_alignment_columns(raw), links)[0]

        self.assertEqual(order(), [2, 0, 1])
        raw["Field X"] = [3, 1, 1]
        raw["Field Y"] = [0, float("nan"), 0]
        self.assertEqual(order(), [0, 1, 2])
        raw["Field Y"] = [0, 0, 0]
        self.assertEqual(order(), [2, 0, 1])
        raw.drop(index=2, inplace=True)
        raw["Field X"] = [2, 3]
        self.assertEqual(order(), [1, 2, 0])

    def test_linked_order_buttons_restore_original_anchor_and_preserve_pairs_after_sort(self):
        from PyQt6.QtWidgets import QApplication
        from metrology_app.reference_alignment_ui import ReferenceAlignmentPage, CoordinateTrendPage

        app = QApplication.instance() or QApplication([])
        page = ReferenceAlignmentPage(CoordinateTrendPage())
        self.addCleanup(lambda app=app: page.close())
        page.ref.set_frame(pd.DataFrame({
            'Wafer ID': ['R1', 'R2', 'R1', 'R2'], 'Field X': ['0', '1', '0', '2'],
            'Field Y': ['0'] * 4, 'X(mm)': ['2', '1', '1', '2'], 'Y(mm)': ['20', '10', '10', '20'],
            'Value': ['r12', 'r21', 'r11', 'r22'],
        }))
        page.raw.set_frame(pd.DataFrame({
            'Wafer ID': ['D2', 'D1', 'D2', 'D1'], 'Field X': ['2', '0', '1', '0'],
            'Field Y': ['0'] * 4, 'X(mm)': ['2', '1', '1', '2'], 'Y(mm)': ['20', '10', '10', '20'],
            'Value': ['d22', 'd11', 'd21', 'd12'],
        }))
        ref, raw = page.ref.frame(), page.raw.frame()
        page.set_link(('R1', '', ''), ('D1', '', ''))
        page.set_link(('R2', '', ''), ('D2', '', ''))
        links = page.links.copy()
        page.sort_basis.setCurrentIndex(page.sort_basis.findData('xy'))
        widgets = [page._sort_actions.itemAt(index).widget() for index in range(page._sort_actions.count())]
        buttons = [widget for widget in widgets if widget is not None][:4]
        self.assertEqual([button.text() for button in buttons], ['Apply sort', 'Raw order', 'Ref Order', 'Recover order'])
        apply_sort, raw_order, ref_order, recover = buttons

        apply_sort.click()
        self.assertEqual(page.ref.frame()['Value'].tolist(), ['r11', 'r12', 'r21', 'r22'])
        self.assertEqual(page.raw.frame()['Value'].tolist(), ['d21', 'd22', 'd11', 'd12'])

        raw_order.click()
        pd.testing.assert_frame_equal(page.raw.frame(), raw)
        self.assertEqual(page.ref.frame()['Value'].tolist(), ['r22', 'r11', 'r21', 'r12'])
        self.assertEqual(page.ref.source_rows, [5, 4, 3, 2])

        ref_order.click()
        pd.testing.assert_frame_equal(page.ref.frame(), ref)
        self.assertEqual(page.raw.frame()['Value'].tolist(), ['d12', 'd21', 'd11', 'd22'])
        self.assertEqual(page.raw.source_rows, [5, 4, 3, 2])
        page.draw()
        self.assertEqual(len(page.results), 2)
        for _, _, result in page.results:
            self.assertEqual(result[['Bias X (mm)', 'Bias Y (mm)']].values.tolist(), [[0, 0], [0, 0]])

        recover.click()
        pd.testing.assert_frame_equal(page.ref.frame(), ref)
        pd.testing.assert_frame_equal(page.raw.frame(), raw)
        self.assertEqual(page.links, links)
        self.assertFalse(page.results)
        page.draw()
        self.assertEqual({ref_key: raw_key for ref_key, raw_key, _ in page.results}, links)
        bias_by_wafer = {ref_key[0]: result[['Bias X (mm)', 'Bias Y (mm)']].values.tolist()
                         for ref_key, _, result in page.results}
        self.assertEqual(bias_by_wafer, {'R1': [[-1, -10], [1, 10]], 'R2': [[1, 10], [-1, -10]]})
        trend = page.trend_page
        self.addCleanup(trend.close)
        trend.resize(980, 460)
        trend.show()
        app.processEvents()
        trend.order_buttons['ref'].click()
        app.processEvents()
        self.assertEqual([panel.layout().itemAt(0).widget().toolTip() for panel in trend.panels], ['D1', 'D2'])
        for plot in trend.plots:
            self.assertEqual(len(plot.listDataItems()), 2)
            self.assertFalse(plot.grab().isNull())

    def test_only_linked_wafers_are_compared_in_mm_and_mismatch_is_an_error(self):
        ref = pd.DataFrame({'WaferID':['R']*2,'MpointX':['1000','2000'],'MpointY':['3000','4000']})
        raw = pd.DataFrame({'Wafer ID':['D','D','Unlinked'],'X (mm)':['1.2','2.3','99'],'Y (mm)':['2.9','4.4','99']})
        rc = replace(infer_alignment_columns(ref,'NOVA'),unit='µm')
        dc = infer_alignment_columns(raw)
        links = {('R','',''):('D','','')}
        result = coordinate_bias(ref,raw,rc,dc,links)[0][2]
        self.assertEqual(len(result),2)
        self.assertAlmostEqual(result['Bias X (mm)'].iloc[0],.2)
        self.assertAlmostEqual(result['Bias Y (mm)'].iloc[0],-.1)
        with self.assertRaisesRegex(ValueError,'Counts must match'):
            coordinate_bias(ref.iloc[:1],raw,rc,dc,links)
        with self.assertRaisesRegex(ValueError,'choose the coordinate unit'):
            coordinate_bias(ref,raw,replace(rc,unit=''),dc,links)
        with self.assertRaisesRegex(ValueError,'one-to-one'):
            coordinate_bias(ref,raw,rc,dc,{('R','',''):('D','',''),('Other','',''):('D','','')})
