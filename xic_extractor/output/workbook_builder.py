from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING

from openpyxl import Workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.configuration.targeted_identification import target_specificity
from xic_extractor.configuration.targeted_strategy import strategy_receipt
from xic_extractor.output.result_labels import basis_needs_look
from xic_extractor.output.sheet_identification import build_identification_sheets
from xic_extractor.output.targeted_curve_store import CURVE_STORE_SUFFIX
from xic_extractor.output.targeted_overview import (
    TargetedOverview,
    focus_worklist,
    recorded_result_groups,
    summarize_targeted_results,
)
from xic_extractor.output.workbook_styles import (
    FOCUS,
    INK,
    LINE_HEIGHT,
    MUTED,
    READING_SHEETS,
    SOFT,
    TEXT_HEADERS,
    _add_table,
    _fit_columns,
    _font,
    _is_number,
    _measurement_value,
    _number_format,
    _prepare_sheet,
    _prose_line_count,
    _style_body,
    _text_width,
    _write_header,
)
from xic_extractor.output.workbook_values import _excel_text
from xic_extractor.samples.metadata import (
    SAMPLE_METADATA_COLUMNS,
    SAMPLE_METADATA_SCHEMA_VERSION,
    SampleMetadata,
)

if TYPE_CHECKING:
    from xic_extractor.output.messages import DiagnosticRecord

TARGETED_OUTPUT_SCHEMA_VERSION = "targeted_output"

WORKBOOK_RESULT_HEADERS: tuple[str, ...] = (
    "SampleName",
    "Target",
    "RT",
    "Area",
    "IntSmoothed",
    "Counted Detection",
    "依據",
    "疑點",
    "PeakStart",
    "PeakEnd",
    "Group",
    "Int",
    "PeakWidth",
)
WORKBOOK_DETAIL_HEADERS = frozenset(
    WORKBOOK_RESULT_HEADERS[WORKBOOK_RESULT_HEADERS.index("PeakStart") :]
)

DIAGNOSTIC_HEADERS: tuple[str, ...] = (
    "SampleName",
    "Target",
    "Issue",
    "Reason",
)

_METADATA_DESCRIPTIONS = {
    "app_version": "產生這份結果的 XIC Extractor 版本。",
    "generated_at": "結果產生時間（UTC）。",
    "target_config_hash": "目標清單的識別碼，供追查所使用的目標設定。",
    "targeted_output_schema_version": (
        "已保存結果的資料格式，供 Inspector 與其他讀取工具使用。"
    ),
    "raw_dir": "分析讀取的 RAW 資料夾。",
    "mass_recalibration": "分析時的質量校正政策。",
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


_WORKLIST = (
    ("目標", "Target"),
    ("樣本", "Sample"),
    ("結果", "Outcome"),
    ("依據", "依據"),
    ("疑點", "疑點"),
    ("RT (min)", "RT"),
    ("Area", "Area"),
)
_ANALYTES = ("分析物", "計入樣本數")
_OVERVIEW_WIDTHS = (22, 32, 10, 16, 28, 9, 11)
_OVERVIEW_FIRST_TABLE_ROW = 4


def build_overview_sheet(
    ws,
    overview: TargetedOverview,
    *,
    worklist: Sequence[Mapping[str, object]],
    provenance: str,
) -> None:
    """Write the conclusion, the results to look at first, then analyte counts.

    ISTD status is one batch fact on line two, naming only an ISTD that was not
    counted in every sample.
    """
    _prepare_sheet(ws, landscape=False)
    ws["A1"] = (
        "尚無已保存結果"
        if not overview.result_count
        else f"先看 {len(worklist)} 筆結果"
        if worklist
        else "沒有需要先看的結果"
    )
    ws["A1"].font = _font(INK, bold=True, size=16)
    ws.row_dimensions[1].height = 30
    facts = [f"{overview.sample_count} 個樣本", f"{len(overview.targets)} 個目標"]
    if overview.other_samples:
        others = "、".join(
            f"{group} {n}" for group, n in overview.other_samples.items()
        )
        facts.insert(1, f"未納入：{others} 針")
    gaps = [
        f"{target.label} {target.counted}/{target.total}"
        for target in overview.targets
        if target.role == "ISTD" and target.counted < target.total
    ]
    if gaps:
        facts.append(
            f"ISTD 計入 {overview.istd_counted}/{overview.istd_total}"
            f"（{'、'.join(gaps)}）"
        )
    elif overview.istd_total:
        facts.append("ISTD 全部計入")
    if overview.count_unknown:
        facts.append(f"{overview.count_unknown} 筆未記錄計數判定")
    facts.append(provenance)
    ws["A2"] = " · ".join(facts)
    ws["A2"].font = _font(SOFT)

    row = _OVERVIEW_FIRST_TABLE_ROW
    if worklist:
        row = _write_worklist(ws, row, worklist) + 2
    analytes = [target for target in overview.targets if target.role != "ISTD"]
    if analytes:
        _write_header(ws, row, _ANALYTES, {"計入樣本數"})
        for offset, target in enumerate(analytes, 1):
            _style_body(ws.cell(row + offset, 1, _excel_text(target.label)))
            _style_body(ws.cell(row + offset, 2, target.counted), numeric=True)
        row += len(analytes)
    ws.cell(
        row + 2,
        1,
        f"逐峰檢查：在工作台開啟此檔看 XIC；同名的 {CURVE_STORE_SUFFIX} 要放在旁邊。",
    ).font = _font(SOFT, size=9)
    for column, width in enumerate(_OVERVIEW_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(column)].width = width
    ws.print_area = f"A1:{get_column_letter(len(_OVERVIEW_WIDTHS))}{row + 2}"


def _write_worklist(ws, header_row: int, worklist) -> int:
    """Write the worklist table; return its last row."""
    _write_header(
        ws, header_row, [title for title, _ in _WORKLIST], {"RT (min)", "Area"}
    )
    row = header_row
    for row, record in enumerate(worklist, header_row + 1):
        for column, (_, key) in enumerate(_WORKLIST, 1):
            measured = key in {"RT", "Area"}
            value = (
                _measurement_value(key, record.get(key, ""))
                if measured
                else _excel_text(record.get(key, ""))
            )
            cell = ws.cell(row, column, value)
            _style_body(
                cell,
                color=MUTED if measured and not _is_number(value) else INK,
                numeric=measured,
                wrap=True,
            )
            if measured and _is_number(value):
                cell.number_format = _number_format(key)
        lines = max(
            _prose_line_count(record.get("疑點", ""), 26),
            _prose_line_count(record.get("Sample", ""), 30),
        )
        ws.row_dimensions[row].height = LINE_HEIGHT * lines + 4
    last = get_column_letter(len(_WORKLIST))
    _add_table(ws, "TargetedReview", f"A{header_row}:{last}{row}")
    return row


_AREA_HEADER_ROW = 4


def build_area_matrix_sheet(ws, rows) -> None:
    """Project saved values only; no filtering by counted outcome or ratios.

    Analytes sharing an ISTD sit together, followed by that ISTD, so each
    ratio is one formula away. Grey text repeats what `Counted Detection`
    already records.
    """
    samples = list(dict.fromkeys(row["SampleName"] for row in rows))
    records = {(row["SampleName"], row["Target"]): row for row in rows}
    labels = _column_order(rows)
    istds = {row["Target"] for row in rows if row.get("Role") == "ISTD"}
    _prepare_sheet(
        ws,
        fit_width=False,
        repeat_rows=f"{_AREA_HEADER_ROW}:{_AREA_HEADER_ROW}",
        repeat_columns="A:A",
    )
    ws["A1"] = "峰面積（counts·s）"
    ws["A1"].font = _font(INK, bold=True, size=14)
    ws["A2"] = "灰字＝未計入 · ND＝未偵測 · 空白＝不提供定量值 ·灰色欄名＝ISTD"
    ws["A2"].font = _font(SOFT, size=9)
    _write_header(
        ws,
        _AREA_HEADER_ROW,
        ("樣本", *(_excel_text(label) for label in labels)),
        set(labels),
    )
    for column, label in enumerate(labels, 2):
        header = ws.cell(_AREA_HEADER_ROW, column)
        header.font = _font(MUTED if label in istds else SOFT, bold=True)
        header.alignment = Alignment(horizontal="right", vertical="bottom")
        ws.column_dimensions[get_column_letter(column)].width = max(
            11, min(24, _text_width(label) + 3)
        )
    for row, sample in enumerate(samples, _AREA_HEADER_ROW + 1):
        _style_body(ws.cell(row, 1, _excel_text(sample)))
        for column, label in enumerate(labels, 2):
            record = records.get((sample, label), {})
            counted = str(record.get("Counted Detection", "")).upper() == "TRUE"
            cell = ws.cell(
                row, column, _measurement_value("Area", record.get("Area", ""))
            )
            _style_body(cell, color=INK if counted else MUTED, numeric=True)
            cell.number_format = "0.00E+00"
    ws.column_dimensions["A"].width = max(
        12, max((_text_width(sample) for sample in samples), default=0) + 3
    )
    ws.freeze_panes = f"B{_AREA_HEADER_ROW + 1}"
    ws.print_area = (
        f"A1:{get_column_letter(len(labels) + 1)}{_AREA_HEADER_ROW + len(samples)}"
    )


def _column_order(rows) -> list[str]:
    targets = list(dict.fromkeys(row["Target"] for row in rows))
    roles = {row["Target"]: row.get("Role", "") for row in rows}
    pairs = {row["Target"]: row.get("ISTD Pair", "") for row in rows}
    order: list[str] = []
    for label in targets:
        if roles[label] == "ISTD" or label in order:
            continue
        pair = pairs[label]
        if pair not in roles:
            order.append(label)
            continue
        order.extend(
            other
            for other in targets
            if roles[other] != "ISTD" and pairs[other] == pair
        )
        order.append(pair)
    return order + [label for label in targets if label not in order]


_CENTERED_RESULT_HEADERS = frozenset({"Counted Detection"})


def _build_data_sheet(ws, rows: list[dict[str, str]]) -> None:
    """Present the finished measurements and their labels once, per sample.

    Not-counted rows read in grey; `Counted Detection` stays the recorded fact.
    The accent marks the label cell that needs a look.
    """
    headers = WORKBOOK_RESULT_HEADERS
    numeric = frozenset(headers) - TEXT_HEADERS
    _prepare_sheet(ws, repeat_rows="1:1")
    _write_header(ws, 1, headers, numeric)
    for row_index, row in enumerate(rows, start=2):
        counted = row.get("Counted Detection", "").upper() == "TRUE"
        focus = {
            "依據": basis_needs_look(
                row.get("依據"), is_istd=row.get("Role", "").upper() == "ISTD"
            ),
            "疑點": bool(row.get("疑點")),
        }
        for column, header in enumerate(headers, start=1):
            value = _measurement_value(header, row.get(header, ""))
            cell = ws.cell(row=row_index, column=column, value=value)
            color = INK if counted else MUTED
            if focus.get(header):
                color = FOCUS
            elif header in numeric and not _is_number(value):
                color = MUTED
            _style_body(cell, color=color, numeric=header in numeric)
            if header in _CENTERED_RESULT_HEADERS:
                cell.alignment = Alignment(horizontal="center", vertical="center")
            if _is_number(value) and _number_format(header):
                cell.number_format = _number_format(header)
    for column, header in enumerate(headers, start=1):
        if header in _CENTERED_RESULT_HEADERS:
            cell = ws.cell(1, column)
            cell.alignment = Alignment(horizontal="center", vertical="center")
    last_column = get_column_letter(len(headers))
    _add_table(ws, "TargetedResults", f"A1:{last_column}{max(1, len(rows) + 1)}")
    _fit_columns(ws, maximum=34)
    for header in WORKBOOK_DETAIL_HEADERS:
        dimension = ws.column_dimensions[_letter(header)]
        dimension.hidden = True
        dimension.outlineLevel = 1
    ws.freeze_panes = "C2"
    ws.print_area = f"A1:{_letter('疑點')}{max(2, len(rows) + 1)}"


def _letter(header: str) -> str:
    return get_column_letter(WORKBOOK_RESULT_HEADERS.index(header) + 1)


_TARGETS_HEADERS = (
    "Label",
    "Role",
    "ISTD Pair",
    "m/z",
    "RT min",
    "RT max",
    "ppm tol",
    "NL (Da)",
    "Expected product m/z",
    "NL ppm warn",
    "NL ppm max",
    "Specificity",
)
_TARGET_TEXT_HEADERS = frozenset({"Label", "Role", "ISTD Pair", "Specificity"})
_TARGET_NUMBER_FORMATS = {
    "m/z": "0.0000",
    "Expected product m/z": "0.0000",
    "NL (Da)": "0.0000",
    "RT min": "0.00",
    "RT max": "0.00",
}


def _build_targets_sheet(ws, targets: list[Target]) -> None:
    headers = _TARGETS_HEADERS
    numeric = frozenset(_TARGETS_HEADERS) - _TARGET_TEXT_HEADERS
    _prepare_sheet(ws, repeat_rows="1:1")
    _write_header(ws, 1, headers, numeric)
    for row, target in enumerate(targets, start=2):
        expected_product = (
            target.mz - target.neutral_loss_da
            if target.neutral_loss_da is not None
            else None
        )
        values = (
            _excel_text(target.label),
            "ISTD" if target.is_istd else "Analyte",
            _excel_text(target.istd_pair),
            target.mz,
            target.rt_min,
            target.rt_max,
            target.ppm_tol,
            target.neutral_loss_da,
            expected_product,
            target.nl_ppm_warn,
            target.nl_ppm_max,
            target_specificity(target),
        )
        for column, (header, value) in enumerate(
            zip(headers, values, strict=True), start=1
        ):
            cell = ws.cell(row, column, value)
            _style_body(cell, numeric=header in numeric)
            if header in _TARGET_NUMBER_FORMATS and isinstance(value, float):
                cell.number_format = _TARGET_NUMBER_FORMATS[header]
    reference = f"A1:{get_column_letter(len(headers))}{max(2, len(targets) + 1)}"
    _add_table(ws, "TargetedDefinitions", reference)
    _fit_columns(ws, maximum=28)
    ws.freeze_panes = "A2"


def app_version() -> str:
    try:
        return metadata.version("xic-extractor")
    except metadata.PackageNotFoundError:
        return "unknown"


def build_metadata_rows(config: ExtractionConfig) -> list[tuple[str, object]]:
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [
        ("app_version", app_version()),
        ("generated_at", generated_at),
        ("target_config_hash", config.target_config_hash),
        ("targeted_output_schema_version", TARGETED_OUTPUT_SCHEMA_VERSION),
        ("raw_dir", str(config.data_dir)),
        *execution_metadata_rows(config.execution),
        ("mass_recalibration", config.mass_recalibration.value),
        ("targeted_strategy", json.dumps(strategy_receipt(), sort_keys=True)),
        ("signal_processing_method", config.signal_processing_method),
        ("signal_processing_window_points", config.signal_processing_window_points),
        ("ms2_precursor_tol_da", config.ms2_precursor_tol_da),
        ("nl_min_intensity_ratio", config.nl_min_intensity_ratio),
        ("count_no_ms2_as_detected", config.count_no_ms2_as_detected),
    ]


def execution_metadata_rows(execution: ExecutionProfile) -> list[tuple[str, object]]:
    return [
        ("parallel_mode", "process" if execution.backend == "process" else "serial"),
        ("parallel_workers", execution.parallel_workers),
    ]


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
