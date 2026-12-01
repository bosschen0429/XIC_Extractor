from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.raw_header_fakes import install_fake_raw_headers
from tests.targeted_fixtures import ScopedMs2WindowReader
from tests.targeted_production_workflow_fixtures import (
    _config,
    _target,
    production_case,
    with_method_universe,
)
from xic_extractor.applications.targeted import production_workflow
from xic_extractor.applications.targeted.application import (
    build_targeted_application_request,
)
from xic_extractor.applications.targeted.production_workflow import (
    execute_targeted_production_workflow,
)
from xic_extractor.extraction import pipeline as extraction_pipeline
from xic_extractor.extraction import (
    targeted_cid_nl_assessment,
)
from xic_extractor.extraction.targeted_inputs import (
    THERMO_RAW_ACQUISITION_FORMAT,
    THERMO_RAW_OBSERVATION_NAMESPACE,
)
from xic_extractor.ms2_scan_models import Ms2Scan, Ms2ScanEvent
from xic_extractor.peak_detection.physical_peak_evaluation import (
    evaluate_physical_peak,
    prepare_physical_signal,
)
from xic_extractor.processing_identity import (
    AcquisitionSourceExpectation,
    build_local_acquisition_source_identity,
)


@pytest.fixture(autouse=True)
def _placeholder_raw_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_raw_headers(monkeypatch)


@pytest.mark.parametrize("neutral_loss", [None, 116.0474])
def test_unavailable_istd_alternate_does_not_block_workbook_publication(
    tmp_path: Path, monkeypatch, neutral_loss: float | None
) -> None:
    from contextlib import nullcontext

    from openpyxl import load_workbook

    from xic_extractor.applications.targeted.application import (
        TargetedApplicationService,
    )

    config = _config(tmp_path)
    config.data_dir.mkdir()
    (config.data_dir / "SampleA.raw").write_bytes(b"placeholder")
    target = replace(
        _target(),
        label="ISTD",
        is_istd=True,
        rt_min=8.5,
        rt_max=9.5,
        neutral_loss_da=neutral_loss,
        nl_ppm_warn=20.0 if neutral_loss is not None else None,
        nl_ppm_max=40.0 if neutral_loss is not None else None,
    )

    class Raw(ScopedMs2WindowReader):
        scan_rt = 9.0

        def acquisition_rt_bounds(self):
            return 8.5, 9.5

        def extract_xic(self, *_args):
            rt = np.linspace(8.5, 9.5, 1001)
            raw = 10.0 + 1000.0 * np.exp(-0.5 * ((rt - 9.0) / 0.2) ** 2)
            raw[3] += 10000.0
            return rt, raw

        def iter_ms2_scans(self, *_args):
            if neutral_loss is not None:
                yield Ms2ScanEvent(
                    scan=Ms2Scan(
                        scan_number=1,
                        rt=self.scan_rt,
                        precursor_mz=target.mz,
                        masses=np.array([target.mz - neutral_loss]),
                        intensities=np.array([1000.0]),
                        base_peak=1000.0,
                    ),
                    parse_error=None,
                    scan_number=1,
                )

    monkeypatch.setattr(extraction_pipeline, "preflight_raw_reader", lambda _path: [])
    monkeypatch.setattr(
        "xic_extractor.extraction.target_extraction.open_raw",
        lambda *_args, **_kwargs: nullcontext(Raw()),
    )
    acquired = []
    assessments = []
    mint_assessment = targeted_cid_nl_assessment.mint_cid_nl_method_assessment

    def record_assessment(**kwargs):
        assessment = mint_assessment(**kwargs)
        assessments.append(assessment)
        return assessment

    monkeypatch.setattr(
        targeted_cid_nl_assessment,
        "mint_cid_nl_method_assessment",
        record_assessment,
    )

    def acquire(*args, **kwargs):
        output = extraction_pipeline.run_pipeline(*args, **kwargs)
        acquired.append(output.file_results[0].results[target.label])
        return output

    workbook_path = tmp_path / "istd.xlsx"
    execution = TargetedApplicationService(runner=acquire).execute_application(
        build_targeted_application_request(
            config,
            [target],
            injection_order={"SampleA": 1},
            excel_output_path=workbook_path,
        )
    )
    source = acquired[0]
    assert source.context_admissible_candidate_indexes is not None
    assert any(e.state != "available" for e in source.candidate_physical_evaluations)
    published = execution.active_output.file_results[0].results[target.label]
    assert published.reported_rt == pytest.approx(9.0, abs=0.01)
    assert published.reported_peak_area == pytest.approx(source.reported_peak_area)
    assert (
        published.candidate_physical_evaluations
        == source.candidate_physical_evaluations
    )
    assert published.cid_nl_relations == source.cid_nl_relations
    if neutral_loss is None:
        assert assessments == []
    else:
        assessment = assessments[0]
        assert len(assessment.candidate_peaks) == len(
            source.context_admissible_candidate_indexes
        )
        assert all(
            peak.physical_evaluation.state == "available"
            for peak in assessment.candidate_peaks
        )
        assert len(assessment.evidence_observations) == 1
        assert len(assessment.individual_support_refs) == 1
    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        rows = list(workbook["XIC Results"].values)
    finally:
        workbook.close()
    row = dict(zip(rows[0], rows[1], strict=True))
    assert row["Area"] == round(published.reported_peak_area, 2)
    assert row["RT"] == round(published.reported_rt, 4)


def test_publication_uses_final_peak_evidence_not_stale_selected_summary(tmp_path):
    from xic_extractor.output.messages import DiagnosticRecord

    config, target, output = production_case(
        tmp_path, sample_names=("SampleA", "SampleB")
    )
    first = output.file_results[0].results[target.label]
    first_answer = first.candidate_ms2_evidence
    assert first_answer is not None and first_answer.nl_match
    second = output.file_results[1].results[target.label]
    second_answer = second.candidate_ms2_evidence
    assert second_answer is not None and second_answer.best_product_evidence is not None
    outside = second.reported_peak_end + 0.15
    second = with_method_universe(
        replace(
            second,
            candidate_ms2_evidence=replace(
                second_answer,
                best_product_evidence=replace(
                    second_answer.best_product_evidence,
                    scan=replace(
                        second_answer.best_product_evidence.scan, rt_min=outside
                    ),
                ),
            ),
        ),
        target,
    )
    output.file_results[0].results[target.label] = replace(
        first,
        candidate_ms2_evidence=second.candidate_ms2_evidence,
    )
    output.file_results[1].results[target.label] = replace(
        second,
        candidate_ms2_evidence=first_answer,
    )
    output.diagnostics.append(
        DiagnosticRecord("SampleA", target.label, "NO_MS2", "stale")
    )
    request = build_targeted_application_request(
        config,
        [target],
        injection_order={"SampleA": 1, "SampleB": 2},
    )
    completed = execute_targeted_production_workflow(request, output)
    published = completed.publication_output
    first_final, second_final = [
        f.results[target.label] for f in published.file_results
    ]
    assert first_final.nl_token == "OK"
    assert first_final.selected_cid_nl_supported
    assert second_final.nl_token == "NO_MS2"
    assert not second_final.selected_cid_nl_supported
    nl_records = [d for d in published.diagnostics if d.issue in {"NL_FAIL", "NO_MS2"}]
    assert [d.sample_name for d in nl_records] == ["SampleB"]
    assert "stale" not in nl_records[0].reason


def test_reordered_acquisition_results_bind_by_raw_sample_identity(
    tmp_path: Path,
) -> None:
    config, target, output = production_case(
        tmp_path,
        sample_names=("SampleA", "SampleB"),
    )
    output.file_results.reverse()

    finalized = execute_targeted_production_workflow(
        build_targeted_application_request(
            config,
            [target],
            injection_order={"SampleA": 1, "SampleB": 2},
        ),
        output,
    )

    assert [
        (sample.raw_stem, sample.sample_name)
        for sample in finalized[0].canonical_samples
    ] == [("SampleA", "SampleA"), ("SampleB", "SampleB")]


def test_acquisition_boundary_stamps_ms2_source_identity(tmp_path: Path) -> None:
    config, target, output = production_case(tmp_path)
    extraction = output.file_results[0].results[target.label]
    candidate = extraction.candidate_ms2_evidence
    assert candidate is not None
    product = candidate.best_product_evidence
    assert product is not None
    output.file_results[0].results[target.label] = with_method_universe(
        replace(
            extraction,
            candidate_ms2_evidence=replace(
                candidate,
                best_product_evidence=replace(product, acquisition_source_id=""),
            ),
        ),
        target,
    )
    source = build_local_acquisition_source_identity(
        config.data_dir / "SampleA.raw",
        acquisition_format=THERMO_RAW_ACQUISITION_FORMAT,
        observation_namespace=THERMO_RAW_OBSERVATION_NAMESPACE,
    )
    stat = (config.data_dir / "SampleA.raw").stat()
    expectation = AcquisitionSourceExpectation(
        source=source,
        path_identity=(
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        ),
    )

    bound = extraction_pipeline._bind_acquisition_sources(
        output,
        {"SampleA": expectation},
    )

    bound_candidate = bound.file_results[0].results[target.label].candidate_ms2_evidence
    assert bound_candidate is not None
    bound_product = bound_candidate.best_product_evidence
    assert bound_product is not None
    assert bound_product.acquisition_source_id == source.acquisition_source_id


def test_reported_peak_quality_replaces_only_peak_local_reasons() -> None:
    from xic_extractor.output.targeted_product_model import TargetedProductProjection

    rt = np.linspace(0.0, 10.0, 1001)
    captured = evaluate_physical_peak(
        prepare_physical_signal(rt, 100 + 1000 * np.exp(-(((rt - 3.0) / 0.2) ** 2))),
        query_rt_min=3.0,
    )
    reported = evaluate_physical_peak(
        prepare_physical_signal(rt, 100 + 1500 * np.exp(-(((rt - 5.0) / 0.2) ** 2))),
        query_rt_min=5.0,
    )
    assert reported.state == "available"
    original = TargetedProductProjection(
        "detected_flagged",
        True,
        "old peak concern",
        review_reasons=("trace_morphology_review", "sample_review"),
        conflict_reasons=("hard_local_quality_conflict", "sample_conflict"),
    )
    updated = production_workflow._projection_with_reported_peak_quality(
        original,
        captured=captured,
        reported=reported,
    )
    assert updated.review_reasons == ("sample_review",)
    assert updated.conflict_reasons == ("sample_conflict",)
    assert original.review_reasons[0] == "trace_morphology_review"
    assert updated.counted_detection == original.counted_detection
    assert reported.integration is not None


def test_same_reported_peak_keeps_its_quality_reasons(tmp_path: Path) -> None:
    config, target, output = production_case(tmp_path)
    result = output.file_results[0].results[target.label]
    projection = replace(
        result.targeted_product_projection,
        review_reasons=("trace_morphology_review", "sample_review"),
    )
    updated = production_workflow._projection_with_reported_peak_quality(
        projection,
        captured=result.physical_evaluation,
        reported=result.physical_evaluation,
    )
    assert updated.review_reasons == projection.review_reasons


@pytest.mark.parametrize("same_peak", [True, False])
def test_backfill_keeps_peak_shape_review_of_the_peak_it_accepts(same_peak):
    """Backfill that accepts the captured peak reports that peak, so its shape
    review stays a doubt on the counted cell; another peak drops it."""
    from types import SimpleNamespace

    from xic_extractor.extraction.targeted_product_projection import (
        build_targeted_product_projection,
    )
    from xic_extractor.output.result_labels import doubt_labels
    from xic_extractor.output.targeted_product_model import TargetedProductContext

    def evaluation(apex):
        return SimpleNamespace(
            prepared="trace", answer=SimpleNamespace(selected_segment=apex)
        )

    captured = build_targeted_product_projection(
        TargetedProductContext(role="Analyte", neutral_loss_required=True),
        rt=8.0,
        area=100.0,
        support_reasons=("ms1_peak_present", "trace_coherent"),
        review_reasons=("missing_ms2_not_observed", "trace_morphology_review"),
        not_counted_reasons=("missing_ms2_policy_not_counted",),
    )
    reported = production_workflow._projection_with_reported_peak_quality(
        captured,
        captured=evaluation(8.0),
        reported=evaluation(8.0 if same_peak else 8.3),
    )
    counted = build_targeted_product_projection(
        TargetedProductContext(role="Analyte", neutral_loss_required=True),
        rt=8.0,
        area=100.0,
        backfill_supported=True,
        paired_istd_identity=True,
        support_reasons=reported.support_reasons,
        review_reasons=reported.review_reasons,
        not_counted_reasons=reported.not_counted_reasons,
    )
    row = {
        "Counted Detection": "TRUE",
        "RT": 8.0,
        "Area": 100.0,
        "NL": "NO_MS2",
        "Projection Review Reasons": ";".join(counted.review_reasons),
        "Projection Not Counted Reasons": ";".join(counted.not_counted_reasons),
    }

    assert counted.counted_detection is True
    assert ("峰形不完整" in doubt_labels(row, "ISTD 位置")) is same_peak
