"""Answer which segment a question selects and measure it."""

from __future__ import annotations

from typing import cast

import numpy as np

from xic_extractor.peak_detection.chrom_peak_segments import (
    measure_chrom_peak_components,
)
from xic_extractor.peak_detection.integration import integrate_area_counts_seconds
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.physical_peak_models import (
    DISCOVERY_PHYSICAL_PEAK_POINT_POLICY,
    PHYSICAL_PEAK_BACKFILL_POLICIES,
    PHYSICAL_PEAK_BACKFILL_POLICY,
    PHYSICAL_PEAK_NO_SELECTION_POLICY,
    PHYSICAL_PEAK_POINT_POLICY,
    PhysicalPeakAnswer,
    PhysicalPeakEvaluation,
    PhysicalPeakQuestion,
    PhysicalSegment,
    PhysicalSegmentation,
    PhysicalSegmentUniverse,
    PreparedSignal,
    PreparedSignalResult,
)
from xic_extractor.peak_detection.physical_peak_segments import (
    enumerate_physical_segment_universe,
    physical_segment_from_chrom,
    physical_segment_policy,
    physical_segment_support_failure,
)
from xic_extractor.peak_detection.physical_peak_signal import finite_physical_float
from xic_extractor.peak_detection.signal_quality import measure_signal_quality

_SCAN_RT_TOLERANCE = 1e-9


def mint_physical_peak_question(
    universe: PhysicalSegmentUniverse,
    *,
    query_rt_min: float,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
    search_rt_window: tuple[float, float] | None = None,
) -> PhysicalPeakQuestion:
    query_rt = finite_physical_float(query_rt_min, field="query_rt_min")
    search_rt_window = _validated_search_window(search_rt_window, query_rt)
    admissible = _admissible_physical_segments(
        universe, query_rt, selection_policy_version, search_rt_window
    )
    return PhysicalPeakQuestion(
        universe=universe,
        query_rt_min=query_rt,
        admissible_segments=admissible,
        selection_policy_version=selection_policy_version,
        search_rt_window=search_rt_window,
    )


def _validated_search_window(
    window: tuple[float, float] | None,
    query_rt: float,
) -> tuple[float, float] | None:
    if window is None:
        return None
    start, end = (
        finite_physical_float(value, field="search_rt_window") for value in window
    )
    if not 0.0 <= start <= query_rt <= end:
        raise ValueError(
            "search window must contain the query RT in non-negative bounds"
        )
    return start, end


def _admissible_physical_segments(
    universe: PhysicalSegmentUniverse,
    query_rt: float,
    selection_policy_version: str,
    search_rt_window: tuple[float, float] | None = None,
) -> tuple[PhysicalSegment, ...]:
    if selection_policy_version == PHYSICAL_PEAK_NO_SELECTION_POLICY:
        return ()
    if selection_policy_version == DISCOVERY_PHYSICAL_PEAK_POINT_POLICY:
        return _raw_component_segments_at_rt(universe, query_rt)
    if selection_policy_version in PHYSICAL_PEAK_BACKFILL_POLICIES:
        if not universe.context_rt_start_min <= query_rt <= universe.context_rt_end_min:
            return ()
        candidates = tuple(
            segment
            for segment in universe.segments
            if search_rt_window is None
            or search_rt_window[0] <= segment.apex_rt_min <= search_rt_window[1]
        )
        if not candidates and selection_policy_version == PHYSICAL_PEAK_BACKFILL_POLICY:
            candidates = tuple(
                segment
                for segment in universe.segments
                if segment.left_rt_min <= query_rt <= segment.right_rt_min
            )
        if selection_policy_version == PHYSICAL_PEAK_BACKFILL_POLICY:
            containing = tuple(
                segment
                for segment in candidates
                if segment.left_rt_min <= query_rt <= segment.right_rt_min
            )
            if len(containing) == 1:
                return containing
        return candidates
    return tuple(
        segment
        for segment in universe.segments
        if segment.left_rt_min <= query_rt <= segment.right_rt_min
    )


def _raw_component_segments_at_rt(
    universe: PhysicalSegmentUniverse, query_rt: float
) -> tuple[PhysicalSegment, ...]:
    if not universe.context_rt_start_min <= query_rt <= universe.context_rt_end_min:
        return ()
    rt = universe.prepared.rt
    return tuple(
        segment
        for segment in universe.segments
        if (c := segment.raw_component) is not None
        if (universe.context_rt_start_min if c.start_index == 0 else rt[c.start_index])
        <= query_rt
        <= (
            universe.context_rt_end_min
            if c.end_index == len(rt)
            else rt[c.end_index - 1]
        )
    )


def unique_physical_segment_at_rt(
    universe: PhysicalSegmentUniverse,
    query_rt_min: float,
    *,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> PhysicalSegment | None:
    """Project point ownership from an already evaluated segment universe.

    In-memory consumers need the segment answer, not a new persisted question
    or another validation of the authoritative universe.
    """
    admissible = _admissible_physical_segments(
        universe, query_rt_min, selection_policy_version, None
    )
    return admissible[0] if len(admissible) == 1 else None


def earliest_physical_segment_at_rt(
    universe: PhysicalSegmentUniverse,
    query_rt_min: float,
    *,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> PhysicalSegment | None:
    """The segment owning a point; a valley shared by two peaks is the earlier's.

    Adjacent peaks share only their valley point, so a point admitted by more
    than one segment lies on that valley. The earlier peak owns it, which keeps
    the answer independent of the order events are asked in.
    """
    admissible = _admissible_physical_segments(
        universe, query_rt_min, selection_policy_version, None
    )
    return min(
        admissible,
        key=lambda segment: (segment.left_rt_min, segment.apex_rt_min),
        default=None,
    )


def answer_physical_peak_question(
    prepared_result: PreparedSignalResult,
    universe: PhysicalSegmentUniverse,
    question: PhysicalPeakQuestion,
) -> PhysicalPeakEvaluation:
    state = universe.state
    reason = universe.reason
    selected: PhysicalSegment | None = None
    integration: IntegrationResult | None = None
    if state == "available":
        if (
            question.selection_policy_version == DISCOVERY_PHYSICAL_PEAK_POINT_POLICY
            and any(
                c.clips_left_edge or c.clips_right_edge
                for segment in question.admissible_segments
                if (c := segment.raw_component) is not None
            )
        ):
            state, reason = "unavailable", "incomplete_peak_context"
        elif not question.admissible_segments:
            state = "unavailable"
            reason = (
                "no_peak_in_sample_local_window"
                if question.selection_policy_version == PHYSICAL_PEAK_BACKFILL_POLICY
                else "no_selection"
            )
        elif len(question.admissible_segments) > 1:
            state, reason = "unavailable", "ambiguous_segment_candidates"
        else:
            selected = question.admissible_segments[0]
            prepared = cast(PreparedSignal, prepared_result.prepared)
            support_failure = physical_segment_support_failure(
                prepared,
                selected,
                selection_policy_version=question.selection_policy_version,
            )
            if support_failure:
                state, reason = "unavailable", support_failure
                selected = None
            else:
                integration = _physical_raw_descriptor_projection(prepared, selected)
    answer = PhysicalPeakAnswer(
        state=state,
        reason=reason,
        question=question,
        selected_segment=selected,
    )
    return PhysicalPeakEvaluation(
        state=state,
        reason=reason,
        prepared=prepared_result.projection,
        segment_universe=universe,
        question=question,
        answer=answer,
        integration=integration,
        retained_prepared_signal=prepared_result.prepared,
    )


def evaluate_physical_peak(
    prepared_result: PreparedSignalResult,
    *,
    query_rt_min: float,
    request_context_rt_start_min: float | None = None,
    request_context_rt_end_min: float | None = None,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
    search_rt_window: tuple[float, float] | None = None,
    segmentation: PhysicalSegmentation = "baseline_return",
) -> PhysicalPeakEvaluation:
    """Answer one workflow-neutral physical question from owner-derived context."""

    universe = enumerate_physical_segment_universe(
        prepared_result,
        request_context_rt_start_min=request_context_rt_start_min,
        request_context_rt_end_min=request_context_rt_end_min,
        segmentation=segmentation,
    )
    question = mint_physical_peak_question(
        universe,
        query_rt_min=query_rt_min,
        selection_policy_version=selection_policy_version,
        search_rt_window=search_rt_window,
    )
    return answer_physical_peak_question(prepared_result, universe, question)


def measure_physical_span(
    evaluation: PhysicalPeakEvaluation,
    rt_span: tuple[float, float],
) -> IntegrationResult | None:
    """Measure the scans of an evaluated trace inside ``rt_span`` as one peak.

    The span's ends are acquired scans; a bound between scans moves inward.
    None without a retained signal or with fewer than two scans in the span.
    """
    prepared = evaluation.retained_prepared_signal
    if prepared is None:
        return None
    rt = np.asarray(prepared.rt, dtype=float)
    start = int(np.searchsorted(rt, rt_span[0] - _SCAN_RT_TOLERANCE, side="left"))
    end = int(np.searchsorted(rt, rt_span[1] + _SCAN_RT_TOLERANCE, side="right"))
    if end - start < 2:
        return None
    (measured,) = measure_chrom_peak_components(
        rt,
        np.asarray(prepared.positive_signal, dtype=float),
        np.zeros_like(rt),
        components=((start, end),),
        policy=physical_segment_policy(prepared.profile),
    )
    return _physical_raw_descriptor_projection(
        prepared, physical_segment_from_chrom(measured)
    )


def _physical_raw_descriptor_projection(
    prepared: PreparedSignal,
    selected: PhysicalSegment,
) -> IntegrationResult:
    rt = np.asarray(
        prepared.rt[selected.start_index : selected.end_index],
        dtype=float,
    )
    raw = np.asarray(
        prepared.raw[selected.start_index : selected.end_index],
        dtype=float,
    )
    if len(rt) < 2:
        raise ValueError("selected physical segment cannot mint a raw descriptor")
    raw_apex_offset = int(np.argmax(raw))
    raw_area_counts_seconds = integrate_area_counts_seconds(raw, rt, 0, len(rt))
    censored = "near_detection_limit" in selected.evidence_sources
    return IntegrationResult(
        rt_left_min=selected.left_rt_min,
        rt_apex_min=selected.apex_rt_min,
        rt_right_min=selected.right_rt_min,
        raw_apex_rt_min=float(rt[raw_apex_offset]),
        rt_width_min=selected.right_rt_min - selected.left_rt_min,
        height_raw=float(raw[raw_apex_offset]),
        height_smoothed=float(prepared.smoothed[selected.apex_index]),
        area_raw_counts_seconds=raw_area_counts_seconds,
        raw_scan_indices=(),
        area_ms1_morphology=selected.area_counts_seconds,
        ms1_morphology_area_source=(
            "trapezoid_counts_seconds_on_observed_censored_signal"
            if censored
            else "trapezoid_counts_seconds_on_canonical_signal"
        ),
        signal_quality=measure_signal_quality(
            rt,
            raw,
            baseline=np.asarray(
                prepared.baseline[selected.start_index : selected.end_index],
                dtype=float,
            ),
            apex_index=selected.apex_index - selected.start_index,
        ),
    )
