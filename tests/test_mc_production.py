import re
from pathlib import Path

import pytest

from omphjc.config_paths import catalogue_path
from omphjc.processes import CatalogueError, CatalogueFile, default_catalogue
from omphjc.projects import MCProduction


def test_a_production_runs_the_processes_of_its_catalogue(
    tmp_path: Path, omphjc_home: Path
) -> None:
    production = MCProduction.init("dev", catalogue_path(), root_dir=tmp_path)
    assert MCProduction.registry().home_dir == omphjc_home.resolve()
    assert MCProduction.registry().entries() == {"dev": tmp_path}
    assert production.configuration_path == tmp_path / "catalogue.yaml"
    assert type(production.configuration()) is CatalogueFile
    assert production.source_dir == catalogue_path().parent.resolve()
    assert production.processes() == dict(default_catalogue())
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
