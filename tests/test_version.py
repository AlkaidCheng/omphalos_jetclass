import operator
import random
import re
from itertools import pairwise
from typing import Any

import pytest

import omphjc
from omphjc.version import Version

# The order of PEP 440's example of every kind of release
# (https://peps.python.org/pep-0440/#summary-of-permitted-suffixes-and-relative-ordering).
PEP_440_ORDER = [
    "1.dev0",
    "1.0.dev456",
    "1.0a1",
    "1.0a2.dev456",
    "1.0a12.dev456",
    "1.0a12",
    "1.0b1.dev456",
    "1.0b2",
    "1.0b2.post345.dev456",
    "1.0b2.post345",
    "1.0rc1.dev456",
    "1.0rc1",
    "1.0",
    "1.0+abc.5",
    "1.0+abc.7",
    "1.0+5",
    "1.0.post456.dev34",
    "1.0.post456",
    "1.0.15",
    "1.1.dev1",
]

# Each spelling that PEP 440 reads, with its normalized text.
SPELLINGS = [
    ("3.1.1", "3.1.1"),
    ("8.312", "8.312"),
    ("2.9.18.1", "2.9.18.1"),
    ("0.1.dev514+gd4abdbeba.d20261205", "0.1.dev514+gd4abdbeba.d20261205"),
    (" v1.0 ", "1.0"),
    ("01.002", "1.2"),
    ("1!2.0", "1!2.0"),
    ("0!2.0", "2.0"),
    ("3.6.0_beta", "3.6.0b0"),
    ("1.0-alpha.1", "1.0a1"),
    ("1.0C1", "1.0rc1"),
    ("1.0preview2", "1.0rc2"),
    ("1.0-1", "1.0.post1"),
    ("1.0.rev2", "1.0.post2"),
    ("1.0.post", "1.0.post0"),
    ("1.0-DEV", "1.0.dev0"),
    ("1.0+Ubuntu-1_2", "1.0+ubuntu.1.2"),
]


def test_version_is_a_non_empty_string() -> None:
    assert isinstance(omphjc.__version__, str)
    assert omphjc.__version__


def test_the_version_of_omphjc_is_a_version() -> None:
    assert Version(omphjc.__version__).release


@pytest.mark.parametrize(("text", "normalized_text"), SPELLINGS)
def test_a_version_prints_in_the_normalized_form(
    text: str, normalized_text: str
) -> None:
    assert str(Version(text)) == normalized_text


def test_a_version_gives_its_parts() -> None:
    version = Version("1!2.0rc3.post4.dev5+abc.1")
    assert version.epoch == 1
    assert version.release == (2, 0)
    assert version.pre == ("rc", 3)
    assert version.post == 4
    assert version.dev == 5
    assert version.local == "abc.1"
    assert (version.major, version.minor, version.micro) == (2, 0, 0)


def test_a_plain_release_has_no_other_parts() -> None:
    version = Version("8.312")
    assert (version.epoch, version.pre, version.post, version.dev) == (
        0,
        None,
        None,
        None,
    )
    assert version.local is None
    assert (version.major, version.minor, version.micro) == (8, 312, 0)


@pytest.mark.parametrize(
    "text", ["", "3.x", "abc", "1.0.0-x.7.z.92", "1.0+", "1..0", "1.0 2"]
)
def test_text_that_is_not_a_version_is_refused(text: str) -> None:
    with pytest.raises(
        ValueError, match=f'^"{re.escape(text)}" is not a valid version$'
    ):
        Version(text)


def test_a_version_is_made_from_its_release_or_another_version() -> None:
    assert str(Version((3, 1, 1))) == "3.1.1"
    original = Version("1.0rc1+abc")
    copy = Version(original)
    assert copy == original
    assert str(copy) == "1.0rc1+abc"


@pytest.mark.parametrize("numbers", [(), (3, -1), (3, "1"), (True,), (3, 1.0)])
def test_a_tuple_that_is_not_a_release_is_refused(numbers: tuple[Any, ...]) -> None:
    with pytest.raises(ValueError, match="is not a release"):
        Version(numbers)


@pytest.mark.parametrize("value", [3.1, 3, None, [3, 1]])
def test_a_version_is_not_made_from_another_type(value: Any) -> None:
    with pytest.raises(TypeError, match="A version is made from its text"):
        Version(value)


def test_versions_are_ordered_as_pep_440_orders_them() -> None:
    versions = [Version(text) for text in PEP_440_ORDER]
    shuffled = versions.copy()
    random.Random(440).shuffle(shuffled)
    assert [str(version) for version in sorted(shuffled)] == PEP_440_ORDER
    for earlier, later in pairwise(versions):
        assert earlier < later
        assert earlier <= later
        assert later > earlier
        assert later >= earlier
        assert earlier != later


def test_the_order_is_that_of_packaging() -> None:
    packaging_version = pytest.importorskip("packaging.version")
    texts = PEP_440_ORDER + [text for text, _ in SPELLINGS]
    random.Random(440).shuffle(texts)
    ours = sorted(texts, key=Version)
    theirs = sorted(texts, key=packaging_version.Version)
    assert ours == theirs
    for text in texts:
        assert str(Version(text)) == str(packaging_version.Version(text))


def test_trailing_zeros_of_the_release_do_not_count() -> None:
    assert Version("2.0") == Version("2.0.0")
    assert hash(Version("2.0")) == hash(Version("2.0.0"))
    assert len({Version("2"), Version("2.0"), Version("2.0.0")}) == 1


def test_pythia_versions_order_as_pythia_counts() -> None:
    assert Version("8.245") < Version("8.309") < Version("8.312")


def test_a_version_compares_with_text_and_a_release() -> None:
    version = Version("3.1.1")
    assert version == "3.1.1"
    assert version == "v3.1.1.0"
    assert version == (3, 1, 1)
    assert version != "3.1.2"
    assert version > "3.1"
    assert version >= (3, 1)
    assert version < (3, 2)


def test_text_or_a_release_on_the_left_compares_with_a_version() -> None:
    version = Version("3.1.1")
    assert operator.lt("3.1", version)
    assert operator.gt((3, 2), version)
    assert operator.eq("3.1.1", version)


@pytest.mark.parametrize("other", ["3.x", (3, "1"), None, 3, 3.1, [3, 1, 1]])
def test_a_version_is_not_equal_to_what_is_not_a_version(other: Any) -> None:
    assert Version("3.1.1") != other
    assert (Version("3.1.1") == other) is False


def test_an_ordering_with_text_that_is_not_a_version_is_refused() -> None:
    with pytest.raises(ValueError, match='"3.x" is not a valid version'):
        _ = Version("3.1.1") < "3.x"


@pytest.mark.parametrize("other", [None, 3, 3.1, [3, 1]])
def test_an_ordering_with_another_type_is_refused(other: Any) -> None:
    with pytest.raises(TypeError):
        _ = Version("3.1.1") < other


def test_a_version_shows_its_text() -> None:
    assert repr(Version("v1.0-beta")) == "Version('1.0b0')"
