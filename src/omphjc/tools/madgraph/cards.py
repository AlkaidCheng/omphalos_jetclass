"""Write the MadGraph inputs for one process.

Two scripts drive MadGraph:

- The process script holds ``import model``, the multiparticle definitions,
  ``generate`` and ``output``.
- The launch script holds ``launch`` with the run switches, and the ``set``
  lines that fix the run-card values.

The MadSpin card is the file that the catalogue names.
"""

from pathlib import Path

from omphjc.processes.catalogue import ProcessSpec
from omphjc.tools.madgraph.run_card import format_value

PYTHON_SEED_FROM_SYSTEM = -1
"""The ``python_seed`` that leaves Python's generator seeded from the system.

The run card's comment on this setting reads "-1 means use default from
random module":
https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/various/banner.py#L4425.
"""


def model_import_target(spec: ProcessSpec) -> str:
    """Return the argument of ``import model`` for `spec`.

    A model included with the catalogue is imported by its path, so MadGraph
    never downloads it. The restriction suffix is kept when the model has one.
    """
    model_dir = spec.resolved_path("model_dir", required=False)
    if model_dir is None:
        return spec.model
    target = str(model_dir)
    if spec.model_restriction:
        target = f"{target}-{spec.model_restriction}"
    return target


def proc_card_commands(spec: ProcessSpec, *, output_dir: Path) -> list[str]:
    """Return the MadGraph commands that define and output the process.

    Parameters
    ----------
    spec : ProcessSpec
        The process to define.
    output_dir : Path
        Directory MadGraph writes the process into (``output`` argument).
    """
    commands = [f"import model {model_import_target(spec)}"]
    commands.extend(f"define {item}" for item in spec.definitions)
    first, *rest = spec.processes
    commands.append(f"generate {first}")
    commands.extend(f"add process {process}" for process in rest)
    commands.append(f"output {output_dir}")
    return commands


def launch_commands(
    spec: ProcessSpec, *, process_dir: Path, n_events: int, seed: int | None
) -> list[str]:
    """Return the MadGraph commands that generate events for `spec`.

    Parameters
    ----------
    spec : ProcessSpec
        The process to run.
    process_dir : Path
        Directory produced by the process script's ``output``.
    n_events : int
        Number of events to generate.
    seed : int or None
        The value of MadGraph's ``iseed`` and of ``python_seed``, the seed of
        MadGraph's Python generator. With ``None``, MadGraph chooses ``iseed``
        and the Python generator is seeded from the system.

    Returns
    -------
    list[str]
        The ``launch`` command, its switches and the ``set`` lines of the run
        card.

        Shower and detector simulation are switched off, because
        ``DelphesPythia8`` runs them afterwards. MadSpin is switched on only
        for a process that names a MadSpin card.

    Raises
    ------
    ValueError
        If `n_events` is not positive.
    """
    if n_events <= 0:
        raise ValueError(f"n_events must be positive, got {n_events}")
    commands = [
        f"launch {process_dir}",
        "shower=OFF",
        "detector=OFF",
        "madspin=ON" if spec.uses_madspin else "madspin=OFF",
        "done",
        f"set nevents {n_events}",
        f"set iseed {0 if seed is None else seed}",
        f"set python_seed {PYTHON_SEED_FROM_SYSTEM if seed is None else seed}",
    ]
    commands.extend(
        f"set {name} {format_value(value)}" for name, value in spec.run_card.items()
    )
    commands.append("done")
    return commands


def madspin_card_text(spec: ProcessSpec) -> str:
    """Return the MadSpin card of `spec`.

    Raises
    ------
    ValueError
        If the process does not use MadSpin.
    FileNotFoundError
        If the card that the catalogue names is not a file.
    """
    if spec.madspin_card is None:
        raise ValueError(f"Process {spec.name!r} does not use MadSpin")
    return spec.resolved_path("madspin_card").read_text(encoding="utf-8")
