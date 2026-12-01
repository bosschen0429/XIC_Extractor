"""Review curves: saved curves for cells with a value, RAW reads for the rest."""

import json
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
from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.alignment_explanation.reader import (
    read_alignment_explanation,
    read_review_curves,
)
from xic_extractor.alignment_explanation.storage import (
    decode_review_curve,
    encode_review_curve,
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


def test_review_curve_codec_keeps_float64_bits():
    rt = (0.0, 0.1, float(np.nextafter(0.1, 1.0)), 59.99999999999999)
    raw = (-0.0, 1.23456789012345, 16777217.0, 1000000000.000001)
    payload = encode_review_curve(rt, raw)
    times, intensities = decode_review_curve(payload)
    assert struct.pack("<8d", *times, *intensities) == struct.pack("<8d", *rt, *raw)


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
        peak.physical_peak_key: peak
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

    from tools.diagnostics.explain_cid_nl_run import main
    from xic_inspector.sources.curve_bundle import CurveBundleSource

    path = tmp_path / "saved.json"
    assert (
        main(
            [
                "--report",
                str(report),
                "--group-id",
                group_id,
                "--curve-bundle",
                str(path),
            ]
        )
        == 0
    )
    bundle = CurveBundleSource.read(path).bundle
    keys = {loc.sample_key: loc.physical_peak_key for loc in curves.locations}
    traces = bundle.transitions[0].traces
    assert {trace.sample_id for trace in traces} == {"S1", "S2"}
    for trace in traces:
        peak = peaks[keys[trace.sample_id]]
        prepared = peak.physical_evaluation.retained_prepared_signal
        assert tuple(trace.raw.rt) == tuple(peak.source_trace.rt)
        assert tuple(trace.raw.intensity) == tuple(peak.source_trace.intensity)
        assert tuple(trace.gaussian15.intensity) == tuple(prepared.smoothed)
        assert trace.view_rt_span == (peak.rt[0], peak.rt[-1])
        assert trace.peak_bounds is None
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
        "S1": ((7.9, 8.0, 8.1), (10.0, 30.0, 10.0)),
        "S2": ((8.0, 8.1, 8.2, 8.3), (5.0, 50.0, 40.0, 5.0)),
    }
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(samples)
        for sid, apex in (("S1", 8.0), ("S2", 8.1)):
            writer.add_peak(sid, f"P{sid}", (500.0, apex, 5.0))
        writer.add_final_group(
            "G1",
            feature_id="G1",
            disposition="saved",
            members=[],
            center_mz=500.0,
            ppm=5.0,
        )
        writer.set_row_destination("G1", "matrix")
        writer.add_cells(
            "G1",
            [
                {
                    "sample_key": sid,
                    "variant": "numeric" if sid in saved else "unavailable",
                    "value": 100.0 if sid in saved else None,
                    "apex_rt_min": {"S1": 8.0, "S2": 8.1}.get(sid),
                    "observation_ids": [f"P{sid}"] if sid in saved else [],
                }
                for sid in ("S1", "S2", "S3")
            ],
        )
        writer.set_cell_position("G1", "S3", 8.05)
        for sid, (rt, raw) in saved.items():
            writer.set_cell_curve("G1", sid, encode_review_curve(rt, raw))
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

    curves = read_review_curves(report, feature_id="G1")

    assert {loc.sample_key: loc.curve for loc in curves.locations} == {
        **saved,
        "S3": None,
    }
    assert not curves.needs_raw(("S1", "S2"))
    assert curves.needs_raw(("S1", "S3"))
    from tools.diagnostics.explain_cid_nl_run import main

    bundle_path = tmp_path / "incomplete.json"
    assert (
        main(
            [
                "--report",
                str(report),
                "--group-id",
                "G1",
                "--curve-bundle",
                str(bundle_path),
            ]
        )
        == 2
    )
    assert not bundle_path.exists()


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
    from xic_inspector.api import SelectionRequest, prepare_report
    from xic_inspector.sources.curve_bundle import write_curve_bundle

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
    bundle_path = tmp_path / "review-curves.json"
    write_curve_bundle(bundle, bundle_path)
    rendered = prepare_report(bundle_path, SelectionRequest()).payload["items"][0]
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


@pytest.mark.parametrize("target", ["report", "other"])
def test_curve_bundle_command_never_replaces_an_existing_file(
    tmp_path, monkeypatch, target
):
    from tools.diagnostics import explain_cid_nl_run

    report, _ = _group_with_missing_apex_review(tmp_path)
    _install_distinct_curve_raws(monkeypatch, [])
    output = report if target == "report" else tmp_path / "earlier.json"
    if target == "other":
        output.write_text("an earlier bundle", encoding="utf-8")
    before = output.read_bytes()
    with pytest.raises(SystemExit):
        explain_cid_nl_run.main(
            [
                "--report",
                str(report),
                "--group-id",
                "G1",
                "--curve-bundle",
                str(output),
                "--raw-dir",
                str(tmp_path),
                "--dll-dir",
                str(tmp_path),
            ]
        )
    assert output.read_bytes() == before


def test_a_row_reads_every_row_at_its_mz_once_per_raw(tmp_path, monkeypatch):
    from xic_inspector.sources.curve_bundle import SAME_MZ_ROLE

    report, _ = _group_with_missing_apex_review(
        tmp_path,
        extraction_by_sample={sid: (500.0, 20.0) for sid in ("S1", "S2", "S3")},
        other_rows=(("G2", 500.004, "S2", 11.0), ("G3", 500.05, "S1", 3.0)),
    )
    curves = read_review_curves(report, feature_id="G1")
    assert {
        (peak.feature_id, peak.sample_key, peak.apex_rt_min)
        for peak in curves.same_mz_peaks
    } == {("G1", "S1", 7.9), ("G1", "S2", 8.1), ("G1", "S3", 8.0), ("G2", "S2", 11.0)}

    opened, reads = [], []

    @contextmanager
    def raw(path, dll, **kwargs):
        opened.append(path.stem)

        class Raw:
            def extract_xic(self, mz, lower, upper, ppm):
                reads.append((path.stem, mz, round(lower, 6), round(upper, 6), ppm))
                rt = np.linspace(lower, upper, 51)
                return rt, 1000 * np.exp(-(((rt - 8) / 0.08) ** 2))

        yield Raw()

    monkeypatch.setattr("xic_workbench.review_curves.open_raw", raw)
    bundle, _ = review_curve_bundle(
        report,
        curves,
        key="G1",
        sample_ids=("S1", "S2", "S3"),
        raw_dir=tmp_path,
        dll_dir=tmp_path,
        same_mz_curves=True,
    )
    assert sorted(opened) == ["S1", "S2", "S3"]
    assert {read for read in reads if read[2:4] == (7.4, 11.5)} == {
        (sid, 500.0, 7.4, 11.5, 20.0) for sid in ("S1", "S2", "S3")
    }
    transition = bundle.transitions[0]
    assert {
        trace.sample_id for trace in transition.traces if trace.role == SAME_MZ_ROLE
    } == {"S1", "S2", "S3"}
    assert len(transition.same_mz_peaks) == 4
    assert sorted(q.sample_id for q in transition.quantifications) == [
        "S1",
        "S2",
        "S3",
    ]
