"""Helpers shared by the test_workbench_browser_* modules and other test modules."""

from __future__ import annotations

import os
import threading
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.browser_runtime import ACTION_TIMEOUT_MS as ACTION_TIMEOUT_MS
from tests.browser_runtime import DEADLINE_SCALE as DEADLINE_SCALE
from xic_workbench.application import create_workspace
from xic_workbench.config_io import write_work
from xic_workbench.server import create_server
from xic_workbench.untargeted_config import write_untargeted_config
from xic_workbench.user_guide import read_user_guide


@pytest.fixture
def config_dir(tmp_path):
    """A batch ready to start: every folder the start button checks exists."""
    config = tmp_path / "config"
    config.mkdir()
    (tmp_path / "raw").mkdir()
    (tmp_path / "dll").mkdir()
    write_untargeted_config({"output_dir": str(tmp_path / "output")}, config_dir=config)
    write_work(
        {
            "data_dir": str(tmp_path / "raw"),
            "dll_dir": str(tmp_path / "dll"),
        },
        [
            {
                "label": "Browser target",
                "mz": "500",
                "expected_rt_min": "1.5",
                "cid_nl_loss_da": "116.0474",
                "role": "istd",
                "istd_pair": "",
            }
        ],
        config_dir=config,
    )
    return config


@pytest.fixture
def browser_errors():
    return []


@pytest.fixture
def workbench_defaults():
    return {}


@pytest.fixture
def reader_ready():
    """Report the RAW reader as usable; parametrize False to see the real check."""
    return True


@pytest.fixture
def workbench(
    browser,
    config_dir,
    browser_errors,
    browser_diagnostics,
    workbench_defaults,
    reader_ready,
    monkeypatch,
):
    import xic_workbench.review_curves  # noqa: F401
    from xic_extractor.raw import thermo_install as thermo_reader_install
    from xic_workbench.analysis_workspace import AnalysisWorkspace

    if reader_ready:
        status = AnalysisWorkspace.thermo_reader_status
        monkeypatch.setattr(
            AnalysisWorkspace,
            "thermo_reader_status",
            lambda self, dll_dir, *, check_runtime: {
                **status(self, dll_dir, check_runtime=False),
                "dll_errors": [],
            },
        )
    monkeypatch.setattr(
        thermo_reader_install,
        "default_thermo_reader_dir",
        lambda: config_dir.parent / "managed-reader",
    )
    with ExitStack() as cleanup:
        workspace = create_workspace(config_dir=config_dir, defaults=workbench_defaults)
        cleanup.callback(workspace.close)
        server = create_server(workspace, port=0, read_user_guide=read_user_guide)
        cleanup.callback(server.server_close)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        cleanup.callback(thread.join, timeout=5)
        cleanup.callback(server.shutdown)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        cleanup.callback(context.close)
        context.tracing.start(snapshots=True, sources=True)
        cleanup.callback(
            context.tracing.stop,
            path=browser_diagnostics.directory / "browser-trace.zip",
        )
        page = context.new_page()
        page.set_default_timeout(ACTION_TIMEOUT_MS)
        browser_diagnostics.attach(page, browser_errors)
        page.goto(server.launch_url)
        expect(page.locator("body")).not_to_have_class("booting")
        expect(page.locator("#t-data_dir")).to_be_visible()
        yield page
    assert not browser_errors, "Browser errors: " + "\n".join(browser_errors)


BACKGROUND_JOB_TIMEOUT_MS = 30_000 * DEADLINE_SCALE


HANDSHAKE_TIMEOUT_S = 10 * DEADLINE_SCALE


@dataclass
class FakeRuns:
    """Gate completion on an event so polling/progress assertions cannot race."""

    outcome: str = "success"
    release: threading.Event = field(default_factory=threading.Event)
    output_dirs: list = field(default_factory=list)
    sample_annotations: list = field(default_factory=list)
    requests: list = field(default_factory=list)
    targeted_workbook: Path | None = None
    istd_warnings: list = field(default_factory=list)
    result: dict = field(default_factory=dict)


@pytest.fixture
def fake_runs(monkeypatch, tmp_path):
    control = FakeRuns()

    class FakeRun:
        def __init__(
            self,
            _inputs,
            *,
            progress,
            should_cancel,
            raw_paths=None,
        ):
            if raw_paths is not None:
                from xic_extractor.samples.metadata import load_sample_metadata

                control.output_dirs.append(_inputs.config.output_dir)
                source = _inputs.config.injection_order_source
                control.sample_annotations.append(
                    load_sample_metadata(source) if source else ()
                )
                _inputs.cleanup()
            control.requests.append(_inputs)
            self.progress = progress
            self.should_cancel = should_cancel
            self.stage = "Browser fake analysis"
            self.output_dir = tmp_path / "results"
            self.available_outputs = ()
            self.sample_summary = None

        def execute(self):
            self.progress(1, 2, "Browser fake progress")
            while not control.release.wait(0.02):
                if self.should_cancel():
                    raise InterruptedError("Browser fake cancelled")
            if self.should_cancel():
                raise InterruptedError("Browser fake cancelled")
            if control.outcome == "failure":
                raise RuntimeError("Browser fake failure")
            self.output_dir.mkdir(exist_ok=True)
            artifact = self.output_dir / "browser-result.tsv"
            artifact.write_text("label\tvalue\nBrowser target\t1\n", encoding="utf-8")
            self.progress(2, 2, "Browser fake complete")
            return {
                "output_dir": str(self.output_dir),
                **(
                    {"excel_path": str(control.targeted_workbook)}
                    if control.targeted_workbook
                    else {}
                ),
                "published_paths": [str(artifact)]
                + (
                    [str(control.targeted_workbook)]
                    if control.targeted_workbook
                    else []
                ),
                "istd_warnings": control.istd_warnings,
                "sample_count": 1,
                "candidate_counts": {"total": 1},
                **control.result,
            }

    monkeypatch.setattr("xic_workbench.jobs.TargetedRun", FakeRun)
    monkeypatch.setattr(
        "xic_extractor.applications.untargeted.full_analysis.UntargetedAnalysis",
        FakeRun,
    )
    yield control
    control.release.set()


def _view(page, name):
    with page.expect_response(
        lambda response: response.url.endswith("/api/preferences")
    ):
        page.locator(f".topbar [data-view='{name}']").click()
    expect(page.locator(f"#workspace-{name}")).to_be_visible()


def _expand_section(page, selector):
    section = page.locator(selector)
    if section.get_attribute("open") is None:
        section.locator(":scope > summary").click()


def _configure_curve_sources(page, raw_dir, dll_dir):
    _expand_section(page, "#curve-settings")
    page.locator("#raw-dir").fill(str(raw_dir))
    page.locator("#dll-dir").fill(str(dll_dir))


def _set_reader_path(page, value):
    page.locator("#t-dll_dir").evaluate(
        "(node, value) => {node.value = value; "
        "node.dispatchEvent(new Event('input', {bubbles: true}));}",
        value,
    )


def _choose_next(page, path):
    """Answer the next native file window with ``path``."""
    page.route(
        "**/api/pick",
        lambda route: route.fulfill(json={"path": str(path)}),
        times=1,
    )


def _expect_result_folder(page, *, visible=True):
    page.get_by_role("button", name="更多", exact=True).click()
    expect(page.locator("#workspace-more")).to_be_visible()
    expect(page.locator("#result-open-folder")).to_be_visible(visible=visible)
    page.keyboard.press("Escape")


def _open_results(page):
    page.locator("#open-result").click()
    expect(page.locator("#analysis-result")).to_be_visible()


def _start(page, kind):
    """Click start and return once the page shows this job, not the previous one."""
    start = page.locator(f"#{kind}-start")
    start.click()
    expect(start).not_to_have_attribute(
        "aria-busy", "true", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )


def _wait_for_analysis_status(page, status):
    expect(page.locator("#analysis-job-title")).to_contain_text(
        status, timeout=BACKGROUND_JOB_TIMEOUT_MS
    )


def _read_unread_curves(page):
    review = page.locator("#inline-curve-review")
    expect(review.locator(".curve-sample-row").first).to_be_visible()
    every = review.locator("[data-request-curve-all]")
    (every if every.count() else review.locator("[data-request-curve]")).click()


def _wait_for_curve_report(page, *, inline=False):
    review = page.locator("#inline-curve-review" if inline else "#xic-review")
    expect(review).to_be_visible(timeout=BACKGROUND_JOB_TIMEOUT_MS)
    return review


def _placeholder_batch(raw_dir: Path, stems: tuple[str, ...]) -> None:
    raw_dir.mkdir(exist_ok=True)
    for minute, stem in enumerate(stems):
        path = raw_dir / f"{stem}.raw"
        path.write_bytes(b"")
        os.utime(path, (1_767_000_000 + minute * 60,) * 2)
