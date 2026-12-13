"""Git index names, independent of the working tree's current contents."""

import os
import subprocess
from pathlib import Path


def repository_environment() -> dict[str, str]:
    """Detach a named checkout from the Git hook that invoked the checker."""
    local = subprocess.check_output(
        ["git", "rev-parse", "--local-env-vars"], text=True
    ).splitlines()
    return {
        k: v
        for k, v in os.environ.items()
        if k not in local and not k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
    }


def tracked_paths(root: Path, *roots: str, staged: bool = False) -> tuple[str, ...]:
    """Keep the caller's index for staged checks, including partial commits."""
    output = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z", "--", *roots],
        env=None if staged else repository_environment(),
    )
    return tuple(output.decode("utf-8").split("\0")[:-1])
