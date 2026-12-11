"""The registry of the task classes, by the stage and the tool of each."""

from importlib.metadata import entry_points
from typing import ClassVar, TypeVar

from omphjc.jobs.identity import TaskIdentity
from omphjc.jobs.task import Task

_TaskT = TypeVar("_TaskT", bound=Task)


class TaskRegistry:
    """The classes of the tasks, by the stage and the tool of each.

    A job finds the class of a task on disk here, from the identity in its
    record. A class is registered where it is defined::

        @TASK_REGISTRY.register
        @dataclass(frozen=True, kw_only=True)
        class PythiaShower(Task): ...

    A package names the module that defines its task classes as an entry
    point of the group ``omphjc.tasks``, as omphjc does for
    :mod:`omphjc.tasks` in its ``pyproject.toml``::

        [project.entry-points."omphjc.tasks"]
        omphjc = "omphjc.tasks"

    :meth:`get` imports these modules when it is asked for a class that is
    not registered, so a task can be read from its record before the module
    of its class is imported. :meth:`classes` imports them before it lists
    the classes.
    """

    entry_point_group: ClassVar[str] = "omphjc.tasks"

    def __init__(self) -> None:
        self._classes: dict[tuple[str, str], type[Task]] = {}

    def register(self, task_class: type[_TaskT]) -> type[_TaskT]:
        """Register `task_class` under its stage and its tool, and return it.

        Raises
        ------
        ValueError
            If another class is registered for the same stage and tool.
        """
        key = (task_class.stage.name, task_class.tool)
        registered_class = self._classes.setdefault(key, task_class)
        if registered_class is not task_class:
            raise ValueError(
                f"The tasks of stage {key[0]!r} and tool {key[1]!r} already have "
                f"the class {registered_class.__name__}, so "
                f"{task_class.__name__} cannot be registered for them"
            )
        return task_class

    def classes(self) -> list[type[Task]]:
        """Return the registered classes, in the order in which they were registered.

        The modules that the entry points of the group ``omphjc.tasks`` name
        are imported first, so the classes of every installed package are
        listed.

        Raises
        ------
        ImportError
            If one of those entry points cannot be loaded.
        """
        self._import_entry_points()
        return list(self._classes.values())

    def get(self, identity: TaskIdentity) -> type[Task]:
        """Return the class registered for the stage and the tool of `identity`.

        If no class is registered for them, the modules that the entry points
        of the group ``omphjc.tasks`` name are imported first.

        Raises
        ------
        ImportError
            If one of those entry points cannot be loaded.
        ValueError
            If no class is registered for them after that.
        """
        key = (identity.stage, identity.tool)
        if key not in self._classes:
            self._import_entry_points()
        try:
            return self._classes[key]
        except KeyError:
            raise ValueError(
                f'No task class is registered for the stage "{identity.stage}" '
                f'and the tool "{identity.tool}". Install the package that '
                "defines it, or import the module of the class first."
            ) from None

    def _import_entry_points(self) -> None:
        """Import the module that each entry point of the group names.

        Each module registers its classes when it is imported. A module
        imported before is not imported again.
        """
        for entry_point in entry_points(group=self.entry_point_group):
            try:
                entry_point.load()
            # Loading runs the code of another package, which may raise any error.
            except Exception as error:
                raise ImportError(
                    f'Cannot load "{entry_point.value}", which the entry point '
                    f'"{entry_point.name}" of the group "{self.entry_point_group}" '
                    f"names: {error}. Repair or uninstall the package that "
                    "declares the entry point."
                ) from error


TASK_REGISTRY = TaskRegistry()
"""The registry of the task classes."""
