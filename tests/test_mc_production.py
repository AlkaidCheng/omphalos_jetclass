import os
import re
import shutil
from pathlib import Path

import pytest
from catalogue_edits import edited_catalogue

from omphjc.config_paths import catalogue_path, config_dir, export_config
from omphjc.exceptions import FileReadError, MissingFileError, UnreadableFileError
from omphjc.jobs import JobIdentity
from omphjc.processes import (
    CatalogueError,
    CatalogueFile,
    default_catalogue,
    read_catalogue,
)
from omphjc.projects import (
    CataloguePath,
    ChangedConfigurationError,
    CopyState,
    MCProduction,
)
from omphjc.schema import DirectoryPathField, FilePathField
from omphjc.tasks import MadGraphGeneration
from omphjc.tools.madgraph.ufo_model import UFOModel


def _uncopied_paths(production: MCProduction) -> list[tuple[str, str, str | None]]:
    """Return each path of the catalogue that `production` holds no copy of.

    A path is given by its key, as the catalogue writes it, and with the reason.
    """
    return [
        (path.key, path.path_field.raw_path, path.uncopied_reason)
        for path in production.catalogue_paths()
        if path.uncopied_reason is not None
    ]


def test_a_production_runs_the_processes_of_its_catalogue(
    tmp_path: Path, omphjc_home: Path
) -> None:
    production = MCProduction.init("dev", catalogue_path(), project_dir=tmp_path)
    assert MCProduction.registry().home_dir == omphjc_home.resolve()
    assert MCProduction.registry().entries() == {"dev": tmp_path}
    assert production.configuration_path == tmp_path / "config" / "catalogue.yaml"
    assert type(production.configuration()) is CatalogueFile
    assert list(production.processes) == list(default_catalogue())
    assert production.name == "dev"
    assert production.record.kind == "mc-production"
    assert MCProduction(tmp_path) == production


def test_a_production_refuses_a_file_that_is_not_a_catalogue(tmp_path: Path) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("processes: [X]\n", encoding="utf-8")
    message = (
        f"{broken} is not a valid catalogue: `processes` must be a mapping, got ['X']"
    )
    with pytest.raises(CatalogueError, match=f"^{re.escape(message)}$") as caught:
        MCProduction.init("runs", broken, project_dir=tmp_path / "runs")
    assert (caught.value.path, caught.value.reason) == (
        broken,
        "`processes` must be a mapping, got ['X']",
    )
    assert not (tmp_path / "runs").exists()


def test_a_production_copies_every_path_that_its_catalogue_names(
    tmp_path: Path,
) -> None:
    production = MCProduction.init("dev", catalogue_path(), project_dir=tmp_path)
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
    specs = production.processes
    config = production.config_dir
    assert {spec.base_dir for spec in specs.values()} == {config}
    assert specs["TTBar"].resolved_path("madspin_card") == madspin_dir / "TTBar.dat"
    assert specs["HToBB"].resolved_path("delphes_card").parent == config / "delphes"
    assert specs["HToBB"].resolved_path("model_dir") == config / "models" / "heft"
    assert specs["TTBar"].resolved_path("model_dir", required=False) is None
    assert specs["HToBB"].resolved_path("reference_cards") == (
        references_dir / "jetclass" / "HToBB"
    )
    assert _uncopied_paths(production) == []


def test_a_production_copies_the_card_that_one_process_gives(tmp_path: Path) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config", "  HToBB:", "  HToBB:\n    delphes_card: delphes/own.tcl"
    )
    (tmp_path / "config" / "delphes" / "own.tcl").write_text("set ExecutionPath {}\n")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    delphes_dir = production.config_dir / "delphes"
    assert sorted(path.name for path in delphes_dir.iterdir()) == [
        "delphes_card_JetClass.tcl",
        "own.tcl",
    ]
    specs = production.processes
    assert specs["HToBB"].resolved_path("delphes_card") == delphes_dir / "own.tcl"
    assert specs["HToCC"].resolved_path("delphes_card") == (
        delphes_dir / "delphes_card_JetClass.tcl"
    )


def test_a_production_needs_no_models_directory(tmp_path: Path) -> None:
    catalogue = export_config(tmp_path / "config") / "jetclass.yaml"
    shutil.rmtree(tmp_path / "config" / "models")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    assert not (production.config_dir / "models").exists()
    spec = production.processes["HToBB"]
    assert spec.resolved_path("model_dir", required=False) is None
    assert _uncopied_paths(production) == [
        ("models_dir", "models", "no such directory")
    ]


def test_a_copied_production_reads_its_own_files(tmp_path: Path) -> None:
    MCProduction.init("dev", catalogue_path(), project_dir=tmp_path / "first")
    shutil.copytree(tmp_path / "first", tmp_path / "second")
    moved = MCProduction(tmp_path / "second")
    madspin_card_path = moved.processes["TTBar"].resolved_path("madspin_card")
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
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    assert not (production.config_dir / "delphes").exists()
    assert production.processes["HToBB"].resolved_path("delphes_card") == card_path
    assert _uncopied_paths(production) == [
        ("delphes_card", str(card_path), "absolute path, read where it is")
    ]


def test_a_production_says_where_each_path_of_its_catalogue_leads(
    tmp_path: Path,
) -> None:
    card_path = tmp_path / "cards" / "detector.tcl"
    card_path.parent.mkdir()
    card_path.write_text("set ExecutionPath {}\n")
    catalogue = edited_catalogue(
        tmp_path / "config",
        "delphes_card: delphes/delphes_card_JetClass.tcl",
        f"delphes_card: {card_path}",
    )
    shutil.rmtree(tmp_path / "config" / "models")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    paths = production.catalogue_paths()
    models_dir = production.config_dir / "models"
    assert paths[:2] == [
        CataloguePath(
            key="models_dir",
            path_field=DirectoryPathField("models"),
            location=models_dir,
            exists=False,
            in_project=True,
        ),
        CataloguePath(
            key="delphes_card",
            path_field=FilePathField(str(card_path)),
            location=card_path,
            exists=True,
            in_project=False,
        ),
    ]
    assert [(path.problem, path.remedy) for path in paths[:2]] == [(None, None)] * 2
    assert len({(path.key, path.path_field.raw_path) for path in paths}) == len(paths)
    assert all(path.exists and path.in_project for path in paths[2:])
    card_path.unlink()
    card = MCProduction(tmp_path / "dev").catalogue_paths()[1]
    assert (card.exists, card.problem, card.remedy) == (
        False,
        "does not exist",
        "Restore the file, or change the path in the catalogue.",
    )


def test_each_path_of_the_catalogue_is_looked_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    card_path = tmp_path / "card.tcl"
    card_path.write_text("set ExecutionPath {}\n")
    catalogue = edited_catalogue(
        tmp_path / "config",
        "delphes_card: delphes/delphes_card_JetClass.tcl",
        f"delphes_card: {card_path}",
    )
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    looks: list[Path] = []
    stat = os.stat

    def removing_stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        result = stat(path, follow_symlinks=follow_symlinks)
        looks.append(Path(path))
        if Path(path) == card_path:
            card_path.unlink()
        return result

    # The card is removed after the first look, so a second look would see
    # that nothing is there.
    monkeypatch.setattr(os, "stat", removing_stat)
    paths = production.catalogue_paths()
    card = next(path for path in paths if path.location == card_path)
    assert (card.exists, card.problem) == (True, None)
    assert sorted(looks) == sorted(path.location for path in paths)


def test_init_looks_once_at_each_path_that_the_included_catalogue_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looks: list[Path] = []
    stat = os.stat

    def counted_stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        looks.append(Path(path))
        return stat(path, follow_symlinks=follow_symlinks)

    with monkeypatch.context() as counting:
        counting.setattr(os, "stat", counted_stat)
        named = MCProduction._named_paths(catalogue_path())
    processes = read_catalogue(catalogue_path())
    paths = MCProduction._find_catalogue_paths(
        processes, config_dir().resolve(), refuse=False
    )
    locations = [path.location for path in paths]
    assert len(locations) == len(set(locations)) == 14
    assert sorted(look for look in looks if look in locations) == sorted(locations)
    assert named == [path.path_field.raw_path for path in paths]


@pytest.mark.parametrize(
    ("absolute", "exists", "copy_state", "uncopied_reason"),
    [
        (False, True, CopyState.RELATIVE, None),
        (True, True, CopyState.ABSOLUTE, "absolute path, read where it is"),
        (False, False, CopyState.MISSING, "no such file"),
        (True, False, CopyState.MISSING, "no such file"),
    ],
)
def test_a_project_copies_a_path_of_its_catalogue_that_is_relative_and_exists(
    tmp_path: Path,
    absolute: bool,
    exists: bool,
    copy_state: CopyState,
    uncopied_reason: str | None,
) -> None:
    location = tmp_path / "delphes" / "card.tcl"
    if exists:
        location.parent.mkdir()
        location.touch()
    raw_path = str(location) if absolute else "delphes/card.tcl"
    path = CataloguePath(
        key="delphes_card",
        path_field=FilePathField(raw_path),
        location=location,
        exists=exists,
        in_project=True,
    )
    assert path.copy_state is copy_state
    assert path.is_copied is (copy_state is CopyState.RELATIVE)
    assert path.uncopied_reason == uncopied_reason


def test_a_production_refuses_a_card_that_is_not_beside_its_catalogue(
    tmp_path: Path,
) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config",
        "madspin_card: madspin/TTBar.dat",
        "madspin_card: madspin/missing.dat",
    )
    with pytest.raises(FileNotFoundError, match="madspin/missing.dat"):
        MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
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
        MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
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
        MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    assert not (tmp_path / "dev").exists()


def test_a_production_makes_a_job_of_a_process_of_its_catalogue(
    tmp_path: Path, production: MCProduction
) -> None:
    job = production.job("HToBB", 2)
    assert job.project == production
    assert job.spec == production.processes["HToBB"]
    assert (job.job_id, job.seed) == (2, 10000002)
    assert job.job_dir == tmp_path / "HToBB" / "job_2"
    assert not (tmp_path / "HToBB").exists()
    known = ", ".join(default_catalogue())
    unknown = f"unknown process 'HToTauTau'; choose from {known}"
    with pytest.raises(KeyError, match=re.escape(unknown)):
        production.job("HToTauTau", 1)
    with pytest.raises(ValueError, match="job_id must be positive, got 0"):
        production.job("HToBB", 0)


def test_a_production_finds_its_jobs_by_process_and_job_number(
    production: MCProduction,
) -> None:
    assert production.jobs() == []
    for process, job_id in [("TTBar", 2), ("HToBB", 10), ("HToBB", 9), ("TTBar", 1)]:
        production.job(process, job_id).record_identity()
    jobs = production.jobs()
    assert [(job.spec.name, job.job_id) for job in jobs] == [
        ("HToBB", 9),
        ("HToBB", 10),
        ("TTBar", 1),
        ("TTBar", 2),
    ]
    assert jobs[0] == production.job("HToBB", 9)
    assert {job.project for job in jobs} == {production}
    assert production.jobs("TTBar") == jobs[2:]
    assert production.jobs("HToCC") == []
    with pytest.raises(KeyError, match="unknown process 'HToTauTau'; choose from"):
        production.jobs("HToTauTau")


def test_a_production_reads_the_job_json_of_each_job_once(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    for process, job_id in [("HToBB", 1), ("HToBB", 2), ("TTBar", 1)]:
        production.job(process, job_id).record_identity()
    read_paths: list[Path] = []
    read = JobIdentity.read

    def counted_read(path: Path) -> JobIdentity:
        read_paths.append(path)
        return read(path)

    monkeypatch.setattr(JobIdentity, "read", counted_read)
    jobs = production.jobs()
    assert sorted(read_paths) == [job.identity_path for job in jobs]
    read_paths.clear()
    for job in jobs:
        job.record_identity()
    assert read_paths == []
    assert production.jobs("HToBB") == jobs[:2]
    assert sorted(read_paths) == [job.identity_path for job in jobs[:2]]


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_production_refuses_a_job_directory_that_cannot_be_searched(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    job.record_identity()
    refusal = (
        f'The jobs of the project "{production.name}" cannot all be found: '
        f"{job.identity_path} cannot be read (Permission denied)"
    )
    job.job_dir.chmod(0)
    try:
        for process in (None, "HToBB"):
            with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
                production.jobs(process)
    finally:
        job.job_dir.chmod(0o755)
    assert production.jobs() == [job]


def test_a_production_refuses_a_job_json_that_is_a_link_to_nothing(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    job.record_identity()
    job.identity_path.unlink()
    job.identity_path.symlink_to(job.job_dir / "missing.json")
    refusal = (
        f'The jobs of the project "{production.name}" cannot all be found: '
        f"{job.identity_path} does not exist"
    )
    with pytest.raises(MissingFileError, match=f"^{re.escape(refusal)}$"):
        production.jobs()


def test_a_production_refuses_a_job_whose_seed_is_not_its_own(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    job.job_dir.mkdir(parents=True)
    JobIdentity(process="HToBB", job_id=1, seed=20_000_001).write(job.identity_path)
    refusal = (
        "The current configuration is inconsistent with that of the existing"
        f" job in {job.job_dir} (job.json):\n  seed: expected 20000001, got 10000001"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}"):
        production.jobs()


@pytest.mark.parametrize("process", ["TTBar", "HToBB"])
def test_a_production_lists_a_job_only_if_its_own_job_json_agrees(
    production: MCProduction, process: str
) -> None:
    job = production.job("TTBar", 3)
    job.job_dir.mkdir(parents=True)
    JobIdentity(process="TTBar", job_id=3, seed=1).create(job.identity_path)
    misplaced_dir = production.job_dir("HToBB", 1)
    misplaced_dir.mkdir(parents=True)
    job.identity.create(misplaced_dir / JobIdentity.file_name)
    with pytest.raises(ValueError, match="seed: expected 1, got") as direct:
        production.job("TTBar", 3)
    with pytest.raises(ValueError) as listed:
        production.jobs(process)
    assert str(listed.value) == str(direct.value)


def test_a_production_gives_the_tasks_of_every_job(
    production: MCProduction, mg5_path: Path
) -> None:
    assert production.tasks() == []
    tasks = [
        MadGraphGeneration(
            production.job("HToBB", job_id), n_events=1, program_path=mg5_path
        )
        for job_id in (2, 1)
    ]
    for task in tasks:
        task.run()
    assert production.tasks() == tasks[::-1]


def test_a_production_refuses_a_job_in_a_directory_of_another_name(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 3)
    job.record_identity()
    job.job_dir.rename(job.job_dir.with_name("job_4"))
    misplaced = (
        "job.json identifies job 3 of HToBB, whose directory is named HToBB/job_3"
        ".\nName the directory HToBB/job_3 again, or remove it."
    )
    with pytest.raises(FileReadError, match=f"{re.escape(misplaced)}$"):
        production.jobs()
    with pytest.raises(FileReadError, match=f"{re.escape(misplaced)}$"):
        production.jobs("HToBB")
    assert production.jobs("TTBar") == []
    misplaced_path = job.job_dir.with_name("job_4") / JobIdentity.file_name
    JobIdentity(process="HToBB", job_id=3, seed=5).write(misplaced_path)
    with pytest.raises(FileReadError, match=f"{re.escape(misplaced)}$"):
        production.jobs()


def test_a_production_refuses_a_job_of_a_process_that_it_does_not_define(
    production: MCProduction,
) -> None:
    job_dir = production.project_dir / "HToTauTau" / "job_1"
    job_dir.mkdir(parents=True)
    JobIdentity(process="HToTauTau", job_id=1, seed=1).create(job_dir / "job.json")
    unknown = (
        "job.json names the process HToTauTau, which the catalogue of its "
        f"project, {production.configuration_path}, does not define."
        "\nMove the job to the project that it was made in."
    )
    with pytest.raises(FileReadError, match=f"{re.escape(unknown)}$"):
        production.jobs()
    assert production.jobs("HToBB") == []


def test_a_production_copies_a_model_without_what_is_not_part_of_it(
    tmp_path: Path,
) -> None:
    source_dir = export_config(tmp_path / "source")
    model_dir = source_dir / "models" / "heft"
    (model_dir / "__pycache__").mkdir()
    (model_dir / "__pycache__" / "particles.cpython-312.pyc").write_bytes(b"code")
    (model_dir / "py3_model.pkl").write_bytes(b"cache")
    (model_dir / ".DS_Store").write_bytes(b"folder view")
    production = MCProduction.init(
        "dev", source_dir / "jetclass.yaml", project_dir=tmp_path / "dev"
    )
    copy_dir = production.config_dir / "models" / "heft"
    assert sorted(path.name for path in copy_dir.iterdir()) == sorted(
        path.name for path in (config_dir() / "models" / "heft").iterdir()
    )
    assert not any(
        relative_path.startswith("models/heft/__pycache__")
        or relative_path.endswith((".pkl", ".DS_Store"))
        for relative_path in production.record.configuration.files
    )


def test_a_linked_production_reads_its_models_through_one_link(
    tmp_path: Path,
) -> None:
    source_dir = export_config(tmp_path / "source").resolve()
    production = MCProduction.init(
        "dev", source_dir / "jetclass.yaml", project_dir=tmp_path / "dev", symlink=True
    )
    models_dir = production.config_dir / "models"
    assert models_dir.readlink() == source_dir / "models"
    model_dir = production.job("HToBB", 1).spec.resolved_path("model_dir")
    assert UFOModel.read(model_dir) == UFOModel.read(config_dir() / "models" / "heft")
    assert "models" in production.realize_links()
    assert not models_dir.is_symlink()
    assert UFOModel.read(model_dir) == UFOModel.read(config_dir() / "models" / "heft")


def test_a_production_refuses_a_job_once_a_copied_model_is_removed(
    tmp_path: Path,
) -> None:
    production = MCProduction.init("dev", catalogue_path(), project_dir=tmp_path)
    shutil.rmtree(production.config_dir / "models" / "heft")
    finding = re.compile(r"\n  models/heft/particles\.py +does not exist\n")
    with pytest.raises(ChangedConfigurationError, match=finding):
        production.job("HToBB", 1)


def test_a_production_reads_its_catalogue_once(tmp_path: Path) -> None:
    production = MCProduction.init("dev", catalogue_path(), project_dir=tmp_path)
    processes = production.processes
    with pytest.raises(TypeError):
        processes["HToBB"] = processes["HToCC"]  # type: ignore[index]
    shutil.rmtree(production.config_dir / "models" / "heft")
    assert production.job("HToBB", 1).spec is processes["HToBB"]
    with pytest.raises(ChangedConfigurationError, match="does not exist"):
        MCProduction(tmp_path).job("HToBB", 1)
