import csv
import json
from collections import Counter
from contextlib import contextmanager
from unittest.mock import Mock

import numpy as np
import pytest

from tests.discovery_store_fixtures import (
    SampleRecords,
    attached,
    event,
    peak,
    write_discovery,
)
from tools.diagnostics.nl_adduct_count import main
from xic_extractor.diagnostics import nl_adduct_count_acquisition as acquisition
from xic_extractor.diagnostics.nl_adduct_count import (
    Anchor,
    Candidate,
    count_candidates,
    cumulative,
    group_candidates,
    relation_family,
    relation_label,
    synced,
    union_runs,
)
from xic_extractor.diagnostics.nl_adduct_count_acquisition import read_nucleosides
from xic_extractor.spectra.xic_models import XICTrace

DR = 116.0474
DC = (Anchor("dC", 228.0979, 8.66), Anchor("dU", 229.0822, None))


def _c(peak_id, mz, rt, events=2, ratio=0.0, fragment_sugar=""):
    return Candidate(peak_id, mz, rt, events, ratio, fragment_sugar)


def _trace(rt, apex):
    if apex is None:
        return XICTrace(rt, np.zeros_like(rt))
    return XICTrace(rt, np.exp(-(((rt - apex) / 0.05) ** 2)))


def _xic(apex_by_mz):
    """Gaussian peaks at the given apex per m/z; flat traces elsewhere."""

    def read(requests):
        return [
            _trace(np.linspace(centre - 0.5, centre + 0.5, 41), apex_by_mz.get(mz))
            for mz, centre in requests
        ]

    return read


def _run(candidates, apex_by_mz=None, other_sugar=(), anchors=DC, sample="s"):
    return count_candidates(
        sample, candidates, DR, anchors, other_sugar, _xic(apex_by_mz or {})
    )


def _fates(run):
    return {row["peak_id"]: row["fate"] for row in run.candidate_rows()}


def test_groups_join_coeluting_known_differences_and_take_their_category():
    groups = group_candidates(
        (
            _c("m", 300.10, 20.0),
            _c("iso", 301.1034, 20.05),
            _c("insrc", 416.1474, 20.02),
            _c("far", 301.1034, 20.3),
            _c("dc", 228.0979, 8.70),
            _c("dc_other_rt", 228.0979, 11.0),
            _c("du", 229.0822, 30.0),
            _c("near", 350.1, 8.74),
            _c("late_meoh", 260.1241, 8.86),
            _c("late_unknown", 352.3, 8.86),
            _c("two", 500.1, 25.0, ratio=0.1),
        ),
        DR,
        DC,
    )
    by_light = {g.members[0].peak_id: g for g in groups}
    assert [c.peak_id for c in by_light["m"].members] == ["m", "iso", "insrc"]
    assert by_light["m"].relations == {"iso": ("13C",), "insrc": ("+loss",)}
    assert by_light["m"].category == "two_sugar"
    assert {k: g.category for k, g in by_light.items() if k != "m"} == {
        "far": "other",
        "dc": "nucleoside",
        "dc_other_rt": "nucleoside_mz",
        "du": "nucleoside_mz",
        "near": "nucleoside_elution",
        "late_meoh": "nucleoside_elution",
        "late_unknown": "other",
        "two": "two_sugar",
    }


def test_waterfall_counts_each_candidates_fate():
    run = _run(
        (
            _c("dc", 228.0979, 8.66),
            _c("dc13", 229.1013, 8.66),
            _c("near", 350.1, 8.75),
            _c("x", 400.1, 20.0),
            _c("y", 450.1, 20.03),
            _c("one", 500.1, 30.0, events=1),
            _c("late", 600.1, 45.0),
            _c("rna", 700.1, 22.3),
            _c("mg_acetate_cluster", 233.0361, 55.99),
        ),
        {400.1: 20.0, 450.1: 20.0, 700.1: 22.3, 282.1197: 22.3},
        other_sugar=(Anchor("m6A", 282.1197, 22.3),),
    )
    summary = run.summary()
    assert [
        summary[k]
        for k in (
            "detected",
            "derived_known_difference",
            "derived_nucleoside",
            "derived_synchronized_shape",
            "no_nucleobase",
            "unconfirmed",
            "counted",
            "counted_late",
        )
    ] == [9, 1, 2, 1, 1, 1, 3, 1]
    assert summary["removed_other_sugar"] == ["700.1000@22.30"]
    assert Counter(_fates(run).values()) == {
        "counted": 3,
        "derived_known_difference": 1,
        "derived_nucleoside_elution": 1,
        "derived_other_sugar_nucleoside": 1,
        "derived_synchronized_shape": 1,
        "no_nucleobase": 1,
        "unconfirmed": 1,
    }


def test_no_nucleobase_needs_every_ion_of_the_compound_without_a_base():
    run = _run(
        (
            _c("compound", 231.0719, 8.29),
            _c("metal_complex", 307.0281, 8.29),
            _c("mg_acetate_cluster", 233.0361, 55.99),
        ),
        {231.0719: 8.29, 307.0281: 8.29},
    )
    assert _fates(run) == {
        "compound": "counted",
        "metal_complex": "derived_synchronized_shape",
        "mg_acetate_cluster": "no_nucleobase",
    }


def test_compound_whose_best_sampled_ion_fragments_as_another_sugar_is_not_counted():
    run = _run(
        (
            _c("ribo", 258.1085, 20.0, events=4, fragment_sugar="RNA_ribose"),
            _c("ribo_13c", 259.1119, 20.02, events=2),
            _c("dna", 300.1, 25.0, events=4),
            _c("dna_13c", 301.1034, 25.02, events=2, fragment_sugar="RNA_ribose"),
        )
    )
    rows = {row["peak_id"]: row for row in run.candidate_rows()}
    assert {k: r["fate"] for k, r in rows.items()} == {
        "ribo": "other_sugar_fragment",
        "ribo_13c": "derived_known_difference",
        "dna": "counted",
        "dna_13c": "derived_known_difference",
    }
    assert rows["ribo"]["relation"] == "RNA_ribose"
    assert (run.summary()["other_sugar_fragment"], run.summary()["counted"]) == (1, 1)


def test_derived_ions_name_their_parent_and_known_relation():
    run = _run(
        (
            _c("dc", 228.0979, 8.66),
            _c("dc_meoh", 260.1241, 8.70),
            _c("dc_unknown", 371.2, 8.75),
            _c("compound", 300.1, 20.0),
            _c("mg_acetate", 382.0905, 20.0),
            _c("mg_acetate_13c", 383.0939, 20.04),
        ),
        {300.1: 20.0, 382.0905: 20.0},
    )
    rows = {
        r["peak_id"]: (r["relation"], r["derived_from"]) for r in run.candidate_rows()
    }
    assert rows == {
        "dc": ("", ""),
        "dc_meoh": ("+CH3OH", "dC"),
        "dc_unknown": ("", "dC"),
        "compound": ("", ""),
        "mg_acetate": ("[M+Mg+CH3COO]+", "300.1000@20.00"),
        "mg_acetate_13c": ("13C", "382.0905@20.00"),
    }
    assert run.summary()["derived_relations"] == {
        "adduct": 1,
        "unlabeled": 1,
        "metal": 1,
        "isotope": 1,
    }
    assert relation_label(82.9939, 300.1, DC, DR) == "[M+Mg+CH3COO]+;13C"


def test_a_dimer_holding_sodium_is_counted_as_a_dimer():
    label = relation_label(2 * 300.1 + 20.9747 - 300.1, 300.1, DC, DR)

    assert label == "[2M+Na]+"
    assert relation_family(label) == "dimer"
    assert relation_family("[M+Na]+;13C") == "adduct"


def test_shape_sync_joins_close_apices_of_different_mass_with_the_same_shape():
    candidates = (
        _c("a", 400.1, 20.0),
        _c("b", 450.1, 20.08),
        _c("c", 400.105, 20.0),
        _c("d", 500.1, 20.2),
    )
    run = _run(candidates, {400.1: 20.0, 450.1: 20.0, 400.105: 20.0, 500.1: 20.0})
    assert [u.members for u in run.units] == [
        [(400.1, 20.0), (400.105, 20.0), (450.1, 20.08)],
        [(500.1, 20.2)],
    ]
    rt = np.linspace(21.8, 22.8, 40)
    peak = _trace(rt, 22.3)
    assert synced(peak, XICTrace(rt, peak.intensity * 3), same_apex=True)
    assert not synced(peak, _trace(rt, 22.45), same_apex=True)
    assert not synced(peak, _trace(rt, None))


def test_other_sugar_removes_only_compounds_that_follow_a_seen_nucleoside():
    run = _run(
        (_c("dc", 228.0979, 8.66), _c("m6a", 282.1197, 22.3)),
        {228.0979: 8.66, 245.0768: 8.66, 282.1197: 22.25},
        other_sugar=(
            Anchor("U", 245.0768, 8.66),
            Anchor("m6A", 282.1197, 22.21),
            Anchor("C", 244.0928, None),
        ),
    )
    assert _fates(run) == {
        "dc": "counted",
        "m6a": "derived_other_sugar_nucleoside",
    }


def test_controls_union_within_measured_rt_and_count_cumulatively():
    controls = [
        _run((_c("a", 400.1, 14.0 + shift), _c("u", mz, 30.2, events=1)))
        for mz, shift in ((500.1, 0.0), (510.1, 0.2))
    ]
    consensus = union_runs(controls)
    assert sorted((c.runs, c.unconfirmed) for c in consensus) == [
        ((0,), True),
        ((0, 1), False),
        ((1,), True),
    ]
    assert cumulative(consensus, 2) == {"counted": [1, 1], "unconfirmed": [1, 2]}
    shifted = _run((_c("a", 400.1, 14.4),))
    assert len(union_runs([controls[0], shifted])) == 3


def test_nucleoside_table_pairs_windows_with_tags_and_locates_bad_rows(tmp_path):
    path = tmp_path / "nucleosides.tsv"
    header = "label\tmz\tneutral_loss_tag\trt_min\trt_max\n"
    path.write_text(header + "dC\t228.09788\tDNA_dR\t8.05\t9.55\n", encoding="utf-8")
    ((window, tag),) = read_nucleosides(path)
    assert (window.label, window.mz, window.rt_low_min, tag) == (
        "dC",
        228.09788,
        8.05,
        "DNA_dR",
    )
    for row, message in (
        ("dC\t228.09788\t\t8.05\t9.55", ":2：缺少 neutral_loss_tag"),
        ("dC\t228.09788\tDNA_dR\t9.55\t8.05", ":2：rt_min 與 rt_max 需成對"),
        ("dC\tx\tDNA_dR\t8.05\t9.55", ":2：mz 必須是有限數字"),
    ):
        path.write_text(header + row + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            read_nucleosides(path)


@pytest.mark.parametrize("stored_order", [(0, 1), (1, 0)])
def test_count_refuses_a_discovery_run_with_two_neutral_losses(
    tmp_path, stored_order
) -> None:
    losses = {"DNA_dR": 116.0474, "RNA_R": 132.0423}
    peaks = (
        peak("s", peak_mz=500.1, ms1_apex_rt=12.0, best_ms2_scan_id=1),
        peak(
            "s",
            peak_mz=300.045,
            ms1_apex_rt=8.0,
            criterion_tag="RNA_R",
            best_ms2_scan_id=2,
        ),
    )
    events = (
        event("s", scan_number=1, rt=12.0, precursor_mz=500.1),
        event(
            "s",
            scan_number=2,
            rt=8.0,
            precursor_mz=300.045,
            criterion_tag="RNA_R",
            neutral_loss_da=132.0423,
        ),
    )
    write_discovery(
        tmp_path,
        [
            SampleRecords(
                "s",
                tmp_path / "s.raw",
                peaks=[peaks[index] for index in stored_order],
                attachments=[
                    item
                    for index in stored_order
                    for item in attached(peaks[index], events[index])
                ],
            )
        ],
        neutral_loss_by_tag=losses,
    )

    with pytest.raises(ValueError, match="one neutral loss"):
        acquisition.read_count_inputs(tmp_path, [None])


def test_count_refuses_peaks_located_by_a_product_ion(tmp_path):
    found = peak("s", criterion_tag="A")
    located = event("s", criterion_tag="A", product_mz=136.0618)
    write_discovery(
        tmp_path,
        [SampleRecords("s", tmp_path / "s.raw", [found], attached(found, located))],
        neutral_loss_by_tag={},
        product_ion_by_tag={"A": 136.0618},
    )

    with pytest.raises(ValueError, match="one neutral loss"):
        acquisition.read_count_inputs(tmp_path, [None])


@pytest.fixture
def rna_count_inputs(tmp_path):
    def sample(stem, mz, rt=8.5):
        found = peak(stem, peak_mz=mz, ms1_apex_rt=rt, criterion_tag="RNA_ribose")
        located = attached(
            found,
            *(
                event(
                    stem,
                    scan_number=scan,
                    precursor_mz=mz,
                    rt=rt,
                    criterion_tag="RNA_ribose",
                    neutral_loss_da=132.0423,
                )
                for scan in (1, 2)
            ),
        )
        return SampleRecords(stem, tmp_path / f"{stem}.raw", [found], located)

    sample_a = sample("A", 245.0768)
    control = sample("QC", 500.1)
    control_late = sample("QC2", 510.1, rt=12.0)
    batch, solo, separate, separate_late = (
        tmp_path / name for name in ("batch", "solo", "separate", "separate-late")
    )
    for folder, entries in (
        (batch, [sample("unused", 600.2), control, sample_a, control_late]),
        (solo, [sample_a]),
        (separate, [control]),
        (separate_late, [control_late]),
    ):
        write_discovery(folder, entries, neutral_loss_by_tag={"RNA_ribose": 132.0423})
    return batch, solo, separate, separate_late


class _RnaTrace:
    def acquisition_rt_bounds(self):
        return 0.0, 30.0

    def iter_ms2_scan_subset(self, *_args):
        return iter(())

    def extract_xic_many(self, requests):
        return [
            XICTrace(trace.rt, trace.intensity * 3e6)
            for req in requests
            for trace in [
                _trace(
                    np.linspace(req.rt_min, req.rt_max, 41),
                    8.5 if req.mz == 245.0768 else None,
                )
            ]
        ]


def _count(directory, output, *selection):
    return main(
        [
            "--discovery-dir",
            str(directory),
            "--dll-dir",
            str(directory.parent),
            "--output-dir",
            str(output),
            *map(str, selection),
        ]
    )


def test_batch_and_separate_controls_publish_identical_reports(
    tmp_path, monkeypatch, rna_count_inputs
):
    batch, solo, separate, separate_late = rna_count_inputs
    opened = []

    @contextmanager
    def raw(path, *_args, **_kwargs):
        opened.append(path.stem)
        yield _RnaTrace()

    monkeypatch.setattr(acquisition, "open_raw", raw)
    stores = Mock(wraps=acquisition.open_discovery)
    monkeypatch.setattr(acquisition, "open_discovery", stores)
    outputs = []
    for folder, options, expected_opens in (
        (
            batch,
            ["--sample", "A", "--control-sample", "QC2", "--control-sample", "QC"],
            1,
        ),
        (
            solo,
            ["--control-dir", str(separate_late), "--control-dir", str(separate)],
            3,
        ),
    ):
        opened.clear()
        stores.reset_mock()
        output = tmp_path / f"out-{folder.name}"
        outputs.append(output)
        assert _count(folder, output, *options) == 0
        assert stores.call_count == expected_opens
        assert opened == ["A", "QC2", "QC"]

    left, right = outputs
    for name in ("nl_adduct_count.json", "nl_adduct_candidates.tsv"):
        assert (left / name).read_bytes() == (right / name).read_bytes()
    result = json.loads((left / "nl_adduct_count.json").read_text(encoding="utf-8"))
    assert result["sample"]["counted_kinds"]["nucleoside"] == 1
    assert result["controls"]["cumulative"]["counted"] == [1, 1]
    assert result["controls"]["injections"][1]["derived_nucleoside"] == 1
    with (left / "nl_adduct_candidates.tsv").open(
        encoding="utf-8", newline=""
    ) as handle:
        assert [
            (row["sample"], row["mz"]) for row in csv.DictReader(handle, delimiter="\t")
        ] == [
            ("A", "245.0768"),
            ("QC2", "510.1"),
            ("QC", "500.1"),
        ]


@pytest.mark.parametrize(
    "selection,message",
    [
        ([], "use --sample STEM"),
        (["--sample", "missing"], "sample 'missing' was not found"),
        (
            ["--sample", "A", "--control-sample", "unknown"],
            "sample 'unknown' was not found",
        ),
    ],
)
def test_cli_explains_selection_errors_before_raw(
    tmp_path, monkeypatch, capsys, rna_count_inputs, selection, message
):
    batch, _, _, _ = rna_count_inputs
    opened = Mock(side_effect=AssertionError("invalid selection must not read RAW"))
    monkeypatch.setattr(acquisition, "open_raw", opened)
    output = tmp_path / "out"
    assert _count(batch, output, *selection) == 2
    stderr = capsys.readouterr().err
    assert message in stderr and "Available: unused, QC, A, QC2" in stderr
    opened.assert_not_called()
    assert not output.exists()


def test_cli_refuses_a_control_with_an_incompatible_saved_method(
    tmp_path, monkeypatch, capsys, rna_count_inputs
):
    _, solo, _, _ = rna_count_inputs
    control = tmp_path / "different-method"
    write_discovery(
        control,
        [
            SampleRecords(
                "dR-QC",
                tmp_path / "dR.raw",
                [peak("dR-QC")],
                attached(peak("dR-QC"), event("dR-QC")),
            )
        ],
    )
    opened = Mock(side_effect=AssertionError("incompatible method must not read RAW"))
    monkeypatch.setattr(acquisition, "open_raw", opened)
    assert _count(solo, tmp_path / "out", "--control-dir", control) == 2
    assert "expected RNA_ribose=132.042 Da" in capsys.readouterr().err
    opened.assert_not_called()


def test_cli_refuses_mixed_control_selectors(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        _count(
            tmp_path,
            tmp_path / "out",
            "--control-sample",
            "QC",
            "--control-dir",
            tmp_path,
        )
    assert error.value.code == 2
    assert "not allowed with argument --control-sample" in capsys.readouterr().err


def test_cli_rejects_the_same_raw_in_two_discovery_results(
    tmp_path, monkeypatch, capsys, rna_count_inputs
):
    _, solo, separate, _ = rna_count_inputs
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "discovery.sqlite").write_bytes(
        (separate / "discovery.sqlite").read_bytes()
    )
    opened = Mock(side_effect=AssertionError("duplicated injection must not read RAW"))
    monkeypatch.setattr(acquisition, "open_raw", opened)
    assert (
        _count(solo, tmp_path / "out", "--control-dir", separate, "--control-dir", copy)
        == 2
    )
    assert "QC.raw: select each RAW injection only once" in capsys.readouterr().err
    opened.assert_not_called()
