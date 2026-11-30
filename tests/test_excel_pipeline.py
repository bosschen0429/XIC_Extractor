from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from tests.execution_fixtures import in_process_execution
from tests.targeted_fixtures import candidate_ms2_evidence, selected_targeted_hypothesis
from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.extraction.result_models import (
    ExtractionResult,
    FileResult,
    RunOutput,
)
from xic_extractor.output.messages import DiagnosticRecord
from xic_extractor.output.sheet_results import _build_data_sheet
from xic_extractor.output.targeted_product_model import (
    TargetedProductProjection,
)
from xic_extractor.output.workbook_styles import FOCUS, INK, MUTED
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakDetectionResult,
    PeakResult,
)


def test_workbook_filters_belong_to_tables_not_overlapping_worksheet_ranges(tmp_path):
    from xic_extractor.output.excel_pipeline import write_excel_from_run_output

    config = _config(tmp_path)
    path = write_excel_from_run_output(
        config,
        [_target("WithNL")],
        _run_output(with_diagnostics=True),
        output_path=config.output_csv.with_suffix(".xlsx"),
    )
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with ZipFile(path) as archive:
        assert (
            len([name for name in archive.namelist() if name.startswith("xl/tables/")])
            == 4
        )
        for name in archive.namelist():
            if name.startswith("xl/worksheets/sheet"):
                sheet = ElementTree.fromstring(archive.read(name))
                if sheet.find("s:tableParts", ns) is not None:
                    assert sheet.find("s:autoFilter", ns) is None, name
            elif name.startswith("xl/tables/"):
                table = ElementTree.fromstring(archive.read(name))
                table_filter = table.find("s:autoFilter", ns)
                assert table_filter is not None
                assert table_filter.attrib["ref"] == table.attrib["ref"]
    book = load_workbook(path)
    assert str(book["Run Metadata"].print_area) == (
        f"'Run Metadata'!$A$1:$C${book['Run Metadata'].max_row}"
    )
    book.close()


def test_workbook_retains_nonempty_decision_inputs_without_sidecars(tmp_path):
    from xic_extractor.output.excel_pipeline import write_excel_from_run_output

    context = tmp_path / "sample.csv"
    context.write_text(
        "sample_name,sample_role,injection_order\nSampleA,sample,2\nSampleB,qc,1\n",
        encoding="utf-8",
    )
    config = replace(
        _config(tmp_path),
        injection_order_source=context,
    )
    path = config.output_csv.with_suffix(".xlsx")
    write_excel_from_run_output(
        config,
        [_target("WithNL")],
        _run_output(with_diagnostics=False),
        output_path=path,
    )
    context.unlink()
    assert list(path.parent.iterdir()) == [path]
    wb = load_workbook(path)
    assert list(wb["Sample Context"].values) == [
        ("sample_name", "sample_role", "injection_order"),
        ("SampleA", "sample", "2"),
        ("SampleB", "qc", "1"),
    ]
    assert wb["Sample Context"].sheet_state == "hidden"
    assert wb["Targets"]["A2"].value == "WithNL"
    wb.close()


def test_workbook_keeps_an_event_without_a_result_on_the_worklist(tmp_path):
    from xic_extractor.output.excel_pipeline import write_excel_from_run_output

    config = _config(tmp_path)
    original = _run_output(with_diagnostics=False)
    diagnostic = DiagnosticRecord(
        sample_name="Another sample",
        target_label="",
        issue="FILE_ERROR",
        reason="=Failed to open .raw: OSError: missing file",
    )
    output = RunOutput(file_results=original.file_results, diagnostics=[diagnostic])
    path = write_excel_from_run_output(
        config, [_target("WithNL")], output, output_path=tmp_path / "results.xlsx"
    )
    book = load_workbook(path)
    assert book.active.title == "摘要"
    summary = book["摘要"]
    rows = list(summary[summary.tables["TargetedReview"].ref])
    headers = [cell.value for cell in rows[0]]
    record = {h: cell for h, cell in zip(headers, rows[1], strict=True)}
    assert record["樣本"].value == "Another sample"
    assert record["結果"].value is None
    assert record["依據"].value == "RAW 失敗"
    events = book["診斷事件"]
    assert events.sheet_state == "hidden"
    assert [cell.value for cell in events[1]] == [
        "SampleName",
        "Target",
        "Issue",
        "Reason",
    ]
    assert events["C2"].value == "FILE_ERROR"
    assert events["D2"].value == "'" + diagnostic.reason
    assert events["D2"].data_type != "f"
    book.close()


def test_workbook_shows_backfill_labels_without_changing_saved_counts(tmp_path):
    from xic_extractor.output.workbook_builder import write_workbook_from_rows
    from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

    rows = [
        {
            "SampleName": sample,
            "Target": "ISTD",
            "Role": "ISTD",
            "RT": rt,
            "Area": area,
            "PeakStart": "8.5",
            "PeakEnd": "9.5",
            "NL": "NL_FAIL",
            "Counted Detection": counted,
            "Product State": state,
            "依據": basis,
            "疑點": doubts,
        }
        for sample, rt, area, counted, state, basis, doubts in (
            (
                "Recovered",
                "9.1",
                "123.45",
                "TRUE",
                "detected_flagged",
                "回填",
                "未見 NL",
            ),
            ("Held", "9.2", "678.90", "FALSE", "not_counted", "未見 NL", ""),
        )
    ]
    diagnostics = [
        {"SampleName": sample, "Target": "ISTD", "Issue": issue, "Reason": reason}
        for sample, issue, reason in (
            ("Recovered", "NL_FAIL", "Original failed NL observation"),
            ("Recovered", "BACKFILL_ACCEPTED", "ordered_one_to_one_recovery_evidence"),
            ("Held", "NL_FAIL", "Original failed NL observation"),
            ("Held", "BACKFILL_HOLD", "no_unique_qualified_ms1_peak"),
        )
    ]
    path = write_workbook_from_rows(
        _config(tmp_path),
        [replace(_target("ISTD"), is_istd=True)],
        rows,
        diagnostics=diagnostics,
        output_path=tmp_path / "readable.xlsx",
    )
    book = load_workbook(path)
    summary = book["摘要"]
    values = [
        [cell.value for cell in row]
        for row in summary[summary.tables["TargetedReview"].ref]
    ]
    records = {row[1]: dict(zip(values[0], row, strict=True)) for row in values[1:]}
    assert (records["Recovered"]["結果"], records["Recovered"]["疑點"]) == (
        "已計入",
        "未見 NL",
    )
    assert (records["Held"]["結果"], records["Held"]["依據"]) == ("未計入", "未見 NL")
    assert records["Held"]["Area"] == 678.90
    book.close()
    source = TargetedWorkbookSource(path)
    assert [
        (row["SampleName"], row["Area"], row["RT"], row["Counted Detection"])
        for row in source.records
    ] == [
        ("Recovered", 123.45, 9.1, "TRUE"),
        ("Held", 678.90, 9.2, "FALSE"),
    ]
    assert source.records[0]["依據"] == "回填"


def test_saved_workbook_overview_takes_roles_from_targets(tmp_path):
    from xic_extractor.output.workbook_builder import write_workbook_from_rows
    from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

    rows = [
        {
            "SampleName": sample,
            "Target": target,
            "Role": role,
            "RT": "9.0",
            "Area": "100",
            "Counted Detection": counted,
            "Product State": "detected_clean" if counted == "TRUE" else "not_counted",
        }
        for sample in ("S1", "S2")
        for target, role, counted in (
            ("A", "Analyte", "TRUE" if sample == "S1" else "FALSE"),
            ("IS", "ISTD", "TRUE"),
        )
    ]
    path = write_workbook_from_rows(
        _config(tmp_path),
        [replace(_target("A"), istd_pair="IS"), replace(_target("IS"), is_istd=True)],
        rows,
        diagnostics=[],
        output_path=tmp_path / "roles.xlsx",
    )
    source = TargetedWorkbookSource(path)
    overview = source.summary["overview"]
    assert {t["label"]: t["role"] for t in overview["targets"]} == {
        "A": "Analyte",
        "IS": "ISTD",
    }
    assert (overview["analyte_counted"], overview["analyte_total"]) == (1, 2)
    assert (overview["istd_counted"], overview["istd_total"]) == (2, 2)
    assert source.target_names_for_role("Analyte") == ["A"]
    assert source.target_names_for_role("ISTD") == ["IS"]


def _config(
    tmp_path: Path,
) -> ExtractionConfig:
    return ExtractionConfig(
        data_dir=tmp_path / "raw",
        dll_dir=tmp_path / "dll",
        output_csv=tmp_path / "output" / "xic_results.csv",
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )


def _target(label: str) -> Target:
    return Target(
        label=label,
        mz=258.1085,
        rt_min=8.0,
        rt_max=10.0,
        ppm_tol=20.0,
        neutral_loss_da=116.0474,
        nl_ppm_warn=20.0,
        nl_ppm_max=50.0,
        is_istd=False,
        istd_pair="",
    )


def _run_output(*, with_diagnostics: bool) -> RunOutput:
    peak = PeakResult(
        rt=9.03,
        intensity=500.0,
        intensity_smoothed=450.0,
        area=123.45,
        peak_start=8.9,
        peak_end=9.2,
    )
    candidate = PeakCandidate(
        peak=peak,
        selection_apex_rt=9.0,
        selection_apex_index=10,
        prominence=100.0,
    )
    peak_result = PeakDetectionResult(
        status="OK",
        selected_candidate=candidate,
        n_prominent_peaks=1,
        candidates=(candidate,),
        reason="concerns: local_sn (minor)",
    )
    result = ExtractionResult(
        selected_hypothesis=selected_targeted_hypothesis(
            IntegrationResult(
                rt_left_min=8.9,
                rt_apex_min=9.0,
                rt_right_min=9.2,
                raw_apex_rt_min=9.03,
                rt_width_min=0.29999999999999893,
                height_raw=500.0,
                height_smoothed=450.0,
                area_raw_counts_seconds=123.45,
                area_ms1_morphology=123.45,
            ),
            target_label="WithNL",
        ),
        peak_result=peak_result,
        candidate_ms2_evidence=candidate_ms2_evidence("WARN", 12.34),
        target_label="WithNL",
        role="Analyte",
        istd_pair="",
        reason="concerns: local_sn (minor)",
        quality_flags=("too_broad",),
        targeted_product_projection=TargetedProductProjection(
            product_state="detected_flagged",
            counted_detection=True,
            review_state="flagged",
            projection_reason=(
                "decision: detected_flagged; review: targeted_acquired_signal_gaps"
            ),
            support_reasons=("ms1_peak_present",),
            review_reasons=("targeted_acquired_signal_gaps",),
        ),
    )
    diagnostics = []
    if with_diagnostics:
        diagnostics.append(
            DiagnosticRecord(
                sample_name="SampleA",
                target_label="WithNL",
                issue="NL_FAIL",
                reason="best match 80 ppm",
            )
        )
    return RunOutput(
        file_results=[FileResult(sample_name="SampleA", results={"WithNL": result})],
        diagnostics=diagnostics,
    )


@pytest.mark.parametrize(
    "review_reason, expected",
    [
        ("trace_morphology_review", "峰形不完整"),
        ("targeted_competing_regions", "多個候選峰"),
    ],
)
def test_counted_backfill_doubt_names_quality_not_identity(
    review_reason: str,
    expected: str,
    tmp_path: Path,
) -> None:
    from xic_extractor.output.excel_pipeline import write_excel_from_run_output
    from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

    output = _run_output(with_diagnostics=False)
    file = output.file_results[0]
    result = file.results["WithNL"]
    file.results["WithNL"] = replace(
        result,
        targeted_product_projection=replace(
            result.targeted_product_projection,
            support_reasons=("cross_sample_backfill_identity",),
            review_reasons=(review_reason,),
        ),
    )
    config = _config(tmp_path)
    path = write_excel_from_run_output(
        config,
        [_target("WithNL")],
        output,
        output_path=tmp_path / "final-peak-review.xlsx",
    )
    saved = TargetedWorkbookSource(path).records[0]
    assert (saved["依據"], saved["疑點"]) == ("回填", f"NL 偏差大、{expected}")
    assert saved["Counted Detection"] == "TRUE"
    assert saved["RT"] == result.reported_rt
    assert saved["Area"] == result.reported_peak_area


_COUNTED = {"counted_detection": "TRUE", "product_state": "detected_clean"}
_MISSED = {"counted_detection": "FALSE", "product_state": "not_counted"}


def test_data_sheet_preserves_measurements_and_marks_labels_to_look_at() -> None:
    rows = [
        _long_row(
            "Tumor_1", "Analyte", "9.1234", "12345.6", **_COUNTED, basis="NL 確認"
        ),
        _long_row(
            "Tumor_2",
            "Analyte",
            "9.2",
            "22345.6",
            **_COUNTED,
            basis="ISTD 位置",
            doubts="無 MS2、訊號缺口",
        ),
        _long_row("Tumor_3", "Analyte", "ND", "ND", **_MISSED, basis="無可用 MS1 峰"),
        _long_row("Tumor_4", "Analyte", "9.3", "100", **_MISSED, basis="峰形不完整"),
    ]
    wb = Workbook()
    ws = wb.active
    _build_data_sheet(ws, rows)
    records = _sheet_records(ws)
    assert [(r["SampleName"], r["RT"], r["Area"]) for r in records] == [
        ("Tumor_1", 9.1234, 12345.6),
        ("Tumor_2", 9.2, 22345.6),
        ("Tumor_3", "ND", "ND"),
        ("Tumor_4", 9.3, 100),
    ]
    assert [(r["依據"], r["疑點"] or "") for r in records] == [
        ("NL 確認", ""),
        ("ISTD 位置", "無 MS2、訊號缺口"),
        ("無可用 MS1 峰", ""),
        ("峰形不完整", ""),
    ]
    accent = [
        (ws[f"G{row}"].font.color.rgb[-6:], ws[f"H{row}"].font.color.rgb[-6:])
        for row in range(2, 6)
    ]
    assert accent == [(INK, INK), (INK, FOCUS), (MUTED, MUTED), (FOCUS, MUTED)]
    assert ws["C2"].number_format == "0.00"
    assert ws["D2"].number_format == "0.00E+00"
    assert ws["A2"].alignment.horizontal == "left"
    assert {ws[cell].alignment.horizontal for cell in ("C2", "D2")} == {"right"}
    assert records[0]["IntSmoothed"] == 900
    assert records[0]["Int"] == 1000
    assert records[0]["PeakWidth"] == 0.4
    assert ws["E2"].number_format == "0.00E+00"
    assert ws.freeze_panes == "C2"
    assert ws.tables["TargetedResults"].ref == "A1:M5"
    assert ws.auto_filter.ref is None
    wb.close()


def test_data_sheet_keeps_each_filtered_row_self_identifying() -> None:
    rows = [
        _long_row("Tumor_1", "A", "9.1", "100"),
        _long_row("Tumor_1", "B", "9.2", "200"),
    ]
    wb = Workbook()
    _build_data_sheet(wb.active, rows)
    records = _sheet_records(wb.active)
    assert not wb.active.merged_cells.ranges
    assert [(r["SampleName"], r["Target"], r["Group"]) for r in records] == [
        ("Tumor_1", "A", "Tumor"),
        ("Tumor_1", "B", "Tumor"),
    ]
    wb.close()


def test_data_sheet_shows_saved_labels_without_dumping_projection_codes() -> None:
    row = _long_row(
        "SampleA",
        "Analyte",
        "9.1",
        "123",
        counted_detection="FALSE",
        product_state="ambiguous",
        basis="證據衝突",
    )
    row.update(
        {
            "Projection Reason": "conflict: ambiguous_evidence",
            "Projection Conflict Reasons": "ambiguous_evidence",
        }
    )
    wb = Workbook()
    _build_data_sheet(wb.active, [row])
    record = _sheet_records(wb.active)[0]
    assert record["依據"] == "證據衝突"
    assert record["Area"] == 123
    assert record["Counted Detection"] == "FALSE"
    assert not any(header.startswith("Projection ") for header in record)
    assert {"Reason", "Review Reason", "NL Evidence"}.isdisjoint(record)
    wb.close()


def test_data_sheet_forces_sample_names_and_target_labels_to_literal_text() -> None:
    rows = [_long_row("+Sample", "=Bad", "9.1", "10000")]
    wb = Workbook()
    ws = wb.active

    _build_data_sheet(ws, rows)

    assert ws["A2"].value == "'+Sample"
    assert ws["A2"].data_type != "f"
    assert ws["B2"].value == "'=Bad"
    assert ws["B2"].data_type != "f"


def _sheet_records(ws):
    rows = iter(ws.values)
    headers = next(rows)
    return [dict(zip(headers, row, strict=True)) for row in rows]


def _long_row(
    sample_name: str,
    target: str,
    rt: str,
    area: str,
    *,
    counted_detection: str | None = None,
    product_state: str = "",
    basis: str = "",
    doubts: str = "",
) -> dict[str, str]:
    row = {
        "SampleName": sample_name,
        "Group": "Tumor" if sample_name.startswith("Tumor") else "QC",
        "Target": target,
        "RT": rt,
        "Area": area,
        "Int": "1000",
        "IntSmoothed": "900",
        "PeakStart": "8.9",
        "PeakEnd": "9.3",
        "PeakWidth": "0.4000",
        "依據": basis,
        "疑點": doubts,
    }
    if counted_detection is not None:
        row.update(
            {
                "Product State": product_state,
                "Counted Detection": counted_detection,
            }
        )
    return row
