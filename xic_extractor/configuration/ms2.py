"""Method conditions, independent of the fragmentation mechanism."""

from xic_extractor.configuration.specificity import (
    EVIDENCE_METHODS,
    Criterion,
    Specificity,
)

DEFAULT_PRECURSOR_PPM = 10.0
DEFAULT_PRODUCT_PPM = 20.0

SHARED_MS2_FIELDS = (
    "precursor_mz_tolerance_ppm",
    "product_mz_tolerance_ppm",
    "product_search_ppm",
    "ms2_precursor_tol_da",
)


def evidence_fields(*, group: bool = False) -> frozenset[str]:
    return frozenset(SHARED_MS2_FIELDS).union(
        *(
            m.option_keys
            for m in EVIDENCE_METHODS.values()
            if group or m.subject == "peak"
        )
    )


def includes_activation(source: str, activation: str | None) -> bool:
    return source == "any" or (
        activation in ("CID", "HCD") and source in (activation, "CID+HCD")
    )


def scan_criterion_key(criterion: Criterion | None) -> str:
    """Keep legacy scan IDs stable when reading saved loss evidence."""
    return repr(criterion[1] if criterion and criterion[0] == "NL" else criterion)


def method_key(rule: Specificity[Criterion]) -> str:
    """Preserve loss identifiers in saved reports."""
    if rule.single is not None and rule.single[0] == "NL":
        return repr(rule.single[1])
    if rule.terms and not rule.groups and all(k == "NL" for _, (k, _) in rule.terms):
        prefix = "intersection" if rule.mode == "all" else "union"
        return (
            prefix
            + ":"
            + ",".join(f"{name}={mass!r}" for name, (_, mass) in rule.terms)
        )
    return repr((rule.mode, rule.terms, tuple(method_key(g) for g in rule.groups)))


def reported_losses(rule: Specificity[Criterion]) -> dict[str, float]:
    """Only loss masses belong in the historical neutral_loss_by_tag field."""
    return {tag: mass for tag, (kind, mass) in rule.leaves if kind == "NL"}
