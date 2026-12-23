"""The detector simulation with Delphes, through ``DelphesROOT``."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from omphjc.config_paths import delphes_reference_card_path
from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.file_access import validate_path
from omphjc.formats.text_file import TextFile
from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_input import PathInput, TaskInput
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.programs import ProgramSession
from omphjc.schema import key_path, place_subject
from omphjc.software import SoftwareDependency
from omphjc.tasks.families import SimulationTask
from omphjc.tools.delphes.card import DetectorCard, with_random_seed
from omphjc.tools.delphes.program import DELPHES_ROOT

DETECTOR_CARD_INPUT = "detector_card"
"""The name of the input that holds the detector card a simulation reads."""

SEEDED_CARD_OUTPUT = "seeded_delphes_card"
"""The name of the output that holds the detector card Delphes ran, with the seed."""


@TASK_REGISTRY.register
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

    Its arguments are those of :class:`~omphjc.jobs.task.Task`. Its one
    program is Delphes's ``DelphesROOT``, named ``"delphes"`` in
    `program_paths`.
    """

    tool: ClassVar[str] = "delphes"
    software: ClassVar[Mapping[str, SoftwareDependency]] = {"delphes": DELPHES_ROOT}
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

    def configured_input_locations(self) -> dict[str, Path]:
        """Select the sample's detector card without opening it."""
        spec = self.job.spec
        card = spec.delphes.detector_card
        if card is None:
            return {}
        return self.project_paths({DETECTOR_CARD_INPUT: card.location(spec.base_dir)})

    def resolve_default_input_path(self, name: str) -> Path | None:
        """Check the selected detector card or use the official JetClass card."""
        if name != DETECTOR_CARD_INPUT:
            return None
        location = super().resolve_default_input_path(name)
        if location is None:
            return delphes_reference_card_path()
        entry = key_path("processes", self.job.identity.process)
        return validate_path(
            location,
            "file",
            subject=place_subject(f"{entry}.delphes.detector_card"),
            remedy="Restore the file or select a detector card with --card or input_paths.",
        )

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The detector card with the seed and the simulated events."""
        return self._output_artifacts()

    @property
    def parameters(self) -> dict[str, Any]:
        """The seed of the job."""
        return {**super().parameters, "seed": self.job.seed}

    def execute(self, programs: ProgramSession) -> None:
        """Write the detector card with the seed of the job, and run ``DelphesROOT``.

        ``DelphesROOT`` reads the events where they are, and writes the
        simulated events in the directory of the task.

        Raises
        ------
        ProgramError
            If ``DelphesROOT`` exits with an error or is still running at the
            time limit.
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
                programs.program_paths["delphes"],
                card_path.relative_to(self.task_dir),
                outputs[EVENTS_OUTPUT].path.relative_to(self.task_dir),
                inputs[EVENTS_INPUT].path,
            ],
            failure_message="DelphesROOT failed",
        )

    def metadata(self) -> dict[str, Any]:
        """Return the number of events in the ROOT file of the run."""
        events = DelphesROOTFile.read(self.outputs[EVENTS_OUTPUT].path)
        return {"n_events": events.n_events}
