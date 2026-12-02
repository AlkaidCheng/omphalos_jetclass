"""The generation of parton-level events with MadGraph."""

import dataclasses
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.formats.file_record import FileRecord
from omphjc.jobs.task import TASK_REGISTRY, TaskOutput
from omphjc.processes.catalogue import ProcessSpec
from omphjc.programs import (
    MG5_AMC,
    Program,
    ProgramSession,
    RaisedOpenFileLimit,
    available_cores,
)
from omphjc.runs import EVENTS_OUTPUT
from omphjc.safe_paths import inside
from omphjc.tasks.families import GenerationTask
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.cards import (
    launch_commands,
    madspin_card_text,
    proc_card_commands,
)
from omphjc.tools.madgraph.lhe_file import LHEFile
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.run_card import RunCard
from omphjc.tools.madgraph.slha_card import ParamCard
from omphjc.tools.madgraph.ufo_model import IMPORT_CACHE_PATTERNS

# MadGraph's names for the event file of the first run and, after MadSpin, of
# its decayed copy ("%s_decayed_%i" in do_decay_events,
# madgraph/interface/common_run_interface.py, 3.8.1).
_EVENT_FILE_NAME = "unweighted_events.lhe.gz"
_FIRST_RUN_NAME = "run_01"
_DECAYED_RUN_NAME = "run_01_decayed_1"

# The two scripts that a run gives MadGraph, and the folder of the copy of the
# model.
_PROCESS_SCRIPT = "process.mg5"
_LAUNCH_SCRIPT = "launch.mg5"
_MODELS_DIR = "models"

# The configuration file of the process that MadGraph reads last, and its
# run_mode for parallel jobs on the current machine (0 runs them one after
# another, 1 submits them to a batch system; set2_run_mode in
# madgraph/interface/madgraph_interface.py, 3.8.1).
_ME5_CONFIGURATION = "me5_configuration.txt"
_MULTICORE_RUN_MODE = 2


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class MadGraphGeneration(GenerationTask):
    """The task that generates the parton-level events of a job with MadGraph.

    It runs ``mg5_aMC`` twice in its directory, ``generate-madgraph/``:

    1. on ``process.mg5``, which imports the model, defines the process and
       writes MadGraph's process directory, named after the process;
    2. on ``launch.mg5``, which sets the run card and generates the events,
       with MadSpin when the process uses it.

    MadGraph caches an imported model as ``py3_model.pkl`` in the model's
    folder (``import_full_model`` in ``models/import_ufo.py``,
    https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/models/import_ufo.py#L454-L456).
    A model that the catalogue includes is therefore imported from a copy in
    ``models/``, and the catalogue's folder is left as it is.

    Its parameters are the event count and the seed of the job. A changed
    seed is therefore refused like any other change unless the task is forced.
    The seed is MadGraph's ``iseed`` and ``python_seed``, the seed of its
    Python generator, from which MadSpin draws its own seed in its default
    spin mode (``run_onshell``,
    https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/MadSpin/interface_madspin.py#L3283-L3297).

    Its events are the LHE file, recorded with the event count in its banner
    and the fingerprint of its content
    (:class:`omphjc.tools.madgraph.lhe_file.LHEFile`). With MadSpin, they are
    the decayed events.

    Its cards are the process card, the run card and the parameter card that
    MadGraph writes in the ``Cards`` directory of its process directory.
    MadGraph resets ``iseed`` to 0 in that run card
    (``reset_iseed_in_run_card``,
    https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/common_run_interface.py#L5367-L5380);
    the run card in the banner of the event file holds the seed it used.

    Its metadata holds:

    - the MadGraph version;
    - the cross section and its error, in pb;
    - the number of cores MadGraph ran on.

    Parameters
    ----------
    n_events : int
        Events to generate.
    n_cores : int or None, optional
        Cores MadGraph runs its jobs on; ``None`` for every CPU that the task
        may use (:func:`omphjc.programs.available_cores`). MadSpin splits the
        events into one part per core and seeds each part on its own
        (``_split_production``,
        https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/MadSpin/interface_madspin.py#L6216-L6231),
        so a sample with MadSpin is reproduced only on the same number of
        cores.

    The other settings are those of :class:`~omphjc.jobs.task.Task`.
    `program_path` is MadGraph's ``bin/mg5_aMC``.
    """

    tool: ClassVar[str] = "madgraph"
    program: ClassVar[Program] = MG5_AMC

    n_events: int
    n_cores: int | None = None

    @property
    def outputs(self) -> dict[str, TaskOutput]:
        """The event file and the cards that MadGraph writes.

        The events are those of the decayed run when the process uses MadSpin.
        """
        spec = self.job.spec
        run_name = _DECAYED_RUN_NAME if spec.uses_madspin else _FIRST_RUN_NAME
        events_path = f"{spec.name}/Events/{run_name}/{_EVENT_FILE_NAME}"
        outputs = {EVENTS_OUTPUT: TaskOutput(format=LHEFile, path=events_path)}
        for card in (ProcCard, RunCard, ParamCard):
            card_path = f"{spec.name}/Cards/{card.file_name}"
            outputs[card.card_name] = TaskOutput(format=card, path=card_path)
        return outputs

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The process directory, the two scripts and the copy of the model."""
        spec = self.job.spec
        names = [spec.name, _PROCESS_SCRIPT, _LAUNCH_SCRIPT]
        if self._model_dir is not None:
            names.append(f"{_MODELS_DIR}/{spec.model_base}")
        return tuple(names)

    @property
    def unconfirmed_artifacts(self) -> tuple[str, ...]:
        """The process directory, when it holds no process card.

        MadGraph writes the process card when it makes the directory, so a
        directory without it comes from an ``output`` command that did not
        finish.
        """
        proc_card_path = self.output_path(ProcCard.card_name)
        if self._process_dir.is_dir() and not proc_card_path.is_file():
            return (self.job.spec.name,)
        return ()

    def parameters(self, input_files: Mapping[str, FileRecord]) -> dict[str, Any]:
        """Return the event count and the seed of the job."""
        return {"n_events": self.n_events, "seed": self.job.seed}

    def validate(self, input_files: Mapping[str, FileRecord]) -> None:
        """Refuse a request that MadGraph cannot run.

        The refusals of :meth:`Task.validate` come first. The task then
        refuses:

        - an event count or a core count that is not positive;
        - a directory whose path holds whitespace, which MadGraph does not
          support;
        - a copy of the model that would overlap the catalogue's model folder.
        """
        super().validate(input_files)
        if self.n_cores is not None and self.n_cores < 1:
            raise ValueError(f"n_cores must be positive, got {self.n_cores}")
        # The launch script is made here once, so that what it refuses is
        # refused before anything is recorded.
        self._launch_commands()
        if any(character.isspace() for character in str(self._work_dir)):
            raise ValueError(
                f"MadGraph cannot run in a path with whitespace: {self._work_dir}"
            )
        model_dir = self._model_dir
        copy_dir = self._model_copy_dir
        if model_dir is not None and (
            copy_dir.is_relative_to(model_dir) or model_dir.is_relative_to(copy_dir)
        ):
            raise ValueError(
                f"The model copy {copy_dir} would overlap the model folder "
                f"{model_dir}"
            )

    def execute(
        self, input_files: Mapping[str, FileRecord], programs: ProgramSession
    ) -> None:
        """Write the process directory, then generate the events in it.

        Raises
        ------
        ProgramError
            If MadGraph fails, is still running at the time limit, or writes
            no process directory or no event file. The message ends with the
            last lines of the log.
        """
        spec = self.job.spec
        process_dir = self._process_dir
        self._run_script(
            programs,
            _PROCESS_SCRIPT,
            proc_card_commands(self._copy_model(), output_dir=process_dir),
        )
        # A command that fails inside a script stops MadGraph with exit status
        # 0 (nice_error_handling in madgraph/interface/extended_cmd.py,
        # https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/extended_cmd.py#L1375-L1385),
        # so each script is judged by the files that MadGraph writes.
        cards_dir = process_dir / "Cards"
        if not cards_dir.is_dir():
            raise programs.make_error(
                f"MadGraph wrote no process directory {process_dir}"
            )
        # MadGraph runs the jobs of a launch on every CPU of the machine by
        # default (configure_run_mode,
        # https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/common_run_interface.py#L3993-L4002).
        # It reads this file last (set_configuration,
        # https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/common_run_interface.py#L4345-L4382),
        # so the user's and the installation's configuration do not override
        # the core count.
        with (cards_dir / _ME5_CONFIGURATION).open("a", encoding="utf-8") as stream:
            stream.write(
                f"\nrun_mode = {_MULTICORE_RUN_MODE}\nnb_core = {self._cores()}\n"
            )
        if spec.uses_madspin:
            (cards_dir / MadSpinCard.file_name).write_text(
                madspin_card_text(spec), encoding="utf-8"
            )
        # MadGraph unweights the events in new Python processes, which take
        # their random numbers from the system and not from the seed, when a
        # run has at least max(80, ulimit -n - 40) channel directories, or 2500
        # when ulimit -n is unlimited (do_combine_events,
        # https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/madevent_interface.py#L3908-L3990).
        # With the limit raised to its hard limit, only a run with that many
        # directories is not reproducible.
        with RaisedOpenFileLimit():
            self._run_script(programs, _LAUNCH_SCRIPT, self._launch_commands())
        events_path = self.output_path(EVENTS_OUTPUT)
        if not events_path.is_file():
            raise programs.make_error(f"MadGraph wrote no event file {events_path}")

    def metadata(self) -> dict[str, Any]:
        """Return the MadGraph version, the cross section and the core count.

        The version and the cross section are those of the banner of the
        event file.
        """
        banner = Banner.read(self.output_path(EVENTS_OUTPUT))
        return {
            "madgraph_version": banner.version,
            "cross_section_pb": banner.cross_section_pb,
            "cross_section_error_pb": banner.cross_section_error_pb,
            "n_cores": self._cores(),
        }

    @property
    def _work_dir(self) -> Path:
        """The directory of the task as an absolute path, as the scripts name it."""
        return self.directory.resolve()

    @property
    def _process_dir(self) -> Path:
        """The directory that MadGraph writes the process into."""
        return inside(self._work_dir, self.job.spec.name)

    @property
    def _model_dir(self) -> Path | None:
        """The catalogue's folder of the model, or ``None`` when it has none."""
        return self.job.spec.resolved_path("model_dir", required=False)

    @property
    def _model_copy_dir(self) -> Path:
        """The folder that the catalogue's model is copied to for a run."""
        return inside(self._work_dir, _MODELS_DIR, self.job.spec.model_base)

    def _cores(self) -> int:
        """Return the number of cores that MadGraph runs its jobs on."""
        return available_cores() if self.n_cores is None else self.n_cores

    def _launch_commands(self) -> list[str]:
        """Return the commands of the launch script.

        Raises
        ------
        ValueError
            If `n_events` is not positive.
        """
        return launch_commands(
            self.job.spec,
            process_dir=self._process_dir,
            n_events=self.n_events,
            seed=self.job.seed,
        )

    def _copy_model(self) -> ProcessSpec:
        """Copy the catalogue's model and return the process that imports the copy.

        The process is returned as it is when the catalogue does not include
        its model.
        """
        spec = self.job.spec
        model_dir = self._model_dir
        if model_dir is None:
            return spec
        copy_dir = self._model_copy_dir
        shutil.copytree(
            model_dir, copy_dir, ignore=shutil.ignore_patterns(*IMPORT_CACHE_PATTERNS)
        )
        models_dir = dataclasses.replace(spec.models_dir, raw_path=str(copy_dir.parent))
        return dataclasses.replace(spec, models_dir=models_dir)

    def _run_script(
        self, programs: ProgramSession, name: str, commands: list[str]
    ) -> None:
        """Write `commands` to the script `name` and run MadGraph on it."""
        script_path = inside(self._work_dir, name)
        script_path.write_text("\n".join(commands) + "\n", encoding="utf-8")
        programs.run(
            [self.find_program(), script_path],
            failure_message=f"MadGraph failed running {name}",
        )
