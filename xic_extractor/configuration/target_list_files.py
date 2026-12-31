"""Targeted target-list XLSX: a Targets sheet, plus Delta Mass details when used.

Targets that declare Delta Mass ions may add a ``Delta Mass`` sheet (one row per
ion) and a ``Delta Mass Settings`` sheet (settings shared by the whole list).
Batch and machine settings never live in the list.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from zipfile import BadZipFile

from xic_extractor.configuration.atomic_write import replace_file
from xic_extractor.configuration.csv_io import (
    REQUIRED_TARGET_FIELDS,
    TARGET_FIELDS,
)
from xic_extractor.configuration.delta_mass_table import (
    DELTA_MASS_HEADERS,
    DELTA_MASS_SETTING_KEYS,
    DELTA_MASS_SETTINGS_HEADERS,
    DELTA_MASS_SETTINGS_SHEET,
    DELTA_MASS_SHEET,
    delta_mass_rows,
    delta_mass_setting_rows,
    parse_delta_mass_rows,
)
from xic_extractor.configuration.models import ConfigError, Target
from xic_extractor.configuration.targets import (
    parse_target_rows,
    targets_delta_mass_payload,
)

TARGETS_SHEET = "Targets"
_REQUIRED_COLUMNS = {
    TARGETS_SHEET: set(REQUIRED_TARGET_FIELDS),
    DELTA_MASS_SHEET: {"Target", "Delta m/z"},
    DELTA_MASS_SETTINGS_SHEET: {"key", "value"},
}
_HEADER_NOTES = {
    TARGETS_SHEET: {
        "label": "目標名稱，不可重複。",
        "mz": "基準 m/z（定量離子）。",
        "expected_rt_min": "預期 RT（分鐘）。",
        "role": "analyte 或 istd。",
        "istd_pair": "配對 ISTD 的 label；ISTD 列留空。",
        "cid_nl_loss_da": "選填。中性丟失（Da），如 116.0474。",
        "product_mz": (
            "選填。PI 產物離子 m/z，如 112.05054。"
            "與 NL 或 Delta Mass 並用時須在同一峰全部符合。"
        ),
        "delta_mass_mz": (
            "選填。伴隨離子與 mz 的精確質量差，逗號分隔，如 +1.0021, +4.0052。"
        ),
    },
    DELTA_MASS_SHEET: {
        "Target": "Targets 的 label。",
        "Position": "離子名稱，通常同 Δm/z。",
        "Delta m/z": "精確質量差；須列在 delta_mass_mz。",
        "Ratio Min": "強度比下限（伴隨 ÷ 基準），只記錄。",
        "Ratio Max": "強度比上限（伴隨 ÷ 基準），只記錄。",
        "Compare Shape": "TRUE＝比對峰形。",
    },
}


@dataclass(frozen=True)
class TargetList:
    """Admitted targets with their table rows and Delta Mass details."""

    targets: tuple[Target, ...]
    target_rows: tuple[Mapping[str, str], ...]
    delta_mass: Mapping | None = field(default=None)


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).lower() if isinstance(value, bool) else str(value)


def create_target_list(
    target_rows: Sequence[Mapping[str, str]], *, delta_mass: Mapping | None = None
) -> TargetList:
    """Admit an edited list without reading files."""
    targets = parse_target_rows(target_rows, delta_mass=delta_mass)
    return TargetList(
        targets,
        tuple(
            MappingProxyType({key: _cell_text(value) for key, value in row.items()})
            for row in target_rows
        ),
        targets_delta_mass_payload(targets),
    )


def load_target_list(path: Path) -> TargetList:
    tables = _read_workbook(path)
    settings = {}
    for row in tables.get(DELTA_MASS_SETTINGS_SHEET, []):
        key = row.get("key", "")
        if key not in DELTA_MASS_SETTING_KEYS:
            raise ConfigError(
                f"{path}/{DELTA_MASS_SETTINGS_SHEET}: 不支援的設定「{key}」；"
                f"可用設定：{'、'.join(DELTA_MASS_SETTING_KEYS)}"
            )
        if key in settings:
            raise ConfigError(f"{path}/{DELTA_MASS_SETTINGS_SHEET}: 設定「{key}」重複")
        settings[key] = row.get("value", "")
    details = (
        parse_delta_mass_rows(tables.get(DELTA_MASS_SHEET, []), settings)
        if DELTA_MASS_SHEET in tables or settings
        else None
    )
    try:
        return create_target_list(tables[TARGETS_SHEET], delta_mass=details)
    except ConfigError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def save_target_list(target_list: TargetList, path: Path) -> None:
    rows = target_list.target_rows
    tables: dict[str, tuple[Sequence[str], Sequence[Mapping[str, object]]]] = {
        TARGETS_SHEET: (_target_fields(rows), rows)
    }
    if target_list.delta_mass:
        tables[DELTA_MASS_SHEET] = (
            DELTA_MASS_HEADERS,
            delta_mass_rows(target_list.delta_mass),
        )
        settings = delta_mass_setting_rows(target_list.delta_mass)
        if settings:
            tables[DELTA_MASS_SETTINGS_SHEET] = (DELTA_MASS_SETTINGS_HEADERS, settings)
    _save_workbook(path, tables)


def _read_workbook(path: Path) -> dict[str, list[dict[str, str]]]:
    import openpyxl

    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise ConfigError(f"{path}: 請選擇 .xlsx 文件。")
    try:
        book = openpyxl.load_workbook(path, read_only=True, data_only=False)
    except (OSError, ValueError, KeyError, BadZipFile) as exc:
        raise ConfigError(
            f"{path}: 無法讀取這個 XLSX；請確認檔案沒有損壞，也沒有在 Excel 中開著。"
        ) from exc
    try:
        actual = set(book.sheetnames)
        unknown = actual - set(_REQUIRED_COLUMNS)
        if TARGETS_SHEET not in actual or unknown:
            raise ConfigError(
                f"{path}: 需要 {TARGETS_SHEET} 工作表；另外只接受 "
                f"{DELTA_MASS_SHEET} 與 {DELTA_MASS_SETTINGS_SHEET}。"
            )
        tables = {}
        for name in sorted(actual):
            data = []
            for cells in book[name].iter_rows():
                if any(cell.data_type in {"f", "e"} for cell in cells):
                    raise ConfigError(
                        f"{path}/{name}: 不接受公式或 Excel 錯誤；請貼上實際值。"
                    )
                data.append([_cell_text(cell.value) for cell in cells])
            if (
                not data
                or len(set(data[0])) != len(data[0])
                or any(not h for h in data[0])
            ):
                raise ConfigError(f"{path}/{name}: 欄位名稱不可空白或重複。")
            required = _REQUIRED_COLUMNS[name]
            if not required <= set(data[0]):
                raise ConfigError(
                    f"{path}/{name}: 缺少欄位："
                    + "、".join(sorted(required - set(data[0])))
                )
            headers = data[0]
            tables[name] = []
            for row in data[1:]:
                if len(row) > len(headers):
                    raise ConfigError(f"{path}/{name}: 資料列超出標題欄數。")
                if any(row):
                    row.extend([""] * (len(headers) - len(row)))
                    tables[name].append(dict(zip(headers, row, strict=True)))
        return tables
    finally:
        book.close()


def _target_fields(rows: Sequence[Mapping[str, str]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys([*TARGET_FIELDS, *(key for row in rows for key in row)]))


def _save_workbook(path: Path, tables: Mapping) -> None:
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill

    path = Path(path).absolute()
    if path.suffix.lower() != ".xlsx" or path.is_symlink() or path.is_dir():
        raise ConfigError(f"{path}: 僅可寫入 .xlsx 文件。")
    path.parent.mkdir(parents=True, exist_ok=True)
    book = openpyxl.Workbook()
    book.remove(book.active)
    staged = None
    try:
        for name, (fields, rows) in tables.items():
            sheet = book.create_sheet(name)
            _write_text_row(sheet, 1, fields)
            for index, row in enumerate(rows, start=2):
                _write_text_row(sheet, index, (row.get(key) for key in fields))
            notes = _HEADER_NOTES.get(name, {})
            for cell in sheet[1]:
                if cell.value in notes:
                    cell.comment = Comment(
                        notes[cell.value], "XIC Extractor", width=260, height=70
                    )
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="24445C")
                sheet.column_dimensions[cell.column_letter].width = (
                    28 if cell.value != "description" else 80
                )
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
        with tempfile.NamedTemporaryFile(
            dir=path.parent, suffix=".xlsx", delete=False
        ) as handle:
            staged = Path(handle.name)
        book.save(staged)
        load_target_list(staged)
        replace_file(staged, path)
    finally:
        book.close()
        if staged is not None:
            staged.unlink(missing_ok=True)


def _write_text_row(sheet, index, values):
    for column, value in enumerate(values, start=1):
        text = "" if value is None else str(value)
        cell = sheet.cell(index, column)
        if len(text) > 32767:
            raise ConfigError(
                f"{sheet.title}/{cell.coordinate}: 文字超過 32767 字元，未儲存。"
            )
        cell.value = text
        cell.data_type = "s"
        cell.number_format = "@"
