"""A captured physical peak proposed by one method.

A measured hypothesis holds one owner-minted physical observation. For DDA
CID-NL, its key includes the supporting DDA scans. It selects no peak and
grants no product authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from xic_extractor.peak_detection.cid_nl_peak_support import (
    DdaCidNlPeakSupport,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
)
from xic_extractor.spectra.precursor_evidence import Ms2Match

HYPOTHESIS_METHOD_DDA_CID_NL = "dda_cid_nl"
HYPOTHESIS_METHOD_MS1_OBSERVATION = "ms1_physical_observation"


@dataclass(frozen=True)
class MeasuredPeakHypothesis:
    """One captured physical peak and the method that proposes it."""

    hypothesis_id: str
    method: str
    peak: PeakObservation
    matches: tuple[Ms2Match, ...] = field(default=(), compare=False, repr=False)


def compose_cid_nl_peak_hypothesis(
    *,
    peak_observation: PeakObservation,
    scan_support_refs: tuple[DdaCidNlPeakSupport, ...],
    composite: bool,
) -> MeasuredPeakHypothesis:
    """Compose one DDA CID-NL event on its captured physical peak."""
    scan_keys = sorted(
        (
            (
                support.dda_scan_number,
                support.criterion if composite else None,
            )
            for support in scan_support_refs
        ),
        key=lambda item: (item[0], item[1] or ("", 0.0)),
    )

    hypothesis_id = "|".join(
        (
            measured_hypothesis_key(HYPOTHESIS_METHOD_DDA_CID_NL, peak_observation),
            *(
                f"{number}:{mass!r}"
                for number, criterion in scan_keys
                for mass in [
                    criterion[1] if criterion and criterion[0] == "NL" else criterion
                ]
            ),
        )
    )
    return MeasuredPeakHypothesis(
        hypothesis_id=hypothesis_id,
        method=HYPOTHESIS_METHOD_DDA_CID_NL,
        matches=tuple(ref.evidence.scan for ref in scan_support_refs),
        peak=peak_observation,
    )


def compose_ms1_observation_peak_hypothesis(
    *,
    peak_observation: PeakObservation,
) -> MeasuredPeakHypothesis:
    """Compose one physical MS1 observation without training evidence."""

    hypothesis_id = measured_hypothesis_key(
        HYPOTHESIS_METHOD_MS1_OBSERVATION, peak_observation
    )
    return MeasuredPeakHypothesis(
        hypothesis_id=hypothesis_id,
        method=HYPOTHESIS_METHOD_MS1_OBSERVATION,
        peak=peak_observation,
    )


def measured_hypothesis_key(method: str, peak_observation: PeakObservation) -> str:
    """In-process key from the method and the measured selected MS1 peak.

    DDA hypotheses append their supporting scan numbers, so two support
    events on one physical peak stay distinct without hashing their content.
    """

    peak = peak_observation
    return "|".join(
        (
            peak.sample_key,
            method,
            repr(peak.mz),
            repr(peak.rt_apex_min),
            repr(peak.height_raw),
            repr(peak.rt[0]),
            repr(peak.rt[-1]),
            str(len(peak.rt)),
        )
    )


__all__ = [
    "HYPOTHESIS_METHOD_DDA_CID_NL",
    "HYPOTHESIS_METHOD_MS1_OBSERVATION",
    "MeasuredPeakHypothesis",
    "compose_cid_nl_peak_hypothesis",
    "compose_ms1_observation_peak_hypothesis",
    "measured_hypothesis_key",
]
