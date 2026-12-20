"""Read the process and locate its model when MadGraph is requested."""

import re
from pathlib import Path
from typing import Any

from omphjc.file_access import validate_path
from omphjc.safe_paths import NameRule, require_name
from omphjc.schema import convert, key_path, place_subject
from omphjc.tools.madgraph.config import MadGraphConfig, MadGraphProcess

_MODEL_NAME = re.compile(r"[A-Za-z0-9_]+(-[A-Za-z0-9_]+)?")


def split_model_name(model: str, place: str = "model") -> tuple[str, str]:
    """Split a MadGraph model name into its directory name and restriction.

    Parameters
    ----------
    model : str
        Model name, optionally followed by a hyphen and a restriction.
    place : str, optional
        Field name to include in error messages.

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


def read_process(value: Any, place: str = "process") -> MadGraphProcess:
    """Validate a MadGraph process definition before building a script.

    Parameters
    ----------
    value : MadGraphProcess or mapping
        Model name, multiparticle definitions and process expressions.
    place : str, optional
        Field name to include in error messages.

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
    process: MadGraphProcess = convert(value, MadGraphProcess, place)
    split_model_name(process.model, key_path(place, "model"))
    if not process.generate:
        raise ValueError(
            f"{place_subject(key_path(place, 'generate'))} must hold at least "
            "one process line, got ()"
        )
    for name, lines in (("define", process.define), ("generate", process.generate)):
        if any(not line.strip() or line.splitlines() != [line] for line in lines):
            raise ValueError(
                f"{place_subject(key_path(place, name))} must contain only "
                f"nonempty single lines, got {lines!r}"
            )
    return process


def model_directory(
    config: MadGraphConfig,
    *,
    base_dir: Path,
    place: str = "madgraph",
) -> Path | None:
    """Find a local model after validating the selected process.

    Parameters
    ----------
    config : MadGraphConfig
        Default process and location of local models.
    base_dir : Path
        Directory against which to resolve a relative `models_dir`.
    place : str, optional
        Name of the configuration in diagnostics.

    Returns
    -------
    Path or None
        Directory of the model without its restriction suffix. If the
        directory is absent, MadGraph looks up the model by name.

    Raises
    ------
    ValueError
        If the selected process is invalid.
    UnreadableFileError
        If the local model path is not a directory or cannot be checked.
    """
    process = read_process(config.process, place)
    return find_model(process, config.models_dir.location(base_dir), place=place)


def find_model(
    process: MadGraphProcess, models_dir: Path, *, place: str = "madgraph"
) -> Path | None:
    """Look for the validated process model under `models_dir`.

    A missing folder lets MadGraph use a built-in model. An existing entry
    of the wrong kind is an error at `place` in the configuration.
    """
    return validate_path(
        models_dir / process.model_base,
        "directory",
        required=False,
        subject=place_subject(key_path(place, "models_dir")),
        remedy="Restore the model directory or supply a different model location.",
    )
