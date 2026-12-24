"""TEM structural editing controls. The document owns the order, not the views."""

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QInputDialog,
    QMenu,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
)

from .tem_data import recorded


def confirm_delete(parent, description, count):
    buttons = QMessageBox.StandardButton
    return (
        QMessageBox.question(
            parent,
            "Confirm deletion",
            f"Delete {description}?\n{count} recorded values will be removed, including excluded values.",
            buttons.Yes | buttons.No,
            buttons.No,
        )
        == buttons.Yes
    )


def order_menu(parent, pos, index, total, kind, rename=False):
    menu = QMenu(parent)
    up = menu.addAction("Move Up")
    down = menu.addAction("Move Down")
    up.setEnabled(index > 0)
    down.setEnabled(index + 1 < total)
    menu.addSeparator()
    if rename:
        menu.addAction("Rename…")
    menu.addAction(f"Delete {kind}")
    action = menu.exec(parent.viewport().mapToGlobal(pos))
    menu.deleteLater()
    return action.text() if action else None


class ParameterTable(QTableWidget):
    """Keep original names attached to draft rows until the dialog is accepted."""

    def __init__(self, layer):
        super().__init__(0, 2)
        self.layer = layer
        self.setHorizontalHeaderLabels(["Parameter", "Count"])
        self.setColumnWidth(0, 235)
        self.horizontalHeader().setStretchLastSection(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.context)
        for name, count in layer.parameters.items():
            self.append(name, count)

    def append(self, name, count):
        i = self.rowCount()
        self.insertRow(i)
        item = QTableWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, name or None)
        if name:
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.setItem(i, 0, item)
        self.setItem(i, 1, QTableWidgetItem(str(count)))

    def context(self, pos):
        i = self.rowAt(pos.y())
        if i < 0:
            return
        self.selectRow(i)
        action = order_menu(self, pos, i, self.rowCount(), "Parameter", True)
        if action:
            self.run_action(i, action)

    def run_action(self, i, action):
        item = self.item(i, 0)
        if action in ("Move Up", "Move Down"):
            target = i + (-1 if action == "Move Up" else 1)
            if target not in range(self.rowCount()):
                return
            for c in range(2):
                a, b = self.takeItem(i, c), self.takeItem(target, c)
                self.setItem(target, c, a)
                self.setItem(i, c, b)
            self.setCurrentCell(target, 0)
            self.selectRow(target)
        elif action == "Rename…":
            name, ok = QInputDialog.getText(self, "Rename parameter", "Parameter", text=item.text())
            if not ok:
                return
            name = name.strip()
            if not name or any(
                self.item(r, 0).text().strip() == name for r in range(self.rowCount()) if r != i
            ):
                QMessageBox.warning(self, "Parameters", "Enter a unique, non-empty name.")
                return
            item.setText(name)
        elif action == "Delete Parameter":
            old = item.data(Qt.ItemDataRole.UserRole)
            count = sum(recorded(pic.get(old, [])) for _, _, pics in self.layer.sites() for pic in pics)
            if old is None or confirm_delete(self, f"parameter {item.text()} across all sites", count):
                self.removeRow(i)

    def draft(self):
        parameters, origins = {}, {}
        for i in range(self.rowCount()):
            item = self.item(i, 0)
            name = item.text().strip()
            if not name:
                continue
            count = int(self.item(i, 1).text())
            if not 1 <= count <= 999 or name in parameters:
                raise ValueError
            parameters[name] = count
            origins[name] = item.data(Qt.ItemDataRole.UserRole)
        return parameters, origins


class SiteTree(QTreeWidget):
    moved = pyqtSignal(tuple, int)
    removed = pyqtSignal(tuple)

    def __init__(self):
        super().__init__()
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.context)
        self.origin = None
        self.scroll_timer = QTimer(self)
        self.scroll_timer.setInterval(90)
        self.scroll_timer.timeout.connect(self.scroll_drag)
        self.line = QFrame(self.viewport())
        self.line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.line.setStyleSheet("background:#3874cc;")
        self.line.hide()
        self.drag_key = None

    def context(self, pos):
        node = self.itemAt(pos)
        if not node:
            return
        self.setCurrentItem(node)
        parent = node.parent() or self.invisibleRootItem()
        index = parent.indexOfChild(node)
        action = order_menu(self, pos, index, parent.childCount(), "Site" if node.parent() else "Wafer")
        if action in ("Move Up", "Move Down"):
            self.moved.emit(node.key, index + (-1 if action == "Move Up" else 1))
        elif action:
            self.removed.emit(node.key)

    def mousePressEvent(self, event):
        self.cancel_drag()
        super().mousePressEvent(event)
        pos = event.position().toPoint()
        node = self.itemAt(pos)
        if event.button() == Qt.MouseButton.LeftButton and node and self.visualItemRect(node).contains(pos):
            self.origin = pos, node.key

    def mouseMoveEvent(self, event):
        if not self.origin or not event.buttons() & Qt.MouseButton.LeftButton:
            return super().mouseMoveEvent(event)
        pos = event.position().toPoint()
        if self.drag_key is None:
            start, key = self.origin
            if (pos - start).manhattanLength() < QApplication.startDragDistance():
                return
            self.drag_key = key
        self.drag_pos = pos
        self.update_indicator()
        if self.scroll_direction():
            self.scroll_timer.start()
        else:
            self.scroll_timer.stop()

    def scroll_direction(self):
        if not self.viewport().rect().contains(self.drag_pos):
            return 0
        if self.drag_pos.y() < 14:
            return -1
        return int(self.drag_pos.y() > self.viewport().height() - 14)

    def scroll_drag(self):
        scroll = self.verticalScrollBar()
        scroll.setValue(scroll.value() + self.scroll_direction() * scroll.singleStep())
        self.update_indicator()

    def mouseReleaseEvent(self, event):
        key = self.drag_key
        result = self.target(event.position().toPoint()) if key else None
        self.cancel_drag()
        if key is None:
            return super().mouseReleaseEvent(event)
        if result and event.button() == Qt.MouseButton.LeftButton:
            self.moved.emit(key, result[0])

    def keyPressEvent(self, event):
        if self.origin and event.key() == Qt.Key.Key_Escape:
            self.cancel_drag()
            return
        super().keyPressEvent(event)

    def cancel_drag(self):
        self.scroll_timer.stop()
        self.viewport().unsetCursor()
        self.origin = self.drag_key = None
        self.line.hide()

    def target(self, pos):
        node = self.itemAt(pos)
        if not node or self.drag_key is None or not self.viewport().rect().contains(pos):
            return None
        wafer, site = self.drag_key
        if site is None:
            node = node.parent() or node
        elif not node.parent() or node.key[0] != wafer:
            return None
        parent = node.parent() or self.invisibleRootItem()
        old = next((i for i in range(parent.childCount()) if parent.child(i).key == self.drag_key), None)
        if old is None:
            return None
        rect = self.visualItemRect(node)
        after = pos.y() > rect.center().y()
        index = parent.indexOfChild(node) + int(after)
        destination = index - int(index > old)
        if destination == old:
            return None
        if after and node.isExpanded() and node.childCount():
            rect = self.visualItemRect(node.child(node.childCount() - 1))
        return destination, rect.bottom() if after else rect.top()

    def update_indicator(self):
        result = self.target(self.drag_pos)
        if result is None:
            self.line.hide()
            self.viewport().setCursor(Qt.CursorShape.ForbiddenCursor)
            return
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        _, y = result
        self.line.setGeometry(0, y, self.viewport().width(), 2)
        self.line.show()
