"""The registry of a user's projects, which finds a project by its name."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omphjc.projects.record_file import RecordFile
from omphjc.safe_paths import require_portable_name, working_directory

# The file of a project, relative to the directory that holds the registry.
_ENTRY_PATH_TEMPLATE = "projects/{name}.json"


@dataclass(frozen=True)
class RegistryEntry(RecordFile):
    """One entry of the registry, which holds the directory of a project.

    Parameters
    ----------
    root_dir : Path
        The absolute directory of the project.
    """

    root_dir: Path

    def as_record(self) -> dict[str, Any]:
        """Return the entry as JSON values."""
        return {"root_dir": str(self.root_dir)}

    @classmethod
    def from_record(cls, record: dict[str, Any], root_dir: Path) -> "RegistryEntry":
        """Make the entry from its JSON values."""
        return cls(Path(record["root_dir"]))


@dataclass(frozen=True)
class ProjectRegistry:
    """A list of a user's projects, which gives the directory of each by name.

    Each project has one file in the registry, ``projects/<name>.json``.

    Parameters
    ----------
    home_dir : Path
        The directory that holds the registry.
    """

    home_dir: Path

    def register(self, name: str, root_dir: Path) -> None:
        """Add the project `name`, whose directory is `root_dir`.

        Registering a project again with the same directory changes nothing.

        Raises
        ------
        ValueError
            If `name` is not a valid project name, or is registered with
            another directory.
        """
        root_dir = working_directory(root_dir)
        self.validate_available(name, root_dir)
        entry_path = self._entry_path(name)
        entry_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            RegistryEntry(root_dir).create(entry_path)
        except FileExistsError:
            # Another call registered the name after the check above.
            self.validate_available(name, root_dir)

    def validate_available(self, name: str, root_dir: Path) -> None:
        """Check that `name` is free, or registered with `root_dir` already.

        Raises
        ------
        ValueError
            If `name` is not a valid project name, or is registered with
            another directory.
        """
        registered_dir = self._registered_dir(name)
        if registered_dir not in (None, working_directory(root_dir)):
            raise ValueError(
                f'A project named "{name}" is already registered in '
                f"{registered_dir}. Unregister it first, or choose another name."
            )

    def unregister(self, name: str) -> Path:
        """Remove the project `name` from the registry and return its directory.

        Only the entry is removed. The project directory stays as it is.

        Raises
        ------
        ValueError
            If no project named `name` is registered.
        """
        registered_dir = self._registered_dir(name)
        if registered_dir is None:
            raise ValueError(f'No project named "{name}" is registered.')
        self._entry_path(name).unlink()
        return registered_dir

    def entries(self) -> dict[str, Path]:
        """Return the directory of each registered project, by name."""
        entry_paths = self.home_dir.glob(_ENTRY_PATH_TEMPLATE.format(name="*"))
        return {
            entry_path.stem: RegistryEntry.read(entry_path).root_dir
            for entry_path in sorted(entry_paths)
        }

    def _entry_path(self, name: str) -> Path:
        """Return the file of the project `name`, after checking the name."""
        require_portable_name(name, what="project name")
        return self.home_dir / _ENTRY_PATH_TEMPLATE.format(name=name)

    def _registered_dir(self, name: str) -> Path | None:
        """Return the directory registered for `name`, or None if there is none."""
        entry_path = self._entry_path(name)
        if not entry_path.is_file():
            return None
        return RegistryEntry.read(entry_path).root_dir
