"""PyQtGraph rendering widgets for the Spectra Viewer."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QByteArray, QDataStream, QEvent, QIODevice, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QMainWindow,
    QMenu,
    QFrame,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QVBoxLayout,
    QWidget,
)

from .sme_spectra import M_COLS, ChannelKey, natural_key
from .plotting.axis_range import ManualRangeAxis, PlotAxisRangeEditor
from .plotting.gpu import configure_viewport, watch_viewport
from .plotting.curve import cache_curve_image
from .plotting.selection import BoxDrag, add_selection_actions, zoom_linked_views

HIGHLIGHT_COLOR = '#FF3D00'
TEST_FLAG_FALLBACK_COLOR = "#6b7280"
TEST_FLAG_OTHER_COLORS = (
    "#7c3aed", "#d97706", "#0891b2", "#db2777",
    "#4d7c0f", "#2563eb", "#c026d3", "#65a30d",
)


def test_flag_color(value):
    """Stable semantic colours for built-ins and distinct colours for new flags."""
    value = int(value)
    if value == 1:
        return "#15803d"
    if value == -1:
        return "#dc2626"
    if value == 0:
        return TEST_FLAG_FALLBACK_COLOR
    index = (abs(value) - 2 + (len(TEST_FLAG_OTHER_COLORS) // 2 if value < 0 else 0))
    return TEST_FLAG_OTHER_COLORS[index % len(TEST_FLAG_OTHER_COLORS)]


@dataclass(frozen=True, slots=True)
class CurveSegment:
    spectrum_key: str
    x: np.ndarray
    y: np.ndarray
    spectrum_keys: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class WaferChannelKey:
    wafer: str
    channel: ChannelKey
    lot: str = ""
    pad: str = ""
    spectrum_key: str = ""
    sme_name: str = ""
    category: str = ""
    category_value: str = ""

    @property
    def sort_key(self):
        return (natural_key(self.category), natural_key(self.category_value),
                natural_key(self.wafer), natural_key(self.lot), natural_key(self.pad),
                natural_key(self.sme_name), self.spectrum_key, *self.channel.sort_key)

    @property
    def legend_label(self):
        identity = self.sme_name or " · ".join(part for part in (self.wafer, self.lot, self.pad) if part)
        if self.category:
            category = {"folder": "Folder", "testflag": "TestFlag", "group": "Group"}.get(self.category, self.category)
            identity = f"{category}: {self.category_value}"
        return f"{identity} · {self.channel.legend_label}"


@dataclass(frozen=True, slots=True)
class CurveGroup:
    key: ChannelKey | WaferChannelKey
    color: QColor
    segments: tuple[CurveSegment, ...]


def highlight_pens(background=None):
    """Persistent Highlight styling, independent of the channel palette."""
    dark = background is not None and QColor(background).lightnessF() < .5
    return (pg.mkPen('#e6edf3' if dark else '#ffffff', width=7.5,
                     style=Qt.PenStyle.SolidLine),
            pg.mkPen(HIGHLIGHT_COLOR, width=3.2, style=Qt.PenStyle.SolidLine))


def _join_values(arrays, indices):
    """Keep one NaN separator after each independent spectrum."""
    result = np.full(sum(end - start + 1 for start, end in indices), np.nan)
    cursor = 0
    for values, (start, end) in zip(arrays, indices):
        count = end - start
        result[cursor:cursor + count] = values[start:end]
        cursor += count + 1
    return result


def _join_segments(segments, indices):
    return (_join_values((s.x for s in segments), indices),
            _join_values((s.y for s in segments), indices))


class _WavelengthAxis:
    """One immutable full axis for metrics with the same ordered source arrays."""

    def __init__(self, segments):
        # Keep the arrays alive for as long as their identities key the batch.
        self.sources = tuple(s.x for s in segments)
        self.indices = tuple((0, len(x)) for x in self.sources)
        self.values = _join_values(self.sources, self.indices)
        self.values.setflags(write=False)
        self.extent = (float(np.fmin.reduce(self.values, initial=np.inf)),
                       float(np.fmax.reduce(self.values, initial=-np.inf)))

    @cached_property
    def ordered(self):
        # Only a zoom into part of the wavelength range needs binary searches.
        return tuple(bool(np.isfinite(x).all() and (np.diff(x) >= 0).all()) for x in self.sources)


class _ViewportCurve(pg.PlotCurveItem):
    """Clip each source spectrum independently; retain full-data auto-range bounds."""

    def __init__(self, segments, *, wavelength_axes=None, **kwargs):
        self._prepare_source(segments, wavelength_axes)
        self._clip_enabled = True
        self._clip_indices = self._axis.indices
        super().__init__(x=self._source_x, y=self._source_y, connect="finite", antialias=True, **kwargs)
        self.screen_cache = None

    def release_source(self):
        # A detached Qt item can survive until cyclic GC. Release its joined
        # buffers now, without touching source arrays owned by the catalog.
        self._clip_enabled = False
        self._segments = self._clip_indices = ()
        self._axis = None
        self._source_bounds = [(None, None), (None, None)]
        self._source_x = self._source_y = None
        self.clear()

    def _prepare_source(self, segments, wavelength_axes):
        self._segments = tuple(segments)
        key = tuple(id(s.x) for s in self._segments) if wavelength_axes is not None else None
        axis = wavelength_axes.get(key) if wavelength_axes is not None else None
        if axis is None:
            axis = _WavelengthAxis(self._segments)
            if wavelength_axes is not None:
                wavelength_axes[key] = axis
        self._axis = axis
        self._source_x = axis.values
        self._source_y = _join_values((s.y for s in self._segments), axis.indices)
        # A GL job may still be reading the joined copies after zoom or removal.
        self._source_y.setflags(write=False)
        valid = np.isfinite(self._source_x) & np.isfinite(self._source_y)
        count = np.count_nonzero(valid)
        if count and count == len(valid) - len(self._segments):
            # Only separators are missing. All wavelengths contribute to bounds.
            self._dense_runs = sum(bool(len(x)) for x in axis.sources) >= 16
            self._source_bounds = [axis.extent, (float(np.fmin.reduce(self._source_y)),
                                                 float(np.fmax.reduce(self._source_y)))]
        else:
            self._dense_runs = np.count_nonzero(valid[1:] & ~valid[:-1]) + int(valid[:1].any()) >= 16
            self._source_bounds = [
                (float(values.min(where=valid, initial=np.inf)), float(values.max(where=valid, initial=-np.inf)))
                for values in (self._source_x, self._source_y)
            ] if count else [(None, None), (None, None)]

    def stroke_geometry(self):
        if (self._source_x is None or self._clip_indices != self._axis.indices
                or self._source_bounds[0][0] is None):
            return None
        return (*self._source_bounds, self._dense_runs)

    def set_segments(self, segments, wavelength_axes=None):
        self._prepare_source(segments, wavelength_axes)
        self._clip_indices = None
        self.viewRangeChanged()

    @property
    def render_pending(self):
        return self.screen_cache is not None and self.screen_cache.render_pending

    def cache_screen_image(self):
        self.screen_cache = cache_curve_image(self, screen_error=0.25 if isinstance(self, _MulticolorViewportCurve) else 0.0)

    def dataBounds(self, ax, frac=1.0, orthoRange=None):
        if self._source_x is None or (frac >= 1.0 and orthoRange is None):
            return self._source_bounds[ax]
        values, other = ((self._source_x, self._source_y) if ax == 0
                         else (self._source_y, self._source_x))
        mask = np.isfinite(values)
        if orthoRange is not None:
            mask &= (other >= orthoRange[0]) & (other <= orthoRange[1])
        values = values[mask]
        if not len(values):
            return None, None
        if frac >= 1.0:
            return float(values.min()), float(values.max())
        if frac <= 0:
            raise ValueError("frac must be positive")
        return tuple(np.percentile(values, [50 * (1 - frac), 50 * (1 + frac)]))

    def setClipToView(self, enabled):
        self._clip_enabled = bool(enabled)
        self._clip_indices = None
        self.viewRangeChanged()

    def viewRangeChanged(self, *_args):
        if self._axis is None:
            return
        view = self.getViewBox()
        indices = self._axis.indices
        if self._clip_enabled and isinstance(view, pg.ViewBox) and not view.autoRangeEnabled()[0]:
            left, right = view.viewRange()[0]
            margin = abs(view.viewPixelSize()[0]) * (self.opts["pen"].widthF() + 2)
            left, right = left - margin, right + margin
            if left > self._axis.extent[0] or right < self._axis.extent[1]:
                # Include neighbours at the stroke edges. Never search across resets.
                indices = tuple(
                    (max(0, int(np.searchsorted(segment.x, left, side="left")) - 2),
                     min(len(segment.x), int(np.searchsorted(segment.x, right, side="right")) + 2))
                    if ordered else (0, len(segment.x))
                    for segment, ordered in zip(self._segments, self._axis.ordered)
                )
        if indices == self._clip_indices:
            return
        self._clip_indices = indices
        if indices == self._axis.indices:
            x, y = self._source_x, self._source_y
        else:
            x, y = _join_segments(self._segments, indices)
        self.setData(x=x, y=y, connect="finite")


class _MulticolorViewportCurve(_ViewportCurve):
    """One scene item/image for many colors; retain native per-color export painting."""

    def __init__(self, groups, *, width, wavelength_axes=None):
        self._colored_groups = tuple(groups)
        self._components_cache = None
        self._native_curves = None
        self._line_width = width
        super().__init__((s for g in groups for s in g.segments), wavelength_axes=wavelength_axes,
                         pen=pg.mkPen("black", width=width))

    def release_source(self):
        self._colored_groups = ()
        self._components_cache = self._native_curves = None
        super().release_source()

    def set_groups(self, groups, wavelength_axes=None):
        self._colored_groups = tuple(groups)
        self._components_cache = None
        self._native_curves = None
        self.set_segments((s for g in groups for s in g.segments), wavelength_axes)

    def stroke_runs(self):
        """Vertex counts include the NaN separating each clipped spectrum."""
        slices = iter(self._clip_indices) if self._clip_indices is not None else None
        runs = []
        for group in self._colored_groups:
            size = 0
            for segment in group.segments:
                start, end = next(slices) if slices is not None else (0, len(segment.x))
                size += end - start + 1
            runs.append((size, group.color.getRgbF()))
        return tuple(runs)

    def _components(self):
        key = self._clip_indices
        if self._components_cache is not None and self._components_cache[0] == key:
            return self._components_cache[1]
        result = []
        cursor = 0
        for group in self._colored_groups:
            indices = (key[cursor:cursor + len(group.segments)] if key is not None
                       else tuple((0, len(s.x)) for s in group.segments))
            cursor += len(group.segments)
            x, y = _join_segments(group.segments, indices)
            result.append((x, y, pg.mkPen(group.color, width=self._line_width)))
        self._components_cache = key, result
        self._native_curves = None
        return result

    def raster_components(self):
        detached = []
        for x, y, pen in self._components():
            payload = QByteArray()
            stream = QDataStream(payload, QIODevice.OpenModeFlag.WriteOnly)
            stream << pen
            # _components owns these joined buffers and never mutates them.
            # Worker submissions can share that immutable snapshot; copying it
            # again for every geometry update only stalls Qt's owner thread.
            x.setflags(write=False)
            y.setflags(write=False)
            detached.append((x, y, bytes(payload)))
        return detached

    def paint(self, painter, option, widget=None):
        components = self._components()
        if self._native_curves is None:
            self._native_curves = [pg.PlotCurveItem(x=x, y=y, pen=pen, connect="finite",
                                                  antialias=self.opts["antialias"])
                                   for x, y, pen in components]
        for curve in self._native_curves:
            if isinstance(self._exportOpts, dict):
                curve.setExportMode(True, self._exportOpts)
            else:
                curve.setExportMode(False)
            curve.paint(painter, option, widget)

    def setExportMode(self, export, opts=None):
        super().setExportMode(export, opts)
        if not export:
            self._native_curves = None


class _HighlightViewportCurve(_ViewportCurve):
    """One axis overlay: paint all halos, then all cores over shared geometry."""

    def __init__(self, segments, background):
        self.halo_pen, self.core_pen = highlight_pens(background)
        self.preview_while_rendering = True
        self._native_geometry = None
        self._native_layers = ()
        # The widest stroke controls bounds padding and viewport clipping.
        super().__init__(segments, pen=self.halo_pen)

    def cache_screen_image(self):
        super().cache_screen_image()
        self.screen_cache._prepare.start(0)

    def raster_components(self):
        components = []
        for pen in (self.halo_pen, self.core_pen):
            payload = QByteArray()
            stream = QDataStream(payload, QIODevice.OpenModeFlag.WriteOnly)
            stream << pen
            components.append((self.xData, self.yData, bytes(payload)))
        return components

    def paint(self, painter, option, widget=None):
        geometry = id(self.xData), id(self.yData)
        if geometry != self._native_geometry:
            self._native_geometry = geometry
            self._native_layers = tuple(pg.PlotCurveItem(
                x=self.xData, y=self.yData, pen=pen, connect='finite', antialias=True)
                for pen in (self.halo_pen, self.core_pen))
        for curve in self._native_layers:
            curve.setExportMode(isinstance(self._exportOpts, dict), self._exportOpts)
            curve.paint(painter, option, widget)


class _ResetHandle(QSplitterHandle):
    def mouseDoubleClickEvent(self, event):
        splitter = self.splitter()
        if splitter is not None and splitter.count():
            splitter.reset_sizes()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class ResizablePlotSplitter(QSplitter):
    """A plot boundary that can be dragged and reset by double-click."""

    def __init__(self, orientation, parent=None, *, default_sizes=None):
        super().__init__(orientation, parent)
        self._default_sizes = tuple(default_sizes or ())
        self._initial_sizes_applied = False
        self.setChildrenCollapsible(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setHandleWidth(6)
        self.setOpaqueResize(False)

    def reset_sizes(self):
        if not self.count():
            return
        weights = self._default_sizes if len(self._default_sizes) == self.count() else (1,) * self.count()
        extent = self.width() if self.orientation() == Qt.Orientation.Horizontal else self.height()
        # A nested splitter can be shown before its parent assigns any space.
        # Seed proportional sizes instead of collapsing all weights to one.
        extent = extent - self.handleWidth() * (self.count() - 1)
        if extent <= 0:
            extent = 640
        self.setSizes([max(1, round(extent * weight / sum(weights))) for weight in weights])

    def showEvent(self, event):
        super().showEvent(event)
        if not self._initial_sizes_applied:
            self._initial_sizes_applied = True
            self.reset_sizes()

    def createHandle(self):
        return _ResetHandle(self.orientation(), self)


class SpectrumViewMenu(QMenu):
    """Keep checkable view choices open for successive changes."""

    def mouseReleaseEvent(self, event):
        action = self.actionAt(event.pos())
        if (event.button() == Qt.MouseButton.LeftButton and action is not None
                and action.isEnabled() and action.isCheckable()):
            action.trigger()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        action = self.activeAction()
        if (event.key() == Qt.Key.Key_Space and action is not None
                and action.isEnabled() and action.isCheckable()):
            action.trigger()
            event.accept()
            return
        super().keyPressEvent(event)


class DecimalAxisItem(ManualRangeAxis):
    """Use plain decimal/scientific labels instead of SI prefixes."""

    def __init__(self, orientation, *, parent=None):
        super().__init__(orientation, parent=parent)
        if orientation in ("left", "right"):
            self.setStyle(textFillLimits=[])

    def tickStrings(self, values, scale, spacing):
        return [f"{value * scale:.4g}" for value in values]

    def generateDrawSpecs(self, painter):
        specs = super().generateDrawSpecs(painter)
        if specs is None or self.orientation not in ("left", "right"):
            return specs
        axis, ticks, labels = specs
        line_height = painter.fontMetrics().height() + 1
        candidates = []
        for label in labels:
            rect, _, _ = label
            margin = max(0, (line_height - rect.height()) / 2)
            candidates.append((rect.top() - margin, rect.bottom() + margin, label))
        # Earliest finishing labels leave the most room for later ones.
        # The stable sort gives major ticks priority when edges coincide.
        visible, bottom = [], float("-inf")
        for top, end, label in sorted(candidates, key=lambda candidate: candidate[1]):
            if top >= bottom:
                visible.append(label)
                bottom = end
        return axis, ticks, visible


class SpectrumPlotPanel(QWidget):
    """One pyqtgraph panel with one batched curve per channel identity."""

    sigDoubleClicked = pyqtSignal(object)
    spectraSelected = pyqtSignal(object)
    uncheckRequested = pyqtSignal()
    resizeRequested = pyqtSignal()

    def __init__(
        self,
        title,
        *,
        dual=False,
        compact=False,
        context_menu=None,
        parent=None,
    ):
        super().__init__(parent)
        self.title = title
        self._analysis_mode = "original"
        self.compact = compact
        self.setMinimumSize(0, 0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.context_menu = context_menu
        self.groups: list[CurveGroup] = []
        self.secondary_groups: list[CurveGroup] = []
        self._all_groups: list[CurveGroup] = []
        self._all_secondary_groups: list[CurveGroup] = []
        self._hidden_keys = set()
        self._curve_items: list[pg.PlotCurveItem] = []
        self._highlight_items: list[pg.PlotCurveItem] = []
        self._group_items = {}
        self._highlight_groups = {}
        self._emphasis_groups = {}
        self._emphasis_items = []
        self._secondary_emphasis = None
        self._emphasized_keys = set()
        self._batch_slots = {}
        self._tight_x_range = None
        self.wavelength_range = (None, None)
        self._selected_keys: set[str] = set()
        self._removed_spectra: set[str] = set()
        self.data_point_edits = None
        self._navigation_click = False
        self._foreground = QColor("#2b2730")
        self._plot_background = QColor("#ffffff")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        axes = {"left": DecimalAxisItem("left"), "bottom": DecimalAxisItem("bottom")}
        if dual:
            axes["right"] = DecimalAxisItem("right")
        self.plot = pg.PlotWidget(axisItems=axes)
        configure_viewport(self.plot)
        self.plot.setMinimumSize(0, 0)
        if compact:
            # Label the uniformly spaced major ticks only; keep minor grid lines.
            axes["bottom"].setStyle(maxTextLevel=0)
        self.plot.getPlotItem().layout.setContentsMargins(0, 0, 0, 0)
        self.plot.getPlotItem().layout.setSpacing(1)
        self.plot.getPlotItem().vb.setDefaultPadding(0.01)
        self.plot.scene().sigMouseClicked.connect(self._scene_clicked)
        for axis_name in axes:
            self.plot.getAxis(axis_name).enableAutoSIPrefix(False)
        self.plot.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Ignored,
        )
        self.plot.getPlotItem().showButtons()
        self.plot.getPlotItem().setMenuEnabled(False, True)
        self.plot.getPlotItem().vb.getMenu(None).viewAll.triggered.connect(self.view_all)
        self.plot.getPlotItem().getViewBox().setMouseMode(pg.ViewBox.RectMode)
        self.plot.getPlotItem().autoBtn.clicked.connect(self.view_all)
        self.plot.showGrid(x=True, y=True, alpha=0.16)
        layout.addWidget(self.plot, 1)
        self.plot.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
        watch_viewport(self.plot, self)
        self.plot.installEventFilter(self)
        if dual:
            self.secondary = pg.ViewBox()
            self.plot.scene().addItem(self.secondary)
            self.plot.showAxis("right")
            self.plot.getAxis("right").linkToView(self.secondary)
            self.plot.getAxis("right").setLabel("Delta (deg)")
            self.secondary.setXLink(self.plot)
            self.secondary.setMouseEnabled(x=False, y=False)
            self.secondary.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self.plot.getPlotItem().vb.sigResized.connect(self._sync_secondary)
            self.secondary.sigStateChanged.connect(self._sync_secondary_emphasis)
            self._sync_secondary()
        else:
            self.secondary = None
        BoxDrag(self.plot, self._box_view, self._select_spectra_box, self._zoom_spectra_box, select_click=False)
        # Tick clicks take priority over the chart's point/floating-window gesture.
        self.axis_range_editor = PlotAxisRangeEditor(self.plot)
        menu = self.plot.getViewBox().getMenu(None)
        actions = []

        def populate():
            for action in actions:
                child = action.menu()
                menu.removeAction(action)
                # Baseline actions are shared with the viewer and floating windows.
                owned = child if child is not None else action
                if owned.parent() is menu:
                    owned.deleteLater()
            previous = set(menu.actions())
            add_selection_actions(menu, lambda: self._selected_keys, lambda: self._removed_spectra,
                                  self._remove_spectra, self._restore_spectra, set, self.data_point_edits,
                                  include_flags=self.context_menu is None)
            if self.context_menu is not None:
                menu.addSeparator()
                self.context_menu(menu=menu)
            actions[:] = [action for action in menu.actions() if action not in previous]
        menu.aboutToShow.connect(populate)

    def _box_view(self, point):
        view = self.plot.getViewBox()
        return view if view.sceneBoundingRect().contains(self.plot.mapToScene(point)) else None

    def _select_spectra_box(self, _view, rect, modifiers):
        scene = self.plot.mapToScene(rect).boundingRect()
        keys = set()
        for view, groups in ((self.plot.getViewBox(), self.groups), (self.secondary, self.secondary_groups)):
            if view is None:
                continue
            a, b = view.mapSceneToView(scene.topLeft()), view.mapSceneToView(scene.bottomRight())
            left, right = sorted((a.x(), b.x()))
            bottom, top = sorted((a.y(), b.y()))
            for group in groups:
                for segment in group.segments:
                    if np.any((segment.x >= left) & (segment.x <= right) &
                              (segment.y >= bottom) & (segment.y <= top)):
                        keys.update(segment.spectrum_keys or (segment.spectrum_key,))
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            keys |= self._selected_keys
        self.spectraSelected.emit(keys)

    def _zoom_spectra_box(self, view, scene):
        zoom_linked_views(view, (self.secondary,) if self.secondary is not None else (), scene)

    def _remove_spectra(self, keys):
        self._removed_spectra.update(keys)
        self.set_curves(self._all_groups, secondary=self._all_secondary_groups,
                        selected_keys=self._selected_keys - keys, hidden_keys=self._hidden_keys)

    def _restore_spectra(self):
        self._removed_spectra.clear()
        self.set_curves(self._all_groups, secondary=self._all_secondary_groups,
                        selected_keys=self._selected_keys, hidden_keys=self._hidden_keys)

    def _without_removed(self, groups):
        if not self._removed_spectra:
            return groups
        return [CurveGroup(group.key, group.color, tuple(
            segment for segment in group.segments
            if not self._removed_spectra.intersection(segment.spectrum_keys or (segment.spectrum_key,))))
                for group in groups]

    def eventFilter(self, watched, event):
        if (watched in (self.plot,self.plot.viewport()) and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_U and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            self.uncheckRequested.emit()
            return True
        if (watched is self.plot.viewport() and event.type() == QEvent.Type.Resize
                and any(item.xData is not None and len(item.xData) >= 2000
                        for item in (*self._curve_items, *self._highlight_items))):
            self.resizeRequested.emit()
        if watched is self.plot.viewport() and event.type() == QEvent.Type.MouseButtonPress:
            # PyQtGraph's A button leaves its scene click unaccepted and can
            # disappear during auto-range. Record the hit before it handles it.
            button = self.plot.getPlotItem().autoBtn
            position = self.plot.mapToScene(event.position().toPoint())
            self._navigation_click = (
                event.button() == Qt.MouseButton.LeftButton
                and button.isVisible()
                and button.contains(button.mapFromScene(position))
            )
        if (
            watched is self.plot.viewport()
            and event.type() == QEvent.Type.MouseButtonDblClick
            and event.button() == Qt.MouseButton.LeftButton
        ):
            keys = self._pick_spectra(self.plot.mapToScene(event.position().toPoint()))
            if keys:
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    if self.data_point_edits is not None:
                        self.data_point_edits.uncheck(keys)
                else:
                    self._remove_spectra(keys)
            else:
                self.sigDoubleClicked.emit(self)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def view_all(self):
        self.axis_range_editor.clear_y_ticks()
        view = self.plot.getPlotItem().getViewBox()
        view.autoRange()
        view.enableAutoRange(axis="y", enable=True)
        if self.secondary is not None:
            self.secondary.autoRange()
            self.secondary.enableAutoRange(axis="y", enable=True)
        self._fit_x_range()
        self.plot.getPlotItem().updateButtons()

    def _fit_x_range(self):
        bounds = [item.dataBounds(0) for item in self._curve_items if item.isVisible()]
        bounds = [bound for bound in bounds if bound[0] is not None]
        start, stop = self.wavelength_range
        if bounds:
            if start is None:
                start = min(low for low, _ in bounds)
            if stop is None:
                stop = max(high for _, high in bounds)
        if start is not None and stop is not None:
            self._tight_x_range = [start, stop]
            self.plot.getViewBox().setXRange(*self._tight_x_range, padding=0)

    @property
    def selected_keys(self) -> set[str]:
        return set(self._selected_keys)

    @property
    def render_pending(self):
        return any(item.render_pending for item in (*self._curve_items, *self._highlight_items, *self._emphasis_items))

    def cancel_rendering(self):
        for item in (*self._curve_items, *self._highlight_items, *self._emphasis_items):
            if item.screen_cache is not None:
                item.screen_cache.cancel()

    def apply_theme(self, palette):
        self._foreground = QColor("#2b2730")
        self._plot_background = QColor("#ffffff")
        self.plot.setBackground(self._plot_background)
        self.plot.showAxis("top")
        self.plot.showAxis("right")
        for axis_name in ("left", "bottom", "top", "right"):
            axis = self.plot.getAxis(axis_name)
            axis.setPen(self._foreground)
            axis.setTextPen(self._foreground)
        # Use a common margin within each layout so y tick text fits while
        # the panel frames stay aligned across the splitter.
        width = max(48, self.fontMetrics().horizontalAdvance("-0.123") + 8)
        self.plot.getAxis("left").setWidth(width)
        self.plot.getAxis("right").setWidth(6 if self.compact and self.secondary is None else width)
        self.plot.getAxis("top").setStyle(showValues=False)
        self.plot.getAxis("right").setStyle(
            showValues=self.secondary is not None,
        )
        self.plot.setTitle(self.display_title, color=self._foreground.name())
        self.plot.setLabel("bottom", "Wavelength (nm)")
        self.plot.setLabel("left", "")
        if self.secondary is not None:
            self.plot.getAxis("right").setLabel("")

    @property
    def display_title(self):
        suffix = {"original": "", "residual": " · Residual",
                  "average": " · Wafer Average", "3sigma": " · 3σ"}[self._analysis_mode]
        return self.title + suffix

    def set_analysis_mode(self, mode):
        if mode == self._analysis_mode:
            return
        self._analysis_mode = mode
        self.plot.setTitle(self.display_title, color=self._foreground.name())
        self.plot.getViewBox().enableAutoRange(axis="y", enable=True)
        if self.secondary is not None:
            self.secondary.enableAutoRange(axis="y", enable=True)

    def _sync_secondary(self):
        if self.secondary is None:
            return
        primary = self.plot.getViewBox()
        self.secondary.setGeometry(primary.mapRectToScene(primary.rect()))
        self.secondary.linkedViewChanged(
            self.plot.getPlotItem().vb,
            self.secondary.XAxis,
        )
        self._sync_secondary_emphasis()

    def _sync_secondary_emphasis(self, *_):
        foreground = self._secondary_emphasis
        if foreground is None or self.secondary is None:
            return
        foreground.setGeometry(self.secondary.mapRectToItem(self.plot.getPlotItem(), self.secondary.rect()))
        x_range, y_range = self.secondary.viewRange()
        foreground.setRange(xRange=x_range, yRange=y_range, padding=0)
        foreground.invertX(self.secondary.state['xInverted'])
        foreground.invertY(self.secondary.state['yInverted'])

    def set_curves(
        self,
        primary: list[CurveGroup],
        *,
        secondary: list[CurveGroup] | None = None,
        selected_keys: set[str] | None = None,
        hidden_keys=None,
        wavelength_range=(None, None),
        wavelength_axes=None,
    ):
        view = self.plot.getViewBox()
        fit_x = (wavelength_range != self.wavelength_range or self._tight_x_range is None or view.autoRangeEnabled()[0]
                 or view.viewRange()[0] == self._tight_x_range)
        self.wavelength_range = wavelength_range
        self._selected_keys = set(selected_keys or ())
        self._all_groups = list(primary)
        self._all_secondary_groups = list(secondary or ())
        self._hidden_keys = set(hidden_keys or ())
        self._visible_groups()
        self._curve_items = self._sync_items(self._group_items, wavelength_axes=wavelength_axes)
        self._highlight_items = self._sync_items(self._highlight_groups, highlight=True)
        self._emphasis_items = self._sync_items(self._emphasis_groups, emphasis=True)
        if fit_x:
            self._fit_x_range()

    def _visible_groups(self):
        self.groups = [g for g in self._without_removed(self._all_groups) if g.key not in self._hidden_keys]
        self.secondary_groups = [g for g in self._without_removed(self._all_secondary_groups) if g.key not in self._hidden_keys]

    def set_hidden_keys(self, keys):
        keys = set(keys)
        if keys == self._hidden_keys:
            return
        view = self.plot.getViewBox()
        fit_x = view.autoRangeEnabled()[0] or view.viewRange()[0] == self._tight_x_range
        self._hidden_keys = keys
        self._visible_groups()
        self._curve_items = self._sync_items(self._group_items)
        self._highlight_items = self._sync_items(self._highlight_groups, highlight=True)
        self._emphasis_items = self._sync_items(self._emphasis_groups, emphasis=True)
        if fit_x:
            self._fit_x_range()

    def _sync_items(self, existing, *, highlight=False, emphasis=False, wavelength_axes=None):
        if emphasis:
            return self._sync_emphasis_items(existing)
        selected_keys = self._selected_keys
        desired = set()
        items = []
        for axis, view, groups in ((0, self.plot.getPlotItem(), self._all_groups),
                                   (1, self.secondary, self._all_secondary_groups)):
            if view is None:
                continue
            groups = self._without_removed(groups)
            if groups and (len(groups) > 32 or self._batch_slots.get(axis)):
                slots = self._batch_slots.get(axis, {})
                if any(g.key not in slots for g in groups):
                    # Keep at most 16 contiguous batches, with stable slots when
                    # a file/legend disappears. Preserve the original overlap order.
                    size = max(8, (len(groups) + 15) // 16)
                    slots = {g.key: i // size for i, g in enumerate(groups)}
                    self._batch_slots[axis] = slots
                batches = {}
                for group in groups:
                    batches.setdefault(slots[group.key], []).append(group)
                for batch, members in batches.items():
                    visible = []
                    for group in members:
                        if group.key in self._hidden_keys:
                            continue
                        segments = tuple(s for s in group.segments if not highlight
                                         or s.spectrum_key in selected_keys or s.spectrum_keys & selected_keys)
                        if segments:
                            visible.append(CurveGroup(group.key, group.color, segments))
                    key = axis, ("batch", batch)
                    if highlight and not visible:
                        continue
                    signature = tuple((g.key, g.color.rgba(), tuple(
                        (s.spectrum_key, *((a.__array_interface__["data"][0], a.shape, a.strides, a.dtype.str)
                                           for a in (s.x, s.y))) for s in g.segments)) for g in visible)
                    previous = existing.get(key)
                    if previous is not None and not visible and not highlight:
                        # A hidden batch is still a cached source, not empty data.
                        # Restoring the channel can reuse its arrays and raster.
                        item = previous[1]
                        item.screen_cache.set_visible(False)
                        desired.add(key)
                        items.append(item)
                        continue
                    if previous is None:
                        item = _MulticolorViewportCurve(visible, width=5.0 if highlight else 1.8,
                                                        wavelength_axes=wavelength_axes)
                        view.addItem(item, ignoreBounds=highlight)
                        item.cache_screen_image()
                    else:
                        item = previous[1]
                        if previous[0] != signature:
                            item.set_groups(visible, wavelength_axes)
                    z = (20 if highlight else 0) + batch / (max(slots.values()) + 1)
                    item.setZValue(z)
                    item.screen_cache.image_item.setZValue(z)
                    item.screen_cache.set_visible(bool(visible))
                    existing[key] = signature, item
                    desired.add(key)
                    items.append(item)
                continue
            for index, group in enumerate(groups):
                segments = tuple(s for s in group.segments
                                 if not highlight or s.spectrum_key in selected_keys
                                 or s.spectrum_keys & selected_keys)
                if not segments:
                    continue
                key = axis, group.key
                # series() returns fresh NumPy views of immutable source data.
                # Compare their backing storage, not array equality or view IDs.
                signature = (group.color.rgba(), tuple(
                    (s.spectrum_key, *((a.__array_interface__["data"][0], a.shape, a.strides, a.dtype.str)
                                       for a in (s.x, s.y))) for s in segments))
                previous = existing.get(key)
                if previous is None or previous[0] != signature:
                    if previous is not None:
                        self._remove_curve(previous[1])
                    item = self._add_group(view, CurveGroup(group.key, group.color, segments),
                                           highlight=highlight, wavelength_axes=wavelength_axes)
                    existing[key] = signature, item
                item = existing[key][1]
                # Replacing one group must not change which wafer paints on top.
                z = (20 if highlight else 0) + index / (len(groups) + 1)
                item.setZValue(z)
                item.screen_cache.image_item.setZValue(z)
                item.screen_cache.set_visible(group.key not in self._hidden_keys)
                desired.add(key)
                items.append(existing[key][1])
        for key in existing.keys() - desired:
            self._remove_curve(existing.pop(key)[1])
        return items

    def _sync_emphasis_items(self, existing):
        items = []
        desired = set()
        for axis, view, groups in ((0, self.plot.getPlotItem(), self._all_groups),
                                   (1, self.secondary, self._all_secondary_groups)):
            if view is None:
                continue
            segments = tuple(segment for group in groups if group.key not in self._hidden_keys
                             for segment in group.segments
                             if segment.spectrum_key in self._emphasized_keys
                             or segment.spectrum_keys & self._emphasized_keys)
            if not segments:
                continue
            if axis == 1:
                # A secondary ViewBox is behind the primary PlotItem as a
                # whole: a high local curve z cannot cross that parent order.
                # One foreground view shares its ranges and keeps all selected
                # secondary curves above ordinary curves on either axis.
                if self._secondary_emphasis is None:
                    self._secondary_emphasis = pg.ViewBox(enableMouse=False, enableMenu=False)
                    self._secondary_emphasis.setParentItem(self.plot.getPlotItem())
                    self._secondary_emphasis.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                    self._secondary_emphasis.setAcceptHoverEvents(False)
                    self._secondary_emphasis.setZValue(30)
                self._sync_secondary_emphasis()
                view = self._secondary_emphasis
            background = self.plot.backgroundBrush().color()
            signature = (background.rgba(), tuple(
                (s.spectrum_key, *((a.__array_interface__['data'][0], a.shape, a.strides, a.dtype.str)
                                   for a in (s.x, s.y))) for s in segments))
            previous = existing.get(axis)
            if previous is None or previous[0] != signature:
                if previous is not None:
                    self._remove_curve(previous[1])
                item = _HighlightViewportCurve(segments, background)
                view.addItem(item, ignoreBounds=True)
                item.setZValue(30)
                item.cache_screen_image()
                item.screen_cache.image_item.setZValue(30)
                existing[axis] = signature, item
            desired.add(axis)
            items.append(existing[axis][1])
        for axis in existing.keys() - desired:
            self._remove_curve(existing.pop(axis)[1])
        if 1 not in desired and self._secondary_emphasis is not None:
            self._secondary_emphasis.close()
            self._secondary_emphasis.setParentItem(None)
            scene = self._secondary_emphasis.scene()
            if scene is not None:
                scene.removeItem(self._secondary_emphasis)
            self._secondary_emphasis.deleteLater()
            self._secondary_emphasis = None
        opacity = 128 / 255 if items else 1.0
        for item in self._curve_items:
            item.screen_cache.set_opacity(opacity)
        return items

    def _add_group(
        self,
        view,
        group,
        *,
        pen_style=Qt.PenStyle.SolidLine,
        highlight=False,
        wavelength_axes=None,
    ):
        if not group.segments:
            return pg.PlotCurveItem()
        curve_color = QColor(group.color)
        curve_color.setAlpha(255)
        pen = pg.mkPen(curve_color, width=5.0 if highlight else 1.8, style=pen_style)
        item = _ViewportCurve(group.segments, pen=pen, wavelength_axes=wavelength_axes)
        if highlight:
            item.setZValue(20)
        view.addItem(item, ignoreBounds=highlight)
        item.cache_screen_image()
        return item

    def set_selected_keys(self, keys):
        if set(keys) == self._selected_keys:
            return
        self._selected_keys = set(keys)
        self._highlight_items = self._sync_items(self._highlight_groups, highlight=True)

    def set_emphasized_keys(self, keys):
        if set(keys) != self._emphasized_keys:
            self._emphasized_keys = set(keys)
            self._emphasis_items = self._sync_items(self._emphasis_groups, emphasis=True)

    def _remove_curve(self, item):
        if not isinstance(item, _ViewportCurve):
            return  # Empty group placeholder was never attached to a view.
        if item.screen_cache is not None:
            item.screen_cache.dispose()
        if self._secondary_emphasis is not None and item.getViewBox() is self._secondary_emphasis:
            self._secondary_emphasis.removeItem(item)
        elif self.secondary is not None and item.getViewBox() is self.secondary:
            self.secondary.removeItem(item)
        else:
            self.plot.getPlotItem().removeItem(item)
        item.release_source()

    def _scene_clicked(self, event):
        navigation_click, self._navigation_click = self._navigation_click, False
        if (event.button() != Qt.MouseButton.LeftButton or event.double()
                or event.isAccepted() or navigation_click):
            return
        keys = self._pick_spectra(event.scenePos())
        if keys and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            keys ^= self._selected_keys
        elif keys and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            keys |= self._selected_keys
        self.spectraSelected.emit(keys)

    def _pick_spectra(self, scene_position):
        primary = self.plot.getPlotItem().vb
        best = None
        views = [(primary, self.groups)]
        if self.secondary is not None:
            views.append((self.secondary, self.secondary_groups))
        for view, groups in views:
            if not view.sceneBoundingRect().contains(scene_position):
                continue
            position = view.mapSceneToView(scene_position)
            pixel_x, pixel_y = view.viewPixelSize()
            for group in groups:
                for segment in group.segments:
                    # Distance to the displayed polyline, in pixels. Preserve NaN gaps.
                    x = (segment.x - position.x()) / max(abs(pixel_x), 1e-15)
                    y = (segment.y - position.y()) / max(abs(pixel_y), 1e-15)
                    valid = np.isfinite(x[:-1]) & np.isfinite(y[:-1])
                    valid &= np.isfinite(x[1:]) & np.isfinite(y[1:])
                    if not valid.any():
                        continue
                    ax, ay = x[:-1][valid], y[:-1][valid]
                    dx = x[1:][valid] - ax
                    dy = y[1:][valid] - ay
                    t = np.clip(-(ax * dx + ay * dy) / np.maximum(dx * dx + dy * dy, 1e-15), 0, 1)
                    distance = float(np.min(np.hypot(ax + t * dx, ay + t * dy)))
                    if best is None or distance < best[0]:
                        best = distance, segment.spectrum_keys or frozenset((segment.spectrum_key,))
        return set(best[1]) if best is not None and best[0] <= 7 else set()


class FloatingPlotWindow(QMainWindow):
    """Enlarge a single plot or the paired Psi and Delta plots."""

    def __init__(self, source: SpectrumPlotPanel, companion=None):
        super().__init__(None, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.source = source
        self.sources = (source,) if companion is None else (source, companion)
        self.resize(900, 620)
        self.panels = tuple(
            SpectrumPlotPanel(item.title, dual=item.secondary is not None,
                              compact=False, context_menu=item.context_menu)
            for item in self.sources
        )
        self.panel = self.panels[0]
        if companion is None:
            self.setCentralWidget(self.panel)
        else:
            stack = ResizablePlotSplitter(Qt.Orientation.Vertical)
            for panel in self.panels:
                stack.addWidget(panel)
            self.setCentralWidget(stack)
        for item, panel in zip(self.sources, self.panels):
            panel.data_point_edits = item.data_point_edits
            panel.uncheckRequested.connect(item.uncheckRequested.emit)
            panel.apply_theme(item.palette())
            self.sync_from(item)
        from .floating_editor import WindowPin
        self.window_pin = WindowPin(self, source.window())

    def nativeEvent(self, event_type, message):
        result = self.window_pin.native_event(event_type, message) if hasattr(self, "window_pin") else None
        return result if result is not None else (False, 0)

    def sync_from(self, source):
        title = " / ".join(item.display_title for item in self.sources)
        self.setWindowTitle(f"{title} — Spectrum Plot")
        for item, panel in zip(self.sources, self.panels):
            if source is not item:
                continue
            panel.set_analysis_mode(item._analysis_mode)
            panel.set_curves(
                item._all_groups,
                secondary=item._all_secondary_groups,
                selected_keys=item.selected_keys,
                hidden_keys=item._hidden_keys,
                wavelength_range=item.wavelength_range,
            )
            panel.set_emphasized_keys(item._emphasized_keys)

    def closeEvent(self, event):
        for panel in self.panels:
            panel.cancel_rendering()
        super().closeEvent(event)

    def apply_theme(self, palette):
        for panel in self.panels:
            panel.apply_theme(palette)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "panels"):
            self.apply_theme(self.palette())


class MuellerPanel(QWidget):
    def __init__(self, context_menu=None, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.plot_splitter = ResizablePlotSplitter(Qt.Orientation.Vertical)
        self.scroll_area = QScrollArea()
        self.scroll_area.setMinimumSize(0, 0)
        self.scroll_area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setWidget(self.plot_splitter)
        layout.addWidget(self.scroll_area)
        self.mij_plots = {
            name: SpectrumPlotPanel(f"M{index // 4 + 1}{index % 4 + 1}", compact=True, context_menu=context_menu)
            for index, name in enumerate(M_COLS)
        }
        self.row_splitters = []
        for row in range(4):
            row_splitter = ResizablePlotSplitter(Qt.Orientation.Horizontal)
            self.row_splitters.append(row_splitter)
            self.plot_splitter.addWidget(row_splitter)
            for column in range(4):
                row_splitter.addWidget(self.mij_plots[M_COLS[row * 4 + column]])

    def apply_theme(self, palette):
        for panel in self.mij_plots.values():
            panel.apply_theme(palette)

    def set_curves(self, groups_by_metric, selected_keys):
        for name, panel in self.mij_plots.items():
            panel.set_curves(
                groups_by_metric.get(name, ()),
                selected_keys=selected_keys,
            )

