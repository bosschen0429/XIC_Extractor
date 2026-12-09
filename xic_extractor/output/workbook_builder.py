from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from openpyxl import Workbook

from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.output.metadata import build_metadata_rows
from xic_extractor.output.sheet_area_matrix import build_area_matrix_sheet
from xic_extractor.output.sheet_diagnostic_events import build_diagnostic_events_sheet
from xic_extractor.output.sheet_identification import build_identification_sheets
from xic_extractor.output.sheet_metadata import _build_metadata_sheet
from xic_extractor.output.sheet_overview import build_overview_sheet
from xic_extractor.output.sheet_results import _build_data_sheet
from xic_extractor.output.sheet_targets import _build_targets_sheet
from xic_extractor.output.targeted_overview import (
    focus_worklist,
    recorded_result_groups,
    summarize_targeted_results,
)
from xic_extractor.output.workbook_styles import READING_SHEETS, _excel_text
from xic_extractor.samples.metadata import (
    SAMPLE_METADATA_COLUMNS,
    SAMPLE_METADATA_SCHEMA_VERSION,
    SampleMetadata,
)

if TYPE_CHECKING:
    from xic_extractor.output.messages import DiagnosticRecord


def write_workbook_from_rows(
    config: ExtractionConfig,
    targets: list[Target],
    rows: list[dict[str, str]],
    *,
    diagnostics: Sequence[DiagnosticRecord],
    output_path: Path,
    sample_context: Sequence[SampleMetadata] = (),
    identification_rows: list[dict] | None = None,
) -> Path:
    _require_counted_detection(rows)
    istd_targets = {target.label for target in targets if target.is_istd}
    overview = summarize_targeted_results(
        rows,
        istd_targets=istd_targets,
        sample_groups=recorded_result_groups(
            rows, {sample.sample_name: sample for sample in sample_context}
        ),
        roles={
            sample.sample_name: sample.sample_role
            for sample in sample_context
            if sample.sample_role is not None
        },
    )
    metadata_rows = build_metadata_rows(config)
    run = dict(metadata_rows)
    wb = Workbook()
    summary = wb.active
    summary.title = "摘要"
    build_overview_sheet(
        summary,
        overview,
        worklist=focus_worklist(overview, rows),
        provenance=f"XIC Extractor {run['app_version']}"
        f" · {str(run['generated_at'])[:10]}",
    )
    build_area_matrix_sheet(wb.create_sheet("面積"), rows)
    _build_data_sheet(wb.create_sheet("XIC Results"), rows)
    _build_targets_sheet(wb.create_sheet("Targets"), targets)
    build_identification_sheets(wb, targets, identification_rows or [])
    _build_metadata_sheet(wb.create_sheet("Run Metadata"), metadata_rows)
    if diagnostics:
        build_diagnostic_events_sheet(wb.create_sheet("診斷事件"), diagnostics)

    if sample_context:
        _build_sample_context_sheet(wb, sample_context)

    for sheet in wb.worksheets:
        if sheet.title not in READING_SHEETS:
            sheet.sheet_state = "hidden"
    wb.active = wb.index(summary)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    wb.close()

    return output_path


def _build_sample_context_sheet(
    workbook: Workbook, samples: Sequence[SampleMetadata]
) -> None:
    """Keep the adopted result roster, not a copy of the input document."""
    sheet = workbook.create_sheet("Sample Context")
    sheet.append(SAMPLE_METADATA_COLUMNS)
    for sample in samples:
        values = {"schema_version": SAMPLE_METADATA_SCHEMA_VERSION, **asdict(sample)}
        sheet.append(
            [_excel_text(values[column]) for column in SAMPLE_METADATA_COLUMNS]
        )
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def _require_counted_detection(rows: list[dict[str, str]]) -> None:
    for row_index, row in enumerate(rows, start=2):
        if row.get("Counted Detection", "").upper() not in {"TRUE", "FALSE"}:
            sample = row.get("SampleName", "")
            target = row.get("Target", "")
            raise ValueError(
                "Counted Detection TRUE/FALSE is required for targeted product "
                f"workbook rows; row={row_index} sample={sample!r} target={target!r}"
            )
