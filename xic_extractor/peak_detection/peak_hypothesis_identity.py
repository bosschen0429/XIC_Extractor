"""A hypothesis binds one observed ion group to its supporting evidence."""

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
    """An ion group and its evidence. Membership grants no write authority."""

    hypothesis_id: str
    method: str
    group: MeasuredIonGroup
    matches: tuple[Ms2Match, ...] = field(default=(), compare=False, repr=False)

    @property
    def peak(self) -> PeakObservation:
        """Measured coordinate for physical peak and targeted consumers."""
        return self.group.anchor

    @property
    def direct(self) -> bool:
        return self.method != HYPOTHESIS_METHOD_MS1_OBSERVATION


def compose_ms2_peak_hypothesis(
    *,
    group: MeasuredIonGroup,
    scan_support_refs: tuple[DdaMs2PeakSupport, ...],
    composite: bool,
) -> MeasuredPeakHypothesis:
    """Bind observed specificity to a complete measured group."""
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

    method = HYPOTHESIS_METHOD_DDA_MS2 if scan_keys else "ion_group"
    hypothesis_id = "|".join(
        (
            measured_hypothesis_key(method, group.anchor),
            *((group.candidate_id,) if group.candidate_id else ()),
            *(
                f"{number}:{scan_criterion_key(criterion)}"
                for number, criterion in scan_keys
            ),
        )
    )
    return MeasuredPeakHypothesis(
        hypothesis_id=hypothesis_id,
        method=method,
        matches=tuple(ref.evidence.scan for ref in scan_support_refs),
        group=group,
    )


def compose_ms1_observation_peak_hypothesis(
    *,
    group: MeasuredIonGroup,
) -> MeasuredPeakHypothesis:
    """Compose one physical MS1 observation without training evidence."""

    hypothesis_id = measured_hypothesis_key(
        HYPOTHESIS_METHOD_MS1_OBSERVATION, group.anchor
    )
    return MeasuredPeakHypothesis(
        hypothesis_id=hypothesis_id,
        method=HYPOTHESIS_METHOD_MS1_OBSERVATION,
        group=group,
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
