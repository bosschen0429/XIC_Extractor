"""Mass and charge accounting for ions of a common neutral molecule."""

from dataclasses import dataclass, replace

PROTON = 1.007276452321
FAMILY_METAL_MULTIMER_COUNTS = (2, 3)
DEOXYRIBOSE = 116.047344
RIBOSE = 132.042259
SODIUM_FORMATE = 67.987423553370
SODIUM_ACETATE = 82.003073617830


@dataclass(frozen=True)
class IonForm:
    """An ion of a neutral mass M has m/z = (count * M + offset) / charge."""

    offset: float
    count: int = 1
    charge: int = 1
    isotope: float = 0.0

    def mz(self, neutral: float) -> float:
        return (self.count * neutral + self.offset + self.isotope) / self.charge

    def neutral(self, mz: float) -> float:
        return (mz * self.charge - self.offset - self.isotope) / self.count


MH = IonForm(PROTON)
NA = IonForm(22.989220702091)
K = IonForm(38.963157906491)
MG_ACETATE = IonForm(82.997797452921)
DIMER = IonForm(PROTON, 2)
MG_DIMER = IonForm(22.976668084861, 2)
CA_DIMER = IonForm(38.954217250861, 2)
FAMILY_MONOMERS = {
    "[M+H]+": MH,
    "[M+Na]+": NA,
    "[M+K]+": K,
    "[M+NH4]+": IonForm(18.033825553441),
    "[M+Mg+HCOO]+": IonForm(68.982147388461),
    "[M+Mg+CH3COO]+": MG_ACETATE,
    "[M+Ca+HCOO]+": IonForm(84.959696554461),
    "[M+Ca+CH3COO]+": IonForm(98.975346618921),
}
FAMILY_METAL_DIMERS = {
    "[2M-H+Mg]+": MG_DIMER,
    "[2M-H+Ca]+": CA_DIMER,
    "[2M-2H+Na+Mg]+": IonForm(44.958612334631, 2),
    "[2M-2H+2Mg+HCOO]+": IonForm(90.951539021001, 2),
    "[2M-2H+2Mg+CH3COO]+": IonForm(104.967189085461, 2),
}
FORMS = {
    **FAMILY_MONOMERS,
    **FAMILY_METAL_DIMERS,
    "[2M+H]+": DIMER,
    "[M+Fe+CH3COO]+": IonForm(PROTON + 113.940417),
}
for count in FAMILY_METAL_MULTIMER_COUNTS:
    FORMS[f"[{count}M-H+Mg]+"] = replace(MG_DIMER, count=count)
    FORMS[f"[{count}M-H+Ca]+"] = replace(CA_DIMER, count=count)

METAL_OFFSETS = {
    "Mg": MG_DIMER.offset,
    "Ca": CA_DIMER.offset,
    "Fe": 55.93493633 - 1.008373612,
    "Ni": 57.93534241 - 1.008373612,
    "Zn": 63.92914201 - 1.008373612,
    "Cu": 62.92959772 - 1.008373612,
}


def balanced_forms() -> dict[str, IonForm]:
    """Exchange protons for sodium without changing the overall charge."""
    forms = dict(FORMS)
    forms["[M+H+NaHCOO]+"] = IonForm(PROTON + SODIUM_FORMATE)
    forms["[M+H+NaCH3COO]+"] = IonForm(PROTON + SODIUM_ACETATE)
    for count in (1, *FAMILY_METAL_MULTIMER_COUNTS):
        core = "M" if count == 1 else f"{count}M"
        for n in range(1, count + 1):
            loss = "H" if n == 1 else f"{n}H"
            forms[f"[{core}-{loss}+{n + 1}Na]+"] = IonForm(
                NA.offset + n * (NA.offset - PROTON), count
            )
        for metal, offset in METAL_OFFSETS.items():
            for sodium in range(count):
                exchange = ("-H", "-2H+Na", "-3H+2Na")[sodium]
                forms.setdefault(
                    f"[{core}{exchange}+{metal}]+",
                    IonForm(offset + sodium * (NA.offset - PROTON), count),
                )
        if count > 1:
            for label, carrier in (("H", MH), ("Na", NA), ("K", K)):
                forms[f"[{core}+{label}]+"] = replace(carrier, count=count)
    return forms
