"""Shared Archive Builder I/O and reference validation."""
import math

from .archive_builder import ArchiveError
from .archive_link import match_spectra, reference_parameter_value


def archive_task(parent, message, fn):
    from .workspace_document import document_io
    return document_io(parent, fn, message)


def match_parameters(entries, reference):
    if not reference.parameter_columns:
        raise ArchiveError("No numeric parameters in the reference table")
    identities = [dict(wafer=e.wafer, lot=e.lot, die=e.die, pad=e.pad, tool_sn=e.tool_sn,
                       field_x=e.field_x, field_y=e.field_y, timestamp=e.timestamp)
                  for e in entries]
    report = match_spectra(identities, reference)
    if report.matched != len(entries):
        reason = next((s for s in report.reasons if s), "")
        raise ArchiveError(f"{report.summary()}. {reason}. No rows changed.")
    result = []
    for hit in report.hits:
        cells = [reference_parameter_value(hit["row"], name) for name in reference.parameter_columns]
        result.append(tuple(None if math.isnan(v) else v for v in cells))
    return result
