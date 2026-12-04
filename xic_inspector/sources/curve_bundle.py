"""Project in-process curves and saved apexes for Inspector review."""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.alignment_explanation.reader import SameMzPeak
from xic_extractor.injection_timeline import InjectionSequence
from xic_inspector.selection.canonical import (
    CanonicalItem,
    Witness,
    build_canonical_ref,
)

if TYPE_CHECKING:
    from xic_extractor.alignment.sample_rt_calibration import BatchRtCalibration

FAR_FROM_NEIGHBOURS_MIN = 3.5
NEIGHBOUR_COUNT = 8


@dataclass(frozen=True, slots=True)
class ChromatogramCurve:
    rt: tuple[float, ...]
    intensity: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class PeakBounds:
    start: float
    apex: float
    end: float


@dataclass(frozen=True, slots=True)
class CurveIntegration:
    """Area and apex of the value this curve gave; the Inspector never integrates."""

    area_counts_seconds: float
    apex_rt_min: float
    integration_method: str


@dataclass(frozen=True, slots=True)
class SampleQuantification:
    """One formal value per sample, independent of its displayed curve count."""

    sample_id: str
    value: float | None
    unit: str
    support_origin: str = "unavailable"


@dataclass(frozen=True, slots=True)
class CurveBundleTrace:
    trace_id: str
    sample_id: str
    sample_label: str
    role: str
    raw_identity: str
    mz: float
    ppm: float
    extraction_rt_window: tuple[float, float]
    producer: str
    producer_version: str
    raw: ChromatogramCurve | None
    gaussian15: ChromatogramCurve | None
    peak_bounds: PeakBounds | None = None
    quality_flags: dict[str, Any] = field(default_factory=dict)
    integration: CurveIntegration | None = None
    view_rt_span: tuple[float, float] | None = None


@dataclass(frozen=True, slots=True)
class TransitionCurves:
    """Curves of one reviewed item.

    ``same_mz_peaks`` holds the valued apexes of every row at this m/z.
    """

    key: str
    review_rt_window: tuple[float, float]
    quality_flags: dict[str, Any]
    traces: tuple[CurveBundleTrace, ...]
    quantifications: tuple[SampleQuantification, ...] = ()
    same_mz_peaks: tuple[SameMzPeak, ...] = ()


@dataclass(frozen=True, slots=True)
class CurveBundle:
    transitions: tuple[TransitionCurves, ...]
    sample_rt_calibration: dict[str, Any] | None = None
    injection_order: dict[str, int] = field(default_factory=dict)


def _read_calibration(payload: Any) -> BatchRtCalibration | None:
    if payload is None:
        return None
    from xic_extractor.rt_calibration_codec import rt_calibration_from_payload

    try:
        return rt_calibration_from_payload(payload)
    except (ValueError, TypeError, KeyError) as exc:
        raise ExplanationError(
            f"Invalid sample RT calibration; rerun Alignment: {exc}"
        ) from exc


class CurveBundleSource:
    """Project transition curves into the shared Inspector selection model."""

    def __init__(self, bundle: CurveBundle) -> None:
        self.bundle = bundle
        self.injections = InjectionSequence(bundle.injection_order)
        labels: dict[str, str] = {}
        for transition in self.bundle.transitions:
            for trace in transition.traces:
                if (
                    trace.sample_id in labels
                    and labels[trace.sample_id] != trace.sample_label
                ):
                    raise ExplanationError(
                        f"Conflicting label for sample {trace.sample_id!r}"
                    )
                labels[trace.sample_id] = trace.sample_label
        self.rt_calibration = _read_calibration(self.bundle.sample_rt_calibration)
        self.summary = {
            "sample_rt_calibration": self.bundle.sample_rt_calibration,
            "injection_order": self.bundle.injection_order,
            "plot_evidence_capability": "retained_curves",
            "processing_attempt_id": bundle.transitions[0].key,
            "samples": [
                {"sample_key": sid, "sample_stem": label}
                for sid, label in sorted(labels.items())
            ],
        }

    def load_items(self, sample_ids: set[str]) -> list[CanonicalItem]:
        items = []
        for transition in self.bundle.transitions:
            scoped = tuple(t for t in transition.traces if t.sample_id in sample_ids)
            _, ref = build_canonical_ref("group", transition.key, transition.key)
            witnesses = tuple(
                Witness(
                    sample_key=trace.sample_id,
                    candidate_id=trace.trace_id,
                    group_hypothesis_id=transition.key,
                    precursor_mz=trace.mz,
                    rt_apex_min=trace.peak_bounds.apex if trace.peak_bounds else None,
                    sample_stem=trace.sample_label,
                )
                for trace in scoped
            )
            items.append(
                CanonicalItem(
                    kind="group",
                    attempt_id=transition.key,
                    identifier=transition.key,
                    serialized_ref=ref,
                    sample_ids=tuple(sorted({t.sample_id for t in scoped})),
                    witnesses=witnesses,
                    stratum="rest",
                    details={
                        "transition": transition,
                        "review_summary": {
                            "observed_sample_count": len(
                                {t.sample_id for t in scoped if t.raw is not None}
                            ),
                            "scope_sample_count": len({t.sample_id for t in scoped}),
                            "origin_kinds": [],
                        },
                    },
                )
            )
        return items

    def load_render_items(
        self, items: list[CanonicalItem], *, check_cancel: Any
    ) -> list[dict[str, Any]]:
        rendered = []
        for item in items:
            check_cancel()
            transition: TransitionCurves = item.details["transition"]
            traces = [
                trace
                for trace in transition.traces
                if trace.sample_id in item.sample_ids
            ]
            quantifications = {q.sample_id: q for q in transition.quantifications}
            roles = {trace.trace_id: trace.role for trace in traces}
            projected_curves = []
            for trace in traces:
                if trace.raw is None:
                    continue
                assert trace.gaussian15 is not None
                processed = [
                    {
                        "kind": "smoothed",
                        "rts": trace.gaussian15.rt,
                        "intensities": trace.gaussian15.intensity,
                    }
                ]
                projected_curves.append(
                    {
                        "sample_id": trace.sample_id,
                        "candidate_id": trace.trace_id,
                        "evidence_ref": trace.trace_id,
                        "kind": trace.role,
                        "stage_label": trace.role,
                        "raw_rts": trace.raw.rt,
                        "raw_intensities": trace.raw.intensity,
                        "processed_curves": processed,
                        "quality_flags": trace.quality_flags,
                        "area": trace.integration.area_counts_seconds
                        if trace.integration
                        else None,
                        "integration": asdict(trace.integration)
                        if trace.integration
                        else None,
                        "bound_left_rt": trace.peak_bounds.start
                        if trace.peak_bounds
                        else None,
                        "apex_rt": trace.peak_bounds.apex
                        if trace.peak_bounds
                        else trace.integration.apex_rt_min
                        if trace.integration
                        else None,
                        "bound_right_rt": trace.peak_bounds.end
                        if trace.peak_bounds
                        else None,
                        "view_rt_span": trace.view_rt_span,
                        "provenance": {
                            "raw_identity": trace.raw_identity,
                            "mz": trace.mz,
                            "ppm": trace.ppm,
                            "rt_window": trace.extraction_rt_window,
                            "producer": trace.producer,
                            "producer_version": trace.producer_version,
                        },
                    }
                )
            samples = [
                {
                    "sample_id": sid,
                    "sample_stem": next(
                        t.sample_label for t in traces if t.sample_id == sid
                    ),
                    "support_origin": {
                        "kind": quantifications[sid].support_origin
                        if sid in quantifications
                        else "unavailable"
                    },
                    **(
                        {"quantitative_value": quantifications[sid].value}
                        if sid in quantifications
                        else {}
                    ),
                }
                for sid in item.sample_ids
            ]
            rendered.append(
                {
                    "id": item.serialized_ref,
                    "kind": item.kind,
                    "stratum": item.stratum,
                    "title": (
                        f"{transition.key} · m/z {item.witnesses[0].precursor_mz:.4f}"
                        if transition.same_mz_peaks
                        else f"診斷 XIC · m/z {item.witnesses[0].precursor_mz:.4f}"
                        if transition.quality_flags.get("new_diagnostic_extraction")
                        else transition.key
                    ),
                    "badge": "diagnostic",
                    "method_label": "curve bundle",
                    "reason_label": (
                        "依樣本名稱新讀取的診斷 XIC；未驗證是否為原分析檔，"
                        "不重新積分、不改寫結果。"
                        if transition.quality_flags.get("source_binding_basis")
                        == "workbook_sample_name_unverified"
                        else f"{len(item.sample_ids)} 個樣本的已保存診斷曲線"
                    ),
                    "precursor_mz": item.witnesses[0].precursor_mz,
                    "rt_apex_min": item.witnesses[0].rt_apex_min,
                    "review_rt_window": transition.review_rt_window,
                    "samples": samples,
                    "witnesses": [
                        {**asdict(w), "role": roles[w.candidate_id]}
                        for w in item.witnesses
                    ],
                    "review_summary": item.details["review_summary"],
                    "curves": projected_curves,
                    "same_mz": self.same_mz(transition),
                }
            )
        return rendered

    def same_mz(self, transition: TransitionCurves) -> dict[str, Any] | None:
        """Every row's apexes at this m/z, and this row's samples far from theirs.

        A sample is far when its apex lies more than ``FAR_FROM_NEIGHBOURS_MIN``
        from the median apex of this row's ``NEIGHBOUR_COUNT`` nearest injections,
        on the run's calibrated time: a row whose apex drifts with injection
        order stays close to its neighbours. This only annotates the trajectory.
        """
        if not transition.same_mz_peaks:
            return None
        points: list[dict[str, Any]] = [
            {
                **asdict(peak),
                "aligned_apex_rt_min": self._aligned(peak),
                "injection_order": self.injections.order(peak.sample_stem),
            }
            for peak in transition.same_mz_peaks
        ]
        own = self.injections.ordered_rows(
            (
                p
                for p in points
                if p["feature_id"] == transition.key
                and p["injection_order"] is not None
            ),
            stem=lambda p: p["sample_stem"],
            within_sample=lambda p: (p["aligned_apex_rt_min"], p["sample_key"]),
        )
        deviations: dict[str, float] = {}
        for point in own:
            nearest = self.injections.nearest_rows_by_order(
                point["sample_stem"],
                (other for other in own if other is not point),
                NEIGHBOUR_COUNT,
                stem=lambda p: p["sample_stem"],
                within_sample=lambda p: (p["aligned_apex_rt_min"], p["sample_key"]),
            )
            if nearest:
                neighbours = [p["aligned_apex_rt_min"] for p in nearest]
                deviations[point["sample_key"]] = point[
                    "aligned_apex_rt_min"
                ] - statistics.median(neighbours)
        far = [
            {"sample_id": sid, "deviation_min": deviation}
            for sid, deviation in sorted(
                (
                    item
                    for item in deviations.items()
                    if abs(item[1]) > FAR_FROM_NEIGHBOURS_MIN
                ),
                key=lambda item: (-abs(item[1]), item[0]),
            )
        ]
        return {
            "row": transition.key,
            "points": points,
            "far": far,
            "threshold_min": FAR_FROM_NEIGHBOURS_MIN,
        }

    def _aligned(self, peak: SameMzPeak) -> float:
        sample = (
            self.rt_calibration.samples.get(peak.sample_stem)
            if self.rt_calibration is not None
            else None
        )
        estimate = sample.estimate_rt(peak.apex_rt_min) if sample else None
        return estimate.rt_min if estimate is not None else peak.apex_rt_min
