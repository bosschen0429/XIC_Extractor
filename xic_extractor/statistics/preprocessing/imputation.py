"""Fill missing cells of the selected matrix; observed values and zeros stay."""

import numpy as np
import pandas as pd
from sklearn.impute import IterativeImputer, KNNImputer
from sklearn.linear_model import BayesianRidge

IMPUTATION_OPTIONS = {
    "none": frozenset(),
    "min": frozenset({"divisor"}),
    "mean": frozenset(),
    "median": frozenset(),
    "knn": frozenset({"k"}),
    "iterative": frozenset(),
}
"""Each imputation method and the options it accepts."""


def _impute_min(df: pd.DataFrame, divisor: float = 5.0) -> pd.DataFrame:
    """Each feature's smallest positive value divided by ``divisor``."""
    divisor = float(divisor)
    if not np.isfinite(divisor) or divisor <= 0:
        raise ValueError("min imputation divisor must be finite and positive")
    df_out = df.copy()
    for col in df_out.columns:
        pos_vals = df_out[col][df_out[col] > 0]
        lod = pos_vals.min() / divisor if len(pos_vals) > 0 else 1e-10
        df_out[col] = df_out[col].fillna(lod)
    return df_out


def _impute_knn(df: pd.DataFrame, k: int = 10) -> pd.DataFrame:
    """KNN over samples; features with no observation stay missing."""
    all_nan_cols = df.columns[df.isna().all()].tolist()
    work_df = df.drop(columns=all_nan_cols)
    if work_df.empty:
        return df.copy()
    imputed = KNNImputer(n_neighbors=k).fit_transform(work_df)
    result = pd.DataFrame(imputed, columns=work_df.columns, index=df.index)
    for col in all_nan_cols:
        result[col] = np.nan
    return result.reindex(columns=df.columns)


def _impute_iterative(df: pd.DataFrame) -> pd.DataFrame:
    """BayesianRidge iterative imputation."""
    imputer = IterativeImputer(estimator=BayesianRidge(), max_iter=100, random_state=0)
    imputed = imputer.fit_transform(df.values)
    return pd.DataFrame(imputed, columns=df.columns, index=df.index)


def impute_missing(df: pd.DataFrame, method: str, **options) -> pd.DataFrame:
    """Apply one method from ``IMPUTATION_OPTIONS``."""
    if method == "none":
        return df.copy()
    if method == "min":
        return _impute_min(df, **options)
    if method == "mean":
        return df.fillna(df.mean())
    if method == "median":
        return df.fillna(df.median())
    if method == "knn":
        return _impute_knn(df, **options)
    if method == "iterative":
        return _impute_iterative(df)
    raise ValueError(f"unknown imputation method: {method}")
