"""Validation of the numbers that callers and configuration files pass."""

import math
import re
from decimal import Decimal, InvalidOperation
from numbers import Integral, Real
from typing import Any, overload

_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def parse_number(
    value: object, *, what: str = "value", integer: bool = False, fortran: bool = False
) -> int | float:
    """Read a finite number from a number or a single line of decimal text.

    Parameters
    ----------
    value : int, float or str
        Decimal text may include a sign, decimal point and exponent.
        Only spaces and tabs may surround it.
    what : str, optional
        Name of the setting in error messages.
    integer : bool, optional
        Require an exact integer, accepting forms such as "1.0".
    fortran : bool, optional
        Also accept D or d as the exponent marker.

    Returns
    -------
    int or float
        A plain integer stays an integer. A decimal point or exponent
        gives a float unless an integer was requested.

    Raises
    ------
    ValueError
        If the value is a boolean, invalid, nonfinite or nonintegral
        when an integer was requested.

    Examples
    --------
    >>> parse_number("3D1", fortran=True)
    30.0
    >>> parse_number("1.0", integer=True)
    1
    """
    if isinstance(value, str):
        text = value.strip(" \t")
        if fortran:
            text = text.replace("d", "e").replace("D", "E")
        if not _DECIMAL.fullmatch(text):
            raise ValueError(f"{what} must be a number, got {value!r}")
        return _decimal_value(text, what, integer)

    try:
        number = require_number(value, what=what)
    except TypeError as error:
        raise ValueError(str(error)) from None
    if isinstance(value, Integral):
        return int(value)
    if integer:
        if not number.is_integer():
            raise ValueError(f"{what} must be an integer, got {value!r}")
        return int(number)
    return number


def _decimal_value(text: str, what: str, integer: bool) -> int | float:
    """Check integer digits before rounding and bound exponents before int()."""
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{what} must be a finite number, got {text!r}") from None
    result = float(number)
    if not math.isfinite(result):
        raise ValueError(f"{what} must be finite, got {text!r}")
    if integer and number != number.to_integral_value():
        raise ValueError(f"{what} must be an integer, got {text!r}")
    if integer or text.lstrip("+-").isdigit():
        return int(number)
    if result == 0 and number != 0:
        raise ValueError(f"{what} is too small to represent, got {text!r}")
    return result


@overload
def require_number(
    value: object, *, what: str, kind: type[int], positive: bool = False
) -> int: ...


@overload
def require_number(
    value: object, *, what: str, kind: type[float] = float, positive: bool = False
) -> float: ...


def require_number(
    value: object,
    *,
    what: str,
    kind: type[int] | type[float] = float,
    positive: bool = False,
) -> Any:
    """Return `value` as a finite number of type `kind`, refusing any other value.

    When `kind` is int, only an integer is accepted. When `kind` is float, an
    integer is accepted too and is returned as a float.

    A bool is refused for both kinds, although Python counts it as an int. A
    YAML ``true`` is therefore not read as 1. NumPy scalars are accepted and
    returned as Python numbers.

    Parameters
    ----------
    value : object
        The value to validate.
    what : str
        What the value is, for the error message, such as ``"ctau_min_mm"``.
    kind : {int, float}, optional
        The type of number to return.
    positive : bool, optional
        Whether the number must be greater than zero.

    Returns
    -------
    int or float
        `value` as a `kind`.

    Raises
    ------
    TypeError
        If `value` is a bool or not a number of type `kind`.
    ValueError
        If `value` is not finite, which an integer too large for a float is
        not either, or not positive when `positive` is set.
    """
    try:
        number = _as_number(value, kind)
    except OverflowError:
        raise ValueError(
            f"{what} must be finite, got an integer too large for a float"
        ) from None
    if number is None:
        noun = "an integer" if kind is int else "a number"
        raise TypeError(f"{what} must be {noun}, got {value!r}")
    if isinstance(number, float) and not math.isfinite(number):
        raise ValueError(f"{what} must be finite, got {value!r}")
    if positive and number <= 0:
        raise ValueError(f"{what} must be positive, got {value!r}")
    return number


def _as_number(value: object, kind: type[int] | type[float]) -> int | float | None:
    """Return `value` as a `kind`; None for a bool or a value of another type."""
    if isinstance(value, bool):
        return None
    if kind is int:
        return int(value) if isinstance(value, Integral) else None
    return float(value) if isinstance(value, Real) else None
