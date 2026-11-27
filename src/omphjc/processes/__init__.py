"""The JetClass process catalogue."""

from omphjc.processes.catalogue import (
    CatalogueError,
    CatalogueFile,
    PathKind,
    PathSetting,
    ProcessSpec,
    RunCardValue,
    SettingValue,
    default_catalogue,
    get_process,
    process_names,
    read_catalogue,
)

__all__ = [
    "CatalogueError",
    "CatalogueFile",
    "PathKind",
    "PathSetting",
    "ProcessSpec",
    "RunCardValue",
    "SettingValue",
    "default_catalogue",
    "get_process",
    "read_catalogue",
    "process_names",
]
