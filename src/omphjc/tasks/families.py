"""The families of tasks: one abstract class for the tasks of each stage.

A task class is a member of the family of its stage, such as
:class:`ShowerTask` for a shower with Pythia or with another tool. The family
states the stage of its tasks and what they read; each class of the family
gives what it makes. An input reads an output of a family, such as the events
of :class:`ShowerTask` (:class:`omphjc.jobs.task_input.UpstreamInput`), so a
simulation reads a shower whatever tool made it.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar

from omphjc.jobs.task import EVENTS_INPUT, EVENTS_OUTPUT, Task
from omphjc.jobs.task_input import TaskInput, UpstreamInput
from omphjc.stages import GENERATE_STAGE, SHOWER_STAGE, SIMULATE_STAGE, Stage


@dataclass(frozen=True, kw_only=True)
class GenerationTask(Task):
    """A task that generates the parton-level events of a job."""

    stage: ClassVar[Stage] = GENERATE_STAGE


@dataclass(frozen=True, kw_only=True)
class ShowerTask(Task):
    """A task that showers the LHE events of the generation of its job."""

    stage: ClassVar[Stage] = SHOWER_STAGE
    # A family is abstract: an input only tests a task with isinstance, so mypy's
    # rule against passing an abstract class as type[Task] does not apply.
    requires: ClassVar[Mapping[str, TaskInput]] = {
        EVENTS_INPUT: UpstreamInput(
            task=GenerationTask,  # type: ignore[type-abstract]
            name=EVENTS_OUTPUT,
        )
    }


@dataclass(frozen=True, kw_only=True)
class SimulationTask(Task):
    """A task that simulates the detector on the showered events of its job."""

    stage: ClassVar[Stage] = SIMULATE_STAGE
    requires: ClassVar[Mapping[str, TaskInput]] = {
        EVENTS_INPUT: UpstreamInput(
            task=ShowerTask,  # type: ignore[type-abstract]
            name=EVENTS_OUTPUT,
        )
    }
