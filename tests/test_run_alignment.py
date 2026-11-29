import json
import os
import pstats
from pathlib import Path
from typing import Any

import pytest

from scripts import run_alignment
from tests.cid_nl_runtime_fixtures import raw_acquisition_source
from tests.discovery_store_fixtures import (
    SampleRecords,
    acquisition_source,
    write_discovery,
)
from xic_extractor.applications.untargeted.application import (
    AlignmentProcessExecutionError,
)
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.execution.process_memory import ProcessMemoryPeak
from xic_extractor.output.alignment.pipeline_outputs import (
    AlignmentRunOutputs,
)
from xic_extractor.raw_reader_errors import RawReaderError


def _write_empty_discovery(path: Path) -> None:
    _write_discovery_samples(path, [])


def _cli_inputs(discovery, raw, dll):
    return ["--discovery", str(discovery), "--raw-dir", str(raw), "--dll-dir", str(dll)]


def _empty_alignment_inputs(tmp_path):
    batch_index = tmp_path / "discovery.sqlite"
    _write_empty_discovery(batch_index)
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    return batch_index, raw_dir, dll_dir


def _write_discovery_samples(
    path: Path,
    rows: list[tuple[str, str, str]],
) -> None:
    """Publish samples without peaks at ``path``; the third field is unused."""
    assert path.name == DISCOVERY_ARTIFACT_NAME
    write_discovery(
        path.parent,
        [
            SampleRecords(
                stem,
                Path(raw_file),
                acquisition_source=acquisition_source(path.parent / "sources", stem),
            )
            for stem, raw_file, _ in rows
        ],
    )


@pytest.mark.parametrize("output_level", ("production", "machine"))
def test_run_alignment_cli_rejects_nondefault_profile_before_acquisition_or_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    output_level: str,
) -> None:
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)
    output_dir = tmp_path / "alignment"

    def fail_alignment(request, context=None):
        pytest.fail("unsupported signal profile reached acquisition")

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fail_alignment)
    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--output-dir",
            str(output_dir),
            "--output-level",
            output_level,
            "--signal-processing-window-points",
            "21",
        ]
    )

    assert code == 2
    assert "signal_processing_profile" in capsys.readouterr().err
    assert not output_dir.exists()


@pytest.mark.parametrize("value", ["true", "2", "1000"])
def test_run_alignment_cli_rejects_invalid_signal_processing_window(
    value: str,
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        run_alignment._parse_args(
            [
                "--discovery",
                "discovery.sqlite",
                "--raw-dir",
                "raw",
                "--dll-dir",
                "dll",
                "--signal-processing-window-points",
                value,
            ]
        )

    assert exc_info.value.code == 2


def test_run_alignment_cli_rejects_unsupported_signal_processing_method() -> None:
    with pytest.raises(SystemExit) as exc_info:
        run_alignment._parse_args(
            [
                "--discovery",
                "discovery.sqlite",
                "--raw-dir",
                "raw",
                "--dll-dir",
                "dll",
                "--signal-processing-method",
                "asls",
            ]
        )

    assert exc_info.value.code == 2


@pytest.mark.parametrize(
    ("level", "workers", "backend"),
    [
        ("debug", 1, "thread"),
        ("debug", 2, "process"),
        ("validation-minimal", 1, "process"),
    ],
)
def test_cli_routes_output_level_and_worker_profile(
    tmp_path, monkeypatch, level, workers, backend
):
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)
    requests = []

    def capture(request, context=None):
        requests.append(request)
        return AlignmentRunOutputs()

    monkeypatch.setattr(run_alignment, "run_untargeted_application", capture)
    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--output-level",
            level,
            "--raw-workers",
            str(workers),
            "--raw-worker-backend",
            backend,
        ]
    )
    assert code == 0
    (request,) = requests
    assert request.publication.output_level == level
    assert request.execution.profile == ExecutionProfile(
        alignment_workers=workers, backend=backend
    )
    if level == "validation-minimal":
        assert not request.publication.emit_alignment_cells


def test_run_alignment_cli_binds_pure_preset_peak_settings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    preset_path = tmp_path / "custom_pure_cid_nl.toml"
    preset_path.write_text(
        """
name = "Custom pure CID-NL"
description = "Custom pure CID-NL settings"
combine_mode = "single"

[[tag]]
strategy = "neutral_loss"
name = "NL116"
value = 116.0474

[discovery]
nl_min_intensity_ratio = 0.37
""".strip(),
        encoding="utf-8",
    )
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)
    captured: dict[str, object] = {}

    def fake_run_alignment(request, context=None):
        captured.update(request=request, context=context)
        return AlignmentRunOutputs()

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fake_run_alignment)

    code = run_alignment.main(
        [
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--output-dir",
            str(tmp_path / "alignment"),
            "--preset",
            str(preset_path),
        ]
    )

    assert code == 0
    settings = captured["request"].discovery_settings
    assert settings.nl_min_intensity_ratio == pytest.approx(0.37)


def test_run_alignment_cli_rejects_explicit_retired_backfill_replay_preset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    preset_path = tmp_path / "explicit_replay.toml"
    preset_path.write_text(
        """
name = "Explicit replay"
description = "Explicit retained clean-target replay"
combine_mode = "single"

[[tag]]
strategy = "neutral_loss"
name = "DNA_dR"
value = 116.0474

[alignment]
standard_peak_backfill = true
standard_peak_backfill_publication_mode = "matrix-only"
backfill_expansion_productization = "clean-target-selective"
""".strip(),
        encoding="utf-8",
    )
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)
    output_dir = tmp_path / "alignment"

    def must_not_run(*args, **kwargs):
        pytest.fail("invalid preset reached alignment")

    monkeypatch.setattr(run_alignment, "run_untargeted_application", must_not_run)

    code = run_alignment.main(
        [
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--output-dir",
            str(output_dir),
            "--preset",
            str(preset_path),
            "--output-level",
            "validation-minimal",
        ]
    )

    assert code == 2
    assert "diagnostic-only" in capsys.readouterr().err


def test_run_alignment_cli_records_foreground_memory_and_stops_sampler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)
    timing_path = tmp_path / "timing.json"
    sampler = _FakeCliMemorySampler()
    monkeypatch.setattr(run_alignment, "ProcessTreeMemorySampler", lambda: sampler)

    def fake_run_alignment(request, context=None):
        assert sampler.running
        sampler.peak = (321, 123)
        return AlignmentRunOutputs()

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fake_run_alignment)

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--timing-output",
            str(timing_path),
        ]
    )

    assert code == 0
    assert (sampler.start_count, sampler.stop_count) == (1, 1)
    observations = json.loads(timing_path.read_text())["measurement_observations"]
    assert {
        row["metric"]: row["value"]
        for row in observations
        if row["scope"] == "foreground"
    } == {
        "process_tree_sampled_peak_rss_bytes": 321,
        "process_tree_sampled_peak_private_bytes": 123,
    }


def test_run_alignment_cli_stops_memory_sampler_on_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)
    sampler = _FakeCliMemorySampler()
    monkeypatch.setattr(run_alignment, "ProcessTreeMemorySampler", lambda: sampler)

    def fail_run_alignment(request, context=None):
        assert sampler.running
        with context.timing_recorder.stage(
            "alignment.failed_runtime", metrics={"completed_partitions": 33}
        ):
            raise ValueError("failed in foreground")

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fail_run_alignment)

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--timing-live-output",
            str(tmp_path / "timing.live.json"),
            "--timing-output",
            str(tmp_path / "timing.json"),
        ]
    )

    assert code == 2
    assert (sampler.start_count, sampler.stop_count) == (1, 1)
    payload = json.loads((tmp_path / "timing.json").read_text())
    assert payload["records"][-1]["stage"] == "alignment.failed_runtime"
    assert payload["records"][-1]["metrics"] == {"completed_partitions": 33}
    assert any(
        row["metric"] == "process_tree_sampled_peak_rss_bytes"
        for row in payload["measurement_observations"]
    )


class _FakeCliMemorySampler:
    def __init__(self) -> None:
        self.running = False
        self.start_count = 0
        self.stop_count = 0
        self.peak = (1, 1)

    def start(self) -> bool:
        self.running = True
        self.start_count += 1
        return True

    def stop(self) -> ProcessMemoryPeak:
        self.running = False
        self.stop_count += 1
        return ProcessMemoryPeak(
            rss_bytes=self.peak[0],
            private_bytes=self.peak[1],
            availability="measured",
        )


def test_run_alignment_cli_rejects_missing_batch_index(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            "--discovery",
            str(tmp_path / "missing.csv"),
            "--raw-dir",
            str(raw_dir),
            "--dll-dir",
            str(dll_dir),
        ]
    )

    assert code == 2
    assert "Discovery output does not exist" in capsys.readouterr().err


def test_run_alignment_cli_rejects_missing_raw_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    _write_empty_discovery(batch_index)
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            "--discovery",
            str(batch_index),
            "--raw-dir",
            str(tmp_path / "missing-raws"),
            "--dll-dir",
            str(dll_dir),
        ]
    )

    assert code == 2
    assert "raw directory does not exist" in capsys.readouterr().err


def test_run_alignment_cli_rejects_missing_dll_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    _write_empty_discovery(batch_index)
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            "--discovery",
            str(batch_index),
            "--raw-dir",
            str(raw_dir),
            "--dll-dir",
            str(tmp_path / "missing-dll"),
        ]
    )

    assert code == 2
    assert "dll directory does not exist" in capsys.readouterr().err


@pytest.mark.parametrize("expected", (1, 8, 85))
def test_run_alignment_cli_rejects_expected_sample_count_mismatch(
    expected: int,
    tmp_path: Path,
    monkeypatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    _write_discovery_samples(
        batch_index, [("S1", "S1.raw", "s1.csv"), ("S2", "S2.raw", "s2.csv")]
    )
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()

    monkeypatch.setattr(
        run_alignment,
        "read_analysis_set",
        lambda *a, **kw: pytest.fail("count mismatch opened RAW metadata"),
    )
    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--expected-sample-count",
            str(expected),
            "--sample-metadata",
            str(tmp_path / "sequence.tsv"),
        ]
    )

    assert code == 2
    assert f"expected {expected} Discovery samples, found 2" in capsys.readouterr().err


def test_expected_count_alone_does_not_require_all_raw_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    _write_discovery_samples(
        batch_index, [(f"S{i}", f"S{i}.raw", f"s{i}.csv") for i in range(85)]
    )
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()

    def fake_run_alignment(request, context=None):
        return AlignmentRunOutputs()

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fake_run_alignment)

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            "--discovery",
            str(batch_index),
            "--raw-dir",
            str(raw_dir),
            "--expected-sample-count",
            "85",
            "--dll-dir",
            str(dll_dir),
        ]
    )

    assert code == 0


def _write_preflight_discovery(
    tmp_path: Path,
    sample_stems: tuple[str, ...],
) -> tuple[Path, Path]:
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    samples = []
    for sample_stem in sample_stems:
        raw_path = raw_dir / f"{sample_stem}.raw"
        raw_path.write_bytes(b"")
        samples.append(
            SampleRecords(
                sample_stem,
                Path(raw_path.name),
                acquisition_source=raw_acquisition_source(raw_path),
            )
        )
    return write_discovery(tmp_path, samples), raw_dir


@pytest.mark.parametrize(
    "reference_kind", [None, "valid", "missing", "schema", "corrupt"]
)
def test_run_alignment_cli_preflight_only_prints_launch_contract(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    reference_kind: str | None,
) -> None:
    batch_index, raw_dir = _write_preflight_discovery(
        tmp_path,
        ("S1", "S2"),
    )
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    output_dir = tmp_path / "alignment"

    def fail_run_alignment(request, context=None):
        raise AssertionError("preflight-only should not run alignment")

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fail_run_alignment)

    reference_args = []
    reference_path = tmp_path / "reference.xlsx"
    if reference_kind is not None:
        from tests.alignment_drift_evidence_fixtures import _known_reference_workbook

        reference_args = ["--known-istd-reference-workbook", str(reference_path)]
        if reference_kind in {"valid", "schema"}:
            workbook = _known_reference_workbook(reference_path)
            if reference_kind == "schema":
                del workbook["Targets"]
                workbook.save(reference_path)
            workbook.close()
        elif reference_kind == "corrupt":
            reference_path.write_bytes(b"not an Excel workbook")

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--output-dir",
            str(output_dir),
            "--output-level",
            "validation-minimal",
            "--expected-sample-count",
            "2",
            "--timing-output",
            str(output_dir / "timing.json"),
            "--timing-live-output",
            str(output_dir / "timing.live.json"),
            "--raw-workers",
            "4",
            "--raw-worker-backend",
            "process",
            "--preflight-only",
            *reference_args,
        ]
    )

    if reference_kind in {"missing", "schema", "corrupt"}:
        assert code == 2
        captured = capsys.readouterr()
        assert "preflight OK" not in captured.out
        assert captured.err
        return
    assert code == 0
    stdout = capsys.readouterr().out
    if reference_kind == "valid":
        import hashlib

        assert f"Known ISTD reference workbook: {reference_path.resolve()}" in stdout
        assert hashlib.sha256(reference_path.read_bytes()).hexdigest() in stdout
    if reference_kind is None:
        expected = (
            Path(__file__).resolve().parents[1]
            / "xic_extractor"
            / "configuration"
            / "data"
            / "targets.xlsx"
        )
        assert f"Targets CSV: {expected}" in stdout
        assert "7 ISTD loaded" in stdout
        assert "ISTD alignment: enabled (GUI default)" in stdout
    assert (
        "Alignment launch preflight OK (diagnostic_only; no validation completed)"
        in stdout
    )
    assert "Preflight scope: current Discovery output" in stdout
    assert "no candidates loaded; no RAW files opened" in stdout
    assert "Discovery samples: 2" in stdout
    assert "RAW paths found: 2" in stdout
    assert "Output level: validation-minimal" in stdout
    assert "Alignment worker budget: 4" in stdout
    assert "Input indexing / RAW backend: process" in stdout
    assert "Source fingerprint backend: thread" in stdout
    assert "owner_validated" not in stdout
    assert "Python executable:" in stdout
    assert "run_alignment module:" in stdout
    assert "Working directory:" in stdout
    assert f"Timing JSON: {output_dir / 'timing.json'}" in stdout
    assert "Timing live JSON:" in stdout


def test_run_alignment_cli_preflight_only_rejects_a_file_that_is_not_discovery(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    batch_index.write_text(
        "sample_stem,raw_file,peak_csv\nS1,S1.raw,s1.csv\n",
        encoding="utf-8",
    )
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    (raw_dir / "S1.raw").write_text("", encoding="utf-8")
    (tmp_path / "s1.csv").write_text("", encoding="utf-8")
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--preflight-only",
        ]
    )

    assert code == 2
    assert "rerun Discovery" in capsys.readouterr().err


@pytest.mark.parametrize(
    "mode", [["--preflight-only"], ["--require-all-raw"], ["--stop-after", "grouping"]]
)
def test_missing_raw_stops_before_acquisition(
    mode,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    _write_discovery_samples(batch_index, [("S1", "S1.raw", "s1.csv")])
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            *mode,
        ]
    )

    assert code == 2
    stderr = capsys.readouterr().err
    assert "RAW file does not exist" in stderr
    assert "S1" in stderr


def test_grouping_count_is_not_a_full_cohort_launch(tmp_path, monkeypatch):
    index = tmp_path / "discovery.sqlite"
    rows = [(f"S{i}", f"S{i}.raw", f"s{i}.csv") for i in range(85)]
    _write_discovery_samples(index, rows)
    for _, raw, _ in rows:
        (tmp_path / raw).touch()
    monkeypatch.setattr(run_alignment.sys, "executable", str(tmp_path / "other-python"))
    reached = []

    def group(request, context, **_capture):
        reached.append(request.discovery.path)
        return tmp_path

    monkeypatch.setattr(run_alignment, "run_untargeted_grouping", group)
    assert (
        run_alignment.main(
            [
                "--preset",
                "dna_dr",
                "--discovery",
                str(index),
                "--raw-dir",
                str(tmp_path),
                "--dll-dir",
                str(tmp_path),
                "--expected-sample-count",
                "85",
                "--stop-after",
                "grouping",
                "--output-level",
                "debug",
            ]
        )
        == 0
    )
    assert reached == [index]


@pytest.mark.parametrize(
    "exc",
    [
        RawReaderError("raw fail"),
        ValueError("bad input"),
        AlignmentProcessExecutionError("retained runtime failed"),
    ],
)
def test_run_alignment_cli_returns_2_for_user_visible_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    exc: Exception,
) -> None:
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)

    def fail_run_alignment(request, context=None):
        raise exc

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fail_run_alignment)

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
        ]
    )

    assert code == 2
    assert str(exc) in capsys.readouterr().err


def test_run_alignment_cli_targets_csv_and_workbook_mutually_exclusive(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    _write_empty_discovery(batch_index)
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    targets_csv = tmp_path / "targets.csv"
    targets_csv.touch()
    workbook = tmp_path / "ref.xlsx"
    workbook.touch()

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--targets-csv",
            str(targets_csv),
            "--known-istd-reference-workbook",
            str(workbook),
        ]
    )
    assert code == 2
    assert "mutually exclusive" in capsys.readouterr().err


@pytest.mark.parametrize(
    "mode",
    [
        "uncorrected",
        "conflict_target",
        "conflict_workbook",
        "missing",
        "invalid",
        "explicit",
    ],
)
def test_run_alignment_cli_istd_input_is_explicit_or_validated_before_raw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    batch_index, raw_dir = _write_preflight_discovery(tmp_path, ("S1",))
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    template = (
        Path(__file__).resolve().parents[1]
        / "xic_extractor"
        / "configuration"
        / "data"
        / "targets.xlsx"
    )
    monkeypatch.setattr(
        run_alignment,
        "targets_template_path",
        lambda: tmp_path / "config" / "targets.example.csv",
    )

    def no_raw(request, context=None):
        pytest.fail("preflight or invalid ISTD input reached RAW execution")

    monkeypatch.setattr(run_alignment, "run_untargeted_application", no_raw)
    extras = []
    if mode in {"uncorrected", "conflict_target", "conflict_workbook"}:
        extras = ["--allow-uncorrected"]
        if mode == "conflict_target":
            extras += ["--targets-csv", str(template)]
        elif mode == "conflict_workbook":
            extras += ["--known-istd-reference-workbook", str(tmp_path / "ref.xlsx")]
    elif mode == "invalid":
        config = tmp_path / "config"
        config.mkdir()
        (config / "targets.example.csv").write_text(
            "not,a,target,list\n",
            encoding="utf-8",
        )
    elif mode == "explicit":
        extras = ["--targets-csv", str(template)]
    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--preflight-only",
            *extras,
        ]
    )
    captured = capsys.readouterr()
    if mode == "uncorrected":
        assert code == 0
        assert "ISTD alignment: disabled (explicit --allow-uncorrected)" in captured.out
        assert "Targets CSV:" not in captured.out
    elif mode == "explicit":
        assert code == 0
        assert f"Targets CSV: {template}" in captured.out
        assert "ISTD alignment: enabled (explicit targets CSV)" in captured.out
    else:
        assert code == 2
        assert captured.err
        assert "preflight OK" not in captured.out
        if mode.startswith("conflict"):
            assert "mutually exclusive" in captured.err
        else:
            assert str(tmp_path / "config" / "targets.example.csv") in captured.err


def test_run_alignment_cli_targets_csv_must_exist(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    batch_index = tmp_path / "discovery.sqlite"
    _write_empty_discovery(batch_index)
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()

    code = run_alignment.main(
        [
            "--preset",
            "dna_dr",
            *_cli_inputs(batch_index, raw_dir, dll_dir),
            "--targets-csv",
            str(tmp_path / "non_existent.csv"),
        ]
    )
    assert code == 2
    assert "targets CSV file does not exist" in capsys.readouterr().err


@pytest.mark.parametrize("explicit_metadata", [True, False])
def test_run_alignment_cli_routes_sample_metadata_without_losing_cohorts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    explicit_metadata: bool,
) -> None:
    from tests.raw_header_fakes import install_fake_raw_headers
    from xic_extractor.sample_metadata import SampleMetadata

    install_fake_raw_headers(monkeypatch)
    batch_index = tmp_path / "discovery.sqlite"
    _write_discovery_samples(
        batch_index, [("S1", "S1.raw", "S1.csv"), ("S2", "S2.raw", "S2.csv")]
    )
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    for stem, seconds in (("S1", 600), ("S2", 0)):
        raw = raw_dir / f"{stem}.raw"
        raw.write_bytes(b"")
        os.utime(raw, (1_767_225_600 + seconds, 1_767_225_600 + seconds))
    dll_dir = tmp_path / "dll"
    dll_dir.mkdir()
    metadata = tmp_path / "sample_metadata.tsv"
    metadata.write_text(
        "schema_version\tsample_name\traw_stem\tinjection_order\tsample_role\t"
        "batch_id\tprep_batch_id\tmatrix_type\tgroup\texcluded\texclusion_reason\n"
        "sample_metadata\tQC one\tS1\t12\tpooled_qc\tbatch_A\t"
        "prep_A\ttissue\tA\tfalse\t\n"
        "sample_metadata\tStudy two\tS2\t3\tstudy_sample\tbatch_B\t"
        "prep_B\tplasma\tB\tfalse\t\n",
        encoding="utf-8",
    )
    captured: dict[str, Any] = {}

    def fake_application(request, context=None) -> AlignmentRunOutputs:
        captured.update(request=request, context=context)
        return AlignmentRunOutputs(
            matrix_tsv=None,
            cells_tsv=None,
        )

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fake_application)
    argv = [
        "--preset",
        "dna_dr",
        *_cli_inputs(batch_index, raw_dir, dll_dir),
        "--output-dir",
        str(tmp_path / "alignment"),
    ]
    if explicit_metadata:
        argv.extend(["--sample-metadata", str(metadata)])

    assert run_alignment.main(argv) == 0
    stdout = capsys.readouterr().out
    if explicit_metadata:
        assert captured["request"].sample_metadata == (
            SampleMetadata(
                sample_name="S2",
                raw_stem="S2",
                injection_order=1,
                sample_role="sample",
                batch_id="batch_B",
                prep_batch_id="prep_B",
                matrix_type="plasma",
                group="B",
            ),
            SampleMetadata(
                sample_name="S1",
                raw_stem="S1",
                injection_order=2,
                sample_role="qc",
                batch_id="batch_A",
                prep_batch_id="prep_A",
                matrix_type="tissue",
                group="A",
            ),
        )
        assert str(metadata.resolve()) in stdout
        assert "2 samples; 2 batches" in stdout
    else:
        assert captured.get("sample_metadata") is None
        assert "RAW-derived metadata" in stdout


@pytest.mark.parametrize("invalid_kind", ["role", "duplicate", "missing"])
def test_run_alignment_cli_rejects_invalid_sample_metadata_before_application(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    invalid_kind: str,
) -> None:
    batch_index, raw_dir, dll_dir = _empty_alignment_inputs(tmp_path)
    metadata = tmp_path / "sample_metadata.tsv"
    if invalid_kind != "missing":
        row = (
            "sample_metadata\tS1\tS1\t1\t"
            f"{'invalid' if invalid_kind == 'role' else 'sample'}"
            "\tbatch_A\t\t\t\tfalse\t\n"
        )
        metadata.write_text(
            "schema_version\tsample_name\traw_stem\tinjection_order\tsample_role\t"
            "batch_id\tprep_batch_id\tmatrix_type\tgroup\texcluded\texclusion_reason\n"
            + row
            + (row if invalid_kind == "duplicate" else ""),
            encoding="utf-8",
        )

    def fail_application(request, context=None) -> None:
        pytest.fail("invalid metadata reached RAW application")

    monkeypatch.setattr(run_alignment, "run_untargeted_application", fail_application)
    assert (
        run_alignment.main(
            [
                "--preset",
                "dna_dr",
                *_cli_inputs(batch_index, raw_dir, dll_dir),
                "--sample-metadata",
                str(metadata),
            ]
        )
        == 2
    )
    assert capsys.readouterr().err


def test_stop_after_grouping_writes_members_and_replay_inputs_not_a_matrix(
    tmp_path, monkeypatch, capsys
):
    import csv
    from datetime import datetime
    from types import SimpleNamespace

    from tests.cid_nl_runtime_fixtures import single_ion_discovery
    from tests.raw_header_fakes import write_sample_metadata

    raw = tmp_path / "A.raw"
    raw.write_bytes(b"synthetic injection")
    store, _ = single_ion_discovery(tmp_path, monkeypatch, (raw,), {"A": 1000})

    def header(path, _dll):
        return SimpleNamespace(
            creation_date=datetime.fromtimestamp(path.stat().st_mtime)
        )

    monkeypatch.setattr(
        "xic_extractor.untargeted_execution.batch_split.read_raw_injection_header",
        header,
    )
    output = tmp_path / "groups"
    args = [
        *_cli_inputs(store, tmp_path, tmp_path),
        "--preset",
        "dna_dr",
        "--stop-after",
        "grouping",
        "--output-dir",
        str(output),
        "--raw-workers",
        "1",
        "--raw-worker-backend",
        "thread",
        "--allow-uncorrected",
        "--save-grouping-inputs",
        "--save-backfill-inputs",
        "--save-pairing-inputs",
    ]
    assert run_alignment.main(args) == 2
    assert "batch_id" in capsys.readouterr().err
    assert not (output / "groups.tsv").exists()

    metadata = tmp_path / "batch.tsv"
    write_sample_metadata(
        metadata, [dict(sample_name="A", raw_stem="A", batch_id="batch 1")]
    )
    assert (
        run_alignment.main(
            [
                *args,
                "--sample-metadata",
                str(metadata),
                "--profile",
                "cprofile",
                "--profile-output-dir",
                str(tmp_path / "profile"),
            ]
        )
        == 0
    )
    with (output / "members.tsv").open(encoding="utf-8-sig", newline="") as f:
        (member,) = csv.DictReader(f, delimiter="\t")
    assert member["sample_stem"] == "A"
    assert float(member["mz"]) == pytest.approx(500)
    assert float(member["observed_rt"]) == pytest.approx(7.8)
    assert not (output / "alignment_matrix.tsv").exists()
    assert (output / "grouping-inputs.json.gz").is_file()
    assert any((output / "backfill-inputs").iterdir())
    assert (output / "pairing-inputs/batch-1.pickle.gz").is_file()
    assert pstats.Stats(str(tmp_path / "profile/profile.prof")).total_calls > 0
    assert (tmp_path / "profile/profile_top.txt").stat().st_size > 0


def test_saved_matrix_inputs_require_completed_cells(capsys):
    with pytest.raises(SystemExit) as error:
        run_alignment.main(
            [
                "--preset",
                "dna_dr",
                "--discovery",
                "unused.csv",
                "--raw-dir",
                "unused",
                "--dll-dir",
                "unused",
                "--output-dir",
                "unused",
                "--stop-after",
                "grouping",
                "--save-matrix-inputs",
            ]
        )
    assert error.value.code == 2
    assert (
        "--save-matrix-inputs requires a complete Alignment run"
        in capsys.readouterr().err
    )
