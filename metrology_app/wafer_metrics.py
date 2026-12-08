"""Shared series definitions for single-wafer statistics and Excel reports."""

METRICS_SHEET_TITLE = "Mean&STD"
MEAN_BIAS_AUTO_RANGE = (-0.001, 0.001)
METRIC_PLOTS = {
    "wafer_r2": ("R²", ("R²",), ("#4f8bd6",)),
    "wafer_slope": ("Slope", ("Slope",), ("#e09f3e",)),
    "wafer_mean": ("Mean", ("Mean", "Reference Mean"), ("#4f8bd6", "#e09f3e")),
    "wafer_mean_bias": ("Mean Bias", ("Mean Bias",), ("#4f8bd6",)),
    "wafer_std": ("STD", ("STD", "Reference STD"), ("#4f8bd6", "#e09f3e")),
}
DEFAULT_METRIC_PLOTS = ("wafer_r2", "wafer_slope")


def report_metric_categories(summary, classification):
    fields = classification["custom_fields"]
    if fields:
        label_names = {None: "Wafer", "Wafer": "Mark2 · Wafer"}
        return tuple(label_names.get(field, field) for field in fields), summary["Metrics Labels"].tolist()
    name = classification["mark2_column"] or ("Wafer" if classification["wafer_only"] else "Wafer / Lot / PAD")
    return (name,), [(label.replace("\n", " / "),) for label in summary["Wafer"]]
