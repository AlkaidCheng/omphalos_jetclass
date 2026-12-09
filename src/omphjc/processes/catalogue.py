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

import re
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from functools import cache
from pathlib import Path
from typing import Any, ClassVar, Literal, overload

from omphjc.config_paths import catalogue_path
from omphjc.exceptions import UnreadableFileError
from omphjc.formats.yaml_file import YAMLFile
from omphjc.safe_paths import NameRule, require_name
from omphjc.schema import (
    DirectoryPathField,
    FilePathField,
    PathField,
    Scalar,
    Schema,
    convert,
    field,
    key_path,
    place_subject,
)

# A model's base name becomes a folder name under models_dir, and it may carry
# one restriction suffix after "-"; the process name is screened as a plain
# name, since it becomes a directory name.
_MODEL_NAME = re.compile(r"[A-Za-z0-9_]+(-[A-Za-z0-9_]+)?")


def _read_run_card(value: Any, place: str) -> dict[str, Scalar | dict[int, float]]:
    """Read run-card settings, each a single value or cuts by PDG code."""
    settings: dict[str, Scalar | dict[int, float]] = {}
    for key, entry in convert(value, Mapping[str, Any], place).items():
        where = key_path(place, key)
        if isinstance(entry, dict):
            settings[key] = _read_pdg_cuts(entry, where)
        else:
            settings[key] = convert(entry, Scalar, where)
    return settings


def _read_pdg_cuts(cuts: dict[Any, Any], place: str) -> dict[int, float]:
    """Read a run-card setting that maps PDG codes to cuts, such as ``pt_min_pdg``."""
    by_pdg: dict[int, float] = {}
    for code, cut in cuts.items():
        if type(code) is int:
            pdg = code
        elif isinstance(code, str) and code.lstrip("-").isdigit():
            pdg = int(code)
        else:
            raise ValueError(
                f"{place_subject(place)} must map PDG codes to numbers, got the key "
                f"{code!r}"
            )
        by_pdg[pdg] = convert(cut, float, key_path(place, code))
    return by_pdg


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
        Directory that a relative path of the process is relative to, as an
        absolute path (:meth:`resolved_path`). The reader of a catalogue
        gives the directory of the file.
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
    run_card : Mapping[str, Scalar | dict[int, float]]
        Run-card settings applied at launch. They are the common settings of
        the catalogue with the entry's own settings merged in. Where both
        set a value, the entry's value is used.
    pythia : Mapping[str, Scalar]
        Pythia settings written for every run of the process. They are the
        common ``pythia`` block of the catalogue with the process's own
        entries merged in.
    pythia_matching : Mapping[str, Scalar]
        Pythia settings added when the process is MLM-matched. A matched
        process sets ``JetMatching:merge`` among them.
    matching : bool
        Whether the sample is MLM-matched (``ickkw = 1``).
    seed_offset : int
        Offset added to every job seed of the process. It is 0 unless the
        entry sets one.
    enable_madspin : bool or None
        Whether MadSpin decays the heavy resonances, as the catalogue says
        it. ``None``, when the catalogue does not say, leaves it to the
        MadSpin card: MadSpin runs for a process that has one
        (:attr:`uses_madspin`).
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
    run_card: Mapping[str, Scalar | dict[int, float]] = field(
        default_factory=dict, converter=_read_run_card
    )
    pythia: Mapping[str, Scalar] = field(default_factory=dict)
    pythia_matching: Mapping[str, Scalar] = field(default_factory=dict)
    matching: bool = False
    seed_offset: int = 0
    enable_madspin: bool | None = None

    models_dir: DirectoryPathField = field(default="models")
    madspin_card: FilePathField | None = None
    delphes_card: FilePathField | None = None
    reference_cards: DirectoryPathField | None = None

    def validate(self) -> None:
        """Check the names of the process and of its model, and its switches.

        Raises
        ------
        ValueError
            If one of the following holds.

            - The name is not a plain name, or the model is not a model name
              or names a device on Windows, such as ``aux``.
            - The process is matched while its ``pythia_matching`` settings do
              not switch ``JetMatching:merge`` on.
            - ``enable_madspin`` is true while the process has no MadSpin
              card.
        """
        require_name(self.name, NameRule.PLAIN, what="process name")
        if not _MODEL_NAME.fullmatch(self.model):
            raise ValueError(
                f"Process {self.name!r}: model {self.model!r} must be a name of "
                "letters, digits and '_', with at most one '-restriction' suffix"
            )
        require_name(self.model_base, NameRule.PLAIN, what="model name")
        if self.matching and "JetMatching:merge" not in self.pythia_matching:
            raise ValueError(
                f"Process {self.name!r} is matched but its pythia_matching settings "
                "do not switch JetMatching:merge on"
            )
        if self.enable_madspin and self.madspin_card is None:
            raise ValueError(
                f"Process {self.name!r}: enable_madspin is true, but the process "
                "has no madspin_card"
            )

    @overload
    def resolved_path(self, key: str, *, required: Literal[True] = ...) -> Path: ...

    @overload
    def resolved_path(self, key: str, *, required: bool) -> Path | None: ...

    def resolved_path(self, key: str, *, required: bool = True) -> Path | None:
        """Return the file or directory that the path under `key` names.

        A relative path is relative to :attr:`base_dir`.

        Parameters
        ----------
        key : str
            A path of the process, such as ``"madspin_card"`` or
            ``"model_dir"``.
        required : bool, optional
            Whether the path must exist. When it need not, a path where nothing
            is gives ``None``. Defaults to ``True``.

        Raises
        ------
        ValueError
            If the process gives no path under `key`.
        FileNotFoundError
            If the path is not of its kind, such as a path that cannot be read
            or a required path that does not exist. The message names the
            process, the key and the path as written. Unless the path cannot be
            read, it also asks to restore the entry or to change the path in
            the catalogue.
        """
        path_field: PathField | None = getattr(self, key)
        if path_field is None:
            raise ValueError(f"Process {self.name!r} gives no {key}")
        try:
            return path_field.resolved_path(self.base_dir, required=required)
        except UnreadableFileError as error:
            raise FileNotFoundError(
                f"Process {self.name!r}: {key} {path_field.raw_path!r} names "
                f"{error.path}, which {error.problem}"
            ) from None
        except FileNotFoundError as error:
            raise FileNotFoundError(
                f"Process {self.name!r}: {key} {error}. "
                f"Restore the {path_field.kind}, or change the path in the catalogue."
            ) from None

    def path_fields(self) -> dict[str, PathField]:
        """Return the path that the process names under each of its keys, by key."""
        return {
            each.name: value
            for each in fields(self)
            if isinstance(value := getattr(self, each.name), PathField)
        }

    def is_required_path(self, key: str) -> bool:
        """Whether the path that the process names under `key` must exist.

        Every path must, apart from the models directory: MadGraph has the
        models that a catalogue does not include.
        """
        return key != "models_dir"

    def resolved_paths(self) -> dict[str, Path]:
        """Return the file or directory of each path that the process names, by key.

        A path that need not exist (:meth:`is_required_path`) and does not is
        left out.

        Raises
        ------
        FileNotFoundError
            If a path that the process names is not a file or directory of its
            kind, apart from one that need not exist and does not. The message
            names the process, the key and the path as written.
        """
        resolved = {}
        for key in self.path_fields():
            path = self.resolved_path(key, required=self.is_required_path(key))
            if path is not None:
                resolved[key] = path
        return resolved

    @property
    def model_base(self) -> str:
        """Model name without its restriction suffix."""
        return self.model.partition("-")[0]

    @property
    def model_restriction(self) -> str:
        """Restriction suffix of the model, empty when the default applies."""
        return self.model.partition("-")[2]

    @property
    def model_dir(self) -> DirectoryPathField:
        """Where the models directory keeps the model of the process.

        The catalogue includes the model when that directory exists
        (:meth:`PathField.resolved_path` with ``required=False``);
        otherwise MadGraph loads its own.
        """
        raw_path = f"{self.models_dir.raw_path}/{self.model_base}"
        return replace(self.models_dir, raw_path=raw_path)

    @property
    def uses_madspin(self) -> bool:
        """Whether MadSpin decays the heavy resonances.

        It is ``enable_madspin`` when the catalogue sets it. Otherwise MadSpin
        runs for a process that has a MadSpin card.
        """
        if self.enable_madspin is None:
            return self.madspin_card is not None
        return self.enable_madspin


class CatalogueError(ValueError):
    """The content of a catalogue file is not a valid catalogue.

    The message is ``Catalogue PATH: REASON``.

    Parameters
    ----------
    path : Path
        The catalogue file.
    reason : str
        Why the file is not a valid catalogue, such as
        ``"`processes` must be a mapping, got ['X']"``.
    """

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"Catalogue {path}: {reason}")
        self.path = path
        self.reason = reason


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
        merged key by key; the common ``definitions`` come before the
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
        - An entry has a malformed process name or model name.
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
            The directory that a relative path of the catalogue resolves
            against: the directory that the catalogue file is in.

        Raises
        ------
        ValueError
            If the value is not a catalogue, for the reasons that
            :func:`read_catalogue` lists.
        """
        blocks = _Document.from_dict(self.value)
        common = ProcessSpec.shared_from_dict(blocks.common, place="common")
        specs = {
            name: ProcessSpec.from_dict(
                entry,
                place=key_path("processes", name),
                shared=common,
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
