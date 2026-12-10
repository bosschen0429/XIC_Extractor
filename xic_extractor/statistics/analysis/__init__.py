"""Load only the selected analysis; preserve the standalone DataFrame API."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from xic_extractor.statistics.analysis.contract import MethodResult, StudyInputs

_METHODS = {
    "anova": ("anova", ("ANOVAResult", "run_anova")),
    "clustering": (
        "clustering",
        (
            "ClusteringResult",
            "compute_linkage",
            "run_clustering",
            "select_top_features",
        ),
    ),
    "correlation": ("correlation", ("CorrelationResult", "run_correlation")),
    "oplsda": ("oplsda", ("OPLSDAResult", "run_oplsda")),
    "outlier": ("outlier", ("OutlierResult", "run_outlier_detection")),
    "pca": ("pca", ("PCAResult", "run_pca")),
    "plsda": ("plsda", ("PLSDAResult", "run_plsda")),
    "random_forest": ("random_forest", ("RFResult", "run_random_forest")),
    "roc": ("roc", ("ROCResult", "run_roc_analysis")),
    "volcano": ("univariate", ("VolcanoResult", "volcano_analysis")),
}
SUPPORTED_METHODS = frozenset(_METHODS)
_EXPORTS = {name: module for module, names in _METHODS.values() for name in names}
__all__ = list(_EXPORTS)


def analyze_method(
    name: str, inputs: StudyInputs, options: dict[str, Any]
) -> MethodResult:
    module, _ = _METHODS[name]
    return import_module(f".{module}", __name__).analyze(inputs, options)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(f".{_EXPORTS[name]}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
