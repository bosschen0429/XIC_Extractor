"""Two-group volcano analysis: Mann-Whitney U test with Benjamini-Hochberg FDR
within each comparison, and the median of all cross-group ratios as the fold
change, so a point's side agrees with the rank test. A feature is significant
when it passes both the FDR and the fold-change threshold."""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu

from xic_extractor.statistics.analysis.contract import (
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options


class VolcanoResult:
    def __init__(
        self,
        result_df: pd.DataFrame,
        group1: str,
        group2: str,
        fc_thresh: float,
        p_thresh: float,
    ):
        self.result_df = result_df
        self.group1 = group1
        self.group2 = group2
        self.fc_thresh = fc_thresh
        self.p_thresh = p_thresh

    def public_output(self) -> PublicOutput:
        return PublicOutput.from_fields(
            self,
            metrics=("group1", "group2", "fc_thresh", "p_thresh"),
            tables={"features": self.result_df},
        )


def median_ratio_log2fc(values1: np.ndarray, values2: np.ndarray) -> tuple[float, str]:
    """log2 of the median of every group1 / group2 ratio, the scale estimate
    that matches the Mann-Whitney test, with a status when it is undefined."""
    values1 = values1[~np.isnan(values1)]
    values2 = values2[~np.isnan(values2)]
    if not len(values1) or not len(values2):
        return np.nan, "no_values"
    if (values1 < 0).any() or (values2 < 0).any():
        return np.nan, "nonpositive_intensity"
    with np.errstate(divide="ignore", invalid="ignore"):
        ratios = np.divide.outer(values1, values2).ravel()
    ratios = ratios[~np.isnan(ratios)]
    if not len(ratios):
        return np.nan, "both_zero"
    median = float(np.median(ratios))
    if median == 0:
        return -np.inf, "zero_numerator"
    if np.isinf(median):
        return np.inf, "zero_denominator"
    return float(np.log2(median)), "ok"


def benjamini_hochberg(pvalues: np.ndarray) -> np.ndarray:
    """Step-up adjusted p-values: from the largest rank down, the running
    minimum of p * m / rank, capped at 1."""
    order = np.argsort(pvalues)
    ranked = pvalues[order] * len(pvalues) / np.arange(1, len(pvalues) + 1)
    adjusted = np.minimum(np.minimum.accumulate(ranked[::-1])[::-1], 1.0)
    result = np.empty_like(adjusted)
    result[order] = adjusted
    return result


def mann_whitney_tests(
    values1: np.ndarray, values2: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Two-sided p-value per column of two sample x feature arrays, missing
    values left out; without a test, 1 and the reason why.

    SciPy picks its exact or normal method once per call, from the group sizes
    and whether any values tie, so a call only takes columns alike in all three."""
    observed1, observed2 = ~np.isnan(values1), ~np.isnan(values2)
    sizes1, sizes2 = observed1.sum(axis=0), observed2.sum(axis=0)
    pooled = np.sort(np.concatenate((values1, values2)), axis=0)
    tied = (pooled[1:] == pooled[:-1]).any(axis=0)
    too_few = np.minimum(sizes1, sizes2) < 2
    pvalues = np.full(len(too_few), np.nan)
    kinds = np.stack((sizes1, sizes2, tied))
    for kind in np.unique(kinds[:, ~too_few], axis=1).T:
        columns = np.flatnonzero((kinds.T == kind).all(axis=1))
        pvalues[columns] = mannwhitneyu(
            values1.T[columns][observed1.T[columns]].reshape(len(columns), -1),
            values2.T[columns][observed2.T[columns]].reshape(len(columns), -1),
            alternative="two-sided",
            axis=1,
        ).pvalue
    reasons = np.full(len(pvalues), None, dtype=object)
    reasons[np.isnan(pvalues)] = "test_failed: nonfinite_test_result"
    reasons[too_few] = "fewer_than_two_observations_in_group"
    return np.where(np.isnan(pvalues), 1.0, pvalues), reasons


def volcano_analysis(
    df: pd.DataFrame,
    labels,
    group1: str,
    group2: str,
    fc_thresh: float = 2.0,
    p_thresh: float = 0.05,
    fc_df: pd.DataFrame | None = None,
) -> VolcanoResult:
    """Test ``df``; take fold changes from ``fc_df`` (default ``df``)."""
    labels_arr = np.asarray(labels)
    in1, in2 = labels_arr == group1, labels_arr == group2
    source = df if fc_df is None else fc_df.reindex(index=df.index, columns=df.columns)
    tested, folded = df.to_numpy(float), source.to_numpy(float)
    folds = map(median_ratio_log2fc, folded[in1].T, folded[in2].T, strict=True)
    log2fc, fc_status = zip(*folds, strict=True)
    pvals_raw, reasons = mann_whitney_tests(tested[in1], tested[in2])
    statuses = np.where(pd.isna(reasons), "ok", "unavailable")
    pvals_adj = benjamini_hochberg(pvals_raw)
    significant = (
        (np.abs(np.asarray(log2fc)) >= np.log2(fc_thresh))
        & (pvals_adj < p_thresh)
        & (statuses == "ok")
        & np.isin(fc_status, ["ok", "zero_numerator", "zero_denominator"])
    )
    result_df = pd.DataFrame(
        {
            "Feature": df.columns,
            "log2FC": log2fc,
            "fc_status": fc_status,
            "pvalue": pvals_raw,
            "pvalue_adj": pvals_adj,
            "significant": significant,
            "test_status": statuses,
            "test_reason": reasons,
        }
    )
    return VolcanoResult(result_df, group1, group2, fc_thresh, p_thresh)


def analyze(inputs: StudyInputs, options: dict) -> tuple[MethodResult, ...]:
    """One volcano result per listed comparison, each its own FDR family."""
    check_options("volcano", options, comparisons=list, fc_thresh=float, p_thresh=float)
    shared = dict(options)
    comparisons = shared.pop("comparisons", [])
    if not comparisons:
        raise ValueError("volcano requires at least one comparison")
    if not shared.get("fc_thresh", 2.0) >= 1:
        raise ValueError("volcano.fc_thresh must be at least 1")
    if not 0 < shared.get("p_thresh", 0.05) <= 1:
        raise ValueError("volcano.p_thresh must be above 0 and at most 1")
    seen = set()
    for comparison in comparisons:
        if not isinstance(comparison, dict):
            raise ValueError("volcano.comparisons must list group1/group2 objects")
        check_options("volcano comparison", comparison, group1=str, group2=str)
        pair = (comparison.get("group1"), comparison.get("group2"))
        if pair in seen:
            raise ValueError(f"volcano lists {pair[0]} / {pair[1]} twice")
        seen.add(pair)
    return tuple(_compare(inputs, comparison, shared) for comparison in comparisons)


def _compare(inputs: StudyInputs, comparison: dict, shared: dict) -> MethodResult:
    groups = inputs.grouped(
        "volcano", (comparison.get("group1"), comparison.get("group2"))
    )
    selected = inputs.univariate(groups)
    fc = inputs.fold_change_for(selected)
    outcome = selected.fit(volcano_analysis, groups, fc_df=fc, **shared, **comparison)
    if outcome.result is not None:
        outcome.test_statuses(outcome.result.result_df)
    return outcome
