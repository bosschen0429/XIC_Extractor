"""Tests for xic_inspector.api: selection contracts and readable payloads."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tests.alignment_explanation_fixtures import explanation_summary
from tests.inspector_fixtures import (
    NEUTRAL_LOSS_BY_TAG,
    add_witness,
    as_served,
    create_inspector_report,
    discovery,
    served_payload,
    witness_member,
)
from xic_extractor.alignment_explanation.writer import (
    ExplanationReportWriter,
)
from xic_inspector.api import (
    InspectorError,
    SelectionRequest,
    prepare_report,
)

ALL_SAMPLES = SelectionRequest(strategy="query", sample_ids=("S1", "S2"))


def test_candidate_query_finds_its_published_row(tmp_path):
    report, _, _ = create_inspector_report(tmp_path)
    payload = served_payload(
        report, SelectionRequest(strategy="query", candidate_ids=("C1",))
    )

    (item,) = payload["items"]
    (witness,) = item["witnesses"]
    assert (witness["candidate_id"], witness["row_key_id"]) == ("C1", "G1")
    assert item["group_counts"]["detect"] == 1


def test_group_query_keeps_unlinked_stored_cells_scoped_and_readable(tmp_path):
    stored_cell = {"sample_key": "S2", "source": "", "value": None}

    def other_group_and_hold(writer):
        writer.add_final_group(
            "G2", feature_id="G2", disposition="established", members=[]
        )
        writer.add_cells("G2", [{**stored_cell, "state": "not_searched"}])

    report, _, _ = create_inspector_report(
        tmp_path,
        candidate={"method_subject_id": "M1", "neutral_loss_tag": "dR"},
        cells=[
            {"sample_key": "S1", "state": "detected", "value": 1000.0},
            {**stored_cell, "state": "not_searched"},
        ],
        extend=other_group_and_hold,
    )

    payload = served_payload(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    )
    item = payload["items"][0]
    samples = {sample["sample_id"]: sample for sample in item["samples"]}

    assert set(samples) == {"S1", "S2"}
    assert samples["S2"]["sample_stem"] == "s2"
    assert samples["S2"]["quantitative_value"] is None
    assert samples["S2"]["blank_reason"] == "not_searched"
    assert samples["S2"]["risk_labels"] == []
    assert {witness["sample_key"] for witness in item["witnesses"]} == {"S1"}

    assert item["group_counts"] == {
        "detect": 1,
        "backfill": 0,
        "empty": 1,
        "missing": 0,
        "unresolved": 0,
    }
    assert item["badge"] == "recorded"

    scoped_payload = served_payload(
        report,
        SelectionRequest(strategy="query", group_ids=("G1",), sample_ids=("S1",)),
    )
    scoped_item = scoped_payload["items"][0]
    (scoped_sample,) = scoped_item["samples"]
    assert scoped_sample["sample_id"] == "S1"
    assert scoped_sample["quantitative_value"] == 1000.0


def test_review_candidate_scope_paginates_in_recorded_order(tmp_path):
    def ungrouped(writer):
        for cid in ("last", "first", "middle"):
            writer.add_candidate(cid, "S2", precursor_mz=510.0, **discovery(cid))

    report, _, _ = create_inspector_report(tmp_path, extend=ungrouped)
    prepared = prepare_report(
        report,
        SelectionRequest(
            strategy="query",
            review_scope="candidates",
            sample_ids=("S1", "S2"),
            offset=1,
            limit=2,
        ),
    )
    assert [
        item["witnesses"][0]["candidate_id"] for item in prepared.payload["items"]
    ] == ["first", "middle"]


@pytest.fixture(scope="module")
def saved_report(tmp_path_factory):
    report, _, _ = create_inspector_report(tmp_path_factory.mktemp("selection"))
    return report


@pytest.mark.parametrize(
    "selection",
    [
        SelectionRequest(limit=0),
        SelectionRequest(offset=-1),
        SelectionRequest(strategy="sample", candidate_ids=("C1",)),
        SelectionRequest(strategy="query"),
        SelectionRequest(sample_ids=("  ",)),
    ],
)
def test_invalid_request_is_rejected(saved_report, selection):
    with pytest.raises(InspectorError):
        prepare_report(saved_report, selection)


def test_missing_source_is_rejected(tmp_path):
    with pytest.raises(InspectorError):
        prepare_report(tmp_path / "missing.sqlite", ALL_SAMPLES)


def test_source_bound_to_a_changed_matrix_is_rejected(tmp_path):
    report, matrix, _ = create_inspector_report(tmp_path)
    matrix.write_text("tampered content", encoding="utf-8")
    with pytest.raises(InspectorError):
        prepare_report(report, ALL_SAMPLES)


@pytest.mark.parametrize(
    "binding",
    [
        r"\\server.invalid\share\matrix.tsv",
        "//server.invalid/share/matrix.tsv",
        r"\\?\UNC\server.invalid\share\matrix.tsv",
        r"C:\folder\matrix.tsv",
        "C:matrix.tsv",
        "/matrix.tsv",
        r"..\matrix.tsv",
        "subdir/matrix.tsv",
        "other:matrix.tsv",
        "NUL.tsv",
    ],
)
def test_report_rejects_nonlocal_matrix_before_filesystem_access(
    tmp_path, monkeypatch, binding
):
    report, _, _ = create_inspector_report(tmp_path)
    with closing(sqlite3.connect(report)) as db, db:
        db.execute("UPDATE run SET matrix_file = ?", (binding,))

    def guard(operation):
        def checked(path, *args, **kwargs):
            if path.suffix == ".tsv":
                pytest.fail(f"Unexpected {operation.__name__} on {path}")
            return operation(path, *args, **kwargs)

        return checked

    for method in ("resolve", "stat", "lstat", "open"):
        monkeypatch.setattr(Path, method, guard(getattr(Path, method)))
    with pytest.raises(InspectorError, match="Invalid bound matrix"):
        prepare_report(report, ALL_SAMPLES)


def test_bound_matrix_cannot_redirect_through_a_link(tmp_path):
    report, matrix, _ = create_inspector_report(tmp_path)
    target = matrix.rename(tmp_path / "elsewhere.tsv")
    try:
        matrix.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip(f"Cannot create file symlink: {exc}")
    with pytest.raises(InspectorError, match="Invalid bound matrix"):
        prepare_report(report, ALL_SAMPLES)


def test_matrix_selection_preserves_sample_order_and_unknown_scope(tmp_path):
    report, _, _ = create_inspector_report(
        tmp_path,
        samples=[
            {"sample_stem": "b_sample", "sample_key": "S_B"},
            {"sample_stem": "a_sample", "sample_key": "S_A"},
        ],
    )
    prepared = prepare_report(
        report, SelectionRequest(strategy="query", review_scope="matrix")
    )
    assert prepared.sample_ids == ("S_A", "S_B")
    assert [sample["id"] for sample in prepared.payload["samples"]] == ["S_B", "S_A"]

    unknown = served_payload(
        report, SelectionRequest(strategy="query", sample_ids=("UNKNOWN_S",))
    )
    assert unknown["samples"] == []
    assert unknown["items"] == []


def test_real_source_query_uses_one_scoped_candidate_observation(tmp_path):
    def second_witness(writer):
        writer.add_peak("S2", "obs-02", (None, 8.0, None))
        writer.add_candidate("C2", "S2", precursor_mz=600.0, **discovery("C2"))
        writer.add_terminal(
            "C2",
            "S2",
            subject_id="h2",
            physical_peak_key="obs-02",
        )

    report, _, _ = create_inspector_report(
        tmp_path,
        prepare=second_witness,
        group={
            "feature_id": None,
            "members": [
                witness_member("S1", "hypothesis-01", "obs-01"),
                witness_member("S2", "h2", "obs-02"),
            ],
        },
        cells=[],
    )
    result = prepare_report(
        report,
        SelectionRequest(
            strategy="query",
            candidate_ids=("C1",),
            mz_min=500.0,
            mz_max=500.0,
            rt_min=8.0,
            rt_max=8.0,
        ),
    )
    assert result.selected_count == 0
    result = prepare_report(
        report,
        SelectionRequest(
            strategy="query",
            sample_ids=("S1",),
            candidate_ids=("C1",),
            mz_min=500.0,
            mz_max=500.0,
            rt_min=1.0,
            rt_max=1.0,
        ),
    )
    payload = as_served(result.payload)
    assert result.selected_count == 1
    item = payload["items"][0]
    assert [w["sample_key"] for w in item["witnesses"]] == ["S1"]


def test_source_strata_use_only_selected_samples_actual_cells(tmp_path):
    report, _, _ = create_inspector_report(
        tmp_path,
        cells=[
            {"sample_key": "S1", "state": "detected", "value": 1000.0},
            {"sample_key": "S2", "state": "unavailable", "value": None},
        ],
    )
    full = served_payload(report, ALL_SAMPLES)
    assert full["items"][0]["stratum"] == "null"
    full_samples = {s["sample_id"]: s for s in full["items"][0]["samples"]}
    assert full_samples["S1"]["quantitative_value"] == 1000.0
    assert full_samples["S2"]["quantitative_value"] is None
    scoped = served_payload(
        report, SelectionRequest(strategy="query", sample_ids=("S1",))
    )
    item = scoped["items"][0]
    assert item["stratum"] == "rest"
    assert item["samples"][0]["quantitative_value"] == 1000.0
    assert [sample["sample_id"] for sample in item["samples"]] == ["S1"]


def test_legitimate_candidate_without_observation_remains_available_as_metadata(
    tmp_path,
):
    report, _, _ = create_inspector_report(
        tmp_path,
        extend=lambda writer: writer.add_candidate(
            "not-acquired", "S2", precursor_mz=None, **discovery("not-acquired")
        ),
    )
    result = prepare_report(
        report, SelectionRequest(strategy="query", candidate_ids=("not-acquired",))
    )
    payload = as_served(result.payload)
    assert result.selected_count == 1
    item = payload["items"][0]
    assert item["curves"] == []


def test_candidate_presentation_ids_preserve_sample_identity(tmp_path):
    def shared_candidate_id(writer):
        for sid in ("S1", "S2"):
            writer.add_candidate(
                "shared-id", sid, precursor_mz=None, **discovery("shared-id")
            )

    report, _, _ = create_inspector_report(tmp_path, extend=shared_candidate_id)
    payload = served_payload(
        report, SelectionRequest(strategy="query", candidate_ids=("shared-id",))
    )
    items = payload["items"]
    assert len({i["id"] for i in items}) == 2
    assert {
        (i["samples"][0]["sample_id"], i["witnesses"][0]["candidate_id"]) for i in items
    } == {
        ("S1", "shared-id"),
        ("S2", "shared-id"),
    }
    assert all("quantitative_value" not in i["samples"][0] for i in items)
    assert all("blank_reason" not in i["samples"][0] for i in items)


def test_sample_without_a_cell_keeps_evidence_but_has_no_origin(tmp_path):
    report, _, _ = create_inspector_report(
        tmp_path,
        candidate={"method_subject_id": "M1", "neutral_loss_tag": "dR"},
        cells=[],
    )

    payload = served_payload(report, ALL_SAMPLES)
    item = payload["items"][0]

    assert item["review_summary"]["origin_kinds"] == ["unavailable"]
    origin = item["samples"][0]["support_origin"]
    peak = item["witnesses"][0]["observation_id"]
    assert peak is not None
    assert origin == {
        "kind": "unavailable",
        "observation_refs": [peak],
    }


def test_recovery_origin_survives_zero_terminal_final_cell_binding(tmp_path):
    peak = None

    def backfill_recovery(writer):
        nonlocal peak
        peak = writer.add_peak("S1", "obs-01", (None, 1.0, None))
        writer.add_backfill_support("S1", "M1", ("hypothesis-01",))

    report, _, _ = create_inspector_report(
        tmp_path,
        candidate={"method_subject_id": "M1", "neutral_loss_tag": "dR"},
        observed=False,
        group={
            "members": [
                {
                    "sample_key": "S1",
                    "subject_id": "hypothesis-01",
                    "physical_peak_keys": ["obs-01"],
                }
            ]
        },
        base_cell={
            "state": "backfilled",
            "observation_ids": ["obs-01"],
        },
        extend=backfill_recovery,
    )

    payload = served_payload(report, ALL_SAMPLES)
    item = payload["items"][0]

    assert item["witnesses"][0]["observation_id"] is None
    assert item["review_summary"]["observed_sample_count"] == 1
    assert item["review_summary"]["origin_kinds"] == ["backfilled"]
    origin = item["samples"][0]["support_origin"]
    assert origin["kind"] == "backfilled"
    assert origin["observation_refs"] == [peak]


def test_obsolete_istd_display_calibration_requires_rerun_alignment(tmp_path):
    report, _, _ = create_inspector_report(tmp_path)
    with sqlite3.connect(report) as connection:
        connection.execute("ALTER TABLE run DROP COLUMN sample_rt_calibration")
        connection.execute("ALTER TABLE run ADD COLUMN known_istd_reference TEXT")
    with pytest.raises(InspectorError, match="重新執行 Alignment"):
        prepare_report(report, ALL_SAMPLES)


def test_sample_answers_keep_null_zero_and_unknown_distinct(
    tmp_path,
):
    report, _, _ = create_inspector_report(
        tmp_path,
        cells=[
            {"sample_key": "S1", "state": "unavailable", "value": None},
            {"sample_key": "S2", "state": "detected", "value": 0},
        ],
    )

    payload = served_payload(report, ALL_SAMPLES)
    item = payload["items"][0]
    samples = {sample["sample_id"]: sample for sample in item["samples"]}
    assert samples["S1"]["quantitative_value"] is None
    assert samples["S2"]["quantitative_value"] == 0
    assert samples["S2"]["risk_labels"] == []
    assert samples["S1"]["blank_reason"] == "unavailable"
    assert "blank_reason" not in samples["S2"]
    assert item["group_counts"] == {
        "detect": 1,
        "backfill": 0,
        "empty": 1,
        "missing": 0,
        "unresolved": 0,
    }


def test_excluded_candidate_has_no_curve_or_quantitative_value(tmp_path):
    excluded = {
        "C2": ("discovery_candidate_not_search_eligible", "未進入跨樣本比對"),
        "C3": ("criterion_not_supported", "不符合方法條件"),
    }

    def excluded_candidates(writer):
        for candidate_id, (reason, _) in excluded.items():
            writer.add_candidate(
                candidate_id,
                "S2",
                precursor_mz=510.0,
                method_subject_id="M1",
                neutral_loss_tag="dR",
            )
            writer.add_exclusion(candidate_id, "S2", reason)

    report, _, _ = create_inspector_report(tmp_path, extend=excluded_candidates)

    payload = served_payload(report, ALL_SAMPLES)
    items = payload["items"]
    candidates = {
        item["witnesses"][0]["candidate_id"]: item
        for item in items
        if item["kind"] == "candidate"
    }

    for candidate_id, (_, title) in excluded.items():
        item = candidates[candidate_id]
        sample = item["samples"][0]
        assert sample["sample_id"] == "S2"
        assert item["title"] == title
        assert item["stratum"] == "excluded"
        assert item["curves"] == []
        assert "quantitative_value" not in sample


def test_readable_numeric_formatting_keeps_scientific_payload_precision(tmp_path):
    area = 28578.925063705414

    report, _, _ = create_inspector_report(
        tmp_path,
        candidate={"method_subject_id": "M1", "neutral_loss_tag": "dR"},
        base_cell={"value": area},
    )

    payload = served_payload(report, ALL_SAMPLES)
    item = payload["items"][0]
    assert item["samples"][0]["quantitative_value"] == area


@pytest.mark.parametrize("state,sample_count", [("established", 2), ("provisional", 1)])
def test_source_labels_explain_recorded_group_and_sample_outcome(
    tmp_path, state, sample_count
):
    source_code = "trapezoid_counts_seconds_on_canonical_signal"
    cells = [
        {
            "sample_key": "S1",
            "state": "detected",
            "value": 1000.0,
            "source": source_code,
        },
        {
            "sample_key": "S2",
            "state": "detected",
            "value": 700.0,
            "source": source_code,
        },
    ][:sample_count]
    report, _, _ = create_inspector_report(
        tmp_path,
        candidate={"method_subject_id": "M1", "neutral_loss_tag": "dR"},
        group={"disposition": state},
        cells=cells,
    )
    payload = served_payload(report, ALL_SAMPLES)
    item = payload["items"][0]
    assert len(item["samples"]) == sample_count
    assert ("已建立" if state == "established" else "證據不足") in item["title"]
    assert item["group_counts"]["detect"] == sample_count
    assert all("blank_reason" not in s for s in item["samples"])
    assert not any(
        token in item["title"]
        for token in ("G1", "一致", "成功", "有效", "信心", "原始理由")
    )
    for sample in item["samples"]:
        assert sample["support_origin"]["kind"] == "detected"
        assert sample["risk_labels"] == []


def _create_nearest_mz_db(directory, rows):
    """Publish small matrix rows with independently chosen display coordinates."""
    report = directory / "nearby.sqlite"
    matrix = directory / "matrix.tsv"
    matrix.write_text("saved matrix", encoding="utf-8")
    samples = [{"sample_key": sid, "sample_stem": sid} for sid in ("S1", "S2")]
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(samples)
        for row in rows:
            rid = row["id"]
            members = [
                add_witness(writer, f"{rid}-{sid}", sid, rt=rt, precursor_mz=mz)
                for sid, mz, rt in row["witnesses"]
            ]
            writer.add_final_group(
                rid,
                feature_id=rid,
                disposition="established"
                if row.get("route", "matrix") == "matrix"
                else "provisional",
                members=members,
            )
            writer.add_cells(
                rid,
                [
                    {
                        "sample_key": sid,
                        "state": "unresolved" if row.get("unresolved") else "detected",
                        "value": None if row.get("unresolved") else 10,
                    }
                    for sid in row.get(
                        "samples", [sid for sid, _, _ in row["witnesses"]]
                    )
                ],
            )
        writer.finalize(
            explanation_summary(
                {
                    "neutral_loss_by_tag": NEUTRAL_LOSS_BY_TAG,
                    "matrix_path": str(matrix),
                    "matrix_sha256": hashlib.sha256(matrix.read_bytes()).hexdigest(),
                    "samples": samples,
                },
            )
        )
    return report, matrix


def test_nearest_mz_lists_every_row_nearest_first(tmp_path):
    report, matrix = _create_nearest_mz_db(
        tmp_path,
        [
            {"id": "c", "witnesses": [("S1", 123.4567, None)]},
            {"id": "b", "witnesses": [("S1", 123.4006, 2)]},
            {"id": "a", "witnesses": [("S1", 123.3998, None)]},
        ],
    )
    original = [path.read_bytes() for path in (report, matrix)]
    query = 123.4
    prepared = prepare_report(
        report,
        SelectionRequest(strategy="query", review_scope="matrix", nearest_mz=query),
    )
    items = prepared.payload["items"]
    assert [item["precursor_mz"] for item in items] == [
        123.3998,
        123.4006,
        123.4567,
    ]
    assert [item["mz_distance"] for item in items] == pytest.approx(
        [0.0002, 0.0006, 0.0567]
    )
    assert prepared.matched_count == 3
    assert prepared.payload["selection"]["nearest_mz"] == query
    assert prepared.payload["selection"]["missing_mz_count"] == 0
    exact = prepare_report(
        report,
        SelectionRequest(strategy="query", review_scope="matrix", group_ids=("a",)),
    )
    assert "nearest_mz" not in exact.payload["selection"]
    assert "missing_mz_count" not in exact.payload["selection"]
    assert "mz_distance" not in exact.payload["items"][0]
    assert exact.payload["items"][0]["precursor_mz"] == 123.3998
    assert [path.read_bytes() for path in (report, matrix)] == original


def test_nearest_mz_ranks_unrounded_display_mz_not_closest_witness(tmp_path):
    report, _ = _create_nearest_mz_db(
        tmp_path,
        [
            {"id": "multi", "witnesses": [("S1", 123.4008, 1), ("S2", 123.4, 1)]},
            {"id": "near", "witnesses": [("S1", 123.4004, 1)]},
            {"id": "round-a", "witnesses": [("S1", 123.400041, 1)]},
            {"id": "round-b", "witnesses": [("S1", 123.400049, 1)]},
        ],
    )
    prepared = prepare_report(
        report,
        SelectionRequest(
            strategy="query", review_scope="matrix", nearest_mz=123.400048
        ),
    )
    items = prepared.payload["items"]
    assert [i["witnesses"][0]["row_key_id"] for i in items] == [
        "round-b",
        "round-a",
        "near",
        "multi",
    ]
    assert [i["precursor_mz"] for i in items] == [
        123.400049,
        123.400041,
        123.4004,
        123.4008,
    ]
    assert items[-1]["mz_distance"] == pytest.approx(123.4008 - 123.400048)


def test_matrix_row_is_listed_and_found_by_the_matrix_mz_and_rt(tmp_path):
    report, _ = _create_nearest_mz_db(
        tmp_path,
        [
            {
                "id": "shifted",
                "witnesses": [("S1", 500.0, 23.96), ("S2", 500.002, 22.2)],
            },
            {
                "id": "later",
                "witnesses": [("S1", 500.004, 26.0), ("S2", 500.004, 26.0)],
            },
            {
                "id": "unpaired",
                "route": "archive",
                "witnesses": [("S1", 500.0, 23.96)],
            },
        ],
    )
    matrix = tmp_path / "matrix.tsv"
    matrix.write_text(
        "Mz\tRT\tS1\tS2\n500.0010\t23.08\t10\t10\n500.0040\t26\t10\t10\n",
        encoding="utf-8",
    )
    digest = hashlib.sha256(matrix.read_bytes()).hexdigest()
    with closing(sqlite3.connect(report)) as db, db:
        db.execute("UPDATE run SET matrix_sha256 = ?", (digest,))
    (tmp_path / "alignment_run_metadata.json").write_text(
        json.dumps(
            {
                "matrix_identity": {
                    "matrix_sha256": digest.upper(),
                    "rows": [["shifted", 500.001], ["later", 500.004]],
                }
            }
        ),
        encoding="utf-8",
    )

    def listed(**filters):
        request = SelectionRequest(strategy="query", **filters)
        return [
            (item["precursor_mz"], item["rt_apex_min"])
            for item in prepare_report(report, request).payload["items"]
        ]

    around = {"rt_min": 22.88, "rt_max": 23.28}
    assert listed(review_scope="matrix", **around) == [(500.001, 23.08)]
    assert listed(review_scope="matrix", nearest_mz=500.001)[0] == (500.001, 23.08)
    assert listed(review_scope="matrix", rt_min=23.9, rt_max=24.0) == []
    assert listed(review_scope="archive", rt_min=23.9, rt_max=24.0) == [(500.0, 23.96)]


def test_nearest_mz_applies_rt_eligibility_without_replacing_display_witness(tmp_path):
    report, _ = _create_nearest_mz_db(
        tmp_path,
        [
            {"id": "multi", "witnesses": [("S1", 123.4009, 20), ("S2", 123.4, 5)]},
            {"id": "near", "witnesses": [("S1", 123.4004, 5)]},
            {"id": "no-rt", "witnesses": [("S1", 123.4, None)]},
        ],
    )
    prepared = prepare_report(
        report,
        SelectionRequest(
            strategy="query", review_scope="matrix", nearest_mz=123.4, rt_max=10
        ),
    )
    near, multi = prepared.payload["items"]
    assert near["precursor_mz"] == 123.4004
    assert multi["precursor_mz"] == 123.4009
    assert multi["rt_apex_min"] == 20
    assert multi["mz_distance"] == pytest.approx(0.0009)
    scoped = prepare_report(
        report,
        SelectionRequest(
            strategy="query",
            review_scope="matrix",
            nearest_mz=123.4,
            sample_ids=("S2",),
            rt_max=10,
        ),
    )
    assert len(scoped.payload["items"]) == 1
    assert scoped.payload["items"][0]["precursor_mz"] == 123.4
    assert scoped.payload["items"][0]["mz_distance"] == 0


def test_nearest_mz_sorts_full_population_before_stable_pagination(tmp_path):
    coordinates = {f"item-{i:02}": 200 + (30 - i) / 20000 for i in range(31)}
    coordinates.update({"tie-z": 200.0018, "tie-a": 200.0018})
    report, _ = _create_nearest_mz_db(
        tmp_path,
        [{"id": key, "witnesses": [("S1", mz, 1)]} for key, mz in coordinates.items()],
    )
    expected = sorted(coordinates, key=lambda key: (abs(coordinates[key] - 200), key))
    pages = []
    for offset in (0, 25):
        prepared = prepare_report(
            report,
            SelectionRequest(
                strategy="query",
                review_scope="matrix",
                nearest_mz=200,
                limit=25,
                offset=offset,
            ),
        )
        assert prepared.matched_count == 33
        pages.extend(i["witnesses"][0]["row_key_id"] for i in prepared.payload["items"])
    assert pages == expected
    assert len(set(pages)) == 33
    assert pages[0] == "item-30"


def test_nearest_mz_excludes_invalid_display_mz_and_respects_matrix_scope(tmp_path):
    rows = [
        {"id": "valid", "witnesses": [("S1", 123.4005, None)], "unresolved": True},
        {"id": "resolved", "witnesses": [("S1", 123.4, 1)]},
        {"id": "archive", "witnesses": [("S1", 123.4, 1)], "route": "archive"},
        {"id": "missing-first", "witnesses": [("S1", None, 1), ("S2", 123.4, 1)]},
        {"id": "without-witness", "witnesses": [], "samples": ["S1"]},
    ]
    rows.extend(
        {"id": label, "witnesses": [("S1", mz, 1)]}
        for label, mz in (("zero", 0), ("negative", -1), ("missing", None))
    )
    report, _ = _create_nearest_mz_db(tmp_path, rows)
    matrix = prepare_report(
        report,
        SelectionRequest(strategy="query", review_scope="matrix", nearest_mz=123.4),
    )
    assert [i["witnesses"][0]["row_key_id"] for i in matrix.payload["items"]] == [
        "resolved",
        "valid",
    ]
    assert matrix.payload["selection"]["missing_mz_count"] == 5
    assert matrix.matched_count == 2
    subset = prepare_report(
        report,
        SelectionRequest(
            strategy="query",
            review_scope="matrix",
            group_ids=("valid", "without-witness", "archive"),
            nearest_mz=123.4,
        ),
    )
    assert [i["precursor_mz"] for i in subset.payload["items"]] == [123.4005]
    assert subset.payload["selection"]["missing_mz_count"] == 1
    unresolved = prepare_report(
        report,
        SelectionRequest(strategy="query", review_scope="unresolved", nearest_mz=123.4),
    )
    assert [i["precursor_mz"] for i in unresolved.payload["items"]] == [123.4005]
    assert unresolved.payload["selection"]["missing_mz_count"] == 0


@pytest.mark.parametrize(
    "value", [True, "123.4", "", 0, -1, float("nan"), float("inf")]
)
def test_nearest_mz_rejects_invalid_values(saved_report, value):
    with pytest.raises(InspectorError):
        prepare_report(
            saved_report,
            SelectionRequest(strategy="query", review_scope="matrix", nearest_mz=value),
        )


@pytest.mark.parametrize(
    "conflict",
    [
        {"strategy": "sample"},
        {"review_scope": "all"},
        {"review_scope": "archive"},
        {"review_scope": "candidates"},
        {"mz_min": 100},
        {"mz_max": 200},
        {"candidate_ids": ("C1",)},
        {"target_ids": ("T1",)},
        {"target_role": "ISTD"},
        {"attention_only": True},
    ],
)
def test_nearest_mz_rejects_mixed_modes(saved_report, conflict):
    values = dict(strategy="query", review_scope="matrix", nearest_mz=123.4)
    values.update(conflict)
    with pytest.raises(InspectorError):
        prepare_report(saved_report, SelectionRequest(**values))


def test_nearest_mz_rejects_delta_mass_review(tmp_path):
    from tests.delta_mass_review_fixtures import write_review

    source = write_review(tmp_path)
    with pytest.raises(InspectorError, match="indexed Untargeted matrix"):
        prepare_report(
            source,
            SelectionRequest(strategy="query", review_scope="matrix", nearest_mz=500),
        )


@pytest.mark.parametrize("role", ["", "analyte", "QC", 123, False, []])
def test_target_role_rejects_noncanonical_requests(saved_report, role):
    with pytest.raises(InspectorError, match="target_role"):
        prepare_report(
            saved_report, SelectionRequest(strategy="query", target_role=role)
        )


def test_target_role_requires_query_strategy(saved_report):
    with pytest.raises(InspectorError, match="query strategy"):
        prepare_report(
            saved_report, SelectionRequest(strategy="sample", target_role="ISTD")
        )


def test_target_role_rejects_untargeted_evidence(tmp_path):
    report, _, _ = create_inspector_report(tmp_path)
    with pytest.raises(InspectorError, match="Targeted XLSX"):
        prepare_report(report, SelectionRequest(strategy="query", target_role="ISTD"))


def test_target_role_rejects_delta_mass_review(tmp_path):
    from tests.delta_mass_review_fixtures import write_review

    source = write_review(tmp_path)
    with pytest.raises(InspectorError, match="Targeted XLSX"):
        prepare_report(source, SelectionRequest(strategy="query", target_role="ISTD"))


@pytest.mark.parametrize(
    "old_run",
    [
        "CREATE TABLE metadata (key TEXT PRIMARY KEY, payload TEXT)",
        "CREATE TABLE run (payload TEXT NOT NULL)",
    ],
    ids=["metadata-table", "payload-run"],
)
def test_old_explanation_requires_rerun(tmp_path: Path, old_run: str) -> None:
    path, _matrix, _digest = create_inspector_report(tmp_path)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE run")
        connection.execute(old_run)
    with pytest.raises(InspectorError, match="重新執行 Alignment"):
        prepare_report(path, ALL_SAMPLES)
