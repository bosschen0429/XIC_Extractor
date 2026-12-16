"""Known centroid offsets, timing boundaries and the no-decision contract."""

from pathlib import Path

import numpy as np
import pytest

from xic_extractor.applications.mass_replay import replay_payload, replay_raw
from xic_extractor.diagnostics.mass_monitor import (
    OIL,
    TISSUE,
    ReferenceIon,
    ReferencePanel,
    mass_windows,
)
from xic_extractor.spectra.ms1_scan_index import MS1Scan

PANEL = ReferencePanel(
    "test",
    (ReferenceIon(300, 300), ReferenceIon(400, 400), ReferenceIon(500, 500)),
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
    a, b, c = replay_payload(PANEL, scans, 0.75, traces, ())["windows"]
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

    scans = [
        *block(147, *shifted(741.75201416, 742.08605957, 742.75454712)),
        *block(148, *shifted(321.13191223, 741.75201416)),
        *block(149, *shifted(321.13191223, 741.75201416)),
    ]
    a, b, c = list(mass_windows(scans, TISSUE, end_min=37.5))[-3:]
    assert a.ppm is None
    assert b.ppm == pytest.approx(12, abs=0.001)
    assert not b.alert and c.alert


@pytest.mark.parametrize("minutes", [0.5, 25, 120])
def test_replay_covers_the_whole_run_at_any_acquisition_length(
    tmp_path: Path, monkeypatch, minutes
):
    path = tmp_path / "sample.raw"
    path.touch()
    _replay_source(monkeypatch, minutes)
    data = replay_raw(path, tmp_path)
    assert data["panel"] == OIL.label
    assert data["windows"][-1]["end"] == minutes * 60
    assert data["windows"][-1]["ppm"] == pytest.approx(12)


def test_run_without_a_complete_window_is_reported(tmp_path: Path, monkeypatch):
    path = tmp_path / "sample.raw"
    path.touch()
    _replay_source(monkeypatch, 0.2)
    with pytest.raises(ValueError, match="不足 15 秒"):
        replay_raw(path, tmp_path)


def _replay_source(monkeypatch, minutes):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from xic_extractor.applications import mass_replay
    from xic_extractor.raw.reader import ReplayMethod

    method = ReplayMethod(
        "Orbitrap Fusion Lumos",
        {"FTMS + p ESI Full ms [197.0777-800.0000]"},
        True,
        ((0.0, 5.0), (minutes, 95.0)),
    )
    masses = [ref.baseline * (1 + 12e-6) for ref in OIL.references[:2]]
    raw = SimpleNamespace(
        completed_ms1_method=lambda: method,
        acquisition_rt_bounds=lambda: (0, minutes),
        read_ms1_scan_index=lambda *, centroid: list(
            block(int(minutes * 4) - 1, *masses)
        ),
    )
    monkeypatch.setattr(mass_replay, "open_raw", lambda *_: nullcontext(raw))
    monkeypatch.setattr(mass_replay, "read_raw_instrument_traces", lambda *a, **kw: ())


@pytest.mark.parametrize(
    ("in_progress", "mode", "method_count", "reason"),
    [
        (True, "Positive", 0, "仍在採集"),
        (False, "Negative", 1, "掃描或校正設定"),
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
    with pytest.raises(ValueError, match=reason):
        replay_raw(path, tmp_path)
    assert closed == [True]
