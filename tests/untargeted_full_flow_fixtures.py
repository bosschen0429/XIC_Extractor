"""Synthetic vendor boundaries for complete Untargeted application routes."""

from types import SimpleNamespace

import numpy as np

from tests.cid_nl_raw_fixture import _FakeRaw
from tests.cid_nl_runtime_fixtures import install_runtime_raws
from tests.discovery_pipeline_fixtures import _OwnerBoundFakeRawHandle, _scan_event
from tests.raw_header_fakes import install_fake_raw_headers
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.configuration.mass_recalibration import MassRecalibrationResult
from xic_extractor.mass_accuracy import absolute_ppm_error
from xic_extractor.presets.ion_group import resolve_ion_group
from xic_extractor.processing_identity import build_local_acquisition_source_identity
from xic_extractor.spectra.ms1_scan_index import build_ms1_scan_index
from xic_extractor.spectra.xic_models import XICTrace

FULL_FLOW_EXECUTION = ExecutionProfile(parallel_workers=1, backend="thread")


def install_full_flow_raws(
    monkeypatch,
    directory,
    *,
    delta_mass=False,
    shared_group=False,
    companion_variants=None,
    peak_widths_min=None,
    missing_base=(),
    delta_mass_neutral_loss_da=116.0474,
    sample_stems=("first", "second"),
):
    directory.mkdir(exist_ok=True)
    paths = tuple(directory / f"{stem}.raw" for stem in sample_stems)
    for path in paths:
        path.write_bytes(path.stem.encode())
    monkeypatch.setattr(
        "xic_workbench.jobs.load_execution_profile",
        lambda: FULL_FLOW_EXECUTION,
    )
    if not delta_mass:
        sources = {}
        for index, path in enumerate(paths):
            raw = _FakeRaw((7.8,), neutral_loss_das=(116.0474,))
            raw.intensity *= index + 1
            sources[path.resolve()] = raw
        return paths, install_runtime_raws(
            monkeypatch, sources_by_path=sources, tmp_path=directory
        )

    install_fake_raw_headers(monkeypatch)
    monkeypatch.setattr(
        "xic_extractor.untargeted_execution.partition.execution.ensure_assemblies_loaded",
        lambda *_: None,
    )
    positions = resolve_ion_group("pt_pattern").settings.positions
    opened = {path.resolve(): [] for path in paths}

    class DiagnosticRaw(_OwnerBoundFakeRawHandle):
        RunHeaderEx = SimpleNamespace(FirstSpectrum=1, LastSpectrum=121)

        def __init__(self, path, source, mass_recalibration):
            self.base = 300.0 if shared_group or path.stem == "first" else 600.0
            self.ratios = np.array([1.0, 1.0, 0.75, 0.25])
            self.height = 1e6 if path.stem == "first" else 2e6
            self.times = np.linspace(0, 2, 121)
            width = (peak_widths_min or {}).get(path.stem, 0.035)
            self.signal = np.exp(-0.5 * ((self.times - 1) / width) ** 2)
            self.ion_signals = self.signal[:, None] * self.ratios
            if path.stem in missing_base:
                self.ion_signals[:, 0] = 0.0
            if companion_variants and path.stem in companion_variants:
                ratio, shift = companion_variants[path.stem]
                self.ion_signals[:, -1] = ratio * np.exp(
                    -0.5 * ((self.times - 1 - shift) / width) ** 2
                )
            super().__init__(
                source,
                [
                    _scan_event(
                        scan_number=61,
                        rt=1.0,
                        precursor_mz=self.base,
                        masses=[self.base - delta_mass_neutral_loss_da],
                        intensities=[10_000.0],
                    )
                ],
                rt=self.times,
                intensity=self.signal * self.height,
            )
            self.mass_recalibration_result = MassRecalibrationResult(
                "unavailable",
                reason="missing_lock_mass_trailers",
                policy=mass_recalibration,
            )

        def retention_time_for_scan(self, scan_number):
            return scan_number / 100

        def acquisition_rt_bounds(self):
            return 0.0, 2.0

        def ms1_centroid(self, rt, mz_min, mz_max):
            for position in positions:
                mz = self.base + position.delta_da
                if mz_min <= mz <= mz_max:
                    return mz, self.height
            return None

        def GetFilterForScanNumber(self, _scan):
            return SimpleNamespace(MSOrder="Ms")

        def RetentionTimeFromScanNumber(self, scan):
            return self.times[scan - 1]

        def GetCentroidStream(self, scan, _refresh):
            return SimpleNamespace(
                Masses=[self.base + position.delta_da for position in positions],
                Intensities=self.ion_signals[scan - 1] * self.height,
            )

        def read_ms1_scan_index(self, *, centroid):
            return build_ms1_scan_index(self, centroid=centroid)

        def extract_xic_many(self, requests):
            def signal_for(request):
                position = min(
                    positions, key=lambda p: abs(self.base + p.delta_da - request.mz)
                )
                if absolute_ppm_error(request.mz, self.base + position.delta_da) > 20:
                    return np.zeros_like(self.signal)
                return self.ion_signals[:, positions.index(position)] * self.height

            return tuple(
                XICTrace(self.times, signal_for(request)) for request in requests
            )

    def open_raw(
        path,
        dll_dir,
        *,
        mass_recalibration,
        expected_acquisition_source=None,
        **_kwargs,
    ):
        source = expected_acquisition_source or build_local_acquisition_source_identity(
            path
        )
        raw = DiagnosticRaw(path, source, mass_recalibration)
        opened[path.resolve()].append(raw)
        return raw

    monkeypatch.setattr("xic_extractor.raw.reader.open_raw", open_raw)
    monkeypatch.setattr("xic_extractor.discovery.ion_group_pipeline.open_raw", open_raw)
    monkeypatch.setattr(
        "xic_extractor.untargeted_execution.partition.workers.open_raw", open_raw
    )
    monkeypatch.setattr(
        "xic_extractor.untargeted_execution.co_moving_acquisition.open_raw", open_raw
    )
    return paths, opened
