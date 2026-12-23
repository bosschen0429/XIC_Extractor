"""The HTML entry saves editable inputs and retains analysis lifecycle results."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.raw_header_fakes import install_fake_raw_headers, install_raw_sample_headers
from tests.targeted_fixtures import targeted_rows as sample_target_rows
from tests.workbench_analysis_fixtures import (
    _terminal,
)
from tests.workbench_http import workbench_client
from xic_extractor.raw.reader import RawSampleHeader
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
    from xic_workbench import jobs

    entered = threading.Event()
    proceed = threading.Event()
    mode = ["succeed"]
    raw_dir, dll_dir = tmp_path / "raw", tmp_path / "dll"
    raw_dir.mkdir()
    dll_dir.mkdir()
    values = {
        "settings": {"data_dir": str(raw_dir), "dll_dir": str(dll_dir)},
        "targets": sample_target_rows(),
    }

    class Run:
        def __init__(self, prepared, *, raw_paths, progress, should_cancel):
            self.stage = "讀取指定 RAW"
            self.output_dir = prepared.config.output_dir
            self.available_outputs = ()
            self.sample_summary = None
            self.progress = progress
            self.should_cancel = should_cancel

        def execute(self):
            if mode[0] == "succeed":
                output = self.output_dir / "results.xlsx"
                output.write_bytes(b"published-result")
                self.available_outputs = (("結果", output),)
                return {
                    "published_paths": [str(output)],
                }
            self.progress(1, 2, "second.raw")
            entered.set()
            assert proceed.wait(3)
            if self.should_cancel():
                raise InterruptedError("使用者停止；已發布結果保留")
            raise ValueError("second.raw 無法讀取")

    monkeypatch.setattr(jobs, "TargetedRun", Run)
    workspace = create_workspace(config_dir=tmp_path / "config")
    jobs = workspace.analysis.jobs
    with workbench_client(workspace) as request:
        try:
            jobs.start("targeted", values)
            success = _terminal(jobs)["results"]["targeted"]
            published = request("/api/analysis")[1]["results"]["targeted"]
            (artifact,) = published["artifacts"]
            assert request(artifact["url"])[:2] == (200, b"published-result")
            mode[0] = "fail"
            status, running, _ = request(
                "/api/analysis/start",
                {
                    "kind": "targeted",
                    "values": values,
                },
            )
            assert status == 202
            assert running["results"]["targeted"] == published
            assert entered.wait(3)
            with pytest.raises(WorkspaceBusy):
                jobs.start("samples", {})
            assert (
                request(
                    "/api/paths/validate", {"path": str(tmp_path), "kind": "folder"}
                )[0]
                == 200
            )
            assert (
                request(
                    "/api/targeted/save",
                    {"settings": {}, "targets": sample_target_rows()},
                )[0]
                == 409
            )
            assert jobs.state()["job"]["message"] == "second.raw"
            proceed.set()
            state = _terminal(jobs)
            assert state["job"]["status"] == "failed"
            assert state["results"]["targeted"] == success
            entered.clear()
            proceed.clear()
            running = jobs.start("targeted", values)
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
            Path(artifact["path"]).write_bytes(b"a different result")
            assert request(artifact["url"])[0] == 400
        finally:
            proceed.set()


def test_untargeted_matrix_publication_failure_does_not_report_completion(
    tmp_path, monkeypatch
):
    from tests.untargeted_full_flow_fixtures import install_full_flow_raws
    from xic_extractor.applications.untargeted import publication

    raw_dir = tmp_path / "raw"
    output = tmp_path / "results"
    install_full_flow_raws(monkeypatch, raw_dir)

    def unavailable_destination(*_args, **_kwargs):
        raise OSError("synthetic Matrix publication failure")

    monkeypatch.setattr(
        publication,
        "write_completed_untargeted_outputs_atomic",
        unavailable_destination,
    )
    workspace = create_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        status, accepted, _ = request(
            "/api/analysis/start",
            {
                "kind": "untargeted",
                "values": {
                    "preset": "dna_dr",
                    "raw_dir": str(raw_dir),
                    "dll_dir": str(raw_dir),
                    "output_dir": str(output),
                },
            },
        )
        assert status == 202, accepted
        _terminal(workspace.analysis.jobs)
        _, state, _ = request("/api/analysis")
        assert state["job"]["status"] == "failed"
        assert state["job"]["error"] == "synthetic Matrix publication failure"
        assert "untargeted" not in state["results"]
        assert any(
            item["artifact"]["name"] == "discovery.sqlite"
            for item in state["job"]["available_outputs"]
        )
        assert not list(output.rglob("alignment_matrix.tsv"))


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


@pytest.mark.parametrize(
    ("preset", "overrides", "message"),
    [
        (
            "pt_pattern",
            {"min_coelution": 1.5},
            "min_coelution must be between 0 and 1",
        ),
        (
            "dna_dr",
            {"rt_min": 25.0, "rt_max": 15.0},
            "rt_min must be <= rt_max",
        ),
    ],
    ids=["delta-mass-detector", "cid-nl-rt-range"],
)
def test_invalid_method_never_applies_saves_or_starts(
    tmp_path, preset, overrides, message
):
    from xic_workbench.config_io import write_application_settings
    from xic_workbench.methods import method_details

    config_dir = tmp_path / "config"
    write_application_settings({"dll_dir": "previous"}, config_dir=config_dir)
    config_path = config_dir / "workspace.json"
    before = config_path.read_bytes()
    draft = method_details(preset)["draft"]
    draft["overrides"].update(overrides)
    method = tmp_path / "method.toml"
    original_method = b"existing method"
    method.write_bytes(original_method)
    values = {
        "preset": preset,
        "preset_snapshot": draft,
        "dll_dir": str(tmp_path / "dll"),
        "output_dir": str(tmp_path / "output"),
    }

    with workbench_client(create_workspace(config_dir=config_dir)) as request:
        for endpoint, payload in (
            ("/api/method", {"draft": draft}),
            ("/api/method/save", {"draft": draft, "path": str(method)}),
            ("/api/untargeted/save", values),
            ("/api/analysis/start", {"kind": "untargeted", "values": values}),
        ):
            status, error, _ = request(endpoint, payload)
            assert status == 400, (endpoint, error)
            assert error["error"] == message
        assert request("/api/analysis")[1]["job"] is None
        assert not (config_dir / "discovery_gui.json").exists()
    assert method.read_bytes() == original_method
    assert config_path.read_bytes() == before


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
            sample_type="Unknown",
            creation_date=None,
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
    from xic_workbench.config_io import write_application_settings

    config_dir = tmp_path / "config"
    write_application_settings({}, config_dir=config_dir)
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
    from xic_workbench.samples import save_batch_samples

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
            sample_type="Unknown",
            creation_date=None,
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
    save_batch_samples(tmp_path / "config", raw_dir, samples)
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


def test_reader_runtime_check_is_deferred_until_explicit_status(tmp_path, monkeypatch):
    from xic_extractor.raw import reader

    runtime = Mock(return_value=["Missing .NET"])
    monkeypatch.setattr(reader, "dotnet_runtime_errors", runtime)
    workspace = create_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        status, config, _ = request("/api/config")
        assert status == 200, config
        runtime.assert_not_called()
        assert config["thermo_reader"]["dotnet_errors"] == []
        status, result, _ = request(
            "/api/thermo-reader/status", {"dll_dir": str(tmp_path / "missing")}
        )
        assert status == 200, result
        runtime.assert_called_once()
        assert result["dotnet_errors"] == ["Missing .NET"]
        assert result["dotnet_install_command"] == reader.DOTNET_INSTALL_COMMAND
        assert result["dll_errors"]


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_starting_spectral_analysis_checks_reader_runtime(tmp_path, monkeypatch, kind):
    from xic_extractor.raw import reader

    runtime = Mock(
        return_value=[f"Missing .NET; run `{reader.DOTNET_INSTALL_COMMAND}`."]
    )
    monkeypatch.setattr(reader, "dotnet_runtime_errors", runtime)
    install_fake_raw_headers(monkeypatch)
    raw_dir, dll_dir = tmp_path / "raw", tmp_path / "dll"
    raw_dir.mkdir()
    dll_dir.mkdir()
    (raw_dir / "Sample-A.raw").write_bytes(b"fake RAW")
    values = (
        {
            "settings": {"data_dir": str(raw_dir), "dll_dir": str(dll_dir)},
            "targets": sample_target_rows(),
        }
        if kind == "targeted"
        else {"preset": "dna_dr", "raw_dir": str(raw_dir), "dll_dir": str(dll_dir)}
    )
    workspace = create_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        status, job, _ = request(
            "/api/analysis/start", {"kind": kind, "values": values}
        )
        assert status == 202, job
        finished = _terminal(workspace.analysis.jobs)["job"]
        assert finished["status"] == "failed", finished
        runtime.assert_called_once()
        assert reader.DOTNET_INSTALL_COMMAND in finished["error"]
        assert reader.THERMO_READER_INSTALL_COMMAND in finished["error"]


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
            "/api/samples/annotations",
            "/api/targeted/settings",
            "/api/targeted/method/save",
            "/api/targeted/method/load",
        ):
            assert request(route, {"settings": config["settings"]})[0] == 404
        assert request("/api/config")[1]["settings"] == config["settings"]
        assert not (tmp_path / "config" / "settings.csv").exists()


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_completed_analysis_keeps_its_own_review_locations(tmp_path, monkeypatch, kind):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "batch-a").mkdir()
    (tmp_path / "dll-a").mkdir()

    class Run:
        stage = "done"
        output_dir = tmp_path
        available_outputs = ()
        sample_summary = None

        def __init__(self, *args, **kwargs):
            pass

        def execute(self):
            return {"published_paths": []}

    monkeypatch.setattr("xic_workbench.jobs.TargetedRun", Run)
    monkeypatch.setattr(AnalysisJobs, "_prepare_untargeted", lambda *args: Run())
    settings = {"data_dir": "batch-a", "dll_dir": "dll-a"}
    values = (
        {"settings": settings, "targets": sample_target_rows()}
        if kind == "targeted"
        else {"raw_dir": "batch-a", "dll_dir": "dll-a"}
    )
    jobs = AnalysisJobs(tmp_path / "config")
    try:
        jobs.start(kind, values)
        values.update(raw_dir="batch-b", dll_dir="dll-b")
        settings.update(data_dir="batch-b", dll_dir="dll-b")
        result = _terminal(jobs)["results"][kind]
        assert result["review_paths"] == {"raw_dir": "batch-a", "dll_dir": "dll-a"}
    finally:
        jobs.close()


def test_sample_save_accepts_field_edits_but_rejects_stale_roster_replacement(tmp_path):
    from xic_workbench.samples import sample_annotations_path

    config, raw = tmp_path / "config", tmp_path / "raw"
    raw.mkdir()
    (raw / "S1.raw").touch()
    (raw / "S2.raw").touch()
    sequence = tmp_path / "sequence.csv"
    sequence.write_text(
        "File Name,Sample Type,Group\nS2,Blank,Control\n", encoding="utf-8"
    )
    source = sample_annotations_path(config, raw)
    workspace = create_workspace(config_dir=config)
    with workbench_client(workspace) as request:
        paths = {"raw_dir": str(raw), "sequence_source": str(sequence)}
        status, first, _ = request("/api/samples/preview", paths)
        assert status == 200 and not first["summary"]["confirmed"]
        assert not source.exists()

        status, saved, _ = request(
            "/api/samples/save",
            {**paths, "edits": {"S1": {"group": "Study"}, "S2": {"excluded": True}}},
        )
        assert status == 200, saved
        assert source.is_file()
        assert {r["raw_stem"] for r in saved["samples"] if r["excluded"]} == {"S2"}
        before = source.read_bytes()
        for stale in (
            {"samples": first["samples"]},
            {"edits": {"S2": {"excluded": False}, "S1": {"injection_order": 12}}},
            {"edits": {"S2": {"group": "B"}, "missing": {"excluded": True}}},
            {"edits": {"S2": {"group": "B"}, "s2": {"excluded": True}}},
        ):
            status, _, _ = request("/api/samples/save", paths | stale)
            assert status == 400
            assert source.read_bytes() == before

        status, confirmed, _ = request("/api/samples/preview", paths)
        assert status == 200 and confirmed["summary"]["confirmed"]
        assert {
            row["raw_stem"]: (row["sample_role"], row["group"])
            for row in confirmed["samples"]
        } == {"S1": ("sample", "Study"), "S2": ("blank", "Control")}


def test_sample_edits_change_the_folder_not_the_finished_listing(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    for stem in ("A", "B"):
        (raw / f"{stem}.raw").touch()
    paths = {"raw_dir": str(raw)}
    workspace = create_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        code, _, _ = request(
            "/api/analysis/start", {"kind": "samples", "values": paths}
        )
        assert code == 202
        _terminal(workspace.analysis.jobs)
        _, listed, _ = request("/api/analysis")
        original = listed["job"]["result"]
        assert [r["sample_role"] for r in original["samples"]] == ["sample", "sample"]

        code, _, _ = request(
            "/api/samples/save",
            paths | {"edits": {"B": {"sample_role": "qc"}}},
        )
        assert code == 200
        _, current, _ = request("/api/samples/preview", paths)
        assert {r["raw_stem"]: r["sample_role"] for r in current["samples"]} == {
            "A": "sample",
            "B": "qc",
        }
        _, state, _ = request("/api/analysis")
        assert state["job"]["result"] == original
        assert "samples" not in state["results"]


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
