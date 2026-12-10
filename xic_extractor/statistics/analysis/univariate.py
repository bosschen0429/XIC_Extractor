"""Two-group volcano analysis: group-mean fold change, Student's t-test and
Benjamini-Hochberg FDR within each comparison."""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import ttest_ind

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


def _log2fc_with_status(
    mean1: pd.Series, mean2: pd.Series
) -> tuple[pd.Series, pd.Series]:
    """Exact group-mean ratio, with explicit status for undefined intensities."""
    status = pd.Series("ok", index=mean1.index, dtype=object)
    missing = mean1.isna() | mean2.isna()
    negative = (mean1 < 0) | (mean2 < 0)
    both_zero = (mean1 == 0) & (mean2 == 0)
    zero_numerator = (mean1 == 0) & (mean2 > 0)
    zero_denominator = (mean1 > 0) & (mean2 == 0)
    status.loc[missing] = "missing_group_mean"
    status.loc[negative & ~missing] = "nonpositive_intensity"
    status.loc[both_zero] = "both_zero"
    status.loc[zero_numerator] = "zero_numerator"
    status.loc[zero_denominator] = "zero_denominator"
    log2fc = pd.Series(np.nan, index=mean1.index, dtype=float)
    positive = status.eq("ok")
    log2fc.loc[positive] = np.log2(mean1.loc[positive] / mean2.loc[positive])
    log2fc.loc[zero_numerator] = -np.inf
    log2fc.loc[zero_denominator] = np.inf
    return log2fc, status


def benjamini_hochberg(pvalues: np.ndarray) -> np.ndarray:
    """Step-up adjusted p-values: from the largest rank down, the running
    minimum of p * m / rank, capped at 1."""
    order = np.argsort(pvalues)
    ranked = pvalues[order] * len(pvalues) / np.arange(1, len(pvalues) + 1)
    adjusted = np.minimum(np.minimum.accumulate(ranked[::-1])[::-1], 1.0)
    result = np.empty_like(adjusted)
    result[order] = adjusted
    return result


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
    log2fc, fc_status = _log2fc_with_status(source[in1].mean(), source[in2].mean())

    pvals_raw = []
    statuses = []
    reasons = []
    for col in df.columns:
        v1 = df.loc[in1, col].dropna().values
        v2 = df.loc[in2, col].dropna().values
        if len(v1) < 2 or len(v2) < 2:
            pvals_raw.append(1.0)
            statuses.append("unavailable")
            reasons.append("fewer_than_two_observations_in_group")
            continue
        try:
            _, pvalue = ttest_ind(v1, v2)
            if not np.isfinite(pvalue):
                raise ValueError("nonfinite_test_result")
            pvals_raw.append(float(pvalue))
            statuses.append("ok")
            reasons.append(None)
        except ValueError as exc:
            pvals_raw.append(1.0)
            statuses.append("unavailable")
            reasons.append(f"test_failed: {exc}")

    pvals_raw = np.array(pvals_raw, dtype=float)
    pvals_adj = benjamini_hochberg(pvals_raw)
    significant = (
        (np.abs(log2fc) >= np.log2(fc_thresh))
        & (pvals_adj < p_thresh)
        & (np.asarray(statuses) == "ok")
        & fc_status.isin(["ok", "zero_numerator", "zero_denominator"])
    )
    result_df = pd.DataFrame(
        {
            "Feature": df.columns,
            "log2FC": log2fc.values,
            "fc_status": fc_status.values,
            "pvalue": pvals_raw,
            "pvalue_adj": pvals_adj,
            "significant": significant.values,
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
