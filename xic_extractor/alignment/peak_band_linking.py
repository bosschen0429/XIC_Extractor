"""Link measured peaks in an injection-ordered RT plane."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from itertools import combinations
from math import isclose
from statistics import median

from xic_extractor.alignment.membership_risk import measured_members
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner, masses_by_role
from xic_extractor.alignment.rt_drift import (
    MIN_COEFFICIENT_MEMBERS,
    BandDrift,
    RtDriftModel,
    _own_fit,
)
from xic_extractor.mass_accuracy import absolute_ppm_error, within_ppm
from xic_extractor.peak_detection.same_mass_neighbours import (
    Neighbours,
    comparable_offsets,
)
from xic_extractor.samples.injection_timeline import InjectionSequence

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
LINE_NEIGHBOURS = 6
MAX_NEARBY_MASS_DIFFERENCE_PPM = 5.0


def allowed_extra_peaks(shorter: int) -> int:
    """Injections two parts of one line may share, for the shorter part's peaks.

    Two compounds share most injections that hold both; a line crossed by a
    stray peak shares one, or a few where the line is long.
    """
    return max(1, shorter // 10)


type _MassRanges = dict[str, tuple[float, float]]


def _extend(left: _MassRanges, right: _MassRanges) -> _MassRanges:
    """Carry the whole observed range of each role through transitive joins."""
    combined = left.copy()
    for label, (lo, hi) in right.items():
        first, last = left.get(label, (lo, hi))
        combined[label] = min(first, lo), max(last, hi)
    return combined


def _ranges(members: Sequence[SampleLocalMS1Owner]) -> _MassRanges:
    ranges: _MassRanges = {}
    for owner in members:
        ranges = _extend(
            ranges, {label: (p.mz, p.mz) for label, p in owner.hypothesis.group.members}
        )
    return ranges


def _fits(ranges: _MassRanges, ppm: float) -> bool:
    return all(within_ppm(hi, lo, ppm) for lo, hi in ranges.values())


def members_where_lines_meet(
    a: Sequence[SampleLocalMS1Owner],
    b: Sequence[SampleLocalMS1Owner],
    injections: InjectionSequence,
) -> tuple[list[SampleLocalMS1Owner], list[SampleLocalMS1Owner]]:
    """The peaks of each side injected close to a peak of the other."""

    def near(
        side: Sequence[SampleLocalMS1Owner], other: Sequence[SampleLocalMS1Owner]
    ) -> list[SampleLocalMS1Owner]:
        return [
            owner
            for owner in side
            if any(
                (gap := injections.position_gap(owner.sample_stem, peer.sample_stem))
                and gap <= MAX_INJECTION_GAP
                for peer in other
            )
        ]

    return near(a, b), near(b, a)


def same_mass_nearby(
    a: Sequence[SampleLocalMS1Owner],
    b: Sequence[SampleLocalMS1Owner],
    injections: InjectionSequence,
) -> bool:
    """Whether the two sides have one mass where they meet.

    Two ions of one RT differ by the same mass everywhere, a line whose mass
    creeps only between its far ends. A weak peak can read several ppm off, so
    the typical mass of each side is compared, not one peak with another.
    """
    first, second = (
        {role: median(masses) for role, masses in masses_by_role(side).items()}
        for side in members_where_lines_meet(a, b, injections)
    )
    shared = first.keys() & second.keys()
    return bool(shared) and all(
        within_ppm(first[role], second[role], MAX_NEARBY_MASS_DIFFERENCE_PPM)
        for role in shared
    )


def mass_span_ppm(members: Sequence[SampleLocalMS1Owner]) -> float:
    return max(absolute_ppm_error(hi, lo) for lo, hi in _ranges(members).values())


def takes_mass(
    members: Sequence[SampleLocalMS1Owner],
    candidate: SampleLocalMS1Owner,
    *,
    injections: InjectionSequence,
    precursor_ppm: float,
) -> bool:
    """Whether a peak has the mass of these members of one band.

    One span holds the whole band. A rejoined band whose mass creeps beyond it
    is compared where the peak was injected.
    """
    ranges = _ranges(members)
    incoming = _ranges((candidate,))
    if ranges.keys().isdisjoint(incoming):
        return False
    if not _fits(ranges, precursor_ppm):
        return same_mass_nearby(members, (candidate,), injections)
    return _fits(_extend(ranges, incoming), precursor_ppm)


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
    points = [_point(owner, rt) for owner, rt in coordinates]
    bands: dict[int, list[SampleLocalMS1Owner]] = {}
    for index, component in _linked_components(
        points,
        coordinates=coordinates,
        injections=injections,
        max_rt_step_min=max_rt_step_min,
        precursor_ppm=precursor_ppm,
        far_step_min=MAX_SEGMENT_LEVEL_DIFFERENCE_MIN if on_one_level else None,
    ):
        bands.setdefault(component, []).append(coordinates[index][0])
    return tuple(tuple(band) for band in bands.values())


type _Point = tuple[str, float, float, tuple[object, ...], Neighbours | None]
"""(sample, RT, m/z, tie key, the peak's same-mass neighbours)."""


def _point(owner: SampleLocalMS1Owner, rt: float) -> _Point:
    return (
        owner.sample_stem,
        rt,
        owner.peak.mz,
        (0, owner.peak.measured_order_key),
        owner.same_mass_neighbours,
    )


def _linked_components(
    points: Sequence[_Point],
    *,
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    injections: InjectionSequence,
    max_rt_step_min: float,
    precursor_ppm: float,
    far_step_min: float | None = None,
    expendable_from: int | None = None,
) -> tuple[tuple[int, int], ...]:
    """(input index, component) of each point, in link order.

    Two components that share an injection stay apart. The points from input
    index ``expendable_from`` on are only signs of a line: where the shared
    injections are few and one such point stands off the line in each, those
    points leave the line and the components link.

    With ``far_step_min``, peaks more than ``MAX_INJECTION_GAP`` injections
    apart also link when their RT agree within it.

    Peaks of one mass around one RT keep their elution order and spacing from
    one injection to the next, whatever moves them together. A link between
    two injections implies a shift; when both peaks have a comparable same-mass
    neighbour at one offset, the shift also joins that pair, and both pairs say the same
    thing about the two injections. Such links are made before every other
    link, so a peak follows its own line through a step that would otherwise
    bring it nearer to a neighbouring line's earlier peak. Without a same-mass
    neighbour nothing changes.
    """
    ordered = injections.ordered_rows(
        list(enumerate(points)),
        stem=lambda item: item[1][0],
        within_sample=lambda item: (item[1][1], item[1][3], item[1][0]),
        by_position=True,
    )
    ranks = [injections.position(point[0]) for _, point in ordered]
    offsets = [
        comparable_offsets(point[4], SHARED_SHIFT_WINDOW_MIN) for _, point in ordered
    ]

    def alone(i: int, j: int) -> bool:
        """False when both peaks have a comparable same-mass neighbour at one
        offset."""
        return not any(
            abs(left - right) <= MAX_SHARED_SHIFT_DIFFERENCE_MIN
            for left in offsets[i]
            for right in offsets[j]
        )

    edges: list[tuple[bool, float, int, int, int]] = []
    for i, (_, (_, left_rt, _, _, _)) in enumerate(ordered):
        if (left_rank := ranks[i]) is None:
            break
        for j in range(i + 1, len(ordered)):
            if (right_rank := ranks[j]) is None:
                break
            gap = right_rank - left_rank
            if gap > MAX_INJECTION_GAP:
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
            for next_index in range(first + 1, len(by_rt)):
                right_rt, j, right_rank = by_rt[next_index]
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
    primary = (
        coordinates[0][0].hypothesis.group.members[0][0] if coordinates else "reference"
    )
    ranges = [
        _ranges((coordinates[index][0],))
        if index < len(coordinates)
        else {primary: (point[2], point[2])}
        for index, point in ordered
    ]

    components = [[index] for index in range(len(ordered))]
    given_up = [0] * len(ordered)
    dropped: set[int] = set()

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def off_line(left: int, right: int, shared: set[int | None]) -> set[int] | None:
        """The expendable points to drop so the components share no injection."""
        if expendable_from is None or len(shared) + given_up[left] + given_up[
            right
        ] > allowed_extra_peaks(min(len(components[left]), len(components[right]))):
            return None
        points_of = components[left] + components[right]
        result = set()
        for rank in shared:
            here = [k for k in points_of if ranks[k] == rank]
            near = sorted(
                (abs(other - rank), k)
                for k in points_of
                if (other := ranks[k]) is not None
                and rank is not None
                and k not in here
            )[:LINE_NEIGHBOURS]
            line_rt = median(ordered[k][1][1] for _, k in near)
            extra = max(here, key=lambda k: abs(ordered[k][1][1] - line_rt))
            if ordered[extra][0] < expendable_from:
                return None
            result.add(extra)
        return result

    for _, _, _, i, j in edges:
        if i in dropped or j in dropped:
            continue
        left, right = root(i), root(j)
        if left == right:
            continue
        extra: set[int] = set()
        if shared := occupied[left] & occupied[right]:
            found = off_line(left, right, shared)
            if found is None or i in found or j in found:
                continue
            extra = found
        if ranges[left].keys().isdisjoint(ranges[right]):
            continue
        combined = _extend(ranges[left], ranges[right])
        if not _fits(combined, precursor_ppm):
            continue
        if len(occupied[left]) < len(occupied[right]):
            left, right = right, left
        parent[right] = left
        occupied[left].update(occupied[right])
        ranges[left] = combined
        given_up[left] += given_up[right] + len(extra)
        dropped |= extra
        components[left] = [
            k for k in components[left] + components[right] if k not in extra
        ]
    return tuple(
        (index, len(ordered) + k if k in dropped else root(k))
        for k, (index, _) in enumerate(ordered)
    )


@dataclass(frozen=True, slots=True)
class LinkedPeakBand:
    """Members and the drift that authorized their link, if any."""

    members: tuple[SampleLocalMS1Owner, ...]
    drift: BandDrift | None = None
    same_mass_place: tuple[bool, bool] | None = None
    """Whether the band is the earlier of two same-mass peaks, and the later;
    None where its direct members do not show it."""


def fit_band_drift(
    band: Sequence[SampleLocalMS1Owner],
    rt_by_owner: Mapping[str, float],
    *,
    drift: RtDriftModel,
    batch_state_lookup: Callable[[Sequence[str], float], Mapping[str, float]],
) -> BandDrift | None:
    """The modeled drift that flattens the band; None where none is fitted."""
    reference = (
        tuple(owner.owner_id for owner in band),
        median(rt_by_owner[owner.owner_id] for owner in band),
    )
    shape = batch_state_lookup(*reference)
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
    if not coefficients.nonzero_count:
        return None
    return BandDrift(drift.sample_offsets(coefficients, shape), coefficients)


def seeds_drift(
    band: Sequence[SampleLocalMS1Owner],
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
) -> bool:
    """Whether a linked band is long and direct enough to place its own drift."""
    return (
        len(band) >= MIN_COEFFICIENT_MEMBERS and sum(map(has_direct_support, band)) >= 2
    )


def link_with_band_drift(
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    fit: Callable[[Sequence[SampleLocalMS1Owner]], BandDrift | None],
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float = MAX_BAND_PRECURSOR_SPAN_PPM,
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
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}

    def direct(band: Sequence[SampleLocalMS1Owner]) -> int:
        return sum(has_direct_support(owner) for owner in band)

    def seed_order(band: Sequence[SampleLocalMS1Owner]) -> tuple[int, int, float]:
        return (
            -direct(band),
            -len(band),
            median(rt_by_owner[owner.owner_id] for owner in band),
        )

    def explained_together(band: Sequence[SampleLocalMS1Owner]) -> bool:
        fitted = fit(band)
        if fitted is None:
            return False
        offsets = fitted.offsets
        if any(owner.sample_stem not in offsets for owner in band):
            return False
        flat = [
            (owner, rt_by_owner[owner.owner_id] - offsets[owner.sample_stem])
            for owner in band
        ]
        return len(link(flat, flattened=True)) == 1

    seeds = sorted(
        (band for band in first if seeds_drift(band, has_direct_support)),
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
        fitted = fit(seed)
        if fitted is None:
            continue
        offsets = fitted.offsets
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
        accepted.append(LinkedPeakBand(band, fitted))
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

    centers = [
        {role: median(values) for role, values in masses_by_role(seed).items()}
        for seed in seeds
    ]
    for i in range(len(seeds)):
        for j in range(i + 1, len(seeds)):
            left, right = root(i), root(j)
            shared = centers[i].keys() & centers[j].keys()
            if (
                left == right
                or not shared
                or any(
                    not within_ppm(centers[i][role], centers[j][role], precursor_ppm)
                    for role in shared
                )
            ):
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


def opposite_peak_sides(a: list[list[float]], b: list[list[float]]) -> bool:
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
    *,
    extra_peaks_yield: bool,
) -> dict[str, int]:
    """Line of each measured owner after linking with the weaker peaks.

    A weak peak measured in two pieces divides the line at that injection
    unless ``extra_peaks_yield``: then the piece off the line gives way.
    """
    points = [_point(owner, rt) for owner, rt in coordinates]
    weaker = [(stem, rt, mz, (1, mz), None) for stem, rt, mz in candidates]
    return {
        coordinates[index][0].owner_id: line
        for index, line in _linked_components(
            (*points, *weaker),
            coordinates=coordinates,
            injections=injections,
            max_rt_step_min=MAX_CALIBRATED_RT_STEP_MIN,
            precursor_ppm=precursor_ppm,
            expendable_from=len(coordinates) if extra_peaks_yield else None,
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
    same-injection pair, as the members' same-mass neighbours show it. For
    weak links, check both the original segments and the bands entering that
    step: the other peak may recur once per segment. Whole weak lines link first;
    only bands they leave apart are tried with extra weak peaks yielding.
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
    masses = {i: _ranges(bands[i].members) for i in supported}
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
            if masses[a].keys().isdisjoint(masses[b]) or not _fits(
                _extend(masses[a], masses[b]), precursor_ppm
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

    @cache
    def neighbours(i: int) -> list[list[float]]:
        return [
            list(
                comparable_offsets(
                    owner.same_mass_neighbours, 2 * MAX_CALIBRATED_RT_STEP_MIN
                )
            )
            for owner in bands[i].members
        ]

    @cache
    def opposite(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
        return opposite_peak_sides(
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
        combined = _extend(masses[left], masses[right])
        earliest = min(level_span[left][0], level_span[right][0])
        latest = max(level_span[left][1], level_span[right][1])
        if not _fits(combined, precursor_ppm) or (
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
        masses[left] = combined
        level_span[left] = earliest, latest

    edges = sorted(
        (difference, rank[a], rank[b], a, b, by_level)
        for a in joinable
        for b, (difference, by_level) in compatible[a].items()
        if b in joinable and rank[a] < rank[b]
    )
    for _, _, _, first, second, by_level in edges:
        join(first, second, by_level=by_level)

    for extra_peaks_yield in (False, True):
        if not weak or len(parts) < 2:
            break
        line = _candidate_lines(
            coordinates,
            weak,
            injections,
            precursor_ppm,
            extra_peaks_yield=extra_peaks_yield,
        )
        on_line: dict[int, list[int]] = defaultdict(list)
        for i, indices in parts.items():
            members = tuple(o for j in indices for o in bands[j].members)
            counts = Counter(line[o.owner_id] for o in members)
            top, count = counts.most_common(1)[0]
            if 2 * count > len(members):
                on_line[top].append(i)
                rank[i] = (-len(members), measured_members(members))
                if len(indices) > 1 and tuple(indices) not in pair_evidence[i]:
                    pair_evidence[i].append(tuple(indices))
        for indices in on_line.values():
            for first, second in combinations(sorted(indices, key=rank.__getitem__), 2):
                join(first, second, by_level=False)

    return tuple(
        LinkedPeakBand(
            tuple(o for j in sorted(parts[i]) for o in bands[j].members),
            band.drift,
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
        peer_owners = tuple(owner for owner, _ in peers)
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
            if rival.hypothesis.group == selected.hypothesis.group or (
                direct_without_member + has_direct_support(rival) < 2
            ):
                continue
            if not takes_mass(
                peer_owners, rival, injections=injections, precursor_ppm=precursor_ppm
            ):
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
                    precursor_ppm=max(precursor_ppm, mass_span_ppm(peer_owners)),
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
    closest = None
    for peer, peer_rt in members:
        gap = injections.position_gap(owner.sample_stem, peer.sample_stem)
        if gap == 0:
            return None
        if gap is not None and gap <= MAX_INJECTION_GAP:
            step = abs(peer_rt - rt)
            if _within_link_step(step, MAX_CALIBRATED_RT_STEP_MIN) and (
                closest is None or step < closest
            ):
                closest = step
    if closest is None or not takes_mass(
        [peer for peer, _ in members],
        owner,
        injections=injections,
        precursor_ppm=precursor_ppm,
    ):
        return None
    return closest
