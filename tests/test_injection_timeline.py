import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tools.diagnostics import build_injection_timeline as cli
from xic_extractor.applications import injection_timeline as publisher
from xic_extractor.diagnostics.injection_timeline_review import (
    PerturbationPolicy,
    compare_sequence,
    possibly_perturbed,
    summarize_instrument_traces,
)
from xic_extractor.injection_timeline import InjectionHeader, build_injection_timeline
from xic_extractor.raw_reader import InstrumentTrace
from xic_extractor.raw_sequence import ScheduledInjection

BASE = datetime(2026, 1, 1, 12)


def header(
    name: str, minute: float, duration: float, *, folder: str = ""
) -> InjectionHeader:
    return InjectionHeader(
        raw_path=f"/batch/{folder}{name}.raw",
        acquisition_source=f"D:/acquired/{name}.raw",
        creation_date=BASE + timedelta(minutes=minute),
        start_time_min=0,
        end_time_min=duration,
        instrument_method=f"{duration}.meth",
    )


def test_copies_do_not_create_extra_injections_or_negative_idle() -> None:
    blank = header("blank", 0, 15)
    sample = header("sample", 17, 60)
    copies = [
        replace(
            blank,
            raw_path="/batch/validation/renamed.raw",
            acquisition_source=r"d:\ACQUIRED\blank.raw",
        ),
        replace(sample, raw_path="/batch/Pairs/sample.raw"),
    ]
    rows = build_injection_timeline([sample, *copies, blank])
    assert [r.raw_stem for r in rows] == ["blank", "sample"]
    assert [len(r.copy_paths) for r in rows] == [2, 2]
    assert rows[1].idle_min == 2
    assert possibly_perturbed(rows[1], PerturbationPolicy())
    assert rows[0].idle_min is None
    assert not possibly_perturbed(rows[0], PerturbationPolicy())
    assert not any(r.renamed_after_acquisition for r in rows)


def test_raw_stem_is_the_local_filename_after_rename() -> None:
    renamed = replace(
        header("TumorBC2302_DNAandRNA", 0, 60),
        raw_path="/batch/TumorBC2304_DNAandRNA.raw",
    )
    nested_copy = replace(renamed, raw_path="/batch/validation/copy.raw")
    [row] = build_injection_timeline([nested_copy, renamed])
    assert row.raw_stem == "TumorBC2304_DNAandRNA"
    assert row.acquisition_stem == "TumorBC2302_DNAandRNA"
    assert row.renamed_after_acquisition


def test_recursive_discovery_preserves_cross_folder_previous_injection(
    tmp_path: Path,
) -> None:
    (tmp_path / "except sample").mkdir()
    for name in ("sample.raw", "blank.RAW", "except sample/normal.raw", "ignore.txt"):
        (tmp_path / name).touch()
    paths = publisher.discover_raw_files(tmp_path)
    assert {p.relative_to(tmp_path).as_posix() for p in paths} == {
        "sample.raw",
        "blank.RAW",
        "except sample/normal.raw",
    }
    rows = build_injection_timeline(
        [
            header("sample", 79, 60),
            header("blank", 0, 15),
            header("normal", 17, 60, folder="except sample/"),
        ]
    )
    assert rows[-1].previous_raw_stem == "normal"
    assert rows[-1].previous_run_length_min == 60
    assert rows[-1].idle_min == 2
    assert not possibly_perturbed(rows[-1], PerturbationPolicy())


@pytest.mark.parametrize("idle,expected", [(2.0, True), (12.4, False)])
def test_long_idle_prevents_flag_for_identical_run_lengths(
    idle: float, expected: bool
) -> None:
    rows = build_injection_timeline(
        [header("blank", 0, 15), header("qc", 15 + idle, 60)]
    )
    assert rows[-1].idle_min == pytest.approx(idle)
    assert possibly_perturbed(rows[-1], PerturbationPolicy()) is expected


def test_policy_controls_short_absolute_and_relative_duration() -> None:
    sample = build_injection_timeline(
        [header("blank", 0, 25), header("sample", 27, 60)]
    )[-1]
    assert not possibly_perturbed(sample, PerturbationPolicy())
    assert possibly_perturbed(sample, PerturbationPolicy(max_previous_run_min=30))
    similar = build_injection_timeline([header("a", 0, 15), header("b", 17, 20)])[-1]
    assert not possibly_perturbed(similar, PerturbationPolicy())
    assert not possibly_perturbed(
        sample, PerturbationPolicy(max_previous_run_min=30, max_idle_min=1)
    )


def test_clock_offsets_and_true_overlaps_are_not_clamped() -> None:
    first = replace(header("a", 0, 15), start_time_min=1)
    second = replace(header("b", 16, 60), start_time_min=2)
    rows = build_injection_timeline([first, second])
    assert rows[0].run_length_min == 14
    assert rows[1].acquisition_start == BASE + timedelta(minutes=18)
    assert rows[1].acquisition_end == BASE + timedelta(minutes=76)
    assert rows[1].idle_min == 3
    overlapping = build_injection_timeline([header("a", 0, 15), header("b", 10, 60)])
    assert overlapping[1].idle_min == -5
    assert overlapping[1].timing_warning == "overlapping_acquisitions"
    assert not possibly_perturbed(overlapping[1], PerturbationPolicy())


def test_identity_keeps_reinjections_and_same_time_distinct_sources() -> None:
    a = header("a", 0, 15)
    rows = build_injection_timeline(
        [a, replace(a, creation_date=BASE + timedelta(minutes=17)), header("b", 0, 15)]
    )
    assert len(rows) == 3
    with pytest.raises(ValueError, match="conflicting duplicate"):
        build_injection_timeline([a, replace(a, end_time_min=20)])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_idle_min": -1},
        {"max_previous_run_min": float("nan")},
        {"max_previous_run_fraction": 1},
    ],
)
def test_timeline_cli_rejects_invalid_thresholds_before_reading_raw(
    kwargs: dict[str, float], tmp_path: Path
) -> None:
    from tools.diagnostics.build_injection_timeline import main

    ((key, value),) = kwargs.items()
    with pytest.raises(ValueError, match="thresholds must be|must be between"):
        main(
            [
                "--preflight-only",
                "--raw-root",
                str(tmp_path),
                "--dll-dir",
                str(tmp_path),
                f"--{key.replace('_', '-')}={value}",
            ]
        )


def test_sequence_preserves_segments_missing_and_ambiguous_rows() -> None:
    a = header("a", 0, 15)
    rows = build_injection_timeline(
        [
            a,
            replace(a, creation_date=BASE + timedelta(minutes=17)),
            header("b", 34, 60),
        ]
    )
    schedule = [
        ScheduledInjection("segment.sld", i, f"D:/acquired/{name}.raw", "method")
        for i, name in enumerate(["a", "b", "missing"], 1)
    ]
    comparisons = compare_sequence(schedule, rows)
    assert [r.status for r in comparisons] == ["ambiguous", "matched", "missing_raw"]
    assert [r.injection_orders for r in comparisons] == [(1, 2), (3,), ()]
    empty = compare_sequence([ScheduledInjection("segment.sld", 4, "", "")], rows)
    assert empty[0].status == "unconfigured"
    assert empty[0].injection_orders == ()


def test_cli_persists_policy_provenance_and_review_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "blank.raw").touch()
    (tmp_path / "sample.raw").touch()
    monkeypatch.setattr(publisher, "preflight_raw_reader", lambda dll: [])
    monkeypatch.setattr(
        publisher,
        "read_raw_injection_header",
        lambda path, dll: header(
            path.stem,
            0 if path.stem == "blank" else 17,
            15 if path.stem == "blank" else 60,
        ),
    )
    monkeypatch.setattr(
        publisher,
        "raw_trace_reader",
        lambda dll: (
            lambda raw_path: (
                (InstrumentTrace("CC_Temp °C", (32.0, 29.0, 26.0)),)
                if Path(raw_path).stem == "sample"
                else ()
            )
        ),
    )
    out = tmp_path / "review.json"
    args = [
        "--raw-root",
        str(tmp_path),
        "--dll-dir",
        str(tmp_path),
    ]
    assert cli.main([*args, "--preflight-only"]) == 0
    with pytest.raises(SystemExit) as missing_output:
        cli.main(args)
    assert missing_output.value.code == 2
    assert not out.exists()
    assert cli.main([*args, "--output", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["schema"] == "injection_timeline"
    assert data["schema_version"] == 2
    assert data["evidence_status"] == "diagnostic_only"
    assert data["policy"] == {
        "max_previous_run_min": 20,
        "max_previous_run_fraction": 0.5,
        "max_idle_min": 5,
    }
    assert data["injections"][1]["previous_raw_stem"] == "blank"
    assert data["injections"][1]["possibly_perturbed"] is True
    assert data["injections"][1]["header"]["creation_date"] == "2026-01-01T12:17:00"
    assert data["injections"][0]["instrument_traces"] == []
    assert data["injections"][1]["instrument_traces"] == [
        {
            "label": "CC_Temp °C",
            "start": 32.0,
            "mean": 29.0,
            "minimum": 26.0,
            "maximum": 32.0,
            "end": 26.0,
            "start_vs_neighbours": None,
            "unusual": False,
        }
    ]
    assert data["instrument_trace_ranges"] == {
        "CC_Temp °C": {
            "injections": 1,
            "mean_minimum": 29.0,
            "mean_median": 29.0,
            "mean_maximum": 29.0,
        }
    }
    table = out.with_suffix(".tsv").read_text(encoding="utf-8").splitlines()
    assert table[0].split("\t")[-6:] == [
        "CC_Temp °C start",
        "CC_Temp °C mean",
        "CC_Temp °C min",
        "CC_Temp °C max",
        "CC_Temp °C end",
        "CC_Temp °C start vs neighbours",
    ]
    sample_row = next(line for line in table if line.split("\t")[1] == "sample")
    assert sample_row.split("\t")[-6:] == ["32.0", "29.0", "26.0", "32.0", "26.0", ""]


def test_a_trace_start_is_compared_with_neighbours_that_ran_the_same_method() -> None:
    """Seven injections of one method start at 26 degrees except one at 32; a
    45 degree method runs between them and is no reference for the others."""
    rows = build_injection_timeline(
        [
            *(header(f"s{i}", 70 * i, 60) for i in range(4)),
            header("other", 280, 30),
            *(header(f"s{i}", 70 * i + 40, 60) for i in range(4, 7)),
        ]
    )
    starts = dict.fromkeys((f"s{i}" for i in range(7)), 26.0) | {
        "s3": 32.0,
        "other": 45.0,
    }
    summaries = summarize_instrument_traces(
        rows,
        lambda raw_path: (
            InstrumentTrace("CC_Temp °C", (starts[Path(raw_path).stem], 26.0)),
        ),
    )
    deviation = {
        row.raw_stem: summaries[row.injection_order][0].start_vs_neighbours
        for row in rows
    }
    assert deviation["s3"] == pytest.approx(6.0)
    assert deviation["s1"] == pytest.approx(0.0)
    assert deviation["other"] is None


def test_a_channel_start_far_outside_the_batch_spread_asks_for_attention() -> None:
    """Twelve injections of one method start within a tenth of a degree; one
    starts six degrees warm, as after a hot method, and only it is unusual."""
    from xic_extractor.applications.injection_timeline import attention

    rows = build_injection_timeline(
        [header(f"s{i:02d}", 70 * i, 60) for i in range(12)]
    )
    starts = {f"s{i:02d}": 26.0 + 0.03 * ((i * 7) % 5 - 2) for i in range(12)}
    starts["s06"] = 32.0
    summaries = summarize_instrument_traces(
        rows,
        lambda raw_path: (
            InstrumentTrace("CC_Temp °C", (starts[Path(raw_path).stem], 26.0)),
        ),
    )
    flagged = {
        row.raw_stem: attention(False, summaries[row.injection_order]) for row in rows
    }
    assert [stem for stem, text in flagged.items() if text] == ["s06"]
    assert flagged["s06"].startswith("CC_Temp °C 起點 +6.0")
