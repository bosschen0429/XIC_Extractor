"""Compare the product outputs of two runs of the same inputs, file by file.

Pass two publication directories from the same workflow. Files pair by
relative path. Tissue stage directories, Targeted validation workbook
directories and the CID-NL subdirectory of composite Delta Mass runs are
included. Use compare_workbooks for two individual Targeted XLSX files.

The comparison covers the sample roster, Discovery, Alignment, Matrix
Curation, Targeted workbooks, Delta Mass candidate CSV, and DDA exclusion
report and its Method Editor CSVs. Logs, timings, plans, and replay
captures are excluded.

Tables, curation summaries and DDA reports compare byte for byte. SQLite
uses the rows in each table. Alignment metadata compares JSON values and
relativizes its Discovery path only when inside the compared run directory.
The attempt ID is ignored in SQLite and Alignment metadata. Curation source
paths are compared as published. Exits 1 on a difference, an unmatched
file, or no product output.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import get_args
from zipfile import BadZipFile

from openpyxl import load_workbook

from tools.diagnostics.compare_workbooks import COMPARE_SHEETS, compare_workbooks
from tools.diagnostics.targeted_validation_suites import SUITE_CHOICES
from xic_extractor.discovery.store import DELTA_MASS_TABLE_NAME, DISCOVERY_ARTIFACT_NAME
from xic_extractor.exclusion_list.export import (
    EXCLUSION_CSV_COLUMNS,
    EXCLUSION_CSV_RT_COLUMNS,
)
from xic_extractor.exclusion_list.recipe import REPORT_NAME
from xic_extractor.matrix_curation.published import (
    CURATED_MATRIX_NAME,
    DECISIONS_NAME,
)
from xic_extractor.matrix_curation.published import (
    SUMMARY_NAME as CURATION_SUMMARY_NAME,
)
from xic_extractor.matrix_curation.same_compound import RELATIONS_NAME, REVIEW_NAME
from xic_extractor.output.alignment.batch_correspondence_table import (
    BATCH_CORRESPONDENCE_ARTIFACT_NAME,
)
from xic_extractor.output.alignment.matrix_output_contract import RUN_METADATA_NAME
from xic_extractor.output.alignment.output_levels import (
    AlignmentOutputLevel,
    artifact_names_for_output_level,
)

_PER_RUN_COLUMNS = frozenset({"processing_attempt_id"})
_ALIGNMENT_FILES = {
    name
    for level in get_args(AlignmentOutputLevel)
    for name in artifact_names_for_output_level(level)
} | {BATCH_CORRESPONDENCE_ARTIFACT_NAME}
_DISCOVERY_FILES = {DISCOVERY_ARTIFACT_NAME, DELTA_MASS_TABLE_NAME}
_CURATION_FILES = {
    CURATED_MATRIX_NAME,
    DECISIONS_NAME,
    RELATIONS_NAME,
    REVIEW_NAME,
    CURATION_SUMMARY_NAME,
}


def compare_run_outputs(left: Path, right: Path) -> list[str]:
    """Differences between two published results; empty when they agree."""
    return _comparison(left, right)[1]


def _comparison(left: Path, right: Path) -> tuple[list[str], list[str]]:
    if left.is_file() or right.is_file():
        return [], [
            "Pass two publication directories; use compare_workbooks for XLSX files."
        ]

    left_files, left_issues = _product_files(left)
    right_files, right_issues = _product_files(right)
    compared = sorted(left_files & right_files)
    differences = [
        f"{name}: only in {side}"
        for side, names in (
            (left, left_files - right_files),
            (right, right_files - left_files),
        )
        for name in sorted(names)
    ]
    for name in compared:
        differences.extend(
            f"{name}: {difference}"
            for difference in _file_differences(
                left / name, right / name, left_root=left, right_root=right
            )
        )
    differences.extend(dict.fromkeys([*left_issues, *right_issues]))
    if not compared and not differences:
        differences.append("No product output files to compare.")
    return compared, differences


def _product_files(root: Path) -> tuple[set[str], list[str]]:
    def present(directory: Path, names: set[str]) -> set[Path]:
        return {path for name in names if (path := directory / name).is_file()}

    files = (
        present(root, _ALIGNMENT_FILES | _DISCOVERY_FILES | {"sample_metadata.tsv"})
        | present(root / "cid_nl_dR", {DISCOVERY_ARTIFACT_NAME})
        | present(root / "alignment", _ALIGNMENT_FILES)
        | present(root / "discovery", _DISCOVERY_FILES)
    )
    issues: list[str] = []
    summary = root / CURATION_SUMMARY_NAME
    if summary.is_file() or (root / CURATED_MATRIX_NAME).is_file():
        files.update(present(root, _CURATION_FILES))
        if not summary.is_file():
            issues.append(f"{summary}: missing Matrix Curation summary")

    report = root / REPORT_NAME
    if report.is_file():
        files.add(report)
        lists = {
            path
            for path in root.glob("*.csv")
            if path.is_file() and _is_exclusion_csv(path)
        }
        if not lists:
            issues.append(f"{report}: no DDA exclusion CSVs found")
        files.update(lists)

    for directory in (
        root,
        *(root / suite.replace("-", "_") for suite in SUITE_CHOICES),
    ):
        files.update(
            path for path in directory.glob("*.xlsx") if _is_targeted_workbook(path)
        )

    return {path.relative_to(root).as_posix() for path in files}, issues


def _is_exclusion_csv(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            header = tuple(next(csv.reader(handle), ()))
    except UnicodeError, csv.Error:
        return False
    return header in (EXCLUSION_CSV_COLUMNS, EXCLUSION_CSV_RT_COLUMNS)


def _is_targeted_workbook(path: Path) -> bool:
    if not path.is_file() or path.name.startswith("~$"):
        return False
    try:
        book = load_workbook(path, read_only=True)
    except BadZipFile:
        return False
    try:
        return set(COMPARE_SHEETS).issubset(book.sheetnames)
    finally:
        book.close()


def _file_differences(
    left: Path, right: Path, *, left_root: Path, right_root: Path
) -> Iterator[str]:
    if left.suffix == ".sqlite":
        yield from _sqlite_differences(left, right, left_root, right_root)
    elif left.suffix.lower() == ".xlsx":
        yield from compare_workbooks(left, right).differences
    elif left.name == RUN_METADATA_NAME:
        if _alignment_metadata(
            json.loads(left.read_bytes()), left_root
        ) != _alignment_metadata(json.loads(right.read_bytes()), right_root):
            yield "contents differ"
    elif left.read_bytes() != right.read_bytes():
        yield "contents differ"


def _alignment_metadata(metadata: dict, root: Path) -> str:
    for key in _PER_RUN_COLUMNS:
        metadata.pop(key, None)
    if isinstance(discovery := metadata.get("discovery"), str):
        store = Path(discovery).resolve()
        root = root.resolve()
        if store.is_relative_to(root):
            metadata["discovery"] = store.relative_to(root).as_posix()
    return json.dumps(metadata, sort_keys=True)


def _sqlite_differences(
    left: Path, right: Path, left_root: Path, right_root: Path
) -> Iterator[str]:
    left_tables, right_tables = (
        _sqlite_rows(left, left_root),
        _sqlite_rows(right, right_root),
    )
    for table in sorted(left_tables.keys() | right_tables.keys()):
        if table not in left_tables or table not in right_tables:
            yield f"table {table} exists on one side only"
        elif left_tables[table] != right_tables[table]:
            yield (
                f"table {table} differs "
                f"({len(left_tables[table])} and {len(right_tables[table])} rows)"
            )


def _sqlite_rows(path: Path, root: Path) -> dict[str, list[str]]:
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as db:
        tables = [
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        ]
        rows = {}
        for table in tables:
            if table == "matrix_publication":
                rows[table] = sorted(
                    repr(
                        (
                            run,
                            _alignment_metadata(json.loads(settings), root),
                            identities,
                        )
                    )
                    for run, settings, identities in db.execute(
                        "SELECT run_id,settings,row_identities FROM matrix_publication"
                    )
                )
                continue
            columns = [
                column[1]
                for column in db.execute(f'PRAGMA table_info("{table}")')
                if column[1] not in _PER_RUN_COLUMNS
            ]
            selected = ", ".join(f'"{column}"' for column in columns)
            rows[table] = sorted(
                repr(row) for row in db.execute(f'SELECT {selected} FROM "{table}"')
            )
        return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n", 1)[0],
        epilog="For individual XLSX files, use compare_workbooks.",
    )
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    args = parser.parse_args(argv)
    compared, differences = _comparison(args.left, args.right)
    for difference in differences:
        print(difference, file=sys.stderr)
    if differences:
        return 1
    print(f"Published outputs match: {len(compared)} files.")
    for name in compared:
        print(f"  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
