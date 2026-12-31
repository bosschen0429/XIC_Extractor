from __future__ import annotations

import csv
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.raw_header_fakes import install_raw_sample_headers, write_sample_metadata
from xic_extractor.samples.metadata import SampleMetadata, load_sample_metadata
from xic_workbench.samples import (
    export_samples,
    folder_sample_groups,
    read_batch_samples,
    sample_annotations_path,
    sample_overview,
    save_batch_samples,
)


def test_excel_roster_keeps_text_ids_roles_and_exclusions(tmp_path):
    from openpyxl import Workbook, load_workbook

    from xic_extractor.matrix_curation.source import read_sample_metadata_file
    from xic_extractor.samples.metadata import load_and_match_sample_metadata

    path = tmp_path / "samples.xlsx"
    row = SampleMetadata(
        "=1+1",
        "001",
        2,
        "sample",
        group="Tumor",
        excluded=True,
        exclusion_reason="重複",
    )
    export_samples([asdict(row)], path)
    book = load_workbook(path)
    sheet = book.active
    assert sheet["B2"].data_type == "s"
    assert sheet["C2"].value == "001"
    assert sheet["D2"].value == 2
    assert sheet.data_validations.count == 2
    assert read_sample_metadata_file(path) == (row,)
    report = load_and_match_sample_metadata(path, ["001"])
    assert report.canonical_roster and report.rows == (row,)
    book.create_sheet("Notes", 0).append(["Notes"])
    book.save(path)
    report = load_and_match_sample_metadata(path, ["001"])
    assert report.canonical_roster and report.rows == (row,)
    assert read_sample_metadata_file(path) == (row,)
    sheet["D2"] = "=1+2"
    book.save(path)
    with pytest.raises(ValueError, match="D2"):
        read_sample_metadata_file(path)
    with pytest.raises(ValueError, match="D2"):
        load_and_match_sample_metadata(path, ["001"])
    sequence = Workbook()
    sequence.active.append(["Sample Name", "File Name"])
    sequence.active.append(["A", "001"])
    sequence.save(path)
    with pytest.raises(ValueError, match="schema_version"):
        read_sample_metadata_file(path)


def test_excel_sequence_skips_instrument_cover_and_rejects_ambiguous_rosters(tmp_path):
    from openpyxl import Workbook, load_workbook

    from xic_extractor.samples.metadata import (
        load_and_match_sample_metadata,
        load_sample_roster,
    )

    path = tmp_path / "batch.xlsx"
    book = Workbook()
    book.active.append(["schema_version", "instrument"])
    sheet = book.create_sheet("Sequence")
    sheet.append(["File Name", "Sample Name", "Sample Type", "Order"])
    sheet.append(["001.raw", "Test", "Blank", 1])
    book.save(path)
    report = load_and_match_sample_metadata(path, ["001"])
    assert not report.canonical_roster and report.rows[0].sample_role == "blank"

    export_samples([asdict(SampleMetadata("Test", "001", 1, "blank"))], path)
    book = load_workbook(path)
    sheet = book.active
    book.copy_worksheet(sheet)
    book.save(path)
    with pytest.raises(ValueError, match="多份"):
        load_and_match_sample_metadata(path, ["001"])
    with pytest.raises(ValueError, match="多份"):
        load_sample_roster(path)
    book.remove(book.worksheets[-1])
    sheet.delete_cols(1)
    book.save(path)
    with pytest.raises(ValueError, match="schema_version"):
        load_and_match_sample_metadata(path, ["001"])


def _raw_batch(tmp_path: Path, monkeypatch, stems: tuple[str, ...]) -> Path:
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    for stem in stems:
        (raw_dir / f"{stem}.raw").write_bytes(b"")
    install_raw_sample_headers(
        monkeypatch,
        lambda path: SimpleNamespace(
            sample_name=path.stem,
            sample_type="Unknown",
            comment="",
            instrument_method="",
        ),
        lambda path: (stems + (path.stem,)).index(path.stem) * 10,
    )
    return raw_dir


def _sequence(path: Path, rows: list[tuple[str, str, str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("File Name", "Sample Type", "Group"))
        writer.writerows(rows)
    return path


def test_annotation_file_is_one_per_raw_folder(tmp_path) -> None:
    first = sample_annotations_path(tmp_path / "config", tmp_path / "Batch A")
    again = sample_annotations_path(tmp_path / "config", tmp_path / "Batch A" / ".")
    other = sample_annotations_path(tmp_path / "config", tmp_path / "Batch B")

    assert first == again
    assert first != other
    assert first.parent == tmp_path / "config" / "sample_metadata"
    assert first.name.startswith("Batch_A-") and first.suffix == ".tsv"


def test_folder_groups_are_the_explicit_group_else_the_role(tmp_path):
    config, raw_dir = tmp_path / "config", tmp_path / "raw"
    assert folder_sample_groups(config, raw_dir) == {}
    saved = save_batch_samples(
        config,
        raw_dir,
        [
            asdict(
                SampleMetadata(
                    "display alias",
                    "RENAMED_sample",
                    sample_role="sample",
                    group="Study",
                )
            ),
            asdict(SampleMetadata("Pool", "Pool", sample_role="qc")),
            asdict(SampleMetadata("Tumor_1", "Tumor_1", sample_role="sample")),
            asdict(
                SampleMetadata(
                    "Gone", "Gone", sample_role="sample", group="study", excluded=True
                )
            ),
        ],
    )
    assert folder_sample_groups(config, raw_dir) == {
        "renamed_sample": "Study",
        "pool": "QC",
        "tumor_1": "Sample",
        "gone": "Study",
    }
    assert [(g["group"], g["count"]) for g in saved["overview"]["groups"]] == [
        ("Study", 1)
    ]
    assert folder_sample_groups(config, tmp_path / "different-raw-folder") == {}


def test_sequence_preview_does_not_wait_for_raw_headers(tmp_path, monkeypatch):

    raw_dir = _raw_batch(tmp_path, monkeypatch, ("NormalBC001_DNA", "QC_Pool_1"))
    sequence = tmp_path / "sequence.csv"
    sequence.write_text(
        "Order,File Name,Role\n1,Blank_1,Blank\n2,QC_Pool_1,QC\n"
        "3,TumorBC001_DNA,Sample\n4,NormalBC001_DNA,Sample\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "xic_workbench.samples.read_analysis_set",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("RAW opened")),
    )
    result = read_batch_samples(
        tmp_path / "config",
        raw_dir,
        dll_dir=None,
        sequence_source=sequence,
        import_sequence=True,
        read_headers=False,
    )
    assert result["summary"]["matched_count"] == 2
    assert result["summary"]["chronology_pending"] is True
    assert result["summary"]["unmatched_sequence_names"]
    assert [row["sample_role"] for row in result["samples"]] == [
        "sample",
        "qc",
    ]
    assert all(row["injection_order"] is None for row in result["samples"])
    saved = load_sample_metadata(sample_annotations_path(tmp_path / "config", raw_dir))
    assert {row.raw_stem for row in saved} == {"NormalBC001_DNA", "QC_Pool_1"}


def test_confirmed_annotations_are_the_folder_source_until_reimported(
    tmp_path, monkeypatch
) -> None:
    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("Liver_A1", "Liver_B1", "QC_1"))
    first = _sequence(
        tmp_path / "first.csv",
        [("Liver_A1", "Unknown", ""), ("QC_1", "QC", "")],
    )

    read = read_batch_samples(config, raw_dir, dll_dir=tmp_path, sequence_source=first)
    assert read["summary"]["annotation_source"] == "sequence"
    assert not sample_annotations_path(config, raw_dir).exists()

    imported = read_batch_samples(
        config, raw_dir, dll_dir=tmp_path, sequence_source=first, import_sequence=True
    )
    rows = imported["samples"]
    rows[0].update(group="Liver", excluded=False)
    rows[1].update(group="", excluded=True, exclusion_reason="spray failed")
    save_batch_samples(config, raw_dir, rows)

    other = _sequence(tmp_path / "other.csv", [("Liver_A1", "Blank", "Other")])
    refreshed = read_batch_samples(
        config, raw_dir, dll_dir=tmp_path, sequence_source=other
    )
    by_stem = {row["raw_stem"]: row for row in refreshed["samples"]}
    assert refreshed["summary"]["annotation_source"] == "confirmed"
    assert by_stem["Liver_A1"]["group"] == "Liver"
    assert by_stem["Liver_B1"]["excluded"] is True
    assert by_stem["QC_1"]["sample_role"] == "qc"

    reimported = read_batch_samples(
        config, raw_dir, dll_dir=tmp_path, sequence_source=other, import_sequence=True
    )
    by_stem = {row["raw_stem"]: row for row in reimported["samples"]}
    assert by_stem["Liver_A1"]["sample_role"] == "blank"
    assert by_stem["Liver_A1"]["group"] == "Liver"
    assert by_stem["Liver_B1"]["exclusion_reason"] == "spray failed"
    saved = {
        row.raw_stem: row
        for row in load_sample_metadata(sample_annotations_path(config, raw_dir))
    }
    assert saved["Liver_A1"].sample_role == "blank"


@pytest.mark.parametrize("read_headers", [False, True])
def test_partial_sequence_import_only_replaces_roles_for_matched_raws(
    tmp_path, monkeypatch, read_headers
) -> None:
    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S2", "S1", "S3"))
    save_batch_samples(
        config,
        raw_dir,
        [
            asdict(SampleMetadata("Old S1", "S1", injection_order=5, sample_role="qc")),
            asdict(
                SampleMetadata(
                    "Old S2",
                    "S2",
                    injection_order=4,
                    sample_role="qc",
                    group="Pool",
                    batch_id="Batch 3",
                    prep_batch_id="Prep 2",
                    matrix_type="Liver",
                    excluded=True,
                    exclusion_reason="spray failed",
                )
            ),
        ],
    )
    sequence = _sequence(tmp_path / "partial.csv", [("S1", "Blank", "")])

    result = read_batch_samples(
        config,
        raw_dir,
        dll_dir=tmp_path if read_headers else None,
        sequence_source=sequence,
        import_sequence=True,
        read_headers=read_headers,
    )

    assert result["summary"]["matched_count"] == 1
    by_stem = {row["raw_stem"]: row for row in result["samples"]}
    assert {stem: row["sample_role"] for stem, row in by_stem.items()} == {
        "S1": "blank",
        "S2": "qc",
        "S3": "sample",
    }
    assert by_stem["S2"] == asdict(
        SampleMetadata(
            "S2",
            "S2",
            injection_order=1 if read_headers else None,
            sample_role="qc",
            group="Pool",
            batch_id="Batch 3",
            prep_batch_id="Prep 2",
            matrix_type="Liver",
            excluded=True,
            exclusion_reason="spray failed",
        )
    )
    saved = load_sample_metadata(sample_annotations_path(config, raw_dir))
    assert {row.raw_stem: asdict(row) for row in saved} == by_stem


@pytest.mark.parametrize(
    ("suffix", "delimiter", "read_headers"),
    [(".tsv", "\t", True), (".csv", ",", False)],
)
def test_edited_workbench_roster_clears_matched_annotations(
    tmp_path, monkeypatch, suffix, delimiter, read_headers
):
    from tests.workbench_analysis_fixtures import _terminal
    from tests.workbench_http import workbench_client
    from xic_workbench.application import create_workspace

    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("B", "A", "C"))
    save_batch_samples(
        config,
        raw_dir,
        [
            asdict(SampleMetadata("A", "A", sample_role="qc", group="Control")),
            asdict(
                SampleMetadata(
                    "B",
                    "B",
                    sample_role="sample",
                    group="Tumor",
                    excluded=True,
                    exclusion_reason="spray failed",
                )
            ),
            asdict(
                SampleMetadata(
                    "C",
                    "C",
                    sample_role="std",
                    group="Retained",
                    excluded=True,
                    exclusion_reason="carryover",
                )
            ),
        ],
    )
    paths = {"raw_dir": str(raw_dir)}
    roster = tmp_path / f"edited{suffix}"
    workspace = create_workspace(config_dir=config)
    expected = {
        "A": ("qc", "Control", False, ""),
        "B": ("blank", "", False, ""),
        "C": ("std", "Retained", True, "carryover"),
    }

    with workbench_client(workspace) as request:
        status, current, _ = request("/api/samples/preview", paths)
        assert status == 200 and current["summary"]["confirmed"]
        status, _, _ = request(
            "/api/samples/export", {"path": str(roster), "samples": current["samples"]}
        )
        assert status == 200

        with roster.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream, delimiter=delimiter)
            fields = reader.fieldnames
            edited = [row for row in reader if row["raw_stem"] != "C"]
        cleared = next(row for row in edited if row["raw_stem"] == "B")
        cleared.update(
            sample_name="Do not rename B",
            injection_order="98",
            sample_role="blank",
            group="",
            excluded="false",
            exclusion_reason="",
        )
        with roster.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, delimiter=delimiter)
            writer.writeheader()
            writer.writerows(edited)

        values = paths | {"sequence_source": str(roster), "import_sequence": True}
        if read_headers:
            values["dll_dir"] = str(tmp_path)
        status, started, _ = request(
            "/api/analysis/start", {"kind": "samples", "values": values}
        )
        assert status == 202, started
        _terminal(workspace.analysis.jobs)
        status, state, _ = request("/api/analysis")
        assert status == 200
        assert state["job"]["status"] == "succeeded", state["job"]
        imported = state["job"]["result"]
        assert imported["summary"]["matched_count"] == 2
        assert imported["summary"]["unmatched_raw_stems"] == ["C"]

        status, refreshed, _ = request("/api/samples/preview", paths)
        assert status == 200 and refreshed["summary"]["confirmed"]
        for result in (imported, refreshed):
            assert {
                row["sample_name"]: (
                    row["sample_role"],
                    row["group"],
                    row["excluded"],
                    row["exclusion_reason"],
                )
                for row in result["samples"]
            } == expected
        assert {
            row["raw_stem"]: row["injection_order"] for row in imported["samples"]
        } == ({"B": 1, "A": 2, "C": 3} if read_headers else dict.fromkeys(expected))


def test_partial_sequence_omissions_do_not_replace_matched_annotations(
    tmp_path, monkeypatch
):
    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S1", "S2"))
    retained = SampleMetadata(
        "S1",
        "S1",
        sample_role="qc",
        batch_id="Batch 3",
        prep_batch_id="Prep 2",
        matrix_type="Liver",
        group="Pool",
        excluded=True,
        exclusion_reason="spray failed",
    )
    save_batch_samples(config, raw_dir, [asdict(retained)])
    partial = tmp_path / "partial.csv"
    partial.write_text("File Name\nS1\nS2\n", encoding="utf-8")

    result = read_batch_samples(
        config,
        raw_dir,
        dll_dir=None,
        sequence_source=partial,
        import_sequence=True,
        read_headers=False,
    )

    assert result["summary"]["matched_count"] == 2
    by_stem = {row["raw_stem"]: row for row in result["samples"]}
    assert by_stem["S1"] == asdict(retained)
    assert by_stem["S2"]["sample_role"] == "sample"


def test_matched_sample_metadata_without_a_role_keeps_the_confirmed_role(
    tmp_path, monkeypatch
) -> None:
    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S1",))
    save_batch_samples(
        config, raw_dir, [asdict(SampleMetadata("S1", "S1", sample_role="qc"))]
    )
    sequence = tmp_path / "annotations.tsv"
    write_sample_metadata(sequence, [{"sample_name": "S1", "group": "Imported"}])

    result = read_batch_samples(
        config,
        raw_dir,
        dll_dir=tmp_path,
        sequence_source=sequence,
        import_sequence=True,
    )

    assert result["summary"]["matched_count"] == 1
    (saved,) = load_sample_metadata(sample_annotations_path(config, raw_dir))
    assert (saved.sample_role, saved.group) == ("qc", "Imported")


def test_confirmed_sample_metadata_preserves_qc_and_blank_roles(
    tmp_path, monkeypatch
) -> None:
    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S1", "S2"))
    rows = read_batch_samples(config, raw_dir, dll_dir=tmp_path)["samples"]
    rows[0]["sample_role"] = "qc"
    rows[1]["sample_role"] = "blank"
    save_batch_samples(config, raw_dir, rows)
    restored = read_batch_samples(config, raw_dir, dll_dir=tmp_path)["samples"]
    assert [(row["raw_stem"], row["sample_role"]) for row in restored] == [
        ("S1", "qc"),
        ("S2", "blank"),
    ]


def test_overview_counts_groups_ungrouped_samples_and_excluded_reasons() -> None:
    rows = (
        SampleMetadata("a", "a", sample_role="sample"),
        SampleMetadata("t", "t", sample_role="sample", group="Tumor"),
        SampleMetadata("q", "q", sample_role="qc", group="Tumor"),
        SampleMetadata(
            "g",
            "g",
            sample_role="sample",
            excluded=True,
            exclusion_reason="clogged",
        ),
        SampleMetadata("h", "h", sample_role="blank", excluded=True),
    )

    overview = sample_overview(rows)
    assert [(g["group"], g["count"]) for g in overview["groups"]] == [("Tumor", 2)]
    assert {k: v for k, v in overview.items() if k != "groups"} == {
        "ungrouped": 1,
        "excluded": [
            {"raw_stem": "g", "reason": "clogged"},
            {"raw_stem": "h", "reason": ""},
        ],
    }


def test_an_exclusion_without_reason_is_saved_and_reused(tmp_path, monkeypatch) -> None:
    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S1", "S2"))
    rows = read_batch_samples(config, raw_dir, dll_dir=tmp_path)["samples"]
    rows[1]["excluded"] = True
    save_batch_samples(config, raw_dir, rows)
    reread = read_batch_samples(config, raw_dir, dll_dir=tmp_path)["samples"]
    assert reread[1]["excluded"] is True
    assert reread[1]["exclusion_reason"] == ""


def test_confirmed_annotations_reach_raw_whose_header_cannot_be_read(
    tmp_path, monkeypatch
) -> None:
    from xic_extractor.raw.errors import RawReaderError
    from xic_extractor.raw.sequence import read_analysis_set

    config = tmp_path / "config"
    raw_dir = tmp_path / "raws"
    raw_dir.mkdir()
    for stem in ("S1", "Broken"):
        (raw_dir / f"{stem}.raw").write_bytes(b"")

    def sample_header(path: Path):
        if path.stem == "Broken":
            raise RawReaderError("no MS controller")
        return SimpleNamespace(
            sample_name=path.stem,
            sample_type="Unknown",
            comment="",
            instrument_method="",
        )

    install_raw_sample_headers(monkeypatch, sample_header, lambda path: 0)
    rows = read_batch_samples(config, raw_dir, dll_dir=tmp_path)["samples"]
    broken = next(row for row in rows if row["raw_stem"] == "Broken")
    broken["sample_role"] = "blank"
    broken["excluded"] = True
    save_batch_samples(config, raw_dir, rows)

    reread = read_batch_samples(config, raw_dir, dll_dir=tmp_path)["samples"]
    broken = next(row for row in reread if row["raw_stem"] == "Broken")
    assert (broken["sample_role"], broken["excluded"]) == ("blank", True)
    targeted = read_analysis_set(
        raw_dir,
        tmp_path,
        analysis="targeted",
        sequence_source=sample_annotations_path(config, raw_dir),
    )
    assert [entry.raw_stem for entry in targeted.analyzed] == ["S1"]


def test_filename_preview_gives_every_raw_a_role_that_is_saved(tmp_path, monkeypatch):
    config = tmp_path / "config"
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S1", "QC_1", "Wash"))
    result = read_batch_samples(config, raw_dir, dll_dir=None, read_headers=False)
    roles = {row["raw_stem"]: row["sample_role"] for row in result["samples"]}
    assert roles == {"S1": "sample", "QC_1": "qc", "Wash": "other"}
    result["samples"][0]["group"] = "Exposure"
    save_batch_samples(config, raw_dir, result["samples"])
    saved = load_sample_metadata(sample_annotations_path(config, raw_dir))
    assert {row.raw_stem: row.sample_role for row in saved} == roles
    assert saved[0].group == "Exposure"


def test_filename_preview_counts_a_copy_in_another_folder_once(tmp_path, monkeypatch):
    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S1", "QC_1"))
    (raw_dir / "copies").mkdir()
    (raw_dir / "copies" / "S1.raw").write_bytes(b"")
    result = read_batch_samples(
        tmp_path / "config", raw_dir, dll_dir=None, read_headers=False
    )
    assert sorted(row["raw_stem"] for row in result["samples"]) == ["QC_1", "S1"]


def test_header_read_without_a_dll_folder_lists_files_instead(tmp_path, monkeypatch):
    from tests.workbench_http import workbench_client
    from tests.workbench_review_fixtures import review_workspace

    raw_dir = _raw_batch(tmp_path, monkeypatch, ("S1", "QC_1"))
    with workbench_client(review_workspace(config_dir=tmp_path / "config")) as request:
        status, result, _ = request(
            "/api/samples/read", {"raw_dir": str(raw_dir), "dll_dir": ""}
        )
    assert status == 200
    assert result["summary"]["unreadable_raw"] == []
    assert result["summary"]["chronology_pending"] is True
