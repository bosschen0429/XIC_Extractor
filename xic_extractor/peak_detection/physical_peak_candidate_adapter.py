"""Offer prepared physical segments as candidates and answer the selected one."""

from __future__ import annotations

from collections.abc import Mapping

from xic_extractor.peak_detection.models import (
    PeakCandidatesResult,
    PeakStatus,
)
from xic_extractor.peak_detection.physical_peak_answer import (
    answer_physical_peak_question,
    mint_physical_peak_question,
)
from xic_extractor.peak_detection.physical_peak_models import (
    PHYSICAL_PEAK_ENVELOPE_POLICY,
    PHYSICAL_PEAK_NO_SELECTION_POLICY,
    PHYSICAL_PEAK_POINT_POLICY,
    PHYSICAL_PEAK_REFERENCE_POLICY,
    PhysicalPeakEvaluation,
    PhysicalSegment,
    PhysicalSegmentUniverse,
    PreparedSignalResult,
)
from xic_extractor.peak_detection.physical_peak_segments import (
    qualified_physical_segments,
)


def answer_selected_physical_candidate(
    prepared_result: PreparedSignalResult,
    universe: PhysicalSegmentUniverse,
    candidate: PhysicalSegment | None,
    *,
    acquisition_rt_window: tuple[float, float],
    selection_rt_window: tuple[float, float],
    candidate_evaluations: Mapping[PhysicalSegment, PhysicalPeakEvaluation]
    | None = None,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> PhysicalPeakEvaluation:
    """Bind a selected candidate and return its completed physical answer.

    A supplied evaluation map belongs to these candidates, signal and universe;
    selection reuses that answer without minting or evaluating another question.
    With no candidate, unavailable acquisition uses the acquired window's centre;
    an available universe uses the selection window's centre and no-selection
    policy, so segments outside that window cannot acquire selection authority.
    """
    if candidate is not None and candidate_evaluations is not None:
        return candidate_evaluations[candidate]
    if candidate is not None:
        if candidate not in universe.segments:
            raise ValueError("selected Targeted candidate must be a physical segment")
        query_rt_min = candidate.apex_rt_min
    else:
        window = (
            acquisition_rt_window
            if universe.state != "available"
            else selection_rt_window
        )
        query_rt_min = (window[0] + window[1]) / 2
    question = mint_physical_peak_question(
        universe,
        query_rt_min=query_rt_min,
        selection_policy_version=(
            selection_policy_version
            if candidate is not None
            else PHYSICAL_PEAK_NO_SELECTION_POLICY
        ),
    )
    return answer_physical_peak_question(prepared_result, universe, question)


def physical_candidates_result(
    prepared_result: PreparedSignalResult,
    universe: PhysicalSegmentUniverse,
    *,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> PeakCandidatesResult:
    prepared = prepared_result.prepared
    if universe.state != "available" or prepared is None:
        status: PeakStatus = (
            "NO_SIGNAL"
            if universe.reason == "no_signal_above_baseline"
            else "PEAK_NOT_FOUND"
        )
        return PeakCandidatesResult(
            status=status,
            candidates=(),
            n_prominent_peaks=0,
        )
    candidates = (
        universe.segments
        if selection_policy_version
        in {PHYSICAL_PEAK_ENVELOPE_POLICY, PHYSICAL_PEAK_REFERENCE_POLICY}
        else qualified_physical_segments(
            prepared,
            universe.segments,
            selection_policy_version=selection_policy_version,
        )
    )
    if not candidates:
        return PeakCandidatesResult(
            status="PEAK_NOT_FOUND",
            candidates=(),
            n_prominent_peaks=0,
        )
    return PeakCandidatesResult(
        status="OK",
        candidates=candidates,
        n_prominent_peaks=len(candidates),
    )
