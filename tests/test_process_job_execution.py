import atexit
import multiprocessing
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing.context import SpawnContext, SpawnProcess
from pathlib import Path
from typing import Any

import pytest

from tests.executor_fakes import WorkerlessPool
from xic_extractor.execution.workers import (
    WorkerAdmissionPool,
    execute_process_jobs,
)


def test_cancellation_before_dispatch_does_not_create_workers() -> None:
    def forbidden_executor(**kwargs):
        raise AssertionError("cancelled batch must not create an executor")

    report = execute_process_jobs(
        (0, 1, 2),
        worker=lambda job: job,
        error_factory=lambda job, exc: exc,
        is_terminal_failure=lambda result: isinstance(result, Exception),
        max_workers=2,
        executor_factory=forbidden_executor,
        should_cancel=lambda: True,
    )

    assert report.cancellation_requested
    assert report.first_failure is None


def _finish_or_hold_file(job: tuple[int, Path]) -> int:
    """Job 0 finishes; the others hold a file open, which Windows will not delete."""
    index, folder = job
    if index == 0:
        return 10
    with (folder / f"{index}.held").open("wb"):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            time.sleep(0.05)
    (folder / f"{index}.finished").touch()
    return index


def test_cancellation_ends_running_workers_and_frees_their_files(
    tmp_path: Path,
) -> None:
    def both_running() -> bool:
        return all((tmp_path / f"{index}.held").exists() for index in (1, 2))

    report = execute_process_jobs(
        tuple((index, tmp_path) for index in range(4)),
        worker=_finish_or_hold_file,
        error_factory=lambda job, exc: exc,
        is_terminal_failure=lambda result: isinstance(result, Exception),
        max_workers=2,
        should_cancel=both_running,
    )

    assert report.cancellation_requested
    assert report.first_failure is None
    assert report.observed_results == report.completed_results == (10,)
    for index in (1, 2):
        (tmp_path / f"{index}.held").unlink()
    assert not list(tmp_path.iterdir())


def _fail_beside_held_file(job: tuple[int, Path]) -> int:
    """Job 1 raises once job 2 holds its file."""
    index, folder = job
    if index == 2:
        return _finish_or_hold_file(job)
    while not (folder / "2.held").exists():
        time.sleep(0.01)
    raise RuntimeError("owner boom")


def test_stop_after_a_failure_ends_workers_and_keeps_the_failure(
    tmp_path: Path,
) -> None:
    observed: list[object] = []
    report = execute_process_jobs(
        ((1, tmp_path), (2, tmp_path)),
        worker=_fail_beside_held_file,
        error_factory=lambda job, exc: str(exc),
        is_terminal_failure=lambda result: isinstance(result, str),
        max_workers=2,
        progress_callback=observed.append,
        should_cancel=lambda: bool(observed),
    )

    assert report.cancellation_requested
    assert report.first_failure == "owner boom"
    assert report.observed_results == ("owner boom",)
    (tmp_path / "2.held").unlink()
    assert not list(tmp_path.iterdir())


def _leave_mark_on_normal_exit(mark: Path) -> int:
    """Stands in for a runtime whose unloading at exit takes seconds."""
    atexit.register(mark.touch)
    return 10


def _run_in_batch(mark: Path) -> object:
    return execute_process_jobs(
        (mark,),
        worker=_leave_mark_on_normal_exit,
        error_factory=lambda job, exc: exc,
        is_terminal_failure=lambda result: isinstance(result, Exception),
        max_workers=1,
    ).completed_results


def _run_in_admission_pool(mark: Path) -> object:
    with WorkerAdmissionPool(max_workers=1, backend="process") as pool:
        return tuple(
            pool.map_windowed(
                (mark,), _leave_mark_on_normal_exit, task_arg_fn=lambda item: item
            )
        )


@pytest.mark.parametrize("run", [_run_in_batch, _run_in_admission_pool])
def test_finished_workers_are_ended_without_their_exit_work(
    tmp_path: Path, run
) -> None:
    mark = tmp_path / "exited"
    threads = threading.active_count()
    assert run(mark) == (10,)
    assert not multiprocessing.active_children()
    assert threading.active_count() == threads
    assert not mark.exists()


class _SlowToUnpickle:
    def __reduce__(self) -> tuple[object, tuple[float]]:
        return time.sleep, (10,)


class _LastWorkerStartsLate(SpawnProcess):
    """The third worker is killed before it takes the pipe handles made for it."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self._identity[-1] % 3 == 0:
            self.__dict__ = {"first": _SlowToUnpickle(), **self.__dict__}


class _LateContext(SpawnContext):
    Process = _LastWorkerStartsLate


def _large_result(_job: int) -> bytes:
    return bytes(60_000_000)


def _stop_while_results_arrive() -> None:
    for _ in range(4):
        arrived: list[object] = []
        execute_process_jobs(
            range(100),
            worker=_large_result,
            error_factory=lambda job, exc: exc,
            is_terminal_failure=lambda result: isinstance(result, Exception),
            max_workers=3,
            executor_factory=lambda max_workers, mp_context: ProcessPoolExecutor(
                max_workers, mp_context=_LateContext()
            ),
            progress_callback=arrived.append,
            should_cancel=lambda arrived=arrived: len(arrived) > 3,
        )


def test_stop_while_a_result_is_being_sent_lets_the_program_exit() -> None:
    script = (
        "from tests.test_process_job_execution import _stop_while_results_arrive\n"
        "if __name__ == '__main__': _stop_while_results_arrive()"
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60)


@dataclass(frozen=True)
class _Job:
    index: int


@dataclass(frozen=True)
class _Failure:
    index: int
    message: str


@dataclass(frozen=True)
class _DeliveryReceipt:
    ordinal: int
    value: int


def _spawn_worker(job: tuple[int, Path]) -> int:
    index, marker = job
    marker.write_text("started", encoding="utf-8")
    if index == 0:
        raise RuntimeError("owner boom")
    return index


class _ImmediateFailureExecutor(WorkerlessPool):
    def __init__(self, *args, **kwargs) -> None:
        self.futures: list[Future] = []
        self.kills = 0

    def submit(self, worker, job):
        future = Future()
        self.futures.append(future)
        if job.index == 0:
            future.set_result(_Failure(index=0, message="owner boom"))
        return future

    def kill_workers(self) -> None:
        self.kills += 1


def test_terminal_failure_cancels_pending_and_preserves_census() -> None:
    executor = _ImmediateFailureExecutor()

    report = execute_process_jobs(
        tuple(_Job(index=index) for index in range(5)),
        worker=lambda job: job,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=3,
        executor_factory=lambda **kwargs: executor,
    )

    assert report.first_failure == _Failure(index=0, message="owner boom")
    assert [future.cancelled() for future in executor.futures] == [False, True, True]
    assert report.completed_results == ()
    assert report.observed_results == (report.first_failure,)
    assert executor.kills == 1


def test_terminal_failure_returns_only_after_running_workers_release_inputs() -> None:
    """Callers may delete run-scoped files the moment a failure is reported."""

    class Executor:
        def __init__(self) -> None:
            self.futures: list[Future] = []
            self.shutdown_calls: list[tuple[bool, bool]] = []

        def submit(self, worker, job):
            future = Future()
            self.futures.append(future)
            if job.index == 0:
                future.set_result(_Failure(0, "owner boom"))
            else:
                future.set_running_or_notify_cancel()
            return future

        def shutdown(self, *, wait: bool, cancel_futures: bool = False) -> None:
            self.shutdown_calls.append((wait, cancel_futures))
            if wait:
                self.futures[1].set_result(10)

    executor = Executor()
    report = execute_process_jobs(
        tuple(_Job(index=index) for index in range(3)),
        worker=lambda job: job,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=2,
        executor_factory=lambda **kwargs: executor,
    )

    assert executor.shutdown_calls == [(True, True)]
    assert executor.futures[1].done()
    assert report.first_failure == _Failure(0, "owner boom")


def test_worker_failure_remains_failure_when_cancellation_is_requested() -> None:
    executor = _ImmediateFailureExecutor()
    report = execute_process_jobs(
        tuple(_Job(index=index) for index in range(4)),
        worker=lambda job: job,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=2,
        executor_factory=lambda **kwargs: executor,
        should_cancel=lambda: len(executor.futures) == 2,
    )
    assert report.cancellation_requested
    assert report.first_failure == _Failure(0, "owner boom")


def test_success_results_are_returned_in_input_order() -> None:
    class _ReverseCompletionExecutor(WorkerlessPool):
        def __init__(self, *args, **kwargs) -> None:
            self.kills = 0

        def submit(self, worker, job):
            future = Future()
            future.set_result(job.index * 10)
            return future

        def kill_workers(self) -> None:
            self.kills += 1

    executor = _ReverseCompletionExecutor()
    report = execute_process_jobs(
        (_Job(0), _Job(1), _Job(2)),
        worker=lambda job: job.index * 10,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=2,
        executor_factory=lambda **kwargs: executor,
    )

    assert report.first_failure is None
    assert report.completed_results == (0, 10, 20)
    assert report.observed_results == (0, 10, 20)
    assert executor.kills == 1


def test_success_delivery_replaces_payloads_with_input_order_receipts() -> None:
    class _ImmediateExecutor(WorkerlessPool):
        def __init__(self, *args, **kwargs) -> None:
            pass

        def submit(self, worker, job):
            future = Future()
            future.set_result(job.index * 10)
            return future

    delivered: list[tuple[int, int]] = []

    def deliver(ordinal: int, result: int) -> _DeliveryReceipt:
        delivered.append((ordinal, result))
        return _DeliveryReceipt(ordinal=ordinal, value=result)

    report = execute_process_jobs(
        (_Job(0), _Job(1), _Job(2)),
        worker=lambda job: job.index * 10,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=2,
        executor_factory=_ImmediateExecutor,
        success_result_delivery=deliver,
    )

    assert delivered == [(0, 0), (1, 10), (2, 20)]
    assert report.observed_results == (
        _DeliveryReceipt(0, 0),
        _DeliveryReceipt(1, 10),
        _DeliveryReceipt(2, 20),
    )
    assert report.completed_results == report.observed_results


def test_success_delivery_failure_becomes_late_terminal_failure() -> None:
    class _ImmediateExecutor(WorkerlessPool):
        def __init__(self, *args, **kwargs) -> None:
            pass

        def submit(self, worker, job):
            future = Future()
            future.set_result(job.index * 10)
            return future

    def deliver(ordinal: int, result: int) -> _DeliveryReceipt:
        if ordinal == 1:
            raise ValueError("transaction rejected")
        return _DeliveryReceipt(ordinal=ordinal, value=result)

    report = execute_process_jobs(
        (_Job(0), _Job(1), _Job(2), _Job(3)),
        worker=lambda job: job.index * 10,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=2,
        executor_factory=_ImmediateExecutor,
        success_result_delivery=deliver,
    )

    assert report.first_failure == _Failure(1, "transaction rejected")
    assert report.observed_results == (
        _DeliveryReceipt(0, 0),
        _Failure(1, "transaction rejected"),
    )


def test_completed_work_is_preserved_when_failure_arrives_in_same_wait_batch() -> None:
    class _MixedExecutor(WorkerlessPool):
        def __init__(self, *args, **kwargs) -> None:
            pass

        def submit(self, worker, job):
            future = Future()
            if job.index == 0:
                future.set_result(_Failure(0, "owner boom"))
            else:
                future.set_result(job.index * 10)
            return future

    report = execute_process_jobs(
        (_Job(0), _Job(1), _Job(2)),
        worker=lambda job: job.index * 10,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=3,
        executor_factory=_MixedExecutor,
    )

    assert report.first_failure == _Failure(0, "owner boom")
    assert report.completed_results == (10, 20)
    assert report.observed_results == (_Failure(0, "owner boom"), 10, 20)


def test_same_batch_terminal_failures_are_all_preserved() -> None:
    class _MultipleFailureExecutor(WorkerlessPool):
        def __init__(self, *args, **kwargs) -> None:
            pass

        def submit(self, worker, job):
            future = Future()
            if job.index < 2:
                future.set_result(_Failure(job.index, f"owner boom {job.index}"))
            else:
                future.set_result(job.index * 10)
            return future

    progress: list[object] = []
    report = execute_process_jobs(
        (_Job(0), _Job(1), _Job(2)),
        worker=lambda job: job.index * 10,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=3,
        executor_factory=_MultipleFailureExecutor,
        progress_callback=progress.append,
    )

    assert report.first_failure == _Failure(0, "owner boom 0")
    assert report.observed_results == (
        _Failure(0, "owner boom 0"),
        _Failure(1, "owner boom 1"),
        20,
    )
    assert report.completed_results == (20,)
    assert progress == list(report.observed_results)


def test_future_finishing_during_cancellation_is_observed() -> None:
    class _FinishesBeforeCancellationFuture(Future):
        def cancel(self) -> bool:
            self.set_result(10)
            return False

    class _CancellationRaceExecutor(WorkerlessPool):
        def __init__(self, *args, **kwargs) -> None:
            pass

        def submit(self, worker, job):
            if job.index == 0:
                future = Future()
                future.set_result(_Failure(0, "owner boom"))
                return future
            return _FinishesBeforeCancellationFuture()

    report = execute_process_jobs(
        (_Job(0), _Job(1), _Job(2)),
        worker=lambda job: job.index * 10,
        error_factory=lambda job, exc: _Failure(job.index, str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=2,
        executor_factory=_CancellationRaceExecutor,
    )

    assert report.first_failure == _Failure(0, "owner boom")
    assert report.observed_results == (_Failure(0, "owner boom"), 10)
    assert report.completed_results == (10,)


def test_spawn_failure_leaves_unsubmitted_jobs_unexecuted(tmp_path: Path) -> None:
    report = execute_process_jobs(
        tuple((index, tmp_path / f"{index}.started") for index in range(3)),
        worker=_spawn_worker,
        error_factory=lambda job, exc: _Failure(job[0], str(exc)),
        is_terminal_failure=lambda result: isinstance(result, _Failure),
        max_workers=1,
    )
    assert report.first_failure == _Failure(0, "owner boom")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["0.started"]


@pytest.mark.parametrize(("chosen", "in_worker"), [(None, "1"), ("3", "3")])
def test_workers_keep_openblas_to_one_thread_unless_the_user_chose(
    monkeypatch, chosen, in_worker
) -> None:
    name = "OPENBLAS_NUM_THREADS"
    monkeypatch.delenv(name, raising=False)
    if chosen is not None:
        monkeypatch.setenv(name, chosen)
    report = execute_process_jobs(
        (name,),
        worker=os.getenv,
        error_factory=lambda job, exc: exc,
        is_terminal_failure=lambda result: isinstance(result, Exception),
        max_workers=1,
    )
    assert report.completed_results == (in_worker,)
    assert os.environ.get(name) == chosen
