"""Test a neutral core against measured precursor, carrier and product masses.

A neutral mass alone is never a consolidation instruction. A proposed carrier
needs a spectrum, an isotope envelope or two independent coeluting anchors.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median

from xic_extractor.spectra.fragment_events import MASS_TOLERANCE

from . import peak_response
from .fragment_groups import FragmentWitness
from .ion_forms import (
    DEOXYRIBOSE,
    METAL_OFFSETS,
    NA,
    PROTON,
    RIBOSE,
    IonForm,
    balanced_forms,
)
from .steps import CellEvidence, StepTable

_BASES = {
    "C": 111.043262,
    "A": 135.054495,
    "G": 151.049410,
    "T": 126.042927,
    "U": 112.027277,
}
_DOUBLETS = {
    "Ni": (1.99544347, 0.26223 / 0.68077),
    "Zn": (1.99689180, 0.2773 / 0.4917),
    "Mg": (1.99755127, 0.1101 / 0.7899),
    "Cu": (1.99819198, 0.3085 / 0.6915),
}
ISOTOPE_TOLERANCE = 0.001
ISOTOPE_DEVIATION = 0.10
MEDIAN_RATIO_TOLERANCE = 0.10
MIN_SPECTRAL_FRACTION = 0.5


@dataclass(frozen=True)
class Assignment:
    core: str
    neutral: float
    label: str
    form: IonForm
    samples: tuple[str, ...]
    tested: int
    scans: tuple[tuple[str, int], ...] = ()
    products: tuple[float, ...] = ()
    isotope: int | None = None
    anchors: tuple[int, ...] = ()

    @property
    def predicted(self) -> float:
        return self.form.mz(self.neutral)

    @property
    def carbons(self) -> int:
        """Carbon count in a nucleoside cluster including its counterion."""
        base = self.core.removeprefix("d")
        carbons = 9 if base in ("C", "U") else 10
        salt = 2 if "CH3COO" in self.label else int("HCOO" in self.label)
        return carbons * self.form.count + salt

    def compatible(self, other: Assignment) -> bool:
        return (
            self.core == other.core
            and abs(self.neutral - other.neutral) <= self.neutral * MASS_TOLERANCE
        )


@dataclass(frozen=True)
class _Pattern:
    core: str
    neutral: float
    label: str
    form: IonForm
    products: tuple[float, ...]
    required_product: float | None = None

    @property
    def parent(self) -> float:
        return self.form.mz(self.neutral)

    def supports(self, spectrum: tuple[float, ...]) -> bool:
        required = (
            len(self.products) - 1
            if self.required_product is not None
            else min(len(self.products), 3)
        )
        hits = {
            m
            for m in self.products
            if any(abs(peak - m) <= m * MASS_TOLERANCE for peak in spectrum)
        }
        return len(hits) >= required and (
            self.required_product is None or self.required_product in hits
        )


def _patterns() -> list[_Pattern]:
    forms = balanced_forms()
    result = []
    for base, mass in _BASES.items():
        for prefix, sugar in (("d", DEOXYRIBOSE), ("", RIBOSE)):
            if (base == "U" and prefix) or (base == "T" and not prefix):
                continue
            neutral = mass + sugar
            for name, form in forms.items():
                parent = form.mz(neutral)
                if form.count == 1:
                    products = (parent - sugar, mass + PROTON)
                    if abs(products[0] - products[1]) < 0.01:
                        continue
                elif form.offset == NA.offset + form.count * (NA.offset - PROTON):
                    reduced = parent - neutral - (NA.offset - PROTON)
                    losses = (parent - sugar, reduced, reduced - sugar)
                    if form.count == 3:
                        losses += (reduced - 2 * sugar,)
                    result.append(
                        _Pattern(prefix + base, neutral, name, form, losses, reduced)
                    )
                    continue
                elif form.count == 2:
                    products = (parent - sugar, parent - 2 * sugar)
                else:
                    products = (
                        parent - sugar,
                        parent - neutral,
                        parent - neutral - sugar,
                        parent - neutral - 2 * sugar,
                    )
                result.append(_Pattern(prefix + base, neutral, name, form, products))
    return sorted(result, key=lambda x: x.parent)


def _spectral_assignments(
    mz: Sequence[float],
    fragments: Sequence[FragmentWitness],
    study: set[str],
    minimum: int,
) -> dict[int, Assignment]:
    patterns = _patterns()
    masses = [p.parent for p in patterns]
    measured: dict[int, list[FragmentWitness]] = defaultdict(list)
    for w in fragments:
        if w.precursor is not None and w.sample in study and w.spectrum:
            measured[w.precursor].append(w)
    result = {}
    for i, scans in measured.items():
        tested = len({w.sample for w in scans})
        if tested < minimum:
            continue
        candidates = []
        for pat in patterns[
            bisect_left(masses, mz[i] / (1 + MASS_TOLERANCE)) : bisect_right(
                masses, mz[i] / (1 - MASS_TOLERANCE)
            )
        ]:
            support = tuple(
                sorted(
                    (w.sample, w.scan)
                    for w in scans
                    if abs(w.mass - pat.parent) <= pat.parent * MASS_TOLERANCE
                    and pat.supports(w.spectrum)
                )
            )
            samples = tuple(sorted({s for s, _ in support}))
            if len(samples) >= max(minimum, MIN_SPECTRAL_FRACTION * tested):
                candidates.append(
                    Assignment(
                        pat.core,
                        pat.neutral,
                        pat.label,
                        pat.form,
                        samples,
                        tested,
                        support,
                        pat.products,
                    )
                )
        if len(candidates) == 1:
            result[i] = candidates[0]
    return result


def assignments(
    mz: Sequence[float],
    cells: Sequence[Mapping[str, CellEvidence]],
    fragments: Sequence[FragmentWitness],
    batches: tuple[peak_response.ResponseBatch, ...],
    minimum: int,
    fraction: float,
) -> dict[int, Assignment]:
    """Fit base/sugar fragments and independently resolved metal envelopes."""
    study = {s for batch in batches for s in batch.study}
    result = _spectral_assignments(mz, fragments, study, minimum)
    order = sorted(range(len(mz)), key=mz.__getitem__)
    masses = [mz[i] for i in order]
    for i in order:
        possible = []
        for metal, (delta, ratio) in _DOUBLETS.items():
            expected = mz[i] + delta
            for j in order[
                bisect_left(masses, expected - ISOTOPE_TOLERANCE) : bisect_right(
                    masses, expected + ISOTOPE_TOLERANCE
                )
            ]:
                if j in result:
                    continue
                samples = []
                tested = 0
                for batch in batches:
                    measured = {
                        s: t
                        for s in batch.study
                        if s in cells[i]
                        and s in cells[j]
                        and (
                            t := peak_response.profile_measurement(
                                cells[j][s], cells[i][s]
                            )
                        )
                        is not None
                    }
                    if len(measured) < peak_response.MIN_PAIRS:
                        continue
                    hits = [
                        s
                        for s, (tv, r) in measured.items()
                        if tv <= peak_response.MAX_SHAPE_DISTANCE
                        and abs(r - math.log10(ratio)) <= ISOTOPE_DEVIATION
                    ]
                    if (
                        len(hits)
                        < max(peak_response.MIN_PAIRS, fraction * len(measured))
                        or abs(
                            10 ** median(v[1] for v in measured.values()) / ratio - 1
                        )
                        > MEDIAN_RATIO_TOLERANCE
                    ):
                        samples = []
                        break
                    samples.extend(hits)
                    tested += len(measured)
                if samples:
                    form = IonForm(METAL_OFFSETS[metal])
                    possible.append(
                        Assignment(
                            "unknown",
                            form.neutral(mz[i]),
                            f"[M-H+{metal}]+",
                            form,
                            tuple(sorted(samples)),
                            tested,
                            isotope=j,
                        )
                    )
        if len(possible) == 1:
            carrier = possible[0]
            if i not in result:
                result[i] = carrier
    return result


def corroborate_forms(
    assigned: dict[int, Assignment],
    mz: Sequence[float],
    study: set[str],
    coelution: Callable[[int, int], tuple[str, ...]],
    minimum: int,
) -> None:
    """Infer another carrier from two measured forms, never recursively."""
    forms = balanced_forms()
    order = sorted(range(len(mz)), key=mz.__getitem__)
    masses = [mz[i] for i in order]
    candidates: dict[int, dict[tuple[str, str], Assignment]] = defaultdict(dict)
    for i, a in assigned.items():
        for j, b in assigned.items():
            if i >= j or a.label == b.label or not a.compatible(b):
                continue
            support = study.intersection(coelution(i, j))
            if len(support) < minimum:
                continue
            neutral = (a.neutral + b.neutral) / 2
            for name, form in forms.items():
                if name in {a.label, b.label}:
                    continue
                mass = form.mz(neutral)
                for k in order[
                    bisect_left(masses, mass * (1 - MASS_TOLERANCE / 2)) : bisect_right(
                        masses, mass * (1 + MASS_TOLERANCE / 2)
                    )
                ]:
                    if k in assigned:
                        continue
                    shared = support.intersection(coelution(i, k), coelution(j, k))
                    if len(shared) < minimum:
                        continue
                    option = Assignment(
                        a.core,
                        neutral,
                        name,
                        form,
                        tuple(sorted(shared)),
                        len(support),
                        anchors=(i, j),
                    )
                    key = (a.core, name)
                    prev = candidates[k].get(key)
                    if prev is None or len(prev.samples) < len(shared):
                        candidates[k][key] = option
    for k, options in candidates.items():
        if len(options) == 1:
            assigned[k] = next(iter(options.values()))


def common_profile(
    member: Mapping[str, CellEvidence],
    source: Mapping[str, CellEvidence],
    batches: tuple[peak_response.ResponseBatch, ...],
    fraction: float,
) -> int:
    """A measured common precursor can explain two shapes with variable yield."""
    support = 0
    for batch in batches:
        shapes = [
            p[0]
            for s in batch.study
            if s in member
            and s in source
            and (p := peak_response.profile_measurement(member[s], source[s]))
            is not None
        ]
        if len(shapes) < peak_response.MIN_PAIRS:
            continue
        hits = sum(tv <= peak_response.MAX_SHAPE_DISTANCE for tv in shapes)
        if hits < fraction * len(shapes):
            return 0
        support += hits
    return support


def summary(assigned: Mapping[int, Assignment]) -> dict[str, object]:
    return {
        "assigned_ions": len(assigned),
        "spectrum_fraction": MIN_SPECTRAL_FRACTION,
        "metal_doublets": {
            k: {"delta_da": v[0], "heavy_light_ratio": v[1]}
            for k, v in _DOUBLETS.items()
        },
        "doublet_tolerance_da": ISOTOPE_TOLERANCE,
        "doublet_log_deviation": ISOTOPE_DEVIATION,
        "median_ratio_tolerance": MEDIAN_RATIO_TOLERANCE,
    }


def table(fid: list[str], assigned: Mapping[int, Assignment]) -> StepTable:
    rows = []
    for i, a in sorted(assigned.items()):
        rows.append(
            dict(
                feature_id=fid[i],
                core=a.core,
                neutral_mass=repr(a.neutral),
                ion_form=a.label,
                anchor_feature_ids=";".join(fid[j] for j in a.anchors),
                predicted_mz=repr(a.predicted),
                isotope_feature_id=fid[a.isotope] if a.isotope is not None else "",
                support_samples=len(a.samples),
                tested_samples=a.tested,
                samples=";".join(a.samples),
                scans=";".join(f"{s}#{scan}" for s, scan in a.scans),
                predicted_products=";".join(f"{v:.6f}" for v in a.products),
            )
        )
    return StepTable(
        (
            "feature_id",
            "core",
            "neutral_mass",
            "ion_form",
            "anchor_feature_ids",
            "predicted_mz",
            "isotope_feature_id",
            "support_samples",
            "tested_samples",
            "samples",
            "scans",
            "predicted_products",
        ),
        tuple(rows),
    )
