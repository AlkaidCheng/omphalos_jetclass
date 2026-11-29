from pathlib import Path

import pytest

from omphjc.config_paths import catalogue_names, catalogue_path, resolve_catalogue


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


def test_an_unknown_name_and_a_missing_file_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="^omphjc includes no catalogue named 'x'; "):
        resolve_catalogue("x")
    with pytest.raises(FileNotFoundError, match="is not a file$"):
        resolve_catalogue(str(tmp_path / "missing.yaml"))
