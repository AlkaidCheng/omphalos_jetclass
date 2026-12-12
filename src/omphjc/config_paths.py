"""Locate the configuration included with the package and the user's directory.

The repository keeps the configuration in ``config/`` at the top level. The
directory holds:

- the process catalogues, one YAML file each at its top, named after the
  catalogue (``jetclass.yaml``);
- the files a run reads (models, MadSpin and Delphes cards);
- the official JetClass cards, under ``references/``, kept for comparison.

The package reaches the same directory as ``omphjc/config``, so an installed
package finds its copy next to its own modules. Every accessor returns a real
filesystem path that external tools such as MadGraph can use.

What omphjc keeps for a user, such as the registry of projects, is in the
user's omphjc directory (:func:`user_home_dir`).
"""

import os
import shutil
from importlib.resources import files
from pathlib import Path

from omphjc.file_access import PathStatus
from omphjc.safe_paths import inside, normalize_path

DEFAULT_CATALOGUE_NAME = "jetclass"
USER_HOME_VARIABLE = "OMPHJC_HOME"
DEFAULT_USER_HOME_DIR = Path("~/.omphjc")

_CATALOGUE_SUFFIX = ".yaml"
_YAML_SUFFIXES = (".yaml", ".yml")
_IGNORED_ON_EXPORT = shutil.ignore_patterns("__pycache__", "*.pyc")


def config_dir() -> Path:
    """Return the directory holding the package's configuration."""
    return Path(str(files("omphjc") / "config"))


def user_home_dir() -> Path:
    """Return the user's omphjc directory.

    It is the directory that the environment variable ``OMPHJC_HOME`` names,
    or ``~/.omphjc`` when the variable is unset or empty.
    """
    return normalize_path(os.environ.get(USER_HOME_VARIABLE) or DEFAULT_USER_HOME_DIR)


def catalogue_path(name: str = DEFAULT_CATALOGUE_NAME) -> Path:
    """Return the path of the catalogue `name` that the package includes.

    Raises
    ------
    ValueError
        If `name` is not a plain name.
    """
    return inside(config_dir(), f"{name}{_CATALOGUE_SUFFIX}")


def catalogue_names() -> list[str]:
    """Return the names of the catalogues that the package includes, sorted."""
    return sorted(path.stem for path in config_dir().glob(f"*{_CATALOGUE_SUFFIX}"))


def resolve_catalogue(name_or_path: str) -> Path:
    """Return the path of the catalogue that `name_or_path` names.

    A value with a directory part or a ``.yaml`` or ``.yml`` suffix is the path
    of a file, such as ``./my_config/jetclass.yaml``. Any other value is the
    name of a catalogue that the package includes, such as ``jetclass``.

    Raises
    ------
    FileNotFoundError
        If a path does not lead to a regular file, such as a path that does
        not exist or a directory, or what is at it cannot be looked at, as
        under a directory that cannot be searched. The message says which.
        Whether the file can be read is found when it is opened.
    ValueError
        If the package includes no catalogue of the name; the message lists
        the names it includes.
    """
    given = Path(name_or_path)
    if given.name != name_or_path or given.suffix in _YAML_SUFFIXES:
        problem = PathStatus.observe(given).describe("file")
        if problem is not None:
            raise FileNotFoundError(f"{name_or_path} {problem}")
        return given
    names = catalogue_names()
    if name_or_path not in names:
        raise ValueError(
            f"omphjc includes no catalogue named {name_or_path!r}; name one of "
            f"{', '.join(names)}, or give the path of a file"
        )
    return catalogue_path(name_or_path)


def delphes_reference_card_path() -> Path:
    """Return the path of the official JetClass Delphes card."""
    return config_dir() / "references" / "jetclass" / "delphes_card.tcl"


def export_config(destination_dir: Path) -> Path:
    """Copy the package's configuration to `destination_dir` for editing.

    Parameters
    ----------
    destination_dir : Path
        Directory to create. It must not exist yet.

    Returns
    -------
    Path
        The created directory.

    Raises
    ------
    FileExistsError
        If `destination_dir` already exists.
    """
    if destination_dir.exists():
        raise FileExistsError(f"{destination_dir} already exists")
    shutil.copytree(config_dir(), destination_dir, ignore=_IGNORED_ON_EXPORT)
    return destination_dir
