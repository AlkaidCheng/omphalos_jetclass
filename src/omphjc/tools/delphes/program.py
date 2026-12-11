"""DELPHES_ROOT, the program of Delphes that simulates the detector."""

from omphjc.conda_environment import CondaVersionSource
from omphjc.programs import Program

# conda-forge builds Delphes with Pythia 8, so its package provides both programs
# of Delphes (https://anaconda.org/conda-forge/delphes).
_CONDA_PACKAGE = "delphes"
_INSTALLATION = f"conda install -c conda-forge {_CONDA_PACKAGE}"

DELPHES_ROOT = Program(
    name="DelphesROOT",
    software="Delphes",
    installation=_INSTALLATION,
    version_sources=(CondaVersionSource({"Delphes": _CONDA_PACKAGE}),),
)
"""Runs the detector card of Delphes on events in a ROOT file."""
