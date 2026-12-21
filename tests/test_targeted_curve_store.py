from __future__ import annotations

import sqlite3
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urlsplit

import pytest

from xic_extractor.output.targeted_curve_store import (
    _read_only_uri,
    curve_store_path,
    read_curves,
    run_stamp,
    write_curve_store,
)

RUN = ("2026-04-14T09:00:00Z", "abc12345")
TRACES = {
    ("S1", "Analyte"): ((1.0, 1.1, 1.2000000000000002), (0.0, 12345.678901234567, 3.0)),
    ("S1", "ISTD"): ((1.05, 1.15), (7.0, 1e-300)),
    ("S2", "Analyte"): ((2.0,), (0.1 + 0.2,)),
}


def _publish(workbook: Path, traces=TRACES, run=RUN) -> None:
    write_curve_store(
        curve_store_path(workbook),
        run=run,
        traces=((sample, target, *curve) for (sample, target), curve in traces.items()),
    )


def test_saved_curves_read_back_bit_exact_for_the_requested_targets(tmp_path: Path):
    workbook = tmp_path / "結果 50% #2" / "xic_results.xlsx"
    workbook.parent.mkdir()
    _publish(workbook)

    assert read_curves(workbook, RUN, ["Analyte", "ISTD"]) == ("saved", TRACES)
    assert read_curves(workbook, RUN, ["ISTD"]) == (
        "saved",
        {("S1", "ISTD"): TRACES[("S1", "ISTD")]},
    )
    assert read_curves(workbook, RUN, ["Other"]) == ("saved", {})
    assert read_curves(workbook, RUN, []) == ("saved", {})


@pytest.mark.parametrize(
    ("path", "location"),
    [
        (PureWindowsPath(r"\\nas\lab\結果 50% #2\x"), "//nas/lab/結果 50% #2/x"),
        (PureWindowsPath(r"D:\結果 50% #2\x"), "/D:/結果 50% #2/x"),
        (PurePosixPath("/lab/結果 50% #2/x"), "/lab/結果 50% #2/x"),
    ],
)
def test_sqlite_is_given_a_network_share_as_a_path_and_never_as_a_host(path, location):
    uri = urlsplit(_read_only_uri(path))

    assert (uri.scheme, uri.netloc, unquote(uri.path), uri.query, uri.fragment) == (
        "file",
        "",
        location,
        "mode=ro",
        "",
    )


def test_workbook_without_a_curve_file_has_no_curves(tmp_path: Path):
    workbook = tmp_path / "xic_results.xlsx"

    assert read_curves(workbook, RUN, ["Analyte"]) == ("absent", {})


def _a_later_run(path: Path) -> None:
    _publish(path.with_name("xic_results.xlsx"), run=("2026-04-14T09:05:00Z", RUN[1]))


def _another_target_list(path: Path) -> None:
    _publish(path.with_name("xic_results.xlsx"), run=(RUN[0], "0c1d2e3f"))


def _not_a_database(path: Path) -> None:
    path.write_bytes(b"not sqlite")


def _another_sqlite_file(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE run (generated_at TEXT, target_config_hash TEXT)")
        db.execute("INSERT INTO run VALUES (?, ?)", RUN)
    db.close()


@pytest.mark.parametrize(
    "leave",
    [_a_later_run, _another_target_list, _not_a_database, _another_sqlite_file],
)
def test_curve_file_of_another_origin_is_never_shown_as_this_workbooks(
    tmp_path: Path, leave
):
    workbook = tmp_path / "xic_results.xlsx"
    leave(curve_store_path(workbook))

    assert read_curves(workbook, RUN, ["Analyte"]) == ("unbound", {})


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"generated_at": RUN[0]},
        {"generated_at": RUN[0], "target_config_hash": ""},
        {"generated_at": "", "target_config_hash": RUN[1]},
    ],
)
def test_a_workbook_that_names_no_run_binds_no_curves(tmp_path: Path, metadata):
    workbook = tmp_path / "xic_results.xlsx"
    _publish(workbook)

    assert read_curves(workbook, run_stamp(metadata), ["Analyte"]) == ("unbound", {})
