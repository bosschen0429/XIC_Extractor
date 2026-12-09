from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from openpyxl import Workbook

from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.output.metadata import build_metadata_rows
from xic_extractor.output.schema import DIAGNOSTIC_HEADERS
from xic_extractor.output.sheet_area_matrix import build_area_matrix_sheet
from xic_extractor.output.sheet_identification import build_identification_sheets
from xic_extractor.output.sheet_overview import build_overview_sheet
from xic_extractor.output.sheet_results import _build_data_sheet
from xic_extractor.output.sheet_targets import _build_targets_sheet
from xic_extractor.output.targeted_overview import (
    focus_worklist,
    recorded_result_groups,
    summarize_targeted_results,
)
from xic_extractor.output.workbook_styles import (
    READING_SHEETS,
    _add_table,
    _excel_text,
    _prepare_sheet,
    _style_body,
    _write_header,
)
from xic_extractor.samples.metadata import (
    SAMPLE_METADATA_COLUMNS,
    SAMPLE_METADATA_SCHEMA_VERSION,
    SampleMetadata,
)

if TYPE_CHECKING:
    from xic_extractor.output.messages import DiagnosticRecord

_METADATA_DESCRIPTIONS = {
    "app_version": "產生這份結果的 XIC Extractor 版本。",
    "generated_at": "結果產生時間（UTC）。",
    "target_config_hash": "目標清單的識別碼，供追查所使用的目標設定。",
    "targeted_output_schema_version": (
        "已保存結果的資料格式，供 Inspector 與其他讀取工具使用。"
    ),
    "raw_dir": "分析讀取的 RAW 資料夾；檢閱看 XIC 時從這裡讀。",
    "mass_recalibration": "質量校正政策；重讀 RAW 曲線時沿用此值。",
    "targeted_strategy": "Targeted 選峰與計入規則的完整設定（JSON），供追查使用。",
    "parallel_mode": "樣本處理方式；serial 表示循序處理。",
    "parallel_workers": "平行處理的 worker 設定；循序模式不會使用此數量。",
    "signal_processing_method": "XIC 平滑方法；gaussian 表示 Gaussian 平滑。",
    "signal_processing_window_points": "平滑視窗涵蓋的資料點數。",
    "ms2_precursor_tol_da": "MS2 前驅離子擷取容差（Da）。",
    "nl_min_intensity_ratio": "NL 候選產物的最低相對強度設定。",
    "count_no_ms2_as_detected": "保留的相容設定，不取代每一筆正式結果的計數判定。",
    "nl_rt_anchor_search_margin_min": "尋找 NL 定位點時使用的 RT 範圍設定（min）。",
    "nl_fallback_half_window_min": "無可用 NL 定位點時的備用搜尋半寬（min）。",
    "rolling_window_size": "滾動 RT 參考使用的視窗大小。",
    "dirty_matrix_mode": "保存的複雜基質模式設定。",
}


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
        _build_diagnostic_events_sheet(wb.create_sheet("診斷事件"), diagnostics)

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


def _build_metadata_sheet(ws, rows: list[tuple[str, object]]) -> None:
    """Value comes last so a long saved setting extends into empty space."""
    _prepare_sheet(ws, landscape=False)
    _write_header(ws, 1, ("Key", "說明", "Value"))
    for row, (key, value) in enumerate(rows, start=2):
        for column, cell_value in enumerate(
            (key, _METADATA_DESCRIPTIONS.get(key, ""), value), start=1
        ):
            _style_body(ws.cell(row, column, cell_value))
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 64
    ws.column_dimensions["C"].width = 30
    ws.freeze_panes = "A2"
    reference = f"A1:C{len(rows) + 1}"
    _add_table(ws, "TargetedRunMetadata", reference)
    ws.print_area = reference


def _build_diagnostic_events_sheet(ws, diagnostics: Sequence[DiagnosticRecord]) -> None:
    """Keep diagnostic events for tracing individual decisions after the run."""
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
