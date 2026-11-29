"""Individual map preparation, source identities, and non-overwriting filenames."""
from collections import Counter
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import re

from .array_plot import draw_array, drawn_axes, prepare_array
from .file_paths import filesystem_path
from .plotting.identity_labels import measurement_caption


def source_identities(frame, selection):
    if frame is None:
        return {}
    names = {re.sub(r"[^a-z0-9]", "", str(name).lower()): name for name in frame}
    columns = {"wafer": selection.get("wafer_column")}
    for field, aliases in (("lot", ("lotid", "lot", "lotno")), ("pad", ("padname", "pad"))):
        columns[field] = next((names[name] for name in aliases if name in names), None)
    values = {field: frame[name].fillna("").astype(str).str.strip().to_numpy()
              for field, name in columns.items() if name in frame}
    groups = selection.get("groups")
    if groups is None:
        groups = {}
        for index, value in enumerate(values.get("wafer", ())):
            groups.setdefault(value, []).append(index)
    return {key: {field: "-".join(dict.fromkeys(column[index] for index in groups.get(key, ())
                                                 if column[index]))
                  for field, column in values.items()}
            for key in selection["wafers"]}


def safe_component(value):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value)).strip(" .")
    return (text or "unnamed")[:80].rstrip(" .")


def map_stems(cells, labels, identities):
    bases = {}
    for key in cells:
        wafer, parameter = key
        identity = identities.get(wafer, {})
        primary = identity.get("wafer") or (str(labels.get(wafer) or wafer).splitlines() or ["unnamed"])[0]
        bases[key] = f"{safe_component(primary)}_{safe_component(parameter)}"
    counts = Counter(value.casefold() for value in bases.values())
    result = {}
    for key, base in bases.items():
        if counts[base.casefold()] > 1:
            identity = identities.get(key[0], {})
            extra = [f"{field.upper()}_{safe_component(identity[field])}" for field in ("lot", "pad")
                     if identity.get(field)]
            if extra:
                base += "_" + "_".join(extra)
        result[key] = base[:200].rstrip(" .")
    return result


class MapFileNames:
    def __init__(self, directory, extension):
        self.directory = Path(directory).expanduser().resolve()
        self.extension = extension.lower().lstrip(".")
        if self.extension not in ("png", "svg", "pdf"):
            raise ValueError("Choose PNG, SVG, or PDF.")
        self.used = {path.name.casefold() for path in filesystem_path(self.directory).iterdir()}

    def next(self, stem):
        ordinal = 0
        while True:
            suffix = f"_{ordinal}" if ordinal else ""
            name = f"{stem[:200-len(suffix)]}{suffix}.{self.extension}"
            if name.casefold() not in self.used:
                self.used.add(name.casefold())
                return self.directory / name
            ordinal += 1


def selected_batches(selection, cells, page_size):
    wafers, metrics = drawn_axes(selection["wafers"], selection["metrics"], cells)
    batches = []
    for start in range(0, len(metrics), 120):
        columns = metrics[start:start+120]
        size = min(max(1, page_size), max(1, 120//len(columns)))
        for first in range(0, len(wafers), size):
            rows = wafers[first:first+size]
            chosen = [(wafer, metric) for wafer in rows for metric in columns if (wafer, metric) in cells]
            if chosen:
                batches.append(dict(selection, wafers=rows, metrics=columns, cells=chosen))
    return batches


def prepare_export_batch(frame, selection, settings, cached, cancelled=lambda: False):
    """Pure numerical work; only missing maps are interpolated in the worker."""
    ordered = list(selection["cells"])
    missing = [key for key in ordered if key not in cached]
    scenes = {key: dict(cached[key], options=replace(cached[key]["options"]))
              for key in ordered if key in cached and "options" in cached[key]}
    if missing and not cancelled():
        try:
            result = prepare_array(frame, dict(selection, cells=missing), replace(settings), cancelled=cancelled)
            if result is not None:
                scenes.update({(scene["wafer"], scene["metric"]): scene for scene in result["scenes"]
                               if not scene.get("skip")})
        except ValueError as error:
            for wafer, metric in missing:
                scenes[wafer, metric] = {"wafer": wafer, "metric": metric, "error": str(error)}
    if cancelled():
        return []
    # Keep each exported page's shared-scale policy, including cached maps.
    if settings.shared_scale and not settings.limits:
        for metric in selection["metrics"]:
            valid = [scene for scene in scenes.values() if scene["metric"] == metric and not scene["error"]]
            if valid:
                limits = (min(scene["layer"].value.min() for scene in valid),
                          max(scene["layer"].value.max() for scene in valid))
                for scene in valid:
                    scene["options"] = replace(scene["options"], limits=limits)
    return [scenes[key] for key in ordered]


def write_map_image(scene, settings, labels, names, stem, font_size, requested_dpi):
    """Render one complete figure on Qt's owner thread using prepared surfaces."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from .appearance import MAX_EXPORT_PIXELS, export_dpi

    figure = Figure(figsize=(6.4, 6.2), dpi=100, facecolor="white")
    FigureCanvasAgg(figure)
    try:
        display = dict(scene, label=measurement_caption(scene["label"], labels))
        draw_array(figure, {"shape": (1, 1), "settings": settings, "scenes": [display]}, font_size)
        dpi = export_dpi(figure, requested_dpi, MAX_EXPORT_PIXELS)
        buffer = BytesIO()
        figure.savefig(buffer, format=names.extension, dpi=dpi, facecolor="white",
                       bbox_inches="tight", pad_inches=.18)
        # Render before creating the destination so failures leave no empty file.
        while True:
            path = names.next(stem)
            try:
                stream = filesystem_path(path).open("xb")
            except FileExistsError:
                continue
            try:
                with stream:
                    stream.write(buffer.getbuffer())
            except BaseException:
                filesystem_path(path).unlink(missing_ok=True)
                raise
            return path
    finally:
        figure.clear()
