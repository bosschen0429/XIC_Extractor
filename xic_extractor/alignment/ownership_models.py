from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from xic_extractor.alignment.cross_sample.identity_models import (
    CrossSampleGroupMemberSubject,
)
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.ms1_shape_identity import LocalPeakShape
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.peak_detection.physical_peak_evaluation import (
    measure_joined_peak_segments,
)
from xic_extractor.peak_detection.same_mass_neighbours import (
    Neighbours,
    evaluated_neighbours,
)

MS1_OBSERVATION_ASSIGNMENT = "ms1_observation_hypothesis"


@dataclass(frozen=True)
class IdentityEvent:
    candidate_id: str
    sample_stem: str
    raw_file: str
    neutral_loss_tag: str
    precursor_mz: float
    product_mz: float
    observed_neutral_loss_da: float
    evidence_score: int
    source_scans: tuple[tuple[int, float], ...] = ()


@dataclass(frozen=True)
class SampleLocalMS1Owner:
    hypothesis: MeasuredPeakHypothesis
    sample_stem: str
    raw_file: str
    primary_identity_event: IdentityEvent | None
    supporting_events: tuple[IdentityEvent, ...]
    assignment_reason: str
    quantification_eligible: bool = True
    quantification_exclusion_reason: str = ""
    assessment: CidNlMethodAssessment | None = None
    peak_shape: LocalPeakShape | None = None
    same_mass_neighbours: Neighbours | None = None
    """The other peaks of this mass in the peak's own XIC; read from its
    physical evaluation when not given, None where it has none."""

    joined_lobes: tuple[PeakObservation, ...] = ()
    """Other measured lobes in this sample member, not a row-wide envelope."""

    @property
    def measured_peaks(self) -> tuple[PeakObservation, ...]:
        return (self.peak, *self.joined_lobes)

    @cached_property
    def selected_integration(self) -> IntegrationResult | None:
        if not self.joined_lobes:
            return self.peak.integration
        evaluation = self.peak.physical_evaluation
        if evaluation is None:
            return None
        return measure_joined_peak_segments(
            evaluation,
            tuple((p.rt_left_min, p.rt_right_min) for p in self.joined_lobes),
        )

    def __post_init__(self) -> None:
        peak = self.peak
        if self.same_mass_neighbours is None:
            object.__setattr__(
                self,
                "same_mass_neighbours",
                evaluated_neighbours(peak.physical_evaluation),
            )
        if peak.integration is None or not (
            peak.rt_left_min < peak.rt_apex_min < peak.rt_right_min
        ):
            object.__setattr__(self, "quantification_eligible", False)
            if not self.quantification_exclusion_reason:
                object.__setattr__(
                    self,
                    "quantification_exclusion_reason",
                    "unresolved_component_area"
                    if peak.integration is None
                    else "owner_apex_on_integration_boundary",
                )

    @property
    def owner_id(self) -> str:
        return self.hypothesis.hypothesis_id

    @property
    def peak(self) -> PeakObservation:
        return self.hypothesis.peak

    @property
    def cross_sample_member_subject(self) -> CrossSampleGroupMemberSubject:
        return CrossSampleGroupMemberSubject(
            sample_key=self.peak.sample_key,
            subject_kind="peak_hypothesis",
            subject_id=self.owner_id,
            physical_peaks=tuple(p.physical_identity for p in self.measured_peaks),
        )

    @property
    def cid_nl_composite_assessment(self) -> CidNlMethodAssessment | None:
        if (
            self.assessment is not None
            and self.primary_identity_event is not None
            and self.assessment.method_subject.composition is not None
        ):
            return self.assessment
        return None

    @property
    def neutral_loss_tag(self) -> str:
        if self.primary_identity_event is None:
            return ""
        return self.primary_identity_event.neutral_loss_tag
