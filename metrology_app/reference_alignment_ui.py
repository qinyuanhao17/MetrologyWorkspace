"""Editable source sheets, explicit wafer links and coordinate-Bias trends."""
import csv
from dataclasses import dataclass, field, fields
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd
from PyQt6.QtCore import (QEvent, QItemSelection, QItemSelectionModel, Qt, QSize, QPoint,
                          QSignalBlocker, pyqtSignal)
from PyQt6.QtGui import QPainter, QPen, QColor, QPainterPath
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QCheckBox, QListWidget, QListWidgetItem, QAbstractItemView, QSplitter,
    QScrollArea, QFrame, QApplication, QBoxLayout, QDialog, QDialogButtonBox, QMessageBox,
    QStackedWidget, QFileDialog)

from .widgets import CheckableListWidget, LinkedVerticalScroll, ScrollSafeComboBox, TableToolbar
from .sheet import SheetModel, SheetView, DuplicateHeaderBanner
from .appearance import fit_window_to_screen, help_title_label
from .file_dialogs import choose_folders, choose_save_file
from .reference_alignment import (AlignmentColumns, infer_alignment_columns, wafer_groups, wafer_label,
    wafer_row_order, coordinate_row_order, coordinate_bias, load_alignment_output,
    scan_alignment_outputs, aligned_reference_data, linked_row_order,
    export_wafer_links, plan_wafer_import)


class AlignmentSheet(QFrame):
    changed = pyqtSignal()

    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setObjectName('sheetCard')
        self.vendor = 'Raw'
        self._loading = False
        self.source_rows = []
        self.wafer_filter = {}
        self.data_selection = None
        self._wafer_rows = None
        self._excluded_rows = set()
        self._projection = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16,14,16,12)
        layout.setSpacing(8)
        layout.addWidget(help_title_label(
            title,
            'Row 1 = headers · Ctrl+V paste · Ctrl+Shift+V replace · '
            'Ctrl+Shift+Arrow select to boundary · Double-click row number to align Ref/Raw · '
            'Ctrl+wheel align scroll · Ctrl+Z undo.',
        ))
        self.model = SheetModel()
        self.view = SheetView(self.model)
        layout.addWidget(DuplicateHeaderBanner(self.model))
        layout.addWidget(self.view, 1)
        self.coordinate_pair = ScrollSafeComboBox()
        self.coordinate_pair.setToolTip('Choose the CDSEM MP whose Wafer_X / Wafer_Y coordinates will be compared.')
        self.coordinate_pair.currentIndexChanged.connect(self._coordinate_pair_changed)
        layout.addWidget(self.coordinate_pair)
        mapping = QGridLayout()
        self.pickers = {}
        for index, (key, title) in enumerate((('wafer','Wafer ID'),('lot','Lot ID'),('pad','PAD / Slot'),
                ('field_x','Field X'),('field_y','Field Y'),('x','Absolute X'),('y','Absolute Y'),('unit','XY unit'))):
            combo = ScrollSafeComboBox()
            combo.setMinimumWidth(60)
            combo.currentIndexChanged.connect(self._mapping_changed)
            self.pickers[key] = combo
            row, column = divmod(index, 4)
            mapping.addWidget(QLabel(title), row * 2, column)
            mapping.addWidget(combo, row * 2 + 1, column)
        layout.addLayout(mapping)
        self.summary = QLabel('No data',objectName='hint')
        layout.addWidget(self.summary)
        self.model.changed.connect(self._data_changed)
        self._populate_columns()

    def frame(self):
        return self.model.document_frame()

    def selection_source(self):
        from .reference_alignment import alignment_metadata, aligned_raw_analysis_frame

        frame = self.frame()
        _, metadata = alignment_metadata(frame, self.columns())
        order = sorted(range(len(frame)), key=self.source_rows.__getitem__)
        original = frame.iloc[order].reset_index(drop=True)
        return aligned_raw_analysis_frame(original, metadata), [self.source_rows[i] for i in order]

    def hide_source_rows(self, excluded):
        self._excluded_rows = excluded
        if not excluded and self._wafer_rows is None:
            if self.view.model() is not self.model:
                self.view.setModel(self.model)
            return
        if self._projection is None:
            from .match_group_ui import ProjectedSheetModel

            self._projection = ProjectedSheetModel(self.model, self)
        rows = self._wafer_rows if self._wafer_rows is not None else range(len(self.source_rows))
        self._projection.set_rows([row for row in rows if self.source_rows[row] not in excluded])
        if self.view.model() is not self._projection:
            self.view.setModel(self._projection)

    def show_wafers(self, keys, sorted_view):
        self._wafer_rows = None
        if keys is not None:
            groups = wafer_groups(self.frame(), self.columns())
            rows = [row for key in keys if key for row in groups.get(key, ())]
            self._wafer_rows = rows if sorted_view else sorted(rows)
        self.hide_source_rows(self._excluded_rows)

    def columns(self):
        return AlignmentColumns(**{name: combo.currentData() for name, combo in self.pickers.items()})

    def set_frame(self, frame, vendor='Raw'):
        self.wafer_filter.clear()
        self._wafer_rows = None
        self._excluded_rows = set()
        self.vendor = vendor
        self._loading = True
        self.model.load(frame)
        self.source_rows = list(range(2, len(frame) + 2))
        self._populate_columns(reset=True)
        self._loading = False
        self.changed.emit()

    def reorder(self, order):
        frame = self.frame().iloc[order].reset_index(drop=True)
        self.source_rows = [self.source_rows[i] for i in order]
        self._loading = True
        self.model.load(frame)
        self._loading = False

    def _populate_columns(self, reset=False):
        loading = self._loading
        self._loading = True
        frame = self.frame()
        guessed = infer_alignment_columns(frame, self.vendor)
        for field in fields(AlignmentColumns):
            combo = self.pickers[field.name]
            previous = combo.currentData()
            combo.clear()
            if field.name == 'unit':
                for label, value in (('Select unit', ''), ('mm','mm'), ('µm','µm'), ('nm','nm')):
                    combo.addItem(label, value)
            else:
                combo.addItem('—', None)
                for column in frame:
                    combo.addItem(str(column), str(column))
            choice = getattr(guessed, field.name) if reset or previous is None or (field.name=='unit' and not previous) else previous
            at = combo.findData(choice)
            combo.setCurrentIndex(at if at >= 0 else combo.findData(getattr(guessed, field.name)))
        previous = self.coordinate_pair.currentData()
        self.coordinate_pair.clear()
        self.coordinate_pair.addItem('Select CDSEM coordinate MP…',None)
        for column in frame:
            if str(column).endswith(' / Wafer_X'):
                y = str(column)[:-len('Wafer_X')] + 'Wafer_Y'
                if y in frame:
                    prefix = str(column).rsplit(' / ',1)[0]
                    self.coordinate_pair.addItem(prefix,prefix)
        if not reset:
            self.coordinate_pair.setCurrentIndex(max(0,self.coordinate_pair.findData(previous)))
        self.coordinate_pair.setVisible(self.coordinate_pair.count()>1)
        self.summary.setText(f'{len(frame):,} rows × {len(frame.columns):,} columns' if len(frame.columns) else 'No data')
        self._loading = loading

    def _coordinate_pair_changed(self):
        if self._loading:
            return
        pair = self.coordinate_pair.currentData()
        if pair:
            self._loading = True
            for key,column in zip(('x','y'),(pair+' / Wafer_X',pair+' / Wafer_Y')):
                self.pickers[key].setCurrentIndex(self.pickers[key].findData(column))
            self._loading = False
            self.changed.emit()

    def _data_changed(self):
        if self._loading:
            return
        self._populate_columns()
        count, _ = self.model.document_shape()
        if not self.model.preserves_record_positions:
            self.source_rows = list(range(2, count + 2))
        elif count > len(self.source_rows):
            first = max(self.source_rows, default=1) + 1
            self.source_rows.extend(range(first, first + count - len(self.source_rows)))
        elif count < len(self.source_rows):
            del self.source_rows[count:]
        self.changed.emit()

    def _mapping_changed(self):
        if not self._loading:
            self.changed.emit()


class WaferOrderList(QListWidget):
    moved = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.count_label = QLabel(objectName="hint")
        self.count_label.setToolTip("Visible wafers / total wafers")
        self.filter_button = QPushButton()
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.model().rowsMoved.connect(self._moved)
        self.order = []
        self.sort_by = ScrollSafeComboBox()
        self.sort_by.addItem("Original order", None)
        for index, name in enumerate(("Wafer ID", "Lot ID", "PAD / Slot")):
            self.sort_by.addItem(name + " ascending", (index, False))
            self.sort_by.addItem(name + " descending", (index, True))

    def wafer_labels(self):
        return {key: wafer_label(key) for key in self.order if key}

    def matching_keys(self, spec):
        from .match_groups import filter_mask

        labels = self.wafer_labels()
        mask = filter_mask(pd.Series(list(labels.values()), dtype=str), spec)
        return {key for key, match in zip(labels, mask) if match}

    def display_order(self):
        from .sme_spectra import natural_key

        current = self.currentItem()
        selected = current.data(Qt.ItemDataRole.UserRole) if current else None
        keys = self.order
        if self.sort_by.currentData() is not None:
            column, descending = self.sort_by.currentData()
            keys = sorted((key for key in keys if key),
                          key=lambda key: natural_key(key[column]), reverse=descending)
            keys += [None] * (len(self.order) - len(keys))
        self.clear()
        for key in keys:
            item = QListWidgetItem(" · ".join(part for part in key if part) if key else "—")
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setSizeHint(QSize(0, 32))
            self.addItem(item)
            if key and key == selected:
                self.setCurrentItem(item)

    def filter_rows(self, fixed, sheet):
        matches = self.matching_keys(sheet.wafer_filter) if sheet.wafer_filter else None
        filtered = matches is not None
        text = self.filter_button.accessibleName()
        if matches is not None:
            text += " (active)"
        self.filter_button.setText(text + "…")
        self.filter_button.setEnabled(any(self.order))
        for row in range(self.count()):
            item = self.item(row)
            key = item.data(Qt.ItemDataRole.UserRole)
            hide = filtered and (not key or key not in matches)
            item.setHidden(hide)
            if hide:
                item.setSelected(False)
                if item is self.currentItem():
                    self.setCurrentRow(-1, QItemSelectionModel.SelectionFlag.NoUpdate)
        visible = sum(bool(key) for key in self.visible_keys())
        self.count_label.setText(f"{visible:,} / {sum(bool(key) for key in self.order):,}")
        locked = fixed or filtered or self.sort_by.currentIndex() != 0
        self.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop if locked
                             else QAbstractItemView.DragDropMode.InternalMove)

    def display_keys(self, *, include_hidden=False):
        return [self.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.count())
                if include_hidden or not self.item(i).isHidden()]

    def visible_keys(self):
        return self.display_keys()

    def _moved(self, parent, start, end, destination, row):
        index = row - (end - start + 1) if row > start else row
        item = self.item(index)
        self.order = self.visible_keys()
        self.moved.emit(item.data(Qt.ItemDataRole.UserRole) if item else None)

    def keys(self):
        return list(self.order)


class LinkCanvas(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setFixedWidth(90)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor('#2789c9'), 2))
        if not self.page.links:
            return
        positions = []
        for widget in (self.page.ref_wafers, self.page.raw_wafers):
            offset = self.mapFromGlobal(widget.viewport().mapToGlobal(QPoint(0, 0))).y()
            rows = {}
            for index in range(widget.count()):
                item = widget.item(index)
                if not item.isHidden():
                    rows[item.data(Qt.ItemDataRole.UserRole)] = offset + widget.visualItemRect(item).center().y()
            positions.append(rows)
        left, right = positions
        for ref, raw in self.page.links.items():
            if ref not in left or raw not in right:
                continue
            path = QPainterPath()
            path.moveTo(0, left[ref])
            path.cubicTo(40, left[ref], 50, right[raw], self.width(), right[raw])
            painter.drawPath(path)


@dataclass
class AlignmentDataset:
    sheets: QSplitter
    ref: AlignmentSheet
    raw: AlignmentSheet
    path: Path | None = None
    links: dict = field(default_factory=dict)
    orders: tuple = ((), ())
    results: list = field(default_factory=list)
    scroll_link: LinkedVerticalScroll | None = None


class ReferenceAlignmentPage(QWidget):
    plotted = pyqtSignal()
    alignment_changed = pyqtSignal()
    external_outputs_loaded = pyqtSignal(object)
    active_output_changed = pyqtSignal(object)

    def __init__(self, trend_page, parent=None):
        super().__init__(parent)
        self.trend_page = trend_page
        self._rebuilding = False
        self._datasets = {}
        self._output_vendors = {}
        self._saved_output_frames = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14,12,14,12)
        layout.setSpacing(10)
        tools = QHBoxLayout()
        tools.addWidget(QLabel('Ref output'))
        self.output_picker = ScrollSafeComboBox()
        self.output_picker.setMinimumWidth(250)
        self.output_picker.setSizeAdjustPolicy(ScrollSafeComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        trend_page.output_picker.setModel(self.output_picker.model())
        tools.addWidget(self.output_picker, 1)
        self.raw_fixed = QCheckBox('Fix Raw wafer order')
        self.raw_fixed.setChecked(True)
        self.raw_fixed.toggled.connect(self._filter_lists)
        tools.addWidget(self.raw_fixed)
        layout.addLayout(tools)
        vertical = QSplitter(Qt.Orientation.Vertical)
        self.sheet_stack = QStackedWidget()
        vertical.addWidget(self.sheet_stack)
        self._dataset = self._new_dataset()
        self.results = []
        link_panel = QFrame(objectName='panel')
        link_layout = QVBoxLayout(link_panel)
        link_layout.setContentsMargins(16,14,16,12)
        heading = QHBoxLayout()
        heading.addWidget(help_title_label('Wafer alignment','Drag whole Ref wafer groups; select one Ref and one Raw wafer to link them one-to-one.'))
        heading.addStretch()
        for label, callback in (("Import CSV", self.import_links), ("Export CSV", self.export_csv)):
            button = QPushButton(label)
            button.clicked.connect(callback)
            if callback == self.import_links:
                button.setToolTip("Import links and filters from CSV. Legacy CSV and XLSX files update links only.")
            else:
                button.setToolTip("Export all wafers. Filter -1 hides a wafer and requires Link 0.")
            heading.addWidget(button)
        link_layout.addLayout(heading)
        link_tools = QHBoxLayout()
        for label, callback in (('Link selected',self.link_selected), ('Link aligned rows',self.link_aligned),
                                ('Unlink selected',self.unlink_selected), ('Clear all links',self.clear_links)):
            button = QPushButton(label); button.clicked.connect(callback); link_tools.addWidget(button)
        link_layout.addLayout(link_tools)
        lists = QGridLayout()
        self.ref_wafers, self.raw_wafers = WaferOrderList(), WaferOrderList()
        self._wafer_scroll_link = LinkedVerticalScroll(self, (self.ref_wafers, self.raw_wafers), align_first_pair=True)
        self.canvas = LinkCanvas(self)
        lists.addWidget(self.canvas, 1, 1)
        for column, name, widget in ((0, "Ref", self.ref_wafers), (2, "Raw", self.raw_wafers)):
            toolbar = TableToolbar()
            toolbar.setObjectName("waferToolbar")
            toolbar.sections.setContentsMargins(0, 0, 0, 0)
            controls = toolbar.primary
            widget.filter_button.setAccessibleName(f"Filter {name} wafers")
            widget.filter_button.setToolTip("Filter by Wafer ID, Lot ID or PAD / Slot for alignment and analysis.")
            widget.filter_button.clicked.connect(lambda _, w=widget: self._edit_wafer_filter(w))
            widget.sort_by.setAccessibleName(f"Sort {name} wafers")
            controls.addWidget(widget.filter_button)
            controls.addWidget(widget.sort_by)
            actions = toolbar.secondary
            actions.addWidget(widget.count_label)
            actions.addStretch()
            lists.addWidget(toolbar, 0, column)
            lists.addWidget(widget, 1, column)
            lists.setColumnStretch(column, 1)
            widget.sort_by.currentIndexChanged.connect(widget.display_order)
            widget.sort_by.currentIndexChanged.connect(self._filter_lists)
        link_layout.addLayout(lists)
        vertical.addWidget(link_panel)
        vertical.setSizes([420,300])
        layout.addWidget(vertical,1)
        self._sort_toolbar = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._sort_options = QHBoxLayout()
        self._sort_actions = QHBoxLayout()
        self._sort_actions.addStretch()
        self._sort_toolbar.addLayout(self._sort_options)
        self._sort_toolbar.addLayout(self._sort_actions)
        self.sort_basis = ScrollSafeComboBox(); self.sort_basis.addItem('Field X / Field Y','field'); self.sort_basis.addItem('Absolute X / Y','xy')
        self.primary = ScrollSafeComboBox(); self.primary.addItem('X first','x'); self.primary.addItem('Y first','y')
        self.x_order, self.y_order = ScrollSafeComboBox(), ScrollSafeComboBox()
        self.x_order.setAccessibleName('X sort direction')
        self.y_order.setAccessibleName('Y sort direction')
        for combo in (self.x_order, self.y_order):
            combo.addItem('Ascending',True); combo.addItem('Descending',False)
        for widget in (QLabel('Sort each wafer'), self.sort_basis, self.primary):
            self._sort_options.addWidget(widget)
        for name, combo in (('X', self.x_order), ('Y', self.y_order)):
            pair = QHBoxLayout()
            pair.setSpacing(5)
            caption = QLabel(name)
            caption.setBuddy(combo)
            pair.addWidget(caption, 0, Qt.AlignmentFlag.AlignLeft)
            pair.addWidget(combo, 1)
            self._sort_options.addLayout(pair)
        sort = QPushButton('Apply sort'); sort.clicked.connect(self.apply_sort); self._sort_actions.addWidget(sort)
        pairing_hint = (" If Field X/Y cannot uniquely match all points on equal-length wafers, "
                        "pair by ascending Field X then Field Y. Incomplete coordinates keep current pairs.")
        raw_order = QPushButton('Raw order')
        raw_order.setToolTip('Restore the original Raw row order and move linked Ref rows into that order.' + pairing_hint)
        raw_order.clicked.connect(self.apply_raw_order)
        self._sort_actions.addWidget(raw_order)
        ref_order = QPushButton('Ref Order')
        ref_order.setToolTip('Restore the original Ref row order and move linked Raw rows into that order.' + pairing_hint)
        ref_order.clicked.connect(self.apply_ref_order)
        self._sort_actions.addWidget(ref_order)
        recover = QPushButton('Recover order')
        recover.setToolTip('Restore the original Ref and Raw row orders independently.')
        recover.clicked.connect(self.recover_sort)
        self._sort_actions.addWidget(recover)
        draw = QPushButton('Plot XY Bias',objectName='primary'); draw.clicked.connect(self.draw); self._sort_actions.addWidget(draw)
        layout.addLayout(self._sort_toolbar)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        self.output_picker.currentIndexChanged.connect(self._load_output)
        trend_page.output_picker.currentIndexChanged.connect(self._load_output)
        self.ref_wafers.moved.connect(lambda key: self._order_changed(self.ref_wafers,key))
        self.raw_wafers.moved.connect(lambda key: self._order_changed(self.raw_wafers,key))
        for widget in (self.ref_wafers,self.raw_wafers): widget.verticalScrollBar().valueChanged.connect(self.canvas.update)
        self._filter_lists()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        margins = self.layout().contentsMargins()
        width = event.size().width() - margins.left() - margins.right()
        needed = self._sort_options.sizeHint().width() + self._sort_actions.sizeHint().width() + self._sort_toolbar.spacing()
        direction = QBoxLayout.Direction.LeftToRight if width >= needed else QBoxLayout.Direction.TopToBottom
        self._sort_toolbar.setDirection(direction)

    @property
    def ref(self):
        return self._dataset.ref

    @property
    def raw(self):
        return self._dataset.raw

    @property
    def links(self):
        return self._dataset.links

    def _show_filtered_results(self, *, defer=False):
        # Keep all plotted pairs so clearing either filter can restore them without relinking.
        results = self._dataset.results
        for side, (widget, sheet) in enumerate(((self.ref_wafers, self.ref), (self.raw_wafers, self.raw))):
            if sheet.wafer_filter:
                matches = widget.matching_keys(sheet.wafer_filter)
                results = [pair for pair in results if pair[side] in matches]
        self.results = results
        self.trend_page.show_results(results, defer=defer)

    def _new_dataset(self):
        sheets = QSplitter(Qt.Orientation.Horizontal)
        ref, raw = AlignmentSheet('Ref'), AlignmentSheet('Raw Data')
        sheets.addWidget(ref)
        sheets.addWidget(raw)
        sheets.setSizes([650, 650])
        dataset = AlignmentDataset(sheets, ref, raw)
        ref.view.verticalHeader().sectionDoubleClicked.connect(
            lambda row: self._jump_parallel_row(ref.view, raw.view, row)
        )
        raw.view.verticalHeader().sectionDoubleClicked.connect(
            lambda row: self._jump_parallel_row(raw.view, ref.view, row)
        )
        dataset.scroll_link = LinkedVerticalScroll(self, (ref.view, raw.view), align_first_pair=True)
        for sheet in (ref, raw):
            sheet.changed.connect(lambda: self._dataset_changed(dataset))
        self.sheet_stack.addWidget(sheets)
        return dataset

    @staticmethod
    def _jump_parallel_row(source, target, row):
        source_model, target_model = source.model(), target.model()
        if (source_model is None or target_model is None
                or not 0 <= row < min(source_model.rowCount(), target_model.rowCount())):
            return
        for view, model in ((source, source_model), (target, target_model)):
            column = max(0, min(view.currentIndex().column(), model.columnCount() - 1))
            index = model.index(row, column)
            first = model.index(row, 0)
            last = model.index(row, model.columnCount() - 1)
            view.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
            view.selectionModel().select(
                QItemSelection(first, last), QItemSelectionModel.SelectionFlag.ClearAndSelect,
            )
            view.scrollTo(first, QAbstractItemView.ScrollHint.PositionAtCenter)
        target.verticalScrollBar().setValue(source.verticalScrollBar().value())

    def _dataset_changed(self, dataset):
        if dataset is self._dataset:
            self._tables_changed()
        else:
            dataset.results = []

    def set_report(self, report):
        vendor = report.request.vendor
        extensions = ('.xlsx', '.xlsm') if vendor == 'CDSEM1' else ('.csv',)
        self._add_outputs((path, vendor) for path in report.output_files
                          if not path.name.startswith('_') and path.suffix.lower() in extensions)

    def add_output_files(self, paths):
        entries, loaded, errors = [], [], []
        for path in dict.fromkeys(Path(path).resolve() for path in paths):
            if path.suffix.casefold() != '.csv' or path.name.startswith(('_', '.')):
                continue
            if path not in self._datasets and path not in self._saved_output_frames:
                try:
                    self._saved_output_frames[path] = load_alignment_output(path)
                except (ValueError, OSError) as error:
                    errors.append(f'{path}\n{error}')
                    continue
            prefixes = (path.name.upper(), path.parent.name.upper())
            vendor = next((name for name in ('NOVA', 'PMISH', 'KLA', 'CDSEM1')
                           if any(value.startswith(f'{name}_') for value in prefixes)), 'Ref')
            entries.append((path, vendor))
            if path in self._saved_output_frames:
                loaded.append((path, vendor, self._saved_output_frames[path]))
        self._add_outputs(entries)
        if loaded:
            self.external_outputs_loaded.emit(loaded)
        if errors:
            QMessageBox.warning(self, 'Cannot load Ref output', '\n\n'.join(errors))

    def choose_output_folders(self, *_):
        folders = choose_folders(self, 'Load Ref output folders',
                                 directory=self._dataset.path.parent if self._dataset.path else None)
        if not folders:
            return
        paths = scan_alignment_outputs(folders)
        if not paths:
            QMessageBox.information(self, 'No Ref outputs', 'No measurement CSVs found in the selected folders.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Select Ref output CSVs')
        layout = QVBoxLayout(dialog)
        choices = CheckableListWidget()
        choices.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        for path in paths:
            item = QListWidgetItem(str(path))
            item.setToolTip(str(path))
            item.setCheckState(Qt.CheckState.Checked)
            choices.addItem(item)
        layout.addWidget(choices)

        def selected_paths():
            return [path for index, path in enumerate(paths)
                    if choices.item(index).checkState() == Qt.CheckState.Checked]

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        load = buttons.addButton('Load checked', QDialogButtonBox.ButtonRole.AcceptRole)
        choices.itemChanged.connect(lambda: load.setEnabled(bool(selected_paths())))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        fit_window_to_screen(dialog, (740, 490), minimum=(460, 300))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.add_output_files(selected_paths())
        dialog.deleteLater()

    def _add_outputs(self, entries, *, select=True):
        first = None
        previous_count = self.output_picker.count()
        indexes = {Path(self.output_picker.itemData(i)): i for i in range(previous_count)}
        with QSignalBlocker(self.output_picker), QSignalBlocker(self.trend_page.output_picker):
            for path, vendor in entries:
                path = Path(path).resolve()
                index = indexes.get(path)
                if index is None:
                    index = self.output_picker.count()
                    self.output_picker.addItem(str(path), str(path))
                    self.output_picker.setItemData(index, str(path), Qt.ItemDataRole.ToolTipRole)
                    self._output_vendors[path] = vendor
                    indexes[path] = index
                if first is None:
                    first = index
        if first is not None and select:
            active_path = self._dataset.path
            self._load_output(first)
            if self.output_picker.count() != previous_count and self._dataset.path == active_path:
                self.alignment_changed.emit()

    def _set_output_indexes(self, index):
        for picker in (self.output_picker, self.trend_page.output_picker):
            with QSignalBlocker(picker):
                picker.setCurrentIndex(index)
            picker.setToolTip(picker.currentData() or '')

    def _load_output(self, index):
        data = self.output_picker.itemData(index)
        if data is None:
            return
        path = Path(data)
        if self._dataset.path == path:
            self._set_output_indexes(index)
            return

        dataset = self._datasets.get(path)
        if dataset is None:
            try:
                frame = self._saved_output_frames.get(path)
                if frame is None:
                    frame = load_alignment_output(path)
            except (ValueError, OSError, StopIteration) as error:
                current = self._dataset.path
                self._set_output_indexes(self.output_picker.findData(str(current)) if current else -1)
                self._set_status(str(error))
                QMessageBox.warning(self, 'Cannot load Ref output', f'{path.name}\n{error}')
                return
            dataset = self._new_dataset() if self._dataset.path else self._dataset
            with QSignalBlocker(dataset.ref):
                dataset.ref.set_frame(frame, self._output_vendors[path])
            dataset.path = path
            self._datasets[path] = dataset
            self._saved_output_frames.pop(path, None)

        if dataset is not self._dataset:
            self._dataset.orders = (self.ref_wafers.keys(), self.raw_wafers.keys())
            self._dataset = dataset
            self.sheet_stack.setCurrentWidget(dataset.sheets)
        self._set_output_indexes(index)
        self.trend_page.source_output = path
        self._rebuild_wafer_lists(dataset.orders)
        self._show_filtered_results()
        self.active_output_changed.emit(path)
        self.alignment_changed.emit()

    def paste_raw(self):
        from .matching_window import clipboard_frame
        try: self.raw.set_frame(clipboard_frame(QApplication.clipboard().text()))
        except (ValueError,TypeError) as error: self._set_status(str(error))

    def _set_status(self, message='', details=''):
        self.status.setText(message)
        self.status.setToolTip(details)
        self.status.setVisible(bool(message))

    def _edit_wafer_filter(self, widget):
        from .match_group_ui import ColumnFilterDialog

        sheet = self.ref if widget is self.ref_wafers else self.raw
        labels = pd.Series(list(widget.wafer_labels().values()), dtype=str)
        title = "Ref wafers" if sheet is self.ref else "Raw wafers"
        dialog = ColumnFilterDialog(title, labels, sheet.wafer_filter, self, select_all_by_default=True)
        if pd.to_numeric(labels, errors="coerce").isna().all():
            form = dialog.layout().itemAt(0).layout()
            for field in (dialog.minimum, dialog.maximum):
                form.setRowVisible(field, False)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            try:
                spec = {} if dialog.removed else dialog.specification()
            except ValueError as error:
                QMessageBox.warning(self, "Wafer filter", str(error))
                return
            if sheet.wafer_filter != spec:
                sheet.wafer_filter = spec
                self._filter_lists()
                self._show_filtered_results()
                self.alignment_changed.emit()
        finally:
            dialog.deleteLater()

    def _filter_lists(self):
        for widget, sheet, fixed in (
                (self.ref_wafers, self.ref, False),
                (self.raw_wafers, self.raw, self.raw_fixed.isChecked())):
            widget.filter_rows(fixed, sheet)
            sorted_view = widget.sort_by.currentIndex() != 0
            projected = sorted_view or sheet.wafer_filter
            try:
                sheet.show_wafers(widget.visible_keys() if projected else None, sorted_view)
            except ValueError:
                # Keep the full sheet editable while an identity column is being repaired.
                sheet.show_wafers(None, False)
        self.canvas.update()

    def _alignment_groups(self):
        groups = [wafer_groups(sheet.frame(), sheet.columns()) for sheet in (self.ref, self.raw)]
        if not any(groups):
            raise ValueError("Load Ref or Raw wafers first.")
        return groups

    def export_csv(self):
        try:
            ref_groups, raw_groups = self._alignment_groups()
            refs = [key for key in self.ref_wafers.display_keys(include_hidden=True) if key in ref_groups]
            raws = [key for key in self.raw_wafers.display_keys(include_hidden=True) if key in raw_groups]
            ref_hidden = ref_groups.keys() - self.ref_wafers.visible_keys()
            raw_hidden = raw_groups.keys() - self.raw_wafers.visible_keys()
            path = choose_save_file(self, "Export wafer alignment", "Wafer alignment.csv",
                                    "CSV (*.csv)", suffix="csv")
            if path:
                export_wafer_links(path, refs, raws, self.links, ref_hidden=ref_hidden, raw_hidden=raw_hidden)
                self._set_status(f"Exported {len(refs)} Ref and {len(raws)} Raw wafers · {path}")
        except (OSError, ValueError, csv.Error) as error:
            self._set_status(str(error))

    def import_links(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import wafer alignment", "", "Wafer alignment (*.csv *.xlsx)")
        if not path:
            return
        try:
            refs, raws = self._alignment_groups()
            ref_hidden = refs.keys() - self.ref_wafers.visible_keys()
            raw_hidden = raws.keys() - self.raw_wafers.visible_keys()
            plan = plan_wafer_import(path, refs, raws, current=self.links,
                                     ref_hidden=ref_hidden, raw_hidden=raw_hidden)
        except (OSError, ValueError, csv.Error) as error:
            self._set_status(str(error))
            QMessageBox.warning(self, "Invalid Wafer Alignment", f"{error}\n\nNo changes have been applied.")
            return
        removed = len(self.links.items() - plan.links.items())
        added = len(plan.links.items() - self.links.items())
        skipped = plan.skipped + len(plan.protected_rows)
        partial = skipped or plan.ref_count != len(refs) or plan.raw_count != len(raws)
        summary = (f"Ref     {plan.ref_count:,} in file / {len(refs):,} in alignment\n"
                   f"Raw    {plan.raw_count:,} in file / {len(raws):,} in alignment\n"
                   f"Skipped {plan.skipped:,} rows with unknown wafers.")
        if plan.protected_rows:
            numbers = ", ".join(map(str, plan.protected_rows))
            summary += f"\nSkipped rows {numbers} to keep existing links with missing partners."
        filters_changed = ref_hidden != plan.ref_hidden or raw_hidden != plan.raw_hidden
        if partial or removed:
            action = f"Add {added:,} links and remove {removed:,}." if added or removed else "No links will change."
            message = (f"{summary}\n\n{action}\n"
                       f"Filtered after import: {len(plan.ref_hidden):,} Ref and {len(plan.raw_hidden):,} Raw.\n"
                       "Links outside the matched rows will be kept.\n\nApply this alignment?")
            if QMessageBox.question(self, "Import wafer alignment", message,
                                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                self._set_status("Import cancelled. No changes applied.")
                return

        for sheet, groups, before, after in ((self.ref, refs, ref_hidden, plan.ref_hidden),
                                             (self.raw, raws, raw_hidden, plan.raw_hidden)):
            if before != after:
                sheet.wafer_filter = {"values": [wafer_label(k) for k in groups if k not in after]} if after else {}
        if removed or added:
            self._dataset.links = plan.links
            self._invalidate()
        elif filters_changed:
            self._filter_lists()
            self._show_filtered_results()
            self.alignment_changed.emit()
        self._set_status(f"Added {added:,} · Removed {removed:,} · Skipped {skipped:,} rows · "
                         f"{len(plan.links):,} pairs total", f"{summary}\n{path}")

    def _invalidate(self):
        self._filter_lists()
        self._dataset.results = []
        self.results = []
        self.trend_page.clear()
        self.alignment_changed.emit()

    def _tables_changed(self):
        if self._rebuilding: return
        self._rebuild_wafer_lists((self.ref_wafers.keys(), self.raw_wafers.keys()))
        self._invalidate()

    def reference_data(self):
        return aligned_reference_data(
            self.ref.frame(), self.raw.frame(), self.raw.columns(), self.results,
            self.ref.source_rows, self.raw.source_rows,
            filtered=bool(self.ref.wafer_filter or self.raw.wafer_filter),
        )

    def _rebuild_wafer_lists(self, previous):
        try:
            groups = [wafer_groups(sheet.frame(),sheet.columns()) for sheet in (self.ref,self.raw)]
            size = max(map(len,groups))
            self._rebuilding = True
            for widget, sheet, group, old in zip((self.ref_wafers,self.raw_wafers),(self.ref,self.raw),groups,previous):
                order = [key for key in old if key is None or key in group]
                order += [key for key in group if key not in order]
                order = order[:size] if all(key in order[:size] for key in group) else list(group)
                order += [None] * (size - len(order))
                widget.order = order
                widget.display_order()
            self._dataset.links = {r:d for r,d in self.links.items() if r in groups[0] and d in groups[1]}
            self._set_status()
        except ValueError as error: self._set_status(str(error))
        finally: self._rebuilding = False
        self._filter_lists()

    def _order_changed(self, widget, moved):
        if self._rebuilding: return
        sheet = self.ref if widget is self.ref_wafers else self.raw
        try:
            sheet.reorder(wafer_row_order(sheet.frame(),sheet.columns(),[key for key in widget.keys() if key is not None]))
            self._invalidate()
            self._set_status()
            index = widget.visible_keys().index(moved) if moved is not None else -1
            other = self.raw_wafers if widget is self.ref_wafers else self.ref_wafers
            visible = other.visible_keys()
            target = visible[index] if 0 <= index < len(visible) else None
            if moved and target:
                self.set_link(moved,target) if widget is self.ref_wafers else self.set_link(target,moved)
        except ValueError as error: self._set_status(str(error))
        self.canvas.update()

    def set_link(self, ref, raw):
        if raw in self.links.values() and self.links.get(ref) != raw:
            raise ValueError('Raw wafer is already linked. Unlink it first; links must be one-to-one.')
        self.links[ref] = raw
        self._invalidate(); self.canvas.update()
        self._set_status()

    def link_selected(self):
        try:
            a,b = self.ref_wafers.currentItem(),self.raw_wafers.currentItem()
            if a and b and a.data(Qt.ItemDataRole.UserRole) and b.data(Qt.ItemDataRole.UserRole): self.set_link(a.data(Qt.ItemDataRole.UserRole),b.data(Qt.ItemDataRole.UserRole))
        except ValueError as error: self._set_status(str(error))

    def link_aligned(self):
        refs, raws = self.ref_wafers.visible_keys(), self.raw_wafers.visible_keys()
        pairs = {a: b for a, b in zip(refs, raws) if a and b}
        if not pairs:
            self._set_status("No visible wafer pairs to link.")
            return
        if self.ref.wafer_filter or self.raw.wafer_filter:
            visible_refs, visible_raws = set(refs), set(raws)
            remaining = {a: b for a, b in self.links.items() if a not in visible_refs or b not in visible_raws}
            if remaining.keys() & pairs.keys() or set(remaining.values()) & set(pairs.values()):
                self._set_status("A visible wafer has a hidden partner. Clear filters or unlink it first.")
                return
            pairs.update(remaining)
        self._dataset.links = pairs
        self._invalidate(); self.canvas.update(); self._set_status()

    def unlink_selected(self):
        item = self.ref_wafers.currentItem()
        if item: self.links.pop(item.data(Qt.ItemDataRole.UserRole),None)
        self._invalidate(); self.canvas.update()
        self._set_status()

    def clear_links(self):
        self.links.clear(); self._invalidate(); self.canvas.update()
        self._set_status()

    def apply_sort(self):
        try:
            primary = self.primary.currentData()
            directions = (self.x_order.currentData(), self.y_order.currentData())
            if primary == 'y':
                directions = directions[::-1]
            orders = [coordinate_row_order(sheet.frame(), sheet.columns(), self.sort_basis.currentData(),
                                           primary, directions) for sheet in (self.ref, self.raw)]
            for sheet,order in zip((self.ref,self.raw),orders): sheet.reorder(order)
            self._invalidate(); self._set_status()
        except ValueError as error: self._set_status(str(error)); self._invalidate()

    def recover_sort(self):
        for widget in (self.ref_wafers, self.raw_wafers):
            widget.sort_by.setCurrentIndex(0)
        changed = False
        for sheet in (self.ref, self.raw):
            order = sorted(range(len(sheet.source_rows)), key=sheet.source_rows.__getitem__)
            if order != list(range(len(order))):
                sheet.reorder(order)
                changed = True
        self._set_status()
        if changed:
            self._rebuild_wafer_lists(((), ()))
            self._invalidate()

    def apply_raw_order(self):
        self._apply_linked_order(self.ref, self.raw, self.links)

    def apply_ref_order(self):
        self._apply_linked_order(self.raw, self.ref, {raw: ref for ref, raw in self.links.items()})

    def _apply_linked_order(self, target, anchor, links):
        anchor_order = sorted(range(len(anchor.source_rows)), key=anchor.source_rows.__getitem__)
        try:
            order, keys = linked_row_order(target.frame(), anchor.frame(), target.columns(), anchor.columns(), links,
                                           anchor_order=anchor_order)
        except ValueError as error:
            self._set_status(str(error))
            return
        changed = False
        for sheet, rows in ((anchor, anchor_order), (target, order)):
            if rows != list(range(len(rows))):
                sheet.reorder(rows)
                changed = True
        widget = self.ref_wafers if target is self.ref else self.raw_wafers
        list_changed = keys != [key for key in widget.keys() if key is not None]
        self._set_status()
        if changed or list_changed:
            self._rebuild_wafer_lists(((), ()))
            self._invalidate()

    def draw(self):
        try:
            if not self.links: raise ValueError('Link at least one Ref/Raw wafer pair first.')
            notes = []
            self._dataset.results = coordinate_bias(self.ref.frame(),self.raw.frame(),self.ref.columns(),self.raw.columns(),
                self.links, ref_source_rows=self.ref.source_rows, raw_source_rows=self.raw.source_rows, notes=notes)
            if not self._dataset.results:
                raise ValueError(notes[0] if notes else 'No aligned wafer points to plot.')
            self.trend_page.source_output = self._dataset.path
            self._show_filtered_results()
            if not self.results:
                self._set_status("No linked wafer pairs match the wafer filters.")
                self.alignment_changed.emit()
                return
            if notes:
                self._set_status(f'{len(notes)} alignment notes (hover for details)', '\n'.join(notes))
            else:
                self._set_status()
            self.alignment_changed.emit()
            self.plotted.emit()
        except ValueError as error:
            self._invalidate()
            self._set_status(str(error))


class CoordinateTrendPage(QWidget):
    def __init__(self, *, set_point_checks=None, point_records=None):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10,12,10,10)
        layout.setSpacing(10)
        tools = QHBoxLayout()
        tools.addWidget(QLabel('Ref output'))
        self.output_picker = ScrollSafeComboBox()
        self.output_picker.setMinimumWidth(220)
        self.output_picker.setSizeAdjustPolicy(ScrollSafeComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        tools.addWidget(self.output_picker, 1)
        tools.addWidget(QLabel('Columns', objectName='muted'))
        self.columns = ScrollSafeComboBox()
        self.columns.addItems(['1','2','3'])
        self.columns.setCurrentText('3')
        self.columns.setFixedWidth(60)
        self.columns.currentIndexChanged.connect(self.relayout)
        tools.addWidget(self.columns)
        self._results = []
        self._plot_pending = False
        self._checked_positions = None
        self.order_buttons = {}
        self._order = 'sorted'
        for order, title in (('raw', 'Raw order'), ('ref', 'Ref order'), ('sorted', 'XY sort order')):
            control = QPushButton(title)
            control.setCheckable(True)
            control.setChecked(order == self._order)
            control.setEnabled(False)
            control.clicked.connect(lambda _checked, value=order: self.set_order(value))
            self.order_buttons[order] = control
            tools.addWidget(control)
        self.die_map_button = QPushButton("Die Map")
        self.die_map_button.setEnabled(False)
        self.die_map_button.clicked.connect(self.open_die_map)
        tools.addWidget(self.die_map_button)
        self._die_map = None
        self.data_point_edits = None
        self._set_point_checks = set_point_checks
        self._point_records = point_records
        tools.addStretch()
        self.summary = QLabel('0 linked wafers', objectName='accent')
        tools.addWidget(self.summary)
        layout.addLayout(tools)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.viewport().installEventFilter(self)
        layout.addWidget(self.scroll,1)
        self.plots = []
        self.panels = []

    def clear(self):
        self._results = []
        self._plot_pending = False
        self._discard_die_map()
        self.die_map_button.setEnabled(False)
        if self.data_point_edits is not None:
            self.data_point_edits.reset()
        for control in self.order_buttons.values():
            control.setEnabled(False)
        self._clear_plots()

    def _clear_plots(self):
        old = self.scroll.takeWidget()
        if old is not None:
            # Release legend labels from their Qt layout while their Python
            # wrappers are still owned by the live plots.
            for plot in self.plots:
                plot.getPlotItem().legend.clear()
            old.deleteLater()
        self.plots = []
        self.panels = []
        self.summary.setText('0 linked wafers')

    def closeEvent(self, event):
        self._discard_die_map()
        self._clear_plots()
        super().closeEvent(event)

    def relayout(self):
        # Reparent existing panels: column changes do not recreate curves or reset zoom.
        old = self.scroll.takeWidget()
        content = QWidget()
        content.installEventFilter(self)
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        grid.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        columns = int(self.columns.currentText())
        for index, panel in enumerate(self.panels):
            grid.addWidget(panel, *divmod(index, columns))
        self._size_panels()
        self.scroll.setWidget(content)
        if old is not None:
            old.deleteLater()

    def _size_panels(self):
        width = max(280, min(640, (self.scroll.viewport().width() - 12) // 3))
        for panel in self.panels:
            panel.setFixedSize(width, 350)

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.scroll.viewport() and kind == QEvent.Type.Resize:
            self._size_panels()
        elif (kind == QEvent.Type.MouseButtonPress
              and watched in (self.scroll.viewport(), self.scroll.widget())
              and event.button() == Qt.MouseButton.LeftButton
              and event.modifiers() == Qt.KeyboardModifier.NoModifier
              and watched.childAt(event.position().toPoint()) is None
              and self.data_point_edits is not None):
            self.data_point_edits.clear_highlight()
        return super().eventFilter(watched, event)

    def reset_views(self):
        for plot in self.plots:
            plot.getViewBox().autoRange()

    def show_results(self, results, *, defer=False):
        if results is not self._results:
            self._discard_die_map()
            if self.data_point_edits is not None:
                self.data_point_edits.reset()
        self._results = results
        self._checked_positions = None
        self.die_map_button.setEnabled(any(
            f"Ref X ({frame.attrs.get('unit', 'mm')})" in frame for _, _, frame in results
        ))
        for order, control in self.order_buttons.items():
            control.setChecked(order == self._order)
            control.setEnabled(bool(results))
        if defer and results:
            self._clear_plots()
            self._plot_pending = True
            self.summary.setText(f'{len(results)} linked wafers')
        else:
            self.set_order(self._order)

    def showEvent(self, event):
        super().showEvent(event)
        if self._plot_pending:
            self.set_order(self._order)

    def source_row_positions(self):
        return {row: index for index, row in enumerate(sorted({
            row for _, _, frame in self._results for row in frame.get("Raw source row", ())
        }))}

    def refresh_point_checks(self, allowed):
        allowed = set(allowed)
        if allowed == self._checked_positions:
            return
        self._checked_positions = allowed
        for plot in self.plots:
            for curve in plot.listDataItems():
                if hasattr(curve, "_xy_bias_points"):
                    self._update_bias_curve(plot, curve)
            plot.point_selection.update_highlight()
        if self._die_map is not None:
            self._die_map.set_checked_rows(allowed)

    def _update_bias_curve(self, plot, curve):
        x, y, rows = curve._xy_bias_points
        plot.point_selection.prepare_item_update(curve)
        if self._checked_positions is None:
            indexes = np.arange(len(rows))
        else:
            indexes = [index for index, row in enumerate(rows) if row in self._checked_positions]
        curve.setData(x=x[indexes], y=y[indexes])
        plot.set_point_rows(curve.scatter, tuple(rows[index] for index in indexes))

    def _discard_die_map(self):
        if self._die_map is not None:
            self._die_map.close()
            self._die_map.deleteLater()
            self._die_map = None

    def _ensure_point_edits(self):
        if self.data_point_edits is None and self._set_point_checks is not None:
            from .plotting.selection import DataPointEdits

            self.data_point_edits = DataPointEdits(self._set_point_checks, records=self._point_records)
        return self.data_point_edits

    def open_die_map(self):
        if not self.die_map_button.isEnabled():
            return
        if self._die_map is None:
            from .reference_die_map import AlignmentDieMap

            self._die_map = AlignmentDieMap(self._results, self.source_row_positions(), self,
                                            data_point_edits=self._ensure_point_edits())
            self._die_map.set_checked_rows(self._checked_positions)
        self._die_map.show()
        self._die_map.raise_()

    def set_order(self, order):
        self._plot_pending = False
        self._order = order
        for value, control in self.order_buttons.items():
            control.setChecked(value == order)
        self._clear_plots()
        source = {'raw': 'Raw source row', 'ref': 'Ref source row'}.get(order)
        results = self._results
        if not results:
            return
        import pyqtgraph as pg

        from .plotting import InteractivePlotWidget, PlotPanel, place_legend_above_frame
        from .spectra_plots import DecimalAxisItem
        self._ensure_point_edits()

        ordinals = self.source_row_positions()
        if source:
            results = sorted(results, key=lambda result: result[2][source].min())
        for ref,raw,frame in results:
            if source:
                frame = frame.sort_values(source, kind='stable')
            unit = frame.attrs.get('unit','mm')
            plot = InteractivePlotWidget(background='white', axisItems={'left':DecimalAxisItem('left'), 'bottom':DecimalAxisItem('bottom')})
            plot.point_selection.set_data(
                self.data_point_edits, ("XY Bias", ref, raw),
            )
            for name in ('left','bottom'):
                axis = plot.getAxis(name)
                axis.enableAutoSIPrefix(False)
                axis.setPen('#555555'); axis.setTextPen('#333333')
            plot.setMinimumSize(0,280)
            title = ' · '.join(part for part in raw if part) or 'Raw Data'
            heading = QLabel(f'<b>{escape(title)}</b>')
            heading.setStyleSheet('color: #20242a; padding: 6px;')
            heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
            heading.setToolTip(title)
            plot.setToolTip('Left-drag to select · Ctrl+Shift+left-drag to add · Ctrl+left-drag to zoom\nDouble-click to remove · Shift+double-click to uncheck')
            order_label = self.order_buttons[order].text()
            plot.setLabel('left',f'Bias ({unit})',color='#30343b'); plot.setLabel('bottom',f'Paired point ({order_label})',color='#30343b')
            plot.showGrid(x=False,y=True,alpha=.18); plot.addLegend(offset=None,labelTextColor='#333333')
            point = range(1, len(frame) + 1)
            style = dict(cache_solid=True, antialias=True, broadcast_uniform_symbols=True)
            x_curve = plot.plot(point,frame[f'Bias X ({unit})'].to_numpy(),pen=pg.mkPen('#0072B2',width=2),symbol='o',symbolSize=4,symbolPen='#0072B2',symbolBrush='#0072B2',name='X: Raw − Ref', **style)
            y_curve = plot.plot(point,frame[f'Bias Y ({unit})'].to_numpy(),pen=pg.mkPen('#D55E00',width=2),symbol='t',symbolSize=4,symbolPen='#D55E00',symbolBrush='#D55E00',name='Y: Raw − Ref', **style)
            if "Raw source row" in frame:
                rows = [ordinals[row] for row in frame["Raw source row"]]
                for curve in (x_curve, y_curve):
                    curve._xy_bias_points = (curve.xData.copy(), curve.yData.copy(), rows)
                    self._update_bias_curve(plot, curve)
                plot.point_selection.update_preview()
            plot.addItem(pg.InfiniteLine(pos=0,angle=0,pen=pg.mkPen('#888888',style=Qt.PenStyle.DashLine)))
            place_legend_above_frame(plot)
            plot.getPlotItem().layout.setRowFixedHeight(0,28)
            self.panels.append(PlotPanel(heading,plot))
            self.plots.append(plot)
        unit = results[0][2].attrs.get('unit','mm') if results else ''
        self.summary.setText(f'{len(self.plots)} linked wafers · Bias = Raw − Ref ({unit})')
        self.relayout()
