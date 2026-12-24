from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.peak_detection.evidence_facts import (
    decision_semantics_from_candidate_facts,
    projected_reason_from_candidate_facts,
)
from xic_extractor.peak_detection.evidence_semantics import (
    EvidenceDecisionSemantics,
)
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.models import (
    PeakDetectionResult,
)
from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment
from xic_extractor.peak_detection.traces import TraceGroup


@dataclass(frozen=True)
class EvidenceVector:
    """The decision a selected candidate's evidence supports."""

    decision_semantics: EvidenceDecisionSemantics
    projected_reason: str


@dataclass(frozen=True)
class PeakHypothesis:
    """One peak-picking candidate on a trace before capture binds a peak."""

    hypothesis_id: str
    target_label: str
    role: str
    istd_pair: str
    integration: IntegrationResult
    evidence: EvidenceVector


def hypothesis_audit_id(
    *,
    sample_name: str,
    target_label: str,
    candidate: PhysicalSegment,
) -> str:
    return "|".join(
        (
            sample_name,
            target_label,
            _format_float(candidate.apex_rt_min, digits=5),
            _format_float(candidate.left_rt_min, digits=5),
            _format_float(candidate.right_rt_min, digits=5),
        )
    )


def build_selected_peak_hypothesis(
    *,
    trace_group: TraceGroup,
    candidate: PhysicalSegment,
    peak_result: PeakDetectionResult,
    integration: IntegrationResult,
    count_no_ms2_as_detected: bool,
) -> PeakHypothesis:
    """Attach Targeted evidence to the measured selected peak."""
    facts = peak_result.evidence_facts
    if facts is None:
        raise ValueError("selected Targeted candidate must carry its evidence")
    semantics = decision_semantics_from_candidate_facts(
        facts, count_no_ms2_as_detected=count_no_ms2_as_detected
    )
    return PeakHypothesis(
        hypothesis_id=hypothesis_audit_id(
            sample_name=trace_group.sample_name,
            target_label=trace_group.context_id,
            candidate=candidate,
        ),
        target_label=trace_group.context_id,
        role=trace_group.role,
        istd_pair=trace_group.istd_pair,
        integration=integration,
        evidence=EvidenceVector(
            decision_semantics=semantics,
            projected_reason=projected_reason_from_candidate_facts(facts, semantics),
        ),
    )


def _format_float(value: float, *, digits: int = 5) -> str:
    return f"{value:.{digits}f}"
