"""The process catalogue.

Processes are defined as data in a YAML file. The file for the ten JetClass
classes is ``config/jetclass.yaml``. Each entry records:

- the MadGraph model;
- the process definitions;
- the run-card and Pythia settings;
- the MadSpin card, when the heavy resonances are decayed;
- whether the sample is MLM-matched;
- the seed offset;
- optionally, the reference cards that ``omphjc check-cards`` compares the
  entry with.

A ``common`` block holds the settings shared by every entry: it may give each
key that an entry may leave out, and an entry's own value comes first. A path
is absolute or relative to the catalogue file. It is kept as written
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
    FilePathField,
    PathField,
    Scalar,
    Schema,
    field,
    key_path,
    place_subject,
)


def _require_absolute(directory: Path) -> None:
    """Refuse a relative directory, which would depend on where a task runs."""
    if not directory.is_absolute():
        raise ValueError("must be an absolute path")


class ProcessSpec(Schema):
    """Everything needed to generate one process.

    Each field but `name` and `base_dir` is a key of the process's entry in
    the catalogue. A key with a default may be left out, and the ``common``
    block of the catalogue may give it for every process.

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
    model : str
        MadGraph model name, optionally with a ``-restriction`` suffix, for
        example ``"heft-ckm"``. Both parts consist of letters, digits and
        ``_``.
    definitions : tuple[str, ...]
        Multiparticle definitions in MadGraph syntax, without the leading
        ``define``. The common definitions of the catalogue come first and
        the entry's own follow, so an entry can redefine a common name.
    processes : tuple[str, ...]
        Process definitions. The first becomes ``generate`` and each of the
        others becomes ``add process``.
    run_card : Mapping[str, Any]
        Launch settings merged by name and, for particle cuts, by PDG code.
        Each tool checks the values it uses.
    pythia : Mapping[str, Scalar]
        Pythia settings written for every run of the process. They are the
        common ``pythia`` block of the catalogue with the process's own
        entries merged in.
    pythia_matching : Mapping[str, Scalar]
        Pythia settings added when the process is MLM-matched. A matched
        process sets ``JetMatching:merge`` among them.
    matching : bool
        Whether to use MLM matching in the shower.
    seed_offset : int
        Offset added to every job seed of the process. It is 0 unless the
        entry sets one.
    enable_madspin : bool or None, optional
        Whether to run MadSpin. By default, naming a card enables it.
        MadGraph checks that a card is specified when MadSpin is enabled.
    models_dir : DirectoryPathField
        Directory of the models that MadGraph imports by path, with one
        folder for each model. It is ``models`` unless the catalogue names
        another.
    madspin_card : FilePathField or None
        MadSpin card that decays the heavy resonances. It is ``None`` when
        the catalogue names no card.
    delphes_card : FilePathField or None
        Delphes card of the detector simulation. It is ``None`` when the
        catalogue names no card.
    reference_cards : DirectoryPathField or None
        Directory of the MadGraph cards that ``omphjc check-cards`` compares
        the entry with. It is ``None`` for an entry that is not compared.
    """

    name: str
    base_dir: Path = field(validators=[_require_absolute])

    label: str
    description: str
    model: str
    definitions: tuple[str, ...] = ()
    processes: tuple[str, ...]
    run_card: Mapping[str, Any] = field(
        default_factory=dict,
        merge=True,
        case_insensitive_keys=True,
        integer_string_keys=True,
    )
    pythia: Mapping[str, Scalar] = field(
        default_factory=dict, merge=True, case_insensitive_keys=True
    )
    pythia_matching: Mapping[str, Scalar] = field(
        default_factory=dict, merge=True, case_insensitive_keys=True
    )
    matching: bool = False
    seed_offset: int = 0
    enable_madspin: bool | None = None

    models_dir: DirectoryPathField = field(
        default="models", metadata={"optional_path": True}
    )
    madspin_card: FilePathField | None = None
    delphes_card: FilePathField | None = None
    reference_cards: DirectoryPathField | None = None

    def validate(self) -> None:
        """Validate the process name and the matching switch.

        Raises
        ------
        ValueError
            If the name is invalid or a matched process omits
            ``JetMatching:merge`` from ``pythia_matching``.
        """
        require_name(self.name, NameRule.PLAIN, what="process name")
        if self.matching and not any(
            key.lower() == "jetmatching:merge" for key in self.pythia_matching
        ):
            raise ValueError(
                f"Process {self.name!r} is matched but its pythia_matching settings "
                "do not specify JetMatching:merge"
            )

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
            Path field name, such as ``madspin_card``. Use dots for nested fields.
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

        For example, an entry with no ``inputs`` block has no ``inputs.card``
        in the result. The files themselves need not exist.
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
        of them that has a default, for every process.

        A path in the file is absolute or relative to the directory of the
        file.

    Returns
    -------
    Mapping[str, ProcessSpec]
        Specifications in file order. An entry's own value comes before
        the value of the ``common`` block, and that before the default.
        Where both give a mapping, such as ``run_card``, the two are
        merged recursively by key. The shared ``definitions`` come before the
        entry's own.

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
          settings block, a list of strings for ``definitions`` or an integer
          for ``seed_offset``. A value is checked rather than converted.
        - An entry has a malformed process name.
        - Two entries share a label.
        - An entry is matched while its ``pythia_matching`` settings set
          no ``JetMatching:merge``.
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
        defaults = ProcessSpec.defaults_from_dict(blocks.common, place="common")
        specs = {
            name: ProcessSpec.from_dict(
                entry,
                place=key_path("processes", name),
                defaults=defaults,
                given={"name": name, "base_dir": base_dir},
            )
            for name, entry in blocks.processes.items()
        }
        labels = [spec.label for spec in specs.values()]
        duplicates = sorted({label for label in labels if labels.count(label) > 1})
        if duplicates:
            raise ValueError(
                f"Class labels used by more than one process: {duplicates}"
            )
        return specs
