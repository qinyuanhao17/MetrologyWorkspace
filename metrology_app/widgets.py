"""Small widgets shared by more than one workspace."""

from PyQt6.QtCore import QEvent, QLocale, QObject, QPointF, QSignalBlocker, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QTextCursor, QWheelEvent
from PyQt6.QtWidgets import (
    QAbstractScrollArea, QApplication, QComboBox, QListWidget, QPlainTextEdit, QStyle,
    QBoxLayout, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSizePolicy, QSplitter, QStyleOption, QStyleOptionButton,
    QStyleOptionComboBox, QStylePainter, QVBoxLayout, QWidget,
)


def _selection_history_icon(forward):
    pixmap = QPixmap(40, 40)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if forward:
        painter.translate(20, 0)
        painter.scale(-1, 1)
    painter.setPen(QPen(QColor("#737880"), 1.8))
    path = QPainterPath()
    path.moveTo(4, 8)
    path.cubicTo(9, 3, 17, 5, 17, 11)
    path.cubicTo(17, 15, 13, 17, 10, 16)
    path.moveTo(4, 3)
    path.lineTo(4, 8)
    path.lineTo(9, 8)
    painter.drawPath(path)
    painter.end()
    return QIcon(pixmap)


def selection_history_button(forward, label, *, tooltip=None):
    button = QPushButton(objectName="subtle")
    button.setIcon(_selection_history_icon(forward))
    button.setFixedSize(32, 32)
    button.setAutoDefault(False)
    button.setAccessibleName(label)
    button.setToolTip(tooltip or label)
    return button


class ScriptEditor(QPlainTextEdit):
    """Edit scripts and load previously applied versions for review."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._versions = []
        self._applied_index = self._preview_index = 0
        self._history_buttons = ()
        self.applying = False
        self.undoAvailable.connect(self._update_history_buttons)
        self.redoAvailable.connect(self._update_history_buttons)

    def sync_script(self, text, *, discard=False):
        if not discard:
            if self._versions and self._versions[self._applied_index] == text:
                return True
            if self.document().isModified() or self._preview_index != self._applied_index:
                return False
        self._versions = [] if text is None else [text]
        self._applied_index = self._preview_index = 0
        self._show_script(text or "")
        return True

    def apply_script(self, export_script, import_script):
        def snapshot():
            try:
                return export_script()
            except ValueError:
                # A valid import can repair conflicting assignments that cannot be exported.
                return None

        requested = self.toPlainText()
        before = snapshot()
        self.applying = True
        try:
            import_script(requested)
            after = snapshot()
        finally:
            self.applying = False

        if before is None or after is None:
            self._versions = []
            self.sync_script(after, discard=True)
            return
        if not self._versions or before != self._versions[self._applied_index]:
            self._versions = [before]
            self._applied_index = self._preview_index = 0

        preview = self._versions[self._preview_index]
        if after == preview:
            self._applied_index = self._preview_index
        elif after != before:
            del self._versions[self._applied_index + 1:]
            self._versions.append(after)
            self._applied_index += 1
        self._preview_index = self._applied_index
        self._show_script(after)

    def _show_script(self, text):
        self.setPlainText(text)
        self._update_history_buttons()

    def _step_history(self, step):
        document = self.document()
        if step < 0 and document.isUndoAvailable():
            self.undo()
        elif step > 0 and document.isRedoAvailable():
            self.redo()
        else:
            index = self._preview_index + step
            if 0 <= index < len(self._versions):
                self._preview_index = index
                self._show_script(self._versions[index])

    def _update_history_buttons(self):
        if not self._history_buttons:
            return
        document = self.document()
        for button, step, text_edit, direction, version in (
            (self._history_buttons[0], -1, document.isUndoAvailable(), "Undo", "previous"),
            (self._history_buttons[1], 1, document.isRedoAvailable(), "Redo", "next"),
        ):
            has_version = 0 <= self._preview_index + step < len(self._versions)
            button.setEnabled(text_edit or has_version)
            if text_edit or not has_version:
                button.setToolTip(f"{direction} script edit")
            else:
                button.setToolTip(f"Load {version} script version. Click Apply Script to use it.")

    def paste_script(self):
        text = QApplication.clipboard().text()
        if text == self.toPlainText():
            return
        cursor = self.textCursor()
        cursor.beginEditBlock()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.insertText(text)
        cursor.endEditBlock()
        cursor.setPosition(0)
        self.setTextCursor(cursor)

    def add_history_buttons(self, layout):
        undo = selection_history_button(False, "Undo script")
        redo = selection_history_button(True, "Redo script")
        undo.clicked.connect(lambda: self._step_history(-1))
        redo.clicked.connect(lambda: self._step_history(1))
        self._history_buttons = (undo, redo)
        for button in self._history_buttons:
            layout.addWidget(button)
        self._update_history_buttons()
        return self._history_buttons


class TableToolbar(QFrame):
    """Keep related actions together, stacking the two sections in narrow windows."""
    def __init__(self):
        super().__init__(objectName="tableToolbar")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.sections = QHBoxLayout(self)
        self.sections.setContentsMargins(10, 8, 10, 8)
        self.sections.setSpacing(12)
        self.primary = QHBoxLayout()
        self.secondary = QHBoxLayout()
        self.primary.setSpacing(8)
        self.secondary.setSpacing(8)
        self.sections.addLayout(self.primary, 1)
        self.sections.addLayout(self.secondary)

    def minimumSizeHint(self):
        # A single-line layout must still let the window shrink to its wrapped width.
        size = super().minimumSizeHint()
        margins = self.sections.contentsMargins()
        section = max(self.primary.minimumSize().width(), self.secondary.minimumSize().width())
        size.setWidth(section + margins.left() + margins.right())
        return size

    def resizeEvent(self, event):
        super().resizeEvent(event)
        needed = self.primary.sizeHint().width() + self.secondary.sizeHint().width() + self.sections.spacing()
        stacked = not self.secondary.isEmpty() and self.sections.contentsRect().width() < needed
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        if direction != self.sections.direction():
            self.sections.setDirection(direction)
            self.updateGeometry()


def confirm_import_matches(parent, source, matched, current_heading, coverage, source_heading, skipped, note=""):
    buttons = QMessageBox.StandardButton
    unit = "row" if matched == 1 else "rows"
    message = (f"<b>Import {matched:,} matched {unit}?</b>"
               f"<p><b>{current_heading}</b><br>{coverage}</p>"
               f"<p><b>{source_heading}</b><br>{skipped}</p>{note}")
    box = QMessageBox(QMessageBox.Icon.Warning, f"Partial {source} import", message,
                      buttons.Ok | buttons.Cancel, parent)
    box.setTextFormat(Qt.TextFormat.RichText)
    box.button(buttons.Ok).setText("Continue Import")
    box.setDefaultButton(buttons.Cancel)
    return box.exec() == buttons.Ok


class ScriptPanel(QFrame):
    """Edit a script beside the table whose draft it controls."""
    def __init__(self, title, export_script, import_script):
        super().__init__(objectName="scriptPanel")
        self.title = title
        self.export_script = export_script
        self.import_script = import_script
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("{ }", objectName="scriptSymbol"))
        heading.addWidget(QLabel(title, objectName="scriptTitle"), 1)
        self.editor = ScriptEditor(objectName="scriptText")
        self.editor.setAccessibleName(title)
        self.undo_button, self.redo_button = self.editor.add_history_buttons(heading)
        layout.addLayout(heading)
        layout.addWidget(self.editor, 1)
        self.message = QLabel(objectName="hint")
        self.message.setWordWrap(True)
        self.message.hide()
        layout.addWidget(self.message)
        self.reload_button = QPushButton("Discard edits and reload from table")
        self.reload_button.setAutoDefault(False)
        self.reload_button.hide()
        self.reload_button.clicked.connect(lambda: self.refresh_script(discard=True))
        layout.addWidget(self.reload_button)
        actions = QHBoxLayout()
        self.copy_button = QPushButton("Copy")
        self.paste_button = QPushButton("Paste")
        self.apply_button = QPushButton("Apply Script", objectName="scriptApply")
        self.copy_button.setToolTip(f"Copy {title}")
        self.paste_button.setToolTip(f"Paste {title} from clipboard")
        self.apply_button.setToolTip("Update the table draft. Use Apply to confirm the window's changes.")
        self.copy_button.clicked.connect(self.copy_script)
        self.paste_button.clicked.connect(self.editor.paste_script)
        self.apply_button.clicked.connect(self.apply_script)
        for button in (self.copy_button, self.paste_button, self.apply_button):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)

    def beside(self, table):
        splitter = QSplitter(Qt.Orientation.Horizontal, objectName="scriptSplitter")
        splitter.setHandleWidth(9)
        splitter.addWidget(self)
        splitter.addWidget(table)
        splitter.setCollapsible(1, False)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([330, 900])
        return splitter

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_script()

    def _message(self, text):
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def refresh_script(self, *, discard=False):
        if not self.isVisible() or self.editor.applying:
            return False
        message = ""
        try:
            text = self.export_script()
        except ValueError as error:
            text = None
            message = str(error)
        synced = self.editor.sync_script(text, discard=discard)
        self.reload_button.setVisible(not synced and text is not None)
        self.copy_button.setEnabled(text is not None)
        self._message(message or ("" if synced else "Table changed. Your script edits are still here."))
        return text is not None

    def copy_script(self):
        if self.refresh_script():
            QApplication.clipboard().setText(self.editor.toPlainText())
            self._message("Script copied.")

    def _confirm_partial(self, matched, total, ignored, records):
        missing = total - matched
        group = self.title == "Group Script"
        heading = "Current Group rows" if group else "Current Data Selection rows"
        if missing:
            verb = "has" if missing == 1 else "have"
            fields = "TestFlag and Mark assignments" if group else "Use checkboxes"
            coverage = (f"{missing:,} {verb} no match in the {self.title}. "
                        f"Their {fields} will stay unchanged.")
        else:
            coverage = f"All {total:,} current rows matched."
        if ignored:
            subject = "1 script record has" if ignored == 1 else f"{ignored:,} script records have"
            skipped = f"{subject} no match in the current table and will be skipped."
        else:
            skipped = "All script records matched. None will be skipped."
        settings = "Group definitions and ordering" if group else "Filters and view settings"
        return confirm_import_matches(
            self, self.title, matched, f"{heading} ({total:,})", coverage,
            f"{self.title} records ({records:,})", skipped,
            f"{settings} apply to the whole table.<br>The script will be rebuilt from the current rows.")

    def apply_script(self):
        try:
            self.editor.apply_script(self.export_script, lambda text: self.import_script(
                text, confirm_partial=self._confirm_partial))
        except ValueError as error:
            self._message(str(error))
            return
        self.copy_button.setEnabled(True)
        self.reload_button.hide()
        self._message("Table updated. Click Apply to confirm.")


def configure_date_calendar(date_input):
    locale = QLocale(QLocale.Language.English, QLocale.Country.UnitedKingdom)
    date_input.setLocale(locale)
    date_input.setDisplayFormat("yyyy-MM-dd")
    date_input.setCalendarPopup(True)
    calendar = date_input.calendarWidget()
    calendar.setLocale(locale)
    calendar.setObjectName("appDateCalendar")
    calendar.setMinimumSize(336, 300)
    calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
    calendar.setVerticalHeaderFormat(calendar.VerticalHeaderFormat.NoVerticalHeader)
    calendar.setHorizontalHeaderFormat(calendar.HorizontalHeaderFormat.ShortDayNames)


class ScrollSafeComboBox(QComboBox):
    """A picker whose value never changes from the mouse wheel.

    The surrounding page or table gets the notch instead, so an accidental
    wheel cannot silently remap a parameter or switch a curve.
    """

    def wheelEvent(self, event):
        parent = self.parentWidget()
        fallback = None
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                fallback = fallback or parent
                if parent.verticalScrollBar().maximum() > 0:
                    break
            parent = parent.parentWidget()
        parent = parent or fallback
        if parent is None:
            event.ignore()
            return
        viewport = parent.viewport()
        forwarded = QWheelEvent(
            QPointF(viewport.mapFromGlobal(event.globalPosition().toPoint())),
            event.globalPosition(), event.pixelDelta(), event.angleDelta(),
            event.buttons(), event.modifiers(), event.phase(), event.inverted(),
        )
        QApplication.sendEvent(viewport, forwarded)
        event.setAccepted(forwarded.isAccepted())


def _draw_picker_arrow(widget, painter):
    option = QStyleOption()
    option.initFrom(widget)
    area = widget.rect()
    area.setWidth(24)
    area.moveRight(widget.rect().right())
    option.rect = QStyle.alignedRect(
        widget.layoutDirection(), Qt.AlignmentFlag.AlignCenter, QSize(10, 10), area,
    )
    QApplication.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorArrowDown, option, painter)


class WaferColumnButton(QPushButton):
    """Keep the multi-select menu and use the same arrow as the Die picker."""

    def paintEvent(self, _event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.features &= ~QStyleOptionButton.ButtonFeature.HasMenu
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        _draw_picker_arrow(self, painter)


class DieColumnComboBox(ScrollSafeComboBox):
    """Show the Die field name in the closed control."""

    def __init__(self, parent=None):
        super().__init__(parent, objectName="diePicker")
        self.setAccessibleName("Die column")
        self.setToolTip("Raw column used for Die labels in the plots.")

    def set_columns(self, columns):
        from .data import die_sequence_column

        selected = self.currentData()
        choices = tuple(name for name in columns if str(name).casefold() != "cycle")
        if tuple(self.itemData(i) for i in range(self.count())) == (None, *choices):
            return
        default = die_sequence_column(choices)
        with QSignalBlocker(self):
            self.clear()
            self.addItem(f"Auto ({default})" if default is not None else "Auto", None)
            for column in choices:
                self.addItem(str(column), column)
            self.setCurrentIndex(max(0, self.findData(selected)))
            self.setEnabled(bool(choices))

    def paintEvent(self, _event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = f"Die: {option.currentText}"
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)

        _draw_picker_arrow(self, painter)


class CheckableListWidget(QListWidget):
    """Click anywhere on an enabled checkable row to toggle it once."""
    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
        if event.button() == Qt.MouseButton.LeftButton and item is not None and (item.flags() & flags) == flags:
            state = Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked
            item.setCheckState(state)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class LinkedVerticalScroll(QObject):
    """Use Ctrl+wheel to align the vertical scroll progress of peer views."""

    def __init__(self, parent, views, *, align_first_pair=False):
        super().__init__(parent)
        self.views = {view.viewport(): view.verticalScrollBar() for view in views}
        # Paired sheets use the same scroll units. Other panels (Order,
        # legends) have independent row heights and follow relative progress.
        self.pair = tuple(self.views)[:2] if align_first_pair else ()
        for viewport in self.views:
            viewport.installEventFilter(self)

    def eventFilter(self, viewport, event):
        control = Qt.KeyboardModifier.ControlModifier
        if (event.type() != QEvent.Type.Wheel or not event.modifiers() & control
                or not (event.pixelDelta().y() or event.angleDelta().y())):
            return False
        peers = {view: bar for view, bar in self.views.items() if view.isVisible()}
        if viewport not in peers:
            return False
        anchor = viewport if peers[viewport].maximum() > 0 else max(peers, key=lambda view: peers[view].maximum())
        pair = [view for view in self.pair if view in peers]
        if len(pair) == 2:
            longest = max(pair, key=lambda view: peers[view].maximum())
            # A wheel over the short side must still reach the long side's
            # remaining rows and scroll back through them without jumping.
            if viewport in pair and peers[viewport].value() == peers[viewport].maximum():
                if peers[longest].maximum() > peers[viewport].maximum():
                    anchor = longest
        source = peers[anchor]
        if source.maximum() == 0:
            return False
        scroll = QWheelEvent(QPointF(anchor.mapFromGlobal(event.globalPosition().toPoint())),
                             event.globalPosition(), event.pixelDelta(), event.angleDelta(),
                             event.buttons(), event.modifiers() & ~control, event.phase(), event.inverted())
        QApplication.sendEvent(anchor, scroll)
        progress = source.value() / source.maximum()
        if len(pair) == 2:
            extent = peers[longest].maximum()
            offset = source.value() if anchor in pair else round(progress * extent)
            for view in pair:
                peers[view].setValue(offset)
            if extent:
                progress = offset / extent
        for view, bar in peers.items():
            if bar is not source and (len(pair) != 2 or view not in pair):
                bar.setValue(round(progress * bar.maximum()))
        event.accept()
        return True


__all__ = ["CheckableListWidget", "LinkedVerticalScroll", "ScrollSafeComboBox"]
