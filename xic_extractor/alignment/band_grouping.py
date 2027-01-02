"""Use injection-ordered bands for bootstrap, shift voting, and final rows."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Literal

from xic_extractor.alignment.co_moving_ions import CoMovingLines
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    BandInference,
    CrossSamplePeakGroupHypothesis,
    _hypothesis_from_owner_group,
)
from xic_extractor.alignment.divided_bands import rejoin_divided_bands
from xic_extractor.alignment.injection_order_trend import ROW_MIN_SAMPLES
from xic_extractor.alignment.membership_risk import (
    AcceptedMembershipRisk,
    OwnerGroup,
    RiskGroup,
    measured_members,
    risk_members,
)
from xic_extractor.alignment.ms2_grouping import (
    MIN_ESTABLISHING_PEAKS,
    has_direct_support,
    ms2_pair_failures,
)
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.peak_band_linking import (
    MAX_BAND_PRECURSOR_SPAN_PPM,
    MAX_BOOTSTRAP_RT_STEP_MIN,
    LinkedPeakBand,
    band_extension_distance,
    competing_band_members,
    fit_band_drift,
    join_bands_across_gaps,
    link_peak_bands,
    link_with_band_drift,
)
from xic_extractor.alignment.rt_drift import BandDrift
from xic_extractor.alignment.rt_frame import RtFrame
from xic_extractor.alignment.same_mass_elution_order import keep_bands_in_place
from xic_extractor.mass_accuracy import within_ppm


def group_peak_bands(
    owners: Sequence[SampleLocalMS1Owner],
    *,
    config: AlignmentConfig,
    rt_frame: RtFrame,
    stage: Literal["bootstrap", "final", "vote", "targeted"] = "final",
    known_identity_bindings: Sequence[tuple[str, str]] = (),
    link_candidates: Sequence[tuple[str, float, float]] = (),
    join_segments: bool = True,
    co_moving: CoMovingLines | None = None,
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    """Bind independently known identities and link the remaining measured peaks.

    ``link_candidates`` are (sample, m/z, measured apex RT) of weaker peaks of
    these ions; only the final rows read them, to connect bands or distinguish
    two bands that appear to follow the same reference or weak line.
    Without ``join_segments`` the final rows are the linked bands themselves:
    nothing joins two of them.
    ``co_moving`` are ions of other masses; those that move with a band measure
    its drift, and the model answers for a band without them.
    """
    labels = dict((*rt_frame.known_identity_bindings, *known_identity_bindings))
    precursor_ppm = min(config.precursor_mz_tolerance_ppm, MAX_BAND_PRECURSOR_SPAN_PPM)
    known: dict[str, list[SampleLocalMS1Owner]] = defaultdict(list)
    ordinary = []
    for owner in owners:
        if owner.peak.integration is None:
            continue
        label = labels.get(owner.owner_id)
        if label is None:
            ordinary.append(owner)
        else:
            known[label].append(owner)
    points = tuple(
        (
            owner,
            rt_frame.bootstrap_rt_min(owner.sample_stem, owner.peak.rt_apex_min)
            if stage == "bootstrap"
            else rt_frame.linking_rt_min(owner),
        )
        for owner in ordinary
    )
    injections = rt_frame.injections
    drift = rt_frame.drift_model
    lookup = drift.batch_state_lookup() if drift is not None else None
    rt_by_owner = {owner.owner_id: rt for owner, rt in points}

    def fit_drift(band: Sequence[SampleLocalMS1Owner]) -> BandDrift | None:
        if drift is None or not drift.anchors or lookup is None:
            return None
        modeled = fit_band_drift(
            band, rt_by_owner, drift=drift, batch_state_lookup=lookup
        )
        if co_moving is None:
            return modeled
        return co_moving.band_drift(band, rt_by_owner, modeled) or modeled

    def rejoined(bands: tuple[LinkedPeakBand, ...]) -> tuple[LinkedPeakBand, ...]:
        return rejoin_divided_bands(
            bands,
            points,
            injections=injections,
            has_direct_support=has_direct_support,
            fit=fit_drift,
            precursor_ppm=precursor_ppm,
        )

    def in_place(bands: tuple[LinkedPeakBand, ...]) -> tuple[LinkedPeakBand, ...]:
        """Every peak in its band's place, and the lines this lets rejoin.

        A companion's peak in one part of a divided line keeps the parts apart
        until it is back in its own band.
        """
        while True:
            placed = keep_bands_in_place(
                bands,
                injections=injections,
                has_direct_support=has_direct_support,
                precursor_ppm=precursor_ppm,
            )
            if not join_segments or (joined := rejoined(placed)) == placed:
                return placed
            bands = joined

    if stage == "bootstrap":
        bands = tuple(
            LinkedPeakBand(members)
            for members in link_peak_bands(
                points,
                injections=injections,
                precursor_ppm=precursor_ppm,
                max_rt_step_min=MAX_BOOTSTRAP_RT_STEP_MIN,
            )
        )
    else:
        bands = link_with_band_drift(
            points,
            injections=injections,
            fit=fit_drift,
            has_direct_support=has_direct_support,
            precursor_ppm=precursor_ppm,
            unite_seeds=stage == "final",
        )
        if stage == "final" and join_segments:
            bands = join_bands_across_gaps(
                bands,
                points,
                candidates=tuple(
                    (stem, rt_frame.apex_linking_rt_min(stem, rt), mz)
                    for stem, mz, rt in link_candidates
                ),
                injections=injections,
                has_direct_support=has_direct_support,
                precursor_ppm=precursor_ppm,
            )
            bands = rejoined(bands)
        if stage == "final":
            bands = in_place(bands)
    groups = []
    for label, members in sorted(known.items()):
        mzs = [owner.peak.mz for owner in members]
        if not within_ppm(max(mzs), min(mzs), precursor_ppm) or any(
            ms2_pair_failures(left, right, config)[0] is not None
            for left, right in zip(members, members[1:], strict=False)
        ):
            bands += tuple(LinkedPeakBand((owner,)) for owner in members)
        else:
            groups.append(_group(LinkedPeakBand(tuple(members)), label=label))

    competing_extensions: dict[str, tuple[tuple[float, OwnerGroup], RiskGroup]] = {}
    established_bands = tuple(
        band
        for band in bands
        if stage == "final"
        and sum(has_direct_support(o) for o in band.members) >= MIN_ESTABLISHING_PEAKS
    )
    planes = {}
    for band in established_bands:
        plane = points
        if band.drift is not None:
            offsets = band.drift.offsets
            fit_places_every_member = all(
                owner.sample_stem in offsets for owner in band.members
            )
            if fit_places_every_member:
                plane = tuple(
                    (owner, rt - offsets[owner.sample_stem])
                    for owner, rt in points
                    if owner.sample_stem in offsets
                )
        planes[id(band)] = plane
        member_ids = {member.owner_id for member in band.members}
        band_points = tuple(point for point in plane if point[0].owner_id in member_ids)
        member_samples = {owner.sample_stem for owner in band.members}
        for candidate, rt in plane:
            if candidate.sample_stem in member_samples:
                continue
            distance = band_extension_distance(
                band_points,
                (candidate, rt),
                injections=injections,
                precursor_ppm=precursor_ppm,
            )
            if distance is not None:
                key = (distance, measured_members((*band.members, candidate)))
                old = competing_extensions.get(candidate.owner_id)
                if old is None or key < old[0]:
                    competing_extensions[candidate.owner_id] = (
                        key,
                        risk_members((*band.members, candidate)),
                    )

    for band in bands:
        risks: tuple[tuple[str, AcceptedMembershipRisk], ...] = ()
        if (competition_points := planes.get(id(band))) is not None:
            risks = _competition_risks(
                band,
                competing_band_members(
                    band.members,
                    competition_points,
                    injections=injections,
                    has_direct_support=has_direct_support,
                    precursor_ppm=precursor_ppm,
                ),
                competing_extensions,
            )
        groups.append(_group(band, risks=risks))
    groups.extend(
        _hypothesis_from_owner_group(
            (owner,), disposition="provisional", evidence="unresolved_peak"
        )
        for owner in owners
        if owner.peak.integration is None
    )
    return tuple(groups)


def _group(
    band: LinkedPeakBand,
    *,
    label: str | None = None,
    risks: tuple[tuple[str, AcceptedMembershipRisk], ...] = (),
) -> CrossSamplePeakGroupHypothesis:
    members = tuple(sorted(band.members, key=lambda owner: owner.sample_stem))
    established = (
        sum(has_direct_support(owner) for owner in members) >= MIN_ESTABLISHING_PEAKS
    )
    return _hypothesis_from_owner_group(
        members,
        disposition="established" if established else "provisional",
        evidence="known_identity" if label is not None else "peak_band",
        inference_basis=BandInference(label, band.drift, band.same_mass_place),
        member_risks=risks,
    )


def _competition_risks(
    band: LinkedPeakBand,
    competitors: Sequence[tuple[SampleLocalMS1Owner, SampleLocalMS1Owner]],
    extensions: Mapping[str, tuple[tuple[float, OwnerGroup], RiskGroup]],
) -> tuple[tuple[str, AcceptedMembershipRisk], ...]:
    selected = risk_members(band.members)
    by_member: dict[str, list[SampleLocalMS1Owner]] = defaultdict(list)
    for member, rival in competitors:
        by_member[member.owner_id].append(rival)
    result = []
    for member in band.members:
        if (extension := extensions.get(member.owner_id)) is not None:
            alternative = (extension[1],)
        elif member.owner_id in by_member:
            peers = tuple(owner for owner in band.members if owner is not member)
            alternative = (risk_members((*peers, by_member[member.owner_id][0])),)
        else:
            continue
        result.append(
            (
                member.owner_id,
                AcceptedMembershipRisk(
                    status="accepted",
                    phase="initial",
                    selected_owners=selected,
                    alternative_partition=alternative,
                    equivalent_alternatives=(),
                    rt_basis="band_drift"
                    if band.drift is not None
                    else "calibrated_band",
                    risk_flags=("accepted_competition",),
                ),
            )
        )
    return tuple(result)


def band_shift_rows(
    owners: Sequence[SampleLocalMS1Owner],
    *,
    config: AlignmentConfig,
    rt_frame: RtFrame,
) -> tuple[dict[str, float], ...]:
    """Only a band of at least twenty direct peaks can vote on M.

    A peak placed by the early-segment shift is a prediction, not a measured
    coordinate, so it does not vote.
    """
    direct = tuple(
        owner
        for owner in owners
        if has_direct_support(owner)
        and rt_frame.links_at_measured_rt(owner.sample_stem, owner.peak.rt_apex_min)
    )
    if len(direct) < ROW_MIN_SAMPLES:
        return ()
    return tuple(
        {owner.sample_stem: rt_frame.linking_rt_min(owner) for owner in group.owners}
        for group in group_peak_bands(
            direct, config=config, rt_frame=rt_frame, stage="vote"
        )
        if len(group.owners) >= ROW_MIN_SAMPLES
    )
