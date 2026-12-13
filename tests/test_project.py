import json
import os
import re
import stat
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from omphjc.config_paths import user_home_dir
from omphjc.exceptions import (
    FileReadError,
    InvalidFileError,
    MissingFileError,
    UnreadableFileError,
)
from omphjc.formats.binary_file import BinaryFile
from omphjc.formats.yaml_file import YAMLFile
from omphjc.projects import (
    ChangedConfigurationError,
    ConfigurationRecord,
    Finding,
    NotAProjectError,
    Project,
    ProjectRegistry,
)
from omphjc.safe_paths import NameRule


class StudyProject(Project[YAMLFile]):
    """A project whose configuration is any YAML file, kept as ``s.yaml``."""

    kind = "study"
    configuration_class = YAMLFile
    configuration_file_name = "s.yaml"

    @classmethod
    def registry(cls) -> ProjectRegistry:
        return ProjectRegistry(user_home_dir())


class CardsProject(StudyProject):
    """A study whose jobs read the path that its settings name as ``cards``."""

    @classmethod
    def _named_paths(cls, source_path: Path) -> list[str]:
        return [YAMLFile.read(source_path).value["cards"]]


SETTINGS = "# the settings of a study\ncards: cards/run.dat\nseeds: {offset: 10}\n"


def settings_file(directory: Path, text: str = SETTINGS) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "study.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def make_writable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IWUSR)


def test_a_project_keeps_a_read_only_copy_of_its_configuration_file(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a")
    project = StudyProject.init("out", source, project_dir=tmp_path / "out")
    copy_path = tmp_path / "out" / "config" / "s.yaml"
    assert project.config_dir == tmp_path / "out" / "config"
    assert project.configuration_path == copy_path
    assert sorted(os.listdir(tmp_path / "out")) == ["config", "project.json"]
    assert os.listdir(tmp_path / "out" / "config") == ["s.yaml"]
    assert copy_path.read_bytes() == source.read_bytes()
    assert not copy_path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    record = json.loads((tmp_path / "out" / "project.json").read_text())
    assert record["schema"] == 5
    assert record["name"] == "out"
    assert record["kind"] == "study"
    assert record["configuration"] == {
        "file_name": "s.yaml",
        "fingerprint": YAMLFile.read(source).fingerprint(),
        "files": {},
    }
    assert StudyProject(tmp_path / "out") == project
    assert StudyProject(str(tmp_path / "out")) == project
    assert project.configuration().value == {
        "cards": "cards/run.dat",
        "seeds": {"offset": 10},
    }


def test_a_project_copies_the_files_that_its_configuration_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_file(tmp_path / "a", "cards: cards\n")
    card_paths = ["cards/run.dat", "cards/decays/top.dat"]
    for card_path in card_paths:
        (tmp_path / "a" / card_path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "a" / card_path).write_text(f"{card_path}\n")
    (tmp_path / "a" / "unnamed.dat").write_text("not named\n")
    (tmp_path / "a" / "cards" / ".DS_Store").write_text("folder view\n")
    monkeypatch.chdir(tmp_path)
    project = CardsProject.init(
        "out", Path("a/study.yaml"), project_dir=Path("runs/out")
    )
    assert project.project_dir == tmp_path / "runs" / "out"
    copied = sorted(
        path.relative_to(project.config_dir).as_posix()
        for path in project.config_dir.rglob("*")
        if path.is_file()
    )
    assert copied == ["cards/decays/top.dat", "cards/run.dat", "s.yaml"]
    for card_path in card_paths:
        copy_path = project.config_dir / card_path
        assert copy_path.read_text() == f"{card_path}\n"
        assert not copy_path.stat().st_mode & stat.S_IWUSR
    assert project.record.configuration.files == {
        card_path: BinaryFile.read(project.config_dir / card_path).fingerprint()
        for card_path in sorted(card_paths)
    }


def test_init_reads_its_configuration_once_and_no_copy_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FixedCardsProject(StudyProject):
        @classmethod
        def _named_paths(cls, source_path: Path) -> list[str]:
            return ["cards"]

    source = settings_file(tmp_path / "a")
    (tmp_path / "a" / "cards").mkdir()
    for name in ("run.dat", "decay.dat"):
        (tmp_path / "a" / "cards" / name).write_text(f"{name}\n")
    parses: list[str] = []
    from_text = YAMLFile.from_text

    def counted_from_text(text: str) -> YAMLFile:
        parses.append(text)
        return from_text(text)

    def no_read(path: Path) -> BinaryFile:
        raise AssertionError(f"{path} was read back")

    with monkeypatch.context() as patches:
        patches.setattr(YAMLFile, "from_text", counted_from_text)
        patches.setattr(BinaryFile, "read", no_read)
        project = FixedCardsProject.init("out", source, project_dir=tmp_path / "out")
    assert len(parses) == 1
    assert project.record.configuration == ConfigurationRecord(
        file_name="s.yaml",
        fingerprint=YAMLFile.read(project.configuration_path).fingerprint(),
        files={
            f"cards/{name}": BinaryFile.read(
                project.config_dir / "cards" / name
            ).fingerprint()
            for name in ("decay.dat", "run.dat")
        },
    )


def test_a_project_copies_a_single_file_that_its_configuration_names(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a")
    (tmp_path / "a" / "cards").mkdir()
    (tmp_path / "a" / "cards" / "run.dat").write_text("card\n")
    (tmp_path / "a" / "cards" / "other.dat").write_text("not named\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    assert os.listdir(project.config_dir / "cards") == ["run.dat"]


def test_a_named_path_outside_the_directory_of_the_file_is_refused(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a", "cards: ../cards/run.dat\n")
    (tmp_path / "cards").mkdir()
    (tmp_path / "cards" / "run.dat").write_text("card\n")
    message = (
        f"{source} names '../cards/run.dat', which is outside the directory of the "
        f"file, {tmp_path / 'a'}. Move it into that directory, or give its absolute "
        "path."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        CardsProject.init("out", source, project_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_named_directory_with_a_symbolic_link_is_refused(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    (tmp_path / "a" / "cards" / "run.dat").symlink_to(source)
    with pytest.raises(UnreadableFileError, match="run.dat is a symbolic link"):
        CardsProject.init("out", source, project_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_project_is_made_in_the_directory_of_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    project = StudyProject.init("dev", settings_file(tmp_path / "a"))
    assert project.name == "dev"
    assert project.project_dir == tmp_path / "dev"
    assert StudyProject(tmp_path / "dev").name == "dev"


@pytest.mark.parametrize(
    "name",
    ["Dev", "my.study", "runs/dev", "my study", "-dev", "_dev", "", "nul", "com1"],
)
def test_a_name_that_a_project_cannot_have_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    source = settings_file(tmp_path / "a")
    monkeypatch.chdir(tmp_path)
    message = f'Invalid project name "{name}": {NameRule.PORTABLE.requirement}.'
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init(name, source)
    assert os.listdir(tmp_path) == ["a"]


def test_a_second_init_keeps_the_copy_of_a_file_with_the_same_values(
    tmp_path: Path,
) -> None:
    first = StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    relaid = settings_file(
        tmp_path / "b", "seeds:\n  offset: 10\ncards: cards/run.dat\n"
    )
    assert StudyProject.init("out", relaid, project_dir=tmp_path / "out") == first
    assert first.configuration_path.read_text() == SETTINGS


def test_a_second_init_refuses_a_file_with_other_values(tmp_path: Path) -> None:
    StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    other = settings_file(tmp_path / "b", SETTINGS.replace("10", "20"))
    message = (
        f"{other} differs from {tmp_path / 'out' / 'config' / 's.yaml'}, the copy that the "
        "project runs:\n  seeds.offset: expected 10, got 20\nUse the file that the "
        "project was made with, or start a new project in another directory."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init("out", other, project_dir=tmp_path / "out")


def test_an_edited_copy_is_refused_and_a_new_layout_is_not(tmp_path: Path) -> None:
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    copy_path = project.configuration_path
    make_writable(copy_path)
    copy_path.write_text("seeds: {offset: 10}\ncards: cards/run.dat\n")
    assert project.configuration().value["seeds"] == {"offset": 10}
    copy_path.write_text("seeds: {offset: 11}\ncards: cards/run.dat\n")
    expected = project.record.configuration.fingerprint
    found = YAMLFile.read(copy_path).fingerprint()
    message = (
        f"{copy_path} has been modified since the project was made: project.json records "
        f'fingerprint "{expected}", and the copy has fingerprint "{found}". Restore '
        "the file, or start a new project in another directory."
    )
    with pytest.raises(ChangedConfigurationError, match=f"^{re.escape(message)}$"):
        project.configuration()
    copy_path.write_text("seeds: [unclosed\n")
    message = (
        f"{copy_path} is not a valid YAML file: expected ',' or ']', but got "
        "'<stream end>'"
    )
    with pytest.raises(ChangedConfigurationError, match=re.escape(message)):
        project.configuration()
    copy_path.write_bytes(b"\xff\n")
    message = (
        f"{copy_path} is not UTF-8 text (byte 0xff at position 0: invalid start byte)"
    )
    with pytest.raises(ChangedConfigurationError, match=re.escape(message)):
        project.configuration()
    copy_path.unlink()
    with pytest.raises(
        ChangedConfigurationError, match="s.yaml does not exist. Restore"
    ):
        project.configuration()
    copy_path.mkdir()
    with pytest.raises(
        ChangedConfigurationError, match="s.yaml is a directory. Restore"
    ):
        project.configuration()


def test_every_copied_file_that_differs_is_refused(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    for name in ("run.dat", "decay.dat"):
        (tmp_path / "a" / "cards" / name).write_text(f"{name}\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    project.configuration()
    cards_dir = project.config_dir / "cards"
    make_writable(cards_dir / "run.dat")
    (cards_dir / "run.dat").write_text("edited\n")
    (cards_dir / "decay.dat").unlink()
    message = (
        f"{project.config_dir} differs from the files that the project was made "
        "with:\n"
        "  cards/decay.dat  does not exist\n"
        "  cards/run.dat    has been modified\n"
        "Restore these files, or start a new project in another directory."
    )
    with pytest.raises(ChangedConfigurationError, match=f"^{re.escape(message)}$"):
        project.configuration()


def test_the_refusal_lists_every_file_that_differs_the_configuration_file_first(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    for name in ("run.dat", "decay.dat"):
        (tmp_path / "a" / "cards" / name).write_text(f"{name}\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    copy_path = project.configuration_path
    make_writable(copy_path)
    copy_path.write_text("cards: cards\nseeds: {offset: 1}\n")
    cards_dir = project.config_dir / "cards"
    make_writable(cards_dir / "run.dat")
    (cards_dir / "run.dat").write_text("edited\n")
    (cards_dir / "decay.dat").unlink()
    expected = project.record.configuration.fingerprint
    found = YAMLFile.read(copy_path).fingerprint()
    with pytest.raises(ChangedConfigurationError) as refusal:
        project.configuration()
    assert refusal.value.findings == (
        Finding(
            "s.yaml",
            "has been modified since the project was made: project.json records "
            f'fingerprint "{expected}", and the copy has fingerprint "{found}"',
        ),
        Finding("cards/decay.dat", "does not exist"),
        Finding("cards/run.dat", "has been modified"),
    )


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_copied_file_that_cannot_be_read_is_refused_and_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    for name in ("run.dat", "decay.dat"):
        (tmp_path / "a" / "cards" / name).write_text(f"{name}\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    (project.config_dir / "cards" / "run.dat").chmod(0)
    read_paths = []
    read = BinaryFile.read

    def record_read(path: Path) -> BinaryFile:
        read_paths.append(path)
        return read(path)

    monkeypatch.setattr(BinaryFile, "read", record_read)
    with pytest.raises(ChangedConfigurationError) as refusal:
        project.configuration()
    assert refusal.value.findings == (
        Finding("cards/run.dat", "cannot be read (Permission denied)"),
    )
    assert sorted(read_paths) == [
        project.config_dir / "cards" / "decay.dat",
        project.config_dir / "cards" / "run.dat",
    ]


@pytest.mark.parametrize("unreadable", ["configuration", "copy"])
def test_a_file_whose_read_fails_is_listed_with_the_other_findings(
    unreadable: str, tmp_path: Path, fail_reads_of: Callable[[Path], str]
) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    for name in ("run.dat", "decay.dat"):
        (tmp_path / "a" / "cards" / name).write_text(f"{name}\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    (project.config_dir / "cards" / "decay.dat").unlink()
    path = {
        "configuration": project.configuration_path,
        "copy": project.config_dir / "cards" / "run.dat",
    }[unreadable]
    reason = fail_reads_of(path)
    with pytest.raises(ChangedConfigurationError) as refusal:
        project.configuration()
    assert set(refusal.value.findings) == {
        Finding(
            path.relative_to(project.config_dir).as_posix(),
            f"cannot be read ({reason})",
        ),
        Finding("cards/decay.dat", "does not exist"),
    }
    # Only the file that is missing can be restored, so the advice names it.
    remedy = "Restore cards/decay.dat, or start a new project in another directory."
    assert refusal.value.remedy == remedy
    assert str(refusal.value).endswith(f"\n{remedy}")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the system has no named pipe")
def test_a_named_pipe_in_place_of_a_copied_file_is_refused_without_waiting(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    (tmp_path / "a" / "cards" / "run.dat").write_text("run\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    for path in (project.configuration_path, project.config_dir / "cards" / "run.dat"):
        path.unlink()
        os.mkfifo(path)
    with pytest.raises(ChangedConfigurationError) as refusal:
        project.configuration()
    assert refusal.value.findings == (
        Finding("s.yaml", "is a named pipe"),
        Finding("cards/run.dat", "is a named pipe"),
    )


def test_a_file_added_to_the_config_directory_is_not_looked_at(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    (tmp_path / "a" / "cards" / "run.dat").write_text("run\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    make_writable(project.config_dir / "cards")
    (project.config_dir / "cards" / ".DS_Store").write_text("folder view\n")
    (project.config_dir / "notes.txt").write_text("notes\n")
    assert project.configuration() == YAMLFile.read(project.configuration_path)


@pytest.mark.parametrize(
    "relative_path",
    [
        "../project.json",
        "/etc/hosts",
        "cards//run.dat",
        "cards/./run.dat",
        "cards/...",
        "cards\\..\\..\\x",
        "D:x",
        "cards/C:card.txt",
        "cards/NUL.txt",
    ],
)
def test_a_project_json_that_lists_a_file_outside_config_is_refused(
    tmp_path: Path, relative_path: str
) -> None:
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    record_path = project.project_dir / "project.json"
    record = json.loads(record_path.read_text())
    record["configuration"]["files"] = {relative_path: "binary-v1:0"}
    record_path.write_text(json.dumps(record))
    message = (
        f'"{relative_path}" is not a path inside the config directory on every '
        "operating system. Invalid path component"
    )
    with pytest.raises(FileReadError, match=re.escape(message)):
        StudyProject(project.project_dir)


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses these file names")
@pytest.mark.parametrize("file_name", ["C:card.txt", "a\\b.dat"])
@pytest.mark.parametrize("symlink", [False, True])
def test_init_refuses_a_file_whose_path_leaves_config_on_another_system(
    tmp_path: Path, file_name: str, symlink: bool
) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    (tmp_path / "a" / "cards" / "run.dat").write_text("run\n")
    (tmp_path / "a" / "cards" / file_name).write_text("card\n")
    message = (
        f'"cards/{file_name}" is not a path inside the config directory on every '
        f'operating system. Invalid path component "{file_name}": '
        f"{NameRule.CONTAINED.requirement}. Rename it in {tmp_path / 'a'}."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        CardsProject.init("out", source, project_dir=tmp_path / "out", symlink=symlink)
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses this directory name")
def test_init_refuses_a_link_whose_path_leaves_config_on_another_system(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a", 'cards: "a\\\\b"\n')
    (tmp_path / "a" / "a\\b").mkdir()
    message = (
        '"a\\b" is not a path inside the config directory on every operating '
        "system. "
        f'Invalid path component "a\\b": {NameRule.CONTAINED.requirement}. '
        f"Rename it in {tmp_path / 'a'}."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        CardsProject.init("out", source, project_dir=tmp_path / "out", symlink=True)
    assert not (tmp_path / "out").exists()
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    assert os.listdir(project.config_dir) == ["s.yaml"]


def test_init_copies_a_file_whose_name_holds_spaces(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    (tmp_path / "a" / "cards" / "run card.dat").write_text("run\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    assert list(project.record.configuration.files) == ["cards/run card.dat"]
    assert (project.config_dir / "cards" / "run card.dat").read_text() == "run\n"


def test_a_project_json_whose_configuration_file_name_is_not_plain_is_refused(
    tmp_path: Path,
) -> None:
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    record_path = project.project_dir / "project.json"
    record = json.loads(record_path.read_text())
    record["configuration"]["file_name"] = "../project.json"
    record_path.write_text(json.dumps(record))
    message = (
        'Invalid configuration file name "../project.json": '
        f"{NameRule.PLAIN.requirement}."
    )
    with pytest.raises(FileReadError, match=re.escape(message)):
        StudyProject(project.project_dir)


def test_a_directory_without_project_json_is_not_a_project(tmp_path: Path) -> None:
    message = f"{tmp_path} is not a project: it holds no project.json"
    with pytest.raises(NotAProjectError, match=f"^{re.escape(message)}$"):
        StudyProject(tmp_path)


def test_a_project_is_found_from_a_path_inside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = StudyProject.init(
        "dev", settings_file(tmp_path / "a"), project_dir=tmp_path / "dev"
    )
    deep_dir = tmp_path / "dev" / "runs" / "first"
    deep_dir.mkdir(parents=True)
    (deep_dir / "notes.txt").write_text("text")
    assert StudyProject.containing(tmp_path / "dev") == project
    assert StudyProject.containing(deep_dir) == project
    assert StudyProject.containing(deep_dir / "notes.txt") == project
    assert StudyProject.containing(deep_dir / "not-made-yet") == project
    monkeypatch.chdir(deep_dir)
    assert StudyProject.containing(Path(".")) == project
    inner = StudyProject.init(
        "inner", settings_file(tmp_path / "a"), project_dir=deep_dir / "inner"
    )
    assert StudyProject.containing(deep_dir / "inner" / "config") == inner
    assert StudyProject.containing(deep_dir) == project


def test_a_project_json_that_cannot_be_read_is_refused_where_it_is_found(
    tmp_path: Path,
) -> None:
    StudyProject.init(
        "dev", settings_file(tmp_path / "a"), project_dir=tmp_path / "dev"
    )
    child_dir = tmp_path / "dev" / "child"
    record_path = child_dir / "project.json"
    # The project above is not opened in place of the one that cannot be read.
    record_path.mkdir(parents=True)
    message = f"{record_path} is a directory"
    for path in (child_dir, child_dir / "runs"):
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            StudyProject.containing(path)
    record_path.rmdir()
    record_path.symlink_to(child_dir / "missing.json")
    message = f"{record_path} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        StudyProject.containing(child_dir)
    record_path.unlink()
    assert StudyProject.containing(child_dir).name == "dev"


@pytest.mark.parametrize("entry", ["link to nothing", "directory", "invalid"])
def test_init_refuses_a_project_json_that_cannot_be_read_before_it_copies_a_file(
    tmp_path: Path, entry: str
) -> None:
    project_dir = tmp_path / "out"
    record_path = project_dir / "project.json"
    project_dir.mkdir()
    if entry == "link to nothing":
        record_path.symlink_to("gone.json")
    elif entry == "directory":
        record_path.mkdir()
    else:
        record_path.write_text("{")
    with pytest.raises(FileReadError, match=f"^{re.escape(str(record_path))} "):
        StudyProject.init("out", settings_file(tmp_path / "a"), project_dir=project_dir)
    assert os.listdir(project_dir) == ["project.json"]
    assert StudyProject.registry().entries() == {}


def test_a_path_that_no_project_holds_is_refused(tmp_path: Path) -> None:
    StudyProject.init(
        "dev", settings_file(tmp_path / "a"), project_dir=tmp_path / "dev"
    )
    outside_dir = tmp_path / "elsewhere" / "runs"
    message = (
        f"{outside_dir} is not in a project: neither it nor a directory above it "
        "holds a project.json"
    )
    with pytest.raises(NotAProjectError, match=f"^{re.escape(message)}$"):
        StudyProject.containing(outside_dir)

    class SurveyProject(StudyProject):
        kind = "survey"

    with pytest.raises(ValueError, match='is a project of the kind "study"'):
        SurveyProject.containing(tmp_path / "dev" / "config")


def test_a_project_of_another_kind_is_refused(tmp_path: Path) -> None:
    class SurveyProject(StudyProject):
        kind = "survey"

    StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    message = (
        f'{tmp_path / "out"} is a project of the kind "study", and SurveyProject '
        'opens projects of the kind "survey". Open it with the software or the '
        "class that made it."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        SurveyProject(tmp_path / "out")
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        SurveyProject.init(
            "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
        )


def test_init_registers_the_project(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    registry = StudyProject.registry()
    project = StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert registry.entries() == {"out": tmp_path / "out"}
    registry.unregister("out")
    StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert registry.entries() == {"out": tmp_path / "out"}
    registry.unregister("out")
    project.register()
    assert registry.entries() == {"out": tmp_path / "out"}


def test_init_makes_the_project_the_active_project(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    registry = StudyProject.registry()
    StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert registry.active_name() == "out"
    StudyProject.init("dev", source, project_dir=tmp_path / "dev", make_active=False)
    assert registry.active_name() == "out"
    StudyProject(tmp_path / "dev").make_active()
    assert registry.active_name() == "dev"
    StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert registry.active_name() == "out"


def test_a_project_is_opened_by_its_name_or_as_the_active_project(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a")
    assert StudyProject.active() is None
    dev = StudyProject.init(
        "dev", source, project_dir=tmp_path / "dev", make_active=False
    )
    assert StudyProject.from_name("dev") == dev
    assert StudyProject.active() is None
    out = StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert StudyProject.active() == out
    with pytest.raises(ValueError, match='^No project named "other" is registered.$'):
        StudyProject.from_name("other")


def test_a_name_registered_for_another_project_is_refused(tmp_path: Path) -> None:
    StudyProject.init(
        "dev", settings_file(tmp_path / "a"), project_dir=tmp_path / "dev"
    )
    StudyProject.registry().register("old", tmp_path / "dev")
    message = (
        f'The project "old" is registered in {tmp_path / "dev"}, which holds the '
        'project "dev". Unregister the name "old", and register the directory '
        "again under its own name."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.from_name("old")


@pytest.mark.parametrize("kind", ["file", "link to nothing"])
def test_init_refuses_a_registry_whose_entries_cannot_be_in_a_directory(
    tmp_path: Path, omphjc_home: Path, kind: str
) -> None:
    entries_path = omphjc_home / "projects"
    error_class: type[FileReadError]
    if kind == "file":
        entries_path.write_text("x")
        error_class, message = UnreadableFileError, f"{entries_path} is not a directory"
    else:
        entries_path.symlink_to(tmp_path / "missing")
        error_class, message = MissingFileError, f"{entries_path} does not exist"
    with pytest.raises(error_class, match=f"^{re.escape(message)}$"):
        StudyProject.init(
            "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
        )
    assert not (tmp_path / "out").exists()


def test_init_refuses_a_name_whose_registry_entry_links_to_nothing(
    tmp_path: Path, omphjc_home: Path
) -> None:
    entry_path = omphjc_home / "projects" / "out.json"
    entry_path.parent.mkdir(parents=True, exist_ok=True)
    entry_path.symlink_to(tmp_path / "missing.json")
    message = f"{entry_path} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        StudyProject.init(
            "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
        )
    assert not (tmp_path / "out").exists()


def test_init_refuses_a_name_registered_with_another_directory(
    tmp_path: Path,
) -> None:
    source = settings_file(tmp_path / "a")
    StudyProject.init("out", source, project_dir=tmp_path / "out")
    message = (
        f'A project named "out" is already registered in {tmp_path / "out"}. '
        "Unregister it first, or choose another name."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init("out", source, project_dir=tmp_path / "other")
    assert not (tmp_path / "other").exists()


def test_init_refuses_a_project_of_another_name(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    StudyProject.init("out", source, project_dir=tmp_path / "out")
    message = (
        f'{tmp_path / "out"} already holds a project named "out". Use that name, '
        'or choose another directory for "dev".'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        StudyProject.init("dev", source, project_dir=tmp_path / "out")


def test_init_makes_nothing_when_a_named_path_is_missing(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    message = f"{tmp_path / 'a' / 'cards'} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        CardsProject.init("out", source, project_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("files", "problem"),
    [
        (["cards/run.dat"], "must be a mapping, got ['cards/run.dat']"),
        ({"cards/run.dat": 1}, '."cards/run.dat"` must be a string, got 1'),
    ],
)
def test_a_project_json_whose_files_are_not_fingerprints_by_path_is_refused(
    tmp_path: Path, files: object, problem: str
) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    (tmp_path / "a" / "cards").mkdir()
    (tmp_path / "a" / "cards" / "run.dat").write_text("run\n")
    project = CardsProject.init("out", source, project_dir=tmp_path / "out")
    record_path = project.project_dir / "project.json"
    record = json.loads(record_path.read_text())
    record["configuration"]["files"] = files
    record_path.write_text(json.dumps(record))
    with pytest.raises(InvalidFileError) as refusal:
        CardsProject(project.project_dir)
    assert refusal.value.path == record_path
    assert refusal.value.problem.startswith("has invalid content: `configuration.files")
    assert problem in refusal.value.problem


def test_a_project_json_of_another_schema_says_how_to_go_on(tmp_path: Path) -> None:
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    record_path = tmp_path / "out" / "project.json"
    record = json.loads(record_path.read_text())
    del record["name"]
    record_path.write_text(json.dumps({**record, "schema": 3}))
    message = (
        f"{record_path} was written with schema 3; this version of omphjc reads "
        "schema 5.\nThe file was changed after omphjc wrote it, or another version "
        "of omphjc wrote it. Restore the file, or start a new project in another "
        "directory."
    )
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        StudyProject(project.project_dir)
    record_path.write_text(json.dumps({**record, "schema": 5}))
    with pytest.raises(FileReadError, match="has invalid content: 'name'"):
        StudyProject(project.project_dir)
    record_path.write_text(json.dumps({**record, "schema": 5, "name": "Out"}))
    with pytest.raises(
        FileReadError, match='has invalid content: Invalid project name "Out"'
    ):
        StudyProject(project.project_dir)


def refusal_without_waiting(call: Callable[[], object], pipe_path: Path) -> Exception:
    """Return what `call` raises, failing if it waits on the pipe at `pipe_path`."""
    refusals: list[Exception] = []

    def run() -> None:
        try:
            call()
        except Exception as error:
            refusals.append(error)

    caller = threading.Thread(target=run, daemon=True)
    caller.start()
    caller.join(timeout=10)
    if caller.is_alive():
        # Opening the pipe for writing and closing it ends the waiting read.
        os.close(os.open(pipe_path, os.O_WRONLY | os.O_NONBLOCK))
        pytest.fail(f"{pipe_path} was opened and waited on")
    assert len(refusals) == 1
    return refusals[0]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the system has no named pipe")
def test_init_refuses_a_configuration_file_that_is_a_named_pipe(
    tmp_path: Path,
) -> None:
    source = tmp_path / "a" / "study.yaml"
    source.parent.mkdir()
    os.mkfifo(source)
    refusal = refusal_without_waiting(
        lambda: StudyProject.init("out", source, project_dir=tmp_path / "out"),
        source,
    )
    assert isinstance(refusal, UnreadableFileError)
    assert str(refusal) == f"{source} is a named pipe"
    assert not (tmp_path / "out" / "project.json").exists()


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"\xff\n", "is not UTF-8 text (byte 0xff at position 0: invalid start byte)"),
        (b"a: b: c\n", "is not a valid YAML file: mapping values are not allowed here"),
    ],
)
def test_init_refuses_a_configuration_file_that_is_not_utf8_yaml(
    tmp_path: Path, content: bytes, problem: str
) -> None:
    source = tmp_path / "a" / "study.yaml"
    source.parent.mkdir()
    source.write_bytes(content)
    with pytest.raises(InvalidFileError, match=f"^{re.escape(f'{source} {problem}')}"):
        StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert not (tmp_path / "out" / "project.json").exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the system has no named pipe")
def test_init_refuses_a_named_pipe_in_a_named_directory(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a", "cards: cards\n")
    pipe_path = tmp_path / "a" / "cards" / "run.dat"
    pipe_path.parent.mkdir()
    os.mkfifo(pipe_path)
    refusal = refusal_without_waiting(
        lambda: CardsProject.init("out", source, project_dir=tmp_path / "out"),
        pipe_path,
    )
    assert isinstance(refusal, UnreadableFileError)
    assert str(refusal) == f"{pipe_path.resolve()} is a named pipe"
    assert not (tmp_path / "out" / "project.json").exists()


def test_init_completes_a_copy_that_an_earlier_init_left(tmp_path: Path) -> None:
    source = settings_file(tmp_path / "a")
    (tmp_path / "out" / "config").mkdir(parents=True)
    (tmp_path / "out" / "config" / "s.yaml").write_bytes(source.read_bytes())
    project = StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert project.configuration().value["cards"] == "cards/run.dat"


def test_init_refuses_a_file_of_the_copy_name_that_is_not_a_copy(
    tmp_path: Path,
) -> None:
    copy_path = tmp_path / "out" / "config" / "s.yaml"
    copy_path.parent.mkdir(parents=True)
    copy_path.write_text("other: 1\n")
    source = settings_file(tmp_path / "a")
    message = (
        f"{copy_path} is already there and is not a copy of {source}. Move it away."
    )
    with pytest.raises(FileExistsError, match=f"^{re.escape(message)}$"):
        StudyProject.init("out", source, project_dir=tmp_path / "out")
    assert not (tmp_path / "out" / "project.json").exists()
    assert copy_path.read_text() == "other: 1\n"


def test_a_kind_of_project_refuses_a_file_before_it_is_copied(tmp_path: Path) -> None:
    class SeededProject(StudyProject):
        @classmethod
        def _validate_source(cls, source_path: Path) -> None:
            raise ValueError(f"{source_path} has no seeds")

    with pytest.raises(ValueError, match="has no seeds$"):
        SeededProject.init(
            "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
        )
    assert not (tmp_path / "out").exists()
    project = StudyProject.init(
        "out", settings_file(tmp_path / "a"), project_dir=tmp_path / "out"
    )
    assert type(StudyProject(tmp_path / "out")) is StudyProject
    assert type(project) is StudyProject


class PathsProject(StudyProject):
    """A study whose jobs read each path that its settings list as ``paths``."""

    @classmethod
    def _named_paths(cls, source_path: Path) -> list[str]:
        return list(YAMLFile.read(source_path).value["paths"])


LINKED_SETTINGS = "paths: [cards, cards/run.dat, decay.dat, decay.dat]\n"
LINKED_FILES = ("cards/run.dat", "cards/sub/top.dat", "cards/.DS_Store", "decay.dat")


def linked_study(tmp_path: Path, *, symlink: bool = True) -> PathsProject:
    """Make a project of a study that names a directory and two files."""
    source_dir = tmp_path / "a"
    source = settings_file(source_dir, LINKED_SETTINGS)
    for name in LINKED_FILES:
        (source_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (source_dir / name).write_text(f"{name}\n")
    project_dir = tmp_path / ("linked" if symlink else "copied")
    return PathsProject.init(
        project_dir.name, source, project_dir=project_dir, symlink=symlink
    )


def config_files(project: Project[YAMLFile]) -> list[str]:
    """Return the path of each file in the config directory of `project`."""
    return sorted(
        path.relative_to(project.config_dir).as_posix()
        for path in project.config_dir.rglob("*")
        if path.is_file() or path.is_symlink()
    )


def test_init_links_each_named_path_and_records_what_a_copy_would(
    tmp_path: Path,
) -> None:
    project = linked_study(tmp_path)
    source_dir = (tmp_path / "a").resolve()
    config_dir = project.config_dir
    assert sorted(path.name for path in config_dir.iterdir()) == [
        "cards",
        "decay.dat",
        "s.yaml",
    ]
    assert (config_dir / "cards").readlink() == source_dir / "cards"
    assert (config_dir / "decay.dat").readlink() == source_dir / "decay.dat"
    assert not (config_dir / "s.yaml").is_symlink()
    copied = linked_study(tmp_path, symlink=False)
    assert project.record.configuration == copied.record.configuration
    assert list(project.record.configuration.files) == [
        "cards/run.dat",
        "cards/sub/top.dat",
        "decay.dat",
    ]
    assert project.configuration() == YAMLFile.read(project.configuration_path)


def test_a_linked_file_that_changed_is_refused(tmp_path: Path) -> None:
    project = linked_study(tmp_path)
    source_dir = tmp_path / "a"
    (source_dir / "decay.dat").write_text("edited\n")
    (source_dir / "cards" / "sub" / "top.dat").unlink()
    with pytest.raises(ChangedConfigurationError) as refusal:
        project.configuration()
    assert re.search(r"\n  cards/sub/top\.dat +does not exist\n", str(refusal.value))
    assert re.search(r"\n  decay\.dat +has been modified\n", str(refusal.value))


def test_init_keeps_the_links_that_an_earlier_init_left(tmp_path: Path) -> None:
    project = linked_study(tmp_path)
    (project.project_dir / "project.json").unlink()
    again = PathsProject.init(
        "linked",
        tmp_path / "a" / "study.yaml",
        project_dir=project.project_dir,
        symlink=True,
    )
    assert again.record == project.record


def test_init_copies_nothing_through_a_link(tmp_path: Path) -> None:
    project = linked_study(tmp_path)
    (project.project_dir / "project.json").unlink()
    source_path = tmp_path / "a" / "cards" / "run.dat"
    copy_path = project.config_dir / "cards" / "run.dat"
    link_path = project.config_dir / "cards"
    message = (
        f"{copy_path} leads through {link_path}, which is a symbolic link to "
        f"{link_path.readlink()}. Move the link away."
    )
    with pytest.raises(FileExistsError, match=f"^{re.escape(message)}$"):
        PathsProject.init(
            "linked", tmp_path / "a" / "study.yaml", project_dir=project.project_dir
        )
    assert source_path.stat().st_mode & stat.S_IWUSR


def test_realize_replaces_each_link_by_a_read_only_copy(tmp_path: Path) -> None:
    project = linked_study(tmp_path)
    record = project.record
    assert project.realize_links() == ["cards", "decay.dat"]
    assert config_files(project) == [
        "cards/run.dat",
        "cards/sub/top.dat",
        "decay.dat",
        "s.yaml",
    ]
    for relative_path in record.configuration.files:
        path = project.config_dir / relative_path
        assert not path.is_symlink()
        assert not path.stat().st_mode & stat.S_IWUSR
    assert PathsProject(project.project_dir).record == record
    (tmp_path / "a" / "decay.dat").write_text("edited\n")
    assert project.configuration() == YAMLFile.read(project.configuration_path)
    assert project.realize_links() == []


def test_realize_refuses_a_changed_file_and_replaces_no_link(tmp_path: Path) -> None:
    project = linked_study(tmp_path)
    (tmp_path / "a" / "decay.dat").write_text("edited\n")
    with pytest.raises(ChangedConfigurationError):
        project.realize_links()
    assert (project.config_dir / "cards").is_symlink()
    assert (project.config_dir / "decay.dat").is_symlink()
    assert sorted(path.name for path in project.config_dir.iterdir()) == [
        "cards",
        "decay.dat",
        "s.yaml",
    ]


def test_realize_finishes_a_replacement_that_stopped_half_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = linked_study(tmp_path)
    rename = Path.rename

    def stop_before_the_copy_moves(self: Path, target: Path) -> Path:
        if self.name.endswith(".copy"):
            raise KeyboardInterrupt
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", stop_before_the_copy_moves)
    with pytest.raises(KeyboardInterrupt):
        project.realize_links()
    monkeypatch.undo()
    assert not (project.config_dir / "cards").exists()
    assert project.realize_links() == ["cards", "decay.dat"]
    assert config_files(project) == [
        "cards/run.dat",
        "cards/sub/top.dat",
        "decay.dat",
        "s.yaml",
    ]
