"""Recovery expiry must leave active drafts and real workbooks alone."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

from metrology_app.settings import get_settings, load_settings
from metrology_app.settings_dialog import SettingsDialog
from metrology_app.workspace_store import WorkspaceSnapshot, save_workspace

APP = QApplication.instance() or QApplication([])


class RecoveryRetentionTests(unittest.TestCase):
    def test_settings_save_cancel_and_expiry(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, METROLOGY_RECOVERY_DIR=folder):
            load_settings()

            def draft(index, days, recovery=True):
                states = {"recovery": {"original_path": None}} if recovery else {}
                path = save_workspace(Path(folder) / f"{index:032x}.ref",
                                      WorkspaceSnapshot("reference_summary", states=states))
                stamp = time.time() - days * 86400
                os.utime(path, (stamp, stamp))
                return path

            expired = draft(1, 10)
            named = draft(6, 11)
            named = named.rename(named.with_name("Reference Summarizer - Untitled - 20261201-120000 - " + named.name))
            recent = draft(2, 8)
            formal = draft(3, 15, False)
            locked = draft(4, 15)
            Path(str(locked) + ".lock").touch()
            active = draft(5, 15)
            dialog = SettingsDialog()
            self.assertEqual(dialog.recovery_days.value(), 7)
            dialog.keep_recovery.setChecked(True)
            dialog.recovery_days.setValue(9)
            dialog.reject()
            self.assertFalse(get_settings()["recovery_retention_enabled"])
            from metrology_app.workspace_document import clean_expired_recovery
            clean_expired_recovery()
            self.assertTrue(expired.exists())
            from metrology_app.window import MainWindow
            owner = MainWindow()
            self.addCleanup(owner.close)
            owner.document.force_close = True
            owner.document.recovery_path = active
            dialog = SettingsDialog()
            dialog.keep_recovery.setChecked(True)
            dialog.recovery_days.setValue(9)
            dialog.save()
            self.assertEqual(load_settings()["recovery_retention_days"], 9)
            self.assertFalse(expired.exists())
            self.assertFalse(named.exists())
            from metrology_app.shell import MainWindow as Shell
            previous = draft(7, 11)
            shell = Shell()
            self.addCleanup(shell.close)
            self.assertFalse(previous.exists())
            for path in (recent, formal, locked, active):
                self.assertTrue(path.exists(), path)
