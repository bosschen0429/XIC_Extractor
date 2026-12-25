"""What ending a cancelled run's workers needs from a pool that has no processes."""

import io
from types import SimpleNamespace


class WorkerlessPool:
    @property
    def _processes(self) -> dict[int, object]:
        return {}

    @property
    def _result_queue(self) -> SimpleNamespace:
        return SimpleNamespace(_writer=io.BytesIO())

    def kill_workers(self) -> None:
        pass
