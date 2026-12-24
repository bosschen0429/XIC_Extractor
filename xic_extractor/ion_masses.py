"""Masses of ions and the differences between related ions.

Each stage keeps its own relation names, tolerances and which relations it
uses; the masses come from here. A ``*_FOR_PROTON`` mass is the difference from
[M+H]+ of the same neutral M.
"""

from __future__ import annotations

ELECTRON = 0.000548579909065
_ATOMS = {
    "H": 1.00782503223,
    "C": 12.0,
    "N": 14.00307400443,
    "15N": 15.00010889888,
    "O": 15.99491461957,
    "Na": 22.9897692820,
    "Mg": 23.985041697,
    "26Mg": 25.982592968,
    "Cl": 34.968852682,
    "K": 38.9637064864,
    "41K": 40.9618252579,
    "Ca": 39.962590863,
    "Fe": 55.93493633,
    "Ni": 57.93534241,
    "Zn": 63.92914201,
}
"""NIST isotope masses in Da; a bare element is its most abundant isotope."""


def formula_mass(**atoms: int) -> float:
    """Neutral mass of a composition; a negative count is an atom removed."""
    return sum(_ATOMS[atom] * count for atom, count in atoms.items())


PROTON = _ATOMS["H"] - ELECTRON

CARBON_ISOTOPE_SPACING_DA = 1.0033548
NITROGEN_ISOTOPE_SPACING_DA = _ATOMS["15N"] - _ATOMS["N"]
POTASSIUM_ISOTOPE_SPACING_DA = _ATOMS["41K"] - _ATOMS["K"]
MAGNESIUM_ISOTOPE_SPACING_DA = _ATOMS["26Mg"] - _ATOMS["Mg"]

SODIUM_FOR_PROTON = formula_mass(Na=1, H=-1)
POTASSIUM_FOR_PROTON = formula_mass(K=1, H=-1)
AMMONIUM_FOR_PROTON = formula_mass(N=1, H=3)
MAGNESIUM_FOR_PROTON = formula_mass(Mg=1, H=-2)
CALCIUM_FOR_PROTON = formula_mass(Ca=1, H=-2)
IRON_FOR_PROTON = formula_mass(Fe=1, H=-2)
NICKEL_FOR_PROTON = formula_mass(Ni=1, H=-2)
ZINC_FOR_PROTON = formula_mass(Zn=1, H=-2)
MAGNESIUM_ACETATE_FOR_PROTON = formula_mass(Mg=1, C=2, H=2, O=2)
CALCIUM_ACETATE_FOR_PROTON = formula_mass(Ca=1, C=2, H=2, O=2)
IRON_ACETATE_FOR_PROTON = formula_mass(Fe=1, C=2, H=2, O=2)

WATER = formula_mass(H=2, O=1)
METHANOL = formula_mass(C=1, H=4, O=1)
HYDROGEN_PEROXIDE = formula_mass(H=2, O=2)
