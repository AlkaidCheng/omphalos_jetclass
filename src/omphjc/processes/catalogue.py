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

A ``common`` block holds the settings shared by every entry and names the
Delphes card. A path is absolute or relative to the catalogue file. It is kept
as written (:class:`PathField`) and resolved by the code that uses it, so
a catalogue can be read on a machine that does not hold the files it names.

A :class:`CatalogueFile` is the content of a catalogue file as a file format:
its fingerprint covers the YAML value with the paths as written, so a comment
or a change of layout keeps it, and the directory of the file is outside it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, ClassVar, Literal, overload

import yaml

from omphjc.config_paths import catalogue_path
from omphjc.formats.yaml_file import YAMLFile
from omphjc.processes.settings_block import Scalar, SettingsBlock
from omphjc.safe_paths import require_plain_name
from omphjc.schema.path_field import DirectoryPathField, FilePathField, PathField

RunCardValue = Scalar | dict[int, float]
"""A MadGraph run-card value as it appears after ``set name value``."""

SettingValue = Scalar
"""A Pythia setting value as written in the catalogue."""

_REQUIRED_TOP_LEVEL_KEYS = frozenset({"processes"})
_OPTIONAL_TOP_LEVEL_KEYS = frozenset({"common"})
_REQUIRED_KEYS = frozenset({"label", "description", "model", "processes"})
_OPTIONAL_KEYS = frozenset(
    {
        "definitions",
        "matching",
        "madspin_card",
        "reference_cards",
        "pythia",
        "run_card",
        "seed_offset",
    }
)
_COMMON_KEYS = frozenset(
    {
        "definitions",
        "run_card",
        "pythia",
        "pythia_matching",
        "models_dir",
        "delphes_card",
    }
)
_DEFAULT_MODELS_DIR = "models"

# A model's base name becomes a folder name under models_dir, and it may carry
# one restriction suffix after "-"; the process name is screened as a plain
# name, since it becomes a directory name.
_MODEL_NAME = re.compile(r"[A-Za-z0-9_]+(-[A-Za-z0-9_]+)?")


@dataclass(frozen=True)
class ProcessSpec:
    """Everything needed to generate one process.

    Parameters
    ----------
    name : str
        Catalogue name, for example ``"HToBB"``. It must be a plain name
        (:func:`omphjc.safe_paths.require_plain_name`), because it names
        directories.
    base_dir : Path
        Directory that a relative path of the process is relative to: the
        directory of the catalogue (:meth:`resolved_path`).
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
    run_card : Mapping[str, RunCardValue]
        Run-card settings applied at launch. They are the common settings of
        the catalogue with the entry's own settings merged in. Where both
        set a value, the entry's value is used.
    pythia : Mapping[str, SettingValue]
        Pythia settings written for every run of the process. They are the
        common ``pythia`` block of the catalogue with the process's own
        entries merged in.
    pythia_matching : Mapping[str, SettingValue]
        Pythia settings added when the process is MLM-matched.
    matching : bool
        Whether the sample is MLM-matched (``ickkw = 1``).
    seed_offset : int
        Offset added to every job seed of the process. It is 0 unless the
        entry sets one.
    model_dir : PathField
        Where the catalogue's models directory keeps the model. The catalogue
        includes the model when that directory exists
        (:meth:`PathField.resolved_path` with ``required=False``); otherwise
        MadGraph loads its own.
    madspin_card : PathField or None
        MadSpin card that decays the heavy resonances. It is ``None`` when
        MadSpin is not used.
    delphes_card : PathField or None
        Delphes card of the detector simulation. The catalogue names it once
        for every process, in its ``common`` block. It is ``None`` when the
        catalogue names no card.
    reference_cards : PathField or None
        Directory of the MadGraph cards that ``omphjc check-cards`` compares
        the entry with. It is ``None`` for an entry that is not compared.
    """

    name: str
    base_dir: Path
    label: str
    description: str
    model: str
    definitions: tuple[str, ...]
    processes: tuple[str, ...]
    run_card: Mapping[str, RunCardValue]
    pythia: Mapping[str, SettingValue]
    pythia_matching: Mapping[str, SettingValue]
    matching: bool
    seed_offset: int
    model_dir: PathField
    madspin_card: PathField | None
    delphes_card: PathField | None
    reference_cards: PathField | None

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
            Whether the path must exist. When it need not, a path that is not
            a file or directory of its kind gives ``None``. Defaults to
            ``True``.

        Raises
        ------
        ValueError
            If the process gives no path under `key`.
        FileNotFoundError
            If the path is required and is not of its kind. The message names
            the process, the key and the path as written.
        """
        path_field: PathField | None = getattr(self, key)
        if path_field is None:
            raise ValueError(f"Process {self.name!r} gives no {key}")
        try:
            return path_field.resolved_path(self.base_dir, required=required)
        except FileNotFoundError as error:
            kind = path_field.kind.value
            raise FileNotFoundError(
                f"Process {self.name!r}: {key} {error}. "
                f"Restore the {kind}, or change the path in the catalogue."
            ) from None

    def __post_init__(self) -> None:
        require_plain_name(self.name, what="Process name")
        if not _MODEL_NAME.fullmatch(self.model):
            raise ValueError(
                f"Process {self.name!r}: model {self.model!r} must be a name of "
                "letters, digits and '_', with at most one '-restriction' suffix"
            )

    @property
    def model_base(self) -> str:
        """Model name without its restriction suffix."""
        return self.model.partition("-")[0]

    @property
    def model_restriction(self) -> str:
        """Restriction suffix of the model, empty when the default applies."""
        return self.model.partition("-")[2]

    @property
    def uses_madspin(self) -> bool:
        """Whether MadSpin decays the heavy resonances."""
        return self.madspin_card is not None


class CatalogueError(ValueError):
    """The content of a catalogue file is not a valid catalogue.

    The message names the file.
    """


def process_names() -> tuple[str, ...]:
    """Return the catalogue names in production order."""
    return tuple(default_catalogue())


def get_process(name: str) -> ProcessSpec:
    """Return the specification of one process.

    Raises
    ------
    KeyError
        If `name` is not in the catalogue; the message lists the valid names.
    """
    try:
        return default_catalogue()[name]
    except KeyError:
        known = ", ".join(process_names())
        raise KeyError(f"Unknown process {name!r}; known processes: {known}") from None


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
        block. The ``common`` block may hold:

        - ``definitions``, ``run_card`` and ``pythia`` settings, shared by
          every process;
        - ``pythia_matching`` settings, for the matched processes;
        - the ``delphes_card``;
        - the ``models_dir``, by default ``models``.

        A path in the file is absolute or relative to the directory of the
        file.

    Returns
    -------
    Mapping[str, ProcessSpec]
        Specifications in file order. The common definitions, run-card
        settings and Pythia settings are merged into each entry, and the
        entry's values take precedence.

    Raises
    ------
    CatalogueError
        If one of the following holds. The message names the file.

        - The file is not UTF-8 YAML that holds a ``processes`` mapping.
        - The file, the ``common`` block or an entry lacks a required key or
          holds an unknown one.
        - A value is not of the type its key needs, such as a mapping for a
          settings block, a list of strings for ``definitions`` or an integer
          for ``seed_offset``. A value is checked rather than converted.
        - An entry has a malformed process name or model name.
        - Two entries share a label.
        - An entry is matched while ``common.pythia_matching`` sets no
          ``JetMatching:merge``.
    """
    try:
        return CatalogueFile.read(path).processes(path.parent.resolve())
    except (yaml.YAMLError, ValueError) as error:
        raise CatalogueError(f"Catalogue {path}: {error}") from error


@dataclass(frozen=True)
class CatalogueFile(YAMLFile):
    """The content of a catalogue file: its YAML value, with the paths as written.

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
        return _read_document(self.value, base_dir=base_dir)


def _read_document(document: Any, *, base_dir: Path) -> dict[str, ProcessSpec]:
    catalogue = SettingsBlock("", document, base_dir)
    catalogue.validate_keys(
        required=_REQUIRED_TOP_LEVEL_KEYS, optional=_OPTIONAL_TOP_LEVEL_KEYS
    )
    common = catalogue.block("common")
    common.validate_keys(optional=_COMMON_KEYS)
    shared = _Shared(
        definitions=common.strings("definitions"),
        run_card=_read_run_card(common.block("run_card")),
        pythia=common.block("pythia").scalars(),
        pythia_matching=common.block("pythia_matching").scalars(),
        models_dir=common.value("models_dir", str, default=_DEFAULT_MODELS_DIR),
        delphes_card=common.path("delphes_card", FilePathField),
    )
    entries = catalogue.block("processes").values
    specs = {
        name: _build_spec(
            name, SettingsBlock(f"Process {name!r}", entry, base_dir), shared
        )
        for name, entry in entries.items()
    }
    labels = [spec.label for spec in specs.values()]
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    if duplicates:
        raise ValueError(f"Class labels used by more than one process: {duplicates}")
    return specs


@dataclass(frozen=True)
class _Shared:
    """The ``common`` block of a catalogue, read."""

    definitions: tuple[str, ...]
    run_card: Mapping[str, RunCardValue]
    pythia: Mapping[str, SettingValue]
    pythia_matching: Mapping[str, SettingValue]
    models_dir: str
    delphes_card: PathField | None


def _build_spec(name: str, entry: SettingsBlock, shared: _Shared) -> ProcessSpec:
    entry.validate_keys(required=_REQUIRED_KEYS, optional=_OPTIONAL_KEYS)
    matching = entry.value("matching", bool, default=False)
    if matching and "JetMatching:merge" not in shared.pythia_matching:
        raise ValueError(
            f"{entry.location} is matched but the catalogue's common.pythia_matching "
            "block does not switch JetMatching:merge on"
        )
    model = entry.value("model", str)
    model_dir = DirectoryPathField(f"{shared.models_dir}/{model.partition('-')[0]}")
    return ProcessSpec(
        name=name,
        base_dir=entry.base_dir,
        label=entry.value("label", str),
        description=entry.value("description", str),
        model=model,
        definitions=shared.definitions + entry.strings("definitions"),
        processes=entry.strings("processes"),
        run_card={**shared.run_card, **_read_run_card(entry.block("run_card"))},
        pythia={**shared.pythia, **entry.block("pythia").scalars()},
        pythia_matching=dict(shared.pythia_matching),
        matching=matching,
        seed_offset=entry.value("seed_offset", int, default=0),
        model_dir=model_dir,
        madspin_card=entry.path("madspin_card", FilePathField),
        delphes_card=shared.delphes_card,
        reference_cards=entry.path("reference_cards", DirectoryPathField),
    )


def _read_run_card(block: SettingsBlock) -> dict[str, RunCardValue]:
    """Read run-card settings, each a single value or a mapping by PDG code."""
    settings: dict[str, RunCardValue] = {}
    for key, value in block.values.items():
        if isinstance(value, dict):
            settings[key] = _read_pdg_cuts(block.block(key))
        else:
            settings[key] = block.scalar(key)
    return settings


def _read_pdg_cuts(block: SettingsBlock) -> dict[int, float]:
    """Read a run-card setting that maps PDG codes to cuts, such as ``pt_min_pdg``."""
    cuts: dict[int, float] = {}
    for code in block.values:
        if type(code) is int:
            pdg = code
        elif isinstance(code, str) and code.lstrip("-").isdigit():
            pdg = int(code)
        else:
            raise ValueError(
                f"{block.location} must map PDG codes to numbers, got the key {code!r}"
            )
        cuts[pdg] = block.value(code, float)
    return cuts
