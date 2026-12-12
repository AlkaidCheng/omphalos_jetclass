import json
import os
import re
from pathlib import Path

import pytest

from omphjc.exceptions import FileReadError, MissingFileError, UnreadableFileError
from omphjc.projects import ProjectRegistry
from omphjc.projects.registry import RegistryEntry


def test_a_registered_project_is_listed_with_its_directory(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    assert registry.entries() == {}
    registry.register("hbb", tmp_path / "runs" / "hbb")
    registry.register("dev", tmp_path / "dev")
    assert registry.entries() == {
        "dev": tmp_path / "dev",
        "hbb": tmp_path / "runs" / "hbb",
    }
    entry_path = tmp_path / "home" / "projects" / "dev.json"
    assert json.loads(entry_path.read_text()) == {
        "schema": 1,
        "root_dir": str(tmp_path / "dev"),
    }


def test_a_directory_is_registered_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", Path("runs/dev"))
    assert registry.entries() == {"dev": tmp_path / "runs" / "dev"}


def test_registering_a_project_again_changes_nothing(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    registry.register("dev", tmp_path / "dev")
    registry.validate_available("dev", tmp_path / "dev")
    assert registry.entries() == {"dev": tmp_path / "dev"}


def test_registering_reads_an_entry_only_when_the_name_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    read = RegistryEntry.read
    entry_paths: list[Path] = []

    def counted_read(path: Path) -> RegistryEntry:
        entry_paths.append(path)
        return read(path)

    monkeypatch.setattr(RegistryEntry, "read", counted_read)
    registry.register("dev", tmp_path / "dev")
    assert entry_paths == []
    registry.register("dev", tmp_path / "dev")
    assert entry_paths == [tmp_path / "home" / "projects" / "dev.json"]


def test_a_taken_name_whose_entry_goes_away_is_not_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    create = RegistryEntry.create

    def create_while_another_call_unregisters(entry: RegistryEntry, path: Path) -> None:
        try:
            create(entry, path)
        finally:
            registry.unregister("dev")

    monkeypatch.setattr(RegistryEntry, "create", create_while_another_call_unregisters)
    with pytest.raises(FileNotFoundError):
        registry.register("dev", tmp_path / "other")
    assert registry.entries() == {}


def test_a_name_whose_entry_is_not_a_file_is_refused(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    entry_path = tmp_path / "home" / "projects" / "dev.json"
    entry_path.mkdir(parents=True)
    message = f"{entry_path} is a directory"
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        registry.register("dev", tmp_path / "dev")
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        registry.validate_available("dev", tmp_path / "dev")
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        registry.directory("dev")


@pytest.mark.parametrize("relative_path", ["home", "home/projects"])
@pytest.mark.parametrize(
    ("kind", "error_class", "problem"),
    [
        ("file", UnreadableFileError, "is not a directory"),
        ("link to nothing", MissingFileError, "does not exist"),
    ],
)
def test_a_registry_whose_entries_cannot_be_in_a_directory_registers_nothing(
    tmp_path: Path,
    relative_path: str,
    kind: str,
    error_class: type[FileReadError],
    problem: str,
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    blocking_path = tmp_path / relative_path
    blocking_path.parent.mkdir(exist_ok=True)
    if kind == "file":
        blocking_path.write_text("x")
    else:
        blocking_path.symlink_to(tmp_path / "missing")
    message = f"{blocking_path} {problem}"
    with pytest.raises(error_class, match=f"^{re.escape(message)}$"):
        registry.validate_available("dev", tmp_path / "dev")
    with pytest.raises(error_class, match=f"^{re.escape(message)}$"):
        registry.register("dev", tmp_path / "dev")
    assert not (tmp_path / "missing").exists()
    with pytest.raises(ValueError, match='^No project named "dev" is registered.$'):
        registry.directory("dev")


def test_a_registry_entry_that_links_to_nothing_takes_its_name(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    entry_path = tmp_path / "home" / "projects" / "dev.json"
    entry_path.parent.mkdir(parents=True)
    entry_path.symlink_to(tmp_path / "missing.json")
    message = f"{entry_path} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        registry.validate_available("dev", tmp_path / "dev")
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        registry.register("dev", tmp_path / "dev")
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        registry.directory("dev")
    assert entry_path.is_symlink()
    assert not (tmp_path / "missing.json").exists()


def test_a_registry_folder_linked_to_a_directory_takes_entries(tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "projects").symlink_to(tmp_path / "shared", True)
    (tmp_path / "shared").mkdir()
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    assert registry.directory("dev") == tmp_path / "dev"
    assert (tmp_path / "shared" / "dev.json").is_file()


@pytest.mark.skipif(os.name == "nt", reason="Windows searches a directory of mode 000")
def test_an_entry_in_a_directory_that_cannot_be_searched_is_refused(
    tmp_path: Path,
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    projects_dir = tmp_path / "home" / "projects"
    projects_dir.chmod(0)
    message = f"{projects_dir / 'dev.json'} cannot be read (Permission denied)"
    try:
        with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
            registry.directory("dev")
    finally:
        projects_dir.chmod(0o755)


def test_a_name_registered_with_another_directory_is_refused(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    message = (
        f'A project named "dev" is already registered in {tmp_path / "dev"}. '
        "Unregister it first, or choose another name."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        registry.register("dev", tmp_path / "other")
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        registry.validate_available("dev", tmp_path / "other")
    assert registry.entries() == {"dev": tmp_path / "dev"}


def test_unregistering_removes_the_entry_and_keeps_the_directory(
    tmp_path: Path,
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    (tmp_path / "dev").mkdir()
    (tmp_path / "dev" / "project.json").write_text("{}")
    registry.register("dev", tmp_path / "dev")
    assert registry.unregister("dev") == tmp_path / "dev"
    assert registry.entries() == {}
    assert (tmp_path / "dev" / "project.json").read_text() == "{}"
    with pytest.raises(ValueError, match='^No project named "dev" is registered.$'):
        registry.unregister("dev")
    registry.register("dev", tmp_path / "other")
    assert registry.entries() == {"dev": tmp_path / "other"}


@pytest.mark.parametrize("name", ["Dev", "../dev", "runs/dev", "", "nul"])
def test_a_name_that_is_not_a_project_name_is_refused(
    tmp_path: Path, name: str
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    with pytest.raises(ValueError, match="^Invalid project name"):
        registry.register(name, tmp_path / "dev")
    with pytest.raises(ValueError, match="^Invalid project name"):
        registry.unregister(name)
    assert not (tmp_path / "home").exists()


def test_an_entry_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    entry_path = tmp_path / "home" / "projects" / "dev.json"
    entry_path.write_text("not json")
    with pytest.raises(FileReadError, match=f"^{re.escape(str(entry_path))} is not"):
        registry.entries()
    with pytest.raises(FileReadError):
        registry.register("dev", tmp_path / "dev")


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_registry_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    entries_dir = tmp_path / "home" / "projects"
    refusal = (
        f"The registry of projects: {entries_dir} cannot be read (Permission denied)"
    )
    # First the home directory cannot be searched, then the folder of the
    # entries cannot be listed.
    for unreadable_dir in (tmp_path / "home", entries_dir):
        unreadable_dir.chmod(0)
        try:
            with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
                registry.entries()
        finally:
            unreadable_dir.chmod(0o755)
    assert registry.entries() == {"dev": tmp_path / "dev"}


def test_one_registered_project_is_the_active_project(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    assert registry.active_name() is None
    registry.register("dev", tmp_path / "dev")
    registry.register("hbb", tmp_path / "hbb")
    assert registry.active_name() is None
    registry.make_active("dev")
    assert registry.active_name() == "dev"
    active_path = tmp_path / "home" / "active_project.json"
    assert json.loads(active_path.read_text()) == {"schema": 1, "name": "dev"}
    registry.make_active("hbb")
    assert registry.active_name() == "hbb"
    assert registry.directory("hbb") == tmp_path / "hbb"
    with pytest.raises(ValueError, match='^No project named "study" is registered.$'):
        registry.make_active("study")
    with pytest.raises(ValueError, match='^No project named "study" is registered.$'):
        registry.directory("study")
    assert registry.active_name() == "hbb"


def test_a_record_of_the_active_project_that_cannot_be_read_is_refused(
    tmp_path: Path,
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    active_path = tmp_path / "home" / "active_project.json"
    active_path.mkdir()
    message = f"{active_path} is a directory"
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        registry.active_name()
    active_path.rmdir()
    active_path.write_text(json.dumps({"schema": 1, "name": 5}))
    message = (
        f"{active_path} has invalid content: `name` must be a string, "
        "got 5.\nName the active project again with: omphjc project switch NAME"
    )
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        registry.active_name()


def test_a_record_of_the_active_project_behind_a_link_to_nothing_names_none(
    tmp_path: Path,
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    file_path = tmp_path / "notes.txt"
    file_path.write_text("x")
    active_path = tmp_path / "home" / "active_project.json"
    for target_path in (
        file_path / "active_project.json",
        tmp_path / "missing" / "active_project.json",
    ):
        active_path.symlink_to(target_path)
        assert registry.active_name() is None
        active_path.unlink()


def test_unregistering_the_active_project_leaves_no_project_active(
    tmp_path: Path,
) -> None:
    registry = ProjectRegistry(tmp_path / "home")
    registry.register("dev", tmp_path / "dev")
    registry.register("hbb", tmp_path / "hbb")
    registry.make_active("dev")
    registry.unregister("hbb")
    assert registry.active_name() == "dev"
    registry.unregister("dev")
    assert registry.active_name() is None
    assert not (tmp_path / "home" / "active_project.json").exists()
