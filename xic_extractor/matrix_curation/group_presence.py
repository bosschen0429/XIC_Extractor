"""Keep features by how often each declared sample group has a value."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

import numpy as np

from xic_extractor.matrix_curation.steps import (
    CurationInputs,
    CurationMatrix,
    StepParameter,
    StepPreset,
    StepResult,
)
from xic_extractor.samples.groups import canonicalize_sample_groups, sample_group_key
from xic_extractor.samples.metadata import SampleMetadata

PASS, FAIL, NOT_APPLIED = "pass", "fail", "not_applied"
QC_DELETE, QC_OVERRIDDEN = "delete", "overridden_by_mnar"


@dataclass(frozen=True)
class PresenceGates:
    """Which gates run and their thresholds, all on presence rates 0-1.

    The defaults are the default preset.
    """

    stable: bool = True
    stable_min: float = 0.33
    mnar: bool = True
    mnar_high: float = 0.8
    mnar_low: float = 0.2
    qc: bool = True
    qc_min: float = 0.25


@dataclass(frozen=True)
class PresenceDecision:
    group_rates: Mapping[str, float]
    qc_rate: float | None
    stable: str
    mnar: str
    qc: str
    keep: bool
    reason: str


def evaluate_group_presence(
    values: np.ndarray,
    *,
    groups: Sequence[str],
    qc: Sequence[bool],
    gates: PresenceGates,
) -> tuple[PresenceDecision, ...]:
    """Decide each row from per-group presence: a finite value above zero.

    ``groups`` names each column's study group, or "" for a column outside the
    groups; ``qc`` marks the QC columns. Backfilled values count as present.
    Stable and MNAR keep a row when either passes; with both off, every row
    passes them. A QC rate of zero or below ``qc_min`` drops a row unless MNAR
    kept it. A disabled gate, or QC without QC columns, is not applied.
    """
    names = [name for name in dict.fromkeys(groups) if name]
    if not names:
        raise ValueError("no sample group: every study sample needs a group")
    present = np.isfinite(values) & (values > 0)
    columns = np.asarray(groups)
    rates = {name: present[:, columns == name].mean(axis=1) for name in names}
    qc_mask = np.asarray(qc, dtype=bool)
    qc_rates = present[:, qc_mask].mean(axis=1) if qc_mask.any() else None
    decisions = []
    for row in range(values.shape[0]):
        row_rates = {name: float(rates[name][row]) for name in names}
        observed = list(row_rates.values())
        stable = NOT_APPLIED
        if gates.stable:
            needed = 1 if len(observed) == 1 else 2
            passed = sum(rate >= gates.stable_min for rate in observed) >= needed
            stable = PASS if passed else FAIL
        mnar = NOT_APPLIED
        if gates.mnar and len(observed) >= 2:
            passed = (
                max(observed) >= gates.mnar_high and min(observed) <= gates.mnar_low
            )
            mnar = PASS if passed else FAIL
        kept_by = [
            name for name, gate in (("stable", stable), ("mnar", mnar)) if gate == PASS
        ]
        positive = bool(kept_by) or (stable == NOT_APPLIED and mnar == NOT_APPLIED)
        qc_rate = None if qc_rates is None else float(qc_rates[row])
        qc_gate = NOT_APPLIED
        if gates.qc and qc_rate is not None:
            low = qc_rate == 0 or qc_rate < gates.qc_min
            qc_gate = (QC_OVERRIDDEN if mnar == PASS else QC_DELETE) if low else PASS
        keep = positive and qc_gate != QC_DELETE
        if not positive:
            reason = "no_positive_gate_passed"
        elif qc_gate == QC_DELETE:
            reason = "qc_presence_below_minimum"
        else:
            reason = "|".join(kept_by) or "no_positive_gate_enabled"
        decisions.append(
            PresenceDecision(row_rates, qc_rate, stable, mnar, qc_gate, keep, reason)
        )
    return tuple(decisions)


def _study(row: SampleMetadata) -> bool:
    return row.sample_role == "sample" and not row.excluded


def column_groups(samples: Sequence[SampleMetadata]) -> tuple[str, ...]:
    """Each column's study group; case variants of one group share a spelling."""
    names = canonicalize_sample_groups(
        row.group if _study(row) and sample_group_key(row.group) else ""
        for row in samples
    )
    return tuple(names)


def qc_columns(samples: Sequence[SampleMetadata]) -> tuple[bool, ...]:
    return tuple(row.sample_role == "qc" and not row.excluded for row in samples)


def group_sizes(samples: Sequence[SampleMetadata]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for name in column_groups(samples):
        if name:
            sizes[name] = sizes.get(name, 0) + 1
    return sizes


def _rate(value: float | None) -> str:
    return "" if value is None else f"{value:.4f}"


@dataclass(frozen=True, kw_only=True)
class GroupPresenceResult(StepResult):
    decisions: tuple[PresenceDecision, ...]


class GroupPresenceStep:
    key = "group_presence"
    label = "依組別檢出率篩選"
    description = (
        "依各組未排除研究樣本中有數值（> 0，含回填）的比例決定去留。"
        "通過 Stable 或 MNAR 的列會保留。若 QC 檢出率為 0 或低於門檻，則移除該列，"
        "但通過 MNAR 的列除外。"
    )
    parameters: tuple[StepParameter, ...] = (
        StepParameter(
            "stable",
            "Stable",
            "至少兩組（只有一組時為該組）的檢出率達到門檻即保留。",
            kind="switch",
        ),
        StepParameter(
            "stable_min", "Stable 門檻", "0 至 1；組檢出率大於或等於此值算通過。"
        ),
        StepParameter(
            "mnar",
            "MNAR",
            "至少兩組，且某組達到高門檻、另一組不超過低門檻即保留。",
            kind="switch",
        ),
        StepParameter("mnar_high", "MNAR 高門檻", "0 至 1；某組檢出率大於或等於此值。"),
        StepParameter(
            "mnar_low", "MNAR 低門檻", "0 至 1；另一組檢出率小於或等於此值。"
        ),
        StepParameter(
            "qc",
            "QC 篩選",
            "移除 QC 檢出率為 0 或低於門檻的列。保留通過 MNAR 的列。無 QC 時不套用。",
            kind="switch",
        ),
        StepParameter(
            "qc_min",
            "QC 門檻",
            "輸入 0 到 1。移除 QC 檢出率為 0 或低於此值的列，通過 MNAR 的列除外。",
        ),
    )
    presets: tuple[StepPreset, ...] = tuple(
        StepPreset(key, label, description, asdict(gates))
        for key, label, description, gates in (
            (
                "loose",
                "寬鬆",
                "探索型分析，保留較多候選特徵",
                PresenceGates(stable_min=0.2, mnar_high=0.3, mnar_low=0.1, qc_min=0.0),
            ),
            ("default", "預設", "主力用途，平衡保留與 QC 穩定性", PresenceGates()),
            (
                "strict",
                "嚴謹",
                "發表品質，強調高確信與 QC 穩定",
                PresenceGates(stable_min=0.5, qc_min=0.5),
            ),
        )
    )

    needs_cell_evidence = False

    def unavailable_reason(self, inputs: CurationInputs) -> str:
        samples = inputs.sample_binding.samples
        if samples is None:
            return inputs.sample_binding.problem
        if not any(_study(row) for row in samples):
            return "樣本資料中沒有可用的研究樣本（sample_role=sample 且未排除）。"
        groups = column_groups(samples)
        missing = [
            row.sample_name
            for row, group in zip(samples, groups, strict=True)
            if _study(row) and not group
        ]
        if missing:
            shown = "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")
            return (
                f"{len(missing)} 個研究樣本沒有組別：{shown}；"
                "請在設定頁「調整樣本」輸入組名。"
            )
        return ""

    def evaluate(
        self, matrix: CurationMatrix, parameters: Mapping[str, float]
    ) -> StepResult:
        samples = matrix.sample_binding.samples
        if samples is None:
            raise ValueError(matrix.sample_binding.problem)
        groups = column_groups(samples)
        qc_mask = qc_columns(samples)
        decisions = evaluate_group_presence(
            matrix.values,
            groups=groups,
            qc=qc_mask,
            gates=PresenceGates(
                stable=bool(parameters["stable"]),
                stable_min=parameters["stable_min"],
                mnar=bool(parameters["mnar"]),
                mnar_high=parameters["mnar_high"],
                mnar_low=parameters["mnar_low"],
                qc=bool(parameters["qc"]),
                qc_min=parameters["qc_min"],
            ),
        )
        sizes = group_sizes(samples)
        rate_columns = tuple(f"presence_rate_{name}" for name in sizes)
        return GroupPresenceResult(
            decisions=decisions,
            columns=(
                *rate_columns,
                "qc_presence_rate",
                "group_presence_decision",
                "group_presence_reason",
            ),
            rows=tuple(
                {
                    **{
                        column: _rate(decision.group_rates[name])
                        for column, name in zip(rate_columns, sizes, strict=True)
                    },
                    "qc_presence_rate": _rate(decision.qc_rate),
                    "group_presence_decision": "keep" if decision.keep else "drop",
                    "group_presence_reason": decision.reason,
                }
                for decision in decisions
            ),
            keep=tuple(decision.keep for decision in decisions),
            summary={
                "groups": sizes,
                "qc_sample_count": sum(qc_mask),
                "gate_counts": {
                    "stable": sum(d.stable == PASS for d in decisions)
                    if parameters["stable"]
                    else None,
                    "mnar": sum(d.mnar == PASS for d in decisions)
                    if parameters["mnar"]
                    else None,
                    "qc_deleted": sum(
                        d.reason == "qc_presence_below_minimum" for d in decisions
                    )
                    if parameters["qc"] and any(qc_mask)
                    else None,
                },
            },
        )


GROUP_PRESENCE_STEP = GroupPresenceStep()
