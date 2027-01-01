"""The import rules between omphjc's layers, tested module by module.

Every module is parsed and its ``omphjc`` imports, at any depth of its code,
are compared with the rules below; the tables of accepted imports are exact, so
an accepted import that no longer occurs fails too and is removed. The
imports that run when a module is loaded form no cycle.
"""

import ast
import subprocess
import sys
import textwrap
from graphlib import TopologicalSorter
from pathlib import Path

import pytest

import omphjc

PACKAGE_DIR = Path(omphjc.__file__).parent

# Modules and packages any layer may import: they run programs, say what is at a
# path and open files, guard paths, stamp outputs, lock files, beat heartbeats,
# compare values, validate numbers, hold sets of integers, read versions, conda
# environments and ROOT files, describe the software that a task uses, define the file formats that no tool owns, the
# schemas and the errors that several modules raise, and know no catalogue,
# event format, tool, stage or command.
SHARED_MODULES = (
    "omphjc.comparison",
    "omphjc.conda_environment",
    "omphjc.config_paths",
    "omphjc.exceptions",
    "omphjc.file_access",
    "omphjc.file_lock",
    "omphjc.filetree",
    "omphjc.formats",
    "omphjc.heartbeat",
    "omphjc.integer_ranges",
    "omphjc.numeric",
    "omphjc.programs",
    "omphjc.root_files",
    "omphjc.root_io",
    "omphjc.safe_paths",
    "omphjc.stamps",
    "omphjc.schema",
    "omphjc.software",
    "omphjc.version",
)

# The catalogue can import a tool's configuration schema. Reading that
# schema must not load any of the tool's readers or script writers.
CATALOGUE_TOOL_IMPORTS = {
    ("omphjc.processes.catalogue", "omphjc.tools.delphes.config"),
    ("omphjc.processes.catalogue", "omphjc.tools.madgraph.config"),
    ("omphjc.processes.catalogue", "omphjc.tools.pythia.config"),
}

# The layers that know a stage: the stage classes, the jobs with the base class
# of their tasks, and the task classes.
STAGE_LAYERS = ("omphjc.stages", "omphjc.jobs", "omphjc.tasks")

# The project layer: the projects, which hold the jobs, and the base class of the
# JSON files that a project and its jobs keep.
PROJECT_LAYER = "omphjc.projects"

# The one module of the project layer that knows the catalogue: the kind of
# project that omphjc makes, an MC production.
PROJECT_CATALOGUE_IMPORTS = {
    ("omphjc.projects.mc_production", "omphjc.processes"),
}

# The MC production makes and finds its jobs and their tasks. The jobs layer
# imports the project layer, so the production imports these modules inside its
# methods, or for type checking only.
PROJECT_JOBS_IMPORTS = {
    ("omphjc.projects.mc_production", "omphjc.jobs.identity"),
    ("omphjc.projects.mc_production", "omphjc.jobs.job"),
    ("omphjc.projects.mc_production", "omphjc.jobs.task"),
}

# The one module of the jobs layer that imports the catalogue: a job holds the
# catalogue's entry of its process.
JOBS_CATALOGUE_IMPORTS = {
    ("omphjc.jobs.job", "omphjc.processes.catalogue"),
}

# The modules omphjc.events may import besides its own: the event-file
# contracts know no tool, stage or command.
EVENTS_IMPORTS = (
    "omphjc.exceptions",
    "omphjc.formats",
    "omphjc.numeric",
    "omphjc.root_files",
    "omphjc.root_io",
)

ARRAY_LIBRARIES = ("awkward", "numpy", "uproot")


def _module_name(path: Path) -> str:
    parts = path.relative_to(PACKAGE_DIR.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _parsed_modules() -> dict[str, ast.Module]:
    modules = {}
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        if path.relative_to(PACKAGE_DIR).parts[0] == "config":
            continue
        modules[_module_name(path)] = ast.parse(path.read_text(encoding="utf-8"))
    return modules


def _omphjc_imports(tree: ast.Module) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            if node.module == "omphjc":
                imported.update(f"omphjc.{item.name}" for item in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return {name for name in imported if _within(name, "omphjc")}


def _within(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def _is_shared(module: str) -> bool:
    return any(_within(module, shared) for shared in SHARED_MODULES)


MODULES = _parsed_modules()
IMPORTS = {name: _omphjc_imports(tree) for name, tree in MODULES.items()}
TOOL_PACKAGES = sorted(
    name for name in MODULES if _within(name, "omphjc.tools") and name.count(".") <= 2
)


def _tool_of(module: str) -> str:
    return ".".join(module.split(".")[:3])


def test_the_imports_that_run_when_a_module_is_loaded_form_no_cycle() -> None:
    dependencies: dict[str, set[str]] = {}
    for name, tree in MODULES.items():
        imported: set[str] = set()
        for statement in tree.body:
            if isinstance(statement, ast.ImportFrom) and statement.module:
                imported.add(statement.module)
                imported.update(
                    f"{statement.module}.{item.name}" for item in statement.names
                )
            elif isinstance(statement, ast.Import):
                imported.update(item.name for item in statement.names)
        dependencies[name] = imported.intersection(MODULES)
    TopologicalSorter(dependencies).prepare()


def test_an_upstream_input_reads_its_task_class_when_its_module_is_loaded_first() -> (
    None
):
    code = textwrap.dedent("""
        from typing import get_type_hints

        from omphjc.jobs.task_input import UpstreamInput
        from omphjc.jobs.task import Task

        assert get_type_hints(UpstreamInput)["task"] == type[Task]
        """)
    subprocess.run([sys.executable, "-c", code], check=True)


def test_modules_use_absolute_imports() -> None:
    relative = sorted(
        name
        for name, tree in MODULES.items()
        if any(
            isinstance(node, ast.ImportFrom) and node.level for node in ast.walk(tree)
        )
    )
    assert relative == []


@pytest.mark.parametrize("package", TOOL_PACKAGES)
def test_a_tool_package_imports_only_its_own_modules(package: str) -> None:
    assert {name for name in IMPORTS[package] if not _within(name, package)} == set()


def test_tools_are_independent_of_adapters_and_the_workflow() -> None:
    reaches = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.tools")
        for target in targets
        if any(
            _within(target, layer)
            for layer in (
                "omphjc.adapters",
                PROJECT_LAYER,
                "omphjc.processes",
                "omphjc.jobs",
                "omphjc.tasks",
                "omphjc.cli",
            )
        )
    }
    assert reaches == set()


def test_a_tool_imports_no_other_tool() -> None:
    crossings = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.tools")
        for target in targets
        if _within(target, "omphjc.tools") and _tool_of(target) != _tool_of(name)
    }
    assert crossings == set()


def test_the_matching_adapter_only_needs_madgraph_config_and_shared_code() -> None:
    imports = IMPORTS["omphjc.adapters.madgraph_pythia"]
    assert {target for target in imports if not _is_shared(target)} == {
        "omphjc.tools.madgraph.config"
    }


def test_shared_modules_and_the_catalogue_keep_their_import_boundaries() -> None:
    importers = [
        name
        for name in IMPORTS
        if _is_shared(name) or _within(name, "omphjc.processes")
    ]
    reaches = {
        (name, target)
        for name in importers
        for target in IMPORTS[name]
        if any(
            _within(target, layer)
            for layer in (
                "omphjc.adapters",
                "omphjc.tools",
                PROJECT_LAYER,
                *STAGE_LAYERS,
                "omphjc.cli",
            )
        )
    }
    assert reaches == CATALOGUE_TOOL_IMPORTS


def test_tool_configuration_schemas_only_import_shared_modules() -> None:
    for _, module in CATALOGUE_TOOL_IMPORTS:
        assert all(_is_shared(target) for target in IMPORTS[module])


def test_shared_modules_import_no_catalogue_and_no_event_file() -> None:
    reaches = {
        (name, target)
        for name in IMPORTS
        if _is_shared(name)
        for target in IMPORTS[name]
        if _within(target, "omphjc.processes") or _within(target, "omphjc.events")
    }
    assert reaches == set()


def test_the_event_files_import_only_their_own_and_four_shared_modules() -> None:
    reaches = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.events")
        for target in targets
        if not _within(target, "omphjc.events")
        and not any(_within(target, allowed) for allowed in EVENTS_IMPORTS)
    }
    assert reaches == set()


def test_the_stage_classes_import_nothing_of_omphjc() -> None:
    assert IMPORTS["omphjc.stages"] == set()


def test_the_shared_errors_import_nothing_of_omphjc() -> None:
    assert IMPORTS["omphjc.exceptions"] == set()


def test_the_checks_of_paths_import_only_the_shared_errors() -> None:
    assert IMPORTS["omphjc.file_access"] == {"omphjc.exceptions"}


def test_the_project_layer_imports_no_stage_task_or_command() -> None:
    reaches = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, PROJECT_LAYER)
        for target in targets
        if any(
            _within(target, layer)
            for layer in ("omphjc.stages", "omphjc.tasks", "omphjc.cli")
        )
    }
    assert reaches == set()


def test_the_project_layer_imports_no_tool() -> None:
    crossings = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, PROJECT_LAYER)
        for target in targets
        if _within(target, "omphjc.tools")
    }
    assert crossings == set()


def test_the_project_layer_imports_the_jobs_only_where_accepted() -> None:
    crossings = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, PROJECT_LAYER)
        for target in targets
        if _within(target, "omphjc.jobs")
    }
    assert crossings == PROJECT_JOBS_IMPORTS


def test_importing_the_project_layer_loads_no_job_module() -> None:
    loaded = _loaded_after("import omphjc.projects")
    assert {name for name in loaded if _within(name, "omphjc.jobs")} == set()


def test_the_project_layer_imports_the_catalogue_only_where_accepted() -> None:
    crossings = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, PROJECT_LAYER)
        for target in targets
        if _within(target, "omphjc.processes")
    }
    assert crossings == PROJECT_CATALOGUE_IMPORTS


def test_the_jobs_layer_imports_no_task_class_and_no_command() -> None:
    reaches = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.jobs")
        for target in targets
        if _within(target, "omphjc.tasks") or _within(target, "omphjc.cli")
    }
    assert reaches == set()


def test_the_jobs_layer_imports_the_catalogue_only_where_accepted() -> None:
    crossings = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.jobs")
        for target in targets
        if _within(target, "omphjc.processes")
    }
    assert crossings == JOBS_CATALOGUE_IMPORTS


def test_the_task_classes_import_no_command() -> None:
    reaches = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.tasks")
        for target in targets
        if _within(target, "omphjc.cli")
    }
    assert reaches == set()


def test_the_jobs_layer_imports_no_tool() -> None:
    reaches = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.jobs")
        for target in targets
        if _within(target, "omphjc.tools")
    }
    assert reaches == set()


def test_the_validation_imports_no_stage_and_no_command() -> None:
    reaches = {
        (name, target)
        for name, targets in IMPORTS.items()
        if _within(name, "omphjc.validation")
        for target in targets
        if any(_within(target, layer) for layer in (*STAGE_LAYERS, "omphjc.cli"))
    }
    assert reaches == set()


def _loaded_after(statement: str) -> set[str]:
    """Return the modules a fresh interpreter holds after running `statement`."""
    code = f"import sys\n{statement}\nprint('\\n'.join(sys.modules))"
    result = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    return set(result.stdout.split())


def test_importing_the_tools_package_loads_no_tool() -> None:
    loaded = _loaded_after("import omphjc.tools")
    assert {name for name in loaded if _within(name, "omphjc.tools")} == {
        "omphjc.tools"
    }


@pytest.mark.parametrize(
    "module",
    [
        "omphjc.events",
        "omphjc.events.formats",
        "omphjc.events.stable_particles",
        "omphjc.numeric",
    ],
)
def test_the_event_file_contracts_load_no_array_library(module: str) -> None:
    loaded = _loaded_after(f"import {module}")
    assert {name for name in loaded if name.split(".")[0] in ARRAY_LIBRARIES} == set()


@pytest.mark.parametrize(
    "module",
    [
        "omphjc.root_io",
        "omphjc.root_files",
        "omphjc.events.delphes_root",
        "omphjc.tasks",
    ],
)
def test_the_classes_of_root_files_load_no_array_library(module: str) -> None:
    loaded = _loaded_after(f"import {module}")
    assert {name for name in loaded if name.split(".")[0] in ARRAY_LIBRARIES} == set()


def test_the_commands_load_no_array_library() -> None:
    loaded = _loaded_after("import omphjc.cli.main")
    assert {name for name in loaded if name.split(".")[0] in ARRAY_LIBRARIES} == set()


@pytest.mark.parametrize(
    "arguments", [["--help"], ["processes"], ["check-cards"]], ids=lambda a: a[0]
)
def test_a_command_that_runs_no_stage_loads_no_array_library(
    arguments: list[str],
) -> None:
    statement = (
        "import contextlib, io\n"
        "from omphjc.cli import cli\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        f"    cli({arguments!r}, standalone_mode=False)"
    )
    loaded = _loaded_after(statement)
    assert {name for name in loaded if name.split(".")[0] in ARRAY_LIBRARIES} == set()


def test_the_catalogue_loads_only_tool_configuration() -> None:
    loaded = _loaded_after("import omphjc.processes")
    tools = {name for name in loaded if _within(name, "omphjc.tools")}
    expected = {"omphjc.tools"}
    for _, module in CATALOGUE_TOOL_IMPORTS:
        expected.update((module, module.rpartition(".")[0]))
    assert tools == expected


def test_the_run_card_loads_no_catalogue_or_other_tool() -> None:
    loaded = _loaded_after("import omphjc.tools.madgraph.run_card")
    assert not any(_within(name, "omphjc.processes") for name in loaded)
    assert {name for name in loaded if _within(name, "omphjc.tools")} == {
        "omphjc.tools",
        "omphjc.tools.madgraph",
        "omphjc.tools.madgraph.config",
        "omphjc.tools.madgraph.run_card",
    }


def test_the_pythia_writer_loads_no_catalogue_or_other_tool() -> None:
    loaded = _loaded_after("from omphjc.tools.pythia.cmnd import PythiaCmnd")
    assert not any(_within(name, "omphjc.processes") for name in loaded)
    assert {name for name in loaded if name.startswith("omphjc.tools.")} == {
        "omphjc.tools.pythia",
        "omphjc.tools.pythia.cmnd",
    }


def test_importing_the_madgraph_pythia_adapter_loads_no_catalogue_or_workflow() -> None:
    loaded = _loaded_after("import omphjc.adapters.madgraph_pythia")
    layers = ("omphjc.processes", PROJECT_LAYER, *STAGE_LAYERS, "omphjc.cli")
    reaches = {name for name in loaded for layer in layers if _within(name, layer)}
    assert reaches == set()


def test_the_parnassus_input_is_written_without_a_hepmc3_binding() -> None:
    loaded = _loaded_after("import omphjc.tools.parnassus.hepmc_input")
    assert "omphjc.tools.parnassus._hepmc_ascii" in loaded
    roots = {name.split(".")[0] for name in loaded}
    assert roots.isdisjoint({"pyhepmc", "pyHepMC3"})
