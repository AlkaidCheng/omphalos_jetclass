"""MadGraphProgram, the class of MadGraph's program, and that program, MG5_AMC."""

from pathlib import Path

from omphjc.programs import Program
from omphjc.tools.madgraph.version_file import MadGraphVersionFile


class MadGraphProgram(Program):
    """A program of MadGraph, which states its version in its installation."""

    def read_versions(self, program_path: Path) -> dict[str, str]:
        """Return the version of MadGraph that the ``madgraph/VERSION`` file states.

        The file is that of the installation of `program_path`
        (:meth:`MadGraphVersionFile.path_for_program`). The mapping is empty
        when the file cannot be read or states no version.
        """
        version_path = MadGraphVersionFile.path_for_program(program_path)
        try:
            version = MadGraphVersionFile.read(version_path).version
        except (OSError, ValueError):
            return {}
        return {} if version is None else {self.software: version}


# MadGraph is not on conda-forge at the version omphjc needs
# (https://anaconda.org/conda-forge/mg5amcnlo stops at 3.5.7), so it comes from
# its own release.
MG5_AMC = MadGraphProgram(
    name="mg5_aMC",
    software="MadGraph5_aMC@NLO",
    installation="https://launchpad.net/mg5amcnlo",
)
"""MadGraph's program, which generates the events."""
