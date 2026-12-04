"""Project sample-local Delta Mass review evidence without RAW or reclassification."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from sqlite3 import DatabaseError
from typing import Any

from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.diagnostics.delta_mass_review_data import (
    REVIEW_SCHEMA,
    DeltaMassReview,
    ReviewCandidate,
    decode_delta_mass_review,
)
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.tabular_io import file_sha256
from xic_inspector.selection.canonical import (
    CanonicalItem,
    Witness,
    build_canonical_ref,
)

DELTA_MASS_DISCOVERY = "delta_mass_discovery"
MAX_REVIEW_JSON_BYTES = 50 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class DeltaMassReviewLocator:
    review_path: Path
    source_sha256: str

    @property
    def is_discovery(self) -> bool:
        return self.review_path.name == DISCOVERY_ARTIFACT_NAME

    def require_unchanged(self) -> None:
        if file_sha256(self.review_path, uppercase=False) != self.source_sha256:
            raise ExplanationError("結果已變更；請重新開啟。")


class DeltaMassReviewSource:
    def __init__(
        self,
        locator: DeltaMassReviewLocator,
        review: DeltaMassReview,
        samples: list[str],
    ) -> None:
        self.locator = locator
        self.review = review
        saved = locator.is_discovery
        self.summary: dict[str, Any] = {
            "schema_version": REVIEW_SCHEMA,
            "source_kind": DELTA_MASS_DISCOVERY if saved else "delta_mass_review",
            "diagnostic_only": True,
            "plot_evidence_capability": "metadata_only" if saved else "retained_curves",
            "selection_evidence_capability": "recorded_decisions",
            "processing_attempt_id": str(locator.review_path.resolve()),
            "samples": [
                {"sample_key": sample, "sample_stem": sample} for sample in samples
            ],
        }

    @classmethod
    def from_json(cls, path: Path) -> DeltaMassReviewSource:
        if path.stat().st_size > MAX_REVIEW_JSON_BYTES:
            raise ExplanationError("Delta Mass review JSON exceeds 50 MiB")
        data = path.read_bytes()
        if len(data) > MAX_REVIEW_JSON_BYTES:
            raise ExplanationError("Delta Mass review JSON exceeds 50 MiB")
        try:
            review = decode_delta_mass_review(
                json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ExplanationError(f"Invalid Delta Mass review: {exc}") from exc
        return cls(
            DeltaMassReviewLocator(path, hashlib.sha256(data).hexdigest()),
            review,
            sorted({c.sample_stem for c in review.candidates}),
        )

    @classmethod
    def from_discovery(cls, path: Path) -> DeltaMassReviewSource:
        from xic_extractor.diagnostics.delta_mass_review_saved import (
            read_saved_delta_mass_review,
        )

        locator = DeltaMassReviewLocator(path, file_sha256(path, uppercase=False))
        try:
            saved = read_saved_delta_mass_review(path)
        except (DatabaseError, KeyError, TypeError, ValueError) as exc:
            raise ExplanationError(f"Invalid Delta Mass Discovery: {exc}") from exc
        locator.require_unchanged()
        source = cls(locator, saved.review, list(saved.raw_files))
        if all(raw.is_absolute() for raw in saved.raw_files.values()):
            raw_dirs = {raw.parent for raw in saved.raw_files.values()}
            if len(raw_dirs) == 1:
                source.summary["method_context"] = {"raw_dir": str(raw_dirs.pop())}
        return source

    def load_items(self, sample_ids: set[str]) -> list[CanonicalItem]:
        items = []
        for candidate in self.review.candidates:
            if candidate.sample_stem not in sample_ids:
                continue
            _, ref = build_canonical_ref(
                "candidate",
                self.summary["processing_attempt_id"],
                candidate.candidate_id,
                candidate.sample_stem,
            )
            items.append(
                CanonicalItem(
                    kind="candidate",
                    attempt_id=self.summary["processing_attempt_id"],
                    identifier=candidate.candidate_id,
                    serialized_ref=ref,
                    sample_ids=(candidate.sample_stem,),
                    witnesses=tuple(
                        Witness(
                            sample_key=candidate.sample_stem,
                            candidate_id=candidate.candidate_id,
                            precursor_mz=p.query_mz,
                            rt_apex_min=candidate.base_rt_apex_min,
                            sample_stem=candidate.sample_stem,
                        )
                        for p in candidate.positions
                    ),
                    stratum="rest",
                    details={"candidate": candidate},
                )
            )
        return items

    def load_render_items(
        self, items: list[CanonicalItem], *, check_cancel: Any
    ) -> list[dict[str, Any]]:
        rendered = []
        for item in items:
            check_cancel()
            candidate = item.details["candidate"]
            rendered.append(
                render_candidate(
                    {
                        "id": item.serialized_ref,
                        "witnesses": [asdict(w) for w in item.witnesses],
                    },
                    candidate,
                    self.review.discovery_directory,
                    can_read_xic=self.locator.is_discovery,
                )
            )
        return rendered


def render_candidate(
    item: dict[str, Any],
    candidate: ReviewCandidate,
    discovery_directory: str,
    *,
    can_read_xic: bool = False,
) -> dict[str, Any]:
    """Project the same candidate view before and after a diagnostic read."""
    saved = asdict(candidate)
    for position in saved["positions"]:
        position.pop("raw_rt")
        position.pop("raw_intensity")
    return {
        "id": item["id"],
        "kind": "candidate",
        "stratum": "rest",
        "title": candidate.sample_stem,
        "precursor_mz": candidate.base_mz,
        "rt_apex_min": candidate.base_rt_apex_min,
        "review_rt_window": candidate.rt_window,
        "review_summary": {
            "observed_sample_count": int(any(p.raw_rt for p in candidate.positions)),
            "scope_sample_count": 1,
            "origin_kinds": [],
        },
        "samples": [{"sample_id": candidate.sample_stem}],
        "witnesses": item["witnesses"],
        "curves": [
            {
                "sample_id": candidate.sample_stem,
                "candidate_id": candidate.candidate_id,
                "evidence_ref": position.label,
                "position_label": position.label,
                "position_index": index,
                "stage_label": position.label,
                "raw_rts": position.raw_rt,
                "raw_intensities": position.raw_intensity,
                "processed_curves": [],
            }
            for index, position in enumerate(candidate.positions)
        ],
        "delta_mass": {
            **saved,
            "discovery_directory": discovery_directory,
            "can_read_xic": can_read_xic,
        },
    }


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result
