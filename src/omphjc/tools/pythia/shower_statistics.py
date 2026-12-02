"""What Pythia reports at the end of a shower: its version and its event counts."""

import re
from dataclasses import dataclass

_PYTHIA_VERSION = re.compile(r"This is PYTHIA version\s+(\d+\.\d+)")
# The "sum" line of Pythia's event statistics: tried, selected, accepted.
_STATISTICS_SUM = re.compile(
    r"^\s*\|\s*sum\s*\|\s*(\d+)\s+(\d+)\s+(\d+)\s*\|", re.MULTILINE
)


@dataclass(frozen=True)
class ShowerStatistics:
    """What Pythia reports at the end of a run.

    Pythia names its version in its banner (``Pythia::banner`` in
    ``src/Pythia.cc``) and prints its event statistics when the run ends
    (``ProcessLevel::statistics`` in ``src/ProcessLevel.cc``). The ``sum``
    line of the statistics gives the number of events read, selected and
    accepted. An event that the matching veto rejects is read but not
    accepted.

    Parameters
    ----------
    pythia_version : str
        Pythia's version, from its banner.
    events_read : int
        Events read from the LHE file (Pythia's "tried").
    events_selected : int
        Events that passed Pythia's own selection.
    events_accepted : int
        Events that also passed the user hooks, which include the matching
        veto. These are the events written to the output.
    """

    pythia_version: str
    events_read: int
    events_selected: int
    events_accepted: int

    @classmethod
    def from_log(cls, log_text: str) -> "ShowerStatistics":
        """Read Pythia's version and event counts in `log_text`, the text of a log.

        Raises
        ------
        ValueError
            If the log holds no Pythia banner or no event statistics, as when
            the run did not finish.
        """
        version = _PYTHIA_VERSION.search(log_text)
        if version is None:
            raise ValueError("The log holds no Pythia banner")
        counts = _STATISTICS_SUM.search(log_text)
        if counts is None:
            raise ValueError("The log holds no Pythia event statistics")
        return cls(
            pythia_version=version.group(1),
            events_read=int(counts.group(1)),
            events_selected=int(counts.group(2)),
            events_accepted=int(counts.group(3)),
        )
