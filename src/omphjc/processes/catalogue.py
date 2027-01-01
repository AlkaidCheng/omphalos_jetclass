"""The process catalogue.

The file for the ten JetClass classes is ``config/jetclass.yaml``. Each
sample has its own label, description, tool settings and seed offset.
It may also name reference cards for ``omphjc check-cards``.

The ``common`` block supplies defaults for optional fields at any depth.
Each entry supplies its required fields. A path is absolute or relative to
the catalogue file. It is kept as written
(:class:`omphjc.schema.PathField`) and resolved by the code that uses it,
so a catalogue can be read on a machine that does not hold the files it
names.

A :class:`CatalogueFile` is the content of a catalogue file as a file format:
its fingerprint covers the YAML value with the paths as written, so a comment
or a change of layout keeps it, and the directory of the file is outside it.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from functools import cache
from pathlib import Path
from typing import Any, ClassVar, Literal, overload

from omphjc.config_paths import catalogue_path
from omphjc.exceptions import InvalidFileError
from omphjc.file_access import validate_path
from omphjc.formats.yaml_file import YAMLFile
from omphjc.safe_paths import NameRule, require_name
from omphjc.schema import (
    DirectoryPathField,
    Minimum,
    PathField,
    Schema,
    field,
    key_path,
    place_subject,
)
from omphjc.tools.delphes.config import DelphesConfig
from omphjc.tools.madgraph.config import MadGraphConfig
from omphjc.tools.pythia.config import PythiaConfig


def _require_absolute(directory: Path) -> None:
    """Refuse a relative directory, which would depend on where a task runs."""
    if not directory.is_absolute():
        raise ValueError("must be an absolute path")


class ProcessSpec(Schema):
    """Shared settings and per-process defaults for tasks in a production.

    The schema checks the shape of each block. A task interprets the
    settings it uses after choosing between defaults and explicit values.

    Each field but `name` and `base_dir` is a key of the process's entry in
    the catalogue. A key with a default may be left out, and the ``common``
    block of the catalogue may give it for every process.

    :meth:`CatalogueFile.processes` treats omitted Pythia and Delphes blocks
    as empty mappings so they inherit shared defaults. When calling
    ``ProcessSpec.from_dict(entry, defaults=...)`` directly, supply ``{}`` for
    each block that should inherit its defaults.

    Parameters
    ----------
    name : str
        Catalogue name, for example ``"HToBB"``. It must be a plain name
        (:attr:`omphjc.safe_paths.NameRule.PLAIN`), because it names
        directories.
    base_dir : Path
        Absolute directory of the catalogue file. Relative paths in this
        entry resolve against it.
    label : str
        Class name of the sample, the suffix of the ``label_*`` column.
    description : str
        Human-readable description of the physics.
    madgraph : MadGraphConfig or None, optional
        The process definition, launch settings and input paths. Omit this
        block for a sample that does not use MadGraph.
    pythia : PythiaConfig, optional
        Shower settings and additional defaults for MLM-matched events.
        If omitted, the catalogue supplies the shared Pythia defaults.
    delphes : DelphesConfig, optional
        Detector simulation inputs. If omitted, the catalogue supplies
        the shared Delphes defaults.
    seed_offset : int
        Offset added to the job number to give the seed of a new job. It is 0
        unless the entry sets one. It is not negative, so that no job has the
        seed 0, with which MadGraph and Pythia choose a seed of their own.
    reference_cards : DirectoryPathField or None
        Directory of the MadGraph cards that ``omphjc check-cards`` compares
        the entry with. It is ``None`` for an entry that is not compared.
    """

    name: str
    base_dir: Path = field(validators=[_require_absolute])

    label: str
    description: str
    madgraph: MadGraphConfig | None = None
    pythia: PythiaConfig = field(
        default_factory=PythiaConfig, metadata={"inherit_common": True}
    )
    delphes: DelphesConfig = field(
        default_factory=DelphesConfig, metadata={"inherit_common": True}
    )
    seed_offset: int = field(default=0, validators=[Minimum(0)])
    reference_cards: DirectoryPathField | None = None

    def validate(self) -> None:
        """Validate the process name used in job directory paths."""
        require_name(self.name, NameRule.PLAIN, what="process name")

    @property
    def catalogue_key(self) -> str:
        """The key path of this entry in the catalogue, for messages."""
        return key_path("processes", self.name)

    @overload
    def resolved_path(self, key: str, *, required: Literal[True] = ...) -> Path: ...

    @overload
    def resolved_path(self, key: str, *, required: bool) -> Path | None: ...

    def resolved_path(self, key: str, *, required: bool = True) -> Path | None:
        """Resolve a declared path relative to the catalogue directory.

        Parameters
        ----------
        key : str
            Dotted path field name, such as ``madgraph.madspin_card``.
        required : bool, optional
            Require the file or directory to exist. Defaults to `True`.

        Returns
        -------
        Path or None
            Absolute path with symbolic links preserved, or `None` if the
            path is absent and `required` is false.

        Raises
        ------
        ValueError
            If `key` is unknown or the entry supplies no path for it.
        MissingFileError
            If the required file or directory is missing.
        UnreadableFileError
            If the path does not match the declared file or directory type
            or the system cannot inspect it.
        """

        path_field, _ = self._lookup_path(key)
        if path_field is None:
            raise ValueError(f"Process {self.name!r} gives no {key}")
        place = self.catalogue_key
        for name in key.split("."):
            place = key_path(place, name)
        return validate_path(
            path_field.location(self.base_dir),
            path_field.kind,
            required=required,
            subject=place_subject(place),
            remedy=(
                f"Restore the {path_field.kind}, or change the path in the "
                "catalogue."
            ),
        )

    def path_fields(self) -> dict[str, PathField]:
        """Return the paths this process supplies, by dotted field name.

        For example, ``delphes.detector_card`` appears only when the sample
        supplies or inherits a card. The files themselves need not exist.
        """
        paths: dict[str, PathField] = {}

        def collect(block: Schema, prefix: str) -> None:
            for item in fields(block):
                value = getattr(block, item.name)
                if isinstance(value, PathField):
                    paths[prefix + item.name] = value
                elif isinstance(value, Schema):
                    collect(value, prefix + item.name + ".")

        collect(self, "")
        return paths

    def _lookup_path(self, field_path: str) -> tuple[PathField | None, bool]:
        """Return the value and whether a supplied path must exist.

        Follow just the requested fields. When an optional block is absent,
        its declaration still distinguishes an omitted card from a typo.
        """
        value: object = self
        kind: object = type(self)
        unknown = f"Unknown catalogue path field {field_path!r}"
        for name in field_path.split("."):
            if not isinstance(kind, type) or not issubclass(kind, Schema):
                raise ValueError(unknown)
            try:
                declared = kind.__schema_types__()[name]
            except KeyError:
                raise ValueError(unknown) from None
            item = kind.__dataclass_fields__[name]
            if value is not None:
                value = getattr(value, name)
            kind = type(value) if value is not None else declared.value_type

        if isinstance(value, PathField) or (
            value is None and declared.is_subclass_of(PathField)
        ):
            return value, not item.metadata.get("optional_path", False)
        raise ValueError(unknown)

    def is_required_path(self, key: str) -> bool:
        """Return whether the project must find a path if the process names it.

        `key` is a dotted field name relative to the process. The rule applies
        even when this entry omits the field or its enclosing block.

        Raises
        ------
        ValueError
            If the schema declares no path under this key.
        """
        _, required = self._lookup_path(key)
        return required


class CatalogueError(InvalidFileError):
    """A catalogue file whose content is not a valid catalogue.

    The file is YAML, which is what tells this error from the
    :class:`~omphjc.exceptions.InvalidFileError` of a file that is not. The
    message is ``PATH is not a valid catalogue: REASON``.

    Parameters
    ----------
    path : Path
        The catalogue file.
    reason : str
        Why the file is not a valid catalogue, such as
        ``"`processes` must be a mapping, got ['X']"``.
    """

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(path, f"is not a valid catalogue: {reason}")
        self.reason = reason

    def __reduce__(self) -> tuple[Any, ...]:
        # The error is made again from its reason, which the problem holds.
        return type(self), (self.path, self.reason), vars(self)


def find_process(specs: Mapping[str, ProcessSpec], name: str) -> ProcessSpec:
    """Return the process `name` of the catalogue `specs`.

    Raises
    ------
    KeyError
        If `specs` has no process `name`; the message lists the ones it has.
    """
    try:
        return specs[name]
    except KeyError:
        known = ", ".join(specs)
        raise KeyError(f"unknown process {name!r}; choose from {known}") from None


@cache
def default_catalogue() -> Mapping[str, ProcessSpec]:
    """Return the default catalogue, keyed by process name.

    Raises
    ------
    CatalogueError
        If the default catalogue file is not a valid catalogue.
    """
    return read_catalogue(catalogue_path())


def read_catalogue(path: Path) -> Mapping[str, ProcessSpec]:
    """Load a catalogue file.

    Parameters
    ----------
    path : Path
        YAML file with a ``processes`` mapping and an optional ``common``
        block. An entry of ``processes`` holds the keys that
        :class:`ProcessSpec` declares. The ``common`` block may give each
        of them that has a default. Entries inherit ``common.pythia`` and
        ``common.delphes`` even when they omit those blocks. Shared MadGraph
        settings apply only to entries with a ``madgraph`` block.

        A path in the file is absolute or relative to the directory of the
        file.

    Returns
    -------
    Mapping[str, ProcessSpec]
        Specifications in file order. An entry's own value comes before
        the value of the ``common`` block, and that before the default.
        Mappings such as ``madgraph.run_card`` merge recursively by key,
        including cuts by particle code. MadGraph and Pythia ignore case in
        setting names, so an entry must spell a name as ``common`` does.
        Shared ``define`` lines precede the entry's own definitions.

    Raises
    ------
    MissingFileError
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a regular file, such as a directory or a named pipe,
        or cannot be read.
    InvalidFileError
        If the file is not UTF-8 text or not YAML.
    CatalogueError
        If one of the following holds. The message names the file.

        - The file does not hold a ``processes`` mapping.
        - The file, the ``common`` block or an entry lacks a required key or
          holds an unknown one.
        - A value is not of the type its key needs, such as a mapping for a
          settings block, a list of strings for ``define`` or an integer
          for ``seed_offset``. A value is checked rather than converted.
        - An entry has a malformed process name.
        - Two entries share a label.
    """
    catalogue = CatalogueFile.read(path)
    try:
        return catalogue.processes(path.parent.resolve())
    except ValueError as error:
        raise CatalogueError(path, str(error)) from error


class _Document(Schema):
    """The top level of a catalogue file, with the common block and the processes."""

    common: Mapping[str, Any] = field(default_factory=dict)
    processes: Mapping[str, Any]


def _validate_tool_layout(block: Mapping[str, Any], place: str) -> None:
    """Point users of flat tool settings to their new catalogue keys."""
    pythia = block.get("pythia")
    flat_settings = isinstance(pythia, Mapping) and any(
        isinstance(key, str) and ":" in key for key in pythia
    )
    if "delphes_card" in block or "pythia_matching" in block or flat_settings:
        raise ValueError(
            f"{place_subject(place)} uses the old tool layout. "
            "In the source catalogue, move Pythia settings into `pythia.settings`, "
            "`pythia_matching` into `pythia.matching_defaults` and `delphes_card` "
            "into `delphes.detector_card`. If you have an existing project, "
            "leave its copy unchanged and initialize a new project with "
            "`omphjc project init`."
        )


@dataclass(frozen=True)
class CatalogueFile(YAMLFile):
    """The YAML value of a catalogue file, with the paths as written.

    Two catalogue files that differ only in comments or layout have the same
    fingerprint. The fingerprint holds no directory, so the same file in two
    directories has one fingerprint.
    """

    format_name: ClassVar[str] = "catalogue"
    record_version: ClassVar[int] = 1

    def processes(self, base_dir: Path) -> dict[str, ProcessSpec]:
        """Return the processes that the catalogue defines, keyed by name.

        Parameters
        ----------
        base_dir : Path
            Absolute directory of the catalogue file, used to resolve relative paths.

        Raises
        ------
        ValueError
            If the value is not a catalogue, for the reasons that
            :func:`read_catalogue` lists.
        """
        blocks = _Document.from_dict(self.value)
        _validate_tool_layout(blocks.common, "common")
        defaults = ProcessSpec.defaults_from_dict(blocks.common, place="common")
        # An empty block inherits its nested defaults. An omitted MadGraph
        # block must stay absent, even when common defines generator settings.
        inherited: dict[str, dict[str, Any]] = {
            item.name: {}
            for item in fields(ProcessSpec)
            if item.metadata.get("inherit_common") and item.name in defaults
        }
        specs = {}
        for name, entry in blocks.processes.items():
            place = key_path("processes", name)
            if isinstance(entry, Mapping):
                _validate_tool_layout(entry, place)
                entry = {**inherited, **entry}
            specs[name] = ProcessSpec.from_dict(
                entry,
                place=place,
                defaults=defaults,
                given={"name": name, "base_dir": base_dir},
            )
        labels = [spec.label for spec in specs.values()]
        duplicates = sorted({label for label in labels if labels.count(label) > 1})
        if duplicates:
            raise ValueError(
                f"Class labels used by more than one process: {duplicates}"
            )
        return specs
