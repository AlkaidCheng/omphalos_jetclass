"""The families of tasks: one base class for the tasks of each stage.

A task class is a member of the family of its stage, such as
:class:`ShowerTask` for a shower with Pythia or with another tool. The family
states the stage of its tasks and what they read; each class of the family
gives what it makes. An input reads an output of a family, such as the events
of :class:`ShowerTask` (:class:`omphjc.jobs.task_input.UpstreamInput`), so a
simulation reads a shower whatever tool made it.
"""

from collections.abc import Mapping
from typing import ClassVar

from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT
from omphjc.jobs.task_input import TaskInput, UpstreamInput
from omphjc.stages import GENERATE_STAGE, SHOWER_STAGE, SIMULATE_STAGE, Stage
from omphjc.tasks.mc_production_task import MCProductionTask


class GenerationTask(MCProductionTask):
    """A task that generates the parton-level events of a job."""

    stage: ClassVar[Stage] = GENERATE_STAGE


class ShowerTask(MCProductionTask):
    """A task that showers the LHE events of the generation of its job."""

    stage: ClassVar[Stage] = SHOWER_STAGE
    requires: ClassVar[Mapping[str, TaskInput]] = {
        EVENTS_INPUT: UpstreamInput(
            task=GenerationTask,
            name=EVENTS_OUTPUT,
        )
    }


class SimulationTask(MCProductionTask):
    """A task that simulates the detector on the showered events of its job."""

    stage: ClassVar[Stage] = SIMULATE_STAGE
    requires: ClassVar[Mapping[str, TaskInput]] = {
        EVENTS_INPUT: UpstreamInput(
            task=ShowerTask,
            name=EVENTS_OUTPUT,
        )
    }
