"""Save or restore a completed run without installing analysis dependencies."""

from __future__ import annotations

import argparse
import lzma
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from zipfile import BadZipFile

from xic_extractor.run_archive import archive_run, restore_run


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("archive", help="Save a completed run; keep the source")
    save.add_argument("source", type=Path, metavar="RUN_DIR")
    save.add_argument("destination", type=Path, metavar="NEW_ARCHIVE")
    restore = commands.add_parser("restore", help="Restore and verify every run file")
    restore.add_argument("source", type=Path, metavar="ARCHIVE")
    restore.add_argument("destination", type=Path, metavar="NEW_DIR")
    args = parser.parse_args(argv)
    try:
        operation = archive_run if args.command == "archive" else restore_run
        operation(args.source, args.destination)
    except (
        OSError,
        ValueError,
        KeyError,
        BadZipFile,
        sqlite3.Error,
        lzma.LZMAError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
