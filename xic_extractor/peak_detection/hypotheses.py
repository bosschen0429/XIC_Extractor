from __future__ import annotations

from dataclasses import dataclass, replace

from xic_extractor.evidence.neutral_loss import CandidateMS2Evidence
from xic_extractor.peak_detection.evidence_facts import (
    CandidateEvidenceFacts,
    decision_semantics_from_candidate_facts,
    projected_reason_from_candidate_facts,
)
from xic_extractor.peak_detection.evidence_semantics import (
    CommonEvidence,
    EvidenceDecisionSemantics,
    EvidenceSignalSet,
    decision_semantics_from_signal_set,
)
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakCandidateScore,
    PeakDetectionResult,
)
from xic_extractor.peak_detection.traces import TraceGroup


@dataclass(frozen=True)
class EvidenceVector:
    """Audit evidence attached to a peak hypothesis."""

    raw_score: int | None = None
    support_labels: tuple[str, ...] = ()
    concern_labels: tuple[str, ...] = ()
    cap_labels: tuple[str, ...] = ()
    reason: str = ""
    projected_reason: str = ""
    evidence_facts: CandidateEvidenceFacts | None = None
    quality_flags: tuple[str, ...] = ()
    prominence: float | None = None
    region_scan_count: int | None = None
    region_duration_min: float | None = None
    region_edge_ratio: float | None = None
    region_trace_continuity: float | None = None
    ms2_present: bool | None = None
    nl_match: bool | None = None
    ms2_trace_strength: str = ""
    nl_status: str = ""
    best_loss_ppm: float | None = None
    best_ms2_scan_rt_min: float | None = None
    apex_ms2_delta_min: float | None = None
    best_product_base_ratio: float | None = None
    trigger_scan_count: int | None = None
    strict_nl_scan_count: int | None = None
    ms1_peak_group_source: str = ""
    ms1_peak_group_rt_min: float | None = None
    ms1_peak_group_rt_max: float | None = None
    ms1_peak_group_trigger_scan_count: int | None = None
    ms1_peak_group_strict_nl_scan_count: int | None = None
    ms1_peak_group_strict_nl_event_count: int | None = None
    ms2_alignment_source: str = ""
    diagnostic_product_absence_reason: str = ""
    nearest_product_loss_ppm: float | None = None
    nearest_product_base_ratio: float | None = None
    nearest_product_mz: float | None = None
    rt_prior_min: float | None = None
    boundary_score: float | None = None
    baseline_score: float | None = None
    common: CommonEvidence | None = None
    decision_semantics: EvidenceDecisionSemantics | None = None


@dataclass(frozen=True)
class AuditTrail:
    proposal_sources: tuple[str, ...] = ()
    source_apex_rank: int | None = None
    merge_note: str = ""
    selected: bool = False
    selection_reference_rt_min: float | None = None
    rejection_reason: str = ""


@dataclass(frozen=True)
class PeakHypothesis:
    """One peak-picking candidate on a trace before capture binds a peak."""

    hypothesis_id: str
    trace_group_id: str
    target_label: str
    role: str
    istd_pair: str
    analysis_mode: str
    integration: IntegrationResult
    evidence: EvidenceVector
    audit: AuditTrail


def hypothesis_audit_id(
    *,
    sample_name: str,
    target_label: str,
    candidate: PeakCandidate,
) -> str:
    return "|".join(
        (
            sample_name,
            target_label,
            _join(candidate.proposal_sources),
            _format_float(candidate.selection_apex_rt, digits=5),
            _format_float(candidate.peak.peak_start, digits=5),
            _format_float(candidate.peak.peak_end, digits=5),
        )
    )


def build_selected_peak_hypothesis(
    *,
    trace_group: TraceGroup,
    candidate: PeakCandidate,
    peak_result: PeakDetectionResult,
    integration: IntegrationResult,
    candidate_ms2_evidence: CandidateMS2Evidence | None,
    count_no_ms2_as_detected: bool,
) -> PeakHypothesis:
    """Attach Targeted evidence to the measured selected peak."""
    score = next(
        (
            item
            for item in reversed(peak_result.candidate_scores)
            if item.candidate == candidate
        ),
        None,
    )
    evidence = _evidence_from_candidate(
        candidate,
        score,
        candidate_ms2_evidence,
        count_no_ms2_as_detected=count_no_ms2_as_detected,
    )
    if peak_result.reason:
        evidence = replace(evidence, reason=peak_result.reason)
    return PeakHypothesis(
        hypothesis_id=hypothesis_audit_id(
            sample_name=trace_group.sample_name,
            target_label=trace_group.context_id,
            candidate=candidate,
        ),
        trace_group_id=trace_group.trace_group_id,
        target_label=trace_group.context_id,
        role=trace_group.role,
        istd_pair=trace_group.istd_pair,
        analysis_mode=trace_group.analysis_mode,
        integration=integration,
        evidence=evidence,
        audit=AuditTrail(
            proposal_sources=candidate.proposal_sources,
            source_apex_rank=candidate.source_apex_rank,
            merge_note=candidate.merge_note,
            selected=True,
            selection_reference_rt_min=peak_result.selection_reference_rt,
        ),
    )


def _evidence_from_candidate(
    candidate: PeakCandidate,
    score: PeakCandidateScore | None,
    evidence: CandidateMS2Evidence | None,
    *,
    count_no_ms2_as_detected: bool = False,
) -> EvidenceVector:
    facts = score.evidence_facts if score is not None else None
    common = _common_evidence_from_peak_candidate(
        candidate,
        score=score,
        candidate_ms2_evidence=evidence,
    )
    semantics = (
        decision_semantics_from_candidate_facts(
            facts,
            count_no_ms2_as_detected=count_no_ms2_as_detected,
        )
        if facts is not None
        else _candidate_signal_semantics(
            candidate,
            score,
            common=common,
            count_no_ms2_as_detected=count_no_ms2_as_detected,
        )
    )
    projected_reason = (
        projected_reason_from_candidate_facts(facts, semantics)
        if facts is not None
        else score.reason
        if score is not None
        else ""
    )
    best_ms2_scan_rt_min = evidence.best_scan_rt if evidence is not None else None
    return EvidenceVector(
        raw_score=score.raw_score if score is not None else None,
        support_labels=score.support_labels if score is not None else (),
        concern_labels=score.concern_labels if score is not None else (),
        cap_labels=score.cap_labels if score is not None else (),
        reason=score.reason if score is not None else "",
        projected_reason=projected_reason,
        evidence_facts=facts,
        quality_flags=tuple(str(flag) for flag in candidate.quality_flags),
        prominence=candidate.prominence,
        region_scan_count=candidate.region_scan_count,
        region_duration_min=candidate.region_duration_min,
        region_edge_ratio=candidate.region_edge_ratio,
        region_trace_continuity=candidate.region_trace_continuity,
        ms2_present=common.ms2_present,
        nl_match=common.nl_match,
        ms2_trace_strength=common.ms2_trace_strength,
        nl_status=evidence.nl_status if evidence is not None else "",
        best_loss_ppm=evidence.best_loss_ppm if evidence is not None else None,
        best_ms2_scan_rt_min=best_ms2_scan_rt_min,
        apex_ms2_delta_min=(
            abs(candidate.selection_apex_rt - best_ms2_scan_rt_min)
            if best_ms2_scan_rt_min is not None
            else None
        ),
        best_product_base_ratio=(
            evidence.best_product_base_ratio if evidence is not None else None
        ),
        trigger_scan_count=(
            evidence.trigger_scan_count if evidence is not None else None
        ),
        strict_nl_scan_count=(
            evidence.strict_nl_scan_count if evidence is not None else None
        ),
        ms1_peak_group_source=(
            evidence.ms1_peak_group_source if evidence is not None else ""
        ),
        ms1_peak_group_rt_min=(
            evidence.ms1_peak_group_rt_min if evidence is not None else None
        ),
        ms1_peak_group_rt_max=(
            evidence.ms1_peak_group_rt_max if evidence is not None else None
        ),
        ms1_peak_group_trigger_scan_count=(
            evidence.ms1_peak_group_trigger_scan_count if evidence is not None else None
        ),
        ms1_peak_group_strict_nl_scan_count=(
            evidence.ms1_peak_group_strict_nl_scan_count
            if evidence is not None
            else None
        ),
        ms1_peak_group_strict_nl_event_count=(
            evidence.ms1_peak_group_strict_nl_event_count
            if evidence is not None
            else None
        ),
        ms2_alignment_source=evidence.alignment_source if evidence is not None else "",
        diagnostic_product_absence_reason=(
            evidence.diagnostic_product_absence_reason if evidence is not None else ""
        ),
        nearest_product_loss_ppm=(
            evidence.nearest_product_loss_ppm if evidence is not None else None
        ),
        nearest_product_base_ratio=(
            evidence.nearest_product_base_ratio if evidence is not None else None
        ),
        nearest_product_mz=(
            evidence.nearest_product_mz if evidence is not None else None
        ),
        rt_prior_min=score.prior_rt if score is not None else None,
        common=common,
        decision_semantics=semantics,
    )


def _common_evidence_from_peak_candidate(
    candidate: PeakCandidate,
    *,
    score: PeakCandidateScore | None = None,
    candidate_ms2_evidence: CandidateMS2Evidence | None = None,
) -> CommonEvidence:
    """Project one captured peak without assigning workflow product authority."""

    return CommonEvidence(
        source="targeted_peak",
        provenance="selected_or_candidate",
        ms1_peak_found=True,
        ms1_apex_rt_min=candidate.selection_apex_rt,
        ms1_area=candidate.peak.area,
        ms1_height=candidate.raw_apex_intensity,
        ms1_peak_rt_start=candidate.peak.peak_start,
        ms1_peak_rt_end=candidate.peak.peak_end,
        trace_quality="review" if candidate.quality_flags else "clean",
        scan_support_score=(
            float(candidate.region_scan_count)
            if candidate.region_scan_count is not None
            else None
        ),
        neutral_loss_error_ppm=(
            candidate_ms2_evidence.best_loss_ppm
            if candidate_ms2_evidence is not None
            else None
        ),
        ms2_present=(
            candidate_ms2_evidence.ms2_present
            if candidate_ms2_evidence is not None
            else None
        ),
        nl_match=(
            candidate_ms2_evidence.nl_match
            if candidate_ms2_evidence is not None
            else None
        ),
        ms2_trace_strength=(
            candidate_ms2_evidence.trace.strength
            if candidate_ms2_evidence is not None
            else ""
        ),
        evidence_score=score.raw_score if score is not None else None,
        reason=score.reason if score is not None else "",
    )


def _candidate_signal_semantics(
    candidate: PeakCandidate,
    score: PeakCandidateScore | None,
    *,
    common: CommonEvidence,
    count_no_ms2_as_detected: bool,
) -> EvidenceDecisionSemantics:
    return decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=score.support_labels if score is not None else (),
            concern_labels=score.concern_labels if score is not None else (),
            proposal_sources=candidate.proposal_sources,
            quality_flags=tuple(str(flag) for flag in candidate.quality_flags),
            ms2_present=common.ms2_present,
            nl_match=common.nl_match,
            raw_score=score.raw_score if score is not None else None,
            cap_labels=score.cap_labels if score is not None else (),
            reason=score.reason if score is not None else "",
            count_no_ms2_as_detected=count_no_ms2_as_detected,
        )
    )


def _format_float(value: float, *, digits: int = 5) -> str:
    return f"{value:.{digits}f}"


def _join(values: tuple[str, ...]) -> str:
    return ";".join(values)
