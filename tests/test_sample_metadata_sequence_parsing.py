from __future__ import annotations

import csv
from pathlib import Path

import openpyxl
import pytest

from xic_extractor.samples.metadata import (
    SampleMetadataError,
    load_and_match_sample_metadata,
    normalize_for_matching,
    parse_sequence_file,
)


def _create_synthetic_xlsx(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "RunSequence"
    ws.append(["Notes: Sequence run 2026-01"])
    ws.append(
        [
            "Injection_Order",
            "Sample_Name",
            "File_Name",
            "Sample_Type",
            "Batch",
        ]
    )
    ws.append([1, "Pooled_QC_1", "QC_P1", "QC", "BatchA"])
    ws.append([2, "Patient_01_DNA", "P01_DNA", "Sample", "BatchA"])
    ws.append([3, "Patient_02_DNA", "P02_DNA", "Sample", "BatchA"])
    wb.save(path)


def test_normalize_for_matching() -> None:
    assert normalize_for_matching("TumorBC2257_DNA.raw") == "tumorbc2257dna"
    assert normalize_for_matching("Tumor tissue BC2257_DNA") == "tumorbc2257dna"
    assert normalize_for_matching(
        "TumorBC2286_DNAandRNA.raw"
    ) == normalize_for_matching("Tumor tissue BC2286_DNA +RNA")
    assert normalize_for_matching(
        "Breast_Cancer_Tissue_pooled_QC1.raw"
    ) == normalize_for_matching("Breast Cancer Tissue_pooled_QC_1")


def test_parse_xlsx_sequence(tmp_path: Path) -> None:
    xlsx_file = tmp_path / "test_run.xlsx"
    _create_synthetic_xlsx(xlsx_file)

    rows = parse_sequence_file(xlsx_file)
    assert len(rows) == 3

    assert rows[0].injection_order == 1
    assert rows[0].sample_role == "qc"
    assert rows[0].batch_id == "BatchA"

    assert rows[1].injection_order == 2
    assert rows[1].sample_name == "Patient_01_DNA"
    assert rows[1].raw_stem == "P01_DNA"
    assert rows[1].sample_role == "sample"


def test_sequence_disagreements_are_reported_as_written(tmp_path: Path) -> None:
    sequence = tmp_path / "sequence.xlsx"
    book = openpyxl.Workbook()
    for row in (
        ["No", "File Name", "Sample"],
        [6, "TumorBC2303_DNA", "Tumor tissue BC2303_DNA"],
        [7, "TumorBC2312_DNA", "Tumor tissue BC2303_DNA"],
        [7, "NormalBC2259_DNA", "Normal tissue BC2259_DNA"],
    ):
        book.active.append(row)
    book.save(sequence)

    report = load_and_match_sample_metadata(sequence, ("TumorBC2312_DNA",))

    assert [(c.kind, c.sequence_names, c.detail) for c in report.conflicts] == [
        ("duplicate_order", ("TumorBC2312_DNA", "NormalBC2259_DNA"), "7"),
        ("name_mismatch", ("TumorBC2312_DNA",), "BC2312 / BC2303"),
    ]


def test_parse_generic_csv_sequence(tmp_path: Path) -> None:
    csv_file = tmp_path / "plain_sequence.csv"
    with csv_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["Order", "Raw File", "Sample Name", "Role"])
        writer.writerow([1, "Blank_A.raw", "Blank A", "Blank"])
        writer.writerow([2, "Sample_01.raw", "Sample 01", "Sample"])

    rows = parse_sequence_file(csv_file)
    assert len(rows) == 2
    assert rows[0].injection_order == 1
    assert rows[0].raw_stem == "Blank_A"
    assert rows[0].sample_role == "blank"
    assert rows[1].injection_order == 2
    assert rows[1].sample_role == "sample"


@pytest.mark.parametrize("suffix", [".csv", ".tsv", ".xlsx"])
def test_parse_tabular_sequence_resolves_exact_alias_collisions(
    tmp_path: Path,
    suffix: str,
) -> None:
    sequence_file = tmp_path / f"alias_collisions{suffix}"
    _write_sequence_table(
        sequence_file,
        ["Batch ID", "Sample Type", "Sample ID", "Injection Order"],
        [["BatchA", "QC", "QC1", 7]],
    )

    rows = parse_sequence_file(sequence_file)

    assert [
        (
            row.sample_name,
            row.raw_stem,
            row.injection_order,
            row.sample_role,
            row.batch_id,
        )
        for row in rows
    ] == [("QC1", "QC1", 7, "qc", "BatchA")]


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_parse_tabular_sequence_rejects_ambiguous_identity_headers(
    tmp_path: Path,
    suffix: str,
) -> None:
    sequence_file = tmp_path / f"ambiguous_identity{suffix}"
    _write_sequence_table(
        sequence_file,
        ["Sample ID", "Sample Name", "Injection Order"],
        [["QC1", "QC One", 7]],
    )

    with pytest.raises(SampleMetadataError, match="標頭語義不明確"):
        parse_sequence_file(sequence_file)


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_parse_tabular_sequence_rejects_missing_identity_header(
    tmp_path: Path,
    suffix: str,
) -> None:
    sequence_file = tmp_path / f"missing_identity{suffix}"
    _write_sequence_table(
        sequence_file,
        ["Batch ID", "Injection Order"],
        [["BatchA", 7]],
    )

    with pytest.raises(SampleMetadataError) as rejection:
        parse_sequence_file(sequence_file)
    sequence_file.unlink()
    assert "缺少樣品識別標頭" in str(rejection.value)


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_parse_tabular_sequence_rejects_header_without_sample_rows(
    tmp_path: Path,
    suffix: str,
) -> None:
    sequence_file = tmp_path / f"header_only{suffix}"
    _write_sequence_table(
        sequence_file,
        ["Sample ID", "Injection Order"],
        [],
    )

    with pytest.raises(SampleMetadataError, match="沒有有效的樣品資料列"):
        parse_sequence_file(sequence_file)


def _write_sequence_table(
    path: Path,
    headers: list[str],
    rows: list[list[str | int]],
) -> None:
    if path.suffix == ".xlsx":
        workbook = openpyxl.Workbook()
        worksheet = workbook.active
        worksheet.append(headers)
        for row in rows:
            worksheet.append(row)
        workbook.save(path)
        return

    delimiter = "\t" if path.suffix == ".tsv" else ","
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter=delimiter)
        writer.writerow(headers)
        writer.writerows(rows)
