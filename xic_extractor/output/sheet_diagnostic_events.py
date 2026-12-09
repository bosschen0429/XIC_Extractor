"""Keep the run's diagnostic events with the only artifact a run delivers.

It serves tracing a past decision, not reading the batch.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from xic_extractor.output.schema import DIAGNOSTIC_HEADERS
from xic_extractor.output.workbook_styles import (
    _add_table,
    _prepare_sheet,
    _style_body,
    _write_header,
)
from xic_extractor.output.workbook_values import _excel_text

if TYPE_CHECKING:
    from xic_extractor.output.messages import DiagnosticRecord


def build_diagnostic_events_sheet(ws, diagnostics: Sequence[DiagnosticRecord]) -> None:
    _prepare_sheet(ws, repeat_rows="1:1")
    _write_header(ws, 1, DIAGNOSTIC_HEADERS)
    for row, event in enumerate(diagnostics, start=2):
        values = (event.sample_name, event.target_label, event.issue, event.reason)
        for column, value in enumerate(values, start=1):
            _style_body(ws.cell(row, column, _excel_text(value)))
    for letter, width in zip("ABCD", (32, 20, 28, 100), strict=True):
        ws.column_dimensions[letter].width = width
    _add_table(ws, "DiagnosticEvents", f"A1:D{len(diagnostics) + 1}")
    ws.freeze_panes = "A2"
