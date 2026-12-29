from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

from xic_extractor.alignment.cross_sample.identity_models import (
    CrossSampleGroupMemberSubject,
)
from xic_extractor.peak_detection.ms1_shape_identity import (
    LocalPeakShape,
    prepare_local_peak_shape,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.peak_detection.ms2_method_subject import MeasuredTransition
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.peak_detection.same_mass_neighbours import (
    Neighbours,
    evaluated_neighbours,
)


@dataclass(frozen=True)
class IdentityEvent:
    candidate_id: str
    sample_stem: str
    raw_file: str
    criterion_tag: str
    transitions: tuple[MeasuredTransition, ...]


@dataclass(frozen=True)
class SampleLocalMS1Owner:
    hypothesis: MeasuredPeakHypothesis
    sample_stem: str
    raw_file: str
    primary_identity_event: IdentityEvent | None
    quantification_eligible: bool = True
    quantification_exclusion_reason: str = ""
    assessment: Ms2MethodAssessment | None = None
    same_mass_neighbours: Neighbours | None = None
    """The other peaks of this mass in the peak's own XIC; read from its
    physical evaluation when not given, None where it has none."""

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

    @cached_property
    def peak_shape(self) -> LocalPeakShape | None:
        """Only Backfill comparisons need an apex-relative shape."""
        peak = self.peak
        if peak.integration is None:
            return None
        return prepare_local_peak_shape(
            peak.rt, peak.intensity, apex_rt_min=peak.rt_apex_min
        )

    @property
    def owner_id(self) -> str:
        return self.hypothesis.hypothesis_id

    @property
    def peak(self) -> PeakObservation:
        return self.hypothesis.peak

    @property
    def cross_sample_member_subject(self) -> CrossSampleGroupMemberSubject:
        selected = (
            self.assessment.quantifier_for(self.hypothesis.group)
            if self.assessment is not None
            else self.hypothesis.group.reference
        )
        return CrossSampleGroupMemberSubject(
            quantitative_peak=selected.physical_identity
            if selected is not None
            else None,
            sample_key=self.peak.sample_key,
            subject_kind="peak_hypothesis",
            subject_id=self.owner_id,
            physical_peaks=tuple(
                p.physical_identity for _, p in self.hypothesis.group.members
            ),
        )

    @property
    def ms2_composite_assessment(self) -> Ms2MethodAssessment | None:
        if (
            self.assessment is not None
            and self.primary_identity_event is not None
            and self.assessment.method_subject.specificity.single is None
        ):
            return self.assessment
        return None

    @property
    def criterion_tag(self) -> str:
        if self.primary_identity_event is None:
            return ""
        return self.primary_identity_event.criterion_tag


def masses_by_role(owners: Sequence[SampleLocalMS1Owner]) -> dict[str, list[float]]:
    masses: dict[str, list[float]] = {}
    for owner in owners:
        for label, peak in owner.hypothesis.group.members:
            masses.setdefault(label, []).append(peak.mz)
    return masses


def coordinate_masses(owners: Sequence[SampleLocalMS1Owner]) -> list[float]:
    """Use a single measured role even when some members lack the reference."""
    masses = masses_by_role(owners)
    reference = owners[0].hypothesis.group.reference_label
    return masses.get(reference) or max(masses.values(), key=len)
