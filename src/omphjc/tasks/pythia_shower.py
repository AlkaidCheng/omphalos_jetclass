"""The shower of the generated events with Pythia 8, through ``DelphesPythia8``."""

import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.exceptions import InvalidFileError
from omphjc.file_access import PathProblem, PathStatus, open_decompressed_file
from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.programs import Program, ProgramSession
from omphjc.safe_paths import inside, remove_inside
from omphjc.schema import Scalar
from omphjc.tasks.families import GenerationTask, ShowerTask
from omphjc.tools.delphes.card import ParticlesCard, particles_card_text
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.pythia import ShowerStatistics
from omphjc.tools.pythia.cmnd import PythiaCmnd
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
@dataclass(frozen=True, kw_only=True)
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
    afterwards. For a matched process, the command file turns on Pythia's MLM
    matching veto (``JetMatching:merge``).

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
    - the fraction of events kept by matching, for a matched process.

    Parameters
    ----------
    overrides : Mapping[str, Scalar], optional
        Pythia settings applied over those of the catalogue.

    The other settings are those of :class:`~omphjc.jobs.task.Task`.
    `program_path` is Delphes's ``DelphesPythia8``.
    """

    tool: ClassVar[str] = "pythia"
    program: ClassVar[Program] = DELPHES_PYTHIA8

    overrides: Mapping[str, Scalar] = field(default_factory=dict)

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

    def parameters(self) -> dict[str, Any]:
        """Return the seed of the job and the Pythia overrides."""
        return {"seed": self.job.seed, "overrides": dict(self.overrides)}

    def validate(self) -> None:
        """Refuse generated events that give the shower nothing to read.

        The refusals of :meth:`Task.validate <omphjc.jobs.task.Task.validate>`
        come first.

        Raises
        ------
        ValueError
            If the header of the generated events cannot be read, or gives no
            events.
        MissingFileError, UnreadableFileError
            If the file of the generated events can no longer be read.
        """
        super().validate()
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
            failed events, is still running at the time limit, writes no
            output or prints no event statistics.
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
                    self.find_program(),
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
        log_text = programs.log_path.read_text(encoding="utf-8", errors="replace")
        if _ABORTED in log_text:
            raise programs.make_error(
                "DelphesPythia8 gave up after too many failed events "
                "(Main:timesAllowErrors)"
            )
        events_path = outputs[EVENTS_OUTPUT].path
        # Anything else at the path is refused when the output is read.
        if PathStatus.observe(events_path).problem is PathProblem.MISSING:
            raise programs.make_error(
                f"DelphesPythia8 wrote no output file {events_path}"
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
        number accepted, from which a matched process has its efficiency.
        """
        events = DelphesROOTFile.read(self.outputs[EVENTS_OUTPUT].path)
        log_text = self.latest_log.read_text(encoding="utf-8", errors="replace")
        statistics = ShowerStatistics.from_log(log_text)
        metadata: dict[str, Any] = {
            "n_events": events.n_events,
            "pythia_version": statistics.pythia_version,
            "events_read": statistics.events_read,
        }
        if self.job.spec.matching and statistics.events_read > 0:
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
            events. The message names the command that makes them again.
        MissingFileError, UnreadableFileError
            If the file of the generated events can no longer be read.
        """
        events_path = self.inputs[EVENTS_INPUT].path
        remedy = (
            f"run omphjc {GenerationTask.stage.name} with --force to make the "
            "events again"
        )
        try:
            n_events = Banner.read(events_path).n_events
        except InvalidFileError as error:
            raise ValueError(
                f"{self.name} cannot read the number of events ({error}); {remedy}"
            ) from None
        if n_events == 0:
            raise ValueError(
                f"{self.name} has no events to shower: the header of {events_path} "
                f"gives none; {remedy}"
            )
        return PythiaCmnd.from_process(
            self.job.spec,
            lhe_path=Path(_EVENTS_COPY),
            n_events=n_events,
            seed=self.job.seed,
            overrides=self.overrides,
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
