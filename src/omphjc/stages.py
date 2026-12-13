"""The stages of a job.

A stage is a physics step. The stages so far, in the order a job runs them:

1. the generation, which makes the parton-level events;
2. the shower, which reads the generated events;
3. the detector simulation, which reads the showered events.

A stage can have several tasks in a job, which differ in their tool or in
their tag. The identity of a task names its stage
(:class:`omphjc.jobs.identity.TaskIdentity`).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Stage:
    """A physics step of a job, such as the parton shower.

    Parameters
    ----------
    name : str
        The name of the stage, which is also the name of the group of its
        commands, such as ``omphjc shower``.
    """

    name: str


GENERATE_STAGE = Stage("generate")
"""The generation of parton-level events, the first stage of a job."""

SHOWER_STAGE = Stage("shower")
"""The parton shower of a job, which reads the generated events."""

SIMULATE_STAGE = Stage("simulate")
"""The detector simulation of a job, which reads the showered events."""
