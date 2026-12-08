"""Local, non-floating plot docking inside one movable parameter card."""

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QFontMetricsF
from PyQt6.QtWidgets import QSplitter, QSizePolicy
from pyqtgraph.dockarea import Dock, DockArea
from pyqtgraph.dockarea.Dock import DockLabel
from .sequence_axis import WaferSpacing, space_wafer_plot


def normalize_plot_layouts(layouts):
    """Validate JSON-only UI state before handing a WKB tree to Qt docking."""
    if layouts is None:
        return {}
    if not isinstance(layouts, dict) or set(layouts) - {"preview", "final"}:
        raise ValueError("Invalid parameter plot layout stages.")
    result = {}
    allowed_names = {
        "match", "trend", "bias", "bias-percent",
        "wafer_r2", "wafer_slope", "wafer_mean", "wafer_sigma",
        "wafer_mean_bias", "wafer_sigma_bias",
    }
    for stage, parameters in layouts.items():
        if not isinstance(parameters, dict):
            raise ValueError("Invalid parameter plot layouts.")
        result[stage] = {}
        for parameter, states in parameters.items():
            if not isinstance(parameter, str) or not parameter.strip() or not isinstance(states, dict):
                raise ValueError("Invalid parameter plot layout name.")
            result[stage][parameter] = {}
            for variant, state in states.items():
                names = set(str(variant).split("|"))
                if (not names or not names <= allowed_names
                        or not isinstance(state, dict) or set(state) != {"main", "float"}
                        or state["float"] != []):
                    raise ValueError("Invalid parameter plot layout; floating plots are not supported.")
                seen = set()

                def tree(node, depth=0):
                    if depth > 7 or not isinstance(node, (tuple, list)) or len(node) != 3:
                        raise ValueError("Invalid parameter plot layout tree.")
                    kind, children, options = node
                    if kind == "dock":
                        if not isinstance(children, str) or children not in names or children in seen or options != {}:
                            raise ValueError("Invalid or repeated parameter plot.")
                        seen.add(children)
                        return [kind, children, {}]
                    if kind not in ("horizontal", "vertical") or not isinstance(children, (tuple, list)) or not 1 <= len(children) <= 4:
                        raise ValueError("Invalid parameter plot container.")
                    if not isinstance(options, dict) or set(options) != {"sizes"}:
                        raise ValueError("Invalid parameter plot sizes.")
                    sizes = options["sizes"]
                    if (not isinstance(sizes, (tuple, list)) or len(sizes) != len(children)
                            or any(type(size) is not int or size < 0 for size in sizes) or sum(sizes) <= 0):
                        raise ValueError("Invalid parameter plot sizes.")
                    return [kind, [tree(child, depth + 1) for child in children], {"sizes": list(sizes)}]

                main = tree(state["main"])
                if seen != names:
                    raise ValueError("Parameter plot layout is incomplete.")
                result[stage][parameter][variant] = {"main": main, "float": []}
    return result


class _PlotLabel(DockLabel):
    def updateStyle(self):
        if self.objectName() != "plotDragHandle":
            self.setObjectName("plotDragHandle")
        if self.styleSheet():
            self.setStyleSheet("")  # Use the workspace's light/dark theme.


def _local_drop(target, event):
    source = event.source()
    if isinstance(source, _PlotDock) and source.area is target.area:
        return True
    target.dockdrop.dragLeaveEvent(event)
    event.ignore()
    return False


class _PlotDock(Dock):
    def updateStyle(self):
        if self.widgetArea.styleSheet():
            self.widgetArea.setStyleSheet("")

    def dragEnterEvent(self, event):
        if _local_drop(self, event):
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if _local_drop(self, event):
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if _local_drop(self, event):
            super().dropEvent(event)


class ParameterPlotArea(DockArea):
    """Keep existing plot widgets; only rearrange their local Qt containers."""

    layoutChanged = pyqtSignal()
    LABEL_HEIGHT = 24

    def __init__(self, plots, *, plot_height=330, parent=None, titles=None,
                 initial_sizes=None):
        super().__init__(parent=parent)
        self.plot_height = plot_height
        self._variant = "|".join(plots)
        self._building = True
        self._default_sizes_pending = True
        self._sequence_expanded = False
        self._compact_sizes = {}
        self._compact_restore_timer = QTimer(self, singleShot=True)
        self._compact_restore_timer.timeout.connect(self._restore_compact_sizes)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        all_titles = {
            "match": "Match", "trend": "Trend", "bias": "Bias",
            "bias-percent": "Bias %", "wafer_r2": "R²", "wafer_slope": "Slope",
            "wafer_mean": "Wafer Mean", "wafer_sigma": "Wafer Sigma",
            "wafer_statistics_bias": "Wafer Bias",
        }
        titles = {name: (titles or all_titles).get(name, name) for name in plots}
        self._initial_sizes = tuple(initial_sizes) if initial_sizes is not None else None
        for name, plot in plots.items():
            label = _PlotLabel("::  " + titles[name])
            label.setFixedHeight(self.LABEL_HEIGHT)
            label.setCursor(Qt.CursorShape.OpenHandCursor)
            label.setToolTip("Drag to a plot's left/right edge to reorder, or top/bottom edge to stack.\n"
                             "Plots stay inside this parameter. Drag the gaps to resize.")
            label.setAccessibleName(f"Move {titles[name]} plot")
            label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            label.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
            for position, text in (("left", "Move to left edge"), ("right", "Move to right edge"),
                                   ("top", "Move to top row"), ("bottom", "Move to bottom row")):
                action = QAction(text, label)
                action.triggered.connect(lambda _checked=False, p=position, l=label:
                                         l.dock.area.moveDock(l.dock, p, None))
                label.addAction(action)
            dock = _PlotDock(name, label=label, autoOrientation=False,
                             size=(340 if name == "match" else 500, plot_height))
            dock.setObjectName("parameterPlotDock")
            # The destination overlay is enough feedback; a drag border would
            # change container minimum sizes while capturing the new layout.
            dock.dragStyle = ""
            dock.setMinimumHeight(plot_height + self.LABEL_HEIGHT)
            dock.setMinimumWidth(120)
            dock.dockdrop.removeAllowedArea("center")  # Never hide plots in tabs.
            plot.setMinimumWidth(0)
            plot.setMaximumWidth(16777215)
            plot.setFixedHeight(plot_height)
            plot.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            dock.addWidget(plot)
            dock.layout.setAlignment(plot, Qt.AlignmentFlag.AlignTop)
            self.addDock(dock, "right")
        self._building = False
        self._sync_height()

    def set_plot_height(self, height):
        """Reserve a readable plot frame when a hierarchy needs a taller footer."""
        height = int(height)
        if height == self.plot_height:
            return
        self.plot_height = height
        for dock in self.docks.values():
            dock.setMinimumHeight(height + self.LABEL_HEIGHT)
            for plot in dock.widgets:
                plot.setFixedHeight(height)
        self._sync_height()

    def set_sequence_expanded(self, enabled, wafer_width=0):
        """Give sequence captions room without replacing plots or docking."""
        enabled = bool(enabled)
        self._compact_restore_timer.stop()
        if enabled and not self._sequence_expanded:
            self._compact_sizes = {splitter: splitter.sizes() for splitter in self.findChildren(QSplitter)}
            self._compact_width = self.width()
            self._compact_dock_widths = {name: dock.width() for name, dock in self.docks.items()}
        self._sequence_expanded = enabled
        scale = 1.0
        if enabled and wafer_width and self.parentWidget() is not None:
            scale = self.parentWidget().width() / max(1, self._compact_width)
        match = self.docks["match"]
        match_width = round(self._compact_dock_widths["match"] * scale) if enabled else 120
        match.setMinimumWidth(match_width)
        match.setMaximumWidth(match_width if enabled else 16777215)
        for name, dock in self.docks.items():
            if name == "match":
                continue
            plot = dock.widgets[0]
            spans = getattr(getattr(plot, "_wafer_axis", None) or plot.getAxis("bottom"), "spans", ())
            if hasattr(plot, "_group_tick_data"):
                if enabled and wafer_width:
                    plan, scope = plot._group_spacing_plan
                    spans = []
                    start = .5
                    for part in plan.trend_spans(scope):
                        end = start + len(part["rows"])
                        spans.append((start, end, ""))
                        start = end
                else:
                    spans = [*plot._group_tick_data[1], *plot._group_tick_data[2]]
            width = 0
            spacing = None
            if enabled and spans:
                axis = plot.getAxis("bottom")
                metrics = QFontMetricsF(axis.style.get("tickFont") or plot.font())
                limits = (min(start for start, _, _ in spans), max(end for _, end, _ in spans))
                spacing = WaferSpacing(spans, limits, metrics.horizontalAdvance, wafer_width=wafer_width)
                base = max(360, round(self._compact_dock_widths[name] * scale)) if wafer_width else 160
                width = max(360, base + spacing.width)
            space_wafer_plot(plot, spacing)
            plot.setMinimumWidth(width)
            dock.setMinimumWidth(max(120, width))

        def minimum_width(node):
            if isinstance(node, Dock):
                return node.minimumWidth()
            sizes = [minimum_width(node.widget(i)) for i in range(node.count())]
            return sum(sizes) + node.handleWidth() * (len(sizes) - 1) if node.type() == "horizontal" else max(sizes, default=0)
        self.setMinimumWidth(minimum_width(self.topContainer) if enabled else 0)
        if not enabled and self._compact_sizes:
            self._compact_restore_timer.start(0)

    def _restore_compact_sizes(self):
        # Only surviving splitters are restored. A plot deliberately moved
        # while expanded retains its new container instead of being moved back.
        self._building = True
        try:
            for splitter in self.findChildren(QSplitter):
                if splitter in self._compact_sizes:
                    splitter.setSizes(self._compact_sizes[splitter])
        finally:
            self._building = False
        self._compact_sizes = {}

    def makeContainer(self, typ):
        container = super().makeContainer(typ)
        if isinstance(container, QSplitter):
            container.setObjectName("parameterPlotSplitter")
            container.setHandleWidth(6)
            container.setChildrenCollapsible(False)
            container.splitterMoved.connect(self._splitter_changed)
        return container

    def _splitter_changed(self, *_args):
        if not self._building:
            self._default_sizes_pending = False
            self.layoutChanged.emit()

    def moveDock(self, dock, position, neighbor):
        if (dock.area is not self or neighbor is dock or position not in ("left", "right", "top", "bottom")
                or (neighbor is not None and neighbor is not self and neighbor.area is not self)):
            return
        super().moveDock(dock, position, neighbor)
        self._default_sizes_pending = False
        self._sync_height()
        if not self._building:
            self.layoutChanged.emit()

    def floatDock(self, dock):
        # Double-clicking a drag label must not detach a workbook-owned plot.
        return

    def _sync_height(self):
        def height(node):
            if isinstance(node, Dock):
                return self.plot_height + self.LABEL_HEIGHT
            children = [height(node.widget(i)) for i in range(node.count())]
            if node.type() == "vertical":
                return sum(children) + node.handleWidth() * (len(children) - 1)
            return max(children, default=0)
        if self.topContainer is not None:
            self.setFixedHeight(height(self.topContainer))

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_default_sizes()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "_default_sizes_pending", False):
            self._apply_default_sizes()
            QTimer.singleShot(0, self._apply_default_sizes)

    def _apply_default_sizes(self):
        if self._default_sizes_pending and isinstance(self.topContainer, QSplitter):
            count = self.topContainer.count()
            if (self._initial_sizes is not None
                    and len(self._initial_sizes) == count):
                self.topContainer.setSizes(list(self._initial_sizes))
                for index in range(count):
                    self.topContainer.setStretchFactor(index, 1)
                return
            total = self.width() - self.topContainer.handleWidth() * (count - 1)
            match_width = min(340, max(1, total - 180 * (count - 1)))
            other = max(1, (total - match_width) // max(1, count - 1))
            self.topContainer.setSizes([match_width] + [other] * (count - 1))
            for index in range(count):
                self.topContainer.setStretchFactor(index, 0 if index == 0 else 1)

    def restoreState(self, state):
        state = normalize_plot_layouts({"preview": {"parameter": {self._variant: state}}})["preview"]["parameter"][self._variant]
        self._building = True
        try:
            super().restoreState(state)
            self._default_sizes_pending = False
            self._sync_height()
        finally:
            self._building = False

    def dragEnterEvent(self, event):
        if _local_drop(self, event):
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if _local_drop(self, event):
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if _local_drop(self, event):
            super().dropEvent(event)
