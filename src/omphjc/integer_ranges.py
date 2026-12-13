"""IntegerRanges, a set of integers kept as ranges of consecutive integers."""

import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from itertools import chain
from numbers import Integral

# One item of the text of a set: an integer, or the first and the last integer
# of a range joined by "-".
_ITEM_PATTERN = re.compile(r"\s*([0-9]+)\s*(?:-\s*([0-9]+)\s*)?")


class IntegerRanges:
    """A set of integers, kept as ranges of consecutive integers.

    A set is made from its text, such as ``IntegerRanges("1-500,640")``, from
    a range, from another set, or from integers and ranges in any order, such
    as ``IntegerRanges([640, range(1, 501)])``. Ranges that overlap or follow
    one another are kept as one, so a set of many consecutive integers stays
    small, and two sets of the same integers are equal.

    The text of a set is its integers and ranges separated by commas, in
    ascending order, with a range written as its first and its last integer
    joined by ``-``. ``str`` gives this text, which is empty for an empty
    set. Only integers that are not negative can be read from text.

    ``in`` tells whether an integer is in the set, a NumPy integer included,
    ``len`` counts the integers and a loop gives them in ascending order.
    ``|`` gives the integers of either of two sets and ``-`` those of the
    first that are not in the second. A set is true when it holds an
    integer. Its truth does not count them, so it is known for a set too
    large for ``len``, which raises :class:`OverflowError` above
    ``sys.maxsize`` integers as it does for a :class:`range`.

    Parameters
    ----------
    value : str or range or IntegerRanges or iterable of int and range, optional
        The text of the set, one range, another set, or integers and ranges.
        A range with a step other than one is taken integer by integer. The
        set is empty when nothing is given.

    Attributes
    ----------
    ranges : tuple of range
        The ranges of the set, in ascending order. Each has the step one, at
        least one integer, and a gap before the next.

    Raises
    ------
    ValueError
        If `value` is text with an item that is neither an integer nor a
        range, or with a range whose last integer is smaller than its first.

    Examples
    --------
    >>> jobs = IntegerRanges("1-500,640")
    >>> 500 in jobs, 501 in jobs, len(jobs)
    (True, False, 501)
    >>> str(IntegerRanges("1-600") - jobs)
    '501-600'
    >>> str(jobs | IntegerRanges(range(501, 640)))
    '1-640'
    """

    __slots__ = ("ranges",)

    ranges: tuple[range, ...]

    def __init__(self, value: "str | range | Iterable[int | range]" = ()) -> None:
        if isinstance(value, str):
            items: Iterable[int | range] = self._read_text(value)
        elif isinstance(value, range):
            items = [value]
        elif isinstance(value, IntegerRanges):
            items = value.ranges
        else:
            items = value
        merged: list[range] = []
        for item in sorted(self._consecutive(items), key=lambda item: item.start):
            if not merged or item.start > merged[-1].stop:
                merged.append(item)
            elif item.stop > merged[-1].stop:
                merged[-1] = range(merged[-1].start, item.stop)
        self.ranges = tuple(merged)

    @staticmethod
    def _read_text(text: str) -> list[range]:
        ranges: list[range] = []
        if not text.strip():
            return ranges
        for item in text.split(","):
            match = _ITEM_PATTERN.fullmatch(item)
            if match is None:
                raise ValueError(
                    f'"{item.strip()}" is neither an integer nor a range of '
                    "integers. Write integers and ranges separated by commas, "
                    "such as 1-500,640."
                )
            first, last = int(match[1]), int(match[2] or match[1])
            if last < first:
                raise ValueError(
                    f'The range "{item.strip()}" ends before it starts. Write '
                    f"the smaller integer first, as in {last}-{first}."
                )
            ranges.append(range(first, last + 1))
        return ranges

    @staticmethod
    def _consecutive(items: "Iterable[int | range]") -> Iterator[range]:
        """Yield `items` as ranges with the step one and at least one integer."""
        for item in items:
            if not isinstance(item, range):
                yield range(item, item + 1)
            elif item.step != 1:
                yield from (range(integer, integer + 1) for integer in item)
            elif item:
                yield item

    def __contains__(self, value: object) -> bool:
        if not isinstance(value, Integral):
            return False
        integer = int(value)
        index = bisect_right(self.ranges, integer, key=lambda item: item.start) - 1
        return index >= 0 and integer < self.ranges[index].stop

    def __bool__(self) -> bool:
        return bool(self.ranges)

    def __iter__(self) -> Iterator[int]:
        return chain.from_iterable(self.ranges)

    def __len__(self) -> int:
        return sum(len(item) for item in self.ranges)

    def __or__(self, other: "IntegerRanges") -> "IntegerRanges":
        if not isinstance(other, IntegerRanges):
            return NotImplemented
        return IntegerRanges((*self.ranges, *other.ranges))

    def __sub__(self, other: "IntegerRanges") -> "IntegerRanges":
        if not isinstance(other, IntegerRanges):
            return NotImplemented
        removed = other.ranges
        remaining = []
        index = 0
        for item in self.ranges:
            start = item.start
            # Both sets are in ascending order, so a range of `other` that
            # ends before this one starts is before every later one too.
            while index < len(removed) and removed[index].stop <= start:
                index += 1
            overlapping = index
            while overlapping < len(removed) and removed[overlapping].start < item.stop:
                if removed[overlapping].start > start:
                    remaining.append(range(start, removed[overlapping].start))
                start = removed[overlapping].stop
                overlapping += 1
            if start < item.stop:
                remaining.append(range(start, item.stop))
        return IntegerRanges(remaining)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, IntegerRanges):
            return NotImplemented
        return self.ranges == other.ranges

    def __hash__(self) -> int:
        return hash(self.ranges)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self)!r})"

    def __str__(self) -> str:
        return ",".join(
            str(item[0]) if len(item) == 1 else f"{item[0]}-{item[-1]}"
            for item in self.ranges
        )
