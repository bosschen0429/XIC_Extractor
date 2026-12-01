"""Link measured peaks in an injection-ordered RT plane."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from math import isclose
from statistics import median

from xic_extractor.alignment.membership_risk import measured_members
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.rt_drift import (
    MIN_COEFFICIENT_MEMBERS,
    DriftCoefficients,
    RtDriftModel,
    _own_fit,
)
from xic_extractor.injection_timeline import InjectionSequence
from xic_extractor.mass_accuracy import within_ppm

MAX_INJECTION_GAP = 8
INJECTION_GAP_WEIGHT_MIN = 0.005
MAX_CALIBRATED_RT_STEP_MIN = 0.4
MAX_BOOTSTRAP_RT_STEP_MIN = 0.6
MAX_BAND_PRECURSOR_SPAN_PPM = 10.0
MAX_SEGMENT_LEVEL_DIFFERENCE_MIN = 0.1


def _within_link_step(step: float, limit: float) -> bool:
    return step <= limit or isclose(step, limit, rel_tol=0.0, abs_tol=1e-12)


def link_peak_bands(
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    max_rt_step_min: float = MAX_CALIBRATED_RT_STEP_MIN,
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
) -> tuple[tuple[SampleLocalMS1Owner, ...], ...]:
    """Partition one workset, joining the closest admissible links first.

    A link's distance is its RT step plus ``INJECTION_GAP_WEIGHT_MIN`` per
    injection apart, so between nearly equal steps the nearer injection links
    first. Distance ties prefer shorter injection gaps, then measured peak order.
    Components carry their occupied injections and their *whole* mass span;
    transitive pairwise bounds alone would allow an out-of-tolerance band.
    Peaks with no known injection position have no links.
    """
    points = [
        (owner.sample_stem, rt, owner.peak.mz, (0, owner.peak.measured_order_key))
        for owner, rt in coordinates
    ]
    bands: dict[int, list[SampleLocalMS1Owner]] = {}
    for index, component in _linked_components(
        points,
        injections=injections,
        max_rt_step_min=max_rt_step_min,
        precursor_ppm=precursor_ppm,
    ):
        bands.setdefault(component, []).append(coordinates[index][0])
    return tuple(tuple(band) for band in bands.values())


def _linked_components(
    points: Sequence[tuple[str, float, float, tuple[object, ...]]],
    *,
    injections: InjectionSequence,
    max_rt_step_min: float,
    precursor_ppm: float,
) -> tuple[tuple[int, int], ...]:
    """(input index, component) of each (sample, RT, m/z, tie key), in link order."""
    ordered = injections.ordered_rows(
        list(enumerate(points)),
        stem=lambda item: item[1][0],
        within_sample=lambda item: (item[1][1], item[1][3], item[1][0]),
        by_position=True,
    )
    stems = [point[0] for _, point in ordered]
    ranks = [injections.position(stem) for stem in stems]
    edges: list[tuple[float, int, int, int]] = []
    for i, (_, (_, left_rt, _, _)) in enumerate(ordered):
        if ranks[i] is None:
            break
        for j in range(i + 1, len(ordered)):
            gap = injections.position_gap(stems[i], stems[j])
            if gap is None or gap > MAX_INJECTION_GAP:
                break
            if not gap:
                continue
            step = abs(left_rt - ordered[j][1][1])
            if _within_link_step(step, max_rt_step_min):
                edges.append((step + INJECTION_GAP_WEIGHT_MIN * gap, gap, i, j))
    edges.sort()

    parent = list(range(len(ordered)))
    occupied = [{rank} for rank in ranks]
    low = [point[2] for _, point in ordered]
    high = low.copy()

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for _, _, i, j in edges:
        left, right = root(i), root(j)
        if left == right or occupied[left] & occupied[right]:
            continue
        lo, hi = min(low[left], low[right]), max(high[left], high[right])
        if not within_ppm(hi, lo, precursor_ppm):
            continue
        if len(occupied[left]) < len(occupied[right]):
            left, right = right, left
        parent[right] = left
        occupied[left].update(occupied[right])
        low[left], high[left] = lo, hi
    return tuple((index, root(k)) for k, (index, _) in enumerate(ordered))


@dataclass(frozen=True, slots=True)
class LinkedPeakBand:
    """Members and the fit that authorized their link, if any."""

    members: tuple[SampleLocalMS1Owner, ...]
    coefficients: DriftCoefficients = DriftCoefficients()
    drift_reference: tuple[tuple[str, ...], float] | None = None


def link_with_band_drift(
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    drift: RtDriftModel | None,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
    batch_state_lookup: Callable[[Sequence[str], float], Mapping[str, float]]
    | None = None,
    unite_seeds: bool = False,
) -> tuple[LinkedPeakBand, ...]:
    """Fit each seed before asking whether additional peaks follow its band.

    With ``unite_seeds``, seeds that one joint fit explains are merged first:
    two seeds join when, flattened by the fit of their union, the union alone
    links into one band. Fits only ever use seed members, never peaks that a
    flattened relink would add, so a band cannot fit away its own jumps.
    """

    def link(points: Sequence[tuple[SampleLocalMS1Owner, float]]):
        return link_peak_bands(
            points,
            injections=injections,
            precursor_ppm=precursor_ppm,
        )

    first = link(coordinates)
    if drift is None or not drift.anchors:
        return tuple(LinkedPeakBand(band) for band in first)
    lookup = batch_state_lookup or drift.batch_state_lookup()
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}

    def direct(band: Sequence[SampleLocalMS1Owner]) -> int:
        return sum(has_direct_support(owner) for owner in band)

    def seed_order(band: Sequence[SampleLocalMS1Owner]) -> tuple[int, int, float]:
        return (
            -direct(band),
            -len(band),
            median(rt_by_owner[owner.owner_id] for owner in band),
        )

    def fit(band: Sequence[SampleLocalMS1Owner]):
        reference = (
            tuple(owner.owner_id for owner in band),
            median(rt_by_owner[owner.owner_id] for owner in band),
        )
        shape = lookup(*reference)
        coefficients = _own_fit(
            [
                (
                    rt_by_owner[owner.owner_id],
                    shape.get(owner.sample_stem),
                    drift.sample_shift_min.get(owner.sample_stem),
                )
                for owner in band
            ]
        )
        return reference, shape, coefficients

    def explained_together(band: Sequence[SampleLocalMS1Owner]) -> bool:
        _, shape, coefficients = fit(band)
        if not coefficients.nonzero_count:
            return False
        offsets = drift.sample_offsets(coefficients, shape)
        if any(owner.sample_stem not in offsets for owner in band):
            return False
        flat = [
            (owner, rt_by_owner[owner.owner_id] - offsets[owner.sample_stem])
            for owner in band
        ]
        return len(link(flat)) == 1

    seeds = sorted(
        (
            band
            for band in first
            if len(band) >= MIN_COEFFICIENT_MEMBERS and direct(band) >= 2
        ),
        key=seed_order,
    )
    if unite_seeds:
        seeds = sorted(
            _united_seeds(seeds, explained_together, precursor_ppm), key=seed_order
        )
    taken: set[str] = set()
    accepted = []
    for seed in seeds:
        reference_set = {owner.owner_id for owner in seed}
        if taken & reference_set:
            continue
        reference, shape, coefficients = fit(seed)
        if not coefficients.nonzero_count:
            continue
        offsets = drift.sample_offsets(coefficients, shape)
        flat = [
            (owner, rt - offsets[owner.sample_stem])
            for owner, rt in coordinates
            if owner.owner_id not in taken and owner.sample_stem in offsets
        ]
        candidates = (
            (overlap, len(band), band)
            for band in link(flat)
            if (overlap := sum(o.owner_id in reference_set for o in band))
            and direct(band) >= 2
        )
        best = max(candidates, key=lambda candidate: candidate[:2], default=None)
        if best is None:
            continue
        band = best[2]
        accepted.append(LinkedPeakBand(band, coefficients, reference))
        taken.update(owner.owner_id for owner in band)
    if not accepted:
        return tuple(LinkedPeakBand(band) for band in first)
    remaining = [
        (owner, rt) for owner, rt in coordinates if owner.owner_id not in taken
    ]
    return (*accepted, *(LinkedPeakBand(band) for band in link(remaining)))


def _united_seeds(
    seeds: Sequence[tuple[SampleLocalMS1Owner, ...]],
    explained_together: Callable[[Sequence[SampleLocalMS1Owner]], bool],
    precursor_ppm: float,
) -> tuple[tuple[SampleLocalMS1Owner, ...], ...]:
    """Merge seeds pairwise in seed order; each test covers both whole unions."""
    parent = list(range(len(seeds)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    centers = [median(owner.peak.mz for owner in seed) for seed in seeds]
    for i in range(len(seeds)):
        for j in range(i + 1, len(seeds)):
            left, right = root(i), root(j)
            if left == right or not within_ppm(centers[i], centers[j], precursor_ppm):
                continue
            union = [
                owner
                for k, seed in enumerate(seeds)
                if root(k) in (left, right)
                for owner in seed
            ]
            if explained_together(union):
                parent[right] = left
    united: dict[int, list[SampleLocalMS1Owner]] = {}
    for k, seed in enumerate(seeds):
        united.setdefault(root(k), []).extend(seed)
    return tuple(tuple(members) for members in united.values())


def join_bands_across_gaps(
    bands: Sequence[LinkedPeakBand],
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
) -> tuple[LinkedPeakBand, ...]:
    """Unite supported segments of one ion however far apart they were injected.

    A segment's level is the median of its members in the coordinates that
    linked them. Segments that never share an injection join when their levels
    differ by at most ``MAX_SEGMENT_LEVEL_DIFFERENCE_MIN`` and the whole row
    keeps its mass span and its level range within the same bounds. A segment
    whose compatible segments include one it shares an injection with, or two
    that share one, matches two different compounds and joins nothing. Nearest
    levels join first; ties fall to segment size and measured members.
    """
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}
    supported = [
        i
        for i, band in enumerate(bands)
        if sum(has_direct_support(o) for o in band.members) >= 2
        and all(o.sample_stem in injections for o in band.members)
    ]
    if len(supported) < 2:
        return tuple(bands)
    rank = {
        i: (-len(bands[i].members), measured_members(bands[i].members))
        for i in supported
    }
    samples = {i: {o.sample_stem for o in bands[i].members} for i in supported}
    masses = {
        i: (
            min(o.peak.mz for o in bands[i].members),
            max(o.peak.mz for o in bands[i].members),
        )
        for i in supported
    }
    level = {
        i: median(rt_by_owner[o.owner_id] for o in bands[i].members) for i in supported
    }
    compatible: dict[int, dict[int, float]] = defaultdict(dict)
    for x, a in enumerate(supported):
        for b in supported[x + 1 :]:
            difference = abs(level[a] - level[b])
            if _within_link_step(
                difference, MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
            ) and within_ppm(
                max(masses[a][1], masses[b][1]),
                min(masses[a][0], masses[b][0]),
                precursor_ppm,
            ):
                compatible[a][b] = compatible[b][a] = difference

    def unambiguous(i: int) -> bool:
        matches = [i, *compatible[i]]
        return all(
            samples[p].isdisjoint(samples[q])
            for k, p in enumerate(matches)
            for q in matches[k + 1 :]
        )

    joinable = {i for i in supported if compatible[i] and unambiguous(i)}
    parent = {i: i for i in supported}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    occupied = {i: set(samples[i]) for i in supported}
    mass_span = dict(masses)
    level_span = {i: (level[i], level[i]) for i in supported}
    edges = sorted(
        (difference, rank[a], rank[b], a, b)
        for a in joinable
        for b, difference in compatible[a].items()
        if b in joinable and rank[a] < rank[b]
    )
    for _, _, _, first, second in edges:
        left, right = root(first), root(second)
        if left == right or not occupied[left].isdisjoint(occupied[right]):
            continue
        low = min(mass_span[left][0], mass_span[right][0])
        high = max(mass_span[left][1], mass_span[right][1])
        earliest = min(level_span[left][0], level_span[right][0])
        latest = max(level_span[left][1], level_span[right][1])
        if not within_ppm(high, low, precursor_ppm) or not _within_link_step(
            latest - earliest, MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
        ):
            continue
        if rank[right] < rank[left]:
            left, right = right, left
        parent[right] = left
        occupied[left] |= occupied[right]
        mass_span[left] = low, high
        level_span[left] = earliest, latest
    segments: dict[int, list[int]] = defaultdict(list)
    for i in supported:
        segments[root(i)].append(i)
    return tuple(
        LinkedPeakBand(
            tuple(o for j in segments[i] for o in bands[j].members),
            band.coefficients,
            band.drift_reference,
        )
        if len(segments.get(i, ())) > 1
        else band
        for i, band in enumerate(bands)
        if i not in parent or root(i) == i
    )


def _lines_among_weaker_peaks(
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    candidates: Sequence[tuple[str, float, float]],
    *,
    injections: InjectionSequence,
    precursor_ppm: float,
) -> tuple[dict[str, int], dict[str, list[tuple[float, float, int]]]]:
    """Link measured and weaker peaks into lines.

    Returns each owner's line, and per sample every peak as (RT, m/z, line).
    """
    measured = [
        (owner.sample_stem, rt, owner.peak.mz, (0, owner.peak.measured_order_key))
        for owner, rt in coordinates
    ]
    weaker = [
        (stem, rt, mz, (1, mz))
        for stem, rt, mz in sorted(set(candidates))
        if stem in injections
    ]
    points = (*measured, *weaker)
    line_of_owner: dict[str, int] = {}
    peaks: dict[str, list[tuple[float, float, int]]] = defaultdict(list)
    for index, line in _linked_components(
        points,
        injections=injections,
        max_rt_step_min=MAX_CALIBRATED_RT_STEP_MIN,
        precursor_ppm=precursor_ppm,
    ):
        stem, rt, mz, _ = points[index]
        peaks[stem].append((rt, mz, line))
        if index < len(measured):
            line_of_owner[coordinates[index][0].owner_id] = line
    return line_of_owner, peaks


def _is_another_peak(distance: float) -> bool:
    """Far enough to be a second peak of the injection, near enough to be mistaken."""
    return (
        MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
        < abs(distance)
        <= 2 * MAX_CALIBRATED_RT_STEP_MIN
    )


def join_bands_through_link_candidates(
    bands: Sequence[LinkedPeakBand],
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    candidates: Sequence[tuple[str, float, float]],
    *,
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
) -> tuple[LinkedPeakBand, ...]:
    """Unite bands that weaker peaks of the same ion show to be one line.

    ``candidates`` are (sample, RT in these coordinates, m/z) of peaks the
    Backfill standard accepts and the Discovery standard does not. Linked
    together with the measured peaks they can connect two bands across
    injections where the line was too weak to be observed. A band takes the line
    that holds most of its members; established bands on one line that never
    share an injection join, within the whole row's mass span. Candidates never
    become members, split a band, or count as support. A band with one direct
    member is left as it is: one peak follows whichever line passes nearest, and
    a row made of such peaks would compete with the row that completes them.

    Linking follows the nearest peak, so when every line of an injection jumps
    together it can step from one line onto its neighbour. The peaks of one
    injection keep their spacing through such a jump: when members of one band
    mostly have a second peak some distance later, and members of the other
    mostly have a second peak the same distance earlier, the two bands are the
    two peaks of that pair and do not join. A band that holds a few members of
    the other peak is still judged by where most of its members sit.
    """
    if not candidates:
        return tuple(bands)
    line_of_owner, lined_peaks = _lines_among_weaker_peaks(
        coordinates, candidates, injections=injections, precursor_ppm=precursor_ppm
    )
    peaks_of_sample = {
        stem: [(rt, mz) for rt, mz, _ in peaks] for stem, peaks in lined_peaks.items()
    }
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}

    def neighbours(band: LinkedPeakBand) -> list[list[float]]:
        """Per member, the signed distances to the other peaks of its injection."""
        return [
            [
                rt - rt_by_owner[owner.owner_id]
                for rt, mz in peaks_of_sample[owner.sample_stem]
                if within_ppm(mz, owner.peak.mz, precursor_ppm)
                and _is_another_peak(rt - rt_by_owner[owner.owner_id])
            ]
            for owner in band.members
        ]

    def members_with(distances: list[list[float]], spacing: float) -> int:
        return sum(
            any(
                abs(value - spacing) <= MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
                for value in member
            )
            for member in distances
        )

    def are_one_pair(first: int, second: int) -> bool:
        a, b = neighbours(bands[first]), neighbours(bands[second])
        for earlier, later in ((a, b), (b, a)):
            for spacing in {v for member in earlier for v in member if v > 0}:
                before = members_with(earlier, spacing)
                after = members_with(later, -spacing)
                if (
                    before >= 2
                    and after >= 2
                    and before > members_with(earlier, -spacing)
                    and after > members_with(later, spacing)
                ):
                    return True
        return False

    on_line: dict[int, list[int]] = defaultdict(list)
    for i, band in enumerate(bands):
        if sum(has_direct_support(o) for o in band.members) < 2 or not all(
            o.sample_stem in injections for o in band.members
        ):
            continue
        lines: dict[int, int] = defaultdict(int)
        for owner in band.members:
            if owner.owner_id in line_of_owner:
                lines[line_of_owner[owner.owner_id]] += 1
        line, count = max(lines.items(), key=lambda item: (item[1], -item[0]))
        if 2 * count > len(band.members):
            on_line[line].append(i)
    parent = {i: i for members in on_line.values() for i in members}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    samples = {i: {o.sample_stem for o in bands[i].members} for i in parent}
    masses = {
        i: (
            min(o.peak.mz for o in bands[i].members),
            max(o.peak.mz for o in bands[i].members),
        )
        for i in parent
    }
    joined_bands = {i: [i] for i in parent}
    for members in on_line.values():
        ranked = sorted(
            members,
            key=lambda i: (-len(bands[i].members), measured_members(bands[i].members)),
        )
        for first in ranked:
            for second in ranked:
                left, right = root(first), root(second)
                if left == right or not samples[left].isdisjoint(samples[right]):
                    continue
                if any(
                    are_one_pair(x, y)
                    for x in joined_bands[left]
                    for y in joined_bands[right]
                ):
                    continue
                low = min(masses[left][0], masses[right][0])
                high = max(masses[left][1], masses[right][1])
                if not within_ppm(high, low, precursor_ppm):
                    continue
                parent[right] = left
                samples[left] |= samples[right]
                masses[left] = low, high
                joined_bands[left] += joined_bands[right]
    joined: dict[int, list[int]] = defaultdict(list)
    for i in sorted(parent):
        joined[root(i)].append(i)
    return tuple(
        LinkedPeakBand(
            tuple(o for j in joined[i] for o in bands[j].members),
            band.coefficients,
            band.drift_reference,
        )
        if len(joined.get(i, ())) > 1
        else band
        for i, band in enumerate(bands)
        if i not in parent or root(i) == i
    )


def settle_members_on_lines(
    bands: Sequence[LinkedPeakBand],
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    candidates: Sequence[tuple[str, float, float]],
    *,
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
) -> tuple[LinkedPeakBand, ...]:
    """Give single members to the line the weaker peaks show them on.

    An established band's line is the one holding most of its members. With the
    weaker peaks of ``candidates`` linked in, a line is known in injections the
    band has no member in, so three member-level facts can be read:

    - a member that is not on its band's line, in an injection where that line
      has its own peak, is another peak. It leaves the band, which keeps its
      line; the band's value there is left to Backfill.
    - such other peaks, and direct peaks of unestablished bands that are other
      peaks of the same band, are one compound when they share a line: two or
      more direct ones make a row.
    - a peak of an unestablished band, or of an established band with no line
      of its own, that is on an established band's line within
      ``MAX_SEGMENT_LEVEL_DIFFERENCE_MIN`` of that band's nearest members joins
      it, where the band has no member yet.

    A line held by two established bands decides nothing.
    """
    if not candidates:
        return tuple(bands)
    line_of_owner, peaks = _lines_among_weaker_peaks(
        coordinates, candidates, injections=injections, precursor_ppm=precursor_ppm
    )
    rt = {owner.owner_id: value for owner, value in coordinates}

    def direct(members: Sequence[SampleLocalMS1Owner]) -> int:
        return sum(has_direct_support(o) for o in members)

    def own_line(members: Sequence[SampleLocalMS1Owner]) -> int | None:
        counts: dict[int, int] = defaultdict(int)
        for owner in members:
            if owner.owner_id in line_of_owner:
                counts[line_of_owner[owner.owner_id]] += 1
        if not counts:
            return None
        line, count = max(counts.items(), key=lambda item: (item[1], -item[0]))
        return line if 2 * count > len(members) else None

    located = [all(o.sample_stem in injections for o in band.members) for band in bands]
    line_of_row = {
        i: line
        for i, band in enumerate(bands)
        if located[i]
        and direct(band.members) >= 2
        and (line := own_line(band.members)) is not None
    }
    rows_of_line: dict[int, list[int]] = defaultdict(list)
    for i, line in line_of_row.items():
        rows_of_line[line].append(i)
    row_of_line = {
        line: rows[0] for line, rows in rows_of_line.items() if len(rows) == 1
    }
    members = {i: list(band.members) for i, band in enumerate(bands)}

    def is_other_peak_of(owner: SampleLocalMS1Owner, row: int) -> bool:
        return line_of_owner.get(owner.owner_id) != line_of_row[row] and any(
            line == line_of_row[row]
            and within_ppm(mz, owner.peak.mz, precursor_ppm)
            and _is_another_peak(value - rt[owner.owner_id])
            for value, mz, line in peaks[owner.sample_stem]
        )

    def level_near(row: int, sample_stem: str) -> float:
        nearest = sorted(
            members[row],
            key=lambda o: (
                injections.position_gap(o.sample_stem, sample_stem),
                o.sample_stem,
            ),
        )[:4]
        return median(rt[o.owner_id] for o in nearest)

    def fits_mass(row_members: Sequence[SampleLocalMS1Owner], mz: float) -> bool:
        masses = [o.peak.mz for o in row_members] + [mz]
        return within_ppm(max(masses), min(masses), precursor_ppm)

    others: dict[tuple[int, int], list[SampleLocalMS1Owner]] = defaultdict(list)
    for row, line in line_of_row.items():
        if row_of_line.get(line) != row:
            continue
        stray = [o for o in members[row] if is_other_peak_of(o, row)]
        if stray and direct(members[row]) - direct(stray) >= 2:
            gone = {o.owner_id for o in stray}
            members[row] = [o for o in members[row] if o.owner_id not in gone]
            for owner in stray:
                others[row, line_of_owner[owner.owner_id]].append(owner)
    loose = [
        i
        for i, band in enumerate(bands)
        if located[i] and i not in line_of_row and direct(band.members)
    ]
    for i in loose:
        kept = []
        for owner in members[i]:
            target = row_of_line.get(line_of_owner.get(owner.owner_id, -1))
            if (
                target is not None
                and all(o.sample_stem != owner.sample_stem for o in members[target])
                and fits_mass(members[target], owner.peak.mz)
                and _within_link_step(
                    abs(rt[owner.owner_id] - level_near(target, owner.sample_stem)),
                    MAX_SEGMENT_LEVEL_DIFFERENCE_MIN,
                )
            ):
                members[target].append(owner)
                continue
            rival = next(
                (
                    r
                    for r in sorted(row_of_line.values())
                    if owner.owner_id in line_of_owner and is_other_peak_of(owner, r)
                ),
                None,
            )
            if rival is not None and has_direct_support(owner):
                others[rival, line_of_owner[owner.owner_id]].append(owner)
            kept.append(owner)
        members[i] = kept
    made: list[tuple[SampleLocalMS1Owner, ...]] = []
    taken: set[str] = set()
    for (_, _), owners in sorted(others.items()):
        chosen: dict[str, SampleLocalMS1Owner] = {}
        for owner in sorted(owners, key=lambda o: (o.sample_stem, o.owner_id)):
            if owner.sample_stem not in chosen and fits_mass(
                tuple(chosen.values()), owner.peak.mz
            ):
                chosen[owner.sample_stem] = owner
        if direct(tuple(chosen.values())) >= 2:
            made.append(tuple(chosen.values()))
            taken.update(o.owner_id for o in chosen.values())
    result: list[LinkedPeakBand] = []
    for i, band in enumerate(bands):
        left = tuple(o for o in members[i] if o.owner_id not in taken)
        if left == band.members:
            result.append(band)
        elif left:
            result.append(LinkedPeakBand(left, band.coefficients, band.drift_reference))
    placed = {o.owner_id for band in result for o in band.members} | taken
    result.extend(
        LinkedPeakBand((owner,))
        for owners in others.values()
        for owner in owners
        if owner.owner_id not in placed
    )
    result.extend(LinkedPeakBand(owners) for owners in made)
    return tuple(result)


def competing_band_members(
    members: Sequence[SampleLocalMS1Owner],
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
) -> tuple[tuple[SampleLocalMS1Owner, SampleLocalMS1Owner], ...]:
    """Give each selected member's admissible rivals without changing membership.

    Coordinates are the same plane that linked this band, including its frozen
    drift adjustment if it used one. Replacing one member must leave both
    direct support and connectivity intact, even if that member was a bridge.
    """
    direct_count = sum(has_direct_support(owner) for owner in members)
    if direct_count < 2:
        return ()
    points_by_sample: dict[str, list[tuple[SampleLocalMS1Owner, float]]] = defaultdict(
        list
    )
    rt_by_owner: dict[str, float] = {}
    for owner, rt in coordinates:
        points_by_sample[owner.sample_stem].append((owner, rt))
        rt_by_owner[owner.owner_id] = rt

    result: list[tuple[SampleLocalMS1Owner, SampleLocalMS1Owner]] = []
    for selected in members:
        points = points_by_sample[selected.sample_stem]
        if len(points) < 2:
            continue
        direct_without_member = direct_count - has_direct_support(selected)
        peers = tuple(
            (owner, rt_by_owner[owner.owner_id])
            for owner in members
            if owner.sample_stem != selected.sample_stem
        )
        low = min(owner.peak.mz for owner, _ in peers)
        high = max(owner.peak.mz for owner, _ in peers)
        neighbor_rts = {
            owner.owner_id: rt
            for owner, rt in peers
            if (gap := injections.position_gap(owner.sample_stem, selected.sample_stem))
            is not None
            and 0 < gap <= MAX_INJECTION_GAP
        }
        components = None
        for rival, rival_rt in sorted(
            points, key=lambda point: (point[1], point[0].peak.measured_order_key)
        ):
            if rival.peak == selected.peak or (
                direct_without_member + has_direct_support(rival) < 2
            ):
                continue
            mz = rival.peak.mz
            if not within_ppm(max(high, mz), min(low, mz), precursor_ppm):
                continue
            neighbors = {
                owner_id
                for owner_id, rt in neighbor_rts.items()
                if _within_link_step(abs(rt - rival_rt), MAX_CALIBRATED_RT_STEP_MIN)
            }
            if not neighbors:
                continue
            if components is None:
                components = link_peak_bands(
                    peers,
                    injections=injections,
                    precursor_ppm=precursor_ppm,
                )
            if all(
                any(owner.owner_id in neighbors for owner in component)
                for component in components
            ):
                result.append((selected, rival))
    return tuple(result)


def band_extension_distance(
    members: Sequence[tuple[SampleLocalMS1Owner, float]],
    candidate: tuple[SampleLocalMS1Owner, float],
    *,
    injections: InjectionSequence,
    precursor_ppm: float,
) -> float | None:
    """Closest admissible link into a band's otherwise empty injection."""
    owner, rt = candidate
    if owner.sample_stem not in injections:
        return None
    mz = owner.peak.mz
    lo = hi = mz
    closest = None
    for peer, peer_rt in members:
        gap = injections.position_gap(owner.sample_stem, peer.sample_stem)
        if gap == 0:
            return None
        lo, hi = min(lo, peer.peak.mz), max(hi, peer.peak.mz)
        if gap is not None and gap <= MAX_INJECTION_GAP:
            step = abs(peer_rt - rt)
            if _within_link_step(step, MAX_CALIBRATED_RT_STEP_MIN) and (
                closest is None or step < closest
            ):
                closest = step
    if not within_ppm(hi, lo, precursor_ppm):
        return None
    return closest
