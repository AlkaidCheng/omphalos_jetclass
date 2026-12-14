"""The software that a task uses, and what a run records of it."""

import importlib.metadata
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, TypeVar

from omphjc.exceptions import FileReadError
from omphjc.schema import Schema, field, place_subject
from omphjc.version import Version

_SoftwareT = TypeVar("_SoftwareT", bound="SoftwareDependency")

# The characters that PEP 503 reads as one separator in the name of a Python
# distribution (https://peps.python.org/pep-0503/#normalized-names).
_DISTRIBUTION_NAME_SEPARATORS = re.compile(r"[-_.]+")


def _normalized_name(name: str) -> str:
    """Return `name` as PEP 503 normalizes the name of a distribution."""
    return _DISTRIBUTION_NAME_SEPARATORS.sub("-", name).lower()


def _version_key(text: str) -> Version | str:
    """Return `text` as a version, or as it is when PEP 440 cannot read it."""
    try:
        return Version(text)
    except ValueError:
        return text


class SoftwareStatus(str, Enum):
    """What a run found of a software when it started.

    A status is written to ``task.json`` as its value, such as ``"found"``.
    """

    FOUND = "found"
    """The software is installed: a program at its file, a package in the
    environment."""
    MISSING = "missing"
    """The software is not installed, which a run allows for optional
    software."""
    UNREADABLE = "unreadable"
    """The search could not be made: the operating system refused it, as it
    does for a denied permission."""


def _read_status(value: Any, place: str) -> SoftwareStatus:
    """Read the status of a software as ``task.json`` writes it."""
    if isinstance(value, SoftwareStatus):
        return value
    try:
        return SoftwareStatus(value)
    except ValueError:
        statuses = [repr(status.value) for status in SoftwareStatus]
        expected = f"{', '.join(statuses[:-1])} or {statuses[-1]}"
        raise ValueError(
            f"{place_subject(place)} must be {expected}, got {value!r}"
        ) from None


class SoftwareRecord(Schema):
    """What a run records of one software that it uses.

    It is taken when the run starts, since it cannot be read again once the
    installation changes.

    Parameters
    ----------
    kind : str
        The kind of the software, as its class states it
        (:attr:`SoftwareDependency.kind`), such as ``"program"``.
    name : str
        The name that the task looks for: a program on PATH, such as
        ``"DelphesROOT"``, or a Python distribution, such as ``"torch"``.
    status : SoftwareStatus
        Whether the software was found.
    path : str or None, optional
        The file of the program that the run starts. ``None`` for software
        that the task does not start, such as a Python package, and for
        software that was not found.
    versions : Mapping[str, str] or None, optional
        The version of each software that the installation states, by the
        name of the software, as in ``{"Delphes": "3.5.1", "Pythia 8":
        "8.312"}``. Empty when the installation states none. ``None`` when
        the task does not track the versions of the software, or the software
        was not found.
    """

    kind: str
    name: str
    status: SoftwareStatus = field(converter=_read_status)
    path: str | None = None
    versions: Mapping[str, str] | None = None

    def validate(self) -> None:
        """Refuse a path or versions for software that was not found."""
        if self.status is not SoftwareStatus.FOUND and (
            self.path is not None or self.versions is not None
        ):
            raise ValueError(
                f'the record of "{self.name}", which is {self.status.value}, must '
                "have no path and no versions"
            )


@dataclass(frozen=True)
class VersionChange:
    """A version of a software that differs from the one that a run recorded.

    Parameters
    ----------
    name : str
        The name of the software in the task, such as ``"madgraph"``.
    software : str
        The software whose version changed, such as ``"MadGraph5_aMC@NLO"``.
    recorded : Version
        The version that the run recorded.
    current : Version
        The version that a run would use now.
    """

    name: str
    software: str
    recorded: Version
    current: Version

    def __str__(self) -> str:
        """Return the change in words.

        An example is ``"Delphes 3.5.0 (delphes), where a run would now use
        3.5.1"``. The name in the task is left out when it only repeats the
        name of the software, as for a package named ``"torch"`` in the task.
        """
        described = f"{self.software} {self.recorded}"
        if _normalized_name(self.name) != _normalized_name(self.software):
            described += f" ({self.name})"
        return f"{described}, where a run would now use {self.current}"


@dataclass(frozen=True)
class SoftwareDependency(ABC):
    """Software that a task uses, which a run finds and records.

    A subclass is one way in which a task uses software: a
    :class:`~omphjc.programs.Program` that it starts, or a
    :class:`PythonPackage` whose API it calls. A class of task states its
    software in :attr:`Task.software <omphjc.jobs.task.Task.software>`.

    Attributes
    ----------
    name : str
        The name that the task looks for, such as the name of a program on
        PATH. It must not be blank.
    required : bool
        Whether a run is refused when the software is not installed.
    track_version : bool
        Whether a run records the versions of the software, and a kept result
        is compared with them. A version that cannot be read never refuses a
        run.
    kind : str
        The kind of the software, as a record names it.
    absence : str
        How a search that finds nothing is reported, such as ``"not on
        PATH"``.
    """

    kind: ClassVar[str]
    absence: ClassVar[str]

    name: str
    required: bool = dataclass_field(default=True, kw_only=True)
    track_version: bool = dataclass_field(default=True, kw_only=True)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError(
                f"The name of a {type(self).__name__} must not be blank, "
                f"got {self.name!r}"
            )

    @classmethod
    def declared_in(
        cls: type[_SoftwareT], software: Mapping[str, "SoftwareDependency"]
    ) -> dict[str, _SoftwareT]:
        """Return the software of this kind in `software`, by its name in the task.

        `software` is what a class of task uses (:attr:`Task.software
        <omphjc.jobs.task.Task.software>`).
        """
        return {
            name: dependency
            for name, dependency in software.items()
            if isinstance(dependency, cls)
        }

    @classmethod
    def name_key(cls, name: str) -> str:
        """Return the form of `name` in which two names of one software are equal.

        By default it is the name itself. It serves for the name that the task
        looks for and for the names of the software in the versions.
        """
        return name

    @classmethod
    def combined(
        cls: type[_SoftwareT], dependencies: Sequence[_SoftwareT]
    ) -> _SoftwareT:
        """Return one declaration that stands for `dependencies`, of one software.

        It is required when one of them is, and tracks the versions when one
        of them does. Its other fields, such as how to install the software,
        are those of the first required declaration, else of the first one.
        """
        chosen = next(
            (dependency for dependency in dependencies if dependency.required),
            dependencies[0],
        )
        return replace(
            chosen,
            required=any(dependency.required for dependency in dependencies),
            track_version=any(dependency.track_version for dependency in dependencies),
        )

    @classmethod
    def record_key(cls, record: SoftwareRecord) -> tuple[Any, ...]:
        """Return what `record` says of an installation, for comparing records.

        Two records whose keys are equal say the same: names are compared by
        :meth:`name_key` and versions as :class:`~omphjc.version.Version`
        compares them, so ``3.5`` and ``3.5.0`` are equal. Versions that are
        not tracked (``None``) differ from versions that are unknown (empty).
        """
        versions = None
        if record.versions is not None:
            versions = frozenset(
                (cls.name_key(software), _version_key(text))
                for software, text in record.versions.items()
            )
        return (
            record.kind,
            cls.name_key(record.name),
            record.status,
            record.path,
            versions,
        )

    @property
    def identity(self) -> tuple[str, str]:
        """The kind and the key of the name: one installation for each identity."""
        return (self.kind, self.name_key(self.name))

    def identifies(self, record: SoftwareRecord) -> bool:
        """Tell whether `record` is a record of this software, by its identity."""
        return (record.kind, self.name_key(record.name)) == self.identity

    def record(
        self,
        status: SoftwareStatus,
        *,
        path: str | None = None,
        versions: Mapping[str, str] | None = None,
    ) -> SoftwareRecord:
        """Return a record of this software with `status`, `path` and `versions`."""
        return SoftwareRecord(
            kind=self.kind, name=self.name, status=status, path=path, versions=versions
        )

    @abstractmethod
    def find_installed(self, path: Path | None = None) -> SoftwareRecord:
        """Return the record of the software as installed now.

        Parameters
        ----------
        path : Path or None, optional
            Where the task was told the software is, for software that is
            found by a path. By default it is looked up as its kind is.

        Returns
        -------
        SoftwareRecord
            The record, whose status is found or missing.

        Raises
        ------
        FileReadError
            If `path` cannot be used.
        OSError
            If the operating system refused the search.
        """

    @abstractmethod
    def remedy(self, path_option: str | None = None) -> str:
        """Return how to install the software, as one sentence.

        `path_option` is the option or the setting that gives the path of
        software that is found by a path. Without it, the sentence says how
        to make the software found where it is looked for.
        """

    def compares_with(self, record: SoftwareRecord) -> bool:
        """Tell whether a kept result is compared with `record`.

        It is when the software tracks its versions, `record` is of this
        software and states a version, so that nothing is looked up for a
        record that has nothing to compare.
        """
        return self.track_version and bool(record.versions) and self.identifies(record)

    def changed_versions(
        self, name: str, recorded: SoftwareRecord, current: SoftwareRecord
    ) -> list[VersionChange]:
        """Return each version of `recorded` that `current` states otherwise.

        `name` is the name of the software in the task. A software is compared
        when both records state a valid version of it, as
        :class:`~omphjc.version.Version` compares them, so ``3.5`` and
        ``3.5.0`` are the same.
        """
        recorded_texts = {
            self.name_key(software): text
            for software, text in (recorded.versions or {}).items()
        }
        changes = []
        for software, text in (current.versions or {}).items():
            recorded_text = recorded_texts.get(self.name_key(software))
            if recorded_text is None:
                continue
            try:
                recorded_version = Version(recorded_text)
                current_version = Version(text)
            except ValueError:
                continue
            if recorded_version != current_version:
                changes.append(
                    VersionChange(name, software, recorded_version, current_version)
                )
        return changes


@dataclass(frozen=True)
class PythonPackage(SoftwareDependency):
    """A Python package whose API a task calls.

    The package is found by the metadata of its installed distribution
    (:func:`importlib.metadata.distribution`), without importing it, so the
    record does not tell whether the package can be imported. Two names that
    PEP 503 makes the same, such as ``"ruamel.yaml"`` and
    ``"ruamel-yaml"``, are one package.

    Parameters
    ----------
    name : str
        The name of the distribution, as an installer such as pip names it,
        for example ``"torch"``.
    installation : str or None, optional
        How to install the package, such as ``"pip install torch"``.
    required : bool, optional
        Whether a run is refused without the package. Defaults to ``True``,
        and given only by keyword.
    track_version : bool, optional
        Whether a run records the version of the package. Defaults to
        ``True``, and given only by keyword.
    """

    kind: ClassVar[str] = "python-package"
    absence: ClassVar[str] = "not installed"

    installation: str | None = None

    @classmethod
    def name_key(cls, name: str) -> str:
        """Return `name` as PEP 503 normalizes the name of a distribution."""
        return _normalized_name(name)

    def find_installed(self, path: Path | None = None) -> SoftwareRecord:
        """Return the record of the installed distribution.

        The record has no path. Its version is keyed by the name of the
        package, and is left out when the metadata states none that PEP 440
        reads, or cannot be read. A package whose version is not tracked has
        no versions.

        Raises
        ------
        ValueError
            If `path` is given: a package is found by its metadata.
        OSError
            If the operating system refused the search.
        """
        if path is not None:
            raise ValueError(
                f'The Python package "{self.name}" is found by its metadata, '
                f"not by a path such as {path}."
            )
        try:
            distribution = importlib.metadata.distribution(self.name)
        except importlib.metadata.PackageNotFoundError:
            return self.record(SoftwareStatus.MISSING)
        if not self.track_version:
            return self.record(SoftwareStatus.FOUND)
        versions = {}
        try:
            metadata = distribution.metadata
            if "Version" in metadata:
                versions[self.name] = str(Version(metadata["Version"]))
        except (OSError, ValueError):
            # Metadata that cannot be read, or a version that PEP 440 cannot
            # read, leaves the version unknown.
            pass
        return self.record(SoftwareStatus.FOUND, versions=versions)

    def remedy(self, path_option: str | None = None) -> str:
        """Return how to install the package; `path_option` is not used."""
        if self.installation is None:
            return f'Install the Python package "{self.name}".'
        return f'Install the Python package "{self.name}" ({self.installation}).'


class SoftwareNotFoundError(FileNotFoundError):
    """Software that a task needs cannot be found, or not at the path given.

    The message names the task and the software. For a path that the task
    was given, it says why the path cannot be used; for a search that the
    operating system refused, it gives the system's reason; otherwise it says
    how to install the software.

    Parameters
    ----------
    task_name : str
        The name of the task, such as ``"simulate-delphes"``.
    name : str
        The name of the software in the task (:attr:`Task.software
        <omphjc.jobs.task.Task.software>`), such as ``"delphes"``.
    software : SoftwareDependency
        The software.
    path_error : FileReadError, optional
        Why the path that the task was given cannot be used.
    search_error : OSError, optional
        Why the operating system refused the search.
    """

    def __init__(
        self,
        task_name: str,
        name: str,
        software: SoftwareDependency,
        *,
        path_error: FileReadError | None = None,
        search_error: OSError | None = None,
    ) -> None:
        self.task_name = task_name
        self.name = name
        self.software = software
        self.path_error = path_error
        self.search_error = search_error
        super().__init__(self.message(f'program_paths["{name}"]'))

    def message(self, path_option: str | None) -> str:
        """Return the message, with `path_option` as the way to give the path.

        `path_option` is the setting or the command-line option that gives
        the path of the software, such as ``'program_paths["delphes"]'`` or
        ``"--delphes-root"``, or ``None`` where there is none.
        """
        needs = f"{self.task_name} needs {self.software.name}"
        if self.path_error is not None:
            refusal = f"{needs}, but {self.path_error.path} {self.path_error.problem}."
            if self.path_error.from_system or path_option is None:
                return refusal
            return (
                f"{refusal} Correct {path_option}, or leave it out to use the "
                f"{self.software.name} on PATH."
            )
        if self.search_error is not None:
            return f"{needs}, but it cannot be looked up: {self.search_error}."
        remedy = self.software.remedy(path_option)
        return f"{needs}, which is {self.software.absence}. {remedy}"


@dataclass(frozen=True)
class InstalledSoftware:
    """The software of a task as installed when a run starts.

    An object is made by :meth:`find`. A run records what it looked for
    (:attr:`records`) and starts each program from the file recorded for it
    (:attr:`program_paths`), so that the file that a run starts is the one
    that it records, even if PATH changes during the run.

    Parameters
    ----------
    records : Mapping[str, SoftwareRecord]
        The record of each software, by its name in the task. Software whose
        given path cannot be used has none, since the run is refused.
    errors : Mapping[str, SoftwareNotFoundError]
        Why each software cannot be used, by its name in the task: it is not
        installed, its search was refused, or its given path cannot be used.
    """

    records: Mapping[str, SoftwareRecord]
    errors: Mapping[str, SoftwareNotFoundError]

    @classmethod
    def find(
        cls,
        task_name: str,
        software: Mapping[str, SoftwareDependency],
        paths: Mapping[str, Path],
    ) -> "InstalledSoftware":
        """Find each software of the task `task_name` as installed now.

        Parameters
        ----------
        task_name : str
            The name of the task, for messages.
        software : Mapping[str, SoftwareDependency]
            The software that the task uses, by its name in the task.
        paths : Mapping[str, Path]
            The path given for each software that is found by a path, by its
            name in the task. The others are looked up as their kind is.
        """
        records: dict[str, SoftwareRecord] = {}
        errors: dict[str, SoftwareNotFoundError] = {}
        for name, dependency in software.items():
            try:
                record = dependency.find_installed(paths.get(name))
            except FileReadError as error:
                errors[name] = SoftwareNotFoundError(
                    task_name, name, dependency, path_error=error
                )
                continue
            except OSError as error:
                records[name] = dependency.record(SoftwareStatus.UNREADABLE)
                errors[name] = SoftwareNotFoundError(
                    task_name, name, dependency, search_error=error
                )
                continue
            records[name] = record
            if record.status is not SoftwareStatus.FOUND:
                errors[name] = SoftwareNotFoundError(task_name, name, dependency)
        return cls(records, errors)

    @classmethod
    def version_changes(
        cls,
        task_name: str,
        software: Mapping[str, SoftwareDependency],
        paths: Mapping[str, Path],
        recorded: Mapping[str, SoftwareRecord],
    ) -> list[VersionChange]:
        """Return how the versions that a run recorded differ from those installed now.

        A software is looked up only when
        (:meth:`SoftwareDependency.compares_with`):

        - the task still uses it, under the name that the run recorded it by;
        - it is the software that the run recorded, by its identity;
        - its versions are tracked, and the run recorded one.

        Software that cannot be found now is not compared.

        Parameters
        ----------
        task_name : str
            The name of the task, for messages.
        software : Mapping[str, SoftwareDependency]
            The software that the task uses, by its name in the task.
        paths : Mapping[str, Path]
            The path given for each software that is found by a path.
        recorded : Mapping[str, SoftwareRecord]
            What the run recorded, by the name of each software in the task.
        """
        compared = {
            name: dependency
            for name, dependency in software.items()
            if name in recorded and dependency.compares_with(recorded[name])
        }
        current = cls.find(task_name, compared, paths)
        return [
            change
            for name, record in current.found.items()
            for change in compared[name].changed_versions(name, recorded[name], record)
        ]

    def validate(self) -> None:
        """Refuse a run without its required software.

        Software that is not required may be missing, or its search refused,
        unless the task was given a path for it that cannot be used.

        Raises
        ------
        SoftwareNotFoundError
            For the first software that is required and not found, or whose
            path cannot be used.
        """
        for error in self.errors.values():
            if error.software.required or error.path_error is not None:
                raise error

    @property
    def found(self) -> dict[str, SoftwareRecord]:
        """The record of each software that was found, by its name in the task."""
        return {
            name: record
            for name, record in self.records.items()
            if record.status is SoftwareStatus.FOUND
        }

    @property
    def program_paths(self) -> dict[str, Path]:
        """The file of each program found, by its name in the task."""
        return {
            name: Path(record.path)
            for name, record in self.found.items()
            if record.path is not None
        }
