"""Review curves: saved curves for cells with a value, RAW reads for the rest."""

import json
import sqlite3
import struct
from contextlib import contextmanager

import numpy as np
import pytest

from tests.alignment_explanation_fixtures import (
    explanation_discovery_facts,
    run_alignment_fixture,
    write_alignment_explanation,
)
from tests.explanation_review_fixtures import (
    _group_with_missing_apex_review,
    _install_distinct_curve_raws,
)
from tests.untargeted_partition_fixtures import children_of
from xic_extractor.alignment_explanation.curves import (
    CurveWriter,
    decode_review_curve,
    encode_review_curve,
)
from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.alignment_explanation.reader import (
    read_alignment_explanation,
    read_review_curves,
)
from xic_extractor.configuration.signal_processing_profile import (
    serialize_signal_processing_profile,
)
from xic_extractor.output.alignment.pipeline_outputs import _write_metadata_json
from xic_workbench.review_curves import (
    ReviewAcquisitionCancelled,
    ReviewRawFiles,
    review_curve_bundle,
)


def test_cells_with_values_show_their_run_curves_without_raw(tmp_path, monkeypatch):
    from tests.cid_nl_raw_fixture import TEST_PROFILE

    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, "positive"
    )
    folder = tmp_path / "review"
    folder.mkdir()
    children = children_of(completed.application_result)
    report = write_alignment_explanation(
        folder / "alignment_explanation.sqlite",
        completed=completed,
        **explanation_discovery_facts(completed),
        peaks_by_sample=candidates,
        matrix_path=matrix,
    )
    peaks = {
        (peak.sample_key, peak.rt_apex_min): peak
        for child in children
        for terminal in child.scientific_core.terminal_subjects
        if (hypothesis := getattr(terminal, "hypothesis", None)) is not None
        for peak in (hypothesis.peak,)
    }
    completed.close()
    _write_metadata_json(
        tmp_path / "review" / "alignment_run_metadata.json",
        {
            "signal_processing_profile_json": serialize_signal_processing_profile(
                TEST_PROFILE
            ).decode("utf-8")
        },
    )
    monkeypatch.setattr(
        "xic_workbench.review_curves.open_raw",
        lambda *_args, **_kwargs: pytest.fail("saved curves must not open RAW"),
    )
    detail = read_alignment_explanation(
        report, candidate_id=candidates["S1"][0].peak_id
    )
    group_id = detail["groups"][0]["feature_id"]
    curves = read_review_curves(report, feature_id=group_id)
    saved = {loc.sample_key for loc in curves.locations if loc.curve is not None}
    assert saved == {"S1", "S2"}
    assert not curves.needs_raw(saved)

    bundle, _ = review_curve_bundle(report, curves, key=group_id, sample_ids=saved)
    locations = {loc.sample_key: loc for loc in curves.locations}
    traces = bundle.transitions[0].traces
    assert {trace.sample_id for trace in traces} == {"S1", "S2"}
    for trace in traces:
        location = locations[trace.sample_id]
        peak = peaks[location.sample_key, location.rt_apex_min]
        assert location.signal_rt_span == (peak.rt[0], peak.rt[-1])
        prepared = peak.physical_evaluation.retained_prepared_signal
        assert tuple(trace.raw.rt) == tuple(peak.source_trace.rt)
        assert tuple(trace.raw.intensity) == tuple(peak.source_trace.intensity)
        assert tuple(trace.gaussian15.intensity) == tuple(prepared.smoothed)
        bounds = trace.peak_bounds
        assert bounds is not None
        assert (
            trace.view_rt_span
            == (bounds.start, bounds.end)
            == (peak.integration.rt_left_min, peak.integration.rt_right_min)
        )
        assert (
            peak.rt[0] > peak.source_trace.rt[0]
            or peak.rt[-1] < (peak.source_trace.rt[-1])
        )


def test_saved_curves_stay_with_their_own_cell(tmp_path):
    import hashlib

    from tests.alignment_explanation_fixtures import explanation_summary
    from tests.inspector_fixtures import NEUTRAL_LOSS_BY_TAG
    from xic_extractor.alignment_explanation.writer import ExplanationReportWriter

    matrix = tmp_path / "matrix.tsv"
    matrix.write_text("saved matrix", encoding="utf-8")
    report = tmp_path / "review.sqlite"
    samples = [{"sample_key": s, "sample_stem": s} for s in ("S1", "S2", "S3")]
    saved = {
        "S1": (
            (7.9, 8.0, float(np.nextafter(8.0, 9.0))),
            (-0.0, 16777217.0, 1.23456789012345),
        ),
        "S2": ((8.0, 8.1, 8.2, 8.3), (5.0, 50.0, 40.0, 5.0)),
    }
    windows = {
        "G1": saved,
        "G2": {"S1": saved["S1"], "S2": ((8.1, 8.15, 8.2), (1.0, 9.0, 2.0))},
    }
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(samples)
        for group, traces in windows.items():
            writer.add_final_group(
                group,
                feature_id=group,
                disposition="established",
                members=[],
                center_mz=500.0,
                ppm=5.0,
            )
            cells = [{"sample_key": "S3", "state": "unavailable"}]
            for sid, (rt, _) in traces.items():
                peak = f"{group}:{sid}"
                representative = rt[0] if group == "G2" else rt[1]
                writer.add_peak(sid, peak, (500.0, representative, 5.0))
                cells.append(
                    {
                        "sample_key": sid,
                        "state": "detected",
                        "value": 100.0,
                        "apex_rt_min": rt[1],
                        "observation_ids": [peak],
                        "integration_span": (peak, rt[0], rt[-1]),
                    }
                )
            writer.add_cells(group, cells)
            writer.set_cell_position(group, "S3", 8.05)
            for sid, (rt, raw) in traces.items():
                writer.set_cell_curve(group, sid, encode_review_curve(rt, raw))
        writer.finalize(
            explanation_summary(
                {
                    "samples": samples,
                    "neutral_loss_by_tag": NEUTRAL_LOSS_BY_TAG,
                    "matrix_path": str(matrix),
                    "matrix_sha256": hashlib.sha256(matrix.read_bytes()).hexdigest(),
                },
            )
        )

    for group, traces in windows.items():
        curves = read_review_curves(report, feature_id=group)
        for loc in curves.locations:
            if loc.sample_key in traces:
                rt = traces[loc.sample_key][0]
                assert loc.integration_span == (rt[0], rt[-1])
                assert loc.rt_apex_min == rt[1]
        observed = {loc.sample_key: loc.curve for loc in curves.locations}
        assert observed == {**traces, "S3": None}
        for sid, expected in traces.items():
            for got, want in zip(observed[sid], expected, strict=True):
                fmt = f"<{len(want)}d"
                assert struct.pack(fmt, *got) == struct.pack(fmt, *want)
        assert not curves.needs_raw(("S1", "S2"))
        assert curves.needs_raw(("S1", "S3"))
    with pytest.raises(ExplanationError, match="需要 RAW 與 DLL"):
        review_curve_bundle(report, curves, key=group, sample_ids=("S1", "S3"))


def test_unsaved_samples_read_raw_at_their_recorded_coordinates(tmp_path, monkeypatch):
    expected = {"S1": (499.012, 20.0), "S2": (501.018, 17.0), "S3": (500.123, 23.0)}
    report, _ = _group_with_missing_apex_review(tmp_path, extraction_by_sample=expected)
    acquired = {}

    @contextmanager
    def raw(path, dll, **kwargs):
        class Raw:
            def extract_xic(self, mz, lower, upper, ppm):
                acquired[path.stem] = (mz, ppm)
                rt = np.linspace(lower, upper, 51)
                return rt, 1000 * np.exp(-(((rt - 8) / 0.08) ** 2))

        yield Raw()

    monkeypatch.setattr("xic_workbench.review_curves.open_raw", raw)
    curves = read_review_curves(report, feature_id="G1")
    assert curves.needs_raw(expected)
    bundle, _ = review_curve_bundle(
        report,
        curves,
        key="G1",
        sample_ids=expected,
        raw_dir=tmp_path,
        dll_dir=tmp_path,
    )
    assert acquired == expected
    assert {
        trace.sample_id: (trace.mz, trace.ppm) for trace in bundle.transitions[0].traces
    } == expected

    acquired.clear()
    candidate = read_review_curves(report, candidate_id="C1")
    review_curve_bundle(
        report,
        candidate,
        key="C1",
        sample_ids=("S1",),
        raw_dir=tmp_path,
        dll_dir=tmp_path,
    )
    assert acquired == {"S1": expected["S1"]}


@pytest.mark.parametrize("sample_ids", [("S1", "S2", "S3"), ("S3",)])
def test_empty_cell_reads_the_group_position_and_leaves_results_unchanged(
    tmp_path, monkeypatch, sample_ids
):
    from xic_inspector.api import prepare_curve_view

    review, matrix = _group_with_missing_apex_review(tmp_path)
    originals = [path.read_bytes() for path in (review, matrix)]
    opened = []
    _install_distinct_curve_raws(monkeypatch, opened)

    bundle, _ = review_curve_bundle(
        review,
        read_review_curves(review, feature_id="G1"),
        key="G1",
        sample_ids=sample_ids,
        raw_dir=tmp_path,
        dll_dir=tmp_path,
    )

    traces = {trace.sample_id: trace for trace in bundle.transitions[0].traces}
    assert set(traces) == set(sample_ids)
    rendered = prepare_curve_view(bundle, sample_ids).payload["items"][0]
    assert {
        sample["sample_id"]: (
            sample["quantitative_value"],
            sample["support_origin"]["kind"],
        )
        for sample in rendered["samples"]
    } == {
        sid: value
        for sid, value in {
            "S1": (100, "detected"),
            "S2": (200, "backfilled"),
            "S3": (None, "unavailable"),
        }.items()
        if sid in sample_ids
    }
    assert opened == [f"{sid}.raw" for sid in sample_ids]
    fallback = traces["S3"]
    assert fallback.mz == 500.0
    assert fallback.extraction_rt_window == (7.5, 8.5)
    assert fallback.quality_flags["acquired_at_group_position"] is True
    assert max(fallback.raw.intensity) == pytest.approx(2000)
    if "S1" in traces:
        assert traces["S1"].mz == 499.0
        assert traces["S1"].extraction_rt_window == (7.4, 8.4)
        assert max(traces["S1"].raw.intensity) == pytest.approx(1000)
        assert traces["S2"].mz == 501.0
        assert traces["S2"].extraction_rt_window == (7.6, 8.6)
        assert not traces["S2"].quality_flags["acquired_at_group_position"]
        assert {
            sid: (
                traces[sid].integration.area_counts_seconds,
                traces[sid].integration.apex_rt_min,
            )
            for sid in ("S1", "S2")
        } == {"S1": (100, 7.9), "S2": (200, 8.1)}
    assert traces["S3"].integration is None
    assert [path.read_bytes() for path in (review, matrix)] == originals


def test_a_review_keeps_each_raw_open_until_it_changes_or_the_review_closes(
    tmp_path, monkeypatch
):
    review, _ = _group_with_missing_apex_review(tmp_path)
    curves = read_review_curves(review, feature_id="G1")
    opened = []
    _install_distinct_curve_raws(monkeypatch, opened)

    def read(raw_files=None):
        return review_curve_bundle(
            review,
            curves,
            key="G1",
            sample_ids=("S1", "S2"),
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            raw_files=raw_files,
        )[0]

    with ReviewRawFiles() as raw_files:
        first = read(raw_files)
        assert read(raw_files) == first
        assert sorted(opened) == ["S1.raw", "S2.raw"]
        (tmp_path / "S1.raw").write_bytes(b"acquired again")
        read(raw_files)
        assert sorted(opened) == ["S1.raw", "S1.raw", "S2.raw"]
    opened.clear()
    assert read() == first
    read()
    assert sorted(opened) == ["S1.raw", "S1.raw", "S2.raw", "S2.raw"]


def test_raw_read_finds_a_raw_kept_in_a_subfolder(tmp_path, monkeypatch):
    review, _ = _group_with_missing_apex_review(tmp_path)
    curves = read_review_curves(review, feature_id="G1")
    (tmp_path / "batch-2").mkdir()
    (tmp_path / "S2.raw").rename(tmp_path / "batch-2" / "S2.raw")
    opened = []
    _install_distinct_curve_raws(monkeypatch, opened)
    bundle, _ = review_curve_bundle(
        review,
        curves,
        key="G1",
        sample_ids=("S1", "S2"),
        raw_dir=tmp_path,
        dll_dir=tmp_path,
    )
    assert sorted(opened) == ["S1.raw", "S2.raw"]
    assert {t.sample_label for t in bundle.transitions[0].traces} == {"S1", "S2"}


def test_raw_read_leaves_out_a_sample_without_signal(tmp_path, monkeypatch):
    review, _ = _group_with_missing_apex_review(tmp_path)
    curves = read_review_curves(review, feature_id="G1")
    _install_distinct_curve_raws(monkeypatch, [], empty={"S1"})
    bundle, unusable = review_curve_bundle(
        review,
        curves,
        key="G1",
        sample_ids=("S1", "S2"),
        raw_dir=tmp_path,
        dll_dir=tmp_path,
    )
    assert unusable == ["S1"]
    assert [t.sample_label for t in bundle.transitions[0].traces] == ["S2"]

    _install_distinct_curve_raws(monkeypatch, [], empty={"S1", "S2"})
    with pytest.raises(ExplanationError, match="都沒有可用訊號"):
        review_curve_bundle(
            review,
            curves,
            key="G1",
            sample_ids=("S1", "S2"),
            raw_dir=tmp_path,
            dll_dir=tmp_path,
        )


def test_raw_read_stops_when_cancelled(tmp_path, monkeypatch):
    review, _ = _group_with_missing_apex_review(tmp_path)
    curves = read_review_curves(review, feature_id="G1")
    monkeypatch.setattr(
        "xic_workbench.review_curves.open_raw",
        lambda *_args, **_kwargs: pytest.fail("a cancelled read opens no RAW"),
    )
    with pytest.raises(ReviewAcquisitionCancelled):
        review_curve_bundle(
            review,
            curves,
            key="G1",
            sample_ids=("S1", "S2"),
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            is_cancelled=lambda: True,
        )

    cancelled, opened = {"value": False}, []
    _install_distinct_curve_raws(monkeypatch, opened, cancelled)
    with pytest.raises(ReviewAcquisitionCancelled):
        review_curve_bundle(
            review,
            curves,
            key="G1",
            sample_ids=("S1", "S2"),
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            is_cancelled=lambda: cancelled["value"],
        )
    assert opened == ["S1.raw"]


@pytest.mark.parametrize(
    "saved", (None, "easy_ic_probe", "easy_ic_restore", "negative")
)
def test_raw_reads_replay_each_samples_saved_mass_result(tmp_path, monkeypatch, saved):
    from xic_extractor.configuration.mass_recalibration import (
        MassRecalibration,
        MassRecalibrationResult,
        serialize_mass_recalibration_result,
    )

    review, _ = _group_with_missing_apex_review(tmp_path)
    policies = {
        "S1": "easy_ic_restore" if saved == "negative" else saved or "none",
        "S2": "none",
    }
    saved_outcome = "not_applicable" if saved == "negative" else "unavailable"
    _write_metadata_json(
        tmp_path / "alignment_run_metadata.json",
        {
            "mass_recalibration_by_sample": json.dumps(
                {
                    s: json.loads(
                        serialize_mass_recalibration_result(
                            MassRecalibrationResult(
                                saved_outcome if s == "S1" else "none",
                                policy=MassRecalibration(p),
                            )
                        )
                    )
                    for s, p in policies.items()
                }
            )
        }
        if saved
        else {},
    )
    replayed = {}

    @contextmanager
    def raw(path, dll, *, mass_recalibration=MassRecalibration.NONE, **kwargs):
        class Raw:
            def use_mass_recalibration_result(self, result):
                replayed[path.stem] = result.outcome

            def extract_xic(self, mz, lower, upper, ppm):
                rt = np.linspace(lower, upper, 51)
                amplitude = 1000 if path.stem == "S1" else 2000
                return rt, amplitude * (
                    mass_recalibration.value == policies[path.stem]
                ) * np.exp(-(((rt - 8) / 0.08) ** 2))

        yield Raw()

    monkeypatch.setattr("xic_workbench.review_curves.open_raw", raw)
    bundle, _ = review_curve_bundle(
        review,
        read_review_curves(review, feature_id="G1"),
        key="G1",
        sample_ids=("S1", "S2"),
        raw_dir=tmp_path,
        dll_dir=tmp_path,
    )
    traces = {t.sample_label: t for t in bundle.transitions[0].traces}
    assert max(traces["S1"].raw.intensity) == pytest.approx(1000)
    assert max(traces["S2"].raw.intensity) == pytest.approx(2000)
    assert replayed == ({"S1": saved_outcome, "S2": "none"} if saved else {})


def test_peak_trajectory_reads_only_the_rows_own_apexes(tmp_path):
    report, _ = _group_with_missing_apex_review(
        tmp_path,
        extraction_by_sample={sid: (500.0, 20.0) for sid in ("S1", "S2", "S3")},
        other_rows=(("G2", 500.004, "S2", 11.0), ("G3", 500.05, "S1", 3.0)),
    )
    curves = read_review_curves(report, feature_id="G1")
    assert {(apex.sample_key, apex.apex_rt_min) for apex in curves.valued_apexes} == {
        ("S1", 7.9),
        ("S2", 8.1),
        ("S3", 8.0),
    }


def test_saved_times_survive_gaps_reordering_repeats_and_late_divergence():
    recorded = [float(minute) for minute in range(20)]
    traces = [
        recorded,
        recorded[5:15],
        [*recorded[3:9], *recorded[12:18]],
        [*recorded[2:13], 50.0, *recorded[14:20], 51.0],
        [4.0, 4.0, 3.0, 2.0, 3.0, 4.0, 5.0],
        [49.0, *recorded[17:], 50.0],
    ]
    with _curve_tables() as db:
        writer = CurveWriter()
        for group, times in enumerate(traces):
            writer.add(db, group, 0, encode_review_curve(times, range(len(times))))
        writer.finish(db)
        ((axis,),) = db.execute("SELECT rt FROM curve_axes").fetchall()
        saved = db.execute(
            "SELECT spans, signal FROM cell_curves JOIN saved_curves USING (wave) "
            "ORDER BY group_id"
        ).fetchall()
    assert [decode_review_curve(axis, *row) for row in saved] == [
        (tuple(times), tuple(map(float, range(len(times))))) for times in traces
    ]
    assert len(axis) == 8 * len({time for times in traces for time in times})


@contextmanager
def _curve_tables():
    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE saved_curves (sample, wave, spans, signal);"
        "CREATE TABLE cell_curves (group_id, sample, wave);"
        "CREATE TABLE curve_axes (sample, rt)"
    )
    try:
        yield db
    finally:
        db.close()
