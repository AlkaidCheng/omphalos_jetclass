"""DELPHES_ROOT, the program of Delphes that simulates the detector."""

from omphjc.programs import Program

# conda-forge builds Delphes with Pythia 8, so its package provides both programs
# of Delphes (https://anaconda.org/conda-forge/delphes).
_INSTALLATION = "conda install -c conda-forge delphes"

DELPHES_ROOT = Program(
    name="DelphesROOT", software="Delphes", installation=_INSTALLATION
)
"""Runs the detector card of Delphes on events in a ROOT file."""
