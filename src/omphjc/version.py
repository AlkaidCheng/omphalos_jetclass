"""Version, the version of a piece of software as PEP 440 writes it."""

import re
from typing import Any, NamedTuple

# The text of a version: the pattern of PEP 440, which also reads the other
# spellings that its normalization rules name, such as a leading "v", "alpha"
# for "a" or "-" for "."
# (https://peps.python.org/pep-0440/#appendix-b-parsing-version-strings-with-regular-expressions).
_VERSION_PATTERN = re.compile(
    r"""
    \s*
    v?
    (?:(?P<epoch>[0-9]+)!)?
    (?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>
        [-_.]?
        (?P<pre_label>a|b|c|rc|alpha|beta|pre|preview)
        [-_.]?
        (?P<pre_number>[0-9]+)?
    )?
    (?P<post>
        -(?P<implicit_post_number>[0-9]+)
        |
        [-_.]?
        (?:post|rev|r)
        [-_.]?
        (?P<post_number>[0-9]+)?
    )?
    (?P<dev>
        [-_.]?
        dev
        [-_.]?
        (?P<dev_number>[0-9]+)?
    )?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?
    \s*
    """,
    re.VERBOSE | re.IGNORECASE | re.ASCII,
)

# The normalized label of each spelling of a pre-release, and the labels in the
# order of their releases
# (https://peps.python.org/pep-0440/#pre-release-spelling).
_PRE_RELEASE_LABELS = {
    "a": "a",
    "alpha": "a",
    "b": "b",
    "beta": "b",
    "c": "rc",
    "pre": "rc",
    "preview": "rc",
    "rc": "rc",
}
_PRE_RELEASE_ORDER = ("a", "b", "rc")


class _Parts(NamedTuple):
    epoch: int
    release: tuple[int, ...]
    pre: tuple[str, int] | None
    post: int | None
    dev: int | None
    local: str | None


class Version:
    """A version of a piece of software, as PEP 440 writes it.

    A version is made from its text, such as ``Version("3.1.1")``, from the
    numbers of its release, such as ``Version((3, 1, 1))``, or from another
    version. The text may use any spelling that PEP 440 reads, and ``str``
    gives it in the normalized form: ``Version("v3.6.0-beta")`` prints as
    ``3.6.0b0``.

    Versions are ordered as PEP 440 orders them. Trailing zeros of the
    release do not count, so ``2.0`` equals ``2.0.0``. A development release
    comes before the pre-releases of its release, a pre-release before its
    release, and a post-release after it.

    A version also compares with text and with a tuple of release numbers,
    which are read as versions first: ``Version("3.1.1") >= (3, 1)`` holds.
    ``==`` gives ``False`` for text that is not a version and for a value of
    any other type. An ordering raises the ``ValueError`` of text that is not
    a version, and a ``TypeError`` for a value of any other type. A version
    and its text are equal but have different hashes, so a set of versions
    does not find a string.

    Parameters
    ----------
    value : str or tuple of int or Version
        The text of the version, the numbers of its release, or a version.

    Raises
    ------
    ValueError
        If `value` is text that is not a valid version, or a tuple that is
        not one or more non-negative integers.
    TypeError
        If `value` is of another type.

    Examples
    --------
    >>> Version("8.312") > "8.245"
    True
    >>> Version("1.0rc1") < Version("1.0") < Version("1.0.post1")
    True
    >>> Version("0.1.dev514+gd4abdbeba").local
    'gd4abdbeba'
    """

    __slots__ = ("_parts", "_key")

    _parts: _Parts
    _key: tuple[Any, ...]

    def __init__(self, value: "str | tuple[int, ...] | Version") -> None:
        if isinstance(value, Version):
            parts = value._parts
        elif isinstance(value, str):
            parts = self._read_text(value)
        elif isinstance(value, tuple):
            parts = _Parts(0, self._read_release(value), None, None, None, None)
        else:
            raise TypeError(
                "A version is made from its text, the numbers of its release or "
                f"another version, not from a {type(value).__name__}"
            )
        self._parts = parts
        self._key = _order_key(parts)

    @classmethod
    def _read_text(cls, text: str) -> _Parts:
        match = _VERSION_PATTERN.fullmatch(text)
        if match is None:
            raise ValueError(f'"{text}" is not a valid version')
        pre = None
        if match["pre"]:
            label = _PRE_RELEASE_LABELS[match["pre_label"].lower()]
            pre = (label, int(match["pre_number"] or 0))
        post = None
        if match["post"]:
            post = int(match["implicit_post_number"] or match["post_number"] or 0)
        local = None
        if match["local"]:
            local = re.sub(r"[-_]", ".", match["local"].lower())
        return _Parts(
            epoch=int(match["epoch"] or 0),
            release=tuple(int(number) for number in match["release"].split(".")),
            pre=pre,
            post=post,
            dev=int(match["dev_number"] or 0) if match["dev"] else None,
            local=local,
        )

    @staticmethod
    def _read_release(numbers: tuple[Any, ...]) -> tuple[int, ...]:
        is_release = bool(numbers) and all(
            isinstance(number, int) and not isinstance(number, bool) and number >= 0
            for number in numbers
        )
        if not is_release:
            raise ValueError(
                f"{numbers!r} is not a release: one or more non-negative integers"
            )
        return numbers

    @property
    def epoch(self) -> int:
        """The epoch, 0 unless the text starts with one, as ``1!2.0``."""
        return self._parts.epoch

    @property
    def release(self) -> tuple[int, ...]:
        """The numbers of the release, as ``(3, 1, 1)``."""
        return self._parts.release

    @property
    def major(self) -> int:
        """The first number of the release."""
        return self.release[0]

    @property
    def minor(self) -> int:
        """The second number of the release, 0 when it has one number."""
        return self.release[1] if len(self.release) > 1 else 0

    @property
    def micro(self) -> int:
        """The third number of the release, 0 when it has fewer."""
        return self.release[2] if len(self.release) > 2 else 0

    @property
    def pre(self) -> tuple[str, int] | None:
        """The pre-release, as ``("rc", 1)``, its label ``a``, ``b`` or ``rc``."""
        return self._parts.pre

    @property
    def post(self) -> int | None:
        """The number of the post-release, as 1 for ``1.0.post1``."""
        return self._parts.post

    @property
    def dev(self) -> int | None:
        """The number of the development release, as 3 for ``1.0.dev3``."""
        return self._parts.dev

    @property
    def local(self) -> str | None:
        """The local label, as ``"ubuntu.1"`` for ``1.0+ubuntu.1``."""
        return self._parts.local

    def __str__(self) -> str:
        parts = self._parts
        text = ".".join(str(number) for number in parts.release)
        if parts.epoch:
            text = f"{parts.epoch}!{text}"
        if parts.pre is not None:
            text += f"{parts.pre[0]}{parts.pre[1]}"
        if parts.post is not None:
            text += f".post{parts.post}"
        if parts.dev is not None:
            text += f".dev{parts.dev}"
        if parts.local is not None:
            text += f"+{parts.local}"
        return text

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self)!r})"

    def __hash__(self) -> int:
        return hash(self._key)

    def __eq__(self, other: object) -> bool:
        try:
            other_key = self._key_of(other)
        except ValueError:
            return False
        return NotImplemented if other_key is None else self._key == other_key

    def __lt__(self, other: object) -> bool:
        other_key = self._key_of(other)
        return NotImplemented if other_key is None else self._key < other_key

    def __le__(self, other: object) -> bool:
        other_key = self._key_of(other)
        return NotImplemented if other_key is None else self._key <= other_key

    def __gt__(self, other: object) -> bool:
        other_key = self._key_of(other)
        return NotImplemented if other_key is None else self._key > other_key

    def __ge__(self, other: object) -> bool:
        other_key = self._key_of(other)
        return NotImplemented if other_key is None else self._key >= other_key

    def _key_of(self, other: object) -> tuple[Any, ...] | None:
        """Return the order key of `other` read as a version, or ``None`` for another type."""
        if isinstance(other, Version):
            return other._key
        if isinstance(other, (str, tuple)):
            return type(self)(other)._key
        return None


def _order_key(parts: _Parts) -> tuple[Any, ...]:
    """Return a key whose order is that of the versions, as PEP 440 states it.

    https://peps.python.org/pep-0440/#summary-of-permitted-suffixes-and-relative-ordering
    """
    release = list(parts.release)
    while release and release[-1] == 0:
        release.pop()
    if parts.pre is not None:
        pre_key: tuple[int, ...] = (
            2,
            _PRE_RELEASE_ORDER.index(parts.pre[0]),
            parts.pre[1],
        )
    elif parts.dev is not None and parts.post is None:
        pre_key = (1,)
    else:
        pre_key = (3,)
    post_key = (0,) if parts.post is None else (1, parts.post)
    dev_key = (1,) if parts.dev is None else (0, parts.dev)
    local_key: tuple[tuple[int, int, str], ...] = ()
    if parts.local is not None:
        local_key = tuple(
            (1, int(segment), "") if segment.isdigit() else (0, 0, segment)
            for segment in parts.local.split(".")
        )
    return (parts.epoch, tuple(release), pre_key, post_key, dev_key, local_key)
