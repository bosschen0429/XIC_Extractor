"""Current evidence source binding for the shared Inspector workflow."""

from xic_extractor.alignment_explanation.errors import (
    ExplanationError,
    ExplanationUnavailableError,
)
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.evidence_artifacts import EvidenceLocator
from xic_inspector.sources.curve_bundle import (
    CurveBundleLocator,
    CurveBundleSource,
    read_review_json,
)
from xic_inspector.sources.delta_mass import DeltaMassReviewSource


def open_source(path):
    """Select a source adapter without interpreting its schema here."""
    if path.name == DISCOVERY_ARTIFACT_NAME:
        return DeltaMassReviewSource.from_discovery(path)
    if path.suffix.lower() == ".xlsx":
        from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

        return TargetedWorkbookSource(path)
    if path.suffix.lower() == ".json":
        from xic_extractor.diagnostics.delta_mass_review_data import REVIEW_SCHEMA

        loaded = read_review_json(path)
        if (
            isinstance(loaded[0], dict)
            and loaded[0].get("schema_version") == REVIEW_SCHEMA
        ):
            return DeltaMassReviewSource.from_json(path, loaded)
        return CurveBundleSource.read(path, loaded=loaded)
    from xic_inspector.sources.cid_nl import CidNlSource

    return CidNlSource(path)


__all__ = [
    "EvidenceLocator",
    "CurveBundleLocator",
    "open_source",
    "ExplanationError",
    "ExplanationUnavailableError",
]
