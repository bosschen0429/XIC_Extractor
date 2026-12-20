from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from xic_extractor.output.targeted_curve_store import (
    curve_store_path,
    open_curve_store,
    write_curve_store,
)

SHA = "a" * 64
TRACES = {
    ("S1", "Analyte"): ((1.0, 1.1, 1.2000000000000002), (0.0, 12345.678901234567, 3.0)),
    ("S1", "ISTD"): ((1.05, 1.15), (7.0, 1e-300)),
    ("S2", "Analyte"): ((2.0,), (0.1 + 0.2,)),
}


def _publish(workbook: Path, traces=TRACES, sha: str = SHA) -> None:
    write_curve_store(
        curve_store_path(workbook),
        workbook_sha256=sha,
        traces=((sample, target, *curve) for (sample, target), curve in traces.items()),
    )


def test_saved_curves_read_back_bit_exact_for_the_requested_targets(tmp_path: Path):
    workbook = tmp_path / "xic_results.xlsx"
    _publish(workbook)

    store = open_curve_store(workbook, SHA)

    assert store.state == "saved"
    assert store.curves(["Analyte", "ISTD"]) == TRACES
    assert store.curves(["ISTD"]) == {("S1", "ISTD"): TRACES[("S1", "ISTD")]}
    assert store.curves(["Other"]) == store.curves([]) == {}


def test_workbook_without_a_curve_file_has_no_curves(tmp_path: Path):
    store = open_curve_store(tmp_path / "xic_results.xlsx", SHA)

    assert store.state == "absent"
    assert store.curves(["Analyte"]) == {}


def _other_workbook(path: Path) -> None:
    _publish(path.with_name("xic_results.xlsx"), sha="b" * 64)


def _not_a_database(path: Path) -> None:
    path.write_bytes(b"not sqlite")


def _another_sqlite_file(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE workbook (sha256 TEXT)")
        db.execute("INSERT INTO workbook VALUES (?)", (SHA,))
    db.close()


@pytest.mark.parametrize(
    "leave", [_other_workbook, _not_a_database, _another_sqlite_file]
)
def test_curve_file_of_another_origin_is_never_shown_as_this_workbooks(
    tmp_path: Path, leave
):
    workbook = tmp_path / "xic_results.xlsx"
    leave(curve_store_path(workbook))

    store = open_curve_store(workbook, SHA)

    assert store.state == "unbound"
    assert store.curves(["Analyte"]) == {}
