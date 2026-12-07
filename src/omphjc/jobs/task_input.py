"""The inputs of a task: what a class of task declares that it reads."""

import omphjc.jobs.task
from omphjc.formats.file_content import FileContent
from omphjc.schema import Schema


class TaskInput(Schema):
    """A file or a directory that a task reads.

    This is the base class. A class states each input as an object of a
    subclass, such as :class:`UpstreamInput`.
    """

    def validate(self) -> None:
        if type(self) is TaskInput:
            raise TypeError(
                "TaskInput is a base class. Use UpstreamInput or PathInput."
            )


class UpstreamInput(TaskInput):
    """An input that is an output of an upstream task.

    It names the class of the task that makes the file and the name that
    task gives the file, as in ``UpstreamInput(task=ShowerTask, name="events")``.
    When a task is made, its input is bound to the only task of that class in
    its job, unless the task names another
    (:attr:`Task.upstream <omphjc.jobs.task.Task.upstream>`). The file is the
    one that the upstream task recorded under that name.

    Parameters
    ----------
    task : type[Task]
        The class of the task that makes the file. It can be a family, such
        as :class:`omphjc.tasks.ShowerTask` for a shower with any tool.
    name : str
        The name of the file in that task, a key of what it produces
        (:meth:`Task.produces <omphjc.jobs.task.Task.produces>`).
    """

    task: "type[omphjc.jobs.task.Task]"
    name: str


class PathInput(TaskInput):
    """An input given by its path, such as a file that the configuration names.

    The task finds the file when it runs: at the path that
    :attr:`Task.input_paths <omphjc.jobs.task.Task.input_paths>` gives for the
    input, or else at the one that its class gives
    (:meth:`Task.default_input_paths <omphjc.jobs.task.Task.default_input_paths>`). The task reads the file in
    its format and compares its fingerprint on the next request, as it does
    for an output of an upstream task.

    Parameters
    ----------
    format : type[FileContent]
        The class that reads the file. It gives the file's fingerprint.
    required : bool, optional
        Whether the task needs a file for the input. An input that some
        processes lack, such as a MadSpin card, is not required. Defaults to
        ``True``.
    """

    format: type[FileContent]
    required: bool = True
