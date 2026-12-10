"""
Row-wise normalization utilities used by the preprocessing pipeline.
"""

import numpy as np
import pandas as pd


class RowNormalizer:
    """MetaboAnalyst-style row normalization methods."""

    @staticmethod
    def sum_norm(df: pd.DataFrame) -> pd.DataFrame:
        row_sums = df.sum(axis=1).replace(0, np.nan)
        return df.div(row_sums, axis=0) * 1000

    @staticmethod
    def median_norm(df: pd.DataFrame) -> pd.DataFrame:
        row_medians = df.median(axis=1).replace(0, np.nan)
        return df.div(row_medians, axis=0)


def apply_row_norm(
    df: pd.DataFrame,
    method: str = "None",
) -> pd.DataFrame:
    """Apply the selected row-wise normalization method."""
    norm = RowNormalizer()

    if method in ("None", None):
        return df.copy()
    if method == "SumNorm":
        return norm.sum_norm(df)
    if method == "MedianNorm":
        return norm.median_norm(df)
    raise ValueError(f"Unsupported row normalization method: {method}")
