"""Method conditions, independent of the fragmentation mechanism."""

from collections.abc import Iterable
from dataclasses import dataclass

type Criterion = tuple[str, float]


@dataclass(frozen=True, slots=True)
class ProductIonProfile:
    tag: str
    product_mz: float


def includes_activation(source: str, activation: str | None) -> bool:
    return source == "any" or (
        activation in ("CID", "HCD") and source in (activation, "CID+HCD")
    )


def accepts_evidence(
    required: Iterable[Criterion], observed: set[Criterion], mode: str, nl_mode: str
) -> bool:
    """PI targets are alternatives. Multiple losses retain their own combination."""
    losses = set()
    products = set()
    for key in required:
        (products if key[0] == "PI" else losses).add(key)
    answers = []
    if losses:
        rule = nl_mode if products else mode
        answers.append(
            losses <= observed if rule == "intersection" else bool(losses & observed)
        )
    if products:
        answers.append(bool(products & observed))
    return all(answers) if mode == "intersection" else any(answers)
