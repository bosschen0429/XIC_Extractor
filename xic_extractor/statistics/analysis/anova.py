"""
ANOVA 多組比較模組 — 複製 MetaboAnalyst 6.0 的多組單變量分析

支援:
  - One-way ANOVA (parametric)
  - Kruskal-Wallis (non-parametric)
  - FDR 校正 (Benjamini-Hochberg)
  - 事後檢定: Tukey HSD / Fisher LSD
"""

import numpy as np
import pandas as pd
from scipy.stats import f_oneway, kruskal
from statsmodels.stats.multicomp import pairwise_tukeyhsd
from statsmodels.stats.multitest import multipletests

from xic_extractor.statistics.analysis.contract import (
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options, check_switches


class ANOVAResult:
    """ANOVA 分析結果容器"""

    def __init__(
        self,
        result_df,
        groups,
        p_thresh,
        posthoc_df=None,
        method_key: str = "anova",
        posthoc_status: str = "not_requested",
    ):
        self.result_df = result_df
        self.groups = groups
        self.p_thresh = p_thresh
        self.posthoc_df = posthoc_df
        self.method_key = method_key
        self.posthoc_status = posthoc_status

    def public_output(self) -> PublicOutput:
        output = PublicOutput.from_fields(
            self,
            metrics=("p_thresh", "method_key", "posthoc_status"),
            details=("groups",),
            tables={"result_df": self.result_df},
        )
        if self.posthoc_df is None:
            output.details["posthoc_df"] = None
        else:
            output.tables["posthoc_df"] = self.posthoc_df
        return output


def run_anova(
    df: pd.DataFrame,
    labels,
    p_thresh: float = 0.05,
    nonpar: bool = False,
    use_fdr: bool = True,
    posthoc: bool = True,
) -> ANOVAResult:
    """
    執行 ANOVA / Kruskal-Wallis 多組比較

    Parameters
    ----------
    df : DataFrame
        數值資料
    labels : Series or array
        分組標籤（>= 3 組）
    p_thresh : float
        顯著性閾值
    nonpar : bool
        是否使用 Kruskal-Wallis（非參數）
    use_fdr : bool
        是否 FDR 校正
    posthoc : bool
        是否做事後檢定 (Tukey HSD)

    Returns
    -------
    ANOVAResult
    """
    check_switches("anova", nonpar=nonpar, use_fdr=use_fdr, posthoc=posthoc)
    if hasattr(labels, "values"):
        labels_arr = labels.values
    else:
        labels_arr = np.array(labels)

    groups = sorted(set(labels_arr))

    group_data = {g: df[labels_arr == g] for g in groups}

    fvals = []
    pvals = []
    statuses = []
    reasons = []

    for col in df.columns:
        col_groups = [group_data[g][col].dropna().values for g in groups]
        if any(len(values) < 2 for values in col_groups):
            fvals.append(np.nan)
            pvals.append(1.0)
            statuses.append("unavailable")
            reasons.append("fewer_than_two_observations_in_group")
            continue

        try:
            if nonpar:
                stat, p = kruskal(*col_groups)
            else:
                stat, p = f_oneway(*col_groups)
            fvals.append(stat)
            pvals.append(p)
            if np.isfinite(stat) and np.isfinite(p):
                statuses.append("ok")
                reasons.append(None)
            else:
                statuses.append("unavailable")
                reasons.append("nonfinite_test_result")
        except ValueError as exc:
            fvals.append(np.nan)
            pvals.append(1.0)
            statuses.append("unavailable")
            reasons.append(f"test_failed: {exc}")

    pvals = np.array(pvals)
    fvals = np.array(fvals)

    pvals = np.where(np.isnan(pvals), 1.0, pvals)

    if use_fdr:
        _, pvals_adj, _, _ = multipletests(pvals, method="fdr_bh")
    else:
        pvals_adj = pvals.copy()

    neg_log10p = -np.log10(np.clip(pvals_adj, 1e-300, 1.0))
    sig_mask = (pvals_adj < p_thresh) & (np.asarray(statuses) == "ok")

    result_df = pd.DataFrame(
        {
            "Feature": df.columns,
            "statistic": fvals,
            "pvalue": pvals,
            "pvalue_adj": pvals_adj,
            "neg_log10p": neg_log10p,
            "significant": sig_mask,
            "test_status": statuses,
            "test_reason": reasons,
        }
    )

    posthoc_df = None
    posthoc_status = "not_supported" if nonpar and posthoc else "not_requested"
    if posthoc and not nonpar and sig_mask.any():
        posthoc_status = "complete"
        posthoc_records = []
        sig_features = result_df[result_df["significant"]]["Feature"].values
        for feat in sig_features:
            vals = df[feat].values
            valid_mask = ~np.isnan(vals)
            vals = vals[valid_mask]
            feat_labels = labels_arr[valid_mask]
            if len(vals) < 3 or len(set(feat_labels)) < 2:
                continue
            try:
                tukey = pairwise_tukeyhsd(vals, feat_labels, alpha=p_thresh)
                for row in tukey.summary().data[1:]:
                    posthoc_records.append(
                        {
                            "Feature": feat,
                            "Group1": str(row[0]),
                            "Group2": str(row[1]),
                            "MeanDiff": float(row[2]),
                            "p_adj": float(row[3]),
                            "Lower": float(row[4]),
                            "Upper": float(row[5]),
                            "Reject": bool(row[6]),
                        }
                    )
            except ValueError:
                posthoc_status = "partial_failure"
                continue
        if posthoc_records:
            posthoc_df = pd.DataFrame(posthoc_records)
    elif posthoc and not nonpar:
        posthoc_status = "no_significant_features"

    return ANOVAResult(
        result_df,
        groups,
        p_thresh,
        posthoc_df,
        method_key="kruskal" if nonpar else "anova",
        posthoc_status=posthoc_status,
    )


def analyze(inputs: StudyInputs, options: dict) -> MethodResult:
    check_options(
        "anova", options, p_thresh=float, nonpar=bool, use_fdr=bool, posthoc=bool
    )
    groups = inputs.grouped("anova")
    outcome = inputs.univariate(groups).fit(run_anova, groups, **options)
    if outcome.result is not None:
        outcome.test_statuses(outcome.result.result_df)
    return outcome
