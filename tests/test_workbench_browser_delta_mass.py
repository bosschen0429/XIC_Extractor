"""Open a completed Delta Mass result and request one diagnostic view."""

import json
import sqlite3
from contextlib import closing, contextmanager

import numpy as np
import pytest
from playwright.sync_api import expect

from tests.delta_mass_review_fixtures import write_discovery
from tests.workbench_browser_fixtures import (
    _open_results,
    _start,
    _view,
    _wait_for_analysis_status,
)
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import fake_runs as fake_runs
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.diagnostics import ion_group_review_acquisition as acquisition
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.spectra.ms2_scan_models import Ms2Scan, Ms2ScanEvent
from xic_extractor.spectra.xic_models import XICTrace

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def test_reopen_delta_mass_folder_and_read_only_the_requested_candidate(
    workbench, tmp_path, monkeypatch
):
    directory = tmp_path / "published"
    write_discovery(directory)
    with closing(sqlite3.connect(directory / DISCOVERY_ARTIFACT_NAME)) as db, db:
        db.execute(
            "UPDATE delta_mass_run "
            "SET method=json_set(method,'$.neutral_loss',json(?))",
            (json.dumps({"tag": "saved-loss", "neutral_loss_da": 20.0}),),
        )
    original = {p.name: p.read_bytes() for p in directory.iterdir()}
    reads = []

    class Reader:
        def acquisition_rt_bounds(self):
            return 0.0, 5.0

        def extract_xic_many(self, requests):
            return tuple(
                XICTrace.from_arrays([1.0, 2.0, 3.0], [0.0, request.mz, 0.0])
                for request in requests
            )

        def read_ms2_window(self, lo, hi, *, precursor_scope):
            scan = Ms2Scan(
                11, 2.0, 200.0, np.array([50.0, 180.0]), np.array([100.0, 40.0]), 100.0
            )
            assert lo <= scan.rt <= hi and precursor_scope(scan.precursor_mz, None)
            return (Ms2ScanEvent(scan, None, 11),)

    @contextmanager
    def open_reader(path, **_kwargs):
        reads.append(path.name)
        yield Reader()

    monkeypatch.setattr(acquisition, "open_raw", open_reader)
    raw, dll = tmp_path / "raw", tmp_path / "dll"
    (raw / "sample-a.raw").touch()
    nested = raw / "second-injection"
    nested.mkdir()
    (nested / "sample-b.raw").touch()
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(directory))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#batch-title")).to_have_text("Delta Mass 候選")
    expect(page.locator("#item-list button")).to_have_count(3)
    page.locator("#target-sample").select_option("sample-b")
    items = page.locator("#item-list button")
    expect(items).to_have_count(1)
    expect(items.first).to_contain_text("sample-b")
    expect(items.first).to_contain_text("m/z 200.0000")
    expect(page.locator("#list-summary")).to_contain_text("1 / 3")
    review = page.locator(".dm-review")
    expect(review.get_by_role("heading")).to_have_text("m/z 200.0000 · 1+ · 2.00 min")
    assert reads == []
    expect(page.locator("#raw-dir")).not_to_be_visible()
    expect(review.locator(".dm-xic svg")).to_have_count(0)
    review.get_by_role("button", name="讀取 XIC").click()
    page.locator("#raw-dir").fill(str(raw))
    page.locator("#dll-dir").fill(str(dll))
    page.locator("#dll-dir").press("Tab")
    expect(review.locator(".dm-xic polyline")).to_have_count(3)
    chart = review.locator(".dm-xic svg")
    chart.focus()
    chart.press("ArrowRight")
    expect(review.locator(".dm-tooltip")).to_be_visible()
    expect(review.locator(".dm-tooltip")).to_contain_text("RT 2.000 min")
    expect(review.locator(".dm-tooltip")).to_contain_text("partner")
    expect(review.locator(".dm-tooltip")).to_contain_text("203")
    pattern = review.locator(".dm-pattern")
    top = pattern.bounding_box()["y"]
    review.locator(".dm-stick").nth(1).click()
    expect(review.locator(".dm-stick[aria-pressed='true']")).to_have_count(1)
    assert pattern.bounding_box()["y"] == top
    review.get_by_role("button", name="saved-loss ✓ 有支持").click()
    expect(review.locator("[data-spectrum-scan]")).to_have_attribute(
        "data-spectrum-scan", "11"
    )
    assert reads == ["sample-b.raw"]
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == original


def test_completed_delta_mass_card_opens_the_published_candidates(
    workbench, fake_runs, tmp_path
):
    directory = tmp_path / "results"
    candidates = write_discovery(directory)
    table = directory / "delta_mass_candidates.csv"
    fake_runs.result = {
        "output_dir": str(directory),
        "ion_group": {
            "kind": "Delta Mass",
            "candidate_count": len(candidates),
            "candidates_csv": str(table),
        },
        "published_paths": [str(table)],
    }
    page = workbench
    _view(page, "untargeted")
    _start(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    card = page.locator("#untargeted-result")
    expect(
        card.get_by_role("button", name="開啟結果資料夾", exact=True)
    ).to_be_visible()
    card.get_by_role("button", name="檢閱候選").click()
    expect(page.locator("#batch-title")).to_have_text("Delta Mass 候選")
    expect(page.locator("#item-list button")).to_have_count(len(candidates))
    expect(page.get_by_role("button", name="讀取 XIC")).to_be_visible()
    expect(page.locator(".dm-xic svg")).to_have_count(0)


def test_ion_group_review_uses_saved_method_without_registration(workbench, tmp_path):
    directory = tmp_path / "published"
    write_discovery(directory)
    snapshot = {
        "expression": "Doublet pair",
        "rule": {
            "mode": "all",
            "terms": [["pair", ["Doublet", "pair"]]],
            "groups": [],
        },
        "members": ["A", "B"],
        "observations": [
            dict(
                kind="Doublet",
                source="MS1",
                unit="Da",
                targets=[dict(name="pair", value="pair")],
            )
        ],
        "parameters": ["Doublet · Pair charge 2"],
    }
    with closing(sqlite3.connect(directory / DISCOVERY_ARTIFACT_NAME)) as db, db:
        db.execute(
            "UPDATE delta_mass_run SET method=json_set(method,'$.specificity',json(?))",
            (json.dumps(snapshot),),
        )
        db.execute(
            "UPDATE delta_mass_run SET method=json_set(method,'$.ms2',json(?))",
            (
                json.dumps(
                    {"profiles": [{"tag": "X", "strategy": "removed", "target": 0.6}]}
                ),
            ),
        )
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(directory))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#batch-title")).to_have_text("Doublet 候選")
    page.get_by_role(
        "button", name="分析條件 Doublet Pair 基準＋1 離子", exact=True
    ).click()
    rule = page.locator("#result-condition .condition-details")
    expect(rule).to_contain_text("Doublet · MS1")
    expect(rule).to_contain_text("Pair charge 2")
