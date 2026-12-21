"""The URI that opens a saved SQLite file without write access."""

from __future__ import annotations

from pathlib import PurePath
from urllib.parse import quote


def read_only_uri(path: PurePath) -> str:
    """Address an absolute path; a caller may append further query parameters.

    SQLite refuses a remote host in a URI, so a network share stays in its path.
    """
    location = path.as_posix()
    root = "" if location.startswith("/") else "/"
    return f"file://{root}{quote(location)}?mode=ro"
