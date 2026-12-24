"""Singly charged ion forms of a molecule M, described by what they hold.

An ion form is a number of molecules with the cations and acid anions on them.
Its name, hydrogen count and mass follow from that composition. Each stage
lists by name the forms it uses, at its own tolerance: free combinations match
unrelated ions as often as real ones.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import cached_property

from xic_extractor.ion_masses import ELECTRON, PROTON, formula_mass

_CATION_CHARGE = {
    "Na": 1,
    "K": 1,
    "NH4": 1,
    "Mg": 2,
    "Ca": 2,
    "Fe": 2,
    "Ni": 2,
    "Zn": 2,
}
_FORMULA = {
    "NH4": {"N": 1, "H": 4},
    "HCOO": {"C": 1, "H": 1, "O": 2},
    "CH3COO": {"C": 2, "H": 3, "O": 2},
}
"""Parts that are not one bare atom."""

MULTIMER, METAL_COMPLEX, CATION_ADDUCT = "multimer", "metal_complex", "cation_adduct"


@dataclass(frozen=True)
class IonForm:
    molecules: int
    cations: tuple[str, ...] = ()
    anions: tuple[str, ...] = ()

    @cached_property
    def hydrogens(self) -> int:
        """Protons gained, or lost when negative, that leave one positive charge."""
        cation_charge = sum(_CATION_CHARGE[cation] for cation in self.cations)
        return 1 + len(self.anions) - cation_charge

    @cached_property
    def name(self) -> str:
        hydrogens = ""
        if self.hydrogens:
            sign = "+" if self.hydrogens > 0 else "-"
            hydrogens = f"{sign}{_count(abs(self.hydrogens))}H"
        parts = "".join(
            f"+{_count(count)}{part}"
            for part, count in Counter(self.cations + self.anions).items()
        )
        return f"[{_count(self.molecules)}M{hydrogens}{parts}]+"

    @cached_property
    def added_mass(self) -> float:
        """The ion's m/z minus ``molecules`` neutral masses."""
        parts = sum(
            formula_mass(**_FORMULA.get(part, {part: 1}))
            for part in self.cations + self.anions
        )
        return parts + formula_mass(H=self.hydrogens) - ELECTRON

    @cached_property
    def mh_delta(self) -> float:
        """The ion's m/z minus ``molecules`` times the m/z of [M+H]+."""
        return self.added_mass - self.molecules * PROTON

    @cached_property
    def holds_metal(self) -> bool:
        return any(cation != "NH4" for cation in self.cations)

    @cached_property
    def kind(self) -> str:
        if self.molecules > 1:
            return MULTIMER
        if any(_CATION_CHARGE[cation] > 1 for cation in self.cations):
            return METAL_COMPLEX
        return CATION_ADDUCT


def _count(number: int) -> str:
    return str(number) if number > 1 else ""


ION_FORMS: dict[str, IonForm] = {
    form.name: form
    for form in (
        IonForm(1),
        IonForm(1, ("Na",)),
        IonForm(1, ("K",)),
        IonForm(1, ("NH4",)),
        IonForm(1, ("Mg",)),
        IonForm(1, ("Mg",), ("Cl",)),
        IonForm(1, ("Mg",), ("HCOO",)),
        IonForm(1, ("Mg",), ("CH3COO",)),
        IonForm(1, ("Ca",), ("HCOO",)),
        IonForm(1, ("Ca",), ("CH3COO",)),
        IonForm(1, ("Fe",), ("CH3COO",)),
        IonForm(2),
        IonForm(2, ("Na",)),
        IonForm(2, ("Na", "Na", "Na")),
        IonForm(2, ("Mg",)),
        IonForm(2, ("Ca",)),
        IonForm(2, ("Fe",)),
        IonForm(2, ("Ni",)),
        IonForm(2, ("Zn",)),
        IonForm(2, ("Na", "Mg")),
        IonForm(2, ("Mg", "Mg"), ("HCOO",)),
        IonForm(2, ("Mg", "Mg"), ("CH3COO",)),
        IonForm(3, ("Mg",)),
        IonForm(3, ("Ca",)),
    )
}

SIBLING_FORMS: dict[str, tuple[IonForm, IonForm]] = {
    "[M+K]+/[M+Na]+": (ION_FORMS["[M+K]+"], ION_FORMS["[M+Na]+"]),
    "Ca/Mg": (ION_FORMS["[M+Ca+CH3COO]+"], ION_FORMS["[M+Mg+CH3COO]+"]),
    "[M+Mg+CH3COO]+/[M+Na]+": (ION_FORMS["[M+Mg+CH3COO]+"], ION_FORMS["[M+Na]+"]),
}
"""The heavier and lighter form of one M, related without its [M+H]+ row."""
