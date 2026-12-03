"""Save one closed run, or restore its verified files into a new directory."""

from __future__ import annotations

import hashlib
import json
import ntpath
import os
import platform
import shutil
import tempfile
import zlib
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import IO, Any
from zipfile import ZIP_LZMA, ZipFile

from xic_extractor.alignment_explanation.archive import (
    restore_curve_pages,
    store_curve_pages,
)
from xic_extractor.alignment_explanation.storage import EXPLANATION_ARTIFACT_NAME

_FORMAT = "xic-run/1"


def _relative(name: str) -> Path:
    parts = name.split("/")
    if (
        "\\" in name
        or any(p in ("", ".", "..") or ntpath.isreserved(p) for p in parts)
        or ntpath.splitdrive(name)[0]
    ):
        raise ValueError(f"Not a portable relative path: {name!r}")
    return Path(*parts)


def _tree(folder: Path) -> Iterator[Path]:
    for path in sorted(folder.iterdir()):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Run contains a filesystem link: {path}")
        yield path
        if path.is_dir():
            yield from _tree(path)
        elif not path.is_file():
            raise ValueError(f"Not a regular run file: {path}")


def _snapshot(root: Path) -> dict[str, tuple[int, int] | None]:
    files = {}
    for path in _tree(root):
        name = path.relative_to(root).as_posix()
        _relative(name)
        st = path.stat()
        files[name] = None if path.is_dir() else (st.st_size, st.st_mtime_ns)
        if name.endswith((".sqlite-wal", ".sqlite-journal", ".sqlite-shm")):
            raise ValueError(f"Close the SQLite run before archiving: {name}")
    return files


def _copy_hash(src: IO[bytes], dst: IO[bytes]) -> str:
    digest = hashlib.sha256()
    while block := src.read(1024 * 1024):
        dst.write(block)
        digest.update(block)
    return digest.hexdigest()


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _store_file(
    archive: ZipFile, name: str, path: Path, scratch: Path, encoder: str
) -> dict[str, Any]:
    key = f"files/{name}"
    if path.name != EXPLANATION_ARTIFACT_NAME:
        with path.open("rb") as src, archive.open(key, "w", force_zip64=True) as dst:
            return {"sha256": _copy_hash(src, dst)}
    with path.open("rb") as src, scratch.open("xb") as dst:
        original = _copy_hash(src, dst)
    with scratch.open("rb") as src:
        header = src.read(100).hex()
    parts = store_curve_pages(scratch, archive, f"curves/{name}")
    if not parts:
        scratch.unlink()
        archive.write(path, key)
        return {"sha256": original}
    archive.write(scratch, f"pages/{name}")
    restore_curve_pages(scratch, archive, parts, header, encoder)
    if _hash(scratch) != original:
        raise ValueError(f"Explanation cannot be reconstructed byte-for-byte: {path}")
    scratch.unlink()
    return {"sha256": original, "curves": parts, "header": header}


def archive_run(source: Path, destination: Path) -> None:
    source, destination = source.resolve(strict=True), destination.absolute()
    if destination.resolve().is_relative_to(source):
        raise ValueError("Save the archive outside the completed run")
    snapshot = _snapshot(source)
    files = {}
    encoder = (
        f"Python {platform.python_version()} ({platform.system()} "
        f"{platform.machine()}), zlib {zlib.ZLIB_RUNTIME_VERSION}, "
        f"zlib-ng {getattr(zlib, 'ZLIBNG_VERSION', 'n/a')}"
    )
    with ExitStack() as rollback:
        stream = destination.open("x+b")
        rollback.callback(destination.unlink, missing_ok=True)
        with (
            stream,
            ZipFile(stream, "w", compression=ZIP_LZMA) as archive,
            tempfile.TemporaryDirectory(dir=destination.parent) as temp,
        ):
            for name, stat in snapshot.items():
                if stat is not None:
                    files[name] = _store_file(
                        archive, name, source / name, Path(temp) / "pages", encoder
                    )
            if snapshot != _snapshot(source):
                raise ValueError("Run changed during archiving; close it and retry")
            manifest = {
                "format": _FORMAT,
                "encoder": encoder,
                "dirs": [name for name, stat in snapshot.items() if stat is None],
                "files": files,
            }
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        rollback.pop_all()


def restore_run(source: Path, destination: Path) -> None:
    if os.path.lexists(destination):
        raise FileExistsError(f"Restore destination already exists: {destination}")
    with (
        ZipFile(source) as archive,
        tempfile.TemporaryDirectory(dir=destination.parent) as temp,
    ):
        manifest = json.loads(archive.read("manifest.json"))
        if manifest["format"] != _FORMAT:
            raise ValueError("Not a supported XIC run archive")
        restored = Path(temp) / "run"
        restored.mkdir()
        for name in manifest["dirs"]:
            (restored / _relative(name)).mkdir()
        for name, info in manifest["files"].items():
            path = restored / _relative(name)
            key = f"pages/{name}" if "curves" in info else f"files/{name}"
            with archive.open(key) as src, path.open("xb") as dst:
                if "curves" in info:
                    shutil.copyfileobj(src, dst)
                else:
                    actual = _copy_hash(src, dst)
            if "curves" in info:
                restore_curve_pages(
                    path, archive, info["curves"], info["header"], manifest["encoder"]
                )
                actual = _hash(path)
            if actual != info["sha256"]:
                raise ValueError(
                    f"SHA-256 mismatch for {name}; archive encoder: "
                    f"{manifest['encoder']}"
                )
        if os.path.lexists(destination):
            raise FileExistsError(f"Restore destination already exists: {destination}")
        restored.rename(destination)
