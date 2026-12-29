import csv
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from openpyxl import Workbook

from tests.untargeted_full_flow_fixtures import (
    FULL_FLOW_EXECUTION,
    install_full_flow_raws,
)
from tools.diagnostics.compare_run_outputs import compare_run_outputs, main
from xic_extractor.alignment_explanation.matrix_rows import metadata_bytes
from xic_extractor.applications.untargeted.full_analysis import (
    FullAnalysisRequest,
    UntargetedAnalysis,
)
from xic_extractor.matrix_curation.export import prepare_matrix_curation
from xic_extractor.matrix_curation.source import locate_curation_source
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.tabular_io import write_tsv


def _run(root: Path, *, area: str, attempt: str, log: str = "log") -> Path:
    alignment = root / "alignment"
    alignment.mkdir(parents=True)
    (alignment / "alignment_matrix.tsv").write_text(
        f"mz\tS1\n242.1\t{area}\n", encoding="utf-8", newline="\n"
    )
    (root / "run.log").write_text(log, encoding="utf-8")
    with closing(sqlite3.connect(alignment / "alignment_explanation.sqlite")) as db:
        db.execute("CREATE TABLE run (id INTEGER, processing_attempt_id TEXT)")
        db.execute("CREATE TABLE cell (sample TEXT, area TEXT)")
        db.execute("INSERT INTO run VALUES (1, ?)", (attempt,))
        db.execute("INSERT INTO cell VALUES ('S1', ?)", (area,))
        db.commit()
    return root


def test_runs_that_differ_only_in_attempt_id_and_logs_match(tmp_path: Path, capsys):
    before = _run(tmp_path / "before", area="100", attempt="a", log="first")
    after = _run(tmp_path / "after", area="100", attempt="b", log="second")

    assert compare_run_outputs(before, after) == []
    assert main([str(before), str(after)]) == 0
    assert "alignment/alignment_matrix.tsv" in capsys.readouterr().out


@pytest.mark.parametrize("folder", ["runs", "結果 50%20 #2"])
def test_a_changed_value_is_reported_in_the_table_and_the_database(
    tmp_path: Path, folder: str
):
    tmp_path /= folder
    before = _run(tmp_path / "before", area="100", attempt="a")
    after = _run(tmp_path / "after", area="101", attempt="a")

    assert compare_run_outputs(before, after) == [
        "alignment/alignment_explanation.sqlite: table cell differs (1 and 1 rows)",
        "alignment/alignment_matrix.tsv: contents differ",
    ]
    assert main([str(before), str(after)]) == 1


def test_an_output_on_one_side_only_and_an_empty_pair_both_fail(tmp_path: Path):
    before = _run(tmp_path / "before", area="100", attempt="a")
    after = _run(tmp_path / "after", area="100", attempt="a")
    (after / "alignment" / "alignment_matrix.tsv").unlink()

    assert compare_run_outputs(before, after) == [
        f"alignment/alignment_matrix.tsv: only in {before}"
    ]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty), str(empty)]) == 1


def test_delta_mass_compares_published_candidates_even_when_discovery_matches(tmp_path):
    before = tmp_path / "before"
    before.mkdir()
    with closing(sqlite3.connect(before / "discovery.sqlite")) as db:
        db.execute("CREATE TABLE delta_mass_run (method TEXT)")
        db.execute("INSERT INTO delta_mass_run VALUES ('survey')")
        db.commit()
    (before / "delta_mass_candidates.csv").write_text("sample,candidate_id\na,1\nb,2\n")
    after = Path(shutil.copytree(before, tmp_path / "after"))
    (after / "delta_mass_candidates.csv").write_text("sample,candidate_id\na,1\n")

    assert compare_run_outputs(before, after) == [
        "delta_mass_candidates.csv: contents differ"
    ]
    assert main([str(before), str(after)]) == 1


def test_dda_compares_import_csvs_and_report_not_other_csv_or_text(tmp_path):
    before = tmp_path / "before"
    before.mkdir()
    (before / "exclusion_report.txt").write_text("generated exclusion report\n")
    (before / "long-rt.csv").write_text(
        "Compound,m/z,t start (min),t stop (min)\nblank,300.1,8.0,9.0\n"
    )
    (before / "short.csv").write_text("Compound,m/z\nblank,301.1\n")
    after = Path(shutil.copytree(before, tmp_path / "after"))
    (after / "side-notes.csv").write_text("arbitrary,notes\n")
    (after / "log.txt").write_text("irrelevant\n")

    assert main([str(before), str(after)]) == 0

    (after / "long-rt.csv").write_text(
        "Compound,m/z,t start (min),t stop (min)\nblank,400.1,8.0,9.0\n"
    )
    (after / "short.csv").unlink()
    (after / "extra.csv").write_text("Compound,m/z\nblank,302.1\n")
    (after / "exclusion_report.txt").write_text("different exclusion report\n")

    assert compare_run_outputs(before, after) == [
        f"short.csv: only in {before}",
        f"extra.csv: only in {after}",
        "exclusion_report.txt: contents differ",
        "long-rt.csv: contents differ",
    ]


def test_an_exclusion_report_without_any_import_files_is_not_a_match(tmp_path):
    (tmp_path / "exclusion_report.txt").write_text("incomplete run\n")

    assert main([str(tmp_path), str(tmp_path)]) == 1


def test_tissue_outputs_include_cross_batch_but_not_replay_or_discovery_parts(tmp_path):
    before = _run(tmp_path / "before", area="100", attempt="a")
    (before / "discovery" / ".discovery-parts").mkdir(parents=True)
    shutil.copyfile(
        before / "alignment" / "alignment_explanation.sqlite",
        before / "discovery" / "discovery.sqlite",
    )
    (before / "alignment" / "alignment_batch_correspondence.tsv").write_text(
        "partner\nB1\n"
    )
    after = Path(shutil.copytree(before, tmp_path / "after"))
    (after / "discovery" / ".discovery-parts" / "sample.sqlite").write_bytes(b"partial")
    (after / "alignment" / "matrix-trial").mkdir()
    (after / "alignment" / "matrix-trial" / "alignment_matrix.tsv").write_text(
        "sample\n999\n"
    )
    (after / "analysis.csv").write_text("not,an,output\n")

    assert main([str(before), str(after)]) == 0

    (after / "alignment" / "alignment_batch_correspondence.tsv").write_text(
        "partner\nB2\n"
    )
    assert compare_run_outputs(before, after) == [
        "alignment/alignment_batch_correspondence.tsv: contents differ"
    ]


def _targeted_workbook(path: Path, area: int) -> Path:
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.create_sheet("XIC Results").append(["sample", area])
    workbook.create_sheet("Targets").append(["target"])
    workbook.create_sheet("Run Metadata").append(["output_dir", str(path.parent)])
    workbook.save(path)
    workbook.close()
    return path


def test_targeted_validation_compares_workbooks_but_not_other_spreadsheets(tmp_path):
    before = tmp_path / "before"
    suite = before / "tissue_fixture_cohort"
    suite.mkdir(parents=True)
    _targeted_workbook(suite / "xic_results_process_w4.xlsx", 100)
    after = Path(shutil.copytree(before, tmp_path / "after"))
    Workbook().save(after / "notes.xlsx")
    assert main([str(before), str(after)]) == 0

    _targeted_workbook(
        after / "tissue_fixture_cohort" / "xic_results_process_w4.xlsx", 999
    )
    assert main([str(before), str(after)]) == 1


def test_comparison_ignores_unmarked_csv_and_text_directories(tmp_path):
    (tmp_path / "targets.csv").write_text("Compound,m/z\nA,300.1\n")
    (tmp_path / "notes.txt").write_text("list targets\n")
    assert main([str(tmp_path), str(tmp_path)]) == 1


_SAMPLES = (
    SampleMetadata("first", "first", 1, "sample", group="A"),
    SampleMetadata("second", "second", 2, "sample", group="B"),
)


def _full_run(raw: Path, output: Path, *, preset: str) -> set[str]:
    run = UntargetedAnalysis(
        FullAnalysisRequest(
            preset=preset,
            tuning_overrides={},
            raw_dir=raw,
            dll_dir=raw,
            output_dir=output,
            execution_profile=FULL_FLOW_EXECUTION,
            sample_metadata=_SAMPLES,
        ),
        progress=lambda *_: None,
        should_cancel=lambda: False,
    )
    return {
        Path(path).relative_to(output).as_posix()
        for path in run.execute()["published_paths"]
    }


def test_compares_published_roster_and_discovery_of_a_composite_run(
    tmp_path, monkeypatch, capsys
):
    raw = tmp_path / "raw"
    install_full_flow_raws(monkeypatch, raw, delta_mass=True)
    before, after = tmp_path / "before", tmp_path / "after"
    published = _full_run(raw, before, preset="pt_pattern_cid_nl_dr")
    assert published == _full_run(raw, after, preset="pt_pattern_cid_nl_dr")
    assert main([str(before), str(after)]) == 0
    assert {
        line.strip() for line in capsys.readouterr().out.splitlines()[1:]
    } == published

    roster = after / "sample_metadata.tsv"
    assert roster.name in published
    with roster.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        header = tuple(reader.fieldnames)
        samples = list(reader)
    samples[0]["group"] = "changed"
    write_tsv(roster, samples, header)
    assert compare_run_outputs(before, after) == [
        "sample_metadata.tsv: contents differ"
    ]
    shutil.copyfile(before / roster.name, roster)

    discovery = "discovery.sqlite"
    assert discovery in published
    with closing(sqlite3.connect(after / discovery)) as db:
        db.execute(
            "UPDATE samples SET raw_file = 'changed.raw' WHERE sample_stem = 'first'"
        )
        db.commit()
    assert compare_run_outputs(before, after) == [
        f"{discovery}: table samples differs (2 and 2 rows)"
    ]


def test_alignment_metadata_compares_full_precision_matrix_identity(
    tmp_path, monkeypatch, capsys
):
    raw = tmp_path / "raw"
    install_full_flow_raws(monkeypatch, raw)
    before, after = tmp_path / "before", tmp_path / "after"
    published = _full_run(raw, before, preset="dna_dr")
    assert published == _full_run(raw, after, preset="dna_dr")
    name = "alignment_explanation.sqlite"
    assert name in published

    left = json.loads(metadata_bytes(before / name))
    right = json.loads(metadata_bytes(after / name))
    assert left["processing_attempt_id"] != right["processing_attempt_id"]
    assert left["discovery"] != right["discovery"]
    assert main([str(before), str(after)]) == 0
    assert {
        line.strip() for line in capsys.readouterr().out.splitlines()[1:]
    } == published

    right["matrix_identity"]["rows"][0][1] += 0.000001
    with closing(sqlite3.connect(after / name)) as db, db:
        db.execute(
            "UPDATE matrix_publication SET row_identities=?",
            (json.dumps(right["matrix_identity"]["rows"], separators=(",", ":")),),
        )
    assert compare_run_outputs(before, after) == [
        f"{name}: table matrix_publication differs (1 and 1 rows)"
    ]


def test_matrix_curation_compares_published_summary_values(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    install_full_flow_raws(monkeypatch, raw)
    alignment = tmp_path / "alignment"
    _full_run(raw, alignment, preset="dna_dr")
    source = locate_curation_source(alignment)
    before, after = tmp_path / "before", tmp_path / "after"
    for destination, stable_min in ((before, 0.35), (after, 0.4)):
        prepare_matrix_curation(
            source=source,
            sample_metadata=_SAMPLES,
            sample_source="saved roster",
            steps={"group_presence": {"stable_min": stable_min}},
        ).write_to(destination)

    assert compare_run_outputs(before, before) == []
    assert (before / "feature_decisions.tsv").read_bytes() == (
        after / "feature_decisions.tsv"
    ).read_bytes()
    assert compare_run_outputs(before, after) == [
        "matrix_curation_summary.json: contents differ"
    ]
