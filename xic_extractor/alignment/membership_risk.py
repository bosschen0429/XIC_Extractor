"""Measured alternatives for an accepted member or Backfill cell."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
    from xic_extractor.alignment.sample_rt_calibration import RtEstimate

OwnerFacts = tuple[str, float, float]
OwnerGroup = tuple[OwnerFacts, ...]
RiskOwner = tuple[str, float, float, float, float, str]
"""An owner as a risk names it: its facts (sample, m/z, apex RT), then its
selected signal's start and end RT and its physical peak key, so two peaks
that share the facts stay apart."""
RiskGroup = tuple[RiskOwner, ...]
RiskPartition = tuple[RiskGroup, ...]


def measured_members(owners: Iterable[SampleLocalMS1Owner]) -> OwnerGroup:
    return tuple(
        sorted(
            (owner.peak.sample_key, owner.peak.mz, owner.peak.rt_apex_min)
            for owner in owners
        )
    )


def risk_members(owners: Iterable[SampleLocalMS1Owner]) -> RiskGroup:
    return tuple(
        sorted(
            (
                owner.peak.sample_key,
                owner.peak.mz,
                owner.peak.rt_apex_min,
                owner.peak.rt[0],
                owner.peak.rt[-1],
                owner.peak.physical_peak_key,
            )
            for owner in owners
        )
    )


@dataclass(frozen=True, slots=True)
class AcceptedMembershipRisk:
    status: str
    phase: str
    selected_owners: RiskGroup
    alternative_partition: RiskPartition | None
    equivalent_alternatives: tuple[RiskPartition, ...]
    rt_basis: str
    risk_flags: tuple[str, ...]
    rt_estimate: RtEstimate | None = None
