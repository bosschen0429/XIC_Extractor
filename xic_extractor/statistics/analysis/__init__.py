"""The statistical methods a run can request, by name."""

from __future__ import annotations

from typing import Any

from xic_extractor.statistics.analysis import pca, univariate
from xic_extractor.statistics.analysis.contract import MethodResult, StudyInputs

_METHODS = {"pca": pca.analyze, "volcano": univariate.analyze}
SUPPORTED_METHODS = frozenset(_METHODS)


def analyze_method(
    name: str, inputs: StudyInputs, options: dict[str, Any]
) -> MethodResult:
    return _METHODS[name](inputs, options)
