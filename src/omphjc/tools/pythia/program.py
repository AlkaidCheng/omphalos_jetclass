"""DELPHES_PYTHIA8, the program that showers the events."""

from omphjc.conda_environment import CondaVersionSource
from omphjc.programs import Program

# conda-forge builds Delphes with Pythia 8, so its package provides
# DelphesPythia8 (https://anaconda.org/conda-forge/delphes). The program loads
# the library of the package pythia8 of the same environment
# (https://anaconda.org/conda-forge/pythia8), which the record of delphes
# requires.
_DELPHES_PACKAGE = "delphes"
_PYTHIA_PACKAGE = "pythia8"
_INSTALLATION = f"conda install -c conda-forge {_DELPHES_PACKAGE}"

DELPHES_PYTHIA8 = Program(
    name="DelphesPythia8",
    software="Delphes built with Pythia 8",
    installation=_INSTALLATION,
    version_sources=(
        CondaVersionSource({"Delphes": _DELPHES_PACKAGE, "Pythia 8": _PYTHIA_PACKAGE}),
    ),
)
"""Showers events with Pythia 8 and writes them with a Delphes card."""
