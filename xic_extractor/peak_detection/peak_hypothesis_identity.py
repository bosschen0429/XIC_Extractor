"""A captured physical peak proposed by one method.

A measured hypothesis holds one owner-minted physical observation. For DDA
MS2, its key includes the supporting DDA scans. It selects no peak and
grants no product authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from xic_extractor.configuration.ms2 import scan_criterion_key
from xic_extractor.peak_detection.ms2_peak_support import (
    DdaMs2PeakSupport,
)
from xic_extractor.peak_detection.observations import (
    MeasuredIonGroup,
    PeakObservation,
)
from xic_extractor.spectra.precursor_evidence import Ms2Match

HYPOTHESIS_METHOD_DDA_MS2 = "dda_ms2"
HYPOTHESIS_METHOD_MS1_OBSERVATION = "ms1_physical_observation"


@dataclass(frozen=True)
class MeasuredPeakHypothesis:
    """One captured physical peak and the method that proposes it."""

    hypothesis_id: str
    method: str
    peak: PeakObservation
    matches: tuple[Ms2Match, ...] = field(default=(), compare=False, repr=False)
    ion_group: MeasuredIonGroup | None = field(default=None, compare=False, repr=False)

    @property
    def group(self) -> MeasuredIonGroup:
        return self.ion_group or MeasuredIonGroup.single(self.peak, self.direct)

    @property
    def direct(self) -> bool:
        return self.method != HYPOTHESIS_METHOD_MS1_OBSERVATION


def compose_ms2_peak_hypothesis(
    *,
    peak_observation: PeakObservation,
    scan_support_refs: tuple[DdaMs2PeakSupport, ...],
    composite: bool,
) -> MeasuredPeakHypothesis:
    """Compose one DDA MS2 event on its captured physical peak."""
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
            measured_hypothesis_key(HYPOTHESIS_METHOD_DDA_MS2, peak_observation),
            *(
                f"{number}:{scan_criterion_key(criterion)}"
                for number, criterion in scan_keys
            ),
        )
    )
    return MeasuredPeakHypothesis(
        hypothesis_id=hypothesis_id,
        method=HYPOTHESIS_METHOD_DDA_MS2,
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
    "HYPOTHESIS_METHOD_DDA_MS2",
    "HYPOTHESIS_METHOD_MS1_OBSERVATION",
    "MeasuredPeakHypothesis",
    "compose_ms2_peak_hypothesis",
    "compose_ms1_observation_peak_hypothesis",
    "measured_hypothesis_key",
]
