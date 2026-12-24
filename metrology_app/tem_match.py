"""Type2 TEM transfer and point identity. Never derive the saved table on load."""
import hashlib
import json
import numpy as np
import pandas as pd

from .tem_data import statistics


def validate_state(state):
    """Check embedded documents before switching the active workbook."""
    from .tem_data import Layer
    try:
        if not isinstance(state, dict):
            raise ValueError
        if "layer" in state:
            Layer.from_data(state["layer"])
        for record in state.get("excluded", []):
            if not isinstance(record, list) or len(record) != 3 or not all(isinstance(v, str) for v in record):
                raise ValueError
        for columns in state.get("errors", {}).values():
            if not isinstance(columns, list) or len(columns) != 2 or not all(isinstance(c, str) for c in columns):
                raise ValueError
        for config in state.get("coordinates", {}).values():
            if any(not isinstance(row, list) or len(row) != 2 for row in config.get("rows", [])):
                raise ValueError
        if not isinstance(state.get("radius", {}), dict):
            raise ValueError
        if set(state.get("layer_plot", {})) - {"options", "axes", "overlay", "error"}:
            raise ValueError
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("Invalid embedded TEM data or settings.") from exc


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def summary(layer):
    columns = ["Wafer ID", "Site"]
    for name in layer.parameters:
        columns.extend([name, name + " PosError", name + " NegError"])
    if len(set(columns)) != len(columns):
        raise ValueError("Rename parameters that conflict with IDs or error columns.")
    rows = []
    for wafer, site, pictures in layer.sites():
        row = [wafer, site]
        for name in layer.parameters:
            stats = statistics(pic[name] for pic in pictures)
            row.extend("" if stats[k] is None else str(stats[k]) for k in ("Mean", "PosError", "NegError"))
        rows.append(row)
    return pd.DataFrame(rows, columns=columns)


def ids(frame):
    names = {str(c).replace(" ", "").lower(): c for c in frame}
    return names.get("waferid", names.get("wafer")), names.get("site", names.get("siteid"))


def parameters(frame):
    labels = ids(frame)
    return [c for c in frame if c not in labels and not str(c).endswith((" PosError", " NegError"))]


def identities(frame):
    w, s = ids(frame)
    if w is None or s is None:
        return [("", "")] * len(frame)
    return [(str(a).strip(), str(b).strip()) for a, b in zip(frame[w], frame[s])]


def error_columns(frame, name, state):
    return state.get("errors", {}).get(name, [name + " PosError", name + " NegError"])


def split_values(frame, mappings, state):
    """Mask Reference for every fit/bias consumer, keep display data aligned."""
    masked, values = frame.copy(), {}
    excluded = set(map(tuple, state.get("excluded", [])))
    keys = identities(frame)
    for mapping in mappings:
        name = mapping.reference_column
        mask = np.array([(*key, name) in excluded for key in keys], dtype=bool)
        mean = pd.to_numeric(frame[name], errors="coerce").to_numpy(float)
        masked[name] = np.where(mask, np.nan, mean)
        fields = {"TEM Mean": mean, "Excluded": mask}
        for side, column in zip(("PosError", "NegError"), error_columns(frame, name, state)):
            errors = np.full(len(frame), np.nan)
            if column in frame:
                errors = pd.to_numeric(frame[column], errors="coerce").to_numpy(float)
            fields[side] = np.where(np.isfinite(errors) & (errors >= 0), errors, np.nan)
        fields["Show errors"] = np.full(len(frame), state.get("show_errors", True))
        values[mapping.name] = fields
    return masked, values
