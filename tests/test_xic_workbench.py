"""The local HTTP entry preserves review scope, source files and prior results."""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.inspector_fixtures import (
    create_inspector_report,
    create_nearest_review_batch,
    create_review_batch,
)
from tests.workbench_http import workbench_client
from tests.workbench_review_fixtures import review_workspace
from xic_extractor.alignment_explanation.curves import encode_review_curve
from xic_inspector.errors import InspectorError
from xic_workbench.server import create_server
from xic_workbench.user_guide import read_user_guide


def test_workbench_startup_skips_heavy_branch_imports(tmp_path):
    """These packages dominate cold start; the first page load does not need them."""
    script = (
        "import sys; from pathlib import Path; import xic_workbench.cli; "
        "from xic_workbench.application import create_workspace; "
        f"workspace = create_workspace(config_dir=Path({str(tmp_path)!r})); "
        "workspace.analysis.bootstrap(); workspace.analysis.state(); "
        "workspace.state(); workspace.close(); "
        "loaded = {'scipy', 'openpyxl', 'pythonnet'} & set(sys.modules); "
        "assert not loaded, loaded"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def _curatable_result(folder):
    """Publish a Matrix and matching review evidence for its four rows."""
    from tests.alignment_explanation_fixtures import explanation_summary
    from tests.inspector_fixtures import NEUTRAL_LOSS_BY_TAG, add_witness
    from tests.matrix_curation_fixtures import (
        SAMPLES,
        alignment_output,
        sample_rows,
    )
    from xic_extractor.alignment_explanation.writer import ExplanationReportWriter
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import read_tsv_with_header_snapshot, write_tsv

    alignment_output(folder)
    write_tsv(folder / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)
    report = folder / "alignment_explanation.sqlite"
    matrix = folder / "alignment_matrix.tsv"
    samples = [{"sample_key": sid, "sample_stem": sid} for sid in SAMPLES]
    _, rows, _ = read_tsv_with_header_snapshot(matrix)
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(samples)
        for index, values in enumerate(rows, start=1):
            row = f"F{index:06d}"
            areas = {
                sid: float(values[sid]) if values[sid] else None for sid in SAMPLES
            }
            members = {
                sid: add_witness(
                    writer,
                    f"{row}-{sid}",
                    sid,
                    rt=float(values["RT"]),
                    precursor_mz=float(values["Mz"]),
                )
                for sid, area in areas.items()
                if area is not None
            }
            writer.add_final_group(
                row,
                feature_id=row,
                disposition="established",
                members=list(members.values()),
            )
            writer.add_cells(
                row,
                [
                    {
                        "sample_key": sid,
                        "state": "detected" if sid in members else "unavailable",
                        "value": area,
                        "observation_ids": members.get(sid, {}).get(
                            "physical_peak_keys", []
                        ),
                    }
                    for sid, area in areas.items()
                ],
            )
        writer.finalize(
            explanation_summary(
                {
                    "matrix_path": str(matrix),
                    "matrix_sha256": hashlib.sha256(matrix.read_bytes()).hexdigest(),
                    "samples": samples,
                    "neutral_loss_by_tag": NEUTRAL_LOSS_BY_TAG,
                }
            )
        )
    return report


def test_result_curation_probe_leaves_curation_computation_unloaded(tmp_path):
    report = _curatable_result(tmp_path / "run")
    other = tmp_path / "incomplete"
    other.mkdir()
    not_curatable, _, _ = create_inspector_report(other)
    script = (
        "import sys; from pathlib import Path; "
        "from xic_workbench.application import create_workspace; "
        f"workspace = create_workspace(config_dir=Path({str(tmp_path / 'config')!r})); "
        f"assert workspace.open({str(report)!r})['curatable']; "
        f"assert not workspace.open({str(not_curatable)!r})['curatable']; "
        "workspace.close(); "
        "loaded = {'xic_extractor.matrix_curation.export', "
        "'xic_extractor.matrix_curation.same_compound'} & set(sys.modules); "
        "assert not loaded, loaded"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_help_serves_user_guides_and_templates_without_exposing_repository(tmp_path):
    workspace = review_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace, read_user_guide=read_user_guide) as request:
        status, guide, headers = request("/help/")
        assert status == 200
        assert "text/html" in headers["Content-Type"]
        assert "XIC Extractor 使用說明" in guide.decode("utf-8")
        status, page, _ = request("/help/docs/user/targeted.html")
        assert status == 200
        assert "source checkout" not in page.decode("utf-8")
        status, example, _ = request("/help/examples/targets.xlsx")
        assert status == 200 and example[:2] == b"PK"
        for path in (
            "../config/workspace.json",
            "%2e%2e/config/workspace.json",
            "docs/development/command-line.md",
            "docs/user/targeted.md",
        ):
            assert request("/help/" + path)[0] == 404


def test_http_accepts_page_asset_burst_before_dispatch(tmp_path):
    """A page's parallel asset connections can arrive before the accept loop runs."""
    workspace = review_workspace(config_dir=tmp_path)
    server = create_server(workspace, read_user_guide=read_user_guide)
    connections = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        for _ in range(6):
            connections.append(
                socket.create_connection(server.server_address, timeout=1)
            )
        thread.start()
        for connection in connections:
            connection.sendall(
                f"GET /assets/analysis.js HTTP/1.0\r\n"
                f"Host: 127.0.0.1:{server.server_port}\r\n\r\n".encode()
            )
            response = http.client.HTTPResponse(connection)
            response.begin()
            assert response.status == 200
            assert b"use strict" in response.read()
    finally:
        for connection in connections:
            connection.close()
        if thread.is_alive():
            server.shutdown()
            thread.join(timeout=5)
        server.server_close()
        workspace.close()


def test_session_requires_private_launch_capability_and_preserves_reopening(tmp_path):
    workspace = review_workspace(config_dir=tmp_path)
    server = create_server(
        workspace,
        read_user_guide=read_user_guide,
        desktop_key="desktop-intent",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    launch = parse_qs(urlsplit(server.launch_url).fragment)["launch"][0]

    def request(path, headers=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=10)
        try:
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            data = json.loads(response.read())
            return response.status, data, dict(response.getheaders())
        finally:
            connection.close()

    client = {"X-XIC-Client": "workbench"}
    try:
        status, _, headers = request("/api/session", client)
        assert status == 403 and "Set-Cookie" not in headers
        status, _, headers = request(
            "/api/session", {**client, "X-XIC-Launch": "not-the-capability"}
        )
        assert status == 403 and "Set-Cookie" not in headers

        status, defaults, headers = request(
            "/api/session", {**client, "X-XIC-Launch": launch}
        )
        assert status == 200 and defaults["desktop_key"] == "desktop-intent"
        assert "Set-Cookie" not in headers
        token = defaults["session_token"]
        assert token and token != launch

        status, _, headers = request("/api/session", {**client, "X-XIC-Launch": launch})
        assert status == 200 and "Set-Cookie" not in headers
        status, _, headers = request("/api/session", client)
        assert status == 403 and "Set-Cookie" not in headers
        assert request("/api/analysis", {**client, "X-XIC-Launch": launch})[0] == 403
        cookie_only = {**client, "Cookie": f"xic_session={token}"}
        assert request("/api/session", cookie_only)[0] == 403
        assert request("/api/analysis", cookie_only)[0] == 403
        authenticated = {**client, "X-XIC-Session": token}
        assert request("/api/session", authenticated)[0] == 200
        assert request("/api/analysis", authenticated)[0] == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        workspace.close()


def test_nearest_review_query_exposes_owner_ranking_and_preserves_exact(tmp_path):
    report, matrix = create_nearest_review_batch(tmp_path)
    before = [path.read_bytes() for path in (report, matrix)]
    workspace = review_workspace(config_dir=tmp_path / "config")
    try:
        page = workspace.open(str(report))
        exact = workspace.query(page["result_id"], {"mz_min": 123.4, "mz_max": 123.4})
        assert [item["group_id"] for item in exact["items"]] == ["multi-witness"]
        assert "nearest_mz" not in exact
        assert "mz_distance" not in exact["items"][0]

        page = workspace.query(page["result_id"], {"nearest_mz": 123.4, "limit": 25})
        assert page["matched_count"] == 32
        assert page["selected_count"] == 25
        assert page["nearest_mz"] == 123.4
        assert page["missing_mz_count"] == 1
        assert page["rt_min"] is None and page["rt_max"] is None
        assert [item["group_id"] for item in page["items"][:3]] == [
            "near-a",
            "near-b",
            "near-c",
        ]
        assert [item["mz_distance"] for item in page["items"][:3]] == pytest.approx(
            [0.0002, 0.0003, 0.0005]
        )
        tail = workspace.query(
            page["result_id"], {"nearest_mz": 123.4, "offset": 25, "limit": 25}
        )
        all_ids = [item["group_id"] for item in page["items"] + tail["items"]]
        assert all_ids == ["near-a", "near-b", "near-c"] + [
            f"far-{i:02}" for i in range(28)
        ] + ["multi-witness"]

        scoped = workspace.query(
            page["result_id"],
            {"nearest_mz": 123.4, "review_scope": "unresolved", "rt_min": 9},
        )
        assert [item["group_id"] for item in scoped["items"]] == ["near-c"]
        assert scoped["rt_min"] == 9
        assert workspace.state()["page"]["nearest_mz"] == 123.4
        restored_exact = workspace.query(
            page["result_id"],
            {"review_scope": "matrix", "mz_min": 123.4, "mz_max": 123.4},
        )
        assert restored_exact["items"] == exact["items"]
        assert "nearest_mz" not in restored_exact
    finally:
        workspace.close()
    assert [path.read_bytes() for path in (report, matrix)] == before


def test_review_overview_separates_matrix_priority_and_internal_evidence(tmp_path):
    report, matrix = create_review_batch(tmp_path)
    before = [p.read_bytes() for p in (report, matrix)]
    workspace = review_workspace(config_dir=tmp_path / "config")
    try:
        page = workspace.open(str(report))
        overview = page["overview"]
        assert (
            overview["matrix_count"],
            overview["unresolved_count"],
            overview["complete_count"],
            overview["archive_count"],
            overview["candidate_count"],
        ) == (3, 1, 1, 1, 1)
        assert [i["group_id"] for i in page["items"]] == [
            "a-complete",
            "b-missing",
            "z-priority",
        ]
        page = workspace.query(page["result_id"], {"limit": 1, "offset": 1})
        assert page["items"][0]["group_id"] == "b-missing"
        for scope, expected in (
            ("matrix", ["a-complete", "b-missing", "z-priority"]),
            ("unresolved", ["z-priority"]),
            ("archive", ["archive"]),
            ("candidates", ["orphan"]),
        ):
            identifiers = []
            for offset in range(len(expected) + 1):
                page = workspace.query(
                    page["result_id"],
                    {"review_scope": scope, "offset": offset, "limit": 1},
                )
                assert page["overview"] == overview
                assert page["matched_count"] == len(expected)
                identifiers.extend(
                    item["candidate_id"] if scope == "candidates" else item["group_id"]
                    for item in page["items"]
                )
            assert identifiers == expected
        page = workspace.query(
            page["result_id"], {"review_scope": "unresolved", "offset": 0}
        )
        assert page["matched_count"] == 1
        assert page["items"][0]["unresolved_count"] == 1
        assert (
            workspace.query(
                page["result_id"],
                {"review_scope": "matrix", "mz_min": 300, "mz_max": 300},
            )["items"][0]["group_id"]
            == "b-missing"
        )
        assert (
            workspace.query(page["result_id"], {"review_scope": "archive"})["items"][0][
                "group_id"
            ]
            == "archive"
        )
        assert (
            workspace.query(page["result_id"], {"review_scope": "candidates"})["items"][
                0
            ]["candidate_id"]
            == "orphan"
        )
    finally:
        workspace.close()
    assert [p.read_bytes() for p in (report, matrix)] == before


def test_review_follows_the_latest_curation_unless_one_is_opened(tmp_path):
    """Counts and lists follow the curated Matrix; removed rows say why."""
    from tests.matrix_curation_fixtures import published_curation

    report, _ = create_review_batch(tmp_path, keep_curves=True)
    report = report.rename(tmp_path / "alignment_explanation.sqlite")
    older = published_curation(
        tmp_path / "matrix_curation_20261101_090000",
        tmp_path,
        [
            {"feature_id": "a-complete", "decision": "keep"},
            {
                "feature_id": "b-missing",
                "qc_presence_rate": "0.1000",
                "group_presence_reason": "qc_presence_below_minimum",
                "decision": "drop",
                "decision_reason": "dropped_by:group_presence",
            },
            {"feature_id": "z-priority", "decision": "keep"},
        ],
        qc_min=0.25,
    )
    newer = published_curation(
        tmp_path / "matrix_curation_20261102_090000",
        tmp_path,
        [
            {"feature_id": "a-complete", "decision": "keep"},
            {"feature_id": "b-missing", "decision": "keep"},
            {
                "feature_id": "z-priority",
                "same_compound_representative_feature_id": "b-missing",
                "same_compound_relation": "13C_M+1",
                "decision": "drop",
                "decision_reason": "dropped_by:same_compound",
            },
        ],
    )
    (tmp_path / "matrix_curation_20261103_090000").mkdir()

    def counts(page):
        overview = page["overview"]
        return (
            overview["matrix_count"],
            overview["unresolved_count"],
            overview["complete_count"],
            overview["archive_count"],
            overview["curation_removed_count"],
        )

    def removed(workspace, opened):
        page = workspace.query(
            opened["result_id"], {"review_scope": "curation_removed"}
        )
        return [(i["group_id"], i["curation_reason"]) for i in page["items"]]

    workspace = review_workspace(config_dir=tmp_path / "config")
    try:
        page = workspace.open(str(tmp_path))
        assert page["curation"]["name"] == newer.name
        assert page["result_artifact"]["path"] == str(newer / "analysis_matrix.tsv")
        assert counts(page) == (2, 0, 1, 1, 1)
        assert [i["group_id"] for i in page["items"]] == ["a-complete", "b-missing"]
        assert removed(workspace, page) == [("z-priority", "13C 同位素")]

        page = workspace.open(str(older))
        assert page["source"] == str(report)
        assert page["curation"]["name"] == older.name
        assert counts(page) == (2, 1, 1, 1, 1)
        assert [i["group_id"] for i in page["items"]] == ["a-complete", "z-priority"]
        page = workspace.query(
            page["result_id"], {"review_scope": "matrix", "offset": 1, "limit": 1}
        )
        assert page["curation"]["name"] == older.name
        assert [i["group_id"] for i in page["items"]] == ["z-priority"]
        assert removed(workspace, page) == [
            ("b-missing", "QC 檢出率 0.1000，低於門檻 0.25")
        ]
        page = workspace.query(page["result_id"], {"review_scope": "matrix"})
        detail = workspace.detail(page["page_id"], page["items"][1]["id"])
        assert detail["item"]["group_id"] == "z-priority"
        assert detail["item"]["saved_curve_sample_ids"] == ["S1"]
    finally:
        workspace.close()


def test_review_follows_curation_preview_until_it_differs_from_open_publication(
    tmp_path,
):
    from xic_workbench.application import create_workspace

    report = _curatable_result(tmp_path / "run")
    folder = report.parent / "matrix_curation_20261101_090000"
    values = {"source_dir": str(report.parent), "steps": {"group_presence": {}}}

    with workbench_client(create_workspace(config_dir=tmp_path / "config")) as request:
        status, page, _ = request("/api/open", {"source": str(report)})
        assert status == 200, page
        assert page["overview"]["matrix_count"] == 4

        status, preview, _ = request("/api/matrix-curation/preview", values)
        assert status == 200, preview
        assert preview["kept"] == 2 and preview["review_follows"]
        assert preview["published_matrix"] is None
        status, page, _ = request("/api/query", {"result_id": page["result_id"]})
        assert status == 200, page
        assert page["overview"]["matrix_count"] == 2
        assert {item["group_id"] for item in page["items"]} == {"F000002", "F000003"}

        status, removed, _ = request(
            "/api/query",
            {"result_id": page["result_id"], "review_scope": "curation_removed"},
        )
        assert status == 200, removed
        assert {item["group_id"] for item in removed["items"]} == {"F000001", "F000004"}
        assert all(
            "未通過 Stable 或 MNAR" in item["curation_reason"]
            for item in removed["items"]
        )

        status, started, _ = request(
            "/api/analysis/start",
            {
                "kind": "curation",
                "values": {
                    "preview_id": preview["preview_id"],
                    "output_dir": str(folder),
                },
            },
        )
        assert status == 202, started
        deadline = time.monotonic() + 5
        job = started["job"]
        while job["status"] == "running" and time.monotonic() < deadline:
            status, state, _ = request("/api/analysis")
            assert status == 200, state
            job = state["job"]
        assert job["status"] == "succeeded", job

        status, published, _ = request("/api/open", {"source": str(folder)})
        assert status == 200, published
        assert published["curation"]["name"] == folder.name

        status, same, _ = request("/api/matrix-curation/preview", values)
        assert status == 200, same
        assert same["review_follows"]
        assert same["published_matrix"]["path"] == str(folder / "analysis_matrix.tsv")

        status, different, _ = request(
            "/api/matrix-curation/preview",
            values | {"steps": {"group_presence": {"mnar_high": 0.5}}},
        )
        assert status == 200, different
        assert different["kept"] == 3 and not different["review_follows"]
        assert different["published_matrix"] is None
        endpoint = "/api/matrix-curation/rows"
        status, stale, _ = request(endpoint, {"preview_id": same["preview_id"]})
        assert status == 409 and stale["code"] == "curation_preview_stale"
        status, split, _ = request(endpoint, {"preview_id": different["preview_id"]})
        assert status == 200 and split["saved"] == folder.name
        (added,) = [row for row in split["rows"] if row["changed"]]
        assert added["id"] == "F000001" and added["keep"]
        assert added["counts"] == {"Tumor": 1, "Normal": 0}
        assert added["qc"] == 1 and added["reason"] == "mnar"


@pytest.mark.parametrize("changed_file", ["matrix", "sqlite"])
def test_workspace_queries_reuse_opened_alignment_until_it_is_overwritten(
    tmp_path, monkeypatch, changed_file
):
    report, matrix = create_review_batch(tmp_path)
    file_digest = hashlib.file_digest
    matrix_hash = Mock(wraps=file_digest)

    def count_matrix_digest(handle, algorithm):
        if Path(handle.name) == matrix:
            return matrix_hash(handle, algorithm)
        return file_digest(handle, algorithm)

    monkeypatch.setattr(hashlib, "file_digest", count_matrix_digest)
    with workbench_client(review_workspace(config_dir=tmp_path / "config")) as request:
        status, page, _ = request("/api/open", {"source": str(report)})
        assert status == 200, page
        assert matrix_hash.call_count == 1
        matrix_hash.reset_mock()
        for filters, expected in (
            ({"limit": 1}, "a-complete"),
            ({"offset": 1, "limit": 1}, "b-missing"),
            ({"review_scope": "unresolved"}, "z-priority"),
        ):
            status, page, _ = request(
                "/api/query", {"result_id": page["result_id"], **filters}
            )
            assert status == 200, page
            assert [item["group_id"] for item in page["items"]] == [expected]
        assert matrix_hash.call_count == 0
        (matrix if changed_file == "matrix" else report).write_bytes(b"overwritten")
        status, error, _ = request("/api/query", {"result_id": page["result_id"]})
        assert status == 400
        assert "請重新開啟" in error["error"]


def test_opened_delta_review_reads_the_json_once_and_rejects_changes(
    tmp_path, monkeypatch
):
    from tests.delta_mass_review_fixtures import write_review

    review = write_review(tmp_path)
    read_bytes = Path.read_bytes
    reads = []

    def counted(path):
        if path == review:
            reads.append(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counted)
    workspace = review_workspace(config_dir=tmp_path / "config")
    try:
        page = workspace.open(str(review))
        assert page["selected_count"] == 2
        queried = workspace.query(page["result_id"], {"offset": 1, "limit": 1})
        assert queried["items"] == page["items"][1:2]
        assert reads == [review]
        review.write_bytes(b"overwritten")
        with pytest.raises(InspectorError, match="請重新開啟"):
            workspace.query(page["result_id"], {})
    finally:
        workspace.close()


def test_example_downloads_are_fixed_public_resources_not_local_files(tmp_path):
    from xic_extractor.configuration.paths import targets_template_path

    config = tmp_path / "config"
    config.mkdir()
    private = config / "workspace.json"
    private.write_text("private-local-state", encoding="utf-8")
    with workbench_client(
        review_workspace(config_dir=config), read_user_guide=read_user_guide
    ) as request:
        for name, mime in (
            (
                "targets.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
            (
                "dna_dr_nucleosides.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
        ):
            status, payload, headers = request(f"/examples/{name}")
            assert status == 200
            assert headers["Content-Disposition"] == f'attachment; filename="{name}"'
            assert headers["Content-Type"] == mime
            if name == "targets.xlsx":
                assert payload == targets_template_path().read_bytes()
            else:
                from xic_extractor.configuration.paths import dna_dr_nucleosides_path
                from xic_extractor.matrix_curation.known_nucleosides import (
                    read_nucleoside_list,
                )

                example = tmp_path / name
                example.write_bytes(payload)
                assert read_nucleoside_list(example) == read_nucleoside_list(
                    dna_dr_nucleosides_path()
                )
        for path in ("workspace.json", "../config/workspace.json", "targets.csv"):
            assert request(f"/examples/{path}")[0] == 404
        assert (
            request(
                "/examples/targets.xlsx", headers={"Origin": "https://other.example"}
            )[0]
            == 403
        )
    assert private.read_text(encoding="utf-8") == "private-local-state"


@pytest.mark.parametrize(
    ("failure_type", "successful_writes", "application_failure"),
    (
        pytest.param(ConnectionAbortedError, 0, False, id="headers-aborted"),
        pytest.param(ConnectionAbortedError, 1, False, id="body-aborted"),
        pytest.param(ConnectionResetError, 1, False, id="body-reset"),
        pytest.param(BrokenPipeError, 1, False, id="body-broken-pipe"),
        pytest.param(ConnectionAbortedError, 0, True, id="error-response-aborted"),
    ),
)
def test_disconnected_response_does_not_send_an_error_or_acknowledge_completion(
    tmp_path, monkeypatch, failure_type, successful_writes, application_failure
):
    from xic_workbench.application import create_workspace

    workspace = create_workspace(config_dir=tmp_path / "config")
    failed_path = None
    writes = []
    server_errors = []

    def controlled_server(*args, **kwargs):
        server = create_server(*args, **kwargs)
        handler_type = server.RequestHandlerClass
        setup = handler_type.setup

        def setup_writer(handler):
            setup(handler)
            stream = handler.wfile

            class DisconnectingWriter:
                def write(self, data):
                    if handler.path == failed_path:
                        writes.append(data)
                        if len(writes) > successful_writes:
                            raise failure_type("peer disconnected")
                    return stream.write(data)

                def __getattr__(self, name):
                    return getattr(stream, name)

            handler.wfile = DisconnectingWriter()

        monkeypatch.setattr(handler_type, "setup", setup_writer)
        monkeypatch.setattr(
            server, "handle_error", lambda *_: server_errors.append(sys.exception())
        )
        return server

    monkeypatch.setattr("xic_workbench.server.create_server", controlled_server)
    with workbench_client(workspace, read_user_guide=read_user_guide) as request:
        if application_failure:
            failed_path = "/api/open"
            values = {}
            job_id = None
        else:
            status, started, _ = request(
                "/api/analysis/start",
                {"kind": "samples", "values": {"raw_dir": str(tmp_path)}},
            )
            assert status == 202, started
            job_id = started["job"]["job_id"]
            failed_path = f"/api/analysis?wait_job={job_id}"
            values = None

        with pytest.raises(
            (http.client.RemoteDisconnected, http.client.IncompleteRead)
        ):
            request(failed_path, values)

        assert len(writes) == successful_writes + 1
        assert not server_errors
        if job_id is not None:
            job = workspace.analysis.state()["job"]
            assert job["job_id"] == job_id
            assert job["status"] == "succeeded"
            assert not workspace.request_shutdown(preserve_unseen_completion=True)


@pytest.mark.parametrize("failure_type", (OSError, ConnectionAbortedError))
def test_application_io_failure_is_still_reported_to_a_connected_client(
    tmp_path, monkeypatch, failure_type
):
    workspace = review_workspace(config_dir=tmp_path)

    def unavailable():
        raise failure_type("application input unavailable")

    monkeypatch.setattr(workspace.analysis, "state", unavailable)
    with workbench_client(workspace, read_user_guide=read_user_guide) as request:
        status, payload, _headers = request("/api/analysis")

    assert status == 400
    assert payload == {"error": "application input unavailable"}


def test_http_reuses_connection_for_assets_and_status(tmp_path, monkeypatch):
    accepted = []
    accept = ThreadingHTTPServer.get_request

    def record_accept(server):
        connection, address = accept(server)
        accepted.append(address)
        return connection, address

    monkeypatch.setattr(ThreadingHTTPServer, "get_request", record_accept)
    with workbench_client(
        review_workspace(config_dir=tmp_path), read_user_guide=read_user_guide
    ) as request:
        for _ in range(6):
            assert request("/assets/analysis.js")[0] == 200
            status, payload, _ = request("/api/analysis")
            assert status == 200
            assert payload["job"] is None
        assert len(accepted) == 1, "Page reads must reuse the session's TCP connection"


def test_http_closes_rejected_request_before_accepting_another(tmp_path):
    with workbench_client(
        review_workspace(config_dir=tmp_path), read_user_guide=read_user_guide
    ) as request:
        status, _, headers = request(
            "/api/open", {"source": "."}, headers={"X-XIC-Session": ""}
        )
        assert status == 403
        assert headers.get("Connection", "").lower() == "close"
        assert request("/api/analysis")[0] == 200


def test_http_query_detail_and_invalid_open_preserve_source(tmp_path):
    db, matrix, _ = create_inspector_report(tmp_path)
    before = [hashlib.sha256(path.read_bytes()).hexdigest() for path in (db, matrix)]
    with workbench_client(
        review_workspace(), read_user_guide=read_user_guide
    ) as request:
        status, page, _ = request("/api/open", {"source": str(tmp_path)})
        assert status == 200
        assert (page["run_total"], page["matched_count"], page["selected_count"]) == (
            1,
            1,
            1,
        )
        item = page["items"][0]
        assert item["group_id"] == "G1"
        assert item["observed_sample_ids"] == ["S1"]
        status, empty, _ = request(
            "/api/query", {"result_id": page["result_id"], "limit": 1, "offset": 1}
        )
        assert status == 200
        assert (
            empty["run_total"],
            empty["matched_count"],
            empty["selected_count"],
        ) == (1, 1, 0)
        _, unmatched, _ = request(
            "/api/query", {"result_id": page["result_id"], "mz_min": 501}
        )
        assert (unmatched["run_total"], unmatched["matched_count"]) == (1, 0)
        assert (
            request("/api/query", {"result_id": page["result_id"], "limit": -1})[0]
            == 400
        )
        assert (
            request("/api/open", {"source": str(tmp_path / "missing.sqlite")})[0] == 400
        )
        _, page, _ = request(
            "/api/query", {"result_id": page["result_id"], "mz_max": 501}
        )
        assert page["items"][0]["id"] == item["id"]
        _, detail, _ = request(
            "/api/detail", {"page_id": page["page_id"], "item_id": item["id"]}
        )
        _, payload, _ = request(f"/api/views/{detail['view_id']}")
        assert payload["items"][0]["samples"][0]["quantitative_value"] == 1000.0
    assert [
        hashlib.sha256(path.read_bytes()).hexdigest() for path in (db, matrix)
    ] == before


def test_http_open_explains_unreadable_report_in_plain_language(tmp_path):
    report = tmp_path / "alignment_explanation.sqlite"
    with sqlite3.connect(report) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
    with workbench_client(
        review_workspace(), read_user_guide=read_user_guide
    ) as request:
        status, body, _ = request("/api/open", {"source": str(report)})
    assert status == 400
    assert body["error"].startswith("無法讀取這份結果")
    assert "重新執行 Alignment" in body["error"]
    assert body["detail"]


def test_http_open_asks_to_rerun_alignment_for_a_pre_1410_result(tmp_path):
    from tests.alignment_explanation_fixtures import write_pre_1410_explanation

    report = write_pre_1410_explanation(tmp_path / "alignment_explanation.sqlite")
    with workbench_client(
        review_workspace(), read_user_guide=read_user_guide
    ) as request:
        status, body, _ = request("/api/open", {"source": str(report)})
    assert status == 400
    assert body["error"] == "無法讀取這份結果（舊版本或已損壞）；請重新執行 Alignment。"
    assert "不支援此解釋資料格式" in body["detail"]


def test_interactive_views_keep_original_sample_snapshots(tmp_path):
    report, _ = create_review_batch(tmp_path, keep_curves=True)
    with workbench_client(
        review_workspace(config_dir=tmp_path / "config"),
        read_user_guide=read_user_guide,
    ) as request:
        status, page, _ = request("/api/open", {"source": str(report)})
        assert status == 200
        views = []
        pages = []
        for sample_id, expected_value in (("S1", 100), ("S2", 200)):
            _, page, _ = request(
                "/api/query",
                {"result_id": page["result_id"], "mz_max": 250, "sample_id": sample_id},
            )
            _, detail, _ = request(
                "/api/detail",
                {"page_id": page["page_id"], "item_id": page["items"][0]["id"]},
            )
            status, payload, _ = request(f"/api/views/{detail['view_id']}")
            assert status == 200
            assert payload["samples"] == [{"id": sample_id, "label": sample_id}]
            assert (
                payload["items"][0]["samples"][0]["quantitative_value"]
                == expected_value
            )
            views.append((detail["view_id"], payload))
            pages.append(page)

        first = pages[0]
        row = {"page_id": first["page_id"], "item_id": first["items"][0]["id"]}
        read = {"view_id": views[0][0], "sample_ids": ["S1"]}
        status, job, _ = request("/api/curves", read)
        assert status == 202 and job["status"] == "succeeded"
        curve = request(f"/api/views/{job['view_id']}")[1]
        assert curve["samples"] == [{"id": "S1", "label": "S1"}]
        assert curve["items"][0]["samples"][0]["quantitative_value"] == 100
        assert request("/api/review")[1]["page"] == first
        _, historical, _ = request("/api/detail", row)
        assert request(f"/api/views/{historical['view_id']}")[1] == views[0][1]

        other = tmp_path / "other"
        other.mkdir()
        db, _, _ = create_inspector_report(other)
        assert request("/api/open", {"source": str(db)})[0] == 200
        report.unlink()
        assert request("/api/query", {"result_id": first["result_id"]})[0] == 400
        assert request("/api/detail", row)[0] == 400
        assert request("/api/curves", read)[0] == 400
        assert request("/api/review")[1]["page"]["source"] == str(db.resolve())

        for view_id, original in views:
            assert request(f"/api/views/{view_id}")[1] == original


def test_workbench_module_imports_form_no_cycle():
    """A cycle lets a module read another's binding before it is initialized."""
    from importlib.resources import files

    sources = {
        asset.name: asset.read_text(encoding="utf-8")
        for asset in files("xic_workbench").joinpath("assets").iterdir()
        if asset.name.endswith(".js")
    }
    assert not [name for name, text in sources.items() if "import(" in text]
    graph = {
        name: set(re.findall(r"""(?:from|import)\s*["']\./([^"'/]+\.js)["']""", text))
        for name, text in sources.items()
    }
    finished: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in path:
            cycle = " -> ".join((*path[path.index(name) :], name))
            raise AssertionError(f"import cycle: {cycle}")
        if name in finished:
            return
        for imported in sorted(graph[name]):
            visit(imported, (*path, name))
        finished.add(name)

    for name in sorted(graph):
        visit(name, ())


def test_view_endpoint_guards_unknown_ids_and_serves_only_packaged_assets(tmp_path):
    from importlib.resources import files

    db, _, _ = create_inspector_report(tmp_path)
    with workbench_client(
        review_workspace(config_dir=tmp_path / "config"),
        read_user_guide=read_user_guide,
    ) as request:
        _, page, _ = request("/api/open", {"source": str(db)})
        _, detail, _ = request(
            "/api/detail",
            {"page_id": page["page_id"], "item_id": page["items"][0]["id"]},
        )
        url = f"/api/views/{detail['view_id']}"
        for headers in (
            {"Origin": "https://unrelated.example"},
            {"Host": "unrelated.example"},
            {"X-XIC-Session": ""},
            {"X-XIC-Client": ""},
        ):
            assert request(url, headers=headers)[0] == 403
        assert request(f"/api/views/{'0' * 32}")[0] == 400
        assert request("/api/views/not-a-view")[0] == 404
        assert request("/api/views/../../pyproject.toml")[0] == 404
        for name, content_type in (
            ("inspector.js", "text/javascript; charset=utf-8"),
            ("ion_group.js", "text/javascript; charset=utf-8"),
            ("inspector.css", "text/css; charset=utf-8"),
        ):
            status, data, headers = request(f"/assets/{name}")
            assert status == 200
            assert headers["Content-Type"] == content_type
            assert (
                data
                == files("xic_inspector.rendering")
                .joinpath("assets", name)
                .read_bytes()
            )
        assert request("/assets/../api.py")[0] == 404


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://unrelated.example"},
        {"Host": "unrelated.example"},
        {"X-XIC-Session": ""},
        {"X-XIC-Client": ""},
    ],
)
@pytest.mark.parametrize("body_delay", [0, 0.05])
def test_http_rejects_cross_origin_or_unidentified_api_calls(
    headers, body_delay, monkeypatch
):
    send = http.client.HTTPConnection.send

    def delayed_body(connection, data):
        if isinstance(data, bytes) and data.startswith(b"{"):
            time.sleep(body_delay)
        return send(connection, data)

    monkeypatch.setattr(http.client.HTTPConnection, "send", delayed_body)
    with workbench_client(
        review_workspace(), read_user_guide=read_user_guide
    ) as request:
        assert request("/api/open", {"source": "."}, headers=headers)[0] == 403


def test_pick_returns_the_native_choice_and_starts_from_the_field(
    tmp_path, monkeypatch
):
    import tkinter
    from tkinter import filedialog

    from xic_workbench import server

    nested = tmp_path / "batch"
    nested.mkdir()
    chosen = nested / "chosen.sqlite"
    open_file = Mock(return_value=str(chosen))
    open_folder = Mock(return_value="")
    monkeypatch.setattr(tkinter, "Tk", Mock())
    monkeypatch.setattr(filedialog, "askopenfilename", open_file)
    monkeypatch.setattr(filedialog, "askdirectory", open_folder)

    with workbench_client(review_workspace(config_dir=tmp_path / "config")) as request:
        status, body, _ = request(
            "/api/pick", {"kind": "report", "path": str(nested / "gone" / "x.raw")}
        )
        assert (status, body) == (200, {"path": str(chosen)})
        assert open_file.call_args.kwargs["initialdir"] == str(nested)

        assert request("/api/pick", {"kind": "folder", "path": "  "})[:2] == (
            200,
            {"path": ""},
        )
        assert open_folder.call_args.kwargs["initialdir"] == ""

        target = nested / "targets.xlsx"
        save_file = Mock(return_value=str(target))
        monkeypatch.setattr(filedialog, "asksaveasfilename", save_file)
        assert request("/api/pick", {"kind": "save-targets", "path": str(target)})[
            :2
        ] == (200, {"path": str(target)})
        assert save_file.call_args.kwargs["initialdir"] == str(nested)
        assert save_file.call_args.kwargs["initialfile"] == "targets.xlsx"
        assert save_file.call_args.kwargs["defaultextension"] == ".xlsx"
        assert request("/api/pick", {"kind": "unknown"})[0] == 400

        monkeypatch.setattr(
            server,
            "choose_path",
            Mock(side_effect=server.PickerBusy("已有開啟中的選擇視窗。")),
        )
        assert request("/api/pick", {"kind": "folder"})[:2] == (
            409,
            {"error": "已有開啟中的選擇視窗。"},
        )


def test_opened_results_download_original_bytes_and_switch_with_source(tmp_path):
    from urllib.parse import quote

    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    workbook = write_rare_detection_workbook(tmp_path / "分析結果.xlsx")
    report, matrix = create_review_batch(tmp_path)
    with workbench_client(
        review_workspace(config_dir=tmp_path / "config"),
        read_user_guide=read_user_guide,
    ) as request:
        urls = []
        for source, product in ((workbook, workbook), (report, matrix)):
            status, page, _ = request("/api/open", {"source": str(source)})
            assert status == 200
            artifact = page["result_artifact"]
            urls.append(artifact["url"])
            assert artifact["name"] == product.name
            status, downloaded, headers = request(artifact["url"])
            assert status == 200
            assert downloaded == product.read_bytes()
            assert headers["Content-Disposition"] == (
                f"attachment; filename*=UTF-8''{quote(product.name)}"
            )
            assert (
                request("/api/query", {"result_id": page["result_id"], "limit": 1})[1][
                    "result_artifact"
                ]
                == artifact
            )
            assert request("/api/review")[1]["page"]["result_artifact"] == artifact
        assert urls[0] != urls[1]
        assert request("/files/" + "0" * 32)[0] == 400
        assert request("/files/../../workspace.json")[0] == 404


def test_download_stays_bound_to_the_opened_result(tmp_path):
    from tests.matrix_curation_fixtures import published_curation
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    workbook = write_rare_detection_workbook(tmp_path / "result.xlsx")
    db, matrix, _ = create_inspector_report(tmp_path)
    with workbench_client(review_workspace(config_dir=tmp_path / "config")) as request:

        def open_result(path):
            status, page, _ = request("/api/open", {"source": str(path)})
            assert status == 200, page
            return page["result_artifact"]["url"]

        first = open_result(workbook)
        write_rare_detection_workbook(workbook, counted_area=155.5)
        status, error, _ = request(first)
        assert status == 400 and "重新開啟" in error["error"]
        second = open_result(workbook)
        assert request(second)[:2] == (200, workbook.read_bytes())
        assert request(first)[0] == 400

        original = open_result(db)
        curated = published_curation(
            tmp_path / "matrix_curation_01",
            tmp_path,
            [{"feature_id": "G1", "decision": "keep"}],
        )
        curated_url = open_result(curated)
        source_bytes = matrix.read_bytes()
        for url, path in (
            (original, matrix),
            (curated_url, curated / "analysis_matrix.tsv"),
        ):
            assert request(url)[:2] == (200, path.read_bytes())
            path.write_text("Mz\tRT\tS1\n500\t1\t7000\n", encoding="utf-8")
            assert request(url)[0] == 400
            assert request(url + "/excel")[0] == 400
        matrix.write_bytes(source_bytes)
        assert request(open_result(curated))[:2] == (
            200,
            (curated / "analysis_matrix.tsv").read_bytes(),
        )
        assert request(curated_url)[0] == 400


def test_replaced_run_cannot_supply_curves_for_an_open_row(tmp_path):
    import shutil

    def batch(folder, attempt, height):
        folder.mkdir()
        rt = [0.8 + 0.01 * i for i in range(41)]
        raw = [height * 2.718 ** (-(((x - 1) / 0.05) ** 2)) for x in rt]
        return create_inspector_report(
            folder,
            attempt_id=attempt,
            base_cell={"observation_ids": ["obs-01"], "apex_rt_min": 1.0},
            prepare=lambda writer: writer.add_peak("S1", "obs-01", (500.0, 1.0, 5.0)),
            extend=lambda writer: writer.set_cell_curve(
                "G1", "S1", encode_review_curve(rt, raw)
            ),
        )[0]

    db = batch(tmp_path / "active", "attempt-A", 1000)
    other = batch(tmp_path / "other", "attempt-B", 7000)
    with workbench_client(review_workspace(config_dir=tmp_path / "config")) as request:

        def open_row():
            status, page, _ = request("/api/open", {"source": str(db)})
            assert status == 200, page
            params = {"page_id": page["page_id"], "item_id": page["items"][0]["id"]}
            return params, request("/api/detail", params)[1]["view_id"]

        def curve(item):
            status, job, _ = request(
                "/api/curves", {"view_id": item[1], "sample_ids": ["S1"]}
            )
            assert status == 202, job
            return job

        def view(view_id):
            (item,) = request(f"/api/views/{view_id}")[1]["items"]
            (saved,) = item["curves"]
            return (
                json.loads(item["id"]),
                saved["sample_id"],
                max(saved["raw_intensities"]),
            )

        old = open_row()
        captured = curve(old)["view_id"]
        before = (["row", "attempt-A", "G1"], "S1", 1000)
        assert view(captured) == before
        shutil.copyfile(other, db)
        stale = curve(old)
        assert stale["status"] == "failed" and "重新開啟" in stale["message"]
        status, error, _ = request("/api/detail", old[0])
        assert status == 400 and "重新開啟" in error["error"]
        assert view(captured) == before
        new = open_row()
        settings = db.parent / "alignment_run_metadata.json"
        settings.write_text(json.dumps({"processing_attempt_id": "attempt-A"}))
        stale = curve(new)
        assert stale["status"] == "failed" and "重新開啟" in stale["message"]
        settings.write_text(json.dumps({"processing_attempt_id": "attempt-B"}))
        assert view(curve(new)["view_id"]) == (
            ["row", "attempt-B", "G1"],
            "S1",
            7000,
        )


def test_http_curve_reads_never_block_review_and_leave_results_readable(
    tmp_path, monkeypatch
):
    from xic_workbench import review_curves
    from xic_workbench.application import create_workspace

    db, _, _ = create_inspector_report(
        tmp_path,
        base_cell={"observation_ids": ["obs-01"], "apex_rt_min": 1.0},
        prepare=lambda writer: writer.add_peak("S1", "obs-01", (500.0, 1.0, 5.0)),
    )
    read_curves = review_curves.review_curve_bundle
    entered = threading.Event()

    def blocked_read(*args, is_cancelled, **kwargs):
        entered.set()
        deadline = time.monotonic() + 5
        while not is_cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        raise review_curves.ReviewAcquisitionCancelled()

    def wait_for(job_id, status):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            _, result, _ = request(f"/api/jobs/{job_id}")
            if result["status"] == status:
                return result
            time.sleep(0.01)
        raise AssertionError(f"job did not reach {status}: {result}")

    monkeypatch.setattr(review_curves, "review_curve_bundle", blocked_read)
    workspace = create_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace, read_user_guide=read_user_guide) as request:
        _, page, _ = request("/api/open", {"source": str(db)})
        item_id = page["items"][0]["id"]
        _, detail, _ = request(
            "/api/detail", {"page_id": page["page_id"], "item_id": item_id}
        )
        assert detail["item"]["saved_curve_sample_ids"] == []
        view_url = f"/api/views/{detail['view_id']}"
        original_payload = request(view_url)[1]
        parameters = {
            "view_id": detail["view_id"],
            "sample_ids": ["S1"],
            "raw_dir": str(tmp_path),
            "dll_dir": str(tmp_path),
        }
        status, first, _ = request("/api/curves", parameters)
        assert status == 202 and first["status"] == "running"
        assert entered.wait(timeout=5)
        assert (
            request(
                "/api/analysis/start",
                {
                    "kind": "untargeted",
                    "values": {"output_dir": str(tmp_path / "runs"), "dll_dir": ""},
                },
            )[0]
            == 400
        )
        status, current, _ = request(f"/api/jobs/{first['id']}")
        assert status == 200 and current["status"] == "running"
        status, second, _ = request("/api/curves", parameters)
        assert status == 202 and second["id"] != first["id"]
        status, replaced, _ = request(f"/api/jobs/{first['id']}")
        assert status == 200 and replaced["status"] == "cancelled"
        status, third, _ = request("/api/curves", parameters)
        assert status == 202 and third["status"] == "running"
        for path, body in (("", None), ("/cancel", {})):
            status, old, _ = request(f"/api/jobs/{first['id']}{path}", body)
            assert status == 200 and old == replaced
        current = request("/api/review")[1]["job"]
        assert current["id"] == third["id"] and current["status"] == "running"
        assert (
            request(
                "/api/query",
                {
                    "result_id": page["result_id"],
                },
            )[0]
            == 200
        )
        assert request("/api/review")[1]["job"] is None

        _, detail, _ = request(
            "/api/detail", {"page_id": page["page_id"], "item_id": item_id}
        )
        parameters["view_id"] = detail["view_id"]
        entered.clear()
        _, job, _ = request("/api/curves", parameters)
        assert entered.wait(timeout=5)
        request(f"/api/jobs/{job['id']}/cancel", {})
        assert "view_id" not in wait_for(job["id"], "cancelled")
        assert request(view_url)[1] == original_payload

        entered.clear()
        _, job, _ = request("/api/curves", parameters)
        assert entered.wait(timeout=5)
        status, started, _ = request(
            "/api/analysis/start",
            {"kind": "samples", "values": {"raw_dir": str(tmp_path)}},
        )
        assert status == 202, started
        status, ended, _ = request(f"/api/jobs/{job['id']}")
        assert status == 200 and ended["status"] == "cancelled"
        assert ended["message"] == "已停止曲線載入，分析工作已開始。"
        assert request("/api/review")[1]["job"] is None
        assert request(f"/api/jobs/{job['id']}/cancel", {})[1]["status"] == "cancelled"
        sample_job = started["job"]["job_id"]
        status, state, _ = request(f"/api/analysis?wait_job={sample_job}")
        assert status == 200, state
        assert state["job"]["job_id"] == sample_job

        def failed_read(*args, **kwargs):
            raise FileNotFoundError("selected RAW is missing")

        monkeypatch.setattr(review_curves, "review_curve_bundle", failed_read)
        _, job, _ = request("/api/curves", parameters)
        result = wait_for(job["id"], "failed")
        assert result["message"] == "讀取曲線時發生錯誤。"
        assert "selected RAW is missing" in result["detail"]
        assert request(view_url)[1] == original_payload

        (tmp_path / "s1.raw").touch()
        rt = [0.5 + i / 50 for i in range(51)]
        signal = [900 - 30 * abs(i - 25) for i in range(51)]
        raw = Mock()
        raw.extract_xic.return_value = (rt, signal)
        monkeypatch.setattr(
            review_curves, "open_raw", lambda *_a, **_k: nullcontext(raw)
        )
        monkeypatch.setattr(review_curves, "review_curve_bundle", read_curves)
        status, job, _ = request("/api/curves", parameters)
        assert status == 202, job
        result = wait_for(job["id"], "succeeded")
        _, payload, _ = request(f"/api/views/{result['view_id']}")
        (curve,) = payload["items"][0]["curves"]
        assert curve["sample_id"] == "S1"
        assert curve["raw_rts"] == rt
        assert curve["raw_intensities"] == signal


def test_http_saved_curves_answer_in_the_same_request_without_raw(
    tmp_path, monkeypatch
):
    from xic_workbench import review_curves

    rt = [0.8 + 0.01 * i for i in range(41)]
    raw = [1000.0 * 2.718 ** (-(((x - 1.0) / 0.05) ** 2)) for x in rt]
    db, _, _ = create_inspector_report(
        tmp_path,
        base_cell={"observation_ids": ["obs-01"], "apex_rt_min": 1.0},
        prepare=lambda writer: writer.add_peak("S1", "obs-01", (500.0, 1.0, 5.0)),
        extend=lambda writer: writer.set_cell_curve(
            "G1", "S1", encode_review_curve(rt, raw)
        ),
    )
    workspace = review_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace, read_user_guide=read_user_guide) as request:
        _, page, _ = request("/api/open", {"source": str(db)})
        item_id = page["items"][0]["id"]
        _, detail, _ = request(
            "/api/detail", {"page_id": page["page_id"], "item_id": item_id}
        )
        assert detail["item"]["saved_curve_sample_ids"] == ["S1"]
        status, job, _ = request(
            "/api/curves", {"view_id": detail["view_id"], "sample_ids": ["S1"]}
        )
        assert status == 202 and job["status"] == "succeeded"
        _, payload, _ = request(f"/api/views/{job['view_id']}")
        (curve,) = payload["items"][0]["curves"]
        assert curve["sample_id"] == "S1"
        assert list(curve["raw_rts"]) == rt
        assert list(curve["raw_intensities"]) == raw

        entered = threading.Event()
        release = threading.Event()
        original_read = review_curves.review_curve_bundle

        def hold_first_read(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                assert release.wait(timeout=5)
            return original_read(*args, **kwargs)

        monkeypatch.setattr(review_curves, "review_curve_bundle", hold_first_read)
        values = {"view_id": detail["view_id"], "sample_ids": ["S1"]}
        with ThreadPoolExecutor(max_workers=1) as http:
            pending = http.submit(request, "/api/curves", values)
            try:
                assert entered.wait(timeout=5)
                second = workspace.start_curves(values)
                third = workspace.start_curves(values)
            finally:
                release.set()
            status, first, _ = pending.result(timeout=5)
        assert status == 202 and first["status"] == "cancelled"
        assert len({first["id"], second["id"], third["id"]}) == 3
        assert request(f"/api/jobs/{first['id']}")[1] == first
        assert request(f"/api/jobs/{job['id']}/cancel", {})[1] == job
        assert request("/api/review")[1]["job"]["view_id"] == third["view_id"]


def test_two_servers_reject_each_others_session_tokens(tmp_path):
    with (
        workbench_client(
            review_workspace(config_dir=tmp_path / "a"), read_user_guide=read_user_guide
        ) as a,
        workbench_client(
            review_workspace(config_dir=tmp_path / "b"), read_user_guide=read_user_guide
        ) as b,
    ):
        for current, other in ((a, b), (b, a)):
            _, session, headers = current("/api/session")
            assert "Set-Cookie" not in headers
            credentials = {"X-XIC-Session": session["session_token"]}
            assert current("/api/analysis", headers=credentials)[0] == 200
            assert other("/api/analysis", headers=credentials)[0] == 403
            assert other("/api/session", headers=credentials)[0] == 403
