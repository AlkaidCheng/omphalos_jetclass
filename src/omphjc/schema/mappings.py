"""Combine mapping layers and match their keys."""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from typing import Any, TypeVar

_Key = TypeVar("_Key")
_Value = TypeVar("_Value")
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def key_path(place: str, key: object) -> str:
    """Return the place of the value under `key` of the mapping at `place`.

    A place is written as a TOML key path, such as ``common.run_card``: the
    keys from the top of the file, joined by dots. A key of letters, digits,
    ``_`` and ``-`` is written as it is, and any other key as a quoted
    string, as in ``processes."my process"``, with the escapes of a TOML
    basic string for a quotation mark, a backslash and a control character.

    Parameters
    ----------
    place : str
        The key path of the mapping, empty for the top of the file.
    key : object
        The key of the value in that mapping.
    """
    name = str(key)
    if not _BARE_KEY.fullmatch(name):
        # JSON escapes what a TOML basic string escapes, except DEL.
        name = json.dumps(name, ensure_ascii=False).replace("\x7f", "\\u007f")
    return f"{place}.{name}" if place else name


def place_subject(place: str) -> str:
    """Return `place` as the subject of a message.

    The key path is written between backticks, and an empty place, the whole
    file, as "The file".
    """
    return f"`{place}`" if place else "The file"


class Replace(dict[_Key, _Value]):
    """Supply a complete mapping at a field or at any key inside it.

    On a field declared with ``merge=True``, a plain dictionary changes
    individual keys. For example, ``limits={"time": 10}`` keeps other bounds,
    while ``limits=Replace({"time": 10})`` sets only the time limit.
    ``limits={"cpu": Replace({})}`` clears just the CPU limits.

    A resolved field is complete. Copying the object or reading its record
    preserves the value even if the defaults change. Passing a new plain
    dictionary to `dataclasses.replace` updates the field's defaults again.

    Some entries of a complete mapping may have been worked out by the object
    rather than given to it. `derived` names them, :meth:`given_entries` and
    :meth:`derived_entries` return the two parts, and ``|`` keeps the names.
    An entry that ``|`` changes is given::

        >>> limits = Replace({"time": 10, "memory": 4}, derived=["memory"])
        >>> limits.given_entries(), limits.derived_entries()
        ({'time': 10}, {'memory': 4})
        >>> (limits | {"time": 20}).derived
        frozenset({'memory'})
        >>> (limits | {"memory": 8}).derived
        frozenset()

    Parameters
    ----------
    values : Mapping, optional
        The entries of the mapping.
    derived : Iterable, optional
        The keys of the entries that were worked out. A key without an entry
        is left out.

    Attributes
    ----------
    derived : frozenset
        The keys of the entries that were worked out.
    """

    def __init__(
        self,
        values: Mapping[_Key, _Value] | None = None,
        *,
        derived: Iterable[_Key] = (),
    ) -> None:
        super().__init__({} if values is None else values)
        self.derived = frozenset(derived).intersection(self)

    def __or__(self, other: Mapping[Any, Any]) -> "Replace[Any, Any]":
        if not isinstance(other, Mapping):
            return NotImplemented
        names = self.derived.difference(other)
        if isinstance(other, Replace):
            names |= other.derived
        return Replace({**self, **other}, derived=names)

    def given_entries(self) -> dict[_Key, _Value]:
        """Return the entries that were given, without the derived ones."""
        return {key: self[key] for key in self if key not in self.derived}

    def derived_entries(self) -> dict[_Key, _Value]:
        """Return the entries that were worked out."""
        return {key: self[key] for key in self if key in self.derived}

    def __repr__(self) -> str:
        entries = super().__repr__()
        if not self.derived:
            return entries
        names = [key for key in self if key in self.derived]
        return f"Replace({entries}, derived={names})"


def integer_key(key: Any) -> Any:
    """Read a decimal string as an integer and keep other keys as written.

    A JSON object always has string keys. A mapping with integer keys may
    therefore receive both ``25`` and ``"25"`` for the same entry.
    """
    if isinstance(key, str) and re.fullmatch(r"-?[0-9]+", key):
        return int(key)
    return key


@dataclass(frozen=True)
class MappingKeys:
    """Match the keys of a field the same way in a merge and in a saved record."""

    integer_strings: bool = False

    def identity(self, key: Any) -> Any:
        """Return the key used for lookup, leaving the original spelling intact."""
        if self.integer_strings:
            key = integer_key(key)
            # Python equates True and 1.0 with 1. Only integers match "1".
            return type(key), key
        return key

    def index(self, layer: Mapping[Any, Any], place: str) -> dict[Any, Any]:
        """Keep the spelling of each key and reject duplicates within this layer."""
        names: dict[Any, Any] = {}
        for key in layer:
            identity = self.identity(key)
            if identity in names:
                subject = f"`{place}`" if place else "The mapping"
                raise ValueError(
                    f"{subject} gives the same key twice, as {names[identity]!r} "
                    f"and {key!r}. Combine the entries under one key."
                )
            names[identity] = key
        return names

    def aligned(
        self, previous: Mapping[Any, Any], current: Mapping[Any, Any], place: str
    ) -> dict[Any, Any]:
        """Return previous values under matching names from the current request."""
        names = self.index(current, place)
        return {
            names.get(identity, key): previous[key]
            for identity, key in self.index(previous, place).items()
        }


def merge_mappings(
    *layers: Mapping[Any, Any],
    integer_string_keys: bool = False,
    recursive: bool = True,
    place: str = "",
) -> dict[Any, Any]:
    """Combine mappings from left to right without modifying the inputs.

    Parameters
    ----------
    *layers : mapping
        Later values win at each key. A `Replace` mapping discards earlier
        values at its level. Scalars and sequences replace earlier values.
        A mapping can update the constructor fields of a nested dataclass.
    integer_string_keys : bool, optional
        Match decimal strings to integers, including quoted keys in YAML
        or JSON. Booleans and floats do not match decimal strings.
    recursive : bool, optional
        Merge nested mappings by key. If false, replace each nested value.
    place : str, optional
        The name of the mapping in error messages.

    Returns
    -------
    dict
        A new mapping. A complete mapping stays complete across merges, and
        an entry stays derived until a later layer gives it.

    Raises
    ------
    ValueError
        If a layer repeats a key under the comparison rules or is cyclic.
    """
    keys = MappingKeys(integer_string_keys)
    parents: set[int] = set()

    def apply(
        base: dict[Any, Any], layer: Mapping[Any, Any], where: str
    ) -> dict[Any, Any]:
        """Accumulate entries by identity, retaining the last spelling for output."""
        if id(layer) in parents:
            raise ValueError(f"Cannot merge a cyclic mapping at `{where}`")
        if isinstance(layer, Replace):
            base = Replace()
        parents.add(id(layer))
        derived = layer.derived if isinstance(layer, Replace) else frozenset()
        for identity, key in keys.index(layer, where).items():
            value = layer[key]
            if recursive and isinstance(value, Mapping):
                location = key_path(where, key)
                child = base.get(identity, (None, None, False))[1]
                if (
                    is_dataclass(child)
                    and not isinstance(child, type)
                    and not isinstance(value, Replace)
                ):
                    inherited = {
                        f.name: getattr(child, f.name) for f in fields(child) if f.init
                    }
                    child = apply({}, inherited, location)
                value = apply(child if isinstance(child, dict) else {}, value, location)
            base[identity] = key, value, key in derived
        parents.remove(id(layer))
        return base

    entries: dict[Any, Any] = {}
    for layer in layers:
        entries = apply(entries, layer, place)
    return _resolved(entries, recursive)


def _resolved(entries: dict[Any, Any], recursive: bool) -> dict[Any, Any]:
    """Restore the original keys once, after all layers have been applied."""
    result: dict[Any, Any] = {}
    for key, value, _ in entries.values():
        if key in result:
            raise ValueError(
                f"Key {key!r} would overwrite a different key in the result"
            )
        result[key] = (
            _resolved(value, recursive)
            if recursive and isinstance(value, dict)
            else value
        )
    if isinstance(entries, Replace):
        names = [key for key, _, is_derived in entries.values() if is_derived]
        return Replace(result, derived=names)
    return result
