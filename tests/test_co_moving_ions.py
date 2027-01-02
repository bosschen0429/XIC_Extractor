"""Ions of another mass that move with a band place its drift; others do not."""

from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest

from tests.cid_nl_raw_fixture import _FakeRaw
from tests.cid_nl_runtime_fixtures import install_runtime_raws
from tests.execution_fixtures import in_process_execution
from tests.membership_fixtures import cid_nl_owner
from tests.untargeted_cid_nl_bounded_runtime_fixtures import _plan
from tests.untargeted_partition_fixtures import project_composed_child
from xic_extractor import measurement_kernels
from xic_extractor.alignment import ms2_initial_grouping
from xic_extractor.alignment.co_moving_ions import (
    CoMovingIon,
    CoMovingSeed,
    co_moving_seeds,
    ions_with_apex,
    single_peak_rt_min,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.grouping_workflow import finalize_ms2_bands
from xic_extractor.alignment.rt_drift import DriftAnchor, RtDriftModel
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.alignment.sample_rt_calibration import (
    BatchRtCalibration,
    RtCalibrationPolicy,
    SampleRtCalibration,
)
from xic_extractor.execution.result_store import StreamedResultStore
from xic_extractor.execution.workers import WorkerAdmissionPool
from xic_extractor.samples.injection_timeline import InjectionSequence
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution import execution
from xic_extractor.untargeted_execution.co_moving_acquisition import (
    acquire_co_moving_ions,
)

ORDER = {f"s{i:02}": i for i in range(32)}
HUMP = {stem: 11.2 if 11 <= i < 21 else 10.0 for stem, i in ORDER.items()}
"""A compound that elutes 1.2 min later in the middle of the batch only."""


def _frame():
    """The only drift anchor rises slowly, unlike the hump."""
    return SampleRtFrame(
        sample_cohorts=dict.fromkeys(ORDER, "batch"),
        injections=InjectionSequence(ORDER),
    ).with_sample_calibration(
        BatchRtCalibration(
            RtCalibrationPolicy(),
            (),
            {
                stem: SampleRtCalibration(
                    stem, "calibrated", ((2.0, 2.0), (40.0, 40.0))
                )
                for stem in ORDER
            },
        ),
        RtDriftModel(
            (DriftAnchor("a", 30.0, 0, {s: i / 31 for s, i in ORDER.items()}),)
        ),
    )


def _rows(rts, *ions):
    owners = [cid_nl_owner(stem, "x", apex_rt=rt) for stem, rt in rts.items()]
    return [
        group
        for group in finalize_ms2_bands(
            owners, config=AlignmentConfig(), rt_frame=_frame(), co_moving_ions=ions
        )
        if len(group.owners) > 1
    ]


def _moved(rts, minutes=0.01, mz=650.0):
    return CoMovingIon(mz, {stem: rt + minutes for stem, rt in rts.items()})


def test_an_ion_that_moves_with_a_row_keeps_its_drifting_parts_together():
    assert sorted(len(row.owners) for row in _rows(HUMP)) == [10, 22]

    (row,) = _rows(HUMP, _moved(HUMP))
    drift = row.inference_basis.rt_drift
    assert len(row.owners) == 32
    assert drift.co_moving_mzs == (650.0,)
    assert drift.offsets["s15"] - drift.offsets["s00"] == pytest.approx(1.2)


def test_one_ion_found_from_two_seeds_counts_once():
    """Two copies of an ion must not outvote another ion."""
    late = dict(HUMP, s15=HUMP["s15"] + 0.1)

    (row,) = _rows(HUMP, _moved(late), _moved(late, mz=650.001), _moved(HUMP, mz=700.0))
    drift = row.inference_basis.rt_drift
    assert sorted(drift.co_moving_mzs) == [650.0, 700.0]
    assert drift.offsets["s15"] - drift.offsets["s14"] == pytest.approx(0.05)


def test_an_injection_without_the_ion_takes_the_drift_around_it():
    seen = {stem: rt for stem, rt in HUMP.items() if stem not in {"s05", "s15"}}

    (row,) = _rows(seen, _moved(seen))
    offsets = row.inference_basis.rt_drift.offsets
    assert offsets["s05"] == pytest.approx(offsets["s04"])
    assert offsets["s15"] == pytest.approx(offsets["s16"])


@pytest.mark.parametrize(
    "ion",
    [
        _moved(dict.fromkeys(ORDER, 10.0)),
        _moved(HUMP, minutes=0.2),
        _moved(HUMP, mz=500.004),
    ],
    ids=["does not move", "elutes apart", "same mass"],
)
def test_an_ion_that_does_not_follow_the_row_changes_nothing(ion):
    assert sorted(len(row.owners) for row in _rows(HUMP, ion)) == [10, 22]


def test_an_ion_holding_two_lines_cannot_join_two_compounds():
    """Both compounds lose ions of one other mass, seen by whichever is present."""
    turns = {stem: 10.0 if i % 4 < 2 else 11.2 for stem, i in ORDER.items()}

    rows = _rows(turns, _moved(turns))
    assert sorted({o.peak.rt_apex_min for o in row.owners} for row in rows) == [
        {10.0},
        {11.2},
    ]


@pytest.mark.parametrize(("second", "expected"), [(0.05, 8.0), (0.3, None)])
def test_a_trace_with_a_rival_peak_has_no_single_apex(second, expected):
    rt = np.linspace(7.0, 9.0, 201)
    signal = np.exp(-(((rt - 8.0) / 0.03) ** 2)) + second * np.exp(
        -(((rt - 8.6) / 0.03) ** 2)
    )
    apex = single_peak_rt_min(rt, signal)
    assert apex == (None if expected is None else pytest.approx(expected))


def _with_and_without_kernels(monkeypatch, read):
    if measurement_kernels.measurement_kernels() is None:
        pytest.skip("optional compiled kernels not installed")
    native = read()
    with monkeypatch.context() as patch:
        patch.setattr(measurement_kernels, "measurement_kernels", lambda: None)
        return native, read()


def test_kernels_read_the_same_ions_from_crowded_scans(monkeypatch):
    """Ions a few ppm apart, several centroids in a scan, tied and zero signals."""
    rng = np.random.default_rng(1)
    found = 0
    for case in range(60):
        width, middle = 41, int(rng.integers(0, 41))
        masses, scans, signals = [], [], []
        mz = 500.0
        for _ in range(12):
            mz *= 1 + rng.choice([3.0, 3.99, 4.01, 9.0, 40.0]) * 1e-6
            centre = middle + rng.integers(-3, 4)
            seen = np.flatnonzero(rng.random(width) < rng.choice([0.3, 0.9]))
            heights = np.exp(-(((seen - centre) / 3.0) ** 2)) * 1e5
            masses.append(mz * (1 + rng.normal(0, 0.2e-6, len(seen))))
            scans.append(seen)
            signals.append(np.round(heights, -3) if case % 2 else heights)
        columns = [np.concatenate(part) for part in (masses, scans, signals)]
        order = rng.permutation(len(columns[0]))
        columns = [column[order] for column in columns]
        native, plain = _with_and_without_kernels(
            monkeypatch,
            lambda columns=columns, middle=middle: ions_with_apex(
                *columns, middle=middle
            ),
        )
        assert [a.tobytes() for a in native] == [b.tobytes() for b in plain]
        found += len(native[0])
    assert found > 100


def test_kernels_find_the_same_single_apex(monkeypatch):
    rng = np.random.default_rng(2)
    answers = []
    for n in (0, 1, 2, 3, 4, 5, 40, 121):
        rt = np.sort(rng.uniform(7.0, 8.0, n))
        for signal in (
            np.zeros(n),
            np.ones(n),
            rng.integers(0, 3, n).astype(float),
            np.exp(-(((rt - 7.5) / 0.03) ** 2)),
            np.exp(-(((rt - 7.5) / 0.03) ** 2)) + 0.5 * (rt > 7.9),
        ):
            native, plain = _with_and_without_kernels(
                monkeypatch, lambda rt=rt, y=signal: single_peak_rt_min(rt, y)
            )
            assert native == plain
            answers.append(native is None)
    assert {True, False} == set(answers)


def test_seeds_are_the_pieces_that_nearby_injections_link():
    owners = [cid_nl_owner(stem, "x", apex_rt=rt) for stem, rt in HUMP.items()]
    seeds = co_moving_seeds(owners, config=AlignmentConfig(), rt_frame=_frame())
    assert sorted(
        (len(s.rt_by_sample), *set(s.rt_by_sample.values())) for s in seeds
    ) == [
        (10, 11.2),
        (11, 10.0),
        (11, 10.0),
    ]


def test_ions_are_read_from_each_raw_without_a_discovery_index(tmp_path, monkeypatch):
    """Each sample's own apex comes back; an ion with a second peak does not."""
    plan, _ = _plan(tmp_path, monkeypatch, sample_count=6)
    apex = {f"S{i}": 7.9 + 0.03 * i for i in range(6)}
    raws = {}
    for stem, path in plan.context.raw_paths_by_sample.items():
        raw = _FakeRaw((apex[stem],))

        def peak(center, rt=raw.rt):
            return 1000.0 * np.exp(-0.5 * ((rt - center) / 0.015) ** 2)

        raw.additional_ms1_ions = {
            650.0: peak(apex[stem]),
            700.0: peak(apex[stem]) + 0.5 * peak(apex[stem] + 0.4),
        }
        raws[path] = raw
    install_runtime_raws(monkeypatch, sources_by_path=raws, tmp_path=tmp_path)
    assert plan.centroid_index_dir is None

    with WorkerAdmissionPool(max_workers=1, backend="thread") as pool:
        found = acquire_co_moving_ions(
            {"a": (), "b": (CoMovingSeed(500.0, apex),), "c": ()},
            plan=plan,
            pool=pool,
            build_dir=tmp_path / "ms1",
            mass_recalibration_by_sample=None,
            check_cancellation=lambda: None,
        )

    ((key, (ion,)),) = found.items()
    assert key == "b"
    assert ion.mz == pytest.approx(650.0)
    assert ion.rt_by_sample == pytest.approx(apex, abs=0.005)


def test_backfill_looks_where_the_ions_place_a_missing_peak(monkeypatch):
    """The missing injection runs 0.3 min late; only the ion shows it."""
    import xic_extractor.alignment.backfill.ms2_planning as planning

    monkeypatch.setattr(planning, "ms2_group_search_subject", lambda _group: None)
    rts = {stem: rt + 0.06 * (-1) ** i for i, (stem, rt) in enumerate(HUMP.items())}
    rts["s15"] = 11.5
    (row,) = _rows({s: rt for s, rt in rts.items() if s != "s15"}, _moved(rts))

    (question,) = planning.plan_grouped_ms2_backfills(
        cast(Any, (SimpleNamespace(grouping_scope=SimpleNamespace(groups=(row,))),)),
        sample_population=tuple(
            SampleMetadata(
                sample_name=stem, raw_stem=stem, injection_order=i, sample_role="sample"
            )
            for stem, i in ORDER.items()
        ),
        rt_frame=_frame(),
        backfill_half_window_min=1.0,
    )
    assert question.sample_key == "s15"
    assert question.localization is not None
    assert question.localization.location.query_rt == pytest.approx(11.5, abs=0.05)


@pytest.mark.parametrize("max_partition_jobs", [8, 16])
def test_each_workset_is_regrouped_with_the_ions_found_for_it(
    tmp_path, monkeypatch, max_partition_jobs
):
    """Every search answers with an ion 100 Da above its own seed."""
    stems = [f"S{i}" for i in range(8)]
    calibration = BatchRtCalibration(
        RtCalibrationPolicy(),
        (),
        {
            stem: SampleRtCalibration(stem, "calibrated", ((7.0, 7.0), (9.0, 9.0)))
            for stem in stems
        },
    )
    drift = RtDriftModel(
        (DriftAnchor("a", 8.0, 0, {stem: i / 100 for i, stem in enumerate(stems)}),)
    )
    monkeypatch.setattr(
        ms2_initial_grouping,
        "fit_batch_rt_model",
        lambda _inputs, shift_rows=(): (calibration, drift),
    )
    monkeypatch.setattr(
        execution,
        "acquire_co_moving_ions",
        lambda seeds, **_: {
            key: tuple(CoMovingIon(s.mz + 100, s.rt_by_sample) for s in workset)
            for key, workset in seeds.items()
        },
    )
    plan, _ = _plan(tmp_path, monkeypatch, sample_count=len(stems))
    captured = []
    adapter = execution.UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=AlignmentConfig(),
        max_partition_jobs=max_partition_jobs,
        project_child=project_composed_child,
        execution=in_process_execution(),
        grouping_only=True,
        capture_backfill=captured.append,
    )
    store = StreamedResultStore(tmp_path / "spool", adapter.get_shared_objects())
    adapter.acquire_partitions(store, lambda: None)
    adapter.finish_partitions(store, lambda: None)

    pairs = [
        (ion.mz - 100, {owner.peak.mz for g in scope.groups for owner in g.owners})
        for final in captured
        for workset in final.grouping.worksets
        for scope in (workset.grouping_scope,)
        for ion in scope.co_moving_ions
    ]
    assert len(pairs) == 3
    assert all(min(own) <= mz <= max(own) for mz, own in pairs)
