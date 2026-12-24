"""Independent Raw-to-Reference fits for the Type2 Match display."""

from dataclasses import dataclass

import numpy as np

from ..card_source import mark2_field_labels
from ..mark2 import natural_key
from .analysis import Card, _fit_card
from .visualization import extrema_sample_indices


_COLORS = ("#347BD5", "#E28026", "#21966F", "#AD5CB7", "#D24A55", "#269CB3", "#A48224", "#7370CD")


def scatter_color(i):
    if i < len(_COLORS):
        return _COLORS[i]
    from colorsys import hsv_to_rgb
    rgb = hsv_to_rgb((int(i * 137.508) % 360) / 360, 180 / 255, 198 / 255)
    return "#" + "".join(f"{round(v * 255):02X}" for v in rgb)


@dataclass(frozen=True)
class ScatterSeries:
    label: str
    active: bool
    indices: np.ndarray
    valid_pairs: int
    card: Card | None
    bounds: tuple[float, float] | None

    def fit_labels(self):
        card = self.card
        if card is None:
            return "Fit N/A", "R² N/A"
        sign = "+" if card.intercept >= 0 else "−"
        equation = f"y = {card.slope:.6g}x {sign} {abs(card.intercept):.6g}"
        score = f"R² = {card.r_squared:.6g}" if np.isfinite(card.r_squared) else "R² N/A"
        return equation, score


def scatter_groups(plan, scope, rows):
    """Group every participating row, including pairs missing a value in some parameters."""
    grouped = scope[0] == "group"
    labels = plan.row_groups if grouped else mark2_field_labels(plan, scope[1])
    if labels is None:
        return []
    buckets = {}
    for index, row in enumerate(rows):
        buckets.setdefault(labels[row], []).append(index)
    keys = plan.group_keys if grouped else sorted(buckets, key=natural_key)
    return [(plan.label(key) if grouped else key or "(Unlabelled)",
             bool(key and key == scope[-1]), np.asarray(buckets[key], dtype=int))
            for key in keys if key in buckets]


def scatter_series(plan, scope, rows, raw, reference, limit):
    """Indices address the plotted frame, while labels address original source rows."""
    return fit_scatter_groups(scatter_groups(plan, scope, rows), raw, reference, limit)


def fit_scatter_groups(groups, raw, reference, limit=None):
    """Fit every finite pair. Only the interactive display needs a point budget."""
    valid = np.isfinite(raw) & np.isfinite(reference)
    count = max(1, int(valid.sum()))
    series = []
    for label, active, indices in groups:
        indices = indices[valid[indices]]
        x, y = raw[indices], reference[indices]
        try:
            card = _fit_card(x, y, label)
        except ValueError:
            card = None
        bounds = (float(x.min()), float(x.max())) if card else None
        # Keep small series visible and fit before sampling, even when one label dominates.
        if limit is not None:
            budget = max(6, limit * len(indices) // count)
            if len(indices) > budget:
                indices = indices[extrema_sample_indices(x, y, limit=budget)]
        series.append(ScatterSeries(label, active, indices, len(x), card, bounds))
    return series
