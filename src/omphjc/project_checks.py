"""ProjectCheck, a check that ``omphjc doctor`` makes of a project."""

import shlex
import subprocess
import sys
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from typing import ClassVar

from omphjc.projects import (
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


class ProjectCheck(ABC):
    """A check of a project, which looks and changes nothing.

    A subclass states what it checks in :attr:`title` and what its findings
    are about in :attr:`subject_name`, and makes the check in :meth:`examine`.
    """

    title: ClassVar[str]
    subject_name: ClassVar[str]

    @abstractmethod
    def examine(self, production: MCProduction) -> CheckResult:
        """Return what the check finds in `production`."""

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

    def examine(self, production: MCProduction) -> CheckResult:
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
    """Check each file of ``config`` against its fingerprint in ``project.json``."""

    title: ClassVar[str] = "Files of config/"
    subject_name: ClassVar[str] = "file"

    def examine(self, production: MCProduction) -> CheckResult:
        try:
            production.configuration()
        except ChangedConfigurationError as error:
            return self.result(
                error.findings,
                "Restore these files, or start a new project in another directory.",
            )
        return self.result()


PROJECT_CHECKS: tuple[ProjectCheck, ...] = (
    RegistryCheck(),
    ConfigFilesCheck(),
)
"""The checks that ``omphjc doctor`` makes, in the order of its report."""


def check_project(production: MCProduction) -> list[CheckResult]:
    """Make every check of :data:`PROJECT_CHECKS` and return what each found.

    Nothing is changed on disk.
    """
    return [check.examine(production) for check in PROJECT_CHECKS]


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
