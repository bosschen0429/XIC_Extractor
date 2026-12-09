"""Refit and regroup a saved Alignment stage snapshot without RAW."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter
from typing import Any, get_type_hints

from xic_extractor.alignment.config import AlignmentConfig, validate_alignment_config
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.alignment.grouping_experiment import (
    GroupingInputs,
    refit_rt_models,
    replay_grouping,
)
from xic_extractor.alignment.rt_frame import RtFrame, SampleRtFrame
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.diagnostics.grouping_experiment_io import (
    read_rt_calibration,
    write_grouping_result,
    write_json,
    write_rt_calibration,
)
from xic_extractor.diagnostics.stage_snapshot import read_grouping_inputs
from xic_extractor.execution.workers import WorkerAdmissionPool


def parse_grouping_alignment_config(values: dict[str, Any]) -> AlignmentConfig:
    """Validate settings supplied by JSON regroup overrides."""
    for name, annotation in get_type_hints(AlignmentConfig).items():
        if name not in values:
            continue
        setting = values[name]
        if annotation is bool and type(setting) is not bool:
            raise ValueError(f"{name} must be a boolean")
        if annotation is float and not isinstance(setting, (int, float)):
            raise ValueError(f"{name} must be numeric")
    config = AlignmentConfig(**values)
    validate_alignment_config(config)
    return config


def regroup_snapshot(
    snapshot: Path,
    output_dir: Path,
    *,
    execution: ExecutionProfile,
    settings: Sequence[str],
    rt_calibration_path: Path | None,
    compare_to: Path | None,
) -> dict[str, object]:
    """Regroup and publish the same observations in a fresh output directory."""
    started = perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    if compare_to is not None and compare_to.resolve() == output_dir.resolve():
        raise ValueError("Comparison baseline must not be the replay output directory")
    if any(output_dir.iterdir()):
        raise ValueError(f"Regrouping requires an empty output directory: {output_dir}")
    inputs, provenance = read_grouping_inputs(snapshot)
    config_values = asdict(inputs.alignment_config)
    overrides: dict[str, Any] = {}
    for setting in settings:
        key, value = setting.split("=", 1)
        if key not in config_values:
            raise ValueError(f"Unknown AlignmentConfig field: {key}")
        overrides[key] = json.loads(value)
    config = (
        parse_grouping_alignment_config(config_values | overrides)
        if overrides
        else inputs.alignment_config
    )
    rt_frame = None
    if rt_calibration_path:
        calibration = read_rt_calibration(rt_calibration_path)
        write_rt_calibration(output_dir / "rt-calibration.json", calibration)
        rt_frame = SampleRtFrame().with_sample_calibration(calibration)
        current = inputs
        rt_model = "external"
        rt_model_changed = any(
            workset.rt_drift is not None or workset.rt_calibration != calibration
            for workset in inputs.worksets
        )
    else:
        current = refit_rt_models(inputs)
        rt_model = (
            "refit"
            if any(item.rt_model_inputs is not None for item in inputs.worksets)
            else "snapshot"
        )
        rt_model_changed = _rt_models_changed(inputs, current)
    grouping_config_changed = config != replace(
        inputs.alignment_config, backfill_enabled=config.backfill_enabled
    )
    baseline: Sequence[CrossSamplePeakGroupHypothesis] | Path = ()
    if grouping_config_changed or rt_model_changed:
        groups = _replay_grouping(
            current,
            execution=execution,
            config=config,
            rt_coordinates=rt_frame,
        )
        baseline = (
            compare_to
            if compare_to is not None
            else _replay_grouping(inputs, execution=execution)
        )
    else:
        groups = _replay_grouping(inputs, execution=execution)
    summary: dict[str, object] = {
        **write_grouping_result(
            output_dir,
            current,
            groups,
            baseline=baseline,
            compare_to=compare_to,
            rt_coordinates=rt_frame,
        ),
        "source": provenance,
        "overrides": overrides,
        "rt_model": rt_model,
        "rt_model_changed": rt_model_changed,
    }
    summary["elapsed_seconds"] = round(perf_counter() - started, 3)
    write_json(output_dir / "summary.json", summary)
    return summary


def _replay_grouping(
    inputs: GroupingInputs,
    *,
    execution: ExecutionProfile,
    config: AlignmentConfig | None = None,
    rt_coordinates: RtFrame | None = None,
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    """``replay_grouping`` with worksets spread over processes, largest first.

    Worksets share no grouping state, so the groups and their order are unchanged.
    """
    worksets = inputs.worksets
    workers = min(execution.parallel_workers, len(worksets))
    if execution.backend != "process" or workers < 2:
        return replay_grouping(inputs, config=config, rt_coordinates=rt_coordinates)
    context = (inputs, config, rt_coordinates)
    results: dict[int, tuple[CrossSamplePeakGroupHypothesis, ...]] = {}

    def collect(
        _completed: int,
        _total: int,
        index: int,
        groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    ) -> None:
        results[index] = groups

    with WorkerAdmissionPool(
        max_workers=workers, backend=execution.backend, shared_objects=(context,)
    ) as pool:
        pool.run_windowed(
            sorted(range(len(worksets)), key=lambda i: -len(worksets[i].owners)),
            _replay_workset,
            task_arg_fn=lambda index: (context, index),
            on_completed=collect,
        )
    if pool.first_error is not None:
        raise pool.first_error
    return tuple(group for index in range(len(worksets)) for group in results[index])


def _replay_workset(
    task: tuple[tuple[GroupingInputs, AlignmentConfig | None, RtFrame | None], int],
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    (inputs, config, rt_coordinates), index = task
    return replay_grouping(
        replace(inputs, worksets=(inputs.worksets[index],)),
        config=config,
        rt_coordinates=rt_coordinates,
    )


def _rt_models_changed(frozen: GroupingInputs, refitted: GroupingInputs) -> bool:
    """Compare each batch's calibration and drift model once."""
    pairs = {
        (
            id(before.rt_calibration),
            id(before.rt_drift),
            id(after.rt_calibration),
            id(after.rt_drift),
        ): (before, after)
        for before, after in zip(frozen.worksets, refitted.worksets, strict=True)
    }
    return any(
        (before.rt_calibration, before.rt_drift)
        != (after.rt_calibration, after.rt_drift)
        for before, after in pairs.values()
    )
