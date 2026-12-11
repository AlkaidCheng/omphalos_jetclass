"""MadGraph's program, MG5_AMC, and the source of its version."""

from dataclasses import dataclass
from pathlib import Path

from omphjc.exceptions import FileReadError
from omphjc.programs import Program, VersionSource
from omphjc.tools.madgraph.version_file import MadGraphVersionFile

# The name that MadGraph's own pages give the software
# (https://launchpad.net/mg5amcnlo).
_SOFTWARE = "MadGraph5_aMC@NLO"


@dataclass(frozen=True)
class MadGraphVersionSource(VersionSource):
    """The ``madgraph/VERSION`` file of an installation of MadGraph."""

    def read_versions(self, program_path: Path) -> dict[str, str]:
        """Return the version of MadGraph that the file states.

        The file is that of the installation of `program_path`
        (:meth:`MadGraphVersionFile.path_for_program`). The mapping is empty
        when the file cannot be read or states no version.
        """
        version_path = MadGraphVersionFile.path_for_program(program_path)
        try:
            version = MadGraphVersionFile.read(version_path).version
        except FileReadError:
            return {}
        return {} if version is None else {_SOFTWARE: version}


# MadGraph is not on conda-forge at the version omphjc needs
# (https://anaconda.org/conda-forge/mg5amcnlo stops at 3.5.7), so it comes from
# its own release.
MG5_AMC = Program(
    name="mg5_aMC",
    software=_SOFTWARE,
    installation="https://launchpad.net/mg5amcnlo",
    version_sources=(MadGraphVersionSource(),),
)
"""MadGraph's program, which generates the events."""
