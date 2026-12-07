from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.matrix_curation_fixtures import (
    SAMPLES,
    _run,
    alignment_output,
    sample_payload,
    sample_rows,
    write_cell_evidence,
    write_matrix_identity_metadata,
)
from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
from xic_extractor.tabular_io import read_tsv_with_header_snapshot, write_tsv

OUTPUT_FILES = {
    "analysis_matrix.tsv",
    "feature_decisions.tsv",
    "sample_metadata.tsv",
    "matrix_curation_summary.json",
}


def _inputs(tmp_path: Path) -> tuple[Path, Path]:
    source = alignment_output(tmp_path / "alignment")
    samples = tmp_path / "samples.tsv"
    write_tsv(samples, sample_rows(), SAMPLE_METADATA_COLUMNS)
    return source, samples


def _files(folder: Path) -> list[Path]:
    return sorted(path for path in folder.iterdir())


def _curate_nucleosides(source, output, listing=None):
    from scripts.run_matrix_curation import main

    args = [
        "--source-dir",
        str(source),
        "--output-dir",
        str(output),
        "--known-nucleosides",
    ]
    if listing is not None:
        args.extend(["--nucleoside-list", str(listing)])
    return main(args)


def _write_features(tmp_path, observations):
    from xic_extractor.output.alignment.matrix_output_contract import (
        public_matrix_mz_text,
    )

    matrix = [
        {"Mz": public_matrix_mz_text(mz), "RT": str(rt), "S": str(i)}
        for i, (mz, rt) in enumerate(observations, 1)
    ]
    path = tmp_path / "alignment_matrix.tsv"
    write_tsv(path, matrix, ("Mz", "RT", "S"))
    write_matrix_identity_metadata(
        path, [(f"F{i:06d}", mz) for i, (mz, _) in enumerate(observations, 1)]
    )
    return matrix


@pytest.mark.parametrize(
    "same_matrix", [False, True], ids=["different-matrix", "different-attempt"]
)
def test_foreign_explanation_cannot_supply_cells_to_matrix_curation(
    tmp_path, same_matrix, capsys
):
    from scripts.run_matrix_curation import main
    from xic_extractor.alignment_explanation.errors import ExplanationError
    from xic_extractor.diagnostics.duplicate_quantification import read_published_cells
    from xic_extractor.matrix_curation.steps import CellEvidence
    from xic_workbench.matrix_curation import describe_source

    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    b.mkdir()
    _write_features(a, [(300.0, 2.0)])
    _write_features(b, [(300.0 if same_matrix else 400.0, 2.0)])
    if same_matrix:
        run = a / "alignment_run_metadata.json"
        metadata = json.loads(run.read_text("utf-8"))
        run.write_text(json.dumps({**metadata, "processing_attempt_id": "A"}), "utf-8")
    report = write_cell_evidence(
        b, {"F000001": {"S": CellEvidence("detected", 1.0, 2.0)}}, attempt_id="B"
    )
    assert [(c.feature_id, c.sample, c.value) for c in read_published_cells(b)] == [
        ("F000001", "S", 1.0)
    ]
    shutil.copyfile(report, a / report.name)

    output = tmp_path / "curated"
    status = main(
        ["--source-dir", str(a), "--same-compound", "--output-dir", str(output)]
    )
    assert status == 2
    assert not output.exists()
    expected = "不同的分析" if same_matrix else "SHA-256"
    assert expected in capsys.readouterr().err
    steps = describe_source(tmp_path, {"source_dir": str(a)})["steps"]
    assert expected in next(
        s["unavailable_reason"] for s in steps if s["key"] == "same_compound"
    )
    with pytest.raises(ExplanationError, match=expected):
        read_published_cells(a)


def test_cli_excludes_only_matching_nucleosides_without_sample_data(tmp_path):
    source = alignment_output(tmp_path / "alignment")
    listing = tmp_path / "windows.tsv"
    listing.write_text(
        "label\tmz\texpected_rt_min\nB\t101\t1.75\nA\t101\t3.25\nB\t101\t2.5\n"
        "late\t102\t3.26\n",
        encoding="utf-8",
    )
    output = tmp_path / "result"
    result = _run(
        source,
        None,
        output,
        "--nucleoside-list",
        str(listing),
        "--known-nucleosides",
        presence=False,
    )
    assert result.returncode == 0, result.stderr
    _, decisions, _ = read_tsv_with_header_snapshot(output / "feature_decisions.tsv")
    assert [r["known_nucleosides_label"] for r in decisions] == ["A;B", "", "", ""]
    assert [r["decision"] for r in decisions] == ["drop", "keep", "keep", "keep"]
    assert decisions[0]["decision_reason"] == "dropped_by:known_nucleosides"
    assert not decisions[0]["istd_label"]


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        ("missing", "windows.tsv"),
        ("", "沒有資料列"),
        (" \t101\t1\t3\t", "label"),
        ("x\t0\t1\t3\t", "mz"),
        ("x\tNaN\t1\t3\t", "mz"),
        ("x\t101\tinf\t3\t", "rt_min"),
        ("x\t101\t1\t\t2", "rt_max"),
        ("x\t101\t\t3\t2", "rt_min"),
        ("x\t101\t3\t3\t2", "rt_max"),
        ("x\t101\t\t\t", "expected_rt_min"),
        ("x\t101\t\t\tbogus", "expected_rt_min"),
    ],
)
def test_enabled_nucleoside_step_rejects_bad_list_before_export(
    tmp_path, row, problem, capsys
):

    source = alignment_output(tmp_path / "alignment")
    output = tmp_path / "result"
    listing = tmp_path / "windows.tsv"
    if row != "missing":
        listing.write_text(
            "label\tmz\trt_min\trt_max\texpected_rt_min\n" + row, encoding="utf-8"
        )
    assert _curate_nucleosides(source, output, listing) == 2
    assert problem in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.parametrize(
    ("method", "bound"),
    [
        ({"DNA_dR": 116.0474}, True),
        ({"RNA_ribose": 132.0423}, True),
        ({"RNA_MeR": 146.0579}, True),
        ({"DNA_dR": 116.0474, "RNA_ribose": 132.0423}, True),
        ({"DNA_dR": 116.0474}, False),
        (None, False),
    ],
)
def test_nucleoside_windows_follow_published_method_unless_replaced(
    tmp_path, method, bound
):
    from tests.alignment_explanation_fixtures import explanation_summary
    from xic_extractor.alignment_explanation.writer import ExplanationReportWriter
    from xic_extractor.tabular_io import file_sha256
    from xic_workbench.matrix_curation import describe_source

    _write_features(tmp_path, [(268.1040, 14.5), (268.1040, 18.5)])
    if method is not None:
        with ExplanationReportWriter(
            tmp_path / "alignment_explanation.sqlite"
        ) as writer:
            writer.finalize(
                explanation_summary(
                    {
                        "neutral_loss_by_tag": method,
                        "samples": [{"sample_key": "S"}],
                        "matrix_sha256": file_sha256(
                            tmp_path / "alignment_matrix.tsv", uppercase=False
                        )
                        if bound
                        else "0" * 64,
                    },
                )
            )
    available = bound and method == {"DNA_dR": 116.0474}
    info = describe_source(tmp_path, {"source_dir": str(tmp_path)})
    step = next(s for s in info["steps"] if s["key"] == "known_nucleosides")
    assert (not step["unavailable_reason"]) == available
    if available:
        assert "DNA dR" in step["list_label"]
    custom = tmp_path / "late.tsv"
    custom.write_text(
        "label\tmz\texpected_rt_min\nlate\t268.1040\t18.5\n", encoding="utf-8"
    )
    for name, listing, labels in [
        ("builtin", None, ["dG", ""]),
        ("override", custom, ["", "late"]),
    ]:
        output = tmp_path / name
        status = _curate_nucleosides(tmp_path, output, listing)
        if name == "builtin" and not available:
            assert status == 2 and not output.exists()
            continue
        assert status == 0
        _, decisions, _ = read_tsv_with_header_snapshot(
            output / "feature_decisions.tsv"
        )
        assert [r["known_nucleosides_label"] for r in decisions] == labels
        assert [r["decision"] for r in decisions] == [
            "drop" if label else "keep" for label in labels
        ]


@pytest.mark.parametrize("reorder", [False, True])
def test_membership_uses_bound_full_precision_mass_and_rt_not_id_or_order(
    tmp_path, reorder
):
    observations = [
        (1562.484375, 4),
        (1562.515625, 6),
        (1562.484374, 5),
        (1562.515626, 5),
        (1562.5, 6.01),
        (1562.5, 12),
    ]
    if reorder:
        observations.reverse()
    matrix = _write_features(tmp_path, observations)
    listing = tmp_path / "windows.tsv"
    listing.write_text(
        "label\tmz\trt_min\trt_max\texpected_rt_min\nx\t1562.5\t4\t6\t12\n",
        encoding="utf-8",
    )
    output = tmp_path / "result"
    assert _curate_nucleosides(tmp_path, output, listing) == 0
    _, selected, _ = read_tsv_with_header_snapshot(output / "analysis_matrix.tsv")
    assert selected == [
        r
        for r, observation in zip(matrix, observations, strict=True)
        if observation not in {(1562.484375, 4), (1562.515625, 6)}
    ]

    replacement = matrix.copy()
    replacement[0] = {**matrix[0], "S": "100"}
    write_tsv(tmp_path / "alignment_matrix.tsv", replacement, ("Mz", "RT", "S"))
    rejected = tmp_path / "rejected"
    assert _curate_nucleosides(tmp_path, rejected, listing) == 2
    assert not rejected.exists()


def test_cli_keeps_original_rows_and_records_each_decision(tmp_path):
    source, samples = _inputs(tmp_path)
    inputs = [*_files(source), samples]
    original_bytes = [path.read_bytes() for path in inputs]
    output = tmp_path / "curated"
    result = _run(source, samples, output)
    assert result.returncode == 0, result.stderr
    assert [path.read_bytes() for path in inputs] == original_bytes
    assert {path.name for path in output.iterdir()} == OUTPUT_FILES
    source_header, source_rows, _ = read_tsv_with_header_snapshot(
        source / "alignment_matrix.tsv"
    )
    header, selected, _ = read_tsv_with_header_snapshot(output / "analysis_matrix.tsv")
    assert header == source_header
    assert selected == [source_rows[1], source_rows[2]]
    decision_header, decisions, _ = read_tsv_with_header_snapshot(
        output / "feature_decisions.tsv"
    )
    assert decision_header == (
        "source_matrix_row_index",
        "feature_id",
        "Mz",
        "RT",
        "istd_label",
        "presence_rate_Tumor",
        "presence_rate_Normal",
        "qc_presence_rate",
        "group_presence_decision",
        "group_presence_reason",
        "decision",
        "decision_reason",
    )
    assert [row["source_matrix_row_index"] for row in decisions] == [
        "1",
        "2",
        "3",
        "4",
    ]
    assert [row["feature_id"] for row in decisions] == [
        "F000001",
        "F000002",
        "F000003",
        "F000004",
    ]
    assert [row["Mz"] for row in decisions] == [row["Mz"] for row in source_rows]
    assert [
        (
            row["presence_rate_Tumor"],
            row["presence_rate_Normal"],
            row["qc_presence_rate"],
            row["group_presence_reason"],
        )
        for row in decisions
    ] == [
        ("0.5000", "0.0000", "1.0000", "no_positive_gate_passed"),
        ("0.0000", "1.0000", "1.0000", "mnar"),
        ("1.0000", "1.0000", "1.0000", "stable"),
        ("0.0000", "0.0000", "1.0000", "no_positive_gate_passed"),
    ]
    assert [row["decision"] for row in decisions] == ["drop", "keep", "keep", "drop"]
    assert [row["decision_reason"] for row in decisions] == [
        "dropped_by:group_presence",
        "kept_by_all_steps",
        "kept_by_all_steps",
        "dropped_by:group_presence",
    ]
    assert {row["istd_label"] for row in decisions} == {""}
    _, matched, _ = read_tsv_with_header_snapshot(output / "sample_metadata.tsv")
    assert [row["matrix_column"] for row in matched] == list(SAMPLES)
    assert [row["sample_name"] for row in matched] == [
        f"sample_{name}" for name in SAMPLES
    ]
    summary = json.loads(
        (output / "matrix_curation_summary.json").read_text(encoding="utf-8")
    )
    assert summary["steps"] == [
        {
            "key": "group_presence",
            "preset": "default",
            "parameters": {
                "stable": True,
                "stable_min": 0.33,
                "mnar": True,
                "mnar_high": 0.8,
                "mnar_low": 0.2,
                "qc": True,
                "qc_min": 0.25,
            },
            "groups": {"Tumor": 2, "Normal": 1},
            "qc_sample_count": 1,
            "gate_counts": {"stable": 1, "mnar": 1, "qc_deleted": 0},
            "kept_feature_count": 2,
            "input_feature_count": 4,
            "removed_feature_count": 2,
        }
    ]
    assert summary["istd"] == {
        "source": "",
        "standard_count": 0,
        "protected_feature_count": 0,
    }
    assert summary["inputs"]["sample_metadata"] == str(samples)
    assert (summary["feature_count"], summary["kept_feature_count"]) == (4, 2)
    assert summary["sample_count"] == len(SAMPLES)


def test_cli_preset_sets_every_gate(tmp_path):
    """Loose: Stable 0.2, MNAR 0.3/0.1, QC 0; row 1 (Tumor 0.5, Normal 0) is MNAR."""
    source, samples = _inputs(tmp_path)
    output = tmp_path / "curated"
    result = _run(source, samples, output, "--group-presence", "loose", presence=False)
    assert result.returncode == 0, result.stderr
    _, decisions, _ = read_tsv_with_header_snapshot(output / "feature_decisions.tsv")
    assert [row["group_presence_reason"] for row in decisions] == [
        "mnar",
        "mnar",
        "stable",
        "no_positive_gate_passed",
    ]
    (step,) = json.loads(
        (output / "matrix_curation_summary.json").read_text(encoding="utf-8")
    )["steps"]
    assert (step["preset"], step["parameters"]) == (
        "loose",
        {
            "stable": True,
            "stable_min": 0.2,
            "mnar": True,
            "mnar_high": 0.3,
            "mnar_low": 0.1,
            "qc": True,
            "qc_min": 0.0,
        },
    )
    rejected = tmp_path / "rejected"
    args = ("--group-presence", "lenient")
    assert _run(source, samples, rejected, *args, presence=False).returncode == 2
    assert not rejected.exists()


@pytest.mark.parametrize("threshold", ["nan", -0.1, 1.1, None])
def test_adjusted_threshold_must_be_between_zero_and_one(tmp_path, threshold):
    from xic_extractor.matrix_curation.export import prepare_matrix_curation
    from xic_extractor.matrix_curation.source import (
        locate_curation_source,
        read_sample_metadata_file,
    )

    folder, samples = _inputs(tmp_path)
    with pytest.raises(ValueError, match="Stable 門檻必須介於 0 與 1"):
        prepare_matrix_curation(
            source=locate_curation_source(folder),
            sample_metadata=read_sample_metadata_file(samples),
            sample_source=str(samples),
            steps={"group_presence": {"stable_min": threshold}},
        )


def test_cli_rejects_unbound_samples_and_no_eligible_samples(tmp_path):
    source, samples = _inputs(tmp_path)
    header, metadata, _ = read_tsv_with_header_snapshot(samples)
    write_tsv(samples, [row for row in metadata if row["raw_stem"] != "S1"], header)
    output = tmp_path / "curated"
    result = _run(source, samples, output)
    assert result.returncode == 2
    assert "S1" in result.stderr
    assert not output.exists()
    for row in metadata:
        row["sample_role"] = "unknown"
    write_tsv(samples, metadata, header)
    result = _run(source, samples, output)
    assert result.returncode == 2
    assert "sample_role=sample" in result.stderr
    assert not output.exists()


def test_cli_names_study_samples_without_a_group(tmp_path):
    source, samples = _inputs(tmp_path)
    header, metadata, _ = read_tsv_with_header_snapshot(samples)
    for row in metadata:
        if row["raw_stem"] == "S2":
            row["group"] = ""
    write_tsv(samples, metadata, header)
    output = tmp_path / "curated"
    result = _run(source, samples, output)
    assert result.returncode == 2
    assert "1 個研究樣本沒有組別：sample_S2" in result.stderr
    assert not output.exists()


def test_cli_does_not_overwrite_existing_output(tmp_path):
    source, samples = _inputs(tmp_path)
    output = tmp_path / "curated"
    output.mkdir()
    marker = output / "analysis_matrix.tsv"
    marker.write_text("existing result")
    result = _run(source, samples, output)
    assert result.returncode == 2
    assert marker.read_text() == "existing result"


def test_describe_steps_reads_only_a_valid_header(tmp_path):
    import csv

    from xic_workbench.matrix_curation import describe_source

    folder = alignment_output(tmp_path / "alignment")
    matrix = folder / "alignment_matrix.tsv"
    with matrix.open("a", encoding="utf-8") as stream:
        stream.write("9" * 200 + "\n")
    previous = csv.field_size_limit(100)
    try:
        assert describe_source(tmp_path / "config", {"source_dir": str(folder)})[
            "steps"
        ]
        matrix.write_text("Mz\tSample A\n")
        with pytest.raises(ValueError, match="missing required columns: RT"):
            describe_source(tmp_path / "config", {"source_dir": str(folder)})
    finally:
        csv.field_size_limit(previous)


def test_workbench_sample_data_never_uses_imported_reader_paths(tmp_path, monkeypatch):
    from xic_workbench.matrix_curation import describe_source
    from xic_workbench.samples import save_batch_samples

    config = tmp_path / "config"
    raw_dir = tmp_path / "raw"
    source = alignment_output(tmp_path / "alignment", raw_dir=raw_dir)
    monkeypatch.setattr(
        "xic_extractor.raw.sequence.read_analysis_set",
        lambda *_args, **_kwargs: pytest.fail("Workbench opened imported RAW metadata"),
    )

    def detect(**values):
        return describe_source(config, {"source_dir": str(source), **values})

    missing = detect()
    assert missing["sample_source"] is None

    def presence(detection):
        return next(
            step for step in detection["steps"] if step["key"] == "group_presence"
        )

    assert "找不到本次分析的樣本資訊" in presence(missing)["unavailable_reason"]

    raw_dir.mkdir()
    still_missing = detect()
    assert still_missing["sample_source"] is None
    assert "找不到本次分析的樣本資訊" in presence(still_missing)["unavailable_reason"]

    confirmed = save_batch_samples(config, raw_dir, sample_payload())["path"]
    assert detect()["sample_source"] == {"kind": "confirmed", "label": confirmed}
    write_tsv(source / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)
    assert detect()["sample_source"]["kind"] == "run"

    rows = sample_rows()
    for row in rows:
        if row["raw_stem"] == "S1":
            row["sample_role"] = "qc"
    samples = tmp_path / "samples.tsv"
    write_tsv(samples, rows, SAMPLE_METADATA_COLUMNS)
    chosen = detect(sample_metadata_path=str(samples))
    assert chosen["sample_source"] == {"kind": "file", "label": str(samples)}
    assert chosen["study_sample_count"] == 2
    assert Path(chosen["output_dir"]).parent == source


def test_differing_folder_sample_settings_are_offered_not_used(tmp_path):
    from xic_workbench.matrix_curation import describe_source
    from xic_workbench.samples import save_batch_samples

    config = tmp_path / "config"
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    source = alignment_output(tmp_path / "alignment", raw_dir=raw_dir)
    write_tsv(source / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)

    def detect(**values):
        return describe_source(config, {"source_dir": str(source), **values})

    payload = sample_payload()
    save_batch_samples(config, raw_dir, payload)
    assert detect()["current_samples"] == ""

    for row in payload:
        if row["sample_role"] == "sample" and not row["excluded"]:
            row["group"] = "Regrouped"
    confirmed = save_batch_samples(config, raw_dir, payload)["path"]
    detection = detect()
    assert detection["sample_source"]["kind"] == "run"
    assert detection["current_samples"] == confirmed
    chosen = detect(sample_metadata_path=confirmed)
    assert chosen["sample_source"] == {"kind": "file", "label": confirmed}
    assert chosen["current_samples"] == ""


def test_run_samples_requires_an_explicit_reader_directory(tmp_path, monkeypatch):
    from xic_extractor.matrix_curation.source import (
        locate_curation_source,
        read_run_samples,
    )
    from xic_workbench.samples import from_payload

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    folder = alignment_output(tmp_path / "alignment", raw_dir=raw_dir)
    source = locate_curation_source(folder)
    imported_dll_dir = Path(
        json.loads((folder / "alignment_run_metadata.json").read_text())["dll_dir"]
    )
    header_reads = []

    def read_analysis_set(root, dll_dir, **_kwargs):
        header_reads.append((root, dll_dir))
        return SimpleNamespace(sample_metadata=from_payload(sample_payload()))

    monkeypatch.setattr(
        "xic_extractor.raw.sequence.read_analysis_set", read_analysis_set
    )

    assert read_run_samples(source) is None
    trusted_dll_dir = tmp_path / "trusted-reader"
    assert trusted_dll_dir != imported_dll_dir
    rows = read_run_samples(source, dll_dir=trusted_dll_dir)

    assert rows == from_payload(sample_payload())
    assert header_reads == [(raw_dir, trusted_dll_dir)]


def test_read_run_samples_uses_the_saved_snapshot_without_raw(tmp_path):
    from xic_extractor.matrix_curation.source import (
        locate_curation_source,
        read_run_samples,
    )

    folder = alignment_output(tmp_path / "alignment")
    saved = sample_rows()
    saved[0]["group"] = "original batch"
    write_tsv(folder / "sample_metadata.tsv", saved, SAMPLE_METADATA_COLUMNS)
    source = locate_curation_source(folder)
    rows = read_run_samples(source)
    assert rows is not None and len(rows) == len(saved)
    assert rows[0].group == "original batch"


def test_workbench_exports_the_same_tables_as_the_cli(tmp_path):
    import time

    from tests.workbench_lifecycle_fixtures import _launch, _request
    from xic_workbench.samples import save_batch_samples

    config = tmp_path / "config"
    raw_dir = tmp_path / "raw"
    source = alignment_output(tmp_path / "alignment", raw_dir=raw_dir)
    save_batch_samples(config, raw_dir, sample_payload())
    with _launch(config) as (_process, url):
        values = {
            "source_dir": str(source),
            "steps": {"group_presence": {}},
        }
        status, preview = _request(url, "/api/matrix-curation/preview", values)
        assert status == 200 and preview["kept"] == 2, preview
        status, state = _request(
            url,
            "/api/analysis/start",
            {
                "kind": "curation",
                "values": {"preview_id": preview["preview_id"]},
            },
        )
        assert status == 202, state
        deadline = time.monotonic() + 20
        while state["job"]["status"] in {"running", "cancelling"}:
            assert time.monotonic() < deadline, state
            time.sleep(0.02)
            status, state = _request(url, "/api/analysis")
            assert status == 200, state
        job = state["job"]
    assert job["status"] == "succeeded", job
    output = Path(job["result"]["output_dir"])
    assert output.parent == source
    assert (job["result"]["feature_count"], job["result"]["kept_feature_count"]) == (
        4,
        2,
    )
    _, rows, _ = read_tsv_with_header_snapshot(output / "analysis_matrix.tsv")
    assert [row["Mz"] for row in rows] == ["102.0000", "103.0000"]
    samples = tmp_path / "samples.tsv"
    write_tsv(samples, sample_rows(), SAMPLE_METADATA_COLUMNS)
    cli_output = tmp_path / "cli"
    result = _run(source, samples, cli_output)
    assert result.returncode == 0, result.stderr
    for name in OUTPUT_FILES - {"matrix_curation_summary.json"}:
        assert (output / name).read_bytes() == (cli_output / name).read_bytes()


@pytest.mark.parametrize("protected", [False, True])
def test_preview_matches_export_without_writing_or_changing_inputs(tmp_path, protected):
    from xic_extractor.matrix_curation.export import prepare_matrix_curation
    from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow
    from xic_extractor.matrix_curation.source import (
        locate_curation_source,
        read_sample_metadata_file,
    )

    folder, samples = _inputs(tmp_path)
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    evaluation = prepare_matrix_curation(
        source=locate_curation_source(folder),
        sample_metadata=read_sample_metadata_file(samples),
        sample_source=str(samples),
        steps={"group_presence": {}},
        istd_windows=(MzRtWindow("blank-only", 104, 2, 3),) if protected else (),
    )
    preview = evaluation.preview
    assert {
        str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    } == before
    assert preview["kept"] == 2 + protected
    assert preview["removed"] == 2 - protected
    step = preview["steps"][0]
    assert (step["groups"], step["qc_sample_count"], step["gate_counts"]) == (
        {"Tumor": 2, "Normal": 1},
        1,
        {"stable": 1, "mnar": 1, "qc_deleted": 0},
    )
    assert step["protected"] == int(protected)
    assert step["undetermined"] == 0
    output = tmp_path / "export"
    evaluation.write_to(output)
    _, rows, _ = read_tsv_with_header_snapshot(output / "analysis_matrix.tsv")
    assert len(rows) == preview["kept"]
    assert [row["Mz"] for row in rows] == (
        ["102.0000", "103.0000", "104.0000"] if protected else ["102.0000", "103.0000"]
    )


@pytest.fixture
def curation_request(tmp_path):
    source, samples = _inputs(tmp_path)
    return {
        "source_dir": str(source),
        "sample_metadata_path": str(samples),
        "steps": {"group_presence": {}},
    }


def test_earlier_preview_cannot_replace_a_newer_one(
    tmp_path, monkeypatch, curation_request
):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event

    from xic_workbench.application import create_workspace
    from xic_workbench.errors import CurationPreviewStale

    with (
        closing(create_workspace(config_dir=tmp_path / "config")) as ws,
        ThreadPoolExecutor() as pool,
    ):
        first = ws.preview_curation(curation_request)
        entered, release = Event(), Event()
        evaluate = ws.analysis.curation.preview_curation

        def delayed(config, values):
            if values is curation_request:
                entered.set()
                assert release.wait(5)
            return evaluate(config, values)

        monkeypatch.setattr(ws.analysis.curation, "preview_curation", delayed)
        slow = pool.submit(ws.preview_curation, curation_request)
        try:
            assert entered.wait(5)
            with pytest.raises(CurationPreviewStale):
                ws.start_analysis("curation", {"preview_id": first["preview_id"]})
            latest = ws.preview_curation(dict(curation_request))
        finally:
            release.set()
        with pytest.raises(CurationPreviewStale):
            slow.result(timeout=5)
        assert ws.start_analysis("curation", {"preview_id": latest["preview_id"]})[
            "job"
        ]


@pytest.mark.parametrize(
    "filename, before, after",
    [
        ("alignment_matrix.tsv", b"101.0000", b"100.0000"),
        ("alignment_run_metadata.json", b"F000001", b"F100001"),
    ],
)
def test_export_rejects_a_replaced_source_even_with_same_timestamp(
    tmp_path, curation_request, filename, before, after
):
    import os

    from tests.workbench_http import workbench_client
    from xic_workbench.application import create_workspace

    with workbench_client(create_workspace(config_dir=tmp_path / "config")) as request:

        def export(preview):
            return request(
                "/api/analysis/start", {"kind": "curation", "values": preview}
            )[:2]

        assert export({})[0] == 409
        _, preview, _ = request("/api/matrix-curation/preview", curation_request)
        path = Path(curation_request["source_dir"]) / filename
        stat = path.stat()
        path.write_bytes(path.read_bytes().replace(before, after, 1))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        status, error = export({"preview_id": preview["preview_id"]})
        assert status == 409 and error["code"] == "curation_preview_stale"
        status, fresh, _ = request("/api/matrix-curation/preview", curation_request)
        if filename == "alignment_matrix.tsv":
            assert status == 400 and "SHA-256" in fresh["error"]
        else:
            assert (
                status == 200 and export({"preview_id": fresh["preview_id"]})[0] == 202
            )


def test_published_curation_reads_the_export_and_says_why_each_row_left(tmp_path):
    from xic_extractor.matrix_curation.published import (
        Removal,
        read_published_curation,
    )

    source, samples = _inputs(tmp_path)
    output = tmp_path / "curated"
    assert _run(source, samples, output).returncode == 0

    curation = read_published_curation(output)

    assert curation.source_dir == source.resolve()
    assert curation.matrix_path == output / "analysis_matrix.tsv"
    assert curation.removed == {
        "F000001": Removal(
            "各組檢出率 Tumor 0.5000、Normal 0.0000，未通過 Stable 或 MNAR",
            "group_presence",
        ),
        "F000004": Removal(
            "各組檢出率 Tumor 0.0000、Normal 0.0000，未通過 Stable 或 MNAR",
            "group_presence",
        ),
    }


def test_same_compound_reasons_name_the_relation_and_the_kept_row(tmp_path):
    from tests.matrix_curation_fixtures import published_curation
    from xic_extractor.matrix_curation.published import (
        KeptFeature,
        Removal,
        read_published_curation,
    )

    def removed(feature_id, reason, representative, relation, via):
        return {
            "feature_id": feature_id,
            "same_compound_reason": reason,
            "same_compound_representative_feature_id": representative,
            "same_compound_relation": relation,
            "same_compound_via_feature_ids": via,
            "decision": "drop",
            "decision_reason": "dropped_by:same_compound",
        }

    folder = published_curation(
        tmp_path / "curated",
        tmp_path,
        [
            {"feature_id": "F1", "Mz": "250.1234", "decision": "keep"},
            removed("F2", "derived_through_group", "F1", "13C_M+1|[M+Na]+", "F4;F56"),
            removed(
                "F3",
                "derived_representative_undetermined",
                "",
                "[M+Mg+HCOO]+|[M+Na]+",
                "F20;F181",
            ),
            removed(
                "F5",
                "non_protonated_ion_family",
                "F72",
                "ion_family:[3M-H+Mg]+",
                "F822",
            ),
            removed(
                "F6", "non_protonated_ion_family", "", "ion_family:[M+Na]+", "F181;F225"
            ),
        ],
    )

    assert read_published_curation(folder).removed == {
        "F2": Removal("13C 同位素、[M+Na]+", "several", KeptFeature("F1", 250.1234)),
        "F3": Removal("[M+Mg+HCOO]+、[M+Na]+，代表特徵未定", "several"),
        "F5": Removal("[3M-H+Mg]+", "multimer", KeptFeature("F72", None)),
        "F6": Removal("[M+Na]+，沒有保留的 [M+H]+", "cation_adduct"),
    }


def test_reopening_reuses_preview_but_rechecks_a_changed_matrix(tmp_path, monkeypatch):
    from tests.matrix_curation_fixtures import sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv
    from xic_workbench import matrix_curation

    folder = alignment_output(tmp_path / "alignment")
    write_tsv(folder / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)
    calls = []
    evaluate = matrix_curation.prepare_matrix_curation

    def counted(**kwargs):
        calls.append(1)
        return evaluate(**kwargs)

    monkeypatch.setattr(matrix_curation, "prepare_matrix_curation", counted)
    values = {
        "source_dir": str(folder),
        "steps": {"group_presence": {}},
    }
    first = matrix_curation.preview_curation(tmp_path / "config", values)
    assert matrix_curation.preview_curation(tmp_path / "config", values) is first
    assert len(calls) == 1
    matrix = folder / "alignment_matrix.tsv"
    matrix.write_text(matrix.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        matrix_curation.preview_curation(tmp_path / "config", values)
    assert len(calls) == 2


def test_review_labels_each_removing_step_as_the_step_names_itself():
    from xic_extractor.matrix_curation.export import STEPS
    from xic_extractor.matrix_curation.published import STEP_LABELS

    assert STEP_LABELS == {
        step.key: step.label for step in STEPS if step.key != "same_compound"
    }
