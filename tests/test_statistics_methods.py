from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy.stats import mannwhitneyu

from xic_extractor.statistics.analysis.pca import PCAResult, run_pca
from xic_extractor.statistics.analysis.univariate import (
    benjamini_hochberg,
    median_ratio_log2fc,
    volcano_analysis,
)
from xic_extractor.statistics.preprocessing.imputation import impute_missing


def test_volcano_keeps_untestable_features_apart_from_nonsignificant():
    df = pd.DataFrame(
        {
            "insufficient": [1, np.nan, np.nan, 4, 5, 6],
            "constant": [2, 2, 2, 2, 2, 2],
            "valid": [1, 2, 3, 1.1, 2.1, 3.1],
        }
    )
    rows = volcano_analysis(df, ["A"] * 3 + ["B"] * 3, "A", "B")
    rows = rows.result_df.set_index("Feature")
    assert rows.loc["insufficient", "test_status"] == "unavailable"
    assert rows.loc["constant", "test_status"] == "unavailable"
    assert rows.loc["valid", "test_status"] == "ok"
    assert not rows.significant.any()


def test_volcano_tests_each_feature_as_if_it_were_alone():
    """Ties, missing values and undefined tests in one feature leave its
    neighbours' p-values alone, though SciPy's method depends on the first two."""
    nan = np.nan
    df = pd.DataFrame(
        {
            "distinct": [1, 2, 3, 4, 9, 5, 6, 7, 8, 10],
            "tied": [1, 2, 2, 4, 9, 5, 6, 7, 8, 10],
            "one_missing": [1, 2, 3, nan, 9, 5, 6, 7, 8, 10],
            "other_missing": [1, 2, 3, 4, 9, 5, nan, 7, 8, 10],
            "tied_missing": [nan, 2, 3, 3, 9, 5, 6, 7, 8, 10],
            "constant": [2.0] * 10,
            "one_value": [1, nan, nan, nan, nan, 5, 6, 7, 8, 10],
            "all_missing": [nan] * 10,
        }
    )
    rows = volcano_analysis(df, ["A"] * 5 + ["B"] * 5, "A", "B").result_df
    rows = rows.set_index("Feature")
    tested = ["distinct", "tied", "one_missing", "other_missing", "tied_missing"]
    assert rows.loc[tested, "pvalue"].to_dict() == {
        name: mannwhitneyu(
            df[name][:5].dropna(), df[name][5:].dropna(), alternative="two-sided"
        ).pvalue
        for name in tested
    }
    assert rows["test_reason"].dropna().to_dict() == {
        "constant": "test_failed: nonfinite_test_result",
        "one_value": "fewer_than_two_observations_in_group",
        "all_missing": "fewer_than_two_observations_in_group",
    }
    assert (rows["test_status"] == "ok").to_dict() == {
        name: name in tested for name in df
    }


def test_volcano_fold_change_follows_most_pairs_not_an_outlier():
    """One high A sample lifts A's mean above B's, but 20 of the 25 A/B ratios
    are 0.5, so the fold change points down with the rank test."""
    df = pd.DataFrame({"F": [1, 1, 1, 1, 40, 2, 2, 2, 2, 2]})
    rows = volcano_analysis(df, ["A"] * 5 + ["B"] * 5, "A", "B").result_df
    assert rows.loc[0, "log2FC"] == pytest.approx(-1.0)
    assert rows.loc[0, "pvalue"] == pytest.approx(
        mannwhitneyu([1, 1, 1, 1, 40], [2] * 5, alternative="two-sided").pvalue
    )


def test_volcano_significance_needs_both_fdr_and_fold_change():
    df = pd.DataFrame(
        {
            "small": [15, 16, 17, 18, 19, 10, 11, 12, 13, 14],
            "large": [40, 41, 42, 43, 44, 10, 11, 12, 13, 14],
        }
    )
    rows = volcano_analysis(df, ["A"] * 5 + ["B"] * 5, "A", "B", fc_thresh=2.0)
    rows = rows.result_df.set_index("Feature")
    assert (rows["pvalue_adj"] < 0.05).all()
    assert rows["significant"].to_dict() == {"small": False, "large": True}


@pytest.mark.parametrize(
    ("values1", "values2", "expected"),
    [
        ([4, 4, 16], [2, 1], (2.0, "ok")),
        ([0, 0], [5, 5], (-np.inf, "zero_numerator")),
        ([5, 5], [0, 0], (np.inf, "zero_denominator")),
        ([0, 0], [0, 0], (None, "both_zero")),
        ([-2, 1], [5, 5], (None, "nonpositive_intensity")),
        ([np.nan, np.nan], [5, 5], (None, "no_values")),
    ],
)
def test_median_ratio_reports_why_a_fold_change_is_undefined(
    values1, values2, expected
):
    log2fc, status = median_ratio_log2fc(
        np.array(values1, float), np.array(values2, float)
    )
    assert status == expected[1]
    if expected[0] is None:
        assert np.isnan(log2fc)
    else:
        assert log2fc == expected[0]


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


def test_benjamini_hochberg_matches_a_hand_computed_step_up():
    adjusted = benjamini_hochberg(np.array([0.01, 0.04, 0.03, 0.2]))

    assert adjusted == pytest.approx([0.04, 0.16 / 3, 0.16 / 3, 0.2])


def test_pca_components_carry_the_covariance_eigenvalues():
    data = pd.DataFrame(
        [[2.0, 0.0, 1.0], [0.0, 1.0, 3.0], [4.0, 2.0, 0.0], [1.0, 5.0, 2.0]],
        columns=["F1", "F2", "F3"],
    )
    eigenvalues = np.linalg.eigvalsh(np.cov(data.to_numpy().T))[::-1]

    result = run_pca(data, ["A", "A", "B", "B"], n_components=2)

    assert result.explained_variance_ratio == pytest.approx(
        eigenvalues[:2] / eigenvalues.sum()
    )
    assert result.scores.var(axis=0, ddof=1) == pytest.approx(eigenvalues[:2])


def test_each_volcano_comparison_tests_only_its_groups_in_its_own_fdr_family():
    from xic_extractor.statistics.analysis import univariate
    from xic_extractor.statistics.analysis.contract import StudyInputs

    rng = np.random.default_rng(7)
    samples = [f"{group}{n}" for group in "ABC" for n in range(4)]
    data = pd.DataFrame(
        rng.lognormal(3, 0.4, (12, 6)),
        index=samples,
        columns=pd.Index([f"F{n}" for n in range(6)], name="feature_id"),
    )
    groups = pd.Series([name[0] for name in samples], index=samples)
    inputs = StudyInputs({"transformed": data, "row_normed": data}, groups)

    ab, ac = univariate.analyze(
        inputs,
        {
            "comparisons": [
                {"group1": "A", "group2": "B"},
                {"group1": "A", "group2": "C"},
            ]
        },
    )

    assert ac.sample_ids == ["A0", "A1", "A2", "A3", "C0", "C1", "C2", "C3"]
    rows = ac.result.result_df
    assert rows["pvalue_adj"].to_numpy() == pytest.approx(
        benjamini_hochberg(rows["pvalue"].to_numpy())
    )
    alone = volcano_analysis(data.loc[ac.sample_ids], groups[ac.sample_ids], "A", "C")
    assert rows["pvalue_adj"].to_numpy() == pytest.approx(
        alone.result_df["pvalue_adj"].to_numpy()
    )
    assert ab.sample_ids == samples[:8]


def test_min_imputation_fills_from_each_feature_and_keeps_measured_zeros():
    nan = np.nan
    data = pd.DataFrame(
        {"F1": [10.0, nan, 0.0], "F2": [nan, 40.0, 20.0], "F3": [nan, 0.0, nan]}
    )

    filled = impute_missing(data, "min", divisor=5)

    assert filled.to_dict("list") == {
        "F1": [10.0, 2.0, 0.0],
        "F2": [4.0, 40.0, 20.0],
        "F3": [1e-10, 0.0, 1e-10],
    }
