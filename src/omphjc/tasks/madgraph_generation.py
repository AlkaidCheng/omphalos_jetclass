"""The generation of parton-level events with MadGraph."""

import dataclasses
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.file_access import PathProblem, PathStatus
from omphjc.jobs.task import EVENTS_OUTPUT
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_input import PathInput, TaskInput
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.processes.catalogue import ProcessSpec
from omphjc.programs import (
    Program,
    ProgramSession,
    RaisedOpenFileLimit,
    available_cores,
)
from omphjc.safe_paths import inside
from omphjc.tasks.families import GenerationTask
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.cards import launch_commands, proc_card_commands
from omphjc.tools.madgraph.lhe_file import LHEFile
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.program import MG5_AMC
from omphjc.tools.madgraph.run_card import RunCard
from omphjc.tools.madgraph.slha_card import ParamCard
from omphjc.tools.madgraph.ufo_model import UFOModel

MODEL_INPUT = "model"
"""The name of the input that holds the model folder a generation imports."""

MADSPIN_CARD_INPUT = "madspin_card"
"""The name of the input that holds the MadSpin card a generation reads."""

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

    It reads two inputs, each given by its path:

    - the model folder (:data:`MODEL_INPUT`), when the catalogue includes the
      model; otherwise MadGraph imports its own model of that name;
    - the MadSpin card (:data:`MADSPIN_CARD_INPUT`), when the process uses
      MadSpin.

    They are the folder and the card that the catalogue names, unless
    `input_paths` names others. The record of the task holds the fingerprint
    of each: that of a model folder covers the bytes of its files, and that of
    a MadSpin card its settings as MadSpin reads them. A changed model or card
    therefore refuses a done generation, unless the change is accepted or the
    task is forced.

    Importing a model writes into its folder: MadGraph's cache of the model,
    ``py3_model.pkl`` (``import_full_model`` in ``models/import_ufo.py``,
    https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/models/import_ufo.py#L454-L456),
    and Python's byte code of the model's modules, in ``__pycache__``. A
    project's model folder must stay as the project copied it, and all the
    jobs of the project read it, possibly at the same time. Each run therefore
    copies the model folder to ``models/`` in the task directory, without these
    caches or hidden files, and MadGraph imports the copy. The run then reads
    the same model from start to end, also when MadSpin loads it again during
    ``launch``.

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
    requires: ClassVar[Mapping[str, TaskInput]] = {
        **GenerationTask.requires,
        MODEL_INPUT: PathInput(format=UFOModel, required=False),
        MADSPIN_CARD_INPUT: PathInput(format=MadSpinCard, required=False),
    }

    n_events: int
    n_cores: int | None = None

    def produces(self) -> dict[str, TaskFile]:
        """Return the event file and the cards that MadGraph writes.

        The events are those of the decayed run when the process uses MadSpin.
        """
        spec = self.job.spec
        run_name = _DECAYED_RUN_NAME if spec.uses_madspin else _FIRST_RUN_NAME
        events_path = f"{spec.name}/Events/{run_name}/{_EVENT_FILE_NAME}"
        outputs = {EVENTS_OUTPUT: self._output(LHEFile, events_path)}
        for card in (ProcCard, RunCard, ParamCard):
            card_path = f"{spec.name}/Cards/{card.file_name}"
            outputs[card.card_name] = self._output(card, card_path)
        return outputs

    def default_input_paths(self) -> dict[str, Path]:
        """Return the model folder and the MadSpin card that the catalogue names.

        The model folder is left out when the catalogue does not include the
        model, and the card when the process does not use MadSpin.

        Raises
        ------
        FileNotFoundError
            If the process uses MadSpin and its card does not exist.
        """
        spec = self.job.spec
        paths = {}
        model_dir = spec.resolved_path("model_dir", required=False)
        if model_dir is not None:
            paths[MODEL_INPUT] = model_dir
        if spec.uses_madspin:
            paths[MADSPIN_CARD_INPUT] = spec.resolved_path("madspin_card")
        return paths

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The process directory, the two scripts and the copy of the model."""
        spec = self.job.spec
        return (
            spec.name,
            _PROCESS_SCRIPT,
            _LAUNCH_SCRIPT,
            f"{_MODELS_DIR}/{spec.model_base}",
        )

    @property
    def unconfirmed_artifacts(self) -> tuple[str, ...]:
        """The process directory, when it holds no process card.

        MadGraph writes the process card when it makes the directory, so a
        directory without it comes from an ``output`` command that did not
        finish.
        """
        proc_card_path = self.outputs[ProcCard.card_name].path
        if self._process_dir.is_dir() and not proc_card_path.is_file():
            return (self.job.spec.name,)
        return ()

    def parameters(self) -> dict[str, Any]:
        """Return the event count and the seed of the job."""
        return {"n_events": self.n_events, "seed": self.job.seed}

    def validate(self) -> None:
        """Refuse a request that MadGraph cannot run.

        The refusals of :meth:`Task.validate` come first. The task then
        refuses:

        - an event count or a core count that is not positive;
        - a directory whose path holds whitespace, which MadGraph does not
          support;
        - a MadSpin card for a process that does not use MadSpin;
        - a copy of the model that would overlap the model folder.
        """
        super().validate()
        if self.n_cores is not None and self.n_cores < 1:
            raise ValueError(f"n_cores must be positive, got {self.n_cores}")
        # The launch script is made here once, so that what it refuses is
        # refused before anything is recorded.
        self._launch_commands()
        if any(character.isspace() for character in str(self._work_dir)):
            raise ValueError(
                f"MadGraph cannot run in a path with whitespace: {self._work_dir}"
            )
        spec = self.job.spec
        inputs = self.inputs
        if MADSPIN_CARD_INPUT in inputs and not spec.uses_madspin:
            raise ValueError(
                f"The {self.name} task reads no MadSpin card, since the process "
                f'"{spec.name}" does not use MadSpin. Leave {MADSPIN_CARD_INPUT} '
                "out of input_paths."
            )
        model_file = inputs.get(MODEL_INPUT)
        if model_file is None:
            return
        model_dir = model_file.path.resolve()
        copy_dir = self._model_copy_dir
        if copy_dir.is_relative_to(model_dir) or model_dir.is_relative_to(copy_dir):
            raise ValueError(
                f"The model copy {copy_dir} would overlap the model folder "
                f"{model_dir}"
            )

    def execute(self, programs: ProgramSession) -> None:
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
        inputs = self.inputs
        model_file = inputs.get(MODEL_INPUT)
        imported_spec = spec if model_file is None else self._copy_model(model_file)
        self._run_script(
            programs,
            _PROCESS_SCRIPT,
            proc_card_commands(imported_spec, output_dir=process_dir),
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
            shutil.copyfile(
                inputs[MADSPIN_CARD_INPUT].path,
                cards_dir / MadSpinCard.file_name,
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
        events_path = self.outputs[EVENTS_OUTPUT].path
        # Anything else at the path is refused when the output is read.
        if PathStatus.observe(events_path).problem is PathProblem.MISSING:
            raise programs.make_error(f"MadGraph wrote no event file {events_path}")

    def metadata(self) -> dict[str, Any]:
        """Return what the banner of the event file gives, and the core count.

        The banner gives the event count, the MadGraph version and the cross
        section.
        """
        banner = Banner.read(self.outputs[EVENTS_OUTPUT].path)
        return {
            "n_events": banner.n_events,
            "madgraph_version": banner.version,
            "cross_section_pb": banner.cross_section_pb,
            "cross_section_error_pb": banner.cross_section_error_pb,
            "n_cores": self._cores(),
        }

    @property
    def _work_dir(self) -> Path:
        """The directory of the task as an absolute path, as the scripts name it."""
        return self.task_dir.resolve()

    @property
    def _process_dir(self) -> Path:
        """The directory that MadGraph writes the process into."""
        return inside(self._work_dir, self.job.spec.name)

    @property
    def _model_copy_dir(self) -> Path:
        """The folder that the model is copied to for a run."""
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

    def _copy_model(self, model_file: TaskFile) -> ProcessSpec:
        """Copy the model folder and return the process that imports the copy."""
        spec = self.job.spec
        copy_dir = self._model_copy_dir
        shutil.copytree(
            model_file.path,
            copy_dir,
            ignore=shutil.ignore_patterns(*UFOModel.excluded_patterns),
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
