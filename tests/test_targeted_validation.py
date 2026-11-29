import csv
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from openpyxl import load_workbook

from tests.targeted_cli_fixtures import synthetic_batch
from tools.diagnostics.targeted_validation import main


def _validate(base, output, *extra):
    code = main(
        [
            "--suite",
            "tissue-fixture-cohort",
            "--base-dir",
            str(base),
            "--data-dir",
            str(base / "raw"),
            "--parallel-mode",
            "serial",
            "--parallel-workers",
            "1",
            "--run-id",
            "trial",
            "--output-root",
            str(output),
            *extra,
        ]
    )
    with (output / "trial/validation_summary.csv").open(
        encoding="utf-8-sig", newline=""
    ) as f:
        (row,) = csv.DictReader(f)
    return code, row


def test_validation_gate_compares_published_sample_areas(tmp_path, monkeypatch):
    heights = {f"S{i}": 1000 + 200 * i for i in range(8)}
    synthetic_batch(
        tmp_path, monkeypatch, heights, configured_dir=tmp_path / "other-batch"
    )
    sequence = tmp_path / "sample sequence.csv"
    sequence.write_text(
        "File Name,Sample Name,Injection Order,Group\n"
        + "".join(f"{name},{name},{i},Study\n" for i, name in enumerate(heights, 1)),
        encoding="utf-8",
    )
    args = ["--setting", f"injection_order_source={sequence}"]
    baseline = tmp_path / "baseline"
    code, row = _validate(tmp_path, baseline, *args)
    assert (code, row["status"], row["raw_count"]) == (0, "passed", "8"), row
    path = Path(row["output_path"])

    compare = [*args, "--baseline-root", str(baseline)]
    code, row = _validate(tmp_path, tmp_path / "same", *compare)
    assert (code, row["compare_result"]) == (0, "pass"), row

    with closing(load_workbook(path)) as book:
        sheet = book["XIC Results"]
        header, *values = sheet.values
        assert {
            r[header.index("SampleName")]: r[header.index("Group")] for r in values
        } == dict.fromkeys(heights, "Study")
        area = header.index("Area") + 1
        a, b = sheet.cell(2, area), sheet.cell(3, area)
        assert a.value != b.value
        a.value, b.value = b.value, a.value
        book.save(path)

    code, row = _validate(tmp_path, tmp_path / "swapped", *compare)
    assert (code, row["status"], row["compare_result"]) == (1, "failed", "fail")
    assert f"XIC Results!R2C{area}" in row["compare_differences"]
    assert f"XIC Results!R3C{area}" in row["compare_differences"]


def test_validation_never_passes_an_incomplete_batch_or_failed_run(
    tmp_path, monkeypatch
):
    raw = synthetic_batch(tmp_path, monkeypatch, {f"S{i}": 1000 for i in range(8)})
    code, row = _validate(
        tmp_path,
        tmp_path / "invalid",
        "--setting",
        "signal_processing_window_points=21",
    )
    assert code == 1 and "signal_processing_window_points" in row["message"]
    assert not Path(row["output_path"]).exists()

    (raw / "S0.raw").unlink()
    code, row = _validate(tmp_path, tmp_path / "incomplete")
    assert code == 1 and "expected 8 raw files, found 7" in row["message"]
    assert not Path(row["output_path"]).exists()


def test_missing_baseline_is_not_a_successful_comparison(tmp_path, monkeypatch):
    synthetic_batch(tmp_path, monkeypatch, {f"S{i}": 1000 for i in range(8)})
    code, row = _validate(
        tmp_path, tmp_path / "run", "--baseline-root", str(tmp_path / "absent")
    )
    assert (code, row["status"], row["compare_result"]) == (1, "failed", "fail")
    assert "absent" in row["message"]


def test_preview_uses_operator_paths_without_starting_a_full_run(tmp_path, capsys):
    roots = {
        key: str(tmp_path / folder)
        for key, folder in [
            ("XIC_MANUAL_2RAW_ROOT", "manual truth"),
            ("XIC_RAW_VALIDATION_DIR", "subset"),
            ("XIC_RAW_ROOT", "full"),
        ]
    }
    output = tmp_path / "out"
    common = ["--suite", "all", "--output-root", str(output)]
    preview = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.diagnostics.targeted_validation",
            *common,
            "--dry-run",
        ],
        env={**os.environ, **roots},
        capture_output=True,
        text=True,
        check=True,
    )
    for path in roots.values():
        assert path in preview.stdout
    assert main(common) == 2
    assert "requires --confirm-full-run" in capsys.readouterr().err
    assert not output.exists()


def test_manual_suite_reports_missing_truth_instead_of_passing(
    tmp_path, monkeypatch, capsys
):
    missing = tmp_path / "missing-truth.xlsx"
    monkeypatch.setattr(
        "tools.diagnostics.targeted_validation_suites.DEFAULT_MANUAL_WORKBOOK", missing
    )
    assert main(["--suite", "manual-2raw", "--output-root", str(tmp_path / "out")]) == 1
    captured = capsys.readouterr()
    assert missing.name in captured.err and "manual-2raw: failed" in captured.out
