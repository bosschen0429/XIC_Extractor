"""Targeted execution inputs, publication, and cancellation contracts."""

from __future__ import annotations

import re
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from tests.targeted_cli_fixtures import TARGET, synthetic_batch
from xic_extractor.configuration.workspace_state import save_workspace
from xic_workbench import targeted


def test_targeted_run_publishes_one_workbook_and_reports_missing_istd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    heights = {"SampleA": 1000, "SampleB": 2200}
    synthetic_batch(tmp_path, monkeypatch, heights)
    config_dir = tmp_path / "config"
    save_workspace(
        config_dir,
        targets=[TARGET, {**TARGET, "label": "ISTD", "mz": "250", "role": "istd"}],
    )
    output_dir = tmp_path / "chosen-output"
    run = targeted.TargetedRun(
        config_dir,
        output_dir=output_dir,
        progress=lambda *_: None,
        should_cancel=lambda: False,
    )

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
    run = targeted.TargetedRun(
        tmp_path / "config",
        progress=lambda *_: None,
        should_cancel=lambda: True,
    )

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
    run = targeted.TargetedRun(
        tmp_path / "config",
        progress=lambda *_: None,
        should_cancel=lambda: cancelled,
    )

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
    run = targeted.TargetedRun(
        tmp_path / "config",
        progress=lambda *_: None,
        should_cancel=lambda: False,
    )

    with pytest.raises(InterruptedError, match="fingerprinting stopped"):
        run.execute()

    assert run.cancellation_reason == "fingerprinting stopped at Sample_B.raw"


def test_targeted_run_reads_confirmed_annotations_for_this_run_only(
    tmp_path, monkeypatch
) -> None:
    calls = []

    class Stop(Exception):
        pass

    def prepare(config_dir, **kwargs):
        calls.append(kwargs)
        raise Stop

    from xic_extractor.configuration import loader

    monkeypatch.setattr(loader, "prepare_targeted_config", prepare)
    annotations = tmp_path / "confirmed.tsv"
    for value in (annotations, None):
        try:
            targeted.TargetedRun(
                tmp_path,
                sample_annotations=value,
                progress=lambda *_: None,
                should_cancel=lambda: False,
            )
        except Stop:
            pass

    assert calls[0]["settings_overrides"] == {
        "injection_order_source": str(annotations)
    }
    assert calls[1]["settings_overrides"] is None
