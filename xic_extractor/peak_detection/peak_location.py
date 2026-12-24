"""Where a peak is expected, and what that expectation rests on."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

TargetRtBasis = Literal["configured", "sample_drift", "paired_istd"]


@dataclass(frozen=True, slots=True)
class PeakLocation:
    query_rt: float
    basis: str
    observed: bool = False

    @property
    def observed_rt(self) -> float | None:
        """A forecast alone does not establish a different observed peak."""
        return self.query_rt if self.observed else None


@dataclass(frozen=True, slots=True)
class TargetRtReference:
    """Where one Target is expected in one sample.

    A prior for where to look and how to rank, not an acceptance window and not
    evidence that a peak exists there.
    """

    configured_rt_min: float
    location: PeakLocation
    paired_istd_rt_min: float | None = None
    """Measured RT of this sample's credible paired ISTD, never the Target's own."""

    @property
    def batch_rt_min(self) -> float:
        """The position whose offsets are comparable between samples.

        Without a paired ISTD the batch estimates the sample's displacement from
        its peers, so the configured RT must not already include sample drift.
        """
        if self.paired_istd_rt_min is None:
            return self.configured_rt_min
        return self.location.query_rt
