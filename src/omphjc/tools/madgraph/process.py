"""The process definition used by MadGraph."""

import re
from pathlib import Path
from typing import Any

from omphjc.file_access import validate_path
from omphjc.processes import ProcessSpec
from omphjc.safe_paths import NameRule, require_name
from omphjc.schema import Schema, convert, field, place_subject

_MODEL_NAME = re.compile(r"[A-Za-z0-9_]+(-[A-Za-z0-9_]+)?")


def read_model_name(value: Any, place: str) -> str:
    """Validate the name used in a MadGraph ``import model`` command.

    The model name may include one restriction suffix. For example,
    ``heft-ckm`` uses the directory ``heft`` and restriction ``ckm``.

    Raises
    ------
    ValueError
        If the name is malformed or its base is a reserved directory name.
    """
    model: str = convert(value, str, place)
    if not _MODEL_NAME.fullmatch(model):
        raise ValueError(
            f"{place_subject(place)} must be a name of letters, digits and '_', "
            f"with at most one '-restriction' suffix, got {model!r}"
        )
    require_name(model.partition("-")[0], NameRule.PLAIN, what="model name")
    return model


def _require_lines(lines: tuple[str, ...]) -> None:
    """Refuse empty entries and entries that span multiple command lines."""
    if any(not line.strip() or line.splitlines() != [line] for line in lines):
        raise ValueError("must contain only nonempty single lines")


def _require_expressions(expressions: tuple[str, ...]) -> None:
    """Require an expression for the initial generate command."""
    if not expressions:
        raise ValueError("must hold at least one process line")
    _require_lines(expressions)


class MadGraphProcess(Schema):
    """The physics process given to MadGraph before a run is launched.

    Parameters
    ----------
    model : str
        Model name with an optional restriction, such as ``heft-ckm``.
    define : tuple of str, optional
        Multiparticle definitions, in order, without the leading ``define``.
    generate : tuple of str
        The first line follows ``generate``, the others follow ``add process``.
    """

    model: str = field(converter=read_model_name)
    define: tuple[str, ...] = field(default=(), validators=[_require_lines])
    generate: tuple[str, ...] = field(validators=[_require_expressions])

    @property
    def model_base(self) -> str:
        """The name of the model folder."""
        return self.model.partition("-")[0]

    @property
    def model_restriction(self) -> str:
        """The restriction suffix, empty for the default model."""
        return self.model.partition("-")[2]

    @classmethod
    def from_spec(cls, spec: ProcessSpec) -> "MadGraphProcess":
        """Build a MadGraph process definition from a catalogue entry.

        The catalogue lists ``definitions`` and ``processes`` in the order
        used for ``define`` and ``generate`` commands.

        Raises
        ------
        ValueError
            If the model name or a command is invalid, or no process is given.
        """
        place = spec.catalogue_key
        return cls(
            model=cls.read_value("model", spec.model, f"{place}.model"),
            define=cls.read_value("define", spec.definitions, f"{place}.definitions"),
            generate=cls.read_value("generate", spec.processes, f"{place}.processes"),
        )


def model_directory(
    spec: ProcessSpec, process: MadGraphProcess | None = None
) -> Path | None:
    """Find the local directory for a MadGraph model.

    Parameters
    ----------
    spec : ProcessSpec
        Catalogue entry that supplies the parent directory for local models.
    process : MadGraphProcess or None, optional
        Use this process definition in place of the one in `spec`.

    Returns
    -------
    Path or None
        The directory without the restriction suffix. If it is absent,
        return `None` so MadGraph can look up the model by name.

    Raises
    ------
    ValueError
        If the selected process definition is invalid.
    UnreadableFileError
        If the model path is not a directory or cannot be checked.
    """
    if process is None:
        process = MadGraphProcess.from_spec(spec)
    root = spec.models_dir.location(spec.base_dir)
    return validate_path(
        root / process.model_base,
        "directory",
        required=False,
        subject=place_subject(f"{spec.catalogue_key}.models_dir"),
        remedy="Restore the directory, or change the path in the catalogue.",
    )
