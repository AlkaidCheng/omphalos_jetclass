"""The JetClass process catalogue."""

from omphjc.processes.catalogue import (
    CatalogueError,
    CatalogueFile,
    ProcessSpec,
    RunCardValue,
    SettingValue,
    default_catalogue,
    get_process,
    process_names,
    read_catalogue,
)
from omphjc.processes.path_setting import PathKind, PathSetting
from omphjc.processes.settings_block import Scalar, SettingsBlock

__all__ = [
    "CatalogueError",
    "CatalogueFile",
    "PathKind",
    "PathSetting",
    "ProcessSpec",
    "RunCardValue",
    "Scalar",
    "SettingValue",
    "SettingsBlock",
    "default_catalogue",
    "get_process",
    "read_catalogue",
    "process_names",
]
