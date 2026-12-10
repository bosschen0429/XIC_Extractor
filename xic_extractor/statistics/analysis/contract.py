"""Inputs shared by analysis adapters and the public facts each fit returns."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
import pandas as pd

IDENTITY_COLUMNS = {"Feature": "feature_id", "Sample": "sample", "Group": "group"}


@dataclass
class PublicOutput:
    """Metrics to summarize, tables to preview/export, and other durable values.

    Published tables name features ``feature_id``, samples ``sample`` and
    groups ``group``, as the curation does."""

    metrics: dict[str, Any] = field(default_factory=dict)
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_fields(
        cls,
        result: Any,
        *,
        metrics: tuple[str, ...] = (),
        details: tuple[str, ...] = (),
        tables: dict[str, pd.DataFrame] | None = None,
    ) -> PublicOutput:
        """Publish only the fields this method names; estimators stay in memory."""
        return cls(
            {key: getattr(result, key) for key in metrics},
            {
                key: frame.rename(columns=IDENTITY_COLUMNS)
                for key, frame in (tables or {}).items()
            },
            {key: getattr(result, key) for key in details},
        )


class PublishableResult(Protocol):
    def public_output(self) -> PublicOutput: ...


@dataclass
class MethodResult[ResultT: PublishableResult]:
    status: str
    reason: str
    input_stages: dict[str, str]
    sample_ids: list[str]
    availability: pd.DataFrame
    feature_id_column: str
    result: ResultT | None = None
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def used_features(self, ids: list[str]) -> None:
        outside = self.availability["status"].eq("eligible") & ~self.availability[
            self.feature_id_column
        ].isin(ids)
        self.availability.loc[outside, "status"] = "outside_method_top_features"

    def test_statuses(self, table: pd.DataFrame) -> None:
        self.availability["status"] = self.availability[self.feature_id_column].map(
            table.set_index("Feature")["test_status"]
        )


UNIVARIATE_TEST_STAGE = "transformed"
FOLD_CHANGE_STAGE = "row_normed"

EXPLORATORY = (
    "探索性內部驗證：驗證沿用整批資料的特徵選擇與前處理，"
    "沒有在每個 fold 重新擬合；不代表外部預測表現。"
)


@dataclass
class MethodInput:
    data: pd.DataFrame
    groups: pd.Series
    outcome: MethodResult

    def fit[ResultT: PublishableResult](
        self, fn: Callable[..., ResultT], *args: Any, **options: Any
    ) -> MethodResult[ResultT]:
        if not self.outcome.reason:
            self.outcome.result = fn(self.data, *args, **options)
            self.outcome.status = "success"
        return self.outcome


@dataclass(frozen=True)
class StudyInputs:
    stages: Mapping[str, pd.DataFrame]
    groups: pd.Series

    def grouped(
        self, name: str, comparison: tuple[Any, Any] | None = None
    ) -> pd.Series:
        groups = self.groups
        if comparison is not None:
            first, second = comparison
            if first == second or any(group not in set(groups) for group in comparison):
                raise ValueError(
                    f"{name} requires two distinct sample groups as group1/group2"
                )
            groups = groups[groups.isin(comparison)]
        if groups.eq("").any() or groups.nunique() < 2:
            raise ValueError(f"{name} requires a group for every analyzed study sample")
        return groups

    def multivariate(
        self, groups: pd.Series | None = None, *, note: str = ""
    ) -> MethodInput:
        return self._select("analysis", "scaled", groups, complete=True, note=note)

    def univariate(self, groups: pd.Series) -> MethodInput:
        return self._select(
            "test", UNIVARIATE_TEST_STAGE, groups, complete=False, note=""
        )

    def fold_change_for(self, selected: MethodInput) -> pd.DataFrame:
        selected.outcome.input_stages["fold_change"] = FOLD_CHANGE_STAGE
        return self.stages[FOLD_CHANGE_STAGE].loc[
            selected.data.index, selected.data.columns
        ]

    def _select(
        self,
        purpose: str,
        stage: str,
        groups: pd.Series | None,
        *,
        complete: bool,
        note: str,
    ) -> MethodInput:
        groups = self.groups if groups is None else groups
        data = self.stages[stage].loc[groups.index]
        reasons = pd.Series("eligible", index=data.columns, name="status")
        if complete:
            reasons.loc[~np.isfinite(data.to_numpy()).all(axis=0)] = (
                "incomplete_for_method"
            )
            reasons.loc[reasons.eq("eligible") & data.nunique().le(1)] = (
                "constant_for_method"
            )
        ids = reasons.index[reasons.eq("eligible")].tolist()
        outcome = MethodResult(
            "unavailable",
            "insufficient_samples_or_features" if len(data) < 2 or not ids else "",
            {purpose: stage},
            list(data.index),
            reasons.reset_index(),
            data.columns.name,
            notes=[note] if note else [],
        )
        return MethodInput(data.loc[:, ids], groups, outcome)
