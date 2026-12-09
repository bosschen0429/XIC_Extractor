"""Shared numeric validation and parsing primitives."""

from __future__ import annotations

import math
from collections.abc import Callable
from numbers import Integral, Real


def require_finite_real(
    value: object,
    *,
    name: str = "value",
    field: str | None = None,
    non_negative: bool = False,
    positive: bool = False,
    error_factory: Callable[[str], Exception] = ValueError,
) -> float:
    """Return value as float, rejecting bools, strings, and non-finite data."""
    label = field if field is not None else name
    if isinstance(value, bool) or not isinstance(value, Real):
        raise error_factory(f"{label} must be a real number")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise error_factory(f"{label} must be finite")
    if non_negative and parsed < 0.0:
        raise error_factory(f"{label} must be non-negative")
    if positive and parsed <= 0.0:
        raise error_factory(f"{label} must be positive")
    return parsed


def require_integer(
    value: object,
    *,
    name: str = "value",
    field: str | None = None,
    non_negative: bool = False,
    positive: bool = False,
    error_factory: Callable[[str], Exception] = ValueError,
) -> int:
    """Return an exact integer, rejecting bools and non-integral data."""
    label = field if field is not None else name
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise error_factory(f"{label} must be an integer")
    parsed = int(value)
    if non_negative and parsed < 0:
        raise error_factory(f"{label} must be a non-negative integer")
    if positive and parsed <= 0:
        raise error_factory(f"{label} must be a positive integer")
    return parsed


__all__ = [
    "require_finite_real",
    "require_integer",
]
