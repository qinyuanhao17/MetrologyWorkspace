"""Export an SPM analysis without recomputing matches, fits or control limits."""
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .excel_export import save_atomic
from .archive_link import IDENTITY_LOOKUP, NON_PARAMETER_NAMES
from .results_bias import compact, numeric_column


_SPECTRUM_FIELDS = NON_PARAMETER_NAMES | {
    "cursmefilepath", "smefilepath", "smepath", "smefile", "filepath", "spectrumid",
    "spectrumname", "reftype", "seqinfo", "logicalid", "radius", "radiusfraction",
    "x", "y", "azi", "aoi", "channel", "channelid", "wavelength", "measuredat",
    "gof", "ngof", "mse", "rmse", "r2", "fittime", "regiter", "qualityscore",
}


def _spectrum_columns(frame, plan, reference, report, similarity):
    """Use Results order and values. Supplement missing fields only from matched REF."""
    measured = set(plan.model_columns) | set(plan.ref_columns)
    fields = {"Sample #": range(1, len(frame) + 1)}
    seen = set()
    for name in frame.columns:
        key = compact(name)
        if name in measured or name == similarity:
            continue
        if key in IDENTITY_LOOKUP or key in _SPECTRUM_FIELDS:
            fields[name] = frame[name].to_numpy(dtype=object)
            seen.add(IDENTITY_LOOKUP.get(key, key))
    if reference is not None and report is not None:
        for name in reference.source_columns:
            key = compact(name)
            role = IDENTITY_LOOKUP.get(key, key)
            if role in seen or (key not in IDENTITY_LOOKUP and key not in {"testflag", "reftype"}):
                continue
            values = []
            for hits in report.selected:
                cells = {reference.source_rows[i].get(name, "") for i in hits}
                cells.discard("")
                values.append(cells.pop() if len(cells) == 1 else None)
            if any(v is not None for v in values):
                fields[f"REF · {name}"] = values
                seen.add(role)
    if similarity and similarity not in measured:
        fields[similarity] = numeric_column(frame, similarity)
    return fields


def _table(book, title, headers, rows, *, pair_start=None, frozen="B2"):
    headers = tuple(headers)
    if len(headers) > 16384:
        raise ValueError(f"{title} 超出 Excel 列数上限")
    sheet = book.create_sheet(title)
    sheet.freeze_panes = frozen
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.tabColor = "008677" if pair_start is not None else "285680"
    sheet.row_dimensions[1].height = 24
    fills = [PatternFill("solid", fgColor=c) for c in ("20476B", "007A70")]
    font = Font(name="Calibri", bold=True, color="FFFFFF")
    widths = [max(14, len(str(h)) + 5) for h in headers]
    for j, header in enumerate(headers, 1):
        cell = sheet.cell(1, j, str(header))
        cell.data_type = "s"
        cell.font = font
        result_column = pair_start is not None and j > pair_start and (j - pair_start) % 2 == 0
        cell.fill = fills[int(result_column)]
    measurement_font = Font(name="Calibri", size=11, color="163450")
    band = PatternFill("solid", fgColor="EDF5F8")
    for i, row in enumerate(rows, 2):
        if i > 1048576:
            raise ValueError(f"{title} 超出 Excel 行数上限")
        for j, value in enumerate(row, 1):
            cell = sheet.cell(i, j)
            if i % 2 == 0:
                cell.fill = band
            if pair_start is not None and j > pair_start:
                # Keep even an entirely missing last spectrum as an Excel row.
                cell.font = measurement_font
            if pd.isna(value) or (isinstance(value, float) and not np.isfinite(value)):
                continue
            if isinstance(value, (int, np.integer)) and abs(value) >= 10**15:
                value = str(value)  # Excel only preserves 15 significant digits in numbers.
            if isinstance(value, str):
                if len(value) > 32767:
                    raise ValueError(f"{title} {cell.coordinate} 文本超出 Excel 长度限制")
                cell.value = value
                cell.data_type = "s"  # source strings must never become formulas
                widths[j-1] = max(widths[j-1], len(value) + 3)
            else:
                cell.value = value
            if headers[j-1] in ("Fail %", "Blocked %"):
                cell.number_format = "0.00%"
    for j, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(j)].width = min(width, 65)
    sheet.auto_filter.ref = sheet.dimensions


def export_spm(path, *, frame, plan, records, reference, aligned, report, analyses, similarity,
               exclusions, scopes, errors, specs, fallbacks, settings):
    names = plan.parameters
    if not names or frame.empty:
        raise ValueError("请先导入 Results 并配置 REF 和模型参数列。")
    book = Workbook()
    book.remove(book.active)
    count = len(frame)
    fields = _spectrum_columns(frame, plan, reference, report, similarity)
    columns, labels = list(fields.values()), list(fields)
    for name, ref_col, model_col in zip(names, plan.ref_columns, plan.model_columns):
        if reference is None:
            ref = numeric_column(frame, ref_col)
        else:
            # External REF is only valid after explicit/automatic identity matching.
            ref = aligned[name] if name in aligned else np.full(count, np.nan)
        columns.extend((ref, numeric_column(frame, model_col)))
        labels.extend((f"{name}_REF", f"{name}_Result"))
    if any(len(values) != count for values in columns):
        raise ValueError("REF 与 Results 行数不一致，请重新 Match。")
    _table(book, "Results", labels, zip(*columns), pair_start=len(fields), frozen="B2")

    summary, zones = [], []
    for name, ref_col, model_col in zip(names, plan.ref_columns, plan.model_columns):
        analysis = analyses.get(name)
        fit = analysis.calibration if analysis else None
        valid = np.isfinite(analysis.bias) if analysis else None
        n = int(valid.sum()) if analysis else 0
        bias = analysis.bias[valid] if n else None
        status = errors.get(name) or ("Missing model" if not model_col else
                  "No similarity" if not similarity else "OK" if n else "No valid pairs")
        summary.append((name, ref_col, model_col, specs.get(name), n,
                        len(exclusions.get(name, ())), scopes.get(name, "Off"),
                        fit.count if fit else None, fit.slope if fit else None,
                        fit.intercept if fit else None, fit.rsq if fit else None,
                        float(np.mean(np.abs(bias))) if n else None,
                        float(np.sqrt(np.mean(bias**2))) if n else None, status))
        if analysis is None:
            continue
        for mode, data in (("Inner", analysis.inner), ("All", analysis.all)):
            b = data.bounds
            for stat in data.stats:
                zones.append((name, mode, stat.zone, b.lower, b.upper, b.sigma,
                              stat.count, stat.flagged, stat.flagged_ratio if stat.count else None,
                              fallbacks.get(name, (0, 0, 0))[stat.zone], stat.fallback,
                              stat.threshold, stat.blocked, stat.blocked_ratio if stat.count else None))
    _table(book, "Summary", ("Parameter", "REF Column", "Model Column", "SPEC", "Valid N",
           "Excluded", "Fit On", "Fit N", "Slope", "Intercept", "RSQ", "MAE", "RMSE", "Status"), summary)
    _table(book, "Zones", ("Parameter", "Range", "Zone", "Lower", "Upper", "Sigma", "N", "Fail",
           "Fail %", "Fallback Set", "Fallback Used", "Auto Limit", "Blocked", "Blocked %"), zones)

    def samples():
        scores = numeric_column(frame, similarity)
        for i in range(count):
            hits = report.selected[i] if report else ()
            if reference is None:
                status = "Inline"
            elif report is None:
                status = "Not matched"
            else:
                status = report.reasons[i] or ("Matched" if hits else "Unmatched")
            identity = records[i] if records else {}
            yield (i + 1, *(identity.get(k) for k in ("lot", "wafer", "die", "pad")), status, ", ".join(str(j+1) for j in hits),
                   len(report.candidates[i]) if report else None, scores[i],
                   ", ".join(name for name in names if i in exclusions.get(name, ())))
    _table(book, "Samples", ("Sample #", "Lot", "Wafer", "Die", "PAD", "Match", "REF Sample #", "Candidates", similarity or "Similarity",
           "Excluded Parameters"), samples())
    _table(book, "Results Raw", frame.attrs.get("original_headers", frame.columns),
           frame.itertuples(index=False, name=None))
    if reference is not None:
        headers = reference.source_columns or reference.columns
        rows = reference.source_rows or reference.rows
        _table(book, "REF Source", headers, ([row.get(key) for key in headers] for row in rows))
    _table(book, "Settings", ("Item", "Value"), [
        ("Results", "光谱信息、原始模型报值与 REF，按 Results 导入顺序排列。未匹配或无效数值留空。"),
        ("Sample #", "从 1 开始，与 Results 和 Results Raw 数据行一一对应。"),
        ("REF Sample #", "对应 REF Source 合并表中的数据序号，从 1 开始。"),
        ("Zones", "自动计算的卡控阈值，空白表示无阈值。未应用 Conditions 手动修改。"),
        ("Similarity", similarity), *settings])
    return save_atomic(book, Path(path))
