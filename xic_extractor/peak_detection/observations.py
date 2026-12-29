"""Owner-backed physical MS1 peak observations.

``peak_detection`` owns the measured trace region and integration facts.  An
observation compares by its measured signal only; the exact generation context
travels with it without changing that equality.  It grants no hypothesis,
selection, or product authority.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Literal

from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.physical_peak_models import (
    PhysicalPeakEvaluation,
)
from xic_extractor.peak_detection.traces import Trace
from xic_extractor.samples.metadata import SampleMetadata

ChargeReading = Literal["single", "multiple", "unclear"]


@dataclass(frozen=True, slots=True)
class PeakObservationGenerationProvenance:
    """Exact trace/query and peak-generation context for one observation."""

    acquisition_source_id: str
    query_rt_min: float
    query_rt_max: float
    query_ppm_tol: float


@dataclass(frozen=True, slots=True)
class PeakObservation:
    """One sample-local MS1 signal, with an area only if it was resolved.

    Equality uses the measured signal only.  The generation provenance, source
    trace and evaluation are the context that produced it; the source trace is
    retained for in-memory physical-view comparison and neither changes the
    selected integral nor adds another persisted identity.
    """

    sample_key: str
    mz: float
    rt: tuple[float, ...]
    intensity: tuple[float, ...]
    integration: IntegrationResult | None
    generation_provenance: PeakObservationGenerationProvenance = field(compare=False)
    source_trace: Trace = field(compare=False)
    physical_evaluation: PhysicalPeakEvaluation | None = field(
        default=None, compare=False
    )
    signal_processing_profile: SignalProcessingProfile | None = field(
        default=None, compare=False
    )
    background_contrast: float | None = field(default=None, compare=False)
    """Height over the median nearby bump of its channel; see background_contrast."""
    charge: ChargeReading | None = field(default=None, compare=False)
    """What the isotopes at its apex show; None when it is too weak to show any."""

    @property
    def physical_identity(self) -> PeakObservation:
        """This peak without advisory measurement quality, for in-process joins."""

        if self.integration is None or self.integration.signal_quality is None:
            return self
        return replace(self, integration=replace(self.integration, signal_quality=None))

    @property
    def rt_apex_min(self) -> float:
        assert self.integration is not None
        return self.integration.rt_apex_min

    @property
    def rt_left_min(self) -> float:
        return (
            self.integration.rt_left_min if self.integration is not None else self.rt[0]
        )

    @property
    def rt_right_min(self) -> float:
        return (
            self.integration.rt_right_min
            if self.integration is not None
            else self.rt[-1]
        )

    @property
    def height_raw(self) -> float:
        return (
            self.integration.height_raw
            if self.integration is not None
            else self.intensity[self.rt.index(self.rt_apex_min)]
        )

    @property
    def area_raw_counts_seconds(self) -> float | None:
        return (
            self.integration.area_raw_counts_seconds
            if self.integration is not None
            else None
        )

    @property
    def physical_peak_key(self) -> str:
        """Measured coordinates that locate this peak in a written report."""

        return "|".join(
            (
                self.sample_key,
                repr(self.mz),
                repr(self.rt[0]),
                repr(self.rt[-1]),
                str(len(self.rt)),
                repr(self.rt_apex_min),
                repr(self.height_raw),
            )
        )

    @property
    def measured_order_key(
        self,
    ) -> tuple[float, float, tuple[float, ...], tuple[float, ...]]:
        """Total order over distinct selected signals from raw measured values."""

        return (self.rt_apex_min, self.mz, self.rt, self.intensity)


def mint_physical_peak_observations(
    *,
    sample: SampleMetadata,
    trace: Trace,
    evaluations: tuple[PhysicalPeakEvaluation, ...],
    signal_processing_profile: SignalProcessingProfile,
    trace_observation: PeakObservation | None = None,
    acquired_trace_provenance: PeakObservationGenerationProvenance | None = None,
    measured_mz: tuple[float, ...] | None = None,
) -> tuple[PeakObservation, ...]:
    """Project retained physical-owner answers for one trace without re-solving it.

    Acquisition and physical decoding establish evaluation validity. Candidate
    projections share query provenance and retain their own selected region.
    """
    if not evaluations:
        return ()
    provenance = acquired_trace_provenance
    if trace_observation is not None:
        provenance = trace_observation.generation_provenance
    observations: list[PeakObservation] = []
    masses = (trace.mz,) * len(evaluations) if measured_mz is None else measured_mz
    for evaluation, mz in zip(evaluations, masses, strict=True):
        integration = physical_peak_observation_integration(evaluation)
        observation = _project_peak_observation(
            sample_key=sample.sample_name,
            trace=trace,
            mz=mz,
            integration=integration,
            selected_indices=integration.raw_scan_indices,
            shared_trace_provenance=provenance,
            physical_evaluation=evaluation,
            signal_processing_profile=signal_processing_profile,
        )
        provenance = observation.generation_provenance
        observations.append(observation)
    return tuple(observations)


def _project_peak_observation(
    *,
    sample_key: str,
    trace: Trace,
    mz: float,
    integration: IntegrationResult | None,
    selected_indices: tuple[int, ...],
    shared_trace_provenance: PeakObservationGenerationProvenance | None = None,
    physical_evaluation: PhysicalPeakEvaluation | None = None,
    signal_processing_profile: SignalProcessingProfile | None = None,
) -> PeakObservation:
    """Project signals and integration already validated by their input owner."""
    selected_rt = tuple(float(trace.rt[index]) or 0.0 for index in selected_indices)
    selected_intensity = tuple(
        float(trace.intensity[index]) or 0.0 for index in selected_indices
    )
    normalized_integration = (
        replace(integration, raw_scan_indices=tuple(range(len(selected_indices))))
        if integration is not None
        else None
    )
    provenance = (
        shared_trace_provenance
        if shared_trace_provenance is not None
        else prepare_peak_observation_provenance(trace=trace)
    )
    return PeakObservation(
        sample_key=sample_key,
        mz=float(mz),
        rt=selected_rt,
        intensity=selected_intensity,
        integration=normalized_integration,
        generation_provenance=provenance,
        source_trace=trace,
        physical_evaluation=physical_evaluation,
        signal_processing_profile=signal_processing_profile,
    )


def prepare_peak_observation_provenance(
    *,
    trace: Trace,
) -> PeakObservationGenerationProvenance:
    """Retain query context without hashing signal arrays."""
    return PeakObservationGenerationProvenance(
        acquisition_source_id=trace.acquisition_source_id,
        query_rt_min=float(trace.rt_min),
        query_rt_max=float(trace.rt_max),
        query_ppm_tol=float(trace.ppm_tol),
    )


def physical_peak_observation_integration(
    evaluation: PhysicalPeakEvaluation,
) -> IntegrationResult:
    """Bind the physical owner's raw descriptor to its exact selected samples."""
    segment = evaluation.answer.selected_segment
    integration = evaluation.integration
    assert segment is not None and integration is not None
    return replace(
        integration,
        raw_scan_indices=tuple(range(segment.start_index, segment.end_index)),
    )


def index_physical_peaks(
    peaks: Iterable[PeakObservation],
) -> dict[PeakObservation, PeakObservation]:
    """Index peaks by physical identity; a later observation of one peak wins."""

    return {peak.physical_identity: peak for peak in peaks}


@dataclass(frozen=True, slots=True)
class MeasuredIonGroup:
    """Measured roles in method order. The first available ion locates the group.

    A missing reference can never turn another role into the default quantifier.
    Support describes evidence, independently of the selected integral.
    """

    members: tuple[tuple[str, PeakObservation], ...]
    supporting_positions: tuple[str, ...]
    charge: int | None = None
    missing: tuple[str, ...] = ()
    reference_label: str = "reference"

    @property
    def anchor(self) -> PeakObservation:
        return self.members[0][1]

    @property
    def supporting_peaks(self) -> tuple[PeakObservation, ...]:
        return tuple(
            p for label, p in self.members if label in self.supporting_positions
        )

    @property
    def reference(self) -> PeakObservation | None:
        return next(
            (peak for label, peak in self.members if label == self.reference_label),
            None,
        )

    @classmethod
    def single(cls, peak: PeakObservation, direct: bool) -> MeasuredIonGroup:
        return cls((("reference", peak),), ("reference",) if direct else ())


__all__ = [
    "MeasuredIonGroup",
    "PeakObservation",
    "PeakObservationGenerationProvenance",
    "index_physical_peaks",
]
