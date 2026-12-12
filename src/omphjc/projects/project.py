"""Projects and the ``project.json`` record of each.

A project is a workflow with its configuration, its jobs and their tasks. It
keeps them in one directory, with the configuration file that every job runs
and the files that the configuration names::

    <project_dir>/
      project.json        the name and kind of the project, and the
                          fingerprint of each file in config/
      config/             the configuration, read-only
        catalogue.yaml      the configuration file
        ...                 the files that it names, copied or linked
      <process>/job_<n>/  the jobs

Each kind of project is a subclass of :class:`Project`.
"""

import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Generic, NamedTuple, TypeVar, cast

from omphjc import __version__
from omphjc.comparison import Difference
from omphjc.exceptions import FileReadError, InvalidFileError
from omphjc.file_access import decode_text, read_regular_file, reading
from omphjc.filetree import (
    HIDDEN_NAME_PATTERNS,
    copy_read_only,
    find_enclosing_dir,
    finish_replacing_links,
    link_paths,
    replace_links_with_copies,
    tree_files,
)
from omphjc.formats.binary_file import BinaryFile
from omphjc.formats.yaml_file import YAMLFile
from omphjc.projects.record_file import RecordFile
from omphjc.projects.registry import ProjectRegistry
from omphjc.safe_paths import (
    NameRule,
    inside,
    is_occupied,
    normalize_path,
    relative_posix_path,
    require_name,
    working_directory,
)
from omphjc.schema import convert

_ConfigurationT = TypeVar("_ConfigurationT", bound=YAMLFile)
_ProjectT = TypeVar("_ProjectT", bound="Project[Any]")

CONFIG_DIR_NAME = "config"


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


class Finding(NamedTuple):
    """A problem found with one thing, such as a file of a project.

    Parameters
    ----------
    subject : str
        What the problem is with, such as the path of a file.
    problem : str
        What is wrong, said of the subject, such as ``"does not exist"``.
    """

    subject: str
    problem: str


class ChangedConfigurationError(ValueError):
    """A ``config`` directory whose files changed after ``init``.

    The message names the one file that changed, or lists every such file in
    a table. It ends with the advice to restore the files. A file that the
    system does not let omphjc read is not one to restore, so when there are
    such files the advice names the others.

    Parameters
    ----------
    config_dir : Path
        The ``config`` directory of the project.
    errors : sequence of FileReadError
        The error of each file that is missing, cannot be read or has been
        modified.

    Attributes
    ----------
    findings : tuple of Finding
        The problem of each file, with the path of the file relative to
        `config_dir` as its subject.
    remedy : str or None
        The advice that ends the message, or ``None`` when the system lets
        omphjc read none of the files.
    """

    def __init__(self, config_dir: Path, errors: Sequence[FileReadError]) -> None:
        self.config_dir = config_dir
        self.errors = tuple(errors)
        self.findings = tuple(
            Finding(error.path.relative_to(config_dir).as_posix(), error.problem)
            for error in errors
        )
        restorable = [
            finding.subject
            for finding, error in zip(self.findings, errors, strict=True)
            if not error.from_system
        ]
        self.remedy: str | None = None
        if len(errors) == 1:
            message = f"{errors[0].path} {errors[0].problem}."
            files, separator = "the file", " "
        else:
            width = max((len(finding.subject) for finding in self.findings), default=0)
            rows = "".join(
                f"\n  {finding.subject.ljust(width)}  {finding.problem}"
                for finding in self.findings
            )
            message = (
                f"{config_dir} differs from the files that the project was made "
                f"with:{rows}"
            )
            all_restorable = len(restorable) == len(errors)
            files = "these files" if all_restorable else ", ".join(restorable)
            separator = "\n"
        if restorable:
            self.remedy = (
                f"Restore {files}, or start a new project in another directory."
            )
            message += separator + self.remedy
        super().__init__(message)


@dataclass(frozen=True)
class ConfigurationRecord:
    """The configuration of a project, with its file and the files that it names.

    Parameters
    ----------
    file_name : str
        The name of the configuration file in the ``config`` directory of the
        project.
    fingerprint : str
        The fingerprint of the configuration file, taken from its values.
    files : dict[str, str]
        The fingerprint of each other file that :meth:`Project.init` copied,
        taken from its bytes. The key is the path of the file relative to the
        ``config`` directory, written with ``/``.

    Raises
    ------
    ValueError
        If `file_name` is not a plain file name
        (:attr:`~omphjc.safe_paths.NameRule.PLAIN`), `files` is not a mapping
        of strings to strings, or a key of `files` is not
        a path inside the ``config`` directory on every operating system
        (:meth:`validate_path`).
    """

    file_name: str
    fingerprint: str
    files: dict[str, str] = field(hash=False)

    def __post_init__(self) -> None:
        require_name(self.file_name, NameRule.PLAIN, what="configuration file name")
        for relative_path in convert(self.files, dict[str, str], "configuration.files"):
            self.validate_path(relative_path)

    @staticmethod
    def validate_path(relative_path: str) -> None:
        """Refuse a path relative to ``config`` that could lead out of it.

        Each component of the path must stay in its directory on every
        operating system (:attr:`~omphjc.safe_paths.NameRule.CONTAINED`), so
        that a project made on one operating system is read safely on another.

        Raises
        ------
        ValueError
            If a component of `relative_path` is empty, holds a ``\\`` or a
            NUL character, starts with a drive such as ``C:``, is only dots and
            spaces, as ``..`` is, or is a name that Windows reserves for a
            device, such as ``nul.txt``.
        """
        try:
            relative_posix_path(relative_path, rule=NameRule.CONTAINED)
        except ValueError as error:
            raise ValueError(
                f'"{relative_path}" is not a path inside the config directory on '
                f"every operating system. {error}"
            ) from None


@dataclass(frozen=True)
class ProjectRecord(RecordFile):
    """The content of ``project.json``.

    A file with invalid content is refused with the advice to restore it or
    to start a new project.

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
    schema_version: ClassVar[int] = 5
    remedy: ClassVar[str | None] = (
        "The file was changed after omphjc wrote it, or another version of "
        "omphjc wrote it. Restore the file, or start a new project in another "
        "directory."
    )

    name: str
    kind: str
    configuration: ConfigurationRecord
    omphjc_version: str = field(default=__version__, compare=False)

    def __post_init__(self) -> None:
        require_name(self.name, NameRule.PORTABLE, what="project name")

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "ProjectRecord":
        """Make the record from its JSON values."""
        return cls(
            name=record["name"],
            kind=record["kind"],
            configuration=ConfigurationRecord(**record["configuration"]),
            omphjc_version=record["omphjc_version"],
        )


@dataclass(frozen=True, init=False)
class Project(Generic[_ConfigurationT]):
    """A workflow with its configuration, its jobs and their tasks.

    A project keeps everything in one directory, which holds the record
    ``project.json``, the directory ``config`` and the jobs. ``config`` holds
    the configuration file and the files that it names, or links to them, and
    every job runs that configuration. A project is made with :meth:`init`.
    It is opened by its directory, which the constructor takes and whose
    ``project.json`` it reads. The class methods find that directory another
    way: from a path inside it (:meth:`containing`), by its name
    (:meth:`from_name`) or as the active project (:meth:`active`). Each kind of
    project is a subclass that sets the class attributes below and gives the
    registry of its projects (:meth:`registry`).

    Attributes
    ----------
    kind : str
        A fixed identifier of the subclass, such as ``"mc-production"``,
        recorded in ``project.json``.
    configuration_class : type
        The format class that reads the configuration file. It is the class
        given as the type parameter. The value that it reads must depend on
        the bytes of the file alone, since :meth:`init` takes the value from
        the text of the bytes that it copies (``from_text``).
    configuration_file_name : str
        The name of the configuration file in the ``config`` directory.
    excluded_patterns : tuple of str
        Glob patterns of the names that :meth:`init` leaves out of a directory
        that the configuration names, since no job reads those files. Hidden
        files, unless a subclass says otherwise.
    project_dir : Path
        The project directory, absolute.
    record : ProjectRecord
        The content of its ``project.json``.

    Parameters
    ----------
    project_dir : str or path
        The project directory.

    Raises
    ------
    NotAProjectError
        If `project_dir` holds no ``project.json``.
    FileReadError
        If ``project.json`` cannot be read: it is not a regular file, as a
        directory or a symbolic link to nothing, or its content is invalid.
    ValueError
        If the project is of another kind than this class, or `project_dir` is a
        filesystem root.
    """

    kind: ClassVar[str]
    configuration_class: ClassVar[type[YAMLFile]]
    configuration_file_name: ClassVar[str]
    excluded_patterns: ClassVar[tuple[str, ...]] = HIDDEN_NAME_PATTERNS

    project_dir: Path
    record: ProjectRecord

    def __init__(self, project_dir: str | os.PathLike[str]) -> None:
        directory = working_directory(project_dir)
        record_path = directory / ProjectRecord.file_name
        # An entry of any kind is the record: one that cannot be read is
        # refused, so that no other project is taken for this one.
        if not is_occupied(record_path):
            raise NotAProjectError(
                directory, f"is not a project: it holds no {ProjectRecord.file_name}"
            )
        record = ProjectRecord.read(record_path)
        if record.kind != self.kind:
            raise ValueError(
                f'{directory} is a project of the kind "{record.kind}", and '
                f"{type(self).__name__} opens projects of the kind "
                f'"{self.kind}". Open it with the tool or the class that made it.'
            )
        object.__setattr__(self, "project_dir", directory)
        object.__setattr__(self, "record", record)

    @classmethod
    def init(
        cls: type[_ProjectT],
        name: str,
        source_path: Path,
        *,
        project_dir: Path | None = None,
        make_active: bool = True,
        symlink: bool = False,
    ) -> _ProjectT:
        """Make the project `name` from a configuration file.

        The file and the files that it names are copied into the ``config``
        directory of the project, read-only, ``project.json`` records the
        fingerprint of each, and the project is added to the registry.
        Calling this again for the same project, name and file changes
        nothing.

        With `symlink`, each file and directory that the configuration file
        names is linked into ``config`` instead, by a symbolic link to its
        absolute path; the configuration file itself is still copied. The
        fingerprints are those of the files that the links lead to, so a job
        refuses a linked file that has changed as it refuses a changed copy.
        :meth:`realize_links` replaces the links by copies.

        Parameters
        ----------
        name : str
            The name of the project.
        source_path : Path
            The configuration file to copy.
        project_dir : Path, optional
            The project directory, made if needed. Defaults to ``./<name>``.
        make_active : bool, optional
            Whether to make the project the active project. Defaults to
            ``True``.
        symlink : bool, optional
            Whether to link the files that the configuration file names in
            place of copying them. Defaults to ``False``.

        Raises
        ------
        ChangedConfigurationError
            If the project's configuration file has been edited.
        FileExistsError
            If the ``config`` directory already holds another file where a
            copy or a link goes, or a symbolic link on the way to it.
        UnreadableFileError
            If the configuration file, or a file that it names, is not a
            regular file, such as a named pipe, or cannot be read. It is also
            raised for a directory that the configuration file names when the
            directory holds a symbolic link or a folder that cannot be read.
        InvalidFileError
            If the configuration file is not UTF-8 text or not YAML.
        ValueError
            If `name` is not a valid project name or is registered with
            another directory, if `project_dir` already holds a project of
            another name, kind or configuration, if the kind of project
            refuses the file, if the file names a path outside its own
            directory, if :meth:`ConfigurationRecord.validate_path` refuses
            the path of a file to copy or of a link to make, if `project_dir` is
            a filesystem root, or if the system cannot make a symbolic link.
            Nothing is written when a path is refused.
        """
        require_name(name, NameRule.PORTABLE, what="project name")
        project_dir = working_directory(
            Path(name) if project_dir is None else project_dir
        )
        cls.registry().validate_available(name, project_dir)
        existing_project = cls._opened(project_dir)
        if existing_project is not None:
            project = existing_project
            if project.name != name:
                raise ValueError(
                    f'{project_dir} already holds a project named "{project.name}". '
                    f'Use that name, or choose another directory for "{name}".'
                )
            project.validate_configuration(source_path)
        else:
            cls._validate_source(source_path)
            source_bytes = read_regular_file(source_path)
            source_text = decode_text(source_bytes, source_path)
            with cls.configuration_class.parsing(source_path):
                source = cls.configuration_class.from_text(source_text)
            source_dir = source_path.parent.resolve()
            named_paths = cls._named_source_paths(source_path)
            relative_files = sorted(
                path.relative_to(source_dir).as_posix()
                for path in cls._source_files(named_paths)
            )
            linked_paths = (
                [path.relative_to(source_dir).as_posix() for path in named_paths]
                if symlink
                else []
            )
            for relative_path in linked_paths + relative_files:
                try:
                    ConfigurationRecord.validate_path(relative_path)
                except ValueError as error:
                    raise ValueError(f"{error} Rename it in {source_dir}.") from None
            config_dir = inside(project_dir, CONFIG_DIR_NAME)
            file_name = cls.configuration_file_name
            copy_read_only(
                source_path, config_dir, file_name, source_bytes=source_bytes
            )
            files: dict[str, str] = {}
            if symlink:
                link_paths(source_dir, config_dir, linked_paths)
                for relative_path in relative_files:
                    linked_file = BinaryFile.read(config_dir / relative_path)
                    files[relative_path] = linked_file.fingerprint()
            else:
                for relative_path in relative_files:
                    file_bytes = read_regular_file(source_dir / relative_path)
                    copy_read_only(
                        source_dir / relative_path,
                        config_dir,
                        relative_path,
                        source_bytes=file_bytes,
                    )
                    copied_file = BinaryFile.from_bytes(file_bytes)
                    files[relative_path] = copied_file.fingerprint()
            configuration = ConfigurationRecord(
                file_name=file_name, fingerprint=source.fingerprint(), files=files
            )
            ProjectRecord(name, cls.kind, configuration).create(
                project_dir / ProjectRecord.file_name
            )
            project = cls(project_dir)
        project.register()
        if make_active:
            project.make_active()
        return project

    @classmethod
    def _opened(cls: type[_ProjectT], project_dir: Path) -> _ProjectT | None:
        """Open the project in `project_dir`, or return ``None`` if it holds none.

        Raises
        ------
        FileReadError, ValueError
            If the directory holds a ``project.json`` and the project is
            refused, as by the constructor.
        """
        try:
            return cls(project_dir)
        except NotAProjectError:
            return None

    @classmethod
    def containing(cls: type[_ProjectT], path: Path) -> _ProjectT:
        """Open the project that holds `path`.

        The project is found as git finds a repository from a directory
        inside it: `path` is looked at first, then each directory above it,
        and the first that holds a ``project.json`` is the project. An entry
        of any kind with that name counts, so a ``project.json`` that cannot
        be read is refused and no project above it is opened in its place.
        No registry is read.

        Raises
        ------
        NotAProjectError
            If neither `path` nor a directory above it holds a
            ``project.json``.
        FileReadError, ValueError
            If the project that is found is refused, as by the constructor.
        """
        path = normalize_path(path)
        project_dir = find_enclosing_dir(path, ProjectRecord.file_name)
        if project_dir is None:
            raise NotAProjectError(
                path,
                "is not in a project: neither it nor a directory above it holds "
                f"a {ProjectRecord.file_name}",
            )
        return cls(project_dir)

    @classmethod
    def from_name(cls: type[_ProjectT], name: str) -> _ProjectT:
        """Open the project that the registry lists under `name`.

        Raises
        ------
        ValueError
            If no project named `name` is registered, or the project in its
            registered directory has another name.
        NotAProjectError, FileReadError
            If the registered directory is not a project that can be read.
        """
        project = cls(cls.registry().directory(name))
        if project.name != name:
            raise ValueError(
                f'The project "{name}" is registered in {project.project_dir}, which '
                f'holds the project "{project.name}". Unregister the name "{name}", '
                "and register the directory again under its own name."
            )
        return project

    @classmethod
    def active(cls: type[_ProjectT]) -> _ProjectT | None:
        """Open the active project, or return None if no project is active.

        Raises
        ------
        ValueError, NotAProjectError, FileReadError
            If the active project cannot be opened (:meth:`from_name`).
        """
        name = cls.registry().active_name()
        return None if name is None else cls.from_name(name)

    @classmethod
    def registry(cls) -> ProjectRegistry:
        """Return the registry that lists the projects of this kind.

        A subclass says where its registry is kept.
        """
        raise NotImplementedError

    @classmethod
    def _validate_source(cls, source_path: Path) -> None:
        """Refuse a configuration file before it is copied.

        The base class accepts any file. A subclass refuses the files that it
        cannot run.
        """

    @classmethod
    def _named_paths(cls, source_path: Path) -> list[str]:
        """Return the paths that the configuration file names and a job reads.

        Each is the path of a file or a directory as the file writes it,
        relative to the directory of the file. The base class names none.
        """
        return []

    @classmethod
    def _named_source_paths(cls, source_path: Path) -> list[Path]:
        """Return the files and directories that the file at `source_path` names.

        Each path is absolute and resolved, and is given once.

        Raises
        ------
        ValueError
            If a path leaves the directory of the configuration file.
        """
        source_dir = source_path.parent.resolve()
        named_paths: dict[Path, None] = {}
        for relative_path in cls._named_paths(source_path):
            named_path = (source_dir / relative_path).resolve()
            if not named_path.is_relative_to(source_dir):
                raise ValueError(
                    f"{source_path} names {relative_path!r}, which is outside the "
                    f"directory of the file, {source_dir}. Move it into that "
                    "directory, or give its absolute path."
                )
            named_paths[named_path] = None
        return list(named_paths)

    @classmethod
    def _source_files(cls, named_paths: list[Path]) -> list[Path]:
        """Return the files of `named_paths` that a project records, sorted.

        They are the named files, and the files under each named directory
        apart from those that match :attr:`excluded_patterns`.

        Raises
        ------
        MissingFileError
            If nothing is at a named path.
        UnreadableFileError
            If a named path cannot be looked at, a named directory holds a
            symbolic link that is not left out, or a folder in it cannot be
            read.
        """
        files: set[Path] = set()
        for named_path in named_paths:
            with reading(named_path, "any"):
                is_dir = stat.S_ISDIR(named_path.stat().st_mode)
            if is_dir:
                files.update(tree_files(named_path, cls.excluded_patterns))
            else:
                files.add(named_path)
        return sorted(files)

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
        self.registry().register(self.name, self.project_dir)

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
        return inside(self.project_dir, CONFIG_DIR_NAME)

    @property
    def configuration_path(self) -> Path:
        """The configuration file of the project."""
        return inside(self.config_dir, self.record.configuration.file_name)

    def configuration(self) -> _ConfigurationT:
        """Return the configuration, after checking the files of ``config``.

        The configuration file is checked by its values and each other file
        by its bytes, against the fingerprints that ``project.json`` records.

        A file added to ``config`` after :meth:`init` is not looked at: no job
        reads it.

        Raises
        ------
        ChangedConfigurationError
            If a file that :meth:`init` copied is missing or no longer a file,
            cannot be read or has been modified, or if the configuration file is no
            longer YAML. The error lists every such file, the configuration
            file first.
        """
        errors = self._changed_recorded_files()
        try:
            copy = self._read_configuration()
        except FileReadError as error:
            errors.insert(0, error)
        if errors:
            raise ChangedConfigurationError(self.config_dir, errors)
        return copy

    def _read_configuration(self) -> _ConfigurationT:
        """Return the configuration file, after checking it against its fingerprint.

        Raises
        ------
        FileReadError
            If the configuration file is missing or no longer a file, cannot be
            read, is no longer UTF-8 YAML or has been edited.
        """
        path = self.configuration_path
        # The class attribute names the class of the type parameter.
        copy = cast(_ConfigurationT, self.configuration_class.read(path))
        expected = self.record.configuration.fingerprint
        found = copy.fingerprint()
        if found != expected:
            problem = (
                f"has been modified since the project was made: "
                f'{ProjectRecord.file_name} records fingerprint "{expected}", '
                f'and the copy has fingerprint "{found}"'
            )
            raise InvalidFileError(path, problem)
        return copy

    def _changed_recorded_files(self) -> list[FileReadError]:
        """Return the error of each recorded file that differs from its record.

        A file differs when its path does not lead to a file, such as a
        directory or a named pipe in its place, when it cannot be read, or when
        it has other bytes. The configuration file, which
        :meth:`_read_configuration` checks, is left out. The errors are in the
        order of the paths.
        """
        errors: list[FileReadError] = []
        for relative_path, fingerprint in sorted(
            self.record.configuration.files.items()
        ):
            path = self.config_dir / relative_path
            try:
                if BinaryFile.read(path).fingerprint() != fingerprint:
                    errors.append(InvalidFileError(path, "has been modified"))
            except FileReadError as error:
                errors.append(error)
        return errors

    def realize_links(self) -> list[str]:
        """Replace the symbolic links of ``config`` by read-only copies.

        A project made with links (:meth:`init` with ``symlink=True``) reads
        its files where the links lead. Each link is replaced by a read-only
        copy of the files that ``project.json`` records under it, and the
        project then reads its own copies, as if it had been made with them.
        A call that stopped half way is finished by calling this again.

        Returns
        -------
        list of str
            The path of each link that was replaced, relative to ``config``.

        Raises
        ------
        ChangedConfigurationError
            If a file of ``config`` differs from the record. No link is
            replaced.
        """
        files = list(self.record.configuration.files)
        # A directory whose replacement stopped half way would read as missing.
        finished = finish_replacing_links(self.config_dir, files)
        self.configuration()
        return finished + replace_links_with_copies(self.config_dir, files)

    def validate_configuration(self, path: Path) -> None:
        """Check that the file at `path` matches the project's configuration.

        Raises
        ------
        ChangedConfigurationError
            If the project's configuration file has been edited.
        FileReadError
            If the file at `path` cannot be read, or is not UTF-8 text or not
            YAML.
        ValueError
            If the file holds other values. The message lists them.
        """
        given = self.configuration_class.read(path)
        differences = given.differences(self.configuration())
        if differences:
            raise ValueError(
                f"{path} differs from {self.configuration_path}, the copy that the "
                "project runs:\n"
                + Difference.format_lines(differences, indent=2)
                + "\nUse the file that the project was made with, or start a new "
                "project in another directory."
            )
