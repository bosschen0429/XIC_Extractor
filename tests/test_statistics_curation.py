from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import mannwhitneyu

from xic_extractor.statistics.inputs import read_curated_matrix
from xic_extractor.statistics.publication import write_statistics
from xic_extractor.statistics.run import StatisticsConfig, analyze_curated_matrix
from xic_extractor.tabular_io import read_delimited_rows

CURATION = Path(__file__).parent / "fixtures" / "statistics_curation"

PQN_FACTORS = {"QC1": 1.0, "QC2": 1.0, "A1": 0.7, "A2": 1.5, "B1": 1.25, "B2": 2.4}


def _run(tmp_path: Path, settings: dict, curation: Path = CURATION) -> Path:
    output = tmp_path / "statistics"
    result = analyze_curated_matrix(
        read_curated_matrix(curation), StatisticsConfig.from_dict(settings)
    )
    write_statistics(result, output)
    return output


def test_statistics_publish_pqn_and_compare_only_study_samples(tmp_path):
    """QC medians are 10, 20 and 4 for F000017, F000081 and F000125; all-zero
    F000004 has no reference. A sample's factor is its median quotient."""
    output = _run(
        tmp_path,
        {
            "normalization": {"method": "QCMedianPQN"},
            "analyses": {
                "pca": {"n_components": 2},
                "volcano": {"comparisons": [{"group1": "A", "group2": "B"}]},
            },
        },
    )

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
    log2fc = np.log2(np.median(np.divide.outer(a, b)))
    first = volcano["F000017"]
    assert float(first["log2FC"]) == pytest.approx(log2fc)
    assert float(first["pvalue"]) == pytest.approx(
        mannwhitneyu(a, b, alternative="two-sided").pvalue
    )
    assert volcano["F000004"]["fc_status"] == "both_zero"
    with (output / "comparisons.csv").open(encoding="utf-8-sig", newline="") as file:
        table = {row["feature_id"]: row for row in csv.DictReader(file)}
    assert float(table["F000017"]["A/B log2FC"]) == pytest.approx(log2fc)
    assert table["F000017"]["A/B FDR"] == first["pvalue_adj"]


def test_statistics_report_a_curation_without_sample_metadata(tmp_path):
    curation = tmp_path / "curation"
    shutil.copytree(CURATION, curation)
    (curation / "sample_metadata.tsv").unlink()

    with pytest.raises(ValueError, match="樣本資訊"):
        _run(tmp_path, {"analyses": {"pca": {}}}, curation)
    assert not (tmp_path / "statistics").exists()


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
