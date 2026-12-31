"""Known centroid offsets, timing boundaries and the no-decision contract."""

import json
from pathlib import Path

import numpy as np
import pytest

from xic_extractor.applications.instrument_check import measure_injection
from xic_extractor.applications.mass_replay import replay_payload
from xic_extractor.diagnostics.mass_monitor import (
    NANO_LC,
    OIL,
    TISSUE,
    ReferenceIon,
    ReferencePanel,
    mass_windows,
)
from xic_extractor.raw.lc_method import LCMethod
from xic_extractor.spectra.ms1_scan_index import MS1Scan

PANEL = ReferencePanel(
    "test",
    (ReferenceIon(300, 300), ReferenceIon(400, 400), ReferenceIon(500, 500)),
    (),
    (ReferenceIon(600, 600),),
)


def block(index, *masses, count=3):
    for n in range(count):
        yield MS1Scan(
            3 * index + n, index / 4 + n / 60, np.array(masses), np.ones(len(masses))
        )


def test_replay_confirms_at_second_complete_window_and_resets_on_gap():
    scans = [
        *block(0, 300.0036, 400.0048, 500),
        *block(1, 300.0036, 400.0048),
        *block(3, 300.0036, 400.0048),
        *block(4, 299.9964, 399.9952),
        *block(5, 299.9964, 399.9952),
    ]
    result = list(mass_windows(scans, PANEL, end_min=1.49))
    assert [w.end_seconds for w in result] == [15, 30, 45, 60, 75]
    assert [w.alert for w in result] == [False, True, False, False, False]
    assert result[0].ppm == pytest.approx(12)
    assert result[2].ppm is None
    assert result[-1].ppm == pytest.approx(-12)
    assert list(mass_windows(scans[:6], PANEL, end_min=0.5)) == result[:2]


def test_unresolved_or_sparse_ions_are_not_used_as_stable_references():
    scans = [
        *block(0, 300, 300.003, 400),
        *block(1, 300, 400, count=2),
        *block(2, 300, 400.0048),
        *block(3, 300, 400),
    ]
    windows = list(mass_windows(scans, PANEL, end_min=1))
    assert [w.ppm for w in windows] == [None, None, None, 0]
    assert windows[0].deviations == (None, 0, None, None)


def test_lc_samples_keep_their_own_clock_when_ms1_or_reference_ions_are_missing():
    from xic_extractor.raw.reader import InstrumentTrace

    traces = (
        InstrumentTrace("PCC_Temp °C", np.array([33.0]), np.array([0.25])),
        InstrumentTrace("CC_Temp °C", np.array([29.0, 26.0]), np.array([0.24, 0.51])),
        InstrumentTrace(
            "Pump_Pressure psi",
            np.array([1000, 2000, 8000, 1800]),
            np.array([0, 0.01, 0.22, 0.25]),
        ),
    )
    scans = [*block(0, 300), *block(2, 300, 400, count=1)]
    read = list(mass_windows(scans, PANEL, end_min=0.75))
    a, b, c = replay_payload(PANEL, read, traces, ())["windows"]
    assert a["ppm"] is None
    assert (a["scan_count"], a["last_scan"], a["interval_s"]) == (3, 2, 1)
    assert (a["pressure_psi"], a["temperature_c"]) == (2000, 29)
    assert (b["scan_count"], b["last_scan"], b["interval_s"]) == (0, None, None)
    assert (b["pressure_psi"], b["temperature_c"]) == (1800, None)
    assert (c["scan_count"], c["last_scan"], c["interval_s"]) == (1, 6, None)
    assert (c["pressure_psi"], c["temperature_c"]) == (None, 26)


def test_supplement_only_fills_the_30_to_40_minute_gap_and_preserves_disagreement():
    scans = [
        *block(119, 300, 600),
        *block(120, 300, 600),
        *block(121, 300, 400.0048, 600),
        *block(159, 300, 600),
        *block(160, 300, 600),
    ]
    windows = list(mass_windows(scans, PANEL, end_min=41))
    assert [w.ppm for w in windows[119:122]] == [None, 0, None]
    assert [w.supplemented for w in windows[119:122]] == [False, True, False]
    assert [w.ppm for w in windows[159:161]] == [0, None]


def test_sparse_tissue_windows_need_support_outside_the_741_isotope_series():
    def shifted(*masses):
        return [mz * (1 + 12e-6) for mz in masses]

    isotope, support = (ref.baseline for ref in TISSUE.supplemental[1:3])
    scans = [
        *block(147, *shifted(isotope, 742.08605957, 742.75454712)),
        *block(148, *shifted(support, isotope)),
        *block(149, *shifted(support, isotope)),
    ]
    a, b, c = list(mass_windows(scans, TISSUE, end_min=37.5))[-3:]
    assert a.ppm is None
    assert b.ppm == pytest.approx(12, abs=0.001)
    assert not b.alert and c.alert


THEORETICAL_MZ = {
    "D5": 371.10123,
    "D5 碎片": 355.06993,
    "D4": 297.08244,
    "DIOP 等": 391.28429,
    "DINCH": 425.36254,
    "棕櫚醯胺": 256.26349,
    "甲酸鈉簇": 430.91377,
}


@pytest.mark.parametrize("panel", [OIL, TISSUE, NANO_LC], ids=lambda p: p.label)
def test_an_accurate_instrument_reads_zero_in_every_reference_group(panel):
    identified = [ref for ref in panel.references if ref.candidate]
    assert len(identified) >= 5
    for ref in identified:
        theoretical = THEORETICAL_MZ[ref.candidate.label]
        assert (ref.baseline / theoretical - 1) * 1e6 == pytest.approx(0, abs=0.5)


NANO_METHOD = """Orbitrap Fusion Lumos Method Summary
0.000 [min] Run
PumpModule.LoadingPump.%B.Value: 50.0 [%]
PumpModule.LoadingPump.Flow.Nominal: 1.0 [µl/min]
PumpModule.NC_Pump.Flow.Nominal: 0.400 [µl/min]
PumpModule.NC_Pump.%B.Value: 1.0 [%]
39.200 [min]
PumpModule.NC_Pump.%B.Value: 30.0 [%]
70.100 [min]
PumpModule.NC_Pump.%B.Value: 1.0 [%]
Divert Valve A
Time (min)|       Position|
0|            1-2|
2.5|            1-6|
65|            1-2|
Application Mode = Small Molecule
		Scan tMSn
"""


@pytest.mark.parametrize(
    ("filters", "ions", "label"),
    [
        (["125.0000-600.0000"], 5, "nanoLC 125–600 m/z"),
        (["300.0000-1000.0000"], 4, "nanoLC 300–1000 m/z"),
        (["400.0000-1000.0000"], None, None),
        (["197.0777-700.0000", "140.0000-600.0000"], None, None),
    ],
)
def test_nano_lc_uses_its_own_references_and_analytical_pump(
    tmp_path: Path, monkeypatch, filters, ions, label
):
    from types import SimpleNamespace

    from xic_extractor.applications.mass_replay import reference_panel
    from xic_extractor.raw import reader

    path = tmp_path / "nano.raw"
    path.touch()
    items = [
        SimpleNamespace(
            MSOrder=1, ToString=lambda span=span: f"FTMS + p NSI Full ms [{span}]"
        )
        for span in filters
    ]
    raw = SimpleNamespace(
        InAcquisition=False,
        GetFilters=lambda: items,
        GetInstrumentData=lambda: SimpleNamespace(Model="Orbitrap Fusion Lumos"),
        InstrumentMethodsCount=1,
        GetInstrumentMethod=lambda _: NANO_METHOD,
        RunHeaderEx=SimpleNamespace(StartTime=0, EndTime=70.1),
        Dispose=lambda: None,
    )
    monkeypatch.setattr(
        reader, "_open_vendor_raw", lambda *args: (raw, SimpleNamespace(ms1_order=1))
    )
    with reader.open_raw(path, tmp_path) as handle:
        method = handle.completed_ms1_method()
    assert method.lc.flow_ul_min == ((0.0, 0.4),)
    assert method.lc.gradient == ((0.0, 1.0), (39.2, 30.0), (70.1, 1.0))
    assert method.waste == ((0.0, 2.5), (65.0, float("inf")))
    assert method.prm
    if ions is None:
        with pytest.raises(ValueError, match="尚不支援"):
            reference_panel(method, 70.1)
        return
    panel = reference_panel(method, 70.1)
    assert (len(panel.references), panel.label) == (ions, label)


@pytest.mark.parametrize(
    ("filters", "easy_ic", "label"),
    [
        (["197.0777-1000.0000"], True, "197–1000 m/z · Easy-IC"),
        (
            ["197.0777-700.0000", "140.0000-600.0000"],
            True,
            "140–600 m/z + 197–700 m/z · Easy-IC",
        ),
        (["300.0000-1000.0000"], True, None),
        (["197.0777-700.0000", "300.0000-1000.0000"], True, None),
        (["197.0777-1000.0000"], False, None),
    ],
)
def test_easy_ic_scans_are_read_when_they_reach_every_reference(
    filters, easy_ic, label
):
    from xic_extractor.applications.mass_replay import reference_panel
    from xic_extractor.raw.reader import ReplayMethod

    method = ReplayMethod(
        "Orbitrap Fusion Lumos",
        {f"FTMS + p ESI Full ms [{span}]" for span in filters},
        easy_ic,
        LCMethod(60, (), ()),
    )
    if label is None:
        with pytest.raises(ValueError, match="尚不支援"):
            reference_panel(method, 60)
        return
    panel = reference_panel(method, 60)
    assert (panel.references, panel.label) == (OIL.references, label)


@pytest.mark.parametrize(
    ("read", "scan_count", "waste", "prm", "reason"),
    [
        (5, 10, (), True, ""),
        (4, 10, (), True, "背景離子太少"),
        (4, 10, ((0.0, 0.5),), False, ""),
        (0, 10, (), False, "沒有讀到背景離子"),
        (0, 2, (), False, "MS1 掃描太少"),
        (0, 2, (), True, "PRM"),
        (2, 10, ((0.0, 2.5),), False, "整針轉至廢液"),
    ],
)
def test_run_read_for_less_than_half_its_time_says_why(
    read, scan_count, waste, prm, reason
):
    from xic_extractor.applications.mass_replay import unread_reason
    from xic_extractor.diagnostics.mass_monitor import MassWindow
    from xic_extractor.raw.reader import ReplayMethod

    windows = [
        MassWindow(
            (i + 1) * 15,
            (),
            0.0 if i >= 10 - read else None,
            False,
            False,
            scan_count,
            None,
            None,
        )
        for i in range(10)
    ]
    method = ReplayMethod("", set(), True, LCMethod(60, (), ()), waste, prm)
    assert unread_reason(windows, method) == reason


def test_nano_lc_readings_come_from_the_analytical_pump_and_oven():
    from xic_extractor.raw.reader import InstrumentTrace

    at = np.array([0.1])
    traces = (
        InstrumentTrace("LoadingPump_Pressure psi", np.array([5.0]), at),
        InstrumentTrace("NC_Pump_Pressure psi", np.array([3800.0]), at),
        InstrumentTrace("ColumnOven_Temp °C", np.array([35.0]), at),
    )
    empty = list(mass_windows([], PANEL, end_min=0.25))
    (window,) = replay_payload(PANEL, empty, traces, ())["windows"]
    assert (window["pressure_psi"], window["temperature_c"]) == (3800, 35)


@pytest.mark.parametrize("minutes", [0.5, 25, 120])
def test_replay_covers_the_whole_run_at_any_acquisition_length(
    tmp_path: Path, monkeypatch, minutes
):
    path = tmp_path / "sample.raw"
    path.touch()
    _replay_source(monkeypatch, minutes)
    data = json.loads(measure_injection(path, tmp_path).replay)
    assert data["panel"] == OIL.label
    assert data["windows"][-1]["end"] == minutes * 60
    assert data["windows"][-1]["ppm"] == pytest.approx(12)


def test_run_without_a_complete_window_is_reported(tmp_path: Path, monkeypatch):
    path = tmp_path / "sample.raw"
    path.touch()
    _replay_source(monkeypatch, 0.2)
    result = measure_injection(path, tmp_path)
    assert "不足 15 秒" in result.unread and not result.replay_id


def _replay_source(monkeypatch, minutes):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from xic_extractor.applications import instrument_check
    from xic_extractor.raw.reader import ReplayMethod

    method = ReplayMethod(
        "Orbitrap Fusion Lumos",
        {"FTMS + p ESI Full ms [197.0777-800.0000]"},
        True,
        LCMethod(minutes, ((0.0, 5.0), (minutes, 95.0)), ()),
    )
    masses = [ref.baseline * (1 + 12e-6) for ref in OIL.references[:2]]
    raw = SimpleNamespace(
        completed_ms1_method=lambda: method,
        acquisition_rt_bounds=lambda: (0, minutes),
        read_ms1_scan_index=lambda *, centroid: list(
            block(int(minutes * 4) - 1, *masses)
        ),
    )
    monkeypatch.setattr(instrument_check, "open_raw", lambda *_: nullcontext(raw))
    monkeypatch.setattr(
        instrument_check, "read_raw_instrument_traces", lambda *a, **kw: ()
    )


@pytest.mark.parametrize(
    ("in_progress", "mode", "method_count", "reason"),
    [
        (True, "Positive", 0, "仍在採集"),
        (False, "Negative", 1, "尚不支援"),
        (False, "FTMS + p ESI Full ms [240.0000-1000.0000]", 0, "MS 方法"),
    ],
)
def test_incompatible_raw_is_closed_before_reading_spectra(
    tmp_path: Path, monkeypatch, in_progress, mode, method_count, reason
):
    from types import SimpleNamespace

    from xic_extractor.raw import reader

    path = tmp_path / "sample.raw"
    path.touch()
    closed = []
    item = SimpleNamespace(MSOrder=1, ToString=lambda: mode)
    raw = SimpleNamespace(
        InAcquisition=in_progress,
        GetFilters=lambda: [item],
        GetInstrumentData=lambda: SimpleNamespace(Model="Orbitrap Fusion Lumos"),
        InstrumentMethodsCount=method_count,
        GetInstrumentMethod=lambda _: "Orbitrap Fusion Lumos Method Summary",
        RunHeaderEx=SimpleNamespace(StartTime=0, EndTime=60),
        Dispose=lambda: closed.append(True),
    )
    monkeypatch.setattr(
        reader, "_open_vendor_raw", lambda *args: (raw, SimpleNamespace(ms1_order=1))
    )
    if mode == "Negative":
        result = measure_injection(path, tmp_path)
        assert reason in result.unread and not result.replay_id
    else:
        with pytest.raises(ValueError, match=reason):
            measure_injection(path, tmp_path)
    assert closed == [True]
