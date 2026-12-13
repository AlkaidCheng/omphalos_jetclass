import random
import sys
from collections.abc import Iterable
from itertools import pairwise

import numpy as np
import pytest

from omphjc.integer_ranges import IntegerRanges


@pytest.mark.parametrize(
    ("text", "ranges"),
    [
        ("7", (range(7, 8),)),
        ("1-500", (range(1, 501),)),
        ("501-520,640", (range(501, 521), range(640, 641))),
        (" 3, 1 - 2 ,7", (range(1, 4), range(7, 8))),
        ("0", (range(0, 1),)),
        ("", ()),
        (" ", ()),
    ],
)
def test_a_set_is_read_from_its_text(text: str, ranges: tuple[range, ...]) -> None:
    assert IntegerRanges(text).ranges == ranges


@pytest.mark.parametrize(
    "value",
    [
        [640, range(1, 501)],
        [range(1, 300), range(300, 501), 640, 640],
        [range(200, 501), range(1, 250), range(640, 641), range(5, 5)],
        np.array([640, *range(1, 501)]),
        iter([640, *range(1, 501)]),
    ],
)
def test_ranges_that_overlap_or_follow_one_another_are_kept_as_one(
    value: Iterable[int | range],
) -> None:
    ranges = IntegerRanges(value)
    assert ranges.ranges == (range(1, 501), range(640, 641))
    assert ranges == IntegerRanges("1-500,640")
    assert hash(ranges) == hash(IntegerRanges("1-500,640"))


def test_one_range_is_a_set() -> None:
    assert IntegerRanges(range(1, 501)).ranges == (range(1, 501),)
    assert IntegerRanges(range(5, 5)).ranges == ()


def test_a_set_is_made_from_another_without_listing_its_integers() -> None:
    ranges = IntegerRanges(range(1, 10**12))
    assert IntegerRanges(ranges) == ranges


def test_a_range_with_a_step_is_taken_integer_by_integer() -> None:
    assert str(IntegerRanges(range(1, 10, 2))) == "1,3,5,7,9"
    assert str(IntegerRanges([range(6, 0, -1)])) == "1-6"


def test_a_set_gives_its_text_its_integers_and_their_number() -> None:
    ranges = IntegerRanges([640, range(1, 4)])
    assert str(ranges) == "1-3,640"
    assert repr(ranges) == "IntegerRanges('1-3,640')"
    assert list(ranges) == [1, 2, 3, 640]
    assert len(ranges) == 4
    assert IntegerRanges(str(ranges)) == ranges


def test_an_empty_set_has_no_integer_and_an_empty_text() -> None:
    empty = IntegerRanges()
    assert not empty
    assert len(empty) == 0
    assert list(empty) == []
    assert str(empty) == ""
    assert 1 not in empty
    assert empty == IntegerRanges("")


def test_a_set_is_true_when_it_holds_an_integer_however_many() -> None:
    assert not IntegerRanges()
    assert IntegerRanges("7")
    too_many_to_count = IntegerRanges(range(1, sys.maxsize + 2))
    assert too_many_to_count
    with pytest.raises(OverflowError):
        len(too_many_to_count)


def test_a_set_tells_whether_it_holds_an_integer() -> None:
    ranges = IntegerRanges("1-500,640")
    assert all(integer in ranges for integer in (1, 250, 500, 640))
    assert all(integer not in ranges for integer in (0, 501, 639, 641, -1))
    assert np.int64(250) in ranges
    assert np.int64(501) not in ranges
    assert "1" not in ranges
    assert 1.0 not in ranges


def test_two_sets_are_joined() -> None:
    joined = IntegerRanges("1-500,640") | IntegerRanges(range(501, 640))
    assert joined == IntegerRanges("1-640")
    assert IntegerRanges("1-3") | IntegerRanges() == IntegerRanges("1-3")


@pytest.mark.parametrize(
    ("removed", "remaining"),
    [
        ("", "10-20,30-40"),
        ("1-5,21-29,50", "10-20,30-40"),
        ("10-20", "30-40"),
        ("1-100", ""),
        ("13-15", "10-12,16-20,30-40"),
        ("5-12,18-33,40", "13-17,34-39"),
        ("10,12,14,31-39", "11,13,15-20,30,40"),
    ],
)
def test_the_integers_of_one_set_are_taken_out_of_another(
    removed: str, remaining: str
) -> None:
    assert IntegerRanges("10-20,30-40") - IntegerRanges(removed) == IntegerRanges(
        remaining
    )


def test_sets_agree_with_the_sets_of_python() -> None:
    random.seed(7)
    for _ in range(500):
        first = {random.randrange(40) for _ in range(random.randrange(25))}
        second = {random.randrange(40) for _ in range(random.randrange(25))}
        first_ranges, second_ranges = IntegerRanges(first), IntegerRanges(second)
        assert set(first_ranges | second_ranges) == first | second
        assert set(first_ranges - second_ranges) == first - second
        assert list(first_ranges) == sorted(first)
        assert [n for n in range(-2, 42) if n in first_ranges] == sorted(first)
        for item, later in pairwise(first_ranges.ranges):
            assert item.stop < later.start


def test_a_set_equals_only_a_set_and_joins_only_a_set() -> None:
    ranges = IntegerRanges("1-3")
    assert ranges != {1, 2, 3}
    assert ranges != "1-3"
    with pytest.raises(TypeError):
        ranges | {4}  # type: ignore[operator]
    with pytest.raises(TypeError):
        ranges - {1}  # type: ignore[operator]


@pytest.mark.parametrize("text", ["a", "1,,2", "1-", "-3", "1-2-3", "1.5", "1-5,a"])
def test_text_with_an_item_that_is_no_integer_and_no_range_is_refused(
    text: str,
) -> None:
    with pytest.raises(ValueError, match="is neither an integer nor a range"):
        IntegerRanges(text)


def test_a_refusal_names_the_item_and_how_to_write_it() -> None:
    with pytest.raises(ValueError) as refused:
        IntegerRanges("1-5,a")
    assert str(refused.value) == (
        '"a" is neither an integer nor a range of integers. Write integers and '
        "ranges separated by commas, such as 1-500,640."
    )
    with pytest.raises(ValueError) as refused:
        IntegerRanges("1,5-3")
    assert str(refused.value) == (
        'The range "5-3" ends before it starts. Write the smaller integer first, '
        "as in 3-5."
    )
