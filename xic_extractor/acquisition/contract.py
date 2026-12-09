"""Source-bound native scan acquisition."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.spectra.xic_models import XICRequest, XICTrace


class AcquisitionContractError(ValueError):
    """Raised when an adapter cannot truthfully satisfy its declared capability."""


class BatchXICAdapter(Protocol):
    def extract_xic_many(
        self, requests: Sequence[XICRequest]
    ) -> Sequence[XICTrace]: ...

    def scan_window_for_request(self, request: XICRequest) -> tuple[int, int]: ...


@dataclass(frozen=True, slots=True)
class TraceAcquisitionCapability:
    acquisition_source: AcquisitionSourceIdentity


@dataclass(frozen=True, slots=True)
class TraceCoordinate:
    capability: TraceAcquisitionCapability
    request: XICRequest
    first_scan: int
    last_scan: int
    trace_point_count: int


@dataclass(frozen=True, slots=True, eq=False)
class AcquiredTrace:
    coordinate: TraceCoordinate
    trace: XICTrace

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, AcquiredTrace):
            return NotImplemented
        return (
            self.coordinate == other.coordinate
            and np.array_equal(self.trace.rt, other.trace.rt)
            and np.array_equal(self.trace.intensity, other.trace.intensity)
        )


@dataclass(frozen=True, slots=True)
class TraceAcquisitionBatch:
    capability: TraceAcquisitionCapability
    traces: tuple[AcquiredTrace, ...]

    @property
    def logical_xic_request_count(self) -> int:
        return len(self.traces)

    @property
    def trace_point_count(self) -> int:
        return sum(len(item.trace.rt) for item in self.traces)


def acquire_trace_batch(
    capability: TraceAcquisitionCapability,
    requests: tuple[XICRequest, ...],
    adapter: BatchXICAdapter,
) -> TraceAcquisitionBatch:
    traces = tuple(adapter.extract_xic_many(requests))
    if len(traces) != len(requests):
        raise AcquisitionContractError(
            "batch adapter must return exactly one trace per request"
        )
    acquired: list[AcquiredTrace] = []
    for request, trace in zip(requests, traces, strict=True):
        first_scan, last_scan = adapter.scan_window_for_request(request)
        if first_scan < 0 or last_scan < first_scan:
            raise AcquisitionContractError(
                "scan coordinates require an ordered non-negative window"
            )
        if not np.all(np.isfinite(trace.rt)) or not np.all(
            np.isfinite(trace.intensity)
        ):
            raise AcquisitionContractError("trace values must be finite")
        coordinate = TraceCoordinate(
            capability=capability,
            request=request,
            first_scan=first_scan,
            last_scan=last_scan,
            trace_point_count=len(trace.rt),
        )
        acquired.append(AcquiredTrace(coordinate=coordinate, trace=trace))
    return TraceAcquisitionBatch(capability=capability, traces=tuple(acquired))


__all__ = [
    "AcquiredTrace",
    "AcquisitionContractError",
    "BatchXICAdapter",
    "TraceAcquisitionBatch",
    "TraceAcquisitionCapability",
    "TraceCoordinate",
    "acquire_trace_batch",
]
