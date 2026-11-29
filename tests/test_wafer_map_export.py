"""Per-map export preserves source identities, settings, and existing files."""
from pathlib import Path
from dataclasses import replace
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

import pandas as pd
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog

from metrology_app.array_plot import ArrayOptions, prepare_array
from metrology_app.plot_page import PlotPage
from metrology_app.wafer_map_export import (
    MapFileNames, map_stems, prepare_export_batch, selected_batches, source_identities, write_map_image,
)
from metrology_app.wafer_map_export_ui import MapImageExportDialog, MapImageExportProgress
from tests.test_wafer_map_styles import fixture, wait_page

APP = QApplication.instance() or QApplication([])


def wait_for(condition):
    deadline = monotonic()+15
    while not condition():
        if monotonic() > deadline:
            raise AssertionError("Individual map export did not finish")
        QTest.qWait(10)


class IndividualWaferMapExportTests(unittest.TestCase):
    def setUp(self):
        self.frame, self.selection = fixture()
        self.options = ArrayOptions("X mm", "Y mm", interpolation="cubic", fill_style="bands",
                                    point_color="palette", point_size=30, contour=True,
                                    statistics="extended", statistics_position="bottom")
        self.result = prepare_array(self.frame, self.selection, self.options)
        self.cached = {(scene["wafer"], scene["metric"]): scene for scene in self.result["scenes"]}

    def progress(self, directory, batches=None, frame=None, cached=None):
        batches = batches or [dict(self.selection, cells=list(self.cached))]
        cached = self.cached if cached is None else cached
        keys = [key for batch in batches for key in batch["cells"]]
        dialog = MapImageExportProgress(frame, batches, self.options, cached,
            map_stems(keys, {}, {}), directory, "png", {}, 10, 100)
        def close():
            if dialog.report is None:
                dialog.request_cancel()
                wait_for(lambda: dialog.report is not None)
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()
        self.addCleanup(close)
        return dialog

    def test_numeric_suffixes_and_case_insensitive_names_keep_existing_files(self):
        with TemporaryDirectory() as folder:
            original = Path(folder, "W1_CD.PNG")
            original.write_bytes(b"original")
            names = MapFileNames(folder, "png")
            self.assertEqual([names.next("W1_CD").name for _ in range(3)],
                             ["W1_CD_1.png", "W1_CD_2.png", "W1_CD_3.png"])
            self.assertEqual(original.read_bytes(), b"original")

    def test_source_wafer_ids_and_lot_pad_disambiguate_internal_measurement_keys(self):
        frame = pd.DataFrame({"Wafer ID": ["001", "001", "001"], "Lot ID": ["L1", "L2", "L2"],
                              "PAD Name": ["P", "Q", "Q"]})
        selection = {"wafer_column": "Wafer ID", "wafers": ["key1", "key2", "key3"],
                     "groups": {"key1": [0], "key2": [1], "key3": [2]}}
        cells = [(key, "H/I:G?H") for key in selection["wafers"]]
        stems = map_stems(cells, {}, source_identities(frame, selection))
        self.assertEqual(stems[cells[0]], "001_H_I_G_H_LOT_L1_PAD_P")
        self.assertEqual(stems[cells[1]], "001_H_I_G_H_LOT_L2_PAD_Q")
        self.assertEqual(stems[cells[1]], stems[cells[2]])
        with TemporaryDirectory() as folder:
            names = MapFileNames(folder, "png")
            self.assertEqual([names.next(stems[key]).name for key in cells],
                ["001_H_I_G_H_LOT_L1_PAD_P.png", "001_H_I_G_H_LOT_L2_PAD_Q.png", "001_H_I_G_H_LOT_L2_PAD_Q_1.png"])

    def test_invalid_and_truncated_names_still_receive_unique_suffixes(self):
        cells = [("W/1", "A"*100), ("W:1", "A"*100)]
        stems = map_stems(cells, {}, {})
        self.assertEqual(stems[cells[0]], stems[cells[1]])
        with TemporaryDirectory() as folder:
            names = MapFileNames(folder, "svg")
            first, second = (names.next(stems[key]) for key in cells)
            self.assertNotEqual(first, second)
            self.assertTrue(second.stem.endswith("_1"))
            self.assertNotIn(":", second.name)
            self.assertLessEqual(len(second.name), 205)

    def test_cached_current_page_does_not_reinterpolate_or_mutate_options(self):
        selection = dict(self.selection, cells=list(self.cached))
        with patch("metrology_app.wafer_map_export.prepare_array", side_effect=AssertionError("Repeated interpolation")):
            scenes = prepare_export_batch(None, selection, self.options, self.cached)
        for scene, original in zip(scenes, self.cached.values()):
            self.assertIs(scene["surface"], original["surface"])
            self.assertIsNot(scene["options"], original["options"])

    def test_only_uncached_page_is_prepared_and_large_selections_are_bounded(self):
        second = self.frame.assign(**{"Wafer ID": "W2"})
        frame = pd.concat([self.frame, second], ignore_index=True)
        selection = dict(self.selection, wafers=["W1", "W2"])
        cells = {(wafer, metric) for wafer in selection["wafers"] for metric in selection["metrics"]}
        batches = selected_batches(selection, cells, 1)
        with patch("metrology_app.wafer_map_export.prepare_array", wraps=prepare_array) as prepared:
            scenes = [scene for batch in batches for scene in prepare_export_batch(frame, batch, self.options, self.cached)]
        self.assertEqual(prepared.call_count, 1)
        self.assertEqual(prepared.call_args.args[1]["wafers"], ["W2"])
        self.assertEqual([(scene["wafer"], scene["metric"]) for scene in scenes],
                         [("W1", "CD"), ("W1", "THK"), ("W2", "CD"), ("W2", "THK")])
        large = {"wafers": [f"W{i}" for i in range(25)], "metrics": [f"P{i}" for i in range(10)]}
        cells = {(wafer, metric) for wafer in large["wafers"] for metric in large["metrics"]}
        batches = selected_batches(large, cells, 99)
        self.assertEqual({key for batch in batches for key in batch["cells"]}, cells)
        self.assertTrue(all(len(batch["wafers"])*len(batch["metrics"]) <= 120 for batch in batches))

    def test_shared_and_manual_scales_keep_the_prepared_pages_limits(self):
        second = self.frame.assign(**{"Wafer ID": "W2", "CD": self.frame["CD"]+10})
        frame = pd.concat([self.frame, second], ignore_index=True)
        selection = dict(self.selection, wafers=["W1", "W2"], metrics=["CD"], cells=[("W1", "CD"), ("W2", "CD")])
        for limits in (None, (9., 22.)):
            options = replace(self.options, shared_scale=True, limits=limits)
            result = prepare_array(frame, selection, options)
            cached = {(scene["wafer"], scene["metric"]): scene for scene in result["scenes"]}
            # A mixed batch combines reused maps and newly prepared maps.
            scenes = prepare_export_batch(frame, selection, options, {("W1", "CD"): cached["W1", "CD"]})
            for scene in scenes:
                self.assertEqual(scene["options"].limits, cached[scene["wafer"], scene["metric"]]["options"].limits)

    def test_single_images_include_one_map_and_keep_styles_for_png_svg_pdf(self):
        scene = self.result["scenes"][0]
        original = self.frame.copy()
        with TemporaryDirectory() as folder:
            for extension, header in (("png", b"\x89PNG"), ("svg", b"<?xml"), ("pdf", b"%PDF")):
                with self.subTest(format=extension):
                    names = MapFileNames(folder, extension)
                    from metrology_app.wafer_map_export import draw_array
                    with patch("metrology_app.plot.prepare_surface", side_effect=AssertionError("Repeated interpolation")), \
                         patch("metrology_app.wafer_map_export.draw_array", wraps=draw_array) as drawn:
                        path = write_map_image(scene, self.options, {}, names, "W1_CD", 10, 100)
                    self.assertTrue(path.read_bytes().startswith(header))
                    result = drawn.call_args.args[1]
                    self.assertEqual(result["shape"], (1, 1))
                    self.assertIs(result["scenes"][0]["surface"], scene["surface"])
                    self.assertEqual(result["scenes"][0]["options"].point_size, 30)
                    self.assertEqual(result["scenes"][0]["options"].fill_style, "bands")
            first = Path(folder, "W1_CD.png").read_bytes()
            path = write_map_image(scene, self.options, {}, MapFileNames(folder, "png"), "W1_CD", 10, 100)
            self.assertEqual(path.name, "W1_CD_1.png")
            self.assertEqual(Path(folder, "W1_CD.png").read_bytes(), first)
        pd.testing.assert_frame_equal(self.frame, original)

    def test_render_failure_leaves_no_partial_file(self):
        with TemporaryDirectory() as folder:
            with patch("matplotlib.figure.Figure.savefig", side_effect=OSError("Write failure")), \
                 self.assertRaisesRegex(OSError, "Write failure"):
                write_map_image(self.result["scenes"][0], self.options, {}, MapFileNames(folder, "png"), "W1_CD", 10, 100)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_cancellation_keeps_finished_images_and_stops_before_next_map(self):
        with TemporaryDirectory() as folder:
            dialog = self.progress(folder)
            dialog.progress.valueChanged.connect(lambda value: dialog.request_cancel() if value == 1 else None)
            wait_for(lambda: dialog.report is not None)
            self.assertTrue(dialog.report["cancelled"])
            self.assertEqual(len(dialog.report["exported"]), 1)
            self.assertEqual(len(list(Path(folder).glob("*.png"))), 1)

    def test_cancelling_preparation_waits_for_worker_and_never_writes_images(self):
        frame = self.frame.assign(**{"Wafer ID": "W2"})
        batch = dict(self.selection, wafers=["W2"], cells=[("W2", "CD")])
        def prepare(*args, cancelled):
            while not cancelled():
                __import__("time").sleep(.005)
            return []
        with TemporaryDirectory() as folder, patch("metrology_app.wafer_map_export_ui.prepare_export_batch", prepare):
            dialog = self.progress(folder, [batch], frame, {})
            wait_for(lambda: dialog.worker is not None)
            dialog.reject()
            wait_for(lambda: dialog.report is not None)
            self.assertIsNone(dialog.worker)
            self.assertTrue(dialog.report["cancelled"])
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_invalid_maps_are_reported_while_valid_maps_still_export(self):
        invalid = dict(self.cached["W1", "THK"], error="Duplicate coordinates")
        with TemporaryDirectory() as folder:
            dialog = self.progress(folder, cached={**self.cached, ("W1", "THK"): invalid})
            wait_for(lambda: dialog.report is not None)
            self.assertEqual(len(dialog.report["exported"]), 1)
            self.assertEqual(dialog.report["failed"], (("W1_THK", "Duplicate coordinates"),))
            self.assertFalse(dialog.details.isHidden())

    def test_export_menu_all_pages_preserves_view_selection_and_source(self):
        page = PlotPage()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        frame = pd.concat([self.frame, self.frame.assign(**{"Wafer ID": "W2"})], ignore_index=True)
        selection = dict(self.selection, wafers=["W1", "W2"])
        page.page_size.setValue(1)
        page.set_input(frame, selection)
        page.selector.selectAll()
        page.draw_maps()
        wait_page(page)
        before = page.result, page.page_index, page.selector.selected_cells(), page.capture_view(), frame.copy()
        self.assertEqual([action.text() for action in page.export_menu.actions()],
                         ["Export grid…", "Export individual maps…"])
        with TemporaryDirectory() as folder:
            def configure(dialog):
                dialog.folder.setText(folder)
                dialog.scope.setCurrentIndex(dialog.scope.findData("all"))
                return QDialog.DialogCode.Accepted
            def run(dialog):
                wait_for(lambda: dialog.report is not None)
                self.assertEqual(len(dialog.report["exported"]), 4)
                self.assertFalse(dialog.report["failed"])
                return QDialog.DialogCode.Accepted
            with patch.object(MapImageExportDialog, "exec", configure), \
                 patch.object(MapImageExportProgress, "exec", run):
                page.export_individual_action.trigger()
            self.assertEqual({path.name for path in Path(folder).iterdir()},
                             {"W1_CD.png", "W1_THK.png", "W2_CD.png", "W2_THK.png"})
        self.assertIs(page.result, before[0])
        self.assertEqual(page.page_index, before[1])
        self.assertEqual(page.selector.selected_cells(), before[2])
        self.assertEqual(page.capture_view(), before[3])
        pd.testing.assert_frame_equal(frame, before[4])

    def test_export_options_default_to_current_page_and_validate_folder(self):
        dialog = MapImageExportDialog(2, 20)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.scope.currentData(), "current")
        self.assertEqual(dialog.format.currentData(), "png")
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertIn("folder", dialog.error.text())
        with TemporaryDirectory() as folder:
            dialog.folder.setText(folder)
            dialog.accept()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
