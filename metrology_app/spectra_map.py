"""Paginated point maps for spectrum measurements."""
from __future__ import annotations

from collections import defaultdict
import math
from weakref import ref

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QTimer, Qt, pyqtSignal
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QAction, QColor, QFont, QKeySequence, QPalette, QPainter, QPainterPath, QTransform, QUndoCommand, QUndoStack
from PyQt6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QSpinBox,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from .appearance import fit_window_to_screen, style_titlebar
from .plotting.gpu import configure_viewport
from .settings import apply_theme as apply_window_theme, get_settings, theme_stylesheet
from .sme_spectra import SpectrumFile, natural_key
from .appearance import SELECTION_HIGHLIGHT_COLOR
from .spectra_plots import HIGHLIGHT_COLOR, SpectrumViewMenu, test_flag_color
from .widgets import ScrollSafeComboBox, selection_history_button

DEFAULT_PLOT_SIZE = 400
TILE_WIDTH, TILE_HEIGHT = DEFAULT_PLOT_SIZE + 20, DEFAULT_PLOT_SIZE + 96
GRID_MARGIN, GRID_SPACING = 12, 12
POINT_LABELS = ("Die", "Field XY", "Absolute XY (mm)")


def _field_label(identity):
    x, y = identity.field_x, identity.field_y
    return f"({x if x is not None else '?'}, {y if y is not None else '?'})"


class _DieSelectionEdit(QUndoCommand):
    def __init__(self, window, before, after):
        super().__init__('Select dies')
        self.window, self.before, self.after = ref(window), frozenset(before), frozenset(after)

    def _apply(self, keys):
        window = self.window()
        if window is not None:
            window._apply_map_selection(keys)

    def undo(self):
        self._apply(self.before)

    def redo(self):
        self._apply(self.after)


class _PointSelectionViewBox(pg.ViewBox):
    rectangleSelected = pyqtSignal(object, object)

    def mouseDragEvent(self, event, axis=None):
        if event.button() != Qt.MouseButton.LeftButton or axis is not None:
            return super().mouseDragEvent(event, axis=axis)
        event.accept()
        if event.isFinish():
            self.rbScaleBox.hide()
            rect = self.childGroup.mapRectFromParent(QRectF(event.buttonDownPos(), event.pos())).normalized()
            self.rectangleSelected.emit(rect, event.modifiers())
        else:
            self.updateScaleBox(event.buttonDownPos(), event.pos())


class _DieLabel(pg.TextItem):
    """Keep point labels at a fixed screen-space distance from the marker."""

    def set_choices(self, choices, mode, font_size):
        self.choices = choices
        self.die_font = self.textItem.font()
        self.set_mode(mode, font_size)

    def set_mode(self, mode, font_size):
        font = QFont(self.die_font)
        if font_size:
            font.setPointSize(font_size)
        elif mode:
            if self.die_font.pointSizeF() > 0:
                font.setPointSizeF(self.die_font.pointSizeF() * .8)
            else:
                font.setPixelSize(max(1, round(self.die_font.pixelSize() * .8)))
        self.setFont(font)
        self.setText(self.choices[mode])
        if mode == 0:
            self.setAnchor((.5, 0))

    def updateTextPos(self):
        super().updateTextPos()
        self.textItem.moveBy(0, 2)


class WaferPointPlot(QWidget):
    pointSelected = pyqtSignal(object, object)
    checkRequested = pyqtSignal(object, bool)
    removeRequested = pyqtSignal(object)
    selectionMenuRequested = pyqtSignal(object)

    def __init__(self, wafer: str, parent=None, *, checked_label="checked", checked_color="#3E8BD8"):
        super().__init__(parent)
        self.wafer = wafer
        self._checked_label = checked_label
        self._checked_color = checked_color
        self.setObjectName("dieMapCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumSize(0, 0)
        self.setFixedSize(TILE_WIDTH, TILE_HEIGHT)
        self.setStyleSheet("QWidget#dieMapCard { background: #ffffff; border: 1px solid #d9d9de; border-radius: 10px; }")
        self.setAutoFillBackground(True)
        background = self.palette()
        background.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
        self.setPalette(background)
        self._foreground = QColor("#d8d3df")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(4)
        # A long graphics-scene title imposes a minimum scene width and clips
        # the right half of small maps. Keep the complete title in the tile.
        self.title_label = QLabel(wafer)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setWordWrap(True)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setStyleSheet("color: #2b2730; background: transparent; font-size: 16px; font-weight: 400;")
        self.title_label.setToolTip(wafer)
        self.title_label.setFixedHeight(48)
        layout.addWidget(self.title_label)
        view = _PointSelectionViewBox()
        view.rectangleSelected.connect(self._rectangle_selected)
        self.plot = pg.PlotWidget(viewBox=view)
        configure_viewport(self.plot)
        self.plot.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.plot.setFixedSize(DEFAULT_PLOT_SIZE, DEFAULT_PLOT_SIZE)
        self.plot.setToolTip("Left-drag to select points. Shift-drag or Ctrl-drag adds points. "
                            "Click blank space to clear selection.")
        self.plot.scene().sigMouseClicked.connect(self._scene_clicked)
        self.plot.getPlotItem().hideButtons()
        self.plot.setMenuEnabled(False)
        self.plot.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.plot.customContextMenuRequested.connect(
            lambda position: self.selectionMenuRequested.emit(self.plot.mapToGlobal(position))
        )
        self.plot.setAspectLocked(True)
        self.plot.showGrid(x=True, y=True, alpha=0.14)
        self.plot.showAxis("top")
        self.plot.showAxis("right")
        self.plot.getAxis("top").setStyle(showValues=False)
        self.plot.getAxis("right").setStyle(showValues=False)
        self.plot.getAxis("left").setWidth(60)
        self.plot.getAxis("right").setWidth(8)
        self.plot.getAxis("bottom").setHeight(60)
        self.plot.getAxis("top").setHeight(8)
        # Equal horizontal/vertical frame extents keep the circular wafer equally
        # close to all four axes without stretching XY or growing its Y range.
        graphics_layout = self.plot.getPlotItem().layout
        graphics_layout.setContentsMargins(0,0,0,0)
        graphics_layout.setHorizontalSpacing(0)
        graphics_layout.setVerticalSpacing(0)
        graphics_layout.setRowFixedHeight(0,0)
        self.plot.setLabel("bottom", "X (mm)")
        self.plot.setLabel("left", "Y (mm)")
        self.plot.setMouseEnabled(x=False, y=False)
        self.outline = pg.PlotDataItem(pen=pg.mkPen(self._foreground, width=1.5), antialias=True)
        self.plot.addItem(self.outline)
        self.pad_edges = pg.PlotDataItem(pen=pg.mkPen("#c4c4c4", width=1),
                                         connect="finite", antialias=True)
        self.pad_edges.setZValue(-5)
        self.pad_edges.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.plot.addItem(self.pad_edges, ignoreBounds=True)
        layout.addWidget(
            self.plot,
            0,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
        )
        self.summary_label = QLabel()
        self.summary_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.summary_label.setStyleSheet("color: #6b6b70; background: transparent; font-size: 11px;")
        self.summary_label.setFixedHeight(18)
        layout.addWidget(self.summary_label)
        layout.addStretch(1)
        self.scatter = pg.ScatterPlotItem(
            antialias=True,
            size=12,
            symbol="o",
            pen=pg.mkPen("#202020", width=0.8),
            brush=pg.mkBrush("#3E8BD8"),
            hoverable=True,
            tip=self._point_tip,
        )
        self.scatter.sigClicked.connect(self._point_clicked)
        self.plot.addItem(self.scatter)
        self.selection = pg.ScatterPlotItem(
            antialias=True,
            size=20,
            symbol="o",
            pen=pg.mkPen(SELECTION_HIGHLIGHT_COLOR, width=2.4),
            brush=pg.mkBrush(None),
        )
        self.selection.setEnabled(False)
        self.plot.addItem(self.selection)
        flag = QPainterPath()
        flag.moveTo(5, -3)
        flag.lineTo(5, -12)
        flag.moveTo(5, -12)
        flag.lineTo(12, -9.5)
        flag.lineTo(5, -7)
        flag.closeSubpath()
        # The cache tile must contain the offset glyph (and a second mixed
        # flag). The painted flag itself is only 7 × 9 screen pixels.
        self._flag_symbol = QTransform.fromScale(1 / 48, 1 / 48).map(flag)
        self._flag_symbols = {0: self._flag_symbol}
        self.flag_markers = pg.ScatterPlotItem(size=48, symbol=self._flag_symbol, pxMode=True, antialias=True)
        self.flag_markers.setEnabled(False)
        self.flag_markers.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.plot.addItem(self.flag_markers, ignoreBounds=True)
        self._test_flags = {}
        self.labels: list[pg.TextItem] = []
        self._label_mode = 0
        self._label_font_size = None
        self._show_all_labels = False
        self._label_records = []
        self.wafer_diameter = 300
        self._selected_keys: set[str] = set()
        self._highlighted_keys: set[str] = set()
        self._spot_keys: list[tuple[str, ...]] = []
        self._checked_keys = set()
        self._participating_keys = None
        self._plot_positions: list[tuple[float, float]] = []
        view.sigTransformChanged.connect(self._refresh_coordinate_labels)

    def _refresh_coordinate_labels(self):
        if self._label_mode:
            self._avoid_label_collisions(self._selected_keys)

    def apply_theme(self, palette):
        self._foreground = QColor("#2b2730")
        self.plot.setBackground("#ffffff")
        for axis_name in ("left", "bottom", "top", "right"):
            axis = self.plot.getAxis(axis_name)
            axis.setPen(self._foreground)
            axis.setTextPen(self._foreground)
        self.plot.setTitle(None)
        self.outline.setPen(pg.mkPen(self._foreground, width=1.5))

    def set_display_sizes(self, size, font_size, show_all):
        extra = size - DEFAULT_PLOT_SIZE
        self.setFixedSize(TILE_WIDTH + extra, TILE_HEIGHT + extra)
        self.plot.setFixedSize(size, size)
        self._label_font_size = font_size
        self._show_all_labels = show_all
        self.set_label_mode(self._label_mode)

    def set_label_mode(self, mode):
        self._label_mode = mode
        for label in self.labels:
            label.set_mode(mode, self._label_font_size)
        self._avoid_label_collisions(self._selected_keys)

    def set_data(self, spectra, selected_keys, *, scale_spectra=None, checked_keys=None):
        spectra = tuple(spectra)
        for label in self.labels:
            if label.scene() is not None:
                label.scene().removeItem(label)
        self.labels = []
        self._label_records = []
        self._spot_keys = []
        self._plot_positions = []
        clusters: dict[tuple[float, float], list[SpectrumFile]] = defaultdict(list)
        for spectrum in spectra:
            if spectrum.has_map_point:
                clusters[(round(spectrum.x_mm, 6), round(spectrum.y_mm, 6))].append(
                    spectrum
                )
        coordinates = sorted(clusters)
        self._plot_positions = coordinates
        spots = []
        selected = set(selected_keys)
        for x, y in coordinates:
            members = sorted(
                clusters[(x, y)],
                key=lambda spectrum: spectrum.sort_key,
            )
            keys = tuple(spectrum.key for spectrum in members)
            self._spot_keys.append(keys)
            dies = [
                str(spectrum.identity.die_seq)
                for spectrum in members
                if spectrum.identity.die_seq is not None
            ]
            label = f"Die {', '.join(dies)}" if dies else "Die ?"
            if len(members) > 1:
                label += f" ({len(members)})"
            fields = dict.fromkeys(_field_label(s.identity) for s in members)
            spots.append({
                "pos": (x, y),
                "data": {"keys": keys, "label": label, "field_xy": ", ".join(fields)},
                "brush": pg.mkBrush("#3E8BD8"),
            })
            absolute = f"({x:.1f}, {y:.1f})".replace("-0.0", "0.0")
            choices = (", ".join(dict.fromkeys(dies)) or "?", "\n".join(fields), absolute)
            text = _DieLabel(color=self._foreground, anchor=(0.5, 0.0))
            text.set_choices(choices, self._label_mode, self._label_font_size)
            text.textItem.document().setDocumentMargin(0)
            text.updateTextPos()
            text.setPos(x, y)
            self.plot.addItem(text)
            self.labels.append(text)
            self._label_records.append((text, keys))
        self.scatter.setData(spots)
        self.set_checked({s.key for s in spectra} if checked_keys is None else checked_keys)
        self._update_selection(selected)

        radius = max(
            (
                math.hypot(spectrum.x_mm, spectrum.y_mm)
                for spectrum in (scale_spectra or spectra)
                if spectrum.has_map_point
            ),
            default=0.0,
        )
        diameter = next(
            (
                candidate
                for candidate in (100, 200, 300)
                if radius <= candidate * 0.51
            ),
            300,
        )
        self.wafer_diameter = diameter
        half = diameter / 2
        from .spectra_pad_geometry import pad_layout
        self.pad_layout = pad_layout(spectra, radius_mm=half)
        edges = self.pad_layout.segments
        self.plot.showGrid(x=not bool(edges), y=not bool(edges), alpha=0.14)
        self.pad_edges.setData(
            [value for x0, y0, x1, y1 in edges for value in (x0, x1, float("nan"))],
            [value for x0, y0, x1, y1 in edges for value in (y0, y1, float("nan"))])
        self.title_label.setToolTip(self.wafer + "\n" + (self.pad_layout.issue or
            f"PAD grid: {self.pad_layout.width_mm:.2f} × {self.pad_layout.height_mm:.2f} mm"))
        angle = np.linspace(0, 2 * math.pi, 361)
        self.outline.setData(half * np.cos(angle), half * np.sin(angle))
        extent = max(half, radius)
        self.plot.setRange(
            xRange=(-extent, extent),
            yRange=(-extent, extent),
            padding=0.03,
        )
        self._avoid_label_collisions(selected)

    def set_selected(self, selected_keys):
        if set(selected_keys) == self._selected_keys:
            return
        self._update_selection(set(selected_keys))

    def set_checked(self, checked_keys):
        self._checked_keys = set(checked_keys)
        points = self.scatter.points()
        changes = []
        for index, (point, keys) in enumerate(zip(points, self._spot_keys)):
            count = sum(key in self._checked_keys for key in keys)
            state = "Checked" if count == len(keys) else ("Mixed" if count else "Unchecked")
            color = self._checked_color if count else "#D6D9DE"
            active = count > 0
            if self._participating_keys is not None:
                participating = set(keys) & self._participating_keys
                active = bool(participating)
                outlier = bool(participating & self._checked_keys)
                state = "Out of range" if outlier else "Normal" if active else "Excluded"
                color = "#dc2626" if outlier else "#3E8BD8" if active else "#D6D9DE"
            data = point.data()
            highlighted = bool(self._highlighted_keys.intersection(keys))
            if data.get("state") == state and data.get('highlighted', False) == highlighted:
                continue
            data = {**data, "state": state, 'highlighted': highlighted}
            point.setData(data)
            changes.append((index, HIGHLIGHT_COLOR if highlighted else color, active))
        if len(changes) > 1 and len(changes) * 4 >= len(points):
            # Upload the marker atlas once for a bulk edit. Share identical
            # styles so each die does not allocate its own atlas entry.
            brushes = {color: pg.mkBrush(color) for color in {c for _, c, _ in changes}}
            pens = {active: pg.mkPen('#202020' if active else '#A8ADB5', width=.8)
                    for active in (True, False)}
            outlines = [p.pen() for p in points]
            fills = [p.brush() for p in points]
            for index, color, active in changes:
                outlines[index], fills[index] = pens[active], brushes[color]
            self.scatter.setPen(outlines, update=False)
            self.scatter.setBrush(fills)
        else:
            for index, color, active in changes:
                point = points[index]
                point.setBrush(pg.mkBrush(color))
                point.setPen(pg.mkPen('#202020' if active else '#A8ADB5', width=.8))
        self._update_summary()

    def set_highlighted(self, keys):
        keys = set(keys)
        if keys != self._highlighted_keys:
            self._highlighted_keys = keys
            self.set_checked(self._checked_keys)

    def set_participating(self, keys):
        participating = None if keys is None else set(keys)
        if participating != self._participating_keys:
            self._participating_keys = participating
            self.set_checked(self._checked_keys)

    def _update_summary(self):
        states = [point.data().get("state") for point in self.scatter.points()]
        selected = sum(bool(self._selected_keys.intersection(keys)) for keys in self._spot_keys)
        mixed = states.count("Mixed")
        count = states.count('Checked') if self._participating_keys is None else states.count('Out of range')
        text = f"{len(states)} points"
        if self._checked_label:
            text += f" · {count} {self._checked_label}"
        if self._participating_keys is not None:
            text += f" · {states.count('Normal')} normal · {states.count('Excluded')} excluded"
        if mixed:
            text += f" · {mixed} mixed"
        self.summary_label.setText(f"{text} · {selected} selected")

    def set_test_flags(self, flags):
        current = {key: flags.get(key, 0) for keys in self._spot_keys for key in keys}
        if current == self._test_flags:
            return
        self._test_flags = current
        points = []
        for position, keys in zip(self._plot_positions, self._spot_keys):
            # Multiple files at one physical point retain all nonzero flags;
            # a mixed point shows both small flags rather than hiding a conflict.
            values = {current[key] for key in keys} - {0}
            for offset, value in enumerate(sorted(values)):
                color = test_flag_color(value)
                if offset not in self._flag_symbols:
                    self._flag_symbols[offset] = self._flag_symbol.translated(offset * 8 / 48, 0)
                points.append({"pos": position, "brush": pg.mkBrush(color),
                               "pen": pg.mkPen(color, width=1), "data": value,
                               "symbol": self._flag_symbols[offset]})
        self.flag_markers.setData(points)
        for point, keys in zip(self.scatter.points(), self._spot_keys):
            point.setData({**point.data(), "test_flags": sorted({current[key] for key in keys})})

    def set_group_labels(self, labels):
        groups = list(dict.fromkeys(labels[key]['group'] for keys in self._spot_keys for key in keys
                                    if key in labels and labels[key]['group']))
        title = f"{' / '.join(groups)} · {self.wafer}" if groups else self.wafer
        self.title_label.setText(title)
        self.title_label.setToolTip(title)
        for point, keys in zip(self.scatter.points(),self._spot_keys):
            point.setData({**point.data(), 'groups':list(dict.fromkeys(
                labels[key]['group'] for key in keys if key in labels and labels[key]['group']))})

    def _update_selection(self, selected_keys):
        self._selected_keys = set(selected_keys)
        points = [
            {"pos": position}
            for position, keys in zip(self._plot_positions, self._spot_keys)
            if self._selected_keys.intersection(keys)
        ]
        self.selection.setData(points)
        self._avoid_label_collisions(self._selected_keys)
        self._update_summary()

    @staticmethod
    def _point_tip(x, y, data):
        details = data if isinstance(data, dict) else {}
        keys = tuple(details.get("keys", ()))
        label = details.get("label", "Die ?")
        return (f"{label}\nField XY: {details.get('field_xy', '(?, ?)')}"
                f"\nX: {x:g} mm\nY: {y:g} mm\nSpectra: {len(keys)}\n{details.get('state', '')}"
                + f"\nTest Flag: {', '.join(str(value) for value in details.get('test_flags', [0]))}"
                + (f"\nGroup: {' / '.join(details['groups'])}" if details.get('groups') else ''))

    def _scene_clicked(self, event):
        if (event.button() == Qt.MouseButton.LeftButton and not event.double()
                and not event.isAccepted()):
            self.pointSelected.emit(set(), Qt.KeyboardModifier.NoModifier)

    def _point_clicked(self, _item, points, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        keys = {
            key
            for point in points
            for key in tuple(
                (point.data() or {}).get("keys", ())
                if isinstance(point.data(), dict)
                else ()
            )
        }
        if keys:
            self.plot.setFocus()
            self.pointSelected.emit(keys, event.modifiers())
            if event.double():
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.checkRequested.emit(keys, False)
                else:
                    self.removeRequested.emit(keys)

    def _rectangle_selected(self, rect, modifiers):
        keys = {key for (x, y), members in zip(self._plot_positions, self._spot_keys)
                if rect.left() <= x <= rect.right() and rect.top() <= y <= rect.bottom()
                for key in members}
        if modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            modifiers = Qt.KeyboardModifier.ShiftModifier
        self.pointSelected.emit(keys, modifiers)

    def _avoid_label_collisions(self, selected_keys):
        records = sorted(
            self._label_records,
            key=lambda record: not bool(set(record[1]).intersection(selected_keys)),
        )
        placed: list[QRectF] = []
        bounds = self.plot.getViewBox().sceneBoundingRect().adjusted(2, 2, -2, -2)
        for label, keys in records:
            selected = bool(set(keys).intersection(selected_keys))
            if self._label_mode:
                # Keep longer coordinate strings inside the frame, clear of the marker.
                point = label.scenePos()
                size = label.textItem.boundingRect()
                left = max(bounds.left(), min(point.x() - size.width() / 2, bounds.right() - size.width()))
                above = point.y() + 9 + size.height() > bounds.bottom()
                anchor_x = max(0, min(1, (point.x() - left) / size.width()))
                label.setAnchor((anchor_x,
                                 1 + 11 / size.height() if above else -7 / size.height()))
            if self._show_all_labels:
                label.setVisible(True)
                continue
            rect = label.sceneBoundingRect().adjusted(-2, -2, 2, 2)
            overlap = any(rect.intersects(other) for other in placed)
            label.setVisible(selected or not overlap)
            if selected or not overlap:
                placed.append(rect)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._avoid_label_collisions(self._selected_keys)


class SpectraMapWindow(QMainWindow):
    spectra_selected = pyqtSignal(object)
    check_selected_requested = pyqtSignal()
    uncheck_selected_requested = pyqtSignal()
    test_flags_changed = pyqtSignal(object)
    checks_changed = pyqtSignal(object)

    def __init__(self, parent=None, *, pin_owner=None, read_only=False):
        owner_flags = parent.windowFlags() if parent is not None else Qt.WindowType.Window
        super().__init__(parent, owner_flags | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle("Spectrum Die Map")
        fit_window_to_screen(self, (1360, 900), minimum=(500, 640))
        self._spectra: tuple[SpectrumFile, ...] = ()
        self._read_only = read_only
        self._source_set_checked = None
        from .plotting.selection import DataPointEdits
        self._chart_edits = DataPointEdits(self._change_plot_checks)
        self._removed_map_keys = {}
        self._checked_keys: set[str] = set()
        self._participating_keys = None
        self._test_flags = {}
        self._group_labels = {}
        self._highlighted_keys = set()
        self._flag_values = [0, 1, -1]
        self._selected_keys: set[str] = set()
        self._wafer_to_reveal = None
        self._source_signature = None
        self.selection_history = QUndoStack(self)
        self._edit_history_actions = {}
        self._context_wafer = None
        self.selection_menu_factory = None
        self._flag_input = ''
        self._flag_input_timer = QTimer(self, singleShot=True, interval=700)
        self._flag_input_timer.timeout.connect(self._commit_flag_input)
        self._wafers: list[tuple[str, str, str]] = []
        self._hidden_wafers = set()
        self._wafer_menu_keys = None
        self.page_index = 0
        self.page_size = 12
        self.wafer_plots: dict[tuple[str, str, str], WaferPointPlot] = {}
        self._pending_page_wafers: list[tuple[str, str, str]] = []
        self._page_build_timer = QTimer(self, singleShot=True, interval=0)
        self._page_build_timer.timeout.connect(self._build_next_page_batch)
        self._columns = 3
        apply_window_theme(self)
        self._build_ui()
        self.apply_theme(self.palette())
        from .floating_editor import WindowPin
        self.window_pin = WindowPin(self, pin_owner or parent, raise_above_owner=False)

    def nativeEvent(self, event_type, message):
        result = self.window_pin.native_event(event_type, message) if hasattr(self, "window_pin") else None
        return result if result is not None else (False, 0)

    def _build_ui(self):
        root = QWidget()
        root.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        root.customContextMenuRequested.connect(
            lambda position: self._selection_menu_requested(root.mapToGlobal(position))
        )
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        controls = QHBoxLayout()
        title = QLabel("Die Map", objectName="panelTitle")
        title.setStyleSheet('font-weight: 400;')
        controls.addWidget(title)
        self.summary_label = QLabel("0 wafers · 0 points", objectName="muted")
        controls.addWidget(self.summary_label)
        controls.addStretch(1)
        self.point_label_combo = ScrollSafeComboBox()
        self.point_label_combo.setAccessibleName("Point labels")
        self.point_label_combo.addItems(POINT_LABELS)
        self.point_label_combo.setToolTip("Change point labels only. ? indicates a missing coordinate.")
        self.point_label_combo.currentIndexChanged.connect(self._set_point_labels)
        controls.addWidget(QLabel("Labels"))
        controls.addWidget(self.point_label_combo)
        label_controls = controls
        self.wafers_button = QPushButton("Wafers")
        self.wafers_button.setEnabled(False)
        self.wafers_button.setVisible(not self._read_only)
        menu = QMenu(self.wafers_button)
        menu.aboutToShow.connect(self._populate_wafer_menu)
        self.wafers_button.setMenu(menu)
        layout.addLayout(controls)
        controls = QHBoxLayout()
        for name, shortcut, create in (
                ('undo', 'Ctrl+Z', self.selection_history.createUndoAction),
                ('redo', 'Ctrl+Shift+Z', self.selection_history.createRedoAction)):
            action = create(self, f'{name.title()} Selection')
            self.addAction(action)
            setattr(self, f'{name}_selection_action', action)
            key_action = QAction(f'{name.title()} Selection', self)
            key_action.setShortcut(QKeySequence(shortcut))
            key_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            key_action.triggered.connect(lambda _=False, operation=name: self._selection_shortcut(operation))
            self.addAction(key_action)
            setattr(self, f'{name}_selection_shortcut_action', key_action)
            label = f'{name.title()} Selection'
            button = selection_history_button(name == 'redo', label, tooltip=f'{label} ({shortcut})')
            button.setEnabled(action.isEnabled())
            action.changed.connect(lambda a=action, b=button: b.setEnabled(a.isEnabled()))
            button.clicked.connect(action.trigger)
            setattr(self, f'{name}_selection_button', button)
            controls.addWidget(button)
        self.copy_select_button = QPushButton('Copy Select')
        self.copy_select_button.clicked.connect(self.copy_selected_dies)
        controls.addWidget(self.copy_select_button)
        self.paste_select_button = QPushButton('Paste Select')
        self.paste_select_button.clicked.connect(self.paste_selected_dies)
        controls.addWidget(self.paste_select_button)
        self.select_out_of_range_button = QPushButton('Select Out of Range')
        self.select_out_of_range_button.setVisible(self._read_only)
        self.select_out_of_range_button.clicked.connect(self.select_out_of_range)
        controls.addWidget(self.select_out_of_range_button)
        self._add_selection_controls(controls)
        controls.addStretch(1)
        layout.addLayout(controls)
        controls = QHBoxLayout()
        self.label_font_spin = QSpinBox()
        self.label_font_spin.setRange(4, 24)
        self.label_font_spin.setSpecialValueText("Auto")
        self.label_font_spin.setSuffix(" pt")
        self.plot_size_spin = QSpinBox()
        self.plot_size_spin.setRange(300, 1600)
        self.plot_size_spin.setSingleStep(50)
        self.plot_size_spin.setValue(DEFAULT_PLOT_SIZE)
        self.plot_size_spin.setSuffix(" px")
        for caption, spin, bar in (("Label font", self.label_font_spin, label_controls),
                                   ("Plot size", self.plot_size_spin, controls)):
            spin.setAccessibleName(caption)
            spin.setFixedSize(102, 32)
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self._update_display_sizes)
            bar.addWidget(QLabel(caption))
            bar.addWidget(spin)
        label_controls.addWidget(self.wafers_button)
        self.show_all_labels = QCheckBox("Show all labels")
        self.show_all_labels.setToolTip("Show overlapping labels. Increase plot size or reduce label font to separate them.")
        self.show_all_labels.toggled.connect(self._update_display_sizes)
        controls.addWidget(self.show_all_labels)
        controls.addStretch(1)
        controls.addWidget(QLabel("Wafers / page", objectName="muted"))
        self.page_size_spin = QSpinBox()
        self.page_size_spin.setRange(1, 12)
        self.page_size_spin.setValue(12)
        self.page_size_spin.setFixedSize(76, 32)
        self.page_size_spin.setKeyboardTracking(False)
        self.page_size_spin.setAccessibleName("Wafers per page")
        self.page_size_spin.valueChanged.connect(self._change_page_size)
        controls.addWidget(self.page_size_spin)
        self.previous = QPushButton(objectName="subtle")
        self.previous.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowLeft))
        self.previous.setToolTip("Previous page")
        self.previous.setFixedSize(32, 32)
        self.previous.setAccessibleName("Previous page")
        self.previous.clicked.connect(lambda: self.change_page(-1))
        controls.addWidget(self.previous)
        self.page_label = QLabel("Page 1 / 1", objectName="hint")
        controls.addWidget(self.page_label)
        self.next = QPushButton(objectName="subtle")
        self.next.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowRight))
        self.next.setToolTip("Next page")
        self.next.setFixedSize(32, 32)
        self.next.setAccessibleName("Next page")
        self.next.clicked.connect(lambda: self.change_page(1))
        controls.addWidget(self.next)
        layout.addLayout(controls)
        frame = QFrame(objectName="dieMapGrid")
        frame.setStyleSheet("QFrame#dieMapGrid { background: transparent; border: none; }")
        self.grid = QGridLayout(frame)
        self.grid.setContentsMargins(GRID_MARGIN, GRID_MARGIN, GRID_MARGIN, GRID_MARGIN)
        self.grid.setSpacing(GRID_SPACING)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(False)
        self.scroll_area.setWidget(frame)
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.scroll_area.viewport().installEventFilter(self)
        frame.installEventFilter(self)
        layout.addWidget(self.scroll_area, 1)
        self.empty = QLabel("Load spectrum measurements to display Die Maps.", objectName="subtitle")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        self.setCentralWidget(root)

    def _add_selection_controls(self, layout):
        pass

    def apply_theme(self, palette):
        for plot in self.wafer_plots.values():
            plot.apply_theme(palette)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "grid"):
            style = theme_stylesheet()
            if self.styleSheet() != style:
                self.setStyleSheet(style)
            style_titlebar(self, get_settings()["theme"])
            self.apply_theme(self.palette())

    def showEvent(self, event):
        super().showEvent(event)
        style_titlebar(self, get_settings()["theme"])

    def _apply_display_sizes(self, plot):
        font = self.label_font_spin.value()
        plot.set_display_sizes(self.plot_size_spin.value(),
                               None if font == self.label_font_spin.minimum() else font,
                               self.show_all_labels.isChecked())

    def _update_display_sizes(self):
        for plot in self.wafer_plots.values():
            self._apply_display_sizes(plot)
        self._reflow_grid()

    def _reflow_grid(self):
        extra = self.plot_size_spin.value() - DEFAULT_PLOT_SIZE
        width, height = TILE_WIDTH + extra, TILE_HEIGHT + extra
        count = min(self.page_size, max(0, self.wafer_count - self.page_index * self.page_size))
        columns = min(3, max(1, count))
        rows = max(1, math.ceil(count / columns))
        # QGridLayout retains old row/column indices after a page is cleared.
        for column in range(max(self.grid.columnCount(), columns)):
            self.grid.setColumnStretch(column, 0)
            self.grid.setColumnMinimumWidth(column, width if column < columns else 0)
        for row in range(max(self.grid.rowCount(), rows)):
            self.grid.setRowStretch(row, 0)
            self.grid.setRowMinimumHeight(row, height if row < rows else 0)
        self.grid.parentWidget().setFixedSize(
            2 * GRID_MARGIN + columns * width + (columns - 1) * GRID_SPACING,
            2 * GRID_MARGIN + rows * height + (rows - 1) * GRID_SPACING,
        )
        if columns != self._columns:
            self._columns = columns
            for index, plot in enumerate(self.wafer_plots.values()):
                self.grid.removeWidget(plot)
                self.grid.addWidget(plot, index // columns, index % columns)

    @property
    def _visible_wafers(self):
        return [wafer for wafer in self._wafers if wafer not in self._hidden_wafers]

    @property
    def wafer_count(self) -> int:
        return len(self._wafers) - len(self._hidden_wafers)

    @property
    def page_count(self) -> int:
        return max(1, math.ceil(self.wafer_count / self.page_size))

    @property
    def point_count(self) -> int:
        points = set()
        for spectrum in self._spectra:
            identity = spectrum.identity
            wafer = identity.wafer, identity.lot, identity.pad
            if spectrum.has_map_point and wafer not in self._hidden_wafers:
                points.add((
                    wafer,
                    round(spectrum.x_mm, 6),
                    round(spectrum.y_mm, 6),
                ))
        return len(points)

    def set_data(self, spectra, *, checked_keys, selected_keys=()):
        spectra = tuple(spectra)
        signature = tuple((s.key, id(s)) for s in spectra)
        if signature == self._source_signature:
            self.update_checks(checked_keys, selected_keys=selected_keys)
            return
        self._source_signature = signature
        self.selection_history.clear()
        self._spectra = spectra
        self._checked_keys = set(checked_keys)
        self._selected_keys = set(selected_keys)
        self._wafers = sorted(
            {
                (spectrum.identity.wafer, spectrum.identity.lot, spectrum.identity.pad)
                for spectrum in self._spectra
                if spectrum.has_map_point
            },
            key=lambda identity: tuple(natural_key(part) for part in identity),
        )
        self._hidden_wafers.intersection_update(self._wafers)
        self.wafers_button.setEnabled(bool(self._wafers))
        self.page_index = min(self.page_index, self.page_count - 1)
        self._rebuild_page()

    def update_checks(self, checked_keys, *, selected_keys=None):
        checked = set(checked_keys)
        changed = checked ^ self._checked_keys
        self._checked_keys = checked
        for plot in self.wafer_plots.values():
            if any(changed.intersection(keys) for keys in plot._spot_keys):
                plot.set_checked(checked)
        if selected_keys is not None:
            self.select_spectrum_keys(selected_keys)

    def update_participation(self, keys):
        """Optional analysis participation, separate from out-of-range membership."""
        participating = None if keys is None else set(keys)
        if participating != self._participating_keys:
            self._participating_keys = participating
            for plot in self.wafer_plots.values():
                plot.set_participating(participating)

    def set_source_editors(self, set_checked, set_flags):
        self._source_set_checked = set_checked
        self._chart_edits.set_flag = set_flags
        self._chart_edits.flag_values = lambda: self._flag_values

    def _change_plot_checks(self, keys, checked):
        if self._source_set_checked is not None:
            return self._source_set_checked(keys, checked)
        if self._read_only:
            return set()
        valid = {source.key for source in self._spectra}
        changed = {key for key in keys & valid if (key in self._checked_keys) != checked}
        if changed:
            self.checks_changed.emit({key: checked for key in changed})
        return changed

    def _remove_map_points(self, wafer, keys):
        self._removed_map_keys.setdefault(wafer, set()).update(keys)
        self._refresh_map_point_mask(wafer)

    def _restore_map_points(self, wafer):
        self._removed_map_keys.pop(wafer, None)
        self._refresh_map_point_mask(wafer)

    def _refresh_map_point_mask(self, wafer):
        plot = self.wafer_plots.get(wafer)
        if plot is not None:
            self._populate_wafer_plot(wafer, plot)

    def _point_check_requested(self, keys, checked):
        if self._read_only and self._source_set_checked is None:
            return
        if checked:
            self._change_plot_checks(keys, True)
        else:
            self._chart_edits.uncheck(keys)

    def update_test_flags(self, flags, *, flag_values=None):
        if flag_values is not None:
            self._flag_values = list(flag_values)
        if self._test_flags == flags:
            return
        self._test_flags = dict(flags)
        for plot in self.wafer_plots.values():
            plot.set_test_flags(flags)

    def update_groups(self, labels):
        if labels != self._group_labels:
            self._group_labels = dict(labels)
            for plot in self.wafer_plots.values():
                plot.set_group_labels(labels)

    def update_highlights(self, keys):
        self._highlighted_keys = set(keys)
        for plot in self.wafer_plots.values():
            plot.set_highlighted(self._highlighted_keys)

    def select_spectrum_keys(self, keys):
        selected = {str(key) for key in keys}
        if selected != self._selected_keys:
            self._flag_input_timer.stop()
            self._flag_input = ''
        self._selected_keys = selected
        for plot in self.wafer_plots.values():
            plot.set_selected(self._selected_keys)

    def _points_selected(self, keys, modifiers):
        keys = set(keys)
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            keys = self._selected_keys ^ keys
        elif modifiers & Qt.KeyboardModifier.ShiftModifier:
            keys |= self._selected_keys
        self._commit_map_selection(keys)

    def _commit_map_selection(self, keys):
        keys = set(keys) & {s.key for s in self._spectra if s.has_map_point}
        if keys != self._selected_keys:
            self.selection_history.push(_DieSelectionEdit(self, self._selected_keys, keys))

    def set_edit_history_actions(self, undo, redo):
        """Keep legacy report/flag actions; selection owns keys once it has history."""
        self._edit_history_actions = {'undo': undo, 'redo': redo}
        for action in self._edit_history_actions.values():
            action.setShortcuts([])

    def _selection_shortcut(self, operation):
        if self.selection_history.count() or operation not in self._edit_history_actions:
            getattr(self.selection_history, operation)()
        else:
            self._edit_history_actions[operation].trigger()

    def _apply_map_selection(self, keys):
        self.select_spectrum_keys(keys)
        self.spectra_selected.emit(set(keys))

    def copy_selected_dies(self):
        from .die_map_selection import export_selected_dies
        QApplication.clipboard().setText(export_selected_dies(self._spectra, self._selected_keys))
        self.statusBar().showMessage('Die selection copied (Wafer / Lot / PAD / Die).')

    def paste_selected_dies(self):
        from .die_map_selection import import_selected_dies
        try:
            keys, missing = import_selected_dies(self._spectra, QApplication.clipboard().text())
        except ValueError as error:
            self.statusBar().showMessage(str(error))
            return
        self._commit_map_selection(keys)
        self.statusBar().showMessage(f'Selected {len(keys)} records; {missing} unmatched dies.')

    def select_out_of_range(self):
        if self._read_only:
            keys = self._checked_keys
            if self._participating_keys is not None:
                keys = keys & self._participating_keys
            self._commit_map_selection(keys)

    def mousePressEvent(self, event):
        child = self.childAt(event.position().toPoint())
        while child is not None and child is not self:
            if isinstance(child, QAbstractScrollArea):
                return super().mousePressEvent(event)
            child = child.parentWidget()
        if event.button() == Qt.MouseButton.LeftButton:
            self._points_selected(set(), Qt.KeyboardModifier.NoModifier)
        super().mousePressEvent(event)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.FocusOut and isinstance(watched, pg.PlotWidget):
            self._flag_input_timer.stop()
            self._flag_input = ''
        if (event.type() == QEvent.Type.KeyPress
                and (not self._read_only or self._source_set_checked is not None)
                and self._selected_keys and isinstance(watched, pg.PlotWidget)
                and not event.modifiers() & (Qt.KeyboardModifier.ControlModifier |
                    Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier)):
            if self._source_set_checked is not None and event.key() == Qt.Key.Key_U:
                self._chart_edits.uncheck(self._selected_keys)
                return True
            text = event.text()
            if text and text in '0123456789-+':
                self._enter_flag_text(text)
                return True
            if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and self._flag_input:
                self._commit_flag_input()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._flag_input_timer.stop()
                self._flag_input = ''
        if (event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
                and watched.childAt(event.position().toPoint()) is None):
            self._points_selected(set(), Qt.KeyboardModifier.NoModifier)
        return super().eventFilter(watched, event)

    def _enter_flag_text(self, text):
        self._flag_input_timer.stop()
        self._flag_input = text if text in '-+' else self._flag_input + text
        candidate = self._flag_input.lstrip('+')
        allowed = [str(value) for value in self._flag_values]
        matches = [value for value in allowed if value.startswith(candidate)]
        if not matches:
            self.statusBar().showMessage('Allowed Test Flags: ' + ', '.join(allowed))
        else:
            self.statusBar().showMessage('Test Flag: ' + self._flag_input + ' (Enter to apply)')
        self._flag_input_timer.start()

    def _commit_flag_input(self):
        self._flag_input_timer.stop()
        text, self._flag_input = self._flag_input, ''
        try:
            value = int(text)
        except ValueError:
            return
        if value in self._flag_values and self._selected_keys:
            if self._source_set_checked is not None:
                self._chart_edits.set_flag(self._selected_keys, value)
            elif not self._read_only:
                self.test_flags_changed.emit({key: value for key in self._selected_keys})
            self.statusBar().showMessage(f'Test Flag: {value}')
        elif text:
            self.statusBar().showMessage('Allowed Test Flags: ' + ', '.join(map(str,self._flag_values)))

    def _set_hidden_wafers(self, hidden):
        hidden = set(hidden) & set(self._wafers)
        if hidden != self._hidden_wafers:
            self._hidden_wafers = hidden
            self.page_index = min(self.page_index, self.page_count - 1)
            self._rebuild_page()

    def _set_wafer_visible(self, wafer, visible):
        hidden = self._hidden_wafers - {wafer} if visible else self._hidden_wafers | {wafer}
        self._set_hidden_wafers(hidden)

    def _populate_wafer_menu(self):
        keys = tuple(self._wafers)
        if keys == self._wafer_menu_keys:
            return
        self._wafer_menu_keys = keys
        menu = self.wafers_button.menu()
        submenus = [action.menu() for action in menu.actions() if action.menu() is not None]
        menu.clear()
        for submenu in submenus:
            submenu.deleteLater()
        show = menu.addAction("Show All", lambda: self._set_hidden_wafers(()))
        hide = menu.addAction("Hide All", lambda: self._set_hidden_wafers(self._wafers))
        select = SpectrumViewMenu("Select Wafer", menu)
        menu.addMenu(select).setEnabled(bool(self._wafers))
        choices = {}
        for wafer in self._wafers:
            action = select.addAction(" · ".join(filter(None, wafer)) or "(Blank Wafer ID)")
            action.setCheckable(True)
            action.triggered.connect(lambda visible, identity=wafer: self._set_wafer_visible(identity, visible))
            choices[wafer] = action

        def sync():
            show.setEnabled(bool(self._hidden_wafers))
            hide.setEnabled(bool(self.wafer_count))
            for wafer, action in choices.items():
                action.setChecked(wafer not in self._hidden_wafers)

        for action in (show, hide, *choices.values()):
            action.triggered.connect(sync)
        select.aboutToShow.connect(sync)
        sync()

    def build_selection_menu(self, wafer=None):
        menu = QMenu(self)
        menu.setObjectName("spectrumTreeMenu")
        menu.setStyleSheet(
            "QMenu#spectrumTreeMenu::separator { height: 1px; "
            "background: palette(mid); margin: 5px 8px; }"
        )
        identity = wafer if wafer is not None else self._context_wafer
        if self._read_only:
            if self._source_set_checked is None:
                menu.addAction("Out-of-range result — read only").setEnabled(False)
            else:
                from .plotting.selection import populate_test_flag_menu

                selected = set(self._selected_keys)
                menu.addAction("Check Selected", lambda: self._change_plot_checks(selected, True)).setEnabled(bool(selected))
                menu.addAction("Uncheck Selected", lambda: self._chart_edits.uncheck(selected)).setEnabled(bool(selected))
                menu.addAction("Restore Unchecked Selection", self._chart_edits.restore).setEnabled(bool(self._chart_edits.unchecked))
                flags = populate_test_flag_menu(
                    menu, self._flag_values, lambda value: self._chart_edits.set_flag(selected, value),
                )
                flags.setEnabled(bool(selected) and flags.isEnabled())
            return menu
        owner = getattr(self.selection_menu_factory, "__self__", None)
        all_keys = {source.key for source in self._spectra if source.has_map_point}
        menu.addAction(
            "Check All Spectra",
            lambda: self.checks_changed.emit({key: True for key in all_keys}),
        )
        menu.addAction(
            "Uncheck All Spectra",
            lambda: self.checks_changed.emit({key: False for key in all_keys}),
        )
        menu.addSeparator()
        selected = set(self._selected_keys)
        menu.addAction("Check Selected", lambda: self._change_plot_checks(selected, True)).setEnabled(bool(selected))
        menu.addAction("Uncheck Selected", lambda: self._change_plot_checks(selected, False)).setEnabled(bool(selected))
        unselected = self._unselected_keys(identity)
        menu.addAction("Check Unselected", lambda: self.set_unselected_checked(identity, True)).setEnabled(bool(unselected))
        menu.addAction("Uncheck Unselected", lambda: self.set_unselected_checked(identity, False)).setEnabled(bool(unselected))
        menu.addAction("Restore Unchecked Selection", self._chart_edits.restore).setEnabled(bool(self._chart_edits.unchecked))
        menu.addAction("Apply Check To Similar Wafer",
                       lambda: self.apply_to_similar_wafer(identity)).setEnabled(identity is not None)

        points = {source.key for source in self._spectra if source.has_map_point
                  and (source.identity.wafer, source.identity.lot, source.identity.pad) == identity}
        selected_points = selected & points
        removed = set(self._removed_map_keys.get(identity, set()))
        menu.addSeparator()
        menu.addAction("Remove Selection",
                       lambda: self._remove_map_points(identity, selected_points)).setEnabled(bool(selected_points))
        menu.addAction("Restore Removed Selection",
                       lambda: self._restore_map_points(identity)).setEnabled(bool(removed))
        menu.addSeparator()
        menu.addAction("Apply Remove to Uncheck",
                       lambda: self._chart_edits.uncheck(removed, from_removed=True)).setEnabled(bool(removed))
        menu.addAction("Restore Applied Unchecks",
                       lambda: self._chart_edits.restore(from_removed=True)).setEnabled(
                           bool(self._chart_edits.applied_unchecks))
        menu.addSeparator()

        baseline = getattr(owner, "baseline_spectrum", None)
        set_baseline = getattr(owner, "set_selected_as_baseline", None)
        clear_baseline = getattr(owner, "clear_baseline", None)
        set_bsl = menu.addAction("Set as BSL")
        set_bsl.setEnabled(callable(set_baseline) and len(selected) == 1)
        if callable(set_baseline):
            set_bsl.triggered.connect(set_baseline)
        clear_bsl = menu.addAction("Clear BSL")
        clear_bsl.setEnabled(callable(clear_baseline) and baseline is not None)
        if callable(clear_baseline):
            clear_bsl.triggered.connect(clear_baseline)

        highlighted = set(getattr(owner, "highlighted_keys", self._highlighted_keys))
        highlight = menu.addAction("Highlight")
        highlight.setCheckable(True)
        highlight.setChecked(bool(selected) and selected <= highlighted)
        highlight.setEnabled(bool(selected))
        if owner is not None and callable(getattr(owner, "highlight_selected_spectra", None)):
            highlight.triggered.connect(owner.highlight_selected_spectra)
        else:
            highlight.triggered.connect(
                lambda checked: self.update_highlights(self._highlighted_keys | selected if checked
                                                       else self._highlighted_keys - selected))
        clear_highlight = menu.addAction("Clear Highlight")
        clear_highlight.setEnabled(bool(highlighted))
        if owner is not None and callable(getattr(owner, "clear_highlights", None)):
            clear_highlight.triggered.connect(owner.clear_highlights)
        else:
            clear_highlight.triggered.connect(lambda: self.update_highlights(set()))

        group_options = getattr(owner, "group_options", None)
        if group_options is not None and callable(getattr(group_options, "mark_menu", None)):
            wafer_keys = {source.key for source in self._spectra
                          if (source.identity.wafer, source.identity.lot, source.identity.pad) == identity}
            group_options.mark_menu(menu, wafer_keys)
        else:
            menu.addMenu("Set Mark").setEnabled(False)
        flags = menu.addMenu("Set Test Flag")
        flags.setEnabled(bool(selected))
        for value in self._flag_values:
            flags.addAction(
                "0 (Fallback)" if value == 0 else str(value),
                lambda _checked=False, value=value:
                self.test_flags_changed.emit({key: value for key in self._selected_keys}),
            )
        menu.addSeparator()
        export = menu.addAction("Export Checked Spectra…")
        exporter = getattr(owner, "choose_spectra_export", None)
        if callable(exporter):
            export.triggered.connect(exporter)
            export.setEnabled(bool(self._checked_keys))
        else:
            export.setEnabled(False)
        return menu

    def _add_map_point_actions(self, menu, wafer):
        from .plotting.selection import add_selection_actions

        if wafer is None:
            return
        flags = next((action for action in menu.actions()
                      if action.menu() is not None and action.text() == "Set Test Flag"), None)
        if flags is not None:
            menu.removeAction(flags)
        points = {s.key for s in self._spectra if s.has_map_point
                  and (s.identity.wafer, s.identity.lot, s.identity.pad) == wafer}
        add_selection_actions(menu, lambda: self._selected_keys & points,
                              lambda: self._removed_map_keys.get(wafer, set()),
                              lambda keys: self._remove_map_points(wafer, keys),
                              lambda: self._restore_map_points(wafer), set,
                              None if self._read_only and self._source_set_checked is None else self._chart_edits)
        if flags is not None:
            menu.addSeparator()
            menu.addAction(flags)

    def _unselected_keys(self, wafer):
        return {s.key for s in self._spectra if s.has_map_point
                and (s.identity.wafer, s.identity.lot, s.identity.pad) == wafer
                and s.key not in self._selected_keys}

    def set_unselected_checked(self, wafer, checked):
        keys = self._unselected_keys(wafer)
        if keys:
            self.checks_changed.emit({key: bool(checked) for key in keys})

    def apply_to_similar_wafer(self, wafer):
        from .die_selection import similar_wafer_selection
        try:
            updates, matched, skipped = similar_wafer_selection(self._spectra, wafer, self._checked_keys)
        except ValueError as error:
            self.statusBar().showMessage(str(error))
            return
        if updates:
            self.checks_changed.emit(updates)
        self.statusBar().showMessage(f"Applied to {len(matched)} similar wafers; skipped {len(skipped)}. X/Y tolerance: < 0.4 mm.")
        self.statusBar().setToolTip("\n".join(f"{' / '.join(identity)}: {reason}" for identity, reason in skipped))

    def apply_flags_to_similar_wafer(self, wafer):
        from .die_selection import similar_wafer_flags
        try:
            updates, matched, skipped = similar_wafer_flags(self._spectra, wafer, self._test_flags)
        except ValueError as error:
            self.statusBar().showMessage(str(error))
            return
        if updates:
            self.test_flags_changed.emit(updates)
        self.statusBar().showMessage(f"Applied flags to {len(matched)} similar wafers; skipped {len(skipped)}. X/Y tolerance: < 0.4 mm.")
        self.statusBar().setToolTip("\n".join(f"{' / '.join(identity)}: {reason}" for identity, reason in skipped))

    def _selection_menu_requested(self, position, wafer=None):
        self._context_wafer = wafer
        self.build_selection_menu().exec(position)

    def _change_page_size(self, value):
        self.page_size = int(value)
        self.page_index = 0
        self._rebuild_page()

    def change_page(self, delta):
        target = min(max(0, self.page_index + int(delta)), self.page_count - 1)
        if target != self.page_index:
            self.page_index = target
            self._rebuild_page()

    def show_selection(self):
        """Open or raise this map on a visible wafer containing the selection."""
        (self.showNormal if self.isMinimized() else self.show)()
        self.raise_()
        self.activateWindow()
        self._wafer_to_reveal = None
        if not self._selected_keys:
            return
        selected_wafers = {(point.identity.wafer, point.identity.lot, point.identity.pad)
                           for point in self._spectra if point.key in self._selected_keys and point.has_map_point}
        matches = [(index // self.page_size, wafer) for index, wafer in enumerate(self._visible_wafers)
                   if wafer in selected_wafers]
        if matches:
            page, self._wafer_to_reveal = next((match for match in matches if match[0] == self.page_index),
                                               matches[0])
            self.change_page(page - self.page_index)
            self._reveal_wafer_plot()

    def _reveal_wafer_plot(self):
        plot = self.wafer_plots.get(self._wafer_to_reveal)
        if plot is not None:
            self._wafer_to_reveal = None
            self.grid.activate()
            self.scroll_area.ensureWidgetVisible(plot)

    def _clear_grid(self):
        self._page_build_timer.stop()
        self._pending_page_wafers = []
        for plot in self.wafer_plots.values():
            self.grid.removeWidget(plot)
            plot.setParent(None)
            plot.deleteLater()
        self.wafer_plots = {}

    def _rebuild_page(self):
        self._clear_grid()
        start = self.page_index * self.page_size
        page_wafers = self._visible_wafers[start:start + self.page_size]
        self._pending_page_wafers = list(page_wafers)
        self._reflow_grid()
        self.page_label.setText(
            f"Page {self.page_index + 1} / {self.page_count}"
        )
        self._update_summary()
        self.previous.setEnabled(self.page_index > 0)
        self.next.setEnabled(self.page_index < self.page_count - 1)
        has_page = bool(page_wafers)
        self.empty.setText("Use Wafers to show Die Maps." if self._wafers
                           else "Load spectrum measurements to display Die Maps.")
        self.empty.setVisible(not has_page)
        self.grid.parentWidget().setVisible(has_page)
        self.scroll_area.setVisible(has_page)
        if has_page:
            self._page_build_timer.start()

    def _update_summary(self):
        self.summary_label.setText(f"{self.wafer_count} {'wafer' if self.wafer_count == 1 else 'wafers'} · {self.point_count} points")

    def _set_point_labels(self, mode):
        for plot in self.wafer_plots.values():
            plot.set_label_mode(mode)

    def _create_wafer_plot(self, title, wafer):
        return WaferPointPlot(title, checked_label="out of range" if self._read_only else "checked",
                              checked_color="#dc2626" if self._read_only else "#3E8BD8")

    def _build_next_page_batch(self):
        for _ in range(1):
            if not self._pending_page_wafers:
                return
            wafer = self._pending_page_wafers.pop(0)
            title = " · ".join(part for part in wafer if part)
            plot = self._create_wafer_plot(title, wafer)
            self._apply_display_sizes(plot)
            plot.set_label_mode(self.point_label_combo.currentIndex())
            plot.apply_theme(self.palette())
            plot.plot.installEventFilter(self)
            if not self._read_only or self._source_set_checked is not None:
                plot.plot.setToolTip(plot.plot.toolTip() + '\nSelect points and type a configured TestFlag; press Enter or pause to apply.')
            if self._source_set_checked is not None:
                plot.plot.setToolTip(plot.plot.toolTip() + '\nPress U to uncheck the selected measurement rows.')
            plot.pointSelected.connect(self._points_selected)
            plot.checkRequested.connect(self._point_check_requested)
            plot.removeRequested.connect(lambda keys, identity=wafer: self._remove_map_points(identity, keys))
            plot.selectionMenuRequested.connect(lambda position, identity=wafer: self._selection_menu_requested(position, identity))
            self._populate_wafer_plot(wafer, plot)
            index = len(self.wafer_plots)
            row, column = divmod(index, self._columns)
            self.grid.addWidget(plot, row, column)
            self.wafer_plots[wafer] = plot
            self._reveal_wafer_plot()
        if self._pending_page_wafers:
            self._page_build_timer.start()


    def _populate_wafer_plot(self, wafer, plot):
        spectra = tuple(spectrum for spectrum in self._spectra
                        if (spectrum.identity.wafer, spectrum.identity.lot, spectrum.identity.pad) == wafer)
        removed = self._removed_map_keys.get(wafer, ())
        visible = tuple(source for source in spectra if source.key not in removed)
        plot.set_data(visible, self._selected_keys, scale_spectra=spectra, checked_keys=self._checked_keys)
        plot.set_test_flags(self._test_flags)
        plot.set_highlighted(self._highlighted_keys)
        plot.set_group_labels(self._group_labels)
        plot.set_participating(self._participating_keys)
