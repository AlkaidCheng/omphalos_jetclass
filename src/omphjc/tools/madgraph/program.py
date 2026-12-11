"""MG5_AMC, the program of MadGraph that generates the events."""

from omphjc.programs import Program

# MadGraph is not on conda-forge at the version omphjc needs
# (https://anaconda.org/conda-forge/mg5amcnlo stops at 3.5.7), so it comes from
# its own release.
MG5_AMC = Program(
    name="mg5_aMC",
    software="MadGraph5_aMC@NLO",
    installation="https://launchpad.net/mg5amcnlo",
)
"""MadGraph's program, which generates the events."""
