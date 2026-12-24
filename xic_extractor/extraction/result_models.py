"""Targeted extraction result models shared by extraction, application and writers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from xic_extractor.evidence.targeted_identification import MethodCandidateEvidence
    from xic_extractor.extraction.targeted_peak_selection import (
        TargetedCandidateAssessment,
    )

from xic_extractor.evidence.neutral_loss import (
    CandidateMS2Evidence,
    MS2ProductEvidence,
)
from xic_extractor.output.messages import (
    DiagnosticRecord,
)
from xic_extractor.output.targeted_product_model import (
    TargetedProductProjection,
)
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlEvaluationReceipt,
    CidNlMethodRelations,
)
from xic_extractor.peak_detection.hypotheses import (
    IntegrationResult,
    PeakHypothesis,
)
from xic_extractor.peak_detection.models import PeakDetectionResult, PeakResult
from xic_extractor.peak_detection.observations import (
    PeakObservationGenerationProvenance,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    MeasuredPeakHypothesis,
)
from xic_extractor.peak_detection.peak_location import TargetRtReference
from xic_extractor.peak_detection.physical_peak_models import PhysicalPeakEvaluation
from xic_extractor.peak_detection.selection_decision import (
    PeakHypothesisSelectionDecision,
)
from xic_extractor.peak_detection.traces import Trace
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True)
class ExtractionResult:
    peak_result: PeakDetectionResult
    candidate_ms2_evidence: CandidateMS2Evidence | None = None
    target_label: str = ""
    role: str = ""
    istd_pair: str = ""
    reason: str = ""
    rt_reference: TargetRtReference | None = None
    quality_flags: tuple[str, ...] = ()
    selected_hypothesis: PeakHypothesis | None = None
    selection_decision: PeakHypothesisSelectionDecision | None = None
    measured_hypothesis: MeasuredPeakHypothesis | None = None
    acquisition_trace: Trace | None = None
    acquisition_observation_provenance: PeakObservationGenerationProvenance | None = (
        None
    )
    physical_evaluation: PhysicalPeakEvaluation | None = None
    candidate_physical_evaluations: tuple[PhysicalPeakEvaluation, ...] = ()
    candidate_apex_mz: tuple[float | None, ...] = ()
    cid_nl_products: tuple[MS2ProductEvidence, ...] = ()
    cid_nl_evaluation_receipt: CidNlEvaluationReceipt | None = None
    cid_nl_relations: CidNlMethodRelations | None = None
    cid_nl_candidate_evidence: tuple[CandidateMS2Evidence, ...] = ()
    selected_cid_nl_candidate_index: int | None = None
    targeted_product_projection: TargetedProductProjection | None = None
    targeted_candidate_assessment: TargetedCandidateAssessment | None = None
    context_admissible_candidate_indexes: tuple[int, ...] | None = None
    method_candidate_evidence: tuple[MethodCandidateEvidence, ...] = ()
    selected_method_candidate_index: int | None = None

    @property
    def selected_method_supported(self) -> bool:
        return any(
            item.candidate_index == self.selected_method_candidate_index
            and item.accepted
            for item in self.method_candidate_evidence
        )

    @property
    def peak(self) -> PeakResult | None:
        return self.peak_result.peak

    @property
    def selected_cid_nl_supported(self) -> bool:
        return (
            self.cid_nl_relations is not None
            and self.selected_cid_nl_candidate_index
            in self.cid_nl_relations.supported_candidate_indexes
        )

    @property
    def reported_apex_mz(self) -> float | None:
        """Measured m/z of the ion at the reported peak's apex, when it was read."""
        for evaluation, mz in zip(
            self.candidate_physical_evaluations, self.candidate_apex_mz, strict=False
        ):
            if evaluation is self.physical_evaluation:
                return mz
        return None

    @property
    def nl_token(self) -> str | None:
        evidence = self.candidate_ms2_evidence
        return evidence.to_token() if evidence is not None else None

    @property
    def _selected_integration(self) -> IntegrationResult | None:
        if self.measured_hypothesis is not None:
            return self.measured_hypothesis.peak.integration
        if self.selected_hypothesis is None:
            return None
        return self.selected_hypothesis.integration

    @property
    def reported_rt(self) -> float | None:
        """User-facing RT is the selected integration apex."""
        integration = self._selected_integration
        return None if integration is None else integration.rt_apex_min

    @property
    def reported_peak_area(self) -> float | None:
        integration = self._selected_integration
        return None if integration is None else integration.area_ms1_morphology

    @property
    def reported_peak_intensity(self) -> float | None:
        integration = self._selected_integration
        return None if integration is None else integration.height_raw

    @property
    def reported_smoothed_peak_intensity(self) -> float | None:
        """Reuse the selected peak owner's smoothed height without recomputation."""
        integration = self._selected_integration
        return None if integration is None else integration.height_smoothed

    @property
    def reported_peak_start(self) -> float | None:
        integration = self._selected_integration
        return None if integration is None else integration.rt_left_min

    @property
    def reported_peak_end(self) -> float | None:
        integration = self._selected_integration
        return None if integration is None else integration.rt_right_min

    @property
    def reported_peak_width(self) -> float | None:
        integration = self._selected_integration
        return None if integration is None else abs(integration.rt_width_min)


@dataclass
class FileResult:
    sample_name: str
    results: dict[str, ExtractionResult]
    group: str | None = None
    error: str | None = None
    sample_metadata: SampleMetadata | None = None


@dataclass
class RunOutput:
    file_results: list[FileResult]
    diagnostics: list[DiagnosticRecord]


@dataclass
class RawFileExtractionResult:
    raw_index: int
    sample_name: str
    file_result: FileResult
    diagnostics: list[DiagnosticRecord]
