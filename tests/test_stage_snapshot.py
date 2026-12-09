import gzip
import pickle
import sys
from dataclasses import make_dataclass
from pathlib import Path
from typing import NamedTuple

import pytest

from xic_extractor.diagnostics.stage_snapshot import load_snapshot, save_snapshot


def _peak_class(*names: str) -> type:
    """A frozen slots class under one fixed name, as an edit to it would leave it."""
    kind = make_dataclass(
        "Peak", [(name, float) for name in names], frozen=True, slots=True
    )
    kind.__module__ = __name__
    sys.modules[__name__].__dict__["Peak"] = kind
    return kind


class Window(NamedTuple):
    start: float
    end: float


@pytest.fixture(autouse=True)
def _restore_peak():
    yield
    sys.modules[__name__].__dict__.pop("Peak", None)


def test_capture_round_trips_while_its_classes_keep_their_fields(tmp_path: Path):
    peak = _peak_class("area", "height", "rt")(100.0, 20.0, 3.0)
    path = tmp_path / "capture.pickle.gz"
    captured = {"S1": [peak], "window": Window(1.0, 2.0)}

    save_snapshot(path, captured)

    assert load_snapshot(path) == captured


def test_truncated_capture_asks_for_a_new_capture(tmp_path: Path):
    path = tmp_path / "capture.pickle.gz"
    save_snapshot(path, Window(1.0, 2.0))
    path.write_bytes(path.read_bytes()[:-1])

    with pytest.raises(ValueError, match="capture it again"):
        load_snapshot(path)


@pytest.mark.parametrize(
    "current",
    [
        ("area", "rt"),
        ("area", "rt", "height"),
        ("area", "height", "rt", "width"),
    ],
    ids=["removed", "reordered", "added"],
)
def test_capture_is_rejected_once_a_nested_class_changes_its_fields(
    tmp_path: Path, current: tuple[str, ...]
):
    """Positional restore would otherwise put the height into ``rt``."""
    peak = _peak_class("area", "height", "rt")(100.0, 20.0, 3.0)
    path = tmp_path / "capture.pickle.gz"
    save_snapshot(path, {"S1": [peak]})

    _peak_class(*current)

    with pytest.raises(ValueError, match="capture it again"):
        load_snapshot(path)


class _Trace:
    def __reduce__(self):
        return Path.touch, (self.marker,)


def test_capture_without_recorded_fields_is_rejected_without_unpickling(
    tmp_path: Path,
):
    trace = _Trace()
    trace.marker = tmp_path / "unpickled"
    path = tmp_path / "earlier.pickle.gz"
    with gzip.open(path, "wb") as stream:
        stream.write(pickle.dumps(trace))

    with pytest.raises(ValueError, match="capture it again"):
        load_snapshot(path)

    assert not trace.marker.exists()
