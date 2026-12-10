"""Validate explicit option types without coercing a scientific choice."""

import math
from collections.abc import Mapping
from numbers import Integral, Real
from typing import Any

import numpy as np


def _matches(kind: type, value: Any) -> bool:
    """A boolean matches only ``bool``: True is not a component count."""
    if isinstance(value, (bool, np.bool_)):
        return kind is bool
    if kind is int:
        return isinstance(value, Integral)
    if kind is float:
        return isinstance(value, Real) and math.isfinite(value)
    return isinstance(value, kind)


def check_options(
    name: str, options: Mapping[str, Any], **allowed: type | tuple[type, ...]
) -> None:
    """Check supplied values only; omitted options keep the method defaults."""
    for key, value in options.items():
        if key not in allowed:
            raise ValueError(f"{name}: unknown option {key!r}")
        spec = allowed[key]
        types: tuple[type, ...] = spec if isinstance(spec, tuple) else (spec,)
        if any(_matches(kind, value) for kind in types):
            continue
        labels: dict[type, str] = {
            bool: "true or false (JSON boolean)",
            int: "integer",
            float: "finite number",
            str: "string",
            dict: "object",
            list: "list",
            type(None): "null",
        }
        raise ValueError(
            f"{name}.{key} must be " + " or ".join(labels[t] for t in types)
        )


def check_switches(name: str, **values: bool) -> None:
    """A string is never a true switch."""
    check_options(name, values, **dict.fromkeys(values, bool))
