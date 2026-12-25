"""Per-file checker results, reused while neither the file nor the checker changes."""

import hashlib
import os
import pickle
import sys
from collections.abc import Callable, Iterable
from pathlib import Path


def cached_per_file[Result](
    cache_file: Path,
    checker: Path,
    sources: Iterable[tuple[str, str]],
    compute: Callable[[str, str], Result],
) -> list[Result]:
    """``compute(path, source)`` for each source, which must depend on nothing else.

    Entries this run did not use are dropped, so the file stays the size of one run.
    An unreadable cache only costs the time to compute everything again.
    """
    try:
        stored: dict[bytes, Result] = pickle.loads(cache_file.read_bytes())
    except Exception:
        stored = {}
    checker_key = sys.version.encode() + checker.read_bytes()
    used: dict[bytes, Result] = {}
    results: list[Result] = []
    for path, source in sources:
        key = hashlib.sha256(
            b"\0".join((checker_key, path.encode(), source.encode()))
        ).digest()
        if key not in used:
            used[key] = stored[key] if key in stored else compute(path, source)
        results.append(used[key])
    if used.keys() != stored.keys():
        _replace(cache_file, pickle.dumps(used, protocol=pickle.HIGHEST_PROTOCOL))
    return results


def _replace(cache_file: Path, content: bytes) -> None:
    """Another process may hold the file open; the next run then computes again."""
    partial = cache_file.with_name(f"{cache_file.name}.{os.getpid()}.tmp")
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(content)
        partial.replace(cache_file)
    except OSError:
        partial.unlink(missing_ok=True)
