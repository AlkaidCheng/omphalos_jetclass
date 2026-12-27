"""The shower of the generated events with Pythia 8, through ``DelphesPythia8``."""

import shutil
import warnings
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

from omphjc.adapters.madgraph_pythia import (
    DERIVED_MATCHING_SETTINGS,
    derive_mlm_settings,
)
from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.exceptions import InvalidFileError
from omphjc.file_access import open_decompressed_file
from omphjc.jobs.job import JobRecords
from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_record import TaskRecord
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.processes import ProcessSpec
from omphjc.programs import ProgramSession, read_log
from omphjc.safe_paths import inside, remove_inside
from omphjc.schema import Replace, Scalar, convert, field, key_path
from omphjc.software import SoftwareDependency
from omphjc.tasks.families import ShowerTask
from omphjc.tasks.madgraph_generation import MadGraphGeneration
from omphjc.tools.delphes.card import ParticlesCard, particles_card_text
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.config import is_mlm_matched
from omphjc.tools.pythia.cmnd import (
    MatchingWarning,
    PythiaCmnd,
    read_flag,
    validate_setting_names,
    validate_settings,
)
from omphjc.tools.pythia.program import DELPHES_PYTHIA8
from omphjc.tools.pythia.shower_statistics import ShowerStatistics

# The copy of the generated events that DelphesPythia8 reads, in the directory
# of the task. The program also opens the file as text to fill its EventLHEF and
# WeightLHEF branches (readers/DelphesPythia8.cpp in Delphes 3.5.1, lines
# 334-347), so the copy is uncompressed. It exists only while the program runs.
_EVENTS_COPY = "events.lhe"
_MATCHING_VETO = "JetMatching:merge"

# What DelphesPythia8 prints when it gives up after Main:timesAllowErrors failed
# events.
_ABORTED = "Event generation aborted prematurely"


def _read_settings(value: Any, place: str) -> dict[str, Scalar]:
    """Validate the ordinary settings before a generation has been selected."""
    settings: dict[str, Scalar] = convert(value, dict[str, Scalar], place)
    validate_settings(settings, place)
    return settings


class _ShowerSettings(Replace[str, Scalar]):
    """The ordinary selection and the defaults reserved for matched events.

    A task copy carries both layers together. A new dictionary starts a new
    selection, and a user-supplied Replace skips both catalogue layers.
    """

    def __init__(
        self, values: Mapping[str, Scalar], matching: Mapping[str, Scalar]
    ) -> None:
        super().__init__(values)
        self.matching = matching

    def for_madgraph(
        self,
        run_card: Mapping[str, object],
        jet_count: int | None,
        *,
        process: str,
        place: str,
    ) -> tuple[dict[str, Scalar], bool]:
        """Return the selected settings and whether MadGraph requested MLM.

        The generation determines which defaults apply, even when the
        caller turns off Pythia's veto.
        """
        if not is_mlm_matched(run_card, place=place):
            if read_flag(self, _MATCHING_VETO):
                raise ValueError(
                    f"`{place}` did not request MLM matching. Disable the veto "
                    "with --set JetMatching:merge=off or choose a matched generation."
                )
            return dict(self), False

        defaults_place = key_path("processes", process) + ".pythia.matching_defaults"
        validate_setting_names(self.matching, defaults_place)
        # Pythia ignores case, so a given setting replaces a default in any spelling.
        given = {name.lower() for name in self}
        defaults = {
            name: value
            for name, value in self.matching.items()
            if name.lower() not in given
        }
        selected = {**defaults, **self}
        validate_settings(selected, defaults_place)
        if read_flag(selected, _MATCHING_VETO) is None:
            raise ValueError(
                f"Process {process!r} needs JetMatching:merge in its Pythia settings. "
                f"Set it in {defaults_place}, settings or with --set."
            )
        derived = derive_mlm_settings(
            run_card, jet_count, supplied=selected, place=place
        )
        return {**derived, **selected}, True


@TASK_REGISTRY.register
class PythiaShower(ShowerTask):
    """The task that showers the generated events of a job with Pythia 8.

    It runs ``DelphesPythia8`` in its directory, ``shower-pythia/``, on the
    LHE file of the generation of its job
    (:class:`~omphjc.tasks.families.ShowerTask`), with the seed of the job.
    It reads every event of that file, as many as its header gives.
    ``DelphesPythia8`` reads an uncompressed copy, which the run deletes when
    the program ends.

    ``DelphesPythia8`` runs Pythia 8 and Delphes in one program. The task
    gives it a Delphes card whose only module is the TreeWriter
    (:func:`omphjc.tools.delphes.card.particles_card_text`), so the program
    writes the generator record of each event and simulates no detector.
    :class:`~omphjc.tasks.delphes_simulation.DelphesSimulation` simulates it
    afterwards. A matched sample must specify Pythia's MLM matching veto
    (``JetMatching:merge``). Setting it to ``False`` disables the veto with
    a :class:`~omphjc.tools.pythia.cmnd.MatchingWarning`. A generation
    without MLM matching cannot use the veto.

    Its parameters are the resolved Pythia settings and the job seed. A new
    task applies the caller's changes to the catalogue settings by key.
    Preparation takes the run card and matched jet count from the record
    of the generation that supplied the events. A restored task keeps
    explicit choices and derives inherited values again at preparation.
    The task can reuse a shower only if the events and the resulting
    settings still agree.

    Its events are the ROOT file, recorded with the fingerprint of its
    content (:class:`omphjc.events.delphes_root.DelphesROOTFile`).

    Its cards are the Pythia command file and the Delphes card that writes
    the generator record, both as the run used them.

    Its metadata holds:

    - the number of events in the ROOT file;
    - the Pythia version;
    - the number of events read;
    - the fraction of events kept by matching, when the veto is on.

    Parameters
    ----------
    pythia_settings : Mapping[str, Scalar], optional
        A mapping updates the sample's ``pythia.settings`` by name. Spell a
        name as the sample does, since two spellings of one name are an
        error. When the bound generation requests matching, ``prepare()``
        adds the matching defaults under this mapping. Use
        :class:`~omphjc.schema.Replace` to skip both catalogue layers.

    Raises
    ------
    ValueError
        If a setting is invalid, a name has two spellings or
        ``JetMatching:setMad`` is turned on. Preparation also checks
        ``JetMatching:merge``. The run sets the input file, event count and
        random seed, so these controls cannot be supplied in
        `pythia_settings`.

    Notes
    -----
    See :class:`~omphjc.jobs.task.Task` for the other arguments. To select
    the ``DelphesPythia8`` executable, set ``program_paths["pythia"]``.
    """

    tool: ClassVar[str] = "pythia"
    software: ClassVar[Mapping[str, SoftwareDependency]] = {"pythia": DELPHES_PYTHIA8}

    pythia_settings: Mapping[str, Scalar] = field(
        default_factory=lambda task: task.job.spec.pythia.settings,
        converter=_read_settings,
        merge=True,
    )
    _matching_defaults: Mapping[str, Scalar] = field(init=False, repr=False)
    _resolved: dict[str, Scalar] | None = field(
        init=False, default=None, repr=False, compare=False
    )
    _matched: bool = field(init=False, default=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        request = self.pythia_settings
        if isinstance(request, _ShowerSettings):
            matching: Mapping[str, Scalar] = request.matching
        elif isinstance(request, Replace):
            matching = {}
        else:
            matching = self.job.spec.pythia.matching_defaults
        object.__setattr__(self, "_matching_defaults", dict(matching))
        super().__post_init__()

    def _default_place(self, name: str) -> str:
        if name == "pythia_settings":
            return key_path("processes", self.job.identity.process) + ".pythia.settings"
        return super()._default_place(name)

    def _validate_updates(self, name: str, updates: Mapping[Any, Any]) -> None:
        if name == "pythia_settings":
            _read_settings(updates, name)

    def validate(self) -> None:
        """Keep both layers together when a caller copies a task."""
        super().validate()
        selected = _ShowerSettings(self.pythia_settings, self._matching_defaults)
        object.__setattr__(self, "pythia_settings", selected)

    @property
    def run_options(self) -> dict[str, Any]:
        """The run options, with the matching defaults and the inherited keys.

        Raises
        ------
        RuntimeError
            If the task has not successfully prepared its current inputs.
        """
        inherited = sorted(
            self.resolved_pythia_settings.keys() - self.pythia_settings.keys()
        )
        return {
            **super().run_options,
            "matching_defaults": dict(self._matching_defaults),
            "inherited_settings": inherited,
        }

    @classmethod
    def _recorded_fields(cls, record: TaskRecord) -> dict[str, Any]:
        """Restore the ordinary selection without freezing the last generation's cuts."""
        options = dict(record.run_options)
        cls._validate_recorded_keys(
            "run_options", ["matching_defaults", "inherited_settings"], options
        )
        matching = convert(
            options.pop("matching_defaults"),
            Mapping[str, Scalar],
            "run_options.matching_defaults",
        )
        inherited = convert(
            options.pop("inherited_settings"),
            list[str],
            "run_options.inherited_settings",
        )
        values = super()._recorded_fields(replace(record, run_options=options))
        ordinary = values["pythia_settings"]
        for key in inherited:
            if key not in ordinary or (
                key not in matching and key not in DERIVED_MATCHING_SETTINGS
            ):
                raise ValueError(
                    f"`run_options.inherited_settings` cannot inherit {key!r}"
                )
            del ordinary[key]
        values["pythia_settings"] = _ShowerSettings(ordinary, matching)
        return values

    @staticmethod
    def preview(
        spec: ProcessSpec,
        *,
        lhe_path: Path,
        n_events: int,
        seed: int | None,
        settings: Mapping[str, Scalar] | None = None,
    ) -> PythiaCmnd:
        """Preview a command file from the catalogue without preparing a job.

        Parameters
        ----------
        spec : ProcessSpec
            The sample supplies the defaults. The preview estimates the jet
            limit from the process lines. A run uses the supplying generation.
        lhe_path : Path
            Name of the uncompressed event file in the command file.
        n_events : int
            Maximum number of events to shower.
        seed : int or None
            Random seed. With `None`, Pythia takes the seed from the clock.
        settings : mapping, optional
            Update the settings by name, spelled as in the catalogue. A
            `Replace` skips both layers of catalogue defaults.

        Returns
        -------
        PythiaCmnd
            The selected settings with the run controls added.

        Raises
        ------
        ValueError
            If a setting or control is invalid, or a matched sample lacks
            a veto choice or the information needed to derive a setting.
        """
        if isinstance(settings, Replace):
            selected = _read_settings(settings, "settings")
            matching: Mapping[str, Scalar] = {}
        else:
            pythia = spec.pythia
            place = f"{spec.catalogue_key}.pythia.settings"
            validate_setting_names(pythia.settings, place)
            given = _read_settings(settings, "settings") if settings is not None else {}
            selected = {**pythia.settings, **given}
            validate_settings(selected, place)
            matching = pythia.matching_defaults
        config = spec.madgraph
        if config is not None:
            selected, _ = _ShowerSettings(selected, matching).for_madgraph(
                config.run_card,
                config.process.jet_count,
                process=spec.name,
                place=f"{spec.catalogue_key}.madgraph.run_card",
            )
        return PythiaCmnd.from_settings(
            selected, lhe_path=lhe_path, n_events=n_events, seed=seed
        )

    def _prepare_inputs(self, records: JobRecords) -> dict[str, TaskFile]:
        """Resolve matching from the generation that supplied the events."""
        object.__setattr__(self, "_resolved", None)
        object.__setattr__(self, "_matched", False)
        inputs = super()._prepare_inputs(records)
        name = inputs[EVENTS_INPUT].task
        assert name is not None
        source = records.task(name)
        if isinstance(source, MadGraphGeneration):
            assert isinstance(self.pythia_settings, _ShowerSettings)
            selected, matched = self.pythia_settings.for_madgraph(
                source.run_card,
                records[name].metadata.get("max_n_matched_jets"),
                process=self.job.identity.process,
                place=f"{source.name}.run_card",
            )
        else:
            selected, matched = dict(self.pythia_settings), False
        object.__setattr__(self, "_matched", matched)
        object.__setattr__(self, "_resolved", selected)
        return inputs

    @property
    def resolved_pythia_settings(self) -> dict[str, Scalar]:
        """The complete settings for the prepared input, before run controls.

        Raises
        ------
        RuntimeError
            If preparation has not succeeded, including after a failed retry.
        """
        if self._resolved is None:
            raise RuntimeError(
                "Call prepare() before reading resolved Pythia settings."
            )
        return dict(self._resolved)

    def produces(self) -> dict[str, TaskFile]:
        """Return the ROOT file of the showered events and the two cards of the run."""
        outputs = {EVENTS_OUTPUT: self._output(DelphesROOTFile, "particles.root")}
        for card in (PythiaCmnd, ParticlesCard):
            outputs[card.card_name] = self._output(card, card.file_name)
        return outputs

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The two cards, the showered events and the copy of the generated events."""
        return (_EVENTS_COPY, *self._output_artifacts())

    @property
    def parameters(self) -> dict[str, Any]:
        """The complete Pythia settings for the prepared events and the seed.

        Raises
        ------
        RuntimeError
            If the task has not successfully prepared its current inputs.
        """
        return {
            **super().parameters,
            "pythia_settings": self.resolved_pythia_settings,
            "seed": self.job.seed,
        }

    def validate_run(self) -> None:
        """Refuse generated events that give the shower nothing to read.

        Raises
        ------
        ValueError
            If the header of the generated events cannot be read, or gives no
            events.
        MissingFileError, UnreadableFileError
            If the file of the generated events can no longer be read.
        """
        self._command_file()

    def warn_before_run(self) -> None:
        """Warn when a matched generation will be showered without its veto."""
        if self._matched and not read_flag(
            self.resolved_pythia_settings, _MATCHING_VETO
        ):
            warnings.warn(
                f"{self.name} disables the matching veto (JetMatching:merge) "
                f"for events from {self.inputs[EVENTS_INPUT].task} generated with ickkw = 1.",
                MatchingWarning,
                stacklevel=4,
            )

    def execute(self, programs: ProgramSession) -> None:
        """Write the inputs of ``DelphesPythia8`` and run it.

        The run writes the command file and the Delphes card in the directory,
        and an uncompressed copy of the generated events, which it deletes when
        ``DelphesPythia8`` ends, whether the program succeeded or not, or when
        the copy fails.

        Raises
        ------
        ProgramError
            If ``DelphesPythia8`` exits with an error, gives up after too many
            failed events, is still running at the time limit or prints no
            event statistics.
        InvalidFileError
            If the gzip data of the generated events is not valid.
        """
        command_file = self._command_file()
        outputs = self.outputs
        outputs[PythiaCmnd.card_name].path.write_text(
            command_file.to_text(title=self.job.identity.process), encoding="utf-8"
        )
        outputs[ParticlesCard.card_name].path.write_text(
            particles_card_text(), encoding="utf-8"
        )
        copy_path = inside(self.task_dir, _EVENTS_COPY)
        try:
            _copy_decompressed(self.inputs[EVENTS_INPUT].path, copy_path)
            # DelphesPythia8 takes the card, the command file and the output file,
            # in this order (readers/DelphesPythia8.cpp in Delphes 3.5.1,
            # https://github.com/delphes/delphes/blob/3.5.1/readers/DelphesPythia8.cpp).
            # It runs in the directory of the task, which holds all three.
            programs.run(
                [
                    programs.program_paths["pythia"],
                    *(
                        outputs[name].path.relative_to(self.task_dir)
                        for name in (
                            ParticlesCard.card_name,
                            PythiaCmnd.card_name,
                            EVENTS_OUTPUT,
                        )
                    ),
                ],
                failure_message="DelphesPythia8 failed",
            )
        finally:
            remove_inside(self.task_dir, [copy_path])
        # DelphesPythia8 exits with status 0 also when it gives up after
        # Main:timesAllowErrors failed events, so a run is judged by its log.
        log_text = read_log(programs.log_path)
        if _ABORTED in log_text:
            raise programs.make_error(
                "DelphesPythia8 gave up after too many failed events "
                "(Main:timesAllowErrors)"
            )
        try:
            ShowerStatistics.from_log(log_text)
        except ValueError as error:
            raise programs.make_error(
                f"DelphesPythia8 did not finish: {error}"
            ) from None

    def metadata(self) -> dict[str, Any]:
        """Return the event count of the ROOT file and what the log gives of the run.

        The log gives the Pythia version, the number of events read and the
        number accepted, from which a shower with the veto on has its efficiency.
        """
        events = DelphesROOTFile.read(self.outputs[EVENTS_OUTPUT].path)
        log_text = read_log(self.latest_log)
        statistics = ShowerStatistics.from_log(log_text)
        metadata: dict[str, Any] = {
            "n_events": events.n_events,
            "pythia_version": statistics.pythia_version,
            "events_read": statistics.events_read,
        }
        veto = read_flag(self.resolved_pythia_settings, _MATCHING_VETO)
        if veto and statistics.events_read > 0:
            metadata["matching_efficiency"] = (
                statistics.events_accepted / statistics.events_read
            )
        return metadata

    def _command_file(self) -> PythiaCmnd:
        """Return the command file of the run, for every event that the task reads.

        The number of events is the one that the header of the generated events
        gives (:class:`~omphjc.tools.madgraph.banner.Banner`).

        Raises
        ------
        ValueError
            If the header of the generated events cannot be read, or gives no
            events. The message names the task that the events were read from.
        MissingFileError, UnreadableFileError
            If the file of the generated events can no longer be read.
        """
        events = self.inputs[EVENTS_INPUT]
        remedy = f'run the task "{events.task}" with --force to make the events again'
        try:
            n_events = Banner.read(events.path).n_events
        except InvalidFileError as error:
            raise ValueError(
                f"{self.name} cannot read the number of events ({error}); {remedy}"
            ) from None
        if n_events == 0:
            raise ValueError(
                f"{self.name} has no events to shower: the header of {events.path} "
                f"gives none; {remedy}"
            )
        return PythiaCmnd.from_settings(
            self.resolved_pythia_settings,
            lhe_path=Path(_EVENTS_COPY),
            n_events=n_events,
            seed=self.job.seed,
        )


def _copy_decompressed(source: Path, target: Path) -> None:
    """Copy `source` to `target`, decompressing it when its name ends in ``.gz``.

    Raises
    ------
    InvalidFileError
        If the gzip data of `source` is not valid.
    """
    with open_decompressed_file(source) as reader, target.open("wb") as writer:
        shutil.copyfileobj(reader, writer)
