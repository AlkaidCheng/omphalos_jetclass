"""The MadSpin card of MadGraph.

A MadSpin card holds one command on each line, with a comment after ``#``.
Its commands set options, define multiparticles, import a model and name the
decay chains; two cards that agree in all four give the same decays.
"""

from dataclasses import dataclass, field
from typing import Any, ClassVar

from omphjc.comparison import Difference
from omphjc.processes.catalogue import ProcessSpec
from omphjc.processes.input_card import InputCard
from omphjc.tools.madgraph.multiparticles import Multiparticles
from omphjc.tools.madgraph.run_card import (
    CardValue,
    format_value,
    parse_value,
    values_equal,
)


def uses_madspin(config: ProcessSpec) -> bool:
    """Return whether to run MadSpin for this process.

    An explicit ``enable_madspin`` takes precedence. Otherwise the
    presence of a MadSpin card enables it.
    """
    if config.enable_madspin is None:
        return config.madspin_card is not None
    return config.enable_madspin


def validate_madspin(spec: ProcessSpec) -> None:
    """Check that the catalogue supplies a card when MadSpin is enabled.

    Raises
    ------
    ValueError
        If ``enable_madspin`` is true and ``madspin_card`` is absent.
    """
    if spec.enable_madspin and spec.madspin_card is None:
        raise ValueError(
            f"Process {spec.name!r} enables MadSpin but has no madspin_card"
        )


@dataclass(frozen=True)
class MadSpinCard(InputCard):
    """The options, multiparticles, model and decay chains of a MadSpin card.

    MadSpin reads five commands (``do_import``, ``do_decay``, ``do_set``,
    ``do_define`` and ``do_launch`` of ``MadSpin/interface_madspin.py``,
    https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/MadSpin/interface_madspin.py#L831-L840,
    #L1082, #L1177, #L1292-L1305 and #L1954). This class holds what the
    first four set:

    - ``set option value`` gives an option its value.
    - ``define`` defines a multiparticle. MadSpin passes the command to
      MadGraph after it has defined the multiparticles of the process
      (#L942-L948), so it is read as a process card reads it.
    - ``import model`` loads another model, and the last such command gives
      the model of the decays. An ``import`` of an event file is left out,
      since MadGraph gives MadSpin the events of the run.
    - ``decay`` names one decay chain, whose labels are those that the
      ``define`` commands leave when MadSpin starts.

    Parameters
    ----------
    options : dict[str, CardValue]
        The value of each option by its name. Each value is converted with
        :func:`omphjc.tools.madgraph.run_card.parse_value`.
    decays : frozenset[str]
        The decay chains. Each chain is written with one space between its
        words.
    multiparticles : Multiparticles, optional
        The multiparticles that the ``define`` commands of the card leave. A
        label that the card does not define is kept as it is written, since
        its members come from the process. Defaults to none.
    model : str or None, optional
        What the last ``import model`` command names: the model and, when it
        has one, the parameter card, with one space between them. ``None``
        for a card that imports no model, the default.
    """

    format_name: ClassVar[str] = "madspin_card"
    format_title: ClassVar[str] = "MadSpin card"
    record_version: ClassVar[int] = 2
    reference_file_name: ClassVar[str] = "madspin_card.dat"
    card_name: ClassVar[str] = "madspin_card"
    file_name: ClassVar[str] = "madspin_card.dat"

    options: dict[str, CardValue]
    decays: frozenset[str]
    multiparticles: Multiparticles = field(
        default_factory=lambda: Multiparticles(members={})
    )
    model: str | None = None

    @classmethod
    def from_text(cls, text: str) -> "MadSpinCard":
        """Return the settings of a card given as text.

        Raises
        ------
        ValueError
            If the card holds a ``define`` command that MadGraph refuses
            whatever the model (:meth:`Multiparticles.from_definitions`).
        """
        options = {}
        decays = set()
        definitions = []
        model = None
        for line in text.splitlines():
            command, *args = line.split("#", 1)[0].split() or [""]
            if command == "set" and len(args) >= 2:
                options[args[0]] = parse_value(" ".join(args[1:]))
            elif command == "define":
                definitions.append(" ".join(args))
            elif command == "import" and args[:1] == ["model"]:
                model = " ".join(args[1:])
            elif command == "decay":
                decays.add(" ".join(args))
        return cls(
            options=options,
            decays=frozenset(decays),
            multiparticles=Multiparticles.from_definitions(definitions),
            model=model,
        )

    @classmethod
    def from_process(cls, spec: ProcessSpec) -> "MadSpinCard | None":
        """Read the MadSpin card, or return `None` when MadSpin is disabled.

        Raises
        ------
        ValueError
            If the entry enables MadSpin without specifying a card.
        MissingFileError
            If the specified card is missing.
        UnreadableFileError
            If the path is not a regular file or cannot be read.
        InvalidFileError
            If the card is not valid UTF-8 or its contents are invalid.
        """
        if not uses_madspin(spec):
            return None
        validate_madspin(spec)
        return cls.read(spec.resolved_path("madspin_card"))

    def content_record(self) -> dict[str, Any]:
        """Return the options, the multiparticles, the model and the decay chains.

        The decay chains come in sorted order.
        """
        return {
            "options": self.options,
            "multiparticles": self.multiparticles.members,
            "model": self.model,
            "decays": sorted(self.decays),
        }

    def differences(self, reference: "MadSpinCard") -> list[Difference]:
        """Return the differences in the options, multiparticles, model and decays.

        An option is named ``option <name>``, a multiparticle
        ``define <label>`` and the model ``import model``. A decay chain that
        only one card holds is named ``decay``, and the chain is its value.
        """
        differences = [
            *Difference.between_mappings(
                self.options,
                reference.options,
                equal=values_equal,
                text=format_value,
                name="option {}".format,
            ),
            *self.multiparticles.differences(reference.multiparticles),
        ]
        if self.model != reference.model:
            differences.append(Difference("import model", reference.model, self.model))
        differences.extend(
            Difference.between_collections(
                sorted(self.decays), sorted(reference.decays), item="decay"
            )
        )
        return differences
