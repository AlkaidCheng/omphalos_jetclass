"""Write the MadGraph inputs of a process.

Two scripts drive MadGraph:

- The process script holds ``import model``, the multiparticle definitions,
  ``generate`` and ``output``.
- The launch script holds ``launch`` with the run switches, and the ``set``
  lines that fix the run-card values.
"""

from collections.abc import Mapping
from pathlib import Path

from omphjc.tools.madgraph.config import MadGraphConfig, MadGraphProcess
from omphjc.tools.madgraph.process import model_directory, read_process
from omphjc.tools.madgraph.run_card import CardValue, format_value, read_run_card

PROCESS_DIR_NAME = "process"
"""The name of the directory that MadGraph writes a process into.

A generation gives it to ``output`` and ``launch`` inside its own directory.
It is the same for every process, so that no name of the catalogue is the
name of a file or a folder of a task.
"""

MAX_EVENTS = 1_000_000
"""The most events that MadGraph generates in one run.

MadGraph lowers a larger ``nevents`` to this number and carries on
(``check_nb_events``,
https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/madevent_interface.py#L6945-L6959).
"""

PYTHON_SEED_FROM_SYSTEM = -1
"""The ``python_seed`` that leaves Python's generator seeded from the system.

The run card's comment on this setting reads "-1 means use default from
random module":
https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/various/banner.py#L4425.
"""


def model_import_target(process: MadGraphProcess, model_dir: Path | None) -> str:
    """Return the argument to ``import model``.

    Use the model name when `model_dir` is `None`. For a local model,
    append any restriction suffix to the directory path.
    """
    if model_dir is None:
        return process.model
    suffix = process.model.partition("-")[2]
    return f"{model_dir}-{suffix}" if suffix else str(model_dir)


def process_commands_from_config(
    config: MadGraphConfig, *, base_dir: Path, place: str = "madgraph"
) -> list[str]:
    """Build the process script for a preview or a reference comparison.

    Resolve a relative models directory against `base_dir`. Use `place` to
    identify the configuration in diagnostics.

    Raises
    ------
    ValueError
        If the process definition is invalid.
    UnreadableFileError
        If the local model path is not a directory or cannot be checked.
    """
    model_dir = model_directory(config, base_dir=base_dir, place=place)
    return _process_commands(config.process, Path(PROCESS_DIR_NAME), model_dir)


def proc_card_commands(
    process: MadGraphProcess,
    *,
    output_dir: Path,
    model_dir: Path | None = None,
) -> list[str]:
    """Return the commands for the MadGraph process script.

    Parameters
    ----------
    process : MadGraphProcess
        The model, ordered definitions and process expressions.
    output_dir : Path
        Directory in which MadGraph writes the generated code.
    model_dir : Path or None, optional
        Local model directory. By default MadGraph finds the model by name.

    Returns
    -------
    list[str]
        Script lines in execution order, ending with the output command.

    Raises
    ------
    ValueError
        If the process definition is invalid.
    """
    return _process_commands(read_process(process), output_dir, model_dir)


def _process_commands(
    process: MadGraphProcess, output_dir: Path, model_dir: Path | None
) -> list[str]:
    """Format a validated process definition as MadGraph commands."""
    commands = [f"import model {model_import_target(process, model_dir)}"]
    commands.extend(f"define {item}" for item in process.define)
    first, *rest = process.generate
    commands.append(f"generate {first}")
    commands.extend(f"add process {line}" for line in rest)
    commands.append(f"output {output_dir}")
    return commands


def launch_settings(
    *, n_events: int, seed: int | None, run_card: Mapping[str, CardValue]
) -> dict[str, CardValue]:
    """Return the run-card settings that the launch script gives MadGraph.

    The parameters and the errors are those of :func:`launch_commands`.
    """
    if n_events <= 0:
        raise ValueError(f"n_events must be positive, got {n_events}")
    if n_events > MAX_EVENTS:
        raise ValueError(
            f"n_events must be at most {MAX_EVENTS}, the most events that MadGraph "
            f"generates in one run, got {n_events}. Use several jobs for a larger "
            "sample."
        )
    return {
        **read_run_card(run_card, "run_card"),
        "nevents": n_events,
        "iseed": 0 if seed is None else seed,
        "python_seed": PYTHON_SEED_FROM_SYSTEM if seed is None else seed,
    }


def launch_commands(
    *,
    process_dir: Path,
    n_events: int,
    seed: int | None,
    run_card: Mapping[str, CardValue],
    madspin: bool,
) -> list[str]:
    """Return the MadGraph commands that generate the events of a process.

    Parameters
    ----------
    process_dir : Path
        Directory produced by the process script's ``output``.
    n_events : int
        Number of events to generate, at most :data:`MAX_EVENTS`.
    seed : int or None
        The value of MadGraph's ``iseed`` and of ``python_seed``, the seed of
        MadGraph's Python generator. With ``None``, MadGraph chooses ``iseed``
        and the Python generator is seeded from the system.
    run_card : Mapping[str, CardValue]
        Individual settings, each written on one ``set`` line. The event
        count and both seeds belong to the run and are written last.
    madspin : bool
        Whether MadSpin decays the events.

    Returns
    -------
    list[str]
        The ``launch`` command, its switches and the ``set`` lines of the run
        card.

        Shower and detector simulation are switched off, because
        ``DelphesPythia8`` runs them afterwards.

    Raises
    ------
    ValueError
        If `n_events` is not positive or above :data:`MAX_EVENTS`, or a
        setting cannot be written as a single command independent of the event
        count and seeds.
    """
    settings = launch_settings(n_events=n_events, seed=seed, run_card=run_card)
    return [
        f"launch {process_dir}",
        "shower=OFF",
        "detector=OFF",
        "madspin=ON" if madspin else "madspin=OFF",
        "done",
        *(f"set {name} {format_value(value)}" for name, value in settings.items()),
        "done",
    ]
