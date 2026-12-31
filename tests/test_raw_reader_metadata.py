from datetime import datetime
from types import SimpleNamespace

import pytest

from xic_extractor.raw.reader import (
    RawFileHandle,
    RawSampleHeader,
    _ThermoApi,
    _to_python_datetime,
)


def test_to_python_datetime() -> None:
    assert _to_python_datetime(None) is None
    assert _to_python_datetime("invalid") is None

    fake_dt = SimpleNamespace(
        Year=2026,
        Month=1,
        Day=9,
        Hour=18,
        Minute=6,
        Second=51,
        Millisecond=960,
    )
    py_dt = _to_python_datetime(fake_dt)
    assert py_dt == datetime(2026, 1, 9, 18, 6, 51, 960000)


@pytest.mark.parametrize("raw_file", [r"C:\data\sample_a.raw", "/data/sample_a.raw"])
def test_raw_file_handle_sample_header(raw_file: str) -> None:
    fake_info = SimpleNamespace(
        SampleName="Sample_A",
        SampleId="ID_123",
        SampleType="Unknown",
        Comment="Test comment",
        InstrumentMethodFile=r"C:\methods\wash.meth",
    )
    fake_raw = SimpleNamespace(
        SampleInformation=fake_info,
        CreationDate=SimpleNamespace(
            Year=2026, Month=3, Day=15, Hour=10, Minute=30, Second=0, Millisecond=0
        ),
        FileName=raw_file,
        Dispose=lambda: None,
    )
    fake_thermo = _ThermoApi(
        raw_file_reader_adapter=None,
        device_ms=None,
        ms2_order=None,
    )
    handle = RawFileHandle(fake_raw, fake_thermo)
    header = handle.sample_header

    assert isinstance(header, RawSampleHeader)
    assert header.raw_path == raw_file
    assert header.raw_stem == "sample_a"
    assert header.sample_name == "Sample_A"
    assert header.sample_id == "ID_123"
    assert header.sample_type == "Unknown"
    assert header.creation_date == datetime(2026, 3, 15, 10, 30, 0)
    assert header.comment == "Test comment"
    assert header.instrument_method == r"C:\methods\wash.meth"


def test_dda_filters_keep_dynamic_exclusion_separate_from_targeted_tolerance():
    methods = [
        """Orbitrap Fusion Lumos Method Summary
  Filter DynamicExclusion
    Mass Tolerance = ppm
    Mass tolerance low = 70
    Mass tolerance high = 70
  Filter TargetedInclusionMassList
    Mass tolerance low = 12
    Mass tolerance high = 8
    Mass Tolerance = ppm
  Filter IntensityThreshold
    Maximum Intensity = 1E+20
    Minimum Intensity = 3.5E+04
    Intensity Filter Type = IntensityThreshold
  Scan ddMSnScan
    Minimum Intensity = 6
"""
    ]
    raw = SimpleNamespace(
        RunHeaderEx=SimpleNamespace(StartTime=0, EndTime=60),
        InstrumentMethodsCount=1,
        GetInstrumentMethod=methods.__getitem__,
    )
    handle = RawFileHandle(raw, _ThermoApi(None, None, None))
    assert handle.dda_method()[0] == {
        "intensity_threshold": 35000,
        "inclusion_tolerance_ppm": 12,
    }
    methods[0] += """  Filter TargetedExclusionMassList
    Mass tolerance high = 14
    Mass tolerance low = 17
    Mass Tolerance = ppm
  Filter IntensityThreshold
    Minimum Intensity = 2E+04
  Filter TargetedInclusionMassList
    Mass Tolerance = Da
    Mass tolerance high = 1
    Mass tolerance low = 1
"""
    assert handle.dda_method()[0] == {"exclusion_tolerance_ppm": 17}


def test_dda_and_replay_use_the_same_analytical_method():
    lines = """Orbitrap Fusion Lumos Method Summary
0.000 [min] Run
PumpModule.Pump.Flow.Nominal: 0.200 [ml/min]
PumpModule.Pump.%B.Value: 0.5 [%]
10.000 [min]
PumpModule.Pump.Flow.Nominal: 200 [µl/min]
PumpModule.Pump.%B.Value: 99.5 [%]
12.100 [min]
PumpModule.Pump.Flow.Nominal: 300 [µl/min]
PumpModule.Pump.%B.Value: 0.5 [%]"""
    raw = SimpleNamespace(
        InAcquisition=False,
        GetFilters=lambda: [],
        GetInstrumentData=lambda: SimpleNamespace(Model="Orbitrap Fusion Lumos"),
        RunHeaderEx=SimpleNamespace(StartTime=0.001, EndTime=60.012),
        InstrumentMethodsCount=1,
        GetInstrumentMethod=lambda _: lines,
    )
    handle = RawFileHandle(raw, _ThermoApi(None, None, None))
    _, lc = handle.dda_method()
    assert lc == handle.completed_ms1_method().lc
    assert lc.gradient == ((0, 0.5), (10, 99.5), (12.1, 0.5))
    assert lc.flow_ul_min == ((0, 200), (10, 200), (12.1, 300))
    assert lc.duration_min == 60
    lines = lines.replace("300 [µl/min]", "300 [unknown]")
    assert handle.dda_method()[1].missing
    lines = lines.replace("12.100 [min]", "9.000 [min]")
    assert not handle.dda_method()[1].gradient
