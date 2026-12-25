from __future__ import annotations

import os

import pytest

from tests.raw_header_fakes import install_fake_raw_headers
from xic_extractor.acquisition.review_xics import review_raw_paths
from xic_extractor.alignment_explanation.errors import ExplanationError, RawFolderError
from xic_extractor.raw.errors import RawReaderError


def _copies(raw_dir, *, minutes_apart):
    original = raw_dir / "Sample A.raw"
    copy = raw_dir / "other-batch" / "Sample A.RAW"
    copy.parent.mkdir(parents=True)
    for path in (original, copy):
        path.write_bytes(b"Sample A")
    stamp = original.stat().st_mtime
    os.utime(copy, (stamp, stamp + minutes_apart * 60))
    return original


def test_copies_of_one_injection_resolve_to_one_raw(tmp_path, monkeypatch):
    install_fake_raw_headers(monkeypatch)
    original = _copies(tmp_path, minutes_apart=0)

    paths = review_raw_paths(tmp_path, tmp_path, ["Sample A"])

    assert paths["Sample A"].resolve() == original.resolve()


def test_different_injections_under_one_name_are_not_guessed(tmp_path, monkeypatch):
    install_fake_raw_headers(monkeypatch)
    _copies(tmp_path, minutes_apart=10)

    with pytest.raises(RawFolderError, match="Sample A.*不同的進樣"):
        review_raw_paths(tmp_path, tmp_path, ["Sample A"])


def test_unreadable_copies_name_the_sample(tmp_path, monkeypatch):
    def unreadable(path, _dll_dir, _raw_path):
        raise RawReaderError(f"cannot open {path.name}")

    monkeypatch.setattr("xic_extractor.raw.sequence.read_raw_headers", unreadable)
    _copies(tmp_path, minutes_apart=0)

    with pytest.raises(ExplanationError, match="讀不到樣本 Sample A"):
        review_raw_paths(tmp_path, tmp_path, ["Sample A"])


def test_a_sample_without_a_raw_names_the_folder_searched(tmp_path):
    with pytest.raises(RawFolderError, match="找不到所選樣本的 RAW：Sample A"):
        review_raw_paths(tmp_path, tmp_path, ["Sample A"])
