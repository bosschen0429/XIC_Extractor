"""CID-NL cell-group context and shared immutable owner facts."""

from __future__ import annotations

from dataclasses import dataclass, field

from xic_extractor.alignment.cid_nl_grouping import has_cid_nl_activation_support
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.alignment.rt_frame import RtFrame
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.cid_nl_method_subject import (
    CidNlMethodSubject,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    HYPOTHESIS_METHOD_DDA_CID_NL,
    MeasuredPeakHypothesis,
)
from xic_extractor.samples.metadata import SampleMetadata


class CellObservationContractError(ValueError):
    """Raised when one assessment cannot enter an existing group cell exactly."""


def cid_nl_group_search_subject(
    group: CrossSamplePeakGroupHypothesis,
) -> CidNlMethodSubject:
    """The one subject that Backfill searches and every cell of the group reads.

    It comes from the owners with direct CID-NL support, so a bridging MS1
    owner from another channel cannot redirect the group's cells to a subject
    Backfill never searched; a group without direct support uses its owners'
    subjects. The closest precursor to the group centre wins.
    """
    subjects = [
        (owner.assessment.method_subject, has_cid_nl_activation_support(owner))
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
class CidNlCellGroupSupport:
    """One exact SUPPORT closure that owns membership in a provisional group."""

    sample: SampleMetadata
    assessment: CidNlMethodAssessment
    hypothesis: MeasuredPeakHypothesis


@dataclass(frozen=True, slots=True)
class CidNlCellGroupContext:
    """Method-subject proof for one group and every SUPPORT owner that formed it."""

    group: CrossSamplePeakGroupHypothesis
    supports: tuple[CidNlCellGroupSupport, ...]
    config: AlignmentConfig
    rt_frame: RtFrame
    sample_universe: frozenset[str] | None = None
    _method_subject: CidNlMethodSubject = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_method_subject", cid_nl_group_search_subject(self.group)
        )

    @property
    def direct_supports(self) -> tuple[CidNlCellGroupSupport, ...]:
        return tuple(
            support
            for support in self.supports
            if support.hypothesis.method == HYPOTHESIS_METHOD_DDA_CID_NL
        )

    @property
    def method_subject(self) -> CidNlMethodSubject:
        return self._method_subject

    @property
    def method_subject_id(self) -> str:
        return self.method_subject.method_subject_id
