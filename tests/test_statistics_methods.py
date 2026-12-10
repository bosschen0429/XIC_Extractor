from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy.stats import f_oneway, kruskal

from xic_extractor.statistics.analysis.anova import run_anova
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
