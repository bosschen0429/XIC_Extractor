"""
PCA 分析模組 — 複製 MetaboAnalyst 6.0 的 PCA.Anal()

使用 sklearn PCA (SVD-based)，等同 R 的 prcomp()
"""

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA

from xic_extractor.statistics.analysis.contract import (
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options


class PCAResult:
    """PCA 分析結果容器"""

    def __init__(
        self,
        scores,
        loadings,
        explained_variance_ratio,
        feature_names,
        sample_names,
        labels,
    ):
        self.scores = scores
        self.loadings = loadings
        self.explained_variance_ratio = explained_variance_ratio
        self.feature_names = feature_names
        self.sample_names = sample_names
        self.labels = labels
        self.n_components = scores.shape[1]

    def get_score_df(self) -> pd.DataFrame:
        cols = [f"PC{i + 1}" for i in range(self.n_components)]
        df = pd.DataFrame(
            self.scores, index=pd.Index(self.sample_names, name="sample"), columns=cols
        )
        df["Group"] = (
            self.labels.values if hasattr(self.labels, "values") else self.labels
        )
        return df

    def get_loading_df(self) -> pd.DataFrame:
        cols = [f"PC{i + 1}" for i in range(self.n_components)]
        return pd.DataFrame(
            self.loadings,
            index=pd.Index(self.feature_names, name="feature_id"),
            columns=cols,
        )

    def public_output(self) -> PublicOutput:
        return PublicOutput.from_fields(
            self,
            metrics=("n_components", "explained_variance_ratio"),
            details=("feature_names", "sample_names", "labels"),
            tables={"scores": self.get_score_df(), "loadings": self.get_loading_df()},
        )


def run_pca(data: pd.DataFrame, labels, n_components: int = 5) -> PCAResult:
    """
    執行 PCA 分析

    Parameters
    ----------
    data : DataFrame
        已標準化的數值資料（樣本 x 特徵）
    labels : Series or array
        分組標籤
    n_components : int
        主成分數量，預設 5

    Returns
    -------
    PCAResult
    """
    n_components = min(n_components, min(data.shape))

    pca = PCA(n_components=n_components)
    scores = pca.fit_transform(data.values)
    loadings = pca.components_.T

    return PCAResult(
        scores=scores,
        loadings=loadings,
        explained_variance_ratio=pca.explained_variance_ratio_,
        feature_names=list(data.columns),
        sample_names=list(data.index),
        labels=labels,
    )


def analyze(inputs: StudyInputs, options: dict) -> MethodResult:
    check_options("pca", options, n_components=int)
    requested = options.get("n_components", 2)
    if requested < 1:
        raise ValueError("PCA n_components must be a positive integer")
    selected = inputs.multivariate()
    if selected.outcome.reason:
        return selected.outcome
    matrix = selected.data.to_numpy()
    rank = np.linalg.matrix_rank(matrix - matrix.mean(axis=0))
    count = min(requested, rank, len(matrix) - 1, matrix.shape[1])
    if not count:
        selected.outcome.reason = "zero_numerical_rank"
        return selected.outcome
    return selected.fit(run_pca, selected.groups, n_components=count)
