from __future__ import annotations

import pytest

from xic_extractor.ion_forms import IonForm


@pytest.mark.parametrize(
    ("form", "name", "added_mass"),
    [
        (IonForm(1), "[M+H]+", 1.007276),
        (IonForm(1, ("NH4",)), "[M+NH4]+", 18.033826),
        (IonForm(1, ("Mg",)), "[M-H+Mg]+", 22.976668),
        (IonForm(1, ("Mg",), ("CH3COO",)), "[M+Mg+CH3COO]+", 82.997797),
        (IonForm(2, ("Na", "Na", "Na")), "[2M-2H+3Na]+", 66.953109),
        (
            IonForm(2, ("Mg", "Mg"), ("HCOO",)),
            "[2M-2H+2Mg+HCOO]+",
            90.951539,
        ),
    ],
)
def test_composition_gives_the_charge_balanced_name_and_mass(form, name, added_mass):
    """Masses are summed independently from NIST atom masses, minus one electron."""
    assert form.name == name
    assert form.added_mass == pytest.approx(added_mass, abs=2e-6)
