import json
import os
import re
import stat
from pathlib import Path

import pytest

from omphjc.formats.yaml_file import YAMLFile
from omphjc.projects import (
    ChangedConfigurationError,
    ConfigurationMismatchError,
    NotAProjectError,
    Project,
    ProjectKindError,
    ProjectRecordError,
)


class StudyProject(Project[YAMLFile]):
    """A project whose configuration is any YAML file, kept as ``s.yaml``."""

    kind = "study"
    configuration_class = YAMLFile
    configuration_file_name = "s.yaml"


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
    project = StudyProject.init(tmp_path / "out", source)
    copy_path = tmp_path / "out" / "s.yaml"
    assert project.configuration_path == copy_path
    assert copy_path.read_bytes() == source.read_bytes()
    assert not copy_path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    record = json.loads((tmp_path / "out" / "project.json").read_text())
    assert record["schema"] == 2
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
    project = StudyProject.init(Path("out"), Path("config/study.yaml"))
    assert project.root_dir == tmp_path / "out"
    assert project.source_dir == tmp_path / "config"


def test_a_second_init_keeps_the_copy_of_a_file_with_the_same_values(
    tmp_path: Path,
) -> None:
    first = StudyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
    relaid = settings_file(
        tmp_path / "b", "seeds:\n  offset: 10\ncards: cards/run.dat\n"
    )
    assert StudyProject.init(tmp_path / "out", relaid) == first
    assert first.configuration_path.read_text() == SETTINGS


def test_a_second_init_refuses_a_file_with_other_values(tmp_path: Path) -> None:
    StudyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
    other = settings_file(tmp_path / "b", SETTINGS.replace("10", "20"))
    message = (
        f"{other} differs from {tmp_path / 'out' / 's.yaml'}, the copy that the "
        "project runs:\n  seeds.offset: expected 10, got 20\nUse the file that the "
        "project was made with, or start a new project in another directory."
    )
    with pytest.raises(ConfigurationMismatchError, match=f"^{re.escape(message)}$"):
        StudyProject.init(tmp_path / "out", other)


def test_an_edited_copy_is_refused_and_a_new_layout_is_not(tmp_path: Path) -> None:
    project = StudyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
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

    StudyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
    message = (
        f'{tmp_path / "out"} is a project of the kind "study", and SurveyProject '
        'opens projects of the kind "survey". Open it with the tool or the class '
        "that made it."
    )
    with pytest.raises(ProjectKindError, match=f"^{re.escape(message)}$"):
        SurveyProject.from_dir(tmp_path / "out")
    with pytest.raises(ProjectKindError):
        SurveyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))


def test_a_project_json_of_another_schema_says_how_to_go_on(tmp_path: Path) -> None:
    project = StudyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
    record_path = tmp_path / "out" / "project.json"
    record = json.loads(record_path.read_text())
    del record["kind"]
    record_path.write_text(json.dumps({**record, "schema": 1}))
    message = (
        f"{record_path} was written with schema 1; this version of omphjc reads "
        "schema 2.\nThe file was changed after omphjc wrote it, or another version "
        "of omphjc wrote it. Restore the file, or start a new project in another "
        "directory."
    )
    with pytest.raises(ProjectRecordError, match=f"^{re.escape(message)}$"):
        StudyProject.from_dir(project.root_dir)
    record_path.write_text(json.dumps({**record, "schema": 2}))
    with pytest.raises(ProjectRecordError, match="has invalid content: 'kind'"):
        StudyProject.from_dir(project.root_dir)


def test_init_completes_a_copy_that_an_earlier_init_left(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "s.yaml").write_bytes(source.read_bytes())
    project = StudyProject.init(tmp_path / "out", source)
    assert project.configuration().value["cards"] == "cards/run.dat"


def test_init_refuses_a_file_of_the_copy_name_that_is_not_a_copy(
    tmp_path: Path,
) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "s.yaml").write_text("other: 1\n")
    with pytest.raises(FileExistsError, match="s.yaml is not a copy of"):
        StudyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
    assert not (tmp_path / "out" / "project.json").exists()
    assert (tmp_path / "out" / "s.yaml").read_text() == "other: 1\n"


def test_a_project_copies_no_file_that_its_configuration_names(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "config")
    (tmp_path / "config" / "cards").mkdir()
    (tmp_path / "config" / "cards" / "run.dat").write_text("card\n")
    StudyProject.init(tmp_path / "out", source)
    assert sorted(os.listdir(tmp_path / "out")) == ["project.json", "s.yaml"]


def test_a_kind_of_project_refuses_a_file_before_it_is_copied(tmp_path: Path) -> None:
    class SeededProject(StudyProject):
        @classmethod
        def _validate_source(cls, source_path: Path) -> None:
            raise ValueError(f"{source_path} has no seeds")

    with pytest.raises(ValueError, match="has no seeds$"):
        SeededProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
    assert not (tmp_path / "out").exists()
    project = StudyProject.init(tmp_path / "out", settings_file(tmp_path / "a"))
    assert type(StudyProject.from_dir(tmp_path / "out")) is StudyProject
    assert type(project) is StudyProject
