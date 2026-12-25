from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from threading import Event

import pytest

from tests.executor_fakes import WorkerlessPool
from tests.targeted_cli_fixtures import TARGET, _GaussianRaw
from tests.targeted_peak_selection_fixtures import _config
from xic_extractor.configuration.targets import parse_target_rows
from xic_extractor.extraction import jobs
from xic_extractor.extraction.process_backend import collect_raw_file_results_process


@pytest.mark.parametrize(
    "stop_after", [0, 1, None], ids=["already-stopped", "after-first", "complete"]
)
def test_targeted_progress_reports_released_raws_and_stop_admits_no_more_work(
    tmp_path, monkeypatch, stop_after
):
    raw_paths = [tmp_path / f"{name}.raw" for name in ("A", "B", "C")]
    config = _config(tmp_path)
    config = replace(config, execution=replace(config.execution, parallel_workers=1))
    targets = parse_target_rows([TARGET])
    released, progress, endings = [], [], []
    stop = Event()
    if stop_after == 0:
        stop.set()

    @contextmanager
    def reader(path, *_, **kwargs):
        try:
            yield _GaussianRaw(1000)
        finally:
            released.append(path.name)

    class Pool(WorkerlessPool, ThreadPoolExecutor):
        def __init__(self, *, max_workers, mp_context):
            super().__init__(max_workers=max_workers)

        def shutdown(self, wait=True, **kwargs):
            endings.append("wait" if wait else "leave idle")
            super().shutdown(wait=wait, **kwargs)

        def kill_workers(self):
            endings.append("kill")
            super().shutdown()

    def completed(current, total, filename):
        assert filename in released
        progress.append((current, total, filename))
        if current == stop_after:
            stop.set()

    monkeypatch.setattr("xic_extractor.extraction.target_extraction.open_raw", reader)
    monkeypatch.setattr("xic_extractor.execution.workers.ProcessPoolExecutor", Pool)
    results = collect_raw_file_results_process(
        config, targets, raw_paths, should_stop=stop.is_set, progress_callback=completed
    )
    expected = raw_paths[:stop_after]
    assert released == [p.name for p in expected]
    assert progress == [(i, 3, p.name) for i, p in enumerate(expected, 1)]
    assert [r.sample_name for r in results] == [p.stem for p in expected]
    assert all(r.file_result.error is None for r in results)
    assert endings == {0: [], 1: ["kill"], None: ["leave idle"]}[stop_after]


def test_pool_submission_failure_reports_the_affected_raw(tmp_path):
    class BrokenPool(ThreadPoolExecutor):
        def __init__(self, *, max_workers, mp_context):
            super().__init__(max_workers=max_workers)

        def submit(self, fn, job):
            raise RuntimeError("worker unavailable")

    job = jobs.RawFileJob(
        1, tmp_path / "Sample.raw", _config(tmp_path), parse_target_rows([TARGET])
    )
    with pytest.raises(
        jobs.ParallelExecutionError,
        match="Sample.raw: RuntimeError: worker unavailable",
    ):
        jobs.collect_ordered_results(
            jobs.run_raw_file_jobs([job], max_workers=1, executor_factory=BrokenPool)
        )
