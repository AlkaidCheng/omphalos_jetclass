"""Cards that can be compared with a reference in a directory."""

from pathlib import Path
from typing import ClassVar, TypeVar

from omphjc.comparison import Difference
from omphjc.exceptions import MissingFileError
from omphjc.formats.card import Card

_InputCardT = TypeVar("_InputCardT", bound="InputCard")


class InputCard(Card):
    """A card with an official reference of the same format.

    Attributes
    ----------
    reference_file_name : str
        The name of the file of the card among the official cards of a
        process, such as ``"run_card.dat"``.
    """

    reference_file_name: ClassVar[str]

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
    def compare_with_reference(
        cls: type[_InputCardT], card: _InputCardT | None, reference_dir: Path
    ) -> list[Difference]:
        """Compare a selected card with the reference in `reference_dir`.

        A missing card on one side gives a single difference for the
        whole card. When both cards exist, prefix each differing item
        with the format name.
        """
        reference = cls.reference(reference_dir)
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
