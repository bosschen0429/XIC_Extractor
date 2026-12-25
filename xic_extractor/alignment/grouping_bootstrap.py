"""Build the initial CID-NL grouping population and its physical bindings."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast, final

from xic_extractor.alignment.band_grouping import group_peak_bands
from xic_extractor.alignment.companion_ions import CompanionIon
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
    _hypothesis_from_owner_group,
)
from xic_extractor.alignment.hypothesis_owner_adapter import (
    compose_peak_hypotheses_from_assessment_universe,
    owner_from_cid_nl_assessment_support,
    owner_from_ms1_observation_hypothesis,
)
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.rt_anchors import (
    places_sample_on_rt_frame,
    reaches_ordinary_anchor_quorum,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.cid_nl_method_subject import (
    cid_nl_method_subject_resolver_interval,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    HYPOTHESIS_METHOD_DDA_CID_NL,
    MeasuredPeakHypothesis,
)
from xic_extractor.samples.metadata import SampleMetadata


class GroupingBootstrapError(ValueError):
    """Raised when assessment support cannot close the initial population."""


@final
@dataclass(frozen=True, slots=True)
class InitialGroupingScope:
    """Exact initial groups with the m/z and RT bounds of their evidence."""

    mz_interval: tuple[float, float]
    rt_interval: tuple[float, float]
    groups: tuple[CrossSamplePeakGroupHypothesis, ...]
    link_candidates: tuple[tuple[str, float, float], ...] = ()
    """(sample stem, m/z, apex RT) of peaks only the Backfill standard accepts."""
    companion_ions: tuple[CompanionIon, ...] = ()
    """Ions eluting with these peaks, read before the final grouping."""

    def __post_init__(self) -> None:
        for name in ("mz_interval", "rt_interval"):
            lower, upper = getattr(self, name)
            object.__setattr__(self, name, (float(lower) or 0.0, float(upper) or 0.0))
        object.__setattr__(
            self,
            "groups",
            tuple(sorted(self.groups, key=lambda group: group.group_hypothesis_id)),
        )


def bootstrap_cid_nl_initial_population(
    *,
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
    alignment_config: AlignmentConfig,
    rt_frame: SampleRtFrame,
    retained_hypotheses_by_assessment: Mapping[
        CidNlMethodAssessment, tuple[MeasuredPeakHypothesis, ...]
    ]
    | None = None,
) -> tuple[
    InitialGroupingScope,
    SampleRtFrame,
]:
    """Build initial groups and their physical candidate bindings.

    Initial groups are inferred only where their anchors can calibrate: a
    workset short of the anchor quorum calibrates nothing.
    Otherwise every owner is its own group and only final grouping, which
    links peaks on the frozen frame, assigns rows.
    """

    if not sample_assessments:
        raise GroupingBootstrapError("sample_assessments must not be empty")

    hypotheses_by_sample: dict[str, tuple[MeasuredPeakHypothesis, ...]] = {}
    assessment_by_hypothesis: dict[str, CidNlMethodAssessment] = {}
    sample_by_id: dict[str, SampleMetadata] = {}
    owners: list[SampleLocalMS1Owner] = []
    anchor_samples: set[str] = set()
    retained_by_assessment = retained_hypotheses_by_assessment or {}
    for sample, assessment in sample_assessments:
        sample_id = sample.sample_name
        retained_hypotheses = retained_by_assessment.get(assessment, ())
        hypotheses = (
            tuple(sorted(retained_hypotheses, key=lambda item: item.hypothesis_id))
            if retained_hypotheses
            else compose_peak_hypotheses_from_assessment_universe(
                assessment=assessment,
            )
        )
        existing = hypotheses_by_sample.get(sample_id, ())
        known = {hypothesis.hypothesis_id for hypothesis in existing}
        hypotheses_by_sample[sample_id] = existing + tuple(
            hypothesis
            for hypothesis in hypotheses
            if hypothesis.hypothesis_id not in known
        )
        for hypothesis in hypotheses:
            assessment_by_hypothesis.setdefault(hypothesis.hypothesis_id, assessment)
        sample_by_id[sample_id] = sample
    for sample_id in sorted(hypotheses_by_sample):
        sample = sample_by_id[sample_id]
        hypotheses = hypotheses_by_sample[sample_id]
        for hypothesis in hypotheses:
            assessment = assessment_by_hypothesis[hypothesis.hypothesis_id]
            if hypothesis.method == HYPOTHESIS_METHOD_DDA_CID_NL:
                owner = owner_from_cid_nl_assessment_support(
                    sample=sample,
                    assessment=assessment,
                    hypothesis=hypothesis,
                )
                owners.append(owner)
                if places_sample_on_rt_frame(owner):
                    anchor_samples.add(owner.sample_stem)
            else:
                owners.append(
                    owner_from_ms1_observation_hypothesis(
                        sample=sample,
                        hypothesis=hypothesis,
                        assessment=assessment,
                    )
                )
    searched_no_observation = not owners and all(
        assessment.method_subject.target is not None
        and assessment.technical_state == "evaluated"
        and assessment.evaluation_receipt.acquisition_supported
        and assessment.evaluation_receipt.search_completed
        and not assessment.candidate_peaks
        for _, assessment in sample_assessments
    )
    if not owners and not searched_no_observation:
        raise GroupingBootstrapError("bootstrap assessments have no peak observations")
    rt_frame = rt_frame.bind_owners(tuple(owners))
    if reaches_ordinary_anchor_quorum(anchor_samples, rt_frame):
        provisional_groups = group_peak_bands(
            owners,
            config=alignment_config,
            rt_frame=rt_frame,
            stage="bootstrap",
        )
    else:
        provisional_groups = tuple(
            _hypothesis_from_owner_group(
                (owner,), disposition="provisional", evidence="ungrouped"
            )
            for owner in owners
        )
    hypotheses = tuple(
        hypothesis
        for sample_id in sorted(hypotheses_by_sample)
        for hypothesis in hypotheses_by_sample[sample_id]
    )
    method_subjects = {
        assessment.method_subject.method_subject_id: assessment.method_subject
        for _, assessment in sample_assessments
    }
    method_subject_intervals = tuple(
        cid_nl_method_subject_resolver_interval(subject)
        for subject in method_subjects.values()
    )
    mz_interval = (
        min(interval[0] for interval in method_subject_intervals),
        max(interval[1] for interval in method_subject_intervals),
    )
    rt_interval = (
        min(hypothesis.peak.rt_left_min for hypothesis in hypotheses)
        if hypotheses
        else min(
            cast(float, assessment.evaluation_receipt.query_rt_min)
            for _, assessment in sample_assessments
        ),
        max(hypothesis.peak.rt_right_min for hypothesis in hypotheses)
        if hypotheses
        else max(
            cast(float, assessment.evaluation_receipt.query_rt_max)
            for _, assessment in sample_assessments
        ),
    )
    return InitialGroupingScope(mz_interval, rt_interval, provisional_groups), rt_frame
