"""Target and completed Feature x Sample value decisions and output packaging."""

from __future__ import annotations

import math
from dataclasses import dataclass, fields
from typing import Literal, TypeAlias, cast

from xic_extractor.alignment.cell_decision.integral_ownership import (
    competing_integral_decisions,
)
from xic_extractor.alignment.cell_observation.observations import (
    FinalGroupCellObservation,
)
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.alignment.primary_matrix_area import (
    primary_matrix_area_from_integration,
)
from xic_extractor.alignment.projection.target.pre_cell import (
    TargetCellSubject,
    TargetPreCellProjection,
)
from xic_extractor.alignment.projection.untarget.identity import (
    GroupCellSubject,
)
from xic_extractor.alignment.result import (
    FinalizedScientificAlignment,
    ObservedSearchSubject,
    SearchedNoObservationSubject,
)
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.observations import PeakObservation


class CellDecisionContractError(ValueError):
    """Raised when conflicting evidence or an invalid integral prevents a decision."""


NoWriteState: TypeAlias = Literal[
    "not_searched",
    "searched_no_observation",
    "unresolved",
    "held_by_other_row",
    "not_quantifiable",
    "unavailable",
]
CellOrigin: TypeAlias = Literal["detected", "backfilled"]
CellSubject: TypeAlias = TargetCellSubject | GroupCellSubject
CellEvidence: TypeAlias = (
    ObservedSearchSubject | SearchedNoObservationSubject | FinalGroupCellObservation
)

_GROUP_VALUE_STATES = frozenset({"direct_observation", "ms1_only_group_observation"})
_GROUP_VALUE_OR_COMPANION_STATES = _GROUP_VALUE_STATES | {
    "not_searched",
    "searched_no_observation",
    "unavailable",
}


@dataclass(frozen=True, slots=True)
class NumericCellDecision:
    """A finite positive value selected by the existing Matrix-area helper."""

    value: float
    source: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", float(self.value))

    @property
    def variant(self) -> Literal["numeric"]:
        return "numeric"


@dataclass(frozen=True, slots=True)
class NoWriteCellDecision:
    """One closed reason that forbids a numeric write."""

    variant: NoWriteState


CellDecisionPayload: TypeAlias = NumericCellDecision | NoWriteCellDecision


@dataclass(frozen=True, slots=True)
class ProductionCellDecision:
    """One value or no-write reason with its subject and evidence."""

    subject: CellSubject
    evidence: CellEvidence
    payload: CellDecisionPayload
    selected_integration: IntegrationResult | None

    @property
    def variant(self) -> Literal["numeric"] | NoWriteState:
        return self.payload.variant

    @property
    def value(self) -> float | None:
        if type(self.payload) is NumericCellDecision:
            return self.payload.value
        return None

    @property
    def value_peak(self) -> PeakObservation | None:
        """The observation whose measurement gave the value."""
        if self.value is None or type(self.evidence) is not FinalGroupCellObservation:
            return None
        (peak,) = self.evidence.value_peaks
        return peak

    @property
    def origin(self) -> CellOrigin | None:
        """Where the Untargeted cell's peak came from, or ``None`` without one.

        A peak with this injection's own CID-NL support is ``detected``,
        whichever search found it; any other peak is ``backfilled``, whether
        the first capture or a later Backfill search found it. A cell left
        unsearched, unresolved or held by another row reports no origin.
        """
        evidence = cast(FinalGroupCellObservation, self.evidence)
        if self.variant in {"not_searched", "unresolved", "held_by_other_row"} or not (
            evidence.direct_observations or evidence.ms1_only_group_observations
        ):
            return None
        return "detected" if evidence.own_cid_nl_support else "backfilled"

    @property
    def backfill_query_bounds(self) -> tuple[float | None, float | None]:
        """RT window of the cell's single group-bounded search, if retained."""
        evidence = cast(FinalGroupCellObservation, self.evidence)
        bounds = {
            (
                assessment.evaluation_receipt.query_rt_min,
                assessment.evaluation_receipt.query_rt_max,
            )
            for assessment in evidence.method_assessments
            if assessment.group_backfill
        }
        return bounds.pop() if len(bounds) == 1 else (None, None)

    @property
    def source(self) -> str:
        if type(self.payload) is NumericCellDecision:
            return self.payload.source
        return ""


def decide_target_cell_population(
    projection: TargetPreCellProjection,
) -> tuple[ProductionCellDecision, ...]:
    """Decide the complete Target subject population in canonical identity order."""

    return tuple(
        _decide_target_subject(subject) for subject in projection.cell_subjects
    )


def decide_group_cell_population(
    finalized_alignment: FinalizedScientificAlignment,
) -> dict[
    tuple[CrossSamplePeakGroupHypothesis, str],
    tuple[CellDecisionPayload, IntegrationResult | None],
]:
    """Complete values/blank reasons keyed by the authoritative cell observation.

    Scientific completion already closed the group/sample population and its
    provenance. Row identities are not inputs to this decision. The existing
    payload and selected integration pass unchanged to output packaging.
    """

    decisions = {}
    numeric = []
    for obs in finalized_alignment.cell_observations:
        payload, integration = _decide_group(obs)
        decisions[obs.key] = (payload, integration)
        if (
            isinstance(payload, NumericCellDecision)
            and integration is not None
            and obs.group.destination == "matrix"
        ):
            numeric.append((obs, integration))
    rejected, ceded = competing_integral_decisions(numeric)
    for key, integration in ceded.items():
        decisions[key] = (_payload_from_integration(integration), integration)
    for key, reason in rejected.items():
        decisions[key] = (NoWriteCellDecision(reason), None)
    return decisions


def _decide_target_subject(subject: TargetCellSubject) -> ProductionCellDecision:
    payload, integration = _decide_target(subject)
    return ProductionCellDecision(
        subject, subject.terminal_subject, payload, integration
    )


def _decide_target(
    subject: TargetCellSubject,
) -> tuple[CellDecisionPayload, IntegrationResult | None]:
    terminal = subject.terminal_subject
    if isinstance(terminal, SearchedNoObservationSubject):
        return NoWriteCellDecision("searched_no_observation"), None
    hypothesis = terminal.hypothesis
    integration = hypothesis.peak.integration
    if integration is None or _target_has_fragmented_low_signal(
        integration, hypothesis.peak.intensity
    ):
        return NoWriteCellDecision("not_quantifiable"), integration
    return _payload_from_integration(integration), integration


def _target_has_fragmented_low_signal(
    integration: IntegrationResult, acquired_intensity: tuple[float, ...]
) -> bool:
    """Do not quantify a low-S/N body made mostly of missing, scattered scans.

    Low S/N alone is not a veto. A compact continuous body also remains usable
    when its outer interval contains zero-valued scans. These majority rules
    describe acquired support, not a calibrated LOD or chemical absence.
    """
    quality = integration.signal_quality
    if quality is None or not quality.low_signal_to_noise:
        return False
    positive_count = longest_run = run = 0
    for intensity in acquired_intensity:
        if intensity > 0:
            positive_count += 1
            run += 1
            longest_run = max(longest_run, run)
        else:
            run = 0
    return (
        positive_count * 2 < len(acquired_intensity)
        and longest_run * 2 < positive_count
    )


def _decide_group(
    observation: FinalGroupCellObservation,
) -> tuple[CellDecisionPayload, IntegrationResult | None]:
    state = observation.evidence_state
    states = observation.evidence_states
    value_state_count = sum(item in _GROUP_VALUE_STATES for item in states)
    if value_state_count > 1:
        raise CellDecisionContractError(
            "Group closure contains competing observation evidence"
        )
    if state == "ms1_only_backfill_observation" or (
        value_state_count == 1
        and all(item in _GROUP_VALUE_OR_COMPANION_STATES for item in states)
    ):
        (peak,) = observation.value_peaks
        integration = peak.integration
        if integration is None:
            return NoWriteCellDecision("not_quantifiable"), None
        return _payload_from_integration(integration), integration
    if state == "mixed":
        raise CellDecisionContractError(
            "Group closure contains unsupported mixed terminal states"
        )
    return NoWriteCellDecision(cast(NoWriteState, state)), None


def _payload_from_integration(integration: IntegrationResult) -> CellDecisionPayload:
    _reject_non_finite_integration(integration)
    selected = primary_matrix_area_from_integration(integration)
    if selected.value is None:
        return NoWriteCellDecision("not_quantifiable")
    return NumericCellDecision(value=selected.value, source=selected.source)


def _reject_non_finite_integration(integration: IntegrationResult) -> None:
    for item in fields(integration):
        value = getattr(integration, item.name)
        if isinstance(value, float) and not math.isfinite(value):
            raise CellDecisionContractError(
                f"IntegrationResult.{item.name} must be finite"
            )
