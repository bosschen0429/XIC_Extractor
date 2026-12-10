"""PCA of the scaled matrix: a singular value decomposition of the centred
data, as R's ``prcomp()`` and MetaboAnalyst's ``PCA.Anal()``."""

import numpy as np
import pandas as pd
from scipy.stats import chi2

from xic_extractor.statistics.analysis.contract import (
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options

ELLIPSE_LEVEL = 0.95
ELLIPSE_MIN_SAMPLES = 3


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
        self.ellipse_level = ELLIPSE_LEVEL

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

    def get_ellipse_df(self) -> pd.DataFrame:
        """Each group's normal-theory region on PC1/PC2 expected to hold
        ``ellipse_level`` of its samples: centre, semi-axes and the major
        axis angle from PC1 in degrees. Groups under three samples have none."""
        columns = ["group", "n", "center_PC1", "center_PC2"]
        columns += ["semi_major", "semi_minor", "angle_deg"]
        if self.n_components < 2:
            return pd.DataFrame(columns=columns)
        scale = chi2.ppf(self.ellipse_level, 2)
        scores = self.get_score_df()
        rows = []
        for group, members in scores.groupby("Group", sort=False):
            points = members[["PC1", "PC2"]].to_numpy()
            if len(points) < ELLIPSE_MIN_SAMPLES:
                continue
            variances, axes = np.linalg.eigh(np.cov(points.T, ddof=1))
            major = axes[:, 1]
            angle = np.degrees(np.arctan2(major[1], major[0]))
            rows.append(
                {
                    "group": group,
                    "n": len(points),
                    "center_PC1": points[:, 0].mean(),
                    "center_PC2": points[:, 1].mean(),
                    "semi_major": np.sqrt(max(variances[1], 0.0) * scale),
                    "semi_minor": np.sqrt(max(variances[0], 0.0) * scale),
                    "angle_deg": (angle + 90.0) % 180.0 - 90.0,
                }
            )
        return pd.DataFrame(rows, columns=columns)

    def public_output(self) -> PublicOutput:
        return PublicOutput.from_fields(
            self,
            metrics=("n_components", "explained_variance_ratio", "ellipse_level"),
            details=("feature_names", "sample_names", "labels"),
            tables={
                "scores": self.get_score_df(),
                "loadings": self.get_loading_df(),
                "ellipses": self.get_ellipse_df(),
            },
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
    centred = data.to_numpy(dtype=float) - data.to_numpy(dtype=float).mean(axis=0)
    left, singular, right = np.linalg.svd(centred, full_matrices=False)
    strongest = np.abs(right).argmax(axis=1)
    signs = np.sign(right[np.arange(len(right)), strongest])
    left, right = left * signs, right * signs[:, None]
    variance = singular**2

    return PCAResult(
        scores=(left * singular)[:, :n_components],
        loadings=right[:n_components].T,
        explained_variance_ratio=variance[:n_components] / variance.sum(),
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
