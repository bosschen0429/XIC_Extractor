"""Local filesystem revisions for RAW cache and handle identity."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


class IdentityContractError(ValueError):
    """Raised when an acquisition source cannot satisfy its contract."""


def stat_identity(value: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


@dataclass(frozen=True, slots=True)
class AcquisitionSourceIdentity:
    """One local RAW file bound to its filesystem revision."""

    local_file_revision: tuple[int, int, int, int, int]

    @property
    def acquisition_source_id(self) -> str:
        """Stable identifier for this local file revision."""

        return "local:" + ":".join(str(value) for value in self.local_file_revision)


def build_local_acquisition_source_identity(
    path: str | Path,
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> AcquisitionSourceIdentity:
    """Bind a local regular file's filesystem revision."""

    if should_cancel is not None and should_cancel():
        raise InterruptedError("Acquisition source preparation was cancelled")
    try:
        state = Path(path).stat()
    except OSError as exc:
        raise IdentityContractError(
            f"unable to stat acquisition source {path}"
        ) from exc
    if not stat.S_ISREG(state.st_mode):
        raise IdentityContractError("acquisition source must be a regular file")
    return AcquisitionSourceIdentity(local_file_revision=stat_identity(state))


__all__ = [
    "AcquisitionSourceIdentity",
    "IdentityContractError",
    "build_local_acquisition_source_identity",
    "stat_identity",
]
