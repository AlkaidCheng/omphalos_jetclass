"""The file conventions that carry events from one stage to the next.

A format is named by the ``format_name`` of the class that reads it, such as
``"lhe"``. It says how a file is opened and where its particle-level events
are, not which reconstructed collections the file carries: DelphesPythia8's
record of the shower and DelphesROOT's output are both ``delphes_root`` files.

The content of a file in a format is an :class:`EventFileContent`, which gives
the number of events in the file.

A format whose files give the particle record is a :class:`ParticleEventFile`:
an object of it reads the record from its file.
"""

from abc import abstractmethod
from collections.abc import Iterator
from typing import TYPE_CHECKING

from omphjc.formats.file_content import FileContent

if TYPE_CHECKING:
    import awkward as ak


class EventFileContent(FileContent):
    """The parsed content of a file that holds events.

    A subclass is one event format, named by its :attr:`format_name`. It gives
    the number of events, :attr:`n_events`.
    """

    @property
    @abstractmethod
    def n_events(self) -> int:
        """The number of events the file holds."""


class ParticleEventFile(EventFileContent):
    """An event file that gives the particle record of its events.

    A subclass is one event format. An object reads the record from its file
    when asked, all at once or in steps. The record and its fields are
    described in :mod:`omphjc.events.particles`.

    Not every event format is one. Code that needs the particles of an event
    file checks that the content of the file is a ``ParticleEventFile``.
    """

    @abstractmethod
    def read_particles(
        self,
        *,
        entry_start: int = 0,
        entry_stop: int | None = None,
        downcast: bool = True,
    ) -> "ak.Array":
        """Return the particle record of the events in [entry_start, entry_stop).

        Parameters
        ----------
        entry_start, entry_stop : int, int or None, optional
            The events to read. ``None`` reads to the end of the file.
        downcast : bool, optional
            Whether to cast every field to the dtype of the schema. Without
            the cast, each field keeps the dtype that the file stores. The
            values are in the units of the schema in both cases.

        Returns
        -------
        ak.Array
            One record per event (:mod:`omphjc.events.particles`).

        Raises
        ------
        ValueError
            If the range lies outside the file, or a value does not fit the
            schema's dtype when downcasting.
        MissingFileError
            If nothing is at the path of the file.
        UnreadableFileError
            If the path is not a regular file or cannot be read.
        InvalidFileError
            If the file is invalid or does not hold the record. Each format
            states the invalid files that it refuses.
        """

    @abstractmethod
    def iterate_particles(
        self, *, step_size: int | str = "100 MB", downcast: bool = True
    ) -> Iterator["ak.Array"]:
        """Yield the particle record of the file in steps of `step_size`.

        Parameters
        ----------
        step_size : int or str, optional
            Events per step, or a memory size such as ``"100 MB"``.
        downcast : bool, optional
            The same as for :meth:`read_particles`.

        Yields
        ------
        ak.Array
            The records of consecutive events.

        Raises
        ------
        ValueError, MissingFileError, UnreadableFileError, InvalidFileError
            For the reasons that :meth:`read_particles` gives, once the
            iteration starts.
        """
