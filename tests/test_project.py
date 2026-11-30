import json
import os
import re
import stat
from pathlib import Path

import pytest

from omphjc.config_paths import user_home_dir
from omphjc.formats.yaml_file import YAMLFile
from omphjc.projects import (
    ChangedConfigurationError,
    NotAProjectError,
    Project,
    ProjectRecordError,
    ProjectRegistry,
)


class StudyProject(Project[YAMLFile]):
    """A project whose configuration is any YAML file, kept as ``s.yaml``."""

    kind = "study"
    configuration_class = YAMLFile
    configuration_file_name = "s.yaml"

    @classmethod
    def registry(cls) -> ProjectRegistry:
        return ProjectRegistry(user_home_dir())


NAME_RULE = (
    'use only lowercase letters, digits, "_" and "-", and start with a letter or a '
    "digit"
)
SETTINGS = "# the settings of a study\ncards: cards/run.dat\nseeds: {offset: 10}\n"


def settings_file(directory: Path, text: str = SETTINGS) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "study.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def make_writable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IWUSR)


def test_a_project_keeps_a_read_only_copy_and_where_it_came_from(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "config")
    project = StudyProject.init("out", source, root_dir=tmp_path / "out")
    copy_path = tmp_path / "out" / "s.yaml"
    assert project.configuration_path == copy_path
    assert copy_path.read_bytes() == source.read_bytes()
    assert not copy_path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    record = json.loads((tmp_path / "out" / "project.json").read_text())
    assert record["schema"] == 3
    assert record["name"] == "out"
    assert record["kind"] == "study"
    assert record["configuration"] == {
        "file_name": "s.yaml",
        "source_dir": str(tmp_path / "config"),
        "fingerprint": YAMLFile.read(source).fingerprint(),
    }
    assert project.source_dir == tmp_path / "config"
    assert StudyProject.from_dir(tmp_path / "out") == project
    assert project.configuration().value == {
        "cards": "cards/run.dat",
        "seeds": {"offset": 10},
    }


def test_the_source_directory_is_recorded_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_file(tmp_path / "config")
    monkeypatch.chdir(tmp_path)
    project = StudyProject.init(
        "out", Path("config/study.yaml"), root_dir=Path("runs/out")
    )
    assert project.root_dir == tmp_path / "runs" / "out"
    assert project.source_dir == tmp_path / "config"


def test_a_project_is_made_in_the_directory_of_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    project = StudyProject.init("dev", settings_file(tmp_path / "a"))
    assert project.name == "dev"
    assert project.root_dir == tmp_path / "dev"
    assert StudyProject.from_dir(tmp_path / "dev").name == "dev"


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("Dev", NAME_RULE),
        ("my.study", NAME_RULE),
        ("runs/dev", NAME_RULE),
        ("my study", NAME_RULE),
        ("-dev", NAME_RULE),
        ("_dev", NAME_RULE),
        ("", NAME_RULE),
        ("nul", "Windows reserves this name for a device"),
        ("com1", "Windows reserves this name for a device"),
    ],
)
def test_a_name_that_a_project_cannot_have_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, reason: str
) -> None:
    source = settings_file(tmp_path / "a")
    monkeypatch.chdir(tmp_path)
    message = f'Invalid project name "{name}": {reason}.'
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init(name, source)
    assert os.listdir(tmp_path) == ["a"]


def test_a_second_init_keeps_the_copy_of_a_file_with_the_same_values(
    tmp_path: Path,
) -> None:
    first = StudyProject.init(
        "out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out"
    )
    relaid = settings_file(
        tmp_path / "b", "seeds:\n  offset: 10\ncards: cards/run.dat\n"
    )
    assert StudyProject.init("out", relaid, root_dir=tmp_path / "out") == first
    assert first.configuration_path.read_text() == SETTINGS


def test_a_second_init_refuses_a_file_with_other_values(tmp_path: Path) -> None:
    StudyProject.init("out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out")
    other = settings_file(tmp_path / "b", SETTINGS.replace("10", "20"))
    message = (
        f"{other} differs from {tmp_path / 'out' / 's.yaml'}, the copy that the "
        "project runs:\n  seeds.offset: expected 10, got 20\nUse the file that the "
        "project was made with, or start a new project in another directory."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init("out", other, root_dir=tmp_path / "out")


def test_an_edited_copy_is_refused_and_a_new_layout_is_not(tmp_path: Path) -> None:
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out"
    )
    copy_path = project.configuration_path
    make_writable(copy_path)
    copy_path.write_text("seeds: {offset: 10}\ncards: cards/run.dat\n")
    assert project.configuration().value["seeds"] == {"offset": 10}
    copy_path.write_text("seeds: {offset: 11}\ncards: cards/run.dat\n")
    expected = project.record.configuration.fingerprint
    found = YAMLFile.read(copy_path).fingerprint()
    message = (
        f"{copy_path} has changed since the project was made: project.json records "
        f'fingerprint "{expected}", and the copy has fingerprint "{found}". Restore '
        "the file, or start a new project in another directory."
    )
    with pytest.raises(ChangedConfigurationError, match=f"^{re.escape(message)}$"):
        project.configuration()
    copy_path.write_text("seeds: [unclosed\n")
    with pytest.raises(ChangedConfigurationError, match="is no longer YAML"):
        project.configuration()
    copy_path.unlink()
    with pytest.raises(ChangedConfigurationError, match="s.yaml is missing. Restore"):
        project.configuration()


def test_a_directory_without_project_json_is_not_a_project(tmp_path: Path) -> None:
    message = f"{tmp_path} is not a project: it holds no project.json"
    with pytest.raises(NotAProjectError, match=f"^{re.escape(message)}$"):
        StudyProject.from_dir(tmp_path)


def test_a_project_of_another_kind_is_refused(tmp_path: Path) -> None:
    class SurveyProject(StudyProject):
        kind = "survey"

    StudyProject.init("out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out")
    message = (
        f'{tmp_path / "out"} is a project of the kind "study", and SurveyProject '
        'opens projects of the kind "survey". Open it with the tool or the class '
        "that made it."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        SurveyProject.from_dir(tmp_path / "out")
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        SurveyProject.init(
            "out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out"
        )


def test_init_registers_the_project(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    registry = StudyProject.registry()
    project = StudyProject.init("out", source, root_dir=tmp_path / "out")
    assert registry.entries() == {"out": tmp_path / "out"}
    registry.unregister("out")
    StudyProject.init("out", source, root_dir=tmp_path / "out")
    assert registry.entries() == {"out": tmp_path / "out"}
    registry.unregister("out")
    project.register()
    assert registry.entries() == {"out": tmp_path / "out"}


def test_init_makes_the_project_the_active_project(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    registry = StudyProject.registry()
    StudyProject.init("out", source, root_dir=tmp_path / "out")
    assert registry.active_name() == "out"
    StudyProject.init("dev", source, root_dir=tmp_path / "dev", make_active=False)
    assert registry.active_name() == "out"
    StudyProject.from_dir(tmp_path / "dev").make_active()
    assert registry.active_name() == "dev"
    StudyProject.init("out", source, root_dir=tmp_path / "out")
    assert registry.active_name() == "out"


def test_init_refuses_a_name_registered_with_another_directory(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a")
    StudyProject.init("out", source, root_dir=tmp_path / "out")
    message = (
        f'A project named "out" is already registered in {tmp_path / "out"}. '
        "Unregister it first, or choose another name."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init("out", source, root_dir=tmp_path / "other")
    assert not (tmp_path / "other").exists()


def test_init_refuses_a_project_of_another_name(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    StudyProject.init("out", source, root_dir=tmp_path / "out")
    message = (
        f'{tmp_path / "out"} already holds a project named "out". Use that name, '
        'or choose another directory for "dev".'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init("dev", source, root_dir=tmp_path / "out")


def test_a_project_json_of_another_schema_says_how_to_go_on(tmp_path: Path) -> None:
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out"
    )
    record_path = tmp_path / "out" / "project.json"
    record = json.loads(record_path.read_text())
    del record["name"]
    record_path.write_text(json.dumps({**record, "schema": 2}))
    message = (
        f"{record_path} was written with schema 2; this version of omphjc reads "
        "schema 3.\nThe file was changed after omphjc wrote it, or another version "
        "of omphjc wrote it. Restore the file, or start a new project in another "
        "directory."
    )
    with pytest.raises(ProjectRecordError, match=f"^{re.escape(message)}$"):
        StudyProject.from_dir(project.root_dir)
    record_path.write_text(json.dumps({**record, "schema": 3}))
    with pytest.raises(ProjectRecordError, match="has invalid content: 'name'"):
        StudyProject.from_dir(project.root_dir)
    record_path.write_text(json.dumps({**record, "schema": 3, "name": "Out"}))
    with pytest.raises(
        ProjectRecordError, match='has invalid content: Invalid project name "Out"'
    ):
        StudyProject.from_dir(project.root_dir)


def test_init_completes_a_copy_that_an_earlier_init_left(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "s.yaml").write_bytes(source.read_bytes())
    project = StudyProject.init("out", source, root_dir=tmp_path / "out")
    assert project.configuration().value["cards"] == "cards/run.dat"


def test_init_refuses_a_file_of_the_copy_name_that_is_not_a_copy(
    tmp_path: Path,
) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "s.yaml").write_text("other: 1\n")
    with pytest.raises(FileExistsError, match="s.yaml is not a copy of"):
        StudyProject.init(
            "out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out"
        )
    assert not (tmp_path / "out" / "project.json").exists()
    assert (tmp_path / "out" / "s.yaml").read_text() == "other: 1\n"


def test_a_project_copies_no_file_that_its_configuration_names(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "config")
    (tmp_path / "config" / "cards").mkdir()
    (tmp_path / "config" / "cards" / "run.dat").write_text("card\n")
    StudyProject.init("out", source, root_dir=tmp_path / "out")
    assert sorted(os.listdir(tmp_path / "out")) == ["project.json", "s.yaml"]


def test_a_kind_of_project_refuses_a_file_before_it_is_copied(tmp_path: Path) -> None:
    class SeededProject(StudyProject):
        @classmethod
        def _validate_source(cls, source_path: Path) -> None:
            raise ValueError(f"{source_path} has no seeds")

    with pytest.raises(ValueError, match="has no seeds$"):
        SeededProject.init(
            "out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out"
        )
    assert not (tmp_path / "out").exists()
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), root_dir=tmp_path / "out"
    )
    assert type(StudyProject.from_dir(tmp_path / "out")) is StudyProject
    assert type(project) is StudyProject
