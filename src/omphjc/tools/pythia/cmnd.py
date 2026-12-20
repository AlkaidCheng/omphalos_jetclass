"""The Pythia 8 command file for showering MadGraph events in ``DelphesPythia8``.

The official production showered its events through MadGraph's Pythia
interface. That interface writes a command file from the run card.
``DelphesPythia8`` reads a command file of its own, so
:meth:`PythiaCmnd.from_settings` writes an equivalent file. A catalogue
preview uses :meth:`PythiaCmnd.from_spec`.

The file combines the following settings in order.

1. For MLM matching, the values MadGraph derives from its run card and
   process characteristics (``setup_Pythia8RunAndCard`` in
   ``madgraph/interface/madevent_interface.py``,
   https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/madevent_interface.py#L4544-L4602):

   - ``JetMatching:qCut = 1.5 × xqcut``;
   - ``JetMatching:nQmatch = maxjetflavor``;
   - ``JetMatching:nJetMax``, MadGraph's ``max_n_matched_jets``. Only the
     catalogue preview estimates this value from the process lines.

2. The resolved Pythia settings. A caller can change individual settings
   by name, including matching values.
3. The LHE file, event count and seed controls. Only the run supplies these.

MadGraph's interface also registers bookkeeping keys of its own
(``HEPMCoutput:*``, ``SysCalc:*``, ``LHEFInputs:*``). These keys are not
Pythia settings, and ``DelphesPythia8`` refuses a file that contains them.
The command file written here therefore never contains them.
:data:`MADGRAPH_INTERFACE_PREFIXES` names them, so that a comparison with a
card that MadGraph wrote can leave them out.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from omphjc.comparison import Difference
from omphjc.formats.card import Card
from omphjc.numeric import parse_number, require_number
from omphjc.processes.catalogue import ProcessSpec
from omphjc.schema import Replace, Scalar, key_path, merge_mappings, place_subject
from omphjc.schema.mappings import validate_distinct_names

MATCHING_SCALE_FACTOR = 1.5
"""``JetMatching:qCut`` as a multiple of the run card's ``xqcut``.

MadGraph applies this factor when the Pythia card leaves ``qCut`` at -1. The
rule is the line
``PY8_Card.MadGraphSet('JetMatching:qCut', 1.5*self.run_card['xqcut'])`` in
``setup_Pythia8RunAndCard``
(https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/madevent_interface.py#L4544).

The same line in MadGraph 3.1.1 gave the official ``qCut = 45`` for
``xqcut = 30``. A ``JetMatching:qCut`` written in the catalogue replaces the
derived value.
"""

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

_Q_CUT = "JetMatching:qCut"
_N_JET_MAX = "JetMatching:nJetMax"
_N_Q_MATCH = "JetMatching:nQmatch"
DERIVED_MATCHING_SETTINGS = frozenset({_Q_CUT, _N_JET_MAX, _N_Q_MATCH})
"""Pythia settings that a shower can derive from the generation of its events."""

_LHE_FILE = "Beams:LHEF"
_EVENT_COUNT = "Main:numberOfEvents"
_SET_SEED = "Random:setSeed"
_SEED = "Random:seed"
# A subrun tells Pythia to skip the following settings, including the controls.
_RUN_CONTROLS = {
    key.lower() for key in (_LHE_FILE, _EVENT_COUNT, _SET_SEED, _SEED, "Main:subrun")
}


class MatchingWarning(UserWarning):
    """The shower disables the veto for events generated with MLM matching."""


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
    def from_spec(
        cls,
        spec: ProcessSpec,
        *,
        lhe_path: Path,
        n_events: int,
        seed: int | None,
        settings: Mapping[str, Scalar] | None = None,
    ) -> "PythiaCmnd":
        """Preview a Pythia command file using a catalogue process.

        Parameters
        ----------
        spec : ProcessSpec
            For a matched sample, derive matching values from its MadGraph
            settings. The preview estimates the jet limit from explicit
            ``j`` labels. Explicit Pythia settings take precedence.
        lhe_path : Path
            Uncompressed LHE file. ``DelphesPythia8`` also reads it as text
            for its ``EventLHEF`` branch, so a gzipped file cannot be used.
        n_events : int
            Upper bound on the number of showered events. The event loop also
            stops at the end of the LHE file.
        seed : int or None
            The value of ``Random:seed``, between 1 and
            :data:`PYTHIA_SEED_LIMIT`. With ``None``, Pythia draws the seed
            from the clock. Pythia's built-in default is different: it is one
            fixed seed.
        settings : Mapping[str, Scalar], optional
            Change the catalogue defaults by name, ignoring case. For
            example, ``settings={"Tune:pp": 5}`` keeps the other defaults.
            Use :class:`~omphjc.schema.Replace` for a complete selection.
            ``settings=Replace({})`` clears the catalogue's Pythia settings.

        Returns
        -------
        PythiaCmnd
            The settings, ordered by the layer that first sets each of them.
            Each value is written with :func:`format_setting`.

        Raises
        ------
        ValueError
            If a run control or setting is invalid, or a matched sample
            omits ``JetMatching:merge``.
        """
        config = spec.madgraph
        defaults = {} if isinstance(settings, Replace) else spec.pythia_matching
        selected = _base_settings(spec, settings)
        if config is not None:
            selected, _ = resolve_matching(
                config.run_card,
                config.process.jet_count,
                selected,
                matching_defaults=defaults,
                name=spec.name,
                place=f"{spec.catalogue_key}.madgraph.run_card",
            )
        return cls.from_settings(
            selected, lhe_path=lhe_path, n_events=n_events, seed=seed
        )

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
        return cls(
            settings={
                **{key: format_setting(value) for key, value in settings.items()},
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


def is_mlm_matched(spec: ProcessSpec) -> bool:
    """Return whether the MadGraph run card requests MLM matching.

    Set ``ickkw`` to 1 for MLM matching or 0 to disable it.
    An omitted switch or MadGraph block leaves matching off.
    Pythia controls the veto separately with ``JetMatching:merge``.

    Raises
    ------
    ValueError
        If the supplied switch is not 0 or 1.
    """
    return (
        spec.madgraph is not None
        and _matching_number(
            spec.madgraph.run_card, "ickkw", f"{spec.catalogue_key}.madgraph.run_card"
        )
        == 1
    )


def _matching_number(card: Mapping[str, object], name: str, place: str) -> int | float:
    """Read only a setting used by the shower. An omitted switch means off."""
    for key, value in card.items():
        if key.lower() != name:
            continue
        what = f"`{place}.{key}`"
        number = parse_number(
            value,
            what=what,
            integer=name in {"ickkw", "maxjetflavor"},
            fortran=True,
        )
        if name == "ickkw" and number not in (0, 1):
            raise ValueError(f"{what} must be 0 or 1, got {value!r}")
        return number
    if name == "ickkw":
        # A preview cannot know which default MadGraph will choose.
        # Require an explicit ickkw = 1 so the preview and shower agree.
        return 0
    raise ValueError(f"`{place}` has no run-card setting {name!r}")


def resolve_matching(
    card: Mapping[str, object],
    jet_count: int | None,
    settings: Mapping[str, Scalar],
    *,
    matching_defaults: Mapping[str, Scalar],
    name: str,
    place: str,
) -> tuple[dict[str, Scalar], bool]:
    """Complete the Pythia settings for a MadGraph generation.

    Parameters
    ----------
    card : mapping
        The generation's run card, or the catalogue card for a preview.
    jet_count : int or None
        Maximum number of matched jets reported by the generator, or an
        estimate for a preview. Only required to derive ``JetMatching:nJetMax``.
    settings : mapping
        The selected settings. An explicit value wins over a derived one.
    matching_defaults : mapping
        Additional defaults for matched events only.
    name : str
        The sample name, for diagnostics.
    place : str
        The location of the run card in diagnostics.

    Returns
    -------
    settings : dict
        The complete Pythia settings before adding run controls.
    matched : bool
        Whether MadGraph requested MLM matching, even when the caller
        disabled the Pythia veto.

    Raises
    ------
    ValueError
        If the veto is enabled for unmatched events or a matched sample
        lacks the veto choice or a value needed to derive its settings.
    """
    validate_settings(settings)
    if _matching_number(card, "ickkw", place) == 0:
        if matching_enabled(settings):
            raise ValueError(
                f"{place} did not request MLM matching. Disable the veto "
                "with --set JetMatching:merge=off or choose a matched generation."
            )
        return dict(settings), False
    where = key_path("processes", name) + ".pythia_matching"
    _validate_names(matching_defaults, where)
    selected = merge_settings(dict(matching_defaults), dict(settings))
    validate_settings(selected, where)
    keys = {key.lower() for key in selected}
    if "jetmatching:merge" not in keys:
        raise ValueError(
            f"Process {name!r} needs JetMatching:merge in its Pythia settings. "
            f"Set it in {where}, settings or with --set."
        )
    derived: dict[str, Scalar] = {}
    if _Q_CUT.lower() not in keys:
        scale = MATCHING_SCALE_FACTOR * _matching_number(card, "xqcut", place)
        derived[_Q_CUT] = require_number(
            scale, what=f"Matching scale from xqcut of {place}"
        )
    if _N_JET_MAX.lower() not in keys:
        if type(jet_count) is not int or jet_count < 0:
            raise ValueError(
                f"Cannot derive {_N_JET_MAX} for {name!r} without a valid jet count. "
                f"Set {_N_JET_MAX} explicitly in the Pythia settings."
            )
        derived[_N_JET_MAX] = jet_count
    if _N_Q_MATCH.lower() not in keys:
        derived[_N_Q_MATCH] = _matching_number(card, "maxjetflavor", place)
    return merge_settings(derived, selected), True


def _base_settings(
    spec: ProcessSpec, changes: Mapping[str, Scalar] | None = None
) -> dict[str, Scalar]:
    """Select the ordinary Pythia settings without assuming a generator."""
    if isinstance(changes, Replace):
        validate_settings(changes, "settings")
        return dict(changes)
    _validate_names(spec.pythia, f"{spec.catalogue_key}.pythia")
    if changes is not None:
        validate_settings(changes, "settings")
    selected = merge_settings(dict(spec.pythia), changes or {})
    validate_settings(selected, f"{spec.catalogue_key}.pythia")
    return selected


def matching_enabled(settings: Mapping[str, Scalar]) -> bool:
    """Read the veto flag as Pythia reads it, up to the first separator."""
    for key, value in settings.items():
        if key.lower() == "jetmatching:merge":
            return _first_word(format_setting(value)).lower() in _TRUE_FLAG_WORDS
    return False


def _validate_line(key: str, value: Scalar, place: str) -> None:
    """Require one nonempty value on one line of the command file."""
    if isinstance(value, str) and (
        value.splitlines() != [value] or not _first_word(value)
    ):
        raise ValueError(
            f"{place_subject(place)} must give {key!r} a nonempty value on one line"
        )


def _validate_names(settings: Mapping[str, Scalar], place: str) -> None:
    """Check each layer's spelling and reserve the run controls."""
    validate_distinct_names(settings, place)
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


def validate_settings(
    settings: Mapping[str, Scalar], place: str = "pythia_settings"
) -> None:
    """Check the settings before writing a shower command file.

    Raises
    ------
    ValueError
        If a name is repeated, malformed or reserved for the run, or a value
        is blank or spans lines. `place` identifies the source of the settings.
    """
    _validate_names(settings, place)
    for key, value in settings.items():
        _validate_line(key, value, place)


def merge_settings(*layers: Mapping[str, Scalar]) -> dict[str, Scalar]:
    """Return the settings of `layers` merged, a later layer replacing an earlier one.

    Pythia reads the name of a setting in any case of letters, so two keys
    that differ only in case are one setting: the merged settings hold the
    key as the last layer writes it, at the place where the first layer that
    sets it put it.
    """
    return merge_mappings(*layers, case_insensitive_keys=True)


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
