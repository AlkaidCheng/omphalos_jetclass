import json
import os
import re
import shlex
import shutil
import warnings
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from omphjc.cli import cli, options
from omphjc.cli.stages import StageGroup
from omphjc.config_paths import (
    catalogue_path,
    delphes_reference_card_path,
    export_config,
)
from omphjc.file_lock import FileLock
from omphjc.formats.binary_file import BinaryFile
from omphjc.integer_ranges import IntegerRanges
from omphjc.jobs import SoftwareVersionWarning
from omphjc.processes import CatalogueFile, default_catalogue
from omphjc.projects import MCProduction
from omphjc.tasks import MadGraphGeneration

RUN_ROW = re.compile(r"  run ID            (\d{8}T\d{6}Z-[0-9a-f]{8})")


def _init(outdir: Path, *options: str) -> None:
    """Make `outdir` a project of the catalogue that `options` select."""
    arguments = ["project", "init", "test", "--dir", str(outdir), *options]
    result = CliRunner().invoke(cli, arguments)
    assert result.exit_code == 0, result.output


def _specify(project_dir: Path, process: str, jobs: str) -> None:
    """Specify the jobs `jobs` of `process` in the project of `project_dir`."""
    arguments = ["job", "specify", process, "--jobs", jobs]
    result = CliRunner().invoke(cli, [*arguments, "--project-dir", str(project_dir)])
    assert result.exit_code == 0, result.output


def _run_id(line: str) -> str:
    """Return the run ID in the report row `line`, which must be the run row."""
    match = RUN_ROW.fullmatch(line)
    assert match is not None, line
    return match.group(1)


def test_processes_lists_every_class() -> None:
    result = CliRunner().invoke(cli, ["processes"])
    assert result.exit_code == 0, result.output
    assert "HToBB" in result.output
    assert "ZJetsToNuNu" in result.output
    assert result.output.count("\n") == 11  # header + 10 processes


def test_processes_show_prints_the_scripts() -> None:
    result = CliRunner().invoke(cli, ["processes", "show", "HToWW2Q1L"])
    assert result.exit_code == 0, result.output
    assert "generate p p > ve ve~ h, h > w+ w- > j j lep nu" in result.output
    assert "set ptl 0.1" in result.output
    assert "seed offset: 50000000" in result.output
    assert "models/heft-ckm" in result.output


def test_processes_show_rejects_unknown_names() -> None:
    result = CliRunner().invoke(cli, ["processes", "show", "HToTauTau"])
    assert result.exit_code != 0
    assert "unknown process 'HToTauTau'" in result.output


@pytest.mark.parametrize(
    "arguments",
    [
        ["show", "{card}"],
        ["compare", "{card}"],
        ["compare", "{official}", "--reference", "{card}"],
    ],
    ids=["show", "compare", "compare-reference"],
)
@pytest.mark.parametrize(
    ("card_text", "problem"),
    [
        (None, "is a device"),
        ("set ExecutionPath {\n", "is not a valid Delphes card: missing close-brace"),
    ],
    ids=["device", "invalid"],
)
def test_a_delphes_card_that_cannot_be_read_or_is_invalid_is_an_error(
    arguments: list[str], card_text: str | None, problem: str, tmp_path: Path
) -> None:
    card_path = Path(os.devnull)
    if card_text is not None:
        card_path = tmp_path / "card.tcl"
        card_path.write_text(card_text)
    official_path = delphes_reference_card_path()
    command = [
        argument.format(card=card_path, official=official_path)
        for argument in arguments
    ]
    result = CliRunner().invoke(cli, ["delphes", *command])
    assert result.exit_code == 1
    assert result.output == f"Error: {card_path} {problem}\n"


def test_check_cards_passes_for_the_default_catalogue() -> None:
    result = CliRunner().invoke(cli, ["check-cards"])
    assert result.exit_code == 0, result.output
    assert "10 processes match" in result.output


def test_a_custom_catalogue_is_used_by_every_command(tmp_path: Path) -> None:
    custom = export_config(tmp_path / "config") / "jetclass.yaml"
    text = custom.read_text(encoding="utf-8")
    custom.write_text(text.replace("misset: 450.0", "misset: 400.0"), encoding="utf-8")

    listing = CliRunner().invoke(cli, ["processes", "--catalogue", str(custom)])
    assert listing.exit_code == 0, listing.output
    assert listing.output.count("\n") == 11

    check = CliRunner().invoke(cli, ["check-cards", "--catalogue", str(custom)])
    assert check.exit_code == 1
    assert "HToBB: run_card.misset: expected 450.0, got 400.0" in check.output


def test_check_cards_reports_a_definition_that_madgraph_refuses(tmp_path: Path) -> None:
    custom = export_config(tmp_path / "config") / "jetclass.yaml"
    text = custom.read_text(encoding="utf-8")
    assert '"wpm = w+ w-"' in text
    custom.write_text(text.replace('"wpm = w+ w-"', '"wpm ="'), encoding="utf-8")

    check = CliRunner().invoke(cli, ["check-cards", "--catalogue", str(custom)])
    assert check.exit_code == 1
    assert isinstance(check.exception, SystemExit), check.exception
    assert 'Error: MadGraph cannot read "define wpm ="' in check.output


def test_a_catalogue_path_of_another_kind_is_an_error_of_the_command(
    tmp_path: Path,
) -> None:
    config_dir = export_config(tmp_path / "config")
    model_path = config_dir / "models" / "heft"
    shutil.rmtree(model_path)
    model_path.write_text("")
    catalogue = str(config_dir / "jetclass.yaml")
    message = re.escape(
        "is not a directory.\nRestore the model directory or supply a "
        "different model location."
    )
    for arguments in (
        ["processes", "--catalogue", catalogue, "show", "HToBB"],
        ["check-cards", "--catalogue", catalogue],
    ):
        result = CliRunner().invoke(cli, arguments)
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit), result.exception
        assert re.fullmatch(
            rf"Error: `processes\.\w+\.madgraph\.models_dir`: \S+ {message}\n",
            result.output,
        ), result.output


@pytest.mark.parametrize(
    ("file_name", "line", "title"),
    [
        ("run_card.dat", "  {25: } = pt_min_pdg", "run card"),
        ("run_HToBB.mg5", "set pt_min_pdg {25: }", "launch script"),
    ],
    ids=["run-card", "launch-script"],
)
def test_check_cards_names_a_reference_file_that_is_not_valid(
    file_name: str, line: str, title: str, tmp_path: Path
) -> None:
    config_dir = export_config(tmp_path / "config")
    path = config_dir / "references" / "jetclass" / "HToBB" / file_name
    with path.open("a", encoding="utf-8") as file:
        file.write(f"\n{line}\n")

    catalogue_path = config_dir / "jetclass.yaml"
    check = CliRunner().invoke(cli, ["check-cards", "--catalogue", str(catalogue_path)])
    assert check.exit_code == 1
    assert isinstance(check.exception, SystemExit), check.exception
    message = f"Error: {path} is not a valid {title}: Malformed PDG mapping: '{{25: }}'"
    assert check.output == f"{message}\n"


def test_check_cards_reports_a_reference_card_that_cannot_be_read(
    tmp_path: Path,
) -> None:
    config_dir = export_config(tmp_path / "config")
    card_path = config_dir / "references" / "jetclass" / "HToBB" / "run_card.dat"
    card_path.unlink()
    card_path.mkdir()

    catalogue_path = config_dir / "jetclass.yaml"
    check = CliRunner().invoke(cli, ["check-cards", "--catalogue", str(catalogue_path)])
    assert check.exit_code == 1
    assert check.output == f"Error: {card_path} is a directory\n"


def test_the_catalogue_can_come_from_the_environment(tmp_path: Path) -> None:
    custom = tmp_path / "one.yaml"
    custom.write_text(
        "processes:\n  Only:\n    label: X\n    description: d\n    madgraph:\n      model: sm\n"
        "      generate: ['p p > z']\n      run_card: {}\n    seed_offset: 0\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli, ["processes"], env={"OMPHJC_CATALOGUE": str(custom)}
    )
    assert result.exit_code == 0, result.output
    assert result.output.count("\n") == 2
    assert "Only" in result.output


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            "processes: [unclosed\n",
            "{path} is not a valid YAML file: expected ',' or ']', but got "
            "'<stream end>'",
        ),
        (
            'processes: !!int ""\n',
            "{path} is not a valid YAML file: cannot read '' as !!int: line 1 column 12",
        ),
        (
            "common:\n  madgraph:\n    define: p = g u d\nprocesses: {}\n",
            "{path} is not a valid catalogue: `common.madgraph.define` must be a list of strings, "
            "got 'p = g u d'",
        ),
    ],
)
def test_a_malformed_catalogue_is_reported_as_an_error(
    tmp_path: Path, text: str, message: str
) -> None:
    path = tmp_path / "broken.yaml"
    path.write_text(text, encoding="utf-8")
    result = CliRunner().invoke(cli, ["processes", "--catalogue", str(path)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.output.startswith("Error: " + message.format(path=path))


def test_config_path_and_export(tmp_path: Path) -> None:
    shown = CliRunner().invoke(cli, ["config", "path"])
    assert shown.exit_code == 0
    assert Path(shown.output.strip()).is_dir()

    destination_dir = tmp_path / "config"
    exported = CliRunner().invoke(cli, ["config", "export", str(destination_dir)])
    assert exported.exit_code == 0, exported.output
    assert (destination_dir / "jetclass.yaml").is_file()
    assert (
        destination_dir / "references" / "jetclass" / "HToBB" / "run_card.dat"
    ).is_file()
    assert (destination_dir / "madspin" / "TTBar.dat").is_file()
    assert (destination_dir / "models" / "heft" / "restrict_ckm.dat").is_file()
    assert not list(destination_dir.rglob("__pycache__"))

    again = CliRunner().invoke(cli, ["config", "export", str(destination_dir)])
    assert again.exit_code != 0
    assert "already exists" in again.output


def test_set_spells_a_setting_as_the_catalogue_does(production: MCProduction) -> None:
    project = ["--project-dir", str(production.project_dir)]
    for command in (
        ["pythia", "show", "ZJetsToNuNu"],
        ["shower", "pythia", "ZJetsToNuNu", "--job-id", "2", *project],
    ):
        result = CliRunner().invoke(cli, [*command, "--set", "check:eptolerr=0.1"])
        assert result.exit_code == 1, result.output
        assert (
            "Error: `processes.ZJetsToNuNu.pythia.settings` must use one spelling for "
            "each name, but has 'Check:epTolErr' and 'check:eptolerr'\n"
        ) in result.output


@pytest.mark.parametrize(
    ("options", "problem"),
    [
        (["--set", "Tune:pp=14\nJetMatching:merge = off"], "one line"),
        (["--set", "Tune:pp=14", "--set", "tune:pp=5"], "repeated setting"),
        (["--set", "Tune:pp=14", "--set", "Tune:pp=5"], "repeated setting"),
        (["--set", "MAIN:subrun=1"], "cannot set 'MAIN:subrun'"),
        (["--set", "Random::seed=5"], "invalid setting name"),
        (["--set", "random:seed=5"], "cannot set 'random:seed'"),
        (["--set", "Beams:LHEF=other.lhe"], "cannot set 'Beams:LHEF'"),
        (["--set", "JetMatching:setMad=on"], "cannot turn 'JetMatching:setMad' on"),
    ],
)
def test_preview_and_shower_refuse_the_same_invalid_settings(
    production: MCProduction, options: list[str], problem: str
) -> None:
    for command in (
        ["pythia", "show", "ZJetsToNuNu"],
        [
            "shower",
            "pythia",
            "ZJetsToNuNu",
            "--job-id",
            "2",
            "--project-dir",
            str(production.project_dir),
        ],
    ):
        result = CliRunner().invoke(cli, [*command, *options])
        assert result.exit_code == 2, result.output
        assert "--set" in result.output and "`settings`" not in result.output
        assert problem in result.output


def test_pythia_show_prints_a_command_file() -> None:
    result = CliRunner().invoke(
        cli, ["pythia", "show", "ZJetsToNuNu", "--events", "50", "--seed", "3"]
    )
    assert result.exit_code == 0, result.output
    assert "Beams:LHEF = events.lhe" in result.output
    assert "Main:numberOfEvents = 50" in result.output
    assert "JetMatching:qCut = 45" in result.output
    assert "Random:seed = 3" in result.output
    overridden = CliRunner().invoke(
        cli, ["pythia", "show", "HToBB", "--set", "Check:epTolErr=0.1"]
    )
    assert overridden.exit_code == 0, overridden.output
    assert "Check:epTolErr = 0.1" in overridden.output
    assert "Beams:frameType = 4" in overridden.output
    assert (
        CliRunner().invoke(cli, ["pythia", "show", "HToBB", "--set", "x"]).exit_code
        != 0
    )


@pytest.mark.parametrize(
    ("command", "own_options"),
    [
        (
            "generate madgraph",
            ["--events", "--cores", "--timeout", "--mg5", "--link-inputs"],
        ),
        ("shower pythia", ["--set", "--timeout", "--delphes-pythia8"]),
        (
            "simulate delphes",
            ["--card", "--link-inputs", "--timeout", "--delphes-root"],
        ),
    ],
)
def test_a_task_command_lists_the_options_of_every_task_before_its_own(
    command: str, own_options: list[str]
) -> None:
    result = CliRunner().invoke(cli, [*command.split(), "--help"])
    assert result.exit_code == 0, result.output
    assert f"Usage: cli {command} [OPTIONS] NAME" in result.output
    listed = re.findall(r"^  (--[a-z0-9-]+)", result.output, flags=re.MULTILINE)
    shared = ["--job-id", "--project", "--project-dir", "--force", "--accept-input"]
    assert listed == [
        *shared,
        "--tag",
        "--upstream",
        "--no-lock",
        *own_options,
        "--help",
    ]


@pytest.mark.parametrize(
    ("stage", "tool"),
    [("generate", "madgraph"), ("shower", "pythia"), ("simulate", "delphes")],
)
def test_a_stage_lists_the_commands_of_its_tools(stage: str, tool: str) -> None:
    for arguments in ([stage], [stage, "--help"]):
        result = CliRunner().invoke(cli, arguments)
        commands = result.output.split("Commands:\n")[1].splitlines()
        assert [line.split()[0] for line in commands] == [tool]


def test_a_stage_given_a_process_names_the_command_to_type(tmp_path: Path) -> None:
    project_dir = tmp_path / "my runs"
    job = ["HToBB", "--job-id", "7", "--project-dir", str(project_dir)]
    result = CliRunner().invoke(cli, ["simulate", *job])
    assert result.exit_code == 2
    refusal, command, tools = result.output.splitlines()[-3:]
    assert refusal == (
        'Error: "HToBB" is not a tool of the stage "simulate". Name the tool before '
        "the process:"
    )
    assert command.startswith("    omphjc simulate delphes HToBB --job-id 7 ")
    assert shlex.split(command) == ["omphjc", "simulate", "delphes", *job]
    assert tools == "The tools of this stage: delphes."
    assert not project_dir.exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ["delpes", "HToBB", "--job-id", "7"],
        ["delpes"],
        ["HToBB", "7"],
    ],
)
def test_a_stage_given_an_unknown_tool_names_its_tools_without_a_command(
    arguments: list[str],
) -> None:
    result = CliRunner().invoke(cli, ["simulate", *arguments])
    assert result.exit_code == 2
    refusal, tools = result.output.splitlines()[-2:]
    assert refusal == (
        f'Error: "{arguments[0]}" is not a tool of the stage "simulate". A command '
        'of the stage is "omphjc simulate TOOL [OPTIONS] NAME".'
    )
    assert tools == "The tools of this stage: delphes."


def test_a_stage_of_several_tools_chooses_none_for_a_command_without_its_tool() -> None:
    @click.group("simulate", cls=StageGroup)
    def stage() -> None:
        pass

    for tool in ("delphes", "fast"):
        stage.command(tool)(lambda: None)
    result = CliRunner().invoke(stage, ["HToBB", "--job-id", "7"])
    assert result.exit_code == 2
    assert result.output.splitlines()[-2:] == [
        'Error: "HToBB" is not a tool of the stage "simulate". A command of the '
        'stage is "omphjc simulate TOOL [OPTIONS] NAME".',
        "The tools of this stage: delphes, fast.",
    ]


def test_accept_input_with_force_is_refused_before_the_project_is_looked_for(
    tmp_path: Path,
) -> None:
    arguments = [
        "shower",
        "pythia",
        "HToBB",
        "--job-id",
        "1",
        "--project-dir",
        str(tmp_path),
    ]
    result = CliRunner().invoke(cli, [*arguments, "--accept-input", "--force"])
    assert result.exit_code == 2
    assert "--accept-input and --force cannot be used together." in result.output


def test_a_task_command_warns_of_a_kept_result_made_with_another_version(
    mg5_path: Path, tmp_path: Path
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    version_path = tmp_path / "madgraph" / "VERSION"
    version_path.parent.mkdir()
    version_path.write_text("version = 3.1.1\n")
    arguments = [
        "generate",
        "madgraph",
        "HToBB",
        "--job-id",
        "1",
        "--events",
        "10",
        "--mg5",
        str(mg5_path),
        "--project-dir",
        str(tmp_path),
    ]
    first = CliRunner().invoke(cli, arguments)
    assert first.exit_code == 0, first.output
    assert "Warning" not in first.output
    version_path.write_text("version = 3.8.1\n")
    again = CliRunner().invoke(cli, arguments)
    assert again.exit_code == 0, again.output
    assert "MadGraph generation: done, kept from an earlier run" in again.output
    assert again.output.endswith(
        'Warning: The result of the task "generate-madgraph" of job 1 of HToBB was '
        "made with MadGraph5_aMC@NLO 3.1.1 (madgraph), where a run would now use "
        "3.8.1. The result is kept: run omphjc generate madgraph with --force to "
        "make it again.\n"
    )
    # The command keeps the warning filters in force, so an error filter makes
    # the warning an error.
    with warnings.catch_warnings():
        warnings.simplefilter("error", SoftwareVersionWarning)
        refused = CliRunner().invoke(cli, arguments)
    assert isinstance(refused.exception, SoftwareVersionWarning)


def test_generate_runs_a_job_and_keeps_a_finished_one(
    mg5_path: Path, tmp_path: Path
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    arguments = [
        "generate",
        "madgraph",
        "HToBB",
        "--job-id",
        "1",
        "--project-dir",
        str(tmp_path),
    ]
    result = CliRunner().invoke(
        cli, [*arguments, "--events", "10", "--mg5", str(mg5_path)]
    )
    assert result.exit_code == 0, result.output
    project_line, *lines = result.output.splitlines()
    assert project_line == f'Project "test": {tmp_path}'
    assert lines[0].startswith("HToBB job 1: ") and lines[0].endswith("HToBB/job_1")
    assert lines[1] == "MadGraph generation: done"
    run_id = _run_id(lines[2])
    assert lines[3] == "  MadGraph 3.5.7, seed 10000001"
    assert lines[4] == "  events requested  10"
    assert lines[5] == "  events generated  10000"
    assert lines[6] == "  cross section     1.05282 +- 0.0024 pb"
    assert lines[7].startswith("  event file        generate-madgraph/process/Events/")
    assert lines[8] == f"  log               generate-madgraph/logs/{run_id}.log"
    cards_dir = "generate-madgraph/process/Cards"
    assert lines[9] == (
        f"  cards             {cards_dir}/proc_card_mg5.dat, {cards_dir}/run_card.dat, "
        f"{cards_dir}/param_card.dat"
    )
    assert lines[10].startswith("  took              ") and "s wall" in lines[10]
    assert "s CPU" in lines[10] and "MiB peak" in lines[10]
    job_dir = tmp_path / "HToBB" / "job_1"
    record_path = job_dir / "generate-madgraph" / "task.json"
    written = record_path.read_text()
    again = CliRunner().invoke(
        cli, [*arguments, "--events", "10", "--mg5", str(mg5_path)]
    )
    assert again.exit_code == 0, again.output
    assert "MadGraph generation: done, kept from an earlier run" in again.output
    assert record_path.read_text() == written

    other_count = CliRunner().invoke(cli, [*arguments, "--events", "20"])
    assert other_count.exit_code != 0
    assert "  n_events: expected 10, got 20\n" in other_count.output
    assert (
        CliRunner()
        .invoke(cli, [*arguments, "--events", "10", "--job-id", "0"])
        .exit_code
        != 0
    )


def test_a_tagged_task_runs_beside_the_task_without_a_tag(
    mg5_path: Path, tmp_path: Path
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--mg5", str(mg5_path)]
    assert CliRunner().invoke(cli, [*generate, "--events", "10"]).exit_code == 0
    tagged = [*generate, "--events", "20", "--tag", "more"]
    result = CliRunner().invoke(cli, tagged)
    assert result.exit_code == 0, result.output
    assert "MadGraph generation: done\n" in result.output
    assert "  events requested  20\n" in result.output
    assert "  event file        generate-madgraph-more/process/Events/" in result.output
    job_records = MCProduction.containing(tmp_path).job("HToBB", 1).records()
    assert {
        record.identity.name: (record.identity.tag, record.parameters["n_events"])
        for record in job_records.read_all()
    } == {"generate-madgraph": (None, 10), "generate-madgraph-more": ("more", 20)}
    other_count = CliRunner().invoke(
        cli, [*generate, "--events", "30", "--tag", "more"]
    )
    assert other_count.exit_code == 1
    assert (
        "or run this command again with --force to replace its result."
        in other_count.output
    )


@pytest.mark.parametrize("tag", ["a/b", "Large"])
def test_a_task_command_refuses_an_invalid_tag(tmp_path: Path, tag: str) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    result = CliRunner().invoke(cli, ["shower", "pythia", *job, "--tag", tag])
    assert result.exit_code == 1
    assert result.output.splitlines()[-1].startswith(f'Error: Invalid tag "{tag}": ')
    assert not (tmp_path / "HToBB" / "job_1").exists()


def test_a_task_command_reports_a_tag_too_long_for_a_directory(
    mg5_path: Path, tmp_path: Path
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    if not hasattr(os, "pathconf"):
        pytest.skip("the system gives no limit on the length of a name")
    name_max = os.pathconf(tmp_path, "PC_NAME_MAX")
    tag = "x" * (name_max - len("generate-madgraph-") + 1)
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--mg5", str(mg5_path), "--tag", tag]
    result = CliRunner().invoke(cli, [*generate, "--events", "10"])
    assert result.exit_code == 1
    assert result.output.splitlines()[-1].startswith("Error: [Errno ")
    assert f"generate-madgraph-{tag}" in result.output


def test_a_report_counts_the_runs_of_a_rerun_task(
    mg5_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    arguments = [
        "generate",
        "madgraph",
        "HToBB",
        "--job-id",
        "1",
        "--project-dir",
        str(tmp_path),
    ]
    arguments += ["--events", "10", "--mg5", str(mg5_path)]
    monkeypatch.setenv("FAKE_MG5_FAIL", "launch")
    assert CliRunner().invoke(cli, arguments).exit_code != 0
    monkeypatch.delenv("FAKE_MG5_FAIL")
    rerun = CliRunner().invoke(cli, arguments)
    assert rerun.exit_code == 0, rerun.output
    lines = rerun.output.splitlines()[1:]
    assert lines[10] == "  runs              2 (failed, done)"
    assert lines[11].startswith("  took              ")


def test_shower_runs_after_generate_and_reports(
    mg5_path: Path, delphes_pythia8_path: Path, production: MCProduction
) -> None:
    job = ["HToBB", "--job-id", "1", "--project-dir", str(production.project_dir)]
    shower = ["shower", "pythia", *job, "--delphes-pythia8", str(delphes_pythia8_path)]
    shower += ["--set", "Tune:pp=14"]
    missing = CliRunner().invoke(cli, shower)
    assert missing.exit_code != 0
    assert (
        "Run a generate task first; omphjc generate lists its tools." in missing.output
    )
    generated = CliRunner().invoke(
        cli, ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    )
    assert generated.exit_code == 0, generated.output
    result = CliRunner().invoke(cli, shower)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()[1:]
    assert lines[0].startswith("HToBB job 1: ")
    assert lines[1] == "Pythia shower: done"
    run_id = _run_id(lines[2])
    assert lines[3] == "  events from       generate-madgraph"
    assert lines[4] == "  Pythia 8.318, seed 10000001"
    assert lines[5] == "  events read       1"
    assert lines[6] == "  events kept       1"
    assert lines[7] == "  output            shower-pythia/particles.root"
    assert lines[8] == f"  log               shower-pythia/logs/{run_id}.log"
    assert (
        lines[9]
        == "  settings          shower-pythia/pythia.cmnd, shower-pythia/particles_card.tcl"
    )
    assert lines[10].startswith("  took              ") and "s wall" in lines[10]
    task = production.job("HToBB", 1).get_task("shower-pythia")
    task.prepare()
    assert set(task.parameters) == {"settings", "seed"}
    settings = task.parameters["settings"]
    assert settings["Tune:pp"] == "14"
    assert settings["Beams:frameType"] == 4
    # The shower reads the count in the fixture's LHE banner.
    preview = CliRunner().invoke(
        cli, "pythia show HToBB --set Tune:pp=14 --events 10000 --seed 10000001"
    )
    assert preview.exit_code == 0, preview.output
    assert (task.task_dir / "pythia.cmnd").read_text() == preview.output
    MadGraphGeneration(
        production.job("HToBB", 1),
        tag="other",
        n_events=10,
        program_paths={"madgraph": mg5_path},
    ).run()
    again = CliRunner().invoke(cli, shower)
    assert again.exit_code == 0, again.output
    assert "Pythia shower: done, kept from an earlier run" in again.output


def test_a_kept_task_is_refused_when_the_tasks_of_its_job_cannot_all_be_found(
    mg5_path: Path, production: MCProduction
) -> None:
    job = ["HToBB", "--job-id", "1", "--project-dir", str(production.project_dir)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    assert CliRunner().invoke(cli, generate).exit_code == 0
    other_record_path = production.job("HToBB", 1).job_dir / "other" / "task.json"
    other_record_path.parent.mkdir()
    other_record_path.symlink_to(other_record_path.parent / "missing.json")
    kept = CliRunner().invoke(cli, generate)
    assert kept.exit_code == 1
    assert kept.output.splitlines()[1:] == [
        "Error: The tasks of job 1 of HToBB cannot all be found: "
        f"{other_record_path} does not exist"
    ]


def test_clean_deletes_what_earlier_runs_set_aside(
    mg5_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import omphjc.jobs.task as task_module

    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    with monkeypatch.context() as killed_before_sealing:
        killed_before_sealing.setattr(task_module, "seal", lambda *_: None)
        assert CliRunner().invoke(cli, generate).exit_code == 0
    rerun = CliRunner().invoke(cli, [*generate, "--force"])
    assert rerun.exit_code == 0, rerun.output
    assert "  set aside         1 folder left by earlier runs" in rerun.output
    assert "omphjc clean --set-aside deletes them" in rerun.output

    unnamed = CliRunner().invoke(cli, ["clean", *job])
    assert unnamed.exit_code != 0 and "Name what to delete" in unnamed.output
    listed = CliRunner().invoke(cli, ["clean", *job, "--set-aside", "--dry-run"])
    assert listed.exit_code == 0, listed.output
    assert "set aside: would delete 1 folder, " in listed.output
    assert "generate-madgraph/omphjc-set-aside/" in listed.output
    task_dir = tmp_path / "HToBB" / "job_1" / "generate-madgraph"
    other_process = FileLock(task_dir / "omphjc-lock")
    assert other_process.acquire()
    locked = CliRunner().invoke(cli, ["clean", *job, "--set-aside"])
    assert locked.exit_code == 1
    assert 'The task "generate-madgraph" of ' in locked.output
    assert "is in use by another process" in locked.output
    assert (task_dir / "omphjc-set-aside").exists()
    cleaned = CliRunner().invoke(cli, ["clean", *job, "--set-aside", "--no-lock"])
    other_process.release()
    assert cleaned.exit_code == 0, cleaned.output
    assert "set aside: deleted 1 folder, " in cleaned.output
    assert not (task_dir / "omphjc-set-aside").exists()
    again = CliRunner().invoke(cli, ["clean", *job, "--set-aside"])
    assert again.exit_code == 0 and again.output.endswith("set aside: nothing\n")


def test_a_task_command_is_refused_while_another_process_holds_the_lock(
    mg5_path: Path, tmp_path: Path
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    task_dir = tmp_path / "HToBB" / "job_1" / "generate-madgraph"
    task_dir.mkdir(parents=True)
    other_process = FileLock(task_dir / "omphjc-lock")
    assert other_process.acquire()
    refused = CliRunner().invoke(cli, generate)
    assert refused.exit_code == 1
    assert refused.output.endswith(
        f'Error: The task "generate-madgraph" of {task_dir.parent} is in use by '
        "another process. Wait for it to end, or stop it.\n"
    )
    unlocked = CliRunner().invoke(cli, [*generate, "--no-lock"])
    other_process.release()
    assert unlocked.exit_code == 0, unlocked.output


def test_simulate_runs_after_shower_and_reports(
    mg5_path: Path, delphes_pythia8_path: Path, delphes_root_path: Path, tmp_path: Path
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    simulate = ["simulate", "delphes", *job, "--delphes-root", str(delphes_root_path)]
    missing = CliRunner().invoke(cli, simulate)
    assert missing.exit_code != 0
    assert "Run a shower task first; omphjc shower lists its tools." in missing.output
    assert (
        CliRunner()
        .invoke(
            cli,
            ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)],
        )
        .exit_code
        == 0
    )
    assert (
        CliRunner()
        .invoke(
            cli,
            ["shower", "pythia", *job, "--delphes-pythia8", str(delphes_pythia8_path)],
        )
        .exit_code
        == 0
    )
    result = CliRunner().invoke(cli, simulate)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()[1:]
    assert lines[0].startswith("HToBB job 1: ")
    assert lines[1] == "Delphes simulation: done"
    run_id = _run_id(lines[2])
    assert lines[3] == "  events from       shower-pythia"
    assert lines[4] == "  card              simulate-delphes/delphes_card.tcl"
    assert lines[5] == "  seed              10000001"
    assert lines[6] == "  events            1"
    assert lines[7] == "  output            simulate-delphes/delphes.root"
    assert lines[8] == f"  log               simulate-delphes/logs/{run_id}.log"
    assert lines[9].startswith("  took              ") and "s wall" in lines[9]
    again = CliRunner().invoke(cli, simulate)
    assert again.exit_code == 0, again.output
    assert "Delphes simulation: done, kept from an earlier run" in again.output


def test_upstream_values_name_tasks_and_the_task_of_an_input() -> None:
    values = ["shower-pythia", "events=shower-pythia-tune-a", "a=b=shower-x"]
    assert options.parse_upstream(values) == (
        ("shower-pythia",),
        {"events": "shower-pythia-tune-a", "a=b": "shower-x"},
    )
    assert options.parse_upstream([]) == ((), {})


@pytest.mark.parametrize("value", ["", "events=", "=shower-pythia", "="])
def test_an_upstream_value_without_a_task_or_with_an_empty_input_is_refused(
    value: str,
) -> None:
    with pytest.raises(click.UsageError) as refusal:
        options.parse_upstream([value])
    assert refusal.value.message == (
        f'--upstream takes TASK or INPUT=TASK, got "{value}".'
    )


def test_an_input_that_upstream_names_twice_is_refused_before_the_project_is_looked_for(
    tmp_path: Path,
) -> None:
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    twice = ["--upstream", "events=shower-pythia", "--upstream", "events=shower-b"]
    result = CliRunner().invoke(cli, ["simulate", "delphes", *job, *twice])
    assert result.exit_code == 2
    assert result.output.endswith(
        'Error: --upstream names the input "events" twice. Give it once, as in\n'
        "    --upstream events=shower-pythia\n"
    )
    assert "Project" not in result.output


def test_an_upstream_task_named_in_capitals_is_refused(
    mg5_path: Path, tmp_path: Path
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--mg5", str(mg5_path), "--events", "10"]
    assert CliRunner().invoke(cli, [*generate, "--tag", "large"]).exit_code == 0
    shower = ["shower", "pythia", *job, "--upstream", "generate-madgraph-LARGE"]
    result = CliRunner().invoke(cli, shower)
    assert result.exit_code == 1
    assert result.output.splitlines()[-1].startswith(
        'Error: Invalid task name "generate-madgraph-LARGE": use only lowercase'
    )


def test_a_second_upstream_task_is_kept_refused_accepted_forced_or_tagged(
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    production: MCProduction,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = ["HToBB", "--job-id", "1", "--project-dir", str(production.project_dir)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    shower = ["shower", "pythia", *job, "--delphes-pythia8", str(delphes_pythia8_path)]
    simulate = ["simulate", "delphes", *job, "--delphes-root", str(delphes_root_path)]

    def run(*arguments: str, exit_code: int = 0) -> list[str]:
        result = CliRunner().invoke(cli, list(arguments))
        assert result.exit_code == exit_code, result.output
        return result.output.splitlines()

    def recorded_shower(simulation: str = "simulate-delphes") -> str | None:
        record = production.job("HToBB", 1).get_task_record(simulation)
        return record.inputs["events"].task

    run(*generate)
    run(*shower)
    run(*shower, "--tag", "same")
    several = run(*simulate, exit_code=1)[-1]
    assert several.endswith(
        "has several (shower-pythia, shower-pythia-same). Name the one to read with "
        "--upstream, as in --upstream shower-pythia."
    )
    first = run(*simulate, "--upstream", "shower-pythia")
    assert first[2:5] == [
        "Delphes simulation: done",
        first[3],
        "  events from       shower-pythia",
    ]
    assert not any(line.startswith("  events requested from") for line in first)

    same_events = run(*simulate, "--upstream", "shower-pythia-same")
    assert same_events[2:6] == [
        "Delphes simulation: done, kept from an earlier run",
        first[3],
        "  events from       shower-pythia",
        "  events requested from shower-pythia-same",
    ]
    assert recorded_shower() == "shower-pythia"

    monkeypatch.setenv("FAKE_MG5_EVENTS", "2")
    run(*generate, "--tag", "two")
    run(*shower, "--tag", "two", "--upstream", "generate-madgraph-two")
    other_events = [*simulate, "--upstream", "shower-pythia-two"]
    refusal = run(*other_events, exit_code=1)
    assert refusal[-2].startswith("  fingerprint of events: expected ")
    assert refusal[-1] == (
        "Run this command again with --accept-input to keep its result for the "
        "current inputs, or with --force to replace it."
    )
    assert recorded_shower() == "shower-pythia"

    accepted = run(*other_events, "--accept-input")
    assert accepted[2:6] == same_events[2:5] + [
        "  events requested from shower-pythia-two"
    ]
    assert any(line.startswith("  input events      accepted (") for line in accepted)
    assert recorded_shower() == "shower-pythia"

    tagged = run(*simulate, "--tag", "tune-b", "--upstream", "events=shower-pythia-two")
    assert tagged[2] == "Delphes simulation: done"
    assert tagged[4] == "  events from       shower-pythia-two"
    assert "  output            simulate-delphes-tune-b/delphes.root" in tagged
    assert recorded_shower("simulate-delphes-tune-b") == "shower-pythia-two"
    assert recorded_shower() == "shower-pythia"

    forced = run(*other_events, "--force")
    assert forced[2] == "Delphes simulation: done"
    assert forced[3] != first[3]
    assert forced[4] == "  events from       shower-pythia-two"
    assert not any(line.startswith("  events requested from") for line in forced)
    assert recorded_shower() == "shower-pythia-two"


def test_simulate_copies_a_card_from_outside_the_project_or_links_it(
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    assert CliRunner().invoke(cli, generate).exit_code == 0
    shower = ["shower", "pythia", *job, "--delphes-pythia8", str(delphes_pythia8_path)]
    assert CliRunner().invoke(cli, shower).exit_code == 0
    card_path = tmp_path_factory.mktemp("cards") / "my_detector.tcl"
    shutil.copyfile(
        tmp_path / "config" / "delphes" / "delphes_card_JetClass.tcl", card_path
    )
    simulate = ["simulate", "delphes", *job, "--delphes-root", str(delphes_root_path)]
    simulate_dir = tmp_path / "HToBB" / "job_1" / "simulate-delphes"
    assert CliRunner().invoke(cli, simulate).exit_code == 0
    assert not (simulate_dir / "inputs").exists()
    with_card = [*simulate, "--card", str(card_path), "--force"]
    copied = CliRunner().invoke(cli, with_card)
    assert copied.exit_code == 0, copied.output
    placed_path = simulate_dir / "inputs" / "detector_card" / "my_detector.tcl"
    assert placed_path.read_text() == card_path.read_text()
    assert not placed_path.is_symlink()
    linked = CliRunner().invoke(cli, [*with_card, "--link-inputs"])
    assert linked.exit_code == 0, linked.output
    assert placed_path.readlink() == card_path


def test_a_stage_names_the_option_that_gives_a_program_not_on_path(
    mg5_path: Path,
    delphes_pythia8_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    assert CliRunner().invoke(cli, generate).exit_code == 0
    shower = ["shower", "pythia", *job, "--delphes-pythia8", str(delphes_pythia8_path)]
    assert CliRunner().invoke(cli, shower).exit_code == 0
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    result = CliRunner().invoke(cli, ["simulate", "delphes", *job])
    assert result.exit_code != 0
    assert result.output == (
        f'Project "test": {tmp_path}\n'
        "Error: simulate-delphes needs DelphesROOT, which is not on PATH. Install "
        "Delphes (conda install -c conda-forge delphes), or give the path of "
        "DelphesROOT with --delphes-root.\n"
    )


@pytest.mark.parametrize("change", ["removed", "unreadable"])
def test_a_kept_result_stays_when_the_given_program_cannot_be_run(
    mg5_path: Path, tmp_path: Path, change: str
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    given_path = tmp_path / "given" / "mg5_aMC"
    given_path.parent.mkdir()
    shutil.copy2(mg5_path, given_path)
    generate = [
        *("generate", "madgraph", "HToBB", "--job-id", "1", "--events", "10"),
        *("--mg5", str(given_path), "--project-dir", str(tmp_path)),
    ]
    assert CliRunner().invoke(cli, generate).exit_code == 0
    if change == "removed":
        given_path.unlink()
    else:
        given_path.chmod(0)
        if os.access(given_path, os.R_OK):
            pytest.skip("needs a system and a user that permissions apply to")
    kept = CliRunner().invoke(cli, generate)
    assert kept.exit_code == 0, kept.output
    assert "MadGraph generation: done, kept from an earlier run" in kept.output
    forced = CliRunner().invoke(cli, [*generate, "--force"])
    assert forced.exit_code == 1
    assert forced.output.startswith(
        f'Project "test": {tmp_path}\nError: generate-madgraph needs mg5_aMC, but '
        f"{given_path} "
    )
    if change == "removed":
        assert forced.output.endswith(
            "does not exist. Correct --mg5, or leave it out to use the mg5_aMC on "
            "PATH.\n"
        )


def test_accept_input_keeps_a_shower_whose_events_changed(
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    shower = ["shower", "pythia", *job, "--delphes-pythia8", str(delphes_pythia8_path)]
    simulate = ["simulate", "delphes", *job, "--delphes-root", str(delphes_root_path)]
    assert CliRunner().invoke(cli, generate).exit_code == 0
    first = CliRunner().invoke(cli, [*shower, "--accept-input"])
    assert first.exit_code == 0, first.output
    assert first.output.splitlines()[2] == "Pythia shower: done"
    assert "  input  " not in first.output
    assert CliRunner().invoke(cli, simulate).exit_code == 0
    monkeypatch.setenv("FAKE_MG5_EVENTS", "2")
    assert CliRunner().invoke(cli, [*generate, "--force"]).exit_code == 0

    refused = CliRunner().invoke(cli, shower)
    assert refused.exit_code != 0
    assert "  fingerprint of events: expected lhe-v2:" in refused.output
    conflicting = CliRunner().invoke(cli, [*shower, "--accept-input", "--force"])
    assert conflicting.exit_code == 2
    assert "--accept-input and --force cannot be used together." in conflicting.output

    accepted = CliRunner().invoke(cli, [*shower, "--accept-input"])
    assert accepted.exit_code == 0, accepted.output
    assert "Pythia shower: done, kept from an earlier run" in accepted.output
    input_row = re.compile(
        r"  input events      accepted "
        r'\(ran on fingerprint "lhe-v2:[0-9a-f]{8}\.\.\.", '
        r'accepted for fingerprint "lhe-v2:[0-9a-f]{8}\.\.\."\)'
    )
    assert any(input_row.fullmatch(line) for line in accepted.output.splitlines())
    again = CliRunner().invoke(cli, shower)
    assert again.exit_code == 0, again.output
    assert "  input events      accepted (ran on" in again.output
    kept = CliRunner().invoke(cli, simulate)
    assert kept.exit_code == 0, kept.output
    assert "Delphes simulation: done, kept from an earlier run" in kept.output
    assert "  input  " not in kept.output

    monkeypatch.delenv("FAKE_MG5_EVENTS")
    assert CliRunner().invoke(cli, [*generate, "--force"]).exit_code == 0
    original = CliRunner().invoke(cli, shower)
    assert original.exit_code == 0, original.output
    assert "Pythia shower: done, kept from an earlier run" in original.output
    assert "  input  " not in original.output


def test_accept_input_keeps_a_generation_whose_madspin_card_changed(
    mg5_path: Path, tmp_path: Path
) -> None:
    catalogue = export_config(tmp_path / "source") / "jetclass.yaml"
    card_path = tmp_path / "source" / "madspin" / "TTBar.dat"
    text = catalogue.read_text(encoding="utf-8")
    old = "madspin_card: madspin/TTBar.dat\n"
    assert text.count(old) == 1
    catalogue.write_text(text.replace(old, f"madspin_card: {card_path}\n"))
    project_dir = tmp_path / "project"
    _init(project_dir, "--catalogue", str(catalogue))
    _specify(project_dir, "TTBar", "1")
    job = ["TTBar", "--job-id", "1", "--project-dir", str(project_dir)]
    generate = ["generate", "madgraph", *job, "--events", "10", "--mg5", str(mg5_path)]
    assert CliRunner().invoke(cli, generate).exit_code == 0
    card_text = card_path.read_text()
    card_path.write_text(card_text.replace("ps_point 400", "ps_point 100"))

    refused = CliRunner().invoke(cli, generate)
    assert refused.exit_code != 0
    assert "  fingerprint of madspin_card: expected madspin_card-v" in refused.output
    assert "with --accept-input" in refused.output
    accepted = CliRunner().invoke(cli, [*generate, "--accept-input"])
    assert accepted.exit_code == 0, accepted.output
    assert "MadGraph generation: done, kept from an earlier run" in accepted.output
    assert "  input madspin_card" in accepted.output


def test_project_init_makes_a_project_of_the_catalogue(tmp_path: Path) -> None:
    outdir = tmp_path / "runs"
    init = ["project", "init", "dev", "--dir", str(outdir)]
    made = CliRunner().invoke(cli, init)
    assert made.exit_code == 0, made.output
    copy_path = outdir / "config" / "catalogue.yaml"
    assert made.output == (
        f'Set up the project "dev" in {outdir}, with its catalogue copied from '
        f'{catalogue_path()}.\nThe project "dev" is now the active project.\n'
    )
    assert copy_path.read_bytes() == catalogue_path().read_bytes()
    record = json.loads((outdir / "project.json").read_text())
    assert record["name"] == "dev"
    configuration = record["configuration"]
    assert configuration["file_name"] == "catalogue.yaml"
    assert configuration["fingerprint"] == CatalogueFile.read(copy_path).fingerprint()
    card_path = outdir / "config" / "madspin" / "TTBar.dat"
    card_fingerprint = BinaryFile.read(card_path).fingerprint()
    assert configuration["files"]["madspin/TTBar.dat"] == card_fingerprint
    again = CliRunner().invoke(cli, init)
    assert again.exit_code == 0, again.output
    assert again.output == (
        f'The project "dev" already exists in {outdir}, with this catalogue.\n'
        'The project "dev" is now the active project.\n'
    )
    renamed = CliRunner().invoke(
        cli, ["project", "init", "study", "--dir", str(outdir)]
    )
    assert renamed.exit_code == 1
    assert renamed.output == (
        f'Error: {outdir} already holds a project named "dev". Use that name, or '
        'choose another directory for "study".\n'
    )
    custom = export_config(tmp_path / "config") / "jetclass.yaml"
    text = custom.read_text(encoding="utf-8")
    custom.write_text(text.replace("misset: 450.0", "misset: 400.0"), encoding="utf-8")
    other = CliRunner().invoke(cli, [*init, "--catalogue", str(custom)])
    assert other.exit_code == 1
    assert (
        "processes.HToBB.madgraph.run_card.misset: expected 450.0, got 400.0"
        in other.output
    )


@pytest.mark.parametrize(
    ("charset", "shown"), [("cp1252", "\\u7c92\\u5b50"), ("utf-8", "粒子")]
)
def test_a_character_that_the_output_cannot_encode_is_written_as_its_escape(
    tmp_path: Path, charset: str, shown: str
) -> None:
    outdir = tmp_path / "粒子"
    init = ["project", "init", "dev", "--dir", str(outdir)]
    made = CliRunner(charset=charset).invoke(cli, init)
    assert made.exit_code == 0, made.output
    assert made.output.startswith(
        f'Set up the project "dev" in {tmp_path}{os.sep}{shown}, '
    )


def test_project_init_links_with_symlink_and_realize_copies(tmp_path: Path) -> None:
    outdir = tmp_path / "runs"
    init = ["project", "init", "dev", "--dir", str(outdir), "--symlink"]
    made = CliRunner().invoke(cli, init)
    assert made.exit_code == 0, made.output
    assert made.output.startswith(
        f'Set up the project "dev" in {outdir}, with its catalogue copied from '
        f"{catalogue_path()} and the files that it names linked there.\n"
    )
    assert (outdir / "config" / "models").is_symlink()
    realize = ["project", "realize", "--project-dir", str(outdir)]
    realized = CliRunner().invoke(cli, realize)
    assert realized.exit_code == 0, realized.output
    project_line = f'Project "dev": {outdir}\n'
    assert realized.output.startswith(
        f'{project_line}Replaced the links of the project "dev" by copies: delphes/'
    )
    assert not (outdir / "config" / "models").is_symlink()
    again = CliRunner().invoke(cli, realize)
    assert again.output == (
        f'{project_line}The project "dev" holds no links to replace.\n'
    )


def test_project_init_warns_about_a_path_that_the_project_does_not_hold(
    tmp_path: Path,
) -> None:
    catalogue = export_config(tmp_path / "config") / "jetclass.yaml"
    shutil.rmtree(tmp_path / "config" / "models")
    init = ["project", "init", "dev", "--dir", str(tmp_path / "dev")]
    made = CliRunner().invoke(cli, [*init, "--catalogue", str(catalogue)])
    assert made.exit_code == 0, made.output
    assert made.output.endswith(
        'The project "dev" is now the active project.\n'
        "Warning: the project holds no copy of these paths of the catalogue:\n"
        "  key                  path    reason\n"
        "  -------------------  ------  -----------------\n"
        "  madgraph.models_dir  models  no such directory\n"
    )
    assert not (tmp_path / "dev" / "config" / "models").exists()


def test_project_init_warns_about_settings_that_a_task_refuses(
    tmp_path: Path,
) -> None:
    catalogue = export_config(tmp_path / "config") / "jetclass.yaml"
    text = catalogue.read_text(encoding="utf-8")
    entry = "  HToBB:\n"
    assert text.count(entry) == 1
    block = "    pythia:\n      settings:\n        JetMatching:coneRadius: 0.8\n"
    catalogue.write_text(text.replace(entry, entry + block), encoding="utf-8")
    init = ["project", "init", "dev", "--dir", str(tmp_path / "dev")]
    made = CliRunner().invoke(cli, [*init, "--catalogue", str(catalogue)])
    assert made.exit_code == 0, made.output
    warning = made.output.partition("is now the active project.\n")[2]
    assert warning.startswith(
        "Warning: the catalogue gives settings that some tasks refuse:\n"
        "  HToBB: `madgraph.run_card` did not request MLM matching"
    )
    assert "omphjc project init NAME" in " ".join(warning.split())
    assert MCProduction(tmp_path / "dev").name == "dev"


def test_project_init_refuses_a_catalogue_that_names_a_missing_card(
    tmp_path: Path,
) -> None:
    catalogue = export_config(tmp_path / "config") / "jetclass.yaml"
    card_path = tmp_path / "config" / "madspin" / "TTBar.dat"
    card_path.unlink()
    init = ["project", "init", "dev", "--dir", str(tmp_path / "dev")]
    refused = CliRunner().invoke(cli, [*init, "--catalogue", str(catalogue)])
    assert refused.exit_code == 1
    assert refused.output == (
        f"Error: `processes.TTBar.madgraph.madspin_card`: {card_path} does not exist.\n"
        "Restore the file, or change the path in the catalogue.\n"
    )
    assert not (tmp_path / "dev").exists()


def test_project_init_makes_the_directory_of_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    made = CliRunner().invoke(cli, ["project", "init", "dev"])
    assert made.exit_code == 0, made.output
    assert made.output.startswith(f'Set up the project "dev" in {tmp_path / "dev"},')
    assert (tmp_path / "dev" / "project.json").is_file()
    refused = CliRunner().invoke(cli, ["project", "init", "Dev"])
    assert refused.exit_code == 1
    assert refused.output == (
        'Error: Invalid project name "Dev": use only lowercase letters, digits, "_" '
        'and "-", start with a letter or a digit, and avoid the names that Windows '
        'reserves for devices, such as "con".\n'
    )
    assert sorted(path.name for path in tmp_path.iterdir()) == ["dev"]


def test_project_list_shows_the_registered_projects(tmp_path: Path) -> None:
    runner = CliRunner()
    empty = runner.invoke(cli, ["project", "list"])
    assert empty.exit_code == 0, empty.output
    assert empty.output == (
        "No project is registered. Make one with: omphjc project init NAME\n"
    )
    dev_dir = tmp_path / "runs" / "dev"
    hbb_dir = tmp_path / "hbb"
    for name, root_dir in (("hbb-study", hbb_dir), ("dev", dev_dir)):
        made = runner.invoke(cli, ["project", "init", name, "--dir", str(root_dir)])
        assert made.exit_code == 0, made.output
    listed = runner.invoke(cli, ["project", "list"])
    assert listed.output == f"* dev        {dev_dir}\n  hbb-study  {hbb_dir}\n"
    hbb_dir.rename(tmp_path / "elsewhere")
    listed = runner.invoke(cli, ["project", "list"])
    assert listed.output == (
        f"* dev        {dev_dir}\n  hbb-study  {hbb_dir}  (no project found there)\n"
    )


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_project_commands_report_a_directory_that_cannot_be_searched(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    dev_dir = tmp_path / "dev"
    locked_dir = tmp_path / "locked"
    for name, root_dir in (("dev", dev_dir), ("locked", locked_dir)):
        made = runner.invoke(cli, ["project", "init", name, "--dir", str(root_dir)])
        assert made.exit_code == 0, made.output
    (dev_dir / "project.json").unlink()
    (dev_dir / "project.json").mkdir()
    locked_dir.chmod(0)
    try:
        listed = runner.invoke(cli, ["project", "list"])
        inner_dir = locked_dir / "inner"
        made = runner.invoke(cli, ["project", "init", "inner", "--dir", str(inner_dir)])
    finally:
        locked_dir.chmod(0o755)
    assert listed.exit_code == 0, listed.output
    assert listed.output == (
        f"  dev     {dev_dir}  (project.json is a directory)\n"
        f"* locked  {locked_dir}  (project.json cannot be read (Permission denied))\n"
    )
    assert made.exit_code == 1
    assert made.output == (
        f"Error: {inner_dir / 'project.json'} cannot be read (Permission denied)\n"
    )


def test_project_switch_changes_the_active_project(tmp_path: Path) -> None:
    runner = CliRunner()
    none_active = runner.invoke(cli, ["project", "current"])
    assert none_active.exit_code == 1
    assert none_active.output == (
        "Error: No project is active. Switch to one with: omphjc project switch NAME\n"
    )
    dev_dir = tmp_path / "dev"
    hbb_dir = tmp_path / "hbb"
    for name, root_dir in (("dev", dev_dir), ("hbb", hbb_dir)):
        made = runner.invoke(cli, ["project", "init", name, "--dir", str(root_dir)])
        assert made.exit_code == 0, made.output
    assert runner.invoke(cli, ["project", "current"]).output == "hbb\n"
    assert runner.invoke(cli, ["project", "current", "--path"]).output == f"{hbb_dir}\n"
    switched = runner.invoke(cli, ["project", "switch", "dev"])
    assert switched.exit_code == 0, switched.output
    assert switched.output == f'Switched to the project "dev" in {dev_dir}.\n'
    assert runner.invoke(cli, ["project", "current"]).output == "dev\n"
    unknown = runner.invoke(cli, ["project", "switch", "study"])
    assert unknown.exit_code == 1
    assert unknown.output == 'Error: No project named "study" is registered.\n'
    assert runner.invoke(cli, ["project", "current"]).output == "dev\n"
    removed = runner.invoke(cli, ["project", "unregister", "dev"])
    assert removed.exit_code == 0, removed.output
    assert runner.invoke(cli, ["project", "current"]).exit_code == 1


def test_project_init_keeps_the_active_project_with_no_switch(tmp_path: Path) -> None:
    runner = CliRunner()
    first = runner.invoke(cli, ["project", "init", "dev", "--dir", str(tmp_path / "a")])
    assert first.exit_code == 0, first.output
    second_dir = tmp_path / "b"
    second = runner.invoke(
        cli, ["project", "init", "hbb", "--dir", str(second_dir), "--no-switch"]
    )
    assert second.exit_code == 0, second.output
    assert second.output == (
        f'Set up the project "hbb" in {second_dir}, with its catalogue copied from '
        f"{catalogue_path()}.\n"
    )
    assert runner.invoke(cli, ["project", "current"]).output == "dev\n"


def test_project_init_refuses_a_user_directory_that_is_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_path = tmp_path / "home"
    home_path.write_text("x")
    monkeypatch.setenv("OMPHJC_HOME", str(home_path))
    dev_dir = tmp_path / "dev"
    result = CliRunner().invoke(cli, ["project", "init", "dev", "--dir", str(dev_dir)])
    assert result.exit_code == 1
    assert result.output == f"Error: {home_path} is not a directory\n"
    assert not dev_dir.exists()


def test_project_init_refuses_a_name_that_is_registered(tmp_path: Path) -> None:
    runner = CliRunner()
    dev_dir = tmp_path / "dev"
    made = runner.invoke(cli, ["project", "init", "dev", "--dir", str(dev_dir)])
    assert made.exit_code == 0, made.output
    taken = runner.invoke(
        cli, ["project", "init", "dev", "--dir", str(tmp_path / "other")]
    )
    assert taken.exit_code == 1
    assert taken.output == (
        f'Error: A project named "dev" is already registered in {dev_dir}. '
        "Unregister it first, or choose another name.\n"
    )
    assert not (tmp_path / "other").exists()


def test_a_moved_project_is_unregistered_and_registered_again(tmp_path: Path) -> None:
    runner = CliRunner()
    dev_dir = tmp_path / "dev"
    moved_dir = tmp_path / "moved"
    made = runner.invoke(cli, ["project", "init", "dev", "--dir", str(dev_dir)])
    assert made.exit_code == 0, made.output
    dev_dir.rename(moved_dir)
    refused = runner.invoke(cli, ["project", "register", str(moved_dir)])
    assert refused.exit_code == 1
    assert refused.output == (
        f'Error: A project named "dev" is already registered in {dev_dir}. '
        "Unregister it first, or choose another name.\n"
    )
    removed = runner.invoke(cli, ["project", "unregister", "dev"])
    assert removed.exit_code == 0, removed.output
    assert removed.output == (
        f'Unregistered the project "dev". Its directory {dev_dir} is kept.\n'
    )
    assert (moved_dir / "project.json").is_file()
    again = runner.invoke(cli, ["project", "unregister", "dev"])
    assert again.exit_code == 1
    assert again.output == 'Error: No project named "dev" is registered.\n'
    registered = runner.invoke(cli, ["project", "register", str(moved_dir)])
    assert registered.exit_code == 0, registered.output
    assert registered.output == f'Registered the project "dev" in {moved_dir}.\n'
    listed = runner.invoke(cli, ["project", "list"])
    assert listed.output == f"  dev  {moved_dir}\n"
    not_a_project = runner.invoke(cli, ["project", "register", str(dev_dir)])
    assert not_a_project.exit_code == 1
    assert not_a_project.output == (
        f"Error: {dev_dir} is not a project: it holds no project.json\n"
    )


def test_project_init_refuses_a_file_that_is_not_a_catalogue(tmp_path: Path) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("processes: [X]\n", encoding="utf-8")
    result = CliRunner().invoke(
        cli,
        ["project", "init", "runs", "--dir", str(tmp_path / "runs")]
        + ["--catalogue", str(broken)],
    )
    assert result.exit_code == 1
    assert "`processes` must be a mapping" in result.output
    assert not (tmp_path / "runs").exists()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_project_init_reports_a_catalogue_that_cannot_be_read(tmp_path: Path) -> None:
    unreadable_path = export_config(tmp_path / "config") / "jetclass.yaml"
    unreadable_path.chmod(0)
    try:
        result = CliRunner().invoke(
            cli,
            ["project", "init", "runs", "--dir", str(tmp_path / "runs")]
            + ["--catalogue", str(unreadable_path)],
        )
    finally:
        unreadable_path.chmod(0o644)
    assert result.exit_code == 1
    message = f"Error: {unreadable_path} cannot be read (Permission denied)"
    assert result.output == f"{message}\n"
    assert not (tmp_path / "runs").exists()


def test_job_specify_specifies_the_jobs_that_are_not_specified_yet(
    tmp_path: Path,
) -> None:
    _init(tmp_path)
    specify = ["job", "specify", "HToBB", "--project-dir", str(tmp_path), "--jobs"]
    total = "The process has 521 specified jobs: 1-520,640.\n"
    reports = {
        "1-500,640": (
            'Specified jobs 1-500,640 of the process "HToBB".\n'
            "The process has 501 specified jobs: 1-500,640.\n"
        ),
        "400-520": f'Specified jobs 501-520 of the process "HToBB".\n{total}',
        "7": f'Job 7 of the process "HToBB" is specified already.\n{total}',
        " 3 , 5-6 ": (
            f'Jobs 3,5-6 of the process "HToBB" are specified already.\n{total}'
        ),
    }
    for jobs, report in reports.items():
        result = CliRunner().invoke(cli, [*specify, jobs])
        assert result.exit_code == 0, result.output
        assert result.output == f'Project "test": {tmp_path}\n{report}'
    specifications_dir = tmp_path / "specifications"
    assert sorted(path.name for path in (specifications_dir / "HToBB").iterdir()) == [
        "1-500.json",
        "501-520.json",
        "640-640.json",
    ]
    one = CliRunner().invoke(
        cli, ["job", "specify", "TTBar", "--jobs", "3", "--project-dir", str(tmp_path)]
    )
    assert one.exit_code == 0, one.output
    assert one.output == (
        f'Project "test": {tmp_path}\n'
        'Specified job 3 of the process "TTBar".\n'
        "The process has 1 specified job: 3.\n"
    )
    assert not (tmp_path / "HToBB").exists()


@pytest.mark.parametrize(
    ("jobs", "refusal"),
    [
        (
            "5-3",
            'Error: Invalid value for --jobs: The range "5-3" ends before it starts. '
            "Write the smaller integer first, as in 3-5.",
        ),
        (
            "a",
            'Error: Invalid value for --jobs: "a" is neither an integer nor a range '
            "of integers. Write integers and ranges separated by commas, such as "
            "1-500,640.",
        ),
        (
            "",
            "Error: Invalid value for --jobs: no job is named. Give a number such "
            "as 7, a range such as 1-500, or several of either separated by commas.",
        ),
        ("0", "Error: job_id must be positive, got 0"),
        (
            "1,900000000",
            "Error: Seed 910000000 is larger than 900000000, the largest seed of a "
            "job. Use a smaller job ID.",
        ),
        (
            "1-999999999999999999999",
            "Error: Seed 1000000000000009999999 is larger than 900000000, the "
            "largest seed of a job. Use a smaller job ID.",
        ),
    ],
)
def test_job_specify_refuses_numbers_that_can_be_no_job(
    tmp_path: Path, jobs: str, refusal: str
) -> None:
    _init(tmp_path)
    result = CliRunner().invoke(
        cli, ["job", "specify", "HToBB", "--jobs", jobs, "--project-dir", str(tmp_path)]
    )
    assert result.exit_code != 0
    assert result.output.splitlines()[-1] == refusal
    assert not (tmp_path / "specifications").exists()


@pytest.mark.parametrize(
    ("relative_path", "entry", "reason"),
    [
        ("specifications", "file", "is not a directory"),
        ("specifications/HToBB", "link", "is a symbolic link"),
    ],
)
def test_job_specify_reports_what_is_in_place_of_the_specifications(
    tmp_path: Path, relative_path: str, entry: str, reason: str
) -> None:
    project_dir = tmp_path / "project"
    _init(project_dir)
    occupied_path = project_dir / relative_path
    occupied_path.parent.mkdir(exist_ok=True)
    if entry == "file":
        occupied_path.write_text("occupied")
    else:
        (tmp_path / "elsewhere").mkdir()
        occupied_path.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    specify = ["job", "specify", "HToBB", "--jobs", "1-5"]
    result = CliRunner().invoke(cli, [*specify, "--project-dir", str(project_dir)])
    assert result.exit_code == 1
    assert result.output == (
        f'Project "test": {project_dir}\n'
        'Error: The jobs specified for the process "HToBB" cannot all be found: '
        f"{occupied_path} {reason}.\nThe project keeps the specifications of its "
        "jobs in a directory of its own there: move what is there away.\n"
    )
    if entry == "file":
        assert occupied_path.read_text() == "occupied"
    else:
        assert not list((tmp_path / "elsewhere").iterdir())


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_job_specify_reports_a_record_that_cannot_be_written(tmp_path: Path) -> None:
    _init(tmp_path)
    specifications_dir = tmp_path / "specifications" / "HToBB"
    specifications_dir.mkdir(parents=True)
    specifications_dir.chmod(0o555)
    specify = ["job", "specify", "HToBB", "--jobs", "1-5"]
    try:
        result = CliRunner().invoke(cli, [*specify, "--project-dir", str(tmp_path)])
    finally:
        specifications_dir.chmod(0o755)
    assert result.exit_code == 1
    assert result.output == (
        f'Project "test": {tmp_path}\n'
        f"Error: {specifications_dir / '1-5.json'} cannot be written "
        "(Permission denied)\n"
    )
    assert list(specifications_dir.iterdir()) == []


def test_job_specify_needs_a_process_of_its_project(tmp_path: Path) -> None:
    specify = ["job", "specify", "HToTauTau", "--jobs", "1"]
    without_project = CliRunner().invoke(
        cli, [*specify, "--project-dir", str(tmp_path)]
    )
    assert without_project.exit_code == 1
    assert without_project.output == (
        f"Error: {tmp_path} is not in a project: neither it nor a directory above "
        "it holds a project.json. Start one with: omphjc project init NAME --dir "
        f"{tmp_path}\n"
    )
    _init(tmp_path)
    unknown = CliRunner().invoke(cli, [*specify, "--project-dir", str(tmp_path)])
    assert unknown.exit_code == 2
    assert unknown.output.splitlines()[-1].startswith(
        "Error: Invalid value for NAME: unknown process 'HToTauTau'; choose from "
    )
    assert not (tmp_path / "specifications").exists()


@pytest.mark.parametrize(
    "command",
    [
        ["generate", "madgraph", "--events", "10"],
        ["shower", "pythia"],
        ["simulate", "delphes"],
        ["clean", "--set-aside"],
    ],
    ids=lambda command: command[0],
)
def test_a_job_command_refuses_a_job_that_is_not_specified(
    tmp_path: Path, command: list[str]
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "7")
    job = ["HToBB", "--job-id", "70", "--project-dir", str(tmp_path)]
    result = CliRunner().invoke(cli, [*command, *job])
    assert result.exit_code == 1
    assert result.output == (
        f'Project "test": {tmp_path}\n'
        'Error: Job 70 of the process "HToBB" is not specified in the project '
        '"test".\n'
        "Specify it first:\n"
        f"    omphjc job specify HToBB --jobs 70 --project-dir {tmp_path}\n"
    )
    assert not (tmp_path / "HToBB").exists()


def test_the_command_of_a_refusal_specifies_the_job_in_the_project_of_the_refusal(
    tmp_path: Path,
) -> None:
    project_dirs = {name: tmp_path / f"{name} project" for name in ("first", "second")}
    for name, project_dir in project_dirs.items():
        init = ["project", "init", name, "--dir", str(project_dir)]
        assert CliRunner().invoke(cli, init).exit_code == 0
    env = {"OMPHJC_PROJECT": "first"}
    generate = ["generate", "madgraph", "HToBB", "--job-id", "7", "--events", "10"]
    refused = CliRunner().invoke(cli, [*generate, "--project", "second"], env=env)
    assert refused.exit_code == 1
    command = shlex.split(refused.output.splitlines()[-1])
    assert command[:3] == ["omphjc", "job", "specify"]
    assert CliRunner().invoke(cli, command[1:], env=env).exit_code == 0
    assert MCProduction(project_dirs["second"]).specified_job_ids("HToBB") == (
        IntegerRanges("7")
    )
    assert not (project_dirs["first"] / "specifications").exists()


@pytest.mark.parametrize(
    "command",
    [
        ["generate", "madgraph", "--events", "10"],
        ["shower", "pythia"],
        ["simulate", "delphes"],
        ["clean", "--set-aside"],
    ],
    ids=lambda command: command[0],
)
def test_a_job_command_needs_a_project(tmp_path: Path, command: list[str]) -> None:
    job = ["HToBB", "--job-id", "1", "--project-dir", str(tmp_path)]
    result = CliRunner().invoke(cli, [*command, *job])
    assert result.exit_code == 1
    assert result.output == (
        f"Error: {tmp_path} is not in a project: neither it nor a directory above it "
        "holds a project.json. Start one with: omphjc project init NAME --dir "
        f"{tmp_path}\n"
    )


@pytest.mark.parametrize(
    "command",
    [
        ["generate", "madgraph", "--events", "10"],
        ["shower", "pythia"],
        ["simulate", "delphes"],
        ["clean", "--set-aside"],
    ],
    ids=lambda command: command[0],
)
def test_a_job_command_refuses_a_process_that_its_project_does_not_have(
    tmp_path: Path, command: list[str]
) -> None:
    _init(tmp_path)
    job = ["HToTauTau", "--job-id", "1", "--project-dir", str(tmp_path)]
    result = CliRunner().invoke(cli, [*command, *job])
    assert result.exit_code == 2
    known = ", ".join(default_catalogue())
    assert result.output.endswith(
        f"Error: Invalid value: unknown process 'HToTauTau'; choose from {known}\n"
    )
    assert not (tmp_path / "HToTauTau").exists()


def test_a_job_runs_in_the_current_directory_by_default(
    mg5_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    generate = ["generate", "madgraph", "HToBB", "--job-id", "1", "--events", "10"]
    refused = CliRunner().invoke(cli, generate)
    assert refused.exit_code == 1
    assert refused.output == (
        f"Error: {tmp_path} is not in a project: neither it nor a directory above it "
        "holds a project.json, and no project is active. Name a project with "
        "--project NAME, --project-dir DIR or OMPHJC_PROJECT, or start one with: "
        "omphjc project init NAME\n"
    )
    made = CliRunner().invoke(cli, ["project", "init", "dev", "--dir", "."])
    assert made.exit_code == 0, made.output
    assert (tmp_path / "project.json").is_file()
    _specify(tmp_path, "HToBB", "1")
    result = CliRunner().invoke(cli, [*generate, "--mg5", str(mg5_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "HToBB" / "job_1" / "generate-madgraph" / "task.json").is_file()


def test_a_command_finds_its_project_in_each_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dirs = {"dev": tmp_path / "dev", "other": tmp_path / "other"}
    for name, project_dir in project_dirs.items():
        made = CliRunner().invoke(
            cli, ["project", "init", name, "--dir", str(project_dir), "--no-switch"]
        )
        assert made.exit_code == 0, made.output
        _specify(project_dir, "HToBB", "1")
    assert CliRunner().invoke(cli, ["project", "switch", "other"]).exit_code == 0
    monkeypatch.setattr(options, "_stdin_is_terminal", lambda: True)
    inside_dir = project_dirs["dev"] / "HToBB"
    inside_dir.mkdir()
    (tmp_path / "elsewhere").mkdir()
    clean = ["clean", "HToBB", "--job-id", "1", "--set-aside"]

    def project_of(*arguments: str, env: dict[str, str] | None = None) -> str:
        """Return the name of the project that the command ran in."""
        result = CliRunner().invoke(cli, [*clean, *arguments], env=env)
        assert result.exit_code == 0, result.output
        project_line = result.output.splitlines()[0]
        for name, project_dir in project_dirs.items():
            if project_line == f'Project "{name}": {project_dir}':
                return name
        raise AssertionError(project_line)

    monkeypatch.chdir(inside_dir)
    assert project_of() == "dev"
    assert project_of(env={"OMPHJC_PROJECT": "other"}) == "other"
    assert project_of("--project", "other", env={"OMPHJC_PROJECT": "dev"}) == "other"
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert (
        project_of("--project-dir", str(inside_dir), env={"OMPHJC_PROJECT": "other"})
        == "dev"
    )
    assert project_of() == "other"


def test_a_batch_job_names_the_active_project_and_does_not_use_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = tmp_path / "projects" / "dev"
    made = CliRunner().invoke(
        cli, ["project", "init", "dev", "--dir", str(project_dir)]
    )
    assert made.exit_code == 0, made.output
    monkeypatch.chdir(tmp_path)
    clean = ["clean", "HToBB", "--job-id", "1", "--set-aside"]
    refused = CliRunner().invoke(cli, clean)
    assert refused.exit_code == 1
    assert refused.output == (
        f"Error: {tmp_path} is not in a project: neither it nor a directory above it "
        'holds a project.json. The active project "dev" is used only from a '
        'terminal, so that a batch job does not follow a later "omphjc project '
        'switch". Name it with --project dev or OMPHJC_PROJECT=dev.\n'
    )
    both = CliRunner().invoke(cli, [*clean, "--project", "dev", "--project-dir", "."])
    assert both.exit_code == 2
    assert "Error: Give --project or --project-dir, not both.\n" in both.output
    unknown = CliRunner().invoke(cli, [*clean, "--project", "other"])
    assert unknown.exit_code == 1
    assert unknown.output == 'Error: No project named "other" is registered.\n'


def test_project_init_takes_a_catalogue_by_name_or_by_path(tmp_path: Path) -> None:
    by_name = CliRunner().invoke(
        cli,
        ["project", "init", "a", "--dir", str(tmp_path / "a")]
        + ["--catalogue", "jetclass"],
    )
    assert by_name.exit_code == 0, by_name.output
    assert f"catalogue copied from {catalogue_path()}." in by_name.output
    custom = export_config(tmp_path / "config") / "jetclass.yaml"
    by_path = CliRunner().invoke(
        cli,
        ["project", "init", "b", "--dir", str(tmp_path / "b")]
        + ["--catalogue", str(custom)],
    )
    assert by_path.exit_code == 0, by_path.output
    assert f"catalogue copied from {custom}." in by_path.output
    unknown = CliRunner().invoke(
        cli,
        ["project", "init", "c", "--dir", str(tmp_path / "c")]
        + ["--catalogue", "jetclas"],
    )
    assert unknown.exit_code == 2
    assert (
        "omphjc includes no catalogue named 'jetclas'; name one of jetclass, or give "
        "the path of a file"
    ) in unknown.output
    missing = CliRunner().invoke(
        cli,
        ["project", "init", "c", "--dir", str(tmp_path / "c")]
        + ["--catalogue", "missing.yaml"],
    )
    assert missing.exit_code == 2
    assert "missing.yaml does not exist" in missing.output
    assert not (tmp_path / "c").exists()


def test_a_job_refuses_an_edited_copy_of_the_catalogue(tmp_path: Path) -> None:
    _init(tmp_path)
    copy_path = tmp_path / "config" / "catalogue.yaml"
    copy_path.chmod(0o644)
    text = copy_path.read_text(encoding="utf-8")
    copy_path.write_text(text.replace("misset: 450.0", "misset: 400.0"))
    result = CliRunner().invoke(
        cli,
        [
            "generate",
            "madgraph",
            "HToBB",
            "--job-id",
            "1",
            "--events",
            "10",
            "--project-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1
    assert f"{copy_path} has been modified since the project was made" in result.output
    assert "Restore the file, or start a new project" in result.output


def test_a_stage_command_reports_its_own_unreadable_record_before_its_input(
    tmp_path: Path,
) -> None:
    _init(tmp_path)
    _specify(tmp_path, "HToBB", "1")
    record_path = tmp_path / "HToBB" / "job_1" / "shower-pythia" / "task.json"
    record_path.parent.mkdir(parents=True)
    record_path.write_text("{")
    result = CliRunner().invoke(
        cli,
        ["shower", "pythia", "HToBB", "--job-id", "1", "--project-dir", str(tmp_path)],
    )
    assert result.exit_code == 1
    assert f"{record_path} is not a valid JSON file" in result.output
    assert "Run a generate task first" not in result.output


def test_fortran_matching_values_agree_in_both_previews(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "processes:\n  ZJ:\n    label: ZJ\n    description: test\n"
        "    pythia:\n      matching_defaults: {'JetMatching:merge': on}\n"
        "    madgraph:\n      model: sm\n      generate: ['p p > z', 'p p > z j']\n"
        '      run_card: {ICKKW: "1d0", xqcut: "3D1", maxjetflavor: "5.0"}\n'
    )
    runner = CliRunner()
    generator = ["processes", "--catalogue", str(path), "show", "ZJ"]
    shower = ["pythia", "show", "--catalogue", str(path), "ZJ"]
    process = runner.invoke(cli, generator)
    assert process.exit_code == 0, process.output
    assert "set ickkw 1\n" in process.output
    assert "set xqcut 30.0\n" in process.output
    pythia = runner.invoke(cli, shower)
    assert pythia.exit_code == 0, pythia.output
    assert "JetMatching:qCut = 45\n" in pythia.output
    assert "JetMatching:merge = on\n" in pythia.output
    assert "JetMatching:nQmatch = 5\n" in pythia.output

    source = path.read_text()
    for invalid in ('"1/1"', "-1", "2"):
        path.write_text(source.replace('"1d0"', invalid))
        for command in (generator, shower):
            result = runner.invoke(cli, command)
            assert result.exit_code == 1
            assert "`processes.ZJ.madgraph.run_card.ICKKW`" in result.output
        listing = runner.invoke(cli, ["processes", "--catalogue", str(path)])
        assert listing.exit_code == 0
        assert "invalid" in listing.output


def test_unmatched_preview_and_shower_refuse_an_enabled_veto(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    for command in (
        ["pythia", "show", "HToBB"],
        [
            "shower",
            "pythia",
            "HToBB",
            "--job-id",
            "1",
            "--project-dir",
            str(production.project_dir),
        ],
    ):
        result = CliRunner().invoke(cli, [*command, "--set", "JetMatching:merge=on"])
        assert result.exit_code != 0
        assert "did not request MLM matching" in result.output
        assert "--set JetMatching:merge=off" in result.output


def test_a_disabled_jet_veto_warns_only_when_the_shower_runs(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    command = [
        "shower",
        "pythia",
        "ZJetsToNuNu",
        "--job-id",
        "1",
        "--project-dir",
        str(production.project_dir),
        "--delphes-pythia8",
        str(delphes_pythia8_path),
        "--set",
    ]
    refused = CliRunner().invoke(cli, [*command, "JetMatching:merge=off"])
    assert refused.exit_code == 1
    assert "`generate-madgraph.run_card` requested MLM matching" in refused.output
    command.append("JetMatching:doVeto=off")
    run = CliRunner().invoke(cli, command)
    assert run.exit_code == 0, run.output
    assert run.output.count("Warning: shower-pythia turns Pythia's jet veto off") == 1
    kept = CliRunner().invoke(cli, command)
    assert kept.exit_code == 0, kept.output
    assert "Warning:" not in kept.output
