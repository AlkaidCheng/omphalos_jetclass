"""The generation of parton-level events with MadGraph."""

import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from omphjc.comparison import Difference
from omphjc.file_access import validate_path
from omphjc.jobs.task import EVENTS_OUTPUT, run_option
from omphjc.jobs.task_file import TaskFile
from omphjc.jobs.task_input import PathInput, TaskInput
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.programs import (
    ProgramError,
    ProgramSession,
    RaisedOpenFileLimit,
    available_cores,
)
from omphjc.safe_paths import inside
from omphjc.schema import field, key_path, place_subject
from omphjc.software import SoftwareDependency
from omphjc.tasks.families import GenerationTask
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.cards import (
    PROCESS_DIR_NAME,
    launch_commands,
    launch_settings,
    proc_card_commands,
)
from omphjc.tools.madgraph.config import MadGraphProcess
from omphjc.tools.madgraph.lhe_file import LHEFile
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.proc_characteristics import ProcCharacteristics
from omphjc.tools.madgraph.process import find_model, read_process
from omphjc.tools.madgraph.program import MG5_AMC
from omphjc.tools.madgraph.run_card import CardValue, RunCard, read_run_card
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


def _default_process(task: "MadGraphGeneration") -> MadGraphProcess:
    """A process is required even for a sample without generator defaults."""
    spec = task.job.spec
    if spec.madgraph is None:
        raise ValueError(
            f"Process {spec.name!r} has no MadGraph configuration. "
            f"Supply process or add a madgraph block to {spec.catalogue_key}."
        )
    return spec.madgraph.process


def _default_run_card(task: "MadGraphGeneration") -> Mapping[str, Any]:
    """An omitted card contributes no settings without a MadGraph block."""
    config = task.job.spec.madgraph
    return config.run_card if config is not None else {}


def _default_madspin(task: "MadGraphGeneration") -> bool:
    """Use the sample choice if present and otherwise leave MadSpin off."""
    config = task.job.spec.madgraph
    return config is not None and config.uses_madspin


@TASK_REGISTRY.register
class MadGraphGeneration(GenerationTask):
    """The task that generates the parton-level events of a job with MadGraph.

    It runs ``mg5_aMC`` twice in its directory, ``generate-madgraph/``:

    1. on ``process.mg5``, which imports the model, defines the process and
       writes MadGraph's process directory, ``process/``;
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

    A new generation starts with the catalogue defaults. A supplied process
    replaces the entire definition. A plain run card changes individual cuts.
    The task owns both values, the MadSpin choice and the input locations.
    A restored task takes them from its record. The task also
    records the event count and the job seed. The seed is MadGraph's ``iseed`` and
    ``python_seed``, the seed of its Python generator, from which MadSpin
    draws its own seed in its default spin mode (``run_onshell``,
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

    MadGraph carries on when it does not know a run-card setting, or when it
    changes a value that does not fit the others. The banner of the event file
    states the processes and the run card that it used, so a run whose banner
    differs from the parameters fails, and the error names each difference.

    Its metadata holds:

    - the number of events and the MadGraph version;
    - the maximum number of matched jets reported by MadGraph;
    - the cross section and its error, in pb;
    - the number of cores MadGraph ran on.

    Parameters
    ----------
    n_events : int
        The number of events to generate, at most
        :data:`~omphjc.tools.madgraph.cards.MAX_EVENTS`.
    process : MadGraphProcess
        The model, definitions and process lines. Defaults to the catalogue
        process. A supplied process replaces the whole definition. Pass it
        directly without wrapping it in ``Replace``.
    run_card : Mapping[str, CardValue]
        The run-card values that the launch script sets, apart from the event
        count and the seeds. Defaults to the catalogue settings or an empty
        mapping if there are none. Each value replaces the setting of
        the same name. Spell a name as the catalogue does, since two
        spellings of one name are an error. Cuts by PDG code merge by code.
        Use :class:`~omphjc.schema.Replace` for a complete run card or a
        group of cuts. For example, ``run_card={"pt_min_pdg": Replace({})}``
        clears those cuts and keeps every other setting.
    uses_madspin : bool, optional
        Decay the events with MadSpin. Defaults to the catalogue choice or
        false when the entry has no MadGraph block. A true value requires a
        card in `input_paths` or the catalogue.
    n_cores : int or None, optional
        The cores MadGraph runs its jobs on; ``None`` for every CPU that the
        task may use (:func:`omphjc.programs.available_cores`). Another number
        does not run a done task again. MadSpin splits the events into one
        part per core and seeds each part on its own (``_split_production``,
        https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/MadSpin/interface_madspin.py#L6216-L6231),
        so a sample with MadSpin is reproduced only on the same number of
        cores.

    The other arguments are those of :class:`~omphjc.jobs.task.Task`.
    ``input_defaults["models_dir"]`` is the parent directory in which
    MadGraph looks up the model. Use ``input_paths["model"]`` to supply
    a particular model folder, such as ``models/heft``. Its one
    program is MadGraph's ``bin/mg5_aMC``, named ``"madgraph"`` in
    `program_paths`.
    """

    tool: ClassVar[str] = "madgraph"
    software: ClassVar[Mapping[str, SoftwareDependency]] = {"madgraph": MG5_AMC}
    requires: ClassVar[Mapping[str, TaskInput]] = {
        **GenerationTask.requires,
        MODEL_INPUT: PathInput(
            format=UFOModel, required=False, default_key="models_dir"
        ),
        MADSPIN_CARD_INPUT: PathInput(format=MadSpinCard, required=False),
    }

    n_events: int
    process: MadGraphProcess = field(
        default_factory=_default_process,
        converter=read_process,
    )
    run_card: Mapping[str, CardValue] = field(
        default_factory=_default_run_card,
        converter=read_run_card,
        merge=True,
        integer_string_keys=True,
    )
    uses_madspin: bool = field(default_factory=_default_madspin)
    n_cores: int | None = run_option(default=None)

    @property
    def _config_key(self) -> str:
        return key_path("processes", self.job.identity.process) + ".madgraph"

    def configured_input_locations(self) -> dict[str, Path]:
        """Select the model search directory and the optional MadSpin card."""
        spec = self.job.spec
        config = spec.madgraph
        if config is None:
            return {}
        paths = {"models_dir": config.models_dir.location(spec.base_dir)}
        if config.madspin_card is not None:
            paths[MADSPIN_CARD_INPUT] = config.madspin_card.location(spec.base_dir)
        return self.project_paths(paths)

    def _default_place(self, name: str) -> str:
        if name == "process":
            return self._config_key
        if name == "run_card":
            return f"{self._config_key}.run_card"
        return super()._default_place(name)

    def _validate_updates(self, name: str, updates: Mapping[Any, Any]) -> None:
        """Identify invalid run-card updates by their argument name."""
        if name == "run_card":
            read_run_card(updates, name)

    def validate(self) -> None:
        """Check the MadSpin choice and its card before opening any files."""
        super().validate()
        if not self.uses_madspin and MADSPIN_CARD_INPUT in self.input_paths:
            raise ValueError(
                f"{self.name} has MadSpin disabled. Set uses_madspin=True "
                "or leave madspin_card out of input_paths."
            )
        if (
            self.uses_madspin
            and MADSPIN_CARD_INPUT not in self.input_paths
            and MADSPIN_CARD_INPUT not in self.input_defaults
        ):
            raise ValueError(
                f"`{self._config_key}.madspin_card` is required when MadSpin is enabled. "
                "Supply madspin_card in input_paths or disable MadSpin."
            )

    def produces(self) -> dict[str, TaskFile]:
        """Return the event file and the cards that MadGraph writes.

        The events are those of the decayed run when the process uses MadSpin.
        """
        run_name = _DECAYED_RUN_NAME if self.uses_madspin else _FIRST_RUN_NAME
        events_path = f"{PROCESS_DIR_NAME}/Events/{run_name}/{_EVENT_FILE_NAME}"
        outputs = {EVENTS_OUTPUT: self._output(LHEFile, events_path)}
        for card in (ProcCard, RunCard, ParamCard):
            card_path = f"{PROCESS_DIR_NAME}/Cards/{card.file_name}"
            outputs[card.card_name] = self._output(card, card_path)
        return outputs

    def resolve_default_input_path(self, name: str) -> Path | None:
        """Return the local model directory or MadSpin card for this generation.

        The model directory name excludes the restriction suffix. A missing
        local model or a disabled MadSpin step gives `None` for that input.
        Other input names also return `None`.

        Raises
        ------
        MissingFileError
            If the requested MadSpin card is missing.
        UnreadableFileError
            If a model path is not a directory, a card path is not a file,
            or the requested path cannot be checked.
        """
        path = super().resolve_default_input_path(name)
        if path is None:
            return None
        if name == MODEL_INPUT:
            return find_model(self.process, path, place=self._config_key)
        if name == MADSPIN_CARD_INPUT and self.uses_madspin:
            return validate_path(
                path,
                "file",
                subject=place_subject(f"{self._config_key}.madspin_card"),
                remedy="Restore the file or supply madspin_card in input_paths.",
            )
        return None

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The process directory, scripts and local model copies made by the run.

        Clearing the entire ``models`` directory also removes the previous
        model if a rerun selects a different one.
        """
        return (PROCESS_DIR_NAME, _PROCESS_SCRIPT, _LAUNCH_SCRIPT, _MODELS_DIR)

    @property
    def unconfirmed_artifacts(self) -> tuple[str, ...]:
        """The process directory, when it holds no process card.

        MadGraph writes the process card when it makes the directory, so a
        directory without it comes from an ``output`` command that did not
        finish.
        """
        proc_card_path = self.outputs[ProcCard.card_name].path
        if self._process_dir.is_dir() and not proc_card_path.is_file():
            return (PROCESS_DIR_NAME,)
        return ()

    @property
    def parameters(self) -> dict[str, Any]:
        """The parameter fields of the task and the seed of the job."""
        return {**super().parameters, "seed": self.job.seed}

    def validate_run(self) -> None:
        """Refuse a request that MadGraph cannot run.

        Raises
        ------
        ValueError
            If the core count is not positive, the launch settings are
            invalid, such as more events than MadGraph generates in one run,
            or the working directory contains whitespace.
        """
        if self.n_cores is not None and self.n_cores < 1:
            raise ValueError(f"n_cores must be positive, got {self.n_cores}")
        # The launch script is made here once, so that what it refuses is
        # refused before anything is recorded.
        self._launch_commands()
        if any(character.isspace() for character in str(self._work_dir)):
            raise ValueError(
                f"MadGraph cannot run in a path with whitespace: {self._work_dir}"
            )

    def execute(self, programs: ProgramSession) -> None:
        """Write the process directory, then generate the events in it.

        Raises
        ------
        ProgramError
            If MadGraph fails, is still running at the time limit, or writes
            no process directory. The message ends with the last lines of the
            log.
        """
        process_dir = self._process_dir
        inputs = self.inputs
        model_file = inputs.get(MODEL_INPUT)
        model_dir = None if model_file is None else self._copy_model(model_file)
        process_commands = proc_card_commands(
            self.process,
            model_dir=model_dir,
            output_dir=process_dir,
        )
        self._run_script(programs, _PROCESS_SCRIPT, process_commands)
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
        if self.uses_madspin:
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

    def validate_execution(self, programs: ProgramSession) -> None:
        """Refuse a run whose event banner differs from the parameters of the task.

        Raises
        ------
        ProgramError
            If the banner states other processes or run-card values than the
            parameters. The message lists each difference.
        """
        if differences := self._banner_differences():
            raise ProgramError(
                f"MadGraph ran with other values than the parameters of {self.name}:\n"
                f"{Difference.format_lines(differences, indent=2)}\n"
                "MadGraph ignores a setting that it does not know, and changes a value "
                "that does not fit the others. Correct the parameters, or give the "
                f"values that MadGraph used. Its warnings are in {programs.log_path}."
            )

    def metadata(self) -> dict[str, Any]:
        """Record the event banner, matching information and core count.

        MadGraph computes the jet limit when it exports the subprocesses.
        Saving it here lets a shower use the same limit without reopening
        the process directory.
        """
        banner = Banner.read(self.outputs[EVENTS_OUTPUT].path)
        characteristics = ProcCharacteristics.read(
            self._process_dir / "SubProcesses" / "proc_characteristics"
        )
        return {
            "n_events": banner.n_events,
            "max_n_matched_jets": characteristics.max_n_matched_jets,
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
        return inside(self._work_dir, PROCESS_DIR_NAME)

    @property
    def _model_copy_dir(self) -> Path:
        """The folder that the model is copied to for a run."""
        return inside(self._work_dir, _MODELS_DIR, self.process.model_base)

    def _cores(self) -> int:
        """Return the number of cores that MadGraph runs its jobs on."""
        return available_cores() if self.n_cores is None else self.n_cores

    def _banner_differences(self) -> list[Difference]:
        """Return how the processes and the run card of the banner differ."""
        banner = Banner.read(self.outputs[EVENTS_OUTPUT].path)
        proc_card = banner.proc_card or ProcCard(commands=())
        commands = proc_card_commands(self.process, output_dir=self._process_dir)
        requested = ProcCard.from_text("\n".join(commands))
        settings = launch_settings(
            n_events=self.n_events, seed=self.job.seed, run_card=self.run_card
        )
        return [
            *Difference.between_collections(
                proc_card.processes, requested.processes, item="process"
            ),
            *banner.run_card.differences_from_request(settings),
        ]

    def _launch_commands(self) -> list[str]:
        """Return the commands of the launch script.

        Raises
        ------
        ValueError
            If `n_events` is not positive or above
            :data:`~omphjc.tools.madgraph.cards.MAX_EVENTS`.
        """
        return launch_commands(
            process_dir=self._process_dir,
            n_events=self.n_events,
            seed=self.job.seed,
            run_card=self.run_card,
            madspin=self.uses_madspin,
        )

    def _copy_model(self, model_file: TaskFile) -> Path:
        """Copy the model folder for the run and return the folder of the copy."""
        copy_dir = self._model_copy_dir
        shutil.copytree(
            model_file.path,
            copy_dir,
            ignore=shutil.ignore_patterns(*UFOModel.excluded_patterns),
        )
        return copy_dir

    def _run_script(
        self, programs: ProgramSession, name: str, commands: list[str]
    ) -> None:
        """Write `commands` to the script `name` and run MadGraph on it."""
        script_path = inside(self._work_dir, name)
        script_path.write_text("\n".join(commands) + "\n", encoding="utf-8")
        programs.run(
            [programs.program_paths["madgraph"], script_path],
            failure_message=f"MadGraph failed running {name}",
        )
