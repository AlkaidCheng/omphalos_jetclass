"""MCProductionTask, the base class of the tasks that omphjc runs."""

from omphjc.jobs.task import Task
from omphjc.processes import ProcessSpec


class MCProductionTask(Task):
    """A task of a job of an MC production.

    The job generates events of one process of the catalogue, and the process's
    entry gives the task its default settings. A method that needs the
    catalogue belongs to this class: :class:`~omphjc.jobs.Task` is the base
    class of any task and does not import the catalogue.

    See Also
    --------
    omphjc.projects.MCProduction : The kind of project that holds these jobs.
    """

    @classmethod
    def validate_process(cls, spec: ProcessSpec) -> None:
        """Refuse a process whose catalogue settings the tasks of the class cannot use.

        ``omphjc project init`` and ``omphjc doctor`` call it for each process
        of the catalogue, so that a mistake there is reported before any task
        runs. The settings are those of a task that is given none of its own.
        The base class accepts every process.

        Parameters
        ----------
        spec : ProcessSpec
            The process as the catalogue describes it.

        Raises
        ------
        ValueError
            If a task would refuse the settings. The message names each key
            relative to the process's entry, such as ``pythia.settings``, so
            that processes with the same problem have the same message.
        """
