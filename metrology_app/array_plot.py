"""Prepare row-by-wafer arrays; keep numerical work independent of Qt."""
from concurrent.futures import ThreadPoolExecutor
import os
from dataclasses import dataclass, replace
from hashlib import sha256

import numpy as np
import pandas as pd

from .data import combined_xy_unit, coordinates, number
from .plot import PlotOptions, WaferPlot, infer_geometry, infer_wafer_geometry, prepare_surfaces

MAX_ARRAY_MAPS = 120


@dataclass
class ArrayOptions:
    x: str
    y: str
    diameter: float | None = None
    center_x: float = 0
    center_y: float = 0
    labels: bool = True
    points: bool = True
    fill_edge: bool = True
    shared_scale: bool = False
    cmap: str = "turbo"
    show_colorbar: bool = True
    contour: bool = False
    point_outline: bool = False
    smoothing: float = 0.0
    limits: tuple | None = None
    opacity: float = 1.0
    cmap_range: tuple | None = None
    point_decimals: int = 2


def prepare_array(frame, selection, options, progress=lambda *_: None, cancelled=lambda: False,
                  *, grid_resolution=None, previous_surfaces=None):
    wafers, metrics = selection["wafers"], selection["metrics"]
    if not wafers or not metrics:
        raise ValueError("Select at least one wafer and one parameter in the Data tab.")
    if len(wafers) * len(metrics) > MAX_ARRAY_MAPS:
        raise ValueError("Select up to 120 maps per array; split larger selections into batches.")
    selected = set(map(tuple, selection.get("cells", [(w, m) for w in wafers for m in metrics])))
    selected &= {(w, m) for w in wafers for m in metrics}
    if not selected:
        raise ValueError("Select at least one map box before drawing.")
    if options.x == options.y and combined_xy_unit(options.x) is None:
        raise ValueError("Choose different X and Y coordinate columns.")
    if options.diameter is not None and (not np.isfinite(options.diameter) or options.diameter <= 0):
        raise ValueError("Diameter must be a finite positive number, or Auto.")
    if "groups" in selection:
        part_rows = {key: np.asarray(selection["groups"][key], dtype=int) for key in wafers}
    else:
        ids = frame[selection["wafer_column"]].astype(str).str.strip()
        part_rows = {key: np.flatnonzero(ids == key) for key in wafers}
    parts = {key: frame.iloc[positions] for key, positions in part_rows.items()}
    plotted = {wafer for wafer, _ in selected}
    xy_by_wafer = {wafer: coordinates(parts[wafer], options.x, options.y) for wafer in wafers if wafer in plotted}
    points = pd.concat(xy_by_wafer.values()).dropna().drop_duplicates()
    if points.empty:
        raise ValueError("No valid coordinates in the selected wafers.")
    geometry = (infer_geometry(points.to_numpy()) if options.diameter is None else
                (options.center_x, options.center_y, options.diameter / 2))
    per_wafer = {}
    if options.diameter is None:
        for wafer in wafers:
            if wafer not in plotted:
                continue
            xy = xy_by_wafer[wafer].dropna().drop_duplicates()
            per_wafer[wafer] = (infer_wafer_geometry(xy.to_numpy(), (options.x, options.y))
                                if not xy.empty else (geometry, None))
    scenes = []
    pending = []
    names = {"".join(ch.lower() for ch in str(column) if ch.isalnum()): column for column in frame}
    die_column = next((names[name] for name in ("dieseq", "dieid", "diesequence", "diesequenceno", "seq")
                       if name in names), None)
    # Small arrays can afford a near screen-resolution grid, which keeps the
    # displayed surface crisp; large arrays fall back to the cheaper grid.
    if grid_resolution is None:
        grid_resolution = 400 if len(selected) <= 12 else 300 if len(selected) <= 48 else 200
    for wafer in wafers:
        part = parts[wafer]
        for metric in metrics:
            if cancelled():
                return None
            if (wafer, metric) not in selected:
                scenes.append({"wafer": wafer, "metric": metric, "skip": True, "error": ""})
                continue
            layer = xy_by_wafer[wafer].assign(value=number(part[metric]), source_row=part_rows[wafer])
            if die_column is not None:
                # Carry the source identifier through exactly the same invalid
                # coordinate/value mask as the measured points, not row numbers.
                layer["die"] = part[die_column].fillna("").astype(str)
            layer = layer.dropna(subset=["x", "y"])
            wafer_geometry, standard = per_wafer.get(wafer, (geometry, None))
            plot_options = PlotOptions(*wafer_geometry, labels=options.labels, points=options.points,
                                       fill_edge=options.fill_edge, resolution=grid_resolution,
                                       contour=options.contour, point_outline=options.point_outline,
                                       smoothing=options.smoothing, limits=options.limits,
                                       opacity=options.opacity, cmap_range=options.cmap_range,
                                       point_decimals=options.point_decimals,
                                       cmap=options.cmap, show_colorbar=options.show_colorbar)
            scene = {"wafer": wafer, "label": selection.get("labels", {}).get(wafer, wafer),
                     "caption_fields": selection.get("caption_fields", {}).get(wafer),
                     "metric": metric, "layer": layer, "options": plot_options, "error": "",
                     "standard_mm": standard, "size_note": f"≈{standard} mm" if standard else ""}
            try:
                if layer.duplicated(["x", "y"]).any():
                    raise ValueError("Duplicate coordinates in this measurement set.\nCheck the selected identity fields and input rows.")
                scene["layer"] = layer.dropna(subset=["value"]).reset_index(drop=True)
                pending.append(scene)
            except ValueError as error:
                scene["error"] = str(error)
            scenes.append(scene)
    batches = {}
    for scene in pending:
        points_key = tuple(map(tuple, scene["layer"][["x", "y"]].to_numpy(float)))
        batches.setdefault((scene["wafer"], points_key), []).append(scene)
    completed = sum(bool(scene["error"]) for scene in scenes)

    def interpolate_batch(batch):
        values = np.column_stack([scene["layer"]["value"].to_numpy(float) for scene in batch])
        xy = batch[0]["layer"][["x", "y"]].to_numpy(float)
        opt = batch[0]["options"]
        if previous_surfaces is not None:
            # A multi-output solve depends on the entire ordered batch. Only
            # reuse its numeric arrays. Rows, Die labels and scales stay fresh.
            key = (batch[0]["wafer"], tuple(s["metric"] for s in batch),
                   opt.center_x, opt.center_y, opt.radius, opt.rotation, opt.flip,
                   opt.fill_edge, opt.resolution, opt.smoothing,
                   sha256(xy.tobytes()).digest(), sha256(values.tobytes()).digest())
            for index, scene in enumerate(batch):
                scene["surface_key"] = (key, index)
            if all(s["surface_key"] in previous_surfaces for s in batch):
                return batch, [previous_surfaces[s["surface_key"]] for s in batch]
        return batch, prepare_surfaces(xy, values, opt)

    jobs = list(batches.values())
    # Each wafer is an independent numerical solve; SciPy releases the GIL while
    # it evaluates the spline, so separate wafers scale across threads without
    # changing a single interpolated value. One map stays single-threaded.
    workers = min(8, os.cpu_count() or 1)
    if len(jobs) > 1 and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = []
            for batch in jobs:
                if cancelled():
                    return None
                futures.append((batch, pool.submit(interpolate_batch, batch)))
            for batch, future in futures:
                try:
                    _batch, surfaces = future.result()
                except ValueError as error:
                    for scene in batch:
                        scene["error"] = str(error)
                    continue
                for scene, surface in zip(_batch, surfaces):
                    scene["surface"] = surface
                completed += len(_batch)
                progress(completed, len(selected))
    else:
        for batch in jobs:
            if cancelled():
                return None
            try:
                batch, surfaces = interpolate_batch(batch)
            except ValueError as error:
                for scene in batch:
                    scene["error"] = str(error)
                continue
            for scene, surface in zip(batch, surfaces):
                scene["surface"] = surface
            completed += len(batch)
            progress(completed, len(selected))
    if options.shared_scale and not options.limits:
        for metric in metrics:
            valid = [s for s in scenes if s["metric"] == metric and not s["error"] and not s.get("skip")]
            if valid:
                bounds = min(s["layer"].value.min() for s in valid), max(s["layer"].value.max() for s in valid)
                for scene in valid:
                    scene["options"].limits = bounds
    standards = sorted({s[1] for s in per_wafer.values() if s[1]})
    if options.diameter is None:
        inches = {100: 4, 200: 8, 300: 12}
        sizes = " / ".join(f"{d} mm ({inches[d]} in)" for d in standards)
        if standards and len(standards) == len(per_wafer) or len(standards) == 1 and all(s[1] for s in per_wafer.values()):
            size_summary = f"Auto ≈{sizes}; estimated from XY"
        elif standards:
            size_summary = f"Auto ≈{sizes}; other maps: size unknown"
        else:
            size_summary = "Auto extent only; physical size unknown"
    else:
        size_summary = f"Manual diameter {options.diameter:g} coordinate units"
    return {"scenes": scenes, "shape": (len(wafers), len(metrics)), "settings": options,
            "geometry": geometry, "selected_count": len(selected), "size_summary": size_summary}


def prepare_edited_maps(requests, cancelled):
    """Recompute only the requested map cells and preserve source-row identities."""
    updated = {}
    for (wafer, metric), (frame, rows, options, source, resolution) in requests.items():
        if cancelled():
            return None
        selection = {"wafers": [wafer], "metrics": [metric], "groups": {wafer: range(len(frame))},
                     "labels": {wafer: source["label"]},
                     "caption_fields": {wafer: source.get("caption_fields")}}
        try:
            result = prepare_array(frame, selection, options, cancelled=cancelled, grid_resolution=resolution)
        except ValueError as error:
            updated[(wafer, metric)] = dict(source, error=str(error))
            continue
        if result is None:
            return None
        scene, = result["scenes"]
        layer = scene["layer"]
        layer["source_row"] = np.asarray(rows, dtype=int)[layer["source_row"].to_numpy(dtype=int)]
        updated[(wafer, metric)] = scene
    return updated


def wafer_grid_shape(wafers, metrics, per_row):
    """Keep each wafer's parameters together, wrapping at the page edge."""
    across = max(1, min(wafers, per_row))
    return (wafers + across - 1) // across, metrics * across


def drawn_axes(wafers, metrics, cells):
    """Keep only the array rows and columns that contain at least one drawn cell.

    The canvas is sized from this trimmed pair, so a 2 x 2 box selection inside a
    6 x 20 grid produces a 2 x 2 canvas instead of a mostly empty one. Rows and
    columns keep their original order, so boxes that are still drawn stay
    aligned with each other.
    """
    chosen = {(wafer, metric) for wafer, metric in cells}
    kept_wafers = [wafer for wafer in wafers
                   if any((wafer, metric) in chosen for metric in metrics)]
    kept_metrics = [metric for metric in metrics
                    if any((wafer, metric) in chosen for wafer in wafers)]
    return kept_wafers, kept_metrics


def draw_array(figure, result, font_size=10):
    """All Matplotlib mutations stay on the calling (GUI) thread."""
    figure.clear()
    rows, columns = result["shape"]
    settings = result["settings"]
    axes = figure.subplots(rows, columns, squeeze=False)
    # Fixed panel spacing avoids constrained-layout solving hundreds of text bounds
    # on every zoom, font change and window resize. The margins still have to grow
    # with the plot font, otherwise larger tick labels push the outer Y label off
    # the canvas and the whole array looks off-centre.
    base_width, base_height = columns * 460, rows * 420 + 30
    grow = max(0, font_size - 10)
    left, right = 58 + 9 * grow, 78 + 6 * grow
    # Bottom margin only needs to hold ticks and the X-axis label. Interpolation
    # details remain internal metadata rather than consuming plot space.
    top, bottom = 70 + 9 * grow, 42 + 9 * grow
    figure.subplots_adjust(left=left / base_width, right=1 - right / base_width,
                           top=1 - top / base_height, bottom=bottom / base_height,
                           # The row titles sit above their axes, so larger fonts
                           # need a taller gap or they print over the axis label
                           # of the row above (visible in exported copies).
                           wspace=.42 + .02 * grow, hspace=.28 + .055 * grow)
    artists = []
    # A partial final row has no scenes for its unused wafer slots.
    for ax in axes.flat[len(result["scenes"]):]:
        ax.set_axis_off()
    for ax, scene in zip(axes.flat, result["scenes"]):
        if scene.get("skip"):
            ax.set_axis_off()
            continue
        if scene["error"]:
            ax.set_title(f'{scene["metric"]}\n{scene["label"]}', fontsize=font_size)
            ax.text(.5, .5, scene["error"], ha="center", va="center", transform=ax.transAxes,
                    fontsize=8, color="#985126", wrap=True)
            ax.set(xticks=[], yticks=[])
            continue
        plot = WaferPlot()
        plot.draw(scene["layer"], scene["metric"], scene["label"], scene["options"],
                  (settings.x, settings.y), axes=ax, prepared=scene["surface"], compact=True,
                  size_note=scene["size_note"], font_size=font_size)
        artists.append((plot, scene))
    return artists
