"""The detector simulation with Delphes, through ``DelphesROOT``."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.config_paths import delphes_reference_card_path
from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.file_access import PathProblem, PathStatus
from omphjc.formats.text_file import TextFile
from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_input import PathInput, TaskInput
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.programs import Program, ProgramSession
from omphjc.tasks.families import SimulationTask
from omphjc.tools.delphes.card import DetectorCard, with_random_seed
from omphjc.tools.delphes.program import DELPHES_ROOT

DETECTOR_CARD_INPUT = "detector_card"
"""The name of the input that holds the detector card a simulation reads."""

SEEDED_CARD_OUTPUT = "seeded_delphes_card"
"""The name of the output that holds the detector card Delphes ran, with the seed."""


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class DelphesSimulation(SimulationTask):
    """The task that simulates the detector on the showered events with Delphes.

    It runs ``DelphesROOT`` in its directory, ``simulate-delphes/``, on the
    event file of the shower of its job
    (:class:`~omphjc.tasks.families.SimulationTask`), with the seed of the
    job.

    It reads two inputs: the event file of the shower, and the detector card
    (:data:`DETECTOR_CARD_INPUT`), a file given by its path. The card is the
    one that `input_paths` names, or else the card of the process, or the
    official JetClass card when the catalogue names none. Its record holds the
    fingerprint of each, so a shower that is repeated with the same events
    keeps its simulation, and so does a card whose comments or layout
    changed. Its one parameter is the seed.

    Its events are the ROOT file Delphes wrote, recorded with the
    fingerprint of its content
    (:class:`omphjc.events.delphes_root.DelphesROOTFile`). ``DelphesROOT``
    copies the ``Event`` branch of its input into them, but not the ``Weight``
    branch. Its one card is the detector card as Delphes ran it, with the seed
    (:data:`SEEDED_CARD_OUTPUT`). Its metadata holds the number of events, the
    entries of the tree of the ROOT file.

    Its settings are those of :class:`~omphjc.jobs.task.Task`.
    `program_path` is Delphes's ``DelphesROOT``.
    """

    tool: ClassVar[str] = "delphes"
    program: ClassVar[Program] = DELPHES_ROOT
    requires: ClassVar[Mapping[str, TaskInput]] = {
        **SimulationTask.requires,
        DETECTOR_CARD_INPUT: PathInput(format=DetectorCard),
    }

    def produces(self) -> dict[str, TaskFile]:
        """Return the ROOT file of the simulated events and the detector card as run."""
        return {
            EVENTS_OUTPUT: self._output(DelphesROOTFile, "delphes.root"),
            SEEDED_CARD_OUTPUT: self._output(DetectorCard, DetectorCard.file_name),
        }

    def default_input_paths(self) -> dict[str, Path]:
        """Return the detector card of the process.

        It is the official JetClass card when the catalogue names none.

        Raises
        ------
        FileNotFoundError
            If the card that the catalogue names does not exist.
        """
        spec = self.job.spec
        if spec.delphes_card is None:
            return {DETECTOR_CARD_INPUT: delphes_reference_card_path()}
        return {DETECTOR_CARD_INPUT: spec.resolved_path("delphes_card")}

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The detector card with the seed and the simulated events."""
        return self._output_artifacts()

    def parameters(self) -> dict[str, Any]:
        """Return the seed of the job."""
        return {"seed": self.job.seed}

    def execute(self, programs: ProgramSession) -> None:
        """Write the detector card with the seed of the job, and run ``DelphesROOT``.

        ``DelphesROOT`` reads the events where they are, and writes the
        simulated events in the directory of the task.

        Raises
        ------
        ProgramError
            If ``DelphesROOT`` exits with an error, is still running at the
            time limit, or writes no output.
        MissingFileError, UnreadableFileError, InvalidFileError
            If the detector card can no longer be read as UTF-8 text, as when
            it was removed after the task was prepared.
        """
        inputs = self.inputs
        outputs = self.outputs
        card_text = TextFile.read(inputs[DETECTOR_CARD_INPUT].path).text
        card_path = outputs[SEEDED_CARD_OUTPUT].path
        card_path.write_text(
            with_random_seed(card_text, self.job.seed), encoding="utf-8"
        )
        # DelphesROOT takes the card, the output file and the input file, in this
        # order (readers/DelphesROOT.cpp in Delphes 3.5.1,
        # https://github.com/delphes/delphes/blob/3.5.1/readers/DelphesROOT.cpp).
        # It runs in the directory of the task, which holds the first two.
        programs.run(
            [
                self.find_program(),
                card_path.relative_to(self.task_dir),
                outputs[EVENTS_OUTPUT].path.relative_to(self.task_dir),
                inputs[EVENTS_INPUT].path,
            ],
            failure_message="DelphesROOT failed",
        )
        # DelphesROOT exits with status 0 unless it cannot open a file, so a run
        # is also judged by the output it leaves.
        events_path = outputs[EVENTS_OUTPUT].path
        # Anything else at the path is refused when the output is read.
        if PathStatus.observe(events_path).problem is PathProblem.MISSING:
            raise programs.make_error(f"DelphesROOT wrote no output file {events_path}")

    def metadata(self) -> dict[str, Any]:
        """Return the number of events in the ROOT file of the run."""
        events = DelphesROOTFile.read(self.outputs[EVENTS_OUTPUT].path)
        return {"n_events": events.n_events}
