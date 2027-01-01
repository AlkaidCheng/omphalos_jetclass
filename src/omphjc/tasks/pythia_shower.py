"""The shower of the generated events with Pythia 8, through ``DelphesPythia8``."""

import shutil
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from omphjc.adapters.madgraph_pythia import derive_mlm_settings
from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.exceptions import InvalidFileError
from omphjc.file_access import open_decompressed_file
from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.processes import ProcessSpec
from omphjc.programs import ProgramSession, read_log
from omphjc.safe_paths import inside, remove_inside
from omphjc.schema import Scalar, convert, field, is_complete, key_path
from omphjc.software import SoftwareDependency
from omphjc.tasks.families import ShowerTask
from omphjc.tasks.madgraph_generation import MadGraphGeneration
from omphjc.tools.delphes.card import ParticlesCard, particles_card_text
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.config import is_mlm_matched
from omphjc.tools.pythia.cmnd import (
    MATCHING_SWITCH,
    MatchingWarning,
    PythiaCmnd,
    matching_setting_names,
    read_flag,
    validate_matching_settings,
    validate_setting_names,
    validate_settings,
)
from omphjc.tools.pythia.config import PythiaConfig
from omphjc.tools.pythia.program import DELPHES_PYTHIA8
from omphjc.tools.pythia.shower_statistics import ShowerStatistics

# The copy of the generated events that DelphesPythia8 reads, in the directory
# of the task. The program also opens the file as text to fill its EventLHEF and
# WeightLHEF branches (readers/DelphesPythia8.cpp in Delphes 3.5.1, lines
# 334-347), so the copy is uncompressed. It exists only while the program runs.
_EVENTS_COPY = "events.lhe"

# With this flag off, Pythia leaves the jet veto of the matching to the program
# that runs it: https://pythia.org/latest-manual/JetMatching.html
_JET_VETO = "JetMatching:doVeto"

# What DelphesPythia8 prints when it gives up after Main:timesAllowErrors failed
# events.
_ABORTED = "Event generation aborted prematurely"


def _read_settings(value: Any, place: str) -> dict[str, Scalar]:
    """Return the Pythia settings `value`, each one that a caller may set."""
    settings: dict[str, Scalar] = convert(value, dict[str, Scalar], place)
    validate_settings(settings, place)
    return settings


def _matching_settings(
    settings: Mapping[str, Scalar],
    config: PythiaConfig,
    run_card: Mapping[str, object],
    jet_count: int | None,
    *,
    entry: str,
    place: str,
) -> dict[str, Scalar]:
    """Return the settings that a shower lacks to match the MadGraph events it reads.

    Events generated without MLM matching need none. For matched events they
    are the matching defaults of the catalogue and the values that MadGraph's
    run card gives, without those that `settings` holds in any spelling.
    Settings that contradict the generation are refused.

    Parameters
    ----------
    settings : Mapping[str, Scalar]
        The Pythia settings that were given.
    config : PythiaConfig
        The Pythia block of the process in the catalogue.
    run_card : Mapping[str, object]
        The run-card settings of the generation.
    jet_count : int or None
        The largest number of matched jets.
    entry : str
        The key path of the process's entry in the catalogue, for error
        messages. It is empty when they name keys relative to the entry.
    place : str
        The key path of the run card, for error messages.

    Raises
    ------
    ValueError
        If `settings` turns the matching on or gives a setting of it for
        events generated without matching. If the matching is off or not set
        for matched events, or a value cannot be derived.
    """
    if not is_mlm_matched(run_card, place=place):
        names = matching_setting_names(settings)
        remedy = "Choose a matched generation, or leave these settings out."
        if read_flag(settings, MATCHING_SWITCH):
            names.insert(0, MATCHING_SWITCH)
            remedy += f" --set {MATCHING_SWITCH}=off turns the matching off."
        if names:
            raise ValueError(
                f"`{place}` did not request MLM matching, so the shower cannot use "
                f"{', '.join(names)}. {remedy} If the catalogue gives them, move "
                "them from `pythia.settings` to `pythia.matching_defaults`, in "
                "`common` or in the process's entry."
            )
        return {}
    defaults_place = key_path(key_path(entry, "pythia"), "matching_defaults")
    validate_setting_names(config.matching_defaults, defaults_place)
    # Pythia ignores case, so a given setting replaces a default in any spelling.
    given = {name.lower() for name in settings}
    defaults = {
        name: value
        for name, value in config.matching_defaults.items()
        if name.lower() not in given
    }
    selected = {**defaults, **settings}
    validate_settings(selected, defaults_place)
    is_on = read_flag(selected, MATCHING_SWITCH)
    if is_on is None:
        raise ValueError(
            f"`{place}` requested MLM matching, so the shower needs "
            f"{MATCHING_SWITCH}. Set it in `{defaults_place}`, or with "
            f"--set {MATCHING_SWITCH}=on."
        )
    if not is_on:
        raise ValueError(
            f"`{place}` requested MLM matching, so the shower cannot turn "
            f"{MATCHING_SWITCH} off: jets from MadGraph and from Pythia would be "
            f"counted twice. Turn it on with --set {MATCHING_SWITCH}=on, or choose "
            "a generation without matching."
        )
    derived = derive_mlm_settings(run_card, jet_count, supplied=selected, place=place)
    return {**derived, **defaults}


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
    afterwards.

    The matching settings (``JetMatching:``) must agree with each other and
    with the generation of the events:

    - Events generated with MLM matching need ``JetMatching:merge`` on.
    - Events generated without it take no matching settings.
    - For events of another generator than MadGraph, a matching setting needs
      ``JetMatching:merge`` on.

    With ``JetMatching:doVeto`` off, Pythia keeps events that the matching
    would drop, and the run gives a
    :class:`~omphjc.tools.pythia.cmnd.MatchingWarning`.

    Its parameters are the Pythia settings and the seed of the job. For
    matched events, :meth:`prepare` adds the matching settings that were not
    given: the catalogue's ``pythia.matching_defaults``, and the values that
    follow from the run card and the number of matched jets of the generation
    that made the events. :attr:`settings` therefore holds:

    - the given settings, in a new task and after a :meth:`prepare` that failed;
    - the settings that Pythia gets, after :meth:`prepare`;
    - the settings that the last run gave Pythia, in a task made from its record.

    ``shower.settings.derived`` holds the settings that were added, and
    ``shower.settings.given`` the others. Each :meth:`prepare` works the
    derived ones out again, so they follow the generation. To change a
    prepared shower and keep them derived, use ``|``::

        tuned = replace(shower, settings=shower.settings | {"Tune:pp": 5})

    Its events are the ROOT file, recorded with the fingerprint of its
    content (:class:`omphjc.events.delphes_root.DelphesROOTFile`).

    Its cards are the Pythia command file and the Delphes card that writes
    the generator record, both as the run used them.

    Its metadata holds:

    - the number of events in the ROOT file;
    - the Pythia version;
    - the number of events read;
    - the fraction of events kept by the matching, when it is on.

    Parameters
    ----------
    settings : Mapping[str, Scalar], optional
        Pythia settings, which change those of the catalogue
        (``pythia.settings``) by name. Spell a name as the catalogue does,
        since two spellings of one name are an error. A
        :class:`~omphjc.schema.Replace` leaves the catalogue's out. The
        matching settings are added to either for matched events.

    Raises
    ------
    ValueError
        If a setting is invalid, a name has two spellings or
        ``JetMatching:setMad`` is turned on. :meth:`prepare` also refuses
        matching settings that contradict each other or the generation. The
        run sets the input file, event count and random seed, so these
        controls cannot be supplied in `settings`.

    Notes
    -----
    See :class:`~omphjc.jobs.task.Task` for the other arguments. To select
    the ``DelphesPythia8`` executable, set ``program_paths["pythia"]``.
    """

    tool: ClassVar[str] = "pythia"
    software: ClassVar[Mapping[str, SoftwareDependency]] = {"pythia": DELPHES_PYTHIA8}

    settings: Mapping[str, Scalar] = field(
        default_factory=lambda task: task.job.spec.pythia.settings,
        converter=_read_settings,
        merge=True,
    )

    def _default_place(self, name: str) -> str:
        if name == "settings":
            return key_path("processes", self.job.identity.process) + ".pythia.settings"
        return super()._default_place(name)

    def _validate_updates(self, name: str, updates: Mapping[Any, Any]) -> None:
        if name == "settings":
            _read_settings(updates, name)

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
            `Replace` leaves the catalogue's ``pythia.settings`` out. A
            matched sample still adds the matching settings that are missing.

        Returns
        -------
        PythiaCmnd
            The selected settings with the run controls added.

        Raises
        ------
        ValueError
            If a setting or control is invalid, if the matching settings
            contradict each other or the generation, or if a matched sample
            lacks the information needed to derive a setting.
        """
        config = spec.madgraph
        selected = PythiaShower._catalogue_settings(
            spec,
            settings,
            entry=spec.catalogue_key,
            jet_count=None if config is None else config.process.jet_count,
        )
        return PythiaCmnd.from_settings(
            selected, lhe_path=lhe_path, n_events=n_events, seed=seed
        )

    @classmethod
    def validate_process(cls, spec: ProcessSpec) -> None:
        # Only the generation knows the number of jets, and no rule depends on it.
        cls._catalogue_settings(spec, None, entry="", jet_count=0)

    @classmethod
    def _catalogue_settings(
        cls,
        spec: ProcessSpec,
        settings: Mapping[str, Scalar] | None,
        *,
        entry: str,
        jet_count: int | None,
    ) -> Mapping[str, Scalar]:
        """Return the complete settings of a shower, as the catalogue alone gives them.

        `settings` updates those of the catalogue, and a `Replace` leaves the
        catalogue's ``pythia.settings`` out. `entry` is the key path of the
        process's entry for error messages, empty when they name keys relative
        to it. `jet_count` is the largest number of matched jets.

        Raises
        ------
        ValueError
            If a setting is invalid, or if a shower of `spec` would refuse the
            settings.
        """
        selected: Mapping[str, Scalar]
        if is_complete(settings):
            selected = _read_settings(settings, "settings")
        else:
            defaults = spec.pythia.settings
            place = key_path(key_path(entry, "pythia"), "settings")
            validate_setting_names(defaults, place)
            given = _read_settings(settings or {}, "settings")
            selected = {**defaults, **given}
            validate_settings(selected, place)
        if spec.madgraph is None:
            validate_matching_settings(selected)
            return selected
        matching = _matching_settings(
            selected,
            spec.pythia,
            spec.madgraph.run_card,
            jet_count,
            entry=entry,
            place=key_path(key_path(entry, "madgraph"), "run_card"),
        )
        return cls.with_derived("settings", selected, matching, "settings")

    def derive_parameters(self) -> Mapping[str, Mapping[str, Scalar]]:
        """Return the matching settings that the generation of the events needs.

        They are the catalogue's ``pythia.matching_defaults`` and the values
        that follow from the run card and the number of matched jets of the
        generation. Events that were generated without MLM matching, or by
        another generator than MadGraph, need none.

        Raises
        ------
        ValueError
            If the matching settings contradict each other or the generation,
            or a value cannot be derived.
        """
        source = self.input_sources[EVENTS_INPUT]
        if not isinstance(source.task, MadGraphGeneration):
            validate_matching_settings(self.settings)
            return {}
        matching = _matching_settings(
            self.settings,
            self.job.spec.pythia,
            source.task.run_card,
            source.record.metadata.get("max_n_matched_jets"),
            entry=self.job.spec.catalogue_key,
            place=f"{source.task.name}.run_card",
        )
        return {"settings": matching}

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
        """The settings that Pythia gets for the prepared events, and the seed.

        Raises
        ------
        RuntimeError
            If :meth:`prepare` has not been called, or its last call was
            refused.
        """
        return {**super().parameters, "seed": self.job.seed}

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
        """Warn when the matching will run without Pythia's jet veto."""
        if (
            read_flag(self.settings, MATCHING_SWITCH)
            and read_flag(self.settings, _JET_VETO) is False
        ):
            warnings.warn(
                f"{self.name} turns Pythia's jet veto off ({_JET_VETO}), and omphjc "
                "applies none of its own. The output keeps events that the "
                "matching would drop.",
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
        number accepted, which give the efficiency of the matching when it is on.
        """
        events = DelphesROOTFile.read(self.outputs[EVENTS_OUTPUT].path)
        log_text = read_log(self.latest_log)
        statistics = ShowerStatistics.from_log(log_text)
        metadata: dict[str, Any] = {
            "n_events": events.n_events,
            "pythia_version": statistics.pythia_version,
            "events_read": statistics.events_read,
        }
        is_matched = read_flag(self.settings, MATCHING_SWITCH)
        if is_matched and statistics.events_read > 0:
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
            self.settings,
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
