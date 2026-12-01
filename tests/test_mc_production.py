import re
import shutil
from pathlib import Path

import pytest

from omphjc.config_paths import catalogue_path, config_dir, export_config
from omphjc.processes import CatalogueError, CatalogueFile, default_catalogue
from omphjc.projects import MCProduction, UncopiedPath
from omphjc.tools.madgraph.ufo_model import UFOModel


def test_a_production_runs_the_processes_of_its_catalogue(
    tmp_path: Path, omphjc_home: Path
) -> None:
    production = MCProduction.init("dev", catalogue_path(), root_dir=tmp_path)
    assert MCProduction.registry().home_dir == omphjc_home.resolve()
    assert MCProduction.registry().entries() == {"dev": tmp_path}
    assert production.configuration_path == tmp_path / "config" / "catalogue.yaml"
    assert type(production.configuration()) is CatalogueFile
    assert list(production.processes()) == list(default_catalogue())
    assert production.name == "dev"
    assert production.record.kind == "mc-production"
    assert MCProduction.from_dir(tmp_path) == production


def test_a_production_refuses_a_file_that_is_not_a_catalogue(tmp_path: Path) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("processes: [X]\n", encoding="utf-8")
    message = f"Catalogue {broken}: processes must be a mapping, got ['X']"
    with pytest.raises(CatalogueError, match=f"^{re.escape(message)}$"):
        MCProduction.init("runs", broken, root_dir=tmp_path / "runs")
    assert not (tmp_path / "runs").exists()


def edited_catalogue(directory: Path, old: str, new: str) -> Path:
    """Export the package's configuration to `directory` with one edit of the catalogue.

    Return the path of the edited catalogue.
    """
    path = export_config(directory) / "jetclass.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    return path


def test_a_production_copies_every_path_that_its_catalogue_names(
    tmp_path: Path,
) -> None:
    production = MCProduction.init("dev", catalogue_path(), root_dir=tmp_path)
    copied = sorted(path.name for path in production.config_dir.iterdir())
    assert copied == ["catalogue.yaml", "delphes", "madspin", "models", "references"]
    references_dir = production.config_dir / "references"
    assert [path.name for path in references_dir.iterdir()] == ["jetclass"]
    assert sorted(path.name for path in (references_dir / "jetclass").iterdir()) == (
        sorted(default_catalogue())
    )
    madspin_dir = production.config_dir / "madspin"
    assert sorted(path.name for path in madspin_dir.iterdir()) == [
        "TTBar.dat",
        "TTBarLep.dat",
    ]
    for model in ("heft", "heft_c_mass_jetclass"):
        copy_dir = production.config_dir / "models" / model
        assert UFOModel.read(copy_dir) == UFOModel.read(config_dir() / "models" / model)
    specs = production.processes()
    config = production.config_dir
    assert {spec.base_dir for spec in specs.values()} == {config}
    assert specs["TTBar"].resolved_path("madspin_card") == madspin_dir / "TTBar.dat"
    assert specs["HToBB"].resolved_path("delphes_card").parent == config / "delphes"
    assert specs["HToBB"].resolved_path("model_dir") == config / "models" / "heft"
    assert specs["TTBar"].resolved_path("model_dir", required=False) is None
    assert specs["HToBB"].resolved_path("reference_cards") == (
        references_dir / "jetclass" / "HToBB"
    )
    assert production.uncopied_paths() == []


def test_a_production_copies_the_card_that_one_process_gives(tmp_path: Path) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config", "  HToBB:", "  HToBB:\n    delphes_card: delphes/own.tcl"
    )
    (tmp_path / "config" / "delphes" / "own.tcl").write_text("set ExecutionPath {}\n")
    production = MCProduction.init("dev", catalogue, root_dir=tmp_path / "dev")
    delphes_dir = production.config_dir / "delphes"
    assert sorted(path.name for path in delphes_dir.iterdir()) == [
        "delphes_card_JetClass.tcl",
        "own.tcl",
    ]
    specs = production.processes()
    assert specs["HToBB"].resolved_path("delphes_card") == delphes_dir / "own.tcl"
    assert specs["HToCC"].resolved_path("delphes_card") == (
        delphes_dir / "delphes_card_JetClass.tcl"
    )


def test_a_production_needs_no_models_directory(tmp_path: Path) -> None:
    catalogue = export_config(tmp_path / "config") / "jetclass.yaml"
    shutil.rmtree(tmp_path / "config" / "models")
    production = MCProduction.init("dev", catalogue, root_dir=tmp_path / "dev")
    assert not (production.config_dir / "models").exists()
    spec = production.processes()["HToBB"]
    assert spec.resolved_path("model_dir", required=False) is None
    assert production.uncopied_paths() == [
        UncopiedPath("models_dir", "models", "no such directory")
    ]


def test_a_copied_production_reads_its_own_files(tmp_path: Path) -> None:
    MCProduction.init("dev", catalogue_path(), root_dir=tmp_path / "first")
    shutil.copytree(tmp_path / "first", tmp_path / "second")
    moved = MCProduction.from_dir(tmp_path / "second")
    madspin_card_path = moved.processes()["TTBar"].resolved_path("madspin_card")
    assert madspin_card_path.is_relative_to(tmp_path / "second")


def test_a_production_leaves_an_absolute_path_where_it_is(tmp_path: Path) -> None:
    card_path = tmp_path / "cards" / "detector.tcl"
    card_path.parent.mkdir()
    card_path.write_text("set ExecutionPath {}\n")
    catalogue = edited_catalogue(
        tmp_path / "config",
        "delphes_card: delphes/delphes_card_JetClass.tcl",
        f"delphes_card: {card_path}",
    )
    production = MCProduction.init("dev", catalogue, root_dir=tmp_path / "dev")
    assert not (production.config_dir / "delphes").exists()
    assert production.processes()["HToBB"].resolved_path("delphes_card") == card_path
    assert production.uncopied_paths() == [
        UncopiedPath("delphes_card", str(card_path), "absolute path, read where it is")
    ]


def test_a_production_refuses_a_card_that_is_not_beside_its_catalogue(
    tmp_path: Path,
) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config",
        "madspin_card: madspin/TTBar.dat",
        "madspin_card: madspin/missing.dat",
    )
    with pytest.raises(FileNotFoundError, match="madspin/missing.dat"):
        MCProduction.init("dev", catalogue, root_dir=tmp_path / "dev")
    assert not (tmp_path / "dev").exists()


def test_a_production_refuses_a_path_that_leaves_the_directory_of_its_catalogue(
    tmp_path: Path,
) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config",
        "madspin_card: madspin/TTBar.dat",
        "madspin_card: ../cards/TTBar.dat",
    )
    (tmp_path / "cards").mkdir()
    (tmp_path / "cards" / "TTBar.dat").write_text("decay t > w+ b\n")
    message = (
        f"{catalogue} names '../cards/TTBar.dat', which is outside the directory of "
        f"the file, {tmp_path / 'config'}. Move it into that directory, or give its "
        "absolute path."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        MCProduction.init("dev", catalogue, root_dir=tmp_path / "dev")
    assert not (tmp_path / "dev").exists()


@pytest.mark.parametrize("name", ["config", "Config", "project.json"])
def test_a_production_refuses_a_process_named_after_an_entry_of_the_project(
    tmp_path: Path, name: str
) -> None:
    catalogue = edited_catalogue(tmp_path / "config", "  HToBB:", f"  {name}:")
    message = (
        f'The process name "{name}" is taken by an entry of the project directory. '
        f"Rename the process in {catalogue}."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        MCProduction.init("dev", catalogue, root_dir=tmp_path / "dev")
    assert not (tmp_path / "dev").exists()
