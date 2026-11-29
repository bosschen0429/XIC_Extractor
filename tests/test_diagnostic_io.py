import hashlib

import pytest

from xic_extractor.tabular_io import (
    file_sha256,
    optional_float,
    read_delimited_rows,
    read_tsv_with_header,
    read_tsv_with_header_snapshot,
    text_value,
    write_delimited_rows,
    write_tsv,
)


@pytest.mark.parametrize("reader", [read_delimited_rows, read_tsv_with_header])
@pytest.mark.parametrize(
    "header,reason",
    [
        ("family_id", "missing required columns: sample"),
        ("family_id\tsample\tnote\tnote", "duplicate columns: note"),
        ("family_id\tsample\t ", "blank columns"),
    ],
)
def test_ambiguous_or_missing_column_is_not_silently_mapped(
    tmp_path, reader, header, reason
):
    path = tmp_path / "evidence.tsv"
    path.write_text(header + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        reader(path, required_columns=("family_id", "sample"))


@pytest.mark.parametrize(
    "data,reason",
    [
        ("sample\tfamily_id\nS1\tF1", "column order differs"),
        ("family_id\tsample\tnote\nF1\tS1\tok", "unexpected"),
    ],
)
def test_versioned_schema_is_stricter_than_a_column_subset(tmp_path, data, reason):
    path = tmp_path / "evidence.tsv"
    path.write_text(data, encoding="utf-8")
    required = ("family_id", "sample")
    assert read_delimited_rows(path, required_columns=required)[0]["family_id"] == "F1"
    with pytest.raises(ValueError, match=reason):
        read_delimited_rows(path, required_columns=required, exact_columns=required)


@pytest.mark.parametrize("exact_columns", [None, ("family_id", "sample")])
@pytest.mark.parametrize(
    "data,reason", [("F1", "fewer cells"), ("F1\tS1\textra", "more cells")]
)
def test_ragged_row_cannot_silently_drop_or_invent_a_measurement(
    tmp_path, data, reason, exact_columns
):
    path = tmp_path / "evidence.tsv"
    path.write_text("family_id\tsample\n" + data, encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        read_delimited_rows(
            path, required_columns=("family_id",), exact_columns=exact_columns
        )


def test_only_declared_trailing_cells_may_be_padded(tmp_path):
    path = tmp_path / "references.tsv"
    fields = ("label", "mz", "expected_rt_min")

    def read():
        return read_delimited_rows(
            path,
            required_columns=fields,
            allow_missing_trailing_columns=("expected_rt_min",),
        )

    path.write_text("label\tmz\texpected_rt_min\nAnalyte\t258.1\n", encoding="utf-8")
    assert read() == [{"label": "Analyte", "mz": "258.1", "expected_rt_min": ""}]
    path.write_text("label\tmz\texpected_rt_min\nAnalyte\n", encoding="utf-8")
    with pytest.raises(ValueError, match="fewer cells"):
        read()


def test_exported_values_and_digest_describe_the_same_tsv_bytes(tmp_path):
    path = tmp_path / "matrix.tsv"
    fields = ("sample", "present", "area", "note")
    write_tsv(
        path,
        [
            dict(note="批次\tA", area=1.23456789, present=True, sample="S1"),
            dict(sample="S2", present=False, area=float("nan"), note=None),
        ],
        fields,
        encoding="utf-8-sig",
        lineterminator="\n",
    )
    expected = (
        'sample\tpresent\tarea\tnote\nS1\tTRUE\t1.23457\t"批次\tA"\nS2\tFALSE\t\t\n'
    ).encode("utf-8-sig")
    assert path.read_bytes() == expected
    header, rows, digest = read_tsv_with_header_snapshot(
        path, required_columns=fields, encoding="utf-8-sig"
    )
    assert (header, rows) == read_tsv_with_header(
        path, required_columns=fields, encoding="utf-8-sig"
    )
    assert header == fields
    assert [(r["sample"], r["area"], r["note"]) for r in rows] == [
        ("S1", "1.23457", "批次\tA"),
        ("S2", "", ""),
    ]
    expected_digest = hashlib.sha256(expected).hexdigest()
    assert digest == file_sha256(path) == expected_digest.upper()
    assert file_sha256(path, uppercase=False) == expected_digest


def test_strict_writer_rejects_extra_fields(tmp_path):
    with pytest.raises(ValueError, match="fields not in fieldnames"):
        write_tsv(
            tmp_path / "strict.tsv",
            [{"label": "A", "area": 10}],
            ("label",),
            extrasaction="raise",
        )


def test_default_csv_quotes_delimiters_in_sample_names(tmp_path):
    path = tmp_path / "rows.csv"
    write_delimited_rows(path, [{"sample": "A,1", "value": 2.0}], ("sample", "value"))
    assert path.read_text().splitlines() == ["sample,value", '"A,1",2']


def test_shared_scalar_parsers_match_diagnostic_loader_contracts():
    assert optional_float(" 1.25 ") == 1.25
    assert optional_float("'-8.6973") == -8.6973
    assert optional_float(float("inf")) is None
    assert optional_float("not numeric") is None
    assert text_value(None) == ""
    assert text_value("  A  ") == "A"
