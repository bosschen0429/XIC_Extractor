"""Prepare curve views from the source bound to the opened review result."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

from xic_extractor.alignment_explanation.reader import ReviewCurves, read_review_curves
from xic_extractor.evidence_artifacts import EvidenceLocator
from xic_inspector.api import PreparedReport, prepare_curve_view
from xic_inspector.sources.delta_mass import DeltaMassReviewLocator, render_candidate
from xic_inspector.sources.targeted_workbook import TargetedWorkbookLocator
from xic_workbench.review_results import OpenedResult, ReviewDetail


def detail_curves(result: OpenedResult, summary: dict[str, Any]) -> ReviewCurves | None:
    source = result.first.source
    if isinstance(source, EvidenceLocator) and (
        summary["group_id"] or summary["candidate_id"]
    ):
        return read_review_curves(
            result.path,
            feature_id=summary["group_id"],
            candidate_id=summary["candidate_id"],
            expected_attempt_id=source.processing_attempt_id,
        )
    return None


def prepare_curve_read(
    result: OpenedResult,
    detail: ReviewDetail,
    samples: tuple[str, ...],
    *,
    raw_dir: Path | None,
    dll_dir: Path | None,
    padding_min: float,
    is_cancelled: Callable[[], bool],
    on_progress: Callable[[int, int, str], None],
) -> tuple[PreparedReport, list[str]]:
    source = result.first.source
    description = detail.reply["item"]
    if isinstance(source, TargetedWorkbookLocator):
        prepared = _prepare_targeted_curves(
            result,
            source,
            description["target_id"],
            samples,
            raw_dir=raw_dir,
            dll_dir=dll_dir,
            padding_min=padding_min,
            is_cancelled=is_cancelled,
            on_progress=on_progress,
        )
        return prepared, []
    if isinstance(source, DeltaMassReviewLocator):
        return _prepare_delta_mass_curves(
            result,
            source,
            detail,
            description["candidate_id"],
            raw_dir=raw_dir,
            dll_dir=dll_dir,
            is_cancelled=is_cancelled,
        )
    return _prepare_alignment_curves(
        result,
        detail,
        description["group_id"] or description["candidate_id"],
        samples,
        raw_dir=raw_dir,
        dll_dir=dll_dir,
        padding_min=padding_min,
        is_cancelled=is_cancelled,
        on_progress=on_progress,
    )


def _prepare_targeted_curves(
    result: OpenedResult,
    locator: TargetedWorkbookLocator,
    target_id: str,
    samples: tuple[str, ...],
    *,
    raw_dir: Path | None,
    dll_dir: Path | None,
    padding_min: float,
    is_cancelled: Callable[[], bool],
    on_progress: Callable[[int, int, str], None],
) -> PreparedReport:
    from xic_extractor.acquisition.review_xics import (
        acquire_review_xics,
    )
    from xic_inspector.sources.targeted_workbook import (
        TargetedWorkbookSource,
    )
    from xic_inspector.targeted_curves import targeted_curve_bundle

    assert raw_dir is not None and dll_dir is not None
    source = TargetedWorkbookSource(
        result.path,
        expected_source=locator,
    )
    coordinates = source.curve_targets(target_id, samples)
    mass_policy, profile = source.curve_processing_settings()
    signals = acquire_review_xics(
        raw_dir=raw_dir,
        dll_dir=dll_dir,
        sample_ids=samples,
        coordinates=coordinates,
        mass_policy=mass_policy,
        profile=profile,
        support_reference_rts=source.support_reference_rts(samples, tuple(coordinates)),
        is_cancelled=is_cancelled,
        on_progress=on_progress,
        verified_raws=result.verified_raws,
    )
    with closing(signals):
        bundle = targeted_curve_bundle(
            source,
            target_id,
            signals,
            padding_min=padding_min,
        )
    return prepare_curve_view(
        bundle,
        samples,
        is_cancelled=is_cancelled,
    )


def _prepare_delta_mass_curves(
    result: OpenedResult,
    locator: DeltaMassReviewLocator,
    detail: ReviewDetail,
    candidate_id: str,
    *,
    raw_dir: Path | None,
    dll_dir: Path | None,
    is_cancelled: Callable[[], bool],
) -> tuple[PreparedReport, list[str]]:
    from xic_extractor.acquisition.review_xics import ReviewAcquisitionCancelled
    from xic_extractor.diagnostics.delta_mass_review_acquisition import (
        acquire_delta_mass_review,
    )

    assert raw_dir is not None and dll_dir is not None
    if is_cancelled():
        raise ReviewAcquisitionCancelled()
    locator.require_unchanged()
    review = acquire_delta_mass_review(
        result.path.parent,
        candidate_ids=(candidate_id,),
        raw_directory=raw_dir,
        dll_directory=dll_dir,
    )
    (candidate,) = review.candidates
    item = render_candidate(
        detail.payload["items"][0], candidate, review.discovery_directory
    )
    unusable = (
        [] if any(p.raw_rt for p in candidate.positions) else [candidate.sample_stem]
    )
    prepared = replace(
        result.first,
        payload=dict(detail.payload, items=[item]),
        selected_count=1,
    )
    return prepared, unusable


def _prepare_alignment_curves(
    result: OpenedResult,
    detail: ReviewDetail,
    key: str,
    samples: tuple[str, ...],
    *,
    raw_dir: Path | None,
    dll_dir: Path | None,
    padding_min: float,
    is_cancelled: Callable[[], bool],
    on_progress: Callable[[int, int, str], None],
) -> tuple[PreparedReport, list[str]]:
    from xic_workbench.review_curves import (
        ReviewRawFiles,
        RunSettings,
        review_curve_bundle,
    )

    curves = detail.curves
    if curves is None:
        raise ValueError("這筆明細沒有可讀取的曲線。")
    settings = RunSettings(result.path, curves.processing_attempt_id)
    if raw_dir is not None and result.raw_files is None:
        result.raw_files = ReviewRawFiles()
    bundle, unusable = review_curve_bundle(
        result.path,
        curves,
        key=key,
        settings=settings,
        sample_ids=samples,
        raw_dir=raw_dir,
        dll_dir=dll_dir,
        padding_min=padding_min,
        is_cancelled=is_cancelled,
        on_progress=on_progress,
        raw_files=result.raw_files,
    )
    prepared = prepare_curve_view(bundle, samples, is_cancelled=is_cancelled)
    curve_item = prepared.payload["items"][0]
    prepared.payload["items"] = [
        {
            **detail.payload["items"][0],
            "curves": curve_item["curves"],
            "witnesses": curve_item["witnesses"],
            "review_rt_window": curve_item["review_rt_window"],
            "trajectory": curve_item["trajectory"],
        }
    ]
    prepared.payload["samples"] = detail.payload["samples"]
    return prepared, unusable
