"""Untargeted TSV outputs rendered from each finalized group and its cells.

Each finalized child is formatted into rows when it is composed; the batch
then writes those rows ordered by their written Mz, then RT, adding only the
batch-scoped values (the ordinal ``feature_id``) and the cross-row checks.
Row-level values that exist only in the written outputs (the reported RT, the
cell's source candidate) are derived when formatting; the reported m/z is the
group's own centre.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import IO, TYPE_CHECKING, TypeAlias, cast

from xic_extractor.alignment.backfill.evidence_contract import (
    ALIGNMENT_BACKFILL_CELL_EVIDENCE_COLUMNS,
)
from xic_extractor.alignment.cell_observation.observations import (
    FinalGroupCellObservation,
)
from xic_extractor.alignment.owner_group_delivery import feature_id_label
from xic_extractor.alignment.primary_matrix_area import (
    primary_matrix_area_from_integration,
)
from xic_extractor.alignment.result.scientific_alignment import (
    FinalizedScientificAlignment,
    ObservedSearchSubject,
)
from xic_extractor.output.alignment.matrix_output_contract import (
    MatrixRowIdentity,
    public_matrix_mz_text,
    serialize_public_matrix_table,
)
from xic_extractor.output.alignment.output_rows import (
    format_float,
    format_value,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.samples.injection_timeline import InjectionSequence
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.tabular_io import escape_excel_formula

if TYPE_CHECKING:
    from xic_extractor.alignment.cell_decision.owner import ProductionCellDecision
    from xic_extractor.alignment.cross_sample.peak_groups import (
        CrossSamplePeakGroupHypothesis,
    )
    from xic_extractor.alignment.result.application_result import (
        FinalizedUntargetApplicationResult,
        FinalizedUntargetBatchApplicationResult,
    )
    from xic_extractor.alignment_explanation.child_evidence import ChildExplanation


ALIGNMENT_CELLS_COLUMNS = (
    "feature_id",
    "sample_stem",
    "status",
    "area",
    "primary_matrix_area_source",
    "apex_rt",
    "height",
    "peak_start_rt",
    "peak_end_rt",
    "noise_sigma",
    "signal_to_noise",
    "low_signal_to_noise",
    "source_candidate_id",
)


def untarget_sample_order(
    canonical_samples: Iterable[SampleMetadata],
) -> tuple[str, ...]:
    """Return the canonical output columns, including for an empty batch."""

    canonical_samples = tuple(canonical_samples)
    injection_orders = tuple(sample.injection_order for sample in canonical_samples)
    if any(
        isinstance(order, bool) or not isinstance(order, int) or order < 1
        for order in injection_orders
    ) or len(set(injection_orders)) != len(injection_orders):
        raise ValueError(
            "writer projection requires unique positive sample injection order"
        )
    sample_stems = InjectionSequence.from_samples(canonical_samples).stems
    if not sample_stems or len(sample_stems) != len(canonical_samples):
        raise ValueError("writer projection requires unique canonical sample stems")
    return sample_stems


@dataclass(frozen=True, slots=True)
class FinalMatrixValues:
    """One finalized group's unformatted centre and areas, in batch sample order."""

    mz: float
    rt: float
    areas: tuple[float | None, ...]

    def row(self, order: tuple[str, ...]) -> tuple[str, ...]:
        table = serialize_public_matrix_table(
            (
                {
                    "Mz": self.mz,
                    "RT": self.rt,
                    **{
                        stem: "" if area is None else format_float(area)
                        for stem, area in zip(order, self.areas, strict=True)
                    },
                },
            ),
            sample_columns=order,
        )
        return tuple(format_value(table.rows[0][column]) for column in table.header)


@dataclass(frozen=True, slots=True)
class UntargetGroupRows:
    """One written group's TSV rows before the batch numbers its rows.

    ``values`` stay numeric until serialization; their centre also places an
    archived group, and only a Matrix group writes them as a Matrix row. Other
    rows are formatted.
    Their first cell is the ``feature_id`` slot. Physical peaks are named by their
    key and a digest of the measured signal.
    """

    destination: str
    physical_peaks: tuple[tuple[str, str], ...]
    source_candidate_ids: tuple[str, ...]
    rows: tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]
    values: FinalMatrixValues

    def formatted_rows(
        self, sample_order: tuple[str, ...]
    ) -> dict[str, tuple[tuple[str, ...], ...]]:
        rows = dict(self.rows)
        if self.destination == "matrix":
            rows["matrix"] = (self.values.row(sample_order),)
        return rows


@dataclass(frozen=True, slots=True)
class UntargetChildOutputs:
    """One finalized child's written rows and its review-database projection."""

    groups: tuple[UntargetGroupRows, ...]
    explanation: ChildExplanation | None = None


WrittenChildConsumer = Callable[[UntargetChildOutputs, Sequence[str]], None]
RowCentre: TypeAlias = tuple[float, float]


def group_centres(child: object) -> tuple[RowCentre, ...]:
    """The (m/z, RT) centre of each of a projected child's groups, which places
    its written row; kept beside the child so the batch orders rows unread."""
    return tuple(
        (group.values.mz, group.values.rt)
        for group in cast(UntargetChildOutputs, child).groups
    )


def _written_order(
    centre: RowCentre, written_rt: Callable[[str], str] = str
) -> tuple[float, float, float, float]:
    """A row's place: its written Mz, then its written RT; the unrounded centre
    breaks ties between equal written values."""
    mz, rt = centre
    return (
        float(public_matrix_mz_text(mz)),
        float(written_rt(format_value(rt))),
        mz,
        rt,
    )


def _ordinals(
    places: Iterable[tuple[tuple[float, ...], tuple[object, ...]]],
) -> dict[tuple[object, ...], int]:
    """Number rows from 1 in written order; exact ties keep the given order."""
    ranked = sorted(
        ((order, position, place) for position, (order, place) in enumerate(places)),
        key=lambda item: item[:2],
    )
    return {place: ordinal for ordinal, (_, _, place) in enumerate(ranked, start=1)}


def _output_headers(sample_order: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    return {
        "matrix": serialize_public_matrix_table((), sample_columns=sample_order).header,
        "backfill": ALIGNMENT_BACKFILL_CELL_EVIDENCE_COLUMNS,
        "cells": ALIGNMENT_CELLS_COLUMNS,
    }


def peak_signal_digest(peak: PeakObservation) -> str:
    """Digest of the fields that make two physical peaks equal."""

    return hashlib.blake2b(
        repr(
            (peak.sample_key, peak.mz, peak.rt, peak.intensity, peak.integration)
        ).encode("utf-8"),
        digest_size=16,
    ).hexdigest()


def project_untarget_child_rows(
    child: FinalizedUntargetApplicationResult,
    *,
    outputs: Iterable[str],
    sample_order: tuple[str, ...],
) -> tuple[UntargetGroupRows, ...]:
    """Format one child's groups for the requested TSVs (``matrix``,
    ``backfill``, ``cells``) without batch numbering."""

    requested = frozenset(outputs)
    headers = _output_headers(sample_order)
    core = child.scientific_core
    direct_candidate_ids = _direct_candidate_ids(core)
    projected = []
    for group, canonical_cells in child.group_cells:
        rows: dict[str, list[tuple[str, ...]]] = {}

        def emit(
            name: str,
            values: Iterable[Mapping[str, object]],
            rows: dict[str, list[tuple[str, ...]]] = rows,
        ) -> None:
            if name in requested:
                rows.setdefault(name, []).extend(
                    tuple(format_value(row.get(column, "")) for column in headers[name])
                    for row in values
                )

        cells = _cells_in_sample_order(canonical_cells, sample_order)
        evidence = tuple(
            cast(FinalGroupCellObservation, cell.evidence) for cell in cells
        )
        peaks = _member_direct_peaks(evidence)
        center_mz = float(group.group_center_mz)
        center_rt = _member_mean_rt(peaks)
        if not math.isfinite(center_mz):
            raise ValueError("group centre m/z is not finite")
        candidate_ids = {
            sample_stem: candidate_id
            for sample_stem, cell, observation in zip(
                sample_order, cells, evidence, strict=True
            )
            if (
                candidate_id := _selected_cell_source(
                    cell, observation, direct_candidate_ids=direct_candidate_ids
                )
            )
            is not None
        }
        emit(
            "backfill",
            (
                {
                    **_cell_fields(sample_stem, cell, candidate_ids),
                    "backfill_query_rt_min": format_value(query_min),
                    "backfill_query_rt_max": format_value(query_max),
                }
                for sample_stem, cell in zip(sample_order, cells, strict=True)
                for query_min, query_max in (cell.backfill_query_bounds,)
                if cell.origin is not None and query_min is not None
            ),
        )
        emit(
            "cells",
            (
                _cell_fields(sample_stem, cell, candidate_ids)
                for sample_stem, cell in zip(sample_order, cells, strict=True)
            ),
        )
        projected.append(
            UntargetGroupRows(
                destination=group.destination,
                physical_peaks=tuple(
                    (peak.physical_peak_key, peak_signal_digest(peak)) for peak in peaks
                ),
                source_candidate_ids=tuple(candidate_ids.values()),
                values=FinalMatrixValues(
                    center_mz, center_rt, tuple(cell.value for cell in cells)
                ),
                rows=tuple((name, tuple(values)) for name, values in rows.items()),
            )
        )
    return tuple(projected)


class _AlignmentRowWriter:
    """Check each numbered row as it arrives; publish all rows in number order.

    Rows are staged in temporary files and only their positions are kept, so
    rows arriving in child order cost no more memory than writing them directly.
    """

    def __init__(
        self,
        stack: ExitStack,
        paths: Mapping[str, Path],
        headers: Mapping[str, tuple[str, ...]],
        matrix_identities: list[MatrixRowIdentity] | None,
    ) -> None:
        self.group_count = 0
        self._matrix_identities = matrix_identities
        self._identities: dict[int, MatrixRowIdentity] = {}
        self._source_candidate_owners: dict[str, str] = {}
        self._seen_physical_peaks: set[tuple[str, str]] = set()
        self._buffer = io.StringIO()
        self._csv = csv.writer(self._buffer, delimiter="\t", lineterminator="\n")
        self._finals: dict[str, IO[bytes]] = {}
        self._staged: dict[str, IO[bytes]] = {}
        self._blocks: dict[str, dict[int, tuple[int, int]]] = {}
        for name, path in paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            final = stack.enter_context(path.open("wb", buffering=1024 * 1024))
            final.write(
                self._encode(
                    ([escape_excel_formula(column) for column in headers[name]],)
                )
            )
            self._finals[name] = final
            self._staged[name] = stack.enter_context(
                tempfile.TemporaryFile(dir=path.parent)
            )
            self._blocks[name] = {}

    def _encode(self, rows: Iterable[Iterable[str]]) -> bytes:
        self._buffer.seek(0)
        self._buffer.truncate()
        self._csv.writerows(rows)
        return self._buffer.getvalue().encode("utf-8")

    def write(
        self,
        ordinal: int,
        groups: Sequence[UntargetGroupRows],
        tables: Iterable[tuple[str, tuple[tuple[str, ...], ...]]],
    ) -> str:
        """Stage the ``ordinal``-th row's lines and return its feature ID."""
        self.group_count += 1
        feature_id = format_value(feature_id_label(ordinal))
        peaks = {peak for group in groups for peak in group.physical_peaks}
        duplicates = self._seen_physical_peaks.intersection(peaks)
        if duplicates:
            raise ValueError(
                "writer projection reused physical observations across rows: "
                + ", ".join(sorted(key for key, _digest in duplicates))
            )
        self._seen_physical_peaks.update(peaks)
        if groups[0].destination == "matrix":
            for group in groups:
                for candidate_id in group.source_candidate_ids:
                    previous = self._source_candidate_owners.setdefault(
                        candidate_id, feature_id
                    )
                    if previous != feature_id:
                        raise ValueError(
                            "source peak cannot contribute to multiple product "
                            f"hypothesis rows: {candidate_id}"
                        )

        for name, rows in tables:
            staged = self._staged.get(name)
            if staged is None or not rows:
                continue
            if name == "matrix":
                data = self._encode(rows)
                if self._matrix_identities is not None:
                    self._identities[ordinal] = (feature_id, groups[0].values.mz)
            else:
                data = self._encode((feature_id, *row[1:]) for row in rows)
            self._blocks[name][ordinal] = (staged.tell(), len(data))
            staged.write(data)
        return feature_id

    def publish(self) -> None:
        """Write every staged row in number order."""
        for name, final in self._finals.items():
            staged = self._staged[name]
            for ordinal in sorted(self._blocks[name]):
                offset, size = self._blocks[name][ordinal]
                staged.seek(offset)
                final.write(staged.read(size))
        if self._matrix_identities is not None:
            self._matrix_identities.extend(
                self._identities[ordinal] for ordinal in sorted(self._identities)
            )


def write_alignment_tsvs(
    paths: Mapping[str, Path],
    completed: FinalizedUntargetBatchApplicationResult,
    *,
    consume_child: WrittenChildConsumer | None = None,
    matrix_identities: list[MatrixRowIdentity] | None = None,
) -> int:
    return write_projected_alignment_tsvs(
        paths,
        completed.canonical_samples,
        completed.child_outputs,
        completed.row_centres,
        consume_child=consume_child,
        matrix_identities=matrix_identities,
    )


def write_projected_alignment_tsvs(
    paths: Mapping[str, Path],
    canonical_samples: Sequence[SampleMetadata],
    child_outputs: Sequence[object],
    row_centres: Sequence[Sequence[RowCentre]],
    *,
    consume_child: WrittenChildConsumer | None = None,
    matrix_identities: list[MatrixRowIdentity] | None = None,
) -> int:
    """Write the requested TSVs from the batch's projected rows, numbered in
    written order, and return the group count.

    ``row_centres`` holds each child's group centres, so every row is numbered
    before any child is read; each child is then read once, in child order.
    ``consume_child`` receives each child's outputs and the feature IDs in that
    child's group order, including archived groups.
    """

    if len(row_centres) != len(child_outputs):
        raise ValueError("row centres do not match the batch's children")
    sample_order = untarget_sample_order(canonical_samples)
    ordinals = _ordinals(
        (_written_order(centre), (index, offset))
        for index, centres in enumerate(row_centres)
        for offset, centre in enumerate(centres)
    )
    with ExitStack() as stack:
        writer = _AlignmentRowWriter(
            stack, paths, _output_headers(sample_order), matrix_identities
        )
        for index, child in enumerate(child_outputs):
            child = cast(UntargetChildOutputs, child)
            if group_centres(child) != tuple(row_centres[index]):
                raise ValueError("row centres do not match the batch's children")
            feature_ids = [
                writer.write(
                    ordinals[index, offset],
                    (group,),
                    group.formatted_rows(sample_order).items(),
                )
                for offset, group in enumerate(child.groups)
            ]
            if consume_child is not None:
                consume_child(child, feature_ids)
        writer.publish()
    return writer.group_count


def _cells_in_sample_order(
    canonical_cells: tuple[ProductionCellDecision, ...],
    sample_order: tuple[str, ...],
) -> tuple[ProductionCellDecision, ...]:
    by_stem = {cell.subject.canonical_sample.raw_stem: cell for cell in canonical_cells}
    if len(by_stem) != len(canonical_cells) or set(by_stem) != set(sample_order):
        raise ValueError("writer projection crossed canonical sample order")
    return tuple(by_stem[sample_stem] for sample_stem in sample_order)


def _member_direct_peaks(
    observations: tuple[FinalGroupCellObservation, ...],
) -> tuple[PeakObservation, ...]:
    """The group's member peaks read as direct observations, in measured order."""

    peaks: set[PeakObservation] = set()
    for observation in observations:
        member_peaks = {
            peak
            for member in observation.group.member_subjects
            if member.sample_key == observation.sample_key
            for peak in member.physical_peaks
        }
        for direct in observation.direct_observations:
            peak = direct.physical_identity
            if peak not in member_peaks:
                continue
            if peak in peaks:
                raise ValueError(
                    "Matrix presentation facts contain duplicate physical identity"
                )
            peaks.add(peak)
    if not peaks:
        group = observations[0].group
        if group.destination == "matrix":
            raise ValueError("Matrix row lacks owner-backed Mz/RT observations")
        peaks.update(
            peak for member in group.member_subjects for peak in member.physical_peaks
        )
    return tuple(sorted(peaks, key=lambda peak: peak.measured_order_key))


def _member_mean_rt(peaks: tuple[PeakObservation, ...]) -> float:
    """The written RT of a group: the mean apex of its member peaks."""

    for peak in peaks:
        if not math.isfinite(peak.rt_apex_min):
            raise ValueError("Matrix row lacks finite owner-backed RT observations")
    return sum(float(peak.rt_apex_min) for peak in peaks) / len(peaks)


def _selected_cell_source(
    decision: ProductionCellDecision,
    evidence: FinalGroupCellObservation,
    *,
    direct_candidate_ids: Mapping[tuple[str, str], str],
) -> str | None:
    """The Discovery candidate of a numeric cell read from a direct observation."""

    if decision.value is None or not evidence.own_cid_nl_support:
        return None
    direct = tuple(evidence.direct_observations)
    if len(direct) != 1:
        raise ValueError("numeric writer cell requires one physical source")
    hypothesis_ids = tuple(
        hypothesis.hypothesis_id for hypothesis in evidence.direct_hypotheses
    )
    if len(hypothesis_ids) != 1:
        raise ValueError(
            "direct writer cell requires one source MeasuredPeakHypothesis identity"
        )
    return direct_candidate_ids.get(
        (decision.subject.canonical_sample.sample_name, hypothesis_ids[0])
    )


def _direct_candidate_ids(
    scientific_core: FinalizedScientificAlignment,
) -> dict[tuple[str, str], str]:
    candidate_ids: dict[tuple[str, str], str] = {}
    observed_subjects: dict[tuple[str, str], ObservedSearchSubject] = {}
    for subject in scientific_core.terminal_subjects:
        if type(subject) is not ObservedSearchSubject:
            continue
        key = (subject.sample_key, subject.hypothesis.hypothesis_id)
        previous = observed_subjects.get(key)
        if previous is not None and previous.hypothesis != subject.hypothesis:
            raise ValueError(
                "finalized scientific core conflicts on a direct physical identity"
            )
        observed_subjects[key] = subject
        candidate_ids[key] = min(
            candidate_ids.get(key, subject.candidate_id), subject.candidate_id
        )
    return candidate_ids


def cell_status(decision: ProductionCellDecision) -> str:
    """The cell's origin, or its no-write state when it reports no peak."""

    return decision.origin or decision.variant


def _cell_fields(
    sample_stem: str,
    cell: ProductionCellDecision,
    candidate_ids: Mapping[str, str],
) -> dict[str, object]:
    integration = cell.selected_integration
    quality = integration.signal_quality if integration is not None else None
    missing_area_reason = (
        primary_matrix_area_from_integration(integration).reason
        if cell.origin is not None
        else ""
    )
    return {
        "feature_id": "",
        "sample_stem": sample_stem,
        "status": cell_status(cell),
        "area": format_value(cell.value),
        "primary_matrix_area_source": cell.source or missing_area_reason,
        "apex_rt": format_value(
            integration.rt_apex_min
            if cell.value is not None and integration is not None
            else None
        ),
        "height": format_value(
            integration.height_raw if integration is not None else None
        ),
        "peak_start_rt": format_value(
            integration.rt_left_min if integration is not None else None
        ),
        "peak_end_rt": format_value(
            integration.rt_right_min if integration is not None else None
        ),
        "noise_sigma": format_value(quality.noise_sigma) if quality is not None else "",
        "signal_to_noise": format_value(quality.signal_to_noise)
        if quality is not None
        else "",
        "low_signal_to_noise": quality.low_signal_to_noise
        if quality is not None and quality.low_signal_to_noise is not None
        else "",
        "source_candidate_id": candidate_ids.get(sample_stem, ""),
    }


@dataclass(frozen=True, slots=True)
class BatchRowSource:
    """One independently aligned batch's projected rows.

    ``feature_key`` names the correspondence feature a row carries, or None
    for a row the correspondence did not consider (an archived group).
    ``row_centres`` holds each child's group centres.
    """

    batch_id: str
    canonical_samples: Sequence[SampleMetadata]
    child_outputs: Sequence[object]
    feature_key: Callable[[UntargetGroupRows], str | None]
    row_centres: Sequence[Sequence[RowCentre]]


def write_batch_alignment_tsvs(
    paths: Mapping[str, Path],
    sources: Sequence[BatchRowSource],
    *,
    reference_batch: str,
    partners: Mapping[tuple[str, str], tuple[tuple[str, str], ...]],
    to_reference_rt: Callable[[str, float], float | None],
    consume_row: Callable[[str, Sequence[tuple[str, int, int]]], None] | None = None,
    matrix_identities: list[MatrixRowIdentity] | None = None,
) -> int:
    """Write independently aligned batches as one set of TSVs.

    A reference row carries its paired rows' cells; every other row keeps its
    own batch's cells, and another batch's samples are ``not_searched``. Rows
    are rendered from each batch's own projection; no cell is recomputed.
    ``consume_row`` receives each written row's feature ID and the place
    (batch, child index, offset in the child) of each of its parts.
    """
    global_order = untarget_sample_order(
        sample for source in sources for sample in source.canonical_samples
    )
    headers = _output_headers(global_order)
    orders = {
        source.batch_id: untarget_sample_order(source.canonical_samples)
        for source in sources
    }
    paired_elsewhere = {
        member
        for key, members in partners.items()
        if key[0] == reference_batch
        for member in members
    }
    located: dict[tuple[str, str], tuple[UntargetGroupRows, tuple[str, int, int]]] = {}
    for source in sources:
        if source.batch_id == reference_batch:
            continue
        for child_index, child in enumerate(source.child_outputs):
            groups = cast(UntargetChildOutputs, child).groups
            for offset, group in enumerate(groups):
                key = source.feature_key(group)
                if key is not None and (source.batch_id, key) in paired_elsewhere:
                    if (source.batch_id, key) in located:
                        raise ValueError(f"two written rows carry one feature: {key}")
                    located[(source.batch_id, key)] = (
                        group,
                        (source.batch_id, child_index, offset),
                    )

    ordered_sources = sorted(
        sources, key=lambda item: (item.batch_id != reference_batch, item.batch_id)
    )
    joined = {place for _group, place in located.values()}
    ordinals = _ordinals(
        (
            _written_order(
                centre,
                partial(
                    _reference_rt_text,
                    to_reference_rt,
                    None if source.batch_id == reference_batch else source.batch_id,
                ),
            ),
            place,
        )
        for source in ordered_sources
        for child_index, centres in enumerate(source.row_centres)
        for offset, centre in enumerate(centres)
        if (place := (source.batch_id, child_index, offset)) not in joined
    )
    written_partners: set[tuple[str, str]] = set()
    with ExitStack() as stack:
        writer = _AlignmentRowWriter(stack, paths, headers, matrix_identities)
        for source in ordered_sources:
            if len(source.row_centres) != len(source.child_outputs):
                raise ValueError("row centres do not match the batch's children")
            for child_index, child in enumerate(source.child_outputs):
                groups = cast(UntargetChildOutputs, child).groups
                if group_centres(child) != tuple(source.row_centres[child_index]):
                    raise ValueError("row centres do not match the batch's children")
                for offset, group in enumerate(groups):
                    key = source.feature_key(group)
                    member = (source.batch_id, key or "")
                    if key is not None and member in paired_elsewhere:
                        continue
                    parts = [(source.batch_id, group)]
                    places = [(source.batch_id, child_index, offset)]
                    if key is not None and source.batch_id == reference_batch:
                        for partner in partners.get(member, ()):
                            partner_group, partner_place = located[partner]
                            parts.append((partner[0], partner_group))
                            places.append(partner_place)
                            written_partners.add(partner)
                    mapped_batch = (
                        source.batch_id if source.batch_id != reference_batch else None
                    )
                    batch_rows = [
                        (orders[batch_id], part.formatted_rows(orders[batch_id]))
                        for batch_id, part in parts
                    ]
                    reference_rt = partial(
                        _reference_rt_text, to_reference_rt, mapped_batch
                    )
                    feature_id = writer.write(
                        ordinals[places[0]],
                        [part for _, part in parts],
                        (
                            (
                                name,
                                _merge_batch_rows(
                                    name,
                                    [
                                        (order, rows.get(name, ()))
                                        for order, rows in batch_rows
                                    ],
                                    global_order,
                                    headers[name],
                                    reference_rt,
                                ),
                            )
                            for name in paths
                        ),
                    )
                    if consume_row is not None:
                        consume_row(feature_id, places)
        writer.publish()
    if written_partners != paired_elsewhere:
        raise ValueError(
            "paired features without a written reference row: "
            + ", ".join(sorted(key for _, key in paired_elsewhere - written_partners))
        )
    return writer.group_count


def _reference_rt_text(
    to_reference_rt: Callable[[str, float], float | None],
    batch_id: str | None,
    text: str,
) -> str:
    """A non-reference row's written RT in the reference batch's coordinate."""
    if batch_id is None or not text:
        return text
    mapped = to_reference_rt(batch_id, float(text))
    return text if mapped is None else format_value(mapped)


def _merge_batch_rows(
    name: str,
    parts: Sequence[tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]],
    global_order: tuple[str, ...],
    header: tuple[str, ...],
    reference_rt: Callable[[str], str],
) -> tuple[tuple[str, ...], ...]:
    """One output's rows for a written row assembled from its batches' rows."""
    present = [(order, rows) for order, rows in parts if rows]
    if not present:
        return ()
    if name in {"cells", "backfill"}:
        by_sample = {row[1]: row for _, rows in present for row in rows}
        if name == "backfill":
            return tuple(by_sample[stem] for stem in global_order if stem in by_sample)
        empty = ("",) * (len(header) - 3)
        return tuple(
            by_sample.get(stem) or ("", stem, "not_searched", *empty)
            for stem in global_order
        )
    if name == "matrix":
        values: dict[str, str] = {}
        for order, rows in present:
            values.update(zip(order, rows[0][2:], strict=True))
        mz, rt = present[0][1][0][:2]
        return (
            (mz, reference_rt(rt), *(values.get(stem, "") for stem in global_order)),
        )
    raise ValueError(f"unknown Untargeted output: {name}")


def feature_key_by_peaks(
    initial_groups: Iterable[CrossSamplePeakGroupHypothesis],
) -> Callable[[UntargetGroupRows], str | None]:
    """A written row's correspondence feature: the Matrix group it grew from."""
    key_by_peak = {
        owner.peak.physical_peak_key: group.group_hypothesis_id
        for group in initial_groups
        if group.destination == "matrix"
        for owner in group.owners
    }

    def feature_key(rows: UntargetGroupRows) -> str | None:
        keys = {
            key_by_peak[peak]
            for peak, _digest in rows.physical_peaks
            if peak in key_by_peak
        }
        if len(keys) > 1:
            raise ValueError("one written row grew from several Matrix groups")
        return next(iter(keys), None) if rows.destination == "matrix" else None

    return feature_key
