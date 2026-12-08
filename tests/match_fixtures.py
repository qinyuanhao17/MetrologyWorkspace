"""Set up mappings explicitly in tests that exercise downstream matching."""

import pandas as pd
from PyQt6.QtCore import Qt

from metrology_app.matching import MatchWorkbook


def configure_match_fixture(window, *mappings):
    """Configure mappings explicitly for an already loaded test dataset."""
    if not mappings:
        mappings = MatchWorkbook.suggest_mappings(window.reference_frame, window._active_raw_frame())
    window._populate_mappings(mappings)
    names = {mapping.name for mapping in mappings}
    for row in range(window.mapping_table.rowCount()):
        if window.mapping_table.item(row, 1).text() not in names:
            window.mapping_table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
    window._update_state()


def assert_copied_workbook_raw(actual, raw):
    """Check that appended workbook metrics leave the literal Raw source intact."""
    pd.testing.assert_frame_equal(actual.iloc[:, :len(raw.columns)], raw)
