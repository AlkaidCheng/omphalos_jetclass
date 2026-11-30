"""Projects: the workspace of a workflow, with the configuration that it runs.

A project is the directory that holds the artifacts of one workflow: the
configuration that it runs, and the jobs that run it with their inputs,
outputs, logs and records. It is made once. From then on it holds a read-only
copy of the configuration file, which every job runs, and ``project.json``,
which records the name and the kind of the project, the directory that the
file was taken from and the fingerprint of the copy::

    <project_dir>/
      catalogue.yaml      the copy of the configuration file, read-only
      project.json        the name, the kind, the source directory and the
                          fingerprint
      <process>/job_<n>/  the jobs (omphjc.jobs.job)

A kind of project is a subclass of :class:`Project`, which states its kind,
the format class of the file, a :class:`~omphjc.formats.yaml_file.YAMLFile`,
and the name of the copy. A project is opened by the class of its kind, and
its name is given when it is made. A relative path in the file resolves
against the source directory, so the files that the configuration names are
not copied. The fingerprint covers the parsed value of the copy: a change of
layout or comments keeps it, and any other change is refused when the copy is
read::

    {
      "schema": 3,
      "name": "dev",
      "kind": "mc-production",
      "configuration": {
        "file_name": "catalogue.yaml",
        "source_dir": "/opt/omphjc/config",
        "fingerprint": "catalogue-v1:3f9a…"
      },
      "omphjc_version": "0.1.0"
    }
"""

import re
import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Generic, TypeVar, cast

import yaml

from omphjc import __version__
from omphjc.comparison import Difference
from omphjc.formats.yaml_file import YAMLFile
from omphjc.projects.record_file import RecordFile, RecordFileError
from omphjc.safe_paths import inside, working_directory

_ConfigurationT = TypeVar("_ConfigurationT", bound=YAMLFile)
_ProjectT = TypeVar("_ProjectT", bound="Project[Any]")

_READ_ONLY = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH

# A project name, safe as a directory name on every system. It is lowercase
# because macOS and Windows ignore case in file names.
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
# Names that Windows reserves for devices, with or without a suffix:
# https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{digit}" for digit in "0123456789"}
    | {f"lpt{digit}" for digit in "0123456789"}
)


def validate_project_name(name: str) -> None:
    """Check that `name` is a valid project name.

    A project name has only lowercase letters, digits, ``_`` and ``-``, starts
    with a letter or a digit, and is not a Windows device name such as ``con``.

    Raises
    ------
    ValueError
        If `name` is not a valid project name.
    """
    if not _PROJECT_NAME.fullmatch(name):
        reason = (
            'use only lowercase letters, digits, "_" and "-", and start with a '
            "letter or a digit"
        )
    elif name in _RESERVED_NAMES:
        reason = "Windows reserves this name for a device"
    else:
        return
    raise ValueError(f'Invalid project name "{name}": {reason}.')


class NotAProjectError(ValueError):
    """A directory that is not a project: it holds no ``project.json``.

    Parameters
    ----------
    root_dir : Path
        The directory.
    """

    def __init__(self, root_dir: Path) -> None:
        super().__init__(
            f"{root_dir} is not a project: it holds no {ProjectRecord.file_name}"
        )
        self.root_dir = root_dir


class ProjectKindError(ValueError):
    """A project of another kind than the class that was asked to open it.

    Parameters
    ----------
    root_dir : Path
        The project directory.
    kind : str
        The kind that its ``project.json`` records.
    project_class : type
        The class that was asked to open it.
    """

    def __init__(
        self, root_dir: Path, kind: str, project_class: "type[Project[Any]]"
    ) -> None:
        super().__init__(
            f'{root_dir} is a project of the kind "{kind}", and '
            f"{project_class.__name__} opens projects of the kind "
            f'"{project_class.kind}". Open it with the tool or the class '
            "that made it."
        )
        self.root_dir = root_dir
        self.kind = kind


class ProjectRecordError(RecordFileError):
    """A ``project.json`` that cannot be read as the record of its project.

    Unless the error is given another remedy, the message ends with the likely
    cause and the ways to go on:

    - The cause: the file was changed after omphjc wrote it, or another version
      of omphjc wrote it.
    - The ways to go on: restore the file, or start a new project in another
      directory.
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
    """The copy of a project's configuration file is not the one the project made.

    The message names the copy, says what is wrong with it and gives the two
    ways on: restore the file, or start a new project.

    Parameters
    ----------
    copy_path : Path
        The copy.
    problem : str
        What is wrong with the copy, said of it, such as ``"is missing"``.
    """

    def __init__(self, copy_path: Path, problem: str) -> None:
        super().__init__(
            f"{copy_path} {problem}. Restore the file, or start a new project in "
            "another directory."
        )
        self.copy_path = copy_path


class ConfigurationMismatchError(ValueError):
    """A configuration file given to a project holds other values than its copy.

    The message names each value that differs, with the copy's value as the
    expected one.

    Parameters
    ----------
    given_path : Path
        The file given.
    copy_path : Path
        The project's copy.
    differences : list[Difference]
        The values that differ.
    """

    def __init__(
        self, given_path: Path, copy_path: Path, differences: list[Difference]
    ) -> None:
        lines = "".join(f"\n  {difference}" for difference in differences)
        super().__init__(
            f"{given_path} differs from {copy_path}, the copy that the project "
            f"runs:{lines}\nUse the file that the project was made with, or start "
            "a new project in another directory."
        )
        self.differences = differences


@dataclass(frozen=True)
class ConfigurationRecord:
    """Where the configuration file of a project came from, and its fingerprint.

    Parameters
    ----------
    file_name : str
        The name of the copy in the project directory.
    source_dir : Path
        The directory that the file was taken from, absolute and resolved. A
        relative path in the file resolves against it.
    fingerprint : str
        The fingerprint of the copy.
    """

    file_name: str
    source_dir: Path
    fingerprint: str


@dataclass(frozen=True)
class ProjectRecord(RecordFile):
    """The content of ``project.json``: the name, the kind and the configuration.

    Parameters
    ----------
    name : str
        The name of the project.
    kind : str
        The kind of the project, the :attr:`Project.kind` of the class that
        made it.
    configuration : ConfigurationRecord
        The copy of the configuration file and where it came from.
    omphjc_version : str, optional
        The version of omphjc that made the project.
    """

    file_name: ClassVar[str] = "project.json"
    schema_version: ClassVar[int] = 3
    read_error: ClassVar[type[RecordFileError]] = ProjectRecordError

    name: str
    kind: str
    configuration: ConfigurationRecord
    omphjc_version: str = field(default=__version__, compare=False)

    def __post_init__(self) -> None:
        validate_project_name(self.name)

    def as_record(self) -> dict[str, Any]:
        """Return the fields by name, with the source directory as text."""
        record = asdict(self)
        record["configuration"]["source_dir"] = str(self.configuration.source_dir)
        return record

    @classmethod
    def from_record(cls, record: dict[str, Any], root_dir: Path) -> "ProjectRecord":
        """Return the record that `record` describes."""
        configuration = record["configuration"]
        return cls(
            name=record["name"],
            kind=record["kind"],
            configuration=ConfigurationRecord(
                **{**configuration, "source_dir": Path(configuration["source_dir"])}
            ),
            omphjc_version=record["omphjc_version"],
        )


@dataclass(frozen=True)
class Project(Generic[_ConfigurationT]):
    """The workspace of one workflow: its configuration and its jobs.

    The project directory holds a read-only copy of the configuration file,
    which every job of the project runs, and the jobs, with everything that
    they read and make. A project has a name, given when it is made, and its
    directory is named after it unless another is given. A kind of project is
    a subclass, which states its kind, the format of its configuration file
    and the name of the copy, and may refuse a file before it is copied
    (:meth:`_validate_source`).

    Attributes
    ----------
    kind : str
        The identifier of the kind of project, such as ``"mc-production"``,
        which ``project.json`` records. It is not the name of the class, so
        renaming the class changes no record.
    configuration_class : type
        The format class of the configuration file, a
        :class:`~omphjc.formats.yaml_file.YAMLFile`. The type parameter of
        the subclass names the same class.
    configuration_file_name : str
        The name of the copy in the project directory.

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
    ) -> _ProjectT:
        """Make the project `name` from a configuration file.

        The file is copied into the project, read-only. Calling this again for
        the same project, name and file changes nothing.

        Parameters
        ----------
        name : str
            The name of the project.
        source_path : Path
            The configuration file to copy.
        root_dir : Path, optional
            The project directory, made if needed. Defaults to ``./<name>``.

        Raises
        ------
        ConfigurationMismatchError
            If `root_dir` is already a project of another configuration.
        ChangedConfigurationError
            If the project's configuration file has been edited.
        FileExistsError
            If `root_dir` holds another file with the name of the project's
            configuration file.
        yaml.YAMLError
            If the file is not YAML.
        ValueError
            If `name` is not a valid project name, `root_dir` already holds a
            project of another name, the kind of project refuses the file, or
            `root_dir` is a filesystem root.
        """
        validate_project_name(name)
        root_dir = working_directory(Path(name) if root_dir is None else root_dir)
        if (root_dir / ProjectRecord.file_name).exists():
            project = cls.from_dir(root_dir)
            if project.name != name:
                raise ValueError(
                    f'{root_dir} already holds a project named "{project.name}". '
                    f'Use that name, or choose another directory for "{name}".'
                )
            project.validate_configuration(source_path)
            return project
        cls._validate_source(source_path)
        cls.configuration_class.read(source_path)
        file_name = cls.configuration_file_name
        copy_path = inside(root_dir, file_name)
        source_bytes = source_path.read_bytes()
        root_dir.mkdir(parents=True, exist_ok=True)
        try:
            with copy_path.open("xb") as stream:
                stream.write(source_bytes)
        except FileExistsError:
            # A copy equal to the file is left by an earlier call that stopped
            # before it wrote project.json.
            if copy_path.read_bytes() != source_bytes:
                raise FileExistsError(
                    f"{root_dir} holds {file_name} but no {ProjectRecord.file_name}, "
                    f"and {file_name} is not a copy of {source_path}. Move it "
                    "away, or choose another directory."
                ) from None
        copy_path.chmod(_READ_ONLY)
        configuration = ConfigurationRecord(
            file_name=file_name,
            source_dir=source_path.parent.resolve(),
            fingerprint=cls.configuration_class.read(copy_path).fingerprint(),
        )
        record = ProjectRecord(name, cls.kind, configuration)
        record.create(root_dir / ProjectRecord.file_name)
        return cls(root_dir, record)

    @classmethod
    def from_dir(cls: type[_ProjectT], root_dir: Path) -> _ProjectT:
        """Return the project whose directory is `root_dir`.

        Raises
        ------
        NotAProjectError
            If `root_dir` holds no ``project.json``.
        ProjectRecordError
            If ``project.json`` cannot be read, or another version of omphjc
            wrote it.
        ProjectKindError
            If the project is of another kind than this class.
        ValueError
            If `root_dir` is a filesystem root.
        """
        root_dir = working_directory(root_dir)
        record_path = root_dir / ProjectRecord.file_name
        if not record_path.is_file():
            raise NotAProjectError(root_dir)
        record = ProjectRecord.read(record_path)
        if record.kind != cls.kind:
            raise ProjectKindError(root_dir, record.kind, cls)
        return cls(root_dir, record)

    @classmethod
    def _validate_source(cls, source_path: Path) -> None:
        """Refuse the file at `source_path` before a project copies it.

        A project of this class takes any file that its format reads; a
        subclass refuses the files that its kind of project cannot run.
        """

    @property
    def name(self) -> str:
        """The name of the project."""
        return self.record.name

    @property
    def configuration_path(self) -> Path:
        """The copy of the configuration file."""
        return inside(self.root_dir, self.record.configuration.file_name)

    @property
    def source_dir(self) -> Path:
        """The directory that the configuration file was taken from."""
        return self.record.configuration.source_dir

    def configuration(self) -> _ConfigurationT:
        """Return the copy of the configuration file, checked against its fingerprint.

        Raises
        ------
        ChangedConfigurationError
            If the copy is missing, is not YAML, or has another fingerprint
            than the one that ``project.json`` records.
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
        """Refuse a configuration file that holds other values than the copy.

        Raises
        ------
        ConfigurationMismatchError
            If the file at `path` holds other values than the copy.
        ChangedConfigurationError
            If the copy has changed.
        yaml.YAMLError
            If the file at `path` is not YAML.
        """
        given = self.configuration_class.read(path)
        differences = given.differences(self.configuration())
        if differences:
            raise ConfigurationMismatchError(path, self.configuration_path, differences)
