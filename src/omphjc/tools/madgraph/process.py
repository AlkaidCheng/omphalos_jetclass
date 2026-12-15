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
    """Return `value` as the name of a MadGraph model, as ``import model`` takes it.

    The name holds letters, digits and ``_``, with at most one restriction
    suffix after ``-``, as in ``heft-ckm``. Its base names the folder of the
    model, so it must also be a plain name on every operating system
    (:attr:`omphjc.safe_paths.NameRule.PLAIN`).

    Raises
    ------
    ValueError
        If the name is malformed or its base is reserved on a supported platform.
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
        """Read each field under the name it has in the catalogue."""
        place = spec.catalogue_key
        return cls(
            model=cls.read_value("model", spec.model, f"{place}.model"),
            define=cls.read_value("define", spec.definitions, f"{place}.definitions"),
            generate=cls.read_value("generate", spec.processes, f"{place}.processes"),
        )

    def model_dir(self, spec: ProcessSpec) -> Path | None:
        """Return the local model folder, or None for a model supplied by MadGraph."""
        root = spec.models_dir.location(spec.base_dir)
        return validate_path(
            root / self.model_base,
            "directory",
            required=False,
            subject=place_subject(f"{spec.catalogue_key}.model_dir"),
            remedy="Restore the directory, or change the path in the catalogue.",
        )
