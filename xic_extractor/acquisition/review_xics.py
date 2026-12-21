"""Find the RAW files an on-demand review read needs, and signal its cancel."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from xic_extractor.alignment_explanation.errors import ExplanationError, RawFolderError
from xic_extractor.raw.sequence import read_analysis_set
from xic_extractor.samples.analysis_set import discover_raw_files, raws_by_name


class ReviewAcquisitionCancelled(Exception):
    """The caller cancelled on-demand XIC acquisition."""


def review_raw_paths(
    raw_dir: Path, dll_dir: Path, raw_stems: Iterable[str]
) -> dict[str, Path]:
    """The RAW analysis read for each stem: copies of one injection are one RAW."""
    try:
        paths_by_name = raws_by_name(discover_raw_files(raw_dir))
    except ValueError as exc:
        raise RawFolderError(str(exc)) from exc
    selected = {}
    for stem in raw_stems:
        matches = paths_by_name.get(stem.casefold(), [])
        if not matches:
            raise RawFolderError(
                f"找不到所選樣本的 RAW：{stem}（搜尋根目錄：{raw_dir}）"
            )
        if len(matches) > 1:
            try:
                entries = read_analysis_set(
                    raw_dir, dll_dir, analysis=None, raw_paths=matches
                ).entries
            except ValueError as exc:
                raise RawFolderError(str(exc)) from exc
            unreadable = [
                e.raw_path for e in entries if e.context_reason == "unreadable"
            ]
            if unreadable:
                raise ExplanationError(
                    f"讀不到樣本 {stem} 的 RAW 檔頭："
                    + "、".join(str(path) for path in unreadable)
                )
            if len(entries) > 1:
                raise RawFolderError(
                    f"樣本 {stem} 對應多次不同的進樣，請選擇唯一對應的資料夾："
                    + "、".join(str(path) for path in matches)
                )
            matches = [entries[0].raw_path]
        selected[stem] = matches[0]
    return selected
