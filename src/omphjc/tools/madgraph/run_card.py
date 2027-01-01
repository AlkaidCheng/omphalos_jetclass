"""The run card of MadGraph.

A run card holds one setting on each line, written as ``value = name``, with a
comment after ``!`` or ``#``. A launch script changes a setting with the
command ``set name value``. Both forms write a value in the same way: ``True``
or ``False``, a number, a word, or a mapping from PDG codes to cuts such as
``{25: 450.0}``.
"""

import ast
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, TypeAlias

from omphjc.comparison import Difference
from omphjc.exceptions import InvalidFileError
from omphjc.filetree import matching_paths
from omphjc.formats.input_card import InputCard
from omphjc.formats.text_file import TextFile
from omphjc.numeric import parse_number
from omphjc.schema import Scalar, convert, key_path, place_subject
from omphjc.schema.mappings import integer_key
from omphjc.schema.validators import CaseInsensitiveKeys, run_validators
from omphjc.tools.madgraph.config import (
    ICKKW,
    MAXJETFLAVOR,
    XQCUT,
    MadGraphConfig,
    RunCardNumber,
)

CardValue: TypeAlias = Scalar | Mapping[int, float]
"""One run-card setting, either a scalar or cuts keyed by PDG code."""

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"


def read_run_card(value: Any, place: str) -> dict[str, CardValue]:
    """Return `value` as run-card settings, each a single value or cuts by PDG code.

    MadGraph reads the name of a setting in any case of letters, so each name
    is returned in lower case, as MadGraph writes it in a run card. A PDG
    code may be written as a string, as a JSON file writes the key of a
    mapping. Quoted numbers in known numeric settings have the same
    value as unquoted numbers. Fortran exponents are accepted. An
    integer setting must be integral. The leading-order matching switch
    ``ickkw`` accepts only 0 or 1. Textual settings keep their spelling.

    Raises
    ------
    ValueError
        If the input is not a mapping, a numeric setting is invalid, a setting
        cannot fit on one line, a name or PDG code is repeated, or the card
        tries to replace the event count or a seed supplied by the task.
    """
    given: Mapping[str, Any] = convert(value, Mapping[str, Any], place)
    run_validators(given, [CaseInsensitiveKeys()], place=place, original=value)
    settings: dict[str, CardValue] = {}
    for key, entry in given.items():
        settings[key.lower()] = _read_setting(key, entry, key_path(place, key))
    return settings


def _read_setting(key: str, value: object, place: str) -> CardValue:
    """Read one setting that the launch script can write as a single command."""
    name = key.lower()
    if not re.fullmatch(_NAME, key):
        problem = (
            "must be a setting name made of letters, digits and underscores, "
            "with no leading digit"
        )
    elif name == "run_card":
        problem = "addresses the whole run card. Give individual settings instead"
    elif name == "nevents":
        problem = "is set by --events (n_events)"
    elif name in ("iseed", "python_seed"):
        problem = "is set by the job number and seed offset"
    elif isinstance(value, str) and not value.strip():
        problem = "must not be blank"
    elif isinstance(value, str) and value.splitlines() != [value]:
        problem = "must be on one line"
    elif number := _NUMBERS.get(name):
        return number.parse(value, place)
    elif isinstance(value, Mapping):
        return _read_pdg_cuts(value, place)
    else:
        scalar: Scalar = convert(value, Scalar, place)
        return scalar
    raise ValueError(f"{place_subject(place)} {problem}")


def _read_pdg_cuts(cuts: Mapping[Any, Any], place: str) -> dict[int, float]:
    """Read a run-card setting that maps PDG codes to cuts, such as ``pt_min_pdg``."""
    by_pdg: dict[int, float] = {}
    for code, cut in cuts.items():
        pdg = integer_key(code)
        if type(pdg) is not int:
            raise ValueError(
                f"{place_subject(place)} must map PDG codes to numbers, got the key "
                f"{code!r}"
            )
        if pdg in by_pdg:
            raise ValueError(f"{place_subject(place)} gives PDG code {pdg} twice")
        by_pdg[pdg] = float(
            parse_number(cut, what=place_subject(key_path(place, code)), fortran=True)
        )
    return by_pdg


_NUMBERS = {
    setting.name: setting
    for setting in (
        RunCardNumber("lpp1", integer=True),
        RunCardNumber("lpp2", integer=True),
        RunCardNumber("ebeam1"),
        RunCardNumber("ebeam2"),
        RunCardNumber("lhaid", integer=True),
        RunCardNumber("dynamical_scale_choice", integer=True),
        RunCardNumber("scalefact"),
        MAXJETFLAVOR,
        RunCardNumber("bwcutoff"),
        RunCardNumber("ptj"),
        RunCardNumber("ptl"),
        RunCardNumber("etaj"),
        RunCardNumber("etal"),
        RunCardNumber("drjj"),
        RunCardNumber("drjl"),
        RunCardNumber("drll"),
        RunCardNumber("misset"),
        RunCardNumber("ptheavy"),
        ICKKW,
        XQCUT,
        RunCardNumber("alpsfact"),
        RunCardNumber("asrwgtflavor", integer=True),
    )
}

TRACKED_PARAMETERS: frozenset[str] = frozenset(
    {
        *_NUMBERS,
        "pdlabel",
        "fixed_ren_scale",
        "fixed_fac_scale",
        "use_syst",
        "cut_decays",
        "pt_min_pdg",
        "eta_max_pdg",
        "auto_ptj_mjj",
    }
)
"""Run-card parameters that carry physics and are compared with the reference cards.

A parameter is left out for one of two reasons:

- It is a MadGraph internal: run tag, event count, seed, integration
  strategy, event normalisation, bias modules or systematics program
  arguments.
- It is a cut maximum that every official card leaves at its disabled
  default.
"""

DISABLED_DEFAULTS: dict[str, CardValue] = {
    "pt_min_pdg": {},
    "eta_max_pdg": {},
    "ptheavy": 0.0,
}
"""Values at which a tracked cut is switched off.

The catalogue lists only active physics. A tracked parameter that the
reference card leaves at one of these values therefore needs no catalogue
entry.
"""

# The pattern of the names of the launch scripts among the official cards of a
# process.
_REFERENCE_LAUNCH_SCRIPT_GLOB = "run_*.mg5"

# A value may hold "=" itself, so the name follows the last one of the line, as
# MadGraph reads it (RunCard.read,
# https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/various/banner.py#L3028-L3034).
_CARD_LINE = re.compile(rf"^(?P<value>.*)=\s*(?P<name>{_NAME})")
_SET_LINE = re.compile(rf"^\s*set\s+(?P<name>{_NAME})\s+(?P<value>.+?)\s*$")
_INTEGER = re.compile(r"^[+-]?\d+$")

# The words that MadGraph reads as a boolean (ConfigFile.format_variable,
# https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/various/banner.py#L1455-L1461).
_BOOLEAN_WORDS = {
    **dict.fromkeys(("1", ".true.", "t", "true", "on"), True),
    **dict.fromkeys(("0", ".false.", "f", "false", "off"), False),
}

# What stands between the words of a list or a mapping in a run card.
_SEPARATORS = re.compile(r"[\s,:'\"\[\]{}]+")

# The errors that ast.literal_eval raises for malformed input:
# https://docs.python.org/3/library/ast.html#ast.literal_eval
_LITERAL_EVAL_ERRORS = (MemoryError, RecursionError, SyntaxError, TypeError, ValueError)


@dataclass(frozen=True)
class RunCard(InputCard):
    """The settings of a MadGraph run card.

    Parameters
    ----------
    settings : dict[str, CardValue]
        The value of each setting by its name. Each value is converted with
        :func:`parse_value`.
    """

    format_name: ClassVar[str] = "run_card"
    format_title: ClassVar[str] = "run card"
    record_version: ClassVar[int] = 2
    reference_file_name: ClassVar[str] = "run_card.dat"
    card_name: ClassVar[str] = "run_card"
    file_name: ClassVar[str] = "run_card.dat"

    settings: dict[str, CardValue]

    @classmethod
    def from_text(cls, text: str) -> "RunCard":
        """Return the settings of a run card given as text."""
        settings = {}
        for line in text.splitlines():
            match = _CARD_LINE.match(_strip_comment(line))
            if match is not None:
                settings[match["name"]] = parse_value(match["value"])
        return cls(settings=settings)

    @classmethod
    def from_config(
        cls, config: MadGraphConfig, *, place: str = "madgraph"
    ) -> "RunCard":
        """Build a run card from `config`, using `place` for diagnostics.

        Raises
        ------
        ValueError
            If a setting is invalid or tries to set the event count or seeds.
        """
        return cls(settings=read_run_card(config.run_card, key_path(place, "run_card")))

    @classmethod
    def reference(cls, reference_dir: Path) -> "RunCard | None":
        """Return the official run card with the changes of its launch scripts.

        The launch scripts are the ``run_*.mg5`` files of `reference_dir`.
        Their ``set`` commands change settings of the run card. The result is
        ``None`` when `reference_dir` holds no run card.

        Raises
        ------
        UnreadableFileError
            If the run card or a launch script is not a regular file, such as a
            directory or a named pipe, or cannot be read. Also if
            `reference_dir` cannot be listed.
        InvalidFileError
            If the run card or a launch script is not UTF-8 text, or holds a
            value that :func:`parse_value` refuses.
        """
        card = super().reference(reference_dir)
        if card is None:
            return None
        for launcher_path in matching_paths(
            reference_dir, _REFERENCE_LAUNCH_SCRIPT_GLOB
        ):
            text = TextFile.read(launcher_path).text
            try:
                card = card.with_set_commands(text)
            except ValueError as error:
                problem = f"is not a valid launch script: {error}"
                raise InvalidFileError(launcher_path, problem) from None
        return card

    def with_set_commands(self, text: str) -> "RunCard":
        """Return the card after the ``set name value`` commands in `text`.

        `text` is a launch script. A command gives its setting a new value,
        and it adds a setting that the card does not hold. When several
        commands name one setting, the last one counts.

        Raises
        ------
        ValueError
            If a command gives a value that :func:`parse_value` refuses.
        """
        settings = dict(self.settings)
        for line in text.splitlines():
            match = _SET_LINE.match(_strip_comment(line))
            if match is not None:
                settings[match["name"]] = parse_value(match["value"])
        return RunCard(settings=settings)

    def content_record(self) -> dict[str, CardValue]:
        """Return the settings."""
        return self.settings

    def differences(self, reference: "RunCard") -> list[Difference]:
        """Return one difference for each setting with another value.

        The differences come in the order of the setting names. A setting
        that one card lacks has the value ``None`` there. Values are compared
        with :func:`values_equal` and written with :func:`format_value`.
        """
        return Difference.between_mappings(
            self.settings, reference.settings, equal=values_equal, text=format_value
        )

    def differences_from_request(
        self, request: Mapping[str, CardValue]
    ) -> list[Difference]:
        """Return one difference for each setting that is not as `request` asked.

        The card is one that MadGraph wrote after it read the settings of
        `request`, such as the run card in the banner of an event file. It
        differs from the request when MadGraph changed a value, or has no
        setting of that name and ignored it. In both cases MadGraph only
        prints a warning, if anything, and carries on.

        A value may be written in another form than it was given
        (:func:`is_written_as`), and the case of a name does not count. The
        settings that only the card holds are left out, and so is one that the
        request leaves to MadGraph with the value ``auto``. The item of a
        difference is the name of the setting after ``run_card.``.

        Parameters
        ----------
        request : Mapping[str, CardValue]
            The settings that the launch script gave, by name.
        """
        written = {name.lower(): value for name, value in self.settings.items()}
        requested = {
            name.lower(): value
            for name, value in request.items()
            if format_value(value).lower() != "auto"
        }
        return Difference.between_mappings(
            {name: written[name] for name in requested if name in written},
            requested,
            equal=lambda found, asked: is_written_as(asked, found),
            text=format_value,
            name="run_card.{}".format,
        )

    def differences_from_official(self, official: "RunCard") -> list[Difference]:
        """Return the differences of this card from `official`, an official card.

        The catalogue lists only the settings that carry physics. A setting
        that only `official` holds is therefore reported when it is one of
        :data:`TRACKED_PARAMETERS` and `official` does not leave it at its
        value in :data:`DISABLED_DEFAULTS`.
        """
        differences = []
        for difference in self.differences(official):
            name = difference.item
            if difference.actual is None:
                if name not in TRACKED_PARAMETERS:
                    continue
                if name in DISABLED_DEFAULTS and values_equal(
                    official.settings[name], DISABLED_DEFAULTS[name]
                ):
                    continue
            differences.append(difference)
        return differences


def parse_value(text: str) -> CardValue:
    """Convert one run-card value from its text form.

    Parameters
    ----------
    text : str
        The value as written in a run card or launch script.

    Returns
    -------
    CardValue
        The converted value:

        - ``True``/``False`` become booleans.
        - Integers and floats become numbers.
        - ``{pdg: cut}`` mappings become ``dict[int, float]``.
        - Everything else is returned as a stripped string.

    Raises
    ------
    ValueError
        If `text` starts with ``{`` but is not a mapping, or maps PDG codes to
        values that are not numbers.
    """
    value = text.strip()
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if value.startswith("{"):
        mapping = _parse_pdg_mapping(value)
        return value if mapping is None else mapping
    try:
        return parse_number(value, fortran=True)
    except ValueError:
        return value


def format_value(value: CardValue) -> str:
    """Format a value in the syntax MadGraph accepts after ``set name``."""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, Mapping):
        entries = ", ".join(f"{pdg}: {cut}" for pdg, cut in sorted(value.items()))
        return f"{{{entries}}}"
    return str(value)


def values_equal(left: CardValue, right: CardValue) -> bool:
    """Compare two run-card values, treating ``450`` and ``450.0`` as equal.

    Booleans only equal booleans, so ``True`` never matches ``1``.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if isinstance(left, Mapping) or isinstance(right, Mapping):
        return left == right
    if isinstance(left, int | float) and isinstance(right, int | float):
        return math.isclose(left, right, rel_tol=1e-12, abs_tol=0.0)
    return left == right


def is_written_as(requested: CardValue, written: CardValue) -> bool:
    """Return whether MadGraph writes the value `requested` as `written`.

    MadGraph converts a value to the type of its setting and writes the result
    in the run card:

    - A boolean may be given as ``1``, ``T``, ``.true.`` or ``on``, among
      others, and is written as ``True``.
    - A number may be given in quotes, or as a word or an expression of
      MadGraph, such as ``mz`` for a scale. omphjc does not know the numbers
      that these words stand for, so a word is taken to be written as any
      number.
    - A text, a list or a mapping may be given in another case or with other
      quotes, brackets and separators.

    MadGraph refuses a value that it cannot convert, so such a value is never
    written.

    Examples
    --------
    >>> is_written_as("T", True), is_written_as(0, True)
    (True, False)
    >>> is_written_as("mz", 91.188), is_written_as(20, 0.0)
    (True, False)
    >>> is_written_as("21, 1", "[21, 1]"), is_written_as("21", "[21, 1]")
    (True, False)
    """
    text = format_value(requested).strip().strip("'\"")
    if isinstance(written, bool):
        return _BOOLEAN_WORDS.get(text.lower()) is written
    try:
        value = parse_value(text)
    except ValueError:
        # MadGraph also reads a mapping whose keys have no quotes, such as
        # {default: False}.
        value = text
    if isinstance(written, int | float) and isinstance(value, str):
        return True
    return values_equal(value, written) or _words(value) == _words(written)


def _words(value: CardValue) -> list[CardValue]:
    """Return the words of a text, a list or a mapping in lower case."""
    words = _SEPARATORS.split(format_value(value).lower())
    return [parse_value(word) for word in words if word]


def _strip_comment(line: str) -> str:
    for marker in ("#", "!"):
        index = line.find(marker)
        if index >= 0:
            line = line[:index]
    return line


def _parse_pdg_mapping(text: str) -> dict[int, float] | None:
    """Parse a ``{pdg: cut}`` mapping.

    Run cards written by MadGraph may spell the PDG keys as strings.

    The result is ``None`` when the keys are not PDG codes. A mapping with
    other keys, such as ``{'default': False}``, is not a PDG cut, and the
    caller keeps it as text.
    """
    try:
        parsed = ast.literal_eval(text)
    except _LITERAL_EVAL_ERRORS as error:
        raise ValueError(f"Malformed PDG mapping: {text!r}") from error
    if not isinstance(parsed, dict):
        raise ValueError(f"Malformed PDG mapping: {text!r}")
    if not all(_INTEGER.match(str(pdg)) for pdg in parsed):
        return None
    try:
        return {int(pdg): float(cut) for pdg, cut in parsed.items()}
    except (TypeError, ValueError) as error:
        raise ValueError(f"Malformed PDG mapping: {text!r}") from error
