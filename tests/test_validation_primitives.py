from __future__ import annotations

import pytest

from xic_extractor.validation_primitives import (
    require_finite_real,
    require_integer,
)


def test_require_finite_real() -> None:
    assert require_finite_real(3.14, name="val") == 3.14
    assert require_finite_real(42, name="val") == 42.0

    with pytest.raises(ValueError, match="val must be a real number"):
        require_finite_real(True, name="val")
    with pytest.raises(ValueError, match="val must be a real number"):
        require_finite_real("3.14", name="val")
    with pytest.raises(ValueError, match="val must be finite"):
        require_finite_real(float("nan"), name="val")

    assert require_finite_real(0.0, name="v", non_negative=True) == 0.0
    with pytest.raises(ValueError, match="v must be non-negative"):
        require_finite_real(-0.1, name="v", non_negative=True)

    assert require_finite_real(0.1, name="v", positive=True) == 0.1
    with pytest.raises(ValueError, match="v must be positive"):
        require_finite_real(0.0, name="v", positive=True)


def test_require_integer() -> None:
    assert require_integer(42, name="cnt") == 42

    with pytest.raises(ValueError, match="cnt must be an integer"):
        require_integer(True, name="cnt")
    with pytest.raises(ValueError, match="cnt must be an integer"):
        require_integer(3.14, name="cnt")
    with pytest.raises(ValueError, match="cnt must be an integer"):
        require_integer("42", name="cnt")

    assert require_integer(0, name="cnt", non_negative=True) == 0
    with pytest.raises(ValueError, match="cnt must be a non-negative integer"):
        require_integer(-1, name="cnt", non_negative=True)

    assert require_integer(1, name="cnt", positive=True) == 1
    with pytest.raises(ValueError, match="cnt must be a positive integer"):
        require_integer(0, name="cnt", positive=True)
