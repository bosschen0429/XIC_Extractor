"""Process setup every pytest run needs before test modules load.

Temporary files stay in the worktree. OpenBLAS reserves memory per thread while
NumPy loads, so each xdist worker and spawned pool gets one thread, as in CI.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("basetemp") is not None:
        return

    override = os.environ.get("PYTEST_DEBUG_TEMPROOT")
    root = Path(override) if override else config.rootpath / "tmp_runtime"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise pytest.UsageError(
            f"ENVIRONMENT_BLOCKED: cannot create pytest temporary root {root}: {error}"
        ) from error

    if not override:
        patch = pytest.MonkeyPatch()
        config.add_cleanup(patch.undo)
        patch.setenv("PYTEST_DEBUG_TEMPROOT", str(root))


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    factory: pytest.TempPathFactory = (
        session.config._tmp_path_factory  # ty: ignore[missing-attribute]
    )
    try:
        factory.getbasetemp()
    except OSError as error:
        pytest.exit(
            "ENVIRONMENT_BLOCKED: pytest temporary directory initialization failed: "
            f"{error}\nNo test assertions have run. Choose a writable --basetemp "
            "or PYTEST_DEBUG_TEMPROOT and rerun unchanged tests.",
            returncode=pytest.ExitCode.USAGE_ERROR,
        )
