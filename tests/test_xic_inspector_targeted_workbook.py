"""Saved Targeted facts remain attributable and read-only through Inspector."""

from __future__ import annotations

import hashlib
from shutil import copyfile
from unittest.mock import Mock

import pytest
from openpyxl import Workbook, load_workbook

from tests.workbench_http import workbench_client
from tests.workbench_review_fixtures import review_workspace
from tests.xic_inspector_targeted_workbook_fixtures import (
    RUN_METADATA,
    save_judged_curves,
    stamp_later_run,
    write_rare_detection_workbook,
)
from xic_inspector.api import (
    InspectorError,
    SelectionRequest,
    prepare_report,
    resolve_source,
)


@pytest.fixture
def workbook(tmp_path):
    path = tmp_path / "targeted.xlsx"
    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(["Label", "Role", "ISTD Pair", "m/z", "RT min", "RT max", "ppm tol"])
    targets.append(["Analyte", "Analyte", "ISTD", 258.1085, 8, 10, 7.5])
    targets.append(["ISTD", "ISTD", None, 261.127, 8, 10, 13.0])
    results = book.create_sheet("XIC Results")
    results.append(
        [
            "SampleName",
            "Group",
            "Target",
            "RT",
            "Area",
            "PeakStart",
            "PeakEnd",
            "依據",
            "疑點",
            "Counted Detection",
        ]
    )
    results.append(
        [
            "Sample A",
            "A",
            "Analyte",
            "ND",
            "ND",
            "ND",
            "ND",
            "未符方法條件",
            None,
            "FALSE",
        ]
    )
    results.append(
        ["Sample A", "A", "ISTD", 8.8, 0, 8.7, 8.9, "無可用 MS1 峰", None, "FALSE"]
    )
    results.append(
        [
            "Sample B",
            None,
            "Analyte",
            9.1,
            123.456,
            9.0,
            9.2,
            "ISTD 確認",
            '<script>alert("unsafe")</script>',
            "TRUE",
        ]
    )
    results.append(
        ["Sample B", None, "ISTD", 9.0, None, 8.9, 9.1, "無可用 MS1 峰", None, "FALSE"]
    )
    metadata = book.create_sheet("Run Metadata")
    metadata.append(["Key", "Value"])
    metadata.append(["targeted_output_schema_version", "targeted_output"])
    metadata.append(["signal_processing_method", "gaussian"])
    metadata.append(["signal_processing_window_points", 21])
    metadata.append(["mass_recalibration", "none"])
    for row in RUN_METADATA:
        metadata.append(row)
    book.save(path)
    book.close()
    return path


def _open_target(request, workbook, target="Analyte"):
    status, page, _ = request("/api/open", {"source": str(workbook)})
    assert status == 200, page
    return page, *_show_target(request, page, target)


def _show_target(request, page, target):
    status, listed, _ = request(
        "/api/query",
        {"result_id": page["result_id"], "target_id": target, "offset": 0, "limit": 1},
    )
    assert status == 200, listed
    status, detail, _ = request(
        "/api/detail",
        {"page_id": listed["page_id"], "item_id": listed["items"][0]["id"]},
    )
    assert status == 200, detail
    status, view, _ = request(f"/api/views/{detail['view_id']}")
    assert status == 200, view
    return detail, view["items"][0]


_RT = tuple(8.0 + index / 100 for index in range(25))
_PEAK = tuple(1000.0 * 0.5 ** (abs(index - 12) / 2) for index in range(25))
_JUDGED = {
    ("Sample B", "Analyte"): (_RT, _PEAK),
    ("Sample B", "ISTD"): (_RT, tuple(2 * value for value in _PEAK)),
    ("Sample A", "ISTD"): (_RT[:5], _PEAK[:5]),
    ("Sample A", "Analyte"): (_RT, (0.0,) * 25),
    ("Sample B", "Unpaired"): (_RT, _PEAK),
}


def test_opening_a_target_shows_the_xic_the_run_saved_for_it_and_its_istd(workbook):
    save_judged_curves(workbook, _JUDGED)
    before = workbook.read_bytes()

    with workbench_client(review_workspace()) as request:
        _, detail, item = _open_target(request, workbook)
        status, refused, _ = request(
            "/api/curves", {"view_id": detail["view_id"], "sample_ids": ["Sample B"]}
        )

    saved = item["saved_curves"]
    assert saved["state"] == "saved"
    assert set(saved["samples"]) == {"Sample A", "Sample B"}
    shown = saved["samples"]["Sample B"]
    assert set(shown) == {"target", "istd"}
    assert (tuple(shown["target"]["rt"]), tuple(shown["target"]["raw"])) == _JUDGED[
        "Sample B", "Analyte"
    ]
    assert tuple(shown["istd"]["raw"]) == _JUDGED["Sample B", "ISTD"][1]
    smoothed = shown["target"]["smoothed"]
    assert len(smoothed) == len(_RT)
    assert 0 < max(smoothed) < max(_PEAK)
    assert smoothed.index(max(smoothed)) == 12
    assert saved["samples"]["Sample A"]["target"]["smoothed"] is None
    assert saved["samples"]["Sample A"]["istd"]["smoothed"] is None
    assert (status, "RAW" in refused["error"]) == (400, True)
    assert workbook.read_bytes() == before


def test_saved_curves_are_redrawn_with_the_smoothing_the_run_recorded(workbook):
    book = load_workbook(workbook)
    book["Run Metadata"]["B4"] = 31
    book.save(workbook)
    book.close()
    save_judged_curves(workbook, _JUDGED)

    with workbench_client(review_workspace()) as request:
        _, _, item = _open_target(request, workbook)

    shown = item["saved_curves"]["samples"]["Sample B"]["target"]
    assert tuple(shown["raw"]) == _PEAK
    assert shown["smoothed"] is None


def test_a_workbook_edited_and_saved_again_keeps_its_curves(workbook):
    save_judged_curves(workbook, _JUDGED)
    book = load_workbook(workbook)
    book["XIC Results"]["E4"] = 999
    book.save(workbook)
    book.close()

    with workbench_client(review_workspace()) as request:
        _, _, item = _open_target(request, workbook)

    assert item["saved_curves"]["state"] == "saved"
    shown = item["saved_curves"]["samples"]["Sample B"]["target"]
    assert tuple(shown["raw"]) == _PEAK
    assert [(r["SampleName"], r["Area"]) for r in item["details"]["records"]] == [
        ("Sample A", "ND"),
        ("Sample B", 999),
    ]


@pytest.mark.parametrize("left", ["nothing", "curves_of_another_run"])
def test_a_workbook_without_its_own_curves_still_shows_its_saved_values(workbook, left):
    if left == "curves_of_another_run":
        save_judged_curves(workbook, _JUDGED)
        stamp_later_run(workbook)

    with workbench_client(review_workspace()) as request:
        page, _, item = _open_target(request, workbook)

    assert page["overview"]["targets"][0]["counted"] == 1
    assert item["saved_curves"] == {
        "state": "absent" if left == "nothing" else "unbound",
        "file": "targeted.curves.sqlite",
        "samples": {},
    }
    assert [
        (r["SampleName"], r["RT"], r["Area"]) for r in item["details"]["records"]
    ] == [
        ("Sample A", "ND", "ND"),
        ("Sample B", 9.1, 123.456),
    ]


def _swap_in_another_run(workbook, curves):
    other = workbook.with_name("another-run.xlsx")
    copyfile(workbook, other)
    stamp_later_run(other)
    copyfile(save_judged_curves(other, _JUDGED), curves)


@pytest.mark.parametrize(
    ("change", "state"),
    [
        (_swap_in_another_run, "unbound"),
        (lambda _, curves: curves.write_bytes(b"not sqlite"), "unbound"),
        (lambda _, curves: curves.unlink(), "absent"),
    ],
    ids=["another_run", "unreadable", "gone"],
)
def test_an_open_result_never_shows_curves_that_stopped_being_its_own(
    workbook, change, state
):
    curves = save_judged_curves(workbook, _JUDGED)

    with workbench_client(review_workspace()) as request:
        page, _, first = _open_target(request, workbook)
        change(workbook, curves)
        _, item = _show_target(request, page, "Analyte")

    assert first["saved_curves"]["state"] == "saved"
    assert item["saved_curves"] == {
        "state": state,
        "file": curves.name,
        "samples": {},
    }
    assert item["details"] == first["details"]


def test_a_curve_file_put_back_beside_an_open_result_is_shown(workbook):
    curves = save_judged_curves(workbook, _JUDGED)
    own = curves.read_bytes()
    curves.unlink()

    with workbench_client(review_workspace()) as request:
        page, _, first = _open_target(request, workbook)
        curves.write_bytes(own)
        _, item = _show_target(request, page, "Analyte")

    assert first["saved_curves"]["state"] == "absent"
    assert item["saved_curves"]["state"] == "saved"
    assert set(item["saved_curves"]["samples"]) == {"Sample A", "Sample B"}


def test_targeted_http_review_preserves_values_scope_and_source(workbook):
    before = hashlib.sha256(workbook.read_bytes()).hexdigest()
    files = set(workbook.parent.iterdir())
    with workbench_client(review_workspace()) as request:
        status, page, _ = request("/api/open", {"source": str(workbook.parent)})
        assert status == 200
        assert page["source_kind"] == "targeted_workbook"
        overview = page["overview"]
        assert overview["result_count"] == 4
        assert overview["targets"][0]["counted"] == 1
        assert [item["title"] for item in page["items"]] == ["Analyte", "ISTD"]
        assert all(not item["observed_sample_ids"] for item in page["items"])
        _, detail, _ = request(
            "/api/detail",
            {"page_id": page["page_id"], "item_id": page["items"][0]["id"]},
        )
        status, payload, _ = request(f"/api/views/{detail['view_id']}")
        assert status == 200
        records = payload["items"][0]["details"]["records"]
        assert [(r["SampleName"], r["Area"], r["Group"]) for r in records] == [
            ("Sample A", "ND", "A"),
            ("Sample B", 123.456, None),
        ]
        assert records[1]["PeakStart"] == 9.0
        assert records[1]["疑點"] == '<script>alert("unsafe")</script>'
        assert ["signal_processing_method", "gaussian"] in payload["summary"][
            "method_context"
        ]
        _, scoped, _ = request(
            "/api/query",
            {
                "result_id": page["result_id"],
                "sample_id": "Sample B",
                "target_id": "Analyte",
                "attention_only": True,
            },
        )
        assert (scoped["run_total"], scoped["matched_count"]) == (2, 1)
        assert scoped["overview"] == overview
        assert [(s["id"], s["label"], s["group"]) for s in scoped["samples"]] == [
            ("Sample B", "Sample B", "")
        ]
        assert len(scoped["all_samples"]) == 2
        _, detail, _ = request(
            "/api/detail",
            {"page_id": scoped["page_id"], "item_id": scoped["items"][0]["id"]},
        )
        _, payload, _ = request(f"/api/views/{detail['view_id']}")
        details = payload["items"][0]["details"]
        assert [r["SampleName"] for r in details["records"]] == ["Sample B"]
        assert [(r["依據"], r["Counted Detection"]) for r in details["records"]] == [
            ("ISTD 確認", "TRUE")
        ]
        _, zero, _ = request(
            "/api/query", {"result_id": page["result_id"], "target_id": "ISTD"}
        )
        _, detail, _ = request(
            "/api/detail",
            {"page_id": zero["page_id"], "item_id": zero["items"][0]["id"]},
        )
        _, payload, _ = request(f"/api/views/{detail['view_id']}")
        assert [r["Area"] for r in payload["items"][0]["details"]["records"]] == [
            0,
            None,
        ]
        assert (
            request(
                "/api/query",
                {
                    "result_id": page["result_id"],
                    "attention_only": True,
                    "target_id": "ISTD",
                },
            )[1]["matched_count"]
            == 0
        )
        assert (
            request(
                "/api/query",
                {"result_id": page["result_id"], "rt_min": 9.05, "rt_max": 9.15},
            )[1]["matched_count"]
            == 1
        )
        assert (
            request(
                "/api/query", {"result_id": page["result_id"], "limit": 1, "offset": 1}
            )[1]["items"][0]["title"]
            == "ISTD"
        )
        assert (
            request(
                "/api/query", {"result_id": page["result_id"], "sample_id": "absent"}
            )[1]["matched_count"]
            == 0
        )
        invalid = workbook.parent / "invalid.xlsx"
        invalid.write_text("not a workbook")
        assert request("/api/open", {"source": str(invalid)})[0] == 400
        assert (
            request(
                "/api/query", {"result_id": page["result_id"], "target_id": "Analyte"}
            )[1]["matched_count"]
            == 1
        )
        invalid.unlink()
    assert hashlib.sha256(workbook.read_bytes()).hexdigest() == before
    assert set(workbook.parent.iterdir()) == files


@pytest.mark.parametrize("damage", ["sheet", "header", "schema", "layout", "duplicate"])
def test_malformed_targeted_workbook_is_actionable(workbook, damage):
    book = load_workbook(workbook)
    if damage == "sheet":
        del book["Targets"]
    elif damage == "header":
        book["XIC Results"]["E1"] = "unrecognized area"
    elif damage == "schema":
        book["Run Metadata"]["B2"] = "unsupported"
    elif damage == "layout":
        book["Run Metadata"].append(["targeted_workbook_layout_version", 2])
    else:
        book["XIC Results"]["C3"] = "Analyte"
    book.save(workbook)
    book.close()
    with pytest.raises(InspectorError, match="Targeted XLSX"):
        prepare_report(workbook, SelectionRequest(strategy="sample"))


def test_workbook_binding_and_ambiguous_directory(workbook):
    report = prepare_report(
        workbook, SelectionRequest(strategy="query", attention_only=True)
    )
    assert [item["title"] for item in report.payload["items"]] == ["Analyte"]
    workbook.with_name(f"~${workbook.name}").write_bytes(b"lock")
    assert resolve_source(workbook.parent) == workbook
    other = workbook.with_name("another.xlsx")
    other.write_bytes(workbook.read_bytes())
    with pytest.raises(ValueError, match="多份 XLSX"):
        resolve_source(workbook.parent)
    book = load_workbook(workbook)
    book["XIC Results"]["E4"] = 999
    book.save(workbook)
    book.close()
    with pytest.raises(InspectorError, match="expected_source"):
        prepare_report(
            workbook, SelectionRequest(strategy="sample"), expected_source=report.source
        )


def test_workspace_queries_reuse_opened_workbook_until_it_is_overwritten(
    workbook, tmp_path, monkeypatch
):
    import openpyxl

    content = workbook.read_bytes()
    digest = hashlib.sha256
    hashes = Mock(wraps=digest)
    loader = Mock(wraps=openpyxl.load_workbook)
    monkeypatch.setattr(
        hashlib,
        "sha256",
        lambda data=b"": hashes(data) if data == content else digest(data),
    )
    monkeypatch.setattr(openpyxl, "load_workbook", loader)
    with workbench_client(review_workspace(config_dir=tmp_path / "config")) as request:
        status, page, _ = request("/api/open", {"source": str(workbook)})
        assert status == 200, page
        assert loader.call_count == 1
        assert hashes.call_count == 1
        loader.reset_mock()
        hashes.reset_mock()
        for filters, expected in (
            ({"target_role": "ISTD"}, "ISTD"),
            ({"target_id": "Analyte", "sample_id": "Sample B"}, "Analyte"),
            ({"offset": 1, "limit": 1}, "ISTD"),
        ):
            status, page, _ = request(
                "/api/query", {"result_id": page["result_id"], **filters}
            )
            assert status == 200, page
            assert [item["title"] for item in page["items"]] == [expected]
        assert loader.call_count == 0
        assert hashes.call_count == 0
        book = load_workbook(workbook)
        book["XIC Results"]["E4"] = 987654321
        book.save(workbook)
        book.close()
        status, error, _ = request("/api/query", {"result_id": page["result_id"]})
        assert status == 400
        assert "請重新開啟" in error["error"]


def test_review_filter_lists_targets_and_keeps_every_sample(workbook):
    book = load_workbook(workbook)
    book["XIC Results"]["I4"] = None
    book.save(workbook)
    book.close()
    report = prepare_report(
        workbook, SelectionRequest(strategy="query", attention_only=True)
    )
    [item] = report.payload["items"]
    assert [(r["SampleName"], r["Area"]) for r in item["details"]["records"]] == [
        ("Sample A", "ND"),
        ("Sample B", 123.456),
    ]
    assert item["details"]["focus"]["samples"] == ["Sample A"]
    report = prepare_report(
        workbook, SelectionRequest(strategy="query", attention_only=True, rt_min=9)
    )
    assert report.matched_count == 1


def test_review_filter_opens_the_rare_detection_not_the_shared_absence(tmp_path):
    path = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    report = prepare_report(
        path, SelectionRequest(strategy="query", attention_only=True)
    )
    [item] = report.payload["items"]
    details = item["details"]
    assert item["title"] == "Analyte"
    assert [r["SampleName"] for r in details["records"]] == [
        "S1",
        "S2",
        "S3",
        "S4",
        "S5",
    ]
    assert details["focus"] == {
        "kind": "minority_counted",
        "samples": ["S3"],
        "counted": 1,
        "decided": 5,
    }
    assert details["istd_records"]["S3"] == {
        "Target": "ISTD",
        "RT": 9.2,
        "PeakStart": None,
        "PeakEnd": None,
        "Area": 1002,
        "Counted Detection": "TRUE",
        "依據": "方法確認",
        "疑點": None,
        "attention_labels": [],
    }
    assert details["istd_target"]["m/z"] == 261.127
    assert details["attention_labels"] == {
        "S1": ["未符方法條件"],
        "S2": ["未符方法條件"],
        "S3": [],
        "S4": ["未符方法條件"],
        "S5": ["未符方法條件"],
    }


def test_nearest_mz_does_not_extend_targeted_workbook_search(workbook):
    with pytest.raises(InspectorError, match="indexed Untargeted matrix"):
        prepare_report(
            workbook,
            SelectionRequest(strategy="query", review_scope="matrix", nearest_mz=258),
        )


@pytest.fixture
def role_workbook(workbook):
    book = load_workbook(workbook)
    targets, results = book["Targets"], book["XIC Results"]
    targets.delete_rows(2, targets.max_row)
    results.delete_rows(2, results.max_row)
    for index, (label, role) in enumerate(
        (
            ("ISTD-looking analyte", " Analyte "),
            ("Compound B", "analyte"),
            ("Analyte-looking standard", "ISTD"),
            ("Standard B", " istd "),
            ("Legacy blank", None),
            ("Legacy custom", "QC"),
        )
    ):
        targets.append([label, role, None, 100 + index, 8, 10])
        for sample in ("Sample A", "Sample B"):
            results.append(
                [
                    sample,
                    None,
                    label,
                    8 + index / 10,
                    10 + index,
                    8,
                    9,
                    "Inspect" if index in (0, 2) and sample == "Sample A" else None,
                    None,
                    "FALSE" if index in (0, 2) and sample == "Sample A" else "TRUE",
                ]
            )
    book.save(workbook)
    book.close()
    return workbook


@pytest.mark.parametrize(
    "role, expected",
    [
        ("Analyte", ["ISTD-looking analyte", "Compound B"]),
        ("ISTD", ["Analyte-looking standard", "Standard B"]),
    ],
)
def test_role_query_uses_target_role_before_pagination_and_keeps_scope(
    role_workbook, role, expected
):
    before = role_workbook.read_bytes()
    baseline = prepare_report(role_workbook, SelectionRequest())
    pages = [
        prepare_report(
            role_workbook,
            SelectionRequest(strategy="query", target_role=role, offset=i, limit=1),
        )
        for i in (0, 1)
    ]
    assert [page.payload["items"][0]["title"] for page in pages] == expected
    for page in pages:
        assert page.run_total == 6
        assert page.matched_count == 2 and page.selected_count == 1
        assert page.payload["summary"]["target_names"] == expected
        assert page.payload["selection"]["target_role"] == role
        assert (
            page.payload["summary"]["overview"]
            == baseline.payload["summary"]["overview"]
        )
        assert [
            row["SampleName"] for row in page.payload["items"][0]["details"]["records"]
        ] == ["Sample A", "Sample B"]
    assert role_workbook.read_bytes() == before


def test_role_query_combines_filters_and_retains_role_target_options(role_workbook):
    selected = prepare_report(
        role_workbook,
        SelectionRequest(
            strategy="query",
            target_role="Analyte",
            sample_ids=("Sample A",),
            mz_min=101,
            mz_max=101,
            rt_min=8.05,
            rt_max=8.2,
        ),
    )
    assert [item["title"] for item in selected.payload["items"]] == ["Compound B"]
    assert [
        row["SampleName"] for row in selected.payload["items"][0]["details"]["records"]
    ] == ["Sample A"]
    assert selected.payload["summary"]["target_names"] == [
        "ISTD-looking analyte",
        "Compound B",
    ]
    attention = prepare_report(
        role_workbook,
        SelectionRequest(strategy="query", target_role="ISTD", attention_only=True),
    )
    assert [item["title"] for item in attention.payload["items"]] == [
        "Analyte-looking standard"
    ]
    conflict = prepare_report(
        role_workbook,
        SelectionRequest(
            strategy="query", target_role="ISTD", target_ids=("Compound B",)
        ),
    )
    assert conflict.matched_count == 0 and conflict.payload["items"] == []
    assert conflict.payload["summary"]["target_names"] == [
        "Analyte-looking standard",
        "Standard B",
    ]


def test_workspace_role_query_roundtrips_and_all_restores_legacy_targets(
    role_workbook, tmp_path
):
    before = role_workbook.read_bytes()
    workspace = review_workspace(config_dir=tmp_path / "config")
    try:
        initial = workspace.open(str(role_workbook))
        assert initial["matched_count"] == 6
        page = workspace.query(
            initial["result_id"], {"target_role": "ISTD", "target_id": "Compound B"}
        )
        assert page["target_role"] == "ISTD"
        assert page["target_names"] == ["Analyte-looking standard", "Standard B"]
        assert page["matched_count"] == 0
        restored = workspace.query(initial["result_id"], {"target_role": ""})
        assert restored["target_role"] is None
        assert restored["target_names"] == initial["target_names"]
        assert restored["matched_count"] == 6
        assert restored["overview"] == initial["overview"]
        with pytest.raises(InspectorError, match="target_role"):
            workspace.query(initial["result_id"], {"target_role": "QC"})
        assert workspace.state()["page"] == restored
    finally:
        workspace.close()
    assert role_workbook.read_bytes() == before


def test_review_preserves_group_colors_when_workbook_rows_are_reordered(tmp_path):
    results = [
        (sample, group, "Analyte", True)
        for sample, group in (
            ("S1", "Tumor"),
            ("S2", "TUMOR"),
            ("S3", "Normal"),
            ("S4", "QC"),
            ("S5", "Blank"),
        )
    ]

    def colors(results):
        report = prepare_report(
            _written_workbook(tmp_path, results),
            SelectionRequest(strategy="query", target_ids=("Analyte",)),
        )
        return {
            sample["id"]: sample["group_color"] for sample in report.payload["samples"]
        }

    by_sample = colors(results)
    assert by_sample == colors(list(reversed(results)))
    assert by_sample["S1"] == by_sample["S2"] != by_sample["S3"]
    assert by_sample["S4"] == "var(--group-qc)"
    assert by_sample["S5"] == "var(--group-other)"


@pytest.mark.parametrize("chosen", ["curves", "folder"])
def test_choosing_the_curve_file_or_its_folder_opens_the_result(workbook, chosen):
    curves = save_judged_curves(workbook, _JUDGED)

    with workbench_client(review_workspace()) as request:
        page, _, item = _open_target(
            request, curves if chosen == "curves" else workbook.parent
        )

    assert page["source"] == str(workbook)
    assert item["saved_curves"]["state"] == "saved"


def test_a_curve_file_without_its_result_names_the_file_to_open(workbook):
    curves = save_judged_curves(workbook, _JUDGED)
    workbook.unlink()

    with workbench_client(review_workspace()) as request:
        status, refused, _ = request("/api/open", {"source": str(curves)})

    assert (status, workbook.name in refused["error"]) == (400, True)


def test_first_look_counts_study_samples_and_names_the_rest(tmp_path):
    path = _written_workbook(
        tmp_path,
        [
            *((f"S{i}", "Tumor", "Analyte", True) for i in range(1, 6)),
            ("Blank_1", "Blank", "Analyte", False),
            ("Blank_2", "Blank", "Analyte", False),
        ],
    )
    report = prepare_report(
        path, SelectionRequest(strategy="query", target_ids=("Analyte",))
    )
    overview = report.payload["summary"]["overview"]
    assert (overview["focus_count"], overview["sample_count"]) == (0, 5)
    assert overview["other_samples"] == {"Blank": 2}
    [item] = report.payload["items"]
    assert item["details"]["focus"]["samples"] == []
    assert len(item["details"]["records"]) == 7


def _written_workbook(tmp_path, results, *, istd=()):
    """A workbook from the Targeted writer."""
    from xic_extractor.configuration.execution_profile import ExecutionProfile
    from xic_extractor.configuration.models import ExtractionConfig, Target
    from xic_extractor.output.workbook_builder import write_workbook_from_rows

    labels = list(dict.fromkeys(target for _, _, target, _ in results))
    config = ExtractionConfig(
        data_dir=tmp_path / "raw",
        dll_dir=tmp_path / "dll",
        output_dir=tmp_path,
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=ExecutionProfile(backend="thread"),
    )
    rows = [
        {
            "SampleName": sample,
            "Group": group,
            "Target": target,
            "Role": "ISTD" if target in istd else "Analyte",
            "ISTD Pair": "",
            "RT": "9.0" if counted else "",
            "Area": "100" if counted else "ND",
            "Counted Detection": "TRUE" if counted else "FALSE",
            "依據": "方法確認" if counted else "未符方法條件",
            "疑點": "",
        }
        for sample, group, target, counted in results
    ]
    path = tmp_path / "written.xlsx"
    write_workbook_from_rows(
        config,
        [
            Target(label, 258.1, 8, 10, 20, 116.0, 20, 50, label in istd, "")
            for label in labels
        ],
        rows,
        diagnostics=[],
        output_path=path,
    )
    return path


def _first_look(path):
    book = load_workbook(path, read_only=True)
    try:
        excel = [row[0] for row in book["摘要"].iter_rows(max_row=2, values_only=True)]
    finally:
        book.close()
    overview = prepare_report(
        path, SelectionRequest(strategy="query", attention_only=True)
    ).payload["summary"]["overview"]
    return excel, overview


def test_a_target_measured_only_in_blanks_stays_listed_with_no_study_result(tmp_path):
    path = _written_workbook(
        tmp_path,
        [
            ("Blank_1", "Blank", "Analyte", False),
            ("Blank_2", "Blank", "Analyte", True),
            ("S1", "Sample", "ISTD", True),
            ("S2", "Sample", "ISTD", True),
        ],
        istd=("ISTD",),
    )
    (a1, a2), overview = _first_look(path)
    assert a1 == "沒有需要先看的結果"
    assert "未納入：Blank 2 針 · 2 個目標" in a2
    analyte = {target["label"]: target for target in overview["targets"]}["Analyte"]
    assert (analyte["total"], list(analyte["focus_samples"])) == (0, [])
    assert overview["other_samples"] == {"Blank": 2}


def test_a_batch_of_blanks_has_nothing_to_look_at_first(tmp_path):
    path = _written_workbook(
        tmp_path,
        [(f"Blank_{i}", "Blank", "Analyte", i == 1) for i in range(1, 6)],
    )
    (a1, a2), overview = _first_look(path)
    assert a1 == "沒有需要先看的結果"
    assert a2.startswith("0 個樣本 · 未納入：Blank 5 針")
    assert (overview["focus_count"], overview["other_samples"]) == (0, {"Blank": 5})


def test_inspector_opens_a_historical_workbook_with_recorded_qc_role(tmp_path):
    """Copied annotations can have different sample names and column order."""
    studies = [(f"S{i}", "Tumor", "Analyte", True) for i in range(1, 5)]
    path = _written_workbook(
        tmp_path,
        [*studies, ("QC1", "Pool", "Analyte", False)],
    )
    book = load_workbook(path)
    context = book.create_sheet("Sample Context")
    context.append(
        ["raw_stem", "group", "schema_version", "sample_role", "sample_name"]
    )
    context.append(["QC1", "Pool", "sample_metadata", "qc", "QC display name"])
    book.save(path)
    book.close()
    _, overview = _first_look(path)
    assert overview["sample_count"] == 4
    assert (overview["focus_count"], overview["other_samples"]) == (0, {"QC": 1})


def test_a_targeted_result_opens_on_its_raw_folder_and_its_sample_info_groups(
    tmp_path,
):
    from dataclasses import asdict

    from xic_extractor.samples.metadata import SampleMetadata
    from xic_workbench.samples import save_batch_samples

    path = _written_workbook(
        tmp_path,
        [("S1", "", "Analyte", True), ("S2", "", "Analyte", False)],
    )
    config = tmp_path / "config"
    save_batch_samples(
        config,
        tmp_path / "raw",
        [
            asdict(SampleMetadata("S1", "S1", sample_role="sample", group="Tumor")),
            asdict(SampleMetadata("S2", "S2", sample_role="sample", group="Normal")),
        ],
    )
    with workbench_client(review_workspace(config_dir=config)) as request:
        _, page, _ = request("/api/open", {"source": str(path)})
    assert page["raw_dir"] == str(tmp_path / "raw")
    assert {s["id"]: s["group"] for s in page["all_samples"]} == {
        "S1": "Tumor",
        "S2": "Normal",
    }


def test_reopening_targeted_review_keeps_recorded_groups_after_folder_edits(tmp_path):
    from dataclasses import asdict

    from xic_extractor.samples.metadata import SampleMetadata
    from xic_workbench.samples import save_batch_samples

    path = _written_workbook(
        tmp_path,
        [("S1", "Tumor", "Analyte", True), ("S2", "", "Analyte", False)],
    )
    book = load_workbook(path)
    context = book.create_sheet("Sample Context")
    context.append(
        ["schema_version", "sample_name", "raw_stem", "group", "sample_role"]
    )
    context.append(["sample_metadata", "S1", "S1", "Tumor", "sample"])
    context.append(["sample_metadata", "display QC", "S2", None, "qc"])
    book.save(path)
    book.close()
    original = path.read_bytes()
    config = tmp_path / "config"
    raw = tmp_path / "raw"

    expected = {
        "S1": ("Tumor", "var(--curve-1)"),
        "S2": ("QC", "var(--group-qc)"),
    }

    def groups(rows):
        return {s["id"]: (s["group"], s["group_color"]) for s in rows}

    with workbench_client(review_workspace(config_dir=config)) as request:
        status, opened, _ = request("/api/open", {"source": str(path)})
        assert status == 200, opened
        save_batch_samples(
            config,
            raw,
            [
                asdict(SampleMetadata("S1", "S1", sample_role="sample", group="Case")),
                asdict(SampleMetadata("S2", "S2", sample_role="sample")),
            ],
        )
        status, queried, _ = request(
            "/api/query", {"result_id": opened["result_id"], "target_id": "Analyte"}
        )
        assert status == 200, queried
        status, reopened, _ = request(
            "/api/open",
            {"source": str(path), "previous_result_id": opened["result_id"]},
        )
        assert status == 200, reopened
        assert groups(reopened["all_samples"]) == expected
        assert (
            groups(opened["all_samples"]) == groups(queried["all_samples"]) == expected
        )
        assert groups(reopened["samples"]) == groups(queried["samples"]) == expected
        status, detail, _ = request(
            "/api/detail",
            {"page_id": reopened["page_id"], "item_id": reopened["items"][0]["id"]},
        )
        assert status == 200, detail
        status, view, _ = request(f"/api/views/{detail['view_id']}")
        assert status == 200, view
        assert groups(view["samples"]) == expected
    assert path.read_bytes() == original


def test_inspector_reads_sparse_rows_from_streamed_workbook(tmp_path):
    source = _written_workbook(
        tmp_path, [("S1", "Tumor", "A", True), ("S2", "Tumor", "A", False)]
    )
    path = tmp_path / "streamed.xlsx"
    original = load_workbook(source, read_only=True)
    streamed = Workbook(write_only=True)
    for name in ("Run Metadata", "Targets", "XIC Results"):
        sheet = streamed.create_sheet(name)
        for index, values in enumerate(original[name].values):
            sheet.append((*values, "Note") if index == 0 else values)
    original.close()
    streamed.save(path)
    report = prepare_report(path, SelectionRequest(strategy="query", target_ids=("A",)))
    [item] = report.payload["items"]
    records = item["details"]["records"]
    assert [(r["SampleName"], r["Area"], r["Note"]) for r in records] == [
        ("S1", 100, None),
        ("S2", "ND", None),
    ]


def test_overview_uses_the_recorded_group_even_when_first_result_is_blank(tmp_path):
    path = _written_workbook(
        tmp_path,
        [
            ("Control", "", "A", True),
            ("Control", "QC", "B", True),
            ("Study", "Tumor", "A", False),
            ("Study", "Tumor", "B", True),
        ],
    )
    book = load_workbook(path, read_only=True)
    try:
        assert "1 個樣本" in book["摘要"]["A2"].value
    finally:
        book.close()
    report = prepare_report(
        path, SelectionRequest(strategy="query", target_ids=("A", "B"))
    )
    assert {row["id"]: row["group"] for row in report.payload["samples"]} == {
        "Control": "QC",
        "Study": "Tumor",
    }
    overview = report.payload["summary"]["overview"]
    assert (overview["sample_count"], overview["other_samples"]) == (1, {"QC": 1})
    assert (overview["analyte_counted"], overview["analyte_total"]) == (1, 2)
