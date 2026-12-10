"""
OPLS-DA analysis.

Requires pyopls so the orthogonal score is an actual OPLS component.
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sklearn.cross_decomposition import PLSRegression
from sklearn.model_selection import LeaveOneOut, StratifiedKFold, cross_val_predict
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import LabelEncoder

from xic_extractor.statistics.analysis.contract import (
    EXPLORATORY,
    MethodResult,
    PublicOutput,
    StudyInputs,
)
from xic_extractor.statistics.options import check_options

try:
    from pyopls import OPLS

    HAS_PYOPLS = True
except ImportError:
    HAS_PYOPLS = False


@dataclass
class OPLSDAResult:
    """OPLS-DA analysis result container."""

    scores_predictive: np.ndarray
    scores_orthogonal: np.ndarray
    labels: object
    r2x: float = 0.0
    r2x_kind: str = "orthogonal_removed_fraction"
    r2y: float = 0.0
    q2: float | None = None
    q2_reason: str | None = None
    feature_names: list = field(default_factory=list)
    loadings_predictive: np.ndarray | None = None
    loadings_kind: str = "predictive_pls_loadings_after_opls_filter"
    loading_importance: np.ndarray | None = None
    class_names: list = field(default_factory=list)
    sample_names: list = field(default_factory=list)
    backend: str = "pyopls"

    def get_score_df(self) -> pd.DataFrame:
        labels_arr = (
            self.labels.values
            if hasattr(self.labels, "values")
            else np.array(self.labels)
        )
        df = pd.DataFrame(
            {
                "T_predictive": self.scores_predictive[:, 0],
                "T_orthogonal": self.scores_orthogonal[:, 0],
                "Group": labels_arr,
            }
        )
        if self.sample_names:
            df["Sample"] = list(self.sample_names)
        else:
            df["Sample"] = [f"S{i}" for i in range(len(df))]
        return df

    def get_importance_df(self) -> pd.DataFrame:
        if self.loadings_predictive is None:
            return pd.DataFrame()
        importance = np.abs(self.loadings_predictive[:, 0])
        df = pd.DataFrame(
            {
                "Feature": self.feature_names,
                "Loading": self.loadings_predictive[:, 0],
                "Importance": importance,
            }
        )
        return df.sort_values("Importance", ascending=False).reset_index(drop=True)

    def public_output(self) -> PublicOutput:
        return PublicOutput.from_fields(
            self,
            metrics=(
                "r2x",
                "r2x_kind",
                "r2y",
                "q2",
                "q2_reason",
                "loadings_kind",
                "backend",
            ),
            details=(
                "scores_predictive",
                "scores_orthogonal",
                "labels",
                "feature_names",
                "loadings_predictive",
                "loading_importance",
                "class_names",
                "sample_names",
            ),
            tables={
                "scores": self.get_score_df(),
                "importance": self.get_importance_df(),
            },
        )


def _to_single_component(arr: object) -> np.ndarray:
    arr = np.asarray(arr)
    if arr.ndim == 1:
        return arr.reshape(-1, 1)
    if arr.ndim == 2:
        return arr[:, :1]
    raise ValueError("Expected 1D or 2D array for score matrix.")


def _build_cv(y: np.ndarray, cv_method: str):
    if cv_method == "loo":
        return LeaveOneOut()

    class_counts = np.bincount(y)
    min_count = int(class_counts.min()) if len(class_counts) > 0 else 0
    n_splits = min(5, min_count)
    if n_splits < 2:
        return LeaveOneOut()
    return StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=42)


def _safe_q2(
    model, x_data: np.ndarray, y_data: np.ndarray, cv
) -> tuple[float | None, str | None]:
    """
    Compute Q² via PRESS/TSS using cross_val_predict.

    Works correctly for both LOO and K-Fold. Standard formula used by
    SIMCA and MetaboAnalyst: Q² = 1 - PRESS / TSS.
    """
    try:
        y_pred = np.asarray(cross_val_predict(model, x_data, y_data, cv=cv)).reshape(-1)
        target = np.asarray(y_data).reshape(-1)
        if y_pred.shape != target.shape:
            return None, "prediction_shape_mismatch"
        press = np.sum((target - y_pred) ** 2)
        tss = np.sum((target - np.mean(target)) ** 2)
        if tss <= 0 or not np.isfinite(press):
            return None, "undefined_press_or_tss"
        return float(1.0 - press / tss), None
    except (ValueError, TypeError, FloatingPointError) as exc:
        return None, f"cross_validation_failed: {exc}"


def run_oplsda(data, labels, n_components=1, cv_method="loo") -> OPLSDAResult:
    """
    Run OPLS-DA analysis.

    Cross-validation refits both OPLS and PLS inside each training fold.
    """
    if not HAS_PYOPLS:
        raise ImportError(
            "OPLS-DA requires pyopls; no orthogonal-score fallback is available."
        )
    x_data = data.values.astype(float)
    encoder = LabelEncoder()
    y_data = encoder.fit_transform(labels)
    feature_names = list(data.columns)
    class_names = list(encoder.classes_)
    if len(class_names) != 2:
        raise ValueError("OPLS-DA requires exactly two groups.")

    r2x = 0.0

    opls = OPLS(n_components=max(1, int(n_components)), scale=False)
    z_data = opls.fit_transform(x_data, y_data)
    orth_scores = _to_single_component(opls.T_ortho_)
    centered_x = x_data - x_data.mean(axis=0)
    total_ss_x = np.sum(centered_x**2)
    if total_ss_x > 0:
        r2x = float(1.0 - np.sum(z_data**2) / total_ss_x)

    pls = PLSRegression(n_components=1, scale=False)
    pls.fit(z_data, y_data)
    pred_scores = _to_single_component(pls.x_scores_)

    cv = _build_cv(y_data, cv_method=cv_method)
    cv_model = Pipeline(
        [
            ("opls", OPLS(n_components=max(1, int(n_components)), scale=False)),
            ("pls", PLSRegression(n_components=1, scale=False)),
        ]
    )
    q2, q2_reason = _safe_q2(cv_model, x_data, y_data, cv)
    r2y = float(pls.score(z_data, y_data))

    loadings_pred = _to_single_component(pls.x_loadings_)
    loading_importance = np.abs(loadings_pred[:, 0])

    return OPLSDAResult(
        scores_predictive=pred_scores,
        scores_orthogonal=orth_scores,
        labels=labels,
        r2x=r2x,
        r2y=r2y,
        q2=q2,
        q2_reason=q2_reason,
        feature_names=feature_names,
        loadings_predictive=loadings_pred,
        loading_importance=loading_importance,
        class_names=class_names,
        sample_names=list(data.index),
        backend="pyopls",
    )


def analyze(inputs: StudyInputs, options: dict) -> MethodResult:
    check_options("oplsda", options, n_components=int, cv_method=str)
    selected = inputs.multivariate(inputs.grouped("oplsda"), note=EXPLORATORY)
    return selected.fit(run_oplsda, selected.groups, **options)
