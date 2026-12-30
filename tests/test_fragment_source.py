"""A product ion of a co-isolated neighbour is not evidence for the selected ion."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.alignment_edge_scoring_fixtures import _owner
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.alignment.grouping_workflow import (
    _hypothesis_from_owner_group,
    discount_foreign_fragments,
)
from xic_extractor.presets import load_preset
from xic_extractor.presets.models import PresetTag
from xic_extractor.presets.untargeted import bind_untargeted_method
from xic_extractor.spectra.fragment_source import FragmentSourceReader
from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata
from xic_extractor.spectra.precursor_evidence import FragmentSource, Ms2Match

ADENINE = 136.061772
DA = 252.109115
"""[M+H]+ of 2'-deoxyadenosine, C10H14N5O3; it loses dR to give adenine."""
PI = ("PI", ADENINE)
NL = ("NL", 116.0474)


class _Ms1:
    """MS1 scan 10 triggered the MS2 scan 15, though MS1 scan 12 came between."""

    def __init__(self, trigger=(), following=(), last=()):
        self.ions = {1.0: trigger, 1.2: following, 2.0: last}

    def ms1_scan_numbers(self):
        return (10, 12, 20)

    def retention_time_for_scan(self, scan_number):
        return scan_number / 10

    def ms1_centroid(self, rt, mz_min, mz_max):
        inside = [ion for ion in self.ions[rt] if mz_min <= ion[0] <= mz_max]
        return max(inside, key=lambda ion: ion[1], default=None)


def _match(selected=251.6, product=ADENINE, criterion=PI, intensity=100.0):
    return Ms2Match(
        scan_number=15,
        rt_min=1.5,
        precursor_mz=selected,
        product_mz=product,
        product_intensity=intensity,
        criterion=criterion,
        activation="CID",
        scan_precursor_mz=selected,
        precursor_metadata=Ms2PrecursorMetadata(
            isolation_width_da=1.6, isolation_offset_da=0.0, master_scan_number=10
        ),
    )


STRONG = ((DA, 100.0),)


@pytest.mark.parametrize(
    ("match", "raw", "source"),
    [
        pytest.param(_match(), _Ms1(STRONG), (DA, "dR", 0), id="master scan"),
        pytest.param(_match(), _Ms1((), STRONG), (DA, "dR", 0), id="next MS1 scan"),
        pytest.param(_match(), _Ms1((), (), STRONG), None, id="later MS1 scan"),
        pytest.param(
            _match(selected=253.6),
            _Ms1(((DA + 1.003355, 100.0),)),
            (DA + 1.003355, "dR", 1),
            id="isotope in the window",
        ),
        pytest.param(_match(), _Ms1(), None, id="nothing in MS1"),
        pytest.param(_match(selected=251.2), _Ms1(STRONG), None, id="outside window"),
        pytest.param(_match(intensity=501.0), _Ms1(STRONG), None, id="too weak"),
        pytest.param(_match(selected=DA), _Ms1(STRONG), None, id="selected ion"),
        pytest.param(
            _match(selected=DA + 1.003355),
            _Ms1(STRONG),
            None,
            id="selected ion's own isotope",
        ),
        pytest.param(_match(criterion=NL), _Ms1(STRONG), None, id="neutral loss"),
    ],
)
def test_a_product_is_traced_to_another_ion_in_the_window(match, raw, source):
    found = FragmentSourceReader(raw, 10.0).annotate(match).source

    if source is None:
        assert found is None
    else:
        assert found is not None
        assert found.mz == pytest.approx(source[0], abs=1e-6)
        assert (found.loss, found.isotope) == source[1:]


FOREIGN = replace(_match(), source=FragmentSource(DA, "dR", 0))
OWN = _match()
LOSS = _match(criterion=NL)


def _row(mode, *samples) -> CrossSamplePeakGroupHypothesis:
    preset = load_preset("dna_dr")
    preset = replace(
        preset,
        tags=(*preset.tags, PresetTag("product_ion", "A", ADENINE)),
        combine_mode=mode,
    )
    rule = bind_untargeted_method(preset).discovery_settings.specificity
    row = _hypothesis_from_owner_group(
        tuple(_owner(f"S{i}") for i in range(len(samples))),
        disposition="established",
        evidence="linked",
    )
    assessment = SimpleNamespace(method_subject=SimpleNamespace(specificity=rule))
    owners = tuple(
        SimpleNamespace(
            peak=SimpleNamespace(sample_key=f"S{i}"),
            assessment=assessment,
            hypothesis=SimpleNamespace(matches=tuple((None, m) for m in matches)),
        )
        for i, matches in enumerate(samples)
    )
    object.__setattr__(row, "owners", owners)
    return row


@pytest.mark.parametrize(
    ("mode", "samples", "backfilled", "destination", "unsupported"),
    [
        pytest.param(
            "union", ([FOREIGN], [FOREIGN]), (), "archive", ("S0", "S1"), id="PI only"
        ),
        pytest.param(
            "union", ([FOREIGN], [OWN]), (), "archive", ("S0", "S1"), id="half"
        ),
        pytest.param("union", ([FOREIGN], [OWN, OWN]), (), "matrix", (), id="minority"),
        pytest.param(
            "union", ([FOREIGN], [OWN]), (OWN,), "matrix", (), id="backfill decides"
        ),
        pytest.param(
            "union",
            ([FOREIGN], [FOREIGN, LOSS]),
            (),
            "matrix",
            ("S0",),
            id="a loss keeps the row",
        ),
        pytest.param(
            "intersection",
            ([FOREIGN, LOSS], [FOREIGN, LOSS]),
            (),
            "archive",
            ("S0", "S1"),
            id="both conditions needed",
        ),
    ],
)
def test_a_row_keeps_only_the_evidence_of_its_own_ion(
    mode, samples, backfilled, destination, unsupported
):
    row = _row(mode, *samples)

    (result,) = discount_foreign_fragments(
        (row,), {row.group_hypothesis_id: {"S9": backfilled}} if backfilled else {}
    )

    assert result.destination == destination
    assert result.unsupported_samples == set(unsupported)
