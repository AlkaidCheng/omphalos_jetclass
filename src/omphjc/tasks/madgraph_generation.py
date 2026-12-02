"""The generation of parton-level events with MadGraph."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.formats.file_record import FileRecord
from omphjc.jobs.task import TASK_REGISTRY, TaskOutcome, TaskOutput
from omphjc.runs import EVENTS_OUTPUT, RunResult
from omphjc.tasks.families import GenerationTask
from omphjc.tools.madgraph.driver import (
    DECAYED_RUN_NAME,
    EVENT_FILE_NAME,
    FIRST_RUN_NAME,
    generate_events,
)
from omphjc.tools.madgraph.lhe_file import LHEFile
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.run_card import RunCard
from omphjc.tools.madgraph.slha_card import ParamCard


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class MadGraphGeneration(GenerationTask):
    """The task that generates the parton-level events of a job with MadGraph.

    It runs :func:`omphjc.tools.madgraph.driver.generate_events` in its
    directory, ``generate-madgraph/``.

    Its parameters are the event count and the seed of the job. A changed
    seed is therefore refused like any other change unless the task is forced.

    Its events are the LHE file, recorded with the event count in its banner
    and the fingerprint of its content
    (:class:`omphjc.tools.madgraph.lhe_file.LHEFile`).

    Its cards are the process card, the run card and the parameter card that
    MadGraph writes in the ``Cards`` directory of its process directory.

    Its metadata holds:

    - the MadGraph version;
    - the cross section and its error, in pb;
    - the number of cores MadGraph ran on.

    Parameters
    ----------
    n_events : int
        Events to generate.
    n_cores : int or None, optional
        Cores MadGraph may use; ``None`` for every usable CPU. A sample with
        MadSpin is reproduced only on the same number of cores.

    The other settings are those of :class:`~omphjc.jobs.task.Task`.
    `program_path` is MadGraph's ``bin/mg5_aMC``.
    """

    tool: ClassVar[str] = "madgraph"

    n_events: int
    n_cores: int | None = None

    @property
    def outputs(self) -> dict[str, TaskOutput]:
        """The event file and the cards that MadGraph writes.

        The events are those of the decayed run when the process uses MadSpin.
        """
        spec = self.job.spec
        run_name = DECAYED_RUN_NAME if spec.uses_madspin else FIRST_RUN_NAME
        events_path = f"{spec.name}/Events/{run_name}/{EVENT_FILE_NAME}"
        outputs = {EVENTS_OUTPUT: TaskOutput(format=LHEFile, path=events_path)}
        for card in (ProcCard, RunCard, ParamCard):
            card_path = f"{spec.name}/Cards/{card.file_name}"
            outputs[card.card_name] = TaskOutput(format=card, path=card_path)
        return outputs

    def parameters(self, input_files: Mapping[str, FileRecord]) -> dict[str, Any]:
        """Return the event count and the seed of the job."""
        return {"n_events": self.n_events, "seed": self.job.seed}

    def run_protocol(
        self,
        input_files: Mapping[str, FileRecord],
        overwrite: bool,
        log_path: Path,
    ) -> TaskOutcome:
        """Generate the events with MadGraph.

        The errors are those of
        :func:`omphjc.tools.madgraph.driver.generate_events`.
        """
        run = generate_events(
            self.job.spec,
            workdir=self.directory,
            n_events=self.n_events,
            seed=self.job.seed,
            n_cores=self.n_cores,
            timeout=self.timeout_seconds,
            overwrite=overwrite,
            log_path=log_path,
            mg5_path=self.program_path,
        )
        return TaskOutcome(
            RunResult(
                outputs=self.output_records(),
                metadata={
                    "madgraph_version": run.banner.version,
                    "cross_section_pb": run.banner.cross_section_pb,
                    "cross_section_error_pb": run.banner.cross_section_error_pb,
                    "n_cores": run.n_cores,
                },
            ),
            usage=run.usage.as_record(),
            set_aside_dir=run.set_aside,
        )
