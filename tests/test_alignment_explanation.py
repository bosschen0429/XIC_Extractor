"""Persisted explanations retain owner facts and query without acquisition."""

import csv
import hashlib
import json
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, replace

import pytest

from tests.alignment_explanation_fixtures import (
    explanation_discovery_facts,
    explanation_summary,
    run_alignment_fixture,
    write_alignment_explanation,
)
from tests.untargeted_partition_fixtures import children_of
from xic_extractor.alignment.result.application_result import (
    FinalizedUntargetBatchApplicationResult,
)
from xic_extractor.alignment_explanation.errors import (
    CandidateNotFoundError,
    ExplanationError,
)
from xic_extractor.alignment_explanation.reader import (
    read_alignment_explanation,
    read_review_curves,
    read_review_evidence,
    read_summary_with_examples,
)
from xic_extractor.alignment_explanation.writer import (
    ExplanationReportWriter,
)
from xic_extractor.execution.result_store import StreamedResultStore
from xic_extractor.immutable_sequence import ImmutableSequence


def test_missing_report_is_unavailable(tmp_path):
    from xic_extractor.alignment_explanation.errors import ExplanationUnavailableError
    from xic_extractor.alignment_explanation.reader import (
        read_alignment_explanation,
    )

    with pytest.raises(ExplanationUnavailableError, match="找不到這份結果的檢閱資料"):
        read_alignment_explanation(tmp_path / "missing.sqlite")


@pytest.mark.parametrize("second_measured_mz", (500.2022, None))
def test_candidate_measured_mz_roundtrip_without_center_fallback(
    tmp_path, monkeypatch, second_measured_mz
):
    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, "positive"
    )
    first = candidates["S1"][0].peak_id
    second = candidates["S2"][0].peak_id
    measured = {first: 500.2010}
    if second_measured_mz is not None:
        measured[second] = second_measured_mz
    report = write_alignment_explanation(
        tmp_path / "measured.sqlite",
        completed=completed,
        **explanation_discovery_facts(completed),
        peaks_by_sample=candidates,
        matrix_path=matrix,
        ms1_apex_mz_by_candidate=measured,
    )
    for cid, stem, expected in (
        (first, "S1", 500.2010),
        (second, "S2", second_measured_mz),
    ):
        candidate = read_alignment_explanation(report, candidate_id=cid)["candidates"][
            0
        ]
        assert candidate["sample_stem"] == stem
        assert candidate["ms1_apex_mz"] == expected
        assert (
            candidate["precursor_mz"]
            == explanation_discovery_facts(completed)["precursor_mz_by_candidate"][cid]
        )


def test_old_named_folder_requires_rerun_instead_of_fallback(tmp_path):
    from xic_inspector.api import resolve_source

    legacy = tmp_path / ("_".join(("cid", "nl", "explanation")) + ".sqlite")
    legacy.touch()
    with pytest.raises(FileNotFoundError, match="rerun Alignment"):
        resolve_source(tmp_path)


@pytest.mark.parametrize("scenario", ("positive", "all_hold", "review_only"))
def test_owner_facts_survive_persisted_candidate_query(tmp_path, monkeypatch, scenario):
    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, scenario
    )
    report = write_alignment_explanation(
        tmp_path / "report.sqlite",
        completed=completed,
        **explanation_discovery_facts(completed),
        peaks_by_sample=candidates,
        matrix_path=matrix,
    )
    summary = read_alignment_explanation(report)
    assert summary["matrix_sha256"] == hashlib.sha256(matrix.read_bytes()).hexdigest()
    with matrix.open(encoding="utf-8-sig", newline="") as matrix_handle:
        assert summary["matrix_row_count"] == sum(
            1 for _ in csv.DictReader(matrix_handle, delimiter="\t")
        )
    assert summary["candidate_count"] == sum(map(len, candidates.values()))
    candidate_id = candidates["S1"][0].peak_id
    detail = read_alignment_explanation(report, candidate_id=candidate_id)
    assert all(item["candidate_id"] == candidate_id for item in detail["candidates"])
    if scenario == "all_hold":
        excluded = next(
            item
            for item in completed.application_result.excluded_candidates
            if item.candidate_id == candidate_id
        )
        assert detail["candidates"][0]["exclusion_reason"] == excluded.reason_code
        assert detail["candidates"][0]["terminal_peak"] is None
        assert not any("destination" in group for group in detail["groups"])
    else:
        assert isinstance(detail["candidates"][0]["terminal_peak"]["peak"], int)
        assert all(
            member["peaks"]
            for group in detail["groups"]
            for member in group["member_subjects"]
        )
        if scenario == "review_only":
            row = next(group for group in detail["groups"] if "destination" in group)
            assert row["destination"] == "archive"
    script = (
        "import sys,runpy\n"
        "def guard(event,args):\n"
        " if event=='import' and any(x in args[0] "
        "for x in ('raw_reader','clr','numpy','alignment_explanation.writer',"
        "'alignment_explanation_projection')):\n"
        "  raise RuntimeError('forbidden scientific import')\n"
        " if event=='open' and str(args[0]).lower().endswith(('.raw','.synthetic')):\n"
        "  raise RuntimeError('forbidden acquisition')\n"
        "sys.addaudithook(guard)\n"
        "runpy.run_module('tools.diagnostics.explain_cid_nl_run',run_name='__main__')\n"
    )
    before = report.read_bytes()
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            "--report",
            str(report),
            "--candidate-id",
            candidate_id,
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == detail
    if scenario == "positive":
        command = [sys.executable, "-c", script, "--report", str(report)]
        summary_process = subprocess.run(
            [*command, "--json"], capture_output=True, text=True
        )
        assert summary_process.returncode == 0, summary_process.stderr
        assert json.loads(summary_process.stdout) == summary
    assert report.read_bytes() == before
    with pytest.raises(CandidateNotFoundError, match="not found"):
        read_alignment_explanation(report, candidate_id="unknown")
    with pytest.raises(FileExistsError):
        write_alignment_explanation(
            report,
            completed=completed,
            **explanation_discovery_facts(completed),
            peaks_by_sample=candidates,
            matrix_path=matrix,
        )


def test_actual_observation_apex_is_retained_in_query_metadata(tmp_path, monkeypatch):
    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, "positive"
    )
    expected = {}
    for child in children_of(completed.application_result):
        for terminal in child.scientific_core.terminal_subjects:
            hypothesis = getattr(terminal, "hypothesis", None)
            if hypothesis is not None:
                expected[(terminal.candidate_id, terminal.sample_key)] = [
                    {
                        "rt_apex_min": ref.integration.rt_apex_min,
                        "mz": ref.mz,
                        "ppm": ref.generation_provenance.query_ppm_tol,
                    }
                    for ref in (hypothesis.peak,)
                ]
    assert expected
    report = write_alignment_explanation(
        tmp_path / "metadata.sqlite",
        completed=completed,
        **explanation_discovery_facts(completed),
        peaks_by_sample=candidates,
        matrix_path=matrix,
    )
    completed.close()
    actual = {
        key: [
            {name: value for name, value in observation.items() if name != "peak"}
            for observation in candidate.terminal["observations"]
        ]
        for key, candidate in read_review_evidence(report).candidates.items()
        if candidate.terminal is not None
    }
    assert actual == expected


def test_a_fully_detected_row_reviews_its_valued_apexes(tmp_path, monkeypatch):
    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, "positive"
    )
    report = write_alignment_explanation(
        tmp_path / "report.sqlite",
        completed=completed,
        **explanation_discovery_facts(completed),
        peaks_by_sample=candidates,
        matrix_path=matrix,
    )

    curves = read_review_curves(report, feature_id="F000001")

    assert all(location.peak is not None for location in curves.locations)
    assert {apex.sample_key for apex in curves.valued_apexes} == {
        location.sample_key for location in curves.locations
    }


def test_direct_peaks_retain_scan_evidence_without_a_discovery_terminal(
    tmp_path, monkeypatch
):
    from xic_extractor.applications.untargeted.alignment_explanation_projection import (
        project_alignment_explanation_child,
    )

    completed, *_ = run_alignment_fixture(tmp_path, monkeypatch, "positive")
    child = children_of(completed.application_result)[0]
    core = replace(child.scientific_core, terminal_subjects=())
    projected = project_alignment_explanation_child(
        replace(child, scientific_core=core), sample_rt_frame=None
    )
    expected = {
        (h.peak.physical_peak_key, scan.scan_number, *scan.criterion)
        for cell in core.cell_observations
        for h in cell.direct_hypotheses
        for _, scan in h.matches
    }
    assert expected
    assert {
        (peak.key, *match[:3]) for peak in projected.peaks for match in peak.matches
    } == expected


def test_partial_write_never_publishes_complete_report(tmp_path):
    report = tmp_path / "partial.sqlite"

    with pytest.raises(OSError, match="interrupted write"):
        with ExplanationReportWriter(report) as writer:
            writer.declare_samples([{"sample_key": "s", "sample_stem": "s"}])
            writer.add_candidate(
                "a",
                "s",
                precursor_mz=None,
                neutral_loss_tag="dR",
                method_subject_id="m",
            )
            raise OSError("interrupted write")
    assert not report.exists()
    assert not report.with_name(report.name + ".tmp").exists()


@dataclass(frozen=True)
class _AssessmentBatch:
    method_assessments: tuple


def test_exclusions_load_once_with_restored_duplicate_assessments(
    tmp_path, monkeypatch
):
    from xic_extractor.execution.timing import TimingRecorder

    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, "all_hold"
    )
    kwargs = dict(
        peaks_by_sample=candidates,
        matrix_path=matrix,
    )
    original = write_alignment_explanation(
        tmp_path / "original.sqlite",
        completed=completed,
        **explanation_discovery_facts(completed),
        **kwargs,
    )
    store = StreamedResultStore(tmp_path / "assessment-store", ())
    store.append("one", _AssessmentBatch(completed.method_assessments))
    restored = store.read(0).method_assessments
    assert restored[0] is not completed.method_assessments[0]
    assert restored[0] == completed.method_assessments[0]
    application = completed.application_result
    excluded = tuple(application.excluded_candidates)
    loads = 0

    def load_exclusions(_index):
        nonlocal loads
        loads += 1
        return excluded

    application = FinalizedUntargetBatchApplicationResult(
        scope=application.scope,
        processing_attempt_id=application.processing_attempt_id,
        acquisition_sources=application.acquisition_sources,
        child_outputs=application.child_outputs,
        row_centres=application.row_centres,
        excluded_candidates=ImmutableSequence((len(excluded),), load_exclusions),
    )
    duplicated = replace(
        completed,
        application_result=application,
        method_assessments=(*completed.method_assessments, *restored),
    )
    loads = 0
    events = []
    live = tmp_path / "writer-live.json"
    recorder = TimingRecorder("alignment", live_output_path=live)

    def progress(event):
        events.append(event)
        recorder.heartbeat_event(event)

    with recorder.stage("alignment.write_alignment_explanation"):
        report = write_alignment_explanation(
            tmp_path / "duplicated.sqlite",
            completed=duplicated,
            **explanation_discovery_facts(duplicated),
            progress_callback=progress,
            **kwargs,
        )
    assert loads == 1
    assert read_alignment_explanation(report) == read_alignment_explanation(original)
    assert any(event["stage"] == "alignment.explanation.exclusions" for event in events)
    assert [event["records_written"] for event in events] == sorted(
        event["records_written"] for event in events
    )
    heartbeat = json.loads(live.read_text())["heartbeat"]
    assert heartbeat["stage"] == "alignment.explanation.finalizing"
    with sqlite3.connect(report) as connection:
        stored = sum(
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("groups", "cells")
        )
    assert heartbeat["records_written"] == stored
    for values in candidates.values():
        for candidate in values:
            assert read_alignment_explanation(
                report, candidate_id=candidate.peak_id
            ) == read_alignment_explanation(original, candidate_id=candidate.peak_id)


def test_explanation_progress_failure_does_not_publish_report(tmp_path, monkeypatch):
    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, "all_hold"
    )
    report = tmp_path / "interrupted.sqlite"

    def interrupted(event):
        if event["stage"] == "alignment.explanation.backfill_support":
            raise OSError("progress unavailable")

    with pytest.raises(OSError, match="progress unavailable"):
        write_alignment_explanation(
            report,
            completed=completed,
            **explanation_discovery_facts(completed),
            peaks_by_sample=candidates,
            matrix_path=matrix,
            progress_callback=interrupted,
        )
    assert not report.exists()
    assert not report.with_name(report.name + ".tmp").exists()


def test_exact_candidate_loads_only_its_evidence_across_samples(tmp_path, monkeypatch):
    reports = []
    samples = [{"sample_key": key, "sample_stem": key} for key in ("A", "B")]
    for unrelated in (0, 20):
        path = tmp_path / f"report-{unrelated}.sqlite"
        with ExplanationReportWriter(path) as writer:
            writer.declare_samples(samples)
            for idx, (cid, sample) in enumerate(
                [
                    ("same", "A"),
                    ("same", "B"),
                    *((f"other-{i}", "A") for i in range(unrelated)),
                ]
            ):
                subject = f"M{idx}"
                writer.add_candidate(
                    cid,
                    sample,
                    precursor_mz=400.0 + idx,
                    neutral_loss_tag="A",
                    method_subject_id=subject,
                )
                writer.add_terminal(
                    cid,
                    sample,
                    subject_id=subject,
                    physical_peak_key=f"p{idx}",
                )
            writer.finalize(explanation_summary({"neutral_loss_by_tag": {"A": 116.0}}))
        reports.append(path)

    read_alignment_explanation(reports[0])
    connect = sqlite3.connect
    fetched = []

    def counted_connect(*args, **kwargs):
        db = connect(*args, **kwargs)

        def count_row(cursor, row):
            fetched.append(1)
            return row

        db.row_factory = count_row
        return db

    monkeypatch.setattr(sqlite3, "connect", counted_connect)
    counts = []
    page_counts = []
    for report in reports:
        fetched.clear()
        result = read_alignment_explanation(report, candidate_id="same")
        counts.append(len(fetched))
        assert [
            (row["sample_key"], row["precursor_mz"]) for row in result["candidates"]
        ] == [("A", 400), ("B", 401)]
        summary = read_alignment_explanation(report)
        fetched.clear()
        page = read_review_evidence(
            report, candidate_keys=[("same", "B")], summary=summary
        )
        assert list(page.candidates) == [("same", "B")]
        assert page.candidates["same", "B"].fields["precursor_mz"] == 401
        page_counts.append(len(fetched))
    assert counts[0] == counts[1]
    assert page_counts[0] == page_counts[1]
    fetched.clear()
    plain = read_alignment_explanation(reports[-1])
    summary_rows = len(fetched)
    fetched.clear()
    with_examples, examples = read_summary_with_examples(reports[-1])
    assert with_examples == plain
    assert examples == [
        {"candidate_id": f"other-{i}", "sample_stem": "A"} for i in (0, 1, 10, 11, 12)
    ]
    assert len(fetched) == summary_rows + 5


def test_incremental_report_keeps_candidate_exclusion(tmp_path):
    report = tmp_path / "stream.sqlite"
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples([{"sample_key": "s", "sample_stem": "s"}])
        writer.add_candidate(
            "a",
            "s",
            precursor_mz=500.0,
            neutral_loss_tag="A",
            method_subject_id="M1",
        )
        writer.add_exclusion("a", "s", "held")
        writer.add_exclusion("a", "s", "held")
        writer.finalize(explanation_summary({"neutral_loss_by_tag": {"A": 116.0474}}))
    detail = read_alignment_explanation(report, candidate_id="a")
    assert [
        (
            candidate["candidate_id"],
            candidate["sample_key"],
            candidate["neutral_loss_da"],
            candidate["exclusion_reason"],
        )
        for candidate in detail["candidates"]
    ] == [("a", "s", 116.0474, "held")]


def test_indexed_query_skips_other_groups_sharing_a_peak(tmp_path):
    report = tmp_path / "indexed.sqlite"
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(
            [{"sample_key": s, "sample_stem": s} for s in ("s1", "s2")]
        )
        for cid, sid, subject in (
            ("a", "s1", "Ma"),
            ("a2", "s1", "Ma"),
            ("b", "s2", "Mb"),
            ("b2", "s2", "Mb"),
        ):
            writer.add_candidate(
                cid,
                sid,
                precursor_mz=500.0,
                neutral_loss_tag="dR",
                method_subject_id=subject,
            )
            writer.add_terminal(
                cid,
                sid,
                subject_id=f"h-{cid}",
                physical_peak_key=f"p-{cid}",
            )

        def member(sid, cid, *peaks):
            return {
                "sample_key": sid,
                "subject_id": f"h-{cid}",
                "physical_peak_keys": [f"p-{cid}", *peaks],
            }

        for name, members in (
            ("shared", [member("s1", "a"), member("s2", "b")]),
            ("second", [member("s1", "a2", "p-a")]),
            ("unrelated", [member("s2", "b2", "p-b")]),
        ):
            writer.add_final_group(
                name, feature_id=name, disposition="established", members=members
            )
            writer.add_cells(
                name,
                [
                    {"sample_key": member["sample_key"], "state": "not_searched"}
                    for member in members
                ],
            )
        writer.finalize(explanation_summary({"neutral_loss_by_tag": {"dR": 116.0}}))
    with sqlite3.connect(report) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("INSERT INTO alternatives VALUES (1,'not json')")
        connection.execute(
            "INSERT INTO cell_competition SELECT group_id,sample,0,0,1 "
            "FROM cells WHERE group_id="
            "(SELECT id FROM groups WHERE feature_id='unrelated') LIMIT 1"
        )
    assert read_alignment_explanation(report)["candidate_count"] == 4
    detail = read_alignment_explanation(report, candidate_id="a")
    assert [g["feature_id"] for g in detail["groups"]] == ["shared"]
    for cid, expected in (("a2", "second"), ("b", "shared")):
        detail = read_alignment_explanation(report, candidate_id=cid)
        assert [g["feature_id"] for g in detail["groups"]] == [expected]
    with pytest.raises(ExplanationError, match="malformed"):
        read_alignment_explanation(report, candidate_id="b2")


@pytest.mark.parametrize(
    "corruption",
    ("bytes", "schema_identity", "schema", "payload"),
)
def test_invalid_report_never_returns_empty_success(tmp_path, corruption):
    report = tmp_path / "bad.sqlite"
    if corruption == "bytes":
        report.write_bytes(b"not sqlite")
    else:
        with ExplanationReportWriter(report) as writer:
            writer.finalize(explanation_summary({}))
        with sqlite3.connect(report) as connection:
            if corruption == "schema_identity":
                connection.execute("DROP TRIGGER peaks_fixed")
            elif corruption == "schema":
                connection.execute("DROP TABLE cell_curves")
            else:
                connection.execute("DELETE FROM run")
    message = (
        "重新執行 Alignment"
        if corruption in ("schema_identity", "schema")
        else "malformed"
    )
    with pytest.raises(ExplanationError, match=message):
        read_alignment_explanation(report)


def test_peaks_are_rows_not_keys_so_equal_coordinates_stay_distinct(tmp_path):
    """Peaks at one sample, m/z and apex but with different signals stay apart,
    each with its own selected-signal RT span."""
    report = tmp_path / "peaks.sqlite"
    spans = {"narrow": (7.9, 8.1), "wide": (7.5, 8.5), "late": (7.9, 8.7)}
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples([{"sample_key": "S1", "sample_stem": "S1"}])
        for key, span in spans.items():
            writer.add_peak("S1", key, (500.0, 8.0, 5.0), signal_rt_span=span)
            writer.add_candidate(
                key,
                "S1",
                precursor_mz=500.0,
                neutral_loss_tag="A",
                method_subject_id=None,
            )
            writer.add_terminal(key, "S1", subject_id=key, physical_peak_key=key)
        writer.add_peak("S1", "wide")
        writer.finalize(explanation_summary({"neutral_loss_by_tag": {"A": 116.0}}))

    with sqlite3.connect(report) as connection:
        stored = connection.execute(
            "SELECT sample,mz,rt_apex_min,ppm,signal_rt_start_min,signal_rt_end_min "
            "FROM peaks ORDER BY id"
        ).fetchall()
    assert stored == [(0, 500.0, 8.0, 5.0, *span) for span in spans.values()]
    terminals = {
        key: candidate.terminal["peaks"]
        for (key, _), candidate in read_review_evidence(report).candidates.items()
    }
    assert len({peak for peaks in terminals.values() for peak in peaks}) == 3
    assert all(len(peaks) == 1 for peaks in terminals.values())
    for key, span in spans.items():
        (location,) = read_review_curves(report, candidate_id=key).locations
        assert (location.peak, location.signal_rt_span) == (terminals[key][0], span)


def test_a_terminal_peak_shared_by_two_candidates_explains_its_group_for_both(
    tmp_path,
):
    report = tmp_path / "shared.sqlite"
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(
            [{"sample_key": s, "sample_stem": s} for s in ("S1", "S2")]
        )
        for cid in ("first", "second"):
            writer.add_candidate(
                cid,
                "S1",
                precursor_mz=500.0,
                neutral_loss_tag="A",
                method_subject_id=None,
            )
            writer.add_terminal(cid, "S1", subject_id="h", physical_peak_key="peak")
        writer.add_final_group(
            "G",
            feature_id="G",
            disposition="established",
            members=[
                {"sample_key": "S1", "subject_id": "h", "physical_peak_keys": ["peak"]}
            ],
        )
        writer.finalize(explanation_summary({"neutral_loss_by_tag": {"A": 116.0}}))

    for cid in ("first", "second"):
        detail = read_alignment_explanation(report, candidate_id=cid)
        assert [group["feature_id"] for group in detail["groups"]] == ["G"]
        (member,) = detail["groups"][0]["member_subjects"]
        assert member["peaks"] == [detail["candidates"][0]["terminal_peak"]["peak"]]


def test_a_cell_keeps_each_competing_alternative_once(tmp_path):
    """The same alternative from a cell's own risks, repeated, and again from
    its member's risk is stored once; a different one is kept beside it."""
    regroup = {
        "phase": "backfill",
        "risk_flags": ["accepted_competition", "backfill_competition"],
        "selected_owners": [["S1", 500.0, 1.0], ["S2", 500.0, 1.1]],
        "alternative_partition": [[["S1", 500.0, 1.0]], [["S2", 500.0, 1.1]]],
    }
    replace_it = {
        **regroup,
        "alternative_partition": [[["S1", 500.0, 1.0], ["S2", 500.0, 3.4]]],
    }
    report = tmp_path / "competition.sqlite"
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(
            [{"sample_key": s, "sample_stem": s} for s in ("S1", "S2")]
        )
        writer.add_final_group(
            "G",
            feature_id="G",
            disposition="established",
            members=[{"sample_key": "S2", "subject_id": "h2"}],
        )
        writer.add_cells(
            "G",
            [
                {
                    "sample_key": "S2",
                    "state": "detected",
                    "value": 1.0,
                    "membership_risks": [regroup, regroup],
                }
            ],
        )
        writer.add_member_risks({("S2", "h2"): {**regroup, "phase": "initial"}})
        writer.add_member_risks({("S2", "h2"): {**replace_it, "phase": "initial"}})
        writer.finalize(explanation_summary({}))
    assert read_review_evidence(report).groups["G"].cells["S2"]["competition"] == [
        {"chosen": ["S2", 500.0, 1.1], "other_choice": ["S2", 500.0, 3.4]},
        {"peers": []},
    ]


def test_a_member_subject_is_one_row_of_one_group(tmp_path):
    summary = explanation_summary({"neutral_loss_by_tag": {"A": 116.0}})
    samples = [{"sample_key": s, "sample_stem": s} for s in ("S1", "S2")]

    def member(sample, subject, peak):
        return {
            "sample_key": sample,
            "subject_id": subject,
            "physical_peak_keys": [peak],
        }

    report = tmp_path / "members.sqlite"
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(samples)
        writer.add_final_group(
            "G",
            feature_id="G",
            disposition="established",
            members=[member("S1", "h1", "p1")],
        )
        writer.extend_final_group(
            "G",
            source="G-batch-2",
            members=[member("S1", "h1", "p1"), member("S2", "h2", "p2")],
        )
        writer.add_cells("G", [{"sample_key": "S2", "state": "unresolved"}])
        writer.add_final_group(
            "H", feature_id="H", disposition="established", members=[]
        )
        writer.add_cells(
            "H",
            [
                {
                    "sample_key": "S2",
                    "state": "held_by_other_row",
                    "held_by": ["G-batch-2"],
                }
            ],
        )
        writer.add_member_risks(
            {
                ("S2", "h2"): {"risk_flags": ["member_flag"]},
                ("S2", "not-a-final-member"): {"risk_flags": ["other"]},
            }
        )
        writer.finalize(summary)
    detail = read_review_evidence(report).groups["G"]
    assert [m["sample_key"] for m in detail.members] == ["S1", "S2"]
    assert detail.cells["S2"]["risk_flags"] == ["member_flag"]
    held = read_review_evidence(report).groups["H"].cells["S2"]
    assert held["held_by"] == ["G"]


def _cell_decision(variant, *, origin=None, sample="S1"):
    """A real owner decision over evidence holding only what ``origin`` reads."""
    from types import SimpleNamespace as NS

    from xic_extractor.alignment.cell_decision.owner import (
        NoWriteCellDecision,
        NumericCellDecision,
        ProductionCellDecision,
    )

    peak = () if origin is None else (NS(physical_peak_key=None),)
    return ProductionCellDecision(
        subject=NS(canonical_sample=NS(sample_name=sample)),
        evidence=NS(
            measured_groups=(),
            held_by=("H",),
            direct_observations=peak,
            ms1_only_group_observations=(),
            own_direct_support=origin == "detected",
        ),
        payload=NumericCellDecision(value=10.0, source="raw")
        if variant == "numeric"
        else NoWriteCellDecision(variant),
        selected_integration=None,
    )


def test_each_producible_cell_state_round_trips_distinctly(tmp_path):
    from typing import get_args

    from xic_extractor.alignment.cell_decision.owner import CellOrigin, NoWriteState
    from xic_extractor.alignment_explanation.reader import read_row_cell_values
    from xic_extractor.alignment_explanation.review import (
        NO_VALUE_STATES,
        VALUE_STATES,
        review_cell,
    )

    origins = get_args(CellOrigin)
    reasons = get_args(NoWriteState)
    assert (set(VALUE_STATES), set(NO_VALUE_STATES)) == (set(origins), set(reasons))
    decisions = [("numeric", origin) for origin in origins]
    decisions.append(("not_quantifiable", "detected"))
    decisions += [(reason, None) for reason in reasons]
    samples = [f"S{i}" for i in range(len(decisions))]
    cells = [
        review_cell(_cell_decision(variant, origin=origin, sample=sid))
        for (variant, origin), sid in zip(decisions, samples, strict=True)
    ]
    report = tmp_path / "states.sqlite"
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples([{"sample_key": s, "sample_stem": s} for s in samples])
        writer.add_final_group(
            "G", feature_id="G", disposition="established", members=[]
        )
        writer.add_cells("G", cells)
        writer.add_final_group(
            "H", feature_id="H", disposition="established", members=[]
        )
        writer.finalize(explanation_summary({}))

    stored = read_review_evidence(report).groups["G"].cells
    states = [stored[sid]["state"] for sid in samples]
    assert states == [*origins, "not_quantifiable", *reasons]
    assert {sid: stored[sid]["held_by"] for sid in samples} == {
        sid: ["H"] if state == "held_by_other_row" else []
        for sid, state in zip(samples, states, strict=True)
    }
    assert len(set(states)) == len(set(origins) | set(reasons))
    assert {
        sid: (value, state)
        for _, sid, value, state, _ in read_row_cell_values(report, ["G"])
    } == {
        sid: (10.0 if state in origins else None, state)
        for sid, state in zip(samples, states, strict=True)
    }


def test_a_valued_cell_without_origin_is_refused():
    from xic_extractor.alignment_explanation.review import review_cell

    with pytest.raises(ValueError, match="origin"):
        review_cell(_cell_decision("numeric"))


def test_row_destination_is_derived_from_disposition(tmp_path):
    from xic_extractor.alignment_explanation.storage import open_readonly, read_counts

    report = tmp_path / "destination.sqlite"
    with ExplanationReportWriter(report) as writer:
        for name, feature_id, disposition in (
            ("A", "A", "established"),
            ("B", "B", "provisional"),
            ("C", "C", "unresolved"),
            ("D", None, "established"),
        ):
            writer.add_final_group(
                name, feature_id=feature_id, disposition=disposition, members=[]
            )
        writer.finalize(explanation_summary({}))
    with open_readonly(report) as db:
        assert dict(
            db.execute(
                "SELECT identifier,destination FROM review_items "
                "WHERE kind != 'candidate'"
            )
        ) == {"A": "matrix", "B": "archive", "C": "archive", "4": None}
        assert read_counts(db)["matrix_row_count"] == 1
    expected = {"A": "matrix", "B": "archive", "C": "archive", "4": None}
    evidence = read_review_evidence(report).groups
    assert {key: group.destination for key, group in evidence.items()} == expected


def test_candidate_curve_follows_terminal_member_despite_revisit_links(tmp_path):
    from xic_extractor.alignment_explanation.curves import encode_review_curve

    report = tmp_path / "revisit.sqlite"
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples([{"sample_key": "S", "sample_stem": "S"}])
        writer.add_candidate(
            "C", "S", precursor_mz=500.0, neutral_loss_tag="A", method_subject_id="m"
        )
        for key, rt in (("late", 23.0), ("early", 21.0)):
            writer.add_peak("S", key, (500.0, rt - 0.1, 10.0))
            writer.add_final_group(
                key,
                feature_id=key,
                disposition="established",
                members=[
                    {"sample_key": "S", "subject_id": key, "physical_peak_keys": [key]}
                ],
            )
            curve = encode_review_curve([rt - 0.2, rt, rt + 0.2], [0, 100, 0])
            writer.add_cells(
                key,
                [
                    {
                        "sample_key": "S",
                        "state": "detected",
                        "value": 1200.0,
                        "apex_rt_min": rt,
                        "integration_span": (key, rt - 0.2, rt + 0.2),
                        "observation_ids": [key],
                        "member_curves": [(key, "reference", True, curve)],
                    }
                ],
            )
        writer.add_terminal("C", "S", subject_id="early", physical_peak_key="early")
        writer.add_backfill_support("S", "m", ["late"])
        writer.finalize(explanation_summary({"neutral_loss_by_tag": {"A": 116.0}}))
    detail = read_alignment_explanation(report, candidate_id="C")
    assert {g["feature_id"] for g in detail["groups"]} == {"early", "late"}
    (candidate,) = read_review_curves(report, candidate_id="C").locations
    assert candidate.member_supported
    assert candidate.integration_span == (20.8, 21.2)
    assert candidate.rt_apex_min == 21.0


@pytest.mark.parametrize("source", [None, (252.1091, "dR", 1)])
def test_the_review_names_the_ion_a_fragment_came_from(tmp_path, source):
    from xic_extractor.alignment_explanation.reader import _Report
    from xic_extractor.alignment_explanation.storage import has_fragment_sources

    fields = ("CID", 251.6, 136.0618, 0.4, None, None, None)
    path = tmp_path / "report.sqlite"
    with ExplanationReportWriter(path) as writer:
        writer.declare_samples([{"sample_key": "s", "sample_stem": "s"}])
        writer.add_matches("s", "p", [(15, "PI", 136.06177, *fields[:6], source)])
        db = writer.connection
        assert has_fragment_sources(db) is (source is not None)
        report = object.__new__(_Report)
        report.db, report.has_matches = db, True
        report.has_sources = has_fragment_sources(db)
        peak = db.execute("SELECT id FROM peaks").fetchone()[0]
        [match] = report._matches({peak})[peak]
    assert match.get("source") == (
        None if source is None else {"mz": 252.1091, "loss": "dR", "isotope": 1}
    )
