"""Complete method routes with production stage owners and synthetic RAW I/O."""

import csv
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from tests.analysis_set_fixtures import header
from tests.untargeted_full_flow_fixtures import (
    FULL_FLOW_EXECUTION,
    install_full_flow_raws,
)
from tests.workbench_analysis_fixtures import _terminal
from tests.workbench_http import workbench_client
from xic_extractor.applications.untargeted.full_analysis import (
    FullAnalysisRequest,
    UntargetedAnalysis,
)
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.discovery.ion_group_pipeline import run_ion_group_discovery
from xic_extractor.discovery.store import (
    DISCOVERY_ARTIFACT_NAME,
    open_discovery,
    read_discovery_batch,
)
from xic_extractor.presets import load_preset
from xic_extractor.presets.ion_group import resolve_ion_group
from xic_extractor.presets.models import PresetTag
from xic_extractor.samples.metadata import SampleMetadata, load_sample_metadata
from xic_workbench.application import create_workspace
from xic_workbench.jobs import parse_untargeted_request
from xic_workbench.methods import method_details


def test_complete_cid_nl_matches_workbench_intake_with_sample_values(
    tmp_path, monkeypatch
):
    from xic_extractor.matrix_curation.export import prepare_matrix_curation
    from xic_extractor.matrix_curation.source import locate_curation_source
    from xic_workbench.matrix_curation import prepare_curation_export
    from xic_workbench.samples import save_batch_samples

    _raws, opened = install_full_flow_raws(monkeypatch, tmp_path)
    preset = load_preset("dna_dr")
    samples = (
        SampleMetadata(
            "first", "first", injection_order=1, sample_role="qc", group="control"
        ),
        SampleMetadata(
            "second", "second", injection_order=2, sample_role="sample", group="case"
        ),
    )
    request = FullAnalysisRequest(
        preset="dna_dr",
        preset_snapshot=preset,
        tuning_overrides={},
        raw_dir=tmp_path,
        dll_dir=tmp_path,
        output_dir=tmp_path / "direct",
        execution_profile=ExecutionProfile(
            parallel_workers=1, alignment_workers=1, backend="thread"
        ),
        sample_metadata=samples,
    )
    direct = UntargetedAnalysis(
        request, progress=lambda *_: None, should_cancel=lambda: False
    ).execute()
    assert direct["modules"] == {"alignment": "completed", "backfill": "enabled"}
    assert "samples" not in direct
    assert Path(direct["matrix_tsv"]).is_file()
    assert [
        (s.raw_stem, s.sample_role, s.group)
        for s in load_sample_metadata(request.output_dir / "sample_metadata.tsv")
    ] == [("first", "qc", "control"), ("second", "sample", "case")]
    assert (
        {
            "sample_metadata.tsv",
            "discovery.sqlite",
            "alignment_matrix.tsv",
            "alignment_explanation.sqlite",
        }
        == {Path(path).name for path in direct["published_paths"]}
        == {p.name for p in request.output_dir.iterdir()}
    )
    with Path(direct["matrix_tsv"]).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    assert len(rows) == 1
    assert float(rows[0]["first"]) > 0
    assert float(rows[0]["second"]) == pytest.approx(
        2 * float(rows[0]["first"]), rel=1e-5
    )
    intake = replace(
        parse_untargeted_request(
            {
                "preset": "dna_dr",
                "raw_dir": str(tmp_path),
                "dll_dir": str(tmp_path),
                "output_dir": str(tmp_path / "workbench-intake"),
                "samples": [asdict(s) for s in samples],
            }
        ),
        execution_profile=request.execution_profile,
    )
    workbench = UntargetedAnalysis(
        intake, progress=lambda *_: None, should_cancel=lambda: False
    ).execute()
    assert (
        Path(workbench["matrix_tsv"]).read_bytes()
        == Path(direct["matrix_tsv"]).read_bytes()
    )
    assert workbench["modules"] == direct["modules"]

    config = tmp_path / "config"
    edited = (
        replace(samples[0], sample_role="sample", group="edited"),
        replace(samples[1], sample_role="qc", group="edited"),
    )
    save_batch_samples(config, tmp_path, [asdict(sample) for sample in edited])
    curated_path = tmp_path / "curated"
    evaluation = prepare_matrix_curation(
        source=locate_curation_source(intake.output_dir),
        sample_metadata=edited,
        sample_source="curation overrides",
        steps={"group_presence": {}},
    )
    prepare_curation_export(evaluation, str(curated_path))()
    assert load_sample_metadata(curated_path / "sample_metadata.tsv") == edited

    recorded_groups = {"first": "control", "second": "case"}
    with workbench_client(create_workspace(config_dir=config)) as review:
        status, page, _ = review("/api/open", {"source": str(intake.output_dir)})
        assert status == 200, page
        assert {
            s["label"]: s.get("group") for s in page["all_samples"]
        } == recorded_groups
        status, curated, _ = review("/api/open", {"source": str(curated_path)})
        assert status == 200, curated
        assert curated["curation"]["path"] == str(curated_path)
        assert {
            s["label"]: s.get("group") for s in curated["all_samples"]
        } == recorded_groups
        (intake.output_dir / "sample_metadata.tsv").write_text(
            "File Name\tSample Type\tGroup\nfirst\tSample\tunbound\n",
            encoding="utf-8",
        )
        status, legacy, _ = review("/api/open", {"source": str(intake.output_dir)})
        assert status == 200, legacy
        assert {s["label"]: s.get("group") for s in legacy["all_samples"]} == {
            "first": "edited",
            "second": "edited",
        }
    assert all(handle.disposed for handles in opened.values() for handle in handles)


def test_complete_cid_nl_aligns_the_resolved_acquisitions(tmp_path, monkeypatch):
    from xic_extractor.applications.untargeted import application
    from xic_extractor.samples.injection_timeline import PreviousInjection

    raw_dir = tmp_path / "raw"
    sample_stems = ("first", "second", "third", "fourth")
    paths, _opened = install_full_flow_raws(
        monkeypatch, raw_dir, sample_stems=sample_stems
    )
    first, second, third, fourth = paths
    blank = raw_dir / "Blank.raw"
    blank.touch()
    duplicate = raw_dir / "copies" / first.name
    duplicate.parent.mkdir()
    duplicate.write_bytes(first.read_bytes())
    facts = {
        first: (27, "sample", "header A", "study.meth"),
        duplicate: (27, "sample", "header A", "study.meth"),
        second: (0, "sample", "header B", "study.meth"),
        blank: (11, "blank", "wash", "wash.meth"),
        third: (38, "sample", "header C", "study.meth"),
        fourth: (49, "sample", "header D", "study.meth"),
    }
    read_paths = []

    def read_header(path, _dll, _locate):
        read_paths.append(path)
        minute, role, name, method = facts[path]
        return replace(header(str(path), minute), instrument_method=method), role, name

    monkeypatch.setattr("xic_extractor.raw.sequence._analysis_header", read_header)
    monkeypatch.setattr(
        "xic_extractor.applications.untargeted.application.read_raw_injection_header",
        lambda path, _dll: header(str(path), facts[path][0]),
    )
    execute_plan = application.execute_untargeted_plan
    plans = []

    def record_inputs(plan, **kwargs):
        plans.append(plan.context)
        return execute_plan(plan, **kwargs)

    monkeypatch.setattr(application, "execute_untargeted_plan", record_inputs)
    output_dir = tmp_path / "out"
    run = UntargetedAnalysis(
        FullAnalysisRequest(
            preset="dna_dr",
            tuning_overrides={},
            raw_dir=raw_dir,
            dll_dir=raw_dir,
            output_dir=output_dir,
            execution_profile=FULL_FLOW_EXECUTION,
            sample_metadata=(
                SampleMetadata(
                    "annotation only",
                    "FIRST",
                    injection_order=99,
                    sample_role="qc",
                    batch_id="manual",
                    group="control",
                ),
                SampleMetadata("third", "third", batch_id="manual"),
            ),
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    )

    result = run.execute()

    assert sorted(read_paths) == sorted(facts)
    roster = load_sample_metadata(output_dir / "sample_metadata.tsv")
    assert [(s.raw_stem, s.injection_order) for s in roster] == [
        ("second", 1),
        ("Blank", 2),
        ("first", 3),
        ("third", 4),
        ("fourth", 5),
    ]
    assert read_discovery_batch(Path(result["discovery"])).raw_files == {
        path.stem: path for path in paths
    }
    by_batch = {plan.samples[0].batch_id: plan for plan in plans}
    assert {batch: plan.samples for batch, plan in by_batch.items()} == {
        "manual": (roster[2], roster[3]),
        "raw": (roster[0], roster[4]),
    }
    assert (roster[2].sample_name, roster[2].sample_role, roster[2].group) == (
        "header A",
        "qc",
        "control",
    )
    assert by_batch["manual"].rt_frame.injections.previous(
        "first"
    ) == PreviousInjection("wash.meth", 6)
    assert by_batch["raw"].rt_frame.injections.previous("second") is None
    with Path(result["matrix_tsv"]).open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        assert reader.fieldnames[-4:] == ["second", "first", "third", "fourth"]
        rows = list(reader)
    areas = {
        stem: [float(row[stem]) for row in rows if row[stem]] for stem in sample_stems
    }
    assert areas["first"][0] > 0
    for index, stem in enumerate(sample_stems, start=1):
        assert areas[stem] == pytest.approx([index * areas["first"][0]], rel=1e-5)


@pytest.mark.parametrize("preset", ["pt_pattern", "pt_pattern_cid_nl_dr"])
def test_groups_keep_local_candidates_and_align_only_matching_ions(
    tmp_path, monkeypatch, preset
):
    install_full_flow_raws(monkeypatch, tmp_path, delta_mass=True)
    run = UntargetedAnalysis(
        FullAnalysisRequest(
            preset=preset,
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=tmp_path / "result",
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    )
    result = run.execute()
    batch = read_discovery_batch(run.output_dir / DISCOVERY_ARTIFACT_NAME)
    assert [batch.samples[s].raw_file.name for s in batch.sample_order] == [
        "first.raw",
        "second.raw",
    ]
    with Path(result["ion_group"]["candidates_csv"]).open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        candidates = list(csv.DictReader(handle))
    assert [(r["sample"], float(r["mz"])) for r in candidates] == [
        ("first", 300),
        ("second", 600),
    ]
    assert float(candidates[1]["height"]) == pytest.approx(
        2 * float(candidates[0]["height"]), rel=1e-5
    )
    if preset.endswith("cid_nl_dr"):
        assert {r["nl_status"] for r in candidates} == {"supported"}
        replay = run_ion_group_discovery(
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=tmp_path / "replay",
            strategy=resolve_ion_group(preset),
        )
        assert (
            replay.candidates_csv.read_bytes()
            == Path(result["ion_group"]["candidates_csv"]).read_bytes()
        )
    else:
        assert {r["nl_status"] for r in candidates} == {""}
    assert result["modules"] == {"alignment": "completed", "backfill": "enabled"}
    assert len(Path(result["matrix_tsv"]).read_text().splitlines()) == 1


@pytest.mark.parametrize(
    "observed_loss_da, answer", [(132.0423, "supported"), (116.0474, "no_match")]
)
def test_composite_searches_the_neutral_loss_its_method_names(
    tmp_path, monkeypatch, observed_loss_da, answer
):
    install_full_flow_raws(
        monkeypatch,
        tmp_path,
        delta_mass=True,
        delta_mass_neutral_loss_da=observed_loss_da,
    )
    builtin = load_preset("pt_pattern_cid_nl_dr")
    method = replace(
        builtin,
        tags=(
            *(tag for tag in builtin.tags if tag.strategy == "delta_mass"),
            PresetTag(strategy="neutral_loss", name="ribose", value=132.0423),
        ),
    )
    run = UntargetedAnalysis(
        FullAnalysisRequest(
            preset="edited",
            preset_snapshot=method,
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=tmp_path / "result",
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    )
    result = run.execute()
    with Path(result["ion_group"]["candidates_csv"]).open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        candidates = list(csv.DictReader(handle))
    assert [(r["sample"], r["nl_status"]) for r in candidates] == [
        ("first", answer),
        ("second", answer),
    ]
    with open_discovery(run.output_dir / DISCOVERY_ARTIFACT_NAME) as db:
        (recorded,) = db.execute("SELECT method FROM delta_mass_run").fetchone()
    assert json.loads(recorded)["neutral_loss"] == {
        "tag": "ribose",
        "neutral_loss_da": 132.0423,
    }


@pytest.mark.parametrize("delta_mass", [False, True])
def test_a_result_names_the_conditions_its_samples_have_no_scans_for(
    tmp_path, monkeypatch, delta_mass
):
    install_full_flow_raws(monkeypatch, tmp_path, delta_mass=delta_mass)
    base = load_preset("pt_pattern_cid_nl_dr" if delta_mass else "dna_dr")

    def missing_sources(source):
        overrides = {**base.discovery_overrides, "nl_activation": source}
        run = UntargetedAnalysis(
            FullAnalysisRequest(
                preset="edited",
                preset_snapshot=replace(base, discovery_overrides=overrides),
                tuning_overrides={},
                raw_dir=tmp_path,
                dll_dir=tmp_path,
                output_dir=tmp_path / source,
                execution_profile=FULL_FLOW_EXECUTION,
            ),
            progress=lambda *_: None,
            should_cancel=lambda: False,
        )
        return run.execute()["missing_sources"]

    assert missing_sources("any") == []
    assert missing_sources("HCD") == [
        {"condition": "NL", "source": "HCD", "samples": 2, "total": 2}
    ]


@pytest.mark.parametrize("preset", ["pt_pattern", "pt_pattern_cid_nl_dr"])
def test_untargeted_start_keeps_the_draft_method_in_run_evidence(
    tmp_path, monkeypatch, preset
):
    raw_dir = tmp_path / "raw"
    install_full_flow_raws(monkeypatch, raw_dir, delta_mass=True)
    config_dir = tmp_path / "config"
    current = config_dir / "current_discovery_method.toml"
    saved_draft = method_details(preset)["draft"]
    run_draft = {
        **saved_draft,
        "name": "One-off Delta Mass",
        "overrides": {
            **saved_draft["overrides"],
            "mz_tolerance_ppm": 8.5,
        },
    }
    saved = {
        "preset": str(current),
        "preset_snapshot": saved_draft,
        "targets_csv": str(tmp_path / "previously-saved.csv"),
        "raw_dir": str(raw_dir),
        "dll_dir": str(tmp_path),
        "output_dir": str(tmp_path / "saved-output"),
    }
    output = tmp_path / "one-off-output"
    dll_dir = tmp_path / "one-off-dll"
    dll_dir.mkdir()
    workspace = create_workspace(config_dir=config_dir)
    with workbench_client(workspace) as request:
        assert request("/api/untargeted/save", saved)[0] == 200
        before = request("/api/config")[1]["untargeted"]
        original_method = current.read_bytes()
        moved = str(tmp_path / "moved.csv")
        status, preview, _ = request(
            "/api/istd", {"preset_snapshot": run_draft, "path": moved}
        )
        assert status == 200
        assert preview == {"message": "此方法不使用 ISTD 清單。"}
        status, started, _ = request(
            "/api/analysis/start",
            {
                "kind": "untargeted",
                "values": {
                    **saved,
                    "preset_snapshot": run_draft,
                    "targets_csv": moved,
                    "dll_dir": str(dll_dir),
                    "output_dir": str(output),
                },
            },
        )
        assert status == 202, started
        job = _terminal(workspace.analysis.jobs)["job"]
        assert job["status"] == "succeeded", job
        assert request("/api/config")[1]["untargeted"] == {
            **before,
            "dll_dir": str(dll_dir),
            "output_dir": str(output),
        }
        assert current.read_bytes() == original_method

    run_dir = Path(job["result"]["output_dir"])
    assert run_dir.parent == output
    assert not (run_dir / ".run_inputs").exists()
    with open_discovery(run_dir / DISCOVERY_ARTIFACT_NAME) as db:
        (method_json,) = db.execute("SELECT method FROM delta_mass_run").fetchone()
    assert json.loads(method_json)["mz_tolerance_ppm"] == 8.5
    assert job["result"]["ion_group"]["candidate_count"] == 2


@pytest.mark.parametrize("preset", ["pt_pattern", "pt_pattern_cid_nl_dr"])
def test_a_delta_mass_matrix_is_reviewed_but_not_curated(tmp_path, monkeypatch, preset):
    install_full_flow_raws(monkeypatch, tmp_path, delta_mass=True, shared_group=True)
    groups = {"first": "control", "second": "case"}
    run = UntargetedAnalysis(
        FullAnalysisRequest(
            preset=preset,
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=tmp_path / "result",
            sample_metadata=tuple(
                SampleMetadata(
                    stem, stem, injection_order=order, sample_role="sample", group=group
                )
                for order, (stem, group) in enumerate(groups.items(), start=1)
            ),
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    )
    evidence = run.execute()["evidence"]
    with workbench_client(create_workspace(config_dir=tmp_path / "config")) as request:
        status, page, _ = request("/api/open", {"source": str(evidence.report_path)})
        assert status == 200, page
        assert page["overview"]["matrix_count"] == 1
        assert {s["label"]: s.get("group") for s in page["all_samples"]} == groups
        assert not page["curatable"]
        status, refused, _ = request(
            "/api/matrix-curation/source", {"source_dir": str(run.output_dir)}
        )
        assert status == 400
        assert "Delta Mass" in refused["error"]


@pytest.mark.parametrize("stage", ["before_start", "after_discovery"])
def test_cancel_preserves_previous_matrix(tmp_path, monkeypatch, stage):
    install_full_flow_raws(monkeypatch, tmp_path)
    output = tmp_path / "result"
    output.mkdir()
    previous = output / "alignment_matrix.tsv"
    previous.write_bytes(b"previous completed matrix")
    cancelled = []

    def progress(_done, _total, message):
        if message.startswith("Discovery 完成"):
            cancelled.append(True)

    run = UntargetedAnalysis(
        FullAnalysisRequest(
            preset="dna_dr",
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=output,
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=progress,
        should_cancel=lambda: stage == "before_start" or bool(cancelled),
    )
    with pytest.raises(InterruptedError):
        run.execute()
    assert not list(output.glob(".ms1-*"))
    assert previous.read_bytes() == b"previous completed matrix"
    assert previous not in [path for _label, path in run.available_outputs]
    assert any(
        path.name == DISCOVERY_ARTIFACT_NAME for _label, path in run.available_outputs
    ) == (stage == "after_discovery")


@pytest.mark.parametrize("outcome", ["cancel", "failure"])
def test_diagnostic_interruption_does_not_publish_completion(
    tmp_path, monkeypatch, outcome
):
    from xic_extractor.discovery import ion_group_pipeline

    install_full_flow_raws(monkeypatch, tmp_path, delta_mass=True)
    open_raw = ion_group_pipeline.open_raw
    cancelled = []

    def reader(path, *args, **kwargs):
        if outcome == "failure" and path.stem == "second":
            raise OSError("synthetic RAW read failure")
        return open_raw(path, *args, **kwargs)

    def progress(done, _total, message):
        if (
            outcome == "cancel"
            and done == 1
            and message.startswith("Delta Mass Discovery:")
        ):
            cancelled.append(True)

    monkeypatch.setattr(ion_group_pipeline, "open_raw", reader)
    run = UntargetedAnalysis(
        FullAnalysisRequest(
            preset="pt_pattern_cid_nl_dr",
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=tmp_path / "result",
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=progress,
        should_cancel=lambda: bool(cancelled),
    )
    with pytest.raises(InterruptedError if outcome == "cancel" else OSError):
        run.execute()
    assert not (run.output_dir / "delta_mass_candidates.csv").exists()
    assert not list(run.output_dir.glob("alignment*"))
    assert not any(
        path.name == DISCOVERY_ARTIFACT_NAME for _label, path in run.available_outputs
    )


def test_quantifier_changes_only_the_integrated_member(tmp_path, monkeypatch):
    from xic_extractor.alignment_explanation.reader import read_review_curves
    from xic_extractor.alignment_explanation.storage import open_readonly

    install_full_flow_raws(
        monkeypatch,
        tmp_path,
        delta_mass=True,
        shared_group=True,
        sample_stems=("first", "second", "absent", "wrong_ratio", "shifted", "no_base"),
        missing_base=("no_base",),
        companion_variants={
            "absent": (0.0, 0.0),
            "wrong_ratio": (0.95, 0.0),
            "shifted": (0.25, 0.05),
        },
    )
    preset = load_preset("pt_pattern")

    def run(label):
        snapshot = replace(
            preset,
            discovery_overrides={**preset.discovery_overrides, "quantifier": label},
        )
        directory = tmp_path / label
        result = UntargetedAnalysis(
            FullAnalysisRequest(
                preset="pt_pattern",
                preset_snapshot=snapshot,
                tuning_overrides={},
                raw_dir=tmp_path,
                dll_dir=tmp_path,
                output_dir=directory,
                execution_profile=FULL_FLOW_EXECUTION,
            ),
            progress=lambda *_: None,
            should_cancel=lambda: False,
        ).execute()
        report = directory / "alignment_explanation.sqlite"
        with open_readonly(report) as db:
            [(feature,)] = db.execute(
                "SELECT feature_id FROM groups WHERE disposition='established'"
            )
            values = dict(
                db.execute(
                    "SELECT sample_stem,value FROM cells c "
                    "JOIN samples s ON c.sample=s.id "
                    "JOIN groups g ON c.group_id=g.id WHERE g.feature_id=?",
                    (feature,),
                )
            )
        curves = read_review_curves(report, feature_id=feature)
        first = [loc for loc in curves.locations if loc.sample_stem == "first"]
        assert {loc.member_label for loc in first} == {
            "base",
            "plus_1",
            "plus_2",
            "plus_4",
        }
        assert [loc.member_label for loc in first if loc.integration_span] == (
            [] if label == "none" else ["base" if label == "reference" else label]
        )
        assert all(loc.curve is not None for loc in first)
        from xic_workbench.review_curves import review_curve_bundle

        bundle, _ = review_curve_bundle(
            report,
            curves,
            key=feature,
            sample_ids=[first[0].sample_key],
            raw_dir=None,
            dll_dir=None,
        )
        traces = bundle.transitions[0].traces
        assert len(traces) == 4
        assert len({trace.quality_flags["group_apex_rt"] for trace in traces}) == 1
        assert [
            trace.quality_flags["ion_member"] for trace in traces if trace.integration
        ] == [loc.member_label for loc in first if loc.integration_span]
        heights = {loc.member_label: max(loc.curve[1]) for loc in first}
        assert heights["plus_4"] == pytest.approx(0.25 * heights["base"])
        return Path(result["ion_group"]["candidates_csv"]).read_bytes(), values

    original, reference = run("reference")
    assert all(reference[sample] > 0 for sample in ("first", "second", "absent"))
    assert reference["no_base"] is None
    assert reference["wrong_ratio"] is None
    assert reference["shifted"] is None
    candidates, heavy = run("plus_4")
    assert original == candidates
    assert heavy["no_base"] == pytest.approx(heavy["second"], rel=1e-5)
    assert all(heavy[sample] is None for sample in ("absent", "wrong_ratio", "shifted"))
    for sample in ("first", "second"):
        assert heavy[sample] == pytest.approx(0.25 * reference[sample], rel=1e-5)
    candidates, disabled = run("none")
    assert candidates == original
    assert set(disabled.values()) == {None}


def test_backfill_judges_coelution_as_discovery_does(tmp_path, monkeypatch):
    """Discovery judges each shape with its base present; Backfill without it.

    Equal Gaussians of width w, d apart, overlap by exp(-(d / 2w)**2): 0.88, 0.60
    and 0.96 here. The last still fails, as its apexes lie more than half the 6.6 s
    smoothing window apart.
    """
    from xic_extractor.alignment_explanation.storage import open_readonly

    seconds = {"near": (1.5, 2.1), "late": (3.0, 2.1), "broad_late": (4.0, 10.0)}
    accepted = {"near"}
    stems = [f"{shape}{end}" for shape in seconds for end in ("", "_no_base")]
    shapes = {stem: seconds[stem.removesuffix("_no_base")] for stem in stems}
    install_full_flow_raws(
        monkeypatch,
        tmp_path,
        delta_mass=True,
        shared_group=True,
        sample_stems=("first", "second", *stems),
        missing_base=tuple(stem for stem in stems if stem.endswith("_no_base")),
        companion_variants={s: (0.25, late / 60) for s, (late, _) in shapes.items()},
        peak_widths_min={s: width / 60 for s, (_, width) in shapes.items()},
    )
    preset = load_preset("pt_pattern")
    output = tmp_path / "result"
    UntargetedAnalysis(
        FullAnalysisRequest(
            preset="pt_pattern",
            preset_snapshot=replace(
                preset,
                discovery_overrides={
                    **preset.discovery_overrides,
                    "quantifier": "plus_4",
                },
            ),
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=output,
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    ).execute()
    with open_readonly(output / "alignment_explanation.sqlite") as db:
        states = dict(
            db.execute(
                "SELECT s.sample_stem,c.state FROM cells c "
                "JOIN samples s ON c.sample=s.id "
                "JOIN groups g ON c.group_id=g.id "
                "WHERE g.disposition='established' AND c.value IS NOT NULL"
            )
        )
    assert states == {
        **dict.fromkeys(("first", "second", *accepted), "detected"),
        **{f"{shape}_no_base": "backfilled" for shape in accepted},
    }


def test_single_member_can_be_reviewed_without_quantification(tmp_path, monkeypatch):
    from xic_extractor.alignment_explanation.reader import read_review_curves
    from xic_extractor.alignment_explanation.storage import open_readonly

    install_full_flow_raws(monkeypatch, tmp_path)
    output = tmp_path / "result"
    UntargetedAnalysis(
        FullAnalysisRequest(
            preset="dna_dr",
            tuning_overrides={"quantifier": "none"},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=output,
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    ).execute()
    with open_readonly(output / "alignment_explanation.sqlite") as db:
        assert db.execute("SELECT count(*),count(value) FROM cells").fetchone() == (
            2,
            0,
        )
        assert db.execute("SELECT count(*) FROM cell_peaks").fetchone() == (2,)

        [(feature,)] = db.execute(
            "SELECT feature_id FROM groups WHERE disposition='established'"
        )
    curves = read_review_curves(
        output / "alignment_explanation.sqlite", feature_id=feature
    )
    assert len(curves.locations) == 2
    for location in curves.locations:
        assert location.member_label is None
        assert location.curve is not None
        assert location.integration_span is None


@pytest.fixture
def shared_triples(monkeypatch):
    """A method whose two groups measure the same A and B peaks and differ in C."""
    from xic_extractor.configuration.specificity import (
        EVIDENCE_METHODS,
        EvidenceMethod,
        IonGroupDefinition,
    )
    from xic_extractor.discovery.ion_group_pipeline import GROUP_DETECTORS
    from xic_extractor.discovery.ion_groups import ElutingIonGroup

    def triples(scans, settings):
        i = max(range(len(scans)), key=lambda i: scans[i].intensities[0])
        scan = scans[i]
        roles = ("A", "B", "C") if scan.masses[0] == 300.0 else ("B", "C")
        for k in (len(roles) - 1, len(roles)):
            if k >= len(scan.masses):
                continue
            peaks = tuple((i, j) for j in (*range(len(roles) - 1), k))
            yield ElutingIonGroup(
                1,
                float(scan.masses[0]),
                scan.rt,
                0,
                len(scans),
                len(scans),
                float(scan.intensities[0]),
                frozenset(peaks),
                peaks,
                (1.0,) * len(roles),
                labels=roles,
            )

    def support(measured):
        return ("B",) if {"B", "C"} <= {m.label for m in measured} else ()

    monkeypatch.setitem(
        EVIDENCE_METHODS,
        "triple",
        EvidenceMethod(
            "Triple",
            "r",
            subject="ion_group",
            members=IonGroupDefinition(("A", "B", "C"), "A"),
            member_rule=support,
        ),
    )
    monkeypatch.setitem(GROUP_DETECTORS, "triple", triples)
    return replace(
        load_preset("pt_pattern"),
        combine_mode="single",
        tags=(PresetTag("triple", "triple", pattern_id="triple"),),
        discovery_overrides={"quantifier": "C"},
    )


def test_shared_ion_triples_keep_their_own_evidence_quantification_and_review(
    tmp_path, monkeypatch, shared_triples
):
    from xic_extractor.alignment_explanation.reader import read_review_curves
    from xic_extractor.alignment_explanation.storage import open_readonly
    from xic_workbench.review_curves import review_curve_bundle

    install_full_flow_raws(
        monkeypatch,
        tmp_path,
        delta_mass=True,
        shared_group=True,
        sample_stems=("first", "second", "partial", "no_reference"),
        missing_base=("no_reference",),
        companion_variants={"partial": (0.0, 0.0)},
    )
    directory = tmp_path / "triples"
    UntargetedAnalysis(
        FullAnalysisRequest(
            preset="triple",
            preset_snapshot=shared_triples,
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=directory,
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    ).execute()
    report = directory / "alignment_explanation.sqlite"
    with open_readonly(report) as db:
        rows = db.execute(
            "SELECT feature_id FROM groups WHERE disposition='established'"
        ).fetchall()
        assert len(rows) == 2
        links = db.execute(
            "SELECT c.candidate_id,g.feature_id FROM candidates c "
            "JOIN samples s ON s.id=c.sample JOIN group_candidates r "
            "ON r.candidate=c.id JOIN groups g ON r.group_id=g.id "
            "WHERE s.sample_stem='first'"
        ).fetchall()
        assert len(links) == len({r[0] for r in links}) == 2
        assert {r[1] for r in links} == {r[0] for r in rows}
        direct_pairs = db.execute(
            "SELECT g.feature_id FROM candidates k JOIN samples s ON s.id=k.sample "
            "JOIN group_candidates r ON r.candidate=k.id "
            "JOIN groups g ON g.id=r.group_id "
            "JOIN cells c ON c.group_id=g.id AND c.sample=s.id "
            "WHERE s.sample_stem='no_reference' AND c.state='detected'"
        ).fetchall()
        assert sorted(direct_pairs) == sorted(rows)
        assert db.execute(
            "SELECT COUNT(c.value) FROM cells c JOIN samples s ON s.id=c.sample "
            "JOIN groups g ON g.id=c.group_id "
            "WHERE s.sample_stem='partial' AND g.disposition='established'"
        ).fetchone() == (1,)
        values = sorted(
            v
            for (v,) in db.execute(
                "SELECT c.value FROM cells c JOIN samples s ON c.sample=s.id "
                "JOIN groups g ON c.group_id=g.id "
                "WHERE s.sample_stem='first' AND g.disposition='established'"
            )
        )
        assert values[1] == pytest.approx(3 * values[0], rel=1e-5)
    for cid, feature in links:
        candidate = read_review_curves(report, candidate_id=cid)
        assert {r.member_label for r in candidate.locations} == {"A", "B", "C"}
        assert [r.member_label for r in candidate.locations if r.integration_span] == [
            "C"
        ]
        row = read_review_curves(report, feature_id=feature)
        assert set(r.peak for r in candidate.locations) == {
            r.peak for r in row.locations if r.sample_stem == "first"
        }
    partial = []
    for (feature,) in rows:
        curves = read_review_curves(report, feature_id=feature)
        first = [r for r in curves.locations if r.sample_stem == "first"]
        assert {r.member_label for r in first} == {"A", "B", "C"}
        assert [r.member_label for r in first if r.integration_span] == ["C"]
        assert [r.member_label for r in first if r.member_supported] == ["B"]
        pair = [r for r in curves.locations if r.sample_stem == "no_reference"]
        assert {r.member_label for r in pair} == {"B", "C"}
        assert [r.member_label for r in pair if r.integration_span] == ["C"]
        assert all(r.missing_members == ("A",) for r in pair)
        assert [r.member_label for r in pair if r.member_supported] == ["B"]
        missing = [
            r
            for r in curves.locations
            if r.sample_stem == "partial" and r.missing_members
        ]
        if missing:
            assert {r.member_label for r in missing} == {"A", "B"}
            assert all(
                r.integration_span is None and r.missing_members == ("C",)
                for r in missing
            )
            bundle, _ = review_curve_bundle(
                report,
                curves,
                key=feature,
                sample_ids=[missing[0].sample_key],
                raw_dir=None,
                dll_dir=None,
            )
            partial.extend(
                t.quality_flags["missing_members"] for t in bundle.transitions[0].traces
            )
    assert partial == [("C",), ("C",)]


def test_rows_sharing_their_measured_ions_are_written_from_every_batch(
    tmp_path, monkeypatch, shared_triples
):
    """In ``partial`` only one of the two groups holds the shared A and B peaks."""
    old, new = {"first", "second"}, {"partial", "third", "fourth"}
    stems = (*sorted(old), *sorted(new))
    install_full_flow_raws(
        monkeypatch,
        tmp_path,
        delta_mass=True,
        shared_group=True,
        sample_stems=stems,
        companion_variants={"partial": (0.0, 0.0)},
    )
    directory = tmp_path / "batches"
    UntargetedAnalysis(
        FullAnalysisRequest(
            preset="triple",
            preset_snapshot=shared_triples,
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=directory,
            execution_profile=FULL_FLOW_EXECUTION,
            sample_metadata=tuple(
                SampleMetadata(
                    stem,
                    stem,
                    injection_order=order,
                    batch_id="old" if stem in old else "new",
                )
                for order, stem in enumerate(stems, start=1)
            ),
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    ).execute()
    with (directory / "alignment_matrix.tsv").open(
        encoding="utf-8", newline=""
    ) as stream:
        written = [
            {stem: float(row[stem]) for stem in stems if row[stem]}
            for row in csv.DictReader(stream, delimiter="\t")
        ]
    assert len(written) == 4
    for batch in (old, new):
        weak, strong = sorted(
            (row for row in written if set(row) <= batch),
            key=lambda row: min(row.values()),
        )
        assert set(strong) == batch
        assert set(weak) == batch - {"partial"}
        assert weak == pytest.approx({s: strong[s] / 3 for s in weak}, rel=1e-5)


def test_isolated_weaker_ion_does_not_backfill_a_missing_stronger_partner(
    tmp_path, monkeypatch
):
    from xic_extractor.alignment_explanation.storage import open_readonly

    install_full_flow_raws(
        monkeypatch,
        tmp_path,
        delta_mass=True,
        shared_group=True,
        sample_stems=("first", "second", "isolated"),
        missing_base=("isolated",),
    )
    preset = load_preset("pt_pattern")
    positions = preset.discovery_overrides["positions"]
    snapshot = replace(
        preset,
        discovery_overrides={
            **preset.discovery_overrides,
            "positions": [positions[0], positions[-1]],
            "quantifier": "plus_4",
            "charges": [1],
        },
    )
    output = tmp_path / "pair"
    UntargetedAnalysis(
        FullAnalysisRequest(
            preset="pt_pattern",
            preset_snapshot=snapshot,
            tuning_overrides={},
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=output,
            execution_profile=FULL_FLOW_EXECUTION,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    ).execute()
    with open_readonly(output / "alignment_explanation.sqlite") as db:
        values = dict(
            db.execute(
                "SELECT s.sample_stem,c.value FROM cells c "
                "JOIN groups g ON c.group_id=g.id "
                "JOIN samples s ON c.sample=s.id WHERE g.disposition='established'"
            )
        )
    assert values["first"] > 0 and values["second"] > 0
    assert values["isolated"] is None
