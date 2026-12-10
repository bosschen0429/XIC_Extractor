"""
相關性分析模組 — Pearson / Spearman 相關矩陣

用途：
  - 特徵間相關性分析
  - 高度相關特徵偵測（冗餘移除）
"""

from dataclasses import dataclass
from typing import Literal, get_args

import pandas as pd

from xic_extractor.statistics.analysis.contract import (
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options

CorrelationMethod = Literal["pearson", "spearman", "kendall"]


@dataclass
class CorrelationResult:
    """相關性分析結果"""

    corr_matrix: pd.DataFrame
    method: str
    high_corr_pairs: pd.DataFrame

    def public_output(self) -> PublicOutput:
        return PublicOutput.from_fields(
            self,
            metrics=("method",),
            tables={
                "correlation": self.corr_matrix,
                "correlated_pairs": self.high_corr_pairs,
            },
        )


def run_correlation(
    df: pd.DataFrame,
    method: CorrelationMethod = "pearson",
    threshold: float = 0.9,
    top_features: int | None = 50,
) -> CorrelationResult:
    """
    計算特徵間相關矩陣

    Parameters
    ----------
    df : DataFrame
        數值資料框（樣本 × 特徵）
    method : str
        'pearson' 或 'spearman'
    threshold : float
        高相關性門檻，用於找出冗餘特徵對
    top_features : int or None
        僅使用變異最大的 N 個特徵（避免矩陣過大）

    Returns
    -------
    CorrelationResult
    """
    if top_features and df.shape[1] > top_features:
        top_cols = df.var().nlargest(top_features).index
        df_sub = df[top_cols]
    else:
        df_sub = df

    corr_matrix = df_sub.corr(method=method)

    pairs = []
    cols = corr_matrix.columns
    for i in range(len(cols)):
        for j in range(i + 1, len(cols)):
            r = corr_matrix.iloc[i, j]
            if abs(r) >= threshold:
                pairs.append(
                    {
                        "feature_id_1": cols[i],
                        "feature_id_2": cols[j],
                        "Correlation": r,
                        "Abs_Correlation": abs(r),
                    }
                )

    high_corr_df = pd.DataFrame(
        pairs,
        columns=["feature_id_1", "feature_id_2", "Correlation", "Abs_Correlation"],
    )
    if len(high_corr_df) > 0:
        high_corr_df = high_corr_df.sort_values("Abs_Correlation", ascending=False)
        high_corr_df = high_corr_df.reset_index(drop=True)

    return CorrelationResult(
        corr_matrix=corr_matrix,
        method=method,
        high_corr_pairs=high_corr_df,
    )


def analyze(inputs: StudyInputs, options: dict) -> MethodResult:
    check_options(
        "correlation",
        options,
        method=str,
        threshold=float,
        top_features=(int, type(None)),
    )
    if options.get("method", "pearson") not in get_args(CorrelationMethod):
        raise ValueError(
            f"correlation.method must be one of {get_args(CorrelationMethod)}"
        )
    selected = inputs.multivariate()
    outcome = selected.fit(run_correlation, **options)
    if outcome.result is not None:
        outcome.used_features(outcome.result.corr_matrix.columns.tolist())
    return outcome
