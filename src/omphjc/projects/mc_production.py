"""MCProduction, the project of a Monte Carlo production that omphjc runs."""

from pathlib import Path
from typing import ClassVar

from omphjc.config_paths import user_home_dir
from omphjc.formats.yaml_file import YAMLFile
from omphjc.processes import CatalogueFile, ProcessSpec, read_catalogue
from omphjc.projects.project import Project
from omphjc.projects.registry import ProjectRegistry


class MCProduction(Project[CatalogueFile]):
    """A Monte Carlo production: a project whose configuration is a process catalogue.

    The jobs of the production generate, shower and simulate the processes of
    the catalogue (:mod:`omphjc.jobs`). The project keeps its copy of the
    catalogue as ``catalogue.yaml``, and a relative path in the copy resolves
    against the directory that the catalogue came from.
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
        """Refuse a file that is not a catalogue before it is copied.

        Raises
        ------
        CatalogueError
            If the file is not a catalogue (:func:`omphjc.processes.read_catalogue`).
        """
        read_catalogue(source_path)

    def processes(self) -> dict[str, ProcessSpec]:
        """Return the processes of the production's copy of the catalogue, by name.

        Raises
        ------
        ChangedConfigurationError
            If the copy has changed since the production was made.
        """
        return self.configuration().processes(self.source_dir)
