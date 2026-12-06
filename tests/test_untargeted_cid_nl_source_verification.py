"""Source freshness and run-spec reuse at planning/runtime boundaries."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

import xic_extractor.discovery.processing_run_spec_adapter as processing_spec_adapter
import xic_extractor.processing_identity as identity_owner
import xic_extractor.raw.source_binding as raw_source_binding_owner
from tests.cid_nl_raw_fixture import TEST_PROFILE, _settings
from tests.cid_nl_runtime_fixtures import (
    install_runtime_raws,
    prepare_persisted_discovery_plan,
)
from tests.execution_fixtures import in_process_execution
from tests.untargeted_cid_nl_batch_runtime_fixtures import _nearby_subject_candidates
from tests.untargeted_partition_fixtures import project_composed_child
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.discovery.processing_run_spec_adapter import (
    fingerprint_acquisition_sources,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution.execution import (
    execute_untargeted_plan,
)


def _source_verification_inputs(tmp_path: Path):
    path = tmp_path / "S1.synthetic"
    path.write_bytes(b"source-verification:S1")
    settings = replace(_settings(), precursor_mz_tolerance_ppm=1.0)
    raw, candidates = _nearby_subject_candidates(
        path,
        settings=settings,
    )
    return (
        path,
        raw,
        dict(
            raw_paths=(path,),
            sample_metadata=(
                SampleMetadata(
                    sample_name="S1",
                    raw_stem="S1",
                    injection_order=1,
                    sample_role="sample",
                ),
            ),
            settings=settings,
            peaks_by_sample={"S1": candidates},
            dll_dir=tmp_path,
            signal_processing_profile=TEST_PROFILE,
        ),
    )


def test_production_reuses_source_verification_across_runtime_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, raw, arguments = _source_verification_inputs(tmp_path)
    fingerprints = []
    fingerprint = identity_owner.fingerprint_file_content

    def count_fingerprint(source, **kwargs):
        fingerprints.append(source)
        return fingerprint(source, **kwargs)

    plan = prepare_persisted_discovery_plan(**arguments, root=tmp_path / "persisted")
    monkeypatch.setattr(identity_owner, "fingerprint_file_content", count_fingerprint)
    monkeypatch.setattr(
        raw_source_binding_owner, "fingerprint_file_content", count_fingerprint
    )
    opened = install_runtime_raws(
        monkeypatch, sources_by_path={path: raw}, tmp_path=tmp_path
    )
    execute_untargeted_plan(
        plan,
        output_dir=tmp_path / "out",
        alignment_config=AlignmentConfig(),
        max_partition_jobs=1,
        project_child=project_composed_child,
        execution=in_process_execution(),
    )
    assert len(opened[path]) == len(plan.subject_batch.subjects) > 1
    assert fingerprints == []


def test_run_spec_expectation_rejects_change_after_fingerprint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "S1.synthetic"
    path.write_bytes(b"original")
    build_source = processing_spec_adapter.build_local_acquisition_source_identity

    def change_after_fingerprint(source_path, **kwargs):
        source = build_source(source_path, **kwargs)
        path.write_bytes(b"changed-during-run-spec-preparation")
        return source

    monkeypatch.setattr(
        processing_spec_adapter,
        "build_local_acquisition_source_identity",
        change_after_fingerprint,
    )
    with pytest.raises(identity_owner.IdentityContractError, match="changed during"):
        fingerprint_acquisition_sources((path,))


@pytest.mark.parametrize("change", ["edit", "replace"])
def test_production_rejects_source_change_after_input_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    path, raw, arguments = _source_verification_inputs(tmp_path)
    plan = prepare_persisted_discovery_plan(**arguments, root=tmp_path / "persisted")
    if change == "edit":
        path.write_bytes(b"changed-before-runtime")
    else:
        replacement = tmp_path / "replacement.synthetic"
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
    install_runtime_raws(monkeypatch, sources_by_path={path: raw}, tmp_path=tmp_path)
    with pytest.raises(RuntimeError, match="failed before batch publication"):
        execute_untargeted_plan(
            plan,
            output_dir=tmp_path / "failed-output",
            alignment_config=AlignmentConfig(),
            project_child=project_composed_child,
            execution=in_process_execution(),
        )
