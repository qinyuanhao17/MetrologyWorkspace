"""Application-shell and loadable-component regression tests."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QApplication, QFrame, QLabel, QListWidget, QPlainTextEdit, QPushButton,
    QToolButton, QWidget,
)

from metrology_app.appearance import configure_fonts, fit_window_to_screen
from metrology_app.module_registry import (
    ComponentRegistry, ComponentSpec, create_default_registry,
)
from metrology_app.spectra_viewer import SpectraViewerWindow
from metrology_app.settings_dialog import SettingsDialog
from metrology_app.shell import MainWindow


APP = QApplication.instance() or QApplication([])
configure_fonts(APP)  # the launcher installs the same font before building windows


class FakeScreen:
    """A display whose free area stops above the taskbar."""

    def __init__(self, rect):
        self.rect = rect

    def availableGeometry(self):
        return self.rect


class ShellTests(unittest.TestCase):
    def test_invalid_document_is_not_registered_as_an_empty_tool_after_metadata_routing(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from contextlib import closing
        import sqlite3
        import pandas as pd
        from metrology_app.workspace_store import WorkspaceSnapshot,save_workspace
        shell=MainWindow()
        try:
            with TemporaryDirectory() as directory:
                path=save_workspace(Path(directory)/'invalid.wmap',WorkspaceSnapshot(
                    'wafer_map',{'input_data':pd.DataFrame({'CD':['1.00']})}))
                with closing(sqlite3.connect(path)) as connection,connection:
                    connection.execute('DELETE FROM frame_catalog')
                with self.assertRaisesRegex(ValueError,'required'):
                    shell.load_path(path)
                self.assertEqual(shell.loaded_components.get('wafer_map',[]),[])
        finally:
            shell.close();shell.deleteLater();APP.processEvents()

    def test_shell_omits_global_close_and_ready_status_chrome(self):
        shell = MainWindow()
        try:
            self.assertNotIn(
                "Close all windows",
                [button.text() for button in shell.findChildren(QToolButton)],
            )
            self.assertFalse(any(
                label.text() == "Ready" for label in shell.findChildren(QLabel)
            ))
            self.assertEqual(shell.findChildren(QFrame, "readyDot"), [])
            self.assertEqual(shell.findChildren(QFrame, "sectionSeparator"), [])
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_empty_shell_omits_the_no_tools_open_message(self):
        shell = MainWindow()
        try:
            self.assertEqual(shell.loaded_component_ids, ())
            self.assertFalse(any(
                label.text() == "No tools open"
                for label in shell.findChildren(QLabel)
            ))
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_dragged_log_divider_is_restored_next_session(self):
        stored = {"theme": "light", "shell_splitter_sizes": None}

        def read_settings():
            return dict(stored)

        def write_settings(changes):
            stored.update(changes)
            return dict(stored)

        with (
            patch("metrology_app.shell.load_settings", side_effect=read_settings),
            patch("metrology_app.shell.get_settings", side_effect=read_settings),
            patch("metrology_app.shell.save_settings", side_effect=write_settings),
        ):
            first = MainWindow()
            first.resize(1180, 820)
            first.show()
            APP.processEvents()
            first.shell_splitter.moveSplitter(500, 1)
            APP.processEvents()
            dragged = tuple(first.shell_splitter.sizes())
            first.close()
            first.deleteLater()
            APP.processEvents()

            self.assertEqual(tuple(stored["shell_splitter_sizes"]), dragged)

            reopened = MainWindow()
            try:
                reopened.resize(1180, 820)
                reopened.show()
                APP.processEvents()
                self.assertEqual(tuple(reopened.shell_splitter.sizes()), dragged)
            finally:
                reopened.close()
                reopened.deleteLater()
                APP.processEvents()

    def test_section_guidance_is_available_from_titles_not_subtitle_rows(self):
        shell = MainWindow()
        try:
            labels = shell.findChildren(QLabel)
            self.assertFalse(any(label.text() == "Workspace" for label in labels))
            activity = next(label for label in labels if label.text() == "Activity")
            log = next(label for label in labels if label.text() == "Log")
            self.assertEqual(
                activity.toolTip(), "Windows and files opened in this session."
            )
            self.assertEqual(
                log.toolTip(), "Runtime, file paths, and errors for debugging."
            )
            self.assertFalse(any(
                label.objectName() in {"pageSubtitle", "componentDescription"}
                for label in labels
            ))
            self.assertFalse(any(label.text() == "AVAILABLE TOOLS" for label in labels))
            self.assertFalse(shell.findChildren(QWidget, "componentCard"))
            self.assertIsInstance(shell.activity, QListWidget)
            self.assertIsInstance(shell.log_output, QPlainTextEdit)
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_module_card_shows_the_full_component_title(self):
        shell = MainWindow()
        try:
            shell.resize(1180, 820)
            shell.show()
            shell.open_component("correlation_analysis")
            APP.processEvents()
            button = shell.module_buttons["correlation_analysis"]
            label = button.title_label
            self.assertEqual(label.text(), "Correlation and Trend")
            self.assertGreaterEqual(label.width(), label.sizeHint().width())
            self.assertEqual(shell.registry.get("correlation_analysis").title,
                             "Correlation and Trend")
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_window_geometry_follows_the_display_and_the_taskbar(self):
        widget = QWidget()
        try:
            screen = FakeScreen(QRect(0, 0, 1920, 1040))  # 1920 x 1080 minus taskbar
            geometry = fit_window_to_screen(widget, (1180, 820), minimum=(900, 600),
                                            screen=screen)
            self.assertEqual((geometry.width(), geometry.height()), (1180, 820))
            self.assertEqual(geometry.center().x(), screen.rect.center().x())
            self.assertEqual(geometry.center().y(), screen.rect.center().y())

            # A display too small for the preferred size: clamp, and lower the
            # minimum so Qt can really shrink the window.
            small = FakeScreen(QRect(0, 0, 1280, 680))
            geometry = fit_window_to_screen(widget, (1520, 950), minimum=(1180, 760),
                                            screen=small)
            self.assertLessEqual(geometry.width(), small.rect.width())
            self.assertLessEqual(geometry.height(), small.rect.height())
            self.assertLessEqual(geometry.right(), small.rect.right())
            self.assertLessEqual(geometry.bottom(), small.rect.bottom())
            self.assertLessEqual(widget.minimumWidth(), geometry.width())
            self.assertLessEqual(widget.minimumHeight(), geometry.height())
        finally:
            widget.deleteLater()
            APP.processEvents()
    def test_windows_fit_the_display_above_the_taskbar(self):
        shell = MainWindow()
        try:
            shell.show()
            APP.processEvents()
            area = APP.primaryScreen().availableGeometry()
            geometry = shell.geometry()
            self.assertGreaterEqual(geometry.left(), area.left())
            self.assertGreaterEqual(geometry.top(), area.top())
            self.assertLessEqual(geometry.right(), area.right())
            self.assertLessEqual(geometry.bottom(), area.bottom())

            # A compressed shell scrolls instead of hiding its panels.
            shell.resize(700, 520)
            APP.processEvents()
            self.assertGreater(shell.shell_scroll.horizontalScrollBar().maximum(), 0)

            # Component windows open fully inside the visible area as well.
            component = shell.open_component("wafer_map")
            APP.processEvents()
            placed = component.geometry()
            self.assertGreaterEqual(placed.left(), area.left())
            self.assertGreaterEqual(placed.top(), area.top())
            self.assertLessEqual(placed.right(), area.right())
            self.assertLessEqual(placed.bottom(), area.bottom())
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_settings_has_color_range_without_yaml_reload_button(self):
        dialog = SettingsDialog()
        try:
            labels = [button.text() for button in dialog.findChildren(QPushButton)]
            self.assertNotIn("Load from YAML", labels)
            dialog.color_low.setValue(21.5)
            dialog.color_high.setValue(78.5)
            values = dialog._collect()
            self.assertEqual(values["color_range_low"], .215)
            self.assertEqual(values["color_range_high"], .785)
        finally:
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

    def test_registry_rejects_duplicates_and_non_widgets(self):
        registry = ComponentRegistry()
        registry.register(ComponentSpec("sample", "Sample", "Description", "Test", QWidget))
        self.assertIsInstance(registry.create("sample"), QWidget)
        with self.assertRaisesRegex(ValueError, "already registered"):
            registry.register(ComponentSpec("sample", "Again", "", "Test", QWidget))
        registry.register(ComponentSpec("invalid", "Invalid", "", "Test", lambda: object()))
        with self.assertRaisesRegex(TypeError, "did not create"):
            registry.create("invalid")

    def test_match_workbook_is_the_first_available_tool(self):
        registry = create_default_registry()

        self.assertEqual(
            [spec.component_id for spec in registry],
            [
                "card_matching",
                "wafer_map",
                "spectra_viewer",
                "correlation_analysis",
                "dynamic_analysis",
                "auto_weighting_writer",
                "reference_summary",
            ],
        )

    def test_spectra_viewer_is_an_independent_analysis_tool(self):
        shell = MainWindow()
        try:
            self.assertEqual(
                shell.module_buttons["spectra_viewer"].title_label.text(),
                "Spectra Viewer",
            )
            window = shell.open_component("spectra_viewer")
            APP.processEvents()
            self.assertIsInstance(window, SpectraViewerWindow)
            self.assertEqual(shell.instance_count("spectra_viewer"), 1)
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_wafer_workspace_supports_multiple_instances(self):
        shell = MainWindow()
        try:
            self.assertEqual(shell.loaded_component_ids, ())
            self.assertEqual(len(shell.module_buttons), 7)
            first = shell.open_component("wafer_map")
            second = shell.open_component("wafer_map")
            APP.processEvents()
            self.assertIsNot(first, second)
            self.assertIs(second, shell.wafer_component)
            self.assertEqual(shell.loaded_component_ids, ("wafer_map",))
            self.assertEqual(shell.instance_count("wafer_map"), 2)
            self.assertEqual(shell.module_buttons["wafer_map"].state_label.text(), "2 OPEN")
            first.close()
            APP.processEvents()
            self.assertEqual(shell.instance_count("wafer_map"), 1)
            self.assertEqual(shell.module_buttons["wafer_map"].state_label.text(), "1 OPEN")
            self.assertTrue(shell.unload_component("wafer_map"))
            APP.processEvents()
            self.assertEqual(shell.loaded_component_ids, ())
            self.assertEqual(shell.module_buttons["wafer_map"].state_label.text(), "CLOSED")
            self.assertIn("correlation_analysis", shell.module_buttons)
            self.assertIn("dynamic_analysis", shell.module_buttons)
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_activity_click_keeps_text_visible_and_double_click_restores_window(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from metrology_app.settings import save_settings

        for theme in ("light", "dark"):
            save_settings({"theme": theme})
            shell = MainWindow()
            self.addCleanup(shell.close)
            shell.show()
            window = shell.open_component("wafer_map")
            window.showMinimized()
            APP.processEvents()
            log = shell.activity
            pos = log.visualItemRect(log.item(0)).center()
            QTest.mouseClick(log.viewport(), Qt.MouseButton.LeftButton, pos=pos)
            self.assertFalse(log.selectedItems(), theme)
            self.assertTrue(window.isMinimized())
            QTest.mouseDClick(log.viewport(), Qt.MouseButton.LeftButton, pos=pos)
            self.assertFalse(window.isMinimized())
            self.assertFalse(log.selectedItems())
            shell.close()

    def test_activity_targets_exact_instance_then_reopens_saved_file(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PyQt6.QtCore import QCoreApplication, QEvent
        from metrology_app.workspace_store import EXTENSIONS

        with TemporaryDirectory() as directory:
            shell = MainWindow()
            try:
                first = shell.open_component("wafer_map")
                second = shell.open_component("wafer_map")
                item = shell.activity.item(0)
                self.assertIn("Wafer Map #2 - Untitled", second.document.recovery_path.name)
                self.assertNotEqual(first.document.recovery_path, second.document.recovery_path)
                second.showMinimized()
                shell.activity.itemDoubleClicked.emit(item)
                self.assertFalse(second.isMinimized())
                self.assertEqual(shell.instance_count("wafer_map"), 2)
                path = Path(directory) / ("sample" + EXTENSIONS["wafer_map"])
                second.document.save(path)
                second.document.refresh_identity()
                self.assertIn("Wafer Map #2 - sample", second.document.recovery_path.name)
                second.close()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertEqual(shell.instance_count("wafer_map"), 1)
                shell.activity.itemDoubleClicked.emit(item)
                self.assertEqual(shell.wafer_component.document.path, path.resolve())
                shell.activity.itemDoubleClicked.emit(item)
                self.assertEqual(shell.instance_count("wafer_map"), 2)
            finally:
                shell.close()
                shell.deleteLater()
                APP.processEvents()

    def test_terminal_log_records_runtime_component_and_error_information(self):
        shell = MainWindow()
        try:
            initial = shell.log_output.toPlainText()
            self.assertIn("Python", initial)
            self.assertIn("Working directory", initial)
            self.assertEqual(shell.log_output.horizontalScrollBar().value(), 0)

            component = shell.open_component("wafer_map")
            APP.processEvents()
            self.assertIn("Opened Wafer Map", shell.log_output.toPlainText())
            self.assertIn("Opened Wafer Map", shell.activity.item(0).text())
            component.close()
            APP.processEvents()
            self.assertIn("Closed a Wafer Map window", shell.log_output.toPlainText())
            self.assertIn("Closed a Wafer Map window", shell.activity.item(0).text())

            shell.record("Error", "example traceback")
            self.assertIn("ERROR", shell.log_output.toPlainText())
            self.assertIn("example traceback", shell.log_output.toPlainText())
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_log_spans_the_bottom_below_the_restored_activity_panel(self):
        shell = MainWindow()
        try:
            shell.resize(1180, 820)
            shell.show()
            APP.processEvents()

            activity_bottom = shell.activity.mapTo(
                shell, QPoint(0, shell.activity.height())
            ).y()
            log_top = shell.log_output.mapTo(shell, QPoint(0, 0)).y()
            self.assertGreaterEqual(log_top, activity_bottom)
            self.assertGreater(shell.log_output.width(), shell.activity.width())
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_light_theme_uses_a_light_fixed_width_terminal_log(self):
        shell = MainWindow()
        try:
            with patch("metrology_app.shell.get_settings", return_value={"theme": "light"}):
                shell.apply_settings()
            shell.show()
            APP.processEvents()

            palette = shell.log_output.palette()
            self.assertEqual(
                palette.color(QPalette.ColorRole.Base).name(), "#fbfbfc"
            )
            self.assertEqual(
                palette.color(QPalette.ColorRole.Text).name(), "#24212a"
            )
            self.assertIn(
                shell.log_output.font().family(),
                {"Cascadia Mono", "Cascadia Code", "JetBrains Mono", "Consolas", "Courier New"},
            )
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()

    def test_terminal_log_colours_level_labels_after_theme_switch(self):
        shell = MainWindow()
        try:
            shell.record("App", "analysis completed")
            shell.record("Warning", "column needs attention")
            shell.record("Error", "analysis failed")
            with patch("metrology_app.shell.get_settings", return_value={"theme": "light"}):
                shell.apply_settings()
            APP.processEvents()

            colours = {}
            block = shell.log_output.document().begin()
            while block.isValid():
                iterator = block.begin()
                while not iterator.atEnd():
                    fragment = iterator.fragment()
                    for level in ("INFO", "WARNING", "ERROR"):
                        if fragment.text() == f"[{level}]":
                            colours[level] = (
                                fragment.charFormat().foreground().color().name()
                            )
                    iterator += 1
                block = block.next()

            self.assertEqual(colours, {
                "INFO": "#1d5fbf",
                "WARNING": "#8a5a00",
                "ERROR": "#b42318",
            })
            text = shell.log_output.toPlainText()
            self.assertIn("[INFO]", text)
            self.assertIn("[WARNING]", text)
            self.assertIn("[ERROR]", text)
        finally:
            shell.close()
            shell.deleteLater()
            APP.processEvents()


if __name__ == "__main__":
    unittest.main()
