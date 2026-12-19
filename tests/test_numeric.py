import math

import numpy as np
import pytest

from omphjc.numeric import parse_number, require_number


def test_a_number_is_returned_as_the_kind_asked() -> None:
    assert require_number(3, what="n", kind=int) == 3
    assert type(require_number(3, what="x")) is float
    assert require_number(2.5, what="x", positive=True) == 2.5


def test_numpy_scalars_are_returned_as_python_numbers() -> None:
    assert type(require_number(np.int64(5), what="n", kind=int)) is int
    assert type(require_number(np.float32(1.5), what="x")) is float


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (True, int),
        (False, float),
        (np.bool_(True), int),
        ("3", int),
        ("3", float),
        (None, float),
        (1.0, int),
        (np.float64(1.0), int),
    ],
)
def test_a_value_that_is_not_a_number_of_the_kind_is_refused(
    value: object, kind: type[int] | type[float]
) -> None:
    noun = "an integer" if kind is int else "a number"
    with pytest.raises(TypeError, match=f"^n must be {noun}, got "):
        require_number(value, what="n", kind=kind)


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, np.float32("inf")])
def test_a_number_that_is_not_finite_is_refused(value: float) -> None:
    with pytest.raises(ValueError, match="^x must be finite, got "):
        require_number(value, what="x")


def test_an_integer_too_large_for_a_float_is_not_finite() -> None:
    message = "x must be finite, got an integer too large for a float"
    with pytest.raises(ValueError, match=f"^{message}$"):
        require_number(10**400, what="x")
    assert require_number(10**400, what="x", kind=int) == 10**400


@pytest.mark.parametrize(
    ("value", "kind"), [(0, int), (-1, int), (0.0, float), (-2.5, float)]
)
def test_a_number_that_is_not_positive_is_refused_when_asked(
    value: float, kind: type[int] | type[float]
) -> None:
    assert require_number(value, what="x", kind=kind) == value
    with pytest.raises(ValueError, match="^x must be positive, got "):
        require_number(value, what="x", kind=kind, positive=True)


def test_number_syntax_is_explicit() -> None:
    assert parse_number("  +.3E2\t") == 30.0
    assert parse_number("-7") == -7
    assert parse_number("1.0", integer=True) == 1
    assert parse_number("3D+1", fortran=True) == 30
    assert parse_number("10d-1", fortran=True, integer=True) == 1
    with pytest.raises(ValueError, match="too small"):
        parse_number("1e-999")
    with pytest.raises(ValueError, match="rate must be a number"):
        parse_number("3D+1", what="rate")


@pytest.mark.parametrize(
    "value",
    [True, None, "1\n", "1_000", "\u0661", "1/1", "nan", ".inf", "1e999", math.inf],
)
def test_only_finite_decimal_values_are_parsed(value: object) -> None:
    with pytest.raises(ValueError, match="^rate must be"):
        parse_number(value, what="rate", fortran=True)


@pytest.mark.parametrize("value", [4.9, "4.9", "1.00000000000000001", "1d-400"])
def test_integer_settings_do_not_round(value: object) -> None:
    with pytest.raises(ValueError, match="count must be an integer"):
        parse_number(value, integer=True, fortran=True, what="count")
