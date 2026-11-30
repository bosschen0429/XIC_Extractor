from __future__ import annotations

import csv
from pathlib import Path

from openpyxl import Workbook, load_workbook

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
    rows_needing_look,
    summarize_targeted_results,
)
from xic_extractor.output.workbook_styles import READING_SHEETS, _excel_text
from xic_extractor.sample_metadata import recorded_sample_roles

_COUNTED_PRODUCT_STATES = {"detected_clean", "detected_flagged"}
_NOT_COUNTED_PRODUCT_STATES = {"not_counted", "excluded", "ambiguous"}
_ALL_PRODUCT_STATES = _COUNTED_PRODUCT_STATES | _NOT_COUNTED_PRODUCT_STATES


def write_workbook_from_rows(
    config: ExtractionConfig,
    targets: list[Target],
    rows: list[dict[str, str]],
    *,
    diagnostics: list[dict[str, str]],
    output_path: Path,
    identification_rows: list[dict] | None = None,
) -> Path:
    _require_product_projection(rows)
    istd_targets = {target.label for target in targets if target.is_istd}
    context = (
        _input_table_rows(config.injection_order_source)
        if config.injection_order_source is not None
        else []
    )
    overview = summarize_targeted_results(
        rows,
        rows_needing_look(rows, istd_targets),
        istd_targets=istd_targets,
        roles=recorded_sample_roles(
            context, list(dict.fromkeys(row["SampleName"] for row in rows))
        ),
    )
    metadata_rows = build_metadata_rows(config)
    run = dict(metadata_rows)
    wb = Workbook()
    summary = wb.active
    summary.title = "摘要"
    build_overview_sheet(
        summary,
        overview,
        worklist=focus_worklist(overview, rows, diagnostics),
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

    if len(context) > 1:
        _embed_input_table(wb, "Sample Context", context)

    for sheet in wb.worksheets:
        if sheet.title not in READING_SHEETS:
            sheet.sheet_state = "hidden"
    wb.active = wb.index(summary)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    wb.close()

    return output_path


def _input_table_rows(source: Path) -> list[tuple[object, ...]]:
    if source.suffix.lower() == ".docx":
        from xic_extractor.sequence_document import parse_sequence_docx

        return [
            ("injection_order", "sample_name", "description", "instrument_method"),
            *(
                (
                    entry.injection_order,
                    entry.doc_display_name,
                    entry.sample_description,
                    entry.instrument_method,
                )
                for entry in parse_sequence_docx(source)
            ),
        ]
    if source.suffix.lower() in {".xlsx", ".xlsm"}:
        original = load_workbook(source, read_only=True, data_only=True)
        try:
            return list(original.active.values)
        finally:
            original.close()
    with source.open(encoding="utf-8-sig", newline="") as handle:
        return [
            tuple(row)
            for row in csv.reader(
                handle, delimiter="\t" if source.suffix.lower() == ".tsv" else ","
            )
        ]


def _embed_input_table(
    workbook: Workbook, title: str, rows: list[tuple[object, ...]]
) -> None:
    """Keep supplied decision inputs reviewable after private run files expire."""
    sheet = workbook.create_sheet(title)
    for values in rows:
        sheet.append(
            [
                _excel_text(value) if isinstance(value, str) else value
                for value in values
            ]
        )
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def _require_product_projection(rows: list[dict[str, str]]) -> None:
    for row_index, row in enumerate(rows, start=2):
        counted = row.get("Counted Detection", "").upper()
        product_state = row.get("Product State", "")
        if counted not in {"TRUE", "FALSE"}:
            sample = row.get("SampleName", "")
            target = row.get("Target", "")
            raise ValueError(
                "Counted Detection TRUE/FALSE is required for targeted product "
                f"workbook rows; row={row_index} sample={sample!r} target={target!r}"
            )
        if product_state not in _ALL_PRODUCT_STATES:
            sample = row.get("SampleName", "")
            target = row.get("Target", "")
            raise ValueError(
                "Product State is required for targeted product workbook rows; "
                f"row={row_index} sample={sample!r} target={target!r} "
                f"product_state={product_state!r}"
            )
        if counted == "TRUE" and product_state not in _COUNTED_PRODUCT_STATES:
            sample = row.get("SampleName", "")
            target = row.get("Target", "")
            raise ValueError(
                "Counted Detection TRUE must use a detected product state; "
                f"row={row_index} sample={sample!r} target={target!r} "
                f"product_state={product_state!r}"
            )
        if counted == "FALSE" and product_state not in _NOT_COUNTED_PRODUCT_STATES:
            sample = row.get("SampleName", "")
            target = row.get("Target", "")
            raise ValueError(
                "Counted Detection FALSE must use a non-detected product state; "
                f"row={row_index} sample={sample!r} target={target!r} "
                f"product_state={product_state!r}"
            )
