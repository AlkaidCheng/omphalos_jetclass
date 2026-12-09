"""ProjectCheck, a check that ``omphjc doctor`` makes of a project."""

import shlex
import subprocess
import sys
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from typing import ClassVar

from omphjc.processes import CatalogueError
from omphjc.projects import (
    CataloguePath,
    ChangedConfigurationError,
    Finding,
    MCProduction,
    ProjectRegistry,
    RecordFileError,
)


@dataclass(frozen=True)
class CheckResult:
    """What one check of a project found.

    Parameters
    ----------
    title : str
        What was checked, such as ``"Registry"``.
    subject_name : str
        What each finding is about, such as ``"file"``.
    findings : tuple of Finding, optional
        The problems found. A check that found none passed.
    remedy : str, optional
        How to put the findings right, one way per line.
    """

    title: str
    subject_name: str
    findings: tuple[Finding, ...] = ()
    remedy: str = ""


@dataclass(frozen=True)
class ProjectObservation:
    """What ``omphjc doctor`` reads of a project, shared by its checks.

    Each reading is made once, when a check first asks for it, and a check
    that asks again is given the same result, or the same error.

    Reading the catalogue checks every file of ``config`` against its
    fingerprint (:attr:`MCProduction.processes`), so each file is read once. A
    production that has read its catalogue before is not checked again.

    Parameters
    ----------
    production : MCProduction
        The project that is checked.
    """

    production: MCProduction

    @property
    def catalogue_error(self) -> ChangedConfigurationError | CatalogueError | None:
        """Why the catalogue cannot be read, or ``None`` when it can.

        The error is a :class:`ChangedConfigurationError` when a file of
        ``config`` differs from its record, and a :class:`CatalogueError` when
        this version of omphjc cannot read the catalogue.
        """
        reading = self._catalogue_reading
        return reading if isinstance(reading, ValueError) else None

    @cached_property
    def _catalogue_reading(
        self,
    ) -> list[CataloguePath] | ChangedConfigurationError | CatalogueError:
        """The paths that the catalogue names, or the refusal of the catalogue."""
        try:
            return self.production.catalogue_paths()
        except (ChangedConfigurationError, CatalogueError) as error:
            return error


class ProjectCheck(ABC):
    """A check of a project, which looks and changes nothing.

    A subclass states what it checks in :attr:`title` and what its findings
    are about in :attr:`subject_name`, and makes the check in :meth:`examine`.
    """

    title: ClassVar[str]
    subject_name: ClassVar[str]

    @abstractmethod
    def examine(self, observation: ProjectObservation) -> CheckResult:
        """Return what the check finds in the project of `observation`."""

    def result(self, findings: Iterable[Finding] = (), remedy: str = "") -> CheckResult:
        """Return a result of this check, with its title and subject name.

        The arguments are the fields of :class:`CheckResult` of the same names.
        """
        return CheckResult(self.title, self.subject_name, tuple(findings), remedy)


class RegistryCheck(ProjectCheck):
    """Check the registry's entry of the project and its record of the active project.

    The entry must give the project's directory under the project's name. The
    record of the active project must be readable and name a registered
    project, which may be another one.
    """

    title: ClassVar[str] = "Registry"
    subject_name: ClassVar[str] = "project"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        production = observation.production
        name, project_dir = production.name, production.project_dir
        registry = production.registry()
        subject = f'"{name}"'
        register_command = _command_line(
            "omphjc", "project", "register", str(project_dir)
        )
        findings = []
        remedies = []
        try:
            registered_dir = registry.directory(name)
        except RecordFileError as error:
            findings.append(Finding(subject, "has an entry that cannot be read"))
            remedies.append(str(error))
        except ValueError:
            findings.append(Finding(subject, "is not registered"))
            remedies.append(f"Register it with: {register_command}")
        else:
            if registered_dir != project_dir:
                findings.append(
                    Finding(subject, f"is registered with {registered_dir}")
                )
                remedies.append(
                    "To register this directory instead, run: "
                    f"{_command_line('omphjc', 'project', 'unregister', name)}, "
                    f"then: {register_command}"
                )
        active_findings, active_remedies = self._active_project_findings(registry, name)
        return self.result(
            findings + active_findings, "\n".join(remedies + active_remedies)
        )

    @staticmethod
    def _active_project_findings(
        registry: ProjectRegistry, name: str
    ) -> tuple[list[Finding], list[str]]:
        """Return the findings about the active project, with their remedies.

        The project `name` may be active even when its own entry is missing,
        cannot be read or names another directory, which :meth:`examine`
        reports.
        """
        subject = "active project"
        switch = "Name the active project again with: omphjc project switch NAME"
        try:
            active_name = registry.active_name()
        except RecordFileError as error:
            return (
                [Finding(subject, "is named in a file that cannot be read")],
                [str(error)],
            )
        if active_name is None or active_name == name:
            return [], []
        try:
            registry.directory(active_name)
        except RecordFileError as error:
            return (
                [Finding(subject, f'is "{active_name}", whose entry cannot be read')],
                [str(error)],
            )
        except ValueError:
            return (
                [Finding(subject, f'is "{active_name}", which is not registered')],
                [switch],
            )
        return [], []


class ConfigFilesCheck(ProjectCheck):
    """Check the files of ``config`` against their records, and that omphjc reads them.

    Each file is checked against its fingerprint in ``project.json``, and
    the catalogue must be one that this version of omphjc reads.
    """

    title: ClassVar[str] = "Files of config/"
    subject_name: ClassVar[str] = "file"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        error = observation.catalogue_error
        if isinstance(error, ChangedConfigurationError):
            return self.result(
                error.findings,
                "Restore these files, or start a new project in another directory.",
            )
        if isinstance(error, CatalogueError):
            record = observation.production.record
            return self.result(
                [
                    Finding(
                        record.configuration.file_name,
                        "is not a catalogue that this version of omphjc reads",
                    )
                ],
                f"Catalogue {error.path}:\n  {error.reason}\nStart a new project "
                "from a catalogue that this version reads, or run this project with "
                f"the version that made it, omphjc {record.omphjc_version}.",
            )
        return self.result()


PROJECT_CHECKS: tuple[ProjectCheck, ...] = (
    RegistryCheck(),
    ConfigFilesCheck(),
)
"""The checks that ``omphjc doctor`` makes, in the order of its report."""


def check_project(production: MCProduction) -> list[CheckResult]:
    """Make every check of :data:`PROJECT_CHECKS` and return what each found.

    The checks share one :class:`ProjectObservation`. Nothing is changed on
    disk.
    """
    observation = ProjectObservation(production)
    return [check.examine(observation) for check in PROJECT_CHECKS]


def _command_line(*arguments: str) -> str:
    """Return `arguments` as a command for the shell of the user's system.

    An argument is quoted where the shell would otherwise split or change it.
    """
    # shlex quotes for POSIX shells only, and list2cmdline follows the rules of
    # the Microsoft C runtime that Windows programs parse their arguments by
    # (https://docs.python.org/3/library/shlex.html#shlex.quote,
    # https://docs.python.org/3/library/subprocess.html#converting-an-argument-sequence-to-a-string-on-windows).
    if sys.platform == "win32":
        return subprocess.list2cmdline(arguments)
    return shlex.join(arguments)
