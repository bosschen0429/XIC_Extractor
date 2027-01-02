"""Partition pipeline inputs, adapter protocol and scheduler."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import (
    Callable,
    Mapping,
    Sequence,
)
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, Literal, Protocol

from xic_extractor.execution.result_store import StreamedResultStore


@dataclass(frozen=True, slots=True)
class WorkPartition[Payload]:
    index: int
    partition_key: str
    payload: Payload


@dataclass(frozen=True, slots=True)
class PartitionPipelinePhase[Payload]:
    """An ordered partition batch with a barrier before admission.

    Phases divide the adapter's declared partitions into consecutive slices;
    partition indices and work/resource identities remain global to the attempt.
    """

    name: str
    partitions: Sequence[WorkPartition[Payload]]
    prepare_before: Callable[[StreamedResultStore, Callable[[], None]], None] | None = (
        None
    )


@dataclass(frozen=True, slots=True)
class PartitionAcquisitionOutput[Acquisition]:
    """One partition's acquisition; ``failure`` is set when any sample failed.

    An ``InterruptedError`` failure means the partition observed cancellation.
    """

    result: Acquisition
    failure: Exception | None = None


class PartitionPipelineAdapter[Payload, Acquisition, Application, Result](Protocol):
    def get_shared_objects(self) -> tuple[object, ...]: ...

    def execute_acquisition(
        self,
        partition: WorkPartition[Payload],
        *,
        should_cancel: Callable[[], bool] | None = None,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> PartitionAcquisitionOutput[Acquisition]: ...

    def execute_composition(
        self,
        partition: WorkPartition[Payload],
        acquisition_output: PartitionAcquisitionOutput[Acquisition],
        store: StreamedResultStore,
    ) -> None: ...

    def finalize_application(
        self,
        store: StreamedResultStore,
    ) -> Application: ...

    def build_workflow_result(
        self,
        application_result: Application,
        store: StreamedResultStore,
    ) -> Result: ...


def execute_partition_pipeline[Payload, Acquisition, Application, Result](
    adapter: PartitionPipelineAdapter[Payload, Acquisition, Application, Result],
    *,
    phases: tuple[PartitionPipelinePhase[Payload], ...],
    output_dir: Path,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    acquisition_workers: Literal[1, 2] = 1,
    acquisition_cleanup: Callable[[], None] | None = None,
    measure: Callable[[str], AbstractContextManager[object]] = nullcontext,
) -> Result:
    """Execute finite partitions; any failure or cancellation fails the batch.

    ``measure`` opens a timing span around each phase, by its name, and around
    the closure that follows them.
    """
    partitions = tuple(p for phase in phases for p in phase.partitions)
    cancelled = threading.Event()

    output_dir.mkdir(parents=True, exist_ok=True)
    store = StreamedResultStore(
        Path(mkdtemp(prefix=".partition_spool-", dir=output_dir)),
        adapter.get_shared_objects(),
    )

    def progress(stage: str, completed: int) -> None:
        if progress_callback is not None:
            progress_callback(
                {
                    "event": "partition_progress",
                    "stage": stage,
                    "completed": completed,
                    "total": len(partitions),
                }
            )

    try:
        try:
            application_result = _PartitionRun(
                adapter,
                store,
                partitions,
                cancelled=cancelled,
                should_cancel=should_cancel,
                progress=progress,
                progress_callback=progress_callback,
                acquisition_workers=acquisition_workers,
                measure=measure,
            ).run(phases)
        except Exception as failure:
            if acquisition_cleanup is not None:
                try:
                    acquisition_cleanup()
                except Exception as cleanup_error:
                    failure.add_note(
                        f"Acquisition cleanup also failed: {cleanup_error}"
                    )
            if isinstance(failure, InterruptedError) and (
                cancelled.is_set() or (should_cancel is not None and should_cancel())
            ):
                raise
            raise RuntimeError(
                "Partition pipeline execution failed before batch publication: "
                f"{failure}"
            ) from failure
        else:
            if acquisition_cleanup is not None:
                try:
                    acquisition_cleanup()
                except Exception as failure:
                    raise RuntimeError(
                        "Partition pipeline execution failed before batch publication: "
                        f"{failure}"
                    ) from failure
        progress("batch_completed", len(partitions))
        return adapter.build_workflow_result(application_result, store)
    except BaseException:
        store.cleanup()
        raise


class _PartitionRun[Payload, Acquisition, Application]:
    def __init__(
        self,
        adapter: PartitionPipelineAdapter[Payload, Acquisition, Application, object],
        store: StreamedResultStore,
        partitions: tuple[WorkPartition[Payload], ...],
        *,
        cancelled: threading.Event,
        should_cancel: Callable[[], bool] | None,
        progress: Callable[[str, int], None],
        progress_callback: Callable[[Mapping[str, object]], None] | None,
        acquisition_workers: int,
        measure: Callable[[str], AbstractContextManager[object]],
    ) -> None:
        self._adapter = adapter
        self._store = store
        self._cancelled = cancelled
        self._should_cancel = should_cancel
        self._progress = progress
        self._progress_callback = progress_callback
        self._acquisition_workers = acquisition_workers
        self._measure = measure
        self._thread_lock = threading.Lock()
        self._timeline_records: list[dict[str, Any]] = [
            {
                "partition_key": p.partition_key,
                "index": p.index,
                "acquire_start": None,
                "acquire_end": None,
                "compose_start": None,
                "compose_end": None,
                "status": "pending",
            }
            for p in partitions
        ]

    def run(
        self, pipeline_phases: tuple[PartitionPipelinePhase[Payload], ...]
    ) -> Application:
        failed = False
        try:
            self._check_cancellation()
            for phase in pipeline_phases:
                self._check_cancellation()
                with self._measure(phase.name):
                    if phase.prepare_before is not None:
                        phase.prepare_before(self._store, self._check_cancellation)
                        self._check_cancellation()
                    if len(phase.partitions) <= 1:
                        self._run_serial_phase(phase.partitions)
                    else:
                        self._run_overlapping_phase(phase.partitions)

            self._check_cancellation()
            self._store.seal()
            self._progress("global_closure", len(self._timeline_records))
            with self._measure("global_closure"):
                application_result = self._adapter.finalize_application(self._store)
            self._check_cancellation()
            return application_result
        except Exception:
            failed = True
            raise
        finally:
            self._emit_timeline(cancel_pending=failed or self._cancelled.is_set())

    def _run_serial_phase(self, partitions: Sequence[WorkPartition[Payload]]) -> None:
        for partition in partitions:
            index = partition.index
            record = self._timeline_records[index]
            self._check_cancellation()
            self._progress("partition_start", index)
            acq_start = time.perf_counter()
            acq_out = self._adapter.execute_acquisition(
                partition,
                should_cancel=self._should_cancel,
                progress_callback=self._progress_callback,
            )
            acq_end = time.perf_counter()
            record["acquire_start"] = acq_start
            record["acquire_end"] = acq_end
            if acq_out.failure is not None:
                self._raise_acquisition_failure(acq_out.failure, partition)
            self._check_cancellation()
            self._progress("partition_compose", index)
            comp_start = time.perf_counter()
            try:
                self._adapter.execute_composition(
                    partition,
                    acq_out,
                    self._store,
                )
            except Exception as exc:
                record["compose_end"] = time.perf_counter()
                self._record_partition_failure(partition, exc)
                raise
            record["compose_start"] = comp_start
            record["compose_end"] = time.perf_counter()
            record["status"] = "completed"
            self._check_cancellation()
            del acq_out
            self._progress("partition_released", index + 1)

    def _run_overlapping_phase(
        self, partitions: Sequence[WorkPartition[Payload]]
    ) -> None:
        type Handoff = tuple[
            WorkPartition[Payload], PartitionAcquisitionOutput[Acquisition]
        ]
        admission_credits = threading.Semaphore(self._acquisition_workers + 1)
        handoff_queue: queue.Queue[Handoff | None] = queue.Queue(maxsize=1)
        producer_exc: Exception | None = None
        consumer_exc: Exception | None = None
        pending_partitions: queue.Queue[WorkPartition[Payload]] = queue.Queue()
        for partition in partitions:
            pending_partitions.put(partition)

        def is_stopped() -> bool:
            return self._cancelled.is_set() or (
                self._should_cancel is not None and self._should_cancel()
            )

        def producer_worker() -> None:
            nonlocal producer_exc
            partition = None
            try:
                while True:
                    if is_stopped():
                        break
                    acquired = False
                    while not is_stopped():
                        if admission_credits.acquire(timeout=0.05):
                            acquired = True
                            break
                    if not acquired or is_stopped():
                        if acquired:
                            admission_credits.release()
                        break
                    try:
                        partition = pending_partitions.get_nowait()
                    except queue.Empty:
                        admission_credits.release()
                        break

                    record = self._timeline_records[partition.index]
                    self._progress("partition_start", partition.index)
                    acq_start = time.perf_counter()
                    acq_out = self._adapter.execute_acquisition(
                        partition,
                        should_cancel=is_stopped,
                        progress_callback=self._progress_callback,
                    )
                    acq_end = time.perf_counter()
                    with self._thread_lock:
                        record["acquire_start"] = acq_start
                        record["acquire_end"] = acq_end
                    if acq_out.failure is not None:
                        admission_credits.release()
                        self._raise_acquisition_failure(acq_out.failure, partition)

                    while not is_stopped():
                        try:
                            handoff_queue.put((partition, acq_out), timeout=0.05)
                            break
                        except queue.Full:
                            continue
                    else:
                        admission_credits.release()
                        break
                    del acq_out
            except Exception as exc:
                with self._thread_lock:
                    if producer_exc is None:
                        producer_exc = exc
                    if partition is not None:
                        self._timeline_records[partition.index]["acquire_end"] = (
                            time.perf_counter()
                        )
                if partition is not None:
                    self._record_partition_failure(partition, exc)
                self._cancelled.set()
            finally:
                while not is_stopped():
                    try:
                        handoff_queue.put(None, timeout=0.05)
                        break
                    except queue.Full:
                        continue

        def consumer_worker() -> None:
            nonlocal consumer_exc
            next_index = partitions[0].index
            finished_producers = 0
            waiting: dict[int, Handoff] = {}
            partition = None
            try:
                while True:
                    if is_stopped():
                        break
                    if next_index in waiting:
                        item = waiting.pop(next_index)
                    else:
                        try:
                            item = handoff_queue.get(timeout=0.05)
                        except queue.Empty:
                            continue
                    if item is None:
                        finished_producers += 1
                        if finished_producers == self._acquisition_workers:
                            break
                        continue
                    if item[0].index != next_index:
                        waiting[item[0].index] = item
                        continue
                    partition, acq_out = item
                    item = None
                    try:
                        if is_stopped():
                            break
                        self._progress("partition_compose", partition.index)
                        comp_start = time.perf_counter()
                        self._adapter.execute_composition(
                            partition,
                            acq_out,
                            self._store,
                        )
                        comp_end = time.perf_counter()
                        with self._thread_lock:
                            record = self._timeline_records[partition.index]
                            record["compose_start"] = comp_start
                            record["compose_end"] = comp_end
                            record["status"] = "completed"
                        del acq_out
                        self._progress("partition_released", partition.index + 1)
                        next_index += 1
                    finally:
                        admission_credits.release()
            except Exception as composition_error:
                consumer_exc = composition_error
                if partition is not None:
                    with self._thread_lock:
                        self._timeline_records[partition.index]["compose_end"] = (
                            time.perf_counter()
                        )
                    self._record_partition_failure(partition, composition_error)
                self._cancelled.set()
                admission_credits.release()
                admission_credits.release()

        producer_threads = [
            threading.Thread(
                target=producer_worker,
                name=f"pipeline-producer-{index}",
            )
            for index in range(self._acquisition_workers)
        ]
        consumer_thread = threading.Thread(
            target=consumer_worker,
            name="pipeline-consumer",
        )
        for producer_thread in producer_threads:
            producer_thread.start()
        consumer_thread.start()
        for producer_thread in producer_threads:
            producer_thread.join()
        consumer_thread.join()

        if consumer_exc is not None and not isinstance(consumer_exc, InterruptedError):
            raise consumer_exc
        if producer_exc is not None:
            raise producer_exc
        if consumer_exc is not None:
            raise consumer_exc
        self._check_cancellation()

    def _record_partition_failure(
        self,
        partition: WorkPartition[Payload],
        exc: Exception,
    ) -> None:
        partition_cancelled = (
            isinstance(exc, InterruptedError) and self._cancelled.is_set()
        )
        with self._thread_lock:
            self._timeline_records[partition.index]["status"] = (
                "cancelled" if partition_cancelled else "failed"
            )

    def _raise_acquisition_failure(
        self,
        failure: Exception,
        partition: WorkPartition[Payload],
    ) -> None:
        if isinstance(failure, InterruptedError):
            self._cancelled.set()
            exc: Exception = InterruptedError("Partition acquisition cancelled")
        else:
            exc = RuntimeError(
                f"Partition acquisition failed: {type(failure).__name__}: {failure}"
            )
        self._record_partition_failure(partition, exc)
        raise exc from failure

    def _check_cancellation(self) -> None:
        if self._cancelled.is_set() or (
            self._should_cancel is not None and self._should_cancel()
        ):
            self._cancelled.set()
            raise InterruptedError("Partition pipeline execution cancelled")

    def _emit_timeline(self, *, cancel_pending: bool) -> None:
        if self._progress_callback is None or not self._timeline_records:
            return
        with self._thread_lock:
            for prev, curr in pairwise(self._timeline_records):
                curr_acq_s = curr["acquire_start"]
                curr_acq_e = curr["acquire_end"]
                prev_comp_s = prev["compose_start"]
                prev_comp_e = prev["compose_end"]
                if (
                    curr_acq_s is not None
                    and curr_acq_e is not None
                    and prev_comp_s is not None
                    and prev_comp_e is not None
                ):
                    overlap = max(
                        0.0,
                        min(curr_acq_e, prev_comp_e) - max(curr_acq_s, prev_comp_s),
                    )
                    curr["overlap_with_previous"] = overlap
            if cancel_pending:
                for record in self._timeline_records:
                    if record["status"] == "pending":
                        record["status"] = "cancelled"
            payload = {
                "event": "partition_timeline",
                "stage": "partition_timeline",
                "timeline": [dict(r) for r in self._timeline_records],
            }
        self._progress_callback(payload)
