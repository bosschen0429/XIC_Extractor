"""Run one batch's partitions through its stages, each partition whole on a worker."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import mkdtemp
from typing import Protocol

from xic_extractor.execution.result_store import StreamedResultStore
from xic_extractor.execution.workers import WorkerAdmissionPool


@dataclass(frozen=True, slots=True)
class WorkPartition[Payload]:
    index: int
    partition_key: str
    payload: Payload


@dataclass(frozen=True, slots=True)
class PipelineStage:
    """One step of the batch; it starts once the step before it has finished."""

    name: str
    run: Callable[[StreamedResultStore, Callable[[], None]], None]
    """Takes the store and a check that raises when cancellation was requested."""


class PartitionPipelineAdapter[Application, Result](Protocol):
    def get_shared_objects(self) -> tuple[object, ...]: ...

    def finalize_application(self, store: StreamedResultStore) -> Application: ...

    def build_workflow_result(
        self, application_result: Application, store: StreamedResultStore
    ) -> Result: ...


def execute_partition_pipeline[Application, Result](
    adapter: PartitionPipelineAdapter[Application, Result],
    *,
    stages: Sequence[PipelineStage],
    output_dir: Path,
    partition_count: int,
    close_workers: Callable[[], None],
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    measure: Callable[[str], AbstractContextManager[object]] = nullcontext,
) -> Result:
    """Execute finite stages; any failure or cancellation fails the batch.

    ``close_workers`` runs before the batch is acknowledged or its spool
    removed. ``measure`` opens a timing span around each stage, by its name,
    and around the closure that follows them.
    """
    cancelled = False

    def check_cancellation() -> None:
        nonlocal cancelled
        if cancelled or (should_cancel is not None and should_cancel()):
            cancelled = True
            raise InterruptedError("Partition pipeline execution cancelled")

    def progress(stage: str) -> None:
        if progress_callback is not None:
            progress_callback(
                {
                    "event": "partition_progress",
                    "stage": stage,
                    "completed": partition_count,
                    "total": partition_count,
                }
            )

    def run(store: StreamedResultStore) -> Application:
        for stage in stages:
            check_cancellation()
            with measure(stage.name):
                stage.run(store, check_cancellation)
        check_cancellation()
        store.seal()
        progress("global_closure")
        with measure("global_closure"):
            application = adapter.finalize_application(store)
        check_cancellation()
        return application

    output_dir.mkdir(parents=True, exist_ok=True)
    store = StreamedResultStore(
        Path(mkdtemp(prefix=".partition_spool-", dir=output_dir)),
        adapter.get_shared_objects(),
    )
    try:
        failure: Exception | None = None
        try:
            application_result = run(store)
        except Exception as error:
            failure = error
        try:
            close_workers()
        except Exception as error:
            if failure is None:
                failure = error
            else:
                failure.add_note(f"Closing the workers also failed: {error}")
        if failure is not None:
            if isinstance(failure, InterruptedError) and cancelled:
                raise failure
            raise RuntimeError(
                "Partition pipeline execution failed before batch publication: "
                f"{failure}"
            ) from failure
        progress("batch_completed")
        return adapter.build_workflow_result(application_result, store)
    except BaseException:
        store.cleanup()
        raise


@dataclass(frozen=True, slots=True)
class StopRequest:
    """A marker in the spool: the other workers' sign to stop a partition early."""

    marker: Path

    def raised(self) -> bool:
        return self.marker.exists()

    def issue(self) -> None:
        self.marker.touch()


def run_partitions[Payload, Task, Result](
    partitions: Sequence[WorkPartition[Payload]],
    worker: Callable[[Task, Callable[[], bool]], Result],
    *,
    pool: WorkerAdmissionPool,
    stop: StopRequest,
    task: Callable[[WorkPartition[Payload]], Task],
    adopt: Callable[[WorkPartition[Payload], Result], None],
    report: Callable[[int], None],
    check_cancellation: Callable[[], None],
) -> None:
    """Run ``worker`` on each partition whole; adopt the results in order.

    ``report`` takes the number of partitions adopted so far.

    ``worker`` takes its task and a check that tells it to stop. Cancellation
    or a failed partition raises that check in every worker. A thread worker
    also asks the caller itself: a single one runs on the caller's thread,
    where nothing else could issue the stop.
    """
    finished: dict[int, Result] = {}
    following = 0
    cancelled = threading.Event()

    def should_cancel() -> bool:
        if not cancelled.is_set():
            try:
                check_cancellation()
            except InterruptedError:
                cancelled.set()
                stop.issue()
        return cancelled.is_set()

    def completed(_done: int, _total: int, position: int, result: Result) -> None:
        nonlocal following
        finished[position] = result
        while following in finished:
            adopt(partitions[following], finished.pop(following))
            following += 1
            report(following)

    report(0)
    pool.run_windowed(
        range(len(partitions)),
        partial(
            _run_partition,
            worker,
            stop,
            None if pool.backend == "process" else should_cancel,
        ),
        task_arg_fn=lambda position: task(partitions[position]),
        on_completed=completed,
        on_error=lambda _position, _error: stop.issue(),
        should_cancel=should_cancel,
    )
    if pool.first_error is not None:
        raise pool.first_error


def _run_partition[Task, Result](
    worker: Callable[[Task, Callable[[], bool]], Result],
    stop: StopRequest,
    should_cancel: Callable[[], bool] | None,
    task: Task,
) -> Result:
    return worker(
        task,
        lambda: stop.raised() or (should_cancel is not None and should_cancel()),
    )
