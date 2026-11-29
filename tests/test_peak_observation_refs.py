from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

import xic_extractor.peak_detection.observations as observation_owner
from tests.owner_peak_fixtures import trace_peak
from xic_extractor.extraction.targeted_peak_hypotheses import (
    build_targeted_peak_hypotheses as build_peak_hypotheses,
)
from xic_extractor.peak_detection.hypotheses import IntegrationResult
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakDetectionResult,
    PeakResult,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
)
from xic_extractor.peak_detection.traces import Trace
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
    build_acquisition_source_identity,
)
from xic_extractor.sample_metadata import SampleMetadata


@dataclass(frozen=True)
class _IdentityFixture:
    sample: SampleMetadata
    source: AcquisitionSourceIdentity


def test_query_provenance_does_not_change_selected_physical_content(
    tmp_path: Path,
) -> None:
    identity = _identity_fixture(tmp_path)
    narrow_trace = _trace(
        rt=(7.7, 7.9, 8.0, 8.1, 8.3),
        intensity=(0.0, 50.0, 500.0, 50.0, 0.0),
        rt_min=7.7,
        rt_max=8.3,
        acquisition_source_id=_source_id(identity.source),
    )
    wide_trace = _trace(
        rt=(7.5, 7.7, 7.9, 8.0, 8.1, 8.3, 8.5),
        intensity=(0.0, 0.0, 50.0, 500.0, 50.0, 0.0, 0.0),
        rt_min=7.5,
        rt_max=8.5,
        acquisition_source_id=_source_id(identity.source),
    )

    narrow = trace_peak(
        sample=identity.sample,
        trace=narrow_trace,
        integration=_integration(raw_scan_indices=(1, 2, 3)),
        proposal_sources=("local_minimum",),
    )
    wide = trace_peak(
        sample=identity.sample,
        trace=wide_trace,
        integration=_integration(raw_scan_indices=(2, 3, 4)),
        proposal_sources=("local_minimum",),
    )

    np.testing.assert_array_equal(narrow.source_trace.rt, narrow_trace.rt)
    np.testing.assert_array_equal(wide.source_trace.rt, wide_trace.rt)
    np.testing.assert_array_equal(wide.source_trace.intensity, wide_trace.intensity)
    assert len(wide.source_trace.rt) > len(wide.rt)
    assert narrow == wide
    assert narrow.physical_peak_key == (wide.physical_peak_key)
    assert narrow.generation_provenance != wide.generation_provenance
    assert observation_owner.physical_peak_trace_span(narrow.physical_peak_key) == (
        narrow.rt[0],
        narrow.rt[-1],
    )
    assert observation_owner.physical_peak_trace_span("group-position") is None


def test_selected_signal_mutation_changes_content(
    tmp_path: Path,
) -> None:
    identity = _identity_fixture(tmp_path)
    original = _mint_standard_reference(identity.source, identity.sample)
    mutated_trace = _trace(
        rt=(7.7, 7.9, 8.0, 8.1, 8.3),
        intensity=(0.0, 50.0, 501.0, 50.0, 0.0),
        rt_min=7.7,
        rt_max=8.3,
        acquisition_source_id=_source_id(identity.source),
    )

    mutated = trace_peak(
        sample=identity.sample,
        trace=mutated_trace,
        integration=_integration(
            raw_scan_indices=(1, 2, 3),
            apex_intensity=501.0,
            area_raw_counts_seconds=3306.0,
        ),
        proposal_sources=("local_minimum",),
    )

    assert original.physical_identity != mutated.physical_identity


def test_integration_fact_mutation_changes_content_identity(tmp_path: Path) -> None:
    identity = _identity_fixture(tmp_path)
    original = _mint_standard_reference(identity.source, identity.sample)
    changed_integration = replace(
        _integration(raw_scan_indices=(1, 2, 3)),
        integration_method="alternate_integration",
    )

    changed = trace_peak(
        sample=identity.sample,
        trace=_standard_trace(identity.source),
        integration=changed_integration,
        proposal_sources=("local_minimum",),
    )

    assert original.physical_identity != changed.physical_identity


def test_owner_boundary_between_scan_points_maps_to_selected_trace(
    tmp_path: Path,
) -> None:
    identity = _identity_fixture(tmp_path)
    trace = _standard_trace(identity.source)
    peak = PeakResult(
        rt=8.0,
        intensity=500.0,
        intensity_smoothed=480.0,
        area=3300.0,
        peak_start=7.94,
        peak_end=8.06,
    )
    candidate = PeakCandidate(
        peak=peak,
        selection_apex_rt=8.0,
        selection_apex_intensity=480.0,
        selection_apex_index=2,
        raw_apex_rt=8.0,
        raw_apex_intensity=500.0,
        raw_apex_index=2,
        prominence=450.0,
        proposal_sources=("local_minimum",),
    )
    result = PeakDetectionResult(
        status="OK",
        selected_candidate=candidate,
        n_points=trace.scan_count,
        max_smoothed=480.0,
        n_prominent_peaks=1,
        candidates=(candidate,),
    )
    integration = build_peak_hypotheses(
        sample_name=trace.sample_name,
        target_label="test-only-target",
        role="",
        istd_pair="",
        peak_result=result,
        rt=trace.rt,
        intensity=trace.intensity,
    )[0].integration

    reference = trace_peak(
        sample=identity.sample,
        trace=trace,
        integration=integration,
        proposal_sources=("local_minimum",),
    )

    assert integration.raw_scan_indices == (1, 2, 3)
    assert reference.rt == (7.9, 8.0, 8.1)
    assert reference.integration.rt_left_min == 7.94
    assert reference.integration.rt_right_min == 8.06


def _identity_fixture(
    tmp_path: Path,
    *,
    sample_key: str = "sample-a",
    sample_name: str = "Sample A",
) -> _IdentityFixture:
    source_path = tmp_path / f"{sample_key}.synthetic"
    source_path.write_bytes(f"synthetic-no-raw-{sample_key}".encode())
    source = build_acquisition_source_identity(
        source_path,
        acquisition_format="synthetic_no_raw",
        observation_namespace=f"synthetic:{sample_key}",
    )
    return _IdentityFixture(
        sample=SampleMetadata(sample_name=sample_name, raw_stem=sample_key),
        source=source,
    )


def _standard_trace(source: AcquisitionSourceIdentity) -> Trace:
    return _trace(
        rt=(7.7, 7.9, 8.0, 8.1, 8.3),
        intensity=(0.0, 50.0, 500.0, 50.0, 0.0),
        rt_min=7.7,
        rt_max=8.3,
        acquisition_source_id=_source_id(source),
    )


def _mint_standard_reference(
    source: AcquisitionSourceIdentity,
    sample: SampleMetadata,
) -> PeakObservation:
    return trace_peak(
        sample=sample,
        trace=_standard_trace(source),
        integration=_integration(raw_scan_indices=(1, 2, 3)),
        proposal_sources=("local_minimum",),
    )


def _trace(
    *,
    rt: tuple[float, ...],
    intensity: tuple[float, ...],
    rt_min: float,
    rt_max: float,
    sample_name: str = "sample-a",
    acquisition_source_id: str = "",
) -> Trace:
    return Trace.from_arrays(
        sample_name=sample_name,
        mz=500.0,
        rt=rt,
        intensity=intensity,
        rt_min=rt_min,
        rt_max=rt_max,
        ppm_tol=10.0,
        source="synthetic_characterization",
        acquisition_source_id=acquisition_source_id,
    )


def _source_id(source: AcquisitionSourceIdentity) -> str:
    return source.acquisition_source_id


def _integration(
    *,
    raw_scan_indices: tuple[int, ...],
    apex_intensity: float = 500.0,
    area_raw_counts_seconds: float = 3300.0,
) -> IntegrationResult:
    return IntegrationResult(
        rt_left_min=7.9,
        rt_apex_min=8.0,
        rt_right_min=8.1,
        raw_apex_rt_min=8.0,
        rt_width_min=0.2,
        height_raw=apex_intensity,
        height_smoothed=apex_intensity,
        area_raw_counts_seconds=area_raw_counts_seconds,
        integration_method="raw_trapezoid",
        boundary_sources=("candidate_interval",),
        raw_scan_indices=raw_scan_indices,
    )


def test_advisory_quality_does_not_change_physical_content_identity(tmp_path):
    from xic_extractor.peak_detection.signal_quality import SignalQuality

    identity = _identity_fixture(tmp_path)
    old = _mint_standard_reference(identity.source, identity.sample)
    quality = SignalQuality(
        "available", noise_sigma=10.0, signal_to_noise=2.0, low_signal_to_noise=True
    )
    enriched = replace(
        old,
        integration=replace(old.integration, signal_quality=quality),
    )
    assert enriched.physical_peak_key == old.physical_peak_key
    assert enriched.physical_identity == old.physical_identity
    assert observation_owner.index_physical_peaks((old, enriched)) == {
        old.physical_identity: enriched
    }
