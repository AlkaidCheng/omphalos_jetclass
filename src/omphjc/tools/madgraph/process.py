"""Read the process and locate its model when MadGraph is requested."""

import re
from pathlib import Path

from omphjc.file_access import validate_path
from omphjc.processes import ProcessSpec
from omphjc.safe_paths import NameRule, require_name
from omphjc.schema import key_path, place_subject
from omphjc.tools.madgraph.config import MadGraphProcess

_MODEL_NAME = re.compile(r"[A-Za-z0-9_]+(-[A-Za-z0-9_]+)?")


def split_model_name(model: str, place: str = "model") -> tuple[str, str]:
    """Split a MadGraph model name into its directory name and restriction.

    Parameters
    ----------
    model : str
        Model name, optionally followed by a hyphen and a restriction.
    place : str, optional
        Field name or catalogue key to include in error messages.

    Returns
    -------
    tuple[str, str]
        For ``heft-ckm``, return ``("heft", "ckm")``. A model without a
        restriction has an empty second component.

    Raises
    ------
    ValueError
        If the name is malformed or the directory name is reserved.
    """
    if not _MODEL_NAME.fullmatch(model):
        raise ValueError(
            f"{place_subject(place)} must be a name of letters, digits and '_', "
            f"with at most one '-restriction' suffix, got {model!r}"
        )
    base, _, restriction = model.partition("-")
    require_name(base, NameRule.PLAIN, what=place_subject(place))
    return base, restriction


def read_process(value: MadGraphProcess | ProcessSpec) -> MadGraphProcess:
    """Validate a MadGraph process definition before building a script.

    Parameters
    ----------
    value : MadGraphProcess or ProcessSpec
        An explicit process definition or the catalogue entry that supplies
        it. Errors identify the field in the supplied representation.

    Returns
    -------
    MadGraphProcess
        The validated definition, with command lines in their original order.

    Raises
    ------
    ValueError
        If the fields or model name are invalid, ``generate`` is empty,
        or a definition or process expression is blank or spans multiple lines.
    """
    if isinstance(value, ProcessSpec):
        process = MadGraphProcess(
            model=value.model, define=value.definitions, generate=value.processes
        )
        place, define, generate = value.catalogue_key, "definitions", "processes"
    else:
        process = value
        place, define, generate = "process", "define", "generate"
    split_model_name(process.model, key_path(place, "model"))
    if not process.generate:
        raise ValueError(
            f"{place_subject(key_path(place, generate))} must hold at least "
            "one process line, got ()"
        )
    for name, lines in ((define, process.define), (generate, process.generate)):
        if any(not line.strip() or line.splitlines() != [line] for line in lines):
            raise ValueError(
                f"{place_subject(key_path(place, name))} must contain only "
                f"nonempty single lines, got {lines!r}"
            )
    return process


def resolve_process(
    spec: ProcessSpec, process: MadGraphProcess | None = None
) -> tuple[MadGraphProcess, Path | None]:
    """Validate the process definition before looking up its model directory.

    Parameters
    ----------
    spec : ProcessSpec
        Catalogue entry supplying the default process and the models directory.
    process : MadGraphProcess or None, optional
        A complete process definition that replaces the catalogue default.
        The models directory still comes from `spec`.

    Returns
    -------
    tuple[MadGraphProcess, Path or None]
        The validated process and its local model directory. Only the second
        element is `None` when MadGraph must find the model by name.

    Raises
    ------
    ValueError
        If the selected process definition is invalid.
    UnreadableFileError
        If the model path is not a directory or cannot be checked.
    """
    process = read_process(spec if process is None else process)
    base = process.model.partition("-")[0]
    root = spec.models_dir.location(spec.base_dir)
    directory = validate_path(
        root / base,
        "directory",
        required=False,
        subject=place_subject(f"{spec.catalogue_key}.models_dir"),
        remedy="Restore the directory, or change the path in the catalogue.",
    )
    return process, directory


def model_directory(
    spec: ProcessSpec, process: MadGraphProcess | None = None
) -> Path | None:
    """Return the local model directory, or `None` if there is no local copy.

    See :func:`resolve_process` for the selection and validation rules.
    """
    return resolve_process(spec, process)[1]
