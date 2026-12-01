"""A block of settings in a file that users write, read key by key."""

from collections.abc import Mapping, Set
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Literal, TypeAlias, TypeVar

from omphjc.schema.path_field import PathField

Scalar: TypeAlias = bool | int | float | str
"""A single value of a setting: true or false, a number or a string."""

_T = TypeVar("_T")
_PathFieldT = TypeVar("_PathFieldT", bound=PathField)

# How a refusal names the whole file, and the type that a setting must have.
_WHOLE_FILE = "The file"
_TYPE_NAMES: dict[type, str] = {
    bool: "true or false",
    int: "an integer",
    float: "a number",
    str: "a string",
}


class _Default(Enum):
    """The default of a setting that a block must hold."""

    REQUIRED = "required"


@dataclass(frozen=True)
class SettingsBlock:
    """A mapping of settings, read key by key with the type of each value checked.

    A value of the wrong type is refused rather than converted, and the
    refusal names where the value is: the location of the block and the key.

    Parameters
    ----------
    location : str
        Where the block is in the file, such as ``"Process 'HToBB'"`` or
        ``"common: pythia"``. It is empty for the whole file.
    values : Mapping
        The mapping, as the file holds it.
    base_dir : Path
        The directory that a relative path of the file resolves against.

    Raises
    ------
    ValueError
        If `values` is not a mapping.
    """

    location: str
    values: Mapping[Any, Any]
    base_dir: Path

    def __post_init__(self) -> None:
        if not isinstance(self.values, Mapping):
            raise ValueError(f"{self._subject} must be a mapping, got {self.values!r}")

    def validate_keys(
        self,
        *,
        required: Set[str] = frozenset(),
        optional: Set[str] = frozenset(),
    ) -> None:
        """Refuse a block that lacks a required key or holds an unknown one.

        Raises
        ------
        ValueError
            If a key of `required` is absent, or the block holds a key that
            neither `required` nor `optional` names. The message names every
            such key.
        """
        missing = required - self.values.keys()
        unknown = self.values.keys() - required - optional
        if missing or unknown:
            raise self._key_error(missing, unknown)

    def value(
        self,
        key: str | int,
        kind: type[_T],
        default: _T | Literal[_Default.REQUIRED] = _Default.REQUIRED,
    ) -> _T:
        """Return the value under `key`, which must be of type `kind`.

        A boolean is not taken for an integer or a number, and an integer is
        taken for a number.

        Parameters
        ----------
        key : str or int
            The key of the value.
        kind : type
            The type that the value must have, such as ``str`` or ``int``.
        default : optional
            The value when the block lacks `key`. Without it, the key is
            required.

        Raises
        ------
        ValueError
            If the value is not of type `kind`, or the key is absent and has
            no default.
        """
        if key not in self.values:
            if default is _Default.REQUIRED:
                raise self._key_error({key}, set())
            return default
        found = self.values[key]
        expected = _TYPE_NAMES.get(kind, kind.__name__)
        # bool is a subclass of int, so isinstance alone would take True for an integer.
        if isinstance(found, bool) and kind is not bool:
            raise self._wrong_type(key, expected)
        if kind is float and isinstance(found, int):
            found = float(found)
        if isinstance(found, kind):
            return found
        raise self._wrong_type(key, expected)

    def scalar(self, key: str | int) -> Scalar:
        """Return the value under `key`: true or false, a number or a string.

        Raises
        ------
        KeyError
            If the block lacks `key`.
        ValueError
            If the value is of another type.
        """
        found = self.values[key]
        if isinstance(found, bool | int | float | str):
            return found
        raise self._wrong_type(key, "true or false, a number or a string")

    def scalars(self) -> dict[str, Scalar]:
        """Return every value of the block by its key, each checked by :meth:`scalar`."""
        return {str(key): self.scalar(key) for key in self.values}

    def strings(self, key: str) -> tuple[str, ...]:
        """Return the list of strings under `key`, empty when the key is absent.

        Raises
        ------
        ValueError
            If the value is not a list of strings.
        """
        found = self.values.get(key, [])
        if isinstance(found, list) and all(isinstance(item, str) for item in found):
            return tuple(found)
        raise self._wrong_type(key, "a list of strings")

    def block(self, key: str) -> "SettingsBlock":
        """Return the mapping under `key` as a block, empty when the key is absent.

        The location of the block names this block and `key`.

        Raises
        ------
        ValueError
            If the value is not a mapping.
        """
        return SettingsBlock(self._place(key), self.values.get(key, {}), self.base_dir)

    def path(self, key: str, path_class: type[_PathFieldT]) -> _PathFieldT | None:
        """Return the path under `key` as written, ``None`` when it is absent or empty.

        The setting is named by the location of the block and `key`, and a
        relative path resolves against :attr:`base_dir`. `path_class` is the
        class of a file path or of a directory path.

        Raises
        ------
        ValueError
            If the value is not a string.
        """
        if self.values.get(key) is None:
            return None
        raw_path = self.value(key, str)
        return path_class(self._place(key), raw_path, self.base_dir)

    @property
    def _subject(self) -> str:
        return self.location or _WHOLE_FILE

    def _place(self, key: str | int) -> str:
        return f"{self.location}: {key}" if self.location else str(key)

    def _key_error(self, missing: Set[Any], unknown: Set[Any]) -> ValueError:
        faults = []
        if missing:
            faults.append(
                f"lacks {_listed(missing, 'the required key', 'the required keys')}"
            )
        if unknown:
            faults.append(f"has {_listed(unknown, 'an unknown key', 'unknown keys')}")
        return ValueError(f"{self._subject} {', and '.join(faults)}")

    def _wrong_type(self, key: str | int, expected: str) -> ValueError:
        found = self.values.get(key)
        return ValueError(f"{self._place(key)} must be {expected}, got {found!r}")


def _listed(keys: Set[Any], one: str, many: str) -> str:
    """Name `keys` after `one` for a single key, or after `many` for several."""
    names = [repr(key) for key in sorted(keys, key=str)]
    if len(names) == 1:
        return f"{one} {names[0]}"
    return f"{many} {', '.join(names[:-1])} and {names[-1]}"
