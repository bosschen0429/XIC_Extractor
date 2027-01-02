"""What ending a run's workers needs from a pool that has no processes."""

from multiprocessing import get_context
from multiprocessing.queues import SimpleQueue


class WorkerlessPool:
    _executor_manager_thread = None

    @property
    def _processes(self) -> dict[int, object]:
        return {}

    @property
    def _result_queue(self) -> SimpleQueue:
        return get_context("spawn").SimpleQueue()

    def kill_workers(self) -> None:
        pass
