from __future__ import annotations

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
                "volcano": {"group1": "A", "group2": "B", "use_fdr": False},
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
        row["Feature"]: row
        for row in read_delimited_rows(
            output / "volcano" / "result_df.tsv", required_columns=("Feature",)
        )
    }
    a = np.array([10 / 0.7, 12 / 1.5])
    b = np.array([20 / 1.25, 24 / 2.4])
    first = volcano["F000017"]
    assert float(first["log2FC"]) == pytest.approx(np.log2(a.mean() / b.mean()))
    assert float(first["pvalue"]) == pytest.approx(ttest_ind(a, b).pvalue)
    assert volcano["F000004"]["fc_status"] == "both_zero"


def test_statistics_report_a_curation_without_sample_metadata(tmp_path, capsys):
    curation = tmp_path / "curation"
    shutil.copytree(CURATION, curation)
    (curation / "sample_metadata.tsv").unlink()

    code, output = _run(tmp_path, {"analyses": {"pca": {}}}, curation)

    assert code == 1
    assert "樣本資訊" in capsys.readouterr().err
    assert not output.exists()


def test_paired_volcano_rejects_two_samples_of_one_subject(tmp_path, capsys):
    code, _ = _run(
        tmp_path,
        {
            "analyses": {
                "volcano": {
                    "group1": "A",
                    "group2": "B",
                    "paired": True,
                    "pair_ids": {"A1": "s1", "A2": "s1", "B1": "s1", "B2": "s2"},
                }
            }
        },
    )

    assert code == 1
    assert "more than one A sample" in capsys.readouterr().err
