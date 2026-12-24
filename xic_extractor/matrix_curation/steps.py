"""Shared shape of a curation step: inputs, parameters, availability and result."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np

from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True)
class StepParameter:
    """A step setting: a number within bounds, or an on/off switch."""

    key: str
    label: str
    help: str
    minimum: float = 0.0
    maximum: float = 1.0
    kind: Literal["number", "switch"] = "number"


DEFAULT_PRESET = "default"
"""The preset a step with presets uses when a request names none."""


@dataclass(frozen=True)
class StepPreset:
    """A named set of values for every parameter of a step."""

    key: str
    label: str
    description: str
    values: Mapping[str, float | bool]


@dataclass(frozen=True)
class SampleBinding:
    """Matrix sample columns and their metadata, or why none is bound."""

    columns: tuple[str, ...]
    samples: tuple[SampleMetadata, ...] | None
    problem: str = ""


@dataclass(frozen=True)
class FeatureIdentity:
    """A Matrix row as its bound Review describes it."""

    feature_id: str
    matrix_mz: float
    matrix_rt: float


@dataclass(frozen=True)
class CellEvidence:
    """One published cell: its recorded origin, value and apex."""

    origin: str
    value: float
    apex_rt_min: float | None


type Curve = tuple[Sequence[float], Sequence[float]]
"""One cell's saved RT in minutes and raw intensity."""
type CurveReader = Callable[[Collection[str]], Mapping[str, Mapping[str, Curve]]]
"""Saved curves of the given feature IDs, by feature ID and sample."""


@dataclass(frozen=True)
class NucleosideList:
    path: Path
    label: str


@dataclass(frozen=True)
class CurationInputs:
    """What the source offers, so a step can say whether it can run."""

    sample_binding: SampleBinding
    cell_evidence_problem: str = ""
    nucleoside_list: NucleosideList | None = None


@dataclass(frozen=True)
class CurationMatrix:
    """The remaining source rows entering one curation step; values are unchanged."""

    sample_binding: SampleBinding
    values: np.ndarray
    features: tuple[FeatureIdentity, ...] = ()
    cells: tuple[Mapping[str, CellEvidence], ...] | None = None
    nucleoside_windows: tuple[MzRtWindow, ...] = ()
    read_curves: CurveReader | None = None
    members: tuple[tuple[FeatureIdentity, ...], ...] = ()
    """Per remaining row, the rows an earlier step folded into it."""


@dataclass(frozen=True)
class StepTable:
    columns: tuple[str, ...]
    rows: tuple[Mapping[str, object], ...]


@dataclass(frozen=True)
class StepResult:
    columns: tuple[str, ...]
    rows: tuple[Mapping[str, object], ...]
    keep: tuple[bool, ...]
    summary: Mapping[str, Any] = field(default_factory=dict)
    tables: Mapping[str, StepTable] = field(default_factory=dict)


class CurationStep(Protocol):
    key: str
    label: str
    description: str
    parameters: tuple[StepParameter, ...]
    presets: tuple[StepPreset, ...]
    needs_cell_evidence: bool

    def unavailable_reason(self, inputs: CurationInputs) -> str:
        """Return why the step cannot run on these inputs, or an empty string."""
        ...

    def evaluate(
        self, matrix: CurationMatrix, parameters: Mapping[str, float], /
    ) -> StepResult: ...
