"""Choose visible report sheets and preview export chart sizing."""
from collections import defaultdict

from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QPainter, QPixmap, QTransform
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                            QGraphicsScene, QGraphicsView, QGridLayout,
                            QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                            QPushButton, QSpinBox, QVBoxLayout, QWidget)

from .excel_export import CHART_HORIZONTAL_GAP_CM, CHART_VERTICAL_GAP_CM, EXCEL_SCREEN_DPI


class PreviewPanel(QWidget):
    vertical_wheel = pyqtSignal(int)
    zoom_wheel = pyqtSignal(int)
    PIXELS_PER_CM = EXCEL_SCREEN_DPI / 2.54

    def __init__(self, chart, width_cm=None):
        super().__init__()
        self.chart = chart
        self.view = None
        self.plot_data = None
        self.loaded = False
        self.layout_scale = 1.
        self.width_cm = width_cm if chart.resizable and width_cm is not None else chart.width_hint_cm
        self._resize_to_chart()
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.placeholder = QLabel(chart.label)
        self.placeholder.setTextFormat(Qt.TextFormat.PlainText)
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.content.addWidget(self.placeholder)

    def _resize_to_chart(self):
        pixels_per_cm = self.PIXELS_PER_CM * self.layout_scale
        self.setFixedSize(max(1, round(self.width_cm * pixels_per_cm)),
                          max(1, round(self.chart.height_cm * pixels_per_cm)))

    def set_layout_scale(self, scale):
        if scale == self.layout_scale:
            return
        from .export_figure_view import scaled_preview_font

        self.layout_scale = scale
        self._resize_to_chart()
        self.placeholder.setFont(scaled_preview_font(self.font(), scale))
        if self.plot_data is not None:
            self.view.show_chart(self.plot_data, layout_scale=scale)

    def load(self, width_cm):
        from .export_figure_view import ExportFigureView

        self.loaded = True
        try:
            data = self.chart.render(width_cm if self.chart.resizable else None)
            if data is None:
                self.placeholder.setText('No data to preview for this chart.')
                return
            if isinstance(data, bytes):
                pixmap = QPixmap()
                if not pixmap.loadFromData(data):
                    self.placeholder.setText('No image to preview for this chart.')
                    return
                view = QLabel()
                view.setScaledContents(True)
                view.setPixmap(pixmap)
                self.width_cm = self.chart.height_cm * pixmap.width() / pixmap.height()
            else:
                self.width_cm = data['width_cm']
                self.plot_data = data
                view = ExportFigureView(sheet_canvas=True)
                view.vertical_wheel.connect(self.vertical_wheel)
                view.zoom_wheel.connect(self.zoom_wheel)
                self.view = view
                self.content.addWidget(view, 1)
                view.show_chart(data, layout_scale=self.layout_scale)
            if self.view is None:
                self.view = view
                self.content.addWidget(view, 1)
            self.placeholder.hide()
            self._resize_to_chart()
            self.setToolTip(f'{self.chart.label} · {self.width_cm:.1f} × {self.chart.height_cm:.1f} cm')
        except Exception as error:
            self.unload()
            self.loaded = True
            self.placeholder.setText(f'Preview unavailable: {error}')

    def unload(self):
        if self.view is not None:
            if hasattr(self.view, 'clear'):
                self.view.clear()
            self.content.removeWidget(self.view)
            self.view.hide()
            self.view.deleteLater()
            self.view = None
        self.plot_data = None
        self.loaded = False
        self.placeholder.setText(self.chart.label)
        self.placeholder.show()


class SheetPreview(QGraphicsView):
    """Lay out a sheet immediately and instantiate charts near its viewport."""
    MAX_CANVAS_PX = 30000

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(Qt.GlobalColor.white)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self._page = None
        self.panels = []
        self.setToolTip('Hold Ctrl and use the mouse wheel to zoom the sheet.')
        self.width_cm = None
        self.load_timer = QTimer(self, singleShot=True, interval=20)
        self.load_timer.timeout.connect(self.load_next_visible)
        self.verticalScrollBar().valueChanged.connect(self.queue_load)

    def set_charts(self, charts, width_cm, *, keep_scroll=False):
        bars = self.horizontalScrollBar(), self.verticalScrollBar()
        scroll = tuple(bar.value() if keep_scroll else 0 for bar in bars)
        if not keep_scroll:
            self.resetTransform()
        self.clear()
        self.width_cm = width_cm
        page = QWidget()
        page.setObjectName('exportSheetCanvas')
        page.setStyleSheet('#exportSheetCanvas {background: white;} QLabel {color: #334155;}')
        layout = QGridLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.setHorizontalSpacing(round(CHART_HORIZONTAL_GAP_CM * PreviewPanel.PIXELS_PER_CM))
        layout.setVerticalSpacing(round(CHART_VERTICAL_GAP_CM * PreviewPanel.PIXELS_PER_CM))
        if not charts:
            layout.addWidget(QLabel('No charts to preview for this sheet.'))
        stacks = defaultdict(list)
        for chart in charts:
            panel = PreviewPanel(chart, width_cm)
            panel.vertical_wheel.connect(self._scroll_sheet)
            panel.zoom_wheel.connect(self._zoom_sheet)
            self.panels.append(panel)
            stacks[chart.row, chart.column].append(panel)
        columns = {column: index for index, column in enumerate(sorted({key[1] for key in stacks}))}
        for (row, column), panels in stacks.items():
            stack = QVBoxLayout()
            stack.setSpacing(layout.verticalSpacing())
            for panel in panels:
                stack.addWidget(panel, alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            stack.addStretch()
            layout.addLayout(stack, row, columns[column])
        self._page = page
        self.scene().addWidget(page)
        self._layout_page()
        for bar, value in zip(bars, scroll):
            bar.setValue(value)
        self.queue_load()

    def widget(self):
        return self._page

    def _layout_page(self):
        columns, stacks, rows = {}, {}, {}
        for panel in self.panels:
            row, column = panel.chart.row, panel.chart.column
            columns[column] = max(columns.get(column, 0), panel.width_cm)
            key = row, column
            stacks[key] = stacks.get(key, -CHART_VERTICAL_GAP_CM) + panel.chart.height_cm + CHART_VERTICAL_GAP_CM
        for (row, _column), height in stacks.items():
            rows[row] = max(rows.get(row, 0), height)
        width = sum(columns.values()) + max(0, len(columns) - 1) * CHART_HORIZONTAL_GAP_CM
        height = sum(rows.values()) + max(0, len(rows) - 1) * CHART_VERTICAL_GAP_CM
        # Qt's raster backend clips coordinates outside its signed-short range.
        # Use a smaller base canvas for very large sheets, then zoom that canvas.
        scale = min(1., self.MAX_CANVAS_PX / (max(1., width, height) * PreviewPanel.PIXELS_PER_CM))
        layout = self._page.layout()
        if self.panels and self.panels[0].layout_scale != scale:
            for panel in self.panels:
                panel.set_layout_scale(scale)
            layout.setHorizontalSpacing(round(CHART_HORIZONTAL_GAP_CM * PreviewPanel.PIXELS_PER_CM * scale))
            layout.setVerticalSpacing(round(CHART_VERTICAL_GAP_CM * PreviewPanel.PIXELS_PER_CM * scale))
            for index in range(layout.count()):
                stack = layout.itemAt(index).layout()
                if stack is not None:
                    stack.setSpacing(layout.verticalSpacing())
        layout.invalidate()
        self._page.resize(layout.sizeHint().expandedTo(layout.minimumSize()))
        layout.activate()
        self.setSceneRect(QRectF(self._page.rect()))

    def clear(self):
        self.load_timer.stop()
        for panel in self.panels:
            panel.unload()
        self.panels = []
        self._page = None
        self.scene().clear()

    def queue_load(self):
        if not self.load_timer.isActive():
            self.load_timer.start()

    def _scroll_sheet(self, delta):
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() - delta)

    def _zoom_sheet(self, delta, anchor=None):
        anchor = self.viewport().rect().center() if anchor is None else anchor
        fixed_point = self.mapToScene(anchor)
        zoom = min(4., max(.25, self.transform().m11() * 1.2 ** (delta / 120)))
        self.setTransform(QTransform.fromScale(zoom, zoom))
        offset = self.mapFromScene(fixed_point) - anchor
        for bar, value in ((self.horizontalScrollBar(), offset.x()), (self.verticalScrollBar(), offset.y())):
            bar.setValue(bar.value() + value)
        self.queue_load()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._zoom_sheet(event.angleDelta().y(), event.position().toPoint())
            event.accept()
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.queue_load()

    def load_next_visible(self):
        if not self.panels:
            return
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        height = max(1., visible.height())
        top = visible.top()
        pending = []
        for panel in self.panels:
            start = panel.mapTo(self.widget(), QPoint()).y()
            end = start + panel.height()
            if start < top + height + 80 and end > top - 80 and not panel.loaded:
                pending.append((start, panel))
            elif panel.loaded and (end < top - 2 * height or start > top + 3 * height):
                panel.unload()
        if pending:
            panel = min(pending, key=lambda entry: entry[0])[1]
            panel.load(self.width_cm)
            self._layout_page()
            self.queue_load()


class ExportSheetDialog(QDialog):
    def __init__(self, names, parent=None, *, charts=None, bias_percent=None,
                 pending_sheets=(), load_sheet=None, may_have_pictures=False,
                 title=None, prompt=None, show_excel_axis_option=False, tem_excel=False, fullmap_sheets=()):
        super().__init__(parent)
        has_preview = bool(charts or pending_sheets)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setWindowTitle(title or ('Export Preview' if has_preview else 'Select output sheets'))
        self.resize(1080 if has_preview else 540, 540 if has_preview else 480)
        layout = QVBoxLayout(self)
        if prompt:
            label = QLabel(prompt)
            label.setWordWrap(True)
            layout.addWidget(label)
        if bias_percent is not None:
            self.bias_percent = QCheckBox('Bias %')
            self.bias_percent.setToolTip('Include Bias % plots on all Match sheets.')
            self.bias_percent.setChecked(bias_percent)
            layout.addWidget(self.bias_percent, alignment=Qt.AlignmentFlag.AlignLeft)
        self.excel_axis_option = None
        if show_excel_axis_option:
            self.excel_axis_option = QCheckBox('Use Excel automatic axis scaling')
            self.excel_axis_option.setToolTip(
                'Let Excel set value-axis bounds and tick intervals, and use Text for tick labels. '
                'The preview uses the original axes.')
            layout.addWidget(self.excel_axis_option, alignment=Qt.AlignmentFlag.AlignLeft)
        self.tem_options = {}
        self.fullmap_sheets = set(fullmap_sheets)
        if getattr(getattr(parent, "tem", None), "active", False) and self.fullmap_sheets:
            for k, label in (("fullmap_radius", "FullMap · Radius"), ("fullmap_trend", "FullMap · Trend")):
                self.tem_options[k] = QCheckBox(label)
                layout.addWidget(self.tem_options[k])
                self.tem_options[k].toggled.connect(self._refresh_fullmap)
        body = QHBoxLayout()
        layout.addLayout(body, 1)
        sheet_panel = QVBoxLayout()
        body.addLayout(sheet_panel, 1)
        self.sheets = QListWidget()
        if tem_excel:
            checked = self.fullmap_sheets | {"TEM Measurement", "TEM Summary",
                                            "Match Original (W Card)", "TEM Radius (W Card)"}
        else:
            checked = set(names) - {"TEM Measurement", "TEM Summary", "TEM Plot"}
        for name in names:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in checked else Qt.CheckState.Unchecked)
            self.sheets.addItem(item)
        sheet_panel.addWidget(self.sheets)
        tools = QHBoxLayout()
        for text, state in (('All', Qt.CheckState.Checked), ('None', Qt.CheckState.Unchecked)):
            button = QPushButton(text)
            button.clicked.connect(lambda _checked=False, value=state: self.set_all(value))
            tools.addWidget(button)
        tools.addStretch()
        sheet_panel.addLayout(tools)
        self.charts_by_sheet = dict(charts or {})
        self.pending_sheets = set(pending_sheets)
        self.load_sheet = load_sheet
        self.may_have_pictures = may_have_pictures
        if has_preview:
            self.add_preview(body)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Export')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.sheets.itemChanged.connect(self.update_accept)
        layout.addWidget(self.buttons)
        self.update_accept()

    def add_preview(self, body):
        from .excel_export import TREND_WIDTH_CM
        panel = QVBoxLayout()
        body.addLayout(panel, 3)
        sizing = QHBoxLayout()
        if self.pending_sheets or any(chart.resizable for charts in self.charts_by_sheet.values() for chart in charts):
            self.custom_width = QCheckBox('Custom Trend / Bias width')
            self.custom_width.setToolTip('Use each chart’s Excel export width when unchecked.')
            self.width_cm = QSpinBox()
            self.width_cm.setAccessibleName('Trend and Bias width in centimeters')
            self.width_cm.setRange(18, 3000)
            self.width_cm.setSuffix(' cm')
            self.width_cm.setValue(TREND_WIDTH_CM)
            self.width_cm.setEnabled(False)
            self.custom_width.toggled.connect(self.width_cm.setEnabled)
            self.custom_width.toggled.connect(self.queue_preview)
            self.width_cm.valueChanged.connect(self.queue_preview)
            sizing.addWidget(self.custom_width)
            sizing.addWidget(self.width_cm)
        if self.may_have_pictures or any(chart.is_picture for charts in self.charts_by_sheet.values() for chart in charts):
            self.image_dpi = QComboBox()
            self.image_dpi.addItem('Use plot settings', None)
            for dpi in (150, 300, 600):
                self.image_dpi.addItem(f'{dpi} DPI', dpi)
            sizing.addWidget(QLabel('Map / Radius DPI'))
            sizing.addWidget(self.image_dpi)
        if sizing.count():
            sizing.addStretch()
            panel.addLayout(sizing)
        self.sheet_preview = SheetPreview()
        panel.addWidget(self.sheet_preview, 1)
        self.preview_status = QLabel()
        self.preview_status.setWordWrap(True)
        self.preview_status.hide()
        panel.addWidget(self.preview_status)
        self.finished.connect(self.sheet_preview.clear)
        self.preview_timer = QTimer(self, singleShot=True, interval=160)
        self.preview_timer.timeout.connect(self.refresh_preview)
        self.sheets.currentTextChanged.connect(lambda: self.refresh_preview(keep_scroll=False))
        if hasattr(self, 'bias_percent'):
            self.bias_percent.toggled.connect(self._refresh_match_preview)
        self.sheets.setCurrentRow(0)

    def queue_preview(self):
        self.preview_timer.start()

    def _refresh_fullmap(self):
        self.parent().tem_export_options = {k: v.isChecked() for k, v in self.tem_options.items()}
        if self.load_sheet is not None and hasattr(self, "preview_timer"):
            self.pending_sheets.update(self.fullmap_sheets)
            self.queue_preview()

    def _refresh_match_preview(self):
        item = self.sheets.currentItem()
        if item is not None and any(chart.bias_percent for chart in self.charts_by_sheet.get(item.text(), ())):
            self.refresh_preview()

    def refresh_preview(self, *, keep_scroll=True):
        self.preview_timer.stop()
        item = self.sheets.currentItem()
        name = item.text() if item else None
        self.preview_status.hide()
        if name in self.pending_sheets:
            try:
                self.pending_sheets.remove(name)
                self.charts_by_sheet[name] = self.load_sheet(name)
            except Exception as error:
                self.preview_status.setText(f'Unable to load preview for {name}. {error}')
                self.preview_status.show()
        charts = self.charts_by_sheet.get(name, ())
        charts = [chart for chart in charts if not chart.bias_percent or self.include_bias_percent()]
        self.sheet_preview.set_charts(charts, self.trend_width(), keep_scroll=keep_scroll)

    def trend_width(self):
        if hasattr(self, 'custom_width') and self.custom_width.isChecked():
            return self.width_cm.value()
        return None

    def include_bias_percent(self):
        return self.bias_percent.isChecked() if hasattr(self, 'bias_percent') else None

    def use_excel_auto_axes(self):
        return self.excel_axis_option is not None and self.excel_axis_option.isChecked()

    def selected_sheets(self):
        return [self.sheets.item(i).text() for i in range(self.sheets.count())
                if self.sheets.item(i).checkState() == Qt.CheckState.Checked]

    def set_all(self, state):
        for i in range(self.sheets.count()):
            self.sheets.item(i).setCheckState(state)

    def update_accept(self):
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.selected_sheets()))


def choose_export_sheets(parent, names, **preview):
    dialog = ExportSheetDialog(names, parent, **preview)
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if dialog.tem_options:
                parent.tem_export_options = {k: v.isChecked() for k, v in dialog.tem_options.items()}
            dpi = dialog.image_dpi.currentData() if hasattr(dialog, 'image_dpi') else None
            return (dialog.selected_sheets(), dialog.trend_width(), dialog.include_bias_percent(), dpi,
                    dialog.use_excel_auto_axes())
        return None
    finally:
        dialog.deleteLater()
