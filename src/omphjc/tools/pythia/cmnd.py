"""The Pythia 8 command file for showering MadGraph events in ``DelphesPythia8``.

Both a preview and a shower pass their selected settings to
:meth:`PythiaCmnd.from_settings`. The writer adds the LHE path, event count
and seed controls after the settings, and ``JetMatching:setMad = off`` when the
settings leave it out. It reads no catalogue or job record.

MadGraph's interface registers bookkeeping keys of its own
(``HEPMCoutput:*``, ``SysCalc:*``, ``LHEFInputs:*``). These keys are not
Pythia settings, and ``DelphesPythia8`` refuses a file that contains them.
The command file written here therefore never contains them.
:data:`MADGRAPH_INTERFACE_PREFIXES` names them, so that a comparison with a
card that MadGraph wrote can leave them out.
"""

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from omphjc.comparison import Difference
from omphjc.formats.card import Card
from omphjc.schema import Scalar, place_subject
from omphjc.schema.validators import CaseInsensitiveKeys, run_validators

PYTHIA_SEED_LIMIT = 900_000_000
"""Largest value Pythia accepts for ``Random:seed``.

The limit is the ``max`` attribute of
``<modeopen name="Random:seed" default="-1" max="900000000">`` in Pythia's
settings database, ``share/Pythia8/xmldoc/RandomNumberSeed.xml`` (8.312). The
setting is documented at
https://pythia.org/latest-manual/RandomNumberSeed.html.

With seed 0, Pythia draws the seed from the clock.
"""

MADGRAPH_INTERFACE_PREFIXES: frozenset[str] = frozenset(
    {"hepmcoutput:", "syscalc:", "lhefinputs:"}
)
"""Lower-case prefixes of the keys MadGraph's Pythia interface registers for itself."""

# The words for which Pythia sets a flag on, in any case of letters. Pythia
# reads the first word of the value (Settings::readString) and compares it with
# them (Settings::boolString), in 8.312:
# https://gitlab.com/Pythia8/releases/-/blob/pythia8312/src/Settings.cc#L441
# https://gitlab.com/Pythia8/releases/-/blob/pythia8312/src/Settings.cc#L3040-L3046
_TRUE_FLAG_WORDS = frozenset({"true", "1", "on", "yes", "ok"})

# The words that a comparison of two command files reads as booleans, for a
# value of a setting whose type it does not know.
_BOOLEAN_WORDS = {
    "on": True,
    "off": False,
    "true": True,
    "false": False,
    "yes": True,
    "no": False,
}

_LHE_FILE = "Beams:LHEF"
_EVENT_COUNT = "Main:numberOfEvents"
_SET_SEED = "Random:setSeed"
_SEED = "Random:seed"
# A subrun tells Pythia to skip the following settings, including the controls.
_RUN_CONTROLS = {
    key.lower() for key in (_LHE_FILE, _EVENT_COUNT, _SET_SEED, _SEED, "Main:subrun")
}

# With this flag on, as it is by default, Pythia looks for the run card in the
# event file and takes the matching settings from it, in place of those in the
# command file:
# https://gitlab.com/Pythia8/releases/-/blob/pythia8312/include/Pythia8Plugins/JetMatching.h#L1064-L1072
# Pythia 8.312 finds no settings in a card inside a CDATA section, where
# MadGraph puts its run card, and then warns and keeps the command file's.
_SET_MAD = "JetMatching:setMad"

MATCHING_SWITCH = "JetMatching:merge"
"""The flag that turns Pythia's jet matching on. It is off by default.

https://pythia.org/latest-manual/JetMatching.html
"""


class MatchingWarning(UserWarning):
    """A shower with matching turns Pythia's jet veto off."""


@dataclass(frozen=True)
class PythiaCmnd(Card):
    """The settings of a Pythia command file.

    A command file holds one setting on each line, written as ``key = value``.
    Pythia reads a key without regard to its case.

    Parameters
    ----------
    settings : dict[str, str]
        The value of each setting by its key. A key is spelled as the file
        spells it, and no two keys differ only in case. A value is the text
        that Pythia reads.
    """

    format_name: ClassVar[str] = "pythia_cmnd"
    format_title: ClassVar[str] = "Pythia command file"
    record_version: ClassVar[int] = 1
    card_name: ClassVar[str] = "command_file"
    file_name: ClassVar[str] = "pythia.cmnd"

    settings: dict[str, str]

    @classmethod
    def from_text(cls, text: str) -> "PythiaCmnd":
        """Return the settings of a command file given as text.

        Pythia's reading rules apply. A line is a setting when its first
        character that is not blank is a letter or a digit. The value is the
        first word after ``=``. When several lines give one key, the last
        line counts, and the key keeps the spelling of that line.
        """
        settings: dict[str, tuple[str, str]] = {}
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or not line[0].isalnum() or "=" not in line:
                continue
            key, _, rest = line.partition("=")
            value = _first_word(rest)
            if value:
                settings[key.strip().lower()] = (key.strip(), value)
        return cls(settings=dict(settings.values()))

    @classmethod
    def from_settings(
        cls,
        settings: Mapping[str, Scalar],
        *,
        lhe_path: Path,
        n_events: int,
        seed: int | None,
    ) -> "PythiaCmnd":
        """Build a command file from complete settings and the run controls.

        The file always turns ``JetMatching:setMad`` off, also when `settings`
        leaves it out, so that Pythia uses the matching settings given here.

        Parameters
        ----------
        settings : mapping
            Selected settings, including any matching values.
        lhe_path : Path
            Uncompressed input events.
        n_events : int
            Maximum number of events to shower.
        seed : int or None
            The random seed. None lets Pythia use the clock.

        Raises
        ------
        ValueError
            If a setting or run control is invalid.
        """
        if n_events <= 0:
            raise ValueError(f"n_events must be positive, got {n_events}")
        if seed is not None and not 1 <= seed <= PYTHIA_SEED_LIMIT:
            raise ValueError(
                f"seed must be between 1 and {PYTHIA_SEED_LIMIT}, got {seed}"
            )
        validate_settings(settings)
        _validate_line(_LHE_FILE, str(lhe_path), "run controls")
        written = {key: format_setting(value) for key, value in settings.items()}
        if read_flag(settings, _SET_MAD) is None:
            written[_SET_MAD] = "off"
        return cls(
            settings={
                **written,
                _LHE_FILE: str(lhe_path),
                _EVENT_COUNT: str(n_events),
                _SET_SEED: "on",
                _SEED: str(0 if seed is None else seed),
            }
        )

    def to_text(self, *, title: str) -> str:
        """Return the settings as the text of a command file.

        `title` ends the comment on the first line of the text.
        """
        lines = [f"! Pythia 8 settings for DelphesPythia8: {title}", "!"]
        lines.extend(f"{key} = {value}" for key, value in self.settings.items())
        return "\n".join(lines) + "\n"

    def content_record(self) -> dict[str, bool | float | str]:
        """Return the settings as Pythia reads them.

        Each key is in lower case. Each value is converted as follows:

        - one of the words ``on``, ``off``, ``true``, ``false``, ``yes`` and
          ``no`` becomes a boolean;
        - a number becomes a number;
        - anything else stays text.
        """
        return {key.lower(): _normalise(value) for key, value in self.settings.items()}

    def differences(
        self, reference: "PythiaCmnd", *, ignore: Iterable[str] = ()
    ) -> list[Difference]:
        """Return one difference for each setting that differs from `reference`.

        Keys are compared without regard to case. Values are compared as
        Pythia reads them: the words for ``on`` and ``off`` are booleans,
        numbers are numbers, and anything else is text.

        The differences are sorted by the key in lower case. Each difference
        names its setting by the key as `reference` spells it. When
        `reference` lacks the setting, the key is spelled as this card spells
        it.

        Parameters
        ----------
        reference : PythiaCmnd
            The command file to compare with.
        ignore : Iterable[str], optional
            Settings left out of the comparison. An entry is a key in lower
            case. An entry that ends in ``:`` is a prefix in lower case, and
            it leaves out every key that starts with it.
        """
        ignored_keys = {entry for entry in ignore if not entry.endswith(":")}
        ignored_prefixes = tuple(entry for entry in ignore if entry.endswith(":"))
        written = {key.lower(): key for key in (*self.settings, *reference.settings)}
        actual, expected = (
            {
                key.lower(): value
                for key, value in card.settings.items()
                if key.lower() not in ignored_keys
                and not key.lower().startswith(ignored_prefixes)
            }
            for card in (self, reference)
        )
        return Difference.between_mappings(
            actual, expected, equal=_values_equal, name=written.__getitem__
        )


def _flag_name(name: str) -> str:
    """Pythia ignores case and treats repeated colons in a card as one."""
    if "::" in name:
        name = re.sub(r":{2,}", ":", name)
    return name.lower()


def _first_word(text: str) -> str:
    """Pythia treats both whitespace and '=' as separators in a setting."""
    words = text.replace("=", " ").split(maxsplit=1)
    return words[0] if words else ""


def format_setting(value: Scalar) -> str:
    """Return `value` as Pythia reads it: ``on``/``off`` for booleans."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def read_flag(settings: Mapping[str, Scalar], name: str) -> bool | None:
    """Read a known Pythia flag by name, ignoring case.

    Return `None` when the flag is absent. Repeated colons in a card
    count as one. Pythia enables a flag when its first word is ``on``,
    ``true``, ``yes``, ``ok`` or ``1``, ignoring case. Any other word disables it.

    Raises
    ------
    ValueError
        If the mapping gives the flag more than once or its value is
        blank or spans multiple lines.

    Examples
    --------
    >>> read_flag({"PartonLevel:MPI": "off"}, "partonlevel:mpi")
    False
    >>> read_flag({}, "PartonLevel:MPI") is None
    True
    """
    target = _flag_name(name)
    keys = [key for key in settings if _flag_name(key) == target]
    if not keys:
        return None
    if len(keys) > 1:
        raise ValueError(
            f"Pythia flag {name!r} occurs more than once ({', '.join(keys)})"
        )
    key = keys[0]
    value = settings[key]
    _validate_line(key, value, "settings")
    return _first_word(format_setting(value)).lower() in _TRUE_FLAG_WORDS


def _validate_line(key: str, value: Scalar, place: str) -> None:
    """Require one nonempty value on one line of the command file."""
    if isinstance(value, str) and (
        value.splitlines() != [value] or not _first_word(value)
    ):
        raise ValueError(
            f"{place_subject(place)} must give {key!r} a nonempty value on one line"
        )


def validate_setting_names(settings: Mapping[str, Scalar], place: str) -> None:
    """Check the names in one layer before later values replace any of them.

    Raises
    ------
    ValueError
        If a name has two spellings, is malformed or is reserved for the
        run. `place` identifies the source of the mapping in the error message.
    """
    run_validators(settings, [CaseInsensitiveKeys()], place=place, original=settings)
    for key in settings:
        # Pythia treats repeated colons as one, even in Random::seed.
        if (
            not key[:1].isalnum()
            or "::" in key
            or any(c.isspace() or c == "=" for c in key)
        ):
            raise ValueError(
                f"{place_subject(place)} has an invalid setting name {key!r}. "
                "Start with a letter or digit and omit whitespace, '=' and '::'."
            )
        if key.lower() in _RUN_CONTROLS:
            raise ValueError(
                f"{place_subject(place)} cannot set {key!r}. "
                "The shower uses one run with its own input file, event count and seed."
            )


def matching_setting_names(settings: Mapping[str, Scalar]) -> list[str]:
    """Return the names of the settings that only a shower with matching uses.

    They are the names that start with ``JetMatching:``, ignoring case. Two
    are left out: ``JetMatching:merge``, which turns the matching on or off,
    and ``JetMatching:setMad``, which is off in every command file.

    Examples
    --------
    >>> matching_setting_names({"JetMatching:coneRadius": 0.8, "Tune:pp": 5})
    ['JetMatching:coneRadius']
    """
    general = {MATCHING_SWITCH.lower(), _SET_MAD.lower()}
    return [
        name
        for name in settings
        if name.lower().startswith("jetmatching:") and name.lower() not in general
    ]


def validate_matching_settings(settings: Mapping[str, Scalar]) -> None:
    """Check that the matching is on when a setting of it is given.

    Pass the complete settings of a shower, since a setting that is missing
    has Pythia's default.

    Raises
    ------
    ValueError
        If `settings` gives a matching setting, such as
        ``JetMatching:coneRadius``, and does not turn ``JetMatching:merge`` on.
    """
    names = matching_setting_names(settings)
    if names and not read_flag(settings, MATCHING_SWITCH):
        raise ValueError(
            f"Pythia ignores {', '.join(names)} while {MATCHING_SWITCH} is off. "
            f"Turn the matching on with --set {MATCHING_SWITCH}=on, or leave the "
            "other matching settings out."
        )


def validate_settings(settings: Mapping[str, Scalar], place: str = "settings") -> None:
    """Check the settings before writing a shower command file.

    Raises
    ------
    ValueError
        If a name has two spellings, is malformed or is reserved for the
        run, a value is blank or spans lines, or ``JetMatching:setMad`` is
        turned on. `place` identifies the source of the settings.
    """
    validate_setting_names(settings, place)
    for key, value in settings.items():
        _validate_line(key, value, place)
    if read_flag(settings, _SET_MAD):
        raise ValueError(
            f"{place_subject(place)} cannot turn {_SET_MAD!r} on. Set it to off "
            "or leave it out, so that Pythia takes the matching settings from "
            "the command file and not from the event file."
        )


def _values_equal(left: str, right: str) -> bool:
    left_value, right_value = _normalise(left), _normalise(right)
    if isinstance(left_value, bool) or isinstance(right_value, bool):
        return left_value is right_value
    if isinstance(left_value, float) and isinstance(right_value, float):
        return math.isclose(left_value, right_value, rel_tol=1e-9, abs_tol=0.0)
    return left_value == right_value


def _normalise(value: str) -> bool | float | str:
    lowered = value.lower()
    if lowered in _BOOLEAN_WORDS:
        return _BOOLEAN_WORDS[lowered]
    try:
        return float(value)
    except ValueError:
        return value
