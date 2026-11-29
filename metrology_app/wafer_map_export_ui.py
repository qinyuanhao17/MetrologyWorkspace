"""Individual-image options and cancellable, bounded wafer-map export."""
from collections import deque
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QThread, QTimer, Qt
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout,
)

from .wafer_map_export import MapFileNames, prepare_export_batch, write_map_image


class MapImageExportDialog(QDialog):
    def __init__(self, current_count, total_count, parent=None, *, folder="", allow_all=True):
        super().__init__(parent)
        self.setWindowTitle("Export individual wafer maps")
        self.resize(560, 260)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.scope = QComboBox()
        self.scope.addItem(f"Current page ({current_count} maps)", "current")
        if allow_all:
            self.scope.addItem(f"All selected maps ({total_count} maps, all pages)", "all")
        form.addRow("Export", self.scope)
        self.format = QComboBox()
        for extension in ("PNG", "SVG", "PDF"):
            self.format.addItem(extension, extension.lower())
        form.addRow("Format", self.format)
        self.folder = QLineEdit(folder)
        self.folder.setPlaceholderText("Choose an output folder")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(browse)
        form.addRow("Folder", row)
        layout.addLayout(form)
        note = QLabel("Names: Wafer_Parameter. Repeated names use LOT/PAD where available, "
                      "then _1, _2, _3… Existing files are kept.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.error = QLabel(objectName="warningText")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("Export")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose export folder", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def accept(self):
        folder = Path(self.folder.text().strip()).expanduser()
        if not folder.is_dir() or not self.folder.text().strip():
            self.error.setText("Choose an existing output folder.")
            return
        self.folder.setText(str(folder.resolve()))
        super().accept()


class _MapPreparation(QThread):
    def __init__(self, frame, selection, settings, cached, parent):
        super().__init__(parent)
        self.inputs = frame, selection, settings, cached
        self.scenes = []
        self.error = ""

    def run(self):
        try:
            self.scenes = prepare_export_batch(*self.inputs, cancelled=self.isInterruptionRequested)
        except Exception as error:
            self.error = str(error)


class MapImageExportProgress(QDialog):
    def __init__(self, frame, batches, settings, cached, stems, folder, extension,
                 labels, font_size, dpi, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Exporting individual wafer maps")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.resize(600, 240)
        self.frame = frame
        self.batches = deque(batches)
        self.settings = replace(settings)
        self.cached, self.stems = cached, stems
        self.names = MapFileNames(folder, extension)
        self.labels, self.font_size, self.dpi = dict(labels), font_size, dpi
        self.pending = deque()
        self.worker = None
        self.total = sum(len(batch["cells"]) for batch in batches)
        self.processed = 0
        self.exported, self.failed = [], []
        self.cancelled = False
        self.report = None
        layout = QVBoxLayout(self)
        self.message = QLabel("Preparing maps…")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.progress = QProgressBar()
        self.progress.setRange(0, self.total)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.hide()
        layout.addWidget(self.details)
        self.button = QPushButton("Cancel")
        self.button.clicked.connect(self._cancel_or_close)
        layout.addWidget(self.button, alignment=Qt.AlignmentFlag.AlignRight)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._advance)
        self.timer.start(0)

    def _advance(self):
        if self.report is not None:
            return
        if self.cancelled:
            self._finish()
            return
        if self.pending:
            scene = self.pending.popleft()
            key = scene["wafer"], scene["metric"]
            stem = self.stems[key]
            self.message.setText(f"Exporting {self.processed+1} / {self.total} · {stem}")
            try:
                if scene.get("error"):
                    raise ValueError(scene["error"])
                self.exported.append(write_map_image(scene, self.settings, self.labels, self.names, stem,
                                                     self.font_size, self.dpi))
            except Exception as error:
                self.failed.append((stem, str(error)))
            self.processed += 1
            self.progress.setValue(self.processed)
            if self.report is None:
                self.timer.start(0)
            return
        if not self.batches:
            self._finish()
            return
        batch = self.batches.popleft()
        if all(key in self.cached for key in batch["cells"]):
            self.pending.extend(prepare_export_batch(None, batch, self.settings, self.cached))
            self.timer.start(0)
            return
        self.message.setText(f"Preparing maps · {self.processed} / {self.total} finished…")
        self.progress.setRange(0, 0)
        self.worker = _MapPreparation(self.frame, batch, self.settings, self.cached, self)
        self.worker.finished.connect(self._prepared)
        self.worker.start()

    def _prepared(self):
        worker, self.worker = self.worker, None
        if worker.error:
            for wafer, metric in worker.inputs[1]["cells"]:
                self.pending.append({"wafer": wafer, "metric": metric, "error": worker.error})
        else:
            self.pending.extend(worker.scenes)
        worker.deleteLater()
        self.progress.setRange(0, self.total)
        self.progress.setValue(self.processed)
        self.timer.start(0)

    def _finish(self):
        self.timer.stop()
        self.report = {"exported": tuple(self.exported), "failed": tuple(self.failed), "cancelled": self.cancelled}
        state = "Cancelled" if self.cancelled else "Finished"
        self.message.setText(f"{state} · Exported {len(self.exported)} / {self.total} maps · "
                             f"Failed {len(self.failed)}\nFolder: {self.names.directory}" +
                             ("\nImages already exported have been kept." if self.cancelled else ""))
        if self.failed:
            self.details.setPlainText("\n\n".join(f"{name}\n{error}" for name, error in self.failed))
            self.details.show()
        self.button.setText("Close")
        self.button.setEnabled(True)
        # Release detached source frames and off-page surfaces after the run.
        self.frame = None
        self.pending.clear()
        self.batches.clear()
        self.cached = {}

    def request_cancel(self):
        if self.report is not None:
            return
        self.cancelled = True
        self.timer.stop()
        if self.worker is not None:
            self.worker.requestInterruption()
            self.message.setText("Cancelling export…")
            self.button.setEnabled(False)
        else:
            self._finish()

    def _cancel_or_close(self):
        if self.report is not None:
            self.accept()
        else:
            self.request_cancel()

    def reject(self):
        if self.report is not None:
            super().reject()
        else:
            self.request_cancel()

    def closeEvent(self, event):
        if self.report is None:
            self.request_cancel()
            event.ignore()
        else:
            super().closeEvent(event)
