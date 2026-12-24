"""Projection of full OCD and paired TEM sources onto physical wafer radii."""
from dataclasses import dataclass
import math
import numpy as np
import pandas as pd

from .color_palette import colors
from .tem_match import ids, identities, split_values

MARKERS = {"circle": "o", "diamond": "D", "x": "x", "square": "s", "triangle": "^", "plus": "+"}
STYLES = {"OCD": ["circle", 4], "TEM": ["diamond", 9], "TEM (Excluded)": ["x", 11]}


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def coordinates(raw, config):
    if config.get("manual"):
        return config.get("rows", [])
    def column(name):
        return raw[name].tolist() if name in raw else [""] * len(raw)
    return list(zip(column(config.get("x")), column(config.get("y"))))


def distance(row):
    x, y = map(number, row)
    return number(math.hypot(x, y)) if x is not None and y is not None else None


def wafers(raw):
    column = ids(raw)[0]
    return raw[column].astype(str).str.strip().tolist() if column else ["Wafer"] * len(raw)


def dies(raw):
    name = next((c for c in raw if c.lower().replace(" ", "") in ("dieseq", "dieid")), None)
    return raw[name].astype(str).tolist() if name else [""] * len(raw)


@dataclass
class Radius:
    parameters: list
    palette: dict
    settings: dict
    points: list
    invalid: list
    message: str
    unavailable: list

    def series(self, parameter):
        for kind, default in STYLES.items():
            for wafer, color in self.palette.items():
                points = [p for p in self.points if p["wafer"] == wafer and p["kind"] == kind
                          and p["parameter"] == parameter]
                if points:
                    yield wafer + " " + kind, color, self.settings.get(kind, default), points


def project(book, result):
    raw = result.group_plan.raw
    config = book.tem.get("coordinates", {}).get(book.result_mode, {})
    settings = book.tem.get("radius", {})
    xy = coordinates(raw, config)
    labels, seq = wafers(raw), dies(raw)
    palette = colors(labels, settings.get("palette", {}))
    names = [p for p in book.parameter_order if p in settings.get("parameters", result.parameter_names)]
    out = Radius(names, palette, settings, [], [], "", [])
    if len(xy) != len(raw):
        out.message = f"Raw Data: {len(raw)} rows · Manual coordinates: {len(xy)} rows\nCoordinates retained."
        return out
    out.invalid = [i+1 for i, row in enumerate(xy) if distance(row) is None]
    if len(out.invalid) == len(raw):
        out.message = "Choose physical X and Y coordinates in mm."
        return out
    alignment = result.id_alignment
    keys = identities(alignment.reference)
    _, values = split_values(alignment.reference, book.mappings, book.tem)
    from .match_groups import participation_rows
    allowed = (set(participation_rows(raw, result.group_plan.state["data_selection"]))
               if settings.get("selection") else range(len(raw)))
    shown = settings.get("wafers", palette)
    for m in book.mappings:
        p = m.name
        if p not in names:
            continue
        ocd = pd.to_numeric(raw[m.raw_column], errors="coerce").to_numpy(float)
        if book.result_mode == "preview":
            card = result.card(p)
            if not np.isfinite([card.slope, card.intercept]).all():
                out.unavailable.append(p)
                continue
            ocd = ocd*card.slope + card.intercept
            if result._offset_labels:
                from .card_source import mark2_field_labels
                field = result._card_source["mark2_offset"]["field"]
                offsets = mark2_field_labels(result.group_plan, field)
                if offsets is not None:
                    ocd += result._offset_values(p, offsets)
        fields = values[p]
        for i, row in enumerate(xy):
            r = distance(row)
            if r is None or i not in allowed or labels[i] not in shown:
                continue
            base = dict(row=i, parameter=p, wafer=labels[i], die=seq[i], x=float(row[0]), y=float(row[1]), radius=r)
            val = number(ocd[i])
            if val is not None:
                out.points.append(dict(base, kind="OCD", value=val))
            mean, excluded = number(fields["TEM Mean"][i]), bool(fields["Excluded"][i])
            if (mean is None or not settings.get("tem", True)
                    or (excluded and not settings.get("excluded", True))):
                continue
            out.points.append(dict(base, site=keys[i][1], kind="TEM (Excluded)" if excluded else "TEM",
                                   value=mean, ocd=val, bias=None if excluded or val is None else val-mean,
                                   pos=number(fields["PosError"][i]), neg=number(fields["NegError"][i])))
    return out


def draw(axis, model, p):
    from matplotlib.ticker import MultipleLocator
    opts = model.settings
    axis.set(xlabel="Radius (mm)", ylabel=p, title=p)
    if p in model.unavailable:
        axis.text(.5, .5, "Cannot apply Card", transform=axis.transAxes, ha="center")
    for name, color, (shape, size), pts in model.series(p):
        x, y = zip(*[(pt["radius"], pt["value"]) for pt in pts])
        layer = 2 if pts[0]["kind"] == "OCD" else 4
        artist = axis.scatter(x, y, s=size**2, marker=MARKERS[shape], color=color, label=name, zorder=layer)
        artist.tem_points = pts
        if layer == 4 and opts.get("errors"):
            errors = [[pt[k] or 0 for pt in pts] for k in ("neg", "pos")]
            axis.errorbar(x, y, yerr=errors, fmt="none", color=color, zorder=3, linewidth=1)
    if opts.get("grid", True):
        axis.grid(True, alpha=.3)
    else:
        axis.grid(False)
    for which, limits in ((axis.xaxis, opts.get("xaxis", [0, 150, None])),
                          (axis.yaxis, opts.get("yaxis", {}).get(p, [None]*3))):
        lo, hi, step = limits
        (axis.set_xlim if which is axis.xaxis else axis.set_ylim)(lo, hi)
        if step:
            which.set_major_locator(MultipleLocator(step))
    if opts.get("legend", True) and axis.get_legend_handles_labels()[0]:
        axis.legend(loc="upper center", bbox_to_anchor=(.5, -.22), fontsize=8, ncol=3, frameon=False)
