"""Infer supported neutral sources, then select statistical Matrix rows.

Mass matches use row centers. Sample coverage describes observed co-elution,
not chemical identity or the absence of a protonated molecule.
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter

from xic_extractor.mass_accuracy import mz_window, signed_ppm_error
from xic_extractor.matrix_curation import fragment_cores, mass_balance, peak_response
from xic_extractor.matrix_curation.fragment_groups import (
    FragmentLink,
    FragmentWitness,
    fragment_links,
)
from xic_extractor.matrix_curation.steps import (
    CellEvidence,
    CurationInputs,
    CurationMatrix,
    FeatureIdentity,
    StepParameter,
    StepPreset,
    StepResult,
    StepTable,
)

from .ion_forms import (
    CA_DIMER,
    DEOXYRIBOSE,
    DIMER,
    FAMILY_METAL_DIMERS,
    FAMILY_METAL_MULTIMER_COUNTS,
    FAMILY_MONOMERS,
    FORMS,
    MG_ACETATE,
    MG_DIMER,
    MH,
    NA,
    PROTON,
    RIBOSE,
    SODIUM_ACETATE,
    SODIUM_FORMATE,
    IonForm,
    K,
)

C13_PER_C12 = 0.0107 / 0.9893
N15_PER_N14 = 0.00364 / 0.99636
K39_PER_K41 = 13.857

MZ_PPM = 10.0
MAX_APEX_SEC = 5.5
MIN_SUPPORT_SAMPLES = 3
MIN_SUPPORT_FRACTION = 0.8
ISOTOPE_MAX_LOG_MAD = 0.1
K41_MEDIAN_RANGE = (11.0, 18.0)
ISOTOPE_RATIO_SAMPLE_FACTOR = 2.0
ISOTOPE_RATIO_SAMPLE_FRACTION = 0.8
UNASSIGNED_ISOTOPE_RATIOS = (
    0.7899 / 0.1101,
    0.7899 / (2 * 0.1101),
    K39_PER_K41 / 2,
    0.4917 / 0.2773,
    0.2773 / 0.1845,
)
"""Light/heavy ratios an unassigned M+2 may show: one or two Mg, two K, and
64Zn/66Zn or 66Zn/68Zn."""
METAL_M1_ALLOWANCE = 2 * 0.1000 / 0.7899
UNASSIGNED_ISOTOPE_MEDIAN_FACTORS = (0.8, 1.3)
WEAK_REPRESENTATIVE_RATIO = 0.1
RECURRING_DELTA_WIDTH = 0.005
RECURRING_MIN_PAIRS = 3
FAMILY_MIN_MONOMER_FORMS = 3

MIN_SOURCE_COVERAGE = 0.8
PEAK_RADIUS_MIN = 2 * peak_response.CORE_SEC / 60

CONFIRMED_MH = "confirmed_[M+H]+"
UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class Relation:
    """One source expressed as two ion forms, independent of m/z ordering."""

    key: str
    kind: str
    member: IonForm
    reference: IonForm = MH
    abundance: tuple[float, float, int] | None = None
    confirms_mh: bool = False
    test_response: bool = False

    @property
    def reference_is_light(self) -> bool:
        return (
            self.member.count > self.reference.count
            or self.member.offset + self.member.isotope > self.reference.offset
        )

    def ordered(self, light: int, heavy: int) -> tuple[int, int]:
        return (light, heavy) if self.reference_is_light else (heavy, light)

    def predict(self, light_mz: float) -> float:
        if self.reference_is_light:
            return self.member.mz(self.reference.neutral(light_mz))
        return self.reference.mz(self.member.neutral(light_mz))

    def extend(self, carrier: IonForm) -> IonForm | None:
        """Propagate a relative shift, never reinterpret a carrier as a fresh [M+H]+."""
        if carrier.charge != self.reference.charge:
            return None
        if self.kind == "isotope":
            return replace(carrier, isotope=carrier.isotope + self.member.isotope)
        if self.reference == replace(carrier, isotope=0.0) and (
            not carrier.isotope or self.member.count == 1
        ):
            return replace(self.member, isotope=carrier.isotope)
        if self.confirms_mh or self.reference != MH or self.kind == "insource_loss":
            return None
        return replace(
            carrier, offset=carrier.offset + self.member.offset - self.reference.offset
        )

    def abundance_ceiling(
        self, light_mz: float, metal_carrier: bool = False
    ) -> float | None:
        """Largest heavy/light ratio if every atom of the neutral were this element.

        The neutral mass assumes a proton, which overestimates it for any other
        cation and keeps the ceiling loose. A metal carrier's single-heavy-atom
        peak may also hold 25Mg.
        """
        if self.abundance is None:
            return None
        element_mass, per_atom, count = self.abundance
        neutral = self.reference.neutral(light_mz)
        atoms = max(0, math.floor(neutral / element_mass))
        ceiling = math.comb(atoms, count) * per_atom**count
        if metal_carrier and count == 1:
            ceiling += METAL_M1_ALLOWANCE
        return ceiling


def _shift(
    key: str,
    kind: str,
    mass: float,
    *,
    charge: int = 1,
    test_response: bool = False,
    abundance: tuple[float, float, int] | None = None,
) -> Relation:
    reference = IonForm(charge * PROTON, charge=charge)
    member = (
        replace(reference, isotope=mass)
        if kind == "isotope"
        else replace(reference, offset=reference.offset + mass)
    )
    return Relation(
        key,
        kind,
        member,
        reference,
        abundance,
        test_response=test_response,
    )


RELATIONS = (
    _shift("13C_M+1", "isotope", 1.003355, abundance=(12.0, C13_PER_C12, 1)),
    _shift("15N_M+1", "isotope", 0.997035, abundance=(14.0, N15_PER_N14, 1)),
    _shift("13C2_M+2", "isotope", 2.006710, abundance=(12.0, C13_PER_C12, 2)),
    _shift("13C_z2", "isotope", 1.003355, charge=2, abundance=(12.0, C13_PER_C12, 1)),
    _shift("41K", "isotope", 1.998119),
    _shift("M+2_unassigned", "isotope", 1.997551),
    *(
        Relation(key, "adduct", FORMS[key], confirms_mh=True)
        for key in (
            *FAMILY_MONOMERS,
            "[2M+H]+",
            "[2M-H+Mg]+",
            "[2M-H+Ca]+",
            "[M+Fe+CH3COO]+",
        )
        if key != "[M+H]+"
    ),
    _shift("+NaHCOO", "adduct", SODIUM_FORMATE),
    _shift("+NaCH3COO", "adduct", SODIUM_ACETATE),
    Relation("[M+K]+/[M+Na]+", "adduct", K, NA),
    _shift("Ca/Mg", "adduct", CA_DIMER.offset - MG_DIMER.offset),
    Relation("[M+Mg+CH3COO]+/[M+Na]+", "adduct", MG_ACETATE, NA),
    _shift("+CH2", "adduct", 14.015650, test_response=True),
    _shift("+CH2O", "adduct", 30.010565, test_response=True),
    _shift("+CH3OH", "adduct", 32.026215, test_response=True),
    _shift("H2_loss", "insource_loss", -2.015650, test_response=True),
    _shift("H2O_loss", "insource_loss", -18.010565, test_response=True),
    _shift("H2O2_loss", "insource_loss", -34.005479, test_response=True),
    _shift("+116.047_dR", "sugar_loss", -DEOXYRIBOSE),
    _shift("+132.042_R", "sugar_loss", -RIBOSE),
)


@dataclass(frozen=True)
class PairEvidence:
    both_direct: int
    support: tuple[str, ...]
    direct_support: tuple[str, ...]
    max_apex_diff_sec: float | None
    aligned_samples: frozenset[str]
    backfill_apex_unavailable: int
    ratios: tuple[float, ...]

    @property
    def backfill_coeluting(self) -> int:
        return len(self.support) - len(self.direct_support)

    @property
    def direct_consistent(self) -> bool:
        """Some direct co-elution, and direct detections mostly agree."""
        return (
            bool(self.direct_support)
            and len(self.direct_support) >= MIN_SUPPORT_FRACTION * self.both_direct
        )

    @property
    def coelutes(self) -> bool:
        """Enough co-eluting samples, anchored by consistent direct co-elution."""
        return len(self.support) >= MIN_SUPPORT_SAMPLES and self.direct_consistent

    @property
    def coelutes_directly(self) -> bool:
        """Co-elution from direct detections alone, for rules that waive ratios."""
        return _direct_coelution(len(self.direct_support), self.both_direct)

    @property
    def log_mad(self) -> float | None:
        if not self.ratios:
            return None
        logs = [math.log10(ratio) for ratio in self.ratios]
        center = statistics.median(logs)
        return statistics.median(abs(value - center) for value in logs)

    @property
    def median_ratio(self) -> float | None:
        return statistics.median(self.ratios) if self.ratios else None


def pair_evidence(
    light: Mapping[str, CellEvidence],
    heavy: Mapping[str, CellEvidence],
    *,
    isotope: bool = False,
) -> PairEvidence:
    """Same-sample co-elution of two rows from each cell's recorded apex.

    Backfilled cells only complete missing evidence: when direct detections
    alone co-elute, they are the whole evidence. Otherwise a backfilled cell
    with an apex counts like a direct one, and only direct pairs enter the
    share of consistently co-eluting samples.
    """
    both_direct = 0
    backfill_unavailable = 0
    coeluting: list[tuple[str, float, bool]] = []
    for sample in sorted(light.keys() & heavy.keys()):
        a, b = light[sample], heavy[sample]
        direct = a.origin == b.origin == "detected"
        both_direct += direct
        if a.apex_rt_min is None or b.apex_rt_min is None:
            backfill_unavailable += not direct
            continue
        apart = abs(a.apex_rt_min - b.apex_rt_min) * 60.0
        if apart <= MAX_APEX_SEC:
            coeluting.append((sample, apart, direct))
    direct_support = tuple(sample for sample, _, direct in coeluting if direct)
    aligned_samples = frozenset(sample for sample, _, _ in coeluting)
    if _direct_coelution(len(direct_support), both_direct):
        coeluting = [item for item in coeluting if item[2]]
    ratios = []
    for sample, _, _ in coeluting:
        a, b = light[sample], heavy[sample]
        if _positive(a.value) and _positive(b.value):
            ratios.append(
                peak_response.isotope_ratio(a, b) if isotope else a.value / b.value
            )
    return PairEvidence(
        both_direct=both_direct,
        aligned_samples=aligned_samples,
        support=tuple(sample for sample, *_ in coeluting),
        direct_support=direct_support,
        max_apex_diff_sec=max((apart for _, apart, *_ in coeluting), default=None),
        backfill_apex_unavailable=backfill_unavailable,
        ratios=tuple(ratios),
    )


def _direct_coelution(direct_support: int, both_direct: int) -> bool:
    return (
        direct_support >= MIN_SUPPORT_SAMPLES
        and direct_support >= MIN_SUPPORT_FRACTION * both_direct
    )


def relation_outcome(
    relation: Relation,
    light_mz: float,
    pair: PairEvidence,
    metal_carrier: bool = False,
) -> str:
    """Check the evidence independently of the preferred representative."""
    if relation.kind == "sugar_loss":
        return "annotation_only"
    if not pair.coelutes:
        return "coelution_insufficient"
    if relation.kind in ("adduct", "insource_loss"):
        return "collapse"
    if len(pair.ratios) < MIN_SUPPORT_SAMPLES:
        return "ratio_unavailable"
    mad = pair.log_mad
    if mad is None or mad > ISOTOPE_MAX_LOG_MAD:
        return "ratio_unstable"
    if relation.key == "41K":
        low, high = K41_MEDIAN_RANGE
        within = sum(
            K39_PER_K41 / ISOTOPE_RATIO_SAMPLE_FACTOR
            <= ratio
            <= K39_PER_K41 * ISOTOPE_RATIO_SAMPLE_FACTOR
            for ratio in pair.ratios
        )
        median = statistics.median(pair.ratios)
        if not (low <= median <= high) or within < ISOTOPE_RATIO_SAMPLE_FRACTION * len(
            pair.ratios
        ):
            return "ratio_not_41K"
        return "collapse"
    if relation.key == "M+2_unassigned":
        low, high = UNASSIGNED_ISOTOPE_MEDIAN_FACTORS
        median = statistics.median(pair.ratios)
        for expected in UNASSIGNED_ISOTOPE_RATIOS:
            within = sum(
                expected / ISOTOPE_RATIO_SAMPLE_FACTOR
                <= ratio
                <= expected * ISOTOPE_RATIO_SAMPLE_FACTOR
                for ratio in pair.ratios
            )
            if low * expected <= median <= high * expected and (
                within >= ISOTOPE_RATIO_SAMPLE_FRACTION * len(pair.ratios)
            ):
                return "collapse"
        return "isotope_ratio_incompatible"
    ceiling = relation.abundance_ceiling(light_mz, metal_carrier)
    if ceiling is not None and any(1.0 / ratio > ceiling for ratio in pair.ratios):
        return "isotope_abundance_exceeded"
    return "collapse"


@dataclass(frozen=True)
class RowDecision:
    keep: bool
    reason: str
    representative: int | None = None
    relations: tuple[str, ...] = ()
    via: tuple[int, ...] = ()
    undetermined: bool = False
    ion_form: str = ""
    member_count: int = 0


@dataclass(frozen=True)
class SameCompoundResult:
    decisions: tuple[RowDecision, ...]
    relation_rows: tuple[dict[str, object], ...]
    review_rows: tuple[dict[str, object], ...]
    fragments: tuple[FragmentLink, ...] = ()
    assignments: Mapping[int, mass_balance.Assignment] | None = None
    core_paths: tuple[tuple[fragment_cores.CorePath, str], ...] = ()


def peak_features(
    rows: Sequence[tuple[str, float]], *, study_response: bool
) -> set[str]:
    """Recurring pairs have no predefined mass window to prune study rows."""
    if study_response:
        return {key for key, _ in rows}
    matches = _mass_matches(
        [mz for _, mz in rows],
        [r for r in RELATIONS if r.kind == "isotope"],
    )
    return {rows[i][0] for pair in matches for i in pair}


def collapse_same_compound(
    features: Sequence[FeatureIdentity],
    cells: Sequence[Mapping[str, CellEvidence]],
    relations: Sequence[Relation] = RELATIONS,
    *,
    fragments: Sequence[FragmentWitness] = (),
    batches: tuple[peak_response.ResponseBatch, ...] = (),
    chemical_families: bool = False,
) -> SameCompoundResult:
    """Infer sources before projecting any of them onto statistical rows."""
    if len(features) != len(cells):
        raise ValueError("features and cells must describe the same rows")
    mz = [feature.matrix_mz for feature in features]
    matches = _mass_matches(mz, relations)
    by_key = {relation.key: relation for relation in relations}
    evidence: dict[tuple[int, int], PairEvidence] = {}

    def pair(i: int, j: int) -> PairEvidence:
        key = (i, j) if mz[i] <= mz[j] else (j, i)
        if key not in evidence:
            evidence[key] = pair_evidence(
                cells[key[0]],
                cells[key[1]],
                isotope=any(by_key[k].kind == "isotope" for k in matches.get(key, ())),
            )
        return evidence[key]

    for i, j in matches:
        pair(i, j)
    assignments = (
        mass_balance.assignments(
            mz, cells, fragments, batches, MIN_SUPPORT_SAMPLES, MIN_SUPPORT_FRACTION
        )
        if chemical_families
        else None
    )
    if assignments:
        mass_balance.corroborate_forms(
            assignments,
            mz,
            {s for batch in batches for s in batch.study},
            lambda i, j: (
                pair(i, j).direct_support if pair(i, j).coelutes_directly else ()
            ),
            MIN_SUPPORT_SAMPLES,
        )
    outcomes, metal_pairs = _evaluate_relations(
        mz, matches, by_key, evidence, assignments
    )
    _joint_isotopes(mz, cells, by_key, outcomes, evidence)
    metals = {a for a, b in metal_pairs if pair(a, b).coelutes_directly}
    families = (
        _find_ion_families(mz, lambda a, b: pair(a, b).coelutes_directly, metals)
        if metals
        else ()
    )
    inference = _infer_sources(
        features, cells, by_key, outcomes, families, pair, batches
    )
    decisions, reviews, used = _project_sources(
        inference, features, by_key, families, pair
    )
    links = fragment_links(
        fragments,
        {s for batch in batches for s in batch.study},
        cells,
        MIN_SUPPORT_SAMPLES,
        MIN_SUPPORT_FRACTION,
    )
    _select_groups(
        features,
        cells,
        decisions,
        reviews,
        pair,
        matches,
        outcomes,
        by_key,
        used,
        batches,
        links,
        assignments,
    )
    core_paths = (
        _select_fragment_cores(
            features,
            cells,
            fragments,
            batches,
            decisions,
            pair,
            assignments,
            matches,
            by_key,
        )
        if assignments is not None and fragments
        else ()
    )
    if assignments:
        for i, d in enumerate(decisions):
            if d.reason != "derived_representative_undetermined" or len(d.via) < 2:
                continue
            anchors = {
                j if decisions[j].keep else decisions[j].representative for j in d.via
            }
            if len(anchors) != 1:
                continue
            target = next(iter(anchors))
            if target is None or target not in assignments:
                continue
            decisions[i] = replace(
                d, representative=target, reason="derived_through_group"
            )
            reviews[:] = [
                r
                for r in reviews
                if not (
                    r["review_kind"] == d.reason
                    and r["feature_id"] == features[i].feature_id
                )
            ]
    counts = Counter(
        d.representative for d in decisions if d.representative is not None
    )
    for i, d in enumerate(decisions):
        if d.keep:
            decisions[i] = replace(
                d,
                member_count=counts[i],
                reason="representative"
                if counts[i] and not d.undetermined
                else d.reason,
            )
    reviews.extend(_review_rows(features, matches, outcomes, evidence, decisions))
    reviews.sort(
        key=lambda row: (
            str(row["review_kind"]),
            str(row["feature_id"]),
            str(row["related_feature_ids"]),
            str(row["relation"]),
        )
    )
    return SameCompoundResult(
        tuple(decisions),
        _relation_rows(features, matches, outcomes, evidence, used, by_key),
        tuple(reviews),
        tuple(links),
        assignments,
        core_paths,
    )


def _evaluate_relations(
    mz: Sequence[float],
    matches: Mapping[tuple[int, int], Mapping[str, float]],
    by_key: Mapping[str, Relation],
    evidence: Mapping[tuple[int, int], PairEvidence],
    assignments: Mapping[int, mass_balance.Assignment] | None,
) -> tuple[dict[tuple[int, int], dict[str, str]], set[tuple[int, int]]]:
    outcomes: dict[tuple[int, int], dict[str, str]] = {}
    for pair, matched in matches.items():
        outcomes[pair] = {
            key: relation_outcome(by_key[key], mz[pair[0]], evidence[pair])
            for key in matched
        }
    if assignments:
        carbon = set()
        for (i, j), choices in outcomes.items():
            if j in assignments and assignments[j].scans:
                for key in choices:
                    if by_key[key].kind == "isotope":
                        choices[key] = "competing_carrier_spectrum"
                continue
            if i not in assignments:
                continue
            carrier = assignments[i]
            obs = evidence[i, j]
            if carrier.isotope == j and obs.coelutes and "M+2_unassigned" in choices:
                choices["M+2_unassigned"] = "collapse"
            if (
                choices.get("13C_M+1") == "collapse"
                and carrier.scans
                and obs.coelutes_directly
                and abs(
                    math.log10(
                        statistics.median(obs.ratios) * carrier.carbons * C13_PER_C12
                    )
                )
                <= ISOTOPE_MAX_LOG_MAD
            ):
                carbon.add(j)
        for (i, j), choices in outcomes.items():
            if (
                j in carbon
                and choices.get("M+2_unassigned") == "collapse"
                and (i not in assignments or assignments[i].isotope != j)
            ):
                choices["M+2_unassigned"] = "competing_carbon_envelope"
    metal_isotope_pairs = {
        pair
        for pair, pair_outcomes in outcomes.items()
        if pair_outcomes.get("M+2_unassigned") == "collapse"
    }
    metal_carriers = {light for light, _ in metal_isotope_pairs}
    for pair, pair_outcomes in outcomes.items():
        if pair[0] not in metal_carriers:
            continue
        for key, value in pair_outcomes.items():
            if value == "isotope_abundance_exceeded":
                pair_outcomes[key] = relation_outcome(
                    by_key[key], mz[pair[0]], evidence[pair], metal_carrier=True
                )
    return outcomes, metal_isotope_pairs


def _joint_isotopes(
    mz: Sequence[float],
    cells: Sequence[Mapping[str, CellEvidence]],
    by_key: Mapping[str, Relation],
    outcomes: dict[tuple[int, int], dict[str, str]],
    evidence: Mapping[tuple[int, int], PairEvidence],
) -> None:
    """Test one isotope ratio across disjoint, directly observed carriers."""
    groups: dict[tuple[int, str], list[int]] = defaultdict(list)
    for (a, b), matches in outcomes.items():
        for key, outcome in matches.items():
            if (
                by_key[key].kind == "isotope"
                and outcome in {"collapse", "coelution_insufficient"}
                and len(evidence[a, b].direct_support) >= MIN_SUPPORT_SAMPLES
            ):
                groups[b, key].append(a)
    for (member, key), parents in groups.items():
        if len(parents) < 2:
            continue
        anchors = [i for i in parents if outcomes[i, member][key] == "collapse"]
        if not anchors or len(anchors) == len(parents):
            continue
        direct = {s for s, c in cells[member].items() if c.origin == "detected"}
        covered = {s for i in anchors for s in evidence[i, member].aligned_samples}
        if len(covered & direct) >= MIN_SOURCE_COVERAGE * len(direct):
            continue
        low, high = min(mz[i] for i in parents), max(mz[i] for i in parents)
        if signed_ppm_error(high, low) > MZ_PPM:
            continue
        pooled = {
            s: cells[i][s] for i in parents for s in evidence[i, member].direct_support
        }
        if len(pooled) != sum(len(evidence[i, member].direct_support) for i in parents):
            continue
        if len(pooled) < MIN_SOURCE_COVERAGE * len(direct):
            continue
        combined = pair_evidence(pooled, cells[member], isotope=True)
        if relation_outcome(by_key[key], low, combined) != "collapse":
            continue
        if any(
            relation_outcome(
                by_key[key],
                mz[i],
                pair_evidence(
                    {s: cells[i][s] for s in evidence[i, member].direct_support},
                    cells[member],
                    isotope=True,
                ),
            )
            != "collapse"
            for i in parents
        ):
            continue
        for i in parents:
            outcomes[i, member][key] = "joint_isotope_support"


@dataclass(frozen=True)
class _IonFamily:
    neutral_mass: float
    members: tuple[tuple[int, str], ...]
    witnesses: frozenset[int]


@dataclass(frozen=True)
class _Source:
    """One possible origin and its same-sample witnesses.

    The statistical anchor may change without resetting the ion form inherited
    by descendants. Retaining a row does not establish a new protonated ion.
    """

    neutral: float
    form: IonForm
    anchor: int | None
    witnesses: frozenset[int]
    relation: str
    uncertain: bool = False


@dataclass(frozen=True)
class _Inference:
    sources: dict[int, set[_Source]]
    forms: dict[int, set[str]]
    unresolved: dict[int, str]
    reviews: list[dict[str, object]]


def _joint_support(
    links: Mapping[int, list[tuple[int, Relation]]],
    pair: Callable[[int, int], PairEvidence],
) -> dict[int, set[int]]:
    """Two different slopes in M must agree in the same direct detections."""
    monomers: dict[int, set[int]] = defaultdict(set)
    dimers: dict[int, set[int]] = defaultdict(set)
    for i, parents in links.items():
        for parent, r in parents:
            if r.confirms_mh and pair(i, parent).coelutes_directly:
                group = monomers if r.member.count == 1 else dimers
                group[parent].add(i)
    support: dict[int, set[int]] = defaultdict(set)
    for anchor in monomers.keys() & dimers.keys():
        for a in monomers[anchor]:
            for b in dimers[anchor]:
                together = set(pair(anchor, a).direct_support).intersection(
                    pair(anchor, b).direct_support, pair(a, b).direct_support
                )
                if len(together) >= MIN_SUPPORT_SAMPLES:
                    support[anchor].update((a, b))
    return support


def _response_reviews(
    member: int,
    options: Sequence[_Source],
    by_key: Mapping[str, Relation],
    cells: Sequence[Mapping[str, CellEvidence]],
    batches: tuple[peak_response.ResponseBatch, ...],
    fid: Sequence[str],
) -> list[dict[str, object]]:
    if not batches:
        return []
    labels: dict[int, set[str]] = defaultdict(set)
    for option in options:
        relation = by_key.get(option.relation)
        if relation is None or not relation.test_response:
            return []
        for w in option.witnesses:
            labels[w].add(option.relation)
    contrasts = peak_response.independent_response(
        cells[member], {w: cells[w] for w in labels}, batches
    )
    return [
        review_row(
            "independent_signal",
            fid[member],
            [fid[w]],
            relation="|".join(sorted(labels[w])),
            direct_pairs=c.direct_pairs,
            shape_pairs=c.shape_pairs,
            qc_pairs=c.qc_pairs,
            core_r=f"{c.correlation:.3f}",
            delay_sec=f"{c.delay:.3f}",
            inner_delay_sec=f"{c.inner_delay:.3f}",
            direction_fraction=f"{c.direction:.3f}",
            raw_min_fold=f"{c.raw_fold:.3f}",
            min_fold=f"{c.fold:.3f}",
            shape=c.separated,
            response=c.variable,
            decision="keep",
        )
        for w, c in contrasts.items()
    ]


def _infer_sources(
    features: Sequence[FeatureIdentity],
    cells: Sequence[Mapping[str, CellEvidence]],
    by_key: Mapping[str, Relation],
    outcomes: Mapping[tuple[int, int], Mapping[str, str]],
    families: Sequence[_IonFamily],
    pair: Callable[[int, int], PairEvidence],
    batches: tuple[peak_response.ResponseBatch, ...],
) -> _Inference:
    mz = [feature.matrix_mz for feature in features]
    fid = [feature.feature_id for feature in features]
    reviews: list[dict[str, object]] = []

    def report(kind: str, i: int, related: Iterable[int], **detail: object) -> None:
        reviews.append(
            review_row(kind, fid[i], sorted(fid[j] for j in related), **detail)
        )

    forms: dict[int, set[str]] = defaultdict(set)
    sources: dict[int, list[_Source]] = defaultdict(list)
    for family in families:
        anchors = {i for i, key in family.members if key == "[M+H]+"}
        for i, key in family.members:
            forms[i].add(key)
            if key == "[M+H]+":
                continue
            candidates = {a for a in anchors if pair(i, a).coelutes_directly}
            for anchor in candidates or {None}:
                sources[i].append(
                    _Source(
                        family.neutral_mass,
                        FORMS[key],
                        anchor,
                        family.witnesses - {i},
                        "ion_family:" + key,
                        True,
                    )
                )
        reviews.append(
            review_row(
                "non_protonated_ion_family",
                "",
                sorted(fid[w] for w in family.witnesses),
                neutral_mass=f"{family.neutral_mass:.8f}",
                models="|".join(
                    sorted(fid[i] + ":" + key for i, key in family.members)
                ),
                decision="evaluate_members",
            )
        )

    for i, models in forms.items():
        if "[M+H]+" in models:
            sources.pop(i, None)

    links: dict[int, list[tuple[int, Relation]]] = defaultdict(list)
    for (light, heavy), matched in outcomes.items():
        passing = [
            by_key[k]
            for k, v in matched.items()
            if v in {"collapse", "joint_isotope_support"}
        ]
        if len({r.reference_is_light for r in passing}) != 1:
            continue
        parent, i = passing[0].ordered(light, heavy)
        if i in forms:
            if "[M+H]+" not in forms[i]:
                continue
            passing = [r for r in passing if r.key not in forms[i]]
        links[i].extend((parent, r) for r in passing)

    unresolved: dict[int, str] = {}
    for i, witnesses in _joint_support(links, pair).items():
        if not links.get(i) or any(r.kind == "isotope" for _, r in links[i]):
            continue
        parents = {parent for parent, _ in links.pop(i)}
        unresolved[i] = "competing_neutral_source"
        report(
            unresolved[i],
            i,
            parents,
            neutral_mass=f"{MH.neutral(mz[i]):.8f}",
            support="|".join(sorted(fid[w] for w in witnesses)),
            decision="keep",
        )

    dependencies = {i: {j for j, _ in links.get(i, ())} for i in range(len(features))}
    order = TopologicalSorter(dependencies)
    try:
        order.prepare()
    except CycleError:
        pass
    assigned: dict[int, set[_Source]] = {}
    processed = set()
    while order.is_active():
        ready = order.get_ready()
        for i in ready:
            processed.add(i)
            for parent, r in links.get(i, ()):
                mass_pair = (parent, i) if r.reference_is_light else (i, parent)
                joint = outcomes[mass_pair][r.key] == "joint_isotope_support"
                if parent not in assigned:
                    sources[i].append(
                        _Source(
                            r.reference.neutral(mz[parent]),
                            r.member,
                            None if joint else parent,
                            frozenset((parent,)),
                            r.key,
                            r.key == "M+2_unassigned",
                        )
                    )
                    continue
                for previous in assigned[parent]:
                    form = r.extend(previous.form)
                    if (
                        form is None
                        or abs(signed_ppm_error(mz[i], form.mz(previous.neutral)))
                        > MZ_PPM
                    ):
                        continue
                    sources[i].append(
                        _Source(
                            previous.neutral,
                            form,
                            None if joint else previous.anchor,
                            frozenset((parent,)),
                            r.key,
                            previous.uncertain or r.key == "M+2_unassigned",
                        )
                    )
            if not sources.get(i):
                if links.get(i):
                    unresolved[i] = "source_form_conflict"
                    report("source_form_conflict", i, dependencies[i], decision="keep")
                continue
            witnesses = set().union(*(s.witnesses for s in sources[i]))
            direct = {
                sample for sample, c in cells[i].items() if c.origin == "detected"
            }
            covered = direct.intersection(
                set().union(*(pair(i, w).aligned_samples for w in witnesses))
            )
            if len(covered) < MIN_SOURCE_COVERAGE * len(direct):
                unresolved[i] = "source_coverage_insufficient"
                report(
                    "source_coverage_insufficient",
                    i,
                    witnesses,
                    covered=len(covered),
                    direct=len(direct),
                    decision="keep",
                )
                continue
            contrast = _response_reviews(i, sources[i], by_key, cells, batches, fid)
            if contrast:
                reviews.extend(contrast)
                unresolved[i] = "independent_signal"
                assigned[i] = {replace(x, anchor=i, uncertain=True) for x in sources[i]}
                continue
            ambiguous = (
                len({x.anchor for x in sources[i]}) > 1
                or len({x.relation for x in sources[i]}) > 1
            )
            assigned[i] = {
                replace(x, uncertain=True) if ambiguous else x for x in sources[i]
            }
        order.done(*ready)
    for i in set(dependencies) - processed:
        unresolved[i] = "source_cycle_unresolved"
        report("source_cycle_unresolved", i, dependencies[i], decision="keep")

    return _Inference(
        {i: v for i, v in assigned.items() if i not in unresolved},
        forms,
        unresolved,
        reviews,
    )


def _project_sources(
    inference: _Inference,
    features: Sequence[FeatureIdentity],
    by_key: Mapping[str, Relation],
    families: Sequence[_IonFamily],
    pair: Callable[[int, int], PairEvidence],
) -> tuple[list[RowDecision], list[dict[str, object]], set[tuple[int, int, str]]]:
    fid = [feature.feature_id for feature in features]
    forms, assigned = inference.forms, inference.sources
    used: set[tuple[int, int, str]] = set()
    reviews = list(inference.reviews)

    def report(kind: str, i: int, related: Iterable[int], **detail: object) -> None:
        reviews.append(
            review_row(kind, fid[i], sorted(fid[j] for j in related), **detail)
        )

    decisions = [
        RowDecision(
            True,
            inference.unresolved.get(i, "no_folding_relation"),
            undetermined=i in inference.unresolved,
        )
        for i in range(len(features))
    ]
    confirmed = {i for i, models in forms.items() if models == {"[M+H]+"}}
    for i, options in assigned.items():
        anchors = {s.anchor for s in options if s.anchor is not None}
        candidates = {
            a for a in anchors if a not in assigned and pair(i, a).direct_consistent
        }
        root = next(iter(candidates)) if len(candidates) == 1 else None
        labels = tuple(sorted({s.relation for s in options}))
        via = {w for s in options for w in s.witnesses if w != root}
        family = any(s.relation.startswith("ion_family:") for s in options)
        if family:
            reason = "non_protonated_ion_family"
        elif root is None:
            reason = "derived_representative_undetermined"
            report(reason, i, candidates or anchors or via, decision="drop")
        elif any(root in s.witnesses for s in options):
            reason = "derived_from_representative"
            if all(
                by_key[s.relation].confirms_mh for s in options if root in s.witnesses
            ):
                confirmed.add(root)
        else:
            reason = "derived_through_group"
        if not family:
            for option in options:
                for w in option.witnesses:
                    used.add((w, i, option.relation))
        uncertain = root is None or len(labels) > 1 or any(s.uncertain for s in options)
        decisions[i] = RowDecision(
            False, reason, root, labels, tuple(sorted(via)), uncertain
        )
    for i, d in enumerate(decisions):
        conflict = "[M+H]+" in forms.get(i, ()) and len(forms[i]) > 1
        if conflict:
            report(
                "ion_family_form_undetermined",
                i,
                {
                    w
                    for f in families
                    if any(k == i for k, _ in f.members)
                    for w in f.witnesses
                }
                - {i},
                relation="|".join(sorted(forms[i])),
                decision="keep_candidate_mh" if d.keep else "drop",
            )
        if d.keep:
            decisions[i] = replace(
                d,
                reason="ion_family_form_undetermined" if conflict else d.reason,
                undetermined=d.undetermined or conflict,
                ion_form=CONFIRMED_MH
                if i in confirmed and not conflict
                else UNCONFIRMED,
            )
    return decisions, reviews, used


def _find_ion_families(
    mz: Sequence[float],
    coelutes: Callable[[int, int], bool],
    metal_isotopes: Container[int],
) -> tuple[_IonFamily, ...]:
    """Joint neutral-mass hypotheses, not a transitive co-elution component."""
    order = sorted(range(len(mz)), key=lambda index: mz[index])
    ordered = [mz[index] for index in order]

    def matching(predicted: float, seed: int) -> list[int]:
        low, high = mz_window(predicted, MZ_PPM)
        return [
            order[position]
            for position in range(
                bisect_left(ordered, low), bisect_right(ordered, high)
            )
            if coelutes(seed, order[position])
        ]

    found: dict[tuple[tuple[int, str], ...], _IonFamily] = {}
    for seed in order:
        neutral = MH.neutral(mz[seed])
        if neutral > 0:
            for count in FAMILY_METAL_MULTIMER_COUNTS:
                mg = [
                    index
                    for index in matching(FORMS[f"[{count}M-H+Mg]+"].mz(neutral), seed)
                    if index in metal_isotopes
                ]
                ca = matching(FORMS[f"[{count}M-H+Ca]+"].mz(neutral), seed)
                for magnesium in mg:
                    for calcium in ca:
                        if not coelutes(magnesium, calcium):
                            continue
                        signature = tuple(
                            sorted(
                                (
                                    (seed, "[M+H]+"),
                                    (magnesium, f"[{count}M-H+Mg]+"),
                                    (calcium, f"[{count}M-H+Ca]+"),
                                )
                            )
                        )
                        found[signature] = _IonFamily(
                            neutral, signature, frozenset((seed, magnesium, calcium))
                        )
        for seed_form in FAMILY_MONOMERS.values():
            neutral = seed_form.neutral(mz[seed])
            if neutral <= 0:
                continue
            monomers = [
                (index, model)
                for model, form in FAMILY_MONOMERS.items()
                for index in matching(form.mz(neutral), seed)
            ]
            if len({model for _, model in monomers}) < FAMILY_MIN_MONOMER_FORMS:
                continue
            for dimer in matching(DIMER.mz(neutral), seed):
                core = [
                    (i, model)
                    for i, model in monomers
                    if i != dimer and coelutes(i, dimer)
                ]
                if not any(i == seed for i, _ in core):
                    continue
                if len({model for _, model in core}) < FAMILY_MIN_MONOMER_FORMS:
                    continue
                if not any(
                    index in metal_isotopes and model.startswith("[M+Mg+")
                    for index, model in core
                ):
                    continue
                members = core + [(dimer, "[2M+H]+")]
                witnesses = frozenset(index for index, _ in members)
                for model, form in FAMILY_METAL_DIMERS.items():
                    members.extend(
                        (index, model)
                        for index in matching(form.mz(neutral), seed)
                        if index in metal_isotopes and coelutes(index, dimer)
                    )
                signature = tuple(sorted(set(members)))
                if signature not in found:
                    found[signature] = _IonFamily(neutral, signature, witnesses)
    return tuple(found.values())


def _mass_matches(
    mz: Sequence[float], relations: Sequence[Relation]
) -> dict[tuple[int, int], dict[str, float]]:
    order = sorted(range(len(mz)), key=lambda index: mz[index])
    ordered = [mz[index] for index in order]
    matches: dict[tuple[int, int], dict[str, float]] = defaultdict(dict)
    for light, light_mz in enumerate(mz):
        for relation in relations:
            predicted = relation.predict(light_mz)
            low, high = mz_window(predicted, 2 * MZ_PPM)
            for position in range(
                bisect_left(ordered, low), bisect_right(ordered, high)
            ):
                heavy = order[position]
                if heavy == light or mz[heavy] <= light_mz:
                    continue
                error = signed_ppm_error(mz[heavy], predicted)
                if abs(error) <= MZ_PPM:
                    matches[(light, heavy)][relation.key] = error
    return dict(matches)


def _relation_rows(
    features: Sequence[FeatureIdentity],
    matches: Mapping[tuple[int, int], Mapping[str, float]],
    outcomes: Mapping[tuple[int, int], Mapping[str, str]],
    evidence: Mapping[tuple[int, int], PairEvidence],
    used: set[tuple[int, int, str]],
    by_key: Mapping[str, Relation],
) -> tuple[dict[str, object], ...]:
    rows: list[dict[str, object]] = []
    for (light, heavy), matched in matches.items():
        pair = evidence[(light, heavy)]
        if not pair.support:
            continue
        a, b = features[light], features[heavy]
        for key, error in matched.items():
            relation = by_key[key]
            outcome = outcomes[(light, heavy)][key]
            rows.append(
                {
                    "light_feature_id": a.feature_id,
                    "heavy_feature_id": b.feature_id,
                    "light_mz": repr(a.matrix_mz),
                    "heavy_mz": repr(b.matrix_mz),
                    "relation": key,
                    "relation_kind": relation.kind,
                    "predicted_heavy_mz": repr(relation.predict(a.matrix_mz)),
                    "e_ppm": f"{error:.3f}",
                    "both_direct_samples": pair.both_direct,
                    "support_samples": len(pair.support),
                    "max_apex_diff_sec": _number(pair.max_apex_diff_sec),
                    "backfill_coeluting_samples": pair.backfill_coeluting,
                    "backfill_apex_unavailable_samples": (
                        pair.backfill_apex_unavailable
                    ),
                    "ratio_samples": len(pair.ratios),
                    "median_light_heavy_ratio": _number(pair.median_ratio),
                    "log_ratio_mad": _number(pair.log_mad),
                    "outcome": outcome,
                    "used_for_collapse": (
                        "TRUE"
                        if (*relation.ordered(light, heavy), key) in used
                        or (
                            relation.kind == "recurring" and (heavy, light, key) in used
                        )
                        else "FALSE"
                    ),
                }
            )
    rows.sort(
        key=lambda row: (
            float(str(row["light_mz"])),
            float(str(row["heavy_mz"])),
            str(row["light_feature_id"]),
            str(row["heavy_feature_id"]),
            str(row["relation"]),
        )
    )
    return tuple(rows)


def _review_rows(
    features: Sequence[FeatureIdentity],
    matches: Mapping[tuple[int, int], Mapping[str, float]],
    outcomes: Mapping[tuple[int, int], Mapping[str, str]],
    evidence: Mapping[tuple[int, int], PairEvidence],
    decisions: Sequence[RowDecision],
) -> list[dict[str, object]]:
    removed = {i for i, d in enumerate(decisions) if not d.keep}
    representative = {
        i: d.representative
        for i, d in enumerate(decisions)
        if d.representative is not None
    }
    fid = [feature.feature_id for feature in features]
    rows: list[dict[str, object]] = []

    def add(kind: str, feature: int | None, related: Sequence[int], **detail: object):
        rows.append(
            review_row(
                kind,
                "" if feature is None else fid[feature],
                [fid[index] for index in related],
                **detail,
            )
        )

    for (light, heavy), matched in matches.items():
        pair = evidence[(light, heavy)]
        same_group = representative.get(light, light) == representative.get(
            heavy, heavy
        )
        both_removed = light in removed and heavy in removed
        if same_group:
            continue
        isotope_explained = any(
            outcomes[(light, heavy)].get(label) == "collapse"
            for label in ("41K", "M+2_unassigned")
        )
        for key in sorted(matched):
            outcome = outcomes[(light, heavy)][key]
            if both_removed and key != "41K":
                continue
            detail = {
                "relation": key,
                "support_samples": len(pair.support),
                "median_light_heavy_ratio": _number(pair.median_ratio),
                "log_ratio_mad": _number(pair.log_mad),
            }
            if key == "41K" and pair.coelutes and not isotope_explained:
                add("unexplained_1998_not_41K", heavy, [light], **detail)
            elif outcome in {"ratio_unstable", "ratio_unavailable"}:
                add("unstable_ratio", heavy, [light], **detail)
    for member, root in representative.items():
        a, b = sorted((root, member), key=lambda i: features[i].matrix_mz)
        pair = evidence.get((a, b))
        ratio = pair.median_ratio if pair else None
        if (
            ratio is not None
            and (ratio if root == a else 1 / ratio) <= WEAK_REPRESENTATIVE_RATIO
        ):
            add(
                "representative_weaker_than_member",
                root,
                [member],
                relation="|".join(decisions[member].relations),
                median_light_heavy_ratio=_number(ratio),
            )
    return rows


@dataclass(frozen=True)
class _GroupEvidence:
    key: str
    support: int
    sugar: bool
    fragment: FragmentLink | None
    balanced: bool = False

    @property
    def directed(self) -> bool:
        return (
            self.fragment is not None
            and self.fragment.precursor == self.fragment.second
        )

    def order(self):
        return (
            not self.balanced,
            not self.directed,
            self.fragment is None,
            not self.sugar,
            -self.support,
        )


def _attach_member(
    decisions: list[RowDecision],
    children: Mapping[int, list[int]],
    member: int,
    root: int,
    reason: str,
    key: str,
) -> None:
    decisions[member] = RowDecision(
        False,
        reason,
        root,
        (key,),
        undetermined=True,
    )
    for child in children.get(member, ()):
        previous = decisions[child]
        decisions[child] = replace(
            previous,
            representative=root,
            undetermined=True,
            via=tuple(sorted({*previous.via, member})),
            reason="derived_through_group",
        )


def _select_groups(
    features: Sequence[FeatureIdentity],
    cells: Sequence[Mapping[str, CellEvidence]],
    decisions: list[RowDecision],
    reviews: list[dict[str, object]],
    pair: Callable[[int, int], PairEvidence],
    matches: dict[tuple[int, int], dict[str, float]],
    outcomes: dict[tuple[int, int], dict[str, str]],
    by_key: dict[str, Relation],
    used: set[tuple[int, int, str]],
    batches: tuple[peak_response.ResponseBatch, ...],
    links: Sequence[FragmentLink],
    assignments: Mapping[int, mass_balance.Assignment] | None,
) -> None:
    """Choose disjoint stars. A recurring difference never implies a neutral mass."""
    fid = [f.feature_id for f in features]
    removed = {i for i, d in enumerate(decisions) if not d.keep}
    children: dict[int, list[int]] = defaultdict(list)
    for i in removed:
        root = decisions[i].representative
        if root is not None:
            children[root].append(i)
    candidates = {
        (a, b): key
        for (a, b), keys in matches.items()
        if a not in removed and b not in removed
        for key in keys
        if by_key[key].kind == "sugar_loss"
    }
    for cluster in _recurring_clusters(
        _coeluting_deltas(features, cells, matches, removed)
    ):
        delta = _median_delta(cluster)
        key = f"delta_mz={delta:.4f}"
        by_key[key] = _shift(key, "recurring", delta)
        for _, a, b in cluster:
            matches[a, b] = {
                key: signed_ppm_error(
                    features[b].matrix_mz, features[a].matrix_mz + delta
                )
            }
            outcomes[a, b] = {key: "review"}
            candidates[a, b] = key

    direct = [{s for s, c in row.items() if c.origin == "detected"} for row in cells]
    study = {s for batch in batches for s in batch.study}
    required = [samples & study for samples in direct]
    for parent, members in children.items():
        for child in members:
            required[parent].update(direct[child] & study & cells[parent].keys())
    groups: dict[int, dict[int, _GroupEvidence]] = defaultdict(dict)
    offers = [(a, b, key, None) for (a, b), key in candidates.items()]
    for x in sorted(
        links,
        key=lambda link: (
            link.precursor == link.second,
            link.hits,
            link.hits / link.tested,
        ),
    ):
        if x.first in removed or x.second in removed:
            continue
        if x.precursor is not None and x.precursor != x.second:
            anchor = decisions[x.precursor].representative
            if anchor not in (x.first, x.second):
                continue
        offers.append((x.first, x.second, x.key, x))

    for a, b, key, link in offers:
        evidence = pair(a, b)
        if not evidence.coelutes_directly:
            continue
        sugar = link is None and by_key[key].kind == "sugar_loss"
        directions = [(a, b), (b, a)]
        if sugar or (link and link.precursor == b):
            directions = [(a, b)]
        elif link and link.precursor is not None:
            directions = (
                [(a, b)] if decisions[link.precursor].representative == b else [(b, a)]
            )
        for member, root in directions:
            decision = decisions[member]
            if decision.undetermined or decision.ion_form == CONFIRMED_MH:
                continue
            if decisions[root].undetermined:
                continue
            spectral_family = link is not None and assignments is not None
            if not spectral_family and not required[member].issubset(cells[root]):
                continue
            comparable = (
                direct[member] & cells[root].keys()
                if spectral_family
                else direct[member]
            )
            if len(
                direct[member] & evidence.aligned_samples
            ) < MIN_SOURCE_COVERAGE * len(comparable):
                continue
            if any(
                not pair(child, root).direct_consistent
                for child in children.get(member, ())
            ):
                continue
            if link:
                confirmed = {s for s, _ in link.scans} & set(evidence.direct_support)
                if len(confirmed) < MIN_SUPPORT_SAMPLES:
                    continue
            minimum = peak_response.MIN_PAIRS if sugar else MIN_SUPPORT_SAMPLES
            support = peak_response.profile_support(
                cells[member],
                cells[root],
                batches,
                minimum,
                MIN_SUPPORT_FRACTION,
                max_log_mad=None if sugar else ISOTOPE_MAX_LOG_MAD,
            )
            if link and assignments is not None and not support:
                support = mass_balance.common_profile(
                    cells[member], cells[root], batches, MIN_SUPPORT_FRACTION
                )
            if not support:
                continue
            if peak_response.independent_response(
                cells[member], {root: cells[root]}, batches
            ):
                continue
            groups[root][member] = _GroupEvidence(
                key, link.hits if link else support, sugar, link
            )
            if not link:
                outcomes[a, b][key] = "supported"

    if assignments:
        for member, carrier in assignments.items():
            if member in removed or decisions[member].ion_form == CONFIRMED_MH:
                continue
            for root, anchor in assignments.items():
                if (
                    root in removed
                    or anchor.anchors
                    or carrier.label == anchor.label
                    or (carrier.anchors and root not in carrier.anchors)
                    or not carrier.compatible(anchor)
                ):
                    continue
                evidence = pair(member, root)
                support = len(set(evidence.direct_support) & study)
                if support < MIN_SUPPORT_SAMPLES or not evidence.coelutes_directly:
                    continue
                if peak_response.independent_response(
                    cells[member], {root: cells[root]}, batches
                ):
                    continue
                if any(
                    pair(child, root).both_direct
                    and not pair(child, root).direct_consistent
                    for child in children.get(member, ())
                ):
                    continue
                groups[root][member] = _GroupEvidence(
                    "ion_family:" + carrier.label, support, False, None, True
                )

    for root, neighbors in groups.items():
        chosen: list[int] = []
        common: set[tuple[str, int]] | None = None
        shared = study
        for member in sorted(neighbors, key=lambda i: (neighbors[i].order(), fid[i])):
            if neighbors[member].balanced:
                together_ions = shared.intersection(pair(member, root).direct_support)
                for j in chosen:
                    if (
                        assignments is not None
                        and assignments[member].label == assignments[j].label
                    ):
                        together_ions.clear()
                        break
                    together_ions.intersection_update(pair(member, j).direct_support)
                if len(together_ions) < MIN_SUPPORT_SAMPLES:
                    del neighbors[member]
                    continue
            fragment = neighbors[member].fragment
            if fragment:
                together = (
                    set(fragment.scans)
                    if common is None
                    else common.intersection(fragment.scans)
                )
                if len({s for s, _ in together}) < MIN_SUPPORT_SAMPLES:
                    del neighbors[member]
                    continue
            if any(
                direct[member] & direct[j] and not pair(member, j).direct_consistent
                for j in chosen
            ):
                del neighbors[member]
            else:
                chosen.append(member)
                if neighbors[member].balanced:
                    shared = together_ions
                if fragment:
                    common = together

    def rank(root: int):
        neighbors = groups[root]
        balanced = sum(item.balanced for item in neighbors.values())
        return (
            not balanced,
            -len(study.intersection(cells[root])) if balanced else 0,
            -balanced,
            -len(direct[root] & study) if balanced else 0,
            -sum(item.directed for item in neighbors.values()),
            -sum(item.fragment is not None for item in neighbors.values()),
            -sum(item.sugar for item in neighbors.values()),
            -len(neighbors),
            -sum(item.support for item in neighbors.values()),
            -len(cells[root]),
            -len(children.get(root, ())),
            -len(direct[root]),
            -statistics.median(c.value for c in cells[root].values()),
            fid[root],
        )

    while groups:
        root = min(groups, key=rank)
        group = groups[root]
        for member, item in group.items():
            key = item.key
            reason = (
                "mass_balance"
                if item.balanced
                else "common_precursor"
                if item.fragment
                else "derived_from_representative"
                if item.sugar
                else "recurring_mass_difference"
            )
            _attach_member(decisions, children, member, root, reason, key)
            if item.fragment or item.balanced:
                continue
            used.add((root, member, key))
            edge = (
                (root, member)
                if features[root].matrix_mz < features[member].matrix_mz
                else (member, root)
            )
            outcomes[edge][key] = "collapse"
        taken = {root, *group}
        for i in list(groups):
            if i in taken:
                del groups[i]
                continue
            for j in taken:
                groups[i].pop(j, None)
            if not groups[i]:
                del groups[i]

    for (a, b), key in candidates.items():
        if by_key[key].kind == "recurring" and outcomes[a, b][key] != "collapse":
            reviews.append(
                review_row(
                    "recurring_mass_difference",
                    fid[a],
                    [fid[b]],
                    relation=key,
                    decision="review",
                )
            )


def _select_fragment_cores(
    features: Sequence[FeatureIdentity],
    cells: Sequence[Mapping[str, CellEvidence]],
    fragments: Sequence[FragmentWitness],
    batches: tuple[peak_response.ResponseBatch, ...],
    decisions: list[RowDecision],
    pair: Callable[[int, int], PairEvidence],
    assigned: Mapping[int, mass_balance.Assignment],
    matches: Mapping[tuple[int, int], Mapping[str, float]],
    by_key: Mapping[str, Relation],
) -> tuple[tuple[fragment_cores.CorePath, str], ...]:
    """Group remaining representatives with independent, measured product paths."""
    study = {s for batch in batches for s in batch.study}
    retained = {i for i, d in enumerate(decisions) if d.keep}
    children: dict[int, list[int]] = defaultdict(list)
    for i, d in enumerate(decisions):
        if d.representative is not None:
            children[d.representative].append(i)
    paths = fragment_cores.infer(
        features,
        fragments,
        study,
        _coeluting_deltas(features, cells, {}, (), study),
        retained,
        MIN_SUPPORT_SAMPLES,
        MIN_SUPPORT_FRACTION,
        RECURRING_MIN_PAIRS,
    )
    chosen: dict[int, tuple[float, set[str], list[int]]] = {}
    absorbed: set[int] = set()

    def rank(i: int):
        return (
            decisions[i].ion_form != CONFIRMED_MH,
            -len(study.intersection(cells[i])),
            -sum(c.origin == "detected" for s, c in cells[i].items() if s in study),
            -len(children.get(i, ())),
            -statistics.median(c.value for s, c in cells[i].items() if s in study),
            features[i].feature_id,
        )

    def evaluate(path: fragment_cores.CorePath) -> str:
        a, b = path.light, path.heavy
        if any(by_key[k].kind == "isotope" for k in matches.get((a, b), ())):
            return "isotope_candidate"
        evidence = pair(a, b)
        support = path.samples.intersection(evidence.direct_support)
        if not evidence.coelutes_directly or len(support) < MIN_SUPPORT_SAMPLES:
            return "coelution_insufficient"
        root, member = sorted((a, b), key=rank)
        if (
            member in assigned
            or decisions[member].ion_form == CONFIRMED_MH
            or any(decisions[i].undetermined for i in (a, b))
        ):
            return "competing_source"
        if root in absorbed or member in absorbed or member in chosen:
            return "competing_path"
        core, common, peers = chosen.get(root, (path.core, support, []))
        if abs(path.core - core) > core * fragment_cores.MASS_TOLERANCE:
            return "competing_path"
        support = support.intersection(common)
        for peer in peers:
            if not pair(peer, member).direct_consistent:
                return "competing_path"
            support.intersection_update(pair(peer, member).direct_support)
        paired = max(len(support.intersection(batch.study)) for batch in batches)
        if paired < MIN_SUPPORT_SAMPLES:
            return "coelution_insufficient"
        if any(
            pair(i, root).both_direct and not pair(i, root).direct_consistent
            for i in children.get(member, ())
        ):
            return "inconsistent_member"
        comparable = study.intersection(cells[a], cells[b])
        if len(
            comparable.intersection(evidence.aligned_samples)
        ) < MIN_SUPPORT_FRACTION * len(comparable):
            return "coverage_insufficient"
        if peak_response.independent_response(
            cells[member], {root: cells[root]}, batches
        ):
            return "independent_response"
        intermediate = features[a].matrix_mz
        ladder = (
            abs(path.shifted - intermediate)
            <= intermediate * fragment_cores.MASS_TOLERANCE
            and paired >= peak_response.MIN_PAIRS
        )
        if not peak_response.profile_support(
            cells[member],
            cells[root],
            batches,
            MIN_SUPPORT_SAMPLES,
            MIN_SUPPORT_FRACTION,
            max_log_mad=ISOTOPE_MAX_LOG_MAD,
            max_shape_distance=fragment_cores.MAX_LADDER_DISTANCE
            if ladder
            else peak_response.MAX_SHAPE_DISTANCE,
        ):
            return "profile_rejected"
        chosen[root] = (core, support, [*peers, member])
        absorbed.add(member)
        _attach_member(
            decisions, children, member, root, "shared_fragment_core", path.key
        )
        return "collapse"

    ordered = sorted(
        paths,
        key=lambda p: (
            -len(p.samples),
            -p.core,
            features[p.light].feature_id,
            features[p.heavy].feature_id,
        ),
    )
    return tuple((p, evaluate(p)) for p in ordered)


def _coeluting_deltas(
    features: Sequence[FeatureIdentity],
    cells: Sequence[Mapping[str, CellEvidence]],
    matches: Mapping[tuple[int, int], Mapping[str, float]],
    removed: Container[int],
    study: set[str] | None = None,
) -> list[tuple[float, int, int]]:
    """Mass differences between co-eluting kept rows that no relation explains.

    Removed rows are left out: their differences to other rows follow from
    their representative's and would repeat it once per removed ion.
    """
    by_sample: dict[str, list[tuple[float, int]]] = defaultdict(list)
    ordinal: dict[str, int] = {}
    direct_mask = [0] * len(cells)
    for index, row in enumerate(cells):
        if index in removed:
            continue
        for sample, cell in row.items():
            if cell.origin != "detected" or (study is not None and sample not in study):
                continue
            direct_mask[index] |= 1 << ordinal.setdefault(sample, len(ordinal))
            if cell.apex_rt_min is not None:
                by_sample[sample].append((cell.apex_rt_min, index))
    together: Counter[tuple[int, int]] = Counter()
    for detections in by_sample.values():
        detections.sort()
        for position, (apex, index) in enumerate(detections):
            for later in range(position + 1, len(detections)):
                other_apex, other = detections[later]
                if (other_apex - apex) * 60.0 > MAX_APEX_SEC:
                    break
                together[(min(index, other), max(index, other))] += 1
    mz = [feature.matrix_mz for feature in features]
    deltas: list[tuple[float, int, int]] = []
    for (first, second), support in together.items():
        if support < MIN_SUPPORT_SAMPLES:
            continue
        light, heavy = sorted((first, second), key=lambda index: (mz[index], index))
        if (light, heavy) in matches or signed_ppm_error(
            mz[heavy], mz[light]
        ) <= MZ_PPM:
            continue
        both_direct = (direct_mask[light] & direct_mask[heavy]).bit_count()
        if support < MIN_SUPPORT_FRACTION * both_direct:
            continue
        deltas.append((mz[heavy] - mz[light], light, heavy))
    deltas.sort(
        key=lambda item: (
            item[0],
            features[item[1]].feature_id,
            features[item[2]].feature_id,
        )
    )
    return deltas


def _recurring_clusters(
    deltas: list[tuple[float, int, int]],
) -> list[list[tuple[float, int, int]]]:
    clusters: list[list[tuple[float, int, int]]] = []
    start = 0
    while start < len(deltas):
        end = start
        while (
            end < len(deltas)
            and deltas[end][0] - deltas[start][0] <= RECURRING_DELTA_WIDTH
        ):
            end += 1
        if end - start >= RECURRING_MIN_PAIRS:
            clusters.append(deltas[start:end])
        start = end
    clusters.sort(key=lambda cluster: (-len(cluster), _median_delta(cluster)))
    return clusters


def _median_delta(cluster: Sequence[tuple[float, int, int]]) -> float:
    return statistics.median(delta for delta, *_ in cluster)


def review_row(
    kind: str, feature_id: str, related: Sequence[str], **detail: object
) -> dict[str, object]:
    relation = str(detail.pop("relation", ""))
    return {
        "review_kind": kind,
        "feature_id": feature_id,
        "related_feature_ids": ";".join(related),
        "relation": relation,
        "detail": ";".join(f"{key}={value}" for key, value in detail.items()),
    }


REVIEW_COLUMNS = (
    "review_kind",
    "feature_id",
    "related_feature_ids",
    "relation",
    "detail",
)
RELATION_COLUMNS = (
    "light_feature_id",
    "heavy_feature_id",
    "light_mz",
    "heavy_mz",
    "relation",
    "relation_kind",
    "predicted_heavy_mz",
    "e_ppm",
    "both_direct_samples",
    "support_samples",
    "max_apex_diff_sec",
    "backfill_coeluting_samples",
    "backfill_apex_unavailable_samples",
    "ratio_samples",
    "median_light_heavy_ratio",
    "log_ratio_mad",
    "outcome",
    "used_for_collapse",
)
DECISION_COLUMNS = (
    "same_compound_decision",
    "same_compound_reason",
    "same_compound_representative_feature_id",
    "same_compound_relation",
    "same_compound_via_feature_ids",
    "same_compound_relation_undetermined",
    "same_compound_ion_form",
    "same_compound_supporting_relations",
)
RELATIONS_NAME = "same_compound_relations.tsv"
REVIEW_NAME = "same_compound_review.tsv"


def group_outcome_review(
    members_by_representative: Mapping[int, Sequence[int]],
    features: Sequence[FeatureIdentity],
    final_keep: Sequence[bool],
) -> list[dict[str, object]]:
    """Report ion families whose representative a later feature filter removes.

    An attributed member protected by ISTD still keeps its family present.
    Removed derivatives are not tested again or promoted as replacements.
    """
    review = []
    for root in sorted(
        members_by_representative, key=lambda index: features[index].feature_id
    ):
        group = members_by_representative[root]
        if not final_keep[root] and not any(final_keep[index] for index in group):
            review.append(
                review_row(
                    "group_removed_by_feature_filter",
                    features[root].feature_id,
                    sorted(features[index].feature_id for index in group),
                )
            )
    return review


@dataclass(frozen=True, kw_only=True)
class SameCompoundStepResult(StepResult):
    """Same-compound answers in the step input's row coordinates."""

    decisions: tuple[RowDecision, ...]


class SameCompoundStep:
    key = "same_compound"
    label = "同化合物收斂"
    description = (
        "依質量與共沖提判斷同位素、加合物、聚集離子與源內碎片，優先保留 [M+H]⁺。"
        f"候選來源須能解釋該列至少 {MIN_SOURCE_COVERAGE:.0%} 的直接偵測才移除。"
        "重複質量差及失糖候選依實測峰形與跨針比例選擇共同代表。"
    )
    parameters: tuple[StepParameter, ...] = ()
    presets: tuple[StepPreset, ...] = (
        StepPreset("default", "矩陣與峰形", "從已存的對齊結果判斷。", {}),
        StepPreset(
            "raw",
            "RAW 共同前驅",
            "另讀研究樣本 RAW 的 MS1、MS2，搜尋矩陣內外共同前驅。",
            {},
        ),
        StepPreset(
            "family",
            "RAW 化學家族",
            "依金屬、鹽類、核苷、聚集體和碎裂譜選代表，另存所有離子的面積及來源。",
            {},
        ),
    )
    needs_cell_evidence = True

    def unavailable_reason(self, inputs: CurationInputs) -> str:
        return inputs.cell_evidence_problem

    def evaluate(
        self, matrix: CurationMatrix, _parameters: Mapping[str, float]
    ) -> SameCompoundStepResult:
        if matrix.cells is None:
            raise ValueError("同化合物收斂需要每格直接偵測證據。")
        result = collapse_same_compound(
            matrix.features,
            matrix.cells,
            batches=peak_response.study_batches(matrix.sample_binding),
            fragments=matrix.fragments,
            chemical_families=matrix.chemical_families,
        )
        fid = [feature.feature_id for feature in matrix.features]
        rows = tuple(
            {
                "same_compound_decision": "keep" if decision.keep else "drop",
                "same_compound_reason": decision.reason,
                "same_compound_representative_feature_id": (
                    ""
                    if decision.representative is None
                    else fid[decision.representative]
                ),
                "same_compound_relation": "|".join(decision.relations),
                "same_compound_via_feature_ids": ";".join(
                    sorted(fid[index] for index in decision.via)
                ),
                "same_compound_relation_undetermined": (
                    "TRUE" if decision.undetermined else "FALSE"
                ),
                "same_compound_ion_form": decision.ion_form,
                "same_compound_supporting_relations": (
                    decision.member_count if decision.keep else ""
                ),
            }
            for decision in result.decisions
        )
        used = Counter(
            relation for decision in result.decisions for relation in decision.relations
        )
        return SameCompoundStepResult(
            columns=DECISION_COLUMNS,
            rows=rows,
            keep=tuple(decision.keep for decision in result.decisions),
            decisions=result.decisions,
            summary={
                "thresholds": {
                    "mz_ppm": MZ_PPM,
                    "max_apex_sec": MAX_APEX_SEC,
                    "min_support_samples": MIN_SUPPORT_SAMPLES,
                    "min_support_fraction": MIN_SUPPORT_FRACTION,
                    "min_source_coverage": MIN_SOURCE_COVERAGE,
                    "recurring_min_pairs": RECURRING_MIN_PAIRS,
                    "recurring_delta_width": RECURRING_DELTA_WIDTH,
                    "profile_max_distance": peak_response.MAX_SHAPE_DISTANCE,
                    "profile_max_log_deviation": peak_response.MAX_LOG_DEVIATION,
                    "response_min_pairs": peak_response.MIN_PAIRS,
                    "response_min_fold": peak_response.MIN_FOLD,
                    "response_core_sec": peak_response.CORE_SEC,
                    "response_inner_sec": peak_response.INNER_SEC,
                    "response_max_correlation": peak_response.MAX_CORRELATION,
                    "response_min_delay_sec": peak_response.MIN_DELAY_SEC,
                    "response_min_inner_delay_sec": peak_response.MIN_INNER_DELAY_SEC,
                    "min_direction_fraction": peak_response.MIN_DIRECTION_FRACTION,
                    "isotope_max_log_ratio_mad": ISOTOPE_MAX_LOG_MAD,
                    "k41_median_light_heavy_range": list(K41_MEDIAN_RANGE),
                    "k41_sample_factor": ISOTOPE_RATIO_SAMPLE_FACTOR,
                    "k41_sample_fraction": ISOTOPE_RATIO_SAMPLE_FRACTION,
                    "unassigned_isotope_light_heavy_ratios": list(
                        UNASSIGNED_ISOTOPE_RATIOS
                    ),
                    "unassigned_isotope_median_factors": list(
                        UNASSIGNED_ISOTOPE_MEDIAN_FACTORS
                    ),
                    "ion_family_without_mh_min_monomer_forms": FAMILY_MIN_MONOMER_FORMS,
                    "ion_family_without_mh_requires_protonated_dimer": True,
                    "ion_family_requires_metal_isotope": True,
                    "ion_family_metal_multimer_counts": list(
                        FAMILY_METAL_MULTIMER_COUNTS
                    ),
                },
                "removed_feature_count": sum(
                    not decision.keep for decision in result.decisions
                ),
                "group_count": sum(
                    decision.member_count > 0 for decision in result.decisions
                ),
                "confirmed_mh_count": sum(
                    decision.keep and decision.ion_form == CONFIRMED_MH
                    for decision in result.decisions
                ),
                "removed_through_group_count": sum(
                    decision.reason == "derived_through_group"
                    for decision in result.decisions
                ),
                "removed_representative_undetermined_count": sum(
                    decision.reason == "derived_representative_undetermined"
                    for decision in result.decisions
                ),
                "removed_non_protonated_family_count": sum(
                    decision.reason == "non_protonated_ion_family"
                    for decision in result.decisions
                ),
                "removed_by_relation": dict(sorted(used.items())),
                **(
                    {
                        "mass_balance": {
                            **mass_balance.summary(result.assignments),
                            **fragment_cores.summary(result.core_paths),
                        }
                    }
                    if result.assignments is not None
                    else {}
                ),
            },
            tables={
                **(
                    {
                        "mass_balance.tsv": mass_balance.table(fid, result.assignments),
                        "fragment_cores.tsv": fragment_cores.table(
                            matrix.features, result.core_paths
                        ),
                    }
                    if result.assignments is not None
                    else {}
                ),
                **(
                    {"same_compound_fragments.tsv": _fragment_table(fid, result)}
                    if matrix.fragments
                    else {}
                ),
                RELATIONS_NAME: StepTable(RELATION_COLUMNS, result.relation_rows),
                REVIEW_NAME: StepTable(REVIEW_COLUMNS, result.review_rows),
            },
        )


def _fragment_table(fid: list[str], result: SameCompoundResult) -> StepTable:
    rows = []
    for link in result.fragments:
        i, j = link.first, link.second
        selected = any(
            result.decisions[m].representative == r
            and link.key in result.decisions[m].relations
            for m, r in ((i, j), (j, i))
        )
        rows.append(
            dict(
                first_feature_id=fid[i],
                second_feature_id=fid[j],
                precursor_feature_id=fid[link.precursor]
                if link.precursor is not None
                else "",
                precursor_mz=repr(link.mass),
                relation=link.key,
                support_samples=link.hits,
                tested_samples=link.tested,
                scans=";".join(f"{s}#{n}" for s, n in link.scans),
                used_for_collapse="TRUE" if selected else "FALSE",
            )
        )
    return StepTable(
        (
            "first_feature_id",
            "second_feature_id",
            "precursor_feature_id",
            "precursor_mz",
            "relation",
            "support_samples",
            "tested_samples",
            "scans",
            "used_for_collapse",
        ),
        tuple(rows),
    )


SAME_COMPOUND_STEP = SameCompoundStep()


def _number(value: float | None) -> str:
    return "" if value is None else f"{value:.6g}"


def _positive(value: float) -> bool:
    return math.isfinite(value) and value > 0
