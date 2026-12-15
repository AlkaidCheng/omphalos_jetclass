"""The shower of the generated events with Pythia 8, through ``DelphesPythia8``."""

import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.exceptions import InvalidFileError
from omphjc.file_access import open_decompressed_file
from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.programs import ProgramSession, read_log
from omphjc.safe_paths import inside, remove_inside
from omphjc.schema import Scalar, field
from omphjc.software import SoftwareDependency
from omphjc.tasks.families import ShowerTask
from omphjc.tools.delphes.card import ParticlesCard, particles_card_text
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.pythia import ShowerStatistics
from omphjc.tools.pythia.cmnd import (
    PythiaCmnd,
    matching_veto,
    process_settings,
    validate_settings,
)
from omphjc.tools.pythia.program import DELPHES_PYTHIA8

# The copy of the generated events that DelphesPythia8 reads, in the directory
# of the task. The program also opens the file as text to fill its EventLHEF and
# WeightLHEF branches (readers/DelphesPythia8.cpp in Delphes 3.5.1, lines
# 334-347), so the copy is uncompressed. It exists only while the program runs.
_EVENTS_COPY = "events.lhe"

# What DelphesPythia8 prints when it gives up after Main:timesAllowErrors failed
# events.
_ABORTED = "Event generation aborted prematurely"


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
    (``JetMatching:merge``). Set it to ``False`` to disable the veto.

    Its parameters are the seed and the Pythia overrides. Its record also
    holds the fingerprint of the event file it reads, so a sample that is
    generated again with the same events keeps its shower.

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
    overrides : Mapping[str, Scalar], optional
        The Pythia settings applied over those of the catalogue.

    The other arguments are those of :class:`~omphjc.jobs.task.Task`. Its one
    program is Delphes's ``DelphesPythia8``, named ``"pythia"`` in
    `program_paths`.
    """

    tool: ClassVar[str] = "pythia"
    software: ClassVar[Mapping[str, SoftwareDependency]] = {"pythia": DELPHES_PYTHIA8}

    overrides: Mapping[str, Scalar] = field(default_factory=dict)

    @property
    def pythia_settings(self) -> Mapping[str, Scalar]:
        """The Pythia settings after applying the requested changes."""
        return process_settings(self.job.spec, self.overrides)

    def validate(self) -> None:
        """Check the selected settings and require a veto choice for a matched sample."""
        super().validate()
        settings = self.pythia_settings
        validate_settings(settings, self.job.spec.catalogue_key)
        matching_veto(self.job.spec, settings)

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
        """The Pythia overrides and the seed of the job."""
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
            command_file.to_text(title=self.job.spec.name), encoding="utf-8"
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
        veto = matching_veto(self.job.spec, self.pythia_settings)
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
        return PythiaCmnd.from_spec(
            self.job.spec,
            settings=self.pythia_settings,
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
