"""DELPHES_PYTHIA8, the program that showers the events."""

from omphjc.programs import Program

# conda-forge builds Delphes with Pythia 8, so its package provides
# DelphesPythia8 (https://anaconda.org/conda-forge/delphes).
_INSTALLATION = "conda install -c conda-forge delphes"

DELPHES_PYTHIA8 = Program(
    name="DelphesPythia8",
    software="Delphes built with Pythia 8",
    installation=_INSTALLATION,
)
"""Showers events with Pythia 8 and writes them with a Delphes card."""
