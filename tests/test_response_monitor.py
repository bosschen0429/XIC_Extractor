"""Instrument response is assessed against prior, comparable injections only."""

from dataclasses import replace

import numpy as np
import pytest

from xic_extractor.configuration.paths import targets_template_path
from xic_extractor.configuration.targets import read_istd_targets
from xic_extractor.diagnostics.mass_monitor import OIL
from xic_extractor.diagnostics.response_monitor import (
    Injection,
    compare_response,
)
from xic_extractor.spectra.ms1_scan_index import MS1Scan


def injection(i, areas):
    return Injection(
        f"{i}.raw",
        f"2026-08-01T{i:02}:00",
        "A",
        ((0.0, 5.0),),
        tuple(areas),
        (),
        0,
        0,
        None,
        (),
    )


def test_baselines_never_include_the_current_or_future_injection():
    series = [injection(i, [100, 200, 100]) for i in range(4)]
    series.extend(injection(i, [50, 100, None]) for i in range(4, 9))
    results = compare_response(series)
    assert results[2]["signals"][0]["recent"] is None
    assert results[3]["signals"][0]["fixed"] is None
    first = results[4]
    assert first["signals"][0]["recent"] == 50
    assert first["signals"][1]["fixed"] == 50
    assert first["signals"][2]["fixed"] is None
    assert first["signals"][2]["missing"]
    assert first["low_count"] == 2
    assert results[-1]["signals"][0]["recent"] == 100
    assert results[-1]["signals"][0]["fixed"] == 50
    assert results[-1]["low_count"] == 2


def test_different_gradients_do_not_share_rolling_history():
    first = [injection(i, [100]) for i in range(4)]
    changed = replace(injection(5, [20]), gradient=((0.0, 90.0),))
    results = compare_response([*first, changed])
    assert results[-1]["signals"][0]["fixed"] is None
    assert results[-1]["signals"][0]["recent"] is None
    history = replace(injection(0, [200]), name="prior.raw", stamp="2025-01-01")
    rows = compare_response([*first, changed], history)
    assert rows[0]["signals"][0]["fixed"] == 50
    assert rows[-1]["signals"][0]["fixed"] is None


def test_monitor_uses_shared_peak_and_never_substitutes_a_competing_peak(
    tmp_path, monkeypatch
):
    from contextlib import nullcontext
    from datetime import datetime
    from types import SimpleNamespace

    from xic_extractor.applications import response_series
    from xic_extractor.raw.reader import ReplayMethod

    target = read_istd_targets(targets_template_path()).targets[0]
    monkeypatch.setattr(
        response_series,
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
            )
        )

    monkeypatch.setattr(response_series, "open_raw", raw)
    session = response_series.ResponseSeries()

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
    assert basic["rows"][4]["background_count"] > 0
    assert basic["rows"][4]["scan_gaps"] > 0
    rows = inspect(True)["rows"]
    shifted, competing = rows[-2:]
    assert shifted["signals"][0]["fixed"] == pytest.approx(100)
    assert not shifted["low_count"]
    assert competing["signals"][0]["missing"]
    assert not competing["low_count"]
    assert "area" not in shifted["signals"][0]
    assert inspect(False)["rows"] == basic["rows"]
    assert inspect(True)["rows"] == rows
    assert len(calls) == 2 * len(names)


def test_history_is_not_replaced_by_batch_when_incompatible_or_later():
    prior = [injection(i, [100]) for i in range(5)]
    future = injection(6, [500])
    for ref in (future, replace(future, stamp="2025", panel="B")):
        results = compare_response(prior[::-1], ref)
        assert results[-1]["fixed_names"] == []
        assert results[-1]["signals"][0]["recent"] == 100


def test_sparse_standards_and_background_do_not_create_false_loss():
    prior = [
        replace(
            injection(i, [100, 100 if i else None, 100 if i > 1 else None]),
            background=((100, 100, None), (100, None, None), (100, 100, 100)),
        )
        for i in range(4)
    ]
    now = replace(
        injection(4, [70, 71, 10]),
        background=((50, 50, None), (20, None, None), (10, 80, 80)),
    )
    row = compare_response([now, *prior])[-1]
    assert row["low_count"] == 1
    assert [s["fixed"] for s in row["signals"]] == [70, 71, None]
    assert row["background_count"] == 2
    assert row["background_low"] == [0]
    assert not compare_response([replace(now, areas=(100, 100, 100)), *prior])[-1][
        "low_count"
    ]


def test_shorter_acquisitions_compare_only_the_background_they_recorded():
    full = ((100, 100, 100),) * 3
    series = [
        replace(injection(i, []), background=full[:1] if i == 0 else full)
        for i in range(4)
    ]
    series.append(replace(injection(4, []), background=((40, 40, 100),) * 3))
    rows = compare_response(series)
    assert rows[-1]["background_low"] == [0, 5, 10]
    against_short = compare_response(series[1:], series[0])[-1]
    assert against_short["background_low"] == [0]
    assert against_short["background_count"] == 1


def test_monitor_uses_only_qc_files_and_waits_for_complete_files(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from xic_extractor.applications import response_series
    from xic_extractor.raw.errors import AcquisitionInProgress

    folder = tmp_path / "batch"
    folder.mkdir()
    for name in [
        "QC_sample_1",
        "pooled_QC2",
        "A_1",
        "A_STD",
        "A_SDO_LEK",
        "A_blank",
        "B_1",
    ]:
        (folder / f"{name}.raw").touch()
    assert {p.stem for p in response_series.response_files(folder, None)} == {
        "QC_sample_1",
        "pooled_QC2",
    }
    std = tmp_path / "SDO_LEK.raw"
    std.touch()
    with pytest.raises(ValueError, match="標準品"):
        response_series.response_files(folder, std)
    with pytest.raises(ValueError, match="另一批"):
        response_series.response_files(folder, folder / "pooled_QC2.raw")

    def acquiring():
        raise AcquisitionInProgress()

    monkeypatch.setattr(
        response_series,
        "open_raw",
        lambda *args: nullcontext(SimpleNamespace(completed_ms1_method=acquiring)),
    )
    monitor = response_series.ResponseSeries()

    def inspect():
        return monitor.inspect(folder, None, tmp_path, lambda *a: None, lambda: False)

    first = inspect()
    assert first["rows"] == [] and len(first["waiting"]) == 2
    reads = []

    def complete(path, dll, targets, config):
        reads.append(path)
        if path.name == "pooled_QC2.raw" and not path.stat().st_size:
            path.write_bytes(b"more")
        return replace(injection(1, [50] * len(targets)), name=path.name)

    monkeypatch.setattr(response_series, "_measure_file", complete)
    changed = inspect()
    assert changed["waiting"] == ["pooled_QC2.raw"]
    assert len(changed["rows"]) == 1
    assert len(inspect()["rows"]) == 2
    assert len(reads) == 3
    (folder / "QC_sample_1.raw").write_bytes(b"revised")
    assert len(inspect()["rows"]) == 2
    assert len(reads) == 4 and reads[-1].name == "QC_sample_1.raw"
