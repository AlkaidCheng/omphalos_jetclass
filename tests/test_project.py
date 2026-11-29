import json
import os
import re
import stat
from pathlib import Path

import pytest

from omphjc.formats.yaml_file import YAMLFile
from omphjc.jobs.project import (
    ChangedConfigurationError,
    ConfigurationMismatchError,
    NotAProjectError,
    Project,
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
    project = Project.init(tmp_path / "out", source, YAMLFile, "settings.yaml")
    copy_path = tmp_path / "out" / "settings.yaml"
    assert project.configuration_path == copy_path
    assert copy_path.read_bytes() == source.read_bytes()
    assert not copy_path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    record = json.loads((tmp_path / "out" / "project.json").read_text())
    assert record["schema"] == 1
    assert record["configuration"] == {
        "file_name": "settings.yaml",
        "source_dir": str(tmp_path / "config"),
        "fingerprint": YAMLFile.read(source).fingerprint(),
    }
    assert project.source_dir == tmp_path / "config"
    assert Project.read(tmp_path / "out", YAMLFile) == project
    assert project.configuration().value == {
        "cards": "cards/run.dat",
        "seeds": {"offset": 10},
    }


def test_the_source_directory_is_recorded_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_file(tmp_path / "config")
    monkeypatch.chdir(tmp_path)
    project = Project.init(Path("out"), Path("config/study.yaml"), YAMLFile, "s.yaml")
    assert project.root_dir == tmp_path / "out"
    assert project.source_dir == tmp_path / "config"


def test_a_second_init_keeps_the_copy_of_a_file_with_the_same_values(
    tmp_path: Path,
) -> None:
    first = Project.init(
        tmp_path / "out", settings_file(tmp_path / "a"), YAMLFile, "s.yaml"
    )
    relaid = settings_file(
        tmp_path / "b", "seeds:\n  offset: 10\ncards: cards/run.dat\n"
    )
    assert Project.init(tmp_path / "out", relaid, YAMLFile, "s.yaml") == first
    assert first.configuration_path.read_text() == SETTINGS


def test_a_second_init_refuses_a_file_with_other_values(tmp_path: Path) -> None:
    Project.init(tmp_path / "out", settings_file(tmp_path / "a"), YAMLFile, "s.yaml")
    other = settings_file(tmp_path / "b", SETTINGS.replace("10", "20"))
    message = (
        f"{other} differs from {tmp_path / 'out' / 's.yaml'}, the copy that the "
        "project runs:\n  seeds.offset: expected 10, got 20\nUse the file that the "
        "project was made with, or start a new project in another directory."
    )
    with pytest.raises(ConfigurationMismatchError, match=f"^{re.escape(message)}$"):
        Project.init(tmp_path / "out", other, YAMLFile, "s.yaml")


def test_an_edited_copy_is_refused_and_a_new_layout_is_not(tmp_path: Path) -> None:
    project = Project.init(
        tmp_path / "out", settings_file(tmp_path / "a"), YAMLFile, "s.yaml"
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
        Project.read(tmp_path, YAMLFile)


def test_init_completes_a_copy_that_an_earlier_init_left(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "s.yaml").write_bytes(source.read_bytes())
    project = Project.init(tmp_path / "out", source, YAMLFile, "s.yaml")
    assert project.configuration().value["cards"] == "cards/run.dat"


def test_init_refuses_a_file_of_the_copy_name_that_is_not_a_copy(
    tmp_path: Path,
) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "s.yaml").write_text("other: 1\n")
    with pytest.raises(FileExistsError, match="s.yaml is not a copy of"):
        Project.init(
            tmp_path / "out", settings_file(tmp_path / "a"), YAMLFile, "s.yaml"
        )
    assert not (tmp_path / "out" / "project.json").exists()
    assert (tmp_path / "out" / "s.yaml").read_text() == "other: 1\n"


def test_a_project_copies_no_file_that_its_configuration_names(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "config")
    (tmp_path / "config" / "cards").mkdir()
    (tmp_path / "config" / "cards" / "run.dat").write_text("card\n")
    Project.init(tmp_path / "out", source, YAMLFile, "s.yaml")
    assert sorted(os.listdir(tmp_path / "out")) == ["project.json", "s.yaml"]
