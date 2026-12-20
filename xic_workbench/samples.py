"""Qt-free sample metadata adapter for the local workbench."""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from io import StringIO
from pathlib import Path
from typing import Any

from xic_extractor.configuration.paths import sample_annotations_path
from xic_extractor.raw.sequence import read_analysis_set
from xic_extractor.samples.analysis_set import (
    AnalysisKind,
    AnalysisSet,
    discover_raw_files,
    raws_by_name,
)
from xic_extractor.samples.groups import (
    canonicalize_sample_groups,
    resolve_sample_group,
    sample_group_key,
)
from xic_extractor.samples.metadata import (
    SAMPLE_METADATA_COLUMNS,
    SAMPLE_METADATA_SCHEMA_VERSION,
    SAMPLE_ROLES,
    SampleMetadata,
    SequenceMatchReport,
    infer_sample_role,
    load_and_match_sample_metadata,
    load_sample_metadata,
    parse_sample_metadata,
)
from xic_inspector.rendering.group_colors import group_colors

_SAMPLE_FIELDS = tuple(SAMPLE_METADATA_COLUMNS[1:])


def folder_sample_groups(config_dir: Path, raw_dir: Path) -> dict[str, str]:
    """The group a folder's sample information gives each RAW stem.

    Groups resolve as analysis resolves them: the explicit group, else the role.
    """
    path = sample_annotations_path(config_dir, raw_dir)
    if not path.is_file():
        return {}
    return {
        row.raw_stem.casefold(): resolve_sample_group(row)
        for row in load_sample_metadata(path)
    }


def read_batch_samples(
    config_dir: Path,
    raw_dir: Path,
    *,
    dll_dir: Path | None,
    sequence_source: Path | None = None,
    import_sequence: bool = False,
    read_headers: bool = True,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """List every RAW below the folder with the folder's confirmed annotations.

    With ``read_headers`` the RAW headers give each sample its name, order and
    unspecified roles; without them, roles come from the file names. Listing
    decides no analysis membership, so an unreadable RAW is listed, not fatal.
    Once a folder has confirmed annotations they are its sample-metadata
    source. Reimport updates only matched annotations, keeping confirmed values
    not supplied by an ordinary sequence. Canonical rosters can clear a group
    or an exclusion. An unspecified role keeps the confirmed role.
    """
    saved = sample_annotations_path(config_dir, raw_dir)
    confirmed = saved.is_file()
    importing = bool(sequence_source) and (import_sequence or not confirmed)
    result = load_samples(
        raw_dir,
        dll_dir=dll_dir,
        sequence_source=sequence_source if importing else saved if confirmed else None,
        confirmed_source=saved if importing and confirmed else None,
        read_headers=read_headers,
        progress=progress,
        should_cancel=should_cancel,
    )
    if importing and import_sequence:
        if should_cancel is not None and should_cancel():
            raise InterruptedError("樣本資訊匯入已停止；原有分組與排除不變。")
        result["overview"] = save_batch_samples(config_dir, raw_dir, result["samples"])[
            "overview"
        ]
        confirmed = True
    else:
        result["overview"] = sample_overview(from_payload(result["samples"]) or ())
    result["summary"]["annotation_source"] = (
        "sequence" if importing else "confirmed" if confirmed else "raw"
    )
    result["summary"]["confirmed"] = confirmed
    return result


def save_batch_samples(
    config_dir: Path, raw_dir: Path, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    path = sample_annotations_path(config_dir, raw_dir)
    metadata = from_payload(rows) or ()
    _write_confirmed(path, metadata)
    return {"path": str(path), "overview": sample_overview(metadata)}


def _validate_changes(changes: object) -> None:
    if (
        not isinstance(changes, dict)
        or not changes
        or set(changes)
        - {
            "sample_role",
            "group",
            "excluded",
        }
    ):
        raise ValueError("只能修改樣本角色、組別或排除狀態。")
    if "sample_role" in changes and (
        not isinstance(changes["sample_role"], str)
        or changes["sample_role"] not in SAMPLE_ROLES
    ):
        raise ValueError("樣本角色無效。")
    if "group" in changes and not isinstance(changes["group"], str):
        raise ValueError("組別必須是文字。")
    if "excluded" in changes and not isinstance(changes["excluded"], bool):
        raise ValueError("排除狀態必須是布林值。")


def edit_batch_samples(
    config_dir: Path,
    raw_dir: Path,
    edits: object,
    *,
    dll_dir: Path | None,
    sequence_source: Path | None,
) -> dict[str, Any]:
    """Confirm only the requested annotation changes against the current folder."""
    if not isinstance(edits, dict):
        raise ValueError("請提供各 RAW 樣本要修改的欄位。")
    patches = {}
    for stem, changes in edits.items():
        if not isinstance(stem, str) or not stem.strip() or stem.casefold() in patches:
            raise ValueError("請提供不重複的 RAW 樣本檔名。")
        _validate_changes(changes)
        patches[stem.casefold()] = changes

    path = sample_annotations_path(config_dir, raw_dir)
    confirmed = path.is_file()
    metadata = load_sample_metadata(path) if confirmed else ()
    missing = patches.keys() - {row.raw_stem.casefold() for row in metadata}
    if missing or not confirmed:
        listed = load_samples(
            raw_dir,
            dll_dir=dll_dir,
            sequence_source=path if confirmed else sequence_source,
            read_headers=dll_dir is not None,
        )
        rows = from_payload(listed["samples"]) or ()
        unknown = missing - {row.raw_stem.casefold() for row in rows}
        if unknown:
            raise ValueError("RAW 資料夾找不到樣本：" + "、".join(sorted(unknown)))
        metadata = (
            (*metadata, *(row for row in rows if row.raw_stem.casefold() in missing))
            if confirmed
            else rows
        )
    updated = _write_confirmed(
        path,
        tuple(
            replace(row, **patches[row.raw_stem.casefold()])
            if row.raw_stem.casefold() in patches
            else row
            for row in metadata
        ),
    )
    return {
        "path": str(path),
        "samples": [asdict(row) for row in updated],
        "overview": sample_overview(updated),
    }


def _write_confirmed(
    path: Path, metadata: Sequence[SampleMetadata]
) -> tuple[SampleMetadata, ...]:
    """Write a folder's confirmed metadata only as the owner can read it back."""
    from xic_extractor.configuration.atomic_write import atomic_write_text

    rows = _export_rows(metadata)
    normalized = parse_sample_metadata(rows, source=str(path))
    atomic_write_text(path, "\ufeff" + _render_rows(rows, "\t"))
    return normalized


def sample_overview(rows: Sequence[SampleMetadata]) -> dict[str, Any]:
    """Pre-run facts the setup checklist shows.

    ``ungrouped`` counts the study samples (Sample, not excluded) without a group.
    """
    groups = Counter(
        canonicalize_sample_groups(
            row.group
            for row in rows
            if not row.excluded and sample_group_key(row.group)
        )
    )
    colors = group_colors(groups)
    return {
        "groups": [
            {"group": group, "count": count, "color": colors[group]}
            for group, count in sorted(
                groups.items(), key=lambda item: item[0].casefold()
            )
        ],
        "ungrouped": sum(
            row.sample_role == "sample"
            and not row.excluded
            and not sample_group_key(row.group)
            for row in rows
        ),
        "excluded": [
            {"raw_stem": row.raw_stem, "reason": row.exclusion_reason}
            for row in rows
            if row.excluded
        ],
    }


def _merge_confirmed(
    row: SampleMetadata,
    confirmed: SampleMetadata | None,
    imported: SampleMetadata | None,
    report: SequenceMatchReport,
) -> SampleMetadata:
    if confirmed is None:
        return row
    written_role = None
    if imported is not None and row.raw_stem not in report.unwritten_role_raw_stems:
        written_role = imported.sample_role
    role = written_role or confirmed.sample_role or row.sample_role
    if imported is not None and report.canonical_roster:
        return replace(row, sample_role=role)

    group = imported.group if imported is not None else ""
    batch_id = imported.batch_id if imported is not None else ""
    return replace(
        confirmed,
        raw_stem=row.raw_stem,
        sample_name=row.sample_name,
        injection_order=row.injection_order,
        sample_role=role,
        group=group or confirmed.group,
        batch_id=batch_id or confirmed.batch_id or row.batch_id,
    )


def load_samples(
    raw_dir: Path,
    *,
    dll_dir: Path | None = None,
    sequence_source: Path | None = None,
    confirmed_source: Path | None = None,
    read_headers: bool = True,
    analysis: AnalysisKind | None = None,
    include_context: bool = True,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Preview annotations without RAW I/O, or resolve acquired sample facts.

    ``analysis`` applies that flow's membership rules; ``None`` only lists.
    During a reimport, the new sequence and confirmed source are merged here.
    """

    if should_cancel is not None and should_cancel():
        raise InterruptedError("樣本資訊讀取已停止。")
    resolved = None
    if read_headers:
        if dll_dir is None:
            raise ValueError("讀取 RAW 樣本需要 RawFileReader DLL 資料夾。")
        resolved = read_analysis_set(
            Path(raw_dir),
            Path(dll_dir),
            analysis=analysis,
            sequence_source=Path(sequence_source) if sequence_source else None,
            include_context=include_context,
            progress=progress,
            should_cancel=should_cancel,
        )
        rows = resolved.sample_metadata
        report = resolved.sequence
    else:
        if progress is not None:
            progress(0, 0, "列出 RAW 檔名（不開啟 RAW）")
        paths = tuple(
            sorted(
                min(copies, key=lambda path: (len(path.parts), str(path).casefold()))
                for copies in raws_by_name(discover_raw_files(Path(raw_dir))).values()
            )
        )
        if should_cancel is not None and should_cancel():
            raise InterruptedError("樣本資訊讀取已停止。")
        if progress is not None:
            progress(0, 0, "解析上機資訊並配對檔名")
        report = (
            load_and_match_sample_metadata(
                Path(sequence_source), [p.stem for p in paths]
            )
            if sequence_source
            else None
        )
        matched_stems = set(report.matched_raw_stems) if report is not None else set()
        preview_rows = (
            report.rows
            if report is not None and paths
            else tuple(
                SampleMetadata(sample_name=path.stem, raw_stem=path.stem)
                for path in paths
            )
        )
        rows = tuple(
            replace(
                row,
                sample_name=row.raw_stem,
                injection_order=None,
                batch_id=row.batch_id or Path(raw_dir).name,
                sample_role=(row.sample_role if row.raw_stem in matched_stems else None)
                or infer_sample_role(None, sample_name=row.raw_stem),
            )
            for row in preview_rows
        )
    if should_cancel is not None and should_cancel():
        raise InterruptedError("樣本資訊讀取已停止。")
    if confirmed_source is not None and report is not None:
        kept = {
            row.raw_stem.casefold(): row
            for row in load_sample_metadata(confirmed_source)
        }
        matched_stems = set(report.matched_raw_stems)
        imported = {
            row.raw_stem: row for row in report.rows if row.raw_stem in matched_stems
        }
        rows = tuple(
            _merge_confirmed(
                row,
                kept.get(row.raw_stem.casefold()),
                imported.get(row.raw_stem),
                report,
            )
            for row in rows
        )
    summary = _sample_summary(rows, report, analysis_set=resolved)
    if sequence_source:
        summary["sequence_source"] = str(Path(sequence_source))
    return {"samples": [asdict(row) for row in rows], "summary": summary}


def analysis_set_summary(analysis_set: AnalysisSet) -> dict[str, Any]:
    """Summarize the same acquired sample set the analysis will use."""
    return _sample_summary(
        analysis_set.sample_metadata,
        analysis_set.sequence,
        analysis_set=analysis_set,
    )


def _sample_summary(
    rows: Sequence[SampleMetadata],
    report: SequenceMatchReport | None,
    *,
    analysis_set: AnalysisSet | None,
) -> dict[str, Any]:
    stems = [row.raw_stem for row in rows]
    summary: dict[str, Any] = {
        "raw_count": len(stems),
        "matched_count": report.matched_count if report else 0,
        "unmatched_raw_stems": list(report.unmatched_raw_stems if report else stems),
        "unmatched_sequence_names": list(
            report.unmatched_sequence_names if report else ()
        ),
        "ambiguous_sequence_names": list(
            report.ambiguous_sequence_names if report else ()
        ),
        "conflicts": [asdict(conflict) for conflict in report.conflicts]
        if report
        else [],
    }
    summary["unreadable_raw"] = (
        [path.name for path in analysis_set.unreadable]
        if analysis_set is not None
        else []
    )
    summary["unopened_context"] = (
        [path.name for path in analysis_set.unopened_context]
        if analysis_set is not None
        else []
    )
    summary["chronology_pending"] = analysis_set is None

    return summary


def apply_raw_chronology(
    rows: list[dict[str, Any]],
    *,
    raw_dir: Path,
    dll_dir: Path,
) -> list[dict[str, Any]]:
    """Keep the workbench annotations; order and names come from the RAW."""
    resolved = read_analysis_set(
        Path(raw_dir), Path(dll_dir), from_payload(rows), analysis="untargeted"
    )
    return [asdict(row) for row in resolved.sample_metadata]


def from_payload(value: object) -> tuple[SampleMetadata, ...] | None:
    """Validate JSON sample rows at the workbench request boundary."""

    if value is None:
        return None
    if not isinstance(value, list):
        raise TypeError("samples must be a list or null")
    rows: list[SampleMetadata] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise TypeError(f"samples[{index}] must be an object")
        unknown = sorted(set(item) - set(_SAMPLE_FIELDS))
        if unknown:
            raise ValueError(f"samples[{index}] has unsupported field: {unknown[0]}")
        missing = [key for key in ("sample_name", "raw_stem") if key not in item]
        if missing:
            raise ValueError(f"samples[{index}] is missing {missing[0]}")
        row = SampleMetadata(**item)
        _validate_row(row, index=index)
        rows.append(row)
    return tuple(rows)


def export_samples(rows: list[dict[str, Any]], path: Path) -> dict[str, Any]:
    metadata = from_payload(rows) or ()
    _write_rows(Path(path), metadata)
    return {"path": str(path), "row_count": len(metadata)}


def _export_rows(metadata: Sequence[SampleMetadata]) -> list[dict[str, str]]:
    return [
        {
            "schema_version": SAMPLE_METADATA_SCHEMA_VERSION,
            **{
                key: "" if value is None else str(value)
                for key, value in asdict(row).items()
            },
            "excluded": "true" if row.excluded else "false",
        }
        for row in metadata
    ]


def _write_rows(destination: Path, metadata: Sequence[SampleMetadata]) -> None:
    suffix = destination.suffix.lower()
    if suffix not in {".tsv", ".csv"}:
        raise ValueError("sample metadata output must be .tsv or .csv")
    destination.parent.mkdir(parents=True, exist_ok=True)
    delimiter = "\t" if suffix == ".tsv" else ","
    destination.write_text(
        _render_rows(_export_rows(metadata), delimiter),
        encoding="utf-8-sig",
        newline="",
    )


def _render_rows(rows: Sequence[dict[str, str]], delimiter: str) -> str:
    output = StringIO(newline="")
    writer = csv.DictWriter(
        output, fieldnames=SAMPLE_METADATA_COLUMNS, delimiter=delimiter
    )
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def _validate_row(row: SampleMetadata, *, index: int) -> None:
    if not row.sample_name.strip() or not row.raw_stem.strip():
        raise ValueError(f"samples[{index}] requires sample_name and raw_stem")
    if row.sample_role not in SAMPLE_ROLES:
        raise ValueError(f"samples[{index}] has unsupported sample_role")
    if row.injection_order is not None and (
        isinstance(row.injection_order, bool)
        or not isinstance(row.injection_order, int)
        or row.injection_order < 1
    ):
        raise ValueError(f"samples[{index}] injection_order must be an integer >= 1")
    if not isinstance(row.excluded, bool):
        raise TypeError(f"samples[{index}] excluded must be boolean")
    for field in (
        "sample_name",
        "raw_stem",
        "batch_id",
        "prep_batch_id",
        "matrix_type",
        "group",
        "exclusion_reason",
    ):
        if not isinstance(getattr(row, field), str):
            raise TypeError(f"samples[{index}] {field} must be text")
