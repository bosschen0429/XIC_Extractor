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
    matches: tuple[tuple[PeakObservation, Ms2Match], ...] = field(
        default=(), compare=False, repr=False
    )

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
            measured_hypothesis_key(method, group),
            *(
                f"{number}:{scan_criterion_key(criterion)}"
                for number, criterion in scan_keys
            ),
        )
    )
    return MeasuredPeakHypothesis(
        hypothesis_id=hypothesis_id,
        method=method,
        matches=tuple(
            (ref.peak_observation, ref.evidence.scan) for ref in scan_support_refs
        ),
        group=group,
    )


def compose_ms1_observation_peak_hypothesis(
    *,
    group: MeasuredIonGroup,
) -> MeasuredPeakHypothesis:
    """Compose one physical MS1 observation without training evidence."""

    hypothesis_id = measured_hypothesis_key(HYPOTHESIS_METHOD_MS1_OBSERVATION, group)
    return MeasuredPeakHypothesis(
        hypothesis_id=hypothesis_id,
        method=HYPOTHESIS_METHOD_MS1_OBSERVATION,
        group=group,
    )


def measured_hypothesis_key(method: str, group: MeasuredIonGroup) -> str:
    """Identity includes every measured role, independently of the quantifier."""
    roles = tuple(
        sorted((label, peak.physical_peak_key) for label, peak in group.members)
    )
    return f"{group.anchor.sample_key}|{method}|{group.charge!r}|{roles!r}"


__all__ = [
    "HYPOTHESIS_METHOD_DDA_MS2",
    "HYPOTHESIS_METHOD_MS1_OBSERVATION",
    "MeasuredPeakHypothesis",
    "compose_ms2_peak_hypothesis",
    "compose_ms1_observation_peak_hypothesis",
    "measured_hypothesis_key",
]
