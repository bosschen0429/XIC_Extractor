from __future__ import annotations

import csv
from datetime import datetime
from types import SimpleNamespace

import pytest

from tests.raw_header_fakes import install_raw_sample_headers
from xic_extractor.applications.untargeted.full_analysis import UntargetedAnalysis
from xic_extractor.presets import load_preset
from xic_extractor.raw_reader import RawSampleHeader
from xic_extractor.sample_metadata import SampleMetadata
from xic_workbench.methods import list_methods, method_details, save_method
from xic_workbench.samples import export_samples, from_payload, load_samples
from xic_workbench.untargeted import parse_request, present_result
from xic_workbench.untargeted_config import (
    read_untargeted_config,
    write_untargeted_config,
)


def test_untargeted_config_round_trips_only_supported_fields(tmp_path) -> None:
    write_untargeted_config(
        {
            "mode": "align_only",
            "backfill_enabled": False,
            "preset": "dna_dr",
            "raw_dir": "raws",
            "custom_roles": {"sample-a": "qc"},
            "unknown": "must not persist",
        },
        config_dir=tmp_path,
    )

    restored = read_untargeted_config(config_dir=tmp_path)

    assert "mode" not in restored
    assert "backfill_enabled" not in restored
    assert "alignment_enabled" not in restored
    assert "custom_roles" not in restored
    assert "unknown" not in restored
    assert restored["output_dir"]


def test_samples_take_annotations_from_metadata_but_names_and_order_from_raw(
    tmp_path, monkeypatch
) -> None:
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    for stem in ("Sample-A", "Sample-B"):
        (raw_dir / f"{stem}.raw").write_bytes(b"")
    install_raw_sample_headers(
        monkeypatch,
        lambda path: SimpleNamespace(
            sample_name=f"Header {path.stem}",
            sample_type="Unknown",
            comment="",
            instrument_method="",
        ),
        lambda path: {"Sample-A": 0, "Sample-B": 10}[path.stem],
    )
    sequence = tmp_path / "sample_metadata.tsv"
    with sequence.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="	")
        writer.writerow(
            (
                "schema_version",
                "sample_name",
                "raw_stem",
                "injection_order",
                "sample_role",
                "batch_id",
                "prep_batch_id",
                "matrix_type",
                "group",
                "excluded",
                "exclusion_reason",
            )
        )
        writer.writerows(
            (
                (
                    "sample_metadata",
                    "Alpha",
                    "Sample-A",
                    "2",
                    "qc",
                    "B1",
                    "P1",
                    "plasma",
                    "case",
                    "true",
                    "operator exclusion",
                ),
                (
                    "sample_metadata",
                    "Beta",
                    "Sample-B",
                    "1",
                    "qc",
                    "B1",
                    "P2",
                    "plasma",
                    "QC",
                    "false",
                    "",
                ),
            )
        )

    result = load_samples(
        raw_dir,
        dll_dir=tmp_path,
        sequence_source=sequence,
    )

    assert [row["raw_stem"] for row in result["samples"]] == ["Sample-A", "Sample-B"]
    assert result["samples"][0] == {
        "sample_name": "Header Sample-A",
        "raw_stem": "Sample-A",
        "injection_order": 1,
        "sample_role": "qc",
        "batch_id": "B1",
        "prep_batch_id": "P1",
        "matrix_type": "plasma",
        "group": "case",
        "excluded": True,
        "exclusion_reason": "operator exclusion",
    }
    assert result["summary"]["matched_count"] == 2
    assert result["summary"]["raw_count"] == 2


def test_samples_use_raw_header_chronology_and_sequence_roles(
    tmp_path, monkeypatch
) -> None:
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    raw_a = raw_dir / "Sample-A.raw"
    raw_b = raw_dir / "Sample-B.raw"
    raw_a.write_bytes(b"")
    raw_b.write_bytes(b"")
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    headers = {
        raw_a: RawSampleHeader(
            raw_path=str(raw_a),
            raw_stem="Sample-A",
            sample_name="Header Alpha",
            sample_id="A",
            sample_type="Unknown",
            creation_date=datetime(2026, 1, 1, 10, 0),
            comment="",
        ),
        raw_b: RawSampleHeader(
            raw_path=str(raw_b),
            raw_stem="Sample-B",
            sample_name="Header Beta",
            sample_id="B",
            sample_type="QC",
            creation_date=datetime(2026, 1, 1, 9, 0),
            comment="",
        ),
    }
    install_raw_sample_headers(
        monkeypatch,
        lambda path: headers[path],
        lambda path: (headers[path].creation_date - datetime(2026, 1, 1)).seconds / 60,
    )
    sequence = tmp_path / "sample_metadata.tsv"
    sequence.write_text(
        "schema_version\tsample_name\traw_stem\tinjection_order\t"
        "sample_role\tbatch_id\tprep_batch_id\tmatrix_type\tgroup\t"
        "excluded\texclusion_reason\n"
        "sample_metadata\tSequence Alpha\tSample-A\t\tqc\tB1\tP1\t"
        "plasma\tcase\tfalse\t\n"
        "sample_metadata\tSequence Beta\tSample-B\t\tblank\tB1\tP2\t"
        "plasma\tcontrol\tfalse\t\n",
        encoding="utf-8",
    )

    result = load_samples(
        raw_dir,
        dll_dir=dll_dir,
        sequence_source=sequence,
    )

    assert [row["raw_stem"] for row in result["samples"]] == [
        "Sample-B",
        "Sample-A",
    ]
    assert [row["injection_order"] for row in result["samples"]] == [1, 2]
    assert [row["sample_name"] for row in result["samples"]] == [
        "Header Beta",
        "Header Alpha",
    ]
    assert [row["sample_role"] for row in result["samples"]] == [
        "blank",
        "qc",
    ]
    assert result["samples"][1]["prep_batch_id"] == "P1"


def test_sample_payload_and_export_preserve_owner_schema(tmp_path) -> None:
    rows = [
        {
            "sample_name": "Alpha",
            "raw_stem": "Sample-A",
            "injection_order": 2,
            "sample_role": "sample",
            "batch_id": "B1",
            "prep_batch_id": "P1",
            "matrix_type": "plasma",
            "group": "case",
            "excluded": True,
            "exclusion_reason": "operator exclusion",
        }
    ]

    converted = from_payload(rows)
    destination = tmp_path / "samples.tsv"
    receipt = export_samples(rows, destination)

    assert converted is not None and converted[0].excluded is True
    assert receipt == {"path": str(destination), "row_count": 1}
    with destination.open(newline="", encoding="utf-8-sig") as handle:
        written = next(csv.DictReader(handle, delimiter="\t"))
    assert written["schema_version"] == "sample_metadata"
    assert written["exclusion_reason"] == "operator exclusion"


def test_method_adapter_exposes_effective_controls_and_saves_owner_toml(
    tmp_path,
) -> None:
    names = {item["key"] for item in list_methods()}
    assert {"dna_dr", "rna_ribose", "rna_mer"} <= names
    details = method_details("dna_dr")
    controls = {item["key"]: item for item in details["tuning_controls"]}
    assert "maximum" not in controls["rt_max"]
    assert "maximum" not in controls["rt_min"]
    assert "resolver_mode" not in controls
    assert details["effective_values"]["rt_min"] is None
    assert details["effective_values"]["rt_max"] is None
    assert details["preview"]["rt_range_mode"] == "acquisition"
    assert controls["rt_min"]["optional"] is True
    assert controls["rt_max"]["optional"] is True

    draft = details["draft"]
    draft["name"] = "Browser dR"
    draft["tags"].append({"enabled": True, "name": "custom", "neutral_loss_da": 100.25})
    draft["combine_mode"] = "union"
    draft["overrides"]["nl_tolerance_ppm"] = 12.5
    destination = tmp_path / "browser-method.toml"
    receipt = save_method(draft, destination)

    saved = load_preset(destination)
    assert receipt["path"] == str(destination.resolve())
    assert saved.name == "Browser dR"
    assert [tag.name for tag in saved.tags] == ["DNA_dR", "custom"]
    assert saved.combine_mode == "union"
    assert "rt_min" not in saved.discovery_overrides
    assert "rt_max" not in saved.discovery_overrides
    assert method_details(destination)["preview"]["rt_range_mode"] == "acquisition"
    assert method_details(destination)["effective_values"]["nl_tolerance_ppm"] == 12.5


def test_method_adapter_rejects_unknown_override_without_writing(tmp_path) -> None:
    details = method_details("dna_dr")
    draft = details["draft"]
    draft["overrides"]["invented_knob"] = 1
    destination = tmp_path / "invalid.toml"

    with pytest.raises(ValueError, match="unknown discovery tuning override"):
        save_method(draft, destination)

    assert not destination.exists()


def test_method_adapter_rejects_a_tag_name_discovery_would_split(
    tmp_path,
) -> None:
    draft = method_details("dna_dr")["draft"]
    draft["tags"].append(
        {"enabled": True, "name": "dR;heavy", "neutral_loss_da": 100.25}
    )
    destination = tmp_path / "split-tag.toml"

    with pytest.raises(ValueError, match="must not contain ';'"):
        save_method(draft, destination)

    assert not destination.exists()


def test_method_adapter_preserves_long_rt_windows(tmp_path) -> None:
    draft = method_details("dna_dr")["draft"]
    draft["overrides"].update(rt_min=65.0, rt_max=120.0)
    destination = tmp_path / "long-method.toml"
    save_method(draft, destination)
    restored = method_details(destination)
    assert restored["effective_values"]["rt_min"] == 65.0
    assert restored["effective_values"]["rt_max"] == 120.0
    assert restored["preview"]["rt_range_mode"] == "crop"
    request = _request_values(tmp_path)
    request["preset"] = str(destination)
    request["overrides"] = {}
    parse_request(request)


def test_method_adapter_clears_explicit_rt_crop_to_automatic(tmp_path) -> None:
    draft = method_details("dna_dr")["draft"]
    draft["overrides"].update(rt_min=65.0, rt_max=120.0)
    cropped = tmp_path / "cropped.toml"
    save_method(draft, cropped)
    imported = method_details(cropped)["draft"]
    imported["overrides"].update(rt_min=None, rt_max=None)
    automatic = tmp_path / "automatic.toml"
    save_method(imported, automatic)
    restored = method_details(automatic)
    assert restored["preview"]["rt_range_mode"] == "acquisition"
    assert "rt_min" not in load_preset(automatic).discovery_overrides
    assert "rt_max" not in load_preset(automatic).discovery_overrides


@pytest.mark.parametrize("bound", ["rt_min", "rt_max"])
def test_method_adapter_preserves_one_sided_rt_crop(tmp_path, bound) -> None:
    draft = method_details("dna_dr")["draft"]
    draft["overrides"][bound] = 75.0
    destination = tmp_path / "one-sided.toml"
    save_method(draft, destination)
    restored = method_details(destination)
    other = "rt_max" if bound == "rt_min" else "rt_min"
    assert restored["effective_values"][bound] == 75.0
    assert restored["effective_values"][other] is None
    assert other not in load_preset(destination).discovery_overrides


@pytest.mark.parametrize(
    "overrides",
    [
        {"rt_min": -1.0},
        {"rt_min": 121.0, "rt_max": 120.0},
        {"rt_max": float("inf")},
        {"rt_min": float("nan")},
    ],
)
def test_method_adapter_rejects_invalid_owner_rt_without_writing(
    tmp_path, overrides
) -> None:
    draft = method_details("dna_dr")["draft"]
    draft["overrides"].update(overrides)
    destination = tmp_path / "invalid-rt.toml"
    with pytest.raises(ValueError):
        save_method(draft, destination)
    assert not destination.exists()


def _request_values(tmp_path) -> dict:
    return {
        "preset": "dna_dr",
        "overrides": {},
        "raw_dir": str(tmp_path / "raws"),
        "dll_dir": str(tmp_path / "dll"),
        "output_dir": str(tmp_path / "output"),
        "targets_csv": "",
        "samples": None,
    }


def test_parse_request_preserves_sample_metadata_and_rejects_bad_method(
    tmp_path,
) -> None:
    values = _request_values(tmp_path)
    values["samples"] = [
        {
            "sample_name": "Alpha",
            "raw_stem": "Sample-A",
            "injection_order": 2,
            "sample_role": "sample",
            "batch_id": "B1",
            "prep_batch_id": "P1",
            "matrix_type": "plasma",
            "group": "case",
            "excluded": True,
            "exclusion_reason": "operator exclusion",
        }
    ]

    request = parse_request(values)

    assert request.sample_metadata is not None
    assert request.sample_metadata[0].exclusion_reason == "operator exclusion"
    assert request.execution_profile.alignment_workers == 4

    values["overrides"] = {"invented_knob": 1}
    with pytest.raises(ValueError, match="unknown CID-NL recipe override"):
        UntargetedAnalysis(
            parse_request(values), progress=lambda *_: None, should_cancel=lambda: False
        )


def test_saved_matrix_overview_is_presented_without_analysis(tmp_path):
    from tests.inspector_fixtures import create_review_batch
    from xic_extractor.evidence_artifacts import EvidenceLocator

    evidence, matrix = create_review_batch(tmp_path)
    summary = present_result({"evidence": EvidenceLocator(evidence, matrix, "fixture")})
    assert summary["overview"]["matrix_count"] == 3
    assert summary["overview"]["complete_count"] == 1
    assert summary["overview"]["unresolved_count"] == 1


def test_invalid_saved_review_schema_leaves_overview_unavailable(tmp_path):
    import sqlite3
    from contextlib import closing

    from xic_extractor.evidence_artifacts import EvidenceLocator

    evidence = tmp_path / "alignment_explanation.sqlite"
    with closing(sqlite3.connect(evidence)) as db:
        db.execute("CREATE TABLE obsolete (value REAL)")
    matrix = tmp_path / "alignment_matrix.tsv"
    matrix.write_text("Mz\tRT\tfirst\n500.0000\t7.8\t1\n", encoding="utf-8")
    result = present_result(
        {
            "evidence": EvidenceLocator(evidence, matrix, "fixture"),
            "matrix_tsv": str(matrix),
        }
    )
    assert result["matrix_tsv"] == str(matrix)
    assert "overview" not in result
    assert "完成時未能載入檢閱摘要" in result["overview_warning"]


def test_saved_custom_method_snapshot_preserves_full_effective_values(tmp_path):
    from xic_extractor.presets import apply_to_discovery

    draft = method_details("dna_dr")["draft"]
    path = tmp_path / "custom.toml"
    save_method(draft, path)
    loaded = method_details(path)["draft"]
    loaded["overrides"]["ms2_precursor_tol_da"] = 0.37
    values = _request_values(tmp_path)
    values["preset_snapshot"] = loaded
    request = parse_request(values)
    assert apply_to_discovery(request.preset_snapshot).ms2_precursor_tol_da == 0.37
    save_method(loaded, path)
    assert load_preset(path).discovery_overrides["ms2_precursor_tol_da"] == 0.37


def test_raw_sample_refresh_preserves_filename_and_method_roles(tmp_path, monkeypatch):
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    names = ("Blank_01", "Sample001", "Sample002")
    for name in names:
        (raw_dir / f"{name}.raw").touch()

    def header(path, dll_dir):
        return SimpleNamespace(
            raw_stem=path.stem,
            sample_name="A01",
            sample_type="Unknown",
            creation_date=None,
            comment="",
            instrument_method="wash.meth" if path.stem == "Sample001" else "study.meth",
        )

    install_raw_sample_headers(
        monkeypatch,
        lambda path: header(path, None),
        lambda path: names.index(path.stem),
    )
    rows = load_samples(raw_dir, dll_dir=tmp_path)["samples"]
    assert {r["raw_stem"]: r["sample_role"] for r in rows} == {
        "Blank_01": "blank",
        "Sample001": "other",
        "Sample002": "sample",
    }


def test_untargeted_dispatch_freezes_recipe_profile_and_targets(tmp_path, monkeypatch):
    from xic_workbench.config_io import write_application_settings
    from xic_workbench.jobs import AnalysisJobs

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    write_application_settings({"dll_dir": "original"}, config_dir=config_dir)
    draft = method_details("dna_dr")["draft"]
    draft["overrides"]["nl_tolerance_ppm"] = 12.5
    preset_path = tmp_path / "method.toml"
    save_method(draft, preset_path)
    targets_path = tmp_path / "targets.csv"
    targets_path.write_text("label,mz\nISTD,100\n")
    values = _request_values(tmp_path)
    values.update(preset=str(preset_path), targets_csv=str(targets_path))
    submitted = []
    jobs = AnalysisJobs(config_dir)
    monkeypatch.setattr(jobs._executor, "submit", lambda *args: submitted.append(args))
    try:
        jobs.start("untargeted", values)
        runner = jobs._runner
        draft["overrides"]["nl_tolerance_ppm"] = 25
        save_method(draft, preset_path)
        targets_path.write_text("label,mz\nCHANGED,200\n")
        assert runner.recipe.discovery_settings.nl_tolerance_ppm == 12.5
        from xic_extractor.configuration.execution_profile import (
            default_parallel_workers,
        )

        assert (
            runner.request.execution_profile.parallel_workers
            == default_parallel_workers()
        )
        assert runner.request.execution_profile.alignment_workers == 4
        assert runner.request.targets_csv.read_text() == "label,mz\nISTD,100\n"
        monkeypatch.setattr(
            runner,
            "execute",
            lambda: {"method_ppm": runner.recipe.discovery_settings.nl_tolerance_ppm},
        )
        callback, *args = submitted[0]
        callback(*args)
        assert jobs.state()["results"]["untargeted"] == {
            "method_ppm": 12.5,
            "review_paths": {
                "raw_dir": str(tmp_path / "raws"),
                "dll_dir": str(tmp_path / "dll"),
            },
        }
    finally:
        jobs.close()


def test_untargeted_missing_targets_rejects_before_queue_or_active_save(tmp_path):
    from tests.workbench_http import workbench_client
    from xic_workbench.application import create_workspace
    from xic_workbench.config_io import write_application_settings

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    write_application_settings({"dll_dir": "original"}, config_dir=config_dir)
    original = (config_dir / "workspace.json").read_bytes()
    values = _request_values(tmp_path)
    missing = tmp_path / "missing.csv"
    values["targets_csv"] = str(missing)
    with workbench_client(create_workspace(config_dir=config_dir)) as request:
        status, error, _ = request(
            "/api/analysis/start", {"kind": "untargeted", "values": values}
        )
        assert status == 400
        assert missing.name in error["error"]
        assert (config_dir / "workspace.json").read_bytes() == original
        assert request("/api/analysis")[1]["job"] is None


def test_delta_mass_discovery_stops_on_cancel_before_reading_raw(tmp_path):
    from xic_extractor.discovery.delta_mass_pipeline import run_delta_mass_discovery
    from xic_extractor.presets.delta_mass import resolve_delta_mass_discovery

    (tmp_path / "A.raw").write_bytes(b"not a raw file")
    with pytest.raises(InterruptedError):
        run_delta_mass_discovery(
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=tmp_path / "out",
            strategy=resolve_delta_mass_discovery("pt_pattern"),
            should_cancel=lambda: True,
        )
    assert not (tmp_path / "out").exists()


def test_cancelled_delta_mass_run_is_not_reported_as_completed(tmp_path, monkeypatch):
    import xic_extractor.applications.untargeted.full_analysis as module

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    raw = raw_dir / "A.raw"
    raw.touch()
    monkeypatch.setattr(
        module,
        "read_analysis_set",
        lambda *_args, **_kwargs: SimpleNamespace(
            raw_paths=(raw,), sample_metadata=(SampleMetadata("A", "A"),)
        ),
    )
    cancelled = []

    def delta_mass(*, should_cancel, **_kwargs):
        cancelled.append(True)
        return SimpleNamespace(
            store=tmp_path / "discovery.sqlite",
            candidates_csv=tmp_path / "c.csv",
            candidate_count=0,
        )

    monkeypatch.setattr(module, "run_delta_mass_discovery", delta_mass)
    run = UntargetedAnalysis(
        parse_request(
            {
                "preset": "pt_pattern",
                "preset_snapshot": method_details("pt_pattern")["draft"],
                "raw_dir": str(raw_dir),
                "dll_dir": str(tmp_path),
                "output_dir": str(tmp_path / "out"),
            }
        ),
        progress=lambda *_args: None,
        should_cancel=lambda: bool(cancelled),
    )
    with pytest.raises(InterruptedError):
        run.execute()


def test_idle_machine_is_an_explicit_untargeted_run_budget(tmp_path):
    values = {"dll_dir": str(tmp_path), "output_dir": str(tmp_path)}
    assert parse_request(values).execution_profile.alignment_workers == 4
    assert (
        parse_request(
            {**values, "idle_machine": True}
        ).execution_profile.alignment_workers
        == 8
    )
    with pytest.raises(TypeError, match="boolean"):
        parse_request({**values, "idle_machine": "false"})
