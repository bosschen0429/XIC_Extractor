"""CID-NL cell-group context and shared immutable owner facts."""

from __future__ import annotations

from dataclasses import dataclass, field

from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.alignment.ms2_grouping import has_ms2_activation_support
from xic_extractor.alignment.rt_frame import RtFrame
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.peak_detection.ms2_method_subject import (
    Ms2MethodSubject,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    HYPOTHESIS_METHOD_DDA_MS2,
    MeasuredPeakHypothesis,
)
from xic_extractor.samples.metadata import SampleMetadata


def ms2_group_search_subject(
    group: CrossSamplePeakGroupHypothesis,
) -> Ms2MethodSubject:
    """The one subject that Backfill searches and every cell of the group reads.

    It comes from the owners with direct CID-NL support, so a bridging MS1
    owner from another channel cannot redirect the group's cells to a subject
    Backfill never searched; a group without direct support uses its owners'
    subjects. The closest precursor to the group centre wins.
    """
    subjects = [
        (owner.assessment.method_subject, has_ms2_activation_support(owner))
        for owner in group.owners
        if owner.assessment is not None
    ]
    center = group.group_center_mz
    return min(
        {subject for subject, direct in subjects if direct}
        or {subject for subject, _ in subjects},
        key=lambda subject: (
            abs(subject.precursor_mz - center) / max(abs(center), 1e-12),
            subject.method_subject_id,
        ),
    )


@dataclass(frozen=True, slots=True)
class Ms2CellGroupSupport:
    """One exact SUPPORT closure that owns membership in a provisional group."""

    sample: SampleMetadata
    assessment: Ms2MethodAssessment
    hypothesis: MeasuredPeakHypothesis


@dataclass(frozen=True, slots=True)
class Ms2CellGroupContext:
    """Method-subject proof for one group and every SUPPORT owner that formed it."""

    group: CrossSamplePeakGroupHypothesis
    supports: tuple[Ms2CellGroupSupport, ...]
    config: AlignmentConfig
    rt_frame: RtFrame
    sample_universe: frozenset[str] | None = None
    _method_subject: Ms2MethodSubject = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_method_subject", ms2_group_search_subject(self.group)
        )

    @property
    def direct_supports(self) -> tuple[Ms2CellGroupSupport, ...]:
        return tuple(
            support
            for support in self.supports
            if support.hypothesis.method == HYPOTHESIS_METHOD_DDA_MS2
        )

    @property
    def method_subject(self) -> Ms2MethodSubject:
        return self._method_subject

    @property
    def method_subject_id(self) -> str:
        return self.method_subject.method_subject_id
