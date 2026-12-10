from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import ttest_ind

from scripts.run_statistics import main
from xic_extractor.tabular_io import read_delimited_rows

CURATION = Path(__file__).parent / "fixtures" / "statistics_curation"

PQN_FACTORS = {"QC1": 1.0, "QC2": 1.0, "A1": 0.7, "A2": 1.5, "B1": 1.25, "B2": 2.4}


def _run(tmp_path: Path, settings: dict, curation: Path = CURATION) -> tuple[int, Path]:
    config = tmp_path / "settings.json"
    config.write_text(json.dumps(settings), encoding="utf-8")
    output = tmp_path / "statistics"
    return main(
        [str(curation), "--config", str(config), "--output-dir", str(output)]
    ), output


def test_statistics_publish_pqn_and_compare_only_study_samples(tmp_path):
    """QC medians are 10, 20 and 4 for F000017, F000081 and F000125; all-zero
    F000004 has no reference. A sample's factor is its median quotient."""
    code, output = _run(
        tmp_path,
        {
            "normalization": {"method": "QCMedianPQN"},
            "analyses": {
                "pca": {"n_components": 2},
                "volcano": {
                    "comparisons": [{"group1": "A", "group2": "B"}],
                    "use_fdr": False,
                },
            },
        },
    )

    assert code == 0
    summary = json.loads((output / "statistics_summary.json").read_text("utf-8"))
    assert summary["preprocessing"]["normalization"]["factors"] == pytest.approx(
        PQN_FACTORS
    )
    assert summary["methods"]["pca"]["sample_ids"] == ["A1", "A2", "B1", "B2"]
    volcano = {
        row["feature_id"]: row
        for row in read_delimited_rows(
            output / "volcano" / "1" / "features.tsv", required_columns=("feature_id",)
        )
    }
    a = np.array([10 / 0.7, 12 / 1.5])
    b = np.array([20 / 1.25, 24 / 2.4])
    first = volcano["F000017"]
    assert float(first["log2FC"]) == pytest.approx(np.log2(a.mean() / b.mean()))
    assert float(first["pvalue"]) == pytest.approx(ttest_ind(a, b).pvalue)
    assert volcano["F000004"]["fc_status"] == "both_zero"
    with (output / "comparisons.csv").open(encoding="utf-8-sig", newline="") as file:
        table = {row["feature_id"]: row for row in csv.DictReader(file)}
    assert float(table["F000017"]["A/B log2FC"]) == pytest.approx(
        np.log2(a.mean() / b.mean())
    )
    assert float(table["F000017"]["A/B p"]) == pytest.approx(ttest_ind(a, b).pvalue)


def test_statistics_report_a_curation_without_sample_metadata(tmp_path, capsys):
    curation = tmp_path / "curation"
    shutil.copytree(CURATION, curation)
    (curation / "sample_metadata.tsv").unlink()

    code, output = _run(tmp_path, {"analyses": {"pca": {}}}, curation)

    assert code == 1
    assert "樣本資訊" in capsys.readouterr().err
    assert not output.exists()


def test_reference_feature_normalization_divides_by_that_feature(tmp_path):
    code, output = _run(
        tmp_path,
        {
            "normalization": {"method": "CompNorm", "reference_feature": "F000017"},
            "analyses": {"pca": {}},
        },
    )

    assert code == 0
    summary = json.loads((output / "statistics_summary.json").read_text("utf-8"))
    assert summary["preprocessing"]["normalization"]["reference_feature"] == "F000017"
    normed = {
        row["sample"]: row
        for row in read_delimited_rows(
            output / "matrices" / "row_normed.tsv", required_columns=("sample",)
        )
    }
    assert float(normed["A1"]["F000081"]) == pytest.approx(8 / 10 * 1000)
    assert float(normed["B2"]["F000081"]) == pytest.approx(21 / 24 * 1000)


def test_paired_volcano_rejects_two_samples_of_one_subject(tmp_path, capsys):
    code, _ = _run(
        tmp_path,
        {
            "analyses": {
                "volcano": {
                    "comparisons": [{"group1": "A", "group2": "B", "paired": True}],
                    "pair_ids": {"A1": "s1", "A2": "s1", "B1": "s1", "B2": "s2"},
                }
            }
        },
    )

    assert code == 1
    assert "more than one A sample" in capsys.readouterr().err


def test_workbench_runs_and_reopens_statistics_on_a_written_curation(tmp_path):
    import time

    from tests.matrix_curation_fixtures import _run as curate
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from tests.workbench_http import workbench_client
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv
    from xic_workbench.application import create_workspace

    source = alignment_output(tmp_path / "alignment")
    samples = tmp_path / "samples.tsv"
    write_tsv(samples, sample_rows(), SAMPLE_METADATA_COLUMNS)
    curation = tmp_path / "alignment" / "matrix_curation_test"
    assert curate(source, samples, curation).returncode == 0

    with workbench_client(create_workspace(config_dir=tmp_path / "config")) as request:
        status, described, _ = request(
            "/api/statistics/describe", {"curation_dir": str(curation)}
        )
        assert status == 200, described
        assert described["qc_count"] == 1
        assert [(g["name"], g["count"]) for g in described["groups"]] == [
            ("Tumor", 2),
            ("Normal", 1),
        ]
        assert described["result"] is None
        status, state, _ = request(
            "/api/analysis/start",
            {
                "kind": "statistics",
                "values": {
                    "curation_dir": str(curation),
                    "settings": {
                        "imputation": {"method": "min"},
                        "analyses": {
                            "pca": {"n_components": 2},
                            "volcano": {
                                "comparisons": [{"group1": "Tumor", "group2": "Normal"}]
                            },
                        },
                    },
                },
            },
        )
        assert status == 202, state
        deadline = time.monotonic() + 60
        while state["job"]["status"] == "running":
            assert time.monotonic() < deadline, state
            time.sleep(0.05)
            state = request("/api/analysis")[1]
        job = state["job"]
        assert job["status"] == "succeeded", job
        reopened = request("/api/statistics/describe", {"curation_dir": str(curation)})

    result = job["result"]
    assert Path(result["output_dir"]).parent == curation
    pca = result["methods"]["pca"]
    assert [(p["sample"], p["group"]) for p in pca["points"]] == [
        ("S1", "Tumor"),
        ("S2", "Tumor"),
        ("S3", "Normal"),
    ]
    (comparison,) = result["methods"]["volcano"]["comparisons"]
    assert (comparison["group1"], comparison["group2"]) == ("Tumor", "Normal")
    volcano = {p["feature_id"]: p for p in comparison["points"]}
    complete = volcano["F000003"]
    assert complete["log2fc"] == pytest.approx(-1.0)
    assert result["features"] == [
        {"feature_id": "F000002", "mz": 102.0, "rt": 2.5, "area": 3.0, "area_level": 1},
        {
            "feature_id": "F000003",
            "mz": 103.0,
            "rt": 2.5,
            "area": 20.0,
            "area_level": 5,
        },
    ]
    assert result["area_edges"] == pytest.approx([3.0, 6.4, 9.8, 13.2, 16.6, 20.0])
    assert complete["p"] is None and complete["test_status"] == "unavailable"
    assert reopened[1]["result"] == result
