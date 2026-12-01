from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.targeted_cli_fixtures import TARGET, synthetic_batch
from tests.workbench_analysis_fixtures import _terminal
from tests.workbench_http import workbench_client
from xic_workbench.application import create_workspace
from xic_workbench.config_io import write_work
from xic_workbench.jobs import AnalysisJobs


def test_rejected_targeted_start_preserves_saved_draft_and_previous_job(
    tmp_path, monkeypatch
):
    raw = synthetic_batch(
        tmp_path, monkeypatch, {"SampleA": 1000}, configured_dir=tmp_path / "old"
    )
    config_dir = tmp_path / "config"
    workspace = create_workspace(config_dir=config_dir)
    output = tmp_path / "accepted"
    settings = {"data_dir": str(raw), "dll_dir": str(tmp_path / "dll")}
    targets = [{**TARGET, "label": "Submitted"}]
    with workbench_client(workspace) as request:
        status, started, _ = request(
            "/api/analysis/start",
            {
                "kind": "targeted",
                "values": {
                    "settings": settings,
                    "targets": targets,
                    "output_dir": str(output),
                },
            },
        )
        assert status == 202, started
        assert _terminal(workspace.analysis.jobs)["job"]["status"] == "succeeded"
        previous = request("/api/analysis")[1]
        assert [target["label"] for target in previous["job"]["result"]["targets"]] == [
            "Submitted"
        ]
        (artifact,) = previous["results"]["targeted"]["artifacts"]
        assert Path(artifact["path"]).parent.parent == output
        status, workbook, _ = request(artifact["url"])
        assert status == 200
        saved = request("/api/config")[1]
        assert saved["settings"]["data_dir"] == str(raw)
        assert saved["targets"] == targets
        assert saved["targeted_output_dir"] == str(output)
        saved_files = {
            name: (config_dir / name).read_bytes()
            for name in ("workspace.json", "workbench.json")
        }

        rejected_output = tmp_path / "rejected"
        for invalid_key in ("data_dir", "dll_dir", "injection_order_source"):
            draft = {
                "settings": {**settings, invalid_key: str(tmp_path / "missing")},
                "targets": [{**TARGET, "label": "Rejected"}],
                "output_dir": str(rejected_output),
            }
            status, error, _ = request(
                "/api/analysis/start", {"kind": "targeted", "values": draft}
            )
            assert status == 400, error
            assert not rejected_output.exists()
            assert {name: (config_dir / name).read_bytes() for name in saved_files} == (
                saved_files
            )
            assert request("/api/analysis")[1] == previous
            assert request(artifact["url"])[:2] == (200, workbook)

        status, saved_draft, _ = request("/api/targeted/save", draft)
        assert status == 200, saved_draft
        saved = request("/api/config")[1]
        assert saved["settings"]["injection_order_source"] == str(tmp_path / "missing")
        assert saved["targets"] == draft["targets"]
        assert saved["targeted_output_dir"] == str(rejected_output)
        assert not rejected_output.exists()


def test_targeted_dispatch_freezes_inputs_until_completion(tmp_path, monkeypatch):
    """A queued run must not read a later batch or method edit."""

    raw = tmp_path / "raw"
    dll = tmp_path / "dll"
    raw.mkdir()
    dll.mkdir()
    config_dir = tmp_path / "config"
    settings = {
        "data_dir": str(raw),
        "dll_dir": str(dll),
    }
    targets = [
        dict(
            label=label,
            mz=mz,
            expected_rt_min=2,
            cid_nl_loss_da="116.0474",
            role="istd",
            istd_pair="",
        )
        for label, mz in (("A", 250), ("B", 270))
    ]
    submitted = []
    captured = []

    class Service:
        def execute_application(self, request):
            captured.append(request)
            return SimpleNamespace(
                active_output=SimpleNamespace(file_results=[], diagnostics=[]),
                published_paths=(),
            )

    monkeypatch.setattr(
        "xic_extractor.applications.targeted.application."
        "build_canonical_targeted_application_service",
        lambda _: Service(),
    )
    jobs = AnalysisJobs(config_dir)
    monkeypatch.setattr(jobs._executor, "submit", lambda *args: submitted.append(args))
    try:
        write_work(settings, targets, config_dir=config_dir)
        jobs.start("targeted", {"settings": settings, "targets": targets})
        write_work(
            {**settings, "dll_dir": str(raw)},
            [{**target, "expected_rt_min": "8"} for target in targets],
            config_dir=config_dir,
        )
        later_settings = (config_dir / "workspace.json").read_bytes()
        callback, *args = submitted[0]
        callback(*args)
        assert jobs.state()["job"]["status"] == "succeeded"
        assert (config_dir / "workspace.json").read_bytes() == later_settings
        request = captured[0]
        assert request.config.dll_dir == dll
        assert [(t.label, t.expected_rt_min) for t in request.targets] == [
            ("A", 2),
            ("B", 2),
        ]
        run_folder = request.config.output_dir
        assert run_folder.parent == tmp_path / "output"
        assert "_targeted" in run_folder.name
    finally:
        jobs.close()


def _snapshot_workspace(tmp_path, *, order_source=None):
    raw = tmp_path / "raw"
    dll = tmp_path / "dll"
    raw.mkdir()
    dll.mkdir()
    config_dir = tmp_path / "config"
    settings = {
        "data_dir": str(raw),
        "dll_dir": str(dll),
    }
    if order_source is not None:
        settings["injection_order_source"] = str(order_source)
    targets = [
        dict(
            label="Target",
            mz=250,
            expected_rt_min=2,
            cid_nl_loss_da="116.0474",
            role="istd",
            istd_pair="",
        )
    ]
    write_work(settings, targets, config_dir=config_dir)
    return config_dir, settings, targets


@pytest.mark.parametrize("use_confirmed", [False, True])
def test_queued_targeted_metadata_membership_is_frozen(
    tmp_path, monkeypatch, use_confirmed
):
    import csv

    from tests.raw_header_fakes import install_fake_raw_headers
    from xic_extractor.extraction import targeted_inputs
    from xic_extractor.sample_metadata import SAMPLE_METADATA_COLUMNS
    from xic_workbench.config_io import read_settings
    from xic_workbench.samples import sample_annotations_path

    configured_source = tmp_path / "samples.csv"
    order_source = configured_source

    def write_metadata(*, changed):
        with order_source.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=SAMPLE_METADATA_COLUMNS,
                delimiter="\t" if order_source.suffix == ".tsv" else ",",
            )
            writer.writeheader()
            writer.writerows(
                [
                    {
                        "schema_version": "sample_metadata",
                        "sample_name": "A",
                        "raw_stem": "A",
                        "injection_order": "9" if changed else "1",
                        "sample_role": "sample",
                        "excluded": "true" if changed else "false",
                    },
                    {
                        "schema_version": "sample_metadata",
                        "sample_name": "B",
                        "raw_stem": "B",
                        "injection_order": "8" if changed else "2",
                        "sample_role": "blank",
                        "excluded": "false" if changed else "true",
                    },
                ]
            )

    write_metadata(changed=False)
    config_dir, settings, targets = _snapshot_workspace(
        tmp_path, order_source=order_source
    )
    if use_confirmed:
        configured_source.write_bytes(b"stale sequence; use confirmed metadata")
        order_source = sample_annotations_path(config_dir, Path(settings["data_dir"]))
        order_source.parent.mkdir()
        write_metadata(changed=False)
    raw_paths = [tmp_path / "raw" / f"{stem}.raw" for stem in ("A", "B")]
    for path in raw_paths:
        path.write_bytes(b"external RAW test stand-in")
    install_fake_raw_headers(monkeypatch)
    captured = []
    submitted = []

    class Service:
        def execute_application(self, request):
            inputs = targeted_inputs.resolve_targeted_inputs(
                request.config,
                injection_order=None,
            )
            assert request.config.injection_order_source.read_bytes() == original_order
            captured.append((request, inputs.raw_paths, inputs))
            return SimpleNamespace(
                active_output=SimpleNamespace(file_results=[], diagnostics=[]),
                published_paths=(),
            )

    monkeypatch.setattr(
        "xic_extractor.applications.targeted.application."
        "build_canonical_targeted_application_service",
        lambda _: Service(),
    )
    jobs = AnalysisJobs(config_dir)
    monkeypatch.setattr(jobs._executor, "submit", lambda *args: submitted.append(args))
    try:
        jobs.start("targeted", {"settings": settings, "targets": targets})
        original_order = order_source.read_bytes()
        write_metadata(changed=True)
        callback, *args = submitted[0]
        callback(*args)
        assert jobs.state()["job"]["status"] == "succeeded"
        request, selected, inputs = captured[0]
        assert [path.stem for path in selected] == ["A"]
        assert inputs.injections.snapshot_orders() == {"A": 1}
        assert not request.config.injection_order_source.exists()
        assert request.config.injection_order_source != order_source
        assert order_source.read_bytes() != original_order
        assert read_settings(config_dir=config_dir)["injection_order_source"] == str(
            configured_source
        )
    finally:
        jobs.close()


@pytest.mark.parametrize("mutation", ["add", "remove"])
def test_queued_targeted_changed_raw_file_set_requires_resubmission(
    tmp_path, monkeypatch, mutation
):
    config_dir, settings, targets = _snapshot_workspace(tmp_path)
    raw_path = tmp_path / "raw" / "changed.raw"
    if mutation == "remove":
        raw_path.write_bytes(b"original acquisition")
    submitted = []
    monkeypatch.setattr(
        "xic_extractor.applications.targeted.application."
        "build_canonical_targeted_application_service",
        lambda _: (_ for _ in ()).throw(AssertionError("analysis must not start")),
    )
    jobs = AnalysisJobs(config_dir)
    monkeypatch.setattr(jobs._executor, "submit", lambda *args: submitted.append(args))
    try:
        jobs.start("targeted", {"settings": settings, "targets": targets})
        if mutation == "add":
            raw_path.write_bytes(b"new acquisition")
        else:
            raw_path.unlink()
        callback, *args = submitted[0]
        callback(*args)
        state = jobs.state()["job"]
        assert state["status"] == "failed"
        assert "RAW 檔案集合已變更" in state["error"]
        assert "重新提交" in state["error"]
        assert state["available_outputs"] == []
    finally:
        jobs.close()


def test_relative_workbench_config_uses_absolute_temporary_inputs(
    tmp_path, monkeypatch
):
    order_source = tmp_path / "order.csv"
    original = b"Sample_Name,Injection_Order\nTarget,1\n"
    order_source.write_bytes(original)
    _, settings, targets = _snapshot_workspace(tmp_path, order_source=order_source.name)
    monkeypatch.chdir(tmp_path)
    captured = []

    class Service:
        def execute_application(self, request):
            captured.append(request)
            assert request.config.injection_order_source.read_bytes() == original
            return SimpleNamespace(
                active_output=SimpleNamespace(file_results=[], diagnostics=[]),
                published_paths=(),
            )

    monkeypatch.setattr(
        "xic_extractor.applications.targeted.application."
        "build_canonical_targeted_application_service",
        lambda _: Service(),
    )
    jobs = AnalysisJobs(Path("config"))
    try:
        jobs.start("targeted", {"settings": settings, "targets": targets})
        assert _terminal(jobs)["job"]["status"] == "succeeded"
    finally:
        jobs.close()
    request = captured[0]
    frozen_order = request.config.injection_order_source
    assert frozen_order.is_absolute()
    assert not frozen_order.exists()
    assert request.config.output_dir.parent == tmp_path / "output"
