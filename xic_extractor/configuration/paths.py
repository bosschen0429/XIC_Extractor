"""Configuration locations: writable runtime state and read-only package data."""

import hashlib
import os
import re
import sys
from pathlib import Path

_PACKAGE_PARENT = Path(__file__).resolve().parents[2]


def sample_annotations_path(config_dir: Path, raw_dir: Path) -> Path:
    """One confirmed sample-metadata file per RAW folder."""
    resolved = Path(raw_dir).resolve()
    digest = hashlib.sha256(os.path.normcase(str(resolved)).encode("utf-8"))
    name = re.sub(r"[^\w.-]+", "_", resolved.name).strip("._") or "raw"
    return (
        Path(config_dir) / "sample_metadata" / f"{name}-{digest.hexdigest()[:12]}.tsv"
    )


def runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    if (_PACKAGE_PARENT / "pyproject.toml").is_file() and (
        _PACKAGE_PARENT / "config"
    ).is_dir():
        return _PACKAGE_PARENT
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "XICExtractor"
    return Path.home() / ".local" / "share" / "XICExtractor"


def targets_template_path() -> Path:
    return Path(__file__).with_name("data") / "targets.xlsx"


def dna_dr_nucleosides_path() -> Path:
    return Path(__file__).with_name("data") / "dna_dr_nucleosides.tsv"
