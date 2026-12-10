"""Sample values supplied per matrix column, and explicit subject pairing."""

from __future__ import annotations

from typing import Any

import pandas as pd


def align_sample_values(values: Any, index: pd.Index, name: str) -> pd.Series:
    """Align a value mapping by matrix column, never by position or display name."""
    if not isinstance(values, dict):
        raise TypeError(f"{name} must map exact matrix_column IDs to values")
    missing = set(index) - set(values)
    if missing:
        raise ValueError(f"{name} missing sample IDs: {sorted(missing)}")
    result = pd.Series(values).reindex(index)
    if result.isna().any():
        raise ValueError(f"{name} contains missing values")
    return result


def pair_samples(
    labels: pd.Series, group1: str, group2: str, subject_ids: pd.Series
) -> tuple[list[Any], list[Any], pd.Index]:
    """One sample per subject in each group; one-group subjects drop out."""
    members: list[dict[str, Any]] = []
    for group in (group1, group2):
        by_subject: dict[str, Any] = {}
        for sample, subject in subject_ids[labels.astype(str) == group].items():
            key = str(subject).strip()
            if not key:
                continue
            if key in by_subject:
                raise ValueError(
                    f"subject {key!r} has more than one {group} sample: "
                    f"{by_subject[key]}, {sample}"
                )
            by_subject[key] = sample
        members.append(by_subject)
    common = pd.Index(sorted(set(members[0]) & set(members[1])), name="subject_id")
    if common.empty:
        raise ValueError(f"no subject has both a {group1} and a {group2} sample")
    return (
        [members[0][subject] for subject in common],
        [members[1][subject] for subject in common],
        common,
    )
