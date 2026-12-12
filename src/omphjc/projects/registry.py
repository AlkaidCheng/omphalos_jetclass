"""The registry of a user's projects, which finds a project by its name."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.exceptions import FileReadError, MissingFileError
from omphjc.file_access import validate_path
from omphjc.filetree import matching_paths
from omphjc.projects.record_file import RecordFile
from omphjc.safe_paths import NameRule, require_name, working_directory
from omphjc.schema import convert

# The file of a project and the file that names the active project, relative
# to the directory that holds the registry.
_ENTRY_PATH_TEMPLATE = "projects/{name}.json"
_ACTIVE_PROJECT_FILE_NAME = "active_project.json"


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
    def from_record(cls, record: dict[str, Any]) -> "RegistryEntry":
        """Make the entry from its JSON values."""
        return cls(Path(record["root_dir"]))


@dataclass(frozen=True)
class ActiveProject(RecordFile):
    """The file of the registry that names the active project.

    A file with invalid content is refused with the advice to name the active
    project again, which replaces the file.

    Parameters
    ----------
    name : str
        The name of the active project.
    """

    remedy: ClassVar[str | None] = (
        "Name the active project again with: omphjc project switch NAME"
    )

    name: str

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "ActiveProject":
        """Make the content from its JSON values.

        Raises
        ------
        ValueError
            If the name is not a string.
        """
        return cls(convert(record["name"], str, "name"))


@dataclass(frozen=True)
class ProjectRegistry:
    """A list of a user's projects, which gives the directory of each by name.

    Each project has one file in the registry, ``projects/<name>.json``. One
    project can be the active project, which ``active_project.json`` names.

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
        FileReadError
            If the registry cannot hold the entry (:meth:`validate_available`),
            or the name is taken but its entry cannot be read. A
            :class:`~omphjc.exceptions.MissingFileError` is raised for an
            entry that is a symbolic link to nothing, or that another call
            removes meanwhile.
        """
        root_dir = working_directory(root_dir)
        entry_path = self._entry_path(name)
        self._validate_entries_dir(entry_path.parent)
        entry_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            RegistryEntry(root_dir).create(entry_path)
        except FileExistsError:
            # The name is taken, which is allowed only with the same directory.
            registered_dir = RegistryEntry.read(entry_path).root_dir
            self._validate_registered_dir(name, registered_dir, root_dir)

    def validate_available(self, name: str, root_dir: Path) -> None:
        """Check that `name` can be registered with `root_dir`.

        The registry must be able to hold the entry of `name`, and the name
        must be free or registered with `root_dir` already.

        Raises
        ------
        ValueError
            If `name` is not a valid project name, or is registered with
            another directory.
        FileReadError
            If the folder of the entries is not a directory, or, when it is
            missing, the nearest of its parents that exists is not one. Also
            if the entry of `name` cannot be read, or is a symbolic link to
            nothing.
        """
        self._validate_entries_dir(self._entry_path(name).parent)
        registered_dir = self._registered_dir(name)
        if registered_dir is not None:
            self._validate_registered_dir(
                name, registered_dir, working_directory(root_dir)
            )

    def unregister(self, name: str) -> Path:
        """Remove the project `name` from the registry and return its directory.

        Only the entry is removed. The project directory stays as it is. If
        the project is the active one, no project is active afterwards.

        Raises
        ------
        ValueError
            If no project named `name` is registered.
        """
        registered_dir = self.directory(name)
        if self.active_name() == name:
            self._active_path.unlink()
        self._entry_path(name).unlink()
        return registered_dir

    def directory(self, name: str) -> Path:
        """Return the directory of the registered project `name`.

        Raises
        ------
        ValueError
            If no project named `name` is registered.
        FileReadError
            If the entry of `name` cannot be read, or is a symbolic link to
            nothing.
        """
        registered_dir = self._registered_dir(name)
        if registered_dir is None:
            raise ValueError(f'No project named "{name}" is registered.')
        return registered_dir

    def make_active(self, name: str) -> None:
        """Make the registered project `name` the active project.

        Raises
        ------
        ValueError
            If no project named `name` is registered.
        """
        self.directory(name)
        ActiveProject(name).write(self._active_path)

    def active_name(self) -> str | None:
        """Return the name of the active project, or None if no project is active.

        Raises
        ------
        UnreadableFileError
            If the file that names the active project cannot be read, such as
            a directory in its place.
        InvalidFileError
            If its content is invalid.
        """
        active = ActiveProject.read(self._active_path, required=False)
        return None if active is None else active.name

    def entries(self) -> dict[str, Path]:
        """Return the directory of each registered project, by name.

        Raises
        ------
        FileReadError
            If the folder that holds the entries cannot be read, so that a
            registered project could be missed, or an entry cannot be read.
        """
        try:
            entry_paths = matching_paths(
                self.home_dir, _ENTRY_PATH_TEMPLATE.format(name="*")
            )
        except FileReadError as error:
            raise error.with_context(subject="The registry of projects") from None
        return {
            entry_path.stem: RegistryEntry.read(entry_path).root_dir
            for entry_path in entry_paths
        }

    @property
    def _active_path(self) -> Path:
        """The file that names the active project."""
        return self.home_dir / _ACTIVE_PROJECT_FILE_NAME

    def _entry_path(self, name: str) -> Path:
        """Return the file of the project `name`, after checking the name."""
        require_name(name, NameRule.PORTABLE, what="project name")
        return self.home_dir / _ENTRY_PATH_TEMPLATE.format(name=name)

    @staticmethod
    def _validate_entries_dir(entries_dir: Path) -> None:
        """Refuse a folder of entries that is not a directory.

        Where nothing is at the folder, the nearest of its parents with
        something at it must be a directory, in which :meth:`register` makes the
        folder. A symbolic link to nothing is something: no folder can be made
        in its place.
        """
        for directory in (entries_dir, *entries_dir.parents):
            if _entry_at(directory) is not None:
                break
        validate_path(directory, "directory")

    def _validate_registered_dir(
        self, name: str, registered_dir: Path, root_dir: Path
    ) -> None:
        """Refuse `name` when its registered directory is not `root_dir`."""
        if registered_dir != root_dir:
            raise ValueError(
                f'A project named "{name}" is already registered in '
                f"{registered_dir}. Unregister it first, or choose another name."
            )

    def _registered_dir(self, name: str) -> Path | None:
        """Return the directory registered for `name`, or None if there is none.

        Raises
        ------
        FileReadError
            If the entry of `name` cannot be read, such as a directory in its
            place or an entry in a directory that cannot be searched. A
            :class:`~omphjc.exceptions.MissingFileError` is raised for an
            entry that is a symbolic link to nothing, which takes the name,
            since no entry can be made in its place.
        """
        entry_path = self._entry_path(name)
        try:
            return RegistryEntry.read(entry_path).root_dir
        except MissingFileError:
            if _entry_at(entry_path) is None:
                return None
            raise


def _entry_at(path: Path) -> Path | None:
    """Return `path` if something is at it, a symbolic link to nothing included.

    Raises
    ------
    UnreadableFileError
        If `path` cannot be looked at.
    """
    return validate_path(path, "any", required=False, follow_symlinks=False)
