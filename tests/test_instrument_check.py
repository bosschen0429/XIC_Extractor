"""One batch check: each finding stands alone and an unread run is never called fine."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest

from tests.injection_timeline_fixtures import header
from xic_extractor.applications import instrument_check
from xic_extractor.configuration.paths import targets_template_path
from xic_extractor.configuration.targets import read_istd_targets
from xic_extractor.diagnostics.mass_monitor import OIL
from xic_extractor.raw.errors import AcquisitionInProgress, RawReaderError
from xic_extractor.raw.reader import InstrumentTrace, ReplayMethod
from xic_extractor.spectra.ms1_scan_index import MS1Scan

LUMOS = ReplayMethod(
    "Orbitrap Fusion Lumos",
    {"FTMS + p ESI Full ms [197.0777-800.0000]"},
    True,
    ((0.0, 5.0),),
)


def readable_headers(monkeypatch, runs, traces=lambda path: ()):
    def read(path, dll):
        if path.stem not in runs:
            raise RawReaderError("無法讀取檔頭")
        return replace(header(path.stem, *runs[path.stem]), raw_path=str(path))

    monkeypatch.setattr(instrument_check, "read_raw_injection_header", read)
    monkeypatch.setattr(
        instrument_check,
        "read_raw_instrument_traces",
        lambda path, *a, **kw: traces(path),
    )


def check(folder, dll, *, historical=None, include_istd=False, session=None):
    return (session or instrument_check.InstrumentCheck()).inspect(
        folder,
        historical,
        dll,
        lambda *a: None,
        lambda: False,
        include_istd=include_istd,
    )


def test_standards_use_the_shared_peak_and_never_a_competing_one(tmp_path, monkeypatch):
    target = read_istd_targets(targets_template_path()).targets[0]
    monkeypatch.setattr(
        instrument_check,
        "read_istd_targets",
        lambda path: SimpleNamespace(targets=[target]),
    )
    names = ["QC1", "QC2", "QC3", "QC4", "QC5", "QC6"]
    for name in names:
        (tmp_path / f"{name}.raw").touch()
    calls = []

    def raw(path, dll):
        number = int(path.stem[-1])
        method = ReplayMethod(
            "Orbitrap Fusion Lumos",
            {"FTMS + p ESI Full ms [197.0777-800.0000]"},
            True,
            ((0.0, 5.0),),
        )

        def scans(*, centroid):
            calls.append(path)
            assert centroid
            assert target.expected_rt_min is not None
            shift = 24 if number == 5 else 0
            for n in range(-180, 180):
                t = target.expected_rt_min + n / 60
                pairs = [(r.baseline, 20) for r in OIL.references[:2]]
                main = 100 if number != 6 else 0.1
                if abs(n) <= 12:
                    pairs.append((target.mz, main * np.exp(-0.5 * (n / 3) ** 2)))
                if number == 6 and abs(n + 55) <= 12:
                    pairs.append((target.mz, 100 * np.exp(-0.5 * ((n + 55) / 3) ** 2)))
                mz, intensity = zip(*sorted(pairs), strict=True)
                yield MS1Scan(
                    n + 181, t, np.array(mz) * (1 + shift * 1e-6), np.array(intensity)
                )

        return nullcontext(
            SimpleNamespace(
                completed_ms1_method=lambda: method,
                acquisition_rt_bounds=lambda: (0, 60),
                sample_header=SimpleNamespace(creation_date=datetime(2026, 1, number)),
                read_ms1_scan_index=lambda **kw: tuple(scans(**kw)),
                ms1_centroid=lambda *_: None,
            )
        )

    monkeypatch.setattr(instrument_check, "open_raw", raw)
    readable_headers(monkeypatch, {name: (i * 62, 60) for i, name in enumerate(names)})
    session = instrument_check.InstrumentCheck()

    def inspect(enabled):
        return session.inspect(
            tmp_path,
            None,
            tmp_path,
            lambda *a: None,
            lambda: False,
            include_istd=enabled,
        )

    basic = inspect(False)
    assert not basic["labels"] and not basic["skipped"]
    assert basic["rows"][4]["max_ppm"] == pytest.approx(24)
    assert basic["rows"][4]["shift_windows"] > 0
    assert basic["rows"][4]["comparison"]["background_count"] > 0
    assert basic["rows"][4]["scan_gaps"] > 0
    rows = inspect(True)["rows"]
    shifted, competing = (row["comparison"] for row in rows[-2:])
    assert [f["text"] for f in rows[-1]["findings"] if f["pending"]] == [
        f"內標 {target.label} 待確認"
    ]
    assert shifted["signals"][0]["fixed"] == pytest.approx(100)
    assert not shifted["low_count"]
    assert competing["signals"][0]["missing"]
    assert not competing["low_count"]
    assert "area" not in shifted["signals"][0]
    assert inspect(False)["rows"] == basic["rows"]
    assert inspect(True)["rows"] == rows
    assert len(calls) == 2 * len(names)


def replayable(minutes, ppm, *, method=LUMOS, gap=()):
    masses = np.array([r.baseline for r in OIL.references[:2]]) * (1 + ppm * 1e-6)
    return SimpleNamespace(
        completed_ms1_method=lambda: method,
        acquisition_rt_bounds=lambda: (0, minutes),
        sample_header=SimpleNamespace(creation_date=datetime(2026, 1, 1)),
        read_ms1_scan_index=lambda *, centroid: tuple(
            MS1Scan(i + 1, i / 12 + 0.01, masses, np.ones(2))
            for i in range(int(minutes * 12))
            if i // 3 not in gap
        ),
    )


def test_each_check_survives_the_others_failing(tmp_path, monkeypatch):
    runs = {
        "A": (0, 60),
        "B": (62, 60),
        "QC_C": (124, 60),
        "D": (186, 60),
        "E": (248, 60),
    }
    raws = {
        "A": replayable(5, 20, gap=(12, 13)),
        "B": replayable(5, 0, method=ReplayMethod("Orbitrap Astral", set(), True, ())),
        "QC_C": replayable(
            5, 0, method=ReplayMethod(LUMOS.model, LUMOS.filters, True, ())
        ),
        "D": replayable(5, 0),
        "E": replayable(
            5, 0, method=replace(LUMOS, waste=((0.0, float("inf")),)), gap=range(20)
        ),
    }
    for name in [*runs, "acquiring", "broken"]:
        (tmp_path / f"{name}.raw").touch()

    def acquiring():
        raise AcquisitionInProgress()

    raws["acquiring"] = SimpleNamespace(completed_ms1_method=acquiring)
    raws["broken"] = SimpleNamespace(completed_ms1_method=lambda: LUMOS)
    monkeypatch.setattr(
        instrument_check, "open_raw", lambda path, dll: nullcontext(raws[path.stem])
    )
    readable_headers(
        monkeypatch,
        runs,
        lambda path: (InstrumentTrace("CC_Temp °C", np.array([25.0, 26.0])),),
    )
    result = check(tmp_path, tmp_path)
    assert result["waiting"] == ["acquiring.raw"]
    assert [s["name"] for s in result["skipped"]] == ["broken.raw"]
    shifted, unsupported, no_gradient, fine, wasted = result["rows"]
    assert wasted["mass_error"] == "整針轉至廢液"
    assert [f["lane"] for f in shifted["findings"]] == ["質量偏移", "掃描缺口"]
    assert shifted["shift_min"] == 4
    assert shifted["findings"][1]["text"] == "不到 1 分鐘沒有 MS1 掃描"
    assert "Lumos" in unsupported["mass_error"] and not unsupported["replay_id"]
    assert unsupported["channels"][0]["values"][:2] == [25.0, 25.5]
    assert no_gradient["comparison_gap"] == "讀不到方法梯度"
    assert no_gradient["max_ppm"] == pytest.approx(0, abs=1e-6)
    assert no_gradient["comparison"] is None
    assert not fine["findings"] and not fine["mass_error"]


def test_column_readings_name_the_channel_and_direction(tmp_path, monkeypatch):
    runs = {f"S{i}": (i * 62, 60) for i in range(9)}
    for name in runs:
        (tmp_path / f"{name}.raw").touch()

    def channels(path):
        number = int(path.stem[1])
        usual = 25 + number % 3 / 100
        start = 18.0 if number == 4 else usual
        return (
            InstrumentTrace("CC_Temp °C", np.array([start, usual])),
            InstrumentTrace("Pump_Pressure psi", np.array([900.0, 1000.0])),
        )

    readable_headers(monkeypatch, runs, channels)
    result = check(tmp_path, None)
    flagged = {r["name"]: r["findings"] for r in result["rows"] if r["findings"]}
    assert list(flagged) == ["S4"]
    assert [f["text"] for f in flagged["S4"]] == [
        "管柱溫度起點比前後同方法的針低 7.0 °C"
    ]
    assert flagged["S4"][0]["lane"] == "管柱溫度"
    assert {r["mass_error"] for r in result["rows"]} == {"需要 RawFileReader"}


def test_flow_is_never_reported_as_column_temperature(tmp_path, monkeypatch):
    runs = {f"S{i}": (i * 62, 60) for i in range(9)}
    for name in runs:
        (tmp_path / f"{name}.raw").touch()

    def channels(path):
        number = int(path.stem[1])
        start = 100.0 if number == 4 else 300 + number % 3 / 100
        return (InstrumentTrace("NC_Pump_Flow nl/min", np.array([start, 300.0])),)

    readable_headers(monkeypatch, runs, channels)
    result = check(tmp_path, None)
    (finding,) = result["rows"][4]["findings"]
    assert finding["lane"] == "其他通道"
    assert finding["text"] == "NC_Pump_Flow 起點比前後同方法的針低 200.0 nl/min"
    assert finding["lane"] in {lane["name"] for lane in result["lanes"]}


def test_unreadable_channels_keep_the_mass_check(tmp_path, monkeypatch):
    (tmp_path / "A.raw").touch()

    def broken(path):
        raise RawReaderError("通道損壞")

    monkeypatch.setattr(
        instrument_check, "open_raw", lambda path, dll: nullcontext(replayable(5, 20))
    )
    readable_headers(monkeypatch, {"A": (0, 60)}, broken)
    (row,) = check(tmp_path, tmp_path)["rows"]
    assert not row["mass_error"] and not row["channels"]
    assert row["shift_min"] == 4.75


def test_qc_is_only_compared_within_the_same_scan_range(tmp_path, monkeypatch):
    runs = {f"QC{i}": (i * 62, 60) for i in range(1, 6)}
    for name in runs:
        (tmp_path / f"{name}.raw").touch()

    def opened(path, dll):
        low = "197.4000" if path.stem == "QC5" else "197.0777"
        method = replace(LUMOS, filters={f"FTMS + p ESI Full ms [{low}-800.0000]"})
        return nullcontext(replayable(5, 0, method=method))

    monkeypatch.setattr(instrument_check, "open_raw", opened)
    readable_headers(monkeypatch, runs)
    rows = check(tmp_path, tmp_path)["rows"]
    names = [row["comparison"]["recent_names"] for row in rows]
    assert names[3] == ["QC1", "QC2", "QC3"]
    assert names[4] == []


def test_unchanged_runs_are_not_read_again(tmp_path, monkeypatch):
    folder = tmp_path / "batch"
    folder.mkdir()
    runs = {"QC1": (0, 60), "S2": (62, 60)}
    for name in runs:
        (folder / f"{name}.raw").touch()
    readable_headers(monkeypatch, runs)
    reads = []

    def opened(path, dll):
        reads.append(path.stem)
        if path.stem == "S2" and reads.count("S2") == 1:
            path.write_bytes(b"still growing")
        return nullcontext(replayable(2, 0))

    monkeypatch.setattr(instrument_check, "open_raw", opened)
    session = instrument_check.InstrumentCheck()
    first = check(folder, tmp_path, session=session)
    assert first["waiting"] == ["S2.raw"] and len(first["rows"]) == 1
    second = check(folder, tmp_path, session=session)
    assert [r["name"] for r in second["rows"]] == ["QC1", "S2"]
    assert reads == ["QC1", "S2", "S2"]
    kept = second["rows"][0]["replay_id"]
    assert kept == first["rows"][0]["replay_id"]
    assert '"windows"' in session.replay(kept)
    (folder / "QC1.raw").write_bytes(b"revised")
    check(folder, tmp_path, session=session)
    with pytest.raises(ValueError, match="重新檢查"):
        session.replay(kept)


def test_historical_qc_must_be_a_comparable_run_from_another_batch(tmp_path):
    folder = tmp_path / "batch"
    folder.mkdir()
    for path in (folder / "QC1.raw", tmp_path / "SDO_LEK.raw", tmp_path / "QC0.raw"):
        path.touch()
    for name, reason in [
        ("SDO_LEK.raw", "標準品"),
        ("batch/QC1.raw", "另一批"),
        ("absent.raw", "歷史 QC RAW"),
    ]:
        with pytest.raises(ValueError, match=reason):
            check(folder, tmp_path, historical=tmp_path / name)
    with pytest.raises(ValueError, match="RawFileReader"):
        check(folder, None, historical=tmp_path / "QC0.raw")
