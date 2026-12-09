"""Collapse repeated strict DDA scans into one chromatographic support event.

The CID-NL owner composes already validated scan-to-peak relations. Multiple
scans inside one physical MS1 peak remain distinct scan evidence but count as
one chromatographic support event. This module grants no hypothesis selection
or product authority.
"""

from __future__ import annotations

from xic_extractor.peak_detection.cid_nl_chromatographic_support_models import (
    CidNlChromatographicSupport,
    DdaCidNlScanSupportMember,
    _member_sort_key,
)
from xic_extractor.peak_detection.cid_nl_peak_support import (
    DdaCidNlPeakSupport,
)
from xic_extractor.samples.metadata import SampleMetadata


def compose_cid_nl_chromatographic_support(
    *,
    sample: SampleMetadata,
    scan_support_refs: tuple[DdaCidNlPeakSupport, ...],
    composite: bool = False,
) -> CidNlChromatographicSupport:
    """Compose repeated strict scan support into one physical-peak event."""

    members = tuple(
        sorted(
            (
                DdaCidNlScanSupportMember(
                    support=support,
                    configured_neutral_loss_da=(
                        support.configured_neutral_loss_da if composite else None
                    ),
                )
                for support in scan_support_refs
            ),
            key=_member_sort_key,
        )
    )
    first = members[0].support
    return CidNlChromatographicSupport(
        sample_key=sample.sample_name,
        peak_observation=first.peak_observation,
        candidate_peaks=first.candidate_peaks,
        policy=first.policy,
        scan_supports=members,
    )


__all__ = [
    "CidNlChromatographicSupport",
    "DdaCidNlScanSupportMember",
    "compose_cid_nl_chromatographic_support",
]
