import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from xic_extractor.raw import reader as raw_reader
from xic_extractor.raw.errors import RawReaderError, RawReaderOpenError
from xic_extractor.raw.reader import RawFileHandle, open_raw, preflight_raw_reader


def test_importing_raw_reader_does_not_import_clr() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import xic_extractor.raw.reader; "
            "assert 'clr' not in sys.modules",
        ],
        check=True,
        timeout=30,
    )


def test_injection_header_translates_missing_ms_device_with_file_context(
    tmp_path, monkeypatch
):
    class MissingDevice(Exception):
        pass

    failure = MissingDevice("RunHeaderEx")

    class VendorRaw(_FakeRaw):
        CreationDate = SimpleNamespace(
            Year=2026, Month=1, Day=1, Hour=0, Minute=0, Second=0
        )
        SampleInformation = SimpleNamespace()

        @property
        def RunHeaderEx(self):
            raise failure

    path = tmp_path / "NoMS.raw"
    path.write_bytes(b"unknown format: use vendor fallback")
    vendor = VendorRaw()
    thermo = _fake_thermo(vendor)
    thermo.header_errors = (MissingDevice,)
    monkeypatch.setattr(
        raw_reader, "open_raw", lambda *_a, **_kw: RawFileHandle(vendor, thermo)
    )

    with pytest.raises(
        RawReaderError, match="no selected MS device.*NoMS.raw"
    ) as error:
        raw_reader.read_raw_injection_header(path, tmp_path)
    assert error.value.__cause__ is failure
    assert vendor.disposed


def test_default_ms2_acquisition_uses_each_raw_span_without_fixed_ceiling() -> None:
    from xic_extractor.configuration.specificity import EvidenceProfile
    from xic_extractor.discovery.ms2_events import collect_ms2_events
    from xic_extractor.discovery.settings import DiscoverySettings

    settings = DiscoverySettings(profiles=(EvidenceProfile.loss("NL", 116.0),))
    for start, end in ((0.25, 65.0), (1.5, 1100.0)):
        raw = _FakeRaw(
            filters={
                index: _FakeFilter(is_ms2=True, precursor_mz=500.0) for index in (1, 2)
            },
            scans={index: _FakeScan([384.0], [100.0]) for index in (1, 2)},
        )
        raw.RunHeaderEx = SimpleNamespace(StartTime=start, EndTime=end)
        raw.ScanNumberFromRetentionTime = lambda rt, start=start, end=end: (
            1 if rt <= (start + end) / 2 else 2
        )
        raw.RetentionTimeFromScanNumber = lambda number, start=start, end=end: (
            start if number == 1 else end
        )
        handle = RawFileHandle(raw, _fake_thermo(raw))
        seeds = collect_ms2_events(handle, raw_file=Path("span.raw"), settings=settings)
        assert tuple(seed.scan.rt_min for seed in seeds) == (start, end)
        assert tuple(
            event.scan.rt
            for event in handle.iter_ms2_scans(start + 0.1, end)
            if event.scan
        ) == (start, end)
        assert tuple(
            event.scan.rt
            for event in handle.iter_ms2_scans(rt_min=start + 0.1)
            if event.scan
        ) == (end,)
        assert tuple(
            event.scan.rt for event in handle.iter_ms2_scans(rt_min=60.0) if event.scan
        ) == (end,)
        assert tuple(
            event.scan.rt for event in handle.iter_ms2_scans(rt_max=60.0) if event.scan
        ) == (start,)
        assert list(handle.iter_ms2_scans(rt_min=end + 1.0)) == []
        assert list(handle.iter_ms2_scans(rt_max=start / 2)) == []


@pytest.mark.parametrize("bounds", [(4.0, 3.0), (float("nan"), 4.0)])
def test_default_ms2_acquisition_rejects_invalid_raw_span(bounds) -> None:
    raw = _FakeRaw()
    raw.RunHeaderEx = SimpleNamespace(StartTime=bounds[0], EndTime=bounds[1])
    with pytest.raises(ValueError, match="RAW acquisition RT bounds"):
        list(RawFileHandle(raw, _fake_thermo(raw)).iter_ms2_scans())


@pytest.mark.parametrize(
    ("rt_min", "rt_max", "expected"),
    [(None, None, (1, 4)), (0.12, 0.4, (1, 4)), (0.12, None, (4,))],
)
def test_discovery_screen_preserves_admitted_events_and_replays_vendor_fallback(
    monkeypatch, rt_min, rt_max, expected
):
    from xic_extractor.configuration.specificity import EvidenceProfile
    from xic_extractor.discovery.ms2_events import collect_ms2_events
    from xic_extractor.discovery.settings import DiscoverySettings
    from xic_extractor.raw import targeted_bulk

    kernels = targeted_bulk.measurement_kernels()
    if kernels is None:
        pytest.skip("optional compiled NL screener not installed")
    vendor = _FakeRaw(
        filters={i: _FakeFilter(is_ms2=True, precursor_mz=500.0) for i in (1, 2, 3, 4)},
        scans={4: _FakeScan([384.0], [100.0])},
    )
    vendor.RunHeaderEx = SimpleNamespace(StartTime=0.1, EndTime=0.4)
    vendor.ScanNumberFromRetentionTime = lambda rt: round(rt * 10)
    vendor.RetentionTimeFromScanNumber = lambda scan: scan / 10
    data = SimpleNamespace(
        FallbackToPython=False,
        Ms1ScanNumbers=[5],
        Ms2ScanNumbers=[1, 2, 3],
        Ms2Rts=[0.1, 0.2, 0.3],
        Ms2PrecursorMzs=[500.0] * 3,
        Ms2MonoisotopicMzs=[float("nan")] * 3,
        Ms2IsolationWidths=[1.0] * 3,
        Ms2IsolationOffsets=[0.0] * 3,
        Ms2BasePeaks=[100.0] * 3,
        Ms2SpectrumOffsets=[0, 2, 4, 5],
        Ms2SpectrumMasses=[384.0, 200.0, 384.0, 200.0, 386.0],
        Ms2SpectrumIntensities=[10.0, 100.0, 9.0, 100.0, 100.0],
        Ms2Charges=[1] * 3,
        Ms2MasterScanNumbers=[-1] * 3,
        FallbackMs2Scans=[4],
    )
    api = SimpleNamespace(ReadSinglePass=lambda *_: data)
    monkeypatch.setattr(
        targeted_bulk, "_load_bulk_api", lambda: ({float: list}, float, int, api)
    )
    handle = RawFileHandle(vendor, _fake_thermo(vendor))
    settings = DiscoverySettings(
        profiles=(EvidenceProfile.loss("NL", 116.0),),
        nl_min_intensity_ratio=0.1,
        rt_min=rt_min,
        rt_max=rt_max,
    )

    events = collect_ms2_events(handle, raw_file=Path("sample.raw"), settings=settings)

    assert tuple(event.scan.scan_number for event in events) == expected
    assert tuple(event.scan.product_mz for event in events) == (384.0,) * len(expected)
    assert handle.ms1_scan_numbers() == (5,)


def test_ms2_activations_ignore_ms1_filters():
    def scan_filter(order, activation):
        return SimpleNamespace(MSOrder=order, GetActivation=lambda _index: activation)

    vendor = _FakeRaw()
    vendor.GetFilters = lambda: [
        scan_filter("Ms1", "HigherEnergyCollisionalDissociation"),
        scan_filter("Ms2", "CollisionInducedDissociation"),
        scan_filter("Ms2", "CollisionInducedDissociation"),
    ]
    assert RawFileHandle(vendor, _fake_thermo(vendor)).ms2_activations() == {"CID"}


def test_parent_ms1_mass_windows_keep_ambiguity_and_share_one_spectrum_read():
    calls = []

    def centroid_stream(scan_number, _centroid):
        calls.append(scan_number)
        return SimpleNamespace(
            Masses=[500.0, 500.003, 600.0, 500.002, float("nan")],
            Intensities=[10.0, 1000.0, 50.0, 0.0, 100.0],
        )

    vendor = SimpleNamespace(
        GetFilterForScanNumber=lambda scan: SimpleNamespace(
            MSOrder="Ms1" if scan == 1 else "Ms2"
        ),
        GetCentroidStream=centroid_stream,
        RetentionTimeFromScanNumber=lambda scan: 7.9,
    )
    raw = RawFileHandle(vendor, SimpleNamespace(ms1_order="Ms1", ms2_order="Ms2"))
    observations = raw.read_ms1_mass_windows(
        ((1, 499.999, 500.004), (1, 599.0, 601.0), (1, 699.0, 701.0), (2, 499.0, 501.0))
    )
    assert calls == [1]
    assert observations[0].centroid_mzs == (500.0, 500.003)
    assert observations[1].centroid_mzs == (600.0,)
    assert observations[2].centroid_mzs == ()
    assert observations[3] is None
    assert observations[0].scan_number == 1
    assert observations[0].rt_min == 7.9


def test_recorded_ms1_scans_give_the_traces_scan_filters_give():
    from xic_extractor.spectra.xic_models import XICRequest

    def vendor():
        return SimpleNamespace(
            RunHeaderEx=SimpleNamespace(FirstSpectrum=1, LastSpectrum=12),
            GetFilterForScanNumber=lambda scan: SimpleNamespace(
                MSOrder="Ms1" if scan % 3 == 1 else "Ms2"
            ),
            GetCentroidStream=lambda scan, _centroid: SimpleNamespace(
                Masses=[500.0, 500.002, 650.0],
                Intensities=[float(scan), 2.0 * scan, 7.0],
            ),
            RetentionTimeFromScanNumber=lambda scan: scan / 10,
            ScanNumberFromRetentionTime=lambda rt: round(rt * 10),
        )

    thermo = SimpleNamespace(ms1_order="Ms1", ms2_order="Ms2")
    requests = (XICRequest(500.001, 0.1, 1.2, 10.0), XICRequest(650.0, 0.4, 0.8, 10.0))
    read = RawFileHandle(vendor(), thermo)
    recorded = RawFileHandle(vendor(), thermo)
    recorded.use_ms1_scan_numbers(read.ms1_scan_numbers())

    assert read.ms1_scan_numbers() == (1, 4, 7, 10)
    for expected, trace in zip(
        read.extract_xic_many(requests),
        recorded.extract_xic_many(requests),
        strict=True,
    ):
        np.testing.assert_array_equal(trace.rt, expected.rt)
        np.testing.assert_array_equal(trace.intensity, expected.intensity)
    np.testing.assert_array_equal(
        recorded.extract_xic_many(requests[:1])[0].intensity, [3.0, 12.0, 21.0, 30.0]
    )


def test_preflight_reports_missing_pythonnet(tmp_path: Path) -> None:
    errors = preflight_raw_reader(tmp_path, import_module_func=_missing_pythonnet)

    assert any("pythonnet" in error and "Install" in error for error in errors)


def test_preflight_reports_missing_dotnet_runtime(tmp_path: Path) -> None:
    _write_expected_dlls(tmp_path)
    errors = preflight_raw_reader(
        tmp_path, import_module_func=_broken_pythonnet_runtime
    )

    assert any(
        ".NET 8 or later" in error and "Microsoft.DotNet.Runtime.10" in error
        for error in errors
    )


def test_preflight_selects_dotnet_runtime_with_packaged_roll_forward_config(
    tmp_path: Path,
) -> None:
    _write_expected_dlls(tmp_path)
    selected: list[tuple[str, dict[str, str]]] = []
    pythonnet = SimpleNamespace(
        get_runtime_info=lambda: None,
        set_runtime=lambda kind, **params: selected.append((kind, params)),
    )

    errors = preflight_raw_reader(tmp_path, import_module_func=lambda name: pythonnet)

    assert errors == []
    ((kind, params),) = selected
    assert kind == "coreclr"
    options = json.loads(Path(params["runtime_config"]).read_text(encoding="utf-8"))
    assert options["runtimeOptions"]["framework"]["version"] == "8.0.0"
    assert options["runtimeOptions"]["rollForward"] == "LatestMajor"


def test_direct_assembly_loading_selects_coreclr_before_importing_clr(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(raw_reader, "_ASSEMBLIES_LOADED", False)
    runtime = None
    references = []

    def set_runtime(kind, **params):
        nonlocal runtime
        assert kind == "coreclr"
        assert Path(params["runtime_config"]).is_file()
        runtime = kind

    def import_module(name):
        if name == "pythonnet":
            return SimpleNamespace(
                get_runtime_info=lambda: runtime, set_runtime=set_runtime
            )
        assert name == "clr"
        assert runtime == "coreclr", "clr would select .NET Framework in a fresh worker"
        return SimpleNamespace(AddReference=references.append)

    raw_reader.ensure_assemblies_loaded(tmp_path, import_module)
    raw_reader.ensure_assemblies_loaded(tmp_path, import_module)
    assert references == [
        str(tmp_path / name) for name in raw_reader.EXPECTED_THERMO_DLLS
    ]


def test_direct_assembly_loading_reports_unavailable_runtime_before_clr(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(raw_reader, "_ASSEMBLIES_LOADED", False)
    with pytest.raises(RawReaderError, match="Microsoft.DotNet.Runtime.10"):
        raw_reader.ensure_assemblies_loaded(tmp_path, _broken_pythonnet_runtime)


def test_preflight_names_an_xcalibur_folder_as_an_older_rawfilereader(
    tmp_path: Path,
) -> None:
    for name in (
        "ThermoFisher.CommonCore.Data.dll",
        "ThermoFisher.CommonCore.RawFileReader.dll",
    ):
        (tmp_path / name).write_text("", encoding="utf-8")

    (error,) = preflight_raw_reader(tmp_path, import_module_func=_working_imports())

    assert "older RawFileReader" in error
    assert "xic-install-thermo-reader" in error


def test_preflight_reports_missing_expected_thermo_dll(tmp_path: Path) -> None:
    errors = preflight_raw_reader(tmp_path, import_module_func=_working_imports())

    assert any("ThermoFisher.CommonCore.Data.dll" in error for error in errors)
    assert any("open Settings" in error for error in errors)


def test_open_raw_raises_raw_reader_error_when_dll_load_fails(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(raw_reader, "_ASSEMBLIES_LOADED", False)
    _write_expected_dlls(tmp_path)
    raw_path = tmp_path / "sample.raw"
    raw_path.write_text("", encoding="utf-8")

    with pytest.raises(RawReaderError, match="Failed to load Thermo DLL"):
        open_raw(
            raw_path,
            tmp_path,
            _import_module=_working_imports(add_reference_error=RuntimeError("boom")),
            _thermo=_fake_thermo(SimpleNamespace()),
        )


def test_open_raw_raises_raw_reader_error_when_preflight_fails(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(RawReaderError, match="RawFileReader DLL directory") as error:
        open_raw(
            tmp_path / "sample.raw",
            missing,
            _import_module=_working_imports(),
        )
    assert str(missing) in str(error.value)


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_vendor_open_failure_disposes_the_handle_and_is_not_counted(
    tmp_path: Path, cleanup_fails: bool
) -> None:
    from xic_extractor.execution.timing import TimingRecorder
    from xic_extractor.processing_identity import (
        build_local_acquisition_source_identity,
    )

    class SelectFailRaw(_FakeRaw):
        def SelectInstrument(self, *_args) -> None:
            raise RuntimeError("select failed\n   at Vendor.Select(Object)")

        def Dispose(self) -> None:
            super().Dispose()
            if cleanup_fails:
                raise OSError("dispose failed")

    _write_expected_dlls(tmp_path)
    path = tmp_path / "sample.raw"
    path.write_bytes(b"sample")
    raw = SelectFailRaw()
    recorder = TimingRecorder("discovery")

    with pytest.raises(RawReaderOpenError, match="select failed") as caught:
        open_raw(
            path,
            tmp_path,
            expected_acquisition_source=build_local_acquisition_source_identity(path),
            timing_recorder=recorder,
            _import_module=_working_imports(),
            _thermo=_fake_thermo(raw),
        )

    assert raw.disposed
    assert recorder.measurement_observations == ()
    assert "at Vendor.Select" not in str(caught.value)
    assert caught.value.cleanup_failed is cleanup_fails
    if cleanup_fails:
        assert "vendor cleanup failed: dispose failed" in str(caught.value)


def test_open_raw_loads_only_expected_absolute_dll_paths(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(raw_reader, "_ASSEMBLIES_LOADED", False)
    _write_expected_dlls(tmp_path)
    raw = _FakeRaw()
    calls: list[str] = []
    with open_raw(
        tmp_path / "sample.raw",
        tmp_path,
        _import_module=_working_imports(add_reference_calls=calls),
        _thermo=_fake_thermo(raw),
    ):
        pass

    assert calls == [
        str(tmp_path.resolve() / name) for name in raw_reader.EXPECTED_THERMO_DLLS
    ]


def test_open_raw_binds_only_the_verified_acquisition_source(tmp_path: Path) -> None:
    from xic_extractor.execution.timing import TimingRecorder
    from xic_extractor.processing_identity import (
        build_local_acquisition_source_identity,
    )

    _write_expected_dlls(tmp_path)
    raw_path = tmp_path / "sample.raw"
    raw_path.write_bytes(b"sample-a")
    source = build_local_acquisition_source_identity(raw_path)
    raw = _FakeRaw()
    recorder = TimingRecorder("discovery")

    handle = open_raw(
        raw_path,
        tmp_path,
        expected_acquisition_source=source,
        timing_recorder=recorder,
        _import_module=_working_imports(),
        _thermo=_fake_thermo(raw),
    )

    assert raw.selected_instrument == ("MS", 1)
    assert handle.acquisition_source == source

    with handle:
        pass
    assert raw.disposed
    recorder.write_json(tmp_path / "timing.json")
    rows = json.loads((tmp_path / "timing.json").read_text())[
        "measurement_observations"
    ]
    assert rows == [
        {
            "metric": "raw_open_count",
            "scope": "sample",
            "value": 1,
            "unit": "opens",
            "aggregation": "sum",
            "availability": "measured",
            "source": "xic_extractor.raw.reader.open_raw",
            "reason": "",
        }
    ]


def test_ms1_centroid_reads_the_most_intense_centroid_in_range() -> None:
    raw = _FakeRaw(
        filters={
            1: _FakeFilter(is_ms2=False, precursor_mz=0.0),
            2: _FakeFilter(is_ms2=True, precursor_mz=714.0),
        }
    )
    raw.GetCentroidStream = lambda scan, _refresh: SimpleNamespace(
        Masses=[714.360, 714.3696, 714.390, 714.500],
        Intensities=[5.0, 9.0, 20.0, 99.0],
    )
    handle = RawFileHandle(raw, _fake_thermo(raw))

    assert handle.ms1_centroid(7.9, 714.35, 714.38) == (714.3696, 9.0)
    assert handle.ms1_centroid(7.9, 714.40, 714.45) is None
    assert handle.ms1_centroid(8.1, 714.35, 714.38) is None


@pytest.mark.parametrize("uses_vendor_get_reaction", [False, True])
def test_iter_ms2_scans_parses_ms2_and_skips_ms1(uses_vendor_get_reaction) -> None:
    precursor = 258.1
    ms2_filter = (
        _FakeScanFilterWithReaction(precursor_mz=precursor)
        if uses_vendor_get_reaction
        else _FakeFilter(is_ms2=True, precursor_mz=precursor)
    )
    raw = _FakeRaw(
        filters={1: _FakeFilter(is_ms2=False, precursor_mz=0), 2: ms2_filter},
        scans={2: _FakeScan([126.0, 127.0], [10.0, 50.0])},
    )
    (event,) = RawFileHandle(raw, _fake_thermo(raw)).iter_ms2_scans(8.0, 8.1)

    assert event.parse_error is None
    assert event.scan.scan_number == 2
    assert event.scan.precursor_mz == pytest.approx(precursor)
    assert event.scan.masses.tolist() == [126.0, 127.0]
    assert event.scan.intensities.tolist() == [10.0, 50.0]
    assert event.scan.base_peak == pytest.approx(50.0)


@pytest.mark.parametrize("failure", ["precursor reaction", "bad scan"])
def test_iter_ms2_scans_yields_parse_error_events(failure) -> None:
    scan_filter = _FakeFilter(is_ms2=True, precursor_mz=258.1)
    raw = _FakeRaw(filters={1: scan_filter})
    if failure == "precursor reaction":
        scan_filter.Filter.Reactions = []
    else:
        raw.scan_errors[1] = RuntimeError(failure)
    (event,) = RawFileHandle(raw, _fake_thermo(raw)).iter_ms2_scans(8.0, 8.0)
    assert event.scan is None
    assert event.scan_number == 1
    assert failure in event.parse_error


@pytest.mark.parametrize(
    ("number", "selected", "mono", "parent", "product"),
    [
        (19261, 301.1651916503906, 300.1616, 19218, 184.11317443847656),
        (19561, 301.16497802734375, 300.1615, 19522, 184.1132354736328),
    ],
)
def test_raw_monoisotopic_precursor_recovers_direct_nl_without_widening_isolation(
    number: int,
    selected: float,
    mono: float,
    parent: int,
    product: float,
) -> None:
    from xic_extractor.configuration.specificity import EvidenceProfile
    from xic_extractor.discovery.ms2_events import discovery_events_from_scan
    from xic_extractor.discovery.settings import DiscoverySettings

    scan_filter = _FakeScanFilterWithReaction(precursor_mz=selected)
    scan_filter.reaction.IsolationWidth = 1.6
    scan_filter.reaction.IsolationWidthOffset = 0.0
    raw = _FakeRaw(
        filters={number: scan_filter},
        scans={number: _FakeScan([product, 185.115845], [278825.7, 367660.1])},
    )
    raw.ScanNumberFromRetentionTime = lambda rt: number
    raw.trailer_labels = ["Monoisotopic M/Z:", "Charge State:", "Master Scan Number:"]
    raw.GetTrailerExtraInformation = lambda scan_number: SimpleNamespace(
        Labels=raw.trailer_labels,
        Values=[str(mono), "1", str(parent)],
    )
    handle = RawFileHandle(raw, _fake_thermo(raw))
    (event,) = handle.iter_ms2_scans(22.0, 25.0)

    assert event.parse_error is None
    assert event.scan is not None
    assert event.scan.precursor_mz == selected
    metadata = event.scan.precursor_metadata
    assert metadata is not None
    assert metadata.monoisotopic_mz == mono
    assert metadata.charge == 1
    assert metadata.master_scan_number == parent
    assert metadata.isolation_width_da == 1.6
    assert metadata.isolation_offset_da == 0.0
    seeds = discovery_events_from_scan(
        event.scan,
        raw_file=Path("TumorBC2312_DNA.raw"),
        settings=DiscoverySettings(
            profiles=(EvidenceProfile.loss("DNA_dR", 116.0474),),
            ms2_precursor_tol_da=0.8,
        ),
    )
    recovered = [s for s in seeds if abs(s.scan.precursor_mz - 300.1605) < 0.0061]
    assert len(recovered) == 1
    assert recovered[0].scan.precursor_mz == mono
    assert recovered[0].scan.product_mz == product
    assert recovered[0].scan.precursor_mz_basis == "scan_monoisotopic"
    assert recovered[0].scan.scan_precursor_mz == selected


def test_iter_ms2_scan_subset_matches_full_window_for_selected_scans() -> None:
    class _TrackingRaw(_FakeRaw):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.filter_calls = []
            self.scan_calls = []

        def GetFilterForScanNumber(self, scan_number):
            self.filter_calls.append(scan_number)
            return super().GetFilterForScanNumber(scan_number)

        def GetSimplifiedScan(self, scan_number):
            self.scan_calls.append(scan_number)
            return super().GetSimplifiedScan(scan_number)

    raw = _TrackingRaw(
        filters={
            1: _FakeFilter(is_ms2=True, precursor_mz=258.1),
            2: _FakeFilter(is_ms2=True, precursor_mz=258.1),
        },
        scans={
            1: _FakeScan([126.0, 127.0], [10.0, 50.0]),
            2: _FakeScan([226.0, 227.0], [20.0, 60.0]),
        },
    )
    handle = RawFileHandle(raw, _fake_thermo(raw))

    full = tuple(handle.iter_ms2_scans(rt_min=8.0, rt_max=8.1))
    raw.filter_calls.clear()
    raw.scan_calls.clear()
    selected = tuple(
        handle.iter_ms2_scan_subset(
            rt_min=8.0,
            rt_max=8.1,
            scan_numbers=frozenset({2, 99}),
        )
    )

    assert [event.scan_number for event in full] == [1, 2]
    assert [event.scan_number for event in selected] == [2]
    assert raw.filter_calls == [2]
    assert raw.scan_calls == [2]
    assert selected[0].scan is not None and full[1].scan is not None
    assert selected[0].scan.rt == full[1].scan.rt
    np.testing.assert_array_equal(selected[0].scan.masses, full[1].scan.masses)
    np.testing.assert_array_equal(
        selected[0].scan.intensities,
        full[1].scan.intensities,
    )


def test_precursor_scoped_ms2_window_reads_only_admitted_spectra() -> None:
    from xic_extractor.spectra.precursor_evidence import PrecursorMassScope

    class _TrackingRaw(_FakeRaw):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.scan_calls = []

        def ScanNumberFromRetentionTime(self, rt: float) -> int:
            return 1 if rt <= 8.0 else 3

        def GetSimplifiedScan(self, scan_number):
            self.scan_calls.append(scan_number)
            return super().GetSimplifiedScan(scan_number)

    raw = _TrackingRaw(
        filters={
            1: _FakeFilter(is_ms2=True, precursor_mz=258.1),
            2: _FakeFilter(is_ms2=True, precursor_mz=400.2),
            3: _FakeFilter(is_ms2=False, precursor_mz=258.1),
        },
        scans={
            1: _FakeScan([142.05], [50.0]),
            2: _FakeScan([284.15], [60.0]),
        },
    )
    handle = RawFileHandle(raw, _fake_thermo(raw))
    full = tuple(handle.iter_ms2_scans(rt_min=8.0, rt_max=8.2))
    raw.scan_calls.clear()

    events = handle.read_ms2_window(
        8.0,
        8.2,
        precursor_scope=PrecursorMassScope.around(
            ((258.1, 0.005),), maximum_inference_radius_da=0.8
        ),
    )

    assert [event.scan_number for event in full] == [1, 2]
    assert events == full[:1]
    assert raw.scan_calls == [1]


def _write_expected_dlls(path: Path) -> None:
    from xic_extractor.raw.reader import EXPECTED_THERMO_DLLS

    path.mkdir(parents=True, exist_ok=True)
    for dll_name in EXPECTED_THERMO_DLLS:
        (path / dll_name).write_text("", encoding="utf-8")


def _missing_pythonnet(name: str):
    if name == "pythonnet":
        raise ImportError("missing")
    return SimpleNamespace()


def _broken_pythonnet_runtime(name: str):
    if name == "pythonnet":
        return SimpleNamespace(
            get_runtime_info=lambda: (_ for _ in ()).throw(RuntimeError("no runtime"))
        )
    pytest.fail(f"imported {name} without a .NET runtime")


def _working_imports(
    *,
    add_reference_calls: list[str] | None = None,
    add_reference_error: Exception | None = None,
):
    calls = add_reference_calls if add_reference_calls is not None else []

    def _import(name: str):
        if name == "pythonnet":
            return SimpleNamespace(get_runtime_info=lambda: "ok")
        if name == "clr":

            def _add_reference(path: str) -> None:
                if add_reference_error is not None:
                    raise add_reference_error
                calls.append(path)

            return SimpleNamespace(AddReference=_add_reference)
        return SimpleNamespace()

    return _import


def _fake_thermo(raw):
    return SimpleNamespace(
        raw_file_reader_adapter=SimpleNamespace(FileFactory=lambda _: raw),
        ms1_order="Ms1",
        device_ms="MS",
        ms2_order="Ms2",
    )


class _FakeRaw:
    def __init__(
        self,
        *,
        filters: dict[int, object] | None = None,
        scans: dict[int, object] | None = None,
        scan_errors: dict[int, Exception] | None = None,
    ) -> None:
        self.disposed = False
        self.filters = filters or {}
        self.scans = scans or {}
        self.scan_errors = scan_errors or {}
        self.trailer_labels: list[str] = []
        self.trailer_header_calls = 0

    def Dispose(self) -> None:
        self.disposed = True

    def SelectInstrument(self, device, controller) -> None:
        self.selected_instrument = (device, controller)

    def ScanNumberFromRetentionTime(self, rt: float) -> int:
        return 1 if rt <= 8.0 else 2

    def RetentionTimeFromScanNumber(self, scan_number: int) -> float:
        return 8.0 + (scan_number - 1) * 0.1

    def GetFilterForScanNumber(self, scan_number: int):
        return self.filters[scan_number]

    def GetSimplifiedScan(self, scan_number: int):
        if scan_number in self.scan_errors:
            raise self.scan_errors[scan_number]
        return self.scans[scan_number]

    def GetTrailerExtraHeaderInformation(self):
        self.trailer_header_calls += 1
        return [SimpleNamespace(Label=label) for label in self.trailer_labels]

    def GetTrailerExtraInformation(self, scan_number: int):
        return SimpleNamespace(Labels=self.trailer_labels, Values=[])


class _FakeFilter:
    def __init__(self, *, is_ms2: bool, precursor_mz: float) -> None:
        self.MSOrder = "Ms2" if is_ms2 else "Ms1"
        self.Filter = SimpleNamespace(
            Reactions=[SimpleNamespace(PrecursorMass=precursor_mz)]
        )


class _FakeScanFilterWithReaction:
    def __init__(self, *, precursor_mz: float) -> None:
        self.MSOrder = "Ms2"
        self.reaction = SimpleNamespace(PrecursorMass=precursor_mz)

    def GetReaction(self, index: int):
        if index != 0:
            raise IndexError(index)
        return self.reaction


class _FakeScan:
    def __init__(self, masses, intensities) -> None:
        self.Masses = masses
        self.Intensities = intensities


@pytest.mark.parametrize("value", ("0", "NaN", ""))
def test_unavailable_vendor_precursor_fields_do_not_replace_selected_mass(value):
    raw = _FakeRaw(
        filters={1: _FakeFilter(is_ms2=True, precursor_mz=300.2)},
        scans={1: _FakeScan([184.1], [100.0])},
    )
    raw.trailer_labels = ["Monoisotopic M/Z:", "Charge State:", "Master Scan Number:"]
    raw.GetTrailerExtraInformation = lambda _: SimpleNamespace(
        Labels=raw.trailer_labels,
        Values=[value, value, value],
    )
    event = next(RawFileHandle(raw, _fake_thermo(raw)).iter_ms2_scans(8.0, 8.0))
    assert event.parse_error is None
    assert event.scan.precursor_mz == 300.2
    assert event.scan.precursor_metadata.monoisotopic_mz is None
    assert event.scan.precursor_metadata.charge is None
    assert event.scan.precursor_metadata.master_scan_number is None


def test_ms2_trailer_headers_are_file_local_and_reused_across_windows() -> None:
    labels = [
        "Monoisotopic M/Z:",
        "Charge State:",
        "Master Scan Number:",
        "MS2 Isolation Width:",
        "Unused:",
    ]
    for file_index, file_labels in enumerate((labels, list(reversed(labels)))):
        mono = 300.1615 + file_index
        raw = _FakeRaw(
            filters={n: _FakeFilter(is_ms2=True, precursor_mz=mono) for n in (1, 2)},
            scans={n: _FakeScan([184.1], [100.0]) for n in (1, 2)},
        )
        raw.trailer_labels = file_labels
        values = {
            "Monoisotopic M/Z:": str(mono),
            "Charge State:": "1",
            "Master Scan Number:": "10",
            "MS2 Isolation Width:": "1.60",
            "Unused:": "not a number",
        }
        raw.GetTrailerExtraInformation = lambda _, values=values, raw=raw: (
            SimpleNamespace(Values=[values[label] for label in raw.trailer_labels])
        )
        handle = RawFileHandle(raw, _fake_thermo(raw))
        events = list(handle.iter_ms2_scans(8.0, 8.1))
        events.extend(handle.iter_ms2_scan_subset(8.0, 8.1, frozenset({2})))
        assert raw.trailer_header_calls == 1
        assert [event.scan_number for event in events] == [1, 2, 2]
        for event in events:
            assert event.parse_error is None
            metadata = event.scan.precursor_metadata
            assert metadata.monoisotopic_mz == mono
            assert metadata.charge == 1
            assert metadata.master_scan_number == 10
            assert metadata.isolation_width_da == 1.6

        raw.GetTrailerExtraInformation = lambda _: SimpleNamespace(Values=[])
        event = next(handle.iter_ms2_scans(8.0, 8.0))
        assert event.parse_error is None
        assert event.scan.precursor_metadata.monoisotopic_mz is None
        assert event.scan.precursor_metadata.charge is None
        assert event.scan.precursor_metadata.master_scan_number is None


def test_two_threads_select_the_dotnet_runtime_once_and_never_together():
    import threading
    import time

    selected, inside, most = [], [0], [0]

    class Pythonnet:
        @staticmethod
        def get_runtime_info():
            return selected[0] if selected else None

        @staticmethod
        def set_runtime(kind, **_kwargs):
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            time.sleep(0.1)
            selected.append(kind)
            inside[0] -= 1

    threads = [
        threading.Thread(
            target=raw_reader.dotnet_runtime_errors, args=(lambda _name: Pythonnet,)
        )
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert (most[0], selected) == (1, ["coreclr"])


@pytest.mark.parametrize("start", [8.0, 13.5])
def test_shared_index_keeps_sums_vendor_apex_order_and_source_binding(tmp_path, start):
    from xic_extractor.processing_identity import (
        build_local_acquisition_source_identity,
    )
    from xic_extractor.spectra.xic_models import XICRequest

    _write_expected_dlls(tmp_path)
    path = tmp_path / "sample.raw"
    path.write_bytes(b"original")

    def identity():
        return build_local_acquisition_source_identity(path)

    raw = _FakeRaw(
        filters={i: _FakeFilter(is_ms2=False, precursor_mz=0.0) for i in (1, 2)}
    )
    stop = start + 0.125
    midpoint = start + 0.0625
    raw.RunHeaderEx = SimpleNamespace(
        FirstSpectrum=1, LastSpectrum=2, StartTime=start, EndTime=stop
    )
    raw.RetentionTimeFromScanNumber = lambda scan: start if scan == 1 else stop
    raw.ScanNumberFromRetentionTime = lambda rt: 1 if rt < midpoint else 2
    raw.GetCentroidStream = lambda i, _: _FakeScan(
        [500.002, 500.0, 500.001, 700.0], [float(i), float(i), 0.5, -1.0]
    )

    opens = []
    imports = []
    thermo = _fake_thermo(raw)
    factory = thermo.raw_file_reader_adapter.FileFactory
    working_import = _working_imports()

    def import_module(name):
        imports.append(name)
        return working_import(name)

    def open_vendor(vendor_path):
        opens.append(vendor_path)
        raw.disposed = False
        return factory(vendor_path)

    thermo.raw_file_reader_adapter.FileFactory = open_vendor

    def handle(build):
        return open_raw(
            path,
            tmp_path,
            expected_acquisition_source=identity(),
            centroid_index_dir=tmp_path,
            build_centroid_index=build,
            _import_module=import_module,
            _thermo=thermo,
        )

    for build in (True, False):
        if not build:
            imports.clear()
        with handle(build) as h:
            assert h.acquisition_rt_bounds() == (start, stop)
            assert h.retention_time_for_scan(2) == stop
            assert h.scan_window_for_request(
                XICRequest(500.0, np.nextafter(midpoint, -np.inf), midpoint, 10.0)
            ) == (1, 2)
            (trace,) = h.extract_xic_many((XICRequest(500.0, start, stop, 10.0),))
            assert trace.rt.tolist() == [start, stop]
            assert trace.intensity.tolist() == [2.5, 4.5]
            assert h.ms1_centroid(stop, 500.0005, 500.0015) == (500.001, 0.5)
            assert len(opens) == 1
            if not build:
                assert imports == []
            assert h.ms1_centroid(stop, 499.0, 501.0) == (500.002, 2.0)
            assert h.ms1_centroid(start, 699.0, 701.0) == (700.0, -1.0)
            assert h.weakest_ms1_centroid(stop, 500.002) == 0.5
            assert h.weakest_ms1_centroid(stop, 700.0) is None
            assert len(opens) == (1 if build else 2)
        assert raw.disposed
    path.write_bytes(b"replaced")
    with pytest.raises(RawReaderError, match="another RAW"):
        handle(False)


@pytest.mark.parametrize("applied", [False, True])
def test_index_kernels_read_the_same_centroids(tmp_path, monkeypatch, applied):
    """Scans across several tiles; tied, zero, non-finite and out-of-order centroids."""
    from xic_extractor.configuration.mass_recalibration import MassRecalibrationResult
    from xic_extractor.processing_identity import (
        build_local_acquisition_source_identity,
    )
    from xic_extractor.raw import centroid_index

    if centroid_index.measurement_kernels() is None:
        pytest.skip("optional compiled kernels not installed")
    raw = tmp_path / "sample.raw"
    raw.write_bytes(b"original")
    source = build_local_acquisition_source_identity(raw)
    calibration = MassRecalibrationResult(outcome="applied" if applied else "disabled")
    rng = np.random.default_rng(3)
    count = 2 * centroid_index._TILE + 5
    times = np.arange(count) * 0.01
    spectra = []
    for i in range(count):
        masses = 500.0 + np.sort(rng.integers(0, 40, rng.integers(0, 12))) * 0.001
        signals = rng.integers(0, 3, len(masses)).astype(float)
        if i % 7 == 1:
            masses = masses[::-1].copy()
        if i % 11 == 2 and len(signals):
            signals[0] = np.nan
        flags = centroid_index.vendor_apex_flags(masses, signals)
        spectra.append((times[i], masses, signals, flags))
    folder = tmp_path / "index"
    centroid_index.write_centroid_index(
        folder,
        range(1, count + 1),
        iter(spectra),
        source,
        calibration,
        acquisition_rt_bounds=(0.0, float(times[-1])),
        first_scan=1,
        scan_times=times,
    )

    def read():
        index = centroid_index.CentroidIndex(folder, source, calibration)
        try:
            apexes = [
                repr(index.apex(scan, low, low + width))
                for scan in range(count + 2)
                for low, width in ((500.0, 0.04), (500.01, 0.005), (501.0, 1.0))
            ]
            around = [
                index.around(rt, reach)
                for rt in (-1.0, *times[::17], times[-1] + 1.0)
                for reach in (0, 4, 70)
            ]
            return apexes, [
                (*(c.tobytes() for c in columns), *(c.dtype for c in columns), middle)
                for *columns, middle in around
            ]
        finally:
            index.close()

    native = read()
    monkeypatch.setattr(centroid_index, "measurement_kernels", lambda: None)
    assert native == read()


def test_narrow_rt_screened_ms2_skips_full_raw_single_pass(monkeypatch):
    import xic_extractor.raw.targeted_bulk as targeted_bulk

    raw = SimpleNamespace(
        RunHeaderEx=SimpleNamespace(
            FirstSpectrum=1, LastSpectrum=1000, StartTime=0.0, EndTime=30.0
        ),
        ScanNumberFromRetentionTime=lambda rt: max(1, min(1000, int(rt / 30.0 * 1000))),
    )
    thermo = _fake_thermo(raw)
    handle = RawFileHandle(raw, thermo)

    called = []
    monkeypatch.setattr(
        targeted_bulk,
        "_read_single_pass",
        lambda *args, **kwargs: called.append((args, kwargs)),
    )
    assert (
        targeted_bulk.read_screened_ms2_single_pass(
            handle,
            10.0,
            11.0,
            losses=(116.0474,),
            max_radius=0.8,
            product_search_ppm=50.0,
            loss_tolerance_ppm=10.0,
            min_intensity_ratio=0.01,
        )
        is None
    )
    assert called == []
