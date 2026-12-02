"""The detector simulation with Delphes, through ``DelphesROOT``."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.config_paths import delphes_reference_card_path
from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.formats.file_record import FileRecord
from omphjc.jobs.task import (
    EVENTS_INPUT,
    TASK_REGISTRY,
    PathInput,
    TaskInput,
    TaskOutcome,
    TaskOutput,
)
from omphjc.runs import EVENTS_OUTPUT, RunResult
from omphjc.tasks.families import SimulationTask
from omphjc.tools.delphes.card import DetectorCard
from omphjc.tools.delphes.driver import simulate_events

DETECTOR_CARD_INPUT = "detector_card"
"""The name of the input that holds the detector card a simulation reads."""

SEEDED_CARD_OUTPUT = "seeded_delphes_card"
"""The name of the output that holds the detector card Delphes ran, with the seed."""


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class DelphesSimulation(SimulationTask):
    """The task that simulates the detector on the showered events with Delphes.

    It runs :func:`omphjc.tools.delphes.driver.simulate_events` in its
    directory, ``simulate-delphes/``, on the event file of the shower of its
    job (:class:`~omphjc.tasks.families.SimulationTask`), with the seed of the
    job.

    It reads two inputs: the event file of the shower, and the detector card
    (:data:`DETECTOR_CARD_INPUT`), a file given by its path. The card is the
    one that `input_paths` names, or else the card of the process, or the
    official JetClass card when the catalogue names none. Its record holds the
    fingerprint of each, so a shower that is repeated with the same events
    keeps its simulation, and so does a card whose comments or layout
    changed. Its one parameter is the seed.

    Its events are the ROOT file Delphes wrote, recorded with the number of
    entries in its tree and the fingerprint of its content
    (:class:`omphjc.events.delphes_root.DelphesROOTFile`). Its one card is the
    detector card as Delphes ran it, with the seed (:data:`SEEDED_CARD_OUTPUT`).

    Its settings are those of :class:`~omphjc.jobs.task.Task`.
    `program_path` is Delphes's ``DelphesROOT``.
    """

    tool: ClassVar[str] = "delphes"
    inputs: ClassVar[Mapping[str, TaskInput]] = {
        **SimulationTask.inputs,
        DETECTOR_CARD_INPUT: PathInput(format=DetectorCard),
    }

    @property
    def outputs(self) -> dict[str, TaskOutput]:
        """The ROOT file of the simulated events and the detector card as run."""
        card = TaskOutput(format=DetectorCard, path=DetectorCard.file_name)
        return {
            EVENTS_OUTPUT: TaskOutput(format=DelphesROOTFile, path="delphes.root"),
            SEEDED_CARD_OUTPUT: card,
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

    def parameters(self, input_files: Mapping[str, FileRecord]) -> dict[str, Any]:
        """Return the seed of the job."""
        return {"seed": self.job.seed}

    def run_protocol(
        self,
        input_files: Mapping[str, FileRecord],
        overwrite: bool,
        log_path: Path,
    ) -> TaskOutcome:
        """Simulate the detector on the showered events with ``DelphesROOT``.

        The errors are those of
        :func:`omphjc.tools.delphes.driver.simulate_events`.
        """
        events = input_files[EVENTS_INPUT]
        run = simulate_events(
            self.job.spec,
            events_path=events.path,
            workdir=self.directory,
            seed=self.job.seed,
            detector_card_path=input_files[DETECTOR_CARD_INPUT].path,
            timeout=self.timeout_seconds,
            overwrite=overwrite,
            log_path=log_path,
            delphes_root_path=self.program_path,
        )
        return TaskOutcome(
            RunResult(
                outputs=self.output_records(),
            ),
            usage=run.usage.as_record(),
            set_aside_dir=run.set_aside,
        )
