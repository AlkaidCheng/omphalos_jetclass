"""Projects and the JSON records that they keep.

A project is a workflow with its configuration, its jobs and their tasks,
kept in one directory.

The modules::

    project.py        Project, and ProjectRecord, the content of project.json
    registry.py       ProjectRegistry, which finds a project by its name
    record_file.py    RecordFile, the base class of the JSON records
    mc_production.py  MCProduction, the project that runs a process catalogue
                      and makes its jobs
"""

from omphjc.projects.mc_production import CataloguePath, CopyState, MCProduction
from omphjc.projects.project import (
    ChangedConfigurationError,
    ConfigurationRecord,
    Finding,
    NotAProjectError,
    Project,
    ProjectRecord,
    ProjectRecordError,
)
from omphjc.projects.record_file import RecordFile, RecordFileError
from omphjc.projects.registry import ProjectRegistry

__all__ = [
    "CataloguePath",
    "ChangedConfigurationError",
    "ConfigurationRecord",
    "CopyState",
    "Finding",
    "MCProduction",
    "NotAProjectError",
    "Project",
    "ProjectRecord",
    "ProjectRecordError",
    "ProjectRegistry",
    "RecordFile",
    "RecordFileError",
]
