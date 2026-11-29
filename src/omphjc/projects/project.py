"""Projects: the workspace of a workflow, with the configuration that it runs.

A project is the directory that holds the artifacts of one workflow: the
configuration that it runs, and the jobs that run it with their inputs,
outputs, logs and records. It is made once. From then on it holds a read-only
copy of the configuration file, which every job runs, and ``project.json``,
which records the directory that the file was taken from and the fingerprint
of the copy::

    <project_dir>/
      catalogue.yaml      the copy of the configuration file, read-only
      project.json        the source directory and the fingerprint of the copy
      <process>/job_<n>/  the jobs (omphjc.jobs.job)

The application gives the format class of the file, a
:class:`~omphjc.formats.yaml_file.YAMLFile`, and the name of the copy. A
relative path in the file resolves against the source directory, so the files
that the configuration names are not copied. The fingerprint covers the parsed
value of the copy: a change of layout or comments keeps it, and any other
change is refused when the copy is read::

    {
      "schema": 1,
      "configuration": {
        "file_name": "catalogue.yaml",
        "source_dir": "/opt/omphjc/config",
        "fingerprint": "catalogue-v1:3f9a…"
      },
      "omphjc_version": "0.1.0"
    }
"""

import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Generic, TypeVar

import yaml

from omphjc import __version__
from omphjc.comparison import Difference
from omphjc.formats.yaml_file import YAMLFile
from omphjc.projects.record_file import RecordFile
from omphjc.safe_paths import inside, working_directory

_ConfigurationT = TypeVar("_ConfigurationT", bound=YAMLFile)

_READ_ONLY = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH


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
    """The content of ``project.json``: the configuration file of a project.

    Parameters
    ----------
    configuration : ConfigurationRecord
        The copy of the configuration file and where it came from.
    omphjc_version : str, optional
        The version of omphjc that made the project.
    """

    file_name: ClassVar[str] = "project.json"

    configuration: ConfigurationRecord
    omphjc_version: str = field(default=__version__, compare=False)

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
    they read and make.

    Parameters
    ----------
    root_dir : Path
        The project directory.
    record : ProjectRecord
        The content of its ``project.json``.
    configuration_class : type
        The format class of the configuration file.
    """

    root_dir: Path
    record: ProjectRecord
    configuration_class: type[_ConfigurationT]

    @staticmethod
    def init(
        root_dir: Path,
        source_path: Path,
        configuration_class: type[_ConfigurationT],
        file_name: str,
    ) -> "Project[_ConfigurationT]":
        """Make `root_dir` a project of the file at `source_path`.

        A directory that is not a project yet gets a copy of the file, byte for
        byte and read-only, named `file_name`, and a ``project.json``. A
        project keeps the copy it has, and the file given must then hold the
        same values.

        Parameters
        ----------
        root_dir : Path
            The directory, which is made if it does not exist.
        source_path : Path
            The configuration file.
        configuration_class : type
            The format class of the file.
        file_name : str
            The name of the copy, a plain name.

        Raises
        ------
        ConfigurationMismatchError
            If `root_dir` is a project whose copy holds other values.
        ChangedConfigurationError
            If `root_dir` is a project whose copy has changed.
        FileExistsError
            If `root_dir` holds a file named `file_name` but no
            ``project.json``, and the file is not a copy of `source_path`.
        yaml.YAMLError
            If the file is not YAML.
        ValueError
            If `root_dir` is a filesystem root, or `file_name` is not a plain
            name.
        """
        root_dir = working_directory(root_dir)
        if (root_dir / ProjectRecord.file_name).exists():
            project = Project.read(root_dir, configuration_class)
            project.validate_configuration(source_path)
            return project
        configuration_class.read(source_path)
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
            fingerprint=configuration_class.read(copy_path).fingerprint(),
        )
        record = ProjectRecord(configuration)
        record.create(root_dir / ProjectRecord.file_name)
        return Project(root_dir, record, configuration_class)

    @staticmethod
    def read(
        root_dir: Path, configuration_class: type[_ConfigurationT]
    ) -> "Project[_ConfigurationT]":
        """Return the project in `root_dir`, which reads its copy as `configuration_class`.

        Raises
        ------
        NotAProjectError
            If `root_dir` holds no ``project.json``.
        RecordFileError
            If ``project.json`` cannot be read.
        ValueError
            If `root_dir` is a filesystem root.
        """
        root_dir = working_directory(root_dir)
        record_path = root_dir / ProjectRecord.file_name
        if not record_path.is_file():
            raise NotAProjectError(root_dir)
        return Project(root_dir, ProjectRecord.read(record_path), configuration_class)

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
            copy = self.configuration_class.read(path)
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
