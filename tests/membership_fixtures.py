"""In-memory CID-NL peak owners for membership tests; no RAW or runtime setup."""

from collections.abc import Sequence
from dataclasses import replace

from tests.owner_peak_fixtures import measured_peak
from xic_extractor.alignment.ownership_models import (
    IdentityEvent,
    SampleLocalMS1Owner,
)
from xic_extractor.alignment.rt_anchors import RtAnchorObservation
from xic_extractor.mass_accuracy import within_ppm
from xic_extractor.peak_detection.cid_nl_method_subject import (
    CidNlMethodSubject,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.peak_detection.same_mass_neighbours import (
    NEIGHBOUR_WINDOW_MIN,
    SAME_PEAK_MIN,
)


def cid_nl_owner(
    sample: str,
    name: str,
    *,
    precursor_mz: float = 500.0,
    apex_rt: float = 10.0,
    evidence_score: int = 80,
    supporting_events: tuple[IdentityEvent, ...] = (),
) -> SampleLocalMS1Owner:
    """One MS1 peak with a primary DNA_dR event; RT values are in minutes.

    Defaults provide two seed events at score 80, not measured chemical truth.
    Cases testing admission or weak support override those evidence inputs.
    """
    event = IdentityEvent(
        candidate_id=f"{sample}-{name}-primary",
        sample_stem=sample,
        raw_file=f"{sample}.raw",
        neutral_loss_tag="DNA_dR",
        precursor_mz=precursor_mz,
        product_mz=precursor_mz - 116.0474,
        observed_neutral_loss_da=116.0474,
        evidence_score=evidence_score,
    )
    return SampleLocalMS1Owner(
        hypothesis=MeasuredPeakHypothesis(
            f"OWN-{sample}-{name}",
            "dda_cid_nl",
            measured_peak(
                sample_key=sample,
                mz=precursor_mz,
                apex_rt=apex_rt,
                start_rt=apex_rt - 0.05,
                end_rt=apex_rt + 0.05,
                area=1_000.0,
                height=100.0,
            ),
        ),
        sample_stem=sample,
        raw_file=f"{sample}.raw",
        primary_identity_event=event,
        supporting_events=supporting_events,
        assignment_reason="same_apex_window",
    )


def in_own_xics(
    owners: Sequence[SampleLocalMS1Owner],
    weaker: Sequence[tuple[str, float, float]] = (),
    *,
    weaker_ratio: float = 0.5,
) -> tuple[SampleLocalMS1Owner, ...]:
    """Give each owner the same-mass neighbours its own XIC would show.

    Its XIC holds the other owners of its sample and mass as tall as itself,
    and the ``weaker`` (sample, m/z, RT) peaks at ``weaker_ratio``.
    """
    peaks = [(o.sample_stem, o.peak.mz, o.peak.rt_apex_min, 1.0) for o in owners] + [
        (stem, mz, rt, weaker_ratio) for stem, mz, rt in weaker
    ]
    return tuple(
        replace(
            owner,
            same_mass_neighbours=tuple(
                sorted(
                    (offset, ratio)
                    for stem, mz, rt, ratio in peaks
                    if stem == owner.sample_stem
                    and within_ppm(mz, owner.peak.mz, 10.0)
                    and SAME_PEAK_MIN
                    < abs(offset := rt - owner.peak.rt_apex_min)
                    <= NEIGHBOUR_WINDOW_MIN
                )
            ),
        )
        for owner in owners
    )


def subject_anchor(
    subject: CidNlMethodSubject,
    sample_stem: str,
    owner_id: str,
    rt_min: float,
    bootstrap_group_id: str | None,
) -> RtAnchorObservation:
    """An anchor observation measured in ``subject``'s method channel."""
    return RtAnchorObservation(
        subject.method_subject_id,
        subject.precursor_mz,
        subject.neutral_loss_da,
        sample_stem,
        owner_id,
        rt_min,
        bootstrap_group_id,
    )
