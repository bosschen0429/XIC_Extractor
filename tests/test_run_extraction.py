import json
import math
import re
from contextlib import closing

import pytest
from openpyxl import load_workbook

from scripts import run_extraction
from tests.targeted_cli_fixtures import TARGET, synthetic_batch
from xic_extractor.configuration.target_list_files import (
    create_target_list,
    save_target_list,
)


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
        assert receipt["candidate_coverage"] == "complete_acquisition_exact_mass"
        assert receipt["cid_nl_mass_policy"]["nl_tolerance_ppm"] == 10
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

    monkeypatch.setattr(
        "xic_extractor.extraction.pipeline.preflight_raw_reader", edit_source
    )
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


def test_cli_refuses_to_replace_existing_result(tmp_path, monkeypatch, capsys):
    synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
    path = tmp_path / "output" / "xic_results_20260414_0900.xlsx"
    monkeypatch.setattr(run_extraction, "targeted_workbook_path", lambda _dir: path)
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"previous result")
    assert run_extraction.main(["--base-dir", str(tmp_path)]) == 2
    assert "already exists" in capsys.readouterr().err
    assert path.read_bytes() == b"previous result"


@pytest.mark.parametrize(
    "configured", [False, True], ids=["missing-targets", "reader-unavailable"]
)
def test_cli_reports_startup_failure_without_publishing(
    tmp_path, monkeypatch, capsys, configured
):
    if configured:
        synthetic_batch(tmp_path, monkeypatch, {"SampleA": 1000})
        monkeypatch.setattr(
            "xic_extractor.extraction.pipeline.preflight_raw_reader",
            lambda _dll: ["reader unavailable"],
        )
    assert run_extraction.main(["--base-dir", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert ("reader unavailable" if configured else "at least one target row") in err
    assert not list((tmp_path / "output").glob("*.xlsx"))
