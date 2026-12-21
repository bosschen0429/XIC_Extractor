"""Saved results open read-only wherever their folder is."""

import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urlsplit

import pytest

from tests.discovery_store_fixtures import SampleRecords, write_discovery
from tests.inspector_fixtures import create_inspector_report
from xic_extractor.alignment_explanation.storage import open_readonly
from xic_extractor.discovery.store import open_discovery
from xic_extractor.sqlite_uri import read_only_uri


@pytest.mark.parametrize(
    ("path", "location"),
    [
        (PureWindowsPath(r"\\nas\lab\結果 50% #2\x"), "//nas/lab/結果 50% #2/x"),
        (PureWindowsPath(r"D:\結果 50% #2\x"), "/D:/結果 50% #2/x"),
        (PurePosixPath("/lab/結果 50% #2/x"), "/lab/結果 50% #2/x"),
    ],
)
def test_sqlite_is_given_a_network_share_as_a_path_and_never_as_a_host(path, location):
    uri = urlsplit(read_only_uri(path))

    assert (uri.scheme, uri.netloc, unquote(uri.path), uri.query, uri.fragment) == (
        "file",
        "",
        location,
        "mode=ro",
        "",
    )


def _alignment(folder: Path) -> Path:
    return create_inspector_report(folder)[0]


def _discovery(folder: Path) -> Path:
    return write_discovery(
        folder,
        [SampleRecords("S", Path("S.raw"))],
        neutral_loss_by_tag={"DNA_dR": 116.0474},
    )


@pytest.mark.parametrize(
    ("write", "open_result"),
    [(_alignment, open_readonly), (_discovery, open_discovery)],
)
def test_untargeted_results_open_from_a_local_folder_and_a_network_share(
    tmp_path: Path, monkeypatch, write, open_result
):
    folder = tmp_path / "結果 50%20 #2"
    folder.mkdir()
    saved = write(folder)
    with closing(sqlite3.connect(saved)) as db:
        samples = db.execute("SELECT * FROM samples").fetchall()
    assert samples

    with open_result(saved) as db:
        assert db.execute("SELECT * FROM samples").fetchall() == samples

    connect = sqlite3.connect
    requested = []

    def share(database, *, uri=False):
        if not uri:
            return connect(database)
        requested.append(urlsplit(database))
        return connect(saved)

    monkeypatch.setattr(
        Path, "resolve", lambda path: PureWindowsPath(r"\\nas\lab", path.name)
    )
    monkeypatch.setattr(sqlite3, "connect", share)
    with open_result(saved) as db:
        assert db.execute("SELECT * FROM samples").fetchall() == samples

    [uri] = requested
    assert (uri.netloc, uri.path, uri.query) == (
        "",
        f"//nas/lab/{saved.name}",
        "mode=ro&immutable=1",
    )
