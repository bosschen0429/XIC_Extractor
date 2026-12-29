from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.alignment_pipeline_helpers import write_batch
from tests.discovery_worker_fixtures import (
    _alignment_outputs,
)
from xic_extractor.applications.untargeted.full_analysis import (
    FullAnalysisRequest,
    UntargetedAnalysis,
)
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.presets import load_preset
from xic_extractor.samples.metadata import SampleMetadata


def _execute(request: FullAnalysisRequest) -> dict[str, Any]:
    return UntargetedAnalysis(
        request, progress=lambda *_args: None, should_cancel=lambda: False
    ).execute()


def _full_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    **fields: Any,
) -> tuple[FullAnalysisRequest, dict[str, Any]]:
    """A one-RAW complete analysis whose Discovery stage is faked."""
    import xic_extractor.applications.untargeted.full_analysis as module

    index_path = write_batch(tmp_path, ("A",))
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)
    raw_path = raw_dir / "A.raw"
    raw_path.write_bytes(b"raw")
    captured_discovery: dict[str, Any] = {}

    def fake_run_discovery_batch(run_spec: Any, **kwargs: Any) -> SimpleNamespace:
        captured_discovery.update(kwargs, run_spec=run_spec)
        return SimpleNamespace(store=index_path, missing_sources=())

    monkeypatch.setattr(
        module,
        "read_analysis_set",
        lambda _raw_dir, _dll_dir, samples, **_kwargs: SimpleNamespace(
            raw_paths=(raw_path,),
            sample_metadata=samples
            or (SampleMetadata("A", "A", sample_role="sample"),),
        ),
    )
    monkeypatch.setattr(module, "run_discovery_batch", fake_run_discovery_batch)
    values: dict[str, Any] = {
        "preset": "dna_dr",
        "tuning_overrides": {},
        "raw_dir": raw_dir,
        "dll_dir": tmp_path / "dll",
        "output_dir": tmp_path / "out",
        "execution_profile": ExecutionProfile(parallel_workers=3, alignment_workers=2),
    }
    values.update(fields)
    return FullAnalysisRequest(**values), captured_discovery


def test_alignment_interruption_propagates_from_execute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import xic_extractor.applications.untargeted.full_analysis as module

    request, _discovery = _full_request(tmp_path, monkeypatch)
    monkeypatch.setattr(
        module,
        "run_untargeted_application",
        lambda request, context=None, **_kwargs: (_ for _ in ()).throw(
            InterruptedError("Alignment cancelled before output publication")
        ),
    )

    with pytest.raises(InterruptedError, match="cancelled"):
        _execute(request)


def test_full_uses_preset_snapshot_after_source_is_deleted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import xic_extractor.applications.untargeted.full_analysis as module

    preset_path = tmp_path / "custom.toml"
    preset_path.write_text(
        'name = "Custom"\n'
        'description = "Bound before execution"\n'
        'combine_mode = "single"\n\n'
        '[[tag]]\nstrategy = "neutral_loss"\nname = "TEST"\nvalue = 100.0\n',
        encoding="utf-8",
    )
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        module,
        "run_untargeted_application",
        lambda request, context=None, **kwargs: (
            captured.update(request=request, context=context) or _alignment_outputs()
        ),
    )
    request, _discovery = _full_request(
        tmp_path,
        monkeypatch,
        preset=str(preset_path),
        preset_snapshot=load_preset(preset_path),
    )
    preset_path.unlink()

    _execute(request)

    assert "request" in captured
