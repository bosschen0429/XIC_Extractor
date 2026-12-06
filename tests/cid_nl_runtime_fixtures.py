"""Shared synthetic CID-NL runtime wiring."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.cid_nl_raw_fixture import (
    _FakeRaw,
    _FakeThermoRaw,
    _working_imports,
)
from tests.discovery_store_fixtures import SampleRecords, write_discovery
from tests.raw_header_fakes import install_fake_raw_headers
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.discovery.input_source import DiscoveryInputSource
from xic_extractor.discovery.models import DiscoveryPeak, EventAttachment
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import DiscoveryBatchInput, read_discovery_batch
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
    build_local_acquisition_source_identity,
)
from xic_extractor.raw.reader import EXPECTED_THERMO_DLLS, open_raw
from xic_extractor.raw.source_binding import (
    THERMO_RAW_ACQUISITION_FORMAT,
    THERMO_RAW_OBSERVATION_NAMESPACE,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution.alignment import (
    prepare_untargeted_alignment_inputs,
)
from xic_extractor.untargeted_execution.input_planning import UntargetedInputPlan
from xic_extractor.untargeted_execution.partition import execution as runtime_module
from xic_extractor.untargeted_execution.partition import workers as partition_workers


def raw_acquisition_source(raw_path: Path) -> AcquisitionSourceIdentity:
    """The acquisition identity Alignment expects for a fixture RAW file."""
    return build_local_acquisition_source_identity(
        raw_path,
        acquisition_format=THERMO_RAW_ACQUISITION_FORMAT,
        observation_namespace=THERMO_RAW_OBSERVATION_NAMESPACE,
    )


def persisted_sample(
    raw_path: Path,
    peaks: tuple[DiscoveryPeak, ...],
    *,
    unattached: tuple[EventAttachment, ...] = (),
) -> SampleRecords:
    """One sample whose peaks' located events all attach, plus ``unattached``."""
    return SampleRecords(
        raw_path.stem,
        raw_path,
        peaks=peaks,
        attachments=[
            EventAttachment(event=event, peak_id=peak.peak_id)
            for peak in peaks
            for event in peak.located_events
        ]
        + list(unattached),
        acquisition_source=raw_acquisition_source(raw_path),
    )


def persist_discovery_batch(
    *,
    raw_paths: tuple[Path, ...],
    settings: DiscoverySettings,
    peaks_by_sample: Mapping[str, tuple[DiscoveryPeak, ...]],
    root: Path,
) -> DiscoveryBatchInput:
    """Write in-memory Discovery results as the Discovery file it publishes."""
    return read_discovery_batch(
        write_discovery(
            root,
            [
                persisted_sample(path, tuple(peaks_by_sample.get(path.stem, ())))
                for path in raw_paths
            ],
            neutral_loss_by_tag=settings.neutral_loss_by_tag,
        )
    )


def prepare_persisted_discovery_plan(
    *,
    raw_paths: tuple[Path, ...],
    sample_metadata: tuple[SampleMetadata, ...],
    settings: DiscoverySettings,
    peaks_by_sample: Mapping[str, tuple[DiscoveryPeak, ...]],
    dll_dir: Path,
    signal_processing_profile: SignalProcessingProfile,
    root: Path,
) -> UntargetedInputPlan:
    """Plan Alignment from persisted Discovery results through its input path."""
    batch = persist_discovery_batch(
        raw_paths=raw_paths,
        settings=settings,
        peaks_by_sample=peaks_by_sample,
        root=root / "discovery",
    )
    return prepare_untargeted_alignment_inputs(
        discovery_batch=batch,
        peaks_by_sample=DiscoveryInputSource(batch),
        raw_dir=raw_paths[0].parent,
        dll_dir=dll_dir,
        output_dir=root / "alignment_inputs",
        settings=settings,
        sample_metadata=sample_metadata,
        signal_processing_profile=signal_processing_profile,
        execution=ExecutionProfile(alignment_workers=1, backend="thread"),
    )


def load_plan_inputs(
    plan: UntargetedInputPlan,
) -> dict[str, tuple[DiscoveryPeak, ...]]:
    """Load every Alignment candidate of a plan."""
    candidates, _support = plan.partition_input_loader(
        tuple(cid for cid, _ in plan.subject_batch.candidate_memberships)
    )
    return candidates


def install_runtime_raws(
    monkeypatch,
    *,
    sources_by_path: dict[Path, _FakeRaw],
    tmp_path: Path,
) -> dict[Path, list[_FakeThermoRaw]]:
    monkeypatch.setattr(runtime_module, "ensure_assemblies_loaded", lambda *_: None)

    def _forbid_vendor_api(_import_module):
        pytest.fail("Synthetic RAW fixtures must not reach the real Thermo API")

    monkeypatch.setattr("xic_extractor.raw.reader._load_thermo_api", _forbid_vendor_api)

    install_fake_raw_headers(monkeypatch)
    for filename in EXPECTED_THERMO_DLLS:
        (tmp_path / filename).write_bytes(b"dll")
    opened: dict[Path, list[_FakeThermoRaw]] = {}

    def _open_runtime_raw(
        path,
        dll_dir,
        *,
        mass_recalibration="none",
        expected_acquisition_source,
        _expected_path_identity=None,
        prepared_mass_recalibration=None,
        ms1_scan_numbers=None,
        centroid_index_dir=None,
        build_centroid_index=False,
        timing_recorder=None,
    ):
        vendor_raw = _FakeThermoRaw(sources_by_path[path])
        opened.setdefault(path, []).append(vendor_raw)
        return open_raw(
            path,
            dll_dir,
            mass_recalibration=mass_recalibration,
            expected_acquisition_source=expected_acquisition_source,
            _expected_path_identity=_expected_path_identity,
            prepared_mass_recalibration=prepared_mass_recalibration,
            ms1_scan_numbers=ms1_scan_numbers,
            centroid_index_dir=centroid_index_dir,
            build_centroid_index=build_centroid_index,
            timing_recorder=timing_recorder,
            _import_module=_working_imports,
            _thermo=SimpleNamespace(
                raw_file_reader_adapter=SimpleNamespace(
                    FileFactory=lambda _path: vendor_raw
                ),
                device_ms="MS",
                ms2_order="Ms2",
                ms1_order="Ms1",
            ),
        )

    monkeypatch.setattr(partition_workers, "open_raw", _open_runtime_raw)
    monkeypatch.setattr("xic_extractor.raw.reader.open_raw", _open_runtime_raw)
    return opened


def representative_precursors(
    candidates_by_sample: Mapping[str, tuple[DiscoveryPeak, ...]],
) -> dict[str, float]:
    """Each candidate's representative MS2 precursor, from its located events."""
    return {
        peak.peak_id: next(
            event.scan.precursor_mz
            for event in peak.located_events
            if event.scan.scan_number == peak.best_ms2_scan_id
        )
        for peaks in candidates_by_sample.values()
        for peak in peaks
    }


def single_ion_discovery(tmp_path, monkeypatch, raw_paths, heights):
    """Publish Discovery peaks and serve the same spectra to Alignment."""
    from dataclasses import replace

    import numpy as np

    from tests.discovery_pipeline_fixtures import (
        _OwnerBoundFakeRawHandle,
        _scan_event,
        _settings,
    )
    from tests.execution_fixtures import in_process_execution
    from xic_extractor.discovery.pipeline import run_discovery_batch
    from xic_extractor.discovery.processing_run_spec_adapter import (
        compile_discovery_processing_run_spec,
    )

    settings = _settings()
    spec = compile_discovery_processing_run_spec(raw_paths, discovery_settings=settings)
    raw_spectra = {path: _FakeRaw((7.8,)) for path in raw_paths}
    for path, raw in raw_spectra.items():
        ms1_rt = np.linspace(7.2, 8.4, 25)
        raw.rt = np.insert(ms1_rt, 13, (ms1_rt[12] + ms1_rt[13]) / 2)
        raw.intensity = 100.0 + heights[path.stem] * np.exp(
            -0.5 * ((raw.rt - 7.8) / 0.08) ** 2
        )
        raw.scans = tuple(replace(scan, scan_number=14) for scan in raw.scans)
    handles = {
        path: _OwnerBoundFakeRawHandle(
            spec.acquisition_inputs[index].acquisition_source,
            [
                _scan_event(
                    scan_number=14,
                    rt=7.8,
                    precursor_mz=500.0,
                    masses=[383.9526],
                    intensities=[10_000.0],
                )
            ],
            rt=raw_spectra[path].rt,
            intensity=raw_spectra[path].intensity,
        )
        for index, path in enumerate(raw_paths)
    }
    discovery = run_discovery_batch(
        spec,
        output_dir=tmp_path / "discovery",
        dll_dir=tmp_path,
        raw_opener=lambda path, _dll: handles[path],
        execution=in_process_execution(),
    )
    opened = install_runtime_raws(
        monkeypatch, sources_by_path=raw_spectra, tmp_path=tmp_path
    )
    return discovery.store, opened
