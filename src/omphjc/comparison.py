"""Differences between what was found and what was expected, and their report."""

import operator
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

from omphjc.schema.mappings import MappingKeys
from omphjc.schema.schema import Schema, comparison_keys, comparison_rule

_ValueT = TypeVar("_ValueT")
_MemberT = TypeVar("_MemberT")


@dataclass(frozen=True)
class Difference:
    """One difference between what was found and its reference.

    omphjc finds differences when it compares

    - a card with its official reference;
    - a configuration file given to a project with the project's copy;
    - a task with its record, by its parameters and the fingerprints of its
      inputs;
    - a job with its ``job.json``.

    An item that only the reference holds is missing from what was found. An
    item that only what was found holds is unexpected.

    Parameters
    ----------
    item : str
        What differs, for example a module parameter, a decay chain or a
        parameter of a task.
    expected : str or None
        The reference value. It is ``None`` when the reference lacks the item.
    actual : str or None
        The value found. It is ``None`` when what was found lacks the item.
    """

    item: str
    expected: str | None
    actual: str | None

    @classmethod
    def between_mappings(
        cls,
        actual: Mapping[str, _ValueT],
        reference: Mapping[str, _ValueT],
        *,
        equal: Callable[[_ValueT, _ValueT], bool] = operator.eq,
        text: Callable[[_ValueT], str] = str,
        name: Callable[[str], str] = str,
    ) -> list["Difference"]:
        """Return one difference for each key with two different values.

        The differences come in the sorted order of the keys. A key that one
        mapping lacks has the value ``None`` there.

        Parameters
        ----------
        actual : Mapping[str, _ValueT]
            The values found, by key.
        reference : Mapping[str, _ValueT]
            The reference values, by key.
        equal : callable, optional
            Returns whether two values are equal. Defaults to ``==``.
        text : callable, optional
            Returns a value as a difference writes it. Defaults to
            :class:`str`.
        name : callable, optional
            Returns the item name of a key. Defaults to the key.
        """
        differences = []
        for key in sorted(actual.keys() | reference.keys()):
            in_both = key in actual and key in reference
            if in_both and equal(actual[key], reference[key]):
                continue
            expected, found = (
                text(values[key]) if key in values else None
                for values in (reference, actual)
            )
            differences.append(cls(name(key), expected, found))
        return differences

    @classmethod
    def between_nested_mappings(
        cls,
        actual: Mapping[str, Any],
        reference: Mapping[str, Any],
        *,
        schema: type[Schema] | None = None,
    ) -> list["Difference"]:
        """Return the differences between two nested mappings, value by value.

        When both mappings hold a mapping under the same key, these two inner
        mappings are compared in the same way. A difference inside them is
        named by the dotted path of its keys, such as
        ``pythia_settings.Main:timesAllowErrors``.

        A field comparator decides equality for its entire value. Other
        fields use :meth:`JSONFile.values_equal`, so ``True`` and ``1`` differ.
        Match mapping keys by the field's rules before reporting missing,
        unexpected or changed values. A custom comparator takes precedence.

        Parameters
        ----------
        actual : Mapping[str, Any]
            The values found, by key.
        reference : Mapping[str, Any]
            The reference values, by key.
        schema : type of Schema, optional
            Read field comparators from this class and its nested schemas.
        """

        # The formats package also uses Difference when reading YAML.
        from omphjc.formats.json_file import JSONFile

        def compare(
            found: Any,
            expected: Any,
            path: str,
            kind: Any,
            comparator: Callable[[Any, Any], bool] | None = None,
            keys: MappingKeys | None = None,
        ) -> Iterator[Difference]:
            if (
                comparator is None
                and isinstance(found, Mapping)
                and isinstance(expected, Mapping)
            ):
                if keys:
                    expected = keys.aligned(expected, found, path)
                for key in sorted(found.keys() | expected.keys()):
                    name = f"{path}.{key}" if path else str(key)
                    if key not in found:
                        yield cls(name, str(expected[key]), None)
                    elif key not in expected:
                        yield cls(name, None, str(found[key]))
                    else:
                        rule = comparison_rule(kind, key)
                        yield from compare(
                            found[key],
                            expected[key],
                            name,
                            *rule,
                            keys=comparison_keys(kind, key, keys),
                        )
            elif (
                comparator is None
                and kind is not None
                and isinstance(found, list | tuple)
                and isinstance(expected, list | tuple)
                and len(found) == len(expected)
            ):
                for index, (left, right) in enumerate(
                    zip(found, expected, strict=True)
                ):
                    yield from compare(
                        left, right, f"{path}[{index}]", *comparison_rule(kind, index)
                    )
            else:
                equal = JSONFile.values_equal if comparator is None else comparator
                if not equal(found, expected):
                    yield cls(path, str(expected), str(found))

        return list(compare(actual, reference, "", schema))

    @classmethod
    def between_collections(
        cls,
        actual: Collection[_MemberT],
        reference: Collection[_MemberT],
        *,
        item: str,
        text: Callable[[_MemberT], str] = str,
    ) -> list["Difference"]:
        """Return one difference for each member that only one collection holds.

        The members that only `reference` holds come first, in the order of
        `reference`. The members that only `actual` holds follow, in the order
        of `actual`.

        The value of a difference is the member. It is the expected value when
        `reference` holds the member, and the actual value when `actual` holds
        it.

        Parameters
        ----------
        actual : Collection[_MemberT]
            The members found.
        reference : Collection[_MemberT]
            The reference members.
        item : str
            The item name of every difference. It says what a member is, such
            as ``"decay"``.
        text : callable, optional
            Returns a member as a difference writes it. Defaults to
            :class:`str`.
        """
        return [
            *(
                cls(item, text(member), None)
                for member in reference
                if member not in actual
            ),
            *(
                cls(item, None, text(member))
                for member in actual
                if member not in reference
            ),
        ]

    @staticmethod
    def format_lines(
        differences: Iterable["Difference"], *, indent: int = 0, prefix: str = ""
    ) -> str:
        """Return `differences` as lines of text, one difference a line.

        Each line holds `indent` spaces, then `prefix`, then the difference.
        The lines are joined by line breaks, with none before the first line
        or after the last::

            lines = Difference.format_lines(differences, indent=2)
            raise ValueError(f"{path} differs from its reference:\n{lines}")

        Parameters
        ----------
        differences : Iterable[Difference]
            The differences, in the order of the lines.
        indent : int, optional
            The number of spaces at the start of each line. Defaults to 0.
        prefix : str, optional
            The text before each difference, after the spaces, such as the
            name of the process that it belongs to. Defaults to no text.
        """
        start = " " * indent + prefix
        return "\n".join(f"{start}{difference}" for difference in differences)

    def __str__(self) -> str:
        """Return the difference as one line of a report."""
        if self.actual is None:
            return f"missing {self.item}: {self.expected}"
        if self.expected is None:
            return f"unexpected {self.item}: {self.actual}"
        return f"{self.item}: expected {self.expected}, got {self.actual}"
