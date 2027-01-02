"""Bounded partition runtime: invariance, eligibility, failure and lifecycle.

Tests that state a published result run the formal Untargeted entry with only
the Thermo RAW boundary replaced, and compare published tables across
execution profiles. Lifecycle tests (spool, acquisition cache, worker pools,
process transport, cancellation and concurrency) keep their runtime seams:
those properties are not visible in published files, RAW reads or timing.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event, Lock, get_ident
from time import perf_counter, sleep

import pytest

from tests.alignment_pipeline_helpers import (
    written_rows,
)
from tests.cid_nl_raw_fixture import (
    _FakeRaw,
    _FakeThermoRaw,
)
from tests.discovery_peak_fixtures import representative_event
from tests.execution_fixtures import in_process_execution
from tests.untargeted_alignment_entry_fixtures import (
    PUBLISHED_TABLES,
    SETTINGS,
    discover,
    publish_alignment,
    published_cells,
    published_matrix,
    published_tables,
    raw_paths,
    read_tsv,
)
from tests.untargeted_cid_nl_bounded_runtime_fixtures import (
    _plan,
    entry_scenario,
)
from tests.untargeted_partition_fixtures import (
    physical_peak_keys,
    project_composed_child,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.configuration.execution_profile import (
    ExecutionProfile,
)
from xic_extractor.untargeted_execution.execution_result import (
    CompletedUntargetBatchWorkflowResult,
)


def _execute(plan, output_dir, *, workers, **changes):
    """Run the plan on thread workers, one subject to a partition."""
    import xic_extractor.untargeted_execution.execution as owner

    return owner.execute_untargeted_plan(
        plan,
        output_dir=output_dir,
        **{
            "alignment_config": AlignmentConfig(),
            "max_partition_jobs": len(plan.context.samples),
            "execution": ExecutionProfile(alignment_workers=workers, backend="thread"),
            "project_child": project_composed_child,
            **changes,
        },
    )


def _revisiting_plan(tmp_path, monkeypatch):
    """Backfill revisits the last two samples in each of the three partitions."""
    plan, _ = _plan(tmp_path, monkeypatch, scenario="last_two_silent", sample_count=5)
    return plan


def _spool_dirs(output_dir):
    return sorted(output_dir.glob(".partition_spool-*"))


def _wait_for_stop(output_dir):
    """Until the other workers' sign to stop reaches the spool."""
    deadline = perf_counter() + 10
    while not list(output_dir.glob(".partition_spool-*/cancel-requested")):
        assert perf_counter() < deadline, "the stop never reached the spool"
        sleep(0.01)


def _shifted_feature_raws(tmp_path, *, samples, features, shifts, spacing):
    """``features`` CID-NL subjects per sample; ``shifts`` move whole samples."""
    import numpy as np

    stems = tuple(f"S{i:02}" for i in range(samples))
    paths = raw_paths(tmp_path, stems)
    settings = replace(SETTINGS, precursor_mz_tolerance_ppm=1.0)
    raws, peaks = {}, {}
    for index, stem in enumerate(stems):
        shift = shifts.get(index, 0.0)
        raw = _FakeRaw(
            tuple(7.985 + feature * 0.0025 + shift for feature in range(features))
        )
        raw.intensity = 1000 * np.exp(-0.5 * ((raw.rt - 8.0 - shift) / 0.035) ** 2)
        raw.scans = tuple(
            replace(
                scan,
                precursor_mz=500.0 + feature * spacing,
                masses=np.asarray(
                    (500.0 + feature * spacing - 116.0474, 450.0 + feature)
                ),
            )
            for feature, scan in enumerate(raw.scans)
        )
        raw.additional_ms1_ions = {
            scan.precursor_mz: raw.intensity * (1 + feature / 10)
            for feature, scan in enumerate(raw.scans)
            if feature != 0
        }
        raws[stem] = raw
        peaks[stem] = discover(raw, paths[stem], settings)
        assert len(peaks[stem]) == features
    return paths, raws, peaks, settings


def test_partition_capacity_keeps_batch_calibration_and_grouping(tmp_path, monkeypatch):
    """One shifted sample keeps its RT whether subjects share a partition or not."""
    from openpyxl import Workbook

    paths, raws, peaks, settings = _shifted_feature_raws(
        tmp_path, samples=24, features=12, shifts={12: 0.1}, spacing=1.0
    )
    workbook = Workbook()
    targets = workbook.active
    targets.title = "Targets"
    targets.append(
        ["Label", "Role", "m/z", "RT min", "RT max", "ppm tol", "NL (Da)"]
        + ["NL ppm warn", "NL ppm max", "ISTD Pair"]
    )
    standards = {f"standard{i}": (300 + 20 * i, 3 + 2 * i) for i in range(8)}
    for label, (mz, rt) in standards.items():
        targets.append([label, "ISTD", mz, rt - 1, rt + 1, 20, 116.0474, 20, 50, ""])
    results = workbook.create_sheet("XIC Results")
    results.append(["SampleName", "Target", "Role", "RT", "Area"])
    for index, stem in enumerate(paths):
        for label, (_mz, rt) in standards.items():
            results.append([stem, label, "ISTD", rt + (0.1 if index == 12 else 0), -9])
    reference = tmp_path / "reference.xlsx"
    workbook.save(reference)
    inputs = dict(
        paths=paths,
        raws=raws,
        peaks=peaks,
        settings=settings,
        alignment_config=AlignmentConfig(),
        known_istd_reference_workbook=reference,
    )

    together = publish_alignment(
        tmp_path,
        monkeypatch,
        name="together",
        execution_changes={"max_partition_jobs": 24 * 12},
        **inputs,
    )
    separate = publish_alignment(
        tmp_path,
        monkeypatch,
        name="separate",
        execution_changes={"max_partition_jobs": 24},
        **inputs,
    )

    assert published_tables(separate) == published_tables(together)
    matrix = read_tsv(together / "alignment_matrix.tsv")
    assert len(matrix) == 12
    assert all(all(float(row[stem]) > 0 for stem in paths) for row in matrix)
    apexes = {
        stem: float(cell["apex_rt"])
        for (_feature, stem), cell in published_cells(together).items()
        if stem in {"S00", "S12"}
    }
    assert apexes["S12"] - apexes["S00"] == pytest.approx(0.1, abs=0.01)


def test_batch_ms1_only_members_are_partition_invariant_and_do_not_supply_cid(
    tmp_path, monkeypatch
):
    """S20 and S21 have no Discovery peak for the heavier subject; S21 also has no CID-
    NL scan for it.
    """
    paths, raws, peaks, settings = _shifted_feature_raws(
        tmp_path,
        samples=22,
        features=2,
        shifts={20: 0.1, 21: -0.1},
        spacing=1.00335483507,
    )
    for stem in ("S20", "S21"):
        peaks[stem] = tuple(
            c for c in peaks[stem] if representative_event(c).scan.precursor_mz < 500.5
        )
    raws["S21"].scans = tuple(s for s in raws["S21"].scans if s.precursor_mz < 500.5)
    inputs = dict(
        paths=paths,
        raws=raws,
        peaks=peaks,
        settings=settings,
        alignment_config=AlignmentConfig(),
    )

    separate = publish_alignment(
        tmp_path,
        monkeypatch,
        name="separate",
        execution_changes={"max_partition_jobs": 22},
        **inputs,
    )
    together = publish_alignment(
        tmp_path,
        monkeypatch,
        name="together",
        execution_changes={"max_partition_jobs": 44},
        **inputs,
    )

    assert published_tables(separate) == published_tables(together)
    (heavy,) = (
        feature
        for feature, row in published_matrix(together).items()
        if float(row["Mz"]) > 500.5
    )
    cells = published_cells(together)
    for stem, apex in (("S20", 8.1), ("S21", 7.9)):
        cell = cells[(heavy, stem)]
        assert cell["status"] == "backfilled"
        assert cell["source_candidate_id"] == ""
        assert float(cell["apex_rt"]) == pytest.approx(apex, abs=0.005)


@pytest.mark.parametrize("scenario", ["positive", "recovery", "istd"])
def test_execution_profile_does_not_change_published_alignment(
    tmp_path, monkeypatch, scenario
):
    """A known ISTD joins all three subjects into one workset, which a partition cannot
    split. Sample intensities scale 1:2:3:4.
    """
    inputs = entry_scenario(tmp_path, scenario)
    samples = len(inputs["paths"])
    baseline = publish_alignment(
        tmp_path,
        monkeypatch,
        name="serial",
        execution_changes={"max_partition_jobs": 3 * samples},
        **inputs,
    )
    tables = published_tables(baseline)
    variants = ((3, 4),) if scenario == "istd" else ((1, 2), (2, 4))
    for subjects, workers in variants:
        variant = publish_alignment(
            tmp_path,
            monkeypatch,
            name=f"variant-{subjects}-{workers}",
            execution_changes={
                "max_partition_jobs": subjects * samples,
                "profile": ExecutionProfile(
                    alignment_workers=workers,
                    backend="thread",
                ),
            },
            **inputs,
        )
        assert published_tables(variant) == tables

    rows = read_tsv(baseline / "alignment_matrix.tsv")
    assert rows
    if scenario == "positive":
        for row in rows:
            assert float(row["S0"]) > 0
            assert float(row["S1"]) == pytest.approx(2 * float(row["S0"]), rel=1e-3)
    if scenario == "recovery":
        assert {
            cell["status"]
            for (_f, stem), cell in published_cells(baseline).items()
            if stem == "S3"
        } <= {"backfilled", "unavailable", "unresolved"}
        assert any(
            cell["status"] == "backfilled"
            for (_f, stem), cell in published_cells(baseline).items()
            if stem == "S3"
        )


@pytest.mark.parametrize("scenario", ["mixed_eligibility", "ineligible"])
@pytest.mark.parametrize("raw_workers", [1, 4])
def test_bounded_runtime_skips_subjects_without_ms1_features(
    tmp_path, monkeypatch, scenario, raw_workers
):
    """An ineligible cohort closes without opening RAW. The subject without an MS1
    feature forms no row.
    """
    inputs = entry_scenario(tmp_path, scenario)
    admitted = {
        stem
        for stem, peaks in inputs["peaks"].items()
        if any(peak.admitted for peak in peaks)
    }
    assert bool(admitted) is (scenario == "mixed_eligibility")
    opened: set[str] = set()

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        name="eligibility",
        execution_changes={
            "max_partition_jobs": len(inputs["paths"]),
            "profile": ExecutionProfile(
                alignment_workers=raw_workers,
                backend="thread",
            ),
        },
        opened_samples=opened,
        **inputs,
    )

    assert opened == admitted
    features = {feature for feature, _ in published_cells(output)}
    if scenario == "ineligible":
        assert features == set()
        assert read_tsv(output / "alignment_matrix.tsv") == []
    else:
        assert len(features) == 2


def test_bounded_runtime_failure_never_publishes_completed_batch(tmp_path, monkeypatch):
    inputs = entry_scenario(tmp_path, "positive")
    read = _FakeThermoRaw.GetCentroidStream
    failing = inputs["raws"]["S2"]

    def fail_one_sample(self, *args):
        if self.source is failing:
            raise OSError("injected vendor failure")
        return read(self, *args)

    monkeypatch.setattr(_FakeThermoRaw, "GetCentroidStream", fail_one_sample)
    with pytest.raises(RuntimeError, match="failed before batch publication"):
        publish_alignment(
            tmp_path,
            monkeypatch,
            name="failed",
            execution_changes={
                "max_partition_jobs": len(inputs["paths"]),
                "profile": ExecutionProfile(alignment_workers=2, backend="thread"),
            },
            **inputs,
        )
    assert not any((tmp_path / "failed" / name).exists() for name in PUBLISHED_TABLES)


def test_alignment_does_not_rebuild_unchanged_peak_hypotheses_or_matrix_cells(
    tmp_path, monkeypatch
):
    from xic_extractor.alignment import completion, hypothesis_owner_adapter

    paths = raw_paths(tmp_path, ("S0", "S1"))
    raws = {stem: _FakeRaw((8.0,)) for stem in paths}
    raws["S1"].intensity *= 2
    peaks = {stem: discover(raws[stem], path) for stem, path in paths.items()}
    composed = set()
    compose = hypothesis_owner_adapter.compose_ms2_peak_hypotheses_from_assessment

    def once_per_assessment(*, assessment):
        assert assessment not in composed, (
            f"repeated peak composition for {assessment.sample_key}"
        )
        composed.add(assessment)
        return compose(assessment=assessment)

    projected = []
    project = completion.project_untarget_matrix

    def once_per_result(alignment, decisions):
        assert alignment not in projected, "repeated Matrix projection"
        projected.append(alignment)
        return project(alignment, decisions)

    monkeypatch.setattr(
        hypothesis_owner_adapter,
        "compose_ms2_peak_hypotheses_from_assessment",
        once_per_assessment,
    )
    monkeypatch.setattr(completion, "project_untarget_matrix", once_per_result)
    output = publish_alignment(
        tmp_path, monkeypatch, paths=paths, raws=raws, peaks=peaks
    )
    (row,) = published_matrix(output).values()
    assert float(row["S0"]) > 0
    assert float(row["S1"]) == pytest.approx(2 * float(row["S0"]), rel=1e-3)


def test_partition_capacity_cannot_split_a_known_istd_workset(tmp_path, monkeypatch):
    inputs = entry_scenario(tmp_path, "istd")
    with pytest.raises(
        ValueError, match="cannot contain one alignment subject workset"
    ):
        publish_alignment(
            tmp_path,
            monkeypatch,
            name="too-small",
            execution_changes={"max_partition_jobs": len(inputs["paths"])},
            **inputs,
        )
    assert not any(
        (tmp_path / "too-small" / name).exists() for name in PUBLISHED_TABLES
    )


def test_partition_candidate_budget_splits_neighboring_worksets(tmp_path, monkeypatch):
    from xic_extractor.untargeted_execution import input_planning
    from xic_extractor.untargeted_execution.execution import (
        UntargetedPartitionPipelineAdapter,
    )

    plan, _ = _plan(tmp_path, monkeypatch)
    samples = len(plan.context.samples)
    monkeypatch.setattr(input_planning, "PARTITION_CANDIDATE_BUDGET", 2 * samples)
    adapter = UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=AlignmentConfig(),
        max_partition_jobs=samples * 3,
        project_child=project_composed_child,
        execution=in_process_execution(),
    )
    batches = [
        adapter.materialize_partition(partition).subject_batch
        for partition in adapter.partitions
    ]
    assert [len(batch.candidate_memberships) for batch in batches] == [
        2 * samples,
        samples,
    ]
    assert sorted(
        membership for batch in batches for membership in batch.candidate_memberships
    ) == list(plan.subject_batch.candidate_memberships)


@pytest.mark.parametrize("stage", ["acquire", "backfill"])
def test_cancellation_reaches_a_running_partition_before_its_samples(
    tmp_path: Path, monkeypatch, stage
) -> None:
    """Cancellation while a partition runs on a worker reaches the spool, stops
    the partition before its next sample, and ends the batch cancelled."""
    import xic_extractor.untargeted_execution.execution as owner
    import xic_extractor.untargeted_execution.partition.execution as runtime_owner

    plan = _revisiting_plan(tmp_path, monkeypatch)
    output_dir = tmp_path / "cancelled"
    cancel = Event()
    samples_after_cancel = []
    run_partition = getattr(owner, f"{stage}_partition")
    run_sample = getattr(runtime_owner, f"{stage}_sample")

    def cancel_then_run(*args, **kwargs):
        cancel.set()
        _wait_for_stop(output_dir)
        return run_partition(*args, **kwargs)

    def observed_sample(*args, **kwargs):
        samples_after_cancel.append(cancel.is_set())
        return run_sample(*args, **kwargs)

    monkeypatch.setattr(owner, f"{stage}_partition", cancel_then_run)
    monkeypatch.setattr(runtime_owner, f"{stage}_sample", observed_sample)
    with pytest.raises(InterruptedError, match="cancel"):
        _execute(plan, output_dir, workers=4, should_cancel=cancel.is_set)
    assert not any(samples_after_cancel)
    assert not _spool_dirs(output_dir)


@pytest.mark.parametrize("stage", ["acquire", "backfill"])
def test_cancellation_stops_a_single_worker_before_its_next_sample(
    tmp_path: Path, monkeypatch, stage
) -> None:
    """One thread worker runs the partition on the caller's thread, where
    nothing else writes the spool marker; the partition asks the caller."""
    import xic_extractor.untargeted_execution.partition.execution as runtime_owner

    plan = _revisiting_plan(tmp_path, monkeypatch)
    cancel = Event()
    samples = []
    run_sample = getattr(runtime_owner, f"{stage}_sample")

    def cancel_after_the_first_sample(*args):
        samples.append(1)
        result = run_sample(*args)
        cancel.set()
        return result

    monkeypatch.setattr(runtime_owner, f"{stage}_sample", cancel_after_the_first_sample)
    with pytest.raises(InterruptedError, match="cancel"):
        _execute(plan, tmp_path / "cancelled", workers=1, should_cancel=cancel.is_set)
    assert len(samples) == 1


def _sample_subject(stage, sample_input):
    """The subject a partition's sample task belongs to."""
    job = sample_input[0] if stage == "acquire" else sample_input[0][0].job
    return job.method_subject.method_subject_id


@pytest.mark.parametrize("stage", ["acquire", "backfill"])
def test_a_failed_partition_stops_its_siblings_before_their_next_sample(
    tmp_path: Path, monkeypatch, stage
) -> None:
    """The failure, not the siblings' interruption, ends the batch. A sibling
    sample already running when the failure lands finishes; the sibling's
    next sample never starts."""
    import xic_extractor.untargeted_execution.partition.execution as runtime_owner

    run_sample = getattr(runtime_owner, f"{stage}_sample")
    lock = Lock()
    started: dict[str, int] = {}

    def run(output_dir: Path, sample_task):
        plan = _revisiting_plan(tmp_path, monkeypatch)
        monkeypatch.setattr(runtime_owner, f"{stage}_sample", sample_task)
        return _execute(plan, output_dir, workers=2)

    def counted(sample_input):
        subject = _sample_subject(stage, sample_input)
        with lock:
            started[subject] = started.get(subject, 0) + 1
        return subject

    def passthrough(sample_input, *args):
        counted(sample_input)
        return run_sample(sample_input, *args)

    run(tmp_path / "complete", passthrough).close()
    failing, sibling = tuple(started)[:2]
    assert started[failing] >= 2 and started[sibling] >= 2

    output_dir = tmp_path / "failed"
    started.clear()
    sibling_running = Event()
    injected = OSError("injected sample failure")

    def fail_one_partition(sample_input, *args):
        if counted(sample_input) == failing:
            assert sibling_running.wait(10)
            raise injected
        sibling_running.set()
        _wait_for_stop(output_dir)
        return run_sample(sample_input, *args)

    with pytest.raises(RuntimeError, match="failed before batch publication") as error:
        run(output_dir, fail_one_partition)
    assert error.value.__cause__ is injected
    assert started == {failing: 1, sibling: 1}
    assert not _spool_dirs(output_dir)


def test_failed_attempt_leaves_no_spool_and_retry_republishes_the_same_rows(
    tmp_path: Path, monkeypatch
) -> None:
    import xic_extractor.untargeted_execution.execution as owner

    plan, _ = _plan(tmp_path, monkeypatch)
    output_dir = tmp_path / "retry-output"

    def run(plan, destination):
        return owner.execute_untargeted_plan(
            plan,
            output_dir=destination,
            alignment_config=AlignmentConfig(),
            max_partition_jobs=len(plan.context.samples),
            execution=ExecutionProfile(alignment_workers=4, backend="thread"),
            project_child=project_composed_child,
        )

    baseline = run(plan, tmp_path / "cold-output")
    try:
        expected = written_rows(
            tmp_path / "baseline-written", baseline.application_result
        )
    finally:
        baseline.close()
    assert expected

    failed_plan, _ = _plan(tmp_path, monkeypatch)
    original_append = owner.StreamedResultStore.adopt_written
    backfill_writes = 0

    def fail_second(store, partition_key, *args, **kwargs):
        nonlocal backfill_writes
        backfill_writes += partition_key.endswith("-backfill")
        if backfill_writes == 2:
            raise OSError("second partition storage unavailable")
        return original_append(store, partition_key, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(owner.StreamedResultStore, "adopt_written", fail_second)
        with pytest.raises(RuntimeError, match="second partition storage unavailable"):
            run(failed_plan, output_dir)
    assert not _spool_dirs(output_dir)

    retry_plan, _ = _plan(tmp_path, monkeypatch)
    completed = run(retry_plan, output_dir)
    try:
        writer = completed.application_result
        assert writer.processing_attempt_id == retry_plan.context.processing_attempt_id
        assert writer.processing_attempt_id != failed_plan.context.processing_attempt_id
        assert written_rows(tmp_path / "retry-written", writer) == expected
    finally:
        completed.close()


def test_partitions_acquired_out_of_order_publish_the_same_rows(
    tmp_path: Path, monkeypatch
) -> None:
    import xic_extractor.untargeted_execution.execution as owner

    plan, _ = _plan(tmp_path, monkeypatch)
    in_order = _execute(plan, tmp_path / "in-order", workers=1)
    acquire = owner.acquire_partition
    adopt_written = owner.StreamedResultStore.adopt_written
    first_two_running = Barrier(2)
    later_completed = Event()
    adopted = []
    started = []
    lock = Lock()

    def first_completes_last(jobs, **kwargs):
        with lock:
            position = len(started)
            started.append(jobs)
        if position < 2:
            first_two_running.wait(timeout=10)
        result = acquire(jobs, **kwargs)
        if position == 0:
            assert later_completed.wait(timeout=10)
        else:
            later_completed.set()
        return result

    def adopt(store, partition_key, *args):
        adopted.append(partition_key)
        return adopt_written(store, partition_key, *args)

    monkeypatch.setattr(owner, "acquire_partition", first_completes_last)
    monkeypatch.setattr(owner.StreamedResultStore, "adopt_written", adopt)
    overlapped = _execute(plan, tmp_path / "overlapped", workers=2)

    assert len(started) >= 2
    assert adopted == [
        f"partition-{index:05d}-{stage}"
        for stage in ("initial", "backfill")
        for index in range(len(started))
    ]
    assert written_rows(
        tmp_path / "overlapped-written", overlapped.application_result
    ) == written_rows(tmp_path / "in-order-written", in_order.application_result)
    assert overlapped.application_result.candidate_ids == (
        in_order.application_result.candidate_ids
    )
    assert physical_peak_keys(overlapped.application_result) == (
        physical_peak_keys(in_order.application_result)
    )


def test_last_acquired_partition_that_cannot_be_stored_prevents_backfill(
    tmp_path, monkeypatch
):
    import xic_extractor.untargeted_execution.execution as owner

    plan, _ = _plan(tmp_path, monkeypatch)
    adopt_written = owner.StreamedResultStore.adopt_written

    def forbid_backfill(*args, **kwargs):
        pytest.fail("Backfill started before all initial partitions were sealed")

    def refuse_last(store, partition_key, *args):
        if partition_key == "partition-00002-initial":
            raise OSError("last partition cannot be sealed")
        return adopt_written(store, partition_key, *args)

    monkeypatch.setattr(owner, "_finish_partition", forbid_backfill)
    monkeypatch.setattr(owner.StreamedResultStore, "adopt_written", refuse_last)
    with pytest.raises(RuntimeError, match="last partition cannot be sealed"):
        _execute(plan, tmp_path / "unsealed", workers=4)


@pytest.mark.parametrize("cancel_during_grouping", [False, True])
def test_final_grouping_failure_ends_the_batch_without_publishing(
    tmp_path, monkeypatch, cancel_during_grouping
):
    import xic_extractor.untargeted_execution.execution as owner

    plan, _ = _plan(tmp_path, monkeypatch)
    cancellation = Event()
    lock = Lock()
    finalized = []
    finalize = owner.regroup_ms2_grouping

    def finalize_or_abort(prepared, **kwargs):
        subjects = frozenset(
            subject.method_subject_id
            for workset in prepared.worksets
            for subject in workset.subjects
        )
        result = finalize(prepared, **kwargs)
        with lock:
            finalized.append(subjects)
            count = len(finalized)
        if count == 2:
            if cancel_during_grouping:
                cancellation.set()
                raise InterruptedError("grouping finalization cancelled")
            raise ValueError("grouping finalization failed")
        return result

    def forbid_completed(*args, **kwargs):
        pytest.fail("A failed final grouping must not publish a batch")

    monkeypatch.setattr(owner, "regroup_ms2_grouping", finalize_or_abort)
    monkeypatch.setattr(owner, "CompletedUntargetBatchWorkflowResult", forbid_completed)
    with pytest.raises(
        InterruptedError if cancel_during_grouping else RuntimeError,
        match="cancelled" if cancel_during_grouping else "before batch publication",
    ) as error:
        owner.execute_untargeted_plan(
            plan,
            output_dir=tmp_path / "grouping",
            alignment_config=AlignmentConfig(),
            max_partition_jobs=len(plan.context.samples),
            execution=ExecutionProfile(
                alignment_workers=4,
                backend="thread",
            ),
            should_cancel=cancellation.is_set,
            project_child=project_composed_child,
        )
    assert len(finalized) >= 2, repr(error.value.__cause__ or error.value)
    assert len(set(finalized)) == len(finalized)
    if not cancel_during_grouping:
        assert "grouping finalization failed" in str(error.value)


@pytest.mark.parametrize("raw_workers", [1, 2, 4])
@pytest.mark.parametrize(
    "managed_call", [False, pytest.param(True, marks=pytest.mark.requires_dotnet)]
)
def test_partition_parallelism_keeps_acquisition_counts_fixed(
    tmp_path: Path, monkeypatch, managed_call: bool, raw_workers: int
):
    import xic_extractor.untargeted_execution.execution as owner

    if managed_call:
        pytest.importorskip("clr")
        from System.Threading import Thread

        def pause():
            Thread.Sleep(100)
    else:

        def pause():
            sleep(0.1)

    plan, _ = _plan(tmp_path, monkeypatch, scenario="recovery")
    overlap_count = min(raw_workers, 2)
    barrier = Barrier(overlap_count)
    lock = Lock()
    coordinator = get_ident()
    intervals = []
    selected_calls = 0
    read_handles = set()
    handle_threads = {}
    active_handles = set()
    disposed = set()
    peak_handles = 0
    job_counts = []
    append_order = []
    barrier_checks = []
    original_materialize = owner.materialize_untargeted_partition
    original_chromatogram = _FakeThermoRaw.GetCentroidStream
    original_init = _FakeThermoRaw.__init__
    original_dispose = _FakeThermoRaw.Dispose
    original_append = owner.StreamedResultStore.adopt_written
    original_finish = owner._finish_partition

    def materialize(*args, **kwargs):
        batch = original_materialize(*args, **kwargs)
        expected_initial_sample_ids = {
            sample.sample_name for sample in plan.context.samples
        }
        assert {
            job.sample.sample_name for job in batch.jobs
        } == expected_initial_sample_ids
        assert all(
            job.processing_attempt_id == plan.context.processing_attempt_id
            for job in batch.jobs
        )
        with lock:
            job_counts.append(len(batch.jobs))
        return batch

    def initialize(handle, *args):
        nonlocal peak_handles
        original_init(handle, *args)
        with lock:
            handle_threads[handle] = get_ident()
            active_handles.add(handle)
            peak_handles = max(peak_handles, len(active_handles))

    def dispose(handle):
        assert handle_threads[handle] == get_ident()
        original_dispose(handle)
        with lock:
            disposed.add(handle)
            active_handles.remove(handle)

    def chromatogram(handle, *args):
        nonlocal selected_calls
        assert handle_threads[handle] == get_ident()
        with lock:
            selected = handle not in read_handles and selected_calls < overlap_count
            read_handles.add(handle)
            selected_calls += selected
        if selected:
            barrier.wait(timeout=10)
            start = perf_counter()
            pause()
            intervals.append((start, perf_counter()))
        return original_chromatogram(handle, *args)

    def finish(*args, **kwargs):
        barrier_checks.append(len(disposed))
        return original_finish(*args, **kwargs)

    def append(store, partition_key, *args, **kwargs):
        if partition_key.endswith("-backfill"):
            assert get_ident() == coordinator
            append_order.append(partition_key)
        return original_append(store, partition_key, *args, **kwargs)

    monkeypatch.setattr(owner, "materialize_untargeted_partition", materialize)
    monkeypatch.setattr(owner, "_finish_partition", finish)
    monkeypatch.setattr(_FakeThermoRaw, "__init__", initialize)
    monkeypatch.setattr(_FakeThermoRaw, "Dispose", dispose)
    monkeypatch.setattr(_FakeThermoRaw, "GetCentroidStream", chromatogram)
    monkeypatch.setattr(owner.StreamedResultStore, "adopt_written", append)
    result = owner.execute_untargeted_plan(
        plan,
        output_dir=tmp_path / "parallel",
        alignment_config=AlignmentConfig(),
        max_partition_jobs=8,
        execution=ExecutionProfile(alignment_workers=raw_workers, backend="thread"),
        project_child=project_composed_child,
    )
    assert type(result) is CompletedUntargetBatchWorkflowResult
    initial_sample_count = len(plan.context.samples)
    assert sorted(job_counts) == [initial_sample_count, initial_sample_count * 2]
    assert append_order == ["partition-00000-backfill", "partition-00001-backfill"]
    assert len(handle_threads) == 8
    assert barrier_checks == [8, 8]
    assert overlap_count <= peak_handles <= raw_workers
    assert len(intervals) == overlap_count
    if raw_workers > 1:
        assert min(end for _, end in intervals) > max(start for start, _ in intervals)
        assert coordinator not in handle_threads.values()
    assert set(handle_threads) == disposed and not active_handles


@pytest.mark.parametrize(
    "failure_mode", ["cancel", "vendor_failure", "cleanup_failure", "spool_failure"]
)
def test_sample_failure_drains_without_more_samples_or_partition_publication(
    tmp_path: Path, monkeypatch, failure_mode: str
):
    import xic_extractor.untargeted_execution.execution as owner

    plan, _ = _plan(tmp_path, monkeypatch)
    barrier = Barrier(2)
    lock = Lock()
    caller_cancel = Event()
    caller_observed_cancel = Event()
    output_dir = tmp_path / "failed"
    entered = []
    opened = {}
    closed = set()
    read_handles = set()
    original_leaf = owner.acquire_partition
    original_chromatogram = _FakeThermoRaw.GetCentroidStream
    original_init = _FakeThermoRaw.__init__
    original_dispose = _FakeThermoRaw.Dispose

    def leaf(jobs, **kwargs):
        entered.append(jobs)
        return original_leaf(jobs, **kwargs)

    def initialize(handle, *args):
        original_init(handle, *args)
        with lock:
            opened[handle] = (get_ident(), len(opened))

    def dispose(handle):
        thread, ordinal = opened[handle]
        assert thread == get_ident()
        original_dispose(handle)
        closed.add(handle)
        if failure_mode == "cleanup_failure" and ordinal == 1:
            raise OSError("injected cleanup failure")

    def chromatogram(handle, *args):
        thread, ordinal = opened[handle]
        assert thread == get_ident()
        first_read = handle not in read_handles
        read_handles.add(handle)
        if ordinal < 2 and first_read:
            barrier.wait(timeout=10)
            if failure_mode == "cancel":
                caller_cancel.set()
                assert caller_observed_cancel.wait(timeout=10)
            elif failure_mode in {"vendor_failure", "cleanup_failure"}:
                if ordinal == 1 and failure_mode == "vendor_failure":
                    raise OSError("injected vendor failure")
                if ordinal == 0:
                    _wait_for_stop(output_dir)
        return original_chromatogram(handle, *args)

    def should_cancel():
        if caller_cancel.is_set():
            caller_observed_cancel.set()
            return True
        return False

    def fail_spool(*_args, **_kwargs):
        raise OSError("injected spool failure")

    monkeypatch.setattr(owner, "acquire_partition", leaf)
    monkeypatch.setattr(_FakeThermoRaw, "__init__", initialize)
    monkeypatch.setattr(_FakeThermoRaw, "Dispose", dispose)
    monkeypatch.setattr(_FakeThermoRaw, "GetCentroidStream", chromatogram)
    if failure_mode == "spool_failure":
        monkeypatch.setattr(owner, "write_spooled_partition", fail_spool)
    with pytest.raises(
        InterruptedError if failure_mode == "cancel" else RuntimeError,
        match="cancelled" if failure_mode == "cancel" else "before batch publication",
    ) as error:
        owner.execute_untargeted_plan(
            plan,
            output_dir=output_dir,
            alignment_config=AlignmentConfig(),
            execution=ExecutionProfile(alignment_workers=2, backend="thread"),
            max_partition_jobs=8,
            should_cancel=should_cancel,
            project_child=project_composed_child,
        )
    if failure_mode in {"vendor_failure", "cleanup_failure"}:
        assert "injected " + failure_mode.replace("_", " ") in str(error.value)
    assert len(entered) == 2
    assert set(opened) == closed
    if failure_mode == "spool_failure":
        assert len(opened) >= 4
    else:
        assert len(opened) == 2
    assert not _spool_dirs(output_dir)


def test_process_messages_publish_the_same_rows_as_one_thread(tmp_path, monkeypatch):
    """Everything a worker process takes and returns crosses by pickle, with the
    shared owners by reference."""
    import pickle
    from concurrent.futures import ThreadPoolExecutor

    import xic_extractor.untargeted_execution.execution as owner
    from xic_extractor.execution import workers

    class ProcessMessages(ThreadPoolExecutor):
        def submit(self, fn, /, *args):
            sent = pickle.loads(pickle.dumps((fn, args)))
            return super().submit(sent[0], *sent[1])

    class ProcessMessagePool(workers.WorkerAdmissionPool):
        def _ensure_executor(self, _capacity):
            if self._executor is None:
                monkeypatch.setattr(
                    workers, "_PROCESS_SHARED_OBJECTS", self._shared_objects
                )
                self._executor = ProcessMessages(max_workers=self.max_workers)
            return self._executor

    plan, _ = _plan(tmp_path, monkeypatch, scenario="recovery")
    one_thread = _execute(plan, tmp_path / "thread", workers=1)
    monkeypatch.setattr(owner, "WorkerAdmissionPool", ProcessMessagePool)
    processes = _execute(
        plan,
        tmp_path / "process",
        workers=2,
        execution=ExecutionProfile(alignment_workers=2, backend="process"),
    )
    rows = written_rows(tmp_path / "process-written", processes.application_result)
    assert rows
    assert rows == written_rows(
        tmp_path / "thread-written", one_thread.application_result
    )


def test_formal_partition_reuses_prepared_group_ids_with_ms1_only_members(
    tmp_path, monkeypatch
):
    import xic_extractor.alignment.ms2_initial_grouping as grouping_owner
    import xic_extractor.untargeted_execution.execution as bounded_owner
    from xic_extractor.execution.result_store import StreamedResultStore

    plan, _ = _plan(tmp_path, monkeypatch, scenario="cross_subject_recovery")
    calls = []
    original_group_builder = grouping_owner.prepare_ms2_grouping

    def observe_group_build(*args, **kwargs):
        calls.append(1)
        return original_group_builder(*args, **kwargs)

    monkeypatch.setattr(
        "xic_extractor.untargeted_execution.partition_composition.prepare_ms2_grouping",
        observe_group_build,
    )
    captured = []
    adapter = bounded_owner.UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=AlignmentConfig(),
        max_partition_jobs=100,
        project_child=project_composed_child,
        execution=in_process_execution(),
        capture_backfill=captured.append,
    )
    assert len(adapter.partitions) == 1
    store = StreamedResultStore(tmp_path / "formal-spool", adapter.get_shared_objects())
    adapter.acquire_partitions(store, lambda: None)
    adapter.finish_partitions(store, lambda: None)
    (final,) = captured
    prepared = final.grouping
    assert len(prepared.worksets) == 1
    assert len(final.batch.jobs) == 8
    (group,) = prepared.worksets[0].grouping_scope.groups
    assert {
        owner.sample_stem: owner.primary_identity_event is not None
        for owner in group.owners
    } == {"S0": True, "S1": True, "S2": False, "S3": False}
    assert not final.questions
    prepared_group_ids = {group.group_hypothesis_id}
    assert calls == [1]
    (composed,) = adapter._backfill_partitions
    persisted = store.read(composed.sealed.index)
    assert {feature.key for feature in persisted.batch_features} == prepared_group_ids
    assert {
        group.group_hypothesis_id
        for output in persisted.child_outputs
        for group in output.child.scientific_core.grouping_result.final_population
    } == prepared_group_ids


def test_partitions_refer_to_the_batch_facts_every_one_shares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker process holds its own copies of them; a partition stored from
    those must not repeat the whole batch."""
    import xic_extractor.untargeted_execution.execution as bounded_owner
    from xic_extractor.execution._serialization import (
        owner_pickle_dumps,
        owner_pickle_loads,
    )
    from xic_extractor.execution.result_store import StreamedResultStore

    plan = _revisiting_plan(tmp_path, monkeypatch)
    adapter = bounded_owner.UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=AlignmentConfig(),
        max_partition_jobs=len(plan.context.samples),
        project_child=project_composed_child,
        execution=in_process_execution(),
    )
    assert len(adapter.partitions) == 3
    sent = adapter._pool._shared_objects
    received = owner_pickle_loads(owner_pickle_dumps(sent, ()), ())
    acquire = bounded_owner._acquire_partition

    def acquire_in_worker(task, should_stop):
        assert task.batch.context.method_subject is plan.context.method_subject
        return acquire(
            owner_pickle_loads(owner_pickle_dumps(task, sent), received), should_stop
        )

    monkeypatch.setattr(bounded_owner, "_acquire_partition", acquire_in_worker)
    store = StreamedResultStore(tmp_path / "shared-spool", adapter.get_shared_objects())
    adapter.acquire_partitions(store, lambda: None)
    for partition in adapter.partitions:
        batch = adapter._acquired_partition(store, partition.index).batch
        assert batch.context.method_subject is plan.context.method_subject
        assert batch.context.samples is plan.context.samples
        assert batch.context.settings is plan.context.settings


def test_completed_partition_retains_only_light_parent_capture_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parent closure keeps IDs while children retain exact capture evidence."""

    import xic_extractor.untargeted_execution.execution as bounded_owner
    from xic_extractor.execution.result_store import StreamedResultStore

    plan, _reference = _plan(tmp_path, monkeypatch, scenario="mixed_eligibility")
    adapter = bounded_owner.UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=AlignmentConfig(),
        max_partition_jobs=100,
        project_child=project_composed_child,
        execution=in_process_execution(),
    )
    store = StreamedResultStore(
        tmp_path / "retention-spool", adapter.get_shared_objects()
    )
    adapter.acquire_partitions(store, lambda: None)
    adapter.finish_partitions(store, lambda: None)
    persisted = adapter._backfill_partitions[-1]

    stored = store.read(persisted.sealed.index)
    child_before = store.read_selected(persisted.sealed.index, "child_outputs", (0,))[
        0
    ].child
    child_scope = child_before.scientific_core.scope
    assert child_scope.capture_bindings
    child_observations = child_before.scientific_core.cell_observations
    child_decision = child_before.group_cells[0][1][0]
    expected_excluded_ids = tuple(
        exclusion.candidate_id for exclusion in stored.excluded_candidates
    )

    assert persisted.composed.excluded_candidate_ids == expected_excluded_ids

    store.seal()
    finalized = adapter.finalize_application(store)
    assert finalized.scope.capture_bindings == ()
    assert tuple(finalized.excluded_candidates) == tuple(plan.excluded_candidates)
    child_after = store.read_selected(persisted.sealed.index, "child_outputs", (0,))[
        0
    ].child
    assert (
        child_after.scientific_core.scope.capture_bindings
        == child_scope.capture_bindings
    )
    assert child_after.scientific_core.cell_observations == child_observations
    restored_decision = child_after.group_cells[0][1][0]
    assert restored_decision.payload == child_decision.payload
    assert restored_decision.selected_integration == child_decision.selected_integration
    assert child_after.group_cells[0][1][0].value == child_decision.value


def test_process_workers_hold_the_samples_and_partitions_once(
    tmp_path: Path, monkeypatch
) -> None:
    import xic_extractor.untargeted_execution.execution as owner

    created = []

    class RecordingPool:
        def __init__(self, **kwargs):
            created.append(kwargs)

    monkeypatch.setattr(owner, "WorkerAdmissionPool", RecordingPool)
    plan, _reference = _plan(tmp_path, monkeypatch)
    adapter = owner.UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=AlignmentConfig(),
        max_partition_jobs=len(plan.context.samples),
        execution=ExecutionProfile(alignment_workers=8, backend="process"),
        project_child=project_composed_child,
    )

    (pool,) = created
    assert (pool["backend"], pool["max_workers"]) == ("process", 8)
    shared_ids = {id(value) for value in pool["shared_objects"]}
    assert {id(sample) for sample in plan.context.samples} <= shared_ids
    assert {id(partition.payload) for partition in adapter.partitions} <= shared_ids


def test_partitions_are_freed_without_the_cycle_collector(tmp_path, monkeypatch):
    """Worker processes pause it while a partition runs, so a cycle that reaches
    the partition's peaks would hold all of them until the next pause ends."""
    import gc

    from xic_extractor.peak_detection.observations import PeakObservation

    plan = _revisiting_plan(tmp_path, monkeypatch)
    gc.collect()
    gc.disable()
    gc.set_debug(gc.DEBUG_SAVEALL)
    try:
        _execute(plan, tmp_path / "freed", workers=1).close()
        gc.collect()
        held = [item for item in gc.garbage if isinstance(item, PeakObservation)]
    finally:
        gc.set_debug(0)
        gc.garbage.clear()
        gc.enable()
    assert held == []


def test_released_spool_is_deleted_when_the_workflow_result_closes(
    tmp_path, monkeypatch
):
    from xic_extractor.untargeted_execution.execution import execute_untargeted_plan

    plan, reference = _plan(tmp_path, monkeypatch)
    output_dir = tmp_path / "released"
    result = execute_untargeted_plan(
        plan,
        output_dir=output_dir,
        alignment_config=AlignmentConfig(),
        known_istd_reference=reference,
        max_partition_jobs=len(plan.context.samples),
        project_child=project_composed_child,
        execution=in_process_execution(),
    )
    (spool,) = _spool_dirs(output_dir)
    alias = replace(result)
    result.close()
    alias.close()
    result.close()
    assert not spool.exists()


def test_result_store_close_failure_is_reported_once(tmp_path, monkeypatch):

    from xic_extractor.execution.result_store import StreamedResultStore
    from xic_extractor.untargeted_execution.execution import execute_untargeted_plan

    plan, _ = _plan(tmp_path, monkeypatch)
    result = execute_untargeted_plan(
        plan,
        output_dir=tmp_path / "runtime",
        alignment_config=AlignmentConfig(),
        max_partition_jobs=len(plan.context.samples),
        project_child=project_composed_child,
        execution=in_process_execution(),
    )
    alias = replace(result)
    original_close = StreamedResultStore.cleanup
    calls = []

    def fail_close(store):
        calls.append(store)
        raise OSError("result store close failed")

    monkeypatch.setattr(StreamedResultStore, "cleanup", fail_close)
    try:
        with pytest.raises(OSError, match="result store close failed"):
            result.close()
        alias.close()
        result.close()
        assert len(calls) == 1
    finally:
        original_close(calls[0])


def test_final_grouping_uses_the_sample_shift_voted_by_direct_evidence_rows(
    tmp_path, monkeypatch
):
    import xic_extractor.alignment.ms2_initial_grouping as grouping_owner
    import xic_extractor.untargeted_execution.execution as bounded_owner
    from xic_extractor.alignment.injection_order_trend import ROW_MIN_SAMPLES
    from xic_extractor.alignment.rt_drift import RtDriftModel
    from xic_extractor.alignment.sample_rt_calibration import (
        BatchRtCalibration,
        RtCalibrationPolicy,
        SampleRtCalibration,
    )
    from xic_extractor.execution.result_store import StreamedResultStore

    anchors_shift, voted_shift = 0.1, 0.2
    voting_rows = []

    def fit_known_shift(inputs, shift_rows=()):
        """An identity map supporting every sample, and M by whether rows voted."""
        rows = tuple(shift_rows)
        voting_rows.extend(rows)
        calibration = BatchRtCalibration(
            RtCalibrationPolicy(),
            (),
            {
                stem: SampleRtCalibration(
                    stem,
                    "calibrated",
                    ((7.0, 7.0), (9.0, 9.0)),
                )
                for stem in inputs.sample_stems
            },
        )
        shift = voted_shift if rows else anchors_shift
        return calibration, RtDriftModel((), dict.fromkeys(inputs.sample_stems, shift))

    monkeypatch.setattr(grouping_owner, "fit_batch_rt_model", fit_known_shift)
    plan, _ = _plan(tmp_path, monkeypatch, sample_count=ROW_MIN_SAMPLES)
    captured = []
    adapter = bounded_owner.UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=AlignmentConfig(),
        max_partition_jobs=100,
        project_child=project_composed_child,
        execution=in_process_execution(),
        grouping_only=True,
        capture_backfill=captured.append,
    )
    store = StreamedResultStore(tmp_path / "spool", adapter.get_shared_objects())
    adapter.acquire_partitions(store, lambda: None)
    adapter.finish_partitions(store, lambda: None)

    samples = {f"S{i}" for i in range(ROW_MIN_SAMPLES)}
    assert voting_rows and all(set(row) == samples for row in voting_rows)
    for workset in captured[0].grouping.worksets:
        final_shift = workset.grouping_result.rt_frame.drift_model.sample_shift_min
        assert final_shift == dict.fromkeys(samples, voted_shift)
