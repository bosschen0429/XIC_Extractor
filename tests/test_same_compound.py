from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.matrix_curation_fixtures import (
    write_cell_evidence,
    write_matrix_identity_metadata,
)
from xic_extractor.matrix_curation.fragment_groups import match_sample
from xic_extractor.matrix_curation.istd import windows_from_target_snapshot
from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow, mz_rt_window
from xic_extractor.matrix_curation.peak_response import ResponseBatch
from xic_extractor.matrix_curation.published import read_published_curation
from xic_extractor.matrix_curation.same_compound import (
    CONFIRMED_MH,
    RELATIONS,
    UNCONFIRMED,
    collapse_same_compound,
)
from xic_extractor.matrix_curation.steps import (
    CellEvidence,
    FeatureIdentity,
)
from xic_extractor.output.alignment.matrix_output_contract import (
    public_matrix_mz_text,
)
from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS, load_sample_metadata
from xic_extractor.spectra.fragment_events import fragment_events
from xic_extractor.spectra.ms1_scan_index import MS1Scan
from xic_extractor.spectra.ms2_scan_models import (
    Ms2PrecursorMetadata,
    Ms2Scan,
    Ms2ScanEvent,
)
from xic_extractor.tabular_io import read_tsv_with_header_snapshot, write_tsv

SAMPLES = tuple(f"s{index}" for index in range(1, 7))
SAMPLE_SCALE = (1.0, 2.0, 3.0, 5.0, 8.0, 13.0)
TWO_DIRECT = (True, True, False, False, False, False)


def row(
    feature_id,
    mz,
    *,
    scale=1.0,
    shift_sec=0.0,
    base_rt=10.0,
    direct=True,
    samples=SAMPLES,
    ratios=None,
    shifts=None,
):
    """A row whose value is ``scale`` times a per-sample amount.

    Rows of one scenario share the per-sample amount, so their ratio is
    exactly ``scale`` unless ``ratios`` gives it per sample.
    """
    cells = {}
    for index, sample in enumerate(samples):
        factor = ratios[index] if ratios is not None else scale
        shift = shifts[index] if shifts is not None else shift_sec
        detected = direct[index] if isinstance(direct, tuple) else direct
        cells[sample] = CellEvidence(
            origin="detected" if detected else "backfilled",
            value=1e6 * SAMPLE_SCALE[index] * factor,
            apex_rt_min=base_rt + index * 0.5 + shift / 60.0,
        )
    return FeatureIdentity(feature_id, mz, base_rt), cells


def decide(*rows, relations=RELATIONS):
    features = tuple(feature for feature, _ in rows)
    result = collapse_same_compound(
        features, tuple(cells for _, cells in rows), relations
    )
    fid = [feature.feature_id for feature in features]
    decisions = {
        fid[index]: (
            decision.keep,
            decision.reason,
            None if decision.representative is None else fid[decision.representative],
            decision.relations,
            decision.ion_form,
        )
        for index, decision in enumerate(result.decisions)
    }
    return decisions, result


def outcome(result, relation):
    return {
        row["outcome"] for row in result.relation_rows if row["relation"] == relation
    }


def review_kinds(result):
    return [(row["review_kind"], row["feature_id"]) for row in result.review_rows]


@pytest.mark.parametrize(
    ("relation", "light_mz", "heavy_mz", "heavy_scale", "ion_form"),
    [
        ("13C_M+1", 300.0, 301.003355, 0.15, UNCONFIRMED),
        ("15N_M+1", 300.0, 300.997035, 0.02, UNCONFIRMED),
        ("13C2_M+2", 300.0, 302.006710, 0.02, UNCONFIRMED),
        ("13C_z2", 700.0, 700.501678, 0.5, UNCONFIRMED),
        ("41K", 400.0, 401.998119, 1 / 14, UNCONFIRMED),
        ("[M+Na]+", 300.0, 321.981944, 0.5, CONFIRMED_MH),
        ("[M+K]+", 300.0, 337.955882, 0.5, CONFIRMED_MH),
        ("[M+NH4]+", 300.0, 317.026549, 0.5, CONFIRMED_MH),
        ("[2M+H]+", 300.0, 2 * 300.0 - 1.00727647, 0.3, CONFIRMED_MH),
        ("[2M-H+Mg]+", 300.0, 620.962115180219, 0.3, CONFIRMED_MH),
        ("[2M-H+Ca]+", 300.0, 636.939664346219, 0.3, CONFIRMED_MH),
        ("+NaHCOO", 300.0, 367.987423553370, 0.3, UNCONFIRMED),
        ("+NaCH3COO", 300.0, 382.003073617830, 0.3, UNCONFIRMED),
        ("[M+Mg+HCOO]+", 300.0, 367.974871, 0.3, CONFIRMED_MH),
        ("[M+Mg+CH3COO]+", 300.0, 381.990521, 0.3, CONFIRMED_MH),
        ("[M+Ca+HCOO]+", 300.0, 383.952420, 0.3, CONFIRMED_MH),
        ("[M+Ca+CH3COO]+", 300.0, 397.968070, 0.3, CONFIRMED_MH),
        ("[M+Fe+CH3COO]+", 300.0, 413.940417, 0.3, CONFIRMED_MH),
        ("[M+K]+/[M+Na]+", 322.0, 337.973938, 0.3, UNCONFIRMED),
        ("[M+Mg+CH3COO]+/[M+Na]+", 322.0, 382.008577, 0.3, UNCONFIRMED),
    ],
)
def test_each_folding_relation_removes_the_heavier_row(
    relation, light_mz, heavy_mz, heavy_scale, ion_form
):
    decisions, result = decide(
        row("L", light_mz), row("H", heavy_mz, scale=heavy_scale, shift_sec=1.0)
    )

    assert decisions["H"] == (
        False,
        "derived_from_representative",
        "L",
        (relation,),
        "",
    )
    assert decisions["L"] == (True, "representative", None, (), ion_form)
    assert result.review_rows == ()


@pytest.mark.parametrize(
    ("relation", "light_mz", "heavy_mz"),
    [
        ("H2_loss", 342.1299, 344.145450),
        ("H2O_loss", 527.2002, 545.210765),
        ("H2O2_loss", 330.1199, 364.125379),
    ],
)
@pytest.mark.parametrize("light_scale", [0.1, 3.0])
def test_in_source_loss_removes_the_lighter_row_whatever_its_size(
    relation, light_mz, heavy_mz, light_scale
):
    """The heavier row is the protonated molecule; the fragment folds into it.

    ``light_scale`` runs the pair both ways round, because an in-source fragment
    can be larger than the molecule it came from.
    """
    decisions, _ = decide(
        row("fragment", light_mz, scale=light_scale, shift_sec=1.0), row("MH", heavy_mz)
    )

    assert decisions["fragment"] == (
        False,
        "derived_from_representative",
        "MH",
        (relation,),
        "",
    )
    assert decisions["MH"][0] is True
    assert decisions["MH"][1] == "representative"


def test_in_source_loss_keeps_both_rows_when_they_do_not_coelute():
    decisions, _ = decide(
        row("fragment", 527.2002, base_rt=10.0), row("MH", 545.210765, base_rt=18.0)
    )

    assert decisions["fragment"][0] is True
    assert decisions["MH"][0] is True


@pytest.mark.parametrize(
    ("light_mz", "heavy_mz", "light_to_heavy"),
    [(388.056, 389.054, 4.66), (500.143, 501.140, 2.06)],
)
def test_dr95_15n_mass_with_too_strong_heavy_row_is_not_an_isotope(
    light_mz, heavy_mz, light_to_heavy
):
    decisions, result = decide(
        row("L", light_mz), row("H", heavy_mz, scale=1 / light_to_heavy)
    )

    assert decisions["H"][:2] == (True, "no_folding_relation")
    assert outcome(result, "15N_M+1") == {"isotope_abundance_exceeded"}


@pytest.mark.parametrize(
    "spike,expected", [(False, "collapse"), (True, "isotope_abundance_exceeded")]
)
def test_isotope_export_compares_only_shared_scans_even_in_three_samples(
    tmp_path, spike, expected
):
    samples = SAMPLES[:3]
    light = row("light", 364.1869, samples=samples)
    heavy = row("heavy", 365.190255, samples=samples, scale=0.42)
    source = tmp_path / "alignment"
    source.mkdir()
    matrix = source / "alignment_matrix.tsv"
    write_tsv(
        matrix,
        [
            {
                "Mz": public_matrix_mz_text(str(f.matrix_mz)),
                "RT": "10",
                **{s: str(c.value) for s, c in cells.items()},
            }
            for f, cells in (light, heavy)
        ],
        ("Mz", "RT", *samples),
    )
    write_matrix_identity_metadata(
        matrix, [(f.feature_id, f.matrix_mz) for f, _ in (light, heavy)]
    )
    _samples(tmp_path / "samples.tsv", samples)
    curves = {"light": {}, "heavy": {}}
    for s, cell in light[1].items():
        times = [cell.apex_rt_min + i / 60 for i in range(-15, 16)]
        signal = [max(0, 5 - abs(i)) for i in range(-15, 16)]
        factor = 0.5 if spike and s == samples[0] else 0.2
        curves["light"][s] = (times, signal)
        curves["heavy"][s] = (times, [factor * y for y in signal[:-1]] + [1000])
    write_cell_evidence(source, {"light": light[1], "heavy": heavy[1]}, curves=curves)
    folder, decisions, _ = _export(tmp_path, "curated", {"same_compound": {}})
    _, links, _ = read_tsv_with_header_snapshot(folder / "same_compound_relations.tsv")
    assert links[0]["outcome"] == expected
    assert float(links[0]["median_light_heavy_ratio"]) == pytest.approx(5)
    assert decisions["heavy"]["decision"] == ("keep" if spike else "drop")


def _isotope_trace(cells, scale=None):
    for s, cell in cells.items():
        times = tuple(cell.apex_rt_min + i / 30 for i in range(-5, 6))
        height = cell.value if scale is None else scale
        signal = tuple(height * (6 - abs(i)) for i in range(-5, 6))
        cells[s] = replace(cell, peak=(times, signal))


def test_unmeasurable_shared_window_preserves_the_individual_area_veto():
    light = row("light", 300)
    heavy = row("heavy", 301.003355, scale=0.9)
    _isotope_trace(light[1], 1)
    _isotope_trace(heavy[1], 0.15)
    last = heavy[1][SAMPLES[-1]]
    heavy[1][SAMPLES[-1]] = replace(last, peak=tuple(x[:3] for x in last.peak))
    decisions, result = decide(light, heavy)
    assert decisions["heavy"][0]
    assert outcome(result, "13C_M+1") == {"isotope_abundance_exceeded"}
    assert result.relation_rows[0]["ratio_samples"] == 6
    assert float(result.relation_rows[0]["median_light_heavy_ratio"]) == pytest.approx(
        1 / 0.15, rel=1e-5
    )


def test_joint_carriers_use_the_same_scan_ratio_as_individual_isotopes():
    first = only_in(row("first", 326.13496), SAMPLES[:3])
    second = row("second", 326.13492, shifts=(20, 20, 20, 0, 0, 0))
    heavy = row("heavy", 327.13835, scale=0.6)
    _isotope_trace(first[1], 1)
    _isotope_trace(second[1], 1)
    _isotope_trace(heavy[1], 0.15)
    decisions, result = decide(first, second, heavy)
    assert not decisions["heavy"][0]
    assert outcome(result, "13C_M+1") == {"joint_isotope_support"}


def test_each_sample_must_fit_the_isotope_abundance_ceiling():
    samples = SAMPLES[:3]
    decisions, result = decide(
        row("L", 300.0, samples=samples),
        row("H", 301.003355, samples=samples, ratios=(0.05, 0.05, 5.0)),
    )

    assert decisions["H"][0] is True
    assert outcome(result, "13C_M+1") == {"isotope_abundance_exceeded"}


@pytest.mark.parametrize(
    ("companion", "heavy_scale", "expected"),
    [
        (True, 0.38, "collapse"),
        (False, 0.38, "isotope_abundance_exceeded"),
        (True, 0.7, "isotope_abundance_exceeded"),
    ],
)
def test_a_metal_carrier_m1_ceiling_admits_25mg(companion, heavy_scale, expected):
    rows = [row("L", 400.0), row("H", 401.003355, scale=heavy_scale)]
    if companion:
        rows.append(row("M2", 401.997551, scale=1 / 3.587))
    decisions, result = decide(*rows)

    assert decisions["H"][0] is (expected != "collapse")
    found = relation_row_between(result, "L", "H", "13C_M+1")
    assert found["outcome"] == expected


def relation_row_between(result, light, heavy, relation):
    (found,) = (
        row
        for row in result.relation_rows
        if (row["light_feature_id"], row["heavy_feature_id"], row["relation"])
        == (light, heavy, relation)
    )
    return found


def test_dr116_difference_is_only_annotated():
    decisions, result = decide(row("L", 300.0), row("H", 416.04734, scale=0.5))

    assert decisions["H"][:2] == (True, "no_folding_relation")
    assert outcome(result, "+116.047_dR") == {"annotation_only"}
    assert result.review_rows == ()


@pytest.mark.parametrize(
    "ratios",
    [
        (1 / 10,) * 6,
        (1 / 14, 1 / 14, 1 / 14, 1 / 14, 1 / 3, 1 / 3),
    ],
)
def test_1998_pairs_without_potassium_ratio_are_reviewed_not_folded(ratios):
    decisions, result = decide(row("L", 400.0), row("H", 401.998119, ratios=ratios))

    assert decisions["H"][:2] == (True, "no_folding_relation")
    assert outcome(result, "41K") == {"ratio_not_41K"}
    assert review_kinds(result) == [("unexplained_1998_not_41K", "H")]


@pytest.mark.parametrize("light_heavy", [7.27, 8.68, 3.19, 2.97, 6.93, 1.91, 1.48])
def test_unassigned_m_plus_2_is_removed_without_claiming_an_element(light_heavy):
    decisions, result = decide(
        row("L", 343.118794),
        row("H", 345.116345, scale=1 / light_heavy),
    )

    assert decisions["H"][:4] == (
        False,
        "derived_from_representative",
        "L",
        ("M+2_unassigned",),
    )
    assert result.decisions[1].undetermined is True
    assert decisions["L"][4] == UNCONFIRMED
    assert outcome(result, "41K") == {"ratio_not_41K"}
    assert result.review_rows == ()


def test_unassigned_isotope_checks_individual_ratios_not_just_median_and_mad():
    decisions, result = decide(
        row("L", 343.118794),
        row("H", 345.116345, ratios=(1 / 7.2,) * 4 + (1 / 0.72,) * 2),
    )
    assert decisions["H"][0] is True
    assert outcome(result, "M+2_unassigned") == {"isotope_ratio_incompatible"}


def test_element_uncertainty_follows_a_derivative_path():
    decisions, result = decide(
        row("L", 300.0),
        row("M2", 301.997551, scale=1 / 7.174),
        row("M3", 303.000906, scale=0.1 / 7.174),
    )
    assert decisions["M3"][:3] == (False, "derived_through_group", "L")
    assert result.decisions[2].undetermined is True


def test_a_derivative_contradicting_its_root_has_no_representative():
    decisions, result = decide(
        row("A", 300.0),
        row("B", 301.003355, scale=0.15, shift_sec=4.4),
        row("C", 302.006710, scale=0.15 * 0.15, shift_sec=8.8),
    )

    assert decisions["A"][:2] == (True, "representative")
    assert decisions["B"][:3] == (False, "derived_from_representative", "A")
    assert decisions["C"][:3] == (False, "derived_representative_undetermined", None)
    assert outcome(result, "13C2_M+2") == set()
    assert result.review_rows[0]["review_kind"] == "derived_representative_undetermined"
    assert result.review_rows[0]["related_feature_ids"] == "A"


def test_protonated_row_with_sodium_adduct_and_isotopes_is_confirmed_and_kept():
    decisions, result = decide(
        row("MH", 300.0),
        row("MH_13C", 301.003355, scale=0.15),
        row("Na", 321.981944, scale=0.5),
        row("Na_13C", 322.985299, scale=0.075),
    )

    assert decisions["MH"] == (True, "representative", None, (), CONFIRMED_MH)
    assert decisions["MH_13C"][:4] == (
        False,
        "derived_from_representative",
        "MH",
        ("13C_M+1",),
    )
    assert decisions["Na"][:4] == (
        False,
        "derived_from_representative",
        "MH",
        ("[M+Na]+",),
    )
    assert decisions["Na_13C"][:4] == (
        False,
        "derived_through_group",
        "MH",
        ("13C_M+1", "[M+Na]+"),
    )
    assert result.review_rows == ()


@pytest.mark.parametrize(
    ("parent_mz", "isotope_mz"),
    [
        (321.981944, 322.985299),
        (700.0, 700.501678),
    ],
)
def test_parent_without_adduct_evidence_stays_unconfirmed_without_review(
    parent_mz, isotope_mz
):
    decisions, result = decide(row("P", parent_mz), row("I", isotope_mz, scale=0.15))

    assert decisions["P"] == (True, "representative", None, (), UNCONFIRMED)
    assert decisions["I"][0] is False
    assert result.review_rows == ()


def test_several_passing_mass_hypotheses_do_not_depend_on_rule_order():
    rows = (row("L", 900.0), row("H", 901.000195, scale=0.1))
    forward, _ = decide(*rows)
    backward, _ = decide(*rows, relations=tuple(reversed(RELATIONS)))

    assert forward == backward
    assert forward["H"][:4] == (
        False,
        "derived_from_representative",
        "L",
        ("13C_M+1", "15N_M+1"),
    )


def test_competing_representatives_do_not_rescue_a_supported_derivative():
    decisions, result = decide(
        row("A", 300.0),
        row("B", 279.021411),
        row("H", 301.003355, scale=0.15),
    )

    assert decisions["H"][:3] == (False, "derived_representative_undetermined", None)
    assert result.decisions[2].undetermined is True
    assert ("derived_representative_undetermined", "H") in review_kinds(result)
    assert decisions["A"][0] is decisions["B"][0] is True
    assert decisions["A"][4] == decisions["B"][4] == UNCONFIRMED
    assert all(r["used_for_collapse"] == "TRUE" for r in result.relation_rows)


def test_mg_ca_family_keeps_protonated_row_and_removes_unassigned_isotope():
    decisions, result = decide(
        row("MH", 261.127824),
        row("Mg", 343.118345, scale=0.43),
        row("Ca", 359.095894, scale=0.1),
        row("Mg_M2", 345.115896, scale=0.43 / 7.174),
    )
    assert decisions["MH"][0] is True
    assert decisions["MH"][4] == CONFIRMED_MH
    assert all(not decisions[f][0] for f in ("Mg", "Ca", "Mg_M2"))
    assert decisions["Mg_M2"][:3] == (False, "derived_through_group", "MH")
    assert result.decisions[3].undetermined is True


def sodium_family(*, protonated=False):
    neutral = 227.09060590
    mg_response = (0.5, 2.0, 0.5, 2.0, 0.5, 2.0)
    rows = [
        row("Na", neutral + 22.989220702091),
        row("MgFA", neutral + 68.982147388461, ratios=mg_response),
        row("MgAc", neutral + 82.997797452921, scale=0.8),
        row("DimerH", 2 * neutral + 1.007276452321, scale=0.3),
        row(
            "MgFA_M2",
            neutral + 68.982147388461 + 1.997551271,
            ratios=tuple(x * 0.1101 / 0.7899 for x in mg_response),
        ),
        row("MetalDimer", 2 * neutral + 44.958612334631, scale=0.4),
        row(
            "MetalDimer_M2",
            2 * neutral + 44.958612334631 + 1.997551271,
            scale=0.4 * 0.1101 / 0.7899,
        ),
        row("Na_13C", neutral + 22.989220702091 + 1.003355, scale=0.1),
        row("WeakComplex", neutral + 232.975742006891, scale=0.2),
        row("BiologicalCH2", neutral + 22.989220702091 + 14.015650, scale=0.6),
    ]
    if protonated:
        rows.append(row("MH", neutral + 1.007276452321))
    return rows


@pytest.mark.parametrize("protonated", [False, True])
def test_supported_ion_family_excludes_non_mh_without_requiring_a_protonated_row(
    protonated,
):
    decisions, result = decide(*sodium_family(protonated=protonated))
    for name in ("Na", "MgFA", "MgAc", "DimerH", "MetalDimer"):
        assert decisions[name][0] is False
        assert decisions[name][1] == "non_protonated_ion_family"
        assert decisions[name][2] == ("MH" if protonated else None)
    for name in ("Na_13C", "MgFA_M2", "MetalDimer_M2"):
        assert decisions[name][0] is False
        assert decisions[name][2] == ("MH" if protonated else None)
    assert decisions["WeakComplex"][0] is True
    assert decisions["BiologicalCH2"][0] is False
    if protonated:
        assert decisions["MH"][0] is True
    assert any(
        r["review_kind"] == "non_protonated_ion_family" for r in result.review_rows
    )


@pytest.mark.parametrize("missing", ["DimerH", "MgFA_M2", "MgAc"])
def test_mass_compatible_family_requires_independent_dimer_and_isotope_witnesses(
    missing,
):
    rows = [r for r in sodium_family() if r[0].feature_id != missing]
    decisions, _ = decide(*rows)
    assert decisions["Na"][0] is True
    assert all(d[1] != "non_protonated_ion_family" for d in decisions.values())


def test_a_family_member_does_not_confirm_its_previous_adduct_root():
    decisions, result = decide(row("Candidate", 212.123944602091), *sodium_family())

    assert relation_row_between(result, "Candidate", "Na", "[M+K]+")["outcome"] == (
        "collapse"
    )
    assert decisions["Na"][:3] == (False, "non_protonated_ion_family", None)
    assert decisions["Candidate"][0] is True
    assert decisions["Candidate"][4] == UNCONFIRMED


@pytest.mark.parametrize(
    ("carrier", "kept"),
    [
        ("MgFA", ("Na", "MgFA", "DimerH", "MetalDimer")),
        ("MetalDimer", ("MetalDimer",)),
    ],
)
def test_backfill_can_collapse_a_metal_isotope_but_not_support_a_family(carrier, kept):
    companion = carrier + "_M2"
    rows = [
        (
            feature,
            {
                sample: replace(cell, origin="detected" if direct else "backfilled")
                for (sample, cell), direct in zip(
                    cells.items(), TWO_DIRECT, strict=True
                )
            },
        )
        if feature.feature_id == companion
        else (feature, cells)
        for feature, cells in sodium_family()
    ]
    decisions, result = decide(*rows)

    assert all(decisions[name][0] for name in kept)
    assert decisions[companion][:3] == (False, "derived_from_representative", carrier)
    pair = relation_row_between(result, carrier, companion, "M+2_unassigned")
    assert pair["backfill_coeluting_samples"] == 4
    assert pair["outcome"] == "collapse"
    if carrier == "MetalDimer":
        assert decisions["Na"][:2] == (False, "non_protonated_ion_family")


@pytest.mark.parametrize("direct", [False, TWO_DIRECT])
def test_backfilled_dimer_cannot_establish_an_ion_family(direct):
    rows = [r for r in sodium_family() if r[0].feature_id != "DimerH"]
    rows.append(row("DimerH", 455.188488252321, scale=0.3, direct=direct))
    decisions, _ = decide(*rows)
    assert decisions["Na"][0] is True


def test_ion_family_does_not_use_transitive_coelution_to_delete_a_member():
    rows = [r for r in sodium_family() if r[0].feature_id != "MgAc"]
    rows = [r for r in rows if r[0].feature_id != "DimerH"]
    rows.append(row("DimerH", 455.188488252321, scale=0.3, shift_sec=8.8))
    rows.append(row("MgAc", 310.088403352921, scale=0.8, shift_sec=4.4))
    decisions, _ = decide(*rows)
    assert decisions["Na"][0] is True


@pytest.mark.parametrize(
    ("protonated", "independent_isotope"),
    [(False, False), (True, False), (True, True)],
)
def test_competing_protonated_family_is_not_mistaken_for_element_only_ambiguity(
    protonated, independent_isotope
):
    neutral_n = 227.09060590 + 22.989220702091 - 1.007276452321
    rows = [
        *sodium_family(protonated=protonated),
        row("N_Na", neutral_n + 22.989220702091),
        row("N_MgFA", neutral_n + 68.982147388461, scale=0.5),
        row("N_MgAc", neutral_n + 82.997797452921, scale=0.6),
        row("N_DimerH", 2 * neutral_n + 1.007276452321, scale=0.3),
        row(
            "N_MgFA_M2",
            neutral_n + 68.982147388461 + 1.997551271,
            scale=0.5 * 0.1101 / 0.7899,
        ),
    ]
    if independent_isotope:
        rows.append(row("OtherRoot", 250.079826602091 - 1.003355, scale=10.0))
    decisions, result = decide(*rows)
    assert decisions["Na"][0] is (not independent_isotope)
    if not independent_isotope:
        assert decisions["Na"][4] == UNCONFIRMED
        assert result.decisions[0].undetermined is True
        assert decisions["N_Na"][2] == "Na"
    review = next(
        r
        for r in result.review_rows
        if r["review_kind"] == "ion_family_form_undetermined"
        and r["feature_id"] == "Na"
    )
    assert review["detail"] == (
        "decision=drop" if independent_isotope else "decision=keep_candidate_mh"
    )
    assert all(d[2] is None or decisions[d[2]][0] for d in decisions.values())
    reversed_decisions, _ = decide(*reversed(rows))
    assert reversed_decisions == decisions


def test_family_never_assigns_a_removed_protonated_candidate_as_representative():
    decisions, _ = decide(
        *sodium_family(protonated=True),
        row("OtherRoot", 228.097882352321 - 1.003355, scale=10.0),
    )
    assert decisions["MH"][0] is False
    assert decisions["Na"][2] is None
    assert all(d[2] is None or decisions[d[2]][0] for d in decisions.values())


@pytest.mark.parametrize(
    ("isotope_direct", "calcium_shift", "qualified"),
    [
        (None, 0.0, False),
        (True, 0.0, True),
        (True, 8.8, False),
        (TWO_DIRECT, 0.0, False),
    ],
)
def test_parallel_metal_multimers_can_support_a_variable_adduct_ratio(
    isotope_direct, calcium_shift, qualified
):
    neutral = 267.09675390
    rows = [
        row("MH", neutral + 1.007276452321),
        row(
            "MgTrimer",
            3 * neutral + 22.976668084861,
            scale=0.3,
            shift_sec=calcium_shift / 2,
        ),
        row(
            "CaTrimer",
            3 * neutral + 38.954217250861,
            ratios=(0.1, 0.6, 0.1, 0.6, 0.1, 0.6),
            shift_sec=calcium_shift,
        ),
    ]
    if isotope_direct is not None:
        rows.append(
            row(
                "MgTrimer_M2",
                3 * neutral + 22.976668084861 + 1.997551271,
                scale=0.3 * 0.1101 / 0.7899,
                direct=isotope_direct,
            )
        )
    decisions, _ = decide(*rows)
    assert decisions["MH"][0] is True
    assert decisions["MgTrimer"][0] is (not qualified)
    assert decisions["CaTrimer"][2] == ("MH" if qualified else "MgTrimer")
    if qualified:
        assert decisions["MgTrimer_M2"][2] == "MH"


def test_competing_paths_without_a_coeluting_root_list_every_root():
    decisions, result = decide(
        row("A", 300.0),
        row("B", 279.021411),
        row("P", 301.003355, scale=0.15, shift_sec=4.4),
        row("H", 302.006710, scale=0.0225, shift_sec=8.8),
    )
    assert decisions["P"][:3] == (False, "derived_representative_undetermined", None)
    assert decisions["H"][:3] == (False, "derived_representative_undetermined", None)
    assert {
        row["related_feature_ids"]
        for row in result.review_rows
        if row["review_kind"] == "derived_representative_undetermined"
    } == {"A;B"}


def only_in(scenario, samples):
    feature, cells = scenario
    return feature, {sample: cells[sample] for sample in samples}


def test_sparse_root_cannot_explain_the_whole_adduct_row():
    decisions, _ = decide(
        only_in(row("L", 300.0), SAMPLES[:3]),
        row("N", 321.981944, scale=0.5),
        only_in(row("H", 322.985299, scale=0.08), SAMPLES[:1] + SAMPLES[3:]),
    )

    assert decisions["N"][:3] == (True, "source_coverage_insufficient", None)
    assert decisions["H"][:3] == (False, "derived_from_representative", "N")


def without_apex(scenario, samples):
    feature, cells = scenario
    return feature, {
        sample: replace(cell, apex_rt_min=None) if sample in samples else cell
        for sample, cell in cells.items()
    }


def relation_row(result, relation):
    (found,) = (row for row in result.relation_rows if row["relation"] == relation)
    return found


def test_backfilled_apices_complete_direct_coelution():
    decisions, result = decide(
        row("L", 300.0), row("H", 321.981944, scale=0.5, direct=TWO_DIRECT)
    )

    assert decisions["H"][:3] == (False, "derived_from_representative", "L")
    found = relation_row(result, "[M+Na]+")
    assert found["outcome"] == "collapse"
    assert found["both_direct_samples"] == 2
    assert found["support_samples"] == found["ratio_samples"] == 6
    assert found["backfill_coeluting_samples"] == 4
    assert review_kinds(result) == []


def test_backfilled_ratios_must_stay_stable():
    unstable = row(
        "H",
        301.003355,
        ratios=(0.05, 0.05, 0.2, 0.2, 0.2, 0.05),
        direct=TWO_DIRECT,
    )
    decisions, result = decide(row("L", 300.0), unstable)

    assert decisions["H"][0] is True
    assert outcome(result, "13C_M+1") == {"ratio_unstable"}


def test_backfilled_isotope_ratio_obeys_the_abundance_ceiling():
    exceeded = row(
        "H",
        301.003355,
        ratios=(0.15, 0.15, 0.15, 0.15, 0.5, 0.15),
        direct=TWO_DIRECT,
    )
    decisions, result = decide(row("L", 300.0), exceeded)

    assert decisions["H"][0] is True
    assert outcome(result, "13C_M+1") == {"isotope_abundance_exceeded"}


@pytest.mark.parametrize(
    ("relation", "heavy_mz", "ratios"),
    [
        ("13C_M+1", 301.003355, (0.05, 0.05, 0.05, 0.2, 0.2, 0.2)),
        ("13C_M+1", 301.003355, (0.15, 0.15, 0.15, 0.5, 0.5, 0.5)),
    ],
)
def test_backfill_never_overrides_sufficient_direct_evidence(
    relation, heavy_mz, ratios
):
    three_direct = (True, True, True, False, False, False)
    decisions, result = decide(
        row("L", 300.0), row("H", heavy_mz, ratios=ratios, direct=three_direct)
    )

    assert decisions["H"][:3] == (False, "derived_from_representative", "L")
    found = relation_row(result, relation)
    assert found["outcome"] == "collapse"
    assert found["support_samples"] == found["ratio_samples"] == 3
    assert found["backfill_coeluting_samples"] == 0


def test_backfill_alone_never_establishes_coelution():
    only_backfill = row("H", 321.981944, scale=0.5, direct=False)
    decisions, result = decide(row("L", 300.0), only_backfill)

    assert decisions["H"][0] is True
    found = relation_row(result, "[M+Na]+")
    assert found["outcome"] == "coelution_insufficient"
    assert found["support_samples"] == found["backfill_coeluting_samples"] == 6
    assert review_kinds(result) == []


def test_backfilled_cells_without_an_apex_do_not_count():
    mixed = without_apex(
        row("H", 321.981944, scale=0.5, direct=TWO_DIRECT), SAMPLES[2:]
    )
    decisions, result = decide(row("L", 300.0), mixed)

    assert decisions["H"][0] is True
    found = relation_row(result, "[M+Na]+")
    assert found["outcome"] == "coelution_insufficient"
    assert found["support_samples"] == 2
    assert found["backfill_apex_unavailable_samples"] == 4


def test_coelution_needs_most_shared_direct_samples():
    samples = SAMPLES[:5]
    decisions, result = decide(
        row("L", 300.0, samples=samples),
        row(
            "H",
            321.981944,
            scale=0.5,
            samples=samples,
            shifts=(1.0, 1.0, 1.0, 10.0, 10.0),
        ),
    )

    assert decisions["H"][0] is True
    assert outcome(result, "[M+Na]+") == {"coelution_insufficient"}


def test_unstable_isotope_ratio_is_reviewed_and_a_coeluting_methylene_is_removed():
    unstable = row("U", 301.003355, ratios=(0.05, 0.2, 0.05, 0.2, 0.05, 0.2))
    methylated = row("M", 314.01565, scale=0.5)
    decisions, result = decide(row("L", 300.0), unstable, methylated)

    assert decisions["U"][0] is True
    assert decisions["M"][:4] == (False, "derived_from_representative", "L", ("+CH2",))
    assert sorted(review_kinds(result)) == [("unstable_ratio", "U")]


@pytest.mark.parametrize(
    ("heavy_mz", "relation", "removed"),
    [
        (321.981944, "[M+Na]+", True),
        (2 * 300.0 - 1.00727647, "[2M+H]+", True),
        (382.003073617830, "+NaCH3COO", True),
        (301.003355, "13C_M+1", False),
    ],
)
def test_only_isotopes_need_a_stable_cross_sample_ratio(heavy_mz, relation, removed):
    varying = row("H", heavy_mz, ratios=(0.05, 0.2, 0.05, 0.2, 0.05, 0.2))
    decisions, result = decide(row("L", 300.0), varying)

    assert decisions["H"][0] is not removed
    assert outcome(result, relation) == {"collapse" if removed else "ratio_unstable"}


def variable_adduct_family(
    *, potassium_direct=True, potassium_shift=0.0, magnesium_shift=0.0
):
    return (
        row("ratio_MH", 600.0, base_rt=80.0),
        row("ratio_Na", 621.981944, scale=0.5, base_rt=80.0),
        row(
            "ratio_K",
            637.955882,
            scale=0.25,
            base_rt=80.0,
            direct=potassium_direct,
            shift_sec=potassium_shift,
        ),
        row(
            "ratio_Mg",
            681.990521,
            ratios=(0.5, 2.0, 0.5, 2.0, 0.5, 2.0),
            base_rt=80.0,
            shift_sec=magnesium_shift,
        ),
        row(
            "ratio_Mg_M2",
            683.988072,
            ratios=tuple(x * 0.1101 / 0.7899 for x in (0.5, 2.0) * 3),
            base_rt=80.0,
        ),
    )


def test_representative_much_weaker_than_removed_member_is_reviewed():
    decisions, result = decide(row("L", 300.0), row("Na", 321.981944, scale=20.0))

    assert decisions["Na"][0] is False
    assert review_kinds(result) == [("representative_weaker_than_member", "L")]


@pytest.mark.parametrize("scale", [0.5, 2.0])
def test_unknown_recurring_difference_without_peak_data_only_reports_the_pair(scale):
    rows = [
        member
        for index, base_rt in enumerate((10.0, 20.0, 30.0))
        for member in (
            row(f"L{index}", 300.0 + 50 * index, base_rt=base_rt),
            row(f"H{index}", 310.0 + 50 * index, base_rt=base_rt, scale=scale),
        )
    ]
    decisions, result = decide(*rows)
    assert all(d[0] and d[2] is None for d in decisions.values())
    assert {
        (r["feature_id"], r["related_feature_ids"], r["relation"])
        for r in result.review_rows
    } == {(f"L{i}", f"H{i}", "delta_mz=10.0000") for i in range(3)}


def _measured_group(rows, fragments=(), *, chemical_families=False):
    features, cells = zip(*rows, strict=True)
    for group in cells:
        _isotope_trace(group)
    result = collapse_same_compound(
        features,
        cells,
        batches=(ResponseBatch(SAMPLES),),
        fragments=fragments,
        chemical_families=chemical_families,
    )
    roots = {
        feature.feature_id: (
            features[d.representative].feature_id
            if d.representative is not None
            else None
        )
        for feature, d in zip(features, result.decisions, strict=True)
    }
    return roots, result


def test_family_uses_metal_isotope_spacing_and_abundance_together():
    rows = [row("light", 265.022026), row("heavy", 267.017455, scale=0.38)]
    assert _measured_group(rows)[0]["heavy"] is None
    assert _measured_group(rows, chemical_families=True)[0]["heavy"] == "light"
    wrong = [rows[0], row("other", 267.02001, scale=0.38)]
    assert _measured_group(wrong, chemical_families=True)[0]["other"] is None


def test_sodium_salt_loss_and_sugar_loss_must_share_a_spectrum():
    from xic_extractor.matrix_curation.fragment_groups import FragmentWitness

    rows = [row("dimer", 551.1357)]

    def identify(*spectra):
        hits = [
            FragmentWitness(s, n, 551.1357, 0, (), peaks)
            for s in SAMPLES
            for n, peaks in enumerate(spectra)
        ]
        return _measured_group(rows, hits, chemical_families=True)[1].assignments

    assert not identify((287.0626,), (435.0871,))
    assert not identify((435.0871, 171.0153))
    salt = identify((287.0626, 435.0871))
    assert salt and salt[0].label == "[2M-2H+3Na]+"
    assert salt[0].core == "dT"


def test_balanced_oligomers_need_fragment_series_and_common_elution():
    from xic_extractor.matrix_curation.fragment_groups import FragmentWitness

    rows = [row("dimer", 541.1083), row("trimer", 827.1654, scale=0.2)]

    def spectra(products):
        return [
            FragmentWitness(s, number, rows[i][0].matrix_mz, i, (), peaks)
            for s in SAMPLES
            for i, number, peaks in (
                (0, 1, (425.0604, 309.0129)),
                (1, 2, products),
            )
        ]

    hits = spectra((711.1143, 585.0714, 469.0241, 352.9767))
    assert _measured_group(rows, hits, chemical_families=True)[0]["trimer"] == "dimer"
    weak = spectra((711.1143,))
    assert _measured_group(rows, weak, chemical_families=True)[0]["trimer"] is None
    rows[1] = row("trimer", 827.1654, scale=0.2, shift_sec=8)
    assert _measured_group(rows, hits, chemical_families=True)[0]["trimer"] is None


def test_carbon_envelope_needs_a_measured_parent_and_plausible_carbon_count():
    from xic_extractor.matrix_curation.fragment_groups import FragmentWitness

    spectra = [
        FragmentWitness(s, 1, 827.1654, 1, (), (711.1143, 585.0714, 469.0241, 352.9767))
        for s in SAMPLES
    ]

    def outcomes(abundance, scans):
        rows = [
            row("competing", 826.1667, scale=3.5 * abundance),
            row("trimer", 827.1654),
            row("isotope", 828.1667, scale=abundance),
        ]
        return _measured_group(rows, scans, chemical_families=True)[0]["isotope"]

    assert outcomes(0.35, spectra) == "trimer"
    assert outcomes(0.35, ()) == "competing"
    assert outcomes(0.1, spectra) is None


def test_unknown_product_requires_repeated_delta_and_two_paths_in_same_injection():
    from xic_extractor.matrix_curation.fragment_groups import FragmentWitness

    rows = [
        row("light", 300.1604),
        row("heavy", 344.1677, scale=0.02),
        row("first", 255.1280, base_rt=20.0),
        row("second", 299.1353, base_rt=20.0),
        row("third", 233.0360, base_rt=30.0),
        row("fourth", 277.0433, base_rt=30.0),
        row("first_protonated", 233.146056, base_rt=20.0),
        row("third_protonated", 211.054056, base_rt=30.0),
    ]

    def spectra(*heavy):
        return [
            FragmentWitness(s, n, rows[i][0].matrix_mz, i, (), peaks)
            for s in SAMPLES
            for n, peaks in enumerate(((184.1131,), *heavy))
            for i in [int(n > 0)]
        ]

    together = spectra((228.1202, 184.1129))
    assert _measured_group(rows, together)[0]["heavy"] is None
    roots, result = _measured_group(rows, together, chemical_families=True)
    assert roots["heavy"] == "light"
    assert result.decisions[1].reason == "shared_fragment_core"
    assert roots["second"] is None
    assert (
        _measured_group(rows[:2], together, chemical_families=True)[0]["heavy"] is None
    )
    for weak in (spectra((228.1202,), (184.1129,)), spectra((228.13, 184.1129))):
        assert _measured_group(rows, weak, chemical_families=True)[0]["heavy"] is None


def test_sequential_losses_allow_width_variation_only_with_full_support():
    from xic_extractor.matrix_curation.fragment_groups import FragmentWitness

    def model(width, paired):
        rows = [
            row("intermediate", 433.1327, scale=0.1),
            row("parent", 565.1750),
            row("other1", 461.1100, base_rt=20.0),
            row("other2", 509.1700, base_rt=30.0),
        ]
        features, cells = zip(*rows, strict=True)
        for group in cells:
            _isotope_trace(group)
        for s, c in cells[0].items():
            times, _ = c.peak
            signal = tuple(c.value * max(0, width - abs(i)) for i in range(-5, 6))
            cells[0][s] = replace(c, peak=(times, signal))
        fragments = [
            FragmentWitness(s, i, f.matrix_mz, i, (), products)
            for s in SAMPLES
            for i, f in enumerate(features)
            for products in [
                (433.1327, 301.0904) if i == 1 else (f.matrix_mz - 132.0423,)
            ]
            if i != 1 or s in SAMPLES[:paired]
        ]
        return collapse_same_compound(
            features,
            cells,
            batches=(ResponseBatch(SAMPLES),),
            chemical_families=True,
            fragments=fragments,
        )

    result = model(3, 6)
    assert result.decisions[0].representative == 1
    assert result.decisions[0].reason == "shared_fragment_core"
    assert model(3, 5).decisions[0].keep
    assert model(2, 6).decisions[0].keep


def test_metal_exchange_prediction_cannot_displace_the_measured_carriers():
    rows = [
        row("Mg", 231.0717),
        row("Ni", 265.0220, scale=0.2),
        row("Ni60", 267.01745, scale=0.077),
        row("Zn", 271.0158, scale=0.4),
        row("Zn66", 273.0127, scale=0.226),
    ]
    roots, result = _measured_group(rows, chemical_families=True)
    assert result.assignments and result.assignments[0].anchors == (1, 3)
    assert roots["Mg"] == roots["Ni"] == "Zn"
    assert roots["Zn"] is None
    assert _measured_group(rows[:3], chemical_families=True)[0]["Mg"] is None


def _fragment_run(rows, spectra, *, purity=0.95, samples=SAMPLES, parent=487.19377):
    features, cells = zip(*rows, strict=True)
    witnesses = []
    for index, s in enumerate(samples):
        rt = 10 + index * 0.5
        survey = MS1Scan(
            1, rt, np.array([parent, parent + 0.3]), np.array([purity, 1 - purity])
        )
        events = []
        for number, products in enumerate(spectra, 2):
            scan = Ms2Scan(
                number,
                rt,
                parent,
                np.array(products),
                np.ones(len(products)),
                1,
                Ms2PrecursorMetadata(isolation_width_da=1.6, master_scan_number=1),
            )
            events.append(Ms2ScanEvent(scan, None, number))
        raw = list(fragment_events([survey], events))
        witnesses.extend(match_sample(features, cells, s, raw))
    return _measured_group(rows, witnesses)


def test_raw_precursor_without_matrix_row_selects_a_real_quantified_product():
    rows = [row("low", 371.1564, scale=3), row("high", 469.1935)]
    for order in [rows, rows[::-1]]:
        roots, result = _fragment_run(order, [[371.1564, 469.1935]])
        assert roots == {"low": None, "high": "low"}
        (link,) = result.fragments
        assert link.precursor is None and link.hits == 6
        assert link.scans[0] == ("s1", 2)


def test_fragment_group_requires_purity_independent_injections_and_same_scan():
    rows = [row("low", 371.1564), row("high", 469.1935)]
    both = [371.1564, 469.1935]
    for spectra, options in [
        ([both], {"purity": 0.79}),
        ([both] * 4, {"samples": SAMPLES[:2]}),
        ([[371.1564], [469.1935]], {}),
    ]:
        roots, _ = _fragment_run(rows, spectra, **options)
        assert all(x is None for x in roots.values())


def test_different_scans_cannot_bridge_two_product_groups():
    rows = [row("A", 311.123), row("B", 371.1564, scale=3), row("C", 469.1935)]
    roots, _ = _fragment_run(rows, [[311.123, 371.1564], [371.1564, 469.1935]])
    assert sum(x is not None for x in roots.values()) == 1
    roots, _ = _fragment_run(rows, [[311.123, 371.1564, 469.1935]])
    assert roots == {"A": "B", "B": None, "C": "B"}


def test_measured_parent_precedes_stronger_products_without_filling_missing_cells():
    rows = [
        row("A", 371.1564, scale=4),
        row("B", 469.1935, scale=3),
        row("parent", 487.19377),
    ]
    roots, _ = _fragment_run(rows, [[371.1564, 469.1935]])
    assert roots == {"A": "parent", "B": "parent", "parent": None}
    del rows[2][1][SAMPLES[-1]]
    roots, _ = _fragment_run(rows, [[371.1564, 469.1935]])
    assert all(x is None for x in roots.values())


def _repeats():
    return [
        row(f"{prefix}{i}", mz + i * 50, base_rt=10 + 10 * i, scale=scale)
        for i in range(3)
        for prefix, mz, scale in [("L", 300, 1), ("H", 310, 2)]
    ]


def test_recurrent_group_prefers_central_support_without_chaining():
    rows = _repeats() + [row("C", 320, scale=4)]
    for order in [rows, rows[::-1]]:
        roots, result = _measured_group(order)
        assert roots["L0"] == roots["C"] == "H0"
        assert roots["H0"] is None
        assert sum(d.member_count for d in result.decisions) == 4
        assert sum(r["used_for_collapse"] == "TRUE" for r in result.relation_rows) == 4
        assert all(d.undetermined for d in result.decisions if not d.keep)


def test_evidence_cannot_be_carried_across_an_unmeasured_chain():
    rows = _repeats() + [row("C", 320, scale=4), row("D", 330, scale=0.5)]
    roots, _ = _measured_group(rows)
    assert sum(roots[k] is None for k in ("L0", "H0", "C", "D")) == 2
    assert roots["L0"] != "C" and roots["D"] != "H0"


@pytest.mark.parametrize("gap", [116.047344, 132.042259])
def test_supported_sugar_loss_precedes_an_intense_recurrent_neighbor(gap):
    rows = _repeats() + [row("parent", 300 + gap, scale=0.5)]
    roots, result = _measured_group(rows)
    assert roots["L0"] == "parent"
    assert roots["parent"] is roots["H0"] is None
    assert any(
        r["relation_kind"] == "sugar_loss" and r["used_for_collapse"] == "TRUE"
        for r in result.relation_rows
    )


def test_recurrent_representative_cannot_discard_a_direct_study_measurement():
    rows = _repeats()
    del rows[1][1][SAMPLES[-1]]
    roots, _ = _measured_group(rows)
    assert roots["H0"] == "L0"
    assert roots["L0"] is None


def test_recurrent_group_reassigns_the_existing_isotope_and_its_witness():
    rows = _repeats() + [row("isotope", 301.003355, scale=0.10)]
    rows[0][1].pop(SAMPLES[-1])
    roots, result = _measured_group(rows)
    assert roots["isotope"] == roots["L0"] == "H0"
    assert result.decisions[-1].via == (0,)
    assert result.decisions[1].member_count == 2


def test_repeated_mass_does_not_override_diverging_ratios():
    rows = _repeats()
    rows[0] = row("L0", 300, ratios=(1, 1, 1, 3, 3, 3))
    roots, _ = _measured_group(rows)
    assert roots["H0"] is roots["L0"] is None
    assert roots["L1"] == "H1"


def test_common_anchor_does_not_bridge_separate_member_apices():
    rows = _repeats() + [row("other", 320, scale=0.5)]
    features, cells = zip(*rows, strict=True)
    for group in cells:
        _isotope_trace(group, 1)
    for member, shift in [(0, -4), (-1, 4)]:
        for s, c in cells[member].items():
            cells[member][s] = replace(c, apex_rt_min=c.apex_rt_min + shift / 60)
    result = collapse_same_compound(features, cells, batches=(ResponseBatch(SAMPLES),))
    assert sum(result.decisions[i].keep for i in (0, 1, -1)) == 2


def test_partial_source_evidence_does_not_remove_an_independent_signal():
    decisions, result = decide(
        row("A", 471.173598, samples=SAMPLES[:3]),
        only_in(row("B", 490.215840), SAMPLES[1:4]),
        row("X", 488.200279),
        row("C", 505.226865, scale=0.75),
        row("isotope", 489.203634, scale=0.15),
    )
    assert decisions["X"][:3] == (True, "source_coverage_insufficient", None)
    assert decisions["C"][2] == decisions["isotope"][2] == "X"
    review = next(r for r in result.review_rows if r["feature_id"] == "X")
    assert review["related_feature_ids"] == "A;B"
    assert "covered=4" in review["detail"] and "direct=6" in review["detail"]
    assert all(
        r["used_for_collapse"] == "FALSE"
        for r in result.relation_rows
        if r["heavy_feature_id"] == "X" or r["relation"] == "H2_loss"
    )


def test_disjoint_candidates_cover_the_member_without_a_unique_representative():
    decisions, _ = decide(
        row("A", 471.173598, samples=SAMPLES[:3]),
        only_in(row("B", 490.215840), SAMPLES[3:]),
        row("X", 488.200279),
    )
    assert decisions["X"][:3] == (False, "derived_representative_undetermined", None)


def test_backfill_covers_only_the_same_sample_and_matching_apex():
    parent = row(
        "A",
        300.0,
        direct=(True, True, True, False, False, False),
        shifts=(0, 0, 0, 0, 0, 12),
    )
    member = row("B", 321.981944)
    assert decide(parent, member)[0]["B"][2] == "A"
    assert decide(without_apex(parent, SAMPLES[4:]), member)[0]["B"][0]


@pytest.mark.parametrize("dimer_direct", [True, TWO_DIRECT])
def test_joint_monomer_and_dimer_identify_a_competing_source(dimer_direct):
    decisions, result = decide(
        row("MH", 252.10888),
        row("possible_parent", 254.12453),
        row("MgAc", 334.09940),
        row("MgDimer", 525.17988, direct=dimer_direct),
    )
    if dimer_direct is True:
        assert decisions["MH"][0] and decisions["MH"][4] == CONFIRMED_MH
        assert decisions["MgAc"][2] == decisions["MgDimer"][2] == "MH"
        assert ("competing_neutral_source", "MH") in review_kinds(result)
        assert relation_row(result, "H2_loss")["used_for_collapse"] == "FALSE"
    else:
        assert not decisions["MH"][0]


@pytest.mark.parametrize(
    "second_ratio,removed", [(0.15, True), (0.03, False), (0.6, False)]
)
def test_isotope_support_can_span_alternate_carriers_without_assigning_either(
    second_ratio, removed
):
    decisions, result = decide(
        only_in(row("first", 326.13496), SAMPLES[:3]),
        row("second", 326.13492, shifts=(20, 20, 20, 0, 0, 0)),
        row("isotope", 327.13835, ratios=(0.15,) * 3 + (second_ratio,) * 3),
    )
    assert decisions["first"][0] and decisions["second"][0]
    assert decisions["isotope"][0] is not removed
    assert decisions["isotope"][2] is None
    assert all(
        r["used_for_collapse"] == ("TRUE" if removed else "FALSE")
        for r in result.relation_rows
    )


def test_two_protonated_adduct_assignments_do_not_compose():
    decisions, _ = decide(row("A", 300), row("Na", 321.981944), row("B", 339.008493))
    assert decisions["Na"][2] == "A"
    assert decisions["B"][:3] == (True, "source_form_conflict", None)


def _scenario():
    """Several groups, kept apart in RT so they never co-elute."""
    return (
        (
            row("A", 300.0),
            row("B", 301.003355, scale=0.15, shift_sec=4.4),
            row("C", 302.006710, scale=0.0225, shift_sec=8.8),
            row("MH", 400.0, base_rt=20.0),
            row("MH_13C", 401.003355, scale=0.15, base_rt=20.0),
            row("Na", 421.981944, scale=0.5, base_rt=20.0),
            row("Na_13C", 422.985299, scale=0.075, base_rt=20.0),
            row("X", 900.0, base_rt=30.0),
            row("Y", 901.000195, scale=0.1, base_rt=30.0),
            row("Z", 500.0, base_rt=40.0),
            row("root1", 600.0, base_rt=50.0),
            row("root2", 579.021411, base_rt=50.0),
            row("artifact", 601.003355, scale=0.15, base_rt=50.0),
            row("Mg", 343.118794, base_rt=60.0),
            row("M2", 345.116345, scale=1 / 7.174, base_rt=60.0),
        )
        + tuple(
            (
                FeatureIdentity(
                    "family_" + feature.feature_id,
                    feature.matrix_mz,
                    feature.matrix_rt,
                ),
                cells,
            )
            for feature, cells in sodium_family()
        )
        + variable_adduct_family()
    )


@pytest.mark.parametrize("seed", range(4))
def test_decisions_follow_bound_rows_not_their_order_or_ids(seed):
    import random

    rows = list(_scenario())
    expected, _ = decide(*rows)
    random.Random(seed).shuffle(rows)
    shuffled, _ = decide(*rows)
    assert shuffled == expected

    renamed = {
        feature.feature_id: f"F{999 - index:03d}"
        for index, (feature, _) in enumerate(rows)
    }
    back = {value: key for key, value in renamed.items()}
    relabeled, _ = decide(
        *(
            (
                FeatureIdentity(
                    renamed[feature.feature_id],
                    feature.matrix_mz,
                    feature.matrix_rt,
                ),
                cells,
            )
            for feature, cells in rows
        )
    )
    assert {
        back[fid]: (*value[:2], back.get(value[2]), *value[3:])
        for fid, value in relabeled.items()
    } == expected


def test_istd_window_centres_on_measured_rt_else_range_or_expected():
    assert mz_rt_window(
        label="d3", mz=245.0, rt_min=11.0, rt_max=13.0, expected_rt_min=12.0
    ) == MzRtWindow("d3", 245.0, 11.0, 13.0)
    assert mz_rt_window(
        label="d3", mz=245.0, rt_min=12.0, rt_max=12.0, expected_rt_min=12.0
    ) == MzRtWindow("d3", 245.0, 11.25, 12.75)
    assert (
        mz_rt_window(
            label="x", mz=245.0, rt_min=None, rt_max=None, expected_rt_min=None
        )
        is None
    )

    target = {
        "label": "d3",
        "mz": 245.0,
        "rt_min": 12.0,
        "rt_max": 12.0,
        "expected_rt_min": 12.0,
    }
    snapshot = json.dumps(
        {
            "definitions": [
                {"target_label": "d3", "target": {**target, "is_istd": True}},
                {
                    "target_label": "analyte",
                    "target": {**target, "label": "analyte", "is_istd": False},
                },
            ]
        }
    )
    assert windows_from_target_snapshot(snapshot) == (
        MzRtWindow("d3", 245.0, 11.25, 12.75),
    )
    measured = json.dumps([["d3", "S1", 12.9, 0.0], ["d3", "S2", 13.1, 0.0]])
    assert windows_from_target_snapshot(snapshot, measured) == (
        MzRtWindow("d3", 245.0, 12.25, 13.75),
    )
    assert windows_from_target_snapshot(None) == ()


STUDY = ("S1", "S2", "S3")


def _curation_folder(folder: Path, *, with_cells: bool = True) -> Path:
    """A Matrix whose protonated row fails group presence; its adduct passes."""
    folder.mkdir(parents=True)
    rows = (
        ("F000001", 300.0, 10.0, ("", "", "5")),
        ("F000002", 321.981944, 10.0, ("2", "4", "6")),
        ("F000003", 500.0, 20.0, ("1", "1", "1")),
        ("F000004", 300.0, 15.0, ("", "", "")),
    )
    matrix = []
    for _, mz, rt, values in rows:
        sample_values = dict(zip(STUDY, values, strict=True))
        matrix.append(
            {"Mz": public_matrix_mz_text(repr(mz)), "RT": str(rt), **sample_values}
        )
    path = folder / "alignment_matrix.tsv"
    write_tsv(path, matrix, ("Mz", "RT", *STUDY))
    write_matrix_identity_metadata(
        path, [(feature_id, mz) for feature_id, mz, _, _ in rows]
    )
    if with_cells:
        write_cell_evidence(
            folder,
            {
                "F000001": row("F000001", 300.0, samples=STUDY)[1],
                "F000002": row("F000002", 321.981944, scale=0.5, samples=STUDY)[1],
                "F000003": row("F000003", 500.0, base_rt=20.0, samples=STUDY)[1],
                "F000004": {},
            },
        )
    return folder


def _samples(path: Path, samples=STUDY) -> Path:
    write_tsv(
        path,
        [
            {
                "schema_version": "sample_metadata",
                "sample_name": sample,
                "raw_stem": sample,
                "sample_role": "sample",
                "group": "Tissue",
                "excluded": "FALSE",
                "exclusion_reason": "",
            }
            for sample in samples
        ],
        SAMPLE_METADATA_COLUMNS,
    )
    return path


def _export(tmp_path, name, steps, istd=None, *, nucleoside_list=None):
    from xic_extractor.matrix_curation.export import prepare_matrix_curation
    from xic_extractor.matrix_curation.source import locate_curation_source

    source = locate_curation_source(tmp_path / "alignment")
    output = tmp_path / name
    summary = prepare_matrix_curation(
        source=source,
        sample_metadata=load_sample_metadata(tmp_path / "samples.tsv"),
        sample_source="samples.tsv",
        steps=steps,
        istd_windows=istd,
        nucleoside_list=nucleoside_list,
        istd_source="fixture" if istd else "",
    ).write_to(output)
    _, decisions, _ = read_tsv_with_header_snapshot(output / "feature_decisions.tsv")
    return (
        output,
        {row["feature_id"]: row for row in decisions},
        json.loads(summary.read_text(encoding="utf-8")),
    )


def test_family_publishes_original_areas_and_flags_missing_representative(
    tmp_path, monkeypatch
):
    _curation_folder(tmp_path / "alignment")
    _samples(tmp_path / "samples.tsv")
    monkeypatch.setattr(
        "xic_extractor.matrix_curation.export.read_fragment_witnesses", lambda *args: ()
    )
    path, decisions, _ = _export(
        tmp_path, "family", {"same_compound": {"preset": "family"}}
    )
    assert decisions["F000002"]["decision"] == "drop"
    saved = read_published_curation(path)
    _, main, _ = read_tsv_with_header_snapshot(saved.matrix_path)
    assert [main[0][s] for s in STUDY] == ["", "", "5"]
    _, members, _ = read_tsv_with_header_snapshot(path / "ion_members.tsv")
    assert len(members) == 4
    assert members[1]["family_id"] == "F000001"
    assert members[1]["family_published"] == "TRUE"
    assert [members[1]["area:" + s] for s in STUDY] == ["2", "4", "6"]
    _, gaps, _ = read_tsv_with_header_snapshot(path / "family_gaps.tsv")
    assert [(g["sample"], g["area"], g["origin"]) for g in gaps] == [
        ("S1", "2", "detected"),
        ("S2", "4", "detected"),
    ]
    legacy, _, _ = _export(tmp_path, "raw", {"same_compound": {"preset": "raw"}})
    assert not (legacy / "ion_members.tsv").exists()


@pytest.mark.parametrize("protect_member", [False, True])
def test_a_row_that_absorbed_a_listed_nucleoside_leaves_with_it(
    tmp_path, protect_member
):
    source = _curation_folder(tmp_path / "alignment")
    _samples(tmp_path / "samples.tsv")
    listing = tmp_path / "windows.tsv"
    listing.write_text(
        "label\tmz\texpected_rt_min\nfolded\t321.981944\t10\n", encoding="utf-8"
    )
    protection = (MzRtWindow("standard", 321.981944, 9, 11),) if protect_member else ()
    output, decisions, summary = _export(
        tmp_path,
        "linked",
        {"same_compound": {}, "known_nucleosides": {}},
        protection,
        nucleoside_list=listing,
    )

    root, member = decisions["F000001"], decisions["F000002"]
    assert member["same_compound_representative_feature_id"] == "F000001"
    assert member["same_compound_decision"] == "drop"
    original_header, original, _ = read_tsv_with_header_snapshot(
        source / "alignment_matrix.tsv"
    )
    header, kept, _ = read_tsv_with_header_snapshot(output / "analysis_matrix.tsv")
    assert header == original_header
    assert kept == (original if protect_member else original[2:])
    _, review, _ = read_tsv_with_header_snapshot(output / "same_compound_review.tsv")
    groups = [
        (row["review_kind"], row["feature_id"], row["related_feature_ids"])
        for row in review
    ]
    removed = read_published_curation(output).removed
    assert summary["steps"][0]["empty_group_count"] == int(not protect_member)
    if protect_member:
        assert root["decision"] == "keep"
        assert root["known_nucleosides_label"] == ""
        assert member["decision_reason"] == "istd_protected"
        assert member["known_nucleosides_reason"] == "window_match"
        assert member["known_nucleosides_label"] == "folded"
        assert groups == []
        assert removed == {}
    else:
        assert root["decision_reason"] == "dropped_by:known_nucleosides"
        assert root["known_nucleosides_label"] == "folded"
        assert root["known_nucleosides_reason"] == "member_window_match"
        assert member["decision_reason"] == "dropped_by:same_compound"
        assert member["known_nucleosides_decision"] == "not_evaluated"
        assert groups == [("group_removed_by_feature_filter", "F000001", "F000002")]
        assert removed["F000001"].reason == "命中核苷清單視窗：folded"
        assert removed["F000002"].kept is not None
        assert removed["F000002"].kept.feature_id == "F000001"


def test_nucleoside_removal_is_attributed_only_to_rows_entering_the_step(tmp_path):
    _curation_folder(tmp_path / "alignment")
    _samples(tmp_path / "samples.tsv")
    listing = tmp_path / "windows.tsv"
    listing.write_text(
        "label\tmz\texpected_rt_min\nroot\t300\t10\n"
        "derivative\t321.981944\t10\nprotected\t500\t20\n",
        encoding="utf-8",
    )
    protection = (MzRtWindow("standard", 500, 19, 21),)
    steps = {"group_presence": {"stable_min": 0.6}, "same_compound": {}}
    _, before, _ = _export(tmp_path, "off", steps, protection, nucleoside_list=listing)
    _, after, summary = _export(
        tmp_path,
        "on",
        steps | {"known_nucleosides": {}},
        protection,
        nucleoside_list=listing,
    )
    assert [row["decision"] for row in before.values()] == [
        row["decision"] for row in after.values()
    ]
    assert before["F000001"]["decision_reason"] == "dropped_by:group_presence"
    assert after["F000001"]["decision_reason"] == "dropped_by:known_nucleosides"
    assert after["F000001"]["group_presence_decision"] == "not_evaluated"
    assert after["F000002"]["decision_reason"] == "dropped_by:same_compound"
    assert after["F000002"]["same_compound_representative_feature_id"] == "F000001"
    assert after["F000002"]["known_nucleosides_decision"] == "not_evaluated"
    assert after["F000002"]["known_nucleosides_label"] == ""
    assert after["F000003"]["known_nucleosides_label"] == "protected"
    assert after["F000003"]["known_nucleosides_decision"] == "drop"
    assert after["F000003"]["decision_reason"] == "istd_protected"
    assert summary["inputs"]["nucleoside_list"] == str(listing)
    assert [
        (s["key"], s["input_feature_count"], s["removed_feature_count"])
        for s in summary["steps"]
    ] == [
        ("same_compound", 4, 1),
        ("known_nucleosides", 3, 1),
        ("group_presence", 2, 1),
    ]
    listing.write_text("label\tmz\texpected_rt_min\nroot\t300\t10\n", encoding="utf-8")
    _, alone, _ = _export(
        tmp_path, "alone", {"known_nucleosides": {}}, nucleoside_list=listing
    )
    assert alone["F000002"]["decision"] == "keep"


@pytest.mark.parametrize(
    "contrast",
    ["delay", "response", "area_only", "sparse", "shared", "qc", "batch", "outlier"],
)
def test_export_tests_independent_signal_before_assigning_isotopes(tmp_path, contrast):
    source = tmp_path / "alignment"
    source.mkdir()
    ratios = (
        (1, 1, 1, 10, 10, 10)
        if contrast in {"response", "area_only", "qc", "batch"}
        else (1,) * 6
    )
    if contrast == "outlier":
        ratios = (1, 1, 1, 1, 1, 100)
    shift_sec = 5 if contrast in {"delay", "sparse"} else 0
    features = (
        row("parent", 356.12042),
        row("loss", 338.109855, ratios=ratios, shift_sec=shift_sec),
        row(
            "isotope",
            339.11321,
            ratios=tuple(v * 0.1 for v in ratios),
            shift_sec=shift_sec,
        ),
        row(
            "second_loss",
            336.094205,
            ratios=ratios,
            shift_sec=shift_sec,
        ),
    )
    matrix = source / "alignment_matrix.tsv"
    write_tsv(
        matrix,
        [
            {
                "Mz": public_matrix_mz_text(repr(f.matrix_mz)),
                "RT": "10",
                **{s: str(c.value) for s, c in cells.items()},
            }
            for f, cells in features
        ],
        ("Mz", "RT", *SAMPLES),
    )
    write_matrix_identity_metadata(
        matrix, [(f.feature_id, f.matrix_mz) for f, _ in features]
    )
    metadata = _samples(tmp_path / "samples.tsv", SAMPLES)
    if contrast in {"qc", "batch"}:
        header, records, _ = read_tsv_with_header_snapshot(metadata)
        for r in records[3:]:
            r["sample_role" if contrast == "qc" else "batch_id"] = (
                "qc" if contrast == "qc" else "second"
            )
        write_tsv(metadata, records, header)
    curves = {}
    for feature, cells in features:
        curves[feature.feature_id] = {}
        for i, (sample, cell) in enumerate(cells.items()):
            if contrast == "sparse" and i == 5:
                continue
            apex = 10 + i * 0.5
            scale = cell.value
            if contrast == "area_only":
                scale = SAMPLE_SCALE[i] * (
                    0.1 if feature.feature_id == "isotope" else 1
                )
            shift = 2 if shift_sec and feature.feature_id != "parent" else 0
            curves[feature.feature_id][sample] = (
                [apex + j / 24 for j in range(-7, 8)],
                [scale * max(0, 3 - abs(j - shift)) for j in range(-7, 8)],
            )
    write_cell_evidence(source, {f.feature_id: c for f, c in features}, curves=curves)
    folder, decisions, _ = _export(tmp_path, "curated", {"same_compound": {}})
    retain = contrast in {"delay", "response"}
    assert decisions["loss"]["decision"] == ("keep" if retain else "drop")
    assert decisions["isotope"]["decision"] == "drop"
    assert decisions["isotope"]["same_compound_representative_feature_id"] == (
        "loss" if retain else "parent"
    )
    _, kept, _ = read_tsv_with_header_snapshot(folder / "analysis_matrix.tsv")
    assert decisions["second_loss"]["decision"] == "keep"
    assert len(kept) == 2 + int(retain)
    if retain:
        assert kept[1]["s6"] == str(features[1][1]["s6"].value)
        _, reviews, _ = read_tsv_with_header_snapshot(
            folder / "same_compound_review.tsv"
        )
        assert any(
            r["review_kind"] == "independent_signal" and r["feature_id"] == "loss"
            for r in reviews
        )


@pytest.mark.parametrize(
    ("other_mz", "other_ratios", "keep"),
    [
        (302.01565, (1,) * 6, True),
        (302.01565, (1, 1, 1, 20, 20, 20), False),
        (302.01565, (1, 1, 1, 400, 400, 400), False),
        (278.018056, (1,) * 6, False),
    ],
)
def test_contrast_must_survive_all_sources_in_the_same_injections(
    other_mz, other_ratios, keep
):
    features, cells = zip(
        row("member", 300, ratios=(1, 1, 1, 20, 20, 20)),
        row("source", 318.010565),
        row("other", other_mz, ratios=other_ratios),
        strict=True,
    )
    for group in cells:
        for key, c in group.items():
            times = tuple(c.apex_rt_min + i / 24 for i in range(-4, 5))
            y = tuple(c.value * (5 - abs(i)) for i in range(-4, 5))
            group[key] = replace(c, peak=(times, y))
    result = collapse_same_compound(features, cells, batches=(ResponseBatch(SAMPLES),))
    assert result.decisions[0].keep is keep


@pytest.mark.parametrize(
    ("direct_shift", "backfill_shift", "high_ratio", "qc_ratio", "expected_pairs"),
    [
        pytest.param(1, 2, 1, 1, 14, id="expanded-shapes-confirm-offset"),
        pytest.param(2, -2, 1, 1, 6, id="direct-offset-survives-opposite-backfills"),
        pytest.param(0, 2, 1, 1, 0, id="only-backfills-delayed"),
        pytest.param(0, 0, 1, 1, 0, id="only-backfill-areas-vary"),
        pytest.param(0, 0, 6, 2, 0, id="threefold-beyond-qc"),
        pytest.param(0, 0, 8, 2, 6, id="exactly-fourfold-beyond-qc"),
    ],
)
def test_export_separates_measured_shapes_from_direct_response(
    tmp_path, direct_shift, backfill_shift, high_ratio, qc_ratio, expected_pairs
):
    source = tmp_path / "alignment"
    source.mkdir()
    extra_count = 24 if direct_shift == 0 and backfill_shift else 8
    samples = (
        *SAMPLES,
        *(f"extra{i}" for i in range(extra_count)),
        "q1",
        "q2",
        "other",
    )
    metadata = _samples(tmp_path / "samples.tsv", samples)
    header, records, _ = read_tsv_with_header_snapshot(metadata)
    for r in records[-3:]:
        r["sample_role"] = "qc"
    records[-1]["batch_id"] = "another batch"
    write_tsv(metadata, records, header)

    rows, evidence, curves = [], {}, {}
    identities = [("member", 300.0), ("source", 318.010565)]
    for feature, mz in identities:
        cells, traces = {}, {}
        for i, s in enumerate(samples):
            extra = s.startswith("extra")
            shift, value = 0, 1
            if feature == "member":
                shift = backfill_shift if extra else direct_shift
                value = {"q1": 1, "q2": qc_ratio, "other": 100}.get(
                    s, 100 if extra else (high_ratio if i >= 3 else 1)
                )
            cells[s] = CellEvidence(
                "backfilled" if extra else "detected", value, 10 + shift / 24
            )
            traces[s] = (
                [10 + j / 24 for j in range(-7, 8)],
                [value * max(0, 3 - abs(j - shift)) for j in range(-7, 8)],
            )
        rows.append(
            {
                "Mz": public_matrix_mz_text(repr(mz)),
                "RT": "10",
                **{s: str(c.value) for s, c in cells.items()},
            }
        )
        evidence[feature], curves[feature] = cells, traces
    matrix = source / "alignment_matrix.tsv"
    write_tsv(matrix, rows, ("Mz", "RT", *samples))
    write_matrix_identity_metadata(matrix, identities)
    write_cell_evidence(source, evidence, curves=curves)
    folder, decisions, _ = _export(tmp_path, "curated", {"same_compound": {}})
    assert decisions["member"]["decision"] == ("keep" if expected_pairs else "drop")
    if expected_pairs:
        _, reviews, _ = read_tsv_with_header_snapshot(
            folder / "same_compound_review.tsv"
        )
        detail = next(
            r["detail"] for r in reviews if r["review_kind"] == "independent_signal"
        )
        assert f"direct_pairs=6;shape_pairs={expected_pairs};qc_pairs=2;" in detail
        if high_ratio == 8:
            assert "raw_min_fold=8.000;min_fold=4.000" in detail


def test_export_excludes_unassigned_derivative_without_inventing_a_parent(tmp_path):
    source = tmp_path / "alignment"
    source.mkdir()
    feature_rows = (
        row("F000001", 300.0, samples=STUDY),
        row("F000002", 279.021411, samples=STUDY),
        row("F000003", 301.003355, samples=STUDY, scale=0.15),
    )
    matrix = []
    for feature, cells in feature_rows:
        sample_values = {sample: str(cells[sample].value) for sample in STUDY}
        matrix.append(
            {
                "Mz": public_matrix_mz_text(repr(feature.matrix_mz)),
                "RT": "10.0",
                **sample_values,
            }
        )
    path = source / "alignment_matrix.tsv"
    write_tsv(path, matrix, ("Mz", "RT", *STUDY))
    write_matrix_identity_metadata(
        path, [(feature.feature_id, feature.matrix_mz) for feature, _ in feature_rows]
    )
    _samples(tmp_path / "samples.tsv")
    write_cell_evidence(
        source, {feature.feature_id: cells for feature, cells in feature_rows}
    )

    output, decisions, summary = _export(tmp_path, "curated", {"same_compound": {}})
    assert decisions["F000003"]["decision"] == "drop"
    assert decisions["F000003"]["same_compound_representative_feature_id"] == ""
    assert decisions["F000003"]["same_compound_via_feature_ids"] == "F000001;F000002"
    assert decisions["F000001"]["same_compound_ion_form"] == UNCONFIRMED
    assert decisions["F000002"]["same_compound_ion_form"] == UNCONFIRMED
    _, kept, _ = read_tsv_with_header_snapshot(output / "analysis_matrix.tsv")
    assert [r["Mz"] for r in kept] == ["300.0000", "279.0214"]
    _, reviews, _ = read_tsv_with_header_snapshot(output / "same_compound_review.tsv")
    assert reviews[0]["related_feature_ids"] == "F000001;F000002"
    assert reviews[0]["detail"] == "decision=drop"
    assert summary["steps"][0]["removed_representative_undetermined_count"] == 1
    assert summary["steps"][0]["confirmed_mh_count"] == 0


def test_derivatives_are_removed_before_feature_filtering_and_istd_is_protected(
    tmp_path,
):
    _curation_folder(tmp_path / "alignment")
    _samples(tmp_path / "samples.tsv")
    fraction = {"stable_min": 0.6}
    _, both, summary = _export(
        tmp_path, "both", {"group_presence": fraction, "same_compound": {}}
    )
    _, fraction_only, _ = _export(tmp_path, "ff", {"group_presence": fraction})
    output, same_only, _ = _export(tmp_path, "sc", {"same_compound": {}})

    for feature, decision in both.items():
        for column, value in decision.items():
            presence = column.startswith(("presence_", "group_presence_"))
            if presence and feature != "F000002":
                assert fraction_only[feature][column] == value
            if column.startswith("same_compound_"):
                assert same_only[feature][column] == value
    assert both["F000002"]["same_compound_representative_feature_id"] == "F000001"
    assert both["F000002"]["group_presence_decision"] == "not_evaluated"
    assert both["F000002"]["presence_rate_Tissue"] == ""
    assert [step["key"] for step in summary["steps"]] == [
        "same_compound",
        "group_presence",
    ]
    assert [step["input_feature_count"] for step in summary["steps"]] == [4, 3]
    assert summary["steps"][0]["removed_by_cause"] == {"cation_adduct": 1}
    assert both["F000001"]["same_compound_ion_form"] == CONFIRMED_MH
    assert [both[f"F00000{index}"]["decision"] for index in range(1, 5)] == [
        "drop",
        "drop",
        "keep",
        "drop",
    ]
    assert both["F000001"]["decision_reason"] == "dropped_by:group_presence"
    assert both["F000002"]["decision_reason"] == "dropped_by:same_compound"
    _, review, _ = read_tsv_with_header_snapshot(
        tmp_path / "both" / "same_compound_review.tsv"
    )
    assert [
        (row["review_kind"], row["feature_id"], row["related_feature_ids"])
        for row in review
    ] == [("group_removed_by_feature_filter", "F000001", "F000002")]
    step = summary["steps"][0]
    assert (step["removed_feature_count"], step["empty_group_count"]) == (1, 1)
    _, review, _ = read_tsv_with_header_snapshot(output / "same_compound_review.tsv")
    assert review == []

    istd = (MzRtWindow("d0", 300.0, 9.0, 11.0),)
    _, protected, summary = _export(
        tmp_path, "istd", {"group_presence": fraction, "same_compound": {}}, istd
    )
    assert protected["F000001"]["istd_label"] == "d0"
    assert protected["F000001"]["group_presence_decision"] == "drop"
    assert (
        protected["F000001"]["decision"],
        protected["F000001"]["decision_reason"],
    ) == (
        "keep",
        "istd_protected",
    )
    assert (protected["F000004"]["istd_label"], protected["F000004"]["decision"]) == (
        "",
        "drop",
    )
    assert summary["istd"]["protected_feature_count"] == 1
    assert summary["steps"][0]["empty_group_count"] == 0
    assert summary["steps"][0]["review_by_kind"] == {}


def test_same_compound_is_unavailable_without_the_run_explanation(tmp_path):
    from tests.matrix_curation_fixtures import _run
    from xic_workbench.matrix_curation import describe_source

    source = _curation_folder(tmp_path / "alignment", with_cells=False)
    samples = _samples(tmp_path / "samples.tsv")
    steps = {
        step["key"]: step["unavailable_reason"]
        for step in describe_source(
            tmp_path / "config",
            {"source_dir": str(source), "sample_metadata_path": str(samples)},
        )["steps"]
    }
    assert steps["group_presence"] == ""
    assert "alignment_explanation.sqlite" in steps["same_compound"]

    output = tmp_path / "curated"
    result = _run(source, samples, output, "--same-compound", presence=False)
    assert result.returncode == 2
    assert "alignment_explanation.sqlite" in result.stderr
    assert not output.exists()


def test_production_output_without_backfill_ledger_is_curated(tmp_path, monkeypatch):
    from tests.duplicate_quantification_fixtures import publish_owner_run
    from tests.matrix_curation_fixtures import _run

    source = publish_owner_run(tmp_path, monkeypatch, "production")
    assert not (source / "alignment_backfill_cell_evidence.tsv").exists()
    assert not (source / "alignment_cells.tsv").exists()
    output = tmp_path / "curated"

    result = _run(source, None, output, "--same-compound", presence=False)

    assert result.returncode == 0, result.stderr
    _, decisions, _ = read_tsv_with_header_snapshot(output / "feature_decisions.tsv")
    assert decisions and {row["same_compound_decision"] for row in decisions} == {
        "keep"
    }
    assert (output / "same_compound_relations.tsv").is_file()
    summary = json.loads(
        (output / "matrix_curation_summary.json").read_text(encoding="utf-8")
    )
    assert summary["inputs"]["explanation"].endswith("alignment_explanation.sqlite")


def test_recurring_difference_counts_a_pair_once_whichever_row_elutes_first():
    flip = (1.0, 1.0, 1.0, -1.0, -1.0, -1.0)
    rows = [
        member
        for index, base_rt in enumerate((10.0, 20.0, 30.0))
        for member in (
            row(f"L{index}", 300.0 + 50 * index, base_rt=base_rt),
            row(f"H{index}", 310.0 + 50 * index, base_rt=base_rt, shifts=flip),
        )
    ]
    _, result = decide(*rows)
    assert len(result.review_rows) == 3


def test_removed_ions_neither_repeat_differences_nor_review_pairs():
    rows = [
        member
        for index, base_rt in enumerate((10.0, 20.0, 30.0))
        for member in (
            row(f"X{index}", 300.0 + 50 * index, base_rt=base_rt),
            row(f"X{index}_13C", 301.003355 + 50 * index, base_rt=base_rt, scale=0.15),
            row(f"Y{index}", 314.01565 + 50 * index, base_rt=base_rt, scale=0.5),
            row(
                f"Y{index}_13C",
                315.019005 + 50 * index,
                base_rt=base_rt,
                scale=0.075,
            ),
        )
    ]
    decisions, result = decide(*rows)

    assert {fid for fid, value in decisions.items() if not value[0]} == {
        f"{name}{index}_13C" for name in "XY" for index in range(3)
    } | {f"Y{index}" for index in range(3)}
    assert review_kinds(result) == []


def test_frequency_table_needs_most_shared_direct_samples_to_coelute():
    samples = SAMPLES[:5]
    shifts = (1.0, 1.0, 1.0, 10.0, 10.0)
    rows = [
        member
        for index, base_rt in enumerate((10.0, 20.0, 30.0))
        for member in (
            row(f"L{index}", 300.0 + 50 * index, base_rt=base_rt, samples=samples),
            row(
                f"H{index}",
                310.0 + 50 * index,
                base_rt=base_rt,
                samples=samples,
                shifts=shifts,
            ),
        )
    ]
    _, result = decide(*rows)

    assert result.review_rows == ()


@pytest.mark.parametrize(
    ("relations", "cause"),
    [
        (("13C_M+1",), "isotope"),
        (("H2_loss",), "insource_loss"),
        (("+116.047_dR",), "insource_loss"),
        (("+132.042_R",), "insource_loss"),
        (("H2O_loss", "[M+NH4]+"), "several"),
        (("[M+Na]+",), "cation_adduct"),
        (("ion_family:[M+K]+",), "cation_adduct"),
        (("13C_M+1", "[M+Na]+"), "several"),
        (("[M+Fe+CH3COO]+",), "metal_complex"),
        (("+CH3OH",), "solvent"),
        (("delta_mz=10.9910",), "recurring"),
        ((), "ion_family"),
    ],
)
def test_a_removed_row_is_counted_under_the_relation_that_removed_it(relations, cause):
    from xic_extractor.matrix_curation.published import ISOTOPE_NAMES, removal_cause
    from xic_extractor.matrix_curation.same_compound import RELATIONS

    assert removal_cause(relations) == cause
    assert set(ISOTOPE_NAMES) == {r.key for r in RELATIONS if r.kind == "isotope"}
