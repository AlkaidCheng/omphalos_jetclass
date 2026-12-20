"""MadGraph process definitions and configuration defaults."""

from collections.abc import Mapping
from typing import Any

from omphjc.schema import (
    DirectoryPathField,
    FilePathField,
    Schema,
    field,
    key_path,
    place_subject,
)


class MadGraphProcess(Schema):
    """The model, multiparticle definitions and process expressions for MadGraph.

    Parameters
    ----------
    model : str
        Model name with an optional restriction, such as ``heft-ckm``.
    define : tuple of str, optional
        Multiparticle definitions without the ``define`` prefix. Shared
        definitions precede those of the individual sample.
    generate : tuple of str
        Process expressions in order, without command prefixes. MadGraph
        uses ``generate`` for the first and ``add process`` for the rest.
    """

    model: str
    define: tuple[str, ...] = ()
    generate: tuple[str, ...]

    @property
    def model_base(self) -> str:
        """The model directory name, without the restriction suffix."""
        return self.model.partition("-")[0]

    @property
    def jet_count(self) -> int:
        """The most ``j`` labels in the final state of any hard process.

        Count each process expression separately, excluding decay chains and
        process tags. For example, ``p p > z j, z > j j`` counts as one jet.
        An empty set of expressions gives zero.
        """
        maximum = 0
        for expression in self.generate:
            hard_process = expression.partition(",")[0].partition("@")[0]
            final_state = hard_process.partition(">")[2]
            maximum = max(maximum, final_state.split().count("j"))
        return maximum


class MadGraphConfig(Schema):
    """The MadGraph process, launch settings and input paths for a sample.

    The schema checks the field types. Each consumer validates the values
    it uses and supplies a base directory for relative paths.

    Parameters
    ----------
    process : MadGraphProcess
        A mapping can give ``model``, ``define`` and ``generate`` directly
        beside ``run_card`` or group them in a ``process`` block. Use one layout
        per block. Dictionary export uses the flat layout by default.
    run_card : mapping, optional
        Launch settings merged by name and, for particle cuts, by PDG code.
    models_dir : DirectoryPathField, optional
        Parent of local model directories. Defaults to ``models``.
    madspin_card : FilePathField or None, optional
        Card for decaying the generated events with MadSpin.
    enable_madspin : bool or None, optional
        Whether to run MadSpin. By default, naming a card enables it.
    """

    process: MadGraphProcess = field(flatten=True)
    run_card: Mapping[str, Any] = field(
        default_factory=dict,
        merge=True,
        case_insensitive_keys=True,
        integer_string_keys=True,
    )
    models_dir: DirectoryPathField = field(
        default="models", metadata={"optional_path": True}
    )
    madspin_card: FilePathField | None = None
    enable_madspin: bool | None = None

    @property
    def uses_madspin(self) -> bool:
        """Whether this sample requests MadSpin.

        An explicit ``enable_madspin`` takes precedence. Otherwise, naming
        a MadSpin card enables it.
        """
        if self.enable_madspin is not None:
            return self.enable_madspin
        return self.madspin_card is not None

    def validate_madspin(self, *, place: str = "madgraph") -> FilePathField | None:
        """Return the selected card path, or `None` when MadSpin is disabled.

        Check the choice without opening the card. A generation can supply
        a different input file when it runs.

        Raises
        ------
        ValueError
            If MadSpin is enabled without a card. The message identifies
            the field relative to `place`.
        """
        if not self.uses_madspin:
            return None
        if self.madspin_card is None:
            subject = place_subject(key_path(place, "madspin_card"))
            raise ValueError(f"{subject} is required when MadSpin is enabled")
        return self.madspin_card
