"""Immutable shared-core closure after the final CrossSample receipt."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, TypeAlias

from xic_extractor.alignment.backfill.conservative import (
    ConservativeBackfillCellDecision,
)
from xic_extractor.alignment.cell_observation.observations import (
    CellObservation,
    FinalGroupCellObservation,
    compose_final_group_cell_observation_population,
)
from xic_extractor.alignment.cross_sample.association import (
    CrossSampleAssociationLineageHandoff,
)
from xic_extractor.alignment.cross_sample.grouping_result import (
    CrossSampleGroupingResult,
)
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePartitionTransition,
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.peak_detection.search_scope import SearchScope
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True, slots=True)
class ObservedSearchSubject:
    """One searched candidate with its selected scientific hypothesis."""

    candidate_id: str
    sample_key: str
    hypothesis: MeasuredPeakHypothesis

    @property
    def variant(self) -> Literal["observed"]:
        return "observed"


@dataclass(frozen=True, slots=True)
class SearchedNoObservationSubject:
    """One searched candidate without a selected hypothesis."""

    candidate_id: str
    sample_key: str

    @property
    def variant(self) -> Literal["searched_no_observation"]:
        return "searched_no_observation"


TerminalSearchObservation: TypeAlias = (
    ObservedSearchSubject | SearchedNoObservationSubject
)


@dataclass(frozen=True, slots=True)
class FinalizedScientificAlignment:
    """One exact request's closed shared scientific result.

    This value retains owner-minted inputs. It does not rerun
    capture, CrossSample, ModeTrack, ObservationRevisit, or value selection.
    """

    scope: SearchScope
    canonical_samples: tuple[SampleMetadata, ...]
    terminal_subjects: tuple[TerminalSearchObservation, ...]
    cell_observations: tuple[FinalGroupCellObservation, ...]
    grouping_result: CrossSampleGroupingResult
    targeted_backfill_decisions: tuple[ConservativeBackfillCellDecision, ...] = ()

    @property
    def final_population(self) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
        return self.grouping_result.final_population

    @property
    def partition_transition(self) -> CrossSamplePartitionTransition:
        return self.grouping_result.partition_transition


def finalize_scientific_alignment(
    *,
    scope: SearchScope,
    terminal_subjects: Sequence[TerminalSearchObservation],
    grouping_result: CrossSampleGroupingResult,
    cell_observation_handoff: CrossSampleAssociationLineageHandoff | None,
    backfill_cell_observations: Sequence[CellObservation] = (),
    targeted_backfill_decisions: tuple[ConservativeBackfillCellDecision, ...] = (),
) -> FinalizedScientificAlignment:
    """Close one complete terminal population into its shared core."""

    terminals = tuple(sorted(terminal_subjects, key=_terminal_sort_key))
    canonical_samples: tuple[SampleMetadata, ...]
    samples = scope.samples
    if type(samples) is tuple and all(
        samples[i].sample_name <= samples[i + 1].sample_name
        for i in range(len(samples) - 1)
    ):
        canonical_samples = samples
    else:
        canonical_samples = tuple(
            sorted(
                samples,
                key=lambda sample: sample.sample_name,
            )
        )
    canonical_cells = (
        compose_final_group_cell_observation_population(
            handoff=cell_observation_handoff,
            backfill_cells=backfill_cell_observations,
        )
        if cell_observation_handoff is not None
        else ()
    )
    return FinalizedScientificAlignment(
        scope=scope,
        canonical_samples=canonical_samples,
        terminal_subjects=terminals,
        cell_observations=canonical_cells,
        grouping_result=grouping_result,
        targeted_backfill_decisions=targeted_backfill_decisions,
    )


def _terminal_sort_key(subject: TerminalSearchObservation) -> tuple[str, str, str]:
    return (
        subject.sample_key,
        subject.candidate_id,
        subject.variant,
    )


__all__ = (
    "FinalGroupCellObservation",
    "FinalizedScientificAlignment",
    "ObservedSearchSubject",
    "SearchedNoObservationSubject",
    "TerminalSearchObservation",
    "finalize_scientific_alignment",
)
