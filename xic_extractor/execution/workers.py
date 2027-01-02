"""The only place that opens thread or process pools.

WorkerAdmissionPool retains its pool until close; execute_process_jobs creates
and drains a separate executor for each call; iter_thread_results reads in
input order. Callers size them from the run's ExecutionProfile.
"""

from __future__ import annotations

import gc
import os
import sys
import threading
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Sequence,
)
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from dataclasses import dataclass
from multiprocessing import shared_memory
from multiprocessing.context import BaseContext, SpawnContext, SpawnProcess
from typing import (
    Any,
    cast,
)

from xic_extractor.execution._serialization import (
    owner_pickle_dumps,
    owner_pickle_loads,
)

_PROCESS_SHARED_OBJECTS: tuple[object, ...] = ()
_BLAS_THREADS = "OPENBLAS_NUM_THREADS"
_SPAWN_ENVIRONMENT = threading.Lock()


class _WorkerProcess(SpawnProcess):
    """A pool worker whose OpenBLAS keeps to the one CPU its budget grants.

    OpenBLAS reserves memory for every thread while NumPy loads, before a pool
    initializer runs, so the limit must be in the environment at creation.
    """

    def start(self) -> None:
        with _SPAWN_ENVIRONMENT:
            if _BLAS_THREADS in os.environ:
                super().start()
                return
            os.environ[_BLAS_THREADS] = "1"
            try:
                super().start()
            finally:
                del os.environ[_BLAS_THREADS]


class _WorkerContext(SpawnContext):
    Process = _WorkerProcess


def _initialize_owner_worker(
    bootstrap_name: str,
    bootstrap_size: int,
) -> None:
    global _PROCESS_SHARED_OBJECTS
    segment = shared_memory.SharedMemory(name=bootstrap_name, track=False)
    try:
        payload = bytes(cast(memoryview, segment.buf)[:bootstrap_size])
    finally:
        segment.close()
    _PROCESS_SHARED_OBJECTS = cast(tuple[object, ...], owner_pickle_loads(payload, ()))


def _execute_owner_task(
    worker_fn: Callable[..., object],
    request_payload: bytes,
) -> bytes:
    """Run one task with cycle collection paused.

    A task holds millions of objects that reference counting frees when it ends;
    collecting meanwhile walks them again and again and frees none. What cycles a
    task does leave are collected after it.
    """
    gc.disable()
    try:
        request = owner_pickle_loads(request_payload, _PROCESS_SHARED_OBJECTS)
        return owner_pickle_dumps(worker_fn(request), _PROCESS_SHARED_OBJECTS)
    finally:
        gc.enable()


def iter_thread_results[Item, Result](
    worker_fn: Callable[[Item], Result],
    items: Sequence[Item],
    *,
    max_workers: int,
) -> Generator[Result]:
    """Yield results in input order; closing early cancels unstarted items."""
    if max_workers < 2 or len(items) < 2:
        yield from map(worker_fn, items)
        return
    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as executor:
        futures = [executor.submit(worker_fn, item) for item in items]
        try:
            for future in futures:
                yield future.result()
        finally:
            for future in futures:
                future.cancel()


class WorkerAdmissionPool:
    """Manages worker concurrency budgets, admission windowing, and lifecycle."""

    def __init__(
        self,
        *,
        max_workers: int,
        backend: str,
        thread_name_prefix: str = "execution-worker",
        mp_context: BaseContext | None = None,
        shared_objects: tuple[object, ...] = (),
    ) -> None:
        self._max_workers = max_workers
        self._backend = backend
        self._thread_name_prefix = thread_name_prefix
        self._mp_context = mp_context
        self._shared_objects = shared_objects
        self._executor: ThreadPoolExecutor | ProcessPoolExecutor | None = None
        self._bootstrap_segment: shared_memory.SharedMemory | None = None
        self._executor_lock = threading.Lock()
        self._stopped = threading.Event()
        self._stop_lock = threading.Lock()
        self._first_error: Exception | None = None
        self._closed = False

    @property
    def max_workers(self) -> int:
        return self._max_workers

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def first_error(self) -> Exception | None:
        return self._first_error

    def stop(self, error: Exception) -> None:
        with self._stop_lock:
            if self._first_error is None:
                self._first_error = error
            self._stopped.set()

    def observe_cancellation(self, should_cancel: Callable[[], bool] | None) -> bool:
        if should_cancel is not None and should_cancel():
            self.stop(InterruptedError("execution cancelled"))
        return self._stopped.is_set()

    def _ensure_executor(
        self, capacity: int
    ) -> ThreadPoolExecutor | ProcessPoolExecutor | None:
        with self._executor_lock:
            if self._closed:
                raise RuntimeError("worker admission pool is closed")
            if self._executor is not None:
                return self._executor
            if self._backend == "process":
                if self._shared_objects:
                    bootstrap = owner_pickle_dumps(self._shared_objects, ())
                    segment = shared_memory.SharedMemory(
                        create=True, size=len(bootstrap)
                    )
                    cast(memoryview, segment.buf)[: len(bootstrap)] = bootstrap
                    self._bootstrap_segment = segment
                    self._executor = ProcessPoolExecutor(
                        max_workers=self._max_workers,
                        mp_context=self._mp_context or _WorkerContext(),
                        initializer=_initialize_owner_worker,
                        initargs=(segment.name, len(bootstrap)),
                    )
                else:
                    self._executor = ProcessPoolExecutor(
                        max_workers=self._max_workers,
                        mp_context=self._mp_context or _WorkerContext(),
                    )
            elif min(self._max_workers, capacity) > 1:
                self._executor = ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix=self._thread_name_prefix,
                )
            return self._executor

    def map_windowed[Item, Result](
        self,
        items: Sequence[Item],
        worker_fn: Callable[..., Result],
        *,
        task_arg_fn: Callable[[Item], object],
    ) -> list[Result]:
        """Every item's result in item order; the first error is raised here."""
        results: dict[int, Result] = {}
        self.run_windowed(
            range(len(items)),
            worker_fn,
            task_arg_fn=lambda index: task_arg_fn(items[index]),
            on_completed=lambda _done, _total, index, result: results.update(
                {index: result}
            ),
        )
        if self._first_error is not None:
            raise self._first_error
        return [results[index] for index in range(len(items))]

    def run_windowed[Item, Result](
        self,
        items: Sequence[Item],
        worker_fn: Callable[..., Result],
        *,
        task_arg_fn: Callable[[Item], object] | None = None,
        on_completed: Callable[[int, int, Item, Result], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        stop_on_error: bool = True,
    ) -> None:
        """Execute items using bounded windowed admission.

        ``on_error`` hears of a failed item, and of one that could not be
        prepared or submitted, before the items still running are awaited.
        """
        if not items:
            return
        if self.observe_cancellation(should_cancel):
            return

        executor = self._ensure_executor(len(items))
        total = len(items)
        completed = 0

        def failed(error: Exception) -> None:
            if on_error is not None:
                on_error(error)
            if stop_on_error:
                self.stop(error)

        if executor is None:
            for item in items:
                if self.observe_cancellation(should_cancel):
                    break
                try:
                    arg = task_arg_fn(item) if task_arg_fn is not None else item
                    res = worker_fn(arg)
                    completed += 1
                    if on_completed is not None:
                        on_completed(completed, total, item, res)
                except Exception as exc:
                    failed(exc)
                    if stop_on_error:
                        break
            return

        effective_workers = min(self._max_workers, total)
        shared_process = self._backend == "process" and bool(self._shared_objects)
        pending: dict[Future[Any], Item] = {}
        remaining = iter(items)

        def fill_window() -> None:
            while len(pending) < effective_workers and not self.observe_cancellation(
                should_cancel
            ):
                item = next(remaining, None)
                if item is None:
                    break
                arg = task_arg_fn(item) if task_arg_fn is not None else item
                if shared_process:
                    request_payload = owner_pickle_dumps(arg, self._shared_objects)
                    submitted = executor.submit(
                        _execute_owner_task,
                        worker_fn,
                        request_payload,
                    )
                else:
                    submitted = executor.submit(worker_fn, arg)
                pending[submitted] = item

        try:
            fill_window()
            while pending:
                self.observe_cancellation(should_cancel)
                done, _ = wait(
                    pending,
                    timeout=0.1,
                    return_when=FIRST_COMPLETED,
                )
                for future in done:
                    item = pending.pop(future)
                    try:
                        raw_result = future.result()
                        if shared_process:
                            raw_result = owner_pickle_loads(
                                raw_result, self._shared_objects
                            )
                        res = cast(Result, raw_result)
                        completed += 1
                        if on_completed is not None:
                            on_completed(completed, total, item, res)
                    except Exception as exc:
                        failed(exc)
                fill_window()
        except Exception as exc:
            failed(exc)
        finally:
            for future in pending:
                try:
                    future.result()
                except Exception:
                    pass

    def shutdown(self) -> None:
        with self._executor_lock:
            self._closed = True
            executor = self._executor
            self._executor = None
            segment = self._bootstrap_segment
            self._bootstrap_segment = None
        if isinstance(executor, ThreadPoolExecutor):
            executor.shutdown(wait=True)
        elif executor is not None:
            _kill_workers(executor)
        if segment is not None:
            segment.close()
            segment.unlink()

    def __enter__(self) -> WorkerAdmissionPool:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.shutdown()


@dataclass(frozen=True)
class ProcessJobExecutionReport:
    """Mechanical process results without inventing domain failure state."""

    observed_results: tuple[Any, ...]
    completed_results: tuple[Any, ...]
    first_failure: Any | None
    cancellation_requested: bool = False


def _kill_workers(executor: Any) -> None:
    """End every worker; return once the OS has closed the files they held.

    Workers whose results have all arrived are ended too: one that read a RAW
    would first unload the .NET runtime, seconds of CPU that free nothing more.

    ``kill_workers`` only signals them, then forgets them. A worker killed while
    sending a result leaves the executor's thread waiting for the rest, which
    would keep this process from exiting. Windows needs a message to end that wait:
    a worker killed before it took its pipe handles leaves copies of them open
    here, so the pipe never ends. Elsewhere the pipe ends once we close our writer,
    and sending could wait forever for a lock the killed worker held.

    That thread waits for the same processes. Elsewhere than Windows only one
    waiter learns that a process ended, so the workers count as ended for
    everyone only once the thread has finished too.
    """
    workers = tuple(executor._processes.values())
    manager = executor._executor_manager_thread
    results = executor._result_queue
    executor.kill_workers()
    for worker in workers:
        worker.join()
    if sys.platform != "win32":
        results._writer.close()
    elif results.empty():
        results.put(None)
    if manager is not None:
        manager.join()


def execute_process_jobs(
    jobs: Iterable[Any],
    *,
    worker: Callable[[Any], Any],
    error_factory: Callable[[Any, Exception], Any],
    is_terminal_failure: Callable[[Any], bool],
    max_workers: int,
    executor_factory: Callable[..., Any] | None = None,
    progress_callback: Callable[[Any], None] | None = None,
    success_result_delivery: Callable[[int, Any], Any] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ProcessJobExecutionReport:
    """Stop dispatch on failure or cancellation; cancellation ends running workers.

    A cancelled run's unfinished results are never used, so its workers are
    killed; a failed run lets them finish. Either way the call returns only after
    they stop, so callers may release run-scoped inputs.
    """

    pending_jobs = tuple(jobs)
    if max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    if not pending_jobs:
        return ProcessJobExecutionReport((), (), None)
    if should_cancel is not None and should_cancel():
        return ProcessJobExecutionReport((), (), None, cancellation_requested=True)

    worker_count = min(max_workers, len(pending_jobs))
    factory = executor_factory or ProcessPoolExecutor
    executor = factory(
        max_workers=worker_count,
        mp_context=_WorkerContext(),
    )
    future_to_ordinal: dict[Any, int] = {}
    results_by_ordinal: dict[int, Any] = {}
    completed_ordinals: set[int] = set()
    first_failure: Any | None = None
    next_job_ordinal = 0
    cancellation_requested = False

    def _observe_cancellation() -> bool:
        nonlocal cancellation_requested
        if not cancellation_requested and should_cancel is not None:
            cancellation_requested = should_cancel()
        return cancellation_requested

    def _record_result(ordinal: int, result: Any) -> None:
        nonlocal first_failure
        results_by_ordinal[ordinal] = result
        if is_terminal_failure(result):
            if first_failure is None:
                first_failure = result
        else:
            completed_ordinals.add(ordinal)
        if progress_callback is not None:
            progress_callback(result)

    def _record_finished_future(future: Any, ordinal: int) -> None:
        job = pending_jobs[ordinal]
        try:
            result = future.result()
        except Exception as exc:
            result = error_factory(job, exc)
        if success_result_delivery is not None and not is_terminal_failure(result):
            try:
                result = success_result_delivery(ordinal, result)
            except Exception as exc:
                result = error_factory(job, exc)
        _record_result(ordinal, result)

    def _submit_until_capacity() -> None:
        nonlocal next_job_ordinal
        while (
            first_failure is None
            and not _observe_cancellation()
            and len(future_to_ordinal) < worker_count
            and next_job_ordinal < len(pending_jobs)
        ):
            ordinal = next_job_ordinal
            next_job_ordinal += 1
            job = pending_jobs[ordinal]
            try:
                future = executor.submit(worker, job)
            except Exception as exc:
                _record_result(ordinal, error_factory(job, exc))
                return
            future_to_ordinal[future] = ordinal

    try:
        _submit_until_capacity()
        while future_to_ordinal and first_failure is None:
            if _observe_cancellation():
                break
            done, _not_done = wait(
                future_to_ordinal,
                timeout=0.1,
                return_when=FIRST_COMPLETED,
            )
            if not done:
                continue
            for future in sorted(done, key=future_to_ordinal.__getitem__):
                ordinal = future_to_ordinal.pop(future)
                if future.cancelled():
                    continue
                _record_finished_future(future, ordinal)
            if first_failure is None:
                _submit_until_capacity()

        for future, ordinal in future_to_ordinal.items():
            if not future.cancel() and future.done():
                _record_finished_future(future, ordinal)
    finally:
        if first_failure is not None:
            _observe_cancellation()
        if not cancellation_requested and any(
            not future.done() for future in future_to_ordinal
        ):
            executor.shutdown(wait=True, cancel_futures=True)
        else:
            _kill_workers(executor)

    ordered_observed = tuple(
        results_by_ordinal[ordinal] for ordinal in sorted(results_by_ordinal)
    )
    ordered_completed = tuple(
        results_by_ordinal[ordinal] for ordinal in sorted(completed_ordinals)
    )
    return ProcessJobExecutionReport(
        observed_results=ordered_observed,
        completed_results=ordered_completed,
        first_failure=first_failure,
        cancellation_requested=cancellation_requested,
    )
