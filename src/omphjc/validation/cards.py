"""Compare each configured sample with its official reference cards."""

from collections.abc import Iterable

from omphjc.comparison import Difference
from omphjc.processes.catalogue import ProcessSpec, default_catalogue
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.run_card import RunCard


def compare_process(spec: ProcessSpec) -> list[Difference]:
    """Return every difference between `spec` and its reference cards.

    Compare the run, process and MadSpin cards in that order. Resolve the
    reference directory once for the whole comparison.

    Raises
    ------
    ValueError
        If `spec` has no reference cards or the configuration is invalid.
    """
    if spec.reference_cards is None:
        raise ValueError(f"Process {spec.name!r} has no reference cards")
    reference_dir = spec.resolved_path("reference_cards")
    config = spec.madgraph
    run = process = madspin = None
    if config is not None:
        place = f"{spec.catalogue_key}.madgraph"
        run = RunCard.from_config(config, place=place)
        process = ProcCard.from_config(config, base_dir=spec.base_dir, place=place)
        madspin = MadSpinCard.from_config(config, base_dir=spec.base_dir, place=place)
    return [
        *RunCard.compare_with_reference(run, reference_dir),
        *ProcCard.compare_with_reference(process, reference_dir),
        *MadSpinCard.compare_with_reference(madspin, reference_dir),
    ]


def compare_all(
    specs: Iterable[ProcessSpec] | None = None,
) -> dict[str, list[Difference]]:
    """Return the differences of every process that has reference cards.

    The result maps the name of a process to its differences, in the order
    of the catalogue. A process that matches its reference cards is absent
    from the result, so an empty result means that every compared process
    matches. Without `specs`, the processes of the default catalogue are
    compared.
    """
    differences = {}
    for spec in default_catalogue().values() if specs is None else specs:
        if spec.reference_cards is None:
            continue
        if process_differences := compare_process(spec):
            differences[spec.name] = process_differences
    return differences
