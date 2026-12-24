"""Table navigation and controls shared by the TEM views."""

from PyQt6.QtCore import Qt, QEvent, QRect
from PyQt6.QtGui import QColor, QKeySequence, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QFrame,
    QVBoxLayout,
    QGraphicsDropShadowEffect,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QAbstractItemView,
    QHeaderView,
    QStyledItemDelegate,
    QTableView,
)


def button(title, slot, primary=False):
    b = QPushButton(title)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(lambda: slot())
    return b


def combo(items, changed=None):
    box = QComboBox()
    box.addItems(items)
    if changed:
        box.currentIndexChanged.connect(lambda: changed())
    return box


def bar(parent, *widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for w in widgets:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(QLabel(w) if isinstance(w, str) else w)
    parent.addLayout(layout)
    return layout


class LockBadge(QFrame):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(144, 99, 210, 36))
        painter.drawEllipse(0, 0, 52, 52)
        dark = self.palette().base().color().lightness() < 128
        painter.setPen(QPen(QColor("#c7a4ff" if dark else "#7040a2"), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(19, 13, 14, 18, 0, 180 * 16)
        painter.drawRoundedRect(15, 22, 22, 16, 3, 3)
        painter.drawLine(26, 28, 26, 32)


def start_overlay(new, open_file):
    overlay = QFrame(objectName="temOverlay")
    overlay.setStyleSheet("""
        #temOverlay { background: rgba(22, 16, 34, 108); }
        #temCard { background: palette(base); border: 1px solid palette(mid); border-radius: 16px; }
        #temCard QLabel { background: transparent; }
        #temCard QPushButton { min-width: 112px; padding: 10px 14px; }
        #temCard QPushButton#primary { background: #7040a2; color: white; border: 1px solid #7040a2; }
        #temCard QPushButton#primary:hover { background: #8250b6; }
    """)
    card = QFrame(objectName="temCard")
    shadow = QGraphicsDropShadowEffect(card)
    shadow.setColor(QColor(12, 6, 26, 62))
    shadow.setBlurRadius(34)
    shadow.setOffset(0, 8)
    card.setGraphicsEffect(shadow)
    center = Qt.AlignmentFlag.AlignCenter
    QVBoxLayout(overlay).addWidget(card, 0, center)
    body = QVBoxLayout(card)
    body.setContentsMargins(40, 30, 40, 32)
    body.setSpacing(10)
    badge = LockBadge()
    badge.setFixedSize(52, 52)
    body.addWidget(badge, 0, center)
    title = QLabel("Get started with TEM")
    title.setStyleSheet("font-size: 21px; font-weight: 650;")
    body.addWidget(title, 0, center)
    body.addWidget(QLabel("Create or open a TEM file to start editing."), 0, center)
    body.addSpacing(10)
    bar(body, button("+  New TEM", new, True), button("Open TEM…", open_file)).setSpacing(12)
    return overlay


def fmt(value):
    if value is None:
        return ""
    return str(value) if isinstance(value, int) else f"{value:.3f}"


def fill(table, r, c, text, *, cell=None, band=0, bold=False):
    entry = QTableWidgetItem(text)
    entry.source = cell
    if cell is None:
        entry.setFlags(entry.flags() & ~Qt.ItemFlag.ItemIsEditable)
    font = entry.font()
    font.setBold(bold)
    if cell and cell[1]:
        font.setStrikeOut(True)
        entry.setForeground(QColor("#9d8393"))
        entry.setToolTip("Excluded from statistics")
    entry.setFont(font)
    entry.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    if band:
        entry.setBackground(
            QColor(
                *{
                    1: (86, 133, 215, 22),
                    2: (106, 105, 130, 47),
                    3: (32, 172, 157, 28),
                    4: (220, 123, 55, 32),
                }[band]
            )
        )
    table.setItem(r, c, entry)
    return entry


class GroupHeader(QHeaderView):
    """A shared upper label spanning each picture or parameter."""

    group_height = 24

    def __init__(self, parent):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.groups = []

    def paintEvent(self, event):
        from PyQt6.QtGui import QPainter

        super().paintEvent(event)
        painter = QPainter(self.viewport())
        dark = self.palette().base().color().lightness() < 128
        painter.setPen(QColor("#dfd9fa" if dark else "#30456a"))
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        for first, last, title in self.groups:
            left = self.sectionViewportPosition(first)
            right = self.sectionViewportPosition(last) + self.sectionSize(last)
            rect = QRect(left, 0, right - left - 1, self.group_height)
            painter.fillRect(rect, QColor("#352c4c" if dark else "#e2ebf9"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title)
        painter.end()


class InputDelegate(QStyledItemDelegate):
    def eventFilter(self, editor, event):
        if event.type() == QEvent.Type.KeyPress and event.key() in (
            Qt.Key.Key_Tab,
            Qt.Key.Key_Backtab,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Return,
        ):
            self.commitData.emit(editor)
            self.closeEditor.emit(editor)
            self.parent().keyPressEvent(event)
            return True
        return super().eventFilter(editor, event)


class Grid(QTableWidget):
    def __init__(self, owner, floating=False, frozen=0):
        super().__init__()
        self.owner = owner
        self.floating = floating
        self.setHorizontalHeader(GroupHeader(self))
        self.input_grid = floating or frozen == 3
        if self.input_grid:
            self.setItemDelegate(InputDelegate(self))
        self.setStyleSheet("QTableView::item:selected {background:#336ac1; color:white;}")
        self.start_col = None
        self.setSelectionMode(QAbstractItemView.SelectionMode.ContiguousSelection)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(32)
        self.horizontalHeader().setDefaultSectionSize(80)
        self.horizontalHeader().setStretchLastSection(False)
        self.setTabKeyNavigation(False)
        self.itemChanged.connect(self.changed)
        self.frozen = frozen
        if frozen:
            # Share the selection and model so the pinned IDs never get out of sync.
            view = self.pinned = QTableView(self)
            view.setModel(self.model())
            view.setSelectionModel(self.selectionModel())
            view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            view.setFrameShape(QTableView.Shape.NoFrame)
            view.verticalHeader().hide()
            view.verticalHeader().setDefaultSectionSize(32)
            view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.verticalScrollBar().valueChanged.connect(view.verticalScrollBar().setValue)
            view.verticalScrollBar().valueChanged.connect(self.verticalScrollBar().setValue)
            self.horizontalHeader().sectionResized.connect(self.pin_geometry)
            self.horizontalScrollBar().valueChanged.connect(self.pin_geometry)
            self.horizontalScrollBar().rangeChanged.connect(self.pin_geometry)
            view.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.pin_geometry()

    def pin_geometry(self, *_):
        if not getattr(self, "frozen", 0) or not hasattr(self, "pinned"):
            return
        view = self.pinned
        view.setVisible(self.horizontalScrollBar().value() > 0)
        if view.isHidden():
            return
        rect = self.viewport().geometry()
        height = self.horizontalHeader().height()
        view.horizontalHeader().setFixedHeight(height)
        for c in range(self.frozen):
            view.setColumnWidth(c, self.columnWidth(c))
        view.setGeometry(
            rect.x(),
            rect.y() - height,
            self.columnViewportPosition(self.frozen - 1)
            + self.horizontalScrollBar().value()
            + self.columnWidth(self.frozen - 1),
            rect.height() + height,
        )
        view.verticalScrollBar().setValue(self.verticalScrollBar().value())
        view.raise_()

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):
        super().scrollTo(index, hint)
        if getattr(self, "frozen", 0) and index.column() >= self.frozen:
            offset = self.columnViewportPosition(index.column()) - sum(
                self.columnWidth(i) for i in range(self.frozen)
            )
            if offset < 0:
                self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + offset)

    def reset_grid(self, labels, rows, widths):
        self.blockSignals(True)
        self.clearSpans()
        self.clear()
        self.setRowCount(rows)
        self.setColumnCount(len(labels))
        self.labels = labels
        groups = self.horizontalHeader().groups = []
        for c, label in enumerate(labels):
            if "\n" in label:
                title = label.split("\n")[0]
                if groups and groups[-1][2] == title and groups[-1][1] == c - 1:
                    groups[-1][1] = c
                else:
                    groups.append([c, c, title])
        self.setHorizontalHeaderLabels(["\n" + x.split("\n")[-1] if "\n" in x else x for x in labels])
        self.horizontalHeader().setFixedHeight(51 if any("\n" in s for s in labels) else 37)
        for c, width in enumerate(widths):
            self.setColumnWidth(c, width)
            if self.frozen:
                self.pinned.setColumnHidden(c, c >= self.frozen)
        self.pin_geometry()

    def changed(self, item):
        if getattr(item, "source", None) is not None:
            self.owner.edit([(item.source, item.text())], self)

    def mousePressEvent(self, event):
        self.start_col = None
        super().mousePressEvent(event)

    def copy_selection(self):
        for area in self.selectedRanges():
            lines = [
                "\t".join(
                    self.item(r, c).text() if self.item(r, c) else ""
                    for c in range(area.leftColumn(), area.rightColumn() + 1)
                )
                for r in range(area.topRow(), area.bottomRow() + 1)
            ]
            QApplication.clipboard().setText("\n".join(lines))

    def event(self, event):
        # Qt normally walks the window's focus chain before keyPressEvent.
        if (
            event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
            and getattr(self, "input_grid", False)
            and self.rowCount()
            and not event.modifiers()
            & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
        ):
            self.keyPressEvent(event)
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            changes = []
            for dr, line in enumerate(QApplication.clipboard().text().splitlines()):
                for dc, value in enumerate(line.split("\t")):
                    item = self.item(self.currentRow() + dr, self.currentColumn() + dc)
                    if not item or getattr(item, "source", None) is None:
                        self.owner.message("Paste requires an editable area large enough for all values.")
                        return
                    changes.append((item.source, value))
            self.owner.edit(changes, self)
            return
        key = event.key()
        if key == Qt.Key.Key_Delete:
            self.owner.edit([(i.source, "") for i in self.selectedItems() if i.source is not None], self)
            return
        enter = key in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
        if self.input_grid and (enter or key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)):
            row, col = self.currentRow(), self.currentColumn()
            if row < 0:
                return
            reverse = key == Qt.Key.Key_Backtab or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            if enter and (not self.floating or self.owner.float_mode.currentIndex() == 1):
                row += -1 if reverse else 1
                col = self.start_col if self.start_col is not None else col
                self.start_col = None
                if row in range(self.rowCount()):
                    valid = [c for c in range(self.columnCount()) if self.item(row, c).source is not None]
                    if valid:
                        self.setCurrentCell(row, min(valid, key=lambda c: abs(c - col)))
            else:
                if not enter and self.start_col is None and self.item(row, col).source is not None:
                    self.start_col = col
                width = self.columnCount()
                step = -1 if reverse else 1
                index = row * width + col + step
                while 0 <= index < self.rowCount() * width:
                    r, c = divmod(index, width)
                    if self.item(r, c).source is not None:
                        if r != row:
                            self.start_col = None
                        self.setCurrentCell(r, c)
                        break
                    index += step
            return
        super().keyPressEvent(event)
