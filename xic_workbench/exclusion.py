"""Convert Workbench tables and instrument choices into a DDA exclusion run."""

from __future__ import annotations

import base64
import csv
import io
import threading
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from xic_extractor.exclusion_list.recipe import (
    DEFAULT_EXCLUSION_TOLERANCE_PPM,
    DEFAULT_SETTINGS,
    TIME_BOUNDS,
    BlankRange,
    Recipe,
    inclusion_rows,
    list_spec,
    method_settings,
    next_output_dir,
    read_recipe,
)
from xic_extractor.exclusion_list.selection import (
    MZ_DIGITS,
    RT_DIGITS,
    WHOLE_RUN,
    ExclusionList,
    NamedExclusion,
    Target,
)
from xic_extractor.tabular_io import excel_workbook, optional_float
from xic_extractor.validation_primitives import require_finite_real

if TYPE_CHECKING:
    from xic_extractor.exclusion_list.build import BlankBackground

SHEETS = {"targets": "保護目標", "named": "指定排除"}
HEADERS = ("m/z", "名稱", "開始 (min)", "結束 (min)")
_ALIASES = {
    "mz": "m/z",
    "name": "名稱",
    "compound": "名稱",
    HEADERS[2]: TIME_BOUNDS[0],
    HEADERS[3]: TIME_BOUNDS[1],
}


def review_list(item: ExclusionList) -> dict[str, Any]:
    """Use the published list's decisions, including candidates absent from the CSV."""
    from xic_extractor.exclusion_list.export import csv_rows

    def describe(target: Target) -> str:
        label = f"{target.name} m/z {target.mz}".strip()
        if (target.start, target.stop) != WHOLE_RUN:
            label += f" ({target.start:g}–{target.stop:g} min)"
        return label

    return {
        "rows": list(csv_rows(item)),
        "strengths": item.background_apex,
        "conflicts": [
            {
                "candidate": conflict.candidate,
                "targets": [describe(target) for target in conflict.targets],
                "kept": conflict.kept,
            }
            for conflict in item.conflicts
        ],
        "outside": [asdict(entry) for entry in item.named_outside_range],
    }


class MethodChanged(ValueError):
    """An automatic setting belongs to an older RAW revision."""


def _revision(path: Path, dll: Path) -> str:
    stat = path.stat()
    return f"{path}|{dll}|{stat.st_dev}:{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}"


class ExclusionDraft:
    """Reuse one blank's measured windows across edits, never a previous selection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._blank: BlankBackground | None = None
        self._key: tuple[Any, ...] = ()
        self._version = ""

    def background(
        self, recipe: Recipe, values: dict[str, Any]
    ) -> tuple[str, BlankBackground]:
        from xic_extractor.exclusion_list.build import read_background

        dll = Path(values["dll_dir"])
        version = values.get("blank_version")
        reference = values.get("reference_raw")

        message = "空白針已變更，請重新選取 RAW 確認背景訊號。"

        def checked_revision() -> str:
            revision = _revision(recipe.blank, dll)
            if revision != values["blank_revision"]:
                raise MethodChanged(message)
            if (
                reference
                and _revision(_raw_path(reference), dll) != values["reference_revision"]
            ):
                raise MethodChanged("參考方法已變更，請重新確認儀器設定。")
            return revision

        with self._lock:
            current = checked_revision(), recipe.settings.intensity_threshold
            if version is not None and (
                version != self._version or current != self._key
            ):
                raise ValueError(message)
            if self._blank is None or current != self._key:
                blank = read_background(recipe, dll)
                checked_revision()
                self._blank = blank
                self._key = current
                self._version = uuid.uuid4().hex
            return self._version, self._blank

    def preview(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_extractor.exclusion_list.build import select_lists

        recipe = workbench_recipe(values)
        try:
            version, blank = self.background(recipe, values)
        except MethodChanged:
            return {"refresh_method": True}
        (item,) = select_lists(recipe, blank).lists
        selected = {
            (row.background.ion, row.background.start)
            for row in item.rows
            if row.background
        }
        return {
            **review_list(item),
            "version": version,
            "named": item.named_rows,
            "rt": item.spec.rt,
            "whole_run": sum(
                row.start == 0 and row.stop >= blank.run_end for row in item.rows
            ),
            "peaks": [
                (
                    round(w.mz, MZ_DIGITS),
                    w.apex,
                    (w.ion, w.start) in selected,
                    round(w.start, RT_DIGITS),
                    round(w.stop, RT_DIGITS),
                )
                for w in item.candidates
            ],
        }


def form_defaults() -> dict[str, Any]:
    return {
        "settings": {
            **asdict(DEFAULT_SETTINGS),
            "exclusion_tolerance_ppm": DEFAULT_EXCLUSION_TOLERANCE_PPM,
        },
        "columns": HEADERS,
        "titles": SHEETS,
    }


def _raw_path(raw: str) -> Path:
    path = Path(raw).expanduser().resolve()
    if path.suffix.lower() != ".raw" or not path.is_file():
        raise ValueError("請選擇存在的 RAW 檔案。")
    return path


def read_method(values: dict[str, Any]) -> dict[str, Any]:
    from xic_extractor.raw.reader import RawReaderError, open_raw

    try:
        raw = _raw_path(values["raw"])
        dll = Path(values["dll_dir"])
        revision = _revision(raw, dll)
        with open_raw(raw, dll) as handle:
            settings, lc = handle.dda_method()
            ranges = handle.ms1_scan_mass_ranges()
        if _revision(raw, dll) != revision:
            raise MethodChanged("讀取時 RAW 已變更，請重新選取檔案。")
        return {
            "revision": revision,
            "lc": asdict(lc),
            "ranges": ranges,
            "settings": settings,
        }
    except RawReaderError as exc:
        raise ValueError(str(exc)) from exc


def workbench_recipe(values: dict[str, Any]) -> Recipe:
    raw = values.get("blank_raw")
    blank = _raw_path(raw) if raw else None
    if values.get("recipe"):
        return read_recipe(Path(values["recipe"]).expanduser().resolve(), blank=blank)
    if not blank:
        raise ValueError("請選擇空白 RAW 檔案。")
    method = method_settings(values["method"])
    tolerance = require_finite_real(
        values["exclusion_tolerance_ppm"], positive=True, field="排除容差"
    )
    rt = values["rt"]
    if not isinstance(rt, bool):
        raise ValueError("請指定是否依時間排除。")
    scan = values.get("scan_range")
    specs = (
        BlankRange(tolerance, rt)
        if scan is None
        else (
            list_spec(
                {
                    "name": "Exclusion",
                    "scan_range": scan,
                    "rt": rt,
                    "exclusion_tolerance_ppm": tolerance,
                }
            ),
        )
    )
    targets = []
    named = []
    for kind, rows in _tables(values).items():
        for number, row in enumerate(rows, 1):
            where = f"{SHEETS[kind]}第 {number} 列"
            mz = optional_float(row[0])
            if mz is None or mz <= 0:
                raise ValueError(f"{where}的 m/z 必須是正數。")
            if kind == "named":
                named.append(NamedExclusion(row[1] or f"mz{mz:g}", mz))
                continue
            start, stop = WHOLE_RUN
            if row[2] or row[3]:
                a, b = optional_float(row[2]), optional_float(row[3])
                if a is None or b is None or not 0 <= a < b:
                    raise ValueError(
                        f"{where}請填完整起訖時間，結束須晚於開始，或兩欄都留空。"
                    )
                start, stop = a, b
            targets.append(Target(row[1], mz, start, stop, "Workbench"))
    return Recipe(
        blank, next_output_dir(blank), tuple(targets), tuple(named), method, specs
    )


def _tables(values: dict[str, Any]) -> dict[str, list[list[str]]]:
    tables = {}
    for kind in SHEETS:
        rows = values[kind]
        width = 4 if kind == "targets" else 2
        if not isinstance(rows, list) or any(
            not isinstance(row, list)
            or len(row) != width
            or not all(isinstance(cell, str) for cell in row)
            for row in rows
        ):
            raise ValueError(f"請確認{SHEETS[kind]}的欄位。")
        tables[kind] = [
            [cell.strip() for cell in row]
            for row in rows
            if any(cell.strip() for cell in row)
        ]
    return tables


def _columns(rows: list[list[str]], first_line: int) -> list[list[str]]:
    if not rows:
        return []
    first = [_ALIASES.get(c.lower(), c.lower()) for c in rows[0]]
    if "m/z" not in first:
        if optional_float(first[0]) is None:
            raise ValueError("找不到 m/z 欄。請保留欄名，或把 m/z 放在第一欄。")
        if any(len(row) > 4 for row in rows):
            raise ValueError("超過四欄，請連同欄名一起匯入。")
        return [row + [""] * (4 - len(row)) for row in rows]
    if first.count("名稱") > 1:
        raise ValueError("有重複的欄名，請每個欄位只保留一欄。")
    if any(any(row[len(first) :]) for row in rows[1:]):
        raise ValueError("有資料缺少欄名，請確認第一列。")
    mapped = inclusion_rows(first, rows[1:], "匯入清單", first_line + 1)
    return [
        [row.get(key, "") for key in (*HEADERS[:2], *TIME_BOUNDS)] for _, row in mapped
    ]


def _read_rows(rows: Any) -> list[list[str]]:
    data = []
    first_line = 1
    for row in rows:
        cells = [str(cell).strip() if cell is not None else "" for cell in row]
        if not data and not any(cells):
            first_line += 1
        else:
            data.append(cells)
    return [row for row in _columns(data, first_line) if any(row)]


def read_tables(path: Path) -> dict[str, list[list[str]]]:
    if path.suffix != ".xlsx":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return {
                "unassigned": _read_rows(
                    csv.reader(stream, delimiter="," if path.suffix == ".csv" else "\t")
                )
            }
    with excel_workbook(path) as book:
        names = {title: key for key, title in SHEETS.items()}
        result = {}
        for sheet in book.worksheets:
            if sheet.title not in names and len(book.worksheets) > 1:
                raise ValueError(
                    "工作表請命名為「保護目標」和「指定排除」，或直接貼上。"
                )

            def records(sheet):
                for row in sheet.iter_rows():
                    for cell in row:
                        if cell.data_type in {"f", "e"}:
                            raise ValueError(
                                f"{sheet.title} 的 {cell.coordinate} 含公式或錯誤，"
                                "請貼上值。"
                            )
                    yield [cell.value for cell in row]

            result[names.get(sheet.title, "unassigned")] = _read_rows(records(sheet))
        return result


def clipboard_rows(text: str) -> list[list[str]]:
    return _read_rows(csv.reader(io.StringIO(text), delimiter="\t"))


def export_tables(values: dict[str, Any]) -> dict[str, str]:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)
    for kind, rows in _tables(values).items():
        sheet = book.create_sheet(SHEETS[kind])
        sheet.freeze_panes = "A2"
        sheet.append(HEADERS if kind == "targets" else HEADERS[:2])
        sheet.row_dimensions[1].height = 22
        for col, cell in enumerate(sheet[1], 1):
            sheet.column_dimensions[get_column_letter(col)].width = (
                32 if col == 2 else 19
            )
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="165E70")
        for line, row in enumerate(rows, 2):
            for col, text in enumerate(row, 1):
                if not text:
                    continue
                cell = sheet.cell(line, col)
                number = optional_float(text) if col != 2 else None
                if number is None:
                    cell.value = text
                    cell.data_type = "s"
                else:
                    cell.value = number
    buffer = io.BytesIO()
    book.save(buffer)
    return {"content": base64.b64encode(buffer.getvalue()).decode("ascii")}
