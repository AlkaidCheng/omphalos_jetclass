"""Projects: the workspaces of workflows.

A project is the workspace of one workflow: the directory that holds its
artifacts, from the configuration that the workflow runs to the inputs,
outputs, logs and records of its jobs (:mod:`omphjc.jobs`). A project is made
once, with a read-only copy of the configuration file, which every job then
runs, and ``project.json``, which records the name and the kind of the project,
where the file came from and the fingerprint of the copy. A file that the
configuration names, such as a model or a detector card, stays where it is and
is read from the directory that the configuration came from.

Every record that a project and its jobs keep is a JSON file of one
:class:`RecordFile` class.

The modules, by what they hold::

    project.py      Project, the workspace of one workflow; ProjectRecord,
                    the content of project.json, with its
                    ConfigurationRecord; the rule of a project's name; and the
                    refusals of a name, of a directory that is not a project
                    or is a project of another name or kind, of a
                    project.json that cannot be read and of a copy that
                    changed or differs
    record_file.py  RecordFile, the base class of the JSON files of a project
                    and its jobs, and RecordFileError, the refusal of a file
                    that cannot be read
    mc_production.py  MCProduction, the project of a Monte Carlo production,
                    whose configuration is a process catalogue

project.py and record_file.py know no catalogue, tool, task or command;
mc_production.py is the kind of project that omphjc makes, and knows the
catalogue.
"""

from omphjc.projects.mc_production import MCProduction
from omphjc.projects.project import (
    ChangedConfigurationError,
    ConfigurationMismatchError,
    ConfigurationRecord,
    NotAProjectError,
    Project,
    ProjectKindError,
    ProjectRecord,
    ProjectRecordError,
    validate_project_name,
)
from omphjc.projects.record_file import RecordFile, RecordFileError

__all__ = [
    "ChangedConfigurationError",
    "ConfigurationMismatchError",
    "ConfigurationRecord",
    "MCProduction",
    "NotAProjectError",
    "Project",
    "ProjectKindError",
    "ProjectRecord",
    "ProjectRecordError",
    "RecordFile",
    "RecordFileError",
    "validate_project_name",
]
