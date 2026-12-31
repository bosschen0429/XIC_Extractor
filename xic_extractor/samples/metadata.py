from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from xic_extractor.samples.groups import SAMPLE_CODE as _SAMPLE_CODE
from xic_extractor.samples.groups import canonicalize_sample_groups
from xic_extractor.tabular_io import excel_table_rows, excel_workbook

SAMPLE_METADATA_SCHEMA_VERSION = "sample_metadata"
SAMPLE_METADATA_COLUMNS: tuple[str, ...] = (
    "schema_version",
    "sample_name",
    "raw_stem",
    "injection_order",
    "sample_role",
    "batch_id",
    "prep_batch_id",
    "matrix_type",
    "group",
    "excluded",
    "exclusion_reason",
)
SampleRole = Literal["sample", "qc", "std", "blank", "other"]
SAMPLE_ROLES: tuple[SampleRole, ...] = ("sample", "qc", "std", "blank", "other")
_LEGACY_ROLES: Mapping[str, SampleRole] = {
    "study_sample": "sample",
    "pooled_qc": "qc",
    "calibrator": "std",
    "solvent": "other",
    "system_suitability": "other",
}
_SEQUENCE_HEADER_ALIASES: Mapping[str, frozenset[str]] = {
    "order": frozenset(
        {"id", "no", "index", "order", "injection order", "序號", "編號", "項次"}
    ),
    "raw_stem": frozenset(
        {"file name", "filename", "raw file", "raw", "檔案", "檔名", "檔案名稱"}
    ),
    "sample_name": frozenset(
        {
            "sample",
            "sample name",
            "sample id",
            "樣品",
            "樣品名稱",
            "樣本",
            "樣本名稱",
        }
    ),
    "method": frozenset({"method", "instrument method", "方法"}),
    "sample_role": frozenset({"sample type", "type", "role", "類別", "類型", "角色"}),
    "group": frozenset({"group", "組別", "分組"}),
    "batch_id": frozenset({"batch", "batch id", "批次"}),
}
_SEQUENCE_HEADER_FIELD_BY_ALIAS = {
    alias: field
    for field, aliases in _SEQUENCE_HEADER_ALIASES.items()
    for alias in aliases
}


@dataclass(frozen=True)
class SampleMetadata:
    sample_name: str
    raw_stem: str
    injection_order: int | None = None
    sample_role: SampleRole | None = None
    batch_id: str = ""
    prep_batch_id: str = ""
    matrix_type: str = ""
    group: str = ""
    excluded: bool = False
    exclusion_reason: str = ""


class SampleMetadataError(ValueError):
    """Raised when sample metadata cannot be treated as a shared contract."""


SequenceConflictKind = Literal["duplicate_order", "name_mismatch"]


@dataclass(frozen=True, slots=True)
class SequenceConflict:
    """A document disagreement that is reported, never silently resolved.

    ``duplicate_order``: several rows carry one printed number (``detail``).
    ``name_mismatch``: a row's file name and sample text name different sample
    codes (``detail`` lists them).
    """

    kind: SequenceConflictKind
    sequence_names: tuple[str, ...]
    detail: str


@dataclass(frozen=True, slots=True)
class SequenceMatchReport:
    """Auditable projection of one sequence source onto the active RAW files.

    A canonical roster supplies all annotation columns. Ordinary sequences can
    infer roles from names and methods even when no role was written.
    """

    rows: tuple[SampleMetadata, ...]
    matched_raw_stems: tuple[str, ...]
    unmatched_raw_stems: tuple[str, ...]
    unmatched_sequence_names: tuple[str, ...]
    ambiguous_sequence_names: tuple[str, ...]
    conflicts: tuple[SequenceConflict, ...] = ()
    canonical_roster: bool = False
    unwritten_role_raw_stems: frozenset[str] = frozenset()

    @property
    def matched_count(self) -> int:
        return len(self.matched_raw_stems)


def parse_sample_role(text: str | None) -> SampleRole | None:
    """A written role, mapping earlier role names; blank or unknown is unspecified.

    Raises ``ValueError`` for any other text.
    """
    value = (text or "").strip().lower()
    if value in {"", "unknown"}:
        return None
    for role in SAMPLE_ROLES:
        if value == role:
            return role
    if value in _LEGACY_ROLES:
        return _LEGACY_ROLES[value]
    raise ValueError(f"unsupported sample_role {text!r}")


def infer_sample_role(
    sample_type: str | None,
    sample_name: str | None = None,
    comment: str | None = None,
) -> SampleRole:
    """Infer SampleRole from Thermo SampleType and text metadata; else other."""
    combined = f"{sample_name or ''} {comment or ''}".upper()
    if re.search(r"(?:^|[\W_])(?:(?:POOLED|POOL)[_\s]?)?QC\d*(?:[\W_]|$)", combined):
        return "qc"
    if re.search(r"(?:^|[\W_])(?:BLANK|BLK)\d*(?:[\W_]|$)", combined):
        return "blank"
    if re.search(
        r"(?:^|[\W_])(?:SDOLEK|SDO(?:[_-]LEK)?|SST|SUITABILITY"
        r"|SOLVENT|WASH|STOPFLOW|COLUMNWASH)(?:[\W_]|$)",
        combined,
    ):
        return "other"
    if re.search(
        r"(?:^|[\W_])(?:CAL|CALIBRATOR|STD|STANDARD|MIX[_\s]?STDS)\d*(?:[\W_]|$)",
        combined,
    ):
        return "std"

    st = (sample_type or "").strip().lower()
    if st in {"unknown", "sample"}:
        return "sample"
    if st in {"standard", "calibrator"}:
        return "std"
    try:
        written = parse_sample_role(st)
    except ValueError:
        written = None
    if written is not None:
        return written
    return "sample" if sample_name else "other"


def normalize_for_matching(s: str) -> str:
    """Normalize file or sample string for resilient fuzzy matching."""
    s = re.sub(r"\.(raw|mzml|csv|tsv|txt)$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"tissue", "", s, flags=re.IGNORECASE)
    s = re.sub(r"and", "", s, flags=re.IGNORECASE)
    s = s.replace("+", "")
    return re.sub(r"[^a-zA-Z0-9]", "", s).lower()


def _normalize_sequence_header(value: object) -> str:
    text = str(value).strip().lower().replace("_", " ")
    return " ".join(re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff\s]", " ", text).split())


def _best_sequence_header(
    rows: Iterable[Sequence[object]],
) -> tuple[int, dict[str, int], tuple[str, ...], int] | None:
    best: tuple[int, dict[str, int], tuple[str, ...], int] | None = None
    best_score = -1
    for row_idx, row in enumerate(rows):
        header_map: dict[str, int] = {}
        duplicate_fields: set[str] = set()
        for col_idx, value in enumerate(row):
            field = _SEQUENCE_HEADER_FIELD_BY_ALIAS.get(
                _normalize_sequence_header(value)
            )
            if field is None:
                continue
            if field in header_map:
                duplicate_fields.add(field)
                continue
            header_map[field] = col_idx

        if "raw_stem" not in header_map and "sample_name" not in header_map:
            continue
        score = 2
        if "order" in header_map:
            score += 2
        if "method" in header_map or "sample_role" in header_map:
            score += 1
        if score > best_score:
            best_score = score
            best = (row_idx, header_map, tuple(sorted(duplicate_fields)), score)
            if score >= 5:
                break
    return best


def _require_sequence_header(
    candidate: tuple[int, dict[str, int], tuple[str, ...], int] | None,
    *,
    source_name: str,
    source_kind: str,
) -> tuple[int, dict[str, int]]:
    if candidate is None:
        raise SampleMetadataError(
            f"{source_name}: {source_kind} 缺少樣品識別標頭 "
            "(Sample ID/Sample Name/File Name/Raw File)"
        )
    row_idx, header_map, duplicate_fields, _score = candidate
    if duplicate_fields:
        fields = ", ".join(duplicate_fields)
        raise SampleMetadataError(
            f"{source_name}: {source_kind} 標頭語義不明確，欄位重複 ({fields})"
        )
    return row_idx, header_map


def _parse_xlsx_sequence_table(
    xlsx_path: Path,
) -> list[dict[str, Any]] | tuple[SampleMetadata, ...]:
    if not xlsx_path.is_file():
        raise SampleMetadataError(f"{xlsx_path}: file not found")
    try:
        with excel_workbook(xlsx_path) as wb:
            roster = _excel_roster(wb, xlsx_path)
            if roster is not None:
                return roster
            return _read_xlsx_sequence_rows(wb, source_name=xlsx_path.name)
    except ValueError as exc:
        raise SampleMetadataError(str(exc)) from exc


def _excel_roster(book: Any, path: Path) -> tuple[SampleMetadata, ...] | None:
    roster = None
    for sheet in book.worksheets:
        with closing(sheet.iter_rows(values_only=True, max_row=20)) as rows:
            for row in rows:
                header = {str(cell).strip() for cell in row}
                if not header.intersection({"sample_name", "raw_stem"}):
                    continue
                if not header.intersection(
                    {"schema_version", "excluded", "exclusion_reason"}
                ):
                    continue
                if roster is not None:
                    raise SampleMetadataError(
                        f"{path.name} 含多份樣本表，請只保留一份。"
                    )
                roster = sheet
                break
    if roster is None:
        return None
    rows = excel_table_rows(roster, path, SAMPLE_METADATA_COLUMNS)
    return parse_sample_metadata(rows, source=str(path))


def _read_xlsx_sequence_rows(wb: Any, *, source_name: str) -> list[dict[str, Any]]:
    best_sheet = None
    best_candidate: tuple[int, dict[str, int], tuple[str, ...], int] | None = None
    best_score = -1

    for ws in wb.worksheets:
        with closing(ws.iter_rows(values_only=True, max_row=20)) as rows:
            candidate = _best_sequence_header(rows)
        if candidate is not None and candidate[3] > best_score:
            best_score = candidate[3]
            best_sheet = ws
            best_candidate = candidate
        if best_score >= 5:
            break

    best_header_row, best_header_map = _require_sequence_header(
        best_candidate,
        source_name=source_name,
        source_kind="Excel 工作表",
    )
    assert best_sheet is not None

    results: list[dict[str, Any]] = []
    auto_order = 1
    for row_idx, row in enumerate(best_sheet.iter_rows(values_only=True)):
        if row_idx <= best_header_row or not row or not any(row):
            continue
        cells = [str(c).strip() if c is not None else "" for c in row]

        order_val: int | None = None
        if "order" in best_header_map and best_header_map["order"] < len(cells):
            raw_order = cells[best_header_map["order"]]
            m = re.match(r"^\d+", raw_order)
            if m:
                order_val = int(m.group(0))

        file_name = (
            cells[best_header_map["raw_stem"]]
            if "raw_stem" in best_header_map
            and best_header_map["raw_stem"] < len(cells)
            else ""
        )
        sample_name = (
            cells[best_header_map["sample_name"]]
            if "sample_name" in best_header_map
            and best_header_map["sample_name"] < len(cells)
            else ""
        )
        role_text = (
            cells[best_header_map["sample_role"]]
            if "sample_role" in best_header_map
            and best_header_map["sample_role"] < len(cells)
            else ""
        )
        method_text = (
            cells[best_header_map["method"]]
            if "method" in best_header_map and best_header_map["method"] < len(cells)
            else ""
        )
        group_text = (
            cells[best_header_map["group"]]
            if "group" in best_header_map and best_header_map["group"] < len(cells)
            else ""
        )
        batch_text = (
            cells[best_header_map["batch_id"]]
            if "batch_id" in best_header_map
            and best_header_map["batch_id"] < len(cells)
            else ""
        )

        if not file_name and not sample_name:
            continue

        results.append(
            {
                "order": order_val if order_val is not None else auto_order,
                "raw_stem": file_name,
                "sample_name": sample_name or file_name,
                "sample_role": role_text,
                "method": method_text,
                "group": group_text,
                "batch_id": batch_text,
            }
        )
        auto_order += 1

    if not results:
        raise SampleMetadataError(f"{source_name}: Excel 工作表沒有有效的樣品資料列")
    return results


def _parse_generic_tabular_sequence(path: Path) -> list[dict[str, Any]]:
    """Parse sequence table from generic CSV/TSV without schema_version."""
    if not path.is_file():
        raise SampleMetadataError(f"{path}: file not found")
    delimiter = "\t" if path.suffix.lower() in {".tsv", ".txt"} else ","
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.reader(handle, delimiter=delimiter))

    if not rows:
        raise SampleMetadataError(f"{path.name}: empty file")

    best_header_row, best_header_map = _require_sequence_header(
        _best_sequence_header(rows[:20]),
        source_name=path.name,
        source_kind="文字表格",
    )

    results: list[dict[str, Any]] = []
    auto_order = 1
    for row_idx, row in enumerate(rows):
        if row_idx <= best_header_row or not row or not any(row):
            continue
        cells = [c.strip() for c in row]

        order_val: int | None = None
        if "order" in best_header_map and best_header_map["order"] < len(cells):
            raw_order = cells[best_header_map["order"]]
            m = re.match(r"^\d+", raw_order)
            if m:
                order_val = int(m.group(0))

        file_name = (
            cells[best_header_map["raw_stem"]]
            if "raw_stem" in best_header_map
            and best_header_map["raw_stem"] < len(cells)
            else ""
        )
        sample_name = (
            cells[best_header_map["sample_name"]]
            if "sample_name" in best_header_map
            and best_header_map["sample_name"] < len(cells)
            else ""
        )
        role_text = (
            cells[best_header_map["sample_role"]]
            if "sample_role" in best_header_map
            and best_header_map["sample_role"] < len(cells)
            else ""
        )
        method_text = (
            cells[best_header_map["method"]]
            if "method" in best_header_map and best_header_map["method"] < len(cells)
            else ""
        )
        group_text = (
            cells[best_header_map["group"]]
            if "group" in best_header_map and best_header_map["group"] < len(cells)
            else ""
        )
        batch_text = (
            cells[best_header_map["batch_id"]]
            if "batch_id" in best_header_map
            and best_header_map["batch_id"] < len(cells)
            else ""
        )

        if not file_name and not sample_name:
            continue

        results.append(
            {
                "order": order_val if order_val is not None else auto_order,
                "raw_stem": file_name,
                "sample_name": sample_name or file_name,
                "sample_role": role_text,
                "method": method_text,
                "group": group_text,
                "batch_id": batch_text,
            }
        )
        auto_order += 1

    if not results:
        raise SampleMetadataError(f"{path.name}: 文字表格沒有有效的樣品資料列")
    return results


def parse_sequence_file(path: Path) -> tuple[SampleMetadata, ...]:
    """Parse sample annotations from a laboratory spreadsheet or delimited table."""
    rows = _sequence_entries(path)
    return rows if isinstance(rows, tuple) else _metadata_from_sequence_entries(rows)


def sequence_table_suffix(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix not in {".xlsx", ".xls", ".csv", ".tsv", ".txt"}:
        raise SampleMetadataError(f"{path.name}: 不支援的序列表檔案格式 ({suffix})。")
    return suffix


def _sequence_entries(path: Path) -> list[dict[str, Any]] | tuple[SampleMetadata, ...]:
    if sequence_table_suffix(path) in {".xlsx", ".xls"}:
        return _parse_xlsx_sequence_table(path)
    return _parse_generic_tabular_sequence(path)


def _metadata_from_sequence_entries(
    raw_entries: Sequence[Mapping[str, Any]],
) -> tuple[SampleMetadata, ...]:
    metadata_rows: list[SampleMetadata] = []
    seen_names: set[str] = set()

    for idx, entry in enumerate(raw_entries, start=1):
        raw_stem = Path(entry["raw_stem"]).stem if entry["raw_stem"] else ""
        sample_name = entry["sample_name"] or raw_stem or f"sample_{idx}"

        if sample_name in seen_names:
            if raw_stem and raw_stem not in seen_names:
                sample_name = raw_stem
            else:
                sample_name = f"{sample_name}_{entry['order'] or idx}"
        seen_names.add(sample_name)

        if not raw_stem:
            raw_stem = sample_name

        role = infer_sample_role(
            entry.get("sample_role"),
            sample_name=sample_name,
            comment=f"{entry.get('method', '')} {raw_stem}",
        )

        group = entry.get("group", "")

        metadata_rows.append(
            SampleMetadata(
                sample_name=sample_name,
                raw_stem=raw_stem,
                injection_order=entry["order"],
                sample_role=role,
                batch_id=entry.get("batch_id", ""),
                prep_batch_id="",
                matrix_type="",
                group=group,
                excluded=False,
                exclusion_reason="",
            )
        )

    return _canonical_group_rows(metadata_rows)


def load_and_match_sample_metadata(
    path: Path,
    raw_stems: Sequence[str],
) -> SequenceMatchReport:
    """Load a sequence source and project it onto the active RAW stems."""
    written = (
        load_sample_roster(path)
        if path.suffix.lower() in {".csv", ".tsv", ".txt"}
        and is_sample_metadata_source(path)
        else _sequence_entries(path)
    )
    if isinstance(written, tuple):
        return replace(
            match_sample_metadata(written, raw_stems, exact_raw_stems=True),
            canonical_roster=True,
        )
    return match_sample_metadata(
        _metadata_from_sequence_entries(written),
        raw_stems,
        conflicts=_sequence_conflicts(written),
        unwritten_role_rows=frozenset(
            index for index, entry in enumerate(written) if not entry.get("sample_role")
        ),
    )


def _canonical_group_rows(rows: Sequence[SampleMetadata]) -> tuple[SampleMetadata, ...]:
    groups = canonicalize_sample_groups(row.group for row in rows)
    return tuple(
        replace(row, group=group) for row, group in zip(rows, groups, strict=True)
    )


def match_sample_metadata(
    sequence_rows: Sequence[SampleMetadata],
    raw_stems: Sequence[str],
    *,
    exact_raw_stems: bool = False,
    conflicts: tuple[SequenceConflict, ...] = (),
    unwritten_role_rows: frozenset[int] = frozenset(),
) -> SequenceMatchReport:
    """Match all sequence formats; persisted metadata uses exact RAW identity.

    Repeated names are paired by injection order with numbered RAW suffixes
    only when both populations have equal cardinality and unique orders.
    Other one-to-many matches remain ambiguous, never selected arbitrarily.
    """
    key = str.casefold if exact_raw_stems else normalize_for_matching
    normalized_raws: dict[str, list[str]] = {}
    repeated_raws: dict[str, list[str]] = {}
    for stem in raw_stems:
        normalized_raws.setdefault(key(stem), []).append(stem)
    repeated_rows: dict[str, list[int]] = {}
    ordered_matches: dict[int, str] = {}
    if not exact_raw_stems:
        for stem in raw_stems:
            repeated_raws.setdefault(_repeated_name_key(stem), []).append(stem)
        for index, row in enumerate(sequence_rows):
            repeated_rows.setdefault(normalize_for_matching(row.raw_stem), []).append(
                index
            )
        for base, indices in repeated_rows.items():
            repeated_candidates = repeated_raws.get(base, [])
            orders = [sequence_rows[i].injection_order for i in indices]
            suffixes = [
                _repeated_name_sort_key(stem)[0] for stem in repeated_candidates
            ]
            if (
                len(indices) > 1
                and len(indices) == len(repeated_candidates)
                and None not in orders
                and len(set(orders)) == len(orders)
                and len(set(suffixes)) == len(suffixes)
            ):
                indices = sorted(
                    indices, key=lambda i: sequence_rows[i].injection_order or 0
                )
                ordered_matches.update(
                    zip(
                        indices,
                        sorted(repeated_candidates, key=_repeated_name_sort_key),
                        strict=True,
                    )
                )
    candidates_by_row: list[set[str]] = []
    for index, row in enumerate(sequence_rows):
        if index in ordered_matches:
            candidates_by_row.append({ordered_matches[index]})
            continue
        values = (row.raw_stem,) if exact_raw_stems else (row.raw_stem, row.sample_name)
        candidates = {
            stem
            for value in values
            if value
            for stem in normalized_raws.get(key(value), ())
        }
        if not exact_raw_stems:
            base = normalize_for_matching(row.raw_stem)
            repeated = repeated_raws.get(base, [])
            if len(repeated_rows[base]) > 1 or (not candidates and len(repeated) > 1):
                candidates.update(repeated)
        candidates_by_row.append(candidates)
    claims: dict[str, int] = {}
    for candidates in candidates_by_row:
        for stem in candidates:
            claims[stem] = claims.get(stem, 0) + 1
    matched_by_raw: dict[str, SampleMetadata] = {}
    unwritten_role_stems: set[str] = set()
    unmatched: list[str] = []
    ambiguous: list[str] = []
    for index, candidates in enumerate(candidates_by_row):
        row = sequence_rows[index]
        name = row.raw_stem or row.sample_name
        if not candidates:
            unmatched.append(name)
            continue
        stem = next(iter(candidates))
        if len(candidates) != 1 or claims[stem] != 1:
            ambiguous.append(name)
            continue
        matched_by_raw[stem] = row
        if index in unwritten_role_rows:
            unwritten_role_stems.add(stem)
    return _sequence_match_report(
        sequence_rows,
        raw_stems,
        matched_by_raw=matched_by_raw,
        unmatched_sequence_names=unmatched,
        ambiguous_sequence_names=ambiguous,
        conflicts=conflicts,
        unwritten_role_raw_stems=frozenset(unwritten_role_stems),
    )


def _repeated_name_key(value: str) -> str:
    return normalize_for_matching(re.sub(r"[_-]\d+$", "", value))


def _repeated_name_sort_key(value: str) -> tuple[int, str]:
    match = re.search(r"[_-](\d+)$", value)
    return (int(match.group(1)) if match else 0, value)


def _sequence_match_report(
    sequence_rows: Sequence[SampleMetadata],
    raw_stems: Sequence[str],
    *,
    matched_by_raw: Mapping[str, SampleMetadata],
    unmatched_sequence_names: Sequence[str],
    ambiguous_sequence_names: Sequence[str],
    conflicts: tuple[SequenceConflict, ...],
    unwritten_role_raw_stems: frozenset[str],
) -> SequenceMatchReport:
    raw_stem_order = tuple(raw_stems)
    if not raw_stem_order:
        return SequenceMatchReport(
            rows=tuple(sequence_rows),
            matched_raw_stems=(),
            unmatched_raw_stems=(),
            unmatched_sequence_names=tuple(unmatched_sequence_names),
            ambiguous_sequence_names=tuple(ambiguous_sequence_names),
            conflicts=conflicts,
        )

    rows: list[SampleMetadata] = []
    matched_raw_stems: list[str] = []
    unmatched_raw_stems: list[str] = []
    for stem in raw_stem_order:
        source_row = matched_by_raw.get(stem)
        if source_row is None:
            unmatched_raw_stems.append(stem)
            rows.append(
                SampleMetadata(
                    sample_name=stem,
                    raw_stem=stem,
                    injection_order=None,
                    sample_role=infer_sample_role("unknown", sample_name=stem),
                )
            )
            continue

        matched_raw_stems.append(stem)
        rows.append(
            SampleMetadata(
                sample_name=source_row.sample_name,
                raw_stem=stem,
                injection_order=source_row.injection_order,
                sample_role=source_row.sample_role,
                batch_id=source_row.batch_id,
                prep_batch_id=source_row.prep_batch_id,
                matrix_type=source_row.matrix_type,
                group=source_row.group,
                excluded=source_row.excluded,
                exclusion_reason=source_row.exclusion_reason,
            )
        )

    return SequenceMatchReport(
        rows=tuple(rows),
        matched_raw_stems=tuple(matched_raw_stems),
        unmatched_raw_stems=tuple(unmatched_raw_stems),
        unmatched_sequence_names=tuple(unmatched_sequence_names),
        ambiguous_sequence_names=tuple(ambiguous_sequence_names),
        conflicts=conflicts,
        unwritten_role_raw_stems=unwritten_role_raw_stems,
    )


def _sequence_conflicts(
    entries: Sequence[Mapping[str, Any]],
) -> tuple[SequenceConflict, ...]:
    """Check document rows as written, before names are made unique."""
    by_order: dict[int, list[str]] = {}
    for entry in entries:
        if entry["order"] is not None:
            by_order.setdefault(int(entry["order"]), []).append(entry["raw_stem"])
    conflicts = [
        SequenceConflict("duplicate_order", tuple(names), str(order))
        for order, names in sorted(by_order.items())
        if len(names) > 1
    ]
    for entry in entries:
        file_name, sample_text = entry["raw_stem"] or "", entry["sample_name"] or ""
        file_codes = _SAMPLE_CODE.findall(file_name)
        text_codes = _SAMPLE_CODE.findall(sample_text)
        shared = {code.casefold() for code in file_codes} & {
            code.casefold() for code in text_codes
        }
        if file_codes and text_codes and not shared:
            detail = f"{', '.join(file_codes)} / {', '.join(text_codes)}"
            conflicts.append(SequenceConflict("name_mismatch", (file_name,), detail))
    return tuple(conflicts)


def load_sample_metadata(path: Path) -> tuple[SampleMetadata, ...]:
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        return parse_sequence_file(path)
    if is_sample_metadata_source(path):
        return load_sample_roster(path)
    return parse_sequence_file(path)


def load_sample_roster(path: Path) -> tuple[SampleMetadata, ...]:
    """Require the complete exported sample table without inferring roles."""
    if path.suffix.lower() == ".xlsx":
        with excel_workbook(path) as book:
            roster = _excel_roster(book, path)
            if roster is None:
                raise SampleMetadataError(
                    f"{path.name} 找不到包含 schema_version 的樣本表。"
                )
            return roster
    return parse_sample_metadata(_read_sample_metadata_rows(path), source=str(path))


def recorded_sample_metadata(
    table: Sequence[Sequence[object]], sample_names: Sequence[str]
) -> dict[str, SampleMetadata]:
    """Read a saved sample-metadata table for exactly the RAW stems it records."""
    if not table:
        return {}
    header = [_clean_text(value) for value in table[0]]
    if not {"schema_version", "sample_name"} <= set(header):
        return {}
    try:
        parsed = parse_sample_metadata(
            [dict(zip(header, row, strict=False)) for row in table[1:]]
        )
    except SampleMetadataError:
        return {}
    report = match_sample_metadata(parsed, sample_names, exact_raw_stems=True)
    matched = set(report.matched_raw_stems)
    return {row.raw_stem: row for row in report.rows if row.raw_stem in matched}


def is_sample_metadata_source(path: Path) -> bool:
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        return path.is_file()
    if suffix not in {".csv", ".tsv", ".txt"} or not path.is_file():
        return False
    delimiter = "\t" if suffix in {".tsv", ".txt"} else ","
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle, delimiter=delimiter)
            fieldnames = set(reader.fieldnames or ())
        return "schema_version" in fieldnames and "sample_name" in fieldnames
    except Exception:
        return False


def parse_sample_metadata(
    rows: Iterable[Mapping[str, object]],
    *,
    source: str = "<memory>",
) -> tuple[SampleMetadata, ...]:
    parsed: list[SampleMetadata] = []
    seen_sample_names: set[str] = set()
    seen_raw_stems: set[str] = set()
    seen_aliases: dict[str, tuple[int, str]] = {}
    for index, row in enumerate(rows, start=2):
        normalized = _normalize_row(row)
        if not any(normalized.values()):
            continue
        item = _parse_sample_metadata_row(normalized, source=source, row_number=index)
        _check_unique(item.sample_name, seen_sample_names, "sample_name", source, index)
        if item.raw_stem:
            _check_unique(item.raw_stem, seen_raw_stems, "raw_stem", source, index)
        _register_alias(
            item.sample_name,
            "sample_name",
            seen_aliases,
            source,
            index,
        )
        if item.raw_stem:
            _register_alias(
                item.raw_stem,
                "raw_stem",
                seen_aliases,
                source,
                index,
            )
        parsed.append(item)
    return _canonical_group_rows(parsed)


def _read_sample_metadata_rows(path: Path) -> list[Mapping[str, object]]:
    if not path.is_file():
        raise SampleMetadataError(f"{path}: sample metadata file not found")
    delimiter = "\t" if path.suffix.lower() in {".tsv", ".txt"} else ","
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, delimiter=delimiter)
        if reader.fieldnames is None:
            raise SampleMetadataError(f"{path}: missing sample metadata header")
        missing = [
            header
            for header in SAMPLE_METADATA_COLUMNS
            if header not in reader.fieldnames
        ]
        if missing:
            raise SampleMetadataError(
                f"{path}: missing sample metadata columns: {', '.join(missing)}"
            )
        return list(reader)


def _parse_sample_metadata_row(
    row: Mapping[str, str],
    *,
    source: str,
    row_number: int,
) -> SampleMetadata:
    schema_version = row["schema_version"]
    if schema_version != SAMPLE_METADATA_SCHEMA_VERSION:
        raise SampleMetadataError(
            f"{source}:{row_number}: unsupported schema_version {schema_version!r}"
        )
    sample_name = _required_text(row, "sample_name", source, row_number)
    raw_stem = row["raw_stem"] or sample_name
    injection_order = _optional_int(
        row["injection_order"],
        "injection_order",
        source,
        row_number,
    )
    try:
        sample_role = parse_sample_role(row["sample_role"])
    except ValueError as exc:
        raise SampleMetadataError(f"{source}:{row_number}: {exc}") from exc
    excluded = _parse_bool(row["excluded"], "excluded", source, row_number)
    return SampleMetadata(
        sample_name=sample_name,
        raw_stem=raw_stem,
        injection_order=injection_order,
        sample_role=sample_role,
        batch_id=row["batch_id"],
        prep_batch_id=row["prep_batch_id"],
        matrix_type=row["matrix_type"],
        group=row["group"],
        excluded=excluded,
        exclusion_reason=row["exclusion_reason"],
    )


def _normalize_row(row: Mapping[str, object]) -> dict[str, str]:
    return {
        header: _clean_text(row.get(header, "")) for header in SAMPLE_METADATA_COLUMNS
    }


def _clean_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _required_text(
    row: Mapping[str, str],
    key: str,
    source: str,
    row_number: int,
) -> str:
    value = row[key]
    if not value:
        raise SampleMetadataError(f"{source}:{row_number}: {key} is required")
    return value


def _optional_int(
    value: str,
    key: str,
    source: str,
    row_number: int,
) -> int | None:
    if not value:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise SampleMetadataError(
            f"{source}:{row_number}: {key} must be an integer"
        ) from exc
    if parsed < 1:
        raise SampleMetadataError(f"{source}:{row_number}: {key} must be >= 1")
    return parsed


def _parse_bool(
    value: str,
    key: str,
    source: str,
    row_number: int,
) -> bool:
    if not value:
        return False
    normalized = value.upper()
    if normalized == "TRUE":
        return True
    if normalized == "FALSE":
        return False
    raise SampleMetadataError(f"{source}:{row_number}: {key} must be TRUE or FALSE")


def _check_unique(
    value: str,
    seen: set[str],
    key: str,
    source: str,
    row_number: int,
) -> None:
    if value in seen:
        raise SampleMetadataError(f"{source}:{row_number}: duplicate {key} {value!r}")
    seen.add(value)


def _register_alias(
    value: str,
    alias_type: str,
    seen: dict[str, tuple[int, str]],
    source: str,
    row_number: int,
) -> None:
    existing = seen.get(value)
    if existing is not None and existing[0] != row_number:
        existing_row, existing_type = existing
        raise SampleMetadataError(
            f"{source}:{row_number}: sample metadata alias collision {value!r}; "
            f"already used as {existing_type} on row {existing_row}"
        )
    seen[value] = (row_number, alias_type)
