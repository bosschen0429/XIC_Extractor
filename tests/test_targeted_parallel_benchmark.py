import csv
import math
import os
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path

import pytest
from openpyxl import load_workbook

from tests.targeted_cli_fixtures import install_gaussian_reader, synthetic_batch
from tools.diagnostics import targeted_parallel_benchmark as benchmark
from tools.diagnostics.compare_workbooks import compare_workbooks
from xic_extractor.execution import workers


def _worker_raw_reader(heights, opened):
    def height(path):
        (opened / path.name).write_text(str(os.getpid()))
        return heights[path.read_text()]

    install_gaussian_reader(pytest.MonkeyPatch(), height)


@pytest.mark.parametrize(
    "swap_first_process_run", [False, True], ids=["match", "swapped-samples"]
)
def test_benchmark_compares_each_spawn_run_to_serial_measurements(
    tmp_path, monkeypatch, swap_first_process_run
):
    heights = {"A": 1000, "B": 2200}
    raw = synthetic_batch(tmp_path, monkeypatch, heights)
    opened = tmp_path / "worker_reads"
    opened.mkdir()

    def spawn(**kwargs):
        measured = (
            {"A": 2200, "B": 1000}
            if swap_first_process_run and kwargs["max_workers"] == 1
            else heights
        )
        return ProcessPoolExecutor(
            **kwargs, initializer=_worker_raw_reader, initargs=(measured, opened)
        )

    monkeypatch.setattr(workers, "ProcessPoolExecutor", spawn)
    out = tmp_path / "benchmark"
    args = [
        "--data-dir",
        str(raw),
        "--base-dir",
        str(tmp_path),
        "--workers",
        "1,2" if swap_first_process_run else "2",
        "--output-dir",
        str(out),
    ]
    ticks = iter([10.0, 11.25, 20.0, 22.5, 30.0, 33.75])
    monkeypatch.setattr(
        benchmark,
        "run_benchmark",
        partial(benchmark.run_benchmark, timer=ticks.__next__),
    )
    assert benchmark.main(args) == int(swap_first_process_run)
    with (out / "benchmark_summary.csv").open(encoding="utf-8-sig", newline="") as f:
        baseline, *candidates = csv.DictReader(f)
    assert (baseline["mode"], baseline["workers"], baseline["compare_result"]) == (
        "serial",
        "1",
        "baseline",
    )
    assert [
        (row["mode"], row["workers"], row["compare_result"]) for row in candidates
    ] == (
        ([("process", "1", "fail")] if swap_first_process_run else [])
        + [("process", "2", "pass")]
    )
    runs = [baseline, *candidates]
    assert all(row["raw_count"] == "2" for row in runs)
    assert [float(row["elapsed_seconds"]) for row in runs] == [1.25, 2.5, 3.75][
        : len(runs)
    ]
    if swap_first_process_run:
        assert "XIC Results!" in candidates[0]["compare_differences"]
    reference, control = (
        Path(baseline["workbook_path"]),
        Path(candidates[-1]["workbook_path"]),
    )
    assert not compare_workbooks(reference, control).matched
    for path in (reference, control):
        with closing(load_workbook(path, read_only=True, data_only=True)) as book:
            header, *rows = book["XIC Results"].values
            areas = {
                r[header.index("SampleName")]: r[header.index("Area")] for r in rows
            }
            assert len(rows) == len(areas) == len(heights)
            for name, height in heights.items():
                expected = height * 0.08 * math.sqrt(2 * math.pi) * 60
                assert areas[name] == pytest.approx(expected, rel=0.05)
    assert {p.stem for p in opened.iterdir()} == set(heights)
    assert all(int(p.read_text()) != os.getpid() for p in opened.iterdir())


def test_benchmark_reports_refused_publication_without_overwriting_it(
    tmp_path, monkeypatch, capsys
):
    raw = synthetic_batch(tmp_path, monkeypatch, {"A": 1000})
    path = tmp_path / "benchmark/serial_w1/xic_results_serial_w1.xlsx"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"previous run")
    assert (
        benchmark.main(
            [
                "--base-dir",
                str(tmp_path),
                "--data-dir",
                str(raw),
                "--output-dir",
                str(path.parent.parent),
            ]
        )
        == 2
    )
    assert "already exists" in capsys.readouterr().err
    assert path.read_bytes() == b"previous run"


def test_invalid_worker_list_does_not_launch_a_partial_benchmark(tmp_path):
    with pytest.raises(SystemExit) as exc:
        benchmark.main(
            [
                "--data-dir",
                str(tmp_path),
                "--workers",
                "2,0",
                "--output-dir",
                str(tmp_path / "out"),
            ]
        )
    assert exc.value.code == 2
    assert not (tmp_path / "out").exists()
