from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.raw_header_fakes import install_fake_raw_headers
from tests.target_extraction_fixtures import extraction_config as _config
from tests.target_extraction_fixtures import extraction_target as _target
from xic_extractor.applications.targeted.application import (
    build_canonical_targeted_application_service,
    build_targeted_application_request,
)
from xic_extractor.configuration.models import ConfigError
from xic_extractor.processing_identity import build_local_acquisition_source_identity


@pytest.fixture(autouse=True)
def _placeholder_raw_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_raw_headers(monkeypatch)


_OPEN_RAW_SEAM = "xic_extractor.extraction.target_extraction.open_raw"


@pytest.fixture(autouse=True)
def _disable_reader_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "xic_extractor.raw.reader.preflight_raw_reader",
        lambda _dll_dir: [],
    )


@pytest.mark.parametrize(
    "pair_state",
    [
        "unpaired",
        "no_signal",
        "untrusted",
        "credible",
        "reference_impulse",
        "shape_review",
        "same_reference",
    ],
)
def test_run_no_nl_reference_selects_each_samples_component(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pair_state: str
) -> None:
    from xic_extractor import extractor

    config = _config(tmp_path)
    target = replace(_target("Analyte", neutral_loss_da=None), rt_min=7.5, rt_max=10.5)
    expected = {"SampleA": (9.0, 1000.0), "SampleB": (9.1, 2500.0)}
    targets = [target]
    if pair_state == "reference_impulse":
        target = replace(target, rt_min=7.9, rt_max=10.9)
        targets = [target]
    if pair_state == "same_reference":
        targets.append(replace(target, label="SameReference"))
    if pair_state in {"no_signal", "untrusted", "credible"}:
        target = replace(target, istd_pair="ISTD")
        targets = [target]
        targets.append(
            replace(
                target,
                label="ISTD",
                mz=261.1,
                rt_min=6.5,
                rt_max=9.5,
                is_istd=True,
                istd_pair="",
            )
        )
    if pair_state in {"credible"}:
        expected = {"SampleA": (9.3, 1000.0), "SampleB": (9.4, 2500.0)}
    for sample in expected:
        (config.data_dir / f"{sample}.raw").write_bytes(sample.encode())

    class Raw:
        def acquisition_rt_bounds(self):
            return 0.0, 18.0

        def __init__(self, sample: str) -> None:
            self.sample = sample

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def ms1_centroid(self, *_args: object) -> None:
            return None

        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            acquired_rt = np.arange(0.0, 18.0025, 0.0025)
            rt = acquired_rt[(acquired_rt >= rt_min) & (acquired_rt <= rt_max)]
            apex, height = expected[self.sample]
            if mz == 261.1:
                if pair_state == "no_signal":
                    return rt, np.zeros_like(rt)
                if pair_state == "untrusted":
                    signal = np.zeros_like(rt)
                    signal[np.argmin(np.abs(rt - 8.3))] = height * 10
                    return rt, signal
                istd_peak = height * np.exp(-0.5 * ((rt - (apex - 1.0)) / 0.06) ** 2)
                return rt, 1.0 + istd_peak
            width = (
                np.where(rt < apex, 0.04, 0.2) if pair_state == "shape_review" else 0.06
            )
            signal = height * np.exp(-0.5 * ((rt - apex) / width) ** 2)
            if pair_state == "reference_impulse":
                signal[np.abs(rt - apex) > 0.2] = 0.0
                signal[np.argmin(np.abs(rt - (apex + 0.4)))] = height * 10
                return rt, signal
            other_apex = apex - 0.3 if pair_state in {"credible"} else apex + 1.0
            interferent = height * 4 * np.exp(-0.5 * ((rt - other_apex) / 0.06) ** 2)
            return rt, 1.0 + signal + interferent

        def iter_ms2_scans(self, rt_min, rt_max):
            pytest.fail("no-NL must not query MS2")

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda path, _dll, **_kwargs: Raw(path.stem))
    output = build_canonical_targeted_application_service(extractor.acquire).execute(
        build_targeted_application_request(config, targets)
    )

    assert {file.sample_name for file in output.file_results} == set(expected)
    assert all(file.error is None for file in output.file_results)
    areas = {}
    for file in output.file_results:
        result = file.results[target.label]
        reference_apex = expected[file.sample_name][0]
        measured_apex = reference_apex
        assert result.reported_rt == pytest.approx(measured_apex, abs=0.03)
        if pair_state == "credible":
            anchor_rt = reference_apex - 1.0
            assert result.peak_result.paired_istd_anchor_rt == pytest.approx(anchor_rt)
            assert result.reported_peak_start < measured_apex
            assert result.reported_peak_end > reference_apex
            single_lobe_area = (
                expected[file.sample_name][1] * 0.06 * np.sqrt(2 * np.pi) * 60
            )
            assert result.reported_peak_start > reference_apex - 0.15
            assert result.reported_peak_area == pytest.approx(
                single_lobe_area, rel=0.08
            )
        if pair_state == "shape_review":
            projection = result.targeted_product_projection
            assert projection is not None and projection.counted_detection
            assert projection.product_state == "detected_flagged"
            assert "trace_morphology_review" in projection.review_reasons
        if pair_state == "same_reference":
            other = file.results["SameReference"]
            assert other.reported_rt == result.reported_rt
            assert other.reported_peak_area == result.reported_peak_area
        if pair_state in {"no_signal", "untrusted"}:
            assert result.peak_result.paired_istd_anchor_rt is None
        physical = result.physical_evaluation
        assert physical is not None and physical.answer.selected_segment is not None
        assert result.reported_peak_area == pytest.approx(
            physical.answer.selected_segment.area_counts_seconds
        )
        assert (
            result.reported_peak_start == physical.answer.selected_segment.left_rt_min
        )
        assert result.reported_peak_end == physical.answer.selected_segment.right_rt_min
        areas[file.sample_name] = result.reported_peak_area
    assert areas["SampleB"] == pytest.approx(areas["SampleA"] * 2.5, rel=0.01)


def test_acquire_opens_only_selected_raw_with_expected_source(tmp_path, monkeypatch):
    from xic_extractor import extractor

    config = _config(tmp_path)
    selected = config.data_dir / "Selected.raw"
    selected.touch()
    (config.data_dir / "Other.raw").touch()
    source = build_local_acquisition_source_identity(selected)
    opened = []

    def open_raw(path, dll_dir, *, expected_acquisition_source, mass_recalibration):
        opened.append((path, dll_dir, expected_acquisition_source))
        return nullcontext(object())

    monkeypatch.setattr(_OPEN_RAW_SEAM, open_raw)
    output = extractor.acquire(
        config,
        [],
        raw_paths=(selected,),
        acquisition_sources_by_sample={"Selected": source},
    )

    assert opened == [(selected, config.dll_dir, source)]
    assert [file.sample_name for file in output.file_results] == ["Selected"]
    assert output.diagnostics == []


@pytest.mark.parametrize("backend", ["thread", "process"])
def test_acquire_rejects_missing_source_before_dispatch(tmp_path, backend):
    from xic_extractor import extractor

    config = _config(tmp_path)
    config = replace(config, execution=replace(config.execution, backend=backend))
    selected = config.data_dir / "Selected.raw"
    selected.touch()
    with pytest.raises(
        ConfigError, match="Selected[.]raw.*no expected acquisition source"
    ):
        extractor.acquire(
            config, [], raw_paths=(selected,), acquisition_sources_by_sample={}
        )


def test_per_file_result_primitive_captures_file_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xic_extractor.extraction.target_extraction import extract_raw_file_result

    config = _config(tmp_path)
    raw_path = config.data_dir / "Bad.raw"
    raw_path.write_text("", encoding="utf-8")
    targets = [_target("Analyte", neutral_loss_da=None)]

    def locked(*args, **kwargs):
        raise RuntimeError("file locked")

    monkeypatch.setattr(_OPEN_RAW_SEAM, locked)
    result = extract_raw_file_result(
        2,
        config,
        targets,
        raw_path,
    )

    assert result.raw_index == 2
    assert result.sample_name == "Bad"
    assert result.file_result.error is not None
    assert "file locked" in result.file_result.error
    assert result.diagnostics[0].issue == "FILE_ERROR"
