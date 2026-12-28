"""Method conditions, independent of the fragmentation mechanism."""

from dataclasses import dataclass
from typing import Literal

type Criterion = tuple[str, float]


@dataclass(frozen=True, slots=True)
class ProductIonProfile:
    tag: str
    product_mz: float


def includes_activation(source: str, activation: str | None) -> bool:
    return source == "any" or (
        activation in ("CID", "HCD") and source in (activation, "CID+HCD")
    )


@dataclass(frozen=True, slots=True)
class Ms2Composition:
    """Ordered configured requirements; tags are evidence dimensions."""

    tags: tuple[tuple[str, float], ...]
    combine_mode: Literal["union", "intersection"]
    products: tuple[tuple[str, float], ...] = ()
    nl_mode: str = "union"

    @property
    def criteria(self) -> dict[str, Criterion]:
        return {
            **{tag: ("NL", v) for tag, v in self.tags},
            **{tag: ("PI", v) for tag, v in self.products},
        }

    def accepts(self, observed: set[Criterion]) -> bool:
        losses = {("NL", mass) for _, mass in self.tags}
        products = {("PI", mass) for _, mass in self.products}
        rule = self.nl_mode if products else self.combine_mode
        nl = losses <= observed if rule == "intersection" else bool(losses & observed)
        pi = bool(products & observed)
        if not losses:
            return pi
        if not products:
            return nl
        return (nl and pi) if self.combine_mode == "intersection" else (nl or pi)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "tags", tuple((name, float(loss)) for name, loss in self.tags)
        )
