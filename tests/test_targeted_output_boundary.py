from __future__ import annotations

import itertools
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Barrier

import numpy as np
import pytest
from openpyxl import Workbook, load_workbook

from tests.execution_fixtures import in_process_execution
from tests.raw_header_fakes import install_fake_raw_headers
from tests.targeted_fixtures import ScopedMs2WindowReader
from tests.targeted_production_workflow_fixtures import (
    complete_targeted_fixture,
    production_case,
    with_method_universe,
)
from xic_extractor import extractor
from xic_extractor.applications.targeted import (
    output_boundary as targeted_output_boundary,
)
from xic_extractor.applications.targeted.application import (
    TargetedApplicationService,
    WorkbookCollisionPolicy,
    build_targeted_application_request,
)
from xic_extractor.applications.targeted.output_boundary import (
    TargetedOutputBoundaryError,
    publish_targeted_outputs,
)
from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.extraction import target_extraction
from xic_extractor.extraction.targeted_product_projection import project_targeted_result
from xic_extractor.output import workbook_builder
from xic_extractor.output.messages import DiagnosticRecord
from xic_extractor.output.targeted_curve_store import (
    curve_store_path,
    read_curves,
    workbook_run,
)
from xic_extractor.processing_identity import build_local_acquisition_source_identity
from xic_extractor.spectra.ms2_scan_models import Ms2Scan, Ms2ScanEvent
from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource
from xic_inspector.targeted_curves import saved_target_curves


@pytest.fixture(autouse=True)
def _placeholder_raw_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_raw_headers(monkeypatch)


def _workbook_rows(path: Path):
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        values = iter(workbook["XIC Results"].values)
        headers = next(values)
        return [dict(zip(headers, row, strict=True)) for row in values]
    finally:
        workbook.close()


def _install_spectral_reader(monkeypatch, raw_factory):
    monkeypatch.setattr(
        "xic_extractor.raw.reader.preflight_raw_reader", lambda _path: []
    )
    monkeypatch.setattr(
        target_extraction,
        "open_raw",
        lambda path, *_a, **_k: nullcontext(raw_factory(path.stem)),
    )


def test_finalized_method_hold_cannot_inherit_an_acquisition_detection_claim(tmp_path):
    config, target, output = production_case(tmp_path)
    source = output.file_results[0].results[target.label]
    expected_area = source.reported_peak_area
    output.file_results[0].results[target.label] = with_method_universe(
        replace(source, candidate_ms2_evidence=None, cid_nl_products=()), target
    )
    assert source.targeted_product_projection.counted_detection is True
    request = build_targeted_application_request(
        config,
        [target],
        injection_order={"SampleA": 1},
        excel_output_path=config.output_dir / "xic_results.xlsx",
    )
    completed = complete_targeted_fixture(request, output)
    result = completed.report.file_results[0].results[target.label]
    assert result.reported_peak_area == expected_area
    assert result.targeted_product_projection.counted_detection is False
    assert (
        "cid_nl_method_not_supported"
        in result.targeted_product_projection.not_counted_reasons
    )


def test_workbook_only_delivery_embeds_method_settings(
    tmp_path: Path,
) -> None:
    config, target, output = production_case(tmp_path)
    excel_path = config.output_dir / "xic_results_20260903.xlsx"
    request = build_targeted_application_request(
        config,
        [target],
        injection_order={"SampleA": 1},
        excel_output_path=excel_path,
    )
    finalized = complete_targeted_fixture(request, output)

    publish_targeted_outputs(finalized, excel_output_path=request.excel_output_path)

    workbook = load_workbook(excel_path, read_only=True, data_only=True)
    metadata = {
        row[0]: row[2] for row in workbook["Run Metadata"].iter_rows(values_only=True)
    }
    workbook.close()
    assert metadata["signal_processing_method"] == config.signal_processing_method
    assert "targeted_strategy" in metadata
    assert set(config.output_dir.iterdir()) == {
        excel_path,
        curve_store_path(excel_path),
    }


def test_publication_saves_each_judged_xic_bound_to_its_run(tmp_path: Path) -> None:
    config, target, output = production_case(tmp_path)
    excel_path = config.output_dir / "xic_results.xlsx"
    request = build_targeted_application_request(
        config, [target], injection_order={"SampleA": 1}, excel_output_path=excel_path
    )
    finalized = complete_targeted_fixture(request, output)

    publish_targeted_outputs(finalized, excel_output_path=excel_path)

    state, saved = read_curves(excel_path, workbook_run(excel_path), [target.label])
    assert state == "saved"
    (file_result,) = finalized.report.file_results
    judged = file_result.results[target.label].acquisition_trace
    assert saved == {
        (file_result.sample_name, target.label): (
            tuple(judged.rt.tolist()),
            tuple(judged.intensity.tolist()),
        )
    }


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@"])
def test_names_excel_would_read_as_formulas_keep_their_curves(
    tmp_path: Path, prefix: str
) -> None:
    sample, label = f"{prefix}QC1", f"{prefix}Na adduct"
    config, target, output = production_case(
        tmp_path, sample_names=(sample,), target_label=label
    )
    excel_path = config.output_dir / "xic_results.xlsx"
    request = build_targeted_application_request(
        config, [target], injection_order={sample: 1}, excel_output_path=excel_path
    )
    finalized = complete_targeted_fixture(request, output)

    publish_targeted_outputs(finalized, excel_output_path=excel_path)

    source = TargetedWorkbookSource(excel_path)
    (record,) = source.records
    shown = saved_target_curves(source, record["Target"])["samples"]
    judged = finalized.report.file_results[0].results[label].acquisition_trace
    assert list(shown) == [record["SampleName"]]
    assert list(shown[record["SampleName"]]["target"]["raw"]) == (
        judged.intensity.tolist()
    )


@pytest.mark.parametrize("placed", [True, False])
def test_replacing_a_result_never_shows_the_earlier_runs_curves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placed: bool
) -> None:
    config, target, output = production_case(tmp_path)
    excel_path = config.output_dir / "xic_results.xlsx"
    curves = curve_store_path(excel_path)
    request = build_targeted_application_request(
        config, [target], injection_order={"SampleA": 1}, excel_output_path=excel_path
    )
    finalized = complete_targeted_fixture(request, output)
    seconds = itertools.count()

    class LaterEachRun(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 4, 14, 9, 0, next(seconds), tzinfo=tz)

    monkeypatch.setattr(workbook_builder, "datetime", LaterEachRun)
    publish_targeted_outputs(finalized, excel_output_path=excel_path)
    earlier = curves.read_bytes()
    move = Path.replace

    def held_open(self, destination):
        if not placed and Path(destination) == curves:
            raise PermissionError("held open by a reader")
        return move(self, destination)

    monkeypatch.setattr(Path, "replace", held_open)
    publish_targeted_outputs(
        finalized,
        excel_output_path=excel_path,
        collision_policy=WorkbookCollisionPolicy.REPLACE,
    )

    assert (curves.read_bytes() == earlier) is not placed
    state, saved = read_curves(excel_path, workbook_run(excel_path), [target.label])
    assert (state, len(saved)) == (("saved", 1) if placed else ("unbound", 0))


@pytest.mark.parametrize("acquired_provenance", [False, True])
def test_report_and_workbook_keep_sample_values_after_acquisition_changes(
    tmp_path: Path, acquired_provenance: bool
) -> None:
    config, target, output = production_case(
        tmp_path,
        sample_names=("SampleA", "SampleB"),
        sample_peak_scales={"SampleA": 1.0, "SampleB": 2.5},
    )
    if acquired_provenance:
        from xic_extractor.extraction.result_assembly import (
            prepare_acquired_observation,
        )

        for file_result in output.file_results:
            source = build_local_acquisition_source_identity(
                config.data_dir / f"{file_result.sample_name}.raw"
            )
            file_result.results[target.label] = prepare_acquired_observation(
                file_result.results[target.label],
                acquisition_source_id=source.acquisition_source_id,
            )

    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=config.output_dir / "xic_results.xlsx",
        injection_order={"SampleA": 1, "SampleB": 2},
    )
    finalized = complete_targeted_fixture(request, output)
    output.file_results.reverse()
    for file_result in output.file_results:
        file_result.results.clear()

    publish_targeted_outputs(finalized, excel_output_path=request.excel_output_path)

    assert len(finalized.report.file_results) == 2
    by_sample = {fr.sample_name: fr for fr in finalized.report.file_results}
    assert set(by_sample.keys()) == {"SampleA", "SampleB"}

    ext_a = by_sample["SampleA"].results[target.label]
    assert ext_a.targeted_product_projection is not None
    assert ext_a.targeted_product_projection.counted_detection is True

    ext_b = by_sample["SampleB"].results[target.label]
    assert ext_b.targeted_product_projection is not None
    assert ext_b.targeted_product_projection.counted_detection is True

    assert ext_a.reported_peak_area != ext_b.reported_peak_area
    assert ext_b.reported_peak_area == pytest.approx(
        ext_a.reported_peak_area * 2.5, rel=1e-2
    )

    records = _workbook_rows(request.excel_output_path)
    assert [row["SampleName"] for row in records] == ["SampleA", "SampleB"]
    assert [row["Target"] for row in records] == [target.label, target.label]
    assert [row["Area"] for row in records] == [
        round(ext_a.reported_peak_area, 2),
        round(ext_b.reported_peak_area, 2),
    ]
    assert [row["Counted Detection"] for row in records] == ["TRUE", "TRUE"]


@pytest.mark.parametrize(
    ("nl_status", "count_no_ms2_as_detected"),
    [("NL_FAIL", False), ("NO_MS2", False), ("NO_MS2", True)],
)
def test_service_publishes_finalized_numeric_values_without_counting_detection(
    tmp_path: Path,
    nl_status: str,
    count_no_ms2_as_detected: bool,
) -> None:
    config, target, output = production_case(
        tmp_path,
        sample_names=("SampleA", "SampleB"),
        sample_peak_scales={"SampleA": 1.0, "SampleB": 2.5},
    )
    config = replace(
        config,
        count_no_ms2_as_detected=count_no_ms2_as_detected,
    )
    assert not target.is_istd and target.istd_pair == ""
    for file_result in output.file_results:
        extraction = file_result.results[target.label]
        evidence = extraction.candidate_ms2_evidence
        assert evidence is not None
        if nl_status == "NL_FAIL":
            (product,) = extraction.cid_nl_products
            assert target.neutral_loss_da is not None
            observed_loss_da = 115.9
            loss_ppm = (
                abs(observed_loss_da - target.neutral_loss_da)
                / target.neutral_loss_da
                * 1_000_000.0
            )
            evidence = replace(
                evidence,
                nl_match=False,
                nl_status="NL_FAIL",
                strict_nl_scan_count=0,
                best_loss_ppm=loss_ppm,
            )
            products = (
                replace(
                    product,
                    scan=replace(
                        product.scan,
                        product_mz=product.scan.precursor_mz - observed_loss_da,
                        observed_neutral_loss_da=observed_loss_da,
                        observed_loss_error_ppm=loss_ppm,
                    ),
                ),
            )
        else:
            evidence = replace(
                evidence,
                ms2_present=False,
                nl_match=False,
                nl_status="NO_MS2",
                trigger_scan_count=0,
                strict_nl_scan_count=0,
                best_loss_ppm=None,
                best_scan_rt=None,
                alignment_source="none",
            )
            products = ()
        acquired = with_method_universe(
            replace(
                extraction, candidate_ms2_evidence=evidence, cid_nl_products=products
            ),
            target,
        )
        file_result.results[target.label] = replace(
            acquired,
            targeted_product_projection=project_targeted_result(
                acquired, target=target
            ),
        )

    excel_path = config.output_dir / "xic_results.xlsx"
    request = build_targeted_application_request(
        config,
        [target],
        injection_order={"SampleA": 1, "SampleB": 2},
        excel_output_path=excel_path,
    )
    execution = TargetedApplicationService(
        lambda *_args, **_kwargs: output,
    ).execute_application(request)
    integrations = {
        file.sample_name: file.results[target.label].selected_hypothesis.integration
        for file in output.file_results
    }
    assert set(integrations) == {"SampleA", "SampleB"}
    assert integrations["SampleA"].area_ms1_morphology > 0
    assert integrations["SampleB"].area_ms1_morphology == pytest.approx(
        integrations["SampleA"].area_ms1_morphology * 2.5
    )
    workbook = load_workbook(excel_path, data_only=True)
    try:
        rows = workbook["XIC Results"].iter_rows(values_only=True)
        headers = next(rows)
        workbook_rows = {row[0]: dict(zip(headers, row, strict=True)) for row in rows}
        assert list(workbook["面積"].values)[3:] == [
            ("樣本", target.label),
            ("SampleA", round(integrations["SampleA"].area_ms1_morphology, 2)),
            ("SampleB", round(integrations["SampleB"].area_ms1_morphology, 2)),
        ]
        sheet = workbook["XIC Results"]
        for header in (
            "Area",
            "RT",
            "IntSmoothed",
            "Counted Detection",
            "依據",
            "疑點",
        ):
            index = headers.index(header) + 1
            assert not any(
                dimension.hidden and dimension.min <= index <= dimension.max
                for dimension in sheet.column_dimensions.values()
            )
        assert {"Reason", "Review Reason", "NL Evidence", "Product State"}.isdisjoint(
            headers
        )
        for header in (
            "PeakStart",
            "PeakEnd",
            "Int",
            "PeakWidth",
        ):
            index = headers.index(header) + 1
            assert any(
                dimension.hidden and dimension.min <= index <= dimension.max
                for dimension in sheet.column_dimensions.values()
            )
    finally:
        workbook.close()
    assert workbook_rows.keys() == integrations.keys()
    rendered = {
        item.sample_name: item.results[target.label]
        for item in execution.report.file_results
    }
    for sample_name, integration in integrations.items():
        expected_values = {
            "RT": (integration.rt_apex_min, 4),
            "Area": (integration.area_ms1_morphology, 2),
            "PeakStart": (integration.rt_left_min, 4),
            "PeakEnd": (integration.rt_right_min, 4),
            "PeakWidth": (
                integration.rt_right_min - integration.rt_left_min,
                4,
            ),
        }
        projection = rendered[sample_name].targeted_product_projection
        assert projection is not None and projection.product_state == "not_counted"
        assert (
            rendered[sample_name].reported_peak_area == integration.area_ms1_morphology
        )
        for field, (value, digits) in expected_values.items():
            assert workbook_rows[sample_name][field] == round(value, digits)
        row = workbook_rows[sample_name]
        assert row["依據"] == ("未符方法條件" if nl_status == "NL_FAIL" else "無 MS2")
        assert row["Counted Detection"] == "FALSE"
        assert projection.not_counted_reasons == ("cid_nl_method_not_supported",)
        assert row["Int"] == round(rendered[sample_name].reported_peak_intensity)
        assert row["IntSmoothed"] == round(
            rendered[sample_name].reported_smoothed_peak_intensity
        )


def test_neutral_loss_disabled_target_publishes_ms1_backfill(
    tmp_path: Path,
) -> None:
    config, target, output = production_case(tmp_path)
    target = replace(
        target,
        neutral_loss_da=None,
        nl_ppm_warn=None,
        nl_ppm_max=None,
    )
    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=config.output_dir / "xic_results.xlsx",
        injection_order={"SampleA": 1},
    )

    finalized = complete_targeted_fixture(request, output)
    published = publish_targeted_outputs(
        finalized, excel_output_path=request.excel_output_path
    )

    assert published == (request.excel_output_path,)
    (row,) = _workbook_rows(request.excel_output_path)
    assert "NL" not in row
    assert row["Area"] > 0
    assert row["依據"] == "MS1 確認"


@pytest.mark.parametrize(
    ("collision_policy", "cancel_on_collision"),
    [
        (WorkbookCollisionPolicy.REFUSE, False),
        (WorkbookCollisionPolicy.NUMBER, False),
        (WorkbookCollisionPolicy.NUMBER, True),
    ],
    ids=["explicit", "auto", "cancel-before-retry"],
)
def test_destination_created_at_link_time_is_not_replaced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    collision_policy: WorkbookCollisionPolicy,
    cancel_on_collision: bool,
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config, [target], injection_order={"SampleA": 1}
    )
    preferred = config.output_dir / "xic_results.xlsx"
    completed = complete_targeted_fixture(request, output)
    original_link = targeted_output_boundary.os.link
    cancelled = False
    occupied = {preferred: b"outside-writer"}
    if collision_policy is WorkbookCollisionPolicy.NUMBER and not cancel_on_collision:
        occupied[preferred.with_stem("xic_results_2")] = b"another workbook"

    def create_before_link(source, destination):
        nonlocal cancelled
        if destination in occupied:
            destination.write_bytes(occupied[destination])
            cancelled = cancel_on_collision
        return original_link(source, destination)

    monkeypatch.setattr(targeted_output_boundary.os, "link", create_before_link)

    if collision_policy is WorkbookCollisionPolicy.NUMBER:
        publication = publish_targeted_outputs(
            completed,
            excel_output_path=preferred,
            collision_policy=collision_policy,
            should_cancel=lambda: cancelled,
        )
        if cancel_on_collision:
            assert publication == ()
        else:
            (workbook_path,) = publication
            assert workbook_path == preferred.with_stem("xic_results_3")
            workbook = load_workbook(workbook_path, read_only=True)
            try:
                assert "XIC Results" in workbook.sheetnames
            finally:
                workbook.close()
        expected_paths = {*occupied, *publication, *map(curve_store_path, publication)}
    else:
        with pytest.raises(TargetedOutputBoundaryError, match="already exists"):
            publish_targeted_outputs(completed, excel_output_path=preferred)
        expected_paths = {preferred}

    for path, contents in occupied.items():
        assert path.read_bytes() == contents
    assert set(config.output_dir.iterdir()) == expected_paths


def test_concurrent_non_replacing_publications_are_collision_atomic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=config.output_dir / "xic_results.xlsx",
        injection_order={"SampleA": 1},
    )
    original_link = targeted_output_boundary.os.link
    link_starts = Barrier(2)

    def synchronize_link(source: Path, destination: Path) -> None:
        link_starts.wait(timeout=10)
        original_link(source, destination)

    monkeypatch.setattr(targeted_output_boundary.os, "link", synchronize_link)

    def publish_with_marker(marker: str) -> tuple[str, object]:
        evidence = replace(
            output,
            diagnostics=[
                DiagnosticRecord(
                    sample_name="SampleA",
                    target_label=target.label,
                    issue="MULTI_PEAK",
                    reason=marker,
                )
            ],
        )
        completed = complete_targeted_fixture(request, evidence)
        try:
            return (
                "success",
                publish_targeted_outputs(
                    completed, excel_output_path=request.excel_output_path
                ),
            )
        except Exception as exc:  # noqa: BLE001 - assert the public failure below
            return ("error", exc)

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(
            executor.map(
                publish_with_marker,
                ("concurrent-a", "concurrent-b"),
            )
        )

    successes = [value for status, value in outcomes if status == "success"]
    failures = [value for status, value in outcomes if status == "error"]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], TargetedOutputBoundaryError)

    winning = successes[0]
    expected_paths = {request.excel_output_path}
    assert set(winning) == expected_paths
    assert all(path.is_file() for path in winning)
    workbook = load_workbook(request.excel_output_path, read_only=True)
    events_text = str(list(workbook["診斷事件"].values))
    workbook.close()
    assert (
        sum(marker in events_text for marker in ("concurrent-a", "concurrent-b")) == 1
    )
    assert set(config.output_dir.iterdir()) == {
        request.excel_output_path,
        curve_store_path(request.excel_output_path),
    }


def _write_previous_workbook(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    workbook.active.title = "XIC Results"
    workbook.active.append(["Previous analysis", 123.0])
    workbook.save(path)
    workbook.close()
    return path.read_bytes()


@pytest.mark.parametrize("existing_output", [False, True])
def test_render_failure_publishes_no_final_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing_output: bool,
) -> None:
    config, target, output = production_case(tmp_path)
    excel_path = config.output_dir / "xic_results.xlsx"
    request = build_targeted_application_request(
        config,
        [target],
        injection_order={"SampleA": 1},
        excel_output_path=excel_path,
    )
    finalized = complete_targeted_fixture(request, output)
    previous = _write_previous_workbook(excel_path) if existing_output else None

    def fail_render(*_args, output_path: Path) -> None:
        output_path.write_bytes(b"partial workbook")
        raise OSError("render failed")

    monkeypatch.setattr(
        targeted_output_boundary, "write_excel_from_run_output", fail_render
    )

    with pytest.raises(TargetedOutputBoundaryError, match="render failed"):
        publish_targeted_outputs(
            finalized,
            excel_output_path=request.excel_output_path,
            collision_policy=(
                WorkbookCollisionPolicy.REPLACE
                if existing_output
                else WorkbookCollisionPolicy.REFUSE
            ),
        )

    assert set(config.output_dir.iterdir()) == (
        {excel_path} if existing_output else set()
    )
    if previous is not None:
        assert excel_path.read_bytes() == previous
        workbook = load_workbook(excel_path, read_only=True)
        assert "XIC Results" in workbook.sheetnames
        workbook.close()


def test_commit_failure_publishes_no_workbook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=config.output_dir / "xic_results.xlsx",
        injection_order={"SampleA": 1},
    )
    finalized = complete_targeted_fixture(request, output)

    def fail_commit(_source: Path, _destination: Path) -> None:
        raise OSError("link failed")

    monkeypatch.setattr(
        targeted_output_boundary.os,
        "link",
        fail_commit,
    )

    with pytest.raises(TargetedOutputBoundaryError, match="link failed"):
        publish_targeted_outputs(finalized, excel_output_path=request.excel_output_path)

    assert not any(config.output_dir.iterdir())


def test_failed_replacement_never_moves_previous_workbook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=config.output_dir / "xic_results.xlsx",
        injection_order={"SampleA": 1},
    )
    finalized = complete_targeted_fixture(request, output)
    destination = request.excel_output_path
    original_bytes = _write_previous_workbook(destination)
    original_replace = Path.replace

    def fail_new_output(source: Path, target_path: Path) -> Path:
        if target_path == destination:
            assert destination.read_bytes() == original_bytes
            raise OSError("replacement failed")
        return original_replace(source, target_path)

    monkeypatch.setattr(Path, "replace", fail_new_output)

    with pytest.raises(TargetedOutputBoundaryError, match="replacement failed"):
        publish_targeted_outputs(
            finalized,
            excel_output_path=request.excel_output_path,
            collision_policy=WorkbookCollisionPolicy.REPLACE,
        )

    assert destination.read_bytes() == original_bytes
    assert set(destination.parent.iterdir()) == {destination}


def test_service_resolves_samples_once_and_publishes_in_injection_order(
    tmp_path: Path, monkeypatch
) -> None:
    from unittest.mock import Mock

    from xic_extractor.applications.targeted import production_workflow

    config, target, output = production_case(
        tmp_path,
        sample_names=("SampleA", "SampleB"),
        sample_peak_scales={"SampleA": 1.0, "SampleB": 2.5},
    )
    path = config.output_dir / "xic_results.xlsx"
    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=path,
        injection_order={"SampleA": 2, "SampleB": 1},
    )
    resolutions = Mock(wraps=production_workflow.read_analysis_set)
    monkeypatch.setattr(production_workflow, "read_analysis_set", resolutions)

    def acquire(*_args, **_kwargs):
        resolutions.assert_called_once()
        return output

    execution = TargetedApplicationService(acquire).execute_application(request)
    resolutions.assert_called_once()

    assert execution.published_paths == (path,)
    first, second = _workbook_rows(path)
    assert (first["SampleName"], second["SampleName"]) == ("SampleB", "SampleA")
    assert first["Area"] == pytest.approx(second["Area"] * 2.5, rel=1e-2)


def test_cancellation_after_typed_completion_never_invokes_publisher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, target, output = production_case(tmp_path)
    cancelled = False
    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=config.output_dir / "xic_results.xlsx",
        injection_order={"SampleA": 1},
        should_stop=lambda: cancelled,
    )

    monkeypatch.setattr(
        targeted_output_boundary,
        "publish_targeted_outputs",
        lambda *_args, **_kwargs: pytest.fail("cancelled run published output"),
    )

    from xic_extractor.applications.targeted import production_workflow

    complete = production_workflow.execute_targeted_production_workflow

    def finish_then_cancel(*args, **kwargs):
        nonlocal cancelled
        completed = complete(*args, **kwargs)
        cancelled = True
        return completed

    monkeypatch.setattr(
        production_workflow, "execute_targeted_production_workflow", finish_then_cancel
    )
    with pytest.raises(InterruptedError):
        TargetedApplicationService(
            lambda *_args, **_kwargs: output
        ).execute_application(request)
    assert not request.excel_output_path.exists()


def test_cancellation_during_input_preparation_skips_acquisition_and_finalization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config,
        [target],
        excel_output_path=config.output_dir / "xic_results.xlsx",
        injection_order={"SampleA": 1},
        should_stop=lambda: True,
    )
    monkeypatch.setattr(
        "xic_extractor.applications.targeted.production_workflow."
        "execute_targeted_production_workflow",
        lambda *_args: pytest.fail("cancelled run invoked finalization"),
    )

    with pytest.raises(InterruptedError):
        TargetedApplicationService(
            lambda *_args, **_kwargs: pytest.fail("cancelled run invoked acquisition")
        ).execute_application(request)
    assert not request.excel_output_path.exists()


@pytest.mark.parametrize(
    "missing_pair, istd_backfill, hint_window",
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ],
)
def test_formal_targeted_backfill_uses_confirmed_peers_and_paired_istd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    missing_pair: bool,
    istd_backfill: bool,
    hint_window: bool,
) -> None:
    data = tmp_path / "raw"
    data.mkdir()
    shifts = {
        "SampleA": 0.0,
        "SampleB": 0.02,
        "SampleC": 0.04 if istd_backfill else 0.45,
    }
    for name in shifts:
        (data / f"{name}.raw").write_bytes(name.encode())
    config = ExtractionConfig(
        data_dir=data,
        dll_dir=tmp_path,
        output_dir=tmp_path,
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )
    analyte = Target(
        label="Analyte",
        mz=250.0,
        rt_min=1.1,
        rt_max=1.4 if hint_window else 2.5,
        ppm_tol=20.0,
        neutral_loss_da=116.0474,
        nl_ppm_warn=20.0,
        nl_ppm_max=40.0,
        is_istd=istd_backfill,
        istd_pair="" if istd_backfill else "ISTD",
    )
    istd = replace(
        analyte,
        label="ISTD",
        mz=255.0,
        rt_min=analyte.rt_min - 0.1,
        rt_max=analyte.rt_max - 0.1,
        is_istd=True,
        istd_pair="",
    )

    class Raw(ScopedMs2WindowReader):
        def __init__(self, name):
            self.name = name

        def acquisition_rt_bounds(self):
            return 0.7, 2.5

        def extract_xic(self, mz, rt_min, rt_max, _ppm):
            rt = np.linspace(rt_min, rt_max, 1801)
            center = (1.35 if mz == 255.0 else 1.45) + shifts[self.name]
            scale = {"SampleA": 1000.0, "SampleB": 2000.0, "SampleC": 3000.0}[self.name]
            signal = 10 + scale * np.exp(-(((rt - center) / 0.015) ** 2))
            if self.name == "SampleC" and mz == 250.0:
                signal += 8000.0 * np.exp(-(((rt - 2.2) / 0.015) ** 2))
            if missing_pair and self.name == "SampleC" and mz == 255.0:
                signal = np.full_like(rt, 10.0)
            return rt, signal

        def iter_ms2_scans(self, rt_min, rt_max):
            for index, mz in enumerate((250.0, 255.0), 1):
                if self.name == "SampleC" and mz == 250.0:
                    continue
                rt = (1.35 if mz == 255.0 else 1.45) + shifts[self.name]
                if rt_min <= rt <= rt_max:
                    yield Ms2ScanEvent(
                        scan=Ms2Scan(
                            scan_number=index,
                            rt=rt,
                            precursor_mz=mz,
                            masses=np.array([mz - 116.0474]),
                            intensities=np.array([500.0]),
                            base_peak=500.0,
                        ),
                        parse_error=None,
                        scan_number=index,
                    )

    _install_spectral_reader(monkeypatch, Raw)
    if not (istd_backfill or missing_pair or hint_window):
        from xic_extractor.alignment.feature_rt_trend import FeatureRtTrend

        monkeypatch.setattr(
            FeatureRtTrend,
            "backfill_locations",
            lambda *_a, **_kw: pytest.fail(
                "paired analyte requested a trajectory forecast"
            ),
        )
    initial_counts = []

    def acquire(*args, **kwargs):
        output = extractor.acquire(*args, **kwargs)
        initial_counts.extend(
            file.results["Analyte"].targeted_product_projection.counted_detection
            for file in output.file_results
            if file.sample_name == "SampleC"
        )
        return output

    workbook_path = tmp_path / "backfill.xlsx"
    execution = TargetedApplicationService(acquire).execute_application(
        build_targeted_application_request(
            config,
            [analyte, istd],
            injection_order={"SampleA": 1, "SampleB": 2, "SampleC": 12},
            excel_output_path=workbook_path,
        )
    )
    accepted = [
        record
        for record in execution.report.diagnostics
        if (record.sample_name, record.target_label, record.issue)
        == ("SampleC", "Analyte", "BACKFILL_ACCEPTED")
    ]
    assert len(accepted) == (0 if missing_pair else 1)
    rows = _workbook_rows(workbook_path)
    row = next(
        r for r in rows if r["SampleName"] == "SampleC" and r["Target"] == "Analyte"
    )
    paired_identity = not (istd_backfill or missing_pair)
    counted = istd_backfill or paired_identity
    assert row["Counted Detection"] == ("TRUE" if counted else "FALSE")
    if istd_backfill:
        assert initial_counts and not any(initial_counts)
    if not missing_pair:
        assert row["RT"] == pytest.approx(1.49 if istd_backfill else 1.9, abs=0.005)
        assert row["Area"] > 0
        rendered = next(
            f for f in execution.report.file_results if f.sample_name == "SampleC"
        ).results["Analyte"]
        assert rendered.quality_flags == ()
        integration = rendered.measured_hypothesis.peak.integration
        assert row["PeakStart"] == pytest.approx(integration.rt_left_min, abs=5e-5)
        assert row["PeakEnd"] == pytest.approx(integration.rt_right_min, abs=5e-5)
        from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

        saved = next(
            r
            for r in TargetedWorkbookSource(workbook_path).records
            if r["SampleName"] == "SampleC" and r["Target"] == "Analyte"
        )
        assert (saved["依據"], saved["疑點"]) == (row["依據"], row["疑點"])
        assert row["依據"] == ("MS1 確認" if istd_backfill else "ISTD 確認")
        assert row["疑點"] == "無 MS2"
        ref = next(
            r for r in rows if r["SampleName"] == "SampleA" and r["Target"] == "Analyte"
        )
        assert row["Area"] / ref["Area"] == pytest.approx(3.0, rel=0.03)
        assert ref["Counted Detection"] == "TRUE"


def test_peak_at_istd_position_with_another_ions_mass_is_not_the_analyte(
    tmp_path, monkeypatch
):
    """No sample has analyte MS2, so only the paired ISTD can give identity.

    Analyte peaks are ``(apex RT, height, measured mass error in ppm)``. The
    two ISTDs of a sample read 3.0 and 3.5 ppm, so 3.2 ppm is the analyte and
    8.0 ppm is another ion in its XIC window, eluting 0.15 min later. In
    ``Ragged apex`` one apex scan of that ion carries no centroid.
    """
    from xic_extractor.configuration.targets import parse_target_rows

    analyte, other_ion = (1.5, 1500.0, 3.2), (1.65, 6000.0, 8.0)
    analyte_peaks = {
        "Analyte only": [analyte],
        "Other ion A": [other_ion],
        "Other ion B": [other_ion],
        "Both": [analyte, other_ion],
        "Ragged apex": [other_ion],
    }
    istd_peaks = {255.0: (1.5, 2000.0, 3.0), 260.0: (1.0, 2000.0, 3.5)}
    data = tmp_path / "raw"
    data.mkdir()
    for name in analyte_peaks:
        (data / f"{name}.raw").write_bytes(name.encode())
    config = ExtractionConfig(
        data_dir=data,
        dll_dir=tmp_path,
        output_dir=tmp_path,
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )
    targets = parse_target_rows(
        [
            dict(
                label=label,
                mz=mz,
                expected_rt_min=rt,
                cid_nl_loss_da="116.0474",
                role=role,
                istd_pair=pair,
            )
            for label, mz, rt, role, pair in (
                ("Analyte", "250", "1.5", "analyte", "ISTD"),
                ("ISTD", "255", "1.5", "istd", ""),
                ("Other ISTD", "260", "1.0", "istd", ""),
            )
        ]
    )

    class Raw(ScopedMs2WindowReader):
        def __init__(self, name):
            self.name = name

        def peaks(self, mz):
            return analyte_peaks[self.name] if mz == 250.0 else [istd_peaks[mz]]

        def acquisition_rt_bounds(self):
            return 0.5, 2.5

        def extract_xic(self, mz, rt_min, rt_max, _ppm):
            rt = np.linspace(rt_min, rt_max, 2001)
            return rt, 10 + sum(
                height * np.exp(-(((rt - apex) / 0.025) ** 2))
                for apex, height, _ in self.peaks(mz)
            )

        def ms1_centroid(self, rt, mz_min, mz_max):
            [mz] = [mz for mz in (250.0, 255.0, 260.0) if mz_min <= mz <= mz_max]
            apex, height, error = min(
                self.peaks(mz), key=lambda peak: abs(peak[0] - rt)
            )
            if self.name == "Ragged apex" and mz == 250.0 and rt > apex:
                return None
            return mz * (1 + error * 1e-6), height

        def iter_ms2_scans(self, rt_min, rt_max):
            for index, (mz, (apex, _, _)) in enumerate(istd_peaks.items(), 1):
                if rt_min <= apex <= rt_max:
                    yield Ms2ScanEvent(
                        scan=Ms2Scan(
                            scan_number=index,
                            rt=apex,
                            precursor_mz=mz,
                            masses=np.array([mz - 116.0474]),
                            intensities=np.array([500.0]),
                            base_peak=500.0,
                        ),
                        parse_error=None,
                        scan_number=index,
                    )

    _install_spectral_reader(monkeypatch, Raw)
    path = tmp_path / "mass.xlsx"
    execution = TargetedApplicationService(extractor.acquire).execute_application(
        build_targeted_application_request(
            config,
            list(targets),
            injection_order={name: i for i, name in enumerate(analyte_peaks, 1)},
            excel_output_path=path,
        )
    )
    rows = {
        row["SampleName"]: row
        for row in _workbook_rows(path)
        if row["Target"] == "Analyte"
    }
    assert {s: (r["依據"], r["Counted Detection"]) for s, r in rows.items()} == {
        "Analyte only": ("ISTD 確認", "TRUE"),
        "Other ion A": ("質量與 ISTD 不符", "FALSE"),
        "Other ion B": ("質量與 ISTD 不符", "FALSE"),
        "Both": ("ISTD 確認", "TRUE"),
        "Ragged apex": ("ISTD 確認", "TRUE"),
    }
    assert rows["Analyte only"]["RT"] == pytest.approx(1.5, abs=0.005)
    assert rows["Both"]["RT"] == pytest.approx(1.5, abs=0.005)
    assert (rows["Other ion A"]["RT"], rows["Other ion A"]["Area"]) == ("ND", "ND")
    rejections = {
        record.sample_name: record.reason
        for record in execution.report.diagnostics
        if record.issue == "OFF_ISTD_MASS"
    }
    assert rejections.keys() == {"Other ion A", "Other ion B"}
    assert "RT 1.650 min" in rejections["Other ion A"]
    assert "+5.00 ppm" in rejections["Other ion A"]
    assert "within 0.50 ppm" in rejections["Other ion A"]


def test_paired_position_rejects_remote_nl_peak_in_workbook_and_inspector(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xic_extractor.configuration.targets import parse_target_rows
    from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

    data = tmp_path / "raw"
    data.mkdir()
    for name in ("Near", "Far", "Spike"):
        (data / f"{name}.raw").write_bytes(name.encode())
    config = ExtractionConfig(
        data_dir=data,
        dll_dir=tmp_path,
        output_dir=tmp_path,
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )
    analyte, istd = parse_target_rows(
        [
            dict(
                label="Analyte",
                mz="250",
                expected_rt_min="1.5",
                cid_nl_loss_da="116.0474",
                role="analyte",
                istd_pair="ISTD",
            ),
            dict(
                label="ISTD",
                mz="255",
                expected_rt_min="1.0",
                cid_nl_loss_da="116.0474",
                role="istd",
                istd_pair="",
            ),
        ]
    )

    class Raw(ScopedMs2WindowReader):
        def __init__(self, name):
            self.name = name

        def acquisition_rt_bounds(self):
            return 0.5, 2.5

        def extract_xic(self, mz, rt_min, rt_max, _ppm):
            rt = np.linspace(rt_min, rt_max, 2001)
            center = 1.0 if mz == 255.0 else 1.5
            signal = 10 + 2000 * np.exp(-(((rt - center) / 0.025) ** 2))
            if self.name == "Spike" and mz == 250.0:
                signal = np.zeros_like(rt)
                signal[np.argmin(abs(rt - 1.5))] = 2000
                signal += 1000 * np.exp(-(((rt - 2.1) / 0.025) ** 2))
            if self.name == "Far" and mz == 250.0:
                signal += 4000 * np.exp(-(((rt - 2.1) / 0.025) ** 2))
            return rt, signal

        def iter_ms2_scans(self, rt_min, rt_max):
            for index, mz in enumerate((255.0, 250.0), 1):
                if mz == 250.0 and self.name in {"Near", "Spike"}:
                    continue
                rt = 1.0 if mz == 255.0 else 2.1
                if rt_min <= rt <= rt_max:
                    yield Ms2ScanEvent(
                        scan=Ms2Scan(
                            scan_number=index,
                            rt=rt,
                            precursor_mz=mz,
                            masses=np.array([mz - 116.0474]),
                            intensities=np.array([500.0]),
                            base_peak=500.0,
                        ),
                        parse_error=None,
                        scan_number=index,
                    )

    _install_spectral_reader(monkeypatch, Raw)
    path = tmp_path / "paired.xlsx"
    execution = TargetedApplicationService(extractor.acquire).execute_application(
        build_targeted_application_request(
            config,
            [analyte, istd],
            injection_order={"Near": 1, "Far": 2, "Spike": 3},
            excel_output_path=path,
        )
    )
    results = {
        f.sample_name: f.results["Analyte"] for f in execution.report.file_results
    }
    near, far = results["Near"], results["Far"]
    assert far.reported_rt is None
    assert far.reported_peak_area is None
    assert far.reported_peak_start is None
    assert far.reported_peak_end is None
    assert not far.targeted_product_projection.counted_detection
    [rejection] = [
        record.reason
        for record in execution.report.diagnostics
        if (record.sample_name, record.target_label, record.issue)
        == ("Far", "Analyte", "OFF_ISTD_POSITION")
    ]
    assert "RT 2.100 min" in rejection
    assert float(rejection.split("(area ")[1].split(")")[0]) > 0
    assert near.reported_rt == pytest.approx(1.5, abs=0.005)
    assert near.targeted_product_projection.counted_detection
    assert "paired_istd_identity" in near.targeted_product_projection.support_reasons
    rows = {
        row["SampleName"]: row
        for row in _workbook_rows(path)
        if row["Target"] == "Analyte"
    }
    assert rows["Far"]["Counted Detection"] == "FALSE"
    assert rows["Far"]["Area"] == "ND"
    assert rows["Far"]["RT"] == "ND"
    assert {s: (r["依據"], r["疑點"]) for s, r in rows.items()} == {
        "Near": ("ISTD 確認", "無 MS2"),
        "Far": ("偏離 ISTD 位置", None),
        "Spike": ("偏離 ISTD 位置", None),
    }
    assert rows["Spike"]["Counted Detection"] == "FALSE"
    assert rows["Spike"]["Area"] == "ND"
    assert any(
        record.sample_name == "Spike"
        and record.issue == "PAIRED_POSITION_SUPPORT_REJECTED"
        and "insufficient_original_xic_support" in record.reason
        for record in execution.report.diagnostics
    )
    from xic_extractor.output.result_labels import needs_look

    saved = {
        r["SampleName"]: r
        for r in TargetedWorkbookSource(path).records
        if r["Target"] == "Analyte"
    }
    assert [
        sample
        for sample, row in saved.items()
        if needs_look(row["依據"], row["疑點"], is_istd=False)
    ] == ["Near"]
    for sample in ("Near", "Far", "Spike"):
        assert (saved[sample]["依據"], saved[sample]["疑點"]) == (
            rows[sample]["依據"],
            rows[sample]["疑點"],
        )
    for column in ("RT", "Area", "Counted Detection"):
        assert saved["Far"][column] == rows["Far"][column]


@pytest.mark.parametrize(
    "dropout_mode", ["no_ms2", "remote_nl", "remote_nl_local_fail"]
)
def test_istd_backfill_keeps_a_drifting_target_as_one_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dropout_mode: str
) -> None:
    """A fixed Target is one identity however far its RT drifts over the run."""
    mz, loss = 255.0, 116.0474
    apex = {"S1": 1.0, "S2": 1.8, "S3": 2.6, "S4": 3.4, "S5": 4.2}
    data = tmp_path / "raw"
    data.mkdir()
    for name in apex:
        (data / f"{name}.raw").write_bytes(name.encode())
    config = ExtractionConfig(
        data_dir=data,
        dll_dir=tmp_path,
        output_dir=tmp_path,
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )
    istd = Target(
        label="ISTD",
        mz=mz,
        rt_min=0.5,
        rt_max=4.7,
        ppm_tol=20.0,
        neutral_loss_da=loss,
        nl_ppm_warn=20.0,
        nl_ppm_max=40.0,
        is_istd=True,
        istd_pair="",
    )

    analyte = replace(
        istd, label="Analyte", mz=mz - 4.0, is_istd=False, istd_pair=istd.label
    )

    class Raw(ScopedMs2WindowReader):
        def __init__(self, name):
            self.name = name

        def acquisition_rt_bounds(self):
            return 0.5, 4.7 if dropout_mode == "no_ms2" else 10.2

        def extract_xic(self, _mz, rt_min, rt_max, _ppm):
            rt = np.linspace(rt_min, rt_max, 2401)
            intensity = 10 + 5000.0 * np.exp(-(((rt - apex[self.name]) / 0.02) ** 2))
            if self.name == "S3" and dropout_mode != "no_ms2":
                intensity += 5000.0 * np.exp(-(((rt - 9.7) / 0.02) ** 2))
            return rt, intensity

        def iter_ms2_scans(self, rt_min, rt_max):
            rt = apex[self.name]
            if self.name != "S3" and rt_min <= rt <= rt_max:
                yield Ms2ScanEvent(
                    scan=Ms2Scan(
                        scan_number=1,
                        rt=rt,
                        precursor_mz=mz,
                        masses=np.array([mz - loss]),
                        intensities=np.array([500.0]),
                        base_peak=500.0,
                    ),
                    parse_error=None,
                    scan_number=1,
                )

            if self.name == "S3" and dropout_mode != "no_ms2":
                yield Ms2ScanEvent(
                    Ms2Scan(
                        1, 9.7, mz, np.array([mz - loss]), np.array([500.0]), 500.0
                    ),
                    None,
                    1,
                )
                if dropout_mode == "remote_nl_local_fail":
                    yield Ms2ScanEvent(
                        Ms2Scan(2, rt, mz, np.array([110.0]), np.array([500.0]), 500.0),
                        None,
                        2,
                    )

    _install_spectral_reader(monkeypatch, Raw)
    workbook_path = tmp_path / "drift.xlsx"
    acquired = {}

    def acquire(*args, **kwargs):
        output = extractor.acquire(*args, **kwargs)
        acquired.update(
            {f.sample_name: f.results[istd.label] for f in output.file_results}
        )
        return output

    execution = TargetedApplicationService(acquire).execute_application(
        build_targeted_application_request(
            config,
            [istd, analyte],
            injection_order={name: order for order, name in enumerate(apex, 1)},
            excel_output_path=workbook_path,
        )
    )
    source = acquired["S3"]
    assert source.reported_rt == pytest.approx(2.6, abs=0.01)
    assert not source.selected_cid_nl_supported
    assert target_extraction.credible_istd_anchor_rt(source) is None
    assert [
        record.sample_name
        for record in execution.report.diagnostics
        if record.target_label == istd.label and record.issue == "BACKFILL_ACCEPTED"
    ] == ["S3"]
    if dropout_mode != "no_ms2":
        assert not source.cid_nl_relations.supported_candidate_indexes
    rows = {
        (row["SampleName"], row["Target"]): row for row in _workbook_rows(workbook_path)
    }
    assert rows["S3", istd.label]["Counted Detection"] == "TRUE"
    assert rows["S3", istd.label]["RT"] == pytest.approx(2.6, abs=0.01)
    published = next(
        f for f in execution.report.file_results if f.sample_name == "S3"
    ).results[istd.label]
    assert not published.selected_cid_nl_supported
    assert published.candidate_ms2_evidence.nl_status == (
        "NL_FAIL" if dropout_mode == "remote_nl_local_fail" else "NO_MS2"
    )
    assert rows["S3", analyte.label]["Counted Detection"] == "TRUE"
    paired = next(
        f for f in execution.report.file_results if f.sample_name == "S3"
    ).results[analyte.label]
    assert not paired.selected_cid_nl_supported
    assert "paired_istd_identity" in paired.targeted_product_projection.support_reasons


@pytest.mark.parametrize("cancelled", [False, True])
def test_publication_without_destination_or_after_cancellation_writes_nothing(
    tmp_path: Path, cancelled: bool
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config, [target], injection_order={"SampleA": 1}
    )
    completed = complete_targeted_fixture(request, output)
    publication = publish_targeted_outputs(
        completed,
        excel_output_path=config.output_dir / "xic_results.xlsx" if cancelled else None,
        should_cancel=lambda: cancelled,
    )
    assert publication == ()
    assert not config.output_dir.exists()


@pytest.mark.parametrize("existing_output", [False, True])
def test_cancellation_during_render_prevents_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_output: bool
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config, [target], injection_order={"SampleA": 1}
    )
    completed = complete_targeted_fixture(request, output)
    destination = config.output_dir / "xic_results.xlsx"
    previous = _write_previous_workbook(destination) if existing_output else None
    render = targeted_output_boundary.write_excel_from_run_output
    cancelled = False

    def render_then_cancel(*args, **kwargs) -> None:
        nonlocal cancelled
        render(*args, **kwargs)
        cancelled = True

    monkeypatch.setattr(
        targeted_output_boundary, "write_excel_from_run_output", render_then_cancel
    )
    publication = publish_targeted_outputs(
        completed,
        excel_output_path=destination,
        collision_policy=(
            WorkbookCollisionPolicy.REPLACE
            if existing_output
            else WorkbookCollisionPolicy.REFUSE
        ),
        should_cancel=lambda: cancelled,
    )

    assert publication == ()
    assert set(config.output_dir.iterdir()) == (
        {destination} if existing_output else set()
    )
    if previous is not None:
        assert destination.read_bytes() == previous


@pytest.mark.windows_only
@pytest.mark.skipif(
    sys.platform != "win32", reason="Windows denies replacing an open workbook"
)
def test_windows_open_workbook_rejects_replacement_without_losing_previous_bytes(
    tmp_path: Path,
) -> None:
    config, target, output = production_case(tmp_path)
    request = build_targeted_application_request(
        config, [target], injection_order={"SampleA": 1}
    )
    completed = complete_targeted_fixture(request, output)
    destination = config.output_dir / "xic_results.xlsx"
    old = _write_previous_workbook(destination)
    with destination.open("rb"):
        with pytest.raises(TargetedOutputBoundaryError) as error:
            publish_targeted_outputs(
                completed,
                excel_output_path=destination,
                collision_policy=WorkbookCollisionPolicy.REPLACE,
            )
    assert isinstance(error.value.__cause__, PermissionError)
    assert destination.read_bytes() == old
    assert set(config.output_dir.iterdir()) == {destination}


def test_explicit_replay_path_does_not_use_default_output_directory(tmp_path):
    config, target, output = production_case(tmp_path)
    unavailable = tmp_path / "not-a-directory"
    unavailable.write_text("leave me alone")
    path = tmp_path / "delivery" / "results.xlsx"
    previous = _write_previous_workbook(path)
    request = build_targeted_application_request(
        replace(config, output_dir=unavailable),
        [target],
        injection_order={"SampleA": 1},
        excel_output_path=path,
        collision_policy=WorkbookCollisionPolicy.REPLACE,
    )

    batch = TargetedApplicationService(lambda *_a, **_kw: output).execute_application(
        request
    )

    assert batch.published_paths == (path,)
    assert path.read_bytes() != previous
    (row,) = _workbook_rows(path)
    assert row["SampleName"] == "SampleA"
    assert row["Area"] > 0
    assert unavailable.read_text() == "leave me alone"
