"""Preprocess a curated Matrix and run the chosen statistical methods.

The curation already selected features; a method may leave some out for its
own reasons, but never replaces that selection.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from xic_extractor.statistics.analysis import SUPPORTED_METHODS, pca, univariate
from xic_extractor.statistics.analysis.contract import (
    FOLD_CHANGE_STAGE,
    UNIVARIATE_TEST_STAGE,
    MethodResult,
    StudyInputs,
)
from xic_extractor.statistics.inputs import QC_ROLE, STUDY_ROLE, CuratedMatrix
from xic_extractor.statistics.pairing import align_sample_values
from xic_extractor.statistics.pqn import run_pqn
from xic_extractor.statistics.preprocessing.imputation import (
    IMPUTATION_OPTIONS,
    impute_missing,
)
from xic_extractor.statistics.preprocessing.normalization import apply_row_norm
from xic_extractor.statistics.preprocessing.scaling import apply_scaling
from xic_extractor.statistics.preprocessing.transformation import apply_transform


@dataclass(frozen=True)
class StatisticsConfig:
    """Explicit choices; no imputation, normalization or scaling by default."""

    imputation: dict[str, Any] = field(default_factory=lambda: {"method": "none"})
    normalization: dict[str, Any] = field(default_factory=lambda: {"method": "None"})
    transformation: str = "None"
    scaling: str = "None"
    analyses: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {"pca": {"n_components": 2}}
    )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> StatisticsConfig:
        unknown = set(value) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown statistics settings: {sorted(unknown)}")
        config = cls(**value)
        for name, options in config.analyses.items():
            if name not in SUPPORTED_METHODS or not isinstance(options, dict):
                raise ValueError(f"unsupported analysis or invalid options: {name}")
        return config


@dataclass(frozen=True)
class StatisticsResult:
    matrix: CuratedMatrix
    config: StatisticsConfig
    stages: dict[str, pd.DataFrame]
    methods: dict[str, MethodResult]
    comparisons: tuple[MethodResult, ...]
    preprocessing: dict[str, Any]


def _same_features(before: pd.DataFrame, after: pd.DataFrame, method: str) -> None:
    if not after.index.equals(before.index) or not after.columns.equals(before.columns):
        raise ValueError(f"{method} changed sample/feature identity or order")
    invalid = np.isfinite(before.to_numpy()) & ~np.isfinite(after.to_numpy())
    if invalid.any():
        row, col = np.argwhere(invalid)[0]
        raise ValueError(
            f"{method} produced an undefined value for "
            f"{before.index[row]} / {before.columns[col]}"
        )


def _normalize(
    data: pd.DataFrame, roles: pd.Series, options: dict[str, Any]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Row-normalize; under CompNorm the reference feature (such as dG, for DNA
    amount) stays as a constant column."""
    options = dict(options)
    method = options.pop("method", "None")
    arguments: dict[str, Any] = {}
    record: dict[str, Any] = {"method": method}
    if method == "QCMedianPQN":
        if options:
            raise ValueError(f"unknown QCMedianPQN options: {sorted(options)}")
        pqn = run_pqn(
            data.to_numpy().T,
            sample_ids=tuple(data.index),
            sample_roles=tuple(roles.loc[data.index]),
        )
        record.update(
            factors=dict(zip(data.index, pqn.factors.tolist(), strict=True)),
            references=dict(zip(data.columns, pqn.references.tolist(), strict=True)),
            quotient_counts=dict(zip(data.index, pqn.quotient_counts, strict=True)),
        )
        normalized = pd.DataFrame(pqn.values.T, index=data.index, columns=data.columns)
        return normalized, record
    if method == "SamplePQN":
        sample_id = options.pop("reference_sample", None)
        if sample_id not in data.index:
            raise ValueError("SamplePQN requires an analyzed reference_sample")
        arguments["ref_sample"] = data.loc[sample_id]
        record["reference_sample"] = sample_id
    elif method == "GroupPQN":
        references = options.pop("reference_samples", None)
        if (
            not isinstance(references, list)
            or not references
            or set(references) - set(data.index)
        ):
            raise ValueError("GroupPQN requires analyzed reference_samples")
        arguments["group_mask"] = data.index.isin(references)
        record.update(reference_samples=references, reference_summary="arithmetic_mean")
    elif method == "CompNorm":
        feature_id = options.pop("reference_feature", None)
        if feature_id not in data.columns:
            raise ValueError(
                "CompNorm 需指定整理矩陣保留列中的參考特徵 reference_feature。"
            )
        arguments["ref_feature"] = feature_id
        if not np.isfinite(data[feature_id]).all() or (data[feature_id] <= 0).any():
            raise ValueError(
                f"參考特徵 {feature_id} 在部分研究或 QC 樣本沒有正值，無法校正。"
            )
        record["reference_feature"] = feature_id
    elif method == "SpecNorm":
        factors = align_sample_values(
            options.pop("factors", None), data.index, "factors"
        ).astype(float)
        if not np.isfinite(factors).all() or (factors <= 0).any():
            raise ValueError("SpecNorm factors must be positive and finite")
        arguments["factors"] = factors
        record["factors"] = factors.to_dict()
    if options:
        raise ValueError(f"unknown {method} normalization options: {sorted(options)}")
    normalized = apply_row_norm(data, method=method, **arguments)
    if method == "CompNorm":
        normalized[arguments["ref_feature"]] = 1000.0
        normalized = normalized.reindex(columns=data.columns)
    _same_features(data, normalized, str(method))
    return normalized, record


def analyze_curated_matrix(
    matrix: CuratedMatrix, config: StatisticsConfig
) -> StatisticsResult:
    """Fit imputation and normalization on study and QC samples, scaling and
    methods on study samples only."""
    samples = matrix.samples
    included = ~samples["excluded"]
    active = samples.index[
        included & samples["sample_role"].isin((STUDY_ROLE, QC_ROLE))
    ]
    study = matrix.study_samples
    if len(study) < 2:
        raise ValueError("統計至少需要兩個未排除的研究樣本。")
    raw = matrix.values
    data = raw.loc[active].copy()
    imputation = dict(config.imputation)
    impute_method = imputation.pop("method", "none")
    if impute_method not in IMPUTATION_OPTIONS:
        raise ValueError(f"unknown imputation method: {impute_method}")
    if set(imputation) - IMPUTATION_OPTIONS[impute_method]:
        raise ValueError(
            f"unknown {impute_method} imputation options: {sorted(imputation)}"
        )
    imputed = impute_missing(data, impute_method, **imputation)
    _same_features(data, imputed, f"imputation/{impute_method}")
    normalized, normalization = _normalize(
        imputed, samples["sample_role"], config.normalization
    )
    transformed = apply_transform(normalized, config.transformation)
    _same_features(normalized, transformed, f"transformation/{config.transformation}")
    scaled = apply_scaling(transformed.loc[study], config.scaling)
    stages = {
        "selected": raw,
        "imputed": imputed,
        "row_normed": normalized,
        "transformed": transformed,
        "scaled": scaled,
    }
    inputs = StudyInputs(stages, samples.loc[study, "group"])
    analyses = config.analyses
    return StatisticsResult(
        matrix,
        config,
        stages,
        {"pca": pca.analyze(inputs, analyses["pca"])} if "pca" in analyses else {},
        univariate.analyze(inputs, analyses["volcano"])
        if "volcano" in analyses
        else (),
        {
            "normalization": normalization,
            "imputation_fit_sample_ids": list(active),
            "scaling_fit_sample_ids": list(study),
            "univariate_test_stage": UNIVARIATE_TEST_STAGE,
            "fold_change_stage": FOLD_CHANGE_STAGE,
        },
    )
