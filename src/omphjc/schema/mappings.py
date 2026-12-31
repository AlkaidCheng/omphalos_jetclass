"""Combine mapping layers and match their keys."""

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, fields, is_dataclass
from typing import Any, ClassVar, NamedTuple, TypeVar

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


class NestedMapping(Mapping[_Key, _Value]):
    """Hold read-only entries, and merge nested mappings by key with ``|``.

    ``|`` returns a new mapping with the entries of both sides. Where both hold
    a mapping under one key, the two are merged in the same way. Any other value
    on the right replaces the one on the left::

        >>> limits = NestedMapping({"time": 10, "cpu": {"hard": 5, "soft": 3}})
        >>> limits | {"cpu": {"soft": 4}}
        {'time': 10, 'cpu': {'hard': 5, 'soft': 4}}

    The mappings inside it are read-only too, and later changes of the
    dictionaries it was made from do not reach it. It is equal to a dictionary
    with the same entries. A list or an object that it holds is not copied, and
    a :class:`Replace` inside it becomes a plain mapping. To clear a group in an
    update, write the update as a dictionary.

    Parameters
    ----------
    values : Mapping, optional
        The entries of the mapping.

    Attributes
    ----------
    max_depth : int
        The number of levels that ``|`` merges by key. With -1, the default, it
        merges at any depth. With 1 it merges the keys of the mapping itself and
        takes each value whole, and with 0 the right side replaces the left. A
        subclass sets another depth, and the class on the left decides.

    Raises
    ------
    TypeError
        If `values` is not a mapping.
    """

    max_depth: ClassVar[int] = -1

    def __init__(self, values: Mapping[_Key, _Value] | None = None) -> None:
        if values is None:
            values = {}
        if not isinstance(values, Mapping):
            raise TypeError(f"{type(self).__name__} needs a mapping, got {values!r}")
        self._entries: dict[_Key, Any] = {
            key: _read_only(value) for key, value in values.items()
        }

    def __getitem__(self, key: _Key) -> _Value:
        value: _Value = self._entries[key]
        return value

    def __iter__(self) -> Iterator[_Key]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __or__(self, other: Mapping[Any, Any]) -> "NestedMapping[Any, Any]":
        if not isinstance(other, Mapping):
            return NotImplemented
        return type(self)(merge_mappings(self, other, max_depth=self.max_depth))

    def __repr__(self) -> str:
        return repr(self._entries)


def _read_only(value: Any) -> Any:
    """Return a mapping as a `NestedMapping`, and any other value as it is."""
    if isinstance(value, Mapping) and type(value) is not NestedMapping:
        return NestedMapping(value)
    return value


class Replace(NestedMapping[_Key, _Value]):
    """Supply a complete mapping at a field or at any key inside it.

    On a field declared with ``merge=True``, a plain dictionary changes
    individual keys. For example, ``limits={"time": 10}`` keeps other bounds,
    while ``limits=Replace({"time": 10})`` sets only the time limit.
    ``limits={"cpu": Replace({})}`` clears just the CPU limits.

    A resolved field is complete. Copying the object or reading its record
    preserves the value even if the defaults change. Passing a new plain
    dictionary to `dataclasses.replace` updates the field's defaults again.

    Some entries of a complete mapping may have been worked out by the object
    rather than given to it. `derived` names them, and :meth:`given_entries`
    and :meth:`derived_entries` return the two parts. ``|`` updates the mapping
    as the field does and keeps the names. An entry on the right side is given,
    and replaces a derived entry whole::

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
        super().__init__(values)
        self.derived = frozenset(derived).intersection(self)

    def __or__(self, other: Mapping[Any, Any]) -> "Replace[Any, Any]":
        if not isinstance(other, Mapping):
            return NotImplemented
        names = self.derived.difference(other)
        if isinstance(other, Replace):
            return Replace({**self, **other}, derived=names | other.derived)
        merged = merge_mappings(self, other, max_depth=self.max_depth)
        return Replace(merged, derived=names)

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


class _Entry(NamedTuple):
    """An entry of a merge, under the last spelling of its key."""

    key: Any
    value: Any
    is_derived: bool


class _MergedEntries(dict[Any, _Entry]):
    """The entries that the layers so far have given, by the identity of the key.

    A nested mapping that later layers can still update is held as another
    object of this class. `is_complete` tells that a `Replace` started it.
    """

    def __init__(self, *, is_complete: bool = False) -> None:
        super().__init__()
        self.is_complete = is_complete

    def to_mapping(self) -> Mapping[Any, Any]:
        """Return the entries under their own keys, once all layers are applied."""
        result: dict[Any, Any] = {}
        for key, value, _ in self.values():
            if key in result:
                raise ValueError(
                    f"Key {key!r} would overwrite a different key in the result"
                )
            result[key] = (
                value.to_mapping() if isinstance(value, _MergedEntries) else value
            )
        if not self.is_complete:
            return result
        return Replace(
            result, derived=[entry.key for entry in self.values() if entry.is_derived]
        )


def merge_mappings(
    *layers: Mapping[Any, Any],
    integer_string_keys: bool = False,
    max_depth: int = NestedMapping.max_depth,
    place: str = "",
) -> Mapping[Any, Any]:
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
    max_depth : int, optional
        The number of levels to merge by key, as in
        :attr:`NestedMapping.max_depth`. Defaults to -1, any depth.
    place : str, optional
        The name of the mapping in error messages.

    Returns
    -------
    Mapping
        A new dictionary, or a `Replace` if one of the layers is complete. An
        entry stays derived until a later layer gives it.

    Raises
    ------
    ValueError
        If a layer repeats a key under the comparison rules or is cyclic.
    """
    keys = MappingKeys(integer_string_keys)
    parents: set[int] = set()

    def apply(
        base: _MergedEntries, layer: Mapping[Any, Any], where: str, depth: int
    ) -> _MergedEntries:
        """Accumulate entries by identity, retaining the last spelling for output."""
        if id(layer) in parents:
            raise ValueError(f"Cannot merge a cyclic mapping at `{where}`")
        replaces = isinstance(layer, Replace)
        if replaces or depth == 0:
            base = _MergedEntries(is_complete=replaces or base.is_complete)
        parents.add(id(layer))
        derived = layer.derived if isinstance(layer, Replace) else frozenset()
        for identity, key in keys.index(layer, where).items():
            value = layer[key]
            if depth not in (0, 1) and isinstance(value, Mapping):
                location = key_path(where, key)
                previous = base.get(identity)
                child = None
                if previous is not None and not previous.is_derived:
                    child = previous.value
                if (
                    is_dataclass(child)
                    and not isinstance(child, type)
                    and not isinstance(value, Replace)
                ):
                    inherited = {
                        f.name: getattr(child, f.name) for f in fields(child) if f.init
                    }
                    child = apply(_MergedEntries(), inherited, location, depth - 1)
                if not isinstance(child, _MergedEntries):
                    child = _MergedEntries()
                value = apply(child, value, location, depth - 1)
            base[identity] = _Entry(key, value, key in derived)
        parents.remove(id(layer))
        return base

    entries = _MergedEntries()
    for layer in layers:
        entries = apply(entries, layer, place, max_depth)
    return entries.to_mapping()
