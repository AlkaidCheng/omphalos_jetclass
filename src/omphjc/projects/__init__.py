"""Projects and the JSON records that they keep.

A project is a workflow with its configuration, its jobs and their tasks,
kept in one directory.

The modules::

    project.py        Project, and ProjectRecord, the content of project.json
    record_file.py    RecordFile, the base class of the JSON records
    mc_production.py  MCProduction, the project that runs a process catalogue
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
