import os
import re
from pathlib import Path

import pytest

from omphjc.config_paths import (
    catalogue_names,
    catalogue_path,
    resolve_catalogue,
    user_home_dir,
)
from omphjc.exceptions import MissingFileError, UnreadableFileError


def test_the_package_includes_the_jetclass_catalogue() -> None:
    assert catalogue_names() == ["jetclass"]
    assert catalogue_path() == catalogue_path("jetclass")
    assert catalogue_path().name == "jetclass.yaml"


def test_a_catalogue_is_named_or_given_by_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert resolve_catalogue("jetclass") == catalogue_path("jetclass")
    study = tmp_path / "study.yml"
    study.write_text("processes: {}\n")
    assert resolve_catalogue(str(study)) == study
    monkeypatch.chdir(tmp_path)
    assert resolve_catalogue("study.yml") == Path("study.yml")
    (tmp_path / "jetclass").write_text("processes: {}\n")
    assert resolve_catalogue("jetclass") == catalogue_path("jetclass")


def test_an_unknown_name_and_a_path_that_is_not_a_file_are_refused(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="^omphjc includes no catalogue named 'x'; "):
        resolve_catalogue("x")
    (tmp_path / "folder.yaml").mkdir()
    for name, error_class, problem in (
        ("missing.yaml", MissingFileError, "does not exist"),
        ("folder.yaml", UnreadableFileError, "is a directory"),
    ):
        path = str(tmp_path / name)
        with pytest.raises(error_class, match=f"^{re.escape(path)} {problem}$"):
            resolve_catalogue(path)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_catalogue_in_a_directory_that_cannot_be_searched_is_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "locked" / "study.yaml"
    path.parent.mkdir()
    path.write_text("processes: {}\n")
    path.parent.chmod(0)
    try:
        with pytest.raises(UnreadableFileError) as refusal:
            resolve_catalogue(str(path))
    finally:
        path.parent.chmod(0o755)
    assert str(refusal.value) == f"{path} cannot be read (Permission denied)"


def test_the_user_directory_is_the_one_that_the_variable_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMPHJC_HOME", str(tmp_path / "omphjc"))
    assert user_home_dir() == tmp_path / "omphjc"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OMPHJC_HOME", "relative")
    assert user_home_dir() == tmp_path / "relative"


@pytest.mark.parametrize("unset", [True, False])
def test_the_user_directory_is_in_the_home_directory_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unset: bool
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    if unset:
        monkeypatch.delenv("OMPHJC_HOME")
    else:
        monkeypatch.setenv("OMPHJC_HOME", "")
    assert user_home_dir() == tmp_path / ".omphjc"
