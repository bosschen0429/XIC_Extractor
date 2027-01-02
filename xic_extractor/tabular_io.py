"""Small tabular and scalar helpers shared across package layers.

Shared readers handle Excel and delimited tables. Spreadsheet dependencies
load only when reading a workbook.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Literal


@contextmanager
def excel_workbook(path: Path) -> Generator[Any, None, None]:
    """Keep ownership of the file even when the workbook cannot be opened."""
    from openpyxl import load_workbook

    with path.open("rb") as source:
        try:
            book = load_workbook(source, read_only=True)
        except Exception as exc:
            raise ValueError(f"{path.name} 無法讀取，請確認是 Excel 活頁簿。") from exc
        with closing(book):
            if not book.worksheets:
                raise ValueError(f"{path.name} 沒有工作表。")
            yield book


def style_excel_header(cell: Any) -> None:
    from openpyxl.styles import Font, PatternFill

    cell.font = Font(bold=True, color="FFFFFF")
    cell.fill = PatternFill("solid", fgColor="155E75")


def excel_table_rows(
    sheet: Any, path: Path, required_columns: Sequence[str]
) -> list[dict[str, str]]:
    """Read an editable table with the same field names as its text counterpart."""

    def field(cell: Any) -> str:
        if cell.data_type in {"f", "e"}:
            raise ValueError(
                f"{path.name} 的 {cell.coordinate} 含公式或錯誤，請貼上值。"
            )
        return str(cell.value).strip() if cell.value is not None else ""

    with closing(sheet.iter_rows()) as rows:
        fields = [field(cell) for cell in next(rows, ())]
        while fields and not fields[-1]:
            fields.pop()
        try:
            validate_delimited_header(
                fields, path=path, required_columns=required_columns
            )
        except ValueError as exc:
            raise ValueError(
                f"{path.name} 請保留第一列的欄名，避免空白或重複欄名。"
                f"必要欄位為 {'、'.join(required_columns)}。"
            ) from exc
        result = []
        for number, row in enumerate(rows, 2):
            cells = [field(cell) for cell in row]
            if any(cells[len(fields) :]):
                raise ValueError(f"{path.name} 第 {number} 列有資料缺少欄名。")
            if any(cells):
                result.append(dict(zip(fields, cells, strict=False)))
        return result


def read_delimited_rows(
    path: Path,
    *,
    required_columns: Sequence[str],
    exact_columns: Sequence[str] | None = None,
    allow_missing_trailing_columns: Sequence[str] = (),
    delimiter: str = "\t",
    encoding: str = "utf-8",
) -> list[dict[str, str]]:
    with path.open(newline="", encoding=encoding) as handle:
        reader = csv.DictReader(handle, delimiter=delimiter)
        validate_delimited_header(
            reader.fieldnames,
            path=path,
            required_columns=required_columns,
            exact_columns=exact_columns,
        )
        allowed_missing = set(allow_missing_trailing_columns)
        rows: list[dict[str, str]] = []
        for row_index, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(
                    f"{path}:{row_index}: row has more cells than declared header"
                )
            truncated = [column for column, value in row.items() if value is None]
            disallowed_truncated = [
                column for column in truncated if column not in allowed_missing
            ]
            if disallowed_truncated:
                raise ValueError(
                    f"{path}:{row_index}: row has fewer cells than declared header; "
                    f"missing cells={truncated!r}"
                )
            for column in truncated:
                row[column] = ""
            rows.append(dict(row))
        return rows


def validate_delimited_header(
    fieldnames: Sequence[str] | None,
    *,
    path: Path,
    required_columns: Sequence[str] = (),
    exact_columns: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Validate a CSV/TSV header before ``DictReader`` can overwrite it.

    Header names are case-sensitive public schema values, so this helper keeps
    their original spelling and order. It rejects blank and duplicate names
    before checking required columns. ``exact_columns`` additionally seals a
    versioned artifact to one complete header and column order. Otherwise
    ``csv.DictReader`` silently turns duplicate columns into row-order-dependent
    last-value-wins mappings, while subset-only validation can hide schema drift.
    """

    header = tuple(fieldnames or ())
    blank_positions = [
        str(index) for index, column in enumerate(header, start=1) if not column.strip()
    ]
    if blank_positions:
        raise ValueError(
            f"{path}: blank columns at positions: {', '.join(blank_positions)}"
        )
    counts = Counter(header)
    duplicates = sorted(column for column, count in counts.items() if count > 1)
    if duplicates:
        raise ValueError(f"{path}: duplicate columns: {', '.join(duplicates)}")
    missing = [column for column in required_columns if column not in header]
    if missing:
        raise ValueError(f"{path}: missing required columns: {', '.join(missing)}")
    if exact_columns is not None:
        expected = tuple(exact_columns)
        if header != expected:
            expected_set = set(expected)
            header_set = set(header)
            exact_missing = [column for column in expected if column not in header_set]
            unexpected = [column for column in header if column not in expected_set]
            details = []
            if exact_missing:
                details.append(f"missing={exact_missing!r}")
            if unexpected:
                details.append(f"unexpected={unexpected!r}")
            if not exact_missing and not unexpected:
                details.append("column order differs")
            raise ValueError(
                f"{path}: header does not match exact schema; " + "; ".join(details)
            )
    return header


def read_tsv_with_header_snapshot(
    path: Path,
    *,
    required_columns: Sequence[str] = (),
    exact_columns: Sequence[str] | None = None,
    encoding: str = "utf-8",
) -> tuple[tuple[str, ...], list[dict[str, str]], str]:
    """Parse and hash one exact TSV byte snapshot without reopening its path."""

    payload = path.read_bytes()
    try:
        text = payload.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path}: invalid {encoding} text") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t")
    header = validate_delimited_header(
        reader.fieldnames,
        path=path,
        required_columns=required_columns,
        exact_columns=exact_columns,
    )
    rows: list[dict[str, str]] = []
    for row_index, row in enumerate(reader, start=2):
        if None in row:
            raise ValueError(
                f"{path}:{row_index}: row has more cells than declared header"
            )
        truncated = [column for column, value in row.items() if value is None]
        if truncated:
            raise ValueError(
                f"{path}:{row_index}: row has fewer cells than declared header; "
                f"missing cells={truncated!r}"
            )
        rows.append(dict(row))
    return header, rows, hashlib.sha256(payload).hexdigest().upper()


def file_sha256(path: Path, *, uppercase: bool = True) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    value = digest.hexdigest()
    return value.upper() if uppercase else value


def write_tsv(
    path: Path,
    rows: Iterable[Mapping[str, Any]],
    fieldnames: Sequence[str],
    *,
    encoding: str = "utf-8",
    extrasaction: Literal["ignore", "raise"] = "ignore",
    formatter: Callable[[Any], str] | None = None,
    lineterminator: str | None = None,
) -> None:
    write_delimited_rows(
        path,
        rows,
        fieldnames,
        delimiter="\t",
        encoding=encoding,
        extrasaction=extrasaction,
        formatter=formatter,
        lineterminator=lineterminator,
    )


def write_delimited_rows(
    path: Path,
    rows: Iterable[Mapping[str, Any]],
    fieldnames: Sequence[str],
    *,
    delimiter: str = ",",
    encoding: str = "utf-8",
    extrasaction: Literal["ignore", "raise"] = "ignore",
    formatter: Callable[[Any], str] | None = None,
    lineterminator: str | None = None,
) -> None:
    with path.open(
        "w",
        newline="",
        encoding=encoding,
        buffering=1024 * 1024,
    ) as handle:
        writer = csv.DictWriter(
            handle,
            **_delimited_writer_kwargs(
                fieldnames,
                delimiter=delimiter,
                extrasaction=extrasaction,
                lineterminator=lineterminator,
            ),
        )
        _write_formatted_delimited_rows(
            writer,
            rows,
            fieldnames,
            extrasaction=extrasaction,
            formatter=formatter,
        )


def _delimited_writer_kwargs(
    fieldnames: Sequence[str],
    *,
    delimiter: str,
    extrasaction: Literal["ignore", "raise"],
    lineterminator: str | None,
) -> dict[str, Any]:
    if extrasaction not in {"ignore", "raise"}:
        raise ValueError("extrasaction must be 'ignore' or 'raise'")
    writer_kwargs: dict[str, Any] = {
        "delimiter": delimiter,
        "fieldnames": fieldnames,
        "extrasaction": extrasaction,
    }
    if lineterminator is not None:
        writer_kwargs["lineterminator"] = lineterminator
    return writer_kwargs


def _write_formatted_delimited_rows(
    writer: Any,
    rows: Iterable[Mapping[str, Any]],
    fieldnames: Sequence[str],
    *,
    extrasaction: Literal["ignore", "raise"],
    formatter: Callable[[Any], str] | None,
) -> None:
    value_formatter = formatter or format_diagnostic_value
    fieldname_set = set(fieldnames)
    writer.writeheader()
    for row in rows:
        if extrasaction == "raise":
            extra_fields = set(row) - fieldname_set
            if extra_fields:
                joined = ", ".join(repr(field) for field in extra_fields)
                raise ValueError(
                    "dict contains fields not in fieldnames: " + joined,
                )
        writer.writerow(
            {key: value_formatter(row.get(key, "")) for key in fieldnames},
        )


def escape_excel_formula(value: str) -> str:
    if value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def format_machine_float(value: float) -> str:
    """Format a machine-handoff float without losing binary precision.

    Python's repr is the shortest decimal that round-trips to the same float;
    display rounding such as ``.6g`` moves an m/z by up to ppm scale.
    """

    if not math.isfinite(value):
        return ""
    if value.is_integer():
        return str(int(value))
    return repr(value)


def format_diagnostic_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if math.isnan(value):
            return ""
        return f"{value:.6g}"
    return str(value)


def optional_float(value: object) -> float | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value) if math.isfinite(value) else None
    text = str(value).strip()
    if text.startswith("'"):
        text = text[1:].strip()
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def text_value(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()
