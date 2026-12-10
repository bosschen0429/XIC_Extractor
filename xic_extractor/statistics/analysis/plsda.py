"""
PLS-DA + VIP 分析模組 — 複製 MetaboAnalyst 6.0 的 PLSR.Anal()

對應 R: pls::plsr(method='oscorespls')
VIP 公式: VIP_j = sqrt(p * sum_h [w_jh^2 * SS_h] / sum_h SS_h)

VIP > 1 為重要特徵閾值
"""

import numpy as np
import pandas as pd
from sklearn.cross_decomposition import PLSRegression
from sklearn.model_selection import KFold, LeaveOneOut, cross_val_predict
from sklearn.preprocessing import LabelEncoder

from xic_extractor.statistics.analysis.contract import (
    EXPLORATORY,
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options


class PLSDAResult:
    """PLS-DA 分析結果容器"""

    def __init__(
        self,
        scores,
        vips,
        feature_names,
        labels,
        pls_model,
        explained_variance,
        q2=None,
        sample_names=None,
        q2_reason=None,
    ):
        self.scores = scores
        self.vips = vips
        self.feature_names = feature_names
        self.labels = labels
        self.model = pls_model
        self.explained_variance = explained_variance
        self.q2 = q2
        self.q2_reason = q2_reason
        self.sample_names = (
            list(sample_names)
            if sample_names is not None
            else [f"S{i + 1}" for i in range(scores.shape[0])]
        )

    def get_vip_df(self) -> pd.DataFrame:
        df = pd.DataFrame(
            {
                "Feature": self.feature_names,
                "VIP": self.vips,
            }
        )
        return df.sort_values("VIP", ascending=False).reset_index(drop=True)

    def public_output(self) -> PublicOutput:
        return PublicOutput.from_fields(
            self,
            metrics=("q2", "q2_reason"),
            details=(
                "scores",
                "vips",
                "feature_names",
                "labels",
                "explained_variance",
                "sample_names",
            ),
            tables={"vip": self.get_vip_df()},
        )


def _compute_vip(pls_model) -> np.ndarray:
    """
    計算 VIP scores

    VIP_j = sqrt(p * sum_h [w_jh^2 * SS_h] / sum_h SS_h)
    """
    t = pls_model.x_scores_
    w = pls_model.x_weights_
    q = pls_model.y_loadings_
    p_feat, h = w.shape

    ss = np.sum(t**2, axis=0) * np.sum(q**2, axis=0)
    total_ss = ss.sum()

    if total_ss == 0:
        return np.ones(p_feat)

    vips = np.zeros(p_feat)
    for i in range(p_feat):
        weight = np.array([(w[i, j] / np.linalg.norm(w[:, j])) ** 2 for j in range(h)])
        vips[i] = np.sqrt(p_feat * np.sum(ss * weight) / total_ss)

    return vips


def run_plsda(
    data: pd.DataFrame,
    labels,
    n_components: int = 3,
    cv_method: str = "loo",
) -> PLSDAResult:
    """
    執行 PLS-DA 分析

    Parameters
    ----------
    data : DataFrame
        已標準化的數值資料
    labels : Series or array
        分組標籤
    n_components : int
        成分數量，預設 3
    cv_method : str
        交叉驗證方法: "loo" (Leave-One-Out) 或 "kfold5"

    Returns
    -------
    PLSDAResult
    """
    labels_series = labels if isinstance(labels, pd.Series) else pd.Series(labels)
    class_counts = labels_series.astype(str).value_counts(sort=False)
    if len(class_counts) < 2:
        count_text = ", ".join(
            f"{group}={count}" for group, count in class_counts.items()
        )
        raise ValueError(
            "PLS-DA requires at least 2 groups. "
            f"Got {len(class_counts)} group(s): {count_text}."
        )
    low_count_groups = class_counts[class_counts < 2]
    if not low_count_groups.empty:
        count_text = ", ".join(
            f"{group}={count}" for group, count in class_counts.items()
        )
        raise ValueError(
            f"PLS-DA requires at least 2 samples per group. Got counts: {count_text}."
        )

    le = LabelEncoder()
    encoded = le.fit_transform(labels)
    if len(le.classes_) == 2:
        y = encoded
    else:
        first_seen_codes, _ = pd.factorize(np.asarray(labels), sort=False)
        y = np.eye(len(le.classes_))[first_seen_codes]
    X = data.values

    n_components = min(n_components, min(X.shape) - 1, len(le.classes_))
    if n_components < 1:
        raise ValueError(
            f"PLS-DA requires at least 2 features and 2 samples per group. "
            f"Got {X.shape[1]} feature(s), {X.shape[0]} sample(s)."
        )

    pls = PLSRegression(n_components=n_components, scale=False)
    pls.fit(X, y)

    vips = _compute_vip(pls)

    scores = pls.x_scores_

    total_var = np.var(X, axis=0).sum()
    explained = []
    for i in range(n_components):
        t_i = scores[:, i : i + 1]
        p_i = pls.x_loadings_[:, i : i + 1]
        x_hat = t_i @ p_i.T
        explained.append(np.var(x_hat, axis=0).sum() / total_var)

    q2 = None
    q2_reason = None
    try:
        if cv_method == "loo":
            cv = LeaveOneOut()
        else:
            cv = KFold(n_splits=5, shuffle=True, random_state=42)
        y_pred = cross_val_predict(
            PLSRegression(n_components=n_components, scale=False),
            X,
            y,
            cv=cv,
        )
        predictions = np.asarray(y_pred).reshape(np.asarray(y).shape)
        ss_res = np.sum((y - predictions) ** 2)
        ss_tot = np.sum((y - np.mean(y, axis=0)) ** 2)
        if ss_tot > 0 and np.isfinite(ss_res):
            q2 = float(1 - ss_res / ss_tot)
        else:
            q2_reason = "undefined_press_or_tss"
    except (ValueError, TypeError, FloatingPointError) as exc:
        q2_reason = f"cross_validation_failed: {exc}"

    return PLSDAResult(
        scores=scores,
        vips=vips,
        feature_names=list(data.columns),
        labels=labels,
        pls_model=pls,
        explained_variance=np.array(explained),
        q2=q2,
        q2_reason=q2_reason,
        sample_names=list(data.index),
    )


def analyze(inputs: StudyInputs, options: dict) -> MethodResult:
    check_options("plsda", options, n_components=int, cv_method=str)
    selected = inputs.multivariate(inputs.grouped("plsda"), note=EXPLORATORY)
    return selected.fit(run_plsda, selected.groups, **options)
