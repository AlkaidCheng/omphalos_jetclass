"""Schemas: dataclasses that check and read their own fields."""

from omphjc.schema.mappings import (
    MergedMapping,
    NestedMapping,
    Replace,
    is_complete,
    key_path,
    merge_mappings,
    place_subject,
)
from omphjc.schema.path_field import (
    DirectoryPathField,
    FilePathField,
    PathField,
)
from omphjc.schema.schema import Field, Scalar, Schema, convert, field
from omphjc.schema.validators import (
    CaseInsensitiveKeys,
    Choice,
    Maximum,
    Minimum,
    Range,
)

__all__ = [
    "CaseInsensitiveKeys",
    "Choice",
    "DirectoryPathField",
    "Field",
    "FilePathField",
    "Maximum",
    "MergedMapping",
    "Minimum",
    "NestedMapping",
    "PathField",
    "Range",
    "Replace",
    "Scalar",
    "Schema",
    "convert",
    "field",
    "is_complete",
    "key_path",
    "merge_mappings",
    "place_subject",
]
