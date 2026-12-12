"""Instrument response is assessed against prior, comparable injections only."""

from dataclasses import replace

import numpy as np
import pytest

from xic_extractor.configuration.paths import targets_template_path
from xic_extractor.configuration.targets import read_istd_targets
from xic_extractor.diagnostics.mass_monitor import OIL
from xic_extractor.diagnostics.response_monitor import (
    Injection,
    Signal,
    compare_response,
    measure_response,
)
from xic_extractor.spectra.ms1_scan_index import MS1Scan


def injection(i, areas, role="qc"):
    return Injection(
        f"{i}.raw",
        f"2026-08-01T{i:02}:00",
        role,
        "A",
        ((0.0, 5.0),),
        tuple(Signal(v, 9.0) if v else None for v in areas),
        (),
        0,
        0,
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


def test_qc_and_samples_and_gradients_do_not_share_rolling_history():
    first = [injection(i, [100]) for i in range(4)]
    changed = replace(injection(5, [20]), gradient=((0.0, 90.0),))
    results = compare_response([*first, injection(4, [10], "sample"), changed])
    for row in results[-2:]:
        assert row["signals"][0]["fixed"] is None
        assert row["signals"][0]["recent"] is None
    history = replace(injection(0, [200]), name="prior.raw", stamp="2025-01-01")
    rows = compare_response([*first, changed], history)
    assert rows[0]["signals"][0]["fixed"] == 50
    assert rows[-1]["signals"][0]["fixed"] is None


def test_mass_shift_is_not_a_loss_of_standard_response():
    target = read_istd_targets(targets_template_path()).targets[0]

    def profile(shift, second=False):
        assert target.expected_rt_min is not None
        scans = []
        for n in range(300):
            t = target.expected_rt_min + (n - 150) / 60
            pairs = [(r.baseline, 20) for r in OIL.references[:2]]
            if 146 <= n <= 154 or (second and 200 <= n <= 208):
                pairs.append((target.mz, 100))
            mz, intensity = zip(*sorted(pairs), strict=True)
            scans.append(
                MS1Scan(n, t, np.array(mz) * (1 + shift * 1e-6), np.array(intensity))
            )
        return measure_response(scans, OIL, 12, (target,))[0][0]

    assert profile(0).area == pytest.approx(900)
    assert profile(24).area == pytest.approx(profile(0).area)
    assert profile(0, True) is None


def test_history_is_not_replaced_by_batch_when_incompatible_or_later():
    prior = [injection(i, [100]) for i in range(5)]
    sample = [
        replace(injection(i, [300], "sample"), name=f"S{i}.raw") for i in range(5)
    ]
    future = injection(6, [500])
    for ref in (future, replace(future, stamp="2025", panel="B")):
        results = compare_response([*prior, *sample][::-1], ref)
        assert results[-2]["fixed_names"] == []
        assert results[-2]["signals"][0]["recent"] == 100
        assert results[-1]["signals"][0]["fixed"] == 100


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
    assert not compare_response(
        [replace(now, signals=injection(4, [100] * 3).signals), *prior]
    )[-1]["low_count"]


def test_monitor_uses_only_requested_cohort_and_waits_for_complete_files(
    tmp_path, monkeypatch
):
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
    assert {p.stem for p in response_series.response_files(folder, "a_", None)} == {
        "QC_sample_1",
        "pooled_QC2",
        "A_1",
    }
    std = tmp_path / "SDO_LEK.raw"
    std.touch()
    with pytest.raises(ValueError, match="標準品"):
        response_series.response_files(folder, "", std)
    with pytest.raises(ValueError, match="另一批"):
        response_series.response_files(folder, "", folder / "pooled_QC2.raw")

    def acquiring():
        raise AcquisitionInProgress()

    monkeypatch.setattr(
        response_series,
        "open_raw",
        lambda *args: nullcontext(SimpleNamespace(completed_ms1_method=acquiring)),
    )
    monitor = response_series.ResponseSeries()

    def inspect():
        return monitor.inspect(
            folder, "", None, tmp_path, lambda *a: None, lambda: False
        )

    first = inspect()
    assert first["rows"] == [] and len(first["waiting"]) == 2
    reads = []

    def complete(path, role, dll, targets):
        reads.append(path)
        if path.name == "pooled_QC2.raw" and not path.stat().st_size:
            path.write_bytes(b"more")
        return replace(injection(1, [50] * len(targets), role), name=path.name)

    monkeypatch.setattr(response_series, "_measure_file", complete)
    changed = inspect()
    assert changed["waiting"] == ["pooled_QC2.raw"]
    assert len(changed["rows"]) == 1
    assert len(inspect()["rows"]) == 2
    assert len(reads) == 3
    (folder / "QC_sample_1.raw").write_bytes(b"revised")
    assert len(inspect()["rows"]) == 2
    assert len(reads) == 4 and reads[-1].name == "QC_sample_1.raw"
