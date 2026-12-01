import os
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from scripts import run_extraction
from tests.targeted_cli_fixtures import TARGET, synthetic_batch
from tests.workbench_analysis_fixtures import _terminal
from tests.workbench_http import workbench_client
from xic_workbench.application import create_workspace
from xic_workbench.config_io import write_work
from xic_workbench.jobs import AnalysisJobs
from xic_workbench.samples import export_samples, read_batch_samples


def test_targeted_cli_uses_the_batch_roster_confirmed_in_workbench(
    tmp_path, monkeypatch
):
    raw = synthetic_batch(tmp_path, monkeypatch, {"A": 1000, "B": 2200, "C": 7300})
    for index, stem in enumerate(("B", "A", "C")):
        os.utime(raw / f"{stem}.raw", (1_800_000_000 + index,) * 2)
    submitted_order = tmp_path / "both.csv"
    submitted_order.write_text(
        "File Name,Sample Type\nA,Sample\nB,Sample\nC,Sample\n", encoding="utf-8"
    )
    config_dir = tmp_path / "config"
    dll_dir = tmp_path / "dll"
    settings = {
        "data_dir": str(raw),
        "dll_dir": str(dll_dir),
        "injection_order_source": str(submitted_order),
    }
    annotated = tmp_path / "annotated.tsv"
    export_samples(
        [
            {
                "sample_name": sample,
                "raw_stem": sample,
                "sample_role": "sample",
                "group": "Study",
                "excluded": sample == "C",
                "exclusion_reason": "carryover" if sample == "C" else "",
            }
            for sample in ("A", "B", "C")
        ],
        annotated,
    )
    read_batch_samples(
        config_dir,
        raw,
        dll_dir=dll_dir,
        sequence_source=annotated,
        import_sequence=True,
    )

    def results(path):
        with closing(load_workbook(path, read_only=True, data_only=True)) as workbook:
            header, *rows = workbook["XIC Results"].values
            records = [dict(zip(header, cells, strict=True)) for cells in rows]
            return {row["SampleName"]: row for row in records}

    workspace = create_workspace(config_dir=config_dir)
    from xic_extractor.extraction import target_extraction, targeted_inputs

    resolve = targeted_inputs.read_analysis_set
    resolutions = []

    def track_resolution(*args, **kwargs):
        result = resolve(*args, **kwargs)
        resolutions.append(result)
        return result

    monkeypatch.setattr(targeted_inputs, "read_analysis_set", track_resolution)
    monkeypatch.setattr("xic_workbench.samples.read_analysis_set", track_resolution)
    acquire_raw = target_extraction.open_raw
    acquired = []

    def acquire_after_summary(path, *args, **kwargs):
        if not acquired:
            job = workspace.analysis.jobs.state()["job"]
            assert job["stage"] == "Targeted 分析與結果發布"
            assert job["sample_summary"]["unopened_context"] == ["C.raw"]
            excluded = raw / "C.raw"
            excluded.write_bytes(b"changed while acquiring the admitted files")
            os.utime(excluded, (1_800_000_002,) * 2)
        acquired.append(path.stem)
        return acquire_raw(path, *args, **kwargs)

    monkeypatch.setattr(target_extraction, "open_raw", acquire_after_summary)
    with workbench_client(workspace) as request:
        status, started, _ = request(
            "/api/analysis/start",
            {
                "kind": "targeted",
                "values": {"settings": settings, "targets": [TARGET]},
            },
        )
        assert status == 202, started
        job = _terminal(workspace.analysis.jobs)["job"]
        assert job["status"] == "succeeded", job
        (workbench_path,) = job["result"]["published_paths"]
        status, completed, _ = request("/api/analysis")
        assert status == 200
        summary = completed["results"]["targeted"]
        assert summary["total_files"] == 2
        assert summary["target_count"] == 1
        assert summary["istd_warnings"] == []
        assert "targets" not in summary
        assert "diagnostics_count" not in summary
        assert job["sample_summary"] == summary["sample_summary"]
        assert job["sample_summary"]["raw_count"] == 3
        assert job["sample_summary"]["unopened_context"] == ["C.raw"]
        assert job["sample_summary"]["chronology_pending"] is False
        assert "sequence_source" not in job["sample_summary"]
    assert len(resolutions) == 1
    assert acquired == ["A", "B"]
    workbench = results(workbench_path)
    assert list(workbench) == ["B", "A"]
    assert workbench["B"]["Area"] == pytest.approx(
        workbench["A"]["Area"] * 2.2, rel=0.01
    )
    assert (workbench["A"]["Group"], workbench["A"]["Counted Detection"]) == (
        "Study",
        "TRUE",
    )

    cli = ["--base-dir", str(tmp_path)]
    assert run_extraction.main(cli) == 0
    (cli_path,) = (tmp_path / "output").glob("*.xlsx")
    assert list(results(cli_path)) == ["B", "A"]
    assert results(cli_path) == workbench
    assert len(resolutions) == 2
    cli_path.rename(tmp_path / "confirmed.xlsx")

    assert (
        run_extraction.main([*cli, "--injection-order-source", str(submitted_order)])
        == 0
    )
    (override_path,) = (tmp_path / "output").glob("*.xlsx")
    override = results(override_path)
    assert list(override) == ["B", "A", "C"]
    assert override["A"]["Area"] == workbench["A"]["Area"]
    assert override["B"]["Area"] == workbench["B"]["Area"]
    assert override["C"]["Area"] == pytest.approx(override["A"]["Area"] * 7.3, rel=0.01)
    assert len(resolutions) == 3
    assert acquired == ["A", "B", "A", "B", "A", "B", "C"]


def test_rejected_targeted_start_preserves_saved_draft_and_previous_job(
    tmp_path, monkeypatch
):
    config = tmp_path / "config"
    raw = synthetic_batch(tmp_path, monkeypatch, {"A": 1000})
    workspace = create_workspace(config_dir=config)
    settings = {"data_dir": str(raw), "dll_dir": str(tmp_path / "dll")}
    valid = {
        "settings": settings,
        "targets": [TARGET],
        "output_dir": str(tmp_path / "accepted"),
    }

    def saved_files():
        return [
            (config / name).read_bytes()
            for name in ("workspace.json", "workbench.json")
        ]

    with workbench_client(workspace) as request:

        def start(draft):
            return request(
                "/api/analysis/start", {"kind": "targeted", "values": draft}
            )[0]

        assert start(valid) == 202
        assert _terminal(workspace.analysis.jobs)["job"]["status"] == "succeeded"
        previous = request("/api/analysis")[1]
        (artifact,) = previous["results"]["targeted"]["artifacts"]
        saved = saved_files()

        rejected = tmp_path / "rejected"
        draft = {
            "output_dir": str(rejected),
            "targets": [{**TARGET, "label": "Rejected"}],
        }
        for key in ("data_dir", "dll_dir", "injection_order_source"):
            draft["settings"] = {**settings, key: str(tmp_path / "missing")}
            assert start(draft) == 400
            assert saved_files() == saved
            assert not rejected.exists()
        assert request("/api/analysis")[1] == previous
        assert request(artifact["url"])[0] == 200

        assert request("/api/targeted/save", draft)[0] == 200
        config_state = request("/api/config")[1]
        assert config_state["settings"]["injection_order_source"] == str(
            tmp_path / "missing"
        )
        assert config_state["targets"] == draft["targets"]
        assert config_state["targeted_output_dir"] == str(rejected)
        assert not rejected.exists()


def test_targeted_start_runs_a_draft_without_saving_it_for_cli(tmp_path, monkeypatch):
    raw = synthetic_batch(tmp_path, monkeypatch, {"A": 1000})
    config_dir = tmp_path / "config"
    saved_sequence = tmp_path / "saved.csv"
    saved_sequence.write_text("File Name,Group\nA,Saved group\n", encoding="utf-8")
    write_work(
        {"injection_order_source": str(saved_sequence)}, [TARGET], config_dir=config_dir
    )
    other_raw, dll_dir = tmp_path / "one-off-raw", tmp_path / "other-dll"
    other_raw.mkdir()
    dll_dir.mkdir()
    (other_raw / "A.raw").write_bytes(b"one-off acquisition")
    sequence = tmp_path / "one-off.csv"
    sequence.write_text("File Name,Group\nA,Draft group\n", encoding="utf-8")
    output = tmp_path / "one-off-output"
    payload = {
        "targets": [{**TARGET, "label": "Draft target"}],
        "settings": {
            "data_dir": str(other_raw),
            "dll_dir": str(dll_dir),
            "injection_order_source": str(sequence),
        },
        "output_dir": str(output),
    }
    workspace = create_workspace(config_dir=config_dir)
    with workbench_client(workspace) as request:
        status, reply, _ = request(
            "/api/analysis/start", {"kind": "targeted", "values": payload}
        )
        assert status == 202, reply
        job = _terminal(workspace.analysis.jobs)["job"]
        assert job["status"] == "succeeded", job
        (published,) = job["result"]["published_paths"]
        restored = request("/api/config")[1]
        assert restored["targets"] == [TARGET]
        assert restored["settings"] == {
            "data_dir": str(raw),
            "dll_dir": str(dll_dir),
            "injection_order_source": str(saved_sequence),
        }
        assert restored["targeted_output_dir"] == str(output)

    def facts(path):
        with closing(load_workbook(path, read_only=True, data_only=True)) as book:
            columns, cells = book["XIC Results"].values
            row = dict(zip(columns, cells, strict=True))
            metadata = {key: value for key, _, value in book["Run Metadata"].values}
            assert row["Area"] > 0
            return row["Target"], row["Group"], metadata["raw_dir"]

    assert facts(published) == ("Draft target", "Draft group", str(other_raw))
    assert run_extraction.main(["--base-dir", str(tmp_path)]) == 0
    (cli_workbook,) = (tmp_path / "output").glob("*.xlsx")
    assert facts(cli_workbook) == (TARGET["label"], "Saved group", str(raw))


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
    from xic_extractor.applications.targeted.production_workflow import (
        snapshot_targeted_production_inputs,
    )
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
            inputs = snapshot_targeted_production_inputs(request).resolved_inputs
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
        "xic_extractor.extractor.acquire",
        lambda *args, **kwargs: pytest.fail("acquisition must not start"),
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
