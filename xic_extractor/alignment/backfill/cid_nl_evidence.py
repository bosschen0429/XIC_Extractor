"""CID-NL interpretation for revisits and conservative physical recovery."""

from __future__ import annotations

from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
    is_unsearched_cid_nl_discovery_assessment,
)


def cid_nl_backfill_searches(assessment: CidNlMethodAssessment) -> bool:
    """Every empty cell whose sample was evaluated, or never searched, is searched.

    The initial method answer does not choose the path: a SUPPORT outside this
    group, HOLD and REJECT all ask the same MS1 question at the group's
    position. Only a technically unsupported or failed sample is not searched.
    """
    return (
        assessment.technical_state == "evaluated"
        or is_unsearched_cid_nl_discovery_assessment(assessment)
    )


def cid_nl_backfill_block_reason(assessment: CidNlMethodAssessment) -> str | None:
    """A cell with its own direct support is not an absent observation."""
    if assessment.method_result == "SUPPORT":
        return "cell_already_has_direct_support"
    return None


def cid_nl_allows_physical_localization(assessment: CidNlMethodAssessment) -> bool:
    """Set-level CID/NL is competing attribution, not missing chemical evidence."""
    return not assessment.set_relation_refs
