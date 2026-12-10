from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy.stats import f_oneway, kruskal

from xic_extractor.statistics.analysis.anova import run_anova
from xic_extractor.statistics.analysis.pca import PCAResult
from xic_extractor.statistics.analysis.univariate import volcano_analysis


def test_anova_reports_a_group_with_too_few_values_as_unavailable():
    labels = pd.Series(["A"] * 3 + ["B"] * 3 + ["C"] * 3)
    df = pd.DataFrame(
        {
            "complete": [1, 2, 3, 4, 5, 6, 8, 9, 10],
            "missing_c": [1, 2, 3, 20, 21, 22, np.nan, np.nan, 30],
        }
    )
    rows = run_anova(df, labels, use_fdr=False, posthoc=False).result_df
    rows = rows.set_index("Feature")
    expected = f_oneway(df.complete[:3], df.complete[3:6], df.complete[6:])
    assert rows.loc["complete", "statistic"] == pytest.approx(expected.statistic)
    assert rows.loc["complete", "pvalue"] == pytest.approx(expected.pvalue)
    assert rows.loc["missing_c", "test_status"] == "unavailable"
    assert (
        rows.loc["missing_c", "test_reason"] == "fewer_than_two_observations_in_group"
    )


def test_kruskal_reports_no_tukey_posthoc():
    df = pd.DataFrame({"F": [1, 2, 3, 8, 9, 10, 20, 21, 22]})
    labels = ["A"] * 3 + ["B"] * 3 + ["C"] * 3
    result = run_anova(df, labels, nonpar=True, use_fdr=False, posthoc=True)
    expected = kruskal(df.F[:3], df.F[3:6], df.F[6:])
    assert result.result_df.loc[0, "pvalue"] == pytest.approx(expected.pvalue)
    assert result.posthoc_df is None
    assert result.posthoc_status == "not_supported"


def test_volcano_keeps_untestable_features_apart_from_nonsignificant():
    df = pd.DataFrame(
        {
            "insufficient": [1, np.nan, np.nan, 4, 5, 6],
            "constant": [2, 2, 2, 2, 2, 2],
            "valid": [1, 2, 3, 1.1, 2.1, 3.1],
        }
    )
    rows = volcano_analysis(df, ["A"] * 3 + ["B"] * 3, "A", "B", use_fdr=False)
    rows = rows.result_df.set_index("Feature")
    assert rows.loc["insufficient", "test_status"] == "unavailable"
    assert rows.loc["constant", "test_status"] == "unavailable"
    assert rows.loc["valid", "test_status"] == "ok"
    assert not rows.significant.any()


def test_volcano_fold_change_is_the_group_mean_ratio():
    df = pd.DataFrame(
        {
            "positive": [10, 10, 10, 5, 5, 5],
            "zero_num": [0, 0, 0, 5, 5, 5],
            "zero_den": [5, 5, 5, 0, 0, 0],
            "both_zero": [0, 0, 0, 0, 0, 0],
            "negative": [-2, -2, -2, 5, 5, 5],
        }
    )
    rows = volcano_analysis(df, ["A"] * 3 + ["B"] * 3, "A", "B", use_fdr=False)
    rows = rows.result_df.set_index("Feature")
    assert rows.loc["positive", "log2FC"] == pytest.approx(1.0)
    assert rows.loc["zero_num", "log2FC"] == -np.inf
    assert rows.loc["zero_den", "log2FC"] == np.inf
    assert rows.loc["both_zero", "fc_status"] == "both_zero"
    assert rows.loc["negative", "fc_status"] == "nonpositive_intensity"
    assert rows.loc[["zero_num", "zero_den"], "significant"].all()
    assert not rows.loc[["both_zero", "negative"], "significant"].any()


def test_pca_ellipse_holds_the_chi_square_quantile_of_each_group_covariance():
    a = [(-3.0, 0.0), (3.0, 0.0), (0.0, -1.0), (0.0, 1.0)]
    b = [(10.0, 10.0), (12.0, 12.0), (14.0, 14.0), (10.0, 12.0)]
    lone = [(50.0, 50.0), (51.0, 50.0)]
    scores = np.array(a + b + lone)
    result = PCAResult(
        scores=scores,
        loadings=np.zeros((1, 2)),
        explained_variance_ratio=np.array([0.6, 0.3]),
        feature_names=["F1"],
        sample_names=[f"S{i}" for i in range(len(scores))],
        labels=["A"] * 4 + ["B"] * 4 + ["C"] * 2,
    )

    ellipses = result.get_ellipse_df().set_index("group")

    assert list(ellipses.index) == ["A", "B"]
    quantile = 5.991464547107979
    first = ellipses.loc["A"]
    assert (first["center_PC1"], first["center_PC2"]) == (0.0, 0.0)
    assert first["semi_major"] == pytest.approx(np.sqrt(6.0 * quantile))
    assert first["semi_minor"] == pytest.approx(np.sqrt(2 / 3 * quantile))
    assert abs(first["angle_deg"]) == pytest.approx(0.0, abs=1e-9)
    second = ellipses.loc["B"]
    cov = np.cov(np.array(b).T, ddof=1)
    centre = np.array(b).mean(axis=0)
    turn = np.radians(second["angle_deg"])
    axes = np.array([[np.cos(turn), -np.sin(turn)], [np.sin(turn), np.cos(turn)]])
    for t in np.linspace(0, 2 * np.pi, 7):
        edge = centre + axes @ np.array(
            [second["semi_major"] * np.cos(t), second["semi_minor"] * np.sin(t)]
        )
        offset = edge - centre
        assert offset @ np.linalg.solve(cov, offset) == pytest.approx(quantile)
