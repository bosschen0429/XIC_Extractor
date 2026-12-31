"""Excel copies of Workbench tables for people editing or reviewing a batch."""

from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Sequence
from io import BytesIO, StringIO
from pathlib import Path


def excel_copy(path: Path, data: bytes) -> bytes:
    if path.suffix.lower() != ".tsv":
        raise ValueError("這份檔案不支援匯出 Excel。")
    rows = csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), delimiter="\t")
    return workbook_bytes(path.stem, next(rows, []), rows)


def workbook_bytes(
    name: str, columns: Sequence[str], rows: Iterable[Sequence[str]]
) -> bytes:
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS, SAMPLE_ROLES

    if not columns or len(columns) > 16384:
        raise ValueError("請確認表格有欄名，且不超過 Excel 的 16384 欄。")
    book = Workbook(write_only=True)
    sheet = book.create_sheet(name[:31])
    matrix = tuple(columns[:2]) == ("Mz", "RT")
    roster = tuple(columns) == SAMPLE_METADATA_COLUMNS
    sheet.freeze_panes = "C2" if matrix or roster else "B2"
    for index, key in enumerate(columns, 1):
        column = sheet.column_dimensions[get_column_letter(index)]
        column.width = min(48, max(17, len(key) + 6))
        column.hidden = roster and key == "schema_version"
    heading = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="125E73")

    def text(value: str):
        cell = WriteOnlyCell(sheet, value)
        cell.data_type = "s"
        cell.number_format = "@"
        return cell

    header = [text(key) for key in columns]
    for cell in header:
        cell.font = heading
        cell.fill = fill
    sheet.append(header)
    numbers = {
        "mz",
        "rt_min",
        "rt_max",
        "expected_rt_min",
        "Mz",
        "RT",
        "injection_order",
        "source_matrix_row_index",
    }

    def value(key: str, token: str):
        if not token:
            return None
        if matrix or key in numbers:
            try:
                number = float(token)
                if math.isfinite(number):
                    return number
            except ValueError:
                pass
        return text(token)

    count = 1
    for count, row in enumerate(rows, 2):
        if count > 1048576:
            raise ValueError("資料超過 Excel 單張工作表的列數上限。")
        sheet.append(
            [value(key, token) for key, token in zip(columns, row, strict=True)]
        )
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{count}"
    if roster and count > 1:
        for key, values in (
            ("sample_role", SAMPLE_ROLES),
            ("excluded", ("true", "false")),
        ):
            letter = get_column_letter(columns.index(key) + 1)
            choices = DataValidation(type="list", formula1=f'"{",".join(values)}"')
            choices.add(f"{letter}2:{letter}{count}")
            sheet.data_validations.append(choices)
    output = BytesIO()
    book.save(output)
    return output.getvalue()
