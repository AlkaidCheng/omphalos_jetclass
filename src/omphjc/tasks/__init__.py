"""The task classes of omphjc, one for each piece of work that a job is made of.

A task class states its stage and its tool, holds its parameters and makes its
files (:class:`omphjc.jobs.task.Task`):

- :class:`MadGraphGeneration` generates the parton-level events;
- :class:`PythiaShower` showers the generated events;
- :class:`DelphesSimulation` simulates the detector on the showered events.

Each class is a member of the family of its stage: :class:`GenerationTask`,
:class:`ShowerTask` and :class:`SimulationTask`. A family states what its tasks
read, and an input reads from a task of a family, whatever its tool. The
families derive from :class:`MCProductionTask`, which holds what a task class
states about the catalogue.

Importing this package registers the three classes
(:data:`omphjc.jobs.task_registry.TASK_REGISTRY`). The registry imports the package
itself when a job needs the class of a task that it finds on disk
(:meth:`omphjc.jobs.task_registry.TaskRegistry.get`).
"""

from omphjc.tasks.delphes_simulation import DelphesSimulation
from omphjc.tasks.families import GenerationTask, ShowerTask, SimulationTask
from omphjc.tasks.madgraph_generation import MadGraphGeneration
from omphjc.tasks.mc_production_task import MCProductionTask
from omphjc.tasks.pythia_shower import PythiaShower

__all__ = [
    "DelphesSimulation",
    "GenerationTask",
    "MCProductionTask",
    "MadGraphGeneration",
    "PythiaShower",
    "ShowerTask",
    "SimulationTask",
]
