"""
Two-group univariate analysis for volcano plot:
- Student's / Welch's t-test  (unpaired)
- Paired t-test               (paired)
- Wilcoxon rank-sum test       (unpaired, non-parametric)
- Wilcoxon signed-rank test    (paired, non-parametric)
- Fold change
- Optional Benjamini-Hochberg FDR correction
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu, ttest_ind, ttest_rel, wilcoxon

from xic_extractor.statistics.analysis.contract import (
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options, check_switches
from xic_extractor.statistics.pairing import align_sample_values, pair_samples


class VolcanoResult:
    def __init__(
        self,
        result_df: pd.DataFrame,
        group1: str,
        group2: str,
        fc_thresh: float,
        log2_fc_thresh: float,
        p_thresh: float,
        use_fdr: bool,
        paired: bool = False,
        n_pairs: int | None = None,
        test_key: str = "student",
        test_label: str = "Student's t",
        paired_samples: pd.DataFrame | None = None,
    ):
        self.result_df = result_df
        self.group1 = group1
        self.group2 = group2
        self.fc_thresh = fc_thresh
        self.log2_fc_thresh = log2_fc_thresh
        self.p_thresh = p_thresh
        self.use_fdr = use_fdr
        self.paired_samples = paired_samples
        self.paired = paired
        self.n_pairs = n_pairs
        self.test_key = test_key
        self.test_label = test_label

    def public_output(self) -> PublicOutput:
        output = PublicOutput.from_fields(
            self,
            metrics=(
                "group1",
                "group2",
                "fc_thresh",
                "log2_fc_thresh",
                "p_thresh",
                "use_fdr",
                "paired",
                "n_pairs",
                "test_key",
                "test_label",
            ),
            tables={"features": self.result_df},
        )
        if self.paired_samples is not None:
            output.tables["paired_samples"] = self.paired_samples
        return output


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


def _resolve_test_metadata(
    *,
    paired: bool,
    nonpar: bool,
    equal_var: bool,
) -> tuple[str, str]:
    """Return a stable test identifier and user-facing label."""
    if paired and nonpar:
        return "signed_rank", "Wilcoxon signed-rank"
    if paired:
        return "paired_t", "Paired t-test"
    if nonpar:
        return "mannwhitney", "Mann-Whitney U"
    if equal_var:
        return "student", "Student's t"
    return "welch", "Welch's t"


def volcano_analysis(
    df: pd.DataFrame,
    labels,
    group1: str,
    group2: str,
    fc_thresh: float = 2.0,
    log2_fc_thresh: float | None = None,
    p_thresh: float = 0.05,
    equal_var: bool = True,
    nonpar: bool = False,
    use_fdr: bool = True,
    paired: bool = False,
    pair_ids: pd.Series | None = None,
    fc_df: pd.DataFrame | None = None,
) -> VolcanoResult:
    """
    Two-group univariate analysis for volcano plot.

    Parameters
    ----------
    paired : bool
        If True, use paired tests (ttest_rel / wilcoxon signed-rank).
        Requires *pair_ids* to align samples between groups.
    pair_ids : Series, optional
        Subject IDs aligned to ``df.index``.  Required when ``paired=True``.
        Samples are matched by subject ID across the two groups.
    """
    check_switches(
        "volcano", paired=paired, nonpar=nonpar, equal_var=equal_var, use_fdr=use_fdr
    )
    if hasattr(labels, "values"):
        labels_arr = labels.values
    else:
        labels_arr = np.array(labels)

    n_pairs = None
    paired_samples = None
    test_key, test_label = _resolve_test_metadata(
        paired=paired,
        nonpar=nonpar,
        equal_var=equal_var,
    )

    if paired:
        if pair_ids is None:
            raise ValueError("pair_ids is required for paired analysis.")

        index1, index2, matched = pair_samples(
            pd.Series(labels_arr, index=df.index), group1, group2, pair_ids
        )
        g1, g2 = df.loc[index1], df.loc[index2]
        n_pairs = len(matched)
        paired_samples = pd.DataFrame(
            {
                "subject_id": matched,
                "group1_sample_id": g1.index,
                "group2_sample_id": g2.index,
            }
        )
    else:
        g1 = df[labels_arr == group1]
        g2 = df[labels_arr == group2]

    if fc_df is None:
        fc_df = df

    if not fc_df.columns.equals(df.columns):
        fc_df = fc_df.reindex(columns=df.columns)

    if not fc_df.index.equals(df.index):
        fc_df = fc_df.reindex(df.index)

    if paired:
        fc_g1 = fc_df.loc[g1.index]
        fc_g2 = fc_df.loc[g2.index]
    else:
        fc_g1 = fc_df[labels_arr == group1]
        fc_g2 = fc_df[labels_arr == group2]

    mean1 = fc_g1.mean()
    mean2 = fc_g2.mean()
    log2fc, fc_status = _log2fc_with_status(mean1, mean2)

    if log2_fc_thresh is None:
        log2_fc_thresh = float(np.log2(fc_thresh))
    else:
        log2_fc_thresh = float(log2_fc_thresh)
        fc_thresh = float(2**log2_fc_thresh)

    pvals_raw = []
    statuses = []
    reasons = []
    complete_pair_counts = []
    for col in df.columns:
        if paired:
            v1 = g1[col].values
            v2 = g2[col].values
            valid = ~(np.isnan(v1) | np.isnan(v2))
            v1, v2 = v1[valid], v2[valid]
            complete_pair_counts.append(len(v1))
            if len(v1) < 2:
                pvals_raw.append(1.0)
                statuses.append("unavailable")
                reasons.append("fewer_than_two_complete_pairs")
                continue
            try:
                if nonpar:
                    _, pvalue = wilcoxon(v1, v2, alternative="two-sided")
                else:
                    _, pvalue = ttest_rel(v1, v2)
                if not np.isfinite(pvalue):
                    raise ValueError("nonfinite_test_result")
                pvals_raw.append(float(pvalue))
                statuses.append("ok")
                reasons.append(None)
            except ValueError as exc:
                pvals_raw.append(1.0)
                statuses.append("unavailable")
                reasons.append(f"test_failed: {exc}")
        else:
            v1 = g1[col].dropna().values
            v2 = g2[col].dropna().values
            if len(v1) < 2 or len(v2) < 2:
                pvals_raw.append(1.0)
                statuses.append("unavailable")
                reasons.append("fewer_than_two_observations_in_group")
                continue
            try:
                if nonpar:
                    _, pvalue = mannwhitneyu(v1, v2, alternative="two-sided")
                else:
                    _, pvalue = ttest_ind(v1, v2, equal_var=equal_var)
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
    pvals_raw = np.where(np.isnan(pvals_raw), 1.0, pvals_raw)

    if use_fdr:
        pvals_adj = benjamini_hochberg(pvals_raw)
    else:
        pvals_adj = pvals_raw.copy()

    significance_p = pvals_adj if use_fdr else pvals_raw
    neg_log10p = -np.log10(np.clip(significance_p, 1e-300, 1.0))
    sig_mask = (
        (np.abs(log2fc) >= log2_fc_thresh)
        & (significance_p < p_thresh)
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
            "significance_pvalue": significance_p,
            "neg_log10p": neg_log10p,
            "significant": sig_mask.values if hasattr(sig_mask, "values") else sig_mask,
            "test_status": statuses,
            "test_reason": reasons,
        }
    )

    if paired:
        result_df["n_complete_pairs"] = complete_pair_counts
    return VolcanoResult(
        result_df=result_df,
        group1=group1,
        group2=group2,
        fc_thresh=fc_thresh,
        log2_fc_thresh=log2_fc_thresh,
        p_thresh=p_thresh,
        use_fdr=use_fdr,
        paired=paired,
        n_pairs=n_pairs,
        paired_samples=paired_samples,
        test_key=test_key,
        test_label=test_label,
    )


def analyze(inputs: StudyInputs, options: dict) -> tuple[MethodResult, ...]:
    """One volcano result per listed comparison, each its own FDR family."""
    check_options(
        "volcano",
        options,
        comparisons=list,
        fc_thresh=float,
        log2_fc_thresh=(float, type(None)),
        p_thresh=float,
        equal_var=bool,
        nonpar=bool,
        use_fdr=bool,
        pair_ids=dict,
    )
    shared = dict(options)
    comparisons = shared.pop("comparisons", [])
    pair_ids = shared.pop("pair_ids", None)
    if not comparisons:
        raise ValueError("volcano requires at least one comparison")
    seen = set()
    for comparison in comparisons:
        if not isinstance(comparison, dict):
            raise ValueError("volcano.comparisons must list group1/group2 objects")
        check_options(
            "volcano comparison", comparison, group1=str, group2=str, paired=bool
        )
        pair = (comparison.get("group1"), comparison.get("group2"))
        if pair in seen:
            raise ValueError(f"volcano lists {pair[0]} / {pair[1]} twice")
        seen.add(pair)
        if comparison.get("paired") and pair_ids is None:
            raise ValueError("a paired volcano comparison requires pair_ids")
    return tuple(
        _compare(inputs, comparison, shared, pair_ids) for comparison in comparisons
    )


def _compare(
    inputs: StudyInputs, comparison: dict, shared: dict, pair_ids: dict | None
) -> MethodResult:
    groups = inputs.grouped(
        "volcano", (comparison.get("group1"), comparison.get("group2"))
    )
    selected = inputs.univariate(groups)
    arguments = shared | comparison
    if arguments.get("paired"):
        arguments["pair_ids"] = align_sample_values(pair_ids, groups.index, "pair_ids")
    fc = inputs.fold_change_for(selected)
    outcome = selected.fit(volcano_analysis, groups, fc_df=fc, **arguments)
    result = outcome.result
    if result is not None:
        outcome.test_statuses(result.result_df)
        if result.paired_samples is not None:
            pairs = result.paired_samples
            used = set(pairs["group1_sample_id"]) | set(pairs["group2_sample_id"])
            outcome.sample_ids = [
                sample for sample in outcome.sample_ids if sample in used
            ]
    return outcome
