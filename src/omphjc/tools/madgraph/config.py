"""MadGraph process definitions and configuration defaults."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from omphjc.numeric import parse_number
from omphjc.schema import (
    Choice,
    DirectoryPathField,
    FilePathField,
    Schema,
    field,
    key_path,
    place_subject,
)
from omphjc.schema.validators import CaseInsensitiveKeys, Validator, run_validators


@dataclass(frozen=True)
class RunCardNumber:
    """A numeric setting in a MadGraph run card.

    Parameters
    ----------
    name : str
        Lowercase setting name.
    integer : bool, optional
        Require a whole number, including when given in Fortran notation.
    default : int or float, optional
        Value to read for an absent key. Without a default, a lookup
        requires the key. Reading never adds a setting to the card.
    validators : tuple of callables, optional
        Checks on the parsed number, as on a schema field. The default
        is parsed and checked once when the setting is declared.

    Raises
    ------
    ValueError
        If the name is empty, has uppercase letters or surrounding
        whitespace, or the default fails a check.

    Examples
    --------
    >>> ICKKW.read({})
    0
    >>> ICKKW.read({"ICKKW": "1d0"})
    1
    """

    name: str
    integer: bool = False
    default: int | float | None = None
    validators: tuple[Validator[int | float], ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.name, str)
            or not self.name
            or self.name != self.name.strip().lower()
        ):
            raise ValueError(f"Expected a lowercase run-card name, got {self.name!r}")
        if self.default is not None:
            default = self.parse(self.default, key_path("defaults", self.name))
            object.__setattr__(self, "default", default)

    def parse(self, value: object, place: str) -> int | float:
        """Parse one supplied value or raise `ValueError` at `place`."""
        number = parse_number(
            value, what=place_subject(place), integer=self.integer, fortran=True
        )
        if self.validators:
            run_validators(number, self.validators, place=place, original=value)
        return number

    def read(
        self, run_card: Mapping[str, object], *, place: str = "run_card"
    ) -> int | float:
        """Look up this setting without validating unrelated settings.

        Raises
        ------
        ValueError
            If the setting occurs twice, has an invalid value or is
            missing without a default.
        """
        keys = [
            key for key in run_card if isinstance(key, str) and key.lower() == self.name
        ]
        if len(keys) > 1:
            raise ValueError(
                f"{place_subject(place)} gives {self.name!r} more than once "
                f"({', '.join(keys)})"
            )
        if keys:
            key = keys[0]
            return self.parse(run_card[key], key_path(place, key))
        if self.default is None:
            raise ValueError(
                f"{place_subject(place)} has no run-card setting {self.name!r}"
            )
        return self.default


# Only an explicit ickkw = 1 requests matching. A preview cannot know
# which default the installed version of MadGraph will choose.
# https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/various/banner.py#L4207
ICKKW = RunCardNumber("ickkw", integer=True, default=0, validators=(Choice([0, 1]),))
XQCUT = RunCardNumber("xqcut")
MAXJETFLAVOR = RunCardNumber("maxjetflavor", integer=True)


def is_mlm_matched(run_card: Mapping[str, object], *, place: str = "run_card") -> bool:
    """Return whether the run card requests MLM matching.

    Raises
    ------
    ValueError
        If the switch occurs twice or cannot be read as 0 or 1.
    """
    return ICKKW.read(run_card, place=place) == 1


class MadGraphProcess(Schema):
    """The model, multiparticle definitions and process expressions for MadGraph.

    Parameters
    ----------
    model : str
        Model name with an optional restriction, such as ``heft-ckm``.
    define : tuple of str, optional
        Multiparticle definitions without the ``define`` prefix. Shared
        definitions precede those of the individual sample.
    generate : tuple of str
        Process expressions in order, without command prefixes. MadGraph
        uses ``generate`` for the first and ``add process`` for the rest.
    """

    model: str
    define: tuple[str, ...] = ()
    generate: tuple[str, ...]

    @property
    def model_base(self) -> str:
        """The model directory name, without the restriction suffix."""
        return self.model.partition("-")[0]

    @property
    def jet_count(self) -> int | None:
        """Estimate the maximum number of jets for a catalogue preview.

        Count explicit ``j`` labels in each hard final state, including
        single-digit multiplicities such as ``2j``. Return ``None`` for
        other multiplicities or uppercase ``J``. Only the model determines
        whether case matters. A shower uses MadGraph's reported count.
        """
        maximum = 0
        for expression in self.generate:
            hard_process = re.split(r"[#,@/$]", expression, maxsplit=1)[0]
            final_state = hard_process.partition(">")[2]
            count = 0
            for particle in final_state.split():
                if particle == "j":
                    count += 1
                elif re.fullmatch(r"[1-9]j", particle):
                    count += int(particle[0])
                elif re.fullmatch(r"[0-9]*[jJ]", particle):
                    return None
            maximum = max(maximum, count)
        return maximum


class MadGraphConfig(Schema):
    """The MadGraph process, launch settings and input paths for a sample.

    The schema checks the field types. Each consumer validates the values
    it uses and supplies a base directory for relative paths.

    Parameters
    ----------
    process : MadGraphProcess
        A mapping can give ``model``, ``define`` and ``generate`` directly
        beside ``run_card`` or group them in a ``process`` block. Use one layout
        per block. Dictionary export uses the flat layout by default.
    run_card : mapping, optional
        Launch settings merged by name and, for particle cuts, by PDG code.
    models_dir : DirectoryPathField, optional
        Parent of local model directories. Defaults to ``models``.
    madspin_card : FilePathField or None, optional
        Card for decaying the generated events with MadSpin.
    enable_madspin : bool or None, optional
        Whether to run MadSpin. By default, naming a card enables it.
    """

    process: MadGraphProcess = field(flatten=True)
    run_card: Mapping[str, Any] = field(
        default_factory=dict,
        merge=True,
        validators=[CaseInsensitiveKeys()],
        integer_string_keys=True,
    )
    models_dir: DirectoryPathField = field(
        default="models", metadata={"optional_path": True}
    )
    madspin_card: FilePathField | None = None
    enable_madspin: bool | None = None

    @property
    def mlm_matched(self) -> bool:
        """Whether this sample requests MLM matching in its run card.

        An omitted ``ickkw`` means no matching. An invalid switch raises
        `ValueError` when this property is read.
        """
        return is_mlm_matched(self.run_card)

    @property
    def uses_madspin(self) -> bool:
        """Whether this sample requests MadSpin.

        An explicit ``enable_madspin`` takes precedence. Otherwise, naming
        a MadSpin card enables it.
        """
        if self.enable_madspin is not None:
            return self.enable_madspin
        return self.madspin_card is not None

    def validate_madspin(self, *, place: str = "madgraph") -> FilePathField | None:
        """Return the selected card path, or `None` when MadSpin is disabled.

        Check the choice without opening the card. A generation can supply
        a different input file when it runs.

        Raises
        ------
        ValueError
            If MadSpin is enabled without a card. The message identifies
            the field relative to `place`.
        """
        if not self.uses_madspin:
            return None
        if self.madspin_card is None:
            subject = place_subject(key_path(place, "madspin_card"))
            raise ValueError(f"{subject} is required when MadSpin is enabled")
        return self.madspin_card
