"""Instrument response is assessed against prior, comparable injections only."""

from dataclasses import replace

import pytest

from xic_extractor.diagnostics.response_monitor import (
    Injection,
    compare_response,
)
from xic_extractor.raw.lc_method import LCMethod


def injection(i, areas):
    return Injection(
        f"{i}.raw",
        f"2026-08-01T{i:02}:00",
        "A",
        LCMethod(60, ((0.0, 5.0),), ((0, 200),)),
        tuple(areas),
        (),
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


@pytest.mark.parametrize(
    "change",
    [
        dict(gradient=((0.0, 90.0),)),
        dict(flow_ul_min=((0, 300),)),
        dict(duration_min=15),
    ],
)
def test_different_lc_methods_do_not_share_rolling_history(change):
    first = [injection(i, [100]) for i in range(4)]
    changed = replace(injection(5, [20]), lc=replace(first[0].lc, **change))
    results = compare_response([*first, changed])
    assert results[-1]["signals"][0]["fixed"] is None
    assert results[-1]["signals"][0]["recent"] is None
    history = replace(injection(0, [200]), name="prior.raw", stamp="2025-01-01")
    rows = compare_response([*first, changed], history)
    assert rows[0]["signals"][0]["fixed"] == 50
    assert rows[-1]["signals"][0]["fixed"] is None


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
