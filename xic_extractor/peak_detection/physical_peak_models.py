"""Immutable models and policy literals for physical peak evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.peak_detection.integration_result import IntegrationResult

PhysicalPeakState = Literal["available", "unavailable", "failed"]
PhysicalSegmentation = Literal["baseline_return", "localized_valley", "raw_basin"]
PHYSICAL_PEAK_POINT_POLICY = "baseline_peak_contains_query"
PHYSICAL_PEAK_REFERENCE_POLICY = "reference_localized_contour_peak"
PHYSICAL_PEAK_ENVELOPE_POLICY = "localized_total_envelope"
PHYSICAL_PEAK_NO_SELECTION_POLICY = "no_selected_physical_segment"
PHYSICAL_PEAK_BACKFILL_POLICY = "sample_local_background_qualified_peak_in_context"
PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY = "backfill_localization_unreliable"
PHYSICAL_PEAK_BACKFILL_POLICIES = frozenset(
    {PHYSICAL_PEAK_BACKFILL_POLICY, PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY}
)
DISCOVERY_PHYSICAL_PEAK_POINT_POLICY = "background_qualified_peak_contains_query"
LOCATED_VALLEY_EVIDENCE = "located_valley"
"""Marks the two sides of a segment cut at a located valley."""


def _samples(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype=np.float64)


@dataclass(frozen=True, slots=True)
class PreparedSignalProjection:
    """One acquired trace and whether its signal could be prepared.

    Here and in ``PreparedSignal``, ``*_f64`` fields hold the samples as float64
    bytes, so instances stay immutable, comparable and compact to pickle. The
    property of the same name reads them as a read-only array without a copy.
    """

    profile: SignalProcessingProfile
    rt_f64: bytes
    raw_f64: bytes
    state: PhysicalPeakState
    reason: str

    @property
    def rt(self) -> np.ndarray:
        return _samples(self.rt_f64)

    @property
    def raw(self) -> np.ndarray:
        return _samples(self.raw_f64)

    @property
    def trace_point_count(self) -> int:
        return len(self.rt)


@dataclass(frozen=True, slots=True)
class PreparedSignal:
    projection: PreparedSignalProjection
    baseline_f64: bytes
    smoothed_f64: bytes
    positive_signal_f64: bytes

    @property
    def profile(self) -> SignalProcessingProfile:
        return self.projection.profile

    @property
    def rt(self) -> np.ndarray:
        return self.projection.rt

    @property
    def raw(self) -> np.ndarray:
        return self.projection.raw

    @property
    def baseline(self) -> np.ndarray:
        return _samples(self.baseline_f64)

    @property
    def smoothed(self) -> np.ndarray:
        return _samples(self.smoothed_f64)

    @property
    def positive_signal(self) -> np.ndarray:
        return _samples(self.positive_signal_f64)


@dataclass(frozen=True, slots=True)
class PreparedSignalResult:
    projection: PreparedSignalProjection
    prepared: PreparedSignal | None
    trace_context_rt_start_min: float | None = None
    trace_context_rt_end_min: float | None = None
    baseline_unclipped_f64: bytes | None = None

    @property
    def baseline_unclipped(self) -> np.ndarray | None:
        data = self.baseline_unclipped_f64
        return None if data is None else _samples(data)


@dataclass(frozen=True, slots=True)
class PhysicalSegment:
    start_index: int
    end_index: int
    apex_index: int
    left_rt_min: float
    right_rt_min: float
    apex_rt_min: float
    height: float
    scan_support_count: int
    area_counts_seconds: float
    evidence_sources: tuple[str, ...]
    raw_component: RawPeakComponent | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class RawPeakComponent:
    """Acquired valley basin and its observed raw apex."""

    start_index: int
    end_index: int
    apex_index: int
    clips_left_edge: bool
    clips_right_edge: bool
    left_return_index: int | None = None
    right_return_index: int | None = None


@dataclass(frozen=True, slots=True)
class PhysicalSegmentUniverse:
    prepared: PreparedSignalProjection
    context_rt_start_min: float
    context_rt_end_min: float
    state: PhysicalPeakState
    reason: str
    segments: tuple[PhysicalSegment, ...]


@dataclass(frozen=True, slots=True)
class PhysicalPeakQuestion:
    universe: PhysicalSegmentUniverse
    query_rt_min: float
    admissible_segments: tuple[PhysicalSegment, ...]
    selection_policy_version: str
    search_rt_window: tuple[float, float] | None = None

    @property
    def context_rt_start_min(self) -> float:
        return self.universe.context_rt_start_min

    @property
    def context_rt_end_min(self) -> float:
        return self.universe.context_rt_end_min


@dataclass(frozen=True, slots=True)
class PhysicalPeakAnswer:
    state: PhysicalPeakState
    reason: str
    question: PhysicalPeakQuestion
    selected_segment: PhysicalSegment | None


@dataclass(frozen=True, slots=True)
class PhysicalPeakEvaluation:
    state: PhysicalPeakState
    reason: str
    prepared: PreparedSignalProjection
    segment_universe: PhysicalSegmentUniverse
    question: PhysicalPeakQuestion
    answer: PhysicalPeakAnswer
    integration: IntegrationResult | None
    retained_prepared_signal: PreparedSignal | None = field(default=None, compare=False)

    def __deepcopy__(self, memo: dict[int, object]) -> PhysicalPeakEvaluation:
        return self

    @property
    def apex_rt_min(self) -> float | None:
        segment = self.answer.selected_segment
        return segment.apex_rt_min if segment is not None else None
