"""Fit and validate optional Dynamic trends without changing measurement data."""

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import least_squares


METHODS = {
    "raw": "None / Raw",
    "drift": "Drift Detrend",
    "linear": "Linear Detrend",
    "exponential": "Exponential Detrend",
    "mean_drift": "Mean Drift Detrend",
    # Keep the existing method IDs for saved workbooks.
    "common_linear": "Mean Linear Detrend",
    "common_exponential": "Mean Exponential Detrend",
}

MIN_LINEAR_CYCLES = 4
MIN_EXPONENTIAL_CYCLES = 6
MIN_R_SQUARED = .5
MIN_AMPLITUDE_TO_NOISE = 2
MIN_EXPONENTIAL_IMPROVEMENT = .1

VALIDATION_HELP = (
    f"Linear requires {MIN_LINEAR_CYCLES} finite Cycles and exponential requires {MIN_EXPONENTIAL_CYCLES}.\n"
    "Trend amplitude is the signed fitted change over the measured Cycles.\n"
    f"A fit needs R² at or above the configured minimum (default {MIN_R_SQUARED:g}) "
    f"and an absolute change ≥ {MIN_AMPLITUDE_TO_NOISE} × residual sample SD.\n"
    "Exponential fits must converge with tau between half the smallest Cycle gap and 10 × the Cycle span.\n"
    f"They must also reduce squared error by at least {MIN_EXPONENTIAL_IMPROVEMENT:.0%} versus linear.\n"
    "At R² minimum 0, skip quality checks for converged fits. Minimum Cycle counts still apply.\n"
    "Mean methods use the arithmetic mean of all available Dies at each Cycle.\n"
    "Drift uses (last − first) / (Cycle count − 1) without a fit or R² threshold.\n"
    "Corrections are relative to the first Cycle."
)


@dataclass(frozen=True)
class DetrendResult:
    method: str
    raw_sigma: float | None
    status: str
    sigma: float | None = None
    amplitude: float | None = None
    r_squared: float | None = None
    parameters: dict = field(default_factory=dict)
    fitted: np.ndarray | None = None
    corrected: np.ndarray | None = None

    @property
    def valid(self):
        return self.corrected is not None


def _linear_fit(x, y):
    x_centered = x - x.mean()
    slope = np.dot(x_centered, y - y.mean()) / np.dot(x_centered, x_centered)
    return y.mean() - slope * x.mean(), slope


def _saturation(x, initial, amplitude, tau):
    return initial - amplitude * np.expm1(-x / tau)


def _exponential_fit(x, y, linear_residual):
    """Fit on normalized axes so the optimizer does not depend on measurement units."""
    span = x[-1]
    scale = np.ptp(y)
    time = x / span
    values = (y - y[0]) / scale
    lower_tau = np.min(np.diff(time)) / 2
    upper_tau = 10.0
    residual_mad = np.median(np.abs(linear_residual - np.median(linear_residual)))
    try:
        fit = least_squares(
            lambda params: _saturation(time, *params) - values,
            [0, values[-1], 1 / 3], bounds=([-np.inf, -np.inf, lower_tau], [np.inf, np.inf, upper_tau]),
            loss="soft_l1", f_scale=max(.01, 1.4826 * residual_mad / scale), x_scale="jac",
            max_nfev=200,
        )
    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
        return None, "Fit failed"
    if not fit.success or not np.isfinite(fit.x).all():
        return None, "Fit did not converge"
    initial, amplitude, tau = fit.x
    coefficients = (y[0] + initial * scale, amplitude * scale, tau * span)
    if (tau <= 1.01 * lower_tau or tau >= .99 * upper_tau
            or np.linalg.matrix_rank(fit.jac) < 3):
        return coefficients, "Unresolved exponential time constant"
    return coefficients, ""


def _fit_trend(x, y, exponential, min_r_squared, fit_cache):
    """Return fitted values on the input Cycle grid plus the validation diagnostics."""
    observed = np.isfinite(y)
    cycles, values = x[observed], y[observed]
    minimum = MIN_EXPONENTIAL_CYCLES if exponential else MIN_LINEAR_CYCLES
    if len(cycles) < minimum:
        return None, {}, None, f"Fewer than {minimum} fit cycles"
    if np.ptp(values) <= np.finfo(float).eps * np.max(np.abs(values)) * 8:
        return None, {}, None, "No measurable trend"

    start = cycles[0]
    shifted = cycles - start
    initial, slope = _linear_fit(shifted, values)
    linear_residual = values - (initial + slope * shifted)
    parameters = {"x0": start, "y0": initial, "slope": slope}
    fitted = initial + slope * (x - start)
    status = ""
    if exponential:
        # R² only affects validation. Reuse the solver output for identical observations.
        key = (shifted.tobytes(), values.tobytes())
        if key not in fit_cache:
            fit_cache[key] = _exponential_fit(shifted, values, linear_residual)
        coefficients, status = fit_cache[key]
        if coefficients is None:
            return None, {}, None, status
        initial, amplitude, tau = coefficients
        parameters = {"x0": start, "y0": initial, "A": amplitude, "tau": tau}
        fitted = _saturation(np.maximum(x - start, 0), initial, amplitude, tau)

    fitted[(x < start) | (x > cycles[-1])] = np.nan
    fitted_observed = fitted[observed]
    residual = values - fitted_observed
    sse = np.dot(residual, residual)
    centered = values - values.mean()
    r_squared = 1 - sse / np.dot(centered, centered)
    amplitude = abs(fitted_observed[-1] - fitted_observed[0])
    if min_r_squared == 0:
        status = ""  # A finite, converged fit is available even at a tau bound.
    elif not status:
        if r_squared < min_r_squared:
            status = f"Fit R² below {min_r_squared:.2f}"
        elif amplitude < MIN_AMPLITUDE_TO_NOISE * residual.std(ddof=1):
            status = "Weak trend relative to scatter"
        elif exponential and sse >= (1 - MIN_EXPONENTIAL_IMPROVEMENT) * np.dot(linear_residual, linear_residual):
            status = "Exponential fit does not improve on linear"
    return fitted, parameters, float(r_squared), status


def _trend(x, values, method, min_r_squared, fit_cache):
    if method in ("drift", "mean_drift"):
        if len(values) < 2 or not np.isfinite(values[[0, -1]]).all():
            return None, {}, None, "Drift requires finite first and last Cycles"
        step = (values[-1] - values[0]) / (len(values) - 1)
        fitted = values[0] + step * np.arange(len(values))
        fitted[-1] = values[-1]
        return fitted, {"step": step}, None, ""
    return _fit_trend(x, values, method.endswith("exponential"), min_r_squared, fit_cache)


def _die_result(method, values, trend, shared):
    observed = np.isfinite(values)
    if observed.sum() < 2:
        return DetrendResult(method, None, "Fewer than 2 measurement cycles")
    raw_sigma = float(3 * values[observed].std(ddof=1))
    fitted, parameters, r_squared, status = trend
    diagnostics = dict(parameters=parameters, r_squared=r_squared)
    if fitted is None:
        return DetrendResult(method, raw_sigma, status, **diagnostics)
    curve = fitted[np.isfinite(fitted)]
    diagnostics["amplitude"] = float(curve[-1] - curve[0])
    if status:
        return DetrendResult(method, raw_sigma, status, **diagnostics)

    # A shared curve has one origin even when an individual Die starts later.
    if "step" in parameters:
        drift = parameters["step"] * np.arange(len(values))
    else:
        drift = fitted - curve[0]
    corrected = values - drift
    if method == "drift":
        corrected[-1] = values[0]
    sigma = float(3 * corrected[observed].std(ddof=1))
    display_fit = fitted.copy()
    if shared:
        display_fit += (values[observed] - fitted[observed]).mean()
    display_fit[~observed] = np.nan
    return DetrendResult(method, raw_sigma, "Valid", sigma=sigma,
                         fitted=display_fit, corrected=corrected, **diagnostics)


def detrend(table, method, *, min_r_squared=MIN_R_SQUARED, fit_cache=None):
    """Compute one result per Die from a numeric Cycle × Die table in Cycle order."""
    if method == "raw":
        return {}
    if method not in METHODS:
        raise ValueError(f"Unknown Dynamic detrend method: {method}")
    if not 0 <= min_r_squared <= 1:
        raise ValueError("Detrend minimum R² must be between 0 and 1.")
    x = table.index.to_numpy(dtype=float)
    if not np.isfinite(x).all() or (np.diff(x) <= 0).any():
        raise ValueError("Detrend requires unique, increasing numeric Cycle values.")
    values = table.to_numpy(dtype=float, copy=True)
    values[~np.isfinite(values)] = np.nan
    if fit_cache is None:
        fit_cache = {}
    shared = method in ("mean_drift", "common_linear", "common_exponential")
    if shared:
        counts = np.isfinite(values).sum(axis=1)
        means = np.full(len(x), np.nan)
        np.divide(np.nansum(values, axis=1), counts, out=means, where=counts > 0)
        trend = _trend(x, means, method, min_r_squared, fit_cache)

    results = {}
    for die, column in zip(table.columns, values.T):
        if not shared:
            trend = _trend(x, column, method, min_r_squared, fit_cache)
        results[die] = _die_result(method, column, trend, shared)
    return results
