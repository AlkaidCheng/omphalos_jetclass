"""The input cards of a catalogue process.

An input card is a card that a tool reads at the start of a run. The
catalogue states the input cards of a process, and the directory of official
cards of that process holds a reference for each of them. An
:class:`InputCard` class returns both cards of a process and compares them,
which is what ``omphjc check-cards`` reports for that class.
"""

from abc import abstractmethod
from pathlib import Path
from typing import ClassVar, TypeVar

from omphjc.comparison import Difference
from omphjc.exceptions import MissingFileError
from omphjc.formats.card import Card
from omphjc.processes.catalogue import ProcessSpec

_InputCardT = TypeVar("_InputCardT", bound="InputCard")


class InputCard(Card):
    """A card that a tool reads at the start of a run of a catalogue process.

    The official cards of the process hold a reference for the card.

    Attributes
    ----------
    reference_file_name : str
        The name of the file of the card among the official cards of a
        process, such as ``"run_card.dat"``.
    """

    reference_file_name: ClassVar[str]

    @classmethod
    @abstractmethod
    def from_process(cls: type[_InputCardT], spec: ProcessSpec) -> _InputCardT | None:
        """Return the card that the catalogue states for `spec`.

        The result is ``None`` when the process has no card of this class.
        """

    @classmethod
    def reference(cls: type[_InputCardT], reference_dir: Path) -> _InputCardT | None:
        """Return the card of this class among the official cards of a process.

        The card is read from the file :attr:`reference_file_name`. A class
        whose official card needs more than that overrides this method.

        Parameters
        ----------
        reference_dir : Path
            The directory of the official cards of one process.

        Returns
        -------
        InputCard or None
            The official card, or ``None`` when the directory holds no card
            of this class.

        Raises
        ------
        UnreadableFileError
            If the path of the card is not a regular file, such as a directory
            or a named pipe, or cannot be read.
        InvalidFileError
            If the card is not UTF-8 text or not a card of this class.
        """
        path = reference_dir / cls.reference_file_name
        try:
            return cls.read(path)
        except MissingFileError as error:
            # Only the card itself may be absent.
            if error.path != path:
                raise
            return None

    def differences_from_official(
        self: _InputCardT, official: _InputCardT
    ) -> list[Difference]:
        """Return the differences of this card from `official`, an official card.

        By default these are the differences of :meth:`differences`. A class
        overrides this method when its official cards hold more than the
        catalogue states, or say the same thing in other commands.
        """
        return self.differences(official)

    @classmethod
    def compare_with_reference(cls, spec: ProcessSpec) -> list[Difference]:
        """Return the differences between the card of `spec` and its reference.

        The item of each difference starts with :attr:`format_name` and a
        dot. A card that only one side has gives one difference with the item
        ``card``, whose value is :attr:`format_name`.

        Raises
        ------
        ValueError
            If `spec` has no reference cards.
        MissingFileError, UnreadableFileError
            If the directory of reference cards that the catalogue names is
            not a directory.
        """
        if spec.reference_cards is None:
            raise ValueError(f"Process {spec.name!r} has no reference cards")
        card = cls.from_process(spec)
        reference = cls.reference(spec.resolved_path("reference_cards"))
        if card is None and reference is None:
            return []
        if card is None:
            return [Difference("card", cls.format_name, None)]
        if reference is None:
            return [Difference("card", None, cls.format_name)]
        return [
            Difference(f"{cls.format_name}.{d.item}", d.expected, d.actual)
            for d in card.differences_from_official(reference)
        ]
