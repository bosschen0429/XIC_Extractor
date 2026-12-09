"""Saved Targeted facts remain attributable and read-only through Inspector."""

from __future__ import annotations

import hashlib
import os
import re
from contextlib import contextmanager
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
from openpyxl import Workbook, load_workbook

from tests.workbench_http import workbench_client
from tests.workbench_review_fixtures import review_workspace
from tests.xic_inspector_targeted_workbook_fixtures import (
    install_targeted_raws,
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
    book.save(path)
    book.close()
    return path


def _start_targeted_curve(request, workbook, sample_ids, raw_dir, dll_dir):
    status, page, _ = request("/api/open", {"source": str(workbook)})
    assert status == 200, page
    item = next(item for item in page["items"] if item["title"] == "Analyte")
    status, detail, _ = request(
        "/api/detail", {"page_id": page["page_id"], "item_id": item["id"]}
    )
    assert status == 200, detail
    status, job, _ = request(
        "/api/curves",
        {
            "view_id": detail["view_id"],
            "sample_ids": sample_ids,
            "raw_dir": str(raw_dir),
            "dll_dir": str(dll_dir),
        },
    )
    assert status == 202, job
    return page, detail, job


def _finish_curve_job(request, job):
    deadline = monotonic() + 10
    while job["status"] in {"running", "cancelling"} and monotonic() < deadline:
        sleep(0.02)
        _, job, _ = request(f"/api/jobs/{job['id']}")
    return job


def test_targeted_xic_reuses_raw_identity_while_the_file_is_unchanged(
    tmp_path, monkeypatch
):
    from xic_extractor import processing_identity
    from xic_extractor.acquisition import review_xics

    raw_dir = tmp_path / "raw"
    install_targeted_raws(monkeypatch, raw_dir, {"Sample A": 100, "Sample B": 300})
    fingerprint = Mock(wraps=processing_identity.fingerprint_file_content)
    monkeypatch.setattr(processing_identity, "fingerprint_file_content", fingerprint)
    from xic_extractor.configuration.mass_recalibration import MassRecalibration
    from xic_extractor.configuration.signal_processing_profile import (
        DEFAULT_SIGNAL_PROCESSING_PROFILE,
    )

    inputs = dict(
        raw_dir=raw_dir,
        dll_dir=tmp_path,
        sample_ids=("Sample A",),
        coordinates={"Analyte": (258.1085, 5.0)},
        mass_policy=MassRecalibration.NONE,
        profile=DEFAULT_SIGNAL_PROCESSING_PROFILE,
        support_reference_rts={},
        verified_raws={},
    )
    (first,) = review_xics.acquire_review_xics(**inputs)
    (repeated,) = review_xics.acquire_review_xics(**inputs)
    assert first.acquisition_source_id == repeated.acquisition_source_id
    (raw_dir / "Sample A.raw").write_bytes(b"replaced acquisition")
    (changed,) = review_xics.acquire_review_xics(**inputs)
    assert changed.acquisition_source_id != first.acquisition_source_id
    assert fingerprint.call_count == 0


@pytest.mark.parametrize("changed_field", ["mtime", "size"])
def test_targeted_xic_rejects_raw_changed_during_trace_read(
    workbook, tmp_path, monkeypatch, changed_field
):
    from xic_extractor.acquisition import review_xics

    raw_dir = tmp_path / "raw"
    install_targeted_raws(monkeypatch, raw_dir, {"Sample A": 100})
    open_raw = review_xics.open_raw

    @contextmanager
    def open_changing_raw(path, dll_dir, **kwargs):
        with open_raw(path, dll_dir, **kwargs) as raw:
            extract = raw.extract_xic

            def extract_and_change(*args):
                trace = extract(*args)
                before = path.stat()
                if changed_field == "size":
                    with path.open("ab") as file:
                        file.write(b"x")
                os.utime(
                    path,
                    ns=(
                        before.st_atime_ns,
                        before.st_mtime_ns
                        + int(changed_field == "mtime") * 2_000_000_000,
                    ),
                )
                return trace

            raw.extract_xic = extract_and_change
            yield raw

    monkeypatch.setattr(review_xics, "open_raw", open_changing_raw)
    with workbench_client(review_workspace(config_dir=tmp_path / "config")) as request:
        _, _, job = _start_targeted_curve(
            request, workbook, ["Sample A"], raw_dir, tmp_path
        )
        finished = _finish_curve_job(request, job)
        assert finished["status"] == "failed"
        assert "在讀取時被修改" in finished["message"]


@pytest.mark.parametrize(
    ("policy", "nested"),
    [
        ("none", False),
        ("none", True),
        ("easy_ic_probe", False),
        ("easy_ic_restore", False),
    ],
)
def test_targeted_http_loads_saved_values_and_diagnostic_pair_without_writes(
    workbook, tmp_path, monkeypatch, policy, nested
):
    from dataclasses import replace

    from tests.output_metadata_fixtures import _config
    from xic_extractor.configuration.mass_recalibration import MassRecalibration
    from xic_extractor.output.metadata import build_metadata_rows

    expected = MassRecalibration(policy)
    book = load_workbook(workbook)
    metadata = dict(
        build_metadata_rows(replace(_config(tmp_path), mass_recalibration=expected))
    )
    book["Run Metadata"]["B5"] = metadata["mass_recalibration"]
    book.save(workbook)
    book.close()
    before = workbook.read_bytes()
    raw_dir = tmp_path / "raw"
    reads = install_targeted_raws(
        monkeypatch,
        raw_dir,
        {"Sample A": 100, "Sample B": 300, "Unselected": 99999},
        pair_scale=0.5,
        expected_mass_policy=expected,
    )
    if nested:
        for sample in ("Sample A", "Sample B"):
            batch = raw_dir / sample / "batch"
            batch.mkdir(parents=True)
            (raw_dir / f"{sample}.raw").rename(batch / f"{sample}.RAW")
    with workbench_client(review_workspace()) as request:
        _, _, job = _start_targeted_curve(
            request, workbook, ["Sample A", "Sample B"], raw_dir, tmp_path
        )
        job = _finish_curve_job(request, job)
        assert job["status"] == "succeeded", job
        _, payload, _ = request(f"/api/views/{job['view_id']}")
        curves = payload["items"][0]["curves"]
    assert [(c["sample_id"], c["quality_flags"]["target_label"]) for c in curves] == [
        ("Sample A", "Analyte"),
        ("Sample A", "ISTD"),
        ("Sample B", "Analyte"),
        ("Sample B", "ISTD"),
    ]
    assert [max(c["raw_intensities"]) for c in curves] == pytest.approx(
        [100, 50, 300, 150]
    )
    assert [c["quality_flags"]["saved_area"] for c in curves] == [
        "ND",
        0,
        123.456,
        None,
    ]
    assert curves[0]["bound_left_rt"] is None
    assert (
        curves[2]["bound_left_rt"],
        curves[2]["apex_rt"],
        curves[2]["bound_right_rt"],
    ) == (9.0, 9.1, 9.2)
    assert [
        c["quality_flags"]["support_reference_rt"] for c in (curves[0], curves[2])
    ] == [8.8, 9.0]
    assert all(
        c["quality_flags"]["source_binding_basis"] == "workbook_sample_name_unverified"
        for c in curves
    )
    assert all(not c["quality_flags"]["original_acquisition_verified"] for c in curves)
    assert reads == [
        (sample, mz, 0.0, 12.0, ppm)
        for sample in ("Sample A", "Sample B")
        for mz, ppm in ((258.1085, 7.5), (261.127, 13.0))
    ]
    assert workbook.read_bytes() == before


_MISSING = object()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("ppm tol", _MISSING, id="no-ppm-column"),
        pytest.param("ppm tol", None, id="blank-paired-ppm"),
        pytest.param("ppm tol", 0, id="zero-paired-ppm"),
        pytest.param("mass_recalibration", _MISSING, id="no-mass-policy"),
        pytest.param("mass_recalibration", "unsupported", id="invalid-mass-policy"),
        pytest.param("signal_processing_method", " ", id="blank-smoothing"),
        pytest.param("signal_processing_method", "unsupported", id="invalid-smoothing"),
        pytest.param("signal_processing_window_points", None, id="blank-window"),
        pytest.param("signal_processing_window_points", 0, id="zero-window"),
    ],
)
def test_saved_targeted_result_is_reviewable_without_rebuilding_raw_curves(
    workbook, tmp_path, monkeypatch, field, value
):
    book = load_workbook(workbook)
    if field == "ppm tol":
        if value is _MISSING:
            book["Targets"].delete_cols(7)
        else:
            book["Targets"]["G3"] = value
    else:
        sheet = book["Run Metadata"]
        (row,) = (key.row for key, _ in sheet.iter_rows() if key.value == field)
        if value is _MISSING:
            sheet.delete_rows(row)
        else:
            sheet[f"B{row}"] = value
    book.save(workbook)
    book.close()
    original = workbook.read_bytes()
    raw_dir = tmp_path / "raw"
    reads = install_targeted_raws(monkeypatch, raw_dir, {"Sample B": 300})
    with workbench_client(review_workspace()) as request:
        page, detail, job = _start_targeted_curve(
            request, workbook, ["Sample B"], raw_dir, tmp_path
        )
        assert page["overview"]["targets"][0]["median_area"] == 123.456
        view = f"/api/views/{detail['view_id']}"
        status, payload, _ = request(view)
        assert status == 200, payload
        records = payload["items"][0]["details"]["records"]
        assert [(r["SampleName"], r["RT"], r["Area"]) for r in records] == [
            ("Sample A", "ND", "ND"),
            ("Sample B", 9.1, 123.456),
        ]

        job = _finish_curve_job(request, job)
        assert job["status"] == "failed", job
        setting_name = (
            "signal-processing method"
            if value == "unsupported" and field.endswith("method")
            else field
        )
        assert setting_name in job["message"]
        assert "RAW" in job["message"]
        assert "view_id" not in job
        assert request(view)[:2] == (200, payload)
        assert request(page["result_artifact"]["url"])[:2] == (200, original)
    assert not reads
    assert workbook.read_bytes() == original


@pytest.mark.parametrize("copies", ["same_injection", "distinct", "unreadable"])
def test_targeted_curve_reads_the_copy_analysis_read(tmp_path, monkeypatch, copies):
    import os

    from tests.raw_header_fakes import install_fake_raw_headers
    from xic_extractor.acquisition import review_xics
    from xic_extractor.alignment_explanation.errors import ExplanationError
    from xic_extractor.configuration.mass_recalibration import MassRecalibration
    from xic_extractor.configuration.signal_processing_profile import (
        DEFAULT_SIGNAL_PROCESSING_PROFILE,
    )

    raw_dir = tmp_path / "raw"
    reads = install_targeted_raws(
        monkeypatch, raw_dir, {"Sample A": 100, "Sample B": 300}
    )
    install_fake_raw_headers(monkeypatch)
    if copies == "unreadable":
        from xic_extractor.raw.reader import RawReaderError

        def unreadable(path, _dll_dir):
            raise RawReaderError(f"cannot open {path.name}")

        monkeypatch.setattr("xic_extractor.raw.sequence._analysis_header", unreadable)
    original = raw_dir / "Sample A.raw"
    copy = raw_dir / "other-batch" / "Sample A.RAW"
    copy.parent.mkdir()
    copy.write_bytes(original.read_bytes())
    stamp = original.stat().st_mtime
    os.utime(copy, (stamp, stamp if copies == "same_injection" else stamp + 600))
    opened = []
    fake = review_xics.open_raw
    monkeypatch.setattr(
        review_xics,
        "open_raw",
        lambda path, dll_dir, **kwargs: (
            opened.append(path.resolve()) or fake(path, dll_dir, **kwargs)
        ),
    )

    def acquire():
        return tuple(
            review_xics.acquire_review_xics(
                raw_dir=raw_dir,
                dll_dir=tmp_path,
                sample_ids=("Sample B", "Sample A"),
                coordinates={"Analyte": (258.1085, 5.0)},
                mass_policy=MassRecalibration.NONE,
                profile=DEFAULT_SIGNAL_PROCESSING_PROFILE,
                support_reference_rts={},
            )
        )

    if copies == "same_injection":
        assert {item.sample for item in acquire()} == {"Sample A", "Sample B"}
        assert original.resolve() in opened and copy.resolve() not in opened
        return
    with pytest.raises(ExplanationError) as raised:
        acquire()
    assert not reads
    if copies == "distinct":
        assert isinstance(raised.value, review_xics.RawFolderError)
        assert re.search("Sample A.*不同的進樣", str(raised.value))
    else:
        assert not isinstance(raised.value, review_xics.RawFolderError)
        assert "讀不到樣本 Sample A 的 RAW 檔頭" in str(raised.value)


def test_nd_support_uses_saved_istd_rt_through_http(tmp_path, monkeypatch):
    workbook = write_rare_detection_workbook(tmp_path / "nd.xlsx")
    book = load_workbook(workbook)
    book["Targets"]["E2"], book["Targets"]["F2"] = 6, 8
    book.save(workbook)
    book.close()
    before = workbook.read_bytes()
    raw_dir = tmp_path / "raw"
    install_targeted_raws(
        monkeypatch, raw_dir, {"S1": 13000, "S2": 1000}, impulse_samples=("S1",)
    )
    with workbench_client(review_workspace()) as request:
        _, _, job = _start_targeted_curve(
            request, workbook, ["S1", "S2"], raw_dir, tmp_path
        )
        job = _finish_curve_job(request, job)
        assert job["status"] == "succeeded", job
        _, payload, _ = request(f"/api/views/{job['view_id']}")
        curves = {
            c["sample_id"]: c
            for c in payload["items"][0]["curves"]
            if c["quality_flags"]["target_label"] == "Analyte"
        }
    assert sum(value != 0 for value in curves["S1"]["raw_intensities"]) == 1
    assert (
        "insufficient_original_xic_support"
        in curves["S1"]["quality_flags"]["reference_support_failures"]
    )
    assert not curves["S2"]["quality_flags"]["reference_support_failures"]
    assert [
        curves[s]["quality_flags"]["support_reference_rt"] for s in ("S1", "S2")
    ] == [9.0, 9.1]
    assert curves["S1"]["quality_flags"]["saved_area"] == "ND"
    assert workbook.read_bytes() == before


@pytest.mark.parametrize("failure", ["missing_raw", "cancelled"])
def test_targeted_curve_failure_does_not_publish_or_modify_results(
    workbook, tmp_path, monkeypatch, failure
):
    import threading
    from contextlib import contextmanager

    from xic_extractor.acquisition import review_xics

    entered, release = threading.Event(), threading.Event()
    closed = []
    if failure == "cancelled":
        install_targeted_raws(monkeypatch, tmp_path, {"Sample A": 100})
        open_raw = review_xics.open_raw

        @contextmanager
        def blocked_raw(*args, **kwargs):
            with open_raw(*args, **kwargs) as raw:
                extract = raw.extract_xic

                def blocked_extract(*args):
                    entered.set()
                    assert release.wait(10), "cancel handoff timed out"
                    return extract(*args)

                raw.extract_xic = blocked_extract
                try:
                    yield raw
                finally:
                    closed.append(True)

        monkeypatch.setattr(review_xics, "open_raw", blocked_raw)
    before = workbook.read_bytes()
    with workbench_client(review_workspace()) as request:
        _, _, job = _start_targeted_curve(
            request, workbook, ["Sample A"], tmp_path, tmp_path
        )
        if failure == "cancelled":
            try:
                assert entered.wait(10)
                status, job, _ = request(f"/api/jobs/{job['id']}/cancel", {})
                assert status == 200
                assert job["status"] == "cancelling"
            finally:
                release.set()
        job = _finish_curve_job(request, job)
        assert job["status"] == ("cancelled" if failure == "cancelled" else "failed"), (
            job
        )
        assert "view_id" not in job
    if failure == "cancelled":
        assert closed == [True]
    assert workbook.read_bytes() == before


def test_targeted_http_review_preserves_values_scope_and_source(workbook):
    before = hashlib.sha256(workbook.read_bytes()).hexdigest()
    files = set(workbook.parent.iterdir())
    with workbench_client(review_workspace()) as request:
        status, page, _ = request("/api/open", {"source": str(workbook.parent)})
        assert status == 200
        assert page["source_kind"] == "targeted_workbook"
        overview = page["overview"]
        assert overview["result_count"] == 4
        assert overview["targets"][0]["median_area"] == 123.456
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
        "Area": 1002,
        "Counted Detection": "TRUE",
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
    role_workbook, tmp_path, monkeypatch
):
    from unittest.mock import Mock

    import openpyxl

    loads = Mock(wraps=openpyxl.load_workbook)
    monkeypatch.setattr(openpyxl, "load_workbook", loads)
    before = role_workbook.read_bytes()
    workspace = review_workspace(config_dir=tmp_path / "config")
    try:
        initial = workspace.open(str(role_workbook))
        assert loads.call_count == 1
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


def test_group_colors_follow_the_group_set_not_order_or_case() -> None:
    from xic_inspector.rendering.group_colors import PALETTE_SIZE, group_colors

    names = [f"Group {index}" for index in range(PALETTE_SIZE)]
    forward = group_colors(names)
    backward = group_colors(reversed(names))

    assert forward == backward
    assert len(set(forward.values())) == PALETTE_SIZE
    named = {"Tumor": "var(--curve-3)", "Normal": "var(--curve-4)"}
    named["Benign"] = "var(--curve-1)"
    assert group_colors(["Tumor", "Normal", "Benign"]) == named
    with_roles = group_colors(["Tumor", "Normal", "Benign", "Sample", "Blank"])
    assert {group: with_roles[group] for group in named} == named
    assert with_roles["Sample"] == with_roles["Blank"] == "var(--group-other)"
    assert (
        group_colors(["Tumor", "TUMOR "])["TUMOR"] == group_colors(["Tumor"])["Tumor"]
    )
    assert group_colors(["qc", "Other", ""]) == {
        "qc": "var(--group-qc)",
        "Other": "var(--group-other)",
        "": "var(--group-other)",
    }


def test_samples_carry_their_recorded_group_colour(workbook):
    from xic_inspector.rendering.group_colors import group_colors

    report = prepare_report(
        workbook, SelectionRequest(strategy="sample", sample_ids=("Sample B",))
    )

    colors = group_colors(["A", ""])
    assert report.payload["samples"] == [
        {
            "id": "Sample B",
            "label": "Sample B",
            "group": "",
            "group_color": colors[""],
        }
    ]


def test_first_look_counts_study_samples_and_names_the_rest(tmp_path):
    """Undetected Blanks are expected; they must not make a target need a look."""
    path = tmp_path / "roles.xlsx"
    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(["Label", "Role", "ISTD Pair", "m/z", "RT min", "RT max"])
    targets.append(["Analyte", "Analyte", None, 258.1085, 8, 10])
    results = book.create_sheet("XIC Results")
    results.append(
        ["SampleName", "Group", "Target", "RT", "Area", "PeakStart", "PeakEnd"]
        + ["依據", "疑點", "Counted Detection"]
    )
    for sample in ("S1", "S2", "S3", "S4", "S5"):
        results.append(
            [sample, "Tumor", "Analyte", 9.1, 100, 9, 9.2, "方法確認", None, "TRUE"]
        )
    for sample in ("Blank_1", "Blank_2"):
        results.append(
            [sample, "Blank", "Analyte", "ND", "ND", None, None, "未符方法條件", None]
            + ["FALSE"]
        )
    metadata = book.create_sheet("Run Metadata")
    metadata.append(["Key", "Value"])
    metadata.append(["targeted_output_schema_version", "targeted_output"])
    book.save(path)
    book.close()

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
    from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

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
    records = TargetedWorkbookSource(path).records
    assert [(r["SampleName"], r["Area"], r["Note"]) for r in records] == [
        ("S1", 100, None),
        ("S2", "ND", None),
    ]


def test_overview_uses_the_recorded_group_even_when_first_result_is_blank(tmp_path):
    from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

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
    summary = TargetedWorkbookSource(path).summary
    assert {row["sample_key"]: row["group"] for row in summary["samples"]} == {
        "Control": "QC",
        "Study": "Tumor",
    }
    overview = summary["overview"]
    assert (overview["sample_count"], overview["other_samples"]) == (1, {"QC": 1})
    assert (overview["analyte_counted"], overview["analyte_total"]) == (1, 2)
