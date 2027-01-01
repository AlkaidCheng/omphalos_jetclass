import json
import os
import re
import shlex
import shutil
from pathlib import Path

import pytest
from catalogue_edits import edited_catalogue

from omphjc.config_paths import catalogue_path, config_dir, export_config
from omphjc.exceptions import (
    FileReadError,
    InvalidFileError,
    MissingFileError,
    UnreadableFileError,
)
from omphjc.integer_ranges import IntegerRanges
from omphjc.jobs import Job, JobIdentity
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
    JobSpecification,
    MCProduction,
    RecordedJobs,
)
from omphjc.schema import DirectoryPathField, FilePathField
from omphjc.tasks import MadGraphGeneration
from omphjc.tools.madgraph.process import model_directory
from omphjc.tools.madgraph.ufo_model import UFOModel


@pytest.fixture
def new_production(tmp_path: Path) -> MCProduction:
    """Return a project of the package's catalogue in which no job is specified."""
    return MCProduction.init("new", catalogue_path(), project_dir=tmp_path / "new")


def _specification_names(production: MCProduction, process: str) -> list[str]:
    """Return the names of the specification records of `process`, sorted."""
    specifications_dir = production.project_dir / "specifications" / process
    return sorted(path.name for path in specifications_dir.iterdir())


def _record_identity_unspecified(
    production: MCProduction, process: str, job_id: int, seed: int | None = None
) -> Path:
    """Write the ``job.json`` of a job that has no specification; return its path.

    Without `seed`, the job has the seed that the catalogue gives a new one.
    """
    if seed is None:
        seed = production.processes[process].seed_offset + job_id
    identity_path = production.job_dir(process, job_id) / JobIdentity.file_name
    identity_path.parent.mkdir(parents=True)
    JobIdentity(process=process, job_id=job_id, seed=seed).create(identity_path)
    return identity_path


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
    assert (
        specs["TTBar"].resolved_path("madgraph.madspin_card")
        == madspin_dir / "TTBar.dat"
    )
    assert (
        specs["HToBB"].resolved_path("delphes.detector_card").parent
        == config / "delphes"
    )
    assert (
        model_directory(specs["HToBB"].madgraph, base_dir=config)
        == config / "models" / "heft"
    )
    assert model_directory(specs["TTBar"].madgraph, base_dir=config) is None
    assert specs["HToBB"].resolved_path("reference_cards") == (
        references_dir / "jetclass" / "HToBB"
    )
    assert _uncopied_paths(production) == []


def test_a_production_copies_the_card_that_one_process_gives(tmp_path: Path) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config",
        "  HToBB:",
        "  HToBB:\n    delphes:\n      detector_card: delphes/own.tcl",
    )
    (tmp_path / "config" / "delphes" / "own.tcl").write_text("set ExecutionPath {}\n")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    delphes_dir = production.config_dir / "delphes"
    assert sorted(path.name for path in delphes_dir.iterdir()) == [
        "delphes_card_JetClass.tcl",
        "own.tcl",
    ]
    specs = production.processes
    assert (
        specs["HToBB"].resolved_path("delphes.detector_card") == delphes_dir / "own.tcl"
    )
    assert specs["HToCC"].resolved_path("delphes.detector_card") == (
        delphes_dir / "delphes_card_JetClass.tcl"
    )


def test_a_production_needs_no_models_directory(tmp_path: Path) -> None:
    catalogue = export_config(tmp_path / "config") / "jetclass.yaml"
    shutil.rmtree(tmp_path / "config" / "models")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    assert not (production.config_dir / "models").exists()
    spec = production.processes["HToBB"]
    assert model_directory(spec.madgraph, base_dir=spec.base_dir) is None
    assert _uncopied_paths(production) == [
        ("madgraph.models_dir", "models", "no such directory")
    ]


def test_a_copied_production_reads_its_own_files(tmp_path: Path) -> None:
    MCProduction.init("dev", catalogue_path(), project_dir=tmp_path / "first")
    shutil.copytree(tmp_path / "first", tmp_path / "second")
    moved = MCProduction(tmp_path / "second")
    madspin_card_path = moved.processes["TTBar"].resolved_path("madgraph.madspin_card")
    assert madspin_card_path.is_relative_to(tmp_path / "second")


def test_a_production_leaves_an_absolute_path_where_it_is(tmp_path: Path) -> None:
    card_path = tmp_path / "cards" / "detector.tcl"
    card_path.parent.mkdir()
    card_path.write_text("set ExecutionPath {}\n")
    catalogue = edited_catalogue(
        tmp_path / "config",
        "detector_card: delphes/delphes_card_JetClass.tcl",
        f"detector_card: {card_path}",
    )
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    assert not (production.config_dir / "delphes").exists()
    assert (
        production.processes["HToBB"].resolved_path("delphes.detector_card")
        == card_path
    )
    assert _uncopied_paths(production) == [
        ("delphes.detector_card", str(card_path), "absolute path, read where it is")
    ]


def test_a_production_says_where_each_path_of_its_catalogue_leads(
    tmp_path: Path,
) -> None:
    card_path = tmp_path / "cards" / "detector.tcl"
    card_path.parent.mkdir()
    card_path.write_text("set ExecutionPath {}\n")
    catalogue = edited_catalogue(
        tmp_path / "config",
        "detector_card: delphes/delphes_card_JetClass.tcl",
        f"detector_card: {card_path}",
    )
    shutil.rmtree(tmp_path / "config" / "models")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    paths = production.catalogue_paths()
    models_dir = production.config_dir / "models"
    assert paths[:2] == [
        CataloguePath(
            key="madgraph.models_dir",
            path_field=DirectoryPathField("models"),
            location=models_dir,
            exists=False,
            in_project=True,
        ),
        CataloguePath(
            key="delphes.detector_card",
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
        "detector_card: delphes/delphes_card_JetClass.tcl",
        f"detector_card: {card_path}",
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
    fields = list(MCProduction._catalogue_fields(read_catalogue(catalogue_path())))
    locations = [path_field.location(spec.base_dir) for spec, _, path_field in fields]
    assert len(locations) == len(set(locations)) == 14
    assert sorted(look for look in looks if look in locations) == sorted(locations)
    assert named == [path_field.raw_path for _, _, path_field in fields]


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
        key="delphes.detector_card",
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


@pytest.mark.parametrize("name", ["config", "Config", "project.json", "specifications"])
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


def test_a_production_gives_its_specified_jobs_by_process_and_job_number(
    new_production: MCProduction,
) -> None:
    production = new_production
    assert production.jobs() == []
    assert production.specify_jobs("TTBar", [2, 1]) == IntegerRanges("1-2")
    assert production.specify_jobs("HToBB", range(9, 11)) == IntegerRanges("9-10")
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
    assert not any(job.job_dir.exists() for job in jobs)
    with pytest.raises(KeyError, match="unknown process 'HToTauTau'; choose from"):
        production.jobs("HToTauTau")


def test_a_specification_is_one_record_for_each_range(
    new_production: MCProduction,
) -> None:
    production = new_production
    production.specify_jobs("HToBB", IntegerRanges("1-500,640"))
    assert _specification_names(production, "HToBB") == ["1-500.json", "640-640.json"]
    record_path = production.project_dir / "specifications" / "HToBB" / "1-500.json"
    assert json.loads(record_path.read_text()) == {
        "schema": 1,
        "process": "HToBB",
        "first_job_id": 1,
        "last_job_id": 500,
    }
    assert production.specified_job_ids("HToBB") == IntegerRanges("1-500,640")
    assert production.specified_job_ids("TTBar") == IntegerRanges()
    assert not (production.project_dir / "HToBB").exists()
    with pytest.raises(KeyError, match="unknown process 'HToTauTau'; choose from"):
        production.specified_job_ids("HToTauTau")


def test_jobs_that_are_specified_already_are_passed_over(
    new_production: MCProduction,
) -> None:
    production = new_production
    production.specify_jobs("HToBB", range(1, 501))
    assert production.specify_jobs("HToBB", range(1, 501)) == IntegerRanges()
    assert _specification_names(production, "HToBB") == ["1-500.json"]
    assert production.specify_jobs("HToBB", range(400, 601)) == IntegerRanges("501-600")
    assert _specification_names(production, "HToBB") == ["1-500.json", "501-600.json"]
    assert production.specified_job_ids("HToBB") == IntegerRanges("1-600")
    job_ids = [job.job_id for job in production.jobs("HToBB")]
    assert job_ids == list(range(1, 601))


def test_a_second_call_finishes_one_that_wrote_only_some_of_its_ranges(
    new_production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    production = new_production
    write = JobSpecification.write

    def write_the_first_range_only(specification: JobSpecification, path: Path) -> None:
        if specification.first_job_id == 640:
            raise KeyboardInterrupt
        write(specification, path)

    with monkeypatch.context() as patched:
        patched.setattr(JobSpecification, "write", write_the_first_range_only)
        with pytest.raises(KeyboardInterrupt):
            production.specify_jobs("HToBB", IntegerRanges("1-500,640"))
    assert _specification_names(production, "HToBB") == ["1-500.json"]
    assert production.specify_jobs(
        "HToBB", IntegerRanges("1-500,640")
    ) == IntegerRanges("640")
    assert production.specified_job_ids("HToBB") == IntegerRanges("1-500,640")


def test_many_jobs_in_a_row_are_one_record(new_production: MCProduction) -> None:
    production = new_production
    production.specify_jobs("HToBB", range(1, 100_001))
    assert _specification_names(production, "HToBB") == ["1-100000.json"]
    assert production.job("HToBB", 100_000).job_id == 100_000
    assert len(production.specified_job_ids("HToBB")) == 100_000


def test_a_job_that_is_not_specified_is_refused_with_the_command(
    new_production: MCProduction,
) -> None:
    production = new_production
    production.specify_jobs("HToBB", [1])
    refusal = (
        'Job 7 of the process "HToBB" is not specified in the project "new".\n'
        "Specify it first:\n"
        f"    omphjc job specify HToBB --jobs 7 --project-dir {production.project_dir}"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        production.job("HToBB", 7)
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        Job(production, "HToBB", 7)


def test_the_command_that_specifies_jobs_names_the_directory_of_its_project(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "my project"
    production = MCProduction.init("spaced", catalogue_path(), project_dir=project_dir)
    command = production.specify_jobs_command("HToBB", IntegerRanges("3,9-10"))
    assert command == (
        f"omphjc job specify HToBB --jobs 3,9-10 --project-dir '{project_dir}'"
    )
    assert shlex.split(command)[-1] == str(project_dir)
    with pytest.raises(ValueError) as refusal:
        production.job("HToBB", 7)
    assert str(refusal.value).splitlines()[-1] == (
        f"    omphjc job specify HToBB --jobs 7 --project-dir '{project_dir}'"
    )
    with pytest.raises(ValueError, match='Job 1 of the process "TTBar" is not'):
        production.job("TTBar", 1)
    with pytest.raises(ValueError, match="^job_id must be positive, got 0$"):
        production.job("HToBB", 0)
    assert not (production.project_dir / "HToBB").exists()


def test_a_number_that_can_be_no_job_is_not_specified(
    new_production: MCProduction,
) -> None:
    production = new_production
    with pytest.raises(ValueError, match="^job_id must be positive, got 0$"):
        production.specify_jobs("HToBB", [0, 1])
    with pytest.raises(ValueError, match="is larger than 900000000"):
        production.specify_jobs("HToBB", [1, 900_000_000])
    with pytest.raises(KeyError, match="unknown process 'HToTauTau'; choose from"):
        production.specify_jobs("HToTauTau", [1])
    assert production.specify_jobs("HToBB", []) == IntegerRanges()
    assert not (production.project_dir / "specifications").exists()


def test_a_job_specified_after_the_production_read_its_jobs_is_found(
    new_production: MCProduction,
) -> None:
    production = new_production
    assert production.specified_job_ids("HToBB") == IntegerRanges()
    production.specify_jobs("HToBB", [7])
    assert production.job("HToBB", 7).job_id == 7
    # Another command specifies a job while this object lives.
    MCProduction(production.project_dir).specify_jobs("HToBB", [8])
    assert production.job("HToBB", 8).job_id == 8


def test_a_production_reads_its_specifications_again_only_for_a_job_it_does_not_know(
    new_production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    new_production.specify_jobs("HToBB", range(1, 4))
    new_production.specify_jobs("HToBB", [9])
    read_paths: list[Path] = []
    read = JobSpecification.read

    def counted_read(path: Path) -> JobSpecification:
        read_paths.append(path)
        return read(path)

    monkeypatch.setattr(JobSpecification, "read", counted_read)
    production = MCProduction(new_production.project_dir)
    for job_id in (1, 2, 3, 9, 1):
        production.job("HToBB", job_id)
    assert len(read_paths) == 2
    with pytest.raises(ValueError, match="is not specified"):
        production.job("HToBB", 4)
    assert len(read_paths) == 4
    assert len(production.jobs("HToBB")) == 4
    assert len(read_paths) == 6


def test_a_specification_is_refused_where_its_project_does_not_keep_it(
    new_production: MCProduction,
) -> None:
    new_production.specify_jobs("HToBB", range(1, 4))
    specifications_dir = new_production.project_dir / "specifications"
    moved_path = specifications_dir / "HToBB" / "1-5.json"
    (specifications_dir / "HToBB" / "1-3.json").rename(moved_path)
    refusal = (
        f'{moved_path} specifies jobs 1 to 3 of the process "HToBB", whose record '
        "the project keeps as specifications/HToBB/1-3.json.\n"
        "Move the file there, or remove it."
    )
    production = MCProduction(new_production.project_dir)
    with pytest.raises(InvalidFileError, match=f"^{re.escape(refusal)}$"):
        production.specified_job_ids("HToBB")
    with pytest.raises(InvalidFileError, match=f"^{re.escape(refusal)}$"):
        production.job("HToBB", 1)
    with pytest.raises(InvalidFileError, match=f"^{re.escape(refusal)}$"):
        production.specify_jobs("HToBB", [4])
    (specifications_dir / "TTBar").mkdir()
    moved_path.rename(specifications_dir / "TTBar" / "1-3.json")
    with pytest.raises(InvalidFileError, match='of the process "HToBB", whose record'):
        production.jobs("TTBar")
    assert production.jobs("HToBB") == []


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_production_refuses_specifications_that_cannot_be_listed(
    new_production: MCProduction,
) -> None:
    new_production.specify_jobs("HToBB", [1])
    specifications_dir = new_production.project_dir / "specifications" / "HToBB"
    refusal = (
        'The jobs specified for the process "HToBB" cannot all be found: '
        f"{specifications_dir} cannot be read (Permission denied)"
    )
    production = MCProduction(new_production.project_dir)
    specifications_dir.chmod(0)
    try:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
            production.job("HToBB", 1)
    finally:
        specifications_dir.chmod(0o755)
    assert production.job("HToBB", 1).job_id == 1


_SPECIFICATIONS_REMEDY = (
    "The project keeps the specifications of its jobs in a directory of its own "
    "there: move what is there away."
)


@pytest.mark.parametrize("relative_dir", ["specifications", "specifications/HToBB"])
def test_a_file_in_place_of_a_directory_of_specifications_is_refused(
    new_production: MCProduction, relative_dir: str
) -> None:
    production = new_production
    occupied_path = production.project_dir / relative_dir
    occupied_path.parent.mkdir(exist_ok=True)
    occupied_path.write_text("occupied")
    refusal = (
        'The jobs specified for the process "HToBB" cannot all be found: '
        f"{occupied_path} is not a directory.\n{_SPECIFICATIONS_REMEDY}"
    )
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
        production.specified_job_ids("HToBB")
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
        production.specify_jobs("HToBB", [1])
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
        production.job("HToBB", 1)
    assert occupied_path.read_text() == "occupied"


@pytest.mark.parametrize("relative_dir", ["specifications", "specifications/HToBB"])
def test_a_link_in_place_of_a_directory_of_specifications_is_refused(
    new_production: MCProduction, tmp_path: Path, relative_dir: str
) -> None:
    other = MCProduction.init("other", catalogue_path(), project_dir=tmp_path / "other")
    other.specify_jobs("HToBB", [9])
    link_path = new_production.project_dir / relative_dir
    link_path.parent.mkdir(exist_ok=True)
    link_path.symlink_to(other.project_dir / relative_dir, target_is_directory=True)
    refusal = (
        'The jobs specified for the process "HToBB" cannot all be found: '
        f"{link_path} is a symbolic link.\n{_SPECIFICATIONS_REMEDY}"
    )
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
        new_production.specified_job_ids("HToBB")
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
        new_production.specify_jobs("HToBB", [1])
    assert other.specified_job_ids("HToBB") == IntegerRanges("9")


def test_a_specified_job_whose_seed_would_be_too_large_is_refused(
    new_production: MCProduction,
) -> None:
    production = new_production
    path = production.project_dir / "specifications" / "TTBar" / "1-900000001.json"
    path.parent.mkdir(parents=True)
    specification = JobSpecification(
        process="TTBar", first_job_id=1, last_job_id=900_000_001
    )
    specification.write(path)
    refusal = (
        f'{path} specifies job 900000001 of the process "TTBar", whose seed would '
        "be larger than 900000000, the largest seed of a job.\n"
        "Remove the file, and specify the jobs again."
    )
    with pytest.raises(InvalidFileError, match=f"^{re.escape(refusal)}$"):
        production.specified_job_ids("TTBar")
    with pytest.raises(InvalidFileError, match=f"^{re.escape(refusal)}$"):
        production.jobs("TTBar")


def test_a_production_finds_the_jobs_that_have_run_without_a_specification(
    new_production: MCProduction,
) -> None:
    production = new_production
    assert production.recorded_jobs().unspecified_job_ids == {}
    for process, job_id in [("TTBar", 2), ("HToBB", 10), ("HToBB", 9), ("HToBB", 3)]:
        _record_identity_unspecified(production, process, job_id)
    assert production.recorded_jobs().unspecified_job_ids == {
        "HToBB": IntegerRanges("3,9-10"),
        "TTBar": IntegerRanges("2"),
    }
    assert production.jobs() == []
    with pytest.raises(ValueError, match="omphjc job specify HToBB --jobs 3 "):
        production.job("HToBB", 3)
    production.specify_jobs("HToBB", range(1, 10))
    assert production.recorded_jobs().unspecified_job_ids == {
        "HToBB": IntegerRanges("10"),
        "TTBar": IntegerRanges("2"),
    }
    production.specify_jobs("HToBB", [10])
    production.specify_jobs("TTBar", [2])
    assert production.recorded_jobs().unspecified_job_ids == {}
    assert production.job("HToBB", 3).identity == JobIdentity.read(
        production.job("HToBB", 3).identity_path
    )


def test_a_production_reads_the_job_json_of_each_job_once_when_it_lists_them(
    new_production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    production = new_production
    production.specify_jobs("HToBB", [1, 2])
    production.specify_jobs("TTBar", [1])
    for process, job_id in [("HToBB", 1), ("HToBB", 2), ("TTBar", 1)]:
        production.job(process, job_id).record_identity()
    read_paths: list[Path] = []
    read = JobIdentity.read

    def counted_read(path: Path, *, required: bool = True) -> JobIdentity | None:
        read_paths.append(path)
        return read(path, required=required)

    monkeypatch.setattr(JobIdentity, "read", counted_read)
    jobs = production.jobs()
    assert sorted(read_paths) == [job.identity_path for job in jobs]
    read_paths.clear()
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
    unreadable = f"{job.identity_path} cannot be read (Permission denied)"
    refusal = (
        f'The jobs of the project "{production.name}" cannot all be found: '
        f"{unreadable}"
    )
    job.job_dir.chmod(0)
    try:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
            production.recorded_jobs()
        for process in (None, "HToBB"):
            with pytest.raises(UnreadableFileError, match=f"^{re.escape(unreadable)}$"):
                production.jobs(process)
    finally:
        job.job_dir.chmod(0o755)
    assert production.jobs("HToBB")[0] == job
    assert production.recorded_jobs().unspecified_job_ids == {}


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
        production.recorded_jobs()


def test_a_job_copied_to_a_project_with_another_seed_offset_keeps_its_seed(
    production: MCProduction, mg5_path: Path, tmp_path: Path
) -> None:
    def generation(job: Job) -> MadGraphGeneration:
        return MadGraphGeneration(job, n_events=1, program_paths={"madgraph": mg5_path})

    job = production.job("HToBB", 1)
    record = generation(job).run()
    catalogue = edited_catalogue(
        tmp_path / "source", "seed_offset: 10000000", "seed_offset: 500"
    )
    other = MCProduction.init("other", catalogue, project_dir=tmp_path / "other")
    other.specify_jobs("HToBB", [1, 2])
    shutil.copytree(job.job_dir, other.job_dir("HToBB", 1))
    copied_job, new_job = other.jobs("HToBB")
    assert (copied_job.seed, new_job.seed) == (10_000_001, 502)
    assert other.job("HToBB", 1).seed == 10_000_001
    assert generation(copied_job).run().runs == record.runs


def test_a_production_lists_a_job_only_if_its_own_job_json_agrees(
    production: MCProduction,
) -> None:
    misplaced_dir = production.job_dir("HToBB", 1)
    misplaced_dir.mkdir(parents=True)
    identity = JobIdentity(process="TTBar", job_id=3, seed=3)
    identity.create(misplaced_dir / JobIdentity.file_name)
    with pytest.raises(InvalidFileError, match="whose directory is named") as direct:
        production.job("HToBB", 1)
    for list_jobs in (lambda: production.jobs("HToBB"), production.recorded_jobs):
        with pytest.raises(InvalidFileError) as listed:
            list_jobs()
        assert str(listed.value) == str(direct.value)


def test_a_production_gives_the_tasks_of_every_job(
    production: MCProduction, mg5_path: Path
) -> None:
    assert production.tasks() == []
    tasks = [
        MadGraphGeneration(
            production.job("HToBB", job_id),
            n_events=1,
            program_paths={"madgraph": mg5_path},
        )
        for job_id in (2, 1)
    ]
    for task in tasks:
        task.run()
    assert production.tasks() == tasks[::-1]


def test_the_tasks_are_read_from_the_jobs_that_have_run(
    production: MCProduction, mg5_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    production.specify_jobs("HToBB", range(10, 1001))
    task = MadGraphGeneration(
        production.job("HToBB", 500), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    unspecified_path = _record_identity_unspecified(production, "TTBar", 20)
    read_paths: list[Path] = []
    read = JobIdentity.read

    def counted_read(path: Path, *, required: bool = True) -> JobIdentity | None:
        read_paths.append(path)
        return read(path, required=required)

    monkeypatch.setattr(JobIdentity, "read", counted_read)
    assert production.tasks() == [task]
    assert read_paths == [task.job.identity_path, unspecified_path]
    read_paths.clear()
    recorded_jobs = production.recorded_jobs()
    assert recorded_jobs == RecordedJobs((task.job,), {"TTBar": IntegerRanges("20")})
    read_paths.clear()
    assert recorded_jobs.tasks() == [task]
    assert read_paths == []


def test_the_recorded_jobs_read_each_specification_once(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    production.specify_jobs("HToBB", range(10, 100_001))
    for job_id in (1, 500):
        production.job("HToBB", job_id).record_identity()
    production = MCProduction(production.project_dir)
    read_paths: list[Path] = []
    read = JobSpecification.read

    def counted_read(path: Path) -> JobSpecification:
        read_paths.append(path)
        return read(path)

    monkeypatch.setattr(JobSpecification, "read", counted_read)
    recorded_jobs = production.recorded_jobs()
    assert [job.job_id for job in recorded_jobs.specified_jobs] == [1, 500]
    assert sorted(path.name for path in read_paths) == ["1-9.json", "10-100000.json"]


def test_a_production_refuses_a_job_in_a_directory_of_another_name(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 3)
    job.record_identity()
    job.job_dir.rename(job.job_dir.with_name("job_4"))
    misplaced = (
        'job.json identifies job 3 of the process "HToBB", whose directory is named '
        "HToBB/job_3.\nName the directory HToBB/job_3 again, or remove it."
    )
    with pytest.raises(FileReadError, match=f"{re.escape(misplaced)}$"):
        production.recorded_jobs()
    with pytest.raises(InvalidFileError, match=f"{re.escape(misplaced)}$"):
        production.jobs("HToBB")
    assert len(production.jobs("TTBar")) == 9


def test_a_production_refuses_a_job_of_a_process_that_it_does_not_define(
    production: MCProduction,
) -> None:
    job_dir = production.project_dir / "HToTauTau" / "job_1"
    job_dir.mkdir(parents=True)
    JobIdentity(process="HToTauTau", job_id=1, seed=1).create(job_dir / "job.json")
    unknown = (
        'job.json names the process "HToTauTau", which the catalogue of its '
        f"project, {production.configuration_path}, does not define."
        "\nMove the job to the project that it was made in."
    )
    with pytest.raises(FileReadError, match=f"{re.escape(unknown)}$"):
        production.recorded_jobs()
    assert len(production.jobs()) == 9 * len(production.processes)


@pytest.mark.parametrize(
    ("job_id", "seed"), [(0, 10_000_000), (1, 0), (1, 900_000_001)]
)
def test_a_production_refuses_a_job_number_or_a_seed_that_no_job_can_have(
    new_production: MCProduction, job_id: int, seed: int
) -> None:
    identity_path = _record_identity_unspecified(new_production, "HToBB", job_id, seed)
    impossible = (
        f'{identity_path} identifies job {job_id} of the process "HToBB" with the '
        f"seed {seed}, which no job can be: a job number is positive "
        "and a seed is from 1 to 900000000."
        "\nMove the directory of the job out of the project, or remove it."
    )
    with pytest.raises(InvalidFileError, match=f"{re.escape(impossible)}$"):
        new_production.recorded_jobs()
    with pytest.raises(InvalidFileError, match=f"{re.escape(impossible)}$"):
        new_production.job_identity("HToBB", job_id)


def test_the_identity_of_a_job_is_the_content_of_its_job_json(
    new_production: MCProduction,
) -> None:
    assert new_production.job_identity("HToBB", 1) is None
    _record_identity_unspecified(new_production, "HToBB", 1, seed=42)
    identity = new_production.job_identity("HToBB", 1)
    assert identity == JobIdentity(process="HToBB", job_id=1, seed=42)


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
    production.specify_jobs("HToBB", [1])
    models_dir = production.config_dir / "models"
    assert models_dir.readlink() == source_dir / "models"
    model_dir = (
        production.job("HToBB", 1).spec.resolved_path("madgraph.models_dir") / "heft"
    )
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
    production.specify_jobs("HToBB", [1])
    processes = production.processes
    with pytest.raises(TypeError):
        processes["HToBB"] = processes["HToCC"]  # type: ignore[index]
    shutil.rmtree(production.config_dir / "models" / "heft")
    assert production.job("HToBB", 1).spec is processes["HToBB"]
    with pytest.raises(ChangedConfigurationError, match="does not exist"):
        MCProduction(tmp_path).job("HToBB", 1)
