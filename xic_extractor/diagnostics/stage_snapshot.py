"""Local replay snapshots: what an Alignment stage consumes, as the code wrote it.

Snapshots are compressed pickles of the formal stage inputs, so they replay
exactly what the full run handed the stage and a new field needs no snapshot
code. They are not exchange files: loading one runs code it names. Each
records the ordered fields of every dataclass and named
tuple it holds; a capture whose classes no longer have those fields is
rejected before any of it is unpickled, because a ``slots`` class restores its
fields by position and would otherwise load with values in the wrong fields.

Replay captures you made yourself, and recapture after upstream code changes.
"""

from __future__ import annotations

import gzip
import importlib
import json
import pickle
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass, replace
from pathlib import Path
from typing import Any, cast

from xic_extractor.alignment.grouping_experiment import GroupingInputs, GroupingWorkset
from xic_extractor.execution._serialization import (
    owner_pickle_dumps,
    owner_pickle_loads,
)

GROUPING_SNAPSHOT_NAME = "grouping-inputs.pickle.gz"
_LAYOUT_KEY = "class_field_layouts"


@dataclass(frozen=True, slots=True)
class _GroupingSnapshot:
    inputs: GroupingInputs
    provenance: dict[str, Any]


def _recapture(path: Path) -> ValueError:
    return ValueError(f"{path} was not captured by the current code; capture it again")


def _field_layout(kind: type) -> list[str] | None:
    if is_dataclass(kind):
        return [field.name for field in fields(kind)]
    if issubclass(kind, tuple) and hasattr(kind, "_fields"):
        return list(cast(tuple[str, ...], kind._fields))
    return None


def _current_layout(name: str) -> list[str] | None:
    module, _, qualified = name.partition(":")
    try:
        kind: Any = importlib.import_module(module)
        for part in qualified.split("."):
            kind = getattr(kind, part)
    except ImportError, AttributeError:
        return None
    return _field_layout(kind) if isinstance(kind, type) else None


def save_snapshot(path: Path, value: object) -> None:
    kinds: set[type] = set()
    payload = owner_pickle_dumps(value, (), pickled_types=kinds)
    layouts = {
        f"{kind.__module__}:{kind.__qualname__}": layout
        for kind in kinds
        if (layout := _field_layout(kind)) is not None
    }
    header = json.dumps({_LAYOUT_KEY: layouts}, sort_keys=True).encode("utf-8")
    with gzip.open(path, "wb", compresslevel=1) as stream:
        stream.write(header + b"\n" + payload)


def load_snapshot(path: Path, kind: type | None = None) -> Any:
    """With ``kind``, the value must be an instance of it."""
    try:
        with gzip.open(path, "rb") as stream:
            layouts = json.loads(stream.readline())[_LAYOUT_KEY]
            if any(_current_layout(name) != layout for name, layout in layouts.items()):
                raise _recapture(path)
            value = owner_pickle_loads(stream.read(), ())
    except (
        gzip.BadGzipFile,
        EOFError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        TypeError,
        KeyError,
        pickle.UnpicklingError,
        AttributeError,
        ImportError,
    ) as exc:
        raise _recapture(path) from exc
    if kind is not None and not isinstance(value, kind):
        raise _recapture(path)
    return value


def write_grouping_inputs(
    path: Path, inputs: GroupingInputs, *, provenance: Mapping[str, Any]
) -> None:
    """Keep copies of the same spooled batch model shared across worksets."""
    models: dict[tuple[int, int], GroupingWorkset] = {}
    shared: list[GroupingWorkset] = []
    worksets = []
    for workset in inputs.worksets:
        identity = (id(workset.rt_calibration), id(workset.rt_drift))
        model = models.get(identity)
        if model is None:
            model = next(
                (
                    other
                    for other in shared
                    if other.rt_drift == workset.rt_drift
                    and other.rt_calibration == workset.rt_calibration
                ),
                workset,
            )
            if model is workset:
                shared.append(workset)
            models[identity] = model
        worksets.append(
            replace(
                workset, rt_calibration=model.rt_calibration, rt_drift=model.rt_drift
            )
        )
    save_snapshot(
        path,
        _GroupingSnapshot(replace(inputs, worksets=tuple(worksets)), dict(provenance)),
    )


def read_grouping_inputs(path: Path) -> tuple[GroupingInputs, dict[str, Any]]:
    snapshot: _GroupingSnapshot = load_snapshot(path, _GroupingSnapshot)
    return snapshot.inputs, snapshot.provenance
