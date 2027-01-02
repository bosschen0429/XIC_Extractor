"""Partition storage preserves authority and releases serialized result graphs."""

import gc
import pickle
import weakref
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pytest

from xic_extractor.execution._serialization import (
    owner_pickle_dumps,
    owner_pickle_loads,
)
from xic_extractor.execution.result_store import (
    StreamedResultStore,
    write_spooled_partition,
)

_restored_children = []


def _restore_child(value):
    _restored_children.append(value)
    return value


class _ObservedChild:
    def __reduce__(self):
        return _restore_child, ("scientific-child",)


def _restore_ephemeral_child():
    return _EphemeralChild()


class _EphemeralChild:
    def __reduce__(self):
        return _restore_ephemeral_child, ()


@dataclass(frozen=True)
class Payload:
    child_outputs: tuple
    method_assessments: tuple = ()
    excluded_candidates: tuple = ()
    label: str = "partition"


@dataclass(frozen=True, slots=True)
class _FrozenPayload:
    children: list
    metadata: object


@dataclass(frozen=True, slots=True)
class _CustomState:
    value: str

    def __getstate__(self):
        return (self.value.upper(),)


def test_frozen_slot_owner_roundtrip_preserves_aliases_and_custom_state():
    owner = object()
    children = []
    payload = _FrozenPayload(children, MappingProxyType({"owner": owner}))
    children.extend((payload, owner, _CustomState("saved")))
    written = set()
    encoded = owner_pickle_dumps((payload, payload), (owner,), pickled_types=written)
    a, b = owner_pickle_loads(encoded, (owner,))
    assert a is b is a.children[0]
    assert isinstance(a.metadata, MappingProxyType)
    assert a.metadata["owner"] is a.children[1] is owner
    assert a.children[2] == _CustomState("SAVED")
    assert {_FrozenPayload, _CustomState, MappingProxyType} <= written


def test_roundtrip_preserves_explicit_nested_owner_identity_and_proxy(tmp_path):
    owner = object()
    shared_container = (owner,)
    payload = Payload((MappingProxyType({"owner": owner, "shared": shared_container}),))
    store = StreamedResultStore(tmp_path, (owner, shared_container))
    entry = store.append("subject-1", payload)
    assert (entry.index, entry.key) == (0, "subject-1")
    restored = store.read(entry.index)
    assert restored is not payload
    assert restored.child_outputs[0]["owner"] is owner
    assert restored.child_outputs[0]["shared"] is shared_container
    with pytest.raises(TypeError):
        restored.child_outputs[0]["new"] = "mutation"


def test_roundtrip_preserves_array_larger_than_one_pickle_frame(tmp_path):
    trace = np.arange(1 << 14, dtype=float)
    store = StreamedResultStore(tmp_path, ())
    entry = store.append("large-trace", Payload((trace, "next record")))
    array, marker = store.read(entry.index).child_outputs
    np.testing.assert_array_equal(array, trace)
    assert marker == "next record"
    assert store.read_selected(entry.index, "child_outputs", (1,)) == ("next record",)


def test_sealed_sequence_preserves_order_indices_and_empty_chunks(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    for index, values in enumerate(((), (1, 2), (), (3,), ())):
        store.append(str(index), Payload(values))
    with pytest.raises(ValueError, match="seal"):
        store.sequence("child_outputs")
    store.seal()
    sequence = store.sequence("child_outputs")
    assert len(sequence) == 3
    assert tuple(sequence) == (1, 2, 3)
    assert sequence[1] == 2
    assert sequence[-1] == 3
    assert sequence[::-1] == (3, 2, 1)
    assert tuple(store.sequence("method_assessments")) == ()
    with pytest.raises(IndexError):
        _ = sequence[3]
    with pytest.raises(ValueError, match="sealed"):
        store.append("late", Payload(()))


@dataclass(frozen=True)
class _StageRecord:
    stage: object


def test_sequence_reads_only_the_partitions_that_store_the_field(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    expected = tuple((f"S{index}", index * 2) for index in range(2050))
    store.append("acquired", _StageRecord(_ObservedChild()))
    store.append("first", Payload((), method_assessments=expected))
    store.append("second", Payload((), method_assessments=(("other", -1),)))
    _restored_children.clear()
    store.seal()
    assert tuple(store.sequence("method_assessments")) == (*expected, ("other", -1))
    assert not _restored_children
    with pytest.raises(KeyError, match="misspelled"):
        store.sequence("misspelled")


def test_header_field_read_skips_acquired_records(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    store.append("first", Payload((_ObservedChild(),), label="grouping-S1"))
    store.append("second", Payload((_ObservedChild(),), label="grouping-S2"))
    _restored_children.clear()
    store.seal()
    assert store.read_header_field(0, "label") == "grouping-S1"
    assert store.read_header_field(1, "label") == "grouping-S2"
    assert not _restored_children


def test_streamed_children_written_beside_the_spool_match_append(tmp_path):
    payload = Payload(
        (1, 2, 3), method_assessments=(4,), excluded_candidates=(5,), label="same"
    )
    tuple_store = StreamedResultStore(tmp_path / "tuple", ())
    tuple_store.append("partition", payload)
    stream_store = StreamedResultStore(tmp_path / "stream", ())

    def child_outputs():
        yield from payload.child_outputs

    written = write_spooled_partition(
        stream_store.directory,
        Payload(
            (), payload.method_assessments, payload.excluded_candidates, payload.label
        ),
        stream_store.shared_owners_path(),
        child_outputs=child_outputs(),
    )
    stream_store.adopt_written("partition", written)
    assert stream_store.partition_path(0).read_bytes() == (
        tuple_store.partition_path(0).read_bytes()
    )
    stream_store.seal()
    assert stream_store.read(0) == payload
    assert tuple(stream_store.sequence("child_outputs")) == payload.child_outputs


def test_failed_streamed_children_leave_no_written_partition(tmp_path):
    store = StreamedResultStore(tmp_path, ())

    def failing_children():
        yield 1
        raise OSError("injected child failure")

    with pytest.raises(OSError, match="injected child failure"):
        write_spooled_partition(
            store.directory,
            Payload((), (), (), "partition"),
            store.shared_owners_path(),
            child_outputs=failing_children(),
        )
    assert not list(tmp_path.glob("written-*"))
    store.append("partition", Payload((2,)))


def test_streamed_children_release_previous_value_before_next_child(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    references = []

    def child_outputs():
        value = _ObservedChild()
        references.append(weakref.ref(value))
        yield value
        del value
        gc.collect()
        assert references[0]() is None
        yield "second"

    write_spooled_partition(
        store.directory,
        Payload((), (), (), "partition"),
        store.shared_owners_path(),
        child_outputs=child_outputs(),
    )
    gc.collect()
    assert references[0]() is None


def test_sequential_sequence_reuses_one_open_file_per_partition(tmp_path, monkeypatch):
    store = StreamedResultStore(tmp_path, ())
    store.append("one", Payload((1, 2)))
    store.append("two", Payload((3,)))
    store.seal()

    opened = []
    original_open = Path.open

    def tracking_open(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr(Path, "open", tracking_open)
    sequence = store.sequence("child_outputs")
    assert tuple(sequence) == (1, 2, 3)
    assert len(opened) == 2
    assert all(stream.closed for stream in opened)
    assert sequence[1] == 2
    assert len(opened) == 3


def test_sequential_sequence_closes_partition_on_early_close_and_error(
    tmp_path, monkeypatch
):
    store = StreamedResultStore(tmp_path, ())
    store.append("one", Payload((1,)))
    store.seal()

    opened = []
    original_open = Path.open

    def tracking_open(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr(Path, "open", tracking_open)
    iterator = iter(store.sequence("child_outputs"))
    assert next(iterator) == 1
    assert not opened[0].closed
    iterator.close()
    assert opened[0].closed

    def fail_read(_stream, _offset):
        raise OSError("injected spool read failure")

    monkeypatch.setattr(store, "_read_record", fail_read)
    with pytest.raises(OSError, match="injected spool read failure"):
        tuple(store.sequence("child_outputs"))
    assert opened[-1].closed


def test_sequential_sequence_releases_previous_value_before_next_record(
    tmp_path, monkeypatch
):
    store = StreamedResultStore(tmp_path, ())
    first = _EphemeralChild()
    second = _EphemeralChild()
    store.append("one", Payload((first,)))
    store.append("two", Payload((second,)))
    store.seal()

    previous = []
    original_read = store._read_record

    def observe_read(stream, offset):
        if previous:
            assert previous[0]() is None
        values = original_read(stream, offset)
        previous[:] = [weakref.ref(values[0])]
        return values

    monkeypatch.setattr(store, "_read_record", observe_read)
    iterator = iter(store.sequence("child_outputs"))
    value = next(iterator)
    del value
    assert isinstance(next(iterator), _EphemeralChild)


def test_diagnostic_field_read_does_not_restore_unrelated_scientific_children(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    store.append(
        "one", Payload((_ObservedChild(),), tuple(range(5000)), tuple(range(5000)))
    )
    store.seal()
    _restored_children.clear()
    values = store.sequence("method_assessments")
    assert tuple(values) == tuple(range(5000))
    assert values[2048] == 2048
    assert store.read_selected(0, "excluded_candidates", (4999, 0, 2048)) == (
        4999,
        0,
        2048,
    )
    assert _restored_children == []


def test_append_does_not_retain_payload_and_reads_do_not_cache(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    payload = Payload((object(),))
    reference = weakref.ref(payload)
    store.append("one", payload)
    del payload
    gc.collect()
    assert reference() is None
    restored = store.read(0)
    reference = weakref.ref(restored)
    del restored
    gc.collect()
    assert reference() is None


def test_failed_append_does_not_publish_or_consume_partition_slot(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    with pytest.raises((AttributeError, TypeError, pickle.PicklingError)):
        store.append("retry", Payload((lambda: None,)))
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(IndexError):
        store.read(0)
    assert store.append("retry", Payload((1,))).index == 0
    assert store.read(0).child_outputs == (1,)


def test_append_releases_payload_immediately_without_cyclic_gc(tmp_path):
    store = StreamedResultStore(tmp_path, ())
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        payload = Payload((1, 2, 3))
        reference = weakref.ref(payload)
        store.append("one", payload)
        del payload
        assert reference() is None
    finally:
        if was_enabled:
            gc.enable()
