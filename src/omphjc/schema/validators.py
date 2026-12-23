"""Reusable checks for converted values.

A validator returns normally on success and raises ``ValueError("must ...")``
on failure. The caller supplies the field path and the original input once,
so the same rule works on a schema field and on a parsed setting.

A field with ``merge=True`` runs its validators on the merged mapping. A
validator class that sets ``before_conversion = True`` also checks each
mapping as it is written, before a converter can change a name.
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, TypeAlias, TypeGuard, TypeVar

from omphjc.schema.mappings import place_subject

_T = TypeVar("_T")
Validator: TypeAlias = Callable[[_T], None]


def run_validators(
    value: _T,
    validators: Sequence[Validator[_T]],
    *,
    place: str,
    original: object,
) -> None:
    """Run the checks in order on the converted value.

    Parameters
    ----------
    value
        The result of converting the supplied input.
    validators
        Checks to apply until one raises an error.
    place
        Key path for the diagnostic. An empty path names the whole file.
    original
        Input as supplied before conversion.

    Raises
    ------
    ValueError
        If a check fails. The message names the field at `place` and shows
        `original` as supplied before conversion. It leaves out a mapping,
        which can be long, so a check of one names the entries at fault.
    """
    for validator in validators:
        try:
            validator(value)
        except ValueError as error:
            got = "" if isinstance(original, Mapping) else f", got {original!r}"
            raise ValueError(f"{place_subject(place)} {error}{got}") from None


def _same_choice(left: object, right: object) -> bool:
    """Equal numbers match across conversion, but True and 1 are distinct."""
    return isinstance(left, bool) == isinstance(right, bool) and left == right


@dataclass(frozen=True, eq=False)
class Choice:
    """Require one of a nonempty sequence of choices.

    Equal integers and floats match. Booleans match only booleans.
    For example, ``Choice([0, 1])`` accepts ``1.0`` and refuses ``True``.

    Parameters
    ----------
    choices : sequence
        Allowed values in the order to use in error messages.

    Raises
    ------
    TypeError
        If `choices` is a string, bytes, a bytearray or not a sequence.
    ValueError
        If the sequence is empty.

    Examples
    --------
    >>> mode = Choice(["fast", "full"])
    >>> mode("fast")
    """

    choices: tuple[object, ...]

    def __init__(self, choices: Sequence[object]) -> None:
        if not isinstance(choices, Sequence) or isinstance(
            choices, (str, bytes, bytearray)
        ):
            raise TypeError(
                "Pass choices as a sequence, such as Choice(['fast', 'full'])"
            )
        if not choices:
            raise ValueError("Choice requires at least one value")
        object.__setattr__(self, "choices", tuple(choices))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Choice):
            return NotImplemented
        return len(self.choices) == len(other.choices) and all(
            map(_same_choice, self.choices, other.choices)
        )

    def __call__(self, value: object) -> None:
        if not any(_same_choice(value, item) for item in self.choices):
            *first, last = map(repr, self.choices)
            allowed = f"{', '.join(first)} or {last}" if first else last
            raise ValueError(f"must be {allowed}")


def _is_number(value: object) -> TypeGuard[int | float]:
    """Check a converted value without rounding large integers to floats."""
    if isinstance(value, int):
        return not isinstance(value, bool)
    return isinstance(value, float) and math.isfinite(value)


@dataclass(frozen=True)
class Minimum:
    """Require a finite number greater than or equal to `minimum`.

    For example, ``field(validators=[Minimum(1)])`` requires at least one.
    """

    minimum: int | float

    def __post_init__(self) -> None:
        if not _is_number(self.minimum):
            raise ValueError("Minimum requires a finite number")

    def __call__(self, value: object) -> None:
        if not _is_number(value) or value < self.minimum:
            raise ValueError(f"must be a finite number at least {self.minimum!r}")


@dataclass(frozen=True)
class Maximum:
    """Require a finite number less than or equal to `maximum`.

    For example, ``Maximum(100)`` accepts 100 and refuses 101.
    """

    maximum: int | float

    def __post_init__(self) -> None:
        if not _is_number(self.maximum):
            raise ValueError("Maximum requires a finite number")

    def __call__(self, value: object) -> None:
        if not _is_number(value) or value > self.maximum:
            raise ValueError(f"must be a finite number at most {self.maximum!r}")


@dataclass(frozen=True)
class Range:
    """Require a finite number between `minimum` and `maximum`, inclusive.

    For example, ``Range(0, 1)`` accepts 0, 0.5 and 1. Equal endpoints
    allow a single number.
    """

    minimum: int | float
    maximum: int | float

    def __post_init__(self) -> None:
        if not _is_number(self.minimum) or not _is_number(self.maximum):
            raise ValueError("Range requires two finite numbers")
        if self.minimum > self.maximum:
            raise ValueError("Range minimum must not exceed its maximum")

    def __call__(self, value: object) -> None:
        if not _is_number(value) or not self.minimum <= value <= self.maximum:
            raise ValueError(
                f"must be a finite number between {self.minimum!r} and "
                f"{self.maximum!r} inclusive"
            )


@dataclass(frozen=True)
class CaseInsensitiveKeys:
    """Require a mapping to spell each name one way.

    Use it for names that a program reads without regard to case. Two keys
    that differ only in case are then one name given twice. The check changes
    no key. It compares the string keys of the mapping itself, not those of
    a mapping inside it.

    Examples
    --------
    >>> check = CaseInsensitiveKeys()
    >>> check({"xqcut": 30, "ickkw": 1})
    >>> check({"xqcut": 30, "XQCUT": 20})
    Traceback (most recent call last):
        ...
    ValueError: must use one spelling for each name, but has 'xqcut' and 'XQCUT'
    """

    before_conversion: ClassVar[bool] = True

    def __call__(self, value: Mapping[Any, Any]) -> None:
        spellings: dict[str, str] = {}
        for key in value:
            if not isinstance(key, str):
                continue
            first = spellings.setdefault(key.lower(), key)
            if first != key:
                raise ValueError(
                    "must use one spelling for each name, "
                    f"but has {first!r} and {key!r}"
                )
