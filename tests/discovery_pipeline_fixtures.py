"""Helpers shared by test_discovery_pipeline and other test modules."""

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np

from tests.cid_nl_raw_fixture import fake_acquisition_source
from tests.execution_fixtures import in_process_execution
from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
)
from xic_extractor.configuration.specificity import EvidenceProfile
from xic_extractor.discovery import pipeline as _pipeline
from xic_extractor.discovery.models import DiscoveryBatchOutputs
from xic_extractor.discovery.pipeline import (
    compile_discovery_processing_run_spec,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
)
from xic_extractor.spectra.ms2_scan_models import Ms2Scan, Ms2ScanEvent
from xic_extractor.spectra.xic_models import XICRequest, XICTrace

NEUTRAL_LOSS_DA = 116.0474


def _settings(**overrides: object) -> DiscoverySettings:
    values = {
        "profiles": (EvidenceProfile.loss("DNA_dR", NEUTRAL_LOSS_DA),),
        **overrides,
    }
    return DiscoverySettings(**cast(Any, values))


def _scan_event(
    *,
    scan_number: int,
    rt: float,
    product_intensity: float = 10000.0,
    precursor_mz: float = 258.1085,
    masses: list[float] | None = None,
    intensities: list[float] | None = None,
    activation: str | None = None,
) -> Ms2ScanEvent:
    if masses is None:
        masses = [precursor_mz - NEUTRAL_LOSS_DA]
    if intensities is None:
        intensities = [product_intensity]
    return Ms2ScanEvent(
        scan=Ms2Scan(
            scan_number=scan_number,
            rt=rt,
            precursor_mz=precursor_mz,
            masses=np.asarray(masses, dtype=float),
            intensities=np.asarray(intensities, dtype=float),
            base_peak=max(intensities),
            activation=activation,
        ),
        parse_error=None,
        scan_number=scan_number,
    )


def _compiled_run_spec(raw_paths: tuple[Path, ...], settings: DiscoverySettings) -> Any:
    for path in raw_paths:
        if not path.exists():
            path.write_bytes(f"discovery:{path.stem}".encode())
    return compile_discovery_processing_run_spec(raw_paths, discovery_settings=settings)


def _run_discovery(raw_path: Path, **kwargs: Any) -> DiscoveryBatchOutputs:
    """Discover one RAW in process."""
    settings = kwargs.pop("settings")
    spec = kwargs.pop("run_spec", None) or _compiled_run_spec((raw_path,), settings)
    return _pipeline.run_discovery_batch(
        spec, execution=in_process_execution(), **kwargs
    )


def _activations(events: Sequence[Ms2ScanEvent]) -> frozenset[str | None]:
    return frozenset(
        event.scan.activation for event in events if event.scan is not None
    )


class _OwnerBoundFakeRawHandle:
    def weakest_ms1_centroid(self, rt: float, mz: float) -> float | None:
        return None

    def ms1_centroid(
        self, rt: float, mz_min: float, mz_max: float
    ) -> tuple[float, float] | None:
        return None

    mass_recalibration_result = MassRecalibrationResult(
        "unavailable",
        reason="missing_lock_mass_trailers",
        policy=MassRecalibration.EASY_IC_RESTORE,
    )

    def ms1_scan_numbers(self) -> None:
        """This fake does not know its RAW's scans."""
        return None

    def read_ms1_mass_windows(self, requests):
        """This fake records no parent-MS1 centroids."""
        return (None,) * len(requests)

    def batch_xic_source(self):
        return self

    def __init__(
        self,
        source: AcquisitionSourceIdentity,
        events: list[Ms2ScanEvent],
        *,
        rt: np.ndarray,
        intensity: np.ndarray,
    ) -> None:
        self.acquisition_source = source
        self._events = events
        self._rt = rt
        self._intensity = intensity
        self.entered = False
        self.closed = False

    def __enter__(self) -> "_OwnerBoundFakeRawHandle":
        self.entered = True
        return self

    def __exit__(self, *_args: object) -> None:
        self.closed = True

    def iter_ms2_scans(
        self,
        rt_min: float,
        rt_max: float,
    ) -> Iterator[Ms2ScanEvent]:
        yield from self._events

    def ms2_activations(self) -> frozenset[str | None]:
        return _activations(self._events)

    def read_ms2_window(self, rt_min, rt_max, *, precursor_scope):
        return tuple(
            event
            for event in self.iter_ms2_scans(rt_min, rt_max)
            if event.scan is None
            or precursor_scope(event.scan.precursor_mz, event.scan.precursor_metadata)
        )

    def extract_xic_many(
        self,
        requests: Sequence[XICRequest],
    ) -> tuple[XICTrace, ...]:
        return tuple(
            XICTrace.from_arrays(self._rt, self._intensity) for _request in requests
        )

    def scan_window_for_request(self, request: XICRequest) -> tuple[int, int]:
        return int(request.rt_min * 100), int(request.rt_max * 100)


class _FakeRawHandle:
    def weakest_ms1_centroid(self, rt: float, mz: float) -> float | None:
        return None

    def ms1_centroid(
        self, rt: float, mz_min: float, mz_max: float
    ) -> tuple[float, float] | None:
        return None

    mass_recalibration_result = MassRecalibrationResult("none")

    def ms1_scan_numbers(self) -> None:
        """This fake does not know its RAW's scans."""
        return None

    def read_ms1_mass_windows(self, requests):
        """This fake records no parent-MS1 centroids."""
        return (None,) * len(requests)

    def batch_xic_source(self):
        return self

    def __init__(
        self,
        events: list[Ms2ScanEvent],
        *,
        rt: np.ndarray | None = None,
        intensity: np.ndarray | None = None,
    ) -> None:
        self._events = events
        self._rt = np.asarray([] if rt is None else rt, dtype=float)
        self._intensity = np.asarray(
            [] if intensity is None else intensity, dtype=float
        )
        self.acquisition_source = fake_acquisition_source()
        self.entered = False
        self.closed = False

    def __enter__(self) -> "_FakeRawHandle":
        self.entered = True
        return self

    def __exit__(self, *_args: object) -> None:
        self.closed = True

    def iter_ms2_scans(self, rt_min: float, rt_max: float) -> Iterator[Ms2ScanEvent]:
        yield from self._events

    def ms2_activations(self) -> frozenset[str | None]:
        return _activations(self._events)

    def extract_xic_many(
        self,
        requests: Sequence[XICRequest],
    ) -> tuple[XICTrace, ...]:
        return tuple(
            XICTrace.from_arrays(self._rt, self._intensity) for _request in requests
        )

    def scan_window_for_request(self, request: XICRequest) -> tuple[int, int]:
        return 0, max(len(self._rt) - 1, 0)


def vendor_fake_open_raw(job):
    """Stand in for ``open_raw`` with a controllable vendor; never load a real DLL.

    Caller keyword arguments reach the real ``open_raw`` unchanged, so the
    production opener's own wiring decides what is observed.
    """
    from types import SimpleNamespace

    from tests.cid_nl_raw_fixture import _FakeRaw, _FakeThermoRaw, _working_imports
    from xic_extractor.raw.reader import open_raw

    raw_path = job.acquisition_input.raw_path
    mode = raw_path.read_text()
    vendor = _FakeThermoRaw(_FakeRaw(()))
    original_dispose = vendor.Dispose

    def dispose():
        original_dispose()
        job.output_dir.mkdir(parents=True, exist_ok=True)
        (job.output_dir / f"{raw_path.stem}.closed").write_text("disposed")

    vendor.Dispose = dispose

    def fail(*_args):
        if mode == "cancel":
            raise InterruptedError("cancelled after opening RAW")
        raise RuntimeError(f"vendor {mode}")

    if mode == "open_failure":
        vendor.SelectInstrument = fail
    elif mode in {"read_failure", "cancel"}:
        vendor.ScanNumberFromRetentionTime = fail

    def open_vendor(path, dll_dir, **kwargs):
        if mode == "unobserved":
            return _FakeRawHandle(events=[])
        return open_raw(
            path,
            dll_dir,
            **kwargs,
            _import_module=_working_imports,
            _thermo=SimpleNamespace(
                raw_file_reader_adapter=SimpleNamespace(
                    FileFactory=lambda _path: vendor
                ),
                device_ms="MS",
                ms1_order="Ms1",
                ms2_order="Ms2",
            ),
        )

    return open_vendor
