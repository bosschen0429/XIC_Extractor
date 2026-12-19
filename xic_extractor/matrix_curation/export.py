"""Read a published Alignment folder, run the enabled steps and write a new folder."""

from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from xic_extractor.alignment_explanation.storage import EXPLANATION_ARTIFACT_NAME
from xic_extractor.matrix_curation import peak_response
from xic_extractor.matrix_curation.group_presence import (
    GROUP_PRESENCE_STEP,
    group_sizes,
)
from xic_extractor.matrix_curation.istd import windows_from_target_snapshot
from xic_extractor.matrix_curation.known_nucleosides import (
    KNOWN_NUCLEOSIDES_STEP,
    method_nucleosides,
    read_nucleoside_list,
)
from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow, match_labels
from xic_extractor.matrix_curation.published import (
    CURATED_MATRIX_NAME,
    DECISIONS_NAME,
    FOLDER_PREFIX,
    REMOVAL_CAUSES,
    SAMPLES_NAME,
    SUMMARY_NAME,
    removal_cause,
)
from xic_extractor.matrix_curation.same_compound import (
    PEAK_RADIUS_MIN,
    SAME_COMPOUND_STEP,
    SameCompoundStepResult,
    group_outcome_review,
    peak_features,
)
from xic_extractor.matrix_curation.same_compound import (
    REVIEW_NAME as SAME_COMPOUND_REVIEW_NAME,
)
from xic_extractor.matrix_curation.source import (
    CurationSource,
    read_fragment_witnesses,
)
from xic_extractor.matrix_curation.steps import (
    DEFAULT_PRESET,
    CellEvidence,
    CurationInputs,
    CurationMatrix,
    CurationStep,
    FeatureIdentity,
    NucleosideList,
    SampleBinding,
    StepPreset,
    StepResult,
    StepTable,
)
from xic_extractor.output.alignment.matrix_output_contract import (
    MatrixRowIdentity,
    read_matrix_identities,
)
from xic_extractor.output.alignment.run_metadata import metadata_bytes
from xic_extractor.samples.metadata import (
    SAMPLE_METADATA_COLUMNS,
    SAMPLE_METADATA_SCHEMA_VERSION,
    SampleMetadata,
)
from xic_extractor.tabular_io import (
    escape_excel_formula,
    file_sha256,
    read_tsv_with_header_snapshot,
    validate_delimited_header,
    write_tsv,
)

STEPS: tuple[CurationStep, ...] = (
    SAME_COMPOUND_STEP,
    KNOWN_NUCLEOSIDES_STEP,
    GROUP_PRESENCE_STEP,
)
DECISION_KEY_COLUMNS = (
    "source_matrix_row_index",
    "feature_id",
    "Mz",
    "RT",
    "istd_label",
)


def _curation_inputs(
    source: CurationSource,
    binding: SampleBinding,
    steps: Sequence[CurationStep],
    selected_list: Path | None,
    *,
    matrix_digest: str | None = None,
    cell_rows: Sequence[MatrixRowIdentity] = (),
) -> tuple[CurationInputs, tuple[dict[str, CellEvidence], ...]]:
    reference = (
        NucleosideList(selected_list, f"自訂清單：{selected_list.name}")
        if selected_list
        else None
    )
    lookup = KNOWN_NUCLEOSIDES_STEP in steps and reference is None
    if not lookup and not any(step.needs_cell_evidence for step in steps):
        return CurationInputs(binding, nucleoside_list=reference), ()
    if source.explanation_path is None:
        problem = (
            f"資料夾中沒有 {EXPLANATION_ARTIFACT_NAME}，無法取得每格的直接偵測證據；"
            "請重新執行 Alignment 產生新輸出。"
        )
        return CurationInputs(binding, problem, reference), ()
    from xic_extractor.alignment_explanation.errors import ExplanationError
    from xic_extractor.alignment_explanation.published_cells import read_matrix_evidence

    try:
        metadata, published_cells = read_matrix_evidence(
            source.explanation_path,
            matrix_digest or file_sha256(source.matrix_path),
            cell_rows,
            expected_attempt_id=source.processing_attempt_id,
            peak_features=peak_features(
                cell_rows, study_response=bool(peak_response.study_batches(binding))
            ),
            peak_radius_min=PEAK_RADIUS_MIN,
        )
    except ExplanationError as exc:
        return CurationInputs(
            binding, f"無法讀取 {EXPLANATION_ARTIFACT_NAME}：{exc}", reference
        ), ()
    if lookup:
        reference = method_nucleosides(metadata.get("neutral_loss_by_tag"))
    cells: tuple[dict[str, CellEvidence], ...] = tuple({} for _ in cell_rows)
    for cell in published_cells:
        if cell.value is not None:
            cells[cell.row - 1][cell.sample] = CellEvidence(
                origin=cell.origin,
                value=cell.value,
                apex_rt_min=cell.apex_rt_min,
                peak=cell.peak,
            )
    return CurationInputs(binding, nucleoside_list=reference), cells


def read_run_istd(source: CurationSource) -> tuple[MzRtWindow, ...] | None:
    """The internal standards the run declared, or None when it cannot be read."""
    if source.target_snapshot is None:
        return None
    try:
        return windows_from_target_snapshot(
            source.target_snapshot, source.istd_coordinates
        )
    except ValueError:
        return None


def default_output_dir(source_dir: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return source_dir / f"{FOLDER_PREFIX}{stamp}"


def bind_samples(
    sample_columns: Sequence[str],
    metadata: Sequence[SampleMetadata] | None,
    *,
    missing: str,
) -> SampleBinding:
    """Match each Matrix column to exactly one sample by name or RAW stem."""
    columns = tuple(sample_columns)
    if metadata is None:
        return SampleBinding(columns, None, missing)
    aliases: dict[str, SampleMetadata] = {}
    for row in metadata:
        for alias in {row.sample_name, row.raw_stem}:
            column = escape_excel_formula(alias)
            if column in aliases and aliases[column] != row:
                return SampleBinding(columns, None, f"樣本名稱對應不明確：{column!r}")
            aliases[column] = row
    absent = [column for column in columns if column not in aliases]
    if absent:
        return SampleBinding(
            columns, None, f"樣本資料缺少 Matrix 欄位對應的樣本：{', '.join(absent)}"
        )
    matched = tuple(aliases[column] for column in columns)
    if len({row.sample_name for row in matched}) != len(columns):
        return SampleBinding(columns, None, "多個 Matrix 欄位對應到同一個樣本。")
    return SampleBinding(columns, matched)


def describe_steps(
    source: CurationSource,
    metadata: Sequence[SampleMetadata] | None,
    *,
    missing_samples: str,
    nucleoside_list: Path | None = None,
) -> list[dict[str, Any]]:
    """Each step with its parameters and, when it cannot run, the reason."""
    with source.matrix_path.open(encoding="utf-8-sig", newline="") as stream:
        header = validate_delimited_header(
            next(csv.reader(stream, delimiter="\t"), ()),
            path=source.matrix_path,
            required_columns=("Mz", "RT"),
        )
    binding = bind_samples(header[2:], metadata, missing=missing_samples)
    inputs, _ = _curation_inputs(source, binding, STEPS, nucleoside_list)
    return [
        {
            "key": step.key,
            "label": step.label,
            "description": step.description,
            "parameters": [asdict(parameter) for parameter in step.parameters],
            "presets": [
                {**asdict(preset), "default": preset.key == DEFAULT_PRESET}
                for preset in step.presets
            ],
            "unavailable_reason": step.unavailable_reason(inputs),
            **(
                {"list_label": inputs.nucleoside_list.label}
                if step is KNOWN_NUCLEOSIDES_STEP and inputs.nucleoside_list
                else {}
            ),
            **(
                {"groups": group_sizes(binding.samples)}
                if step is GROUP_PRESENCE_STEP and binding.samples is not None
                else {}
            ),
        }
        for step in STEPS
    ]


def _preset(step: CurationStep, values: Mapping[str, object]) -> StepPreset | None:
    if not step.presets:
        return None
    name = values.get("preset") or DEFAULT_PRESET
    for preset in step.presets:
        if preset.key == name:
            return preset
    raise ValueError(f"{step.label}：沒有名為 {name} 的 preset。")


def _step_parameters(
    step: CurationStep, values: Mapping[str, object]
) -> dict[str, float]:
    """The preset's values, each replaced by the request's own when given."""
    preset = _preset(step, values)
    base = preset.values if preset else {}
    parsed = {}
    for parameter in step.parameters:
        raw = values.get(parameter.key, base.get(parameter.key))
        if parameter.kind == "switch":
            if not isinstance(raw, bool):
                raise ValueError(f"{step.label}：{parameter.label}必須是開或關。")
            parsed[parameter.key] = raw
            continue
        try:
            number = float(raw)  # ty: ignore[invalid-argument-type]
        except TypeError, ValueError:
            number = math.nan
        if not math.isfinite(number) or not (
            parameter.minimum <= number <= parameter.maximum
        ):
            raise ValueError(
                f"{step.label}：{parameter.label}必須介於 "
                f"{parameter.minimum:g} 與 {parameter.maximum:g}。"
            )
        parsed[parameter.key] = number
    return parsed


@dataclass(frozen=True)
class CurationEvaluation:
    """One set of decisions for preview and publication."""

    tables: Mapping[str, StepTable]
    summary: dict[str, Any]
    preview: dict[str, Any]

    def write_to(self, output_dir: Path) -> Path:
        """Publish these exact tables into a new directory, summary last."""
        output_dir.mkdir(parents=True, exist_ok=False)
        for name, table in self.tables.items():
            write_tsv(output_dir / name, table.rows, table.columns)
        summary_path = output_dir / SUMMARY_NAME
        summary_path.write_text(
            json.dumps(self.summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return summary_path


def prepare_matrix_curation(
    *,
    source: CurationSource,
    sample_metadata: Sequence[SampleMetadata] | None,
    sample_source: str,
    steps: Mapping[str, Mapping[str, object]],
    istd_windows: Sequence[MzRtWindow] | None = None,
    istd_source: str = "",
    nucleoside_list: Path | None = None,
    dll_dir: Path | None = None,
) -> CurationEvaluation:
    """Evaluate once without writing; preview and export consume these decisions.

    Remove supported derivative ions first, then filter the remaining features.
    Internal standards remain protected at every step. Sources are never modified.
    """
    enabled = [step for step in STEPS if step.key in steps]
    if not enabled:
        raise ValueError("請至少啟用一個整理步驟。")
    parameters = {step.key: _step_parameters(step, steps[step.key]) for step in enabled}

    snapshot = _read_curation_matrix(source, sample_metadata, enabled, nucleoside_list)
    matrix = snapshot.matrix
    mode = steps.get(SAME_COMPOUND_STEP.key, {}).get("preset")
    if mode in ("raw", "family"):
        matrix = replace(
            matrix,
            fragments=read_fragment_witnesses(source, matrix, dll_dir),
            chemical_families=mode == "family",
        )
    windows = tuple(istd_windows or ())
    istd_labels = [
        match_labels(feature.matrix_mz, feature.matrix_rt, windows)
        for feature in matrix.features
    ]
    decisions = _evaluate_curation_steps(matrix, enabled, parameters, istd_labels)
    export_tables, kept_count = _build_export_tables(
        snapshot, enabled, decisions, istd_labels
    )
    if matrix.chemical_families:
        export_tables.update(_family_tables(snapshot, export_tables[DECISIONS_NAME]))
    summary = {
        "steps": [
            {
                "key": step.key,
                **(
                    {"preset": preset.key}
                    if (preset := _preset(step, steps[step.key]))
                    else {}
                ),
                "parameters": parameters[step.key],
                **decisions.results[step.key].summary,
                **decisions.step_extras.get(step.key, {}),
                **decisions.stage_counts[step.key],
            }
            for step in enabled
        ],
        "istd": {
            "source": istd_source,
            "standard_count": len(windows),
            "protected_feature_count": sum(bool(label) for label in istd_labels),
        },
        "inputs": {
            "source_dir": str(source.source_dir.resolve()),
            "matrix": str(source.matrix_path.resolve()),
            "matrix_identity": str(source.identity_path.resolve()),
            "explanation": (
                str(source.explanation_path.resolve())
                if snapshot.needs_cells and source.explanation_path is not None
                else ""
            ),
            "sample_metadata": sample_source,
            **(
                {"nucleoside_list": str(snapshot.enabled_list.resolve())}
                if snapshot.enabled_list
                else {}
            ),
        },
        "feature_count": len(snapshot.rows),
        "kept_feature_count": kept_count,
        "sample_count": len(matrix.sample_binding.columns),
    }
    return CurationEvaluation(
        export_tables,
        summary,
        _curation_preview(
            enabled,
            decisions,
            len(snapshot.rows),
            kept_count,
            istd_labels,
            len(windows),
        ),
    )


@dataclass(frozen=True)
class _CurationSourceSnapshot:
    header: tuple[str, ...]
    rows: list[dict[str, str]]
    matrix: CurationMatrix
    needs_cells: bool
    enabled_list: Path | None


def _read_curation_matrix(
    source: CurationSource,
    sample_metadata: Sequence[SampleMetadata] | None,
    enabled: Sequence[CurationStep],
    nucleoside_list: Path | None,
) -> _CurationSourceSnapshot:
    header, rows, matrix_digest = read_tsv_with_header_snapshot(
        source.matrix_path, required_columns=("Mz", "RT"), encoding="utf-8-sig"
    )
    identity_bytes = metadata_bytes(source.identity_path)
    identities = read_matrix_identities(
        json.loads(identity_bytes.decode("utf-8")),
        matrix_row_count=len(rows),
        matrix_digest=matrix_digest,
    )
    features = tuple(
        FeatureIdentity(feature_id=feature_id, matrix_mz=mz, matrix_rt=float(row["RT"]))
        for (feature_id, mz), row in zip(identities, rows, strict=True)
    )
    binding = bind_samples(
        header[2:], sample_metadata, missing="找不到樣本資料；請選擇樣本資料 TSV。"
    )
    needs_cells = any(step.needs_cell_evidence for step in enabled)
    inputs, cells = _curation_inputs(
        source,
        binding,
        enabled,
        nucleoside_list,
        matrix_digest=matrix_digest,
        cell_rows=identities if needs_cells else (),
    )
    for step in enabled:
        reason = step.unavailable_reason(inputs)
        if reason:
            raise ValueError(f"{step.label}無法執行：{reason}")
    samples = binding.columns
    values = np.empty((len(rows), len(samples)), dtype=float)
    for index, row in enumerate(rows):
        for column_index, column in enumerate(samples):
            token = row[column]
            try:
                values[index, column_index] = float(token) if token.strip() else np.nan
            except ValueError as exc:
                raise ValueError(
                    f"matrix row {index + 1}, sample {column!r}: "
                    f"invalid numeric value {token!r}"
                ) from exc
    enabled_list = (
        inputs.nucleoside_list.path
        if KNOWN_NUCLEOSIDES_STEP in enabled and inputs.nucleoside_list
        else None
    )
    matrix = CurationMatrix(
        sample_binding=binding,
        values=values,
        features=features,
        nucleoside_windows=read_nucleoside_list(enabled_list) if enabled_list else (),
        cells=cells if needs_cells else None,
    )
    return _CurationSourceSnapshot(header, rows, matrix, needs_cells, enabled_list)


@dataclass(frozen=True)
class _CurationDecisions:
    final_keep: list[bool]
    results: Mapping[str, StepResult]
    stage_counts: Mapping[str, dict[str, int]]
    tables: Mapping[str, StepTable]
    step_extras: Mapping[str, dict[str, Any]]
    same_compound_undetermined: int


def _evaluate_curation_steps(
    matrix: CurationMatrix,
    enabled: Sequence[CurationStep],
    parameters: Mapping[str, Mapping[str, float]],
    istd_labels: Sequence[str],
) -> _CurationDecisions:
    features = matrix.features
    final_keep = [True] * len(features)
    results = {}
    stage_counts = {}
    members_by_representative: dict[int, list[int]] = defaultdict(list)
    removed_causes: Counter[str] = Counter()
    same_compound_undetermined = 0
    for step in enabled:
        indexes = [index for index, keep in enumerate(final_keep) if keep]
        remaining = replace(
            matrix,
            values=matrix.values[indexes],
            features=tuple(features[index] for index in indexes),
            members=tuple(
                tuple(
                    features[member]
                    for member in members_by_representative.get(index, ())
                    if not final_keep[member]
                )
                for index in indexes
            ),
            cells=tuple(matrix.cells[index] for index in indexes)
            if matrix.cells is not None
            else None,
        )
        result = step.evaluate(remaining, parameters[step.key])
        skipped = {
            column: "not_evaluated" if column.endswith("_decision") else ""
            for column in result.columns
        }
        step_rows: list[Mapping[str, object]] = [skipped] * len(features)
        keep_rows = [True] * len(features)
        for index, step_row, keep in zip(
            indexes, result.rows, result.keep, strict=True
        ):
            step_rows[index] = step_row
            keep_rows[index] = keep
            final_keep[index] = bool(istd_labels[index]) or keep
        if isinstance(result, SameCompoundStepResult):
            for index, row_decision in zip(indexes, result.decisions, strict=True):
                if row_decision.representative is not None:
                    root = indexes[row_decision.representative]
                    members_by_representative[root].append(index)
                if not final_keep[index]:
                    removed_causes[removal_cause(row_decision.relations)] += 1
                same_compound_undetermined += row_decision.undetermined
        results[step.key] = StepResult(
            result.columns,
            tuple(step_rows),
            tuple(keep_rows),
            result.summary,
            result.tables,
        )
        stage_counts[step.key] = {
            "input_feature_count": len(indexes),
            "kept_feature_count": sum(final_keep),
            "removed_feature_count": len(indexes) - sum(final_keep),
        }

    tables: dict[str, StepTable] = {}
    for step in enabled:
        tables.update(results[step.key].tables)
    step_extras: dict[str, dict[str, Any]] = {}
    if SAME_COMPOUND_STEP.key in results:
        group_review = group_outcome_review(
            members_by_representative,
            features,
            final_keep,
        )
        review = tables[SAME_COMPOUND_REVIEW_NAME]
        review_rows_all = (*review.rows, *group_review)
        tables[SAME_COMPOUND_REVIEW_NAME] = StepTable(review.columns, review_rows_all)
        step_extras[SAME_COMPOUND_STEP.key] = {
            "removed_by_cause": {
                key: removed_causes[key]
                for key, _ in REMOVAL_CAUSES
                if removed_causes[key]
            },
            "empty_group_count": len(group_review),
            "review_count": len(review_rows_all),
            "review_by_kind": dict(
                sorted(
                    Counter(str(row["review_kind"]) for row in review_rows_all).items()
                )
            ),
        }

    return _CurationDecisions(
        final_keep,
        results,
        stage_counts,
        tables,
        step_extras,
        same_compound_undetermined,
    )


def _family_tables(
    snapshot: _CurationSourceSnapshot, decisions: StepTable
) -> dict[str, StepTable]:
    """Bind original text values to the final row IDs, even after later filters."""
    matrix = snapshot.matrix
    assert matrix.cells is not None
    samples = matrix.sample_binding.columns
    members = []
    gaps = []
    positions = {f.feature_id: i for i, f in enumerate(matrix.features)}
    for i, (d, row, cells) in enumerate(
        zip(decisions.rows, snapshot.rows, matrix.cells, strict=True)
    ):
        fid = matrix.features[i].feature_id
        root = (
            fid
            if d["same_compound_decision"] == "keep" or d["istd_label"]
            else str(d["same_compound_representative_feature_id"])
        )
        j = positions[root] if root else None
        published = j is not None and decisions.rows[j]["decision"] == "keep"
        member = {
            "feature_id": fid,
            "family_id": root,
            "family_published": "TRUE" if published else "FALSE",
            "Mz": row["Mz"],
            "RT": row["RT"],
        }
        for s in samples:
            origin = cells[s].origin if s in cells else ""
            member["area:" + s] = row[s]
            member["origin:" + s] = origin
            if published and j is not None and row[s] and not snapshot.rows[j][s]:
                gaps.append(
                    dict(
                        family_id=root,
                        feature_id=fid,
                        sample=s,
                        area=row[s],
                        origin=origin,
                    )
                )
        members.append(member)
    columns = (
        "feature_id",
        "family_id",
        "family_published",
        "Mz",
        "RT",
        *("area:" + s for s in samples),
        *("origin:" + s for s in samples),
    )
    return {
        "ion_members.tsv": StepTable(columns, tuple(members)),
        "family_gaps.tsv": StepTable(
            ("family_id", "feature_id", "sample", "area", "origin"), tuple(gaps)
        ),
    }


def _build_export_tables(
    snapshot: _CurationSourceSnapshot,
    enabled: Sequence[CurationStep],
    decisions: _CurationDecisions,
    istd_labels: Sequence[str],
) -> tuple[dict[str, StepTable], int]:
    header = snapshot.header
    rows = snapshot.rows
    features = snapshot.matrix.features
    binding = snapshot.matrix.sample_binding
    samples = binding.columns
    results = decisions.results
    final_keep = decisions.final_keep
    decision_columns = [*DECISION_KEY_COLUMNS]
    for step in enabled:
        decision_columns.extend(results[step.key].columns)
    decision_columns.extend(("decision", "decision_reason"))
    decision_rows = []
    kept_rows = []
    for index, (row, feature) in enumerate(zip(rows, features, strict=True)):
        decision: dict[str, object] = {
            "source_matrix_row_index": index + 1,
            "feature_id": feature.feature_id,
            "Mz": row["Mz"],
            "RT": row["RT"],
            "istd_label": istd_labels[index],
        }
        for step in enabled:
            decision.update(results[step.key].rows[index])
        dropped_by = [step.key for step in enabled if not results[step.key].keep[index]]
        decision["decision"] = "keep" if final_keep[index] else "drop"
        if istd_labels[index]:
            decision["decision_reason"] = "istd_protected"
        elif dropped_by:
            decision["decision_reason"] = "dropped_by:" + ",".join(dropped_by)
        else:
            decision["decision_reason"] = "kept_by_all_steps"
        decision_rows.append(decision)
        if final_keep[index]:
            kept_rows.append(row)

    export_tables = {
        CURATED_MATRIX_NAME: StepTable(tuple(header), tuple(kept_rows)),
        DECISIONS_NAME: StepTable(tuple(decision_columns), tuple(decision_rows)),
        **decisions.tables,
    }
    if binding.samples is not None:
        export_tables[SAMPLES_NAME] = StepTable(
            ("matrix_column", *SAMPLE_METADATA_COLUMNS),
            tuple(
                {
                    "matrix_column": column,
                    "schema_version": SAMPLE_METADATA_SCHEMA_VERSION,
                    **asdict(row),
                    "excluded": "TRUE" if row.excluded else "FALSE",
                }
                for column, row in zip(samples, binding.samples, strict=True)
            ),
        )
    return export_tables, len(kept_rows)


def _curation_preview(
    enabled: Sequence[CurationStep],
    decisions: _CurationDecisions,
    feature_count: int,
    kept_count: int,
    istd_labels: Sequence[str],
    istd_count: int,
) -> dict[str, Any]:
    preview_steps = []
    protected = sum(bool(label) for label in istd_labels)
    for step in enabled:
        result = decisions.results[step.key]
        counts = decisions.stage_counts[step.key]
        item = {
            "key": step.key,
            "label": step.label,
            "input": counts["input_feature_count"],
            "kept": counts["kept_feature_count"],
            "removed": counts["removed_feature_count"],
            "protected": protected,
            "undetermined": decisions.same_compound_undetermined
            if step is SAME_COMPOUND_STEP
            else 0,
        }
        if step is GROUP_PRESENCE_STEP:
            item["groups"] = result.summary["groups"]
            item["qc_sample_count"] = result.summary["qc_sample_count"]
            item["gate_counts"] = result.summary["gate_counts"]
        preview_steps.append(item)
    return {
        "feature_count": feature_count,
        "kept": kept_count,
        "removed": feature_count - kept_count,
        "protected": protected,
        "istd_count": istd_count,
        "steps": preview_steps,
    }
