import hashlib
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from os import utime
from threading import Barrier

import pytest
from openpyxl import Workbook, load_workbook

from scripts import run_extraction
from tests.targeted_cli_fixtures import TARGET, synthetic_batch
from xic_extractor.applications.targeted import output_boundary
from xic_extractor.configuration.target_list_files import (
    create_target_list,
    save_target_list,
)
from xic_extractor.output.targeted_curve_store import (
    curve_store_path,
    open_curve_store,
)


def test_cli_rejects_unsupported_saved_sequence_before_acquisition(
    tmp_path, monkeypatch, capsys
):
    from xic_extractor.configuration.workspace_state import save_workspace

    synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
    source = tmp_path / "batch.docx"
    source.touch()
    save_workspace(
        tmp_path / "config", settings={"injection_order_source": str(source)}
    )
    assert run_extraction.main(["--base-dir", str(tmp_path)]) == 2
    assert "batch.docx: 不支援的序列表檔案格式" in capsys.readouterr().err
    assert not list((tmp_path / "output").glob("*.xlsx"))


def test_default_cli_publishes_sample_measurements(tmp_path, monkeypatch, capsys):
    heights = {"SampleA": 1000, "SampleB": 2200}
    synthetic_batch(tmp_path, monkeypatch, heights)
    assert run_extraction.main(["--base-dir", str(tmp_path)]) == 0
    stdout = capsys.readouterr().out
    assert "Processed files: 2" in stdout
    assert "2/2" in stdout
    (path,) = (tmp_path / "output").glob("*.xlsx")
    assert re.fullmatch(r"xic_results_\d{8}_\d{4}\.xlsx", path.name)
    with closing(load_workbook(path, read_only=True, data_only=True)) as book:
        assert book.active.title == "摘要"
        meta = {key: value for key, _, value in book["Run Metadata"].values}
        assert all(
            meta[key]
            for key in (
                "app_version",
                "generated_at",
                "targeted_strategy",
                "signal_processing_method",
                "signal_processing_window_points",
            )
        )
        receipt = json.loads(meta["targeted_strategy"])
        assert receipt["strategy"] == "cid-nl"
        assert receipt["candidate_coverage"] == "reference_rt_local_window_exact_mass"
        assert receipt["cid_nl_mass_policy"]["nl_tolerance_ppm"] == 10
        header, *values = book["Sample Context"].values
        assert {
            (row[header.index("raw_stem")], row[header.index("sample_role")])
            for row in values
        } == {("SampleA", "sample"), ("SampleB", "sample")}
        header, *values = book["XIC Results"].values
        assert {"依據", "疑點"} <= set(header)
        rows = [dict(zip(header, row, strict=True)) for row in values]
        assert sorted(row["SampleName"] for row in rows) == sorted(heights)
        for row in rows:
            assert row["Target"] == "Analyte"
            assert row["RT"] == pytest.approx(9, abs=0.004)
            assert row["PeakStart"] < row["RT"] < row["PeakEnd"]
            area_counts_seconds = (
                heights[row["SampleName"]] * 0.08 * 60 * math.sqrt(2 * math.pi)
            )
            assert row["Area"] == pytest.approx(area_counts_seconds, rel=0.05)


def test_cli_uses_chosen_batch_and_target_list_snapshot(tmp_path, monkeypatch):
    raw = synthetic_batch(
        tmp_path, monkeypatch, {"NewBatch": 1000}, configured_dir=tmp_path / "missing"
    )
    chosen = tmp_path / "targets.xlsx"
    save_target_list(create_target_list([{**TARGET, "label": "Chosen"}]), chosen)

    def edit_source(_dll):
        chosen.write_bytes(b"edited during extraction")
        return []

    monkeypatch.setattr("xic_extractor.raw.reader.preflight_raw_reader", edit_source)
    args = [
        "--base-dir",
        str(tmp_path),
        "--data-dir",
        str(raw),
        "--targets",
        str(chosen),
    ]
    assert run_extraction.main(args) == 0
    (path,) = (tmp_path / "output").glob("*.xlsx")
    with closing(load_workbook(path, read_only=True)) as book:
        header, values = book["XIC Results"].values
        row = dict(zip(header, values, strict=True))
        assert (row["SampleName"], row["Target"]) == ("NewBatch", "Chosen")


@pytest.mark.parametrize("active_sheet", ["Cover", "Sequence"])
def test_cli_publishes_the_adopted_sample_roster(tmp_path, monkeypatch, active_sheet):
    """The RAW chronology, not the sequence document numbering, owns order."""
    from xic_inspector.api import SelectionRequest, prepare_report

    heights = {"SampleA": 1000, "PoolB": 2200}
    raw_dir = synthetic_batch(tmp_path, monkeypatch, heights)
    for stem, stamp in (("PoolB", 1_760_000_000), ("SampleA", 1_760_000_060)):
        utime(raw_dir / f"{stem}.raw", (stamp, stamp))
    sequence = tmp_path / "sequence.xlsx"
    with closing(Workbook()) as source:
        source.active.title = "Cover"
        source.active.append(["Sequence export"])
        source.active.append(["See the Sequence sheet"])
        sheet = source.create_sheet("Sequence")
        sheet.append(["Order", "File Name", "Sample Name", "Sample Type", "Group"])
        sheet.append([1, "SampleA", "SampleA", "Sample", "Tumor"])
        sheet.append([2, "PoolB", "PoolB", "QC", "Tumor"])
        source.active = source[active_sheet]
        source.save(sequence)

    assert (
        run_extraction.main(
            ["--base-dir", str(tmp_path), "--injection-order-source", str(sequence)]
        )
        == 0
    )
    (path,) = (tmp_path / "output").glob("*.xlsx")
    sequence.unlink()
    with closing(load_workbook(path, read_only=True, data_only=True)) as book:
        context = book["Sample Context"]
        assert context.sheet_state == "hidden"
        header, *values = context.values
        roster = [dict(zip(header, row, strict=True)) for row in values]
        assert [
            tuple(
                row[key]
                for key in (
                    "sample_name",
                    "raw_stem",
                    "injection_order",
                    "sample_role",
                    "group",
                )
            )
            for row in roster
        ] == [
            ("PoolB", "PoolB", 1, "qc", "Tumor"),
            ("SampleA", "SampleA", 2, "sample", "Tumor"),
        ]
        assert book["摘要"]["A2"].value.startswith(
            "1 個樣本 · 未納入：QC 1 針 · 1 個目標"
        )
        header, *values = book["XIC Results"].values
        rows = [dict(zip(header, row, strict=True)) for row in values]
        assert {row["SampleName"]: row["Group"] for row in rows} == {
            "PoolB": "Tumor",
            "SampleA": "Tumor",
        }
        for row in rows:
            assert row["Counted Detection"] == "TRUE"
            expected_area = (
                60 * heights[row["SampleName"]] * 0.08 * math.sqrt(2 * math.pi)
            )
            assert row["Area"] == pytest.approx(expected_area, rel=0.05)

    report = prepare_report(
        path, SelectionRequest(strategy="query", target_ids=("Analyte",))
    )
    summary = report.payload["summary"]
    overview = summary["overview"]
    assert overview["sample_count"] == 1
    assert overview["other_samples"] == {"QC": 1}
    assert (overview["analyte_counted"], overview["analyte_total"]) == (1, 1)
    assert {
        row["sample_key"]: (row["sample_stem"], row["group"])
        for row in summary["samples"]
    } == {"PoolB": ("PoolB", "Tumor"), "SampleA": ("SampleA", "Tumor")}


@pytest.fixture
def same_minute(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 4, 14, 9, 0, tzinfo=tz)

    monkeypatch.setattr(output_boundary, "datetime", FixedDatetime)
    return "xic_results_20260414_0900"


def _assert_published_with_their_curves(output_dir, workbooks):
    assert set(output_dir.iterdir()) == {
        path
        for workbook in workbooks
        for path in (workbook, curve_store_path(workbook))
    }
    for workbook in workbooks:
        with closing(load_workbook(workbook, read_only=True)) as book:
            assert "XIC Results" in book.sheetnames
        digest = hashlib.sha256(workbook.read_bytes()).hexdigest()
        assert open_curve_store(workbook, digest).state == "saved"


def test_cli_same_minute_runs_publish_both_results(tmp_path, monkeypatch, same_minute):
    synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
    args = ["--base-dir", str(tmp_path)]
    assert run_extraction.main(args) == 0
    first = tmp_path / "output" / f"{same_minute}.xlsx"
    previous = first.read_bytes()

    assert run_extraction.main(args) == 0

    second = first.with_stem(f"{same_minute}_2")
    assert first.read_bytes() == previous
    _assert_published_with_their_curves(first.parent, [first, second])


def test_concurrent_cli_runs_publish_distinct_workbooks(
    tmp_path, monkeypatch, same_minute
):
    synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
    output_dir = tmp_path / "output"
    ready_to_publish = Barrier(2)
    render_workbook = output_boundary.write_excel_from_run_output

    def render_then_wait(*args, **kwargs):
        render_workbook(*args, **kwargs)
        ready_to_publish.wait(timeout=10)

    monkeypatch.setattr(
        output_boundary, "write_excel_from_run_output", render_then_wait
    )
    args = ["--base-dir", str(tmp_path)]

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(run_extraction.main, [args, args]))

    assert outcomes == [0, 0]
    _assert_published_with_their_curves(
        output_dir,
        [output_dir / f"{same_minute}.xlsx", output_dir / f"{same_minute}_2.xlsx"],
    )


@pytest.mark.parametrize(
    "configured", [False, True], ids=["missing-targets", "reader-unavailable"]
)
def test_cli_reports_startup_failure_without_publishing(
    tmp_path, monkeypatch, capsys, configured
):
    if configured:
        synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
        monkeypatch.setattr(
            "xic_extractor.raw.reader.preflight_raw_reader",
            lambda _dll: ["reader unavailable"],
        )
    assert run_extraction.main(["--base-dir", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert ("reader unavailable" if configured else "at least one target row") in err
    assert not list((tmp_path / "output").glob("*.xlsx"))
