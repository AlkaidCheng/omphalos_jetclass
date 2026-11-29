"""Projects: the workspaces of workflows.

A project is the workspace of one workflow: the directory that holds its
artifacts, from the configuration that the workflow runs to the inputs,
outputs, logs and records of its jobs (:mod:`omphjc.jobs`). A project is made
once, with a read-only copy of the configuration file, which every job then
runs, and ``project.json``, which records where the file came from and the
fingerprint of the copy. A file that the configuration names, such as a model
or a detector card, stays where it is and is read from the directory that the
configuration came from.

Every record that a project and its jobs keep is a JSON file of one
:class:`RecordFile` class.

The modules, by what they hold::

    project.py      Project, the workspace of one workflow; ProjectRecord,
                    the content of project.json, with its
                    ConfigurationRecord; and the refusals of a directory that
                    is not a project and of a copy that changed or differs
    record_file.py  RecordFile, the base class of the JSON files of a project
                    and its jobs, and RecordFileError, the refusal of a file
                    that cannot be read

Neither module knows a catalogue, a tool, a task or a command.
"""

from omphjc.projects.project import (
    ChangedConfigurationError,
    ConfigurationMismatchError,
    ConfigurationRecord,
    NotAProjectError,
    Project,
    ProjectRecord,
)
from omphjc.projects.record_file import RecordFile, RecordFileError

__all__ = [
    "ChangedConfigurationError",
    "ConfigurationMismatchError",
    "ConfigurationRecord",
    "NotAProjectError",
    "Project",
    "ProjectRecord",
    "RecordFile",
    "RecordFileError",
]
