"""Projects and the ``project.json`` record of each.

A project is a workflow with its configuration, its jobs and their tasks. It
keeps them in one directory, with the configuration file that every job runs
and the files that the configuration names::

    <project_dir>/
      project.json        the name and kind of the project, and the
                          fingerprint of the configuration file
      config/             the configuration, read-only
        catalogue.yaml      the configuration file
        ...                 the files that it names
      <process>/job_<n>/  the jobs

Each kind of project is a subclass of :class:`Project`.
"""

import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Generic, TypeVar, cast

import yaml

from omphjc import __version__
from omphjc.filetree import find_enclosing_dir, tree_files
from omphjc.formats.yaml_file import YAMLFile
from omphjc.projects.record_file import RecordFile, RecordFileError
from omphjc.projects.registry import ProjectRegistry
from omphjc.safe_paths import (
    inside,
    normalize_path,
    require_portable_name,
    working_directory,
)

_ConfigurationT = TypeVar("_ConfigurationT", bound=YAMLFile)
_ProjectT = TypeVar("_ProjectT", bound="Project[Any]")

CONFIG_DIR_NAME = "config"

_READ_ONLY = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH


class NotAProjectError(ValueError):
    """A path that leads to no project.

    Parameters
    ----------
    path : Path
        The directory that is not a project, or the path that no project
        holds.
    problem : str
        What is wrong with the path, said of it, such as
        ``"is not a project: it holds no project.json"``.
    """

    def __init__(self, path: Path, problem: str) -> None:
        super().__init__(f"{path} {problem}")
        self.path = path


class ProjectRecordError(RecordFileError):
    """A ``project.json`` that cannot be read.

    Unless another remedy is given, the message suggests restoring the file or
    starting a new project.
    """

    def __init__(self, path: Path, problem: str, remedy: str | None = None) -> None:
        if remedy is None:
            remedy = (
                "The file was changed after omphjc wrote it, or another version "
                "of omphjc wrote it. Restore the file, or start a new project in "
                "another directory."
            )
        super().__init__(path, problem, remedy)


class ChangedConfigurationError(ValueError):
    """A project's configuration file that was edited or removed.

    Parameters
    ----------
    copy_path : Path
        The configuration file in the project.
    problem : str
        What is wrong with it, such as ``"is missing"``.
    """

    def __init__(self, copy_path: Path, problem: str) -> None:
        super().__init__(
            f"{copy_path} {problem}. Restore the file, or start a new project in "
            "another directory."
        )
        self.copy_path = copy_path


@dataclass(frozen=True)
class ConfigurationRecord:
    """The configuration file of a project.

    Parameters
    ----------
    file_name : str
        The name of the file in the ``config`` directory of the project.
    fingerprint : str
        The fingerprint of the file.
    """

    file_name: str
    fingerprint: str


@dataclass(frozen=True)
class ProjectRecord(RecordFile):
    """The content of ``project.json``.

    Parameters
    ----------
    name : str
        The name of the project.
    kind : str
        The kind of the project (:attr:`Project.kind`).
    configuration : ConfigurationRecord
        The configuration file of the project.
    omphjc_version : str, optional
        The version of omphjc that made the project.
    """

    file_name: ClassVar[str] = "project.json"
    schema_version: ClassVar[int] = 4
    read_error: ClassVar[type[RecordFileError]] = ProjectRecordError

    name: str
    kind: str
    configuration: ConfigurationRecord
    omphjc_version: str = field(default=__version__, compare=False)

    def __post_init__(self) -> None:
        require_portable_name(self.name, what="project name")

    def as_record(self) -> dict[str, Any]:
        """Return the record as JSON values."""
        return asdict(self)

    @classmethod
    def from_record(cls, record: dict[str, Any], root_dir: Path) -> "ProjectRecord":
        """Make the record from its JSON values."""
        return cls(
            name=record["name"],
            kind=record["kind"],
            configuration=ConfigurationRecord(**record["configuration"]),
            omphjc_version=record["omphjc_version"],
        )


@dataclass(frozen=True)
class Project(Generic[_ConfigurationT]):
    """A workflow with its configuration, its jobs and their tasks.

    A project keeps everything in one directory, which holds the record
    ``project.json``, the directory ``config`` and the jobs. ``config`` holds
    the configuration file and the files that it names, and every job runs
    that configuration. A project is made with :meth:`init` and opened with
    :meth:`from_dir`. Each kind of project is a subclass that sets the class
    attributes below and gives the registry of its projects (:meth:`registry`).

    Attributes
    ----------
    kind : str
        A fixed identifier of the subclass, such as ``"mc-production"``,
        recorded in ``project.json``.
    configuration_class : type
        The format class that reads the configuration file. It is the class
        given as the type parameter.
    configuration_file_name : str
        The name of the configuration file in the ``config`` directory.

    Parameters
    ----------
    root_dir : Path
        The project directory.
    record : ProjectRecord
        The content of its ``project.json``.
    """

    kind: ClassVar[str]
    configuration_class: ClassVar[type[YAMLFile]]
    configuration_file_name: ClassVar[str]

    root_dir: Path
    record: ProjectRecord

    @classmethod
    def init(
        cls: type[_ProjectT],
        name: str,
        source_path: Path,
        *,
        root_dir: Path | None = None,
        make_active: bool = True,
    ) -> _ProjectT:
        """Make the project `name` from a configuration file.

        The file and the files that it names are copied into the ``config``
        directory of the project, read-only, and the project is added to the
        registry. Calling this again for the same project, name and file
        changes nothing.

        Parameters
        ----------
        name : str
            The name of the project.
        source_path : Path
            The configuration file to copy.
        root_dir : Path, optional
            The project directory, made if needed. Defaults to ``./<name>``.
        make_active : bool, optional
            Whether to make the project the active project. Defaults to
            ``True``.

        Raises
        ------
        ChangedConfigurationError
            If the project's configuration file has been edited.
        FileExistsError
            If the ``config`` directory already holds another file where a
            copy goes.
        yaml.YAMLError
            If the file is not YAML.
        ValueError
            If `name` is not a valid project name or is registered with
            another directory, if `root_dir` already holds a project of
            another name, kind or configuration, if the kind of project
            refuses the file, if the file names a path outside its own
            directory, or if `root_dir` is a filesystem root.
        """
        require_portable_name(name, what="project name")
        root_dir = working_directory(Path(name) if root_dir is None else root_dir)
        cls.registry().validate_available(name, root_dir)
        if (root_dir / ProjectRecord.file_name).exists():
            project = cls.from_dir(root_dir)
            if project.name != name:
                raise ValueError(
                    f'{root_dir} already holds a project named "{project.name}". '
                    f'Use that name, or choose another directory for "{name}".'
                )
            project.validate_configuration(source_path)
            project.register()
            if make_active:
                project.make_active()
            return project
        cls._validate_source(source_path)
        cls.configuration_class.read(source_path)
        source_files = cls._source_files(source_path)
        source_dir = source_path.parent.resolve()
        config_dir = inside(root_dir, CONFIG_DIR_NAME)
        file_name = cls.configuration_file_name
        copy_path = inside(config_dir, file_name)
        cls._copy_read_only(source_path, copy_path)
        for file_path in source_files:
            cls._copy_read_only(
                file_path, config_dir / file_path.relative_to(source_dir)
            )
        configuration = ConfigurationRecord(
            file_name=file_name,
            fingerprint=cls.configuration_class.read(copy_path).fingerprint(),
        )
        record = ProjectRecord(name, cls.kind, configuration)
        record.create(root_dir / ProjectRecord.file_name)
        project = cls(root_dir, record)
        project.register()
        if make_active:
            project.make_active()
        return project

    @classmethod
    def from_dir(cls: type[_ProjectT], root_dir: Path) -> _ProjectT:
        """Open the project in `root_dir`.

        Raises
        ------
        NotAProjectError
            If `root_dir` holds no ``project.json``.
        ProjectRecordError
            If ``project.json`` cannot be read.
        ValueError
            If the project is of another kind than this class, or `root_dir`
            is a filesystem root.
        """
        root_dir = working_directory(root_dir)
        record_path = root_dir / ProjectRecord.file_name
        if not record_path.is_file():
            raise NotAProjectError(
                root_dir, f"is not a project: it holds no {ProjectRecord.file_name}"
            )
        record = ProjectRecord.read(record_path)
        if record.kind != cls.kind:
            raise ValueError(
                f'{root_dir} is a project of the kind "{record.kind}", and '
                f'{cls.__name__} opens projects of the kind "{cls.kind}". Open it '
                "with the tool or the class that made it."
            )
        return cls(root_dir, record)

    @classmethod
    def containing(cls: type[_ProjectT], path: Path) -> _ProjectT:
        """Open the project that holds `path`.

        The project is found as git finds a repository from a directory
        inside it: `path` is looked at first, then each directory above it,
        and the first that holds a ``project.json`` is the project. No
        registry is read.

        Raises
        ------
        NotAProjectError
            If neither `path` nor a directory above it holds a
            ``project.json``.
        ProjectRecordError, ValueError
            If the project that is found is refused (:meth:`from_dir`).
        """
        path = normalize_path(path)
        root_dir = find_enclosing_dir(path, ProjectRecord.file_name)
        if root_dir is None:
            raise NotAProjectError(
                path,
                "is not in a project: neither it nor a directory above it holds "
                f"a {ProjectRecord.file_name}",
            )
        return cls.from_dir(root_dir)

    @classmethod
    def registry(cls) -> ProjectRegistry:
        """Return the registry that lists the projects of this kind.

        A subclass says where its registry is kept.
        """
        raise NotImplementedError

    @classmethod
    def _validate_source(cls, source_path: Path) -> None:
        """Refuse a configuration file before it is copied.

        The base class accepts any file; a subclass refuses the files it cannot
        run.
        """

    @classmethod
    def _named_paths(cls, source_path: Path) -> list[str]:
        """Return the paths that the configuration file names and a job reads.

        Each is the path of a file or a directory as the file writes it,
        relative to the directory of the file. The base class names none.
        """
        return []

    @classmethod
    def _source_files(cls, source_path: Path) -> list[Path]:
        """Return the files to copy with the configuration file at `source_path`.

        They are the files that the configuration file names, and the files
        under each directory that it names.

        Raises
        ------
        ValueError
            If a path leaves the directory of the configuration file, or a
            directory holds a symbolic link.
        """
        source_dir = source_path.parent.resolve()
        files: list[Path] = []
        for relative_path in cls._named_paths(source_path):
            named_path = (source_dir / relative_path).resolve()
            if not named_path.is_relative_to(source_dir):
                raise ValueError(
                    f"{source_path} names {relative_path!r}, which is outside the "
                    f"directory of the file, {source_dir}. Move it into that "
                    "directory, or give its absolute path."
                )
            files += tree_files(named_path) if named_path.is_dir() else [named_path]
        return files

    @staticmethod
    def _copy_read_only(source_path: Path, copy_path: Path) -> None:
        """Copy the file at `source_path` to `copy_path`, read-only.

        An equal file that is already at `copy_path` is kept.

        Raises
        ------
        FileExistsError
            If another file is at `copy_path`.
        """
        source_bytes = source_path.read_bytes()
        copy_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with copy_path.open("xb") as stream:
                stream.write(source_bytes)
        except FileExistsError:
            # An equal copy is left by an earlier call that stopped before it
            # wrote project.json.
            if copy_path.read_bytes() != source_bytes:
                raise FileExistsError(
                    f"{copy_path} is already there and is not a copy of "
                    f"{source_path}. Move it away, or choose another directory "
                    "for the project."
                ) from None
        copy_path.chmod(_READ_ONLY)

    @property
    def name(self) -> str:
        """The name of the project."""
        return self.record.name

    def register(self) -> None:
        """Add the project to the registry, under its name.

        Raises
        ------
        ValueError
            If another directory is registered under the name.
        """
        self.registry().register(self.name, self.root_dir)

    def make_active(self) -> None:
        """Make the project the active project of its registry.

        Raises
        ------
        ValueError
            If the project is not registered.
        """
        self.registry().make_active(self.name)

    @property
    def config_dir(self) -> Path:
        """The directory of the configuration file and the files that it names."""
        return inside(self.root_dir, CONFIG_DIR_NAME)

    @property
    def configuration_path(self) -> Path:
        """The configuration file of the project."""
        return inside(self.config_dir, self.record.configuration.file_name)

    def configuration(self) -> _ConfigurationT:
        """Return the configuration, after checking the fingerprint of its file.

        Raises
        ------
        ChangedConfigurationError
            If the file is missing, is not YAML or has been edited.
        """
        path = self.configuration_path
        try:
            # The class attribute names the class of the type parameter.
            copy = cast(_ConfigurationT, self.configuration_class.read(path))
        except FileNotFoundError:
            raise ChangedConfigurationError(path, "is missing") from None
        except yaml.YAMLError:
            raise ChangedConfigurationError(path, "is no longer YAML") from None
        expected = self.record.configuration.fingerprint
        found = copy.fingerprint()
        if found != expected:
            raise ChangedConfigurationError(
                path,
                f"has changed since the project was made: {ProjectRecord.file_name} "
                f'records fingerprint "{expected}", and the copy has fingerprint '
                f'"{found}"',
            )
        return copy

    def validate_configuration(self, path: Path) -> None:
        """Check that the file at `path` matches the project's configuration.

        Raises
        ------
        ChangedConfigurationError
            If the project's configuration file has been edited.
        yaml.YAMLError
            If the file at `path` is not YAML.
        ValueError
            If the file holds other values. The message lists them.
        """
        given = self.configuration_class.read(path)
        differences = given.differences(self.configuration())
        if differences:
            lines = "".join(f"\n  {difference}" for difference in differences)
            raise ValueError(
                f"{path} differs from {self.configuration_path}, the copy that the "
                f"project runs:{lines}\nUse the file that the project was made "
                "with, or start a new project in another directory."
            )
