"""Link measured peaks in an injection-ordered RT plane."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from itertools import combinations
from math import inf, isclose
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
MAX_REFERENCE_DIFFERENCE_MIN = 0.1
SHARED_SHIFT_WINDOW_MIN = 0.8
MAX_SHARED_SHIFT_DIFFERENCE_MIN = 0.08
MIN_REFERENCE_INJECTIONS = 2


def _within_link_step(step: float, limit: float) -> bool:
    return step <= limit or isclose(step, limit, rel_tol=0.0, abs_tol=1e-12)


def link_peak_bands(
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    max_rt_step_min: float = MAX_CALIBRATED_RT_STEP_MIN,
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
    on_one_level: bool = False,
) -> tuple[tuple[SampleLocalMS1Owner, ...], ...]:
    """Partition one workset, joining the closest admissible links first.

    A link's distance is its RT step plus ``INJECTION_GAP_WEIGHT_MIN`` per
    injection apart, so between nearly equal steps the nearer injection links
    first. Distance ties prefer shorter injection gaps, then measured peak order.
    Components carry their occupied injections and their *whole* mass span;
    transitive pairwise bounds alone would allow an out-of-tolerance band.
    Peaks with no known injection position have no links.

    Links reach ``MAX_INJECTION_GAP`` injections because a coordinate that
    still drifts is comparable only between neighbours. ``on_one_level`` says
    the coordinates have a band's drift removed, so its peaks sit on one level
    however far apart they were injected: peaks farther apart then also link
    when they agree within ``MAX_SEGMENT_LEVEL_DIFFERENCE_MIN``.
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
        far_step_min=MAX_SEGMENT_LEVEL_DIFFERENCE_MIN if on_one_level else None,
    ):
        bands.setdefault(component, []).append(coordinates[index][0])
    return tuple(tuple(band) for band in bands.values())


def _linked_components(
    points: Sequence[tuple[str, float, float, tuple[object, ...]]],
    *,
    injections: InjectionSequence,
    max_rt_step_min: float,
    precursor_ppm: float,
    far_step_min: float | None = None,
) -> tuple[tuple[int, int], ...]:
    """(input index, component) of each (sample, RT, m/z, tie key), in link order.

    With ``far_step_min``, peaks more than ``MAX_INJECTION_GAP`` injections
    apart also link when their RT agree within it.

    Peaks of one mass around one RT keep their elution order and spacing from
    one injection to the next, whatever moves them together. A link between
    two injections implies a shift; when that shift also joins another pair of
    their same-mass peaks, both pairs say the same thing about the two
    injections. Such links are made before every other link, so a peak follows
    its own line through a step that would otherwise bring it nearer to a
    neighbouring line's earlier peak. Without a same-mass neighbour nothing
    changes.
    """
    ordered = injections.ordered_rows(
        list(enumerate(points)),
        stem=lambda item: item[1][0],
        within_sample=lambda item: (item[1][1], item[1][3], item[1][0]),
        by_position=True,
    )
    stems = [point[0] for _, point in ordered]
    ranks = [injections.position(stem) for stem in stems]
    peaks_at: dict[int | None, list[tuple[float, float]]] = defaultdict(list)
    for (_, (_, rt, mz, _)), rank in zip(ordered, ranks, strict=True):
        if rank is not None:
            peaks_at[rank].append((rt, mz))
    for peaks in peaks_at.values():
        peaks.sort()

    def alone(i: int, j: int) -> bool:
        """False when the shift from i to j also joins another same-mass pair.

        A peak within the tolerance of either end is the same evidence, not
        another pair.
        """
        _, left_rt, mz, _ = ordered[i][1]
        right_rt = ordered[j][1][1]
        lefts, rights = peaks_at[ranks[i]], peaks_at[ranks[j]]
        if len(lefts) < 2 or len(rights) < 2:
            return True
        shift = right_rt - left_rt
        tolerance = MAX_SHARED_SHIFT_DIFFERENCE_MIN
        first = bisect_left(lefts, (left_rt - SHARED_SHIFT_WINDOW_MIN,))
        last = bisect_right(lefts, (left_rt + SHARED_SHIFT_WINDOW_MIN, inf))
        for rt, other_mz in lefts[first:last]:
            if abs(rt - left_rt) <= tolerance or not within_ppm(
                max(mz, other_mz), min(mz, other_mz), precursor_ppm
            ):
                continue
            low = bisect_left(rights, (rt + shift - tolerance,))
            high = bisect_right(rights, (rt + shift + tolerance, inf))
            if any(
                abs(partner_rt - right_rt) > tolerance
                and within_ppm(max(mz, partner_mz), min(mz, partner_mz), precursor_ppm)
                for partner_rt, partner_mz in rights[low:high]
            ):
                return False
        return True

    edges: list[tuple[bool, float, int, int, int]] = []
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
                edges.append(
                    (alone(i, j), step + INJECTION_GAP_WEIGHT_MIN * gap, gap, i, j)
                )
    if far_step_min is not None:
        by_rt = sorted(
            (point[1], i, rank)
            for (i, (_, point)), rank in zip(enumerate(ordered), ranks, strict=True)
            if rank is not None
        )
        for first, (left_rt, i, left_rank) in enumerate(by_rt):
            for right_rt, j, right_rank in by_rt[first + 1 :]:
                step = right_rt - left_rt
                if not _within_link_step(step, far_step_min):
                    break
                gap = abs(left_rank - right_rank)
                if gap > MAX_INJECTION_GAP:
                    edges.append(
                        (
                            True,
                            step + INJECTION_GAP_WEIGHT_MIN * gap,
                            gap,
                            min(i, j),
                            max(i, j),
                        )
                    )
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

    for _, _, _, i, j in edges:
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
    same_mass_place: tuple[bool, bool] | None = None
    """Whether the band is the earlier of two same-mass peaks, and the later;
    None where its direct members do not show it."""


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
    Flattened by a fit, the band is one level across the batch (B and M are
    measured in every injection, not extrapolated), so those relinks also join
    peaks any number of injections apart that agree at that level.
    """

    def link(
        points: Sequence[tuple[SampleLocalMS1Owner, float]],
        *,
        flattened: bool = False,
    ):
        return link_peak_bands(
            points,
            injections=injections,
            precursor_ppm=precursor_ppm,
            on_one_level=flattened,
        )

    first = link(coordinates)
    if drift is None or not drift.anchors:
        return tuple(LinkedPeakBand(band) for band in first)
    shifts = drift.sample_shift_min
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
                    shifts.get(owner.sample_stem),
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
        return len(link(flat, flattened=True)) == 1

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
            for band in link(flat, flattened=True)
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


def _opposite_peak_sides(a: list[list[float]], b: list[list[float]]) -> bool:
    """Do the same-injection neighbours put the bands on opposite sides of a pair?"""

    def members_with(distances: list[list[float]], spacing: float) -> int:
        return sum(
            any(
                abs(value - spacing) <= MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
                for value in member
            )
            for member in distances
        )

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


def _candidate_lines(
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    candidates: Sequence[tuple[str, float, float]],
    injections: InjectionSequence,
    precursor_ppm: float,
) -> dict[str, int]:
    """Line of each measured owner after linking with the weaker peaks."""
    points = [
        (owner.sample_stem, rt, owner.peak.mz, (0, owner.peak.measured_order_key))
        for owner, rt in coordinates
    ]
    weaker = [(stem, rt, mz, (1, mz)) for stem, rt, mz in candidates]
    return {
        coordinates[index][0].owner_id: line
        for index, line in _linked_components(
            (*points, *weaker),
            injections=injections,
            max_rt_step_min=MAX_CALIBRATED_RT_STEP_MIN,
            precursor_ppm=precursor_ppm,
        )
        if index < len(coordinates)
    }


def join_bands_across_gaps(
    bands: Sequence[LinkedPeakBand],
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    candidates: Sequence[tuple[str, float, float]],
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
) -> tuple[LinkedPeakBand, ...]:
    """Join established segments by level, distance to a reference, or a weak line.

    ``coordinates`` are the frame's linking RT with no band's drift removed: a
    band's own drift is evidence only where its peaks are, and extrapolating it
    over a gap made distinct compounds coincide (see "Injection adjacency only
    chains" in docs/product/alignment.md).

    Level and reference proposals retain the ambiguity check on co-occurring bands.
    Weaker peaks (sample, RT in these coordinates, m/z) can then link bands whose
    members mostly follow the same line. Candidates never become members or support.
    A reference or weak line cannot bridge bands on opposite sides of a
    same-injection pair. For weak links, check both the original segments and
    the bands entering that step: the other peak may recur once per segment.
    A directly matching level keeps its own checks.
    """
    supported = [
        i
        for i, band in enumerate(bands)
        if sum(has_direct_support(o) for o in band.members) >= 2
        and all(o.sample_stem in injections for o in band.members)
    ]
    if len(supported) < 2:
        return tuple(bands)
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}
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
    position = {
        i: {o.sample_stem: rt_by_owner[o.owner_id] for o in bands[i].members}
        for i in supported
    }

    def distance_to(i: int, reference: int) -> float | None:
        shared = position[i].keys() & position[reference].keys()
        if len(shared) < MIN_REFERENCE_INJECTIONS:
            return None
        differences = [position[i][s] - position[reference][s] for s in shared]
        center = median(differences)
        spread = 1.4826 * median(abs(value - center) for value in differences)
        return center if spread <= MAX_REFERENCE_DIFFERENCE_MIN else None

    references = supported
    distance = {
        (i, reference): distance_to(i, reference)
        for i in supported
        for reference in references
        if reference != i
    }

    def reference_difference(a: int, b: int) -> float | None:
        agreed = [
            abs(first - second)
            for reference in references
            if (first := distance.get((a, reference))) is not None
            and (second := distance.get((b, reference))) is not None
        ]
        closest = min(agreed, default=None)
        if closest is None or not _within_link_step(
            closest, MAX_REFERENCE_DIFFERENCE_MIN
        ):
            return None
        return closest

    compatible: dict[int, dict[int, tuple[float, bool]]] = defaultdict(dict)
    for x, a in enumerate(supported):
        for b in supported[x + 1 :]:
            if not within_ppm(
                max(masses[a][1], masses[b][1]),
                min(masses[a][0], masses[b][0]),
                precursor_ppm,
            ):
                continue
            difference = abs(level[a] - level[b])
            if _within_link_step(difference, MAX_SEGMENT_LEVEL_DIFFERENCE_MIN):
                compatible[a][b] = compatible[b][a] = (difference, True)
            elif (
                samples[a].isdisjoint(samples[b])
                and (referenced := reference_difference(a, b)) is not None
            ):
                compatible[a][b] = compatible[b][a] = (referenced, False)

    def unambiguous(i: int) -> bool:
        matches = [i, *compatible[i]]
        return all(
            samples[p].isdisjoint(samples[q])
            for k, p in enumerate(matches)
            for q in matches[k + 1 :]
        )

    joinable = {i for i in supported if compatible[i] and unambiguous(i)}
    weak = sorted({point for point in candidates if point[0] in injections})
    peaks_of_sample: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for owner, rt in coordinates:
        peaks_of_sample[owner.sample_stem].append((rt, owner.peak.mz))
    for stem, rt, mz in weak:
        peaks_of_sample[stem].append((rt, mz))

    @cache
    def neighbours(i: int) -> list[list[float]]:
        return [
            [
                rt - rt_by_owner[owner.owner_id]
                for rt, mz in peaks_of_sample[owner.sample_stem]
                if within_ppm(mz, owner.peak.mz, precursor_ppm)
                and MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
                < abs(rt - rt_by_owner[owner.owner_id])
                <= 2 * MAX_CALIBRATED_RT_STEP_MIN
            ]
            for owner in bands[i].members
        ]

    @cache
    def opposite(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
        return _opposite_peak_sides(
            [member for i in a for member in neighbours(i)],
            [member for i in b for member in neighbours(i)],
        )

    parent = {i: i for i in supported}
    parts = {i: [i] for i in supported}
    pair_evidence: dict[int, list[tuple[int, ...]]] = {i: [(i,)] for i in supported}
    level_span = {i: (level[i], level[i]) for i in supported}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(first: int, second: int, *, by_level: bool) -> None:
        left, right = root(first), root(second)
        if left == right or not samples[left].isdisjoint(samples[right]):
            return
        low = min(masses[left][0], masses[right][0])
        high = max(masses[left][1], masses[right][1])
        earliest = min(level_span[left][0], level_span[right][0])
        latest = max(level_span[left][1], level_span[right][1])
        if not within_ppm(high, low, precursor_ppm) or (
            by_level
            and not _within_link_step(
                latest - earliest, MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
            )
        ):
            return
        if not by_level and any(
            opposite(a, b) for a in pair_evidence[left] for b in pair_evidence[right]
        ):
            return
        if rank[right] < rank[left]:
            left, right = right, left
        parent[right] = left
        parts[left].extend(parts.pop(right))
        pair_evidence[left].extend(pair_evidence.pop(right))
        samples[left] |= samples[right]
        masses[left] = low, high
        level_span[left] = earliest, latest

    edges = sorted(
        (difference, rank[a], rank[b], a, b, by_level)
        for a in joinable
        for b, (difference, by_level) in compatible[a].items()
        if b in joinable and rank[a] < rank[b]
    )
    for _, _, _, first, second, by_level in edges:
        join(first, second, by_level=by_level)

    if weak and len(parts) > 1:
        line = _candidate_lines(coordinates, weak, injections, precursor_ppm)
        on_line: dict[int, list[int]] = defaultdict(list)
        for i, indices in parts.items():
            members = tuple(o for j in indices for o in bands[j].members)
            counts = Counter(line[o.owner_id] for o in members)
            top, count = counts.most_common(1)[0]
            if 2 * count > len(members):
                on_line[top].append(i)
                rank[i] = (-len(members), measured_members(members))
                if len(indices) > 1:
                    pair_evidence[i].append(tuple(indices))
        for indices in on_line.values():
            for first, second in combinations(sorted(indices, key=rank.__getitem__), 2):
                join(first, second, by_level=False)

    return tuple(
        LinkedPeakBand(
            tuple(o for j in sorted(parts[i]) for o in bands[j].members),
            band.coefficients,
            band.drift_reference,
        )
        if i in parts and len(parts[i]) > 1
        else band
        for i, band in enumerate(bands)
        if i not in parent or i in parts
    )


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
