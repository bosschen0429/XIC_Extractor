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
MAX_REFERENCE_DIFFERENCE_MIN = 0.1
MIN_REFERENCE_INJECTIONS = 2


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

    Supported segments that never share an injection join when either holds,
    and the whole row keeps its mass span:

    - their levels, the medians of their members in the coordinates that linked
      them, differ by at most ``MAX_SEGMENT_LEVEL_DIFFERENCE_MIN``, and so does
      the level range of the whole row;
    - both keep a steady distance to one established band in the injections
      they share with it, and those distances agree within
      ``MAX_REFERENCE_DIFFERENCE_MIN``. A difference inside one injection does
      not move with that injection's shift, so this also follows a band whose
      level the calibration leaves drifting. A band that does not move with the
      segment gives an unsteady distance and is no reference.

    A segment whose compatible segments include one it shares an injection with,
    or two that share one, matches two different compounds and joins nothing.
    Nearest first; ties fall to segment size and measured members.
    """
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}
    direct = {
        i: sum(has_direct_support(o) for o in band.members)
        for i, band in enumerate(bands)
    }
    supported = [
        i
        for i, band in enumerate(bands)
        if direct[i] >= 2 and all(o.sample_stem in injections for o in band.members)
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
        (difference, rank[a], rank[b], a, b, by_level)
        for a in joinable
        for b, (difference, by_level) in compatible[a].items()
        if b in joinable and rank[a] < rank[b]
    )
    for _, _, _, first, second, by_level in edges:
        left, right = root(first), root(second)
        if left == right or not occupied[left].isdisjoint(occupied[right]):
            continue
        low = min(mass_span[left][0], mass_span[right][0])
        high = max(mass_span[left][1], mass_span[right][1])
        earliest = min(level_span[left][0], level_span[right][0])
        latest = max(level_span[left][1], level_span[right][1])
        if not within_ppm(high, low, precursor_ppm) or (
            by_level
            and not _within_link_step(
                latest - earliest, MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
            )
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
    measured = [
        (owner.sample_stem, rt, owner.peak.mz, (0, owner.peak.measured_order_key))
        for owner, rt in coordinates
    ]
    weaker = [
        (stem, rt, mz, (1, mz))
        for stem, rt, mz in sorted(set(candidates))
        if stem in injections
    ]
    line_of_owner = {
        coordinates[index][0].owner_id: line
        for index, line in _linked_components(
            (*measured, *weaker),
            injections=injections,
            max_rt_step_min=MAX_CALIBRATED_RT_STEP_MIN,
            precursor_ppm=precursor_ppm,
        )
        if index < len(measured)
    }
    peaks_of_sample: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for stem, rt, mz, _ in (*measured, *weaker):
        peaks_of_sample[stem].append((rt, mz))
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}

    def neighbours(band: LinkedPeakBand) -> list[list[float]]:
        """Per member, the signed distances to the other peaks of its injection."""
        return [
            [
                rt - rt_by_owner[owner.owner_id]
                for rt, mz in peaks_of_sample[owner.sample_stem]
                if within_ppm(mz, owner.peak.mz, precursor_ppm)
                and MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
                < abs(rt - rt_by_owner[owner.owner_id])
                <= 2 * MAX_CALIBRATED_RT_STEP_MIN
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
