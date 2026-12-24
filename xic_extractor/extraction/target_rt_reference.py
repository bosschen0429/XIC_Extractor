"""Place a Target in one sample from its settings and that sample's ISTDs."""

from __future__ import annotations

from xic_extractor.configuration.models import Target
from xic_extractor.peak_detection.peak_location import (
    PeakLocation,
    TargetRtBasis,
    TargetRtReference,
)


def target_rt_reference(
    target: Target,
    *,
    paired_target: Target | None = None,
    paired_istd_rt_min: float | None = None,
    sample_drift_min: float | None = None,
) -> TargetRtReference:
    """Transfer credible current-sample ISTD drift, retaining the method offset.

    Targets and isotope relationships remain method knowledge. This reference
    neither learns chemistry from another batch nor authorizes a peak identity.
    Missing pairs use the existing sample drift, not another sample's prediction.
    """
    configured = target.configured_rt_min
    basis: TargetRtBasis
    if (
        not target.is_istd
        and target.istd_pair
        and paired_target is not None
        and paired_istd_rt_min is not None
    ):
        expected = configured + paired_istd_rt_min - paired_target.configured_rt_min
        basis = "paired_istd"
    else:
        paired_istd_rt_min = None
        expected = configured + (sample_drift_min or 0.0)
        basis = "configured" if sample_drift_min is None else "sample_drift"
    return TargetRtReference(
        configured, PeakLocation(expected, basis), paired_istd_rt_min
    )


def configured_offset_min(target: Target, paired_target: Target) -> float:
    """The method's RT difference between a Target and its paired ISTD."""
    return target.configured_rt_min - paired_target.configured_rt_min
