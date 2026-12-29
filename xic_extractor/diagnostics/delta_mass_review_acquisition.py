"""Acquire selected Delta Mass review windows without re-running Discovery."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import fields, replace
from pathlib import Path

from xic_extractor.alignment_explanation.errors import RawFolderError
from xic_extractor.configuration.mass_recalibration import (
    VENDOR_MASS_RECALIBRATION_RESULT,
    MassRecalibration,
)
from xic_extractor.configuration.neutral_loss_profile import NeutralLossMassPolicy
from xic_extractor.diagnostics.delta_mass_review_data import (
    DeltaMassReview,
    ReviewCandidate,
    ReviewNlMethod,
)
from xic_extractor.diagnostics.delta_mass_review_saved import (
    read_saved_delta_mass_review,
)
from xic_extractor.discovery.delta_mass_ms2 import (
    IonGroup,
    IonPosition,
    assess_positions,
    read_group_spectra,
)
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.evidence.pt_envelope import EnvelopeTrace, compare_pt_envelope
from xic_extractor.presets.apply import apply_to_discovery
from xic_extractor.presets.loader import load_preset
from xic_extractor.raw.reader import open_raw
from xic_extractor.samples.analysis_set import discover_raw_files
from xic_extractor.spectra.xic_models import XICRequest


def acquire_delta_mass_review(
    discovery_directory: Path,
    *,
    candidate_ids: Sequence[str] | None,
    raw_directory: Path,
    dll_directory: Path,
    padding_min: float = 2.0,
    nl_preset: str | None = None,
    use_method_ms2: bool = False,
) -> DeltaMassReview:
    """Read each selected RAW once; batch XICs and merge overlapping MS2 windows.

    Use an explicit diagnostic preset or the saved method's MS2 settings.
    Re-reading spectra leaves the published decision intact.
    """
    if not math.isfinite(padding_min) or padding_min <= 0:
        raise ValueError("padding_min must be positive and finite")
    saved = read_saved_delta_mass_review(
        discovery_directory / DISCOVERY_ARTIFACT_NAME,
        candidate_ids=candidate_ids,
        padding_min=padding_min,
        include_mass_results=True,
        include_ms2_features=nl_preset is not None or use_method_ms2,
    )
    selected = saved.review.candidates
    if not selected:
        raise ValueError("No saved Delta Mass candidates to review")
    ms2_settings = (
        apply_to_discovery(load_preset(nl_preset))
        if nl_preset
        else saved.ms2
        if use_method_ms2
        else None
    )
    by_sample: dict[str, list[ReviewCandidate]] = defaultdict(list)
    for candidate in selected:
        by_sample[candidate.sample_stem].append(candidate)
    raw_paths: dict[str, Path] = {}
    try:
        paths = discover_raw_files(raw_directory)
    except ValueError as exc:
        raise RawFolderError(str(exc)) from exc
    for path in paths:
        if path.stem in by_sample:
            if path.stem in raw_paths:
                raise RawFolderError(f"所選樣本有多個同名 RAW：{path.stem}")
            raw_paths[path.stem] = path
    missing = by_sample.keys() - raw_paths.keys()
    if missing:
        raise RawFolderError(f"找不到所選樣本的 RAW：{', '.join(sorted(missing))}")

    acquired: dict[str, ReviewCandidate] = {}
    for sample, candidates in by_sample.items():
        raw_path = raw_paths[sample]
        mass_result = saved.mass_results.get(sample, VENDOR_MASS_RECALIBRATION_RESULT)
        with open_raw(
            raw_path, dll_dir=dll_directory, mass_recalibration=mass_result.policy
        ) as reader:
            if mass_result.policy is not MassRecalibration.NONE:
                reader.use_mass_recalibration_result(mass_result)
            start, end = reader.acquisition_rt_bounds()
            candidates = [
                replace(
                    c, rt_window=(max(start, c.rt_window[0]), min(end, c.rt_window[1]))
                )
                for c in candidates
            ]
            if any(c.rt_window[0] >= c.rt_window[1] for c in candidates):
                raise ValueError(
                    f"Saved candidate RT is outside RAW acquisition: {sample}"
                )
            requests = tuple(
                dict.fromkeys(
                    XICRequest(p.expected_mz, *c.rt_window, c.xic_ppm)
                    for c in candidates
                    for p in c.positions
                )
            )
            traces = dict(zip(requests, reader.extract_xic_many(requests), strict=True))
            evidence = (
                read_group_spectra(
                    reader,
                    raw_path,
                    [_ion_group(c) for c in candidates],
                    windows=[c.rt_window for c in candidates],
                    settings=ms2_settings,
                )
                if ms2_settings
                else None
            )
            for candidate in candidates:
                positions = []
                for position in candidate.positions:
                    trace = traces[
                        XICRequest(
                            position.expected_mz,
                            *candidate.rt_window,
                            candidate.xic_ppm,
                        )
                    ]
                    positions.append(
                        replace(
                            position,
                            raw_rt=tuple(float(v) for v in trace.rt),
                            raw_intensity=tuple(float(v) for v in trace.intensity),
                        )
                    )
                lo, hi = candidate.rt_window
                result = replace(
                    candidate,
                    raw_file=str(raw_path.resolve()),
                    positions=tuple(positions),
                    spectra=tuple(
                        spectrum
                        for spectrum in (evidence.spectra.values() if evidence else ())
                        if lo <= spectrum.rt_min <= hi
                    ),
                    ms2_read_errors=tuple(
                        error
                        for error in (evidence.read_errors if evidence else ())
                        if error.requested_rt_window[0] <= hi
                        and error.requested_rt_window[1] >= lo
                    ),
                )
                if result.pattern_id == "pt":
                    result = replace(
                        result,
                        envelope=compare_pt_envelope(
                            tuple(
                                EnvelopeTrace(p.label, p.raw_rt, p.raw_intensity)
                                for p in result.positions
                            ),
                            base_mz=result.base_mz,
                            rt_apex_min=result.base_rt_apex_min,
                            charge=result.charge,
                        ),
                    )
                if evidence is not None:
                    result = replace(
                        result,
                        supporting_positions=None
                        if nl_preset
                        else result.supporting_positions,
                        ms2_evidence=assess_positions(
                            _ion_group(result),
                            evidence=evidence,
                            features=saved.features.get(sample, {}),
                        ),
                    )
                    related_scans = {
                        scan
                        for n in result.ms2_evidence
                        for scan in (
                            *n.related_scan_numbers,
                            *(m.scan_number for m in n.matches),
                        )
                    }
                    result = replace(
                        result,
                        spectra=tuple(
                            s for s in result.spectra if s.scan_number in related_scans
                        ),
                    )
                acquired[candidate.candidate_id] = result
    return DeltaMassReview(
        str(discovery_directory.resolve()),
        tuple(acquired[c.candidate_id] for c in selected),
        ReviewNlMethod(
            nl_preset,
            NeutralLossMassPolicy(
                **{
                    f.name: getattr(ms2_settings, f.name)
                    for f in fields(NeutralLossMassPolicy)
                }
            ),
        )
        if nl_preset and ms2_settings
        else None,
        saved.review.specificity,
    )


def _ion_group(candidate: ReviewCandidate) -> IonGroup:
    return IonGroup(
        candidate.sample_stem,
        candidate.charge,
        tuple(
            IonPosition(p.label, p.query_mz, p.feature_id, p.peak_rt_window)
            for p in candidate.positions
        ),
    )
