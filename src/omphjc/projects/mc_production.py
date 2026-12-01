"""MCProduction, the project of a Monte Carlo production that omphjc runs."""

from pathlib import Path
from typing import ClassVar, NamedTuple

from omphjc.config_paths import user_home_dir
from omphjc.formats.yaml_file import YAMLFile
from omphjc.processes import CatalogueFile, ProcessSpec, read_catalogue
from omphjc.projects.project import CONFIG_DIR_NAME, Project, ProjectRecord
from omphjc.projects.registry import ProjectRegistry


class UncopiedPath(NamedTuple):
    """A path of a catalogue that its project holds no copy of."""

    key: str
    raw_path: str
    reason: str


class MCProduction(Project[CatalogueFile]):
    """The project of a Monte Carlo production, which runs a process catalogue.

    Its jobs generate, shower and simulate the processes of the catalogue
    (:mod:`omphjc.jobs`). The project keeps the catalogue as
    ``config/catalogue.yaml``, with the files and directories that the
    catalogue names beside it, so a relative path of the catalogue leads to
    the project's own files.
    """

    kind: ClassVar[str] = "mc-production"
    configuration_class: ClassVar[type[YAMLFile]] = CatalogueFile
    configuration_file_name: ClassVar[str] = "catalogue.yaml"

    @classmethod
    def registry(cls) -> ProjectRegistry:
        """Return the registry in the user's omphjc directory."""
        return ProjectRegistry(user_home_dir())

    @classmethod
    def _validate_source(cls, source_path: Path) -> None:
        """Refuse a file that the production cannot run, before it is copied.

        Raises
        ------
        CatalogueError
            If the file is not a catalogue (:func:`omphjc.processes.read_catalogue`).
        ValueError
            If a process has the name of an entry of the project directory,
            where the jobs of the process would go.
        """
        entry_names = {CONFIG_DIR_NAME, ProjectRecord.file_name}
        for name in read_catalogue(source_path):
            if name.casefold() in entry_names:
                raise ValueError(
                    f'The process name "{name}" is taken by an entry of the project '
                    f"directory. Rename the process in {source_path}."
                )

    @classmethod
    def _named_paths(cls, source_path: Path) -> list[str]:
        """Return the paths that the catalogue names by a relative path.

        Each process says which of its paths lead to a file or a directory
        (:meth:`omphjc.processes.ProcessSpec.resolved_paths`). An absolute
        path is left out: its file stays where it is.

        Raises
        ------
        FileNotFoundError
            If a process names a path that must exist and does not.
        """
        relative_paths: dict[str, None] = {}
        for spec in read_catalogue(source_path).values():
            resolved = spec.resolved_paths()
            for key, path_field in spec.path_fields().items():
                if key in resolved and not path_field.is_absolute:
                    relative_paths[path_field.raw_path] = None
        return list(relative_paths)

    def uncopied_paths(self) -> list[UncopiedPath]:
        """Return the paths of the catalogue that the project holds no copy of.

        The project reads a path that the catalogue writes as an absolute
        path where it is. It has no copy of a path that leads to no file or
        directory, which only a models directory may do.
        """
        uncopied: dict[UncopiedPath, None] = {}
        for spec in self.processes().values():
            resolved = spec.resolved_paths()
            for key, path_field in spec.path_fields().items():
                if key not in resolved:
                    reason = f"no such {path_field.kind.value}"
                elif path_field.is_absolute:
                    reason = "absolute path, read where it is"
                else:
                    continue
                uncopied[UncopiedPath(key, path_field.raw_path, reason)] = None
        return list(uncopied)

    def processes(self) -> dict[str, ProcessSpec]:
        """Return the processes of the project's catalogue, by name.

        A relative path of the catalogue leads into the ``config`` directory
        of the project.

        Raises
        ------
        ChangedConfigurationError
            If the catalogue has changed since the production was made.
        """
        return self.configuration().processes(self.config_dir)
