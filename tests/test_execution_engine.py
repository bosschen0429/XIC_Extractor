"""Unit tests for the generic execution engine core."""

from __future__ import annotations

import os
import pickle
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.executor_fakes import WorkerlessPool
from xic_extractor.execution.partitions import (
    PipelineStage,
    StopRequest,
    WorkPartition,
    execute_partition_pipeline,
    run_partitions,
)
from xic_extractor.execution.result_store import (
    StreamedResultStore,
    write_spooled_partition,
)
from xic_extractor.execution.workers import WorkerAdmissionPool


@dataclass(frozen=True)
class MockPayload:
    child_outputs: tuple
    method_assessments: tuple = ()
    excluded_candidates: tuple = ()
    label: str = "partition"


@dataclass(frozen=True)
class CustomPayload:
    custom_items: tuple
    label: str = "custom"


@dataclass(frozen=True)
class SharedProcessTask:
    owner: object
    value: int


@dataclass(frozen=True)
class SharedProcessResult:
    owner: object
    value: int
    worker_pid: int


def _execute_shared_process_task(task: SharedProcessTask) -> SharedProcessResult:
    return SharedProcessResult(
        task.owner,
        task.value * 10,
        os.getpid(),
    )


def test_streamed_result_store_individually_addressable_fields(
    tmp_path: Path,
) -> None:
    store = StreamedResultStore(
        tmp_path / "spool",
        (),
        individually_addressable_fields=frozenset({"custom_items"}),
    )
    payload = CustomPayload(custom_items=("item_0", "item_1", "item_2"))
    store.append("p-0", payload)
    store.seal()

    selected = store.read_selected(0, "custom_items", (2, 0))
    assert selected == ("item_2", "item_0")

    with pytest.raises(
        ValueError, match="field does not have individually addressable results"
    ):
        store.read_selected(0, "label", (0,))


class MockAdapter:
    """Counts the children its stages stored."""

    def get_shared_objects(self) -> tuple[object, ...]:
        return ()

    def finalize_application(self, store: StreamedResultStore) -> int:
        return len(store.sequence("child_outputs"))

    def build_workflow_result(
        self, application_result: int, store: StreamedResultStore
    ) -> tuple[int, tuple[object, ...]]:
        return application_result, tuple(store.sequence("child_outputs"))


def _partitions(count: int) -> tuple[WorkPartition[int], ...]:
    return tuple(
        WorkPartition(index=index, partition_key=f"partition-{index}", payload=index)
        for index in range(count)
    )


def _partition_stage(
    pool, partitions, worker, *, reported=None, task=lambda partition: partition.payload
) -> PipelineStage:
    """Run ``worker`` on every partition and store what each returns."""

    def run(store, check_cancellation) -> None:
        run_partitions(
            partitions,
            worker,
            pool=pool,
            stop=StopRequest(store.directory / "stop"),
            task=task,
            adopt=lambda partition, child: store.append(
                partition.partition_key, MockPayload(child_outputs=(child,))
            ),
            report=(lambda _done: None) if reported is None else reported.append,
            check_cancellation=check_cancellation,
        )

    return PipelineStage("partitions", run)


def _execute(tmp_path: Path, stages, *, adapter=None, close_workers=lambda: None, **kw):
    """Run the stages; whatever ends them, no spool is left unless they succeed."""
    output_dir = tmp_path / "output"
    try:
        return execute_partition_pipeline(
            adapter or MockAdapter(),
            stages=stages,
            output_dir=output_dir,
            partition_count=2,
            close_workers=close_workers,
            **kw,
        )
    except BaseException:
        assert not list(output_dir.glob(".partition_spool-*"))
        raise


def _store_one(store, _check_cancellation) -> None:
    store.append("only", MockPayload(child_outputs=("child",)))


def test_workers_close_before_the_batch_is_acknowledged(tmp_path: Path) -> None:
    closed: list[bool] = []
    adapter = MockAdapter()
    build = adapter.build_workflow_result

    def build_after_closure(application_result, store):
        assert closed == [True]
        return build(application_result, store)

    adapter.build_workflow_result = build_after_closure
    result = _execute(
        tmp_path,
        (PipelineStage("only", _store_one),),
        adapter=adapter,
        close_workers=lambda: closed.append(True),
    )

    assert result == (1, ("child",))
    assert closed == [True]


@pytest.mark.parametrize("stage_fails", [False, True])
def test_a_failure_to_close_the_workers_ends_the_batch(
    tmp_path: Path, stage_fails: bool
) -> None:
    """It is the batch's error, unless a stage failed first."""

    def stage(store, check_cancellation) -> None:
        if stage_fails:
            raise ValueError("stage failed")
        _store_one(store, check_cancellation)

    def close_workers() -> None:
        raise OSError("process pool shutdown failed")

    with pytest.raises(RuntimeError, match="before batch publication") as raised:
        _execute(tmp_path, (PipelineStage("only", stage),), close_workers=close_workers)

    cause = raised.value.__cause__
    if stage_fails:
        assert isinstance(cause, ValueError)
        assert any("shutdown failed" in note for note in cause.__notes__)
    else:
        assert isinstance(cause, OSError)


def test_an_interrupt_removes_the_spool(tmp_path: Path) -> None:
    """Ctrl+C, or a script exiting at a stage barrier, leaves no spool behind."""
    adapter = MockAdapter()

    def interrupt(_store):
        raise KeyboardInterrupt

    adapter.finalize_application = interrupt
    with pytest.raises(KeyboardInterrupt):
        _execute(tmp_path, (PipelineStage("only", _store_one),), adapter=adapter)


def test_a_stage_starts_once_the_one_before_it_has_stored_everything(
    tmp_path: Path,
) -> None:
    measured: list[str] = []
    events: list[dict[str, Any]] = []

    @contextmanager
    def measure(name: str):
        measured.append(name)
        yield

    def second(store, _check_cancellation) -> None:
        assert [store.read(index).child_outputs for index in range(4)] == [
            (f"child-{index}",) for index in range(4)
        ]

    with WorkerAdmissionPool(max_workers=2, backend="thread") as pool:
        result = _execute(
            tmp_path,
            (
                _partition_stage(
                    pool, _partitions(4), lambda index, _stop: f"child-{index}"
                ),
                PipelineStage("second", second),
            ),
            progress_callback=events.append,
            measure=measure,
        )

    assert result == (4, tuple(f"child-{index}" for index in range(4)))
    assert measured == ["partitions", "second", "global_closure"]
    assert [event["stage"] for event in events] == ["global_closure", "batch_completed"]


@pytest.mark.parametrize("cancel", [False, True])
def test_a_failed_or_cancelled_stage_prevents_the_next(
    tmp_path: Path, cancel: bool
) -> None:
    cancelled = threading.Event()

    def first(_store, _check_cancellation) -> None:
        if cancel:
            cancelled.set()
        else:
            raise ValueError("invalid handoff")

    def second(_store, _check_cancellation) -> None:
        pytest.fail("the next stage must not start")

    with pytest.raises(
        InterruptedError if cancel else RuntimeError,
        match="cancelled" if cancel else "invalid handoff",
    ):
        _execute(
            tmp_path,
            (PipelineStage("first", first), PipelineStage("second", second)),
            should_cancel=cancelled.is_set,
        )


def test_an_interruption_nobody_requested_is_a_failure(tmp_path: Path) -> None:
    def stage(_store, _check_cancellation) -> None:
        raise InterruptedError("a signal reached the read")

    with pytest.raises(RuntimeError, match="a signal reached the read"):
        _execute(tmp_path, (PipelineStage("only", stage),), should_cancel=lambda: False)


def test_cancellation_during_closure_withholds_a_completed_batch(
    tmp_path: Path,
) -> None:
    events: list[dict[str, Any]] = []

    with pytest.raises(InterruptedError, match="cancelled"):
        _execute(
            tmp_path,
            (PipelineStage("only", _store_one),),
            progress_callback=events.append,
            should_cancel=lambda: bool(events),
        )

    assert [event["stage"] for event in events] == ["global_closure"]


def test_partitions_run_together_and_are_adopted_in_order(tmp_path: Path) -> None:
    both_running = threading.Barrier(2, timeout=5)
    second_finished = threading.Event()
    reported: list[int] = []

    def worker(index: int, _stop) -> str:
        if index < 2:
            both_running.wait()
        if index == 0:
            assert second_finished.wait(5)
        elif index == 2:
            second_finished.set()
        return f"child-{index}"

    with WorkerAdmissionPool(max_workers=2, backend="thread") as pool:
        _, children = _execute(
            tmp_path,
            (_partition_stage(pool, _partitions(4), worker, reported=reported),),
        )

    assert children == tuple(f"child-{index}" for index in range(4))
    assert reported == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("cancel", [False, True])
def test_a_failed_partition_or_a_cancellation_stops_the_running_ones(
    tmp_path: Path, cancel: bool
) -> None:
    """The error that ended the batch is the first one, not its siblings' stop."""
    both_running = threading.Barrier(2, timeout=5)
    cancelled = threading.Event()
    stopped: list[int] = []

    def worker(index: int, should_stop) -> str:
        both_running.wait()
        if index == 0:
            if not cancel:
                raise OSError("injected partition failure")
            cancelled.set()
        deadline = time.perf_counter() + 5
        while not should_stop():
            assert time.perf_counter() < deadline, "the stop never arrived"
            time.sleep(0.005)
        stopped.append(index)
        raise InterruptedError("execution cancelled")

    with (
        WorkerAdmissionPool(max_workers=2, backend="thread") as pool,
        pytest.raises(
            InterruptedError if cancel else RuntimeError,
            match="cancelled" if cancel else "injected partition failure",
        ),
    ):
        _execute(
            tmp_path,
            (_partition_stage(pool, _partitions(4), worker),),
            should_cancel=cancelled.is_set,
        )

    assert sorted(stopped) == ([0, 1] if cancel else [1])


def test_a_partition_that_cannot_be_prepared_stops_the_running_ones(
    tmp_path: Path,
) -> None:
    running = threading.Event()
    stopped = threading.Event()

    def task(partition: WorkPartition[int]) -> int:
        if partition.index == 1:
            assert running.wait(5)
            raise OSError("injected preparation failure")
        return partition.index

    def worker(_index: int, should_stop) -> str:
        running.set()
        deadline = time.perf_counter() + 5
        while not should_stop():
            assert time.perf_counter() < deadline, "the stop never arrived"
            time.sleep(0.005)
        stopped.set()
        raise InterruptedError("execution cancelled")

    with (
        WorkerAdmissionPool(max_workers=2, backend="thread") as pool,
        pytest.raises(RuntimeError, match="injected preparation failure"),
    ):
        _execute(tmp_path, (_partition_stage(pool, _partitions(3), worker, task=task),))

    assert stopped.is_set()


def test_a_single_worker_asks_the_caller_whether_to_stop(tmp_path: Path) -> None:
    """It runs on the caller's thread, where nothing else could issue the stop."""
    cancelled = threading.Event()

    def worker(_index: int, should_stop) -> str:
        assert not should_stop()
        cancelled.set()
        assert should_stop()
        raise InterruptedError("execution cancelled")

    with (
        WorkerAdmissionPool(max_workers=1, backend="thread") as pool,
        pytest.raises(InterruptedError, match="cancelled"),
    ):
        _execute(
            tmp_path,
            (_partition_stage(pool, _partitions(2), worker),),
            should_cancel=cancelled.is_set,
        )


def test_a_partition_that_cannot_be_adopted_fails_the_batch(tmp_path: Path) -> None:
    def refuse(store, check_cancellation) -> None:
        def adopt(partition, _child) -> None:
            raise OSError(f"cannot store {partition.partition_key}")

        run_partitions(
            _partitions(2),
            lambda index, _stop: index,
            pool=pool,
            stop=StopRequest(store.directory / "stop"),
            task=lambda partition: partition.payload,
            adopt=adopt,
            report=lambda _done: None,
            check_cancellation=check_cancellation,
        )

    with (
        WorkerAdmissionPool(max_workers=2, backend="thread") as pool,
        pytest.raises(RuntimeError, match="cannot store partition-0"),
    ):
        _execute(tmp_path, (PipelineStage("only", refuse),))


def test_worker_admission_pool_thread_single_worker_inline() -> None:
    pool = WorkerAdmissionPool(max_workers=1, backend="thread")
    items = [1, 2, 3, 4]
    results: list[tuple[int, int, int, int]] = []

    coordinator_thread = threading.get_ident()
    execution_threads: list[int] = []

    def work(val: int) -> int:
        execution_threads.append(threading.get_ident())
        return val * 10

    def on_comp(comp: int, tot: int, item: int, res: int) -> None:
        results.append((comp, tot, item, res))

    with pool:
        pool.run_windowed(items, work, on_completed=on_comp)

    assert results == [(1, 4, 1, 10), (2, 4, 2, 20), (3, 4, 3, 30), (4, 4, 4, 40)]
    assert all(t == coordinator_thread for t in execution_threads)


def test_worker_admission_pool_process_shares_owner_once_and_restores_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xic_extractor.execution import workers

    created = []
    process_executor = workers.ProcessPoolExecutor

    initargs: list[tuple[object, ...]] = []

    def create_executor(**kwargs):
        executor = process_executor(**kwargs)
        created.append(executor)
        initargs.append(kwargs["initargs"])
        return executor

    monkeypatch.setattr(workers, "ProcessPoolExecutor", create_executor)
    owner = {"global_request": "x" * 1_000_000}
    first_results: list[SharedProcessResult] = []
    second_results: list[SharedProcessResult] = []
    pool = WorkerAdmissionPool(
        max_workers=2,
        backend="process",
        shared_objects=(owner,),
    )

    with pool:
        pool.run_windowed(
            (1, 2),
            _execute_shared_process_task,
            task_arg_fn=lambda value: SharedProcessTask(owner, value),
            on_completed=lambda _c, _t, _item, result: first_results.append(result),
        )
        pool.run_windowed(
            (3, 4),
            _execute_shared_process_task,
            task_arg_fn=lambda value: SharedProcessTask(owner, value),
            on_completed=lambda _c, _t, _item, result: second_results.append(result),
        )

    results = (*first_results, *second_results)
    assert sorted(result.value for result in first_results) == [10, 20]
    assert sorted(result.value for result in second_results) == [30, 40]
    assert all(result.owner is owner for result in results)
    assert len(created) == 1
    assert 1 <= len({result.worker_pid for result in results}) <= 2
    assert all(result.worker_pid != os.getpid() for result in results)
    assert len(pickle.dumps(initargs[0])) < 4096


def test_worker_admission_pool_thread_multi_worker_bounded() -> None:
    pool = WorkerAdmissionPool(
        max_workers=3,
        backend="thread",
        thread_name_prefix="test-worker",
    )
    items = list(range(10))
    results: list[int] = []
    lock = threading.Lock()
    active_count = 0
    max_concurrent = 0

    def work(val: int) -> int:
        nonlocal active_count, max_concurrent
        with lock:
            active_count += 1
            if active_count > max_concurrent:
                max_concurrent = active_count
        time.sleep(0.01)
        with lock:
            active_count -= 1
        return val * 2

    def on_comp(comp: int, tot: int, item: int, res: int) -> None:
        with lock:
            results.append(res)

    with pool:
        pool.run_windowed(items, work, on_completed=on_comp)

    assert len(results) == 10
    assert sorted(results) == [x * 2 for x in range(10)]
    assert max_concurrent <= 3


def test_worker_admission_pool_concurrent_batches_share_one_executor_and_budget(
    monkeypatch,
) -> None:
    import xic_extractor.execution.workers as owner

    active_count = 0
    max_active = 0
    active_lock = threading.Lock()
    overlap_requested = False
    four_started = threading.Event()
    release_work = threading.Event()

    def budget_task(task: SharedProcessTask) -> SharedProcessResult:
        nonlocal active_count, max_active
        with active_lock:
            active_count += 1
            max_active = max(max_active, active_count)
            if overlap_requested and active_count == 4:
                four_started.set()
        try:
            if overlap_requested and not release_work.wait(5):
                raise AssertionError("timed out releasing overlapping work")
            return SharedProcessResult(task.owner, task.value, os.getpid())
        finally:
            with active_lock:
                active_count -= 1

    created = []
    original_executor = owner.ThreadPoolExecutor

    class RecordingExecutor(WorkerlessPool):
        def __init__(
            self,
            *,
            max_workers: int,
            mp_context: object,
            initializer: object,
            initargs: tuple[object, ...],
        ) -> None:
            self.max_workers = max_workers
            self.mp_context = mp_context
            with creation_gate_lock:
                first_constructor = not creation_gate_used[0]
                if first_constructor:
                    creation_gate_used[0] = True
            self._executor = original_executor(max_workers=max_workers)
            created.append(self)
            if first_constructor:
                creation_started.set()
                if not release_creation.wait(5):
                    raise AssertionError("timed out releasing executor construction")
            if initializer is not None:
                initializer(*initargs)

        def submit(self, *args: object, **kwargs: object):
            return self._executor.submit(*args, **kwargs)

        def kill_workers(self) -> None:
            self._executor.shutdown()

    monkeypatch.setattr(owner, "ProcessPoolExecutor", RecordingExecutor)
    creation_gate_lock = threading.Lock()
    creation_gate_used = [False]
    creation_started = threading.Event()
    release_creation = threading.Event()
    shared_owner = object()
    cold_pool = WorkerAdmissionPool(
        max_workers=4,
        backend="process",
        shared_objects=(shared_owner,),
    )
    cold_barrier = threading.Barrier(2)
    cold_errors: list[BaseException] = []
    cold_results: list[SharedProcessResult] = []

    def run_cold_batch() -> None:
        try:
            cold_barrier.wait(timeout=5)
            cold_pool.run_windowed(
                (0, 1),
                budget_task,
                task_arg_fn=lambda value: SharedProcessTask(shared_owner, value),
                on_completed=lambda _c, _t, _item, result: cold_results.append(result),
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            cold_errors.append(exc)

    cold_threads = [threading.Thread(target=run_cold_batch) for _ in range(2)]
    for thread in cold_threads:
        thread.start()
    assert creation_started.wait(5)
    release_creation.set()
    for thread in cold_threads:
        thread.join(timeout=10)
    cold_pool.shutdown()
    assert not cold_errors
    assert all(not thread.is_alive() for thread in cold_threads)
    assert len(created) == 1
    assert len(cold_results) == 4

    created.clear()
    active_count = max_active = 0
    pool = WorkerAdmissionPool(
        max_workers=4,
        backend="process",
        shared_objects=(shared_owner,),
    )
    barrier = threading.Barrier(2)
    results: list[SharedProcessResult] = []
    errors: list[BaseException] = []

    def run_batch(_name: str) -> None:
        try:
            barrier.wait(timeout=5)
            pool.run_windowed(
                tuple(range(4)),
                budget_task,
                task_arg_fn=lambda value: SharedProcessTask(shared_owner, value),
                on_completed=lambda _c, _t, _item, result: results.append(result),
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    pool.run_windowed(
        (0,),
        budget_task,
        task_arg_fn=lambda value: SharedProcessTask(shared_owner, value),
        on_completed=lambda _c, _t, _item, result: results.append(result),
    )
    overlap_requested = True
    threads = [threading.Thread(target=run_batch, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    try:
        assert four_started.wait(5), "four workers did not enter the shared pool"
    finally:
        release_work.set()
        for thread in threads:
            thread.join(timeout=10)
        pool.shutdown()

    assert not errors
    assert all(not thread.is_alive() for thread in threads)
    assert len(created) == 1
    assert created[0].max_workers == 4
    assert max_active == 4
    assert len(results) == 9
    assert all(result.owner is shared_owner for result in results)


def test_worker_admission_pool_task_arg_fn() -> None:
    pool = WorkerAdmissionPool(max_workers=2, backend="thread")
    items = [1, 2, 3, 4, 5]
    completed_events: list[tuple[int, int, Any]] = []

    def work(val: str) -> str:
        return f"done-{val}"

    with pool:
        pool.run_windowed(
            items,
            work,
            task_arg_fn=lambda x: str(x * 10),
            on_completed=(
                lambda c, t, item, res: completed_events.append((c, item, res))
            ),
        )

    assert len(completed_events) == 5
    assert sorted((item, res) for _, item, res in completed_events) == [
        (item, f"done-{item * 10}") for item in items
    ]


def test_worker_admission_pool_cancellation() -> None:
    pool = WorkerAdmissionPool(max_workers=2, backend="thread")
    items = list(range(20))
    processed: list[int] = []
    lock = threading.Lock()
    cancelled = False

    def check_cancel() -> bool:
        return cancelled

    def work(val: int) -> int:
        nonlocal cancelled
        time.sleep(0.02)
        with lock:
            processed.append(val)
            if len(processed) >= 2:
                cancelled = True
        return val

    with pool:
        pool.run_windowed(items, work, should_cancel=check_cancel)

    assert isinstance(pool.first_error, InterruptedError)
    assert len(processed) < 20


def test_worker_admission_pool_stop_on_error() -> None:
    pool = WorkerAdmissionPool(max_workers=2, backend="thread")
    items = list(range(10))
    errors: list[Exception] = []

    def work(val: int) -> int:
        if val == 3:
            raise ValueError(f"failure at {val}")
        time.sleep(0.01)
        return val

    with pool:
        pool.run_windowed(
            items,
            work,
            on_error=errors.append,
            stop_on_error=True,
        )

    assert isinstance(pool.first_error, ValueError)
    assert len(errors) >= 1


def _spool_with_owner(task: tuple[Path, object, tuple[object, ...]]):
    directory, owner, shared_owners = task
    payload = MockPayload(
        child_outputs=(), method_assessments=(owner, "b"), label="remote"
    )
    return write_spooled_partition(directory, payload, shared_owners)


def test_partition_written_by_another_process_is_adopted_identically(
    tmp_path: Path,
) -> None:
    """A worker process writes the partition beside the spool from its task; the
    store adopts it into its next slot, restores the shared owner by reference,
    and holds the bytes its own write would have."""
    owner = {"plan": "shared"}
    owners = (owner,)
    store = StreamedResultStore(tmp_path / "spool", owners)
    store.append("partition-local-first", MockPayload(child_outputs=(), label="first"))
    with WorkerAdmissionPool(
        max_workers=1, backend="process", shared_objects=(owners, *owners)
    ) as pool:
        (written,) = pool.map_windowed(
            ((store.directory, owner, owners),),
            _spool_with_owner,
            task_arg_fn=lambda task: task,
        )
    sealed = store.adopt_written("partition-remote", written)

    assert sealed.index == 1
    assert not written.path.exists()
    restored = store.read(1)
    assert restored.label == "remote"
    assert restored.method_assessments == (owner, "b")
    assert restored.method_assessments[0] is owner

    local = StreamedResultStore(tmp_path / "local", (owner,))
    local.append("partition-local-first", MockPayload(child_outputs=(), label="first"))
    local.append(
        "partition-local",
        MockPayload(child_outputs=(), method_assessments=(owner, "b"), label="remote"),
    )
    assert (tmp_path / "local" / "00000001.pickle").read_bytes() == (
        store.partition_path(1).read_bytes()
    )
