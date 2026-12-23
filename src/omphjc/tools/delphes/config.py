"""Delphes defaults for a sample."""

from omphjc.schema import FilePathField, Schema


class DelphesConfig(Schema):
    """The input configuration for a detector simulation.

    Parameters
    ----------
    detector_card : FilePathField or None, optional
        Detector card to use unless the caller supplies one. A relative
        path starts at the catalogue directory. If neither the caller nor
        the catalogue names a card, the simulation uses the JetClass card.
    """

    detector_card: FilePathField | None = None
