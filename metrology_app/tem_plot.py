"""TEM site plots. Jitter affects only the screen position, never measurements."""

from math import ceil
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MultipleLocator
from .tem_data import included, statistics

COLORS = ("#306bc9", "#db713b", "#00897b", "#885ab9", "#b34369")


class SiteCanvas(FigureCanvasQTAgg):
    def __init__(self):
        super().__init__(Figure(figsize=(9, 5), dpi=100))
        self.figure.set_facecolor("#ffffff")
        self.page = 0
        self.focus = None
        self.options = {
            "Connect points": True,
            "Show mean values": False,
            "Horizontal grid": True,
            "Error bar caps": True,
        }
        self.axes_settings = {}

    def render_sites(self, sites, parameters, overlay, error, raw, layout):
        fig = self.figure
        fig.clear()
        labels = list(dict.fromkeys(s for w, s, pics in sites)) if overlay else [s for w, s, pics in sites]
        wafers = list(dict.fromkeys(w for w, s, pics in sites))
        rows, cols = map(int, layout.split(" × "))
        size = rows * cols
        pages = max(1, ceil(len(parameters) / size))
        self.page = max(0, min(self.page, pages - 1))
        subset = parameters[self.page * size : (self.page + 1) * size]
        if self.focus in subset:
            subset = [self.focus]
            rows = cols = 1
        if not sites or not subset:
            fig.text(0.5, 0.5, "Add sites and select parameters to plot.", ha="center")
        else:
            for index, param in enumerate(subset):
                ax = fig.add_subplot(rows, cols, index + 1)
                ax.tem_parameter = param
                self.plot_site(ax, sites, param, wafers, labels, overlay, error, raw)
            fig.subplots_adjust(
                left=0.08,
                right=0.975,
                bottom=0.15 if not overlay else 0.10,
                top=0.915,
                hspace=0.68 if not overlay else 0.5,
                wspace=0.20,
            )
        self.draw_idle()
        return f"{self.page+1} / {pages}"

    def plot_site(self, ax, sites, param, wafers, labels, overlay, error, raw):
        ax.set_title(param, loc="left", fontsize=12, weight="bold", color="#20344f", pad=11)
        ax.set_axisbelow(True)
        if self.options["Horizontal grid"]:
            ax.grid(axis="y", color="#e2e8ef", linewidth=0.8)
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, colors="#53667e", labelsize=9, pad=6)
        ax.ticklabel_format(axis="y", useOffset=False)
        ax.set_xticks(range(len(labels)), labels, rotation=40 if len(labels) > 12 else 0)
        ax.set_xlim(-0.5, len(labels) - 0.5)
        ax.margins(y=0.18)
        if not overlay:
            for i, w in enumerate(wafers):
                positions = [j for j, record in enumerate(sites) if record[0] == w]
                if i:
                    ax.axvline(positions[0] - 0.5, ls="--", lw=0.9, color="#c7d1df")
                ax.text(
                    mean_position(positions),
                    -0.19,
                    w,
                    transform=ax.get_xaxis_transform(),
                    ha="center",
                    va="top",
                    fontsize=9,
                    color="#334866",
                )
        from .color_palette import colors
        state = getattr(self, "palette_state", {})
        palette = colors(list(state.get("colors", {})) or wafers, state)
        for i, wafer in enumerate(wafers if overlay else [None]):
            color = palette.get(wafer, COLORS[i % len(COLORS)])
            if overlay:
                records = {s: pics for w, s, pics in sites if w == wafer}
                groups = [records.get(label, []) for label in labels]
            else:
                groups = [pics for _, _, pics in sites]
            series = []
            for x, pics in enumerate(groups):
                cells = [pic[param] for pic in pics]
                stats = statistics(cells)
                m = stats["Mean"]
                series.append(float("nan") if m is None else m)
                if m is None:
                    continue
                if self.options["Show mean values"]:
                    ax.annotate(
                        f"{m:.3f}", (x, m), xytext=(5, 6), textcoords="offset points", fontsize=8, color=color
                    )
                if raw:
                    values = [v for row in cells for v in included(row)]
                    offsets = [
                        (j - (len(values) - 1) / 2) * 0.35 / max(1, len(values) - 1)
                        for j in range(len(values))
                    ]
                    ax.scatter(
                        [x + d for d in offsets], values, color=color, alpha=0.42, s=15, edgecolors="none"
                    )
                if error == "Min–Max":
                    lower, upper = stats["NegError"], stats["PosError"]
                elif error != "None" and stats["STD"] is not None:
                    lower = upper = int(error[1]) * stats["STD"]
                else:
                    continue
                ax.errorbar(
                    x,
                    m,
                    yerr=[[lower], [upper]],
                    fmt="none",
                    color=color,
                    elinewidth=1.1,
                    capsize=4 if self.options["Error bar caps"] else 0,
                    alpha=0.85,
                )
            ax.plot(
                series,
                marker="os^Dv"[i % 5],
                color=color,
                lw=1.6,
                ms=6.5,
                linestyle="-" if self.options["Connect points"] else "none",
                markeredgecolor="white",
                label=wafer,
                zorder=4,
            )
        settings = self.axes_settings.get(param, {})
        refs = False
        for key in ("Target", "USL", "LSL"):
            if settings.get(key) is not None:
                ax.axhline(
                    settings[key], ls="--", lw=1, color="#138670" if key == "Target" else "#c74d55", label=key
                )
                refs = True
        lo, hi = settings.get("Min"), settings.get("Max")
        bottom, top = ax.get_ylim()
        if lo is not None or hi is not None:
            ax.set_ylim(
                lo if lo is not None else min(bottom, hi - 1), hi if hi is not None else max(top, lo + 1)
            )
        if settings.get("Step"):
            ax.yaxis.set_major_locator(MultipleLocator(settings["Step"]))
        if overlay or refs:
            ax.legend(loc="lower right", fontsize=8, framealpha=0.85, ncol=min(3, len(wafers)))


def mean_position(indices):
    return (indices[0] + indices[-1]) / 2
