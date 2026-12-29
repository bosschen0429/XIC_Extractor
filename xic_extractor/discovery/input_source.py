"""Index a published Discovery batch; load peaks and events only on request."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, replace
from pathlib import Path

from xic_extractor.discovery.event_evidence import representative_order_within_tag
from xic_extractor.discovery.models import (
    DiscoveryEvent,
    DiscoveryPeak,
    IonCoordinate,
    located_event_order,
)
from xic_extractor.discovery.store import (
    DiscoveryBatchInput,
    open_discovery,
    read_events,
    read_peaks,
)


@dataclass(frozen=True, slots=True)
class CandidateLocation:
    candidate_id: str
    sample_stem: str
    peak_mz: float
    criterion_tag: str
    admitted: bool
    row_id: int
    located_tags: frozenset[str]
    charge: int | None = None
    member_masses: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class SampleEvents:
    """One sample's events in a published batch, read by precursor m/z on request.

    Discovery writes a sample's events as consecutive rows; ``rows`` holds the
    first and last, so a read passes over no other sample's.
    """

    path: Path
    sample_stem: str
    rows: tuple[int, int]

    def between(self, mz_low: float, mz_high: float) -> tuple[DiscoveryEvent, ...]:
        with open_discovery(self.path) as db:
            return tuple(
                event
                for _peak, _reason, event in read_events(
                    db,
                    "WHERE id BETWEEN ? AND ? AND sample_stem=? "
                    "AND precursor_mz BETWEEN ? AND ?",
                    (*self.rows, self.sample_stem, mz_low, mz_high),
                )
            )


def _chunks(values: Sequence[int], size: int = 900) -> Iterator[Sequence[int]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


class DiscoveryInputSource(Mapping[str, tuple[DiscoveryPeak, ...]]):
    """A Discovery batch's peak index; domain values live only in a requested load.

    Alignment candidates are the admitted peaks. The Mapping view is for
    sample-at-a-time diagnostic consumers. Scientific execution uses
    load_candidates with a closed working set of peak IDs, and
    located_events for the events that locate one peak.
    """

    def __init__(self, batch: DiscoveryBatchInput):
        if any(s.acquisition_source is None for s in batch.samples.values()):
            raise ValueError(
                f"{batch.path}: missing RAW acquisition identity for Alignment"
            )
        self.batch = batch
        self.locations: dict[str, CandidateLocation] = {}
        self.ms1_apex_mz_by_candidate: dict[str, float] = {}
        self.precursor_mz_by_candidate: dict[str, float] = {}
        wanted = set(batch.sample_order)
        ids: dict[str, list[str]] = {stem: [] for stem in batch.sample_order}
        by_row: dict[int | None, str] = {}
        pools: dict[str, list[tuple[bool, tuple[object, ...], float]]] = {}
        with open_discovery(batch.path) as db:
            self.group_run = (
                db.execute("SELECT 1 FROM delta_mass_run").fetchone() is not None
            )
            if self.group_run:
                roles: dict[int, list[tuple[str, float]]] = {}
                for row, label, mass in db.execute(
                    "SELECT candidate,position_label,observed_mz "
                    "FROM delta_mass_positions "
                    "WHERE observed_mz IS NOT NULL ORDER BY candidate,ordinal"
                ):
                    roles.setdefault(row, []).append((label, mass))
                for row, cid, stem, mz, tag, charge, supported in db.execute(
                    "SELECT c.id,c.candidate_id,s.sample_stem,c.base_mz,"
                    "c.pattern_id,c.charge,"
                    "json_array_length(c.specificity,'$.positions')"
                    " FROM delta_mass_candidates c "
                    "JOIN samples s ON s.id=c.sample ORDER BY c.id"
                ):
                    if stem not in wanted:
                        continue
                    self.locations[cid] = CandidateLocation(
                        cid,
                        stem,
                        mz,
                        tag,
                        bool(supported),
                        row,
                        frozenset(),
                        charge,
                        tuple(roles.get(row, ())),
                    )
                    self.ms1_apex_mz_by_candidate[cid] = mz
                    self.precursor_mz_by_candidate[cid] = mz
                    ids[stem].append(cid)
            self._event_rows: dict[str, tuple[int, int]] = {
                stem: (first, last)
                for stem, first, last in db.execute(
                    "SELECT s.sample_stem,MIN(e.id),MAX(e.id) FROM events e "
                    "JOIN samples s ON s.id=e.sample GROUP BY s.id"
                )
            }
            located_tags: dict[int, set[str]] = {}
            for row_id, tag in db.execute(
                "SELECT DISTINCT peak,neutral_loss_tag FROM events "
                "WHERE peak IS NOT NULL"
            ):
                located_tags.setdefault(row_id, set()).add(tag)
            for row_id, cid, stem, mz, tag, status, apex_mz in db.execute(
                "SELECT p.id,p.peak_id,s.sample_stem,p.peak_mz,p.neutral_loss_tag,"
                "p.status,p.ms1_apex_mz FROM peaks p "
                "JOIN samples s ON s.id=p.sample ORDER BY p.peak_id"
            ):
                if stem not in wanted:
                    continue
                self.locations[cid] = CandidateLocation(
                    cid,
                    stem,
                    mz,
                    tag,
                    status == "admitted",
                    row_id,
                    frozenset(located_tags.get(row_id, ())),
                )
                if apex_mz is not None:
                    self.ms1_apex_mz_by_candidate[cid] = apex_mz
                ids[stem].append(cid)
                by_row[row_id] = cid
            for peak, reason, event in read_events(
                db,
                "WHERE neutral_loss_tag="
                "(SELECT p.neutral_loss_tag FROM peaks p WHERE p.id=peak)",
            ):
                cid = by_row.get(peak)
                if cid is not None:
                    pools.setdefault(cid, []).append(
                        (
                            not reason,
                            representative_order_within_tag(event),
                            event.scan.precursor_mz,
                        )
                    )
        for cid, rows in pools.items():
            attached = any(item[0] for item in rows)
            pool = [item for item in rows if item[0] or not attached]
            self.precursor_mz_by_candidate[cid] = min(pool, key=lambda item: item[1])[2]
        self._sample_ids = {stem: tuple(values) for stem, values in ids.items()}
        self._feature_ids = {
            stem: tuple(cid for cid in values if self.locations[cid].admitted)
            for stem, values in self._sample_ids.items()
        }

    def for_batch(self, batch: DiscoveryBatchInput) -> DiscoveryInputSource:
        """Scope the index to a split of this Discovery input, without SQLite I/O."""
        if batch is self.batch:
            return self
        view = copy(self)
        view.batch = batch
        view._sample_ids = {stem: self._sample_ids[stem] for stem in batch.sample_order}
        view._feature_ids = {
            stem: self._feature_ids[stem] for stem in batch.sample_order
        }
        candidate_ids = tuple(cid for ids in view._sample_ids.values() for cid in ids)
        view.locations = {cid: self.locations[cid] for cid in candidate_ids}
        view.ms1_apex_mz_by_candidate = {
            cid: self.ms1_apex_mz_by_candidate[cid]
            for cid in candidate_ids
            if cid in self.ms1_apex_mz_by_candidate
        }
        view.precursor_mz_by_candidate = {
            cid: self.precursor_mz_by_candidate[cid]
            for cid in candidate_ids
            if cid in self.precursor_mz_by_candidate
        }
        return view

    def __iter__(self) -> Iterator[str]:
        return iter(self.batch.sample_order)

    def __len__(self) -> int:
        return len(self.batch.sample_order)

    def __getitem__(self, stem: str) -> tuple[DiscoveryPeak, ...]:
        return self.load_candidates(self._sample_ids[stem])[stem]

    def load_candidates(
        self, candidate_ids: Sequence[str], *, located_events: bool = False
    ) -> dict[str, tuple[DiscoveryPeak, ...]]:
        """The given peaks by sample; with ``located_events``, each carries the
        events that locate it, attached or not."""
        rows = sorted(self.locations[cid].row_id for cid in candidate_ids)
        selected: dict[str, list[DiscoveryPeak]] = {}
        with open_discovery(self.batch.path) as db:
            for chunk in _chunks(rows):
                marks = ",".join("?" for _ in chunk)
                if self.group_run:
                    members: dict[str, list[IonCoordinate]] = {}
                    for cid, label, mz, rt, supported in db.execute(
                        "SELECT c.candidate_id,p.position_label,p.observed_mz,"
                        "p.apex_rt_min,"
                        "EXISTS(SELECT 1 FROM json_each(c.specificity,'$.positions')"
                        " WHERE value=p.position_label) "
                        "FROM delta_mass_positions p JOIN delta_mass_candidates c"
                        " ON c.id=p.candidate "
                        f"WHERE p.candidate IN ({marks})"
                        " ORDER BY p.candidate,p.ordinal",
                        chunk,
                    ):
                        members.setdefault(cid, []).append(
                            IonCoordinate(label, mz, rt, bool(supported))
                        )
                    for cid, ions in members.items():
                        item = self.locations[cid]
                        selected.setdefault(item.sample_stem, []).append(
                            DiscoveryPeak(
                                cid,
                                item.sample_stem,
                                item.peak_mz,
                                item.criterion_tag,
                                None,
                                0,
                                ions[0].rt,
                                "admitted" if item.admitted else "incomplete_method",
                                ms1_apex_mz=item.peak_mz,
                                members=tuple(ions),
                                charge=item.charge,
                            )
                        )
                    continue
                events: dict[int | None, list[DiscoveryEvent]] = {}
                if located_events:
                    for located, _reason, event in read_events(
                        db, f"WHERE peak IN ({marks})", chunk
                    ):
                        events.setdefault(located, []).append(event)
                for row_id, peak in read_peaks(db, f"WHERE id IN ({marks})", chunk):
                    if located_events:
                        peak = replace(
                            peak,
                            located_events=located_event_order(events.get(row_id, ())),
                        )
                    selected.setdefault(peak.sample_stem, []).append(peak)
        return {
            stem: tuple(sorted(selected.get(stem, ()), key=lambda peak: peak.peak_id))
            for stem in self.batch.sample_order
        }

    def sample_events(self, stem: str) -> SampleEvents | None:
        """The sample's stored events; an ion group run stores none."""
        if self.group_run:
            return None
        return SampleEvents(self.batch.path, stem, self._event_rows.get(stem, (0, 0)))

    def candidate_ids(self, stem: str) -> tuple[str, ...]:
        return self._sample_ids[stem]

    def feature_candidate_ids(self, stem: str | None = None) -> tuple[str, ...]:
        if stem is not None:
            return self._feature_ids[stem]
        return tuple(sorted(cid for ids in self._feature_ids.values() for cid in ids))

    def feature_view(self) -> Mapping[str, tuple[DiscoveryPeak, ...]]:
        return _FeatureCandidateView(self)


class _FeatureCandidateView(Mapping[str, tuple[DiscoveryPeak, ...]]):
    def __init__(self, source: DiscoveryInputSource):
        self.source = source

    def __iter__(self) -> Iterator[str]:
        return iter(self.source)

    def __len__(self) -> int:
        return len(self.source)

    def __getitem__(self, stem: str) -> tuple[DiscoveryPeak, ...]:
        return self.source.load_candidates(self.source.feature_candidate_ids(stem))[
            stem
        ]
