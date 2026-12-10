"""Fill missing cells of the selected matrix; observed values and zeros stay."""

import numpy as np
import pandas as pd

IMPUTATION_OPTIONS = {
    "none": frozenset(),
    "min": frozenset({"divisor"}),
    "mean": frozenset(),
    "median": frozenset(),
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
    raise ValueError(f"unknown imputation method: {method}")
