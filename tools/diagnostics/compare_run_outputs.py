"""Compare the product outputs of two runs of the same inputs, file by file.

The before/after check for a change that must not alter output: run the same
inputs at both revisions into two directories, then compare the directories.
Files pair by relative path. TSV tables must be byte-identical; SQLite files
must hold the same rows in every table, apart from the per-run attempt id;
workbooks go through ``compare_workbooks``. Logs, timings, plans, run metadata
and replay captures are not product output and are not compared. Exits 1 when a
compared file differs or exists on one side only.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path

from tools.diagnostics.compare_workbooks import compare_workbooks

_PER_RUN_COLUMNS = frozenset({"processing_attempt_id"})
_COMPARED_SUFFIXES = frozenset({".tsv", ".sqlite", ".xlsx"})


def compare_run_outputs(left: Path, right: Path) -> list[str]:
    """Differences between two run directories; empty when they agree."""
    left_files, right_files = _product_files(left), _product_files(right)
    differences = [
        f"{name}: only in {side}"
        for side, names in (
            (left, left_files - right_files),
            (right, right_files - left_files),
        )
        for name in sorted(names)
    ]
    for name in sorted(left_files & right_files):
        differences.extend(
            f"{name}: {difference}"
            for difference in _file_differences(left / name, right / name)
        )
    return differences


def _product_files(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path.suffix in _COMPARED_SUFFIXES
    }


def _file_differences(left: Path, right: Path) -> Iterator[str]:
    if left.suffix == ".sqlite":
        yield from _sqlite_differences(left, right)
    elif left.suffix == ".xlsx":
        yield from compare_workbooks(left, right).differences
    elif left.read_bytes() != right.read_bytes():
        yield "contents differ"


def _sqlite_differences(left: Path, right: Path) -> Iterator[str]:
    left_tables, right_tables = _sqlite_rows(left), _sqlite_rows(right)
    for table in sorted(left_tables.keys() | right_tables.keys()):
        if table not in left_tables or table not in right_tables:
            yield f"table {table} exists on one side only"
        elif left_tables[table] != right_tables[table]:
            yield (
                f"table {table} differs "
                f"({len(left_tables[table])} and {len(right_tables[table])} rows)"
            )


def _sqlite_rows(path: Path) -> dict[str, list[str]]:
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as db:
        tables = [
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        ]
        rows = {}
        for table in tables:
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
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    args = parser.parse_args(argv)
    compared = sorted(_product_files(args.left) & _product_files(args.right))
    differences = compare_run_outputs(args.left, args.right)
    for difference in differences:
        print(difference, file=sys.stderr)
    if differences:
        return 1
    if not compared:
        print("No product output files to compare.", file=sys.stderr)
        return 1
    print(f"Run outputs match: {len(compared)} files.")
    for name in compared:
        print(f"  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
