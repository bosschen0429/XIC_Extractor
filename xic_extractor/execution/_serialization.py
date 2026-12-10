"""Private pickle codec for restoring immutable execution-owner references."""

from __future__ import annotations

import copyreg
import dataclasses
import io
import pickle
import struct
from collections.abc import Callable
from functools import lru_cache
from types import MappingProxyType, MemberDescriptorType
from typing import Any, BinaryIO


def _restore_mapping_proxy(values: dict) -> MappingProxyType:
    return MappingProxyType(values)


def _reduce_mapping_proxy(value: MappingProxyType) -> tuple:
    return _restore_mapping_proxy, (dict(value),)


_DATACLASS_GETSTATE = getattr(dataclasses, "_dataclass_getstate", None)
_DATACLASS_SETSTATE = getattr(dataclasses, "_dataclass_setstate", None)
_COPYREG_NEWOBJ = vars(copyreg)["__newobj__"]


@lru_cache(maxsize=256)
def _frozen_slots(cls: type) -> tuple[str, ...] | None:
    """Return slot names for frozen dataclasses using the generated pickle protocol."""
    params = getattr(cls, "__dataclass_params__", None)
    if (
        params is None
        or not params.frozen
        or cls.__dictoffset__
        or _DATACLASS_GETSTATE is None
        or _DATACLASS_SETSTATE is None
        or getattr(cls, "__getstate__", None) is not _DATACLASS_GETSTATE
        or getattr(cls, "__setstate__", None) is not _DATACLASS_SETSTATE
        or cls.__reduce__ is not object.__reduce__
        or cls.__reduce_ex__ is not object.__reduce_ex__
        or cls.__new__ is not object.__new__
        or hasattr(cls, "__getnewargs__")
        or hasattr(cls, "__getnewargs_ex__")
    ):
        return None
    names = tuple(field.name for field in dataclasses.fields(cls))
    if any(
        not isinstance(getattr(cls, name, None), MemberDescriptorType) for name in names
    ):
        return None
    return names


def _restore_frozen_slots(instance: object, values: tuple) -> None:
    names = _frozen_slots(type(instance))
    if names is None:
        raise pickle.UnpicklingError("expected frozen slotted dataclass")
    for name, value in zip(names, values, strict=True):
        object.__setattr__(instance, name, value)


def _make_reducer_override(
    dispatch_table: dict[type, Any],
    pickled_types: set[type] | None,
) -> Callable[[object], Any]:
    """Emit NEWOBJ + flat slot state without holding a reference to the pickler."""

    def reduce_object(instance: object) -> Any:
        cls = type(instance)
        if pickled_types is not None:
            pickled_types.add(cls)
        if cls not in dispatch_table and (names := _frozen_slots(cls)):
            values = tuple(getattr(instance, name) for name in names)
            return (
                _COPYREG_NEWOBJ,
                (cls,),
                values,
                None,
                None,
                _restore_frozen_slots,
            )
        return NotImplemented

    return reduce_object


class _OwnerPickler(pickle.Pickler):
    def __init__(
        self,
        stream: Any,
        shared_objects: tuple[object, ...],
        pickled_types: set[type] | None = None,
    ):
        super().__init__(stream, protocol=pickle.HIGHEST_PROTOCOL)
        self.dispatch_table = copyreg.dispatch_table.copy()
        self.dispatch_table[MappingProxyType] = _reduce_mapping_proxy
        self.reducer_override = _make_reducer_override(
            self.dispatch_table, pickled_types
        )
        unique = {id(value): value for value in shared_objects}
        self.memo = {
            identity: (index, value)
            for index, (identity, value) in enumerate(unique.items())
        }
        if unique:
            stream.write(
                pickle.PROTO
                + bytes((pickle.HIGHEST_PROTOCOL,))
                + b"".join(
                    pickle.BININT
                    + struct.pack("<i", index)
                    + pickle.BINPERSID
                    + pickle.MEMOIZE
                    + pickle.POP
                    for index in range(len(unique))
                )
                + pickle.NONE
                + pickle.STOP
            )


class _OwnerUnpickler(pickle.Unpickler):
    def __init__(self, stream: BinaryIO, shared_objects: tuple[object, ...]):
        super().__init__(stream)
        unique = {id(value): value for value in shared_objects}
        self._shared_objects = tuple(unique.values())
        if unique and super().load() is not None:
            raise pickle.UnpicklingError("missing shared owner memo prefix")

    def persistent_load(self, identity: object) -> object:
        if type(identity) is not int or not 0 <= identity < len(self._shared_objects):
            raise pickle.UnpicklingError("unknown same-process owner reference")
        return self._shared_objects[identity]


def owner_pickle_dumps(
    value: object,
    shared_objects: tuple[object, ...],
    *,
    pickled_types: set[type] | None = None,
) -> bytes:
    """``pickled_types`` collects the class of every instance written."""
    stream = io.BytesIO()
    pickler = _OwnerPickler(stream, shared_objects, pickled_types)
    pickler.dump(value)
    return stream.getvalue()


def owner_pickle_loads(
    payload: bytes,
    shared_objects: tuple[object, ...],
) -> object:
    return _OwnerUnpickler(io.BytesIO(payload), shared_objects).load()


__all__ = ["owner_pickle_dumps", "owner_pickle_loads"]
