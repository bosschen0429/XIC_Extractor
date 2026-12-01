"""Targeted execution inputs, publication, and cancellation contracts."""

from __future__ import annotations

import re
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from tests.targeted_cli_fixtures import TARGET, synthetic_batch
from xic_extractor.analysis_set import discover_raw_files
from xic_extractor.configuration.loader import prepare_targeted_config
from xic_extractor.configuration.target_list_files import create_target_list
from xic_extractor.configuration.workspace_state import save_workspace
from xic_workbench import targeted


def _run(tmp_path, *, output_dir=None, should_cancel=lambda: False):
    prepared = prepare_targeted_config(tmp_path / "config", output_dir=output_dir)
    return targeted.TargetedRun(
        prepared,
        raw_paths=discover_raw_files(prepared.config.data_dir),
        progress=lambda *_: None,
        should_cancel=should_cancel,
    )


def test_targeted_run_publishes_one_workbook_and_reports_missing_istd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    heights = {"SampleA": 1000, "SampleB": 2200}
    synthetic_batch(tmp_path, monkeypatch, heights)
    config_dir = tmp_path / "config"
    save_workspace(
        config_dir,
        target_list=create_target_list(
            [TARGET, {**TARGET, "label": "ISTD", "mz": "250", "role": "istd"}]
        ),
    )
    output_dir = tmp_path / "chosen-output"
    run = _run(tmp_path, output_dir=output_dir)

    summary = run.execute()

    (workbook,) = output_dir.iterdir()
    assert re.fullmatch(r"xic_results_\d{8}_\d{4}\.xlsx", workbook.name)
    assert summary["published_paths"] == [str(workbook)]
    assert summary["excel_path"] == str(workbook)
    assert summary["total_files"] == len(heights)
    assert summary["istd_warnings"] == [{"label": "ISTD", "detected": 0, "total": 2}]
    with closing(load_workbook(workbook, read_only=True, data_only=True)) as book:
        headers, *values = book["XIC Results"].values
        rows = [dict(zip(headers, row, strict=True)) for row in values]
    assert {
        (row["SampleName"], row["Target"], row["Counted Detection"]) for row in rows
    } == {
        (sample, label, counted)
        for sample in heights
        for label, counted in (("Analyte", "TRUE"), ("ISTD", "FALSE"))
    }


def test_targeted_run_raises_cancellation_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
    run = _run(tmp_path, should_cancel=lambda: True)

    with pytest.raises(InterruptedError, match="樣本資訊讀取已停止"):
        run.execute()

    assert run.available_outputs == ()
    assert not list(run.output_dir.iterdir())
    assert run.cancellation_reason == "樣本資訊讀取已停止。"


def test_targeted_run_keeps_success_when_cancellation_arrives_after_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from xic_extractor.applications.targeted import application

    synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
    build = application.build_canonical_targeted_application_service
    cancelled = False

    def application_with_late_cancel(acquire):
        service = build(acquire)

        def execute_application(request):
            nonlocal cancelled
            result = service.execute_application(request)
            cancelled = True
            return result

        return SimpleNamespace(execute_application=execute_application)

    monkeypatch.setattr(
        application,
        "build_canonical_targeted_application_service",
        application_with_late_cancel,
    )
    run = _run(tmp_path, should_cancel=lambda: cancelled)

    summary = run.execute()

    (workbook,) = run.output_dir.iterdir()
    assert cancelled and workbook.suffix == ".xlsx"
    assert summary["published_paths"] == [str(workbook)]


def test_targeted_run_preserves_the_canonical_cancellation_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})

    def cancelled(_request):
        raise InterruptedError("fingerprinting stopped at Sample_B.raw")

    monkeypatch.setattr(
        "xic_extractor.applications.targeted.application."
        "build_canonical_targeted_application_service",
        lambda _runner: SimpleNamespace(execute_application=cancelled),
    )
    run = _run(tmp_path)

    with pytest.raises(InterruptedError, match="fingerprinting stopped"):
        run.execute()

    assert run.cancellation_reason == "fingerprinting stopped at Sample_B.raw"
