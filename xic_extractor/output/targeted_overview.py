"""A reading guide to saved Targeted results, not a new detection policy."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from statistics import median
from typing import TYPE_CHECKING

from xic_extractor.output.result_labels import needs_look
from xic_extractor.samples.groups import is_study_group, resolve_sample_group

if TYPE_CHECKING:
    from xic_extractor.samples.metadata import SampleMetadata, SampleRole

MINORITY_SHARE = 0.2


@dataclass(frozen=True)
class TargetOverview:
    label: str
    role: str
    total: int
    counted: int
    count_unknown: int
    focus_kind: str
    focus_samples: tuple[str, ...]
    median_area: float | None
    rt_min: float | None
    rt_max: float | None


@dataclass(frozen=True)
class TargetedOverview:
    sample_count: int
    result_count: int
    count_unknown: int
    focus_count: int
    minority_share: float
    analyte_counted: int
    analyte_total: int
    istd_counted: int
    istd_total: int
    targets: tuple[TargetOverview, ...]
    other_samples: dict[str, int]
    """Samples left out of the counts, by their recorded group."""


def recorded_result_groups(
    rows: Sequence[Mapping[str, object]],
    context: Mapping[str, SampleMetadata],
) -> dict[str, str]:
    """First recorded nonblank group per sample; use saved context if none."""
    groups: dict[str, str] = {}
    for row in rows:
        name = str(row["SampleName"])
        if not groups.get(name):
            groups[name] = " ".join(str(row.get("Group") or "").split())
    for name, sample in context.items():
        if (
            name in groups
            and not groups[name]
            and (sample.group or sample.sample_role is not None)
        ):
            groups[name] = resolve_sample_group(sample)
    return groups


def summarize_targeted_results(
    rows: Sequence[Mapping[str, object]],
    *,
    istd_targets: Collection[str],
    roles: Mapping[str, SampleRole] | None = None,
    sample_groups: Mapping[str, str] | None = None,
) -> TargetedOverview:
    """Count recorded decisions once; never infer missing decisions from values.

    Only study samples are counted: QC, STD, Blank and Other rows are expected
    to differ and are reported as counts per group instead. A sample's recorded
    role decides, else its recorded group; a target with no study result stays
    listed with none. The caller supplies the targets with the ISTD role.
    """
    roles = roles or {}
    groups = (
        recorded_result_groups(rows, {}) if sample_groups is None else sample_groups
    )
    studied = {
        name
        for name, group in groups.items()
        if (roles[name] == "sample" if name in roles else is_study_group(group))
    }
    other_samples = Counter(
        resolve_sample_group(sample_role=roles[name]) if name in roles else group
        for name, group in groups.items()
        if name not in studied
    )
    by_target: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for row in rows:
        records = by_target[str(row["Target"])]
        if str(row["SampleName"]) in studied:
            records.append(row)
    targets = [
        _summarize_target(label, records, is_istd=label in istd_targets)
        for label, records in by_target.items()
    ]
    targets.sort(key=lambda target: not target.focus_samples)
    return TargetedOverview(
        sample_count=len(studied),
        result_count=len(rows),
        count_unknown=sum(target.count_unknown for target in targets),
        focus_count=sum(len(target.focus_samples) for target in targets),
        minority_share=MINORITY_SHARE,
        analyte_counted=sum(t.counted for t in targets if t.role == "Analyte"),
        analyte_total=sum(t.total for t in targets if t.role == "Analyte"),
        istd_counted=sum(t.counted for t in targets if t.role == "ISTD"),
        istd_total=sum(t.total for t in targets if t.role == "ISTD"),
        targets=tuple(targets),
        other_samples=dict(other_samples),
    )


def focus_worklist(
    overview: TargetedOverview,
    result_rows: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """List the results the reader should look at first, in summary order.

    Each row shows its saved labels; a minority outcome is listed for its
    outcome, not given a new flag.
    """
    records = {(str(r["SampleName"]), str(r["Target"])): r for r in result_rows}
    sample_order = {key[0]: index for index, key in reversed(list(enumerate(records)))}
    worklist: list[dict[str, object]] = []
    for target in overview.targets:
        for sample in sorted(
            target.focus_samples, key=lambda s: sample_order.get(s, len(sample_order))
        ):
            record = records[(sample, target.label)]
            worklist.append(
                {
                    "Sample": sample,
                    "Target": target.label,
                    "Outcome": "已計入" if _counted(record) == "TRUE" else "未計入",
                    "依據": record.get("依據", ""),
                    "疑點": record.get("疑點", ""),
                    "RT": record.get("RT", ""),
                    "Area": record.get("Area", ""),
                }
            )
    return worklist


def _summarize_target(
    label: str, records: Sequence[Mapping[str, object]], *, is_istd: bool
) -> TargetOverview:
    counted = [row for row in records if _counted(row) == "TRUE"]
    missed = [row for row in records if _counted(row) == "FALSE"]
    decided = len(counted) + len(missed)
    if not counted or not missed:
        kind, samples = "uniform", ()
    elif len(counted) <= MINORITY_SHARE * decided:
        kind, samples = (
            "minority_counted",
            tuple(str(row["SampleName"]) for row in counted),
        )
    elif len(missed) <= MINORITY_SHARE * decided:
        kind, samples = (
            "minority_not_counted",
            tuple(str(row["SampleName"]) for row in missed),
        )
    else:
        kind = "mixed"
        samples = tuple(
            dict.fromkeys(
                str(row["SampleName"])
                for row in records
                if needs_look(row.get("依據"), row.get("疑點"), is_istd=is_istd)
            )
        )
    areas = [v for row in counted if (v := _number(row.get("Area"))) is not None]
    rts = [v for row in counted if (v := _number(row.get("RT"))) is not None]
    return TargetOverview(
        label=label,
        role="ISTD" if is_istd else "Analyte",
        total=len(records),
        counted=len(counted),
        count_unknown=len(records) - decided,
        focus_kind=kind,
        focus_samples=samples,
        median_area=median(areas) if areas else None,
        rt_min=min(rts, default=None),
        rt_max=max(rts, default=None),
    )


def _counted(row: Mapping[str, object]) -> str:
    return str(row.get("Counted Detection", "")).strip().upper()


def _number(value: object) -> float | None:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if isfinite(number) else None
