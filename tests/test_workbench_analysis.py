"""The HTML entry saves editable inputs and retains analysis lifecycle results."""

from __future__ import annotations

import json
import threading

import pytest

from tests.inspector_fixtures import create_inspector_report
from tests.raw_header_fakes import install_raw_sample_headers
from tests.targeted_fixtures import targeted_rows as sample_target_rows
from tests.workbench_analysis_fixtures import (
    _terminal,
)
from tests.workbench_http import workbench_client
from xic_extractor.evidence_artifacts import EvidenceLocator
from xic_extractor.raw_reader import RawSampleHeader
from xic_inspector.api import SelectionRequest, prepare_report
from xic_workbench import matrix_curation
from xic_workbench.analysis_workspace import AnalysisWorkspace
from xic_workbench.application import create_workspace
from xic_workbench.errors import WorkspaceBusy
from xic_workbench.jobs import AnalysisJobs


@pytest.mark.parametrize("outcome", ["succeeded", "failed", "cancelled"])
def test_next_job_keeps_running_clock_after_previous_job_finishes(
    tmp_path, monkeypatch, outcome
):
    jobs = AnalysisJobs(tmp_path)
    terminal_visible = threading.Event()
    finish_previous = threading.Event()
    next_running = threading.Event()
    finish_next = threading.Event()
    clock = [100.0]
    monkeypatch.setattr("xic_workbench.jobs.time.time", lambda: clock[0])

    class PauseAfterTerminal:
        """Let a request arrive as soon as the previous terminal state is visible."""

        def __init__(self):
            self.lock = threading.RLock()
            self.paused = False

        def __enter__(self):
            self.lock.acquire()
            return self

        def __exit__(self, *args):
            pause = (
                threading.current_thread().name.startswith("xic-analysis")
                and not self.paused
                and jobs._current["status"] == outcome
            )
            if pause:
                self.paused = True
            self.lock.release()
            if pause:
                terminal_visible.set()
                assert finish_previous.wait(5)

    def run(kind, values):
        if values["name"] == "next":
            next_running.set()
            assert finish_next.wait(5)
        elif outcome == "failed":
            raise ValueError("first failed")
        elif outcome == "cancelled":
            raise InterruptedError("first cancelled")
        return values

    jobs._lock = PauseAfterTerminal()
    monkeypatch.setattr(jobs, "_run", run)
    try:
        jobs.start("samples", {"name": "first"})
        assert terminal_visible.wait(5)
        clock[0] = 200.0
        next_job = jobs.start("samples", {"name": "next"})["job"]
        finish_previous.set()
        assert next_running.wait(5)
        clock[0] = 207.0
        state = jobs.state()["job"]
        assert state["job_id"] == next_job["job_id"]
        assert state["status"] == "running"
        assert "finished_at" not in state
        assert state["elapsed_seconds"] == 7.0
        clock[0] = 211.0
        assert jobs.state()["job"]["elapsed_seconds"] == 11.0
    finally:
        finish_previous.set()
        finish_next.set()
        jobs.close()


def test_analysis_failure_and_cancel_retain_previous_published_results(
    tmp_path, monkeypatch
):
    from xic_workbench import targeted

    entered = threading.Event()
    proceed = threading.Event()
    mode = ["succeed"]

    class Run:
        def __init__(
            self,
            config_dir,
            *,
            progress,
            should_cancel,
            output_dir=None,
            sample_annotations=None,
        ):
            self.stage = "讀取指定 RAW"
            self.output_dir = tmp_path / "output"
            self.available_outputs = ()
            self.sample_summary = None
            self.progress = progress
            self.should_cancel = should_cancel

        def execute(self):
            if mode[0] == "succeed":
                output = self.output_dir / "results.xlsx"
                output.parent.mkdir()
                output.write_bytes(b"published-result")
                self.available_outputs = (("結果", output),)
                return {
                    "published_paths": [str(output)],
                    "targets": [
                        {"label": "A", "median_area": 10},
                        {"label": "B", "median_area": 29},
                    ],
                }
            self.progress(1, 2, "second.raw")
            entered.set()
            assert proceed.wait(3)
            if self.should_cancel():
                raise InterruptedError("使用者停止；已發布結果保留")
            raise ValueError("second.raw 無法讀取")

    monkeypatch.setattr(targeted, "TargetedRun", Run)
    workspace = create_workspace(config_dir=tmp_path)
    jobs = workspace.analysis.jobs
    with workbench_client(workspace) as request:
        try:
            jobs.start("targeted", {"settings": {}, "targets": sample_target_rows()})
            success = _terminal(jobs)["results"]["targeted"]
            published = request("/api/analysis")[1]["results"]["targeted"]
            (artifact,) = published["artifacts"]
            assert request(artifact["url"])[:2] == (200, b"published-result")
            mode[0] = "fail"
            status, running, _ = request(
                "/api/analysis/start",
                {
                    "kind": "targeted",
                    "values": {"settings": {}, "targets": sample_target_rows()},
                },
            )
            assert status == 202
            assert running["results"]["targeted"] == published
            assert entered.wait(3)
            with pytest.raises(WorkspaceBusy):
                jobs.start("samples", {})
            assert jobs.state()["job"]["message"] == "second.raw"
            proceed.set()
            state = _terminal(jobs)
            assert state["job"]["status"] == "failed"
            assert state["results"]["targeted"] == success
            entered.clear()
            proceed.clear()
            running = jobs.start(
                "targeted", {"settings": {}, "targets": sample_target_rows()}
            )
            assert entered.wait(3)
            status, cancelling, _ = request(
                "/api/analysis/cancel", {"job_id": running["job"]["job_id"]}
            )
            assert status == 200
            assert cancelling["job"]["status"] == "cancelling"
            assert cancelling["results"]["targeted"] == published
            proceed.set()
            state = _terminal(jobs)
            assert state["job"]["status"] == "cancelled"
            assert state["results"]["targeted"] == success
            assert request("/api/analysis")[1]["results"]["targeted"] == published
            assert request(artifact["url"])[:2] == (200, b"published-result")
            (tmp_path / "output" / "results.xlsx").write_bytes(b"a different result")
            assert request(artifact["url"])[0] == 400
        finally:
            proceed.set()


def test_saved_workbench_method_is_the_next_cli_run(isolated_config_dir, monkeypatch):
    from contextlib import closing

    from openpyxl import load_workbook

    from scripts import run_extraction
    from tests.targeted_cli_fixtures import TARGET, synthetic_batch

    base = isolated_config_dir.parent
    synthetic_batch(
        base, monkeypatch, {"NewBatch": 1000}, configured_dir=base / "previous"
    )
    monkeypatch.setenv("USERPROFILE", str(base))
    monkeypatch.setenv("HOME", str(base))
    row = {
        **TARGET,
        "label": "Edited",
        "mz": "258.108500000",
        "expected_rt_min": "9.000",
        "operator_note": "keep-me",
        "annotation": "lot B",
    }
    method = {"targets": [row], "settings": {"data_dir": "~/raw", "dll_dir": "~/dll"}}
    with workbench_client(create_workspace()) as request:
        status, saved, _ = request("/api/targeted/save", method)
        assert status == 200, saved
        saved_config = request("/api/config")[1]
        assert saved_config["targets"] == [row]
        assert list(saved_config["targets"][0])[-2:] == ["operator_note", "annotation"]
        assert saved_config["targeted_form"]["settings"]
        before = (isolated_config_dir / "workspace.json").read_bytes()
        for invalid in (
            {
                **method,
                "settings": {"data_dir": "wrong batch", "dirty_matrix_mode": "true"},
            },
            {
                **method,
                "settings": {"data_dir": "wrong batch"},
                "targets": [{**row, "mz": "not a mass"}],
            },
        ):
            assert request("/api/targeted/save", invalid)[0] == 400
            assert (isolated_config_dir / "workspace.json").read_bytes() == before
        malformed = base / "broken.csv"
        malformed.write_text("label,mz\nBroken\n", encoding="utf-8")
        status, error, _ = request("/api/targets/import", {"path": str(malformed)})
        assert status == 400 and "fewer values than columns" in str(error)
        assert request("/api/config")[1]["targets"] == [row]
        assert (
            request("/api/preferences", {"theme": "dark", "view": "targeted"})[0] == 200
        )
    assert json.loads((isolated_config_dir / "workbench.json").read_bytes()) == {
        "theme": "dark",
        "view": "targeted",
    }
    assert run_extraction.main(["--base-dir", str(base)]) == 0
    (path,) = (base / "output").glob("*.xlsx")
    with closing(load_workbook(path, read_only=True, data_only=True)) as book:
        header, values = book["XIC Results"].values
        result = dict(zip(header, values, strict=True))
        assert (result["Target"], result["SampleName"]) == ("Edited", "NewBatch")
        assert result["RT"] == pytest.approx(9.0, abs=0.004)


def test_artifact_urls_serve_only_registered_published_files(tmp_path):
    analysis = AnalysisWorkspace(
        tmp_path / "config",
        {},
        jobs=AnalysisJobs(tmp_path / "config"),
        curation=matrix_curation,
    )
    published = tmp_path / "published.html"
    published.write_text("<h1>Published report</h1>")
    analysis.jobs._results["targeted"] = {"published_paths": [str(published)]}
    try:
        artifact = analysis.state()["results"]["targeted"]["artifacts"][0]
        snapshot, data = analysis.read_artifact(artifact["url"].split("/")[-1])
        assert snapshot != published
        assert data == b"<h1>Published report</h1>"
        published.write_text("<script>window.parent.fetch('/api/analysis')</script>")
        repeated = analysis.state()["results"]["targeted"]["artifacts"][0]
        assert repeated["url"] == artifact["url"]
        assert analysis.read_artifact(artifact["url"].split("/")[-1])[1] == data
        published.write_text("<h1>New job report</h1>")
        analysis.jobs._current = {
            "job_id": "1" * 32,
            "kind": "targeted",
            "status": "succeeded",
            "started_at": 1.0,
            "finished_at": 2.0,
        }
        updated = analysis.state()["results"]["targeted"]["artifacts"][0]
        updated_snapshot, updated_data = analysis.read_artifact(
            updated["url"].split("/")[-1]
        )
        assert updated["url"] != artifact["url"]
        assert updated_data == b"<h1>New job report</h1>"
        with pytest.raises(ValueError):
            analysis.read_artifact("unregistered")
    finally:
        analysis.close()
    assert not snapshot.exists()
    assert not updated_snapshot.exists()


def test_registered_html_is_served_in_an_opaque_restricted_sandbox(tmp_path):
    workspace = create_workspace(config_dir=tmp_path / "config")
    published = tmp_path / "collaborator-report.html"
    published.write_text(
        "<script>window.parent.fetch('/api/preferences')</script>",
        encoding="utf-8",
    )
    workspace.analysis.jobs._results["inspector"] = {"output": str(published)}

    with workbench_client(workspace) as request:
        status, state, _ = request("/api/analysis")
        assert status == 200
        artifact = state["results"]["inspector"]["artifacts"][0]
        status, body, headers = request(artifact["url"])
        assert status == 200
        assert body == published.read_bytes()
        assert headers["Content-Security-Policy"] == (
            "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; img-src data:; font-src data:; "
            "connect-src 'none'; form-action 'none'; base-uri 'none'; "
            "frame-src 'none'; object-src 'none'"
        )
        _, analysis_page, _ = request("/assets/analysis.html")
        frame = analysis_page.split(b"<iframe", 1)[1].split(b"></iframe>", 1)[0]
        assert b'id="artifact-frame"' in frame
        assert b'sandbox="allow-scripts"' in frame
        assert b'allow="clipboard-write"' in frame


def test_untargeted_job_loads_saved_sequence_metadata_when_samples_are_absent(
    tmp_path, monkeypatch
):
    from xic_extractor.applications.untargeted import full_analysis as untargeted

    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    raw = raw_dir / "Sample-A.raw"
    raw.write_bytes(b"")
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    install_raw_sample_headers(
        monkeypatch,
        lambda path: RawSampleHeader(
            raw_path=str(path),
            raw_stem=path.stem,
            sample_name="Header Alpha",
            sample_id="A",
            row_number=4,
            sample_type="Unknown",
            creation_date=None,
            vial="A:04",
            comment="",
        ),
        lambda path: 0,
    )
    sequence = tmp_path / "sample_metadata.tsv"
    sequence.write_text(
        "schema_version\tsample_name\traw_stem\tinjection_order\t"
        "sample_role\tbatch_id\tprep_batch_id\tmatrix_type\tgroup\t"
        "excluded\texclusion_reason\n"
        "sample_metadata\tAlpha\tSample-A\t\tpooled_qc\tB1\tP1\t"
        "plasma\tcase\tfalse\t\n",
        encoding="utf-8",
    )
    captured = {}

    class Run:
        stage = "done"
        output_dir = tmp_path / "output"
        available_outputs = ()

        def __init__(self, request, *, progress, should_cancel):
            captured["request"] = request

        def execute(self):
            return {"published_paths": []}

    monkeypatch.setattr(untargeted, "UntargetedAnalysis", Run)
    jobs = AnalysisJobs(tmp_path / "config")
    try:
        jobs.start(
            "untargeted",
            {
                "preset": "dna_dr",
                "raw_dir": str(raw_dir),
                "dll_dir": str(dll_dir),
                "output_dir": str(tmp_path / "output"),
                "targets_csv": "",
                "sequence_source": str(sequence),
                "samples": None,
                "overrides": {},
            },
        )
        state = _terminal(jobs)

        assert state["job"]["status"] == "succeeded"
        metadata = captured["request"].sample_metadata
        assert metadata is not None
        assert [(row.sample_name, row.sample_role) for row in metadata] == [
            ("Header Alpha", "qc")
        ]
        assert metadata[0].injection_order == 1
    finally:
        jobs.close()


def test_untargeted_job_uses_shared_execution_profile_when_omitted(
    tmp_path, monkeypatch
):
    from xic_extractor.applications.untargeted import full_analysis as untargeted
    from xic_workbench.config_io import write_settings

    config_dir = tmp_path / "config"
    write_settings({}, config_dir=config_dir)
    captured = {}

    class Run:
        stage = "done"
        output_dir = tmp_path / "output"
        available_outputs = ()

        def __init__(self, request, *, progress, should_cancel):
            captured["request"] = request

        def execute(self):
            return {"published_paths": []}

    monkeypatch.setattr(untargeted, "UntargetedAnalysis", Run)
    jobs = AnalysisJobs(config_dir)
    try:
        jobs.start(
            "untargeted",
            {
                "preset": "dna_dr",
                "raw_dir": "",
                "dll_dir": str(tmp_path / "dll"),
                "output_dir": str(tmp_path / "output"),
                "targets_csv": "",
                "sequence_source": "",
                "samples": None,
                "overrides": {},
            },
        )
        state = _terminal(jobs)

        assert state["job"]["status"] == "succeeded"
        from xic_extractor.configuration.execution_profile import (
            default_parallel_workers,
        )

        assert (
            captured["request"].execution_profile.parallel_workers
            == default_parallel_workers()
        )
    finally:
        jobs.close()


def test_untargeted_job_takes_order_and_names_from_raw_and_keeps_annotations(
    tmp_path, monkeypatch
):
    from xic_extractor.applications.untargeted import full_analysis as untargeted

    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    raw_a = raw_dir / "Sample-A.raw"
    raw_b = raw_dir / "Sample-B.raw"
    raw_a.write_bytes(b"")
    raw_b.write_bytes(b"")
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    install_raw_sample_headers(
        monkeypatch,
        lambda path: RawSampleHeader(
            raw_path=str(path),
            raw_stem=path.stem,
            sample_name=f"Header {path.stem}",
            sample_id=path.stem,
            row_number=None,
            sample_type="Unknown",
            creation_date=None,
            vial="",
            comment="",
        ),
        lambda path: {"Sample-A": 10, "Sample-B": 0}[path.stem],
    )
    captured = {}

    class Run:
        stage = "done"
        output_dir = tmp_path / "output"
        available_outputs = ()

        def __init__(self, request, *, progress, should_cancel):
            captured["request"] = request

        def execute(self):
            return {"published_paths": []}

    monkeypatch.setattr(untargeted, "UntargetedAnalysis", Run)
    samples = [
        {
            "sample_name": "Operator Alpha",
            "raw_stem": "Sample-A",
            "injection_order": None,
            "sample_role": "qc",
            "batch_id": "Operator batch",
            "prep_batch_id": "Prep A",
            "matrix_type": "plasma",
            "group": "case",
            "excluded": False,
            "exclusion_reason": "",
        },
        {
            "sample_name": "Operator Beta",
            "raw_stem": "Sample-B",
            "injection_order": 9,
            "sample_role": "blank",
            "batch_id": "Operator batch",
            "prep_batch_id": "Prep B",
            "matrix_type": "plasma",
            "group": "control",
            "excluded": True,
            "exclusion_reason": "operator",
        },
    ]
    jobs = AnalysisJobs(tmp_path / "config")
    try:
        jobs.start(
            "untargeted",
            {
                "preset": "dna_dr",
                "raw_dir": str(raw_dir),
                "dll_dir": str(dll_dir),
                "output_dir": str(tmp_path / "output"),
                "targets_csv": "",
                "sequence_source": "",
                "samples": samples,
                "overrides": {},
            },
        )
        state = _terminal(jobs)

        assert state["job"]["status"] == "succeeded"
        metadata = captured["request"].sample_metadata
        assert metadata is not None
        rows = {row.raw_stem: row for row in metadata}
        assert (rows["Sample-A"].injection_order, rows["Sample-B"].injection_order) == (
            2,
            1,
        )
        assert rows["Sample-A"].sample_name == "Header Sample-A"
        assert (rows["Sample-A"].sample_role, rows["Sample-A"].prep_batch_id) == (
            "qc",
            "Prep A",
        )
        assert rows["Sample-B"].excluded is True
    finally:
        jobs.close()


def test_untargeted_job_leaves_default_metadata_to_alignment_owner(
    tmp_path, monkeypatch
):
    from xic_extractor.applications.untargeted import full_analysis as untargeted

    captured = {}

    class Run:
        stage = "done"
        output_dir = tmp_path / "output"
        available_outputs = ()

        def __init__(self, request, *, progress, should_cancel):
            captured["request"] = request

        def execute(self):
            return {"published_paths": []}

    monkeypatch.setattr(untargeted, "UntargetedAnalysis", Run)
    monkeypatch.setattr(
        "xic_workbench.samples.read_analysis_set",
        lambda *_args, **_kwargs: pytest.fail(
            "adapter must leave default metadata alone"
        ),
    )
    jobs = AnalysisJobs(tmp_path / "config")
    try:
        jobs.start(
            "untargeted",
            {
                "preset": "dna_dr",
                "raw_dir": str(tmp_path / "raws"),
                "dll_dir": str(tmp_path / "dll"),
                "output_dir": str(tmp_path / "output"),
                "targets_csv": "",
                "sequence_source": "",
                "samples": None,
                "overrides": {},
            },
        )
        state = _terminal(jobs)

        assert state["job"]["status"] == "succeeded"
        assert captured["request"].sample_metadata is None
    finally:
        jobs.close()


def test_inspector_job_rejects_source_not_bound_to_published_untargeted_result(
    tmp_path,
):
    current_dir = tmp_path / "current"
    stale_dir = tmp_path / "stale"
    current_dir.mkdir()
    stale_dir.mkdir()
    current_report, current_matrix, current_hash = create_inspector_report(current_dir)
    stale_report, _, _ = create_inspector_report(stale_dir, attempt_id="att-stale")
    expected_source = prepare_report(
        current_report,
        SelectionRequest(strategy="query", sample_ids=("S1", "S2"), limit=10),
    ).source
    assert isinstance(expected_source, EvidenceLocator)
    current_output = tmp_path / "current-inspector.html"
    stale_output = tmp_path / "stale-inspector.html"
    jobs = AnalysisJobs(tmp_path / "config")
    assert expected_source.matrix_path == current_matrix.resolve()
    jobs._results["untargeted"] = {"evidence": expected_source}
    try:
        jobs.start(
            "inspector",
            {
                "source": str(current_report),
                "output": str(current_output),
                "selection": {
                    "strategy": "query",
                    "sample_ids": ["S1", "S2"],
                    "limit": 10,
                },
            },
        )
        succeeded = _terminal(jobs)
        assert succeeded["job"]["status"] == "succeeded"
        published = succeeded["results"]["inspector"]

        jobs.start(
            "inspector",
            {
                "source": str(stale_report),
                "output": str(stale_output),
                "selection": {
                    "strategy": "query",
                    "sample_ids": ["S1", "S2"],
                    "limit": 10,
                },
            },
        )
        state = _terminal(jobs)

        assert state["job"]["status"] == "failed"
        assert "expected_source" in state["job"]["error"]
        assert state["results"]["inspector"] == published
        assert current_output.is_file()
        assert not stale_output.exists()
    finally:
        jobs.close()


def test_targeted_bootstrap_combines_saved_settings_and_launch_values(
    tmp_path,
):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    workspace = AnalysisWorkspace(
        config_dir,
        {"raw_dir": "C:/launch-batch", "dll_dir": "C:/preferred-dll"},
        jobs=AnalysisJobs(config_dir),
        curation=matrix_curation,
    )
    try:
        config = workspace.bootstrap()
        assert config["settings"]["data_dir"] == "C:/launch-batch"
        assert config["settings"]["dll_dir"] == "C:/preferred-dll"
        assert config["untargeted"]["dll_dir"] == "C:/preferred-dll"
        assert config["targeted_warnings"]
    finally:
        workspace.close()


def test_http_retired_settings_and_removed_routes_are_not_accepted(tmp_path):
    from tests.workbench_http import workbench_client
    from xic_workbench.application import create_workspace

    workspace = create_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        _, config, _ = request("/api/config")
        settings = {**config["settings"], "ms2_precursor_tol_da": "1.2"}
        assert (
            request(
                "/api/targeted/save",
                {"settings": settings, "targets": config["targets"]},
            )[0]
            == 400
        )
        for route in (
            "/api/targeted/settings",
            "/api/targeted/method/save",
            "/api/targeted/method/load",
        ):
            assert request(route, {"settings": config["settings"]})[0] == 404
        assert request("/api/config")[1]["settings"] == config["settings"]
        assert not (tmp_path / "config" / "settings.csv").exists()


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_completed_analysis_keeps_its_own_review_locations(tmp_path, monkeypatch, kind):
    class Run:
        stage = "done"
        output_dir = tmp_path
        available_outputs = ()
        sample_summary = None

        def __init__(self, *args, **kwargs):
            pass

        def execute(self):
            return {"published_paths": []}

    monkeypatch.setattr("xic_workbench.targeted.TargetedRun", Run)
    monkeypatch.setattr(AnalysisJobs, "_prepare_untargeted", lambda *args: Run())
    settings = {"data_dir": "batch-a", "dll_dir": "dll-a"}
    values = (
        {"settings": settings, "targets": sample_target_rows()}
        if kind == "targeted"
        else {"raw_dir": "batch-a", "dll_dir": "dll-a"}
    )
    jobs = AnalysisJobs(tmp_path)
    try:
        jobs.start(kind, values)
        values.update(raw_dir="batch-b", dll_dir="dll-b")
        settings.update(data_dir="batch-b", dll_dir="dll-b")
        result = _terminal(jobs)["results"][kind]
        assert result["review_paths"] == {"raw_dir": "batch-a", "dll_dir": "dll-a"}
    finally:
        jobs.close()


def test_untargeted_run_reads_confirmed_metadata_over_stale_page_rows(
    tmp_path, monkeypatch
):
    from tests.raw_header_fakes import install_fake_raw_headers
    from xic_extractor.applications.untargeted import full_analysis as untargeted
    from xic_workbench.samples import read_batch_samples, save_batch_samples

    install_fake_raw_headers(monkeypatch)
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    for stem in ("S1", "S2"):
        (raw_dir / f"{stem}.raw").write_bytes(b"")
    config = tmp_path / "config"
    stale = read_batch_samples(config, raw_dir, dll_dir=tmp_path)["samples"]
    confirmed = [dict(row) for row in stale]
    confirmed[0].update(group="New", excluded=True, exclusion_reason="clot")
    save_batch_samples(config, raw_dir, confirmed)
    captured = {}

    class Run:
        stage = "done"
        output_dir = tmp_path / "output"
        available_outputs = ()

        def __init__(self, request, *, progress, should_cancel):
            captured["request"] = request

        def execute(self):
            return {"published_paths": []}

    monkeypatch.setattr(untargeted, "UntargetedAnalysis", Run)
    jobs = AnalysisJobs(config)
    try:
        jobs.start(
            "untargeted",
            {
                "preset": "dna_dr",
                "raw_dir": str(raw_dir),
                "dll_dir": str(tmp_path),
                "output_dir": str(tmp_path / "output"),
                "targets_csv": "",
                "sequence_source": "",
                "samples": stale,
                "overrides": {},
            },
        )
        assert _terminal(jobs)["job"]["status"] == "succeeded"
        rows = {row.raw_stem: row for row in captured["request"].sample_metadata}
        assert (rows["S1"].excluded, rows["S1"].group) == (True, "New")
    finally:
        jobs.close()


def test_each_analysis_writes_a_new_folder_inside_the_chosen_location(tmp_path):
    from xic_workbench.jobs import new_run_folder

    root = tmp_path / "results" / "not-yet-created"
    first = new_run_folder(root, "untargeted", str(tmp_path / "batch-A") + "\\")
    second = new_run_folder(root, "untargeted", str(tmp_path / "batch-A"))
    assert first.parent == second.parent == root
    assert first != second and first.is_dir() and second.is_dir()
    assert first.name.endswith("_untargeted_batch-A")
    assert second.name == f"{first.name}_2"


def test_result_location_may_be_created_by_the_run(tmp_path):
    from xic_workbench.analysis_workspace import _validate_path

    def validate(path, kind):
        return _validate_path(str(path), kind)

    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    assert validate(tmp_path / "new" / "deeper", "output")["usable"] is True
    assert validate(tmp_path / "missing", "folder") == {
        "usable": False,
        "message": "找不到這個資料夾",
    }
    is_file = validate(tmp_path / "file.txt", "folder")
    assert is_file["message"] == "這是檔案，請選擇資料夾"
    assert validate(tmp_path / "file.txt" / "child", "output")["usable"] is False
