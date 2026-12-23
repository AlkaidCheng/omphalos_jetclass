"""A catalogue with a process of its own, beyond the ten JetClass classes."""

from collections.abc import Mapping
from pathlib import Path

import pytest
from click.testing import CliRunner

from omphjc.cli import cli
from omphjc.config_paths import config_dir
from omphjc.jobs import job_seed
from omphjc.processes import (
    CatalogueError,
    ProcessSpec,
    read_catalogue,
)
from omphjc.projects import MCProduction
from omphjc.schema import Replace
from omphjc.tasks import DelphesSimulation, MadGraphGeneration, PythiaShower
from omphjc.tools.madgraph.cards import (
    launch_commands,
    model_import_target,
    proc_card_commands,
)
from omphjc.tools.madgraph.config import MadGraphProcess
from omphjc.tools.madgraph.process import model_directory
from omphjc.validation.cards import compare_all, compare_process

CATALOGUE = """\
common:
  madgraph:
    define:
      - "p = g u c d s u~ c~ d~ s~ b b~"
      - "j = g u c d s u~ c~ d~ s~ b b~"
    run_card:
      lpp1: 1
      lpp2: 1
      ebeam1: 6500.0
      ebeam2: 6500.0
      pdlabel: nn23lo1
      lhaid: 230000
      fixed_ren_scale: false
      fixed_fac_scale: false
      dynamical_scale_choice: -1
      scalefact: 1.0
      bwcutoff: 15.0
      maxjetflavor: 5
      use_syst: false
  pythia:
    settings:
      Beams:frameType: 4
      Check:epTolErr: 0.01
      JetMatching:setMad: off
      JetMatching:etaJetMax: 1000.0
    matching_defaults:
      Beams:setProductionScalesFromLHEF: on
      JetMatching:merge: on
      JetMatching:scheme: 1
      JetMatching:coneRadius: 1.0
      JetMatching:doShowerKt: off

processes:
  ZPrimeToTT:
    label: Zptt
    description: "$Z' \\to t\\bar{{t}}$ with up to one extra jet"
    madgraph:
      model: zprime-restricted
      define:
        - "tops = t t~"
      generate:
        - "p p > zp > tops tops @0"
        - "p p > zp > tops tops j @1"
      run_card:
        ickkw: 1
        xqcut: 40.0
        pt_min_pdg: {{6: 450.0}}
      madspin_card: madspin/ZPrimeToTT.dat
    pythia:
      settings:
        Main:timesAllowErrors: 50
    seed_offset: 60000000

  HToBBStudy:
    label: HbbStudy
    description: "HToBB with a lower recoil cut"
    madgraph:
      model: heft
      generate:
        - "p p > ve ve~ h, h > b b~"
      run_card:
        cut_decays: false
        ptj: 0.1
        etaj: 5.0
        drjj: 0.01
        misset: 400.0
        pt_min_pdg: {{25: 450.0}}
        eta_max_pdg: {{25: 2.5}}
    reference_cards: {config}/references/jetclass/HToBB
    seed_offset: 70000000
"""


@pytest.fixture
def study(tmp_path: Path) -> Path:
    (tmp_path / "models" / "zprime").mkdir(parents=True)
    (tmp_path / "models" / "zprime" / "__init__.py").write_text("")
    (tmp_path / "madspin").mkdir()
    (tmp_path / "madspin" / "ZPrimeToTT.dat").write_text(
        "set spinmode none\ndecay t > w+ b, w+ > j j\ndecay t~ > w- b~, w- > j j\n"
    )
    path = tmp_path / "study.yaml"
    path.write_text(CATALOGUE.format(config=config_dir()), encoding="utf-8")
    return path


@pytest.fixture
def specs(study: Path) -> Mapping[str, ProcessSpec]:
    return read_catalogue(study)


def test_preview_rejects_a_whole_card_command_at_its_catalogue_key(study: Path) -> None:
    text = study.read_text(encoding="utf-8")
    study.write_text(text.replace("ptj: 0.1", "run_card: default"), encoding="utf-8")
    result = CliRunner().invoke(
        cli, ["processes", "--catalogue", str(study), "show", "HToBBStudy"]
    )
    assert result.exit_code == 1
    assert "`processes.HToBBStudy.madgraph.run_card.run_card`" in result.output
    assert "launch script" not in result.output


def test_new_process_needs_only_a_catalogue_entry(
    specs: Mapping[str, ProcessSpec], study: Path
) -> None:
    spec = specs["ZPrimeToTT"]
    model_dir = model_directory(spec.madgraph, base_dir=spec.base_dir)
    assert model_dir == study.parent / "models" / "zprime"
    model = model_import_target(spec.madgraph.process, model_dir)
    assert model == f"{model_dir}-restricted"
    assert spec.madgraph.uses_madspin and spec.reference_cards is None
    process_commands = proc_card_commands(
        spec.madgraph.process,
        model_dir=model_dir,
        output_dir=Path("out"),
    )
    assert process_commands[1:5] == [
        "define p = g u c d s u~ c~ d~ s~ b b~",
        "define j = g u c d s u~ c~ d~ s~ b b~",
        "define tops = t t~",
        "generate p p > zp > tops tops @0",
    ]
    assert "madspin=ON" in launch_commands(
        process_dir=Path("x"),
        n_events=10,
        seed=None,
        run_card=spec.madgraph.run_card,
        madspin=spec.madgraph.uses_madspin,
    )
    madspin_card_path = spec.resolved_path("madgraph.madspin_card")
    assert "decay t > w+ b, w+ > j j" in madspin_card_path.read_text()
    settings = PythiaShower.preview(
        spec, lhe_path=Path("e.lhe"), n_events=10, seed=None
    ).settings
    assert settings["JetMatching:qCut"] == "60"
    assert settings["JetMatching:nJetMax"] == "1"
    assert settings["JetMatching:scheme"] == "1"
    assert settings["Main:timesAllowErrors"] == "50"
    assert job_seed(spec, 1) == 60000001


def test_matched_process_needs_the_matching_block(tmp_path: Path) -> None:
    path = tmp_path / "unmatched.yaml"
    path.write_text(
        "processes:\n  X:\n    label: X\n    description: d\n    madgraph:\n      model: sm\n"
        "      generate: ['p p > z j']\n      run_card: {ickkw: 1, xqcut: 30.0}\n"
        "    seed_offset: 1\n",
        encoding="utf-8",
    )
    spec = read_catalogue(path)["X"]
    with pytest.raises(ValueError, match="JetMatching:merge"):
        PythiaShower.preview(spec, lhe_path=Path("e.lhe"), n_events=10, seed=None)


@pytest.mark.parametrize(
    ("name", "values"),
    [
        ("ickkw", "ickkw: 0, ICKKW: 1, xqcut: 30"),
        ("ickkw", "ICKKW: 1, ickkw: 0, xqcut: 30"),
        ("xqcut", "ickkw: 1, xqcut: 20, XQCUT: 30"),
        ("maxjetflavor", "ickkw: 1, xqcut: 30, maxjetflavor: 4, MAXJETFLAVOR: 5"),
    ],
)
def test_ambiguous_setting_names_are_rejected_before_listing_or_showering(
    study: Path, name: str, values: str
) -> None:
    card = values.replace(", ", "\n        ")
    study.write_text(study.read_text().replace("ickkw: 1\n        xqcut: 40.0", card))
    runner = CliRunner()
    shown = runner.invoke(
        cli, ["pythia", "show", "ZPrimeToTT", "--catalogue", str(study)]
    )
    assert shown.exit_code == 1
    assert "`processes.ZPrimeToTT.madgraph.run_card`" in shown.output
    assert name in shown.output and name.upper() in shown.output
    listing = runner.invoke(cli, ["processes", "--catalogue", str(study)])
    assert listing.exit_code == 1
    assert "`processes.ZPrimeToTT.madgraph.run_card`" in listing.output
    assert name in listing.output and name.upper() in listing.output


@pytest.mark.parametrize("block", ["settings", "matching_defaults"])
def test_a_duplicate_pythia_setting_names_the_catalogue_block(
    study: Path, block: str
) -> None:
    study.write_text(
        study.read_text().replace(
            f"    {block}:\n", f"    {block}:\n      Tune:pp: 14\n      tune:pp: 5\n", 1
        )
    )
    shown = CliRunner().invoke(
        cli, ["pythia", "show", "ZPrimeToTT", "--catalogue", str(study)]
    )
    assert shown.exit_code == 1
    assert f"`common.pythia.{block}` must use one spelling" in shown.output
    assert "Tune:pp" in shown.output and "tune:pp" in shown.output


def test_an_unwritable_setting_only_blocks_the_consumer_that_selects_it(
    study: Path,
) -> None:
    study.write_text(
        study.read_text()
        .replace("        xqcut: 40.0", '        xqcut: 40.0\n        "iseed ": 17')
        .replace("JetMatching:merge: on", '"JetMatching:merge ": on')
    )
    specs = read_catalogue(study)
    runner = CliRunner()
    for command, message in (
        (
            ["processes", "--catalogue", str(study), "show", "ZPrimeToTT"],
            '`processes.ZPrimeToTT.madgraph.run_card."iseed "`',
        ),
        (
            ["pythia", "show", "ZPrimeToTT", "--catalogue", str(study)],
            "`processes.ZPrimeToTT.pythia.matching_defaults`",
        ),
    ):
        result = runner.invoke(cli, command)
        assert result.exit_code == 1, result.output
        assert message in result.output
    cmnd = PythiaShower.preview(
        specs["HToBBStudy"], lhe_path=Path("events.lhe"), n_events=5, seed=None
    )
    assert "JetMatching:merge" not in cmnd.settings


def test_processes_without_reference_cards_are_not_checked(
    specs: Mapping[str, ProcessSpec],
) -> None:
    with pytest.raises(ValueError, match="no reference cards"):
        compare_process(specs["ZPrimeToTT"])
    differences = compare_all(specs.values())
    assert {name: [d.item for d in found] for name, found in differences.items()} == {
        "HToBBStudy": ["run_card.misset"]
    }


def test_cli_runs_on_the_study_catalogue(study: Path) -> None:
    listing = CliRunner().invoke(cli, ["processes", "--catalogue", str(study)])
    assert listing.exit_code == 0, listing.output
    assert "ZPrimeToTT   Zptt   zprime-restricted      yes      yes" in listing.output

    shown = CliRunner().invoke(
        cli, ["processes", "--catalogue", str(study), "show", "ZPrimeToTT"]
    )
    assert shown.exit_code == 0, shown.output
    assert "import model " + str(study.parent / "models" / "zprime") in shown.output

    check = CliRunner().invoke(cli, ["check-cards", "--catalogue", str(study)])
    assert check.exit_code == 1
    assert "Without reference cards, not checked: ZPrimeToTT" in check.output
    assert "HToBBStudy: run_card.misset: expected 450.0, got 400.0" in check.output


def test_a_production_can_include_a_process_without_madgraph(tmp_path: Path) -> None:
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text(
        "common:\n"
        "  madgraph:\n"
        "    models_dir: absent\n"
        "    run_card: {ptj: 10}\n"
        "  pythia:\n"
        "    settings: {'Tune:pp': 14}\n"
        "  delphes:\n"
        "    detector_card: detector.tcl\n"
        "processes:\n"
        "  Imported: {label: data, description: External events}\n"
        "  Generated:\n"
        "    label: mc\n"
        "    description: Generated events\n"
        "    madgraph:\n"
        "      model: sm\n      generate: ['p p > z']\n"
        "      run_card: {ptj: 20}\n"
    )
    (tmp_path / "detector.tcl").write_text("set ExecutionPath {}\n")
    project = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    project.specify_jobs("Imported", [1])
    job = project.job("Imported", 1)
    assert job.spec.madgraph is None
    assert set(job.spec.path_fields()) == {"delphes.detector_card"}
    assert PythiaShower(job).pythia_settings == {"Tune:pp": 14}
    assert DelphesSimulation(job).input_path("detector_card") == (
        project.config_dir / "detector.tcl"
    )
    assert project.processes["Generated"].madgraph.run_card == {"ptj": 20}
    with pytest.raises(ValueError, match="Imported.*no MadGraph configuration"):
        MadGraphGeneration(job, n_events=5)
    for args in ([], ["show", "Imported"]):
        result = CliRunner().invoke(
            cli, ["processes", "--catalogue", str(catalogue), *args]
        )
        assert result.exit_code == 0, result.output
        assert "Imported" in result.output and "process script:" not in result.output
        if not args:
            row = next(
                line
                for line in result.output.splitlines()
                if line.startswith("Imported")
            )
            assert row.split()[-3:] == ["-", "-", "-"]


def test_an_empty_madgraph_block_requests_generation_but_null_opts_out(
    tmp_path: Path,
) -> None:
    path = tmp_path / "sample.yaml"
    source = (
        "common: {madgraph: {run_card: {ptj: 10}}}\n"
        "processes:\n  X: {label: x, description: Test, madgraph: "
    )
    path.write_text(source + "null}\n")
    assert read_catalogue(path)["X"].madgraph is None
    path.write_text(source + "{}}\n")
    with pytest.raises(
        CatalogueError, match=r"processes\.X\.madgraph.*generate.*model"
    ):
        read_catalogue(path)


def test_reference_cards_without_madgraph_are_compared_as_absent(
    tmp_path: Path,
) -> None:
    catalogue = tmp_path / "catalogue.yaml"
    catalogue.write_text(
        "processes:\n  Imported: {label: data, description: External, reference_cards: refs}\n"
    )
    references = tmp_path / "refs"
    references.mkdir()
    spec = read_catalogue(catalogue)["Imported"]
    assert compare_process(spec) == []
    (references / "run_card.dat").write_text("10 = ptj\n")
    (references / "proc_card_mg5.dat").write_text("generate p p > z\n")
    assert [str(diff) for diff in compare_process(spec)] == [
        "missing card: run_card",
        "missing card: proc_card",
    ]


def test_tasks_check_only_the_defaults_they_use(tmp_path: Path) -> None:
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text("""processes:
  X:
    label: X
    description: Example
    madgraph:
      model: invalid/model
      generate: ["p p > z"]
      run_card: {PT_MIN_PDG: {25: high}}
    pythia:
      settings: {"Tune:pp": 14}
""")
    project = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    project.specify_jobs("X", [1])
    job = project.job("X", 1)
    assert PythiaShower(job).pythia_settings == {"Tune:pp": 14}
    simulation = DelphesSimulation(job)
    assert simulation.configured_input_locations() == {}
    assert simulation.resolve_default_input_path("detector_card").is_file()
    with pytest.raises(ValueError, match=r"processes\.X\.madgraph\.model"):
        MadGraphGeneration(job, n_events=5)
    process = MadGraphProcess(model="sm", generate=("p p > z",))
    with pytest.raises(
        ValueError, match=r"`processes\.X\.madgraph\.run_card\.PT_MIN_PDG\.25`"
    ):
        MadGraphGeneration(job, n_events=5, process=process, run_card={"ptj": 20})
    with pytest.raises(ValueError, match=r"^`run_card\.ptj`"):
        MadGraphGeneration(job, n_events=5, process=process, run_card={"ptj": []})
    task = MadGraphGeneration(
        job, n_events=5, process=process, run_card={"PT_MIN_PDG": {"25": 10}}
    )
    assert task.run_card == {"pt_min_pdg": {25: 10.0}}
    assert job.spec.madgraph.run_card == {"PT_MIN_PDG": {25: "high"}}

    listing = CliRunner().invoke(cli, ["processes", "--catalogue", str(catalogue)])
    assert listing.exit_code == 0, listing.output
    shown = CliRunner().invoke(
        cli, ["processes", "--catalogue", str(catalogue), "show", "X"]
    )
    assert shown.exit_code == 1
    assert shown.output.startswith("Error: `processes.X.madgraph.model`")


@pytest.mark.parametrize("in_common", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
def test_a_later_cut_cannot_hide_duplicate_setting_names(
    tmp_path: Path, in_common: bool, reverse: bool
) -> None:
    names = ["PT_MIN_PDG: {6: 20}", "pt_min_pdg: {25: 50}"]
    if reverse:
        names.reverse()
    duplicate = "{" + ", ".join(names) + "}"
    update = "{pt_min_pdg: {11: 10}}"
    common, local = (duplicate, update) if in_common else (update, duplicate)
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text(f"""common:
  madgraph:
    run_card: {common}
processes:
  X:
    label: X
    description: Example
    madgraph:
      model: sm
      generate: ["p p > z"]
      run_card: {local}
""")
    with pytest.raises(CatalogueError) as error:
        read_catalogue(catalogue)
    block = "common" if in_common else "processes.X"
    assert f"`{block}.madgraph.run_card`" in error.value.reason
    assert "PT_MIN_PDG" in error.value.reason and "pt_min_pdg" in error.value.reason


def test_a_task_changes_individual_settings_and_pdg_cuts(tmp_path: Path) -> None:
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text("""common:
  madgraph:
    run_card: {pt_min_pdg: {6: 20, 25: 50}, etaj: 5.0}
  pythia:
    settings: {"Tune:pp": 14}
processes:
  X:
    label: X
    description: Example
    madgraph:
      model: sm
      generate: ["p p > z"]
      run_card: {pt_min_pdg: {"025": 60, 11: 10}, ptj: 1}
    pythia:
      settings: {"PartonLevel:MPI": on}
""")
    project = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    project.specify_jobs("X", [1])
    job = project.job("X", 1)
    changes = {"pt_min_pdg": {25: 80, 13: 12}, "ptj": 3}
    task = MadGraphGeneration(job, n_events=10, run_card=changes)
    assert task.run_card == {
        "pt_min_pdg": {6: 20, 25: 80, 11: 10, 13: 12},
        "etaj": 5.0,
        "ptj": 3,
    }
    assert task.parameters["run_card"]["pt_min_pdg"]["25"] == 80
    assert changes == {"pt_min_pdg": {25: 80, 13: 12}, "ptj": 3}
    defaults = MadGraphGeneration(job, n_events=10, run_card={})
    assert defaults.run_card["pt_min_pdg"] == {6: 20, 25: 60, 11: 10}
    assert defaults.run_card["ptj"] == 1
    for cuts in ({}, {25: 100}):
        changed = MadGraphGeneration(
            job, n_events=10, run_card={"pt_min_pdg": Replace(cuts)}
        )
        assert changed.run_card == {"pt_min_pdg": cuts, "etaj": 5.0, "ptj": 1}
    assert MadGraphGeneration(job, n_events=10).run_card == defaults.run_card
    with pytest.raises(ValueError, match="must be a number"):
        MadGraphGeneration(
            job, n_events=10, run_card={"pt_min_pdg": Replace({25: "bad"})}
        )
    assert PythiaShower(job, pythia_settings={"Tune:pp": 5}).pythia_settings == {
        "Tune:pp": 5,
        "PartonLevel:MPI": True,
    }
    with pytest.raises(
        ValueError, match=r"^`processes\.X\.madgraph\.run_card` .* 'ptj' and 'PTJ'$"
    ):
        MadGraphGeneration(job, n_events=10, run_card={"PTJ": 3})
    with pytest.raises(
        ValueError,
        match=r"^`processes\.X\.pythia\.settings` .* 'Tune:pp' and 'tune:PP'$",
    ):
        PythiaShower(job, pythia_settings={"tune:PP": 5})
    assert PythiaShower(job, pythia_settings={}).pythia_settings["Tune:pp"] == 14


def test_a_shower_checks_the_selected_value_of_a_setting(tmp_path: Path) -> None:
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text(
        "processes:\n  X:\n    label: X\n    description: Example\n"
        '    pythia:\n      settings: {"Tune:pp": "14\\nOther:setting = 1"}\n'
    )
    project = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    project.specify_jobs("X", [1])
    job = project.job("X", 1)
    message = r"^`processes\.X\.pythia\.settings`.*Tune:pp.*one line"
    with pytest.raises(ValueError, match=message):
        PythiaShower(job)
    with pytest.raises(ValueError, match=message):
        PythiaShower(job, pythia_settings={"PartonLevel:MPI": True})
    assert PythiaShower(job, pythia_settings={"Tune:pp": 5}).pythia_settings == {
        "Tune:pp": 5
    }


def test_shower_construction_ignores_the_catalogue_run_card(tmp_path: Path) -> None:
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text("""processes:
  X:
    label: X
    description: Example
    madgraph: {model: sm, generate: ["p p > z"], run_card: {ickkw: bad}}
""")
    project = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    project.specify_jobs("X", [1])
    job = project.job("X", 1)
    with pytest.raises(ValueError, match=r"^`pythia_settings`.*Tune:pp.*one line"):
        PythiaShower(job, pythia_settings=Replace({"Tune:pp": " "}))
    shower = PythiaShower(job, pythia_settings=Replace({"Tune:pp": 5}))
    assert shower.pythia_settings == {"Tune:pp": 5}


def test_a_bad_matching_default_names_its_catalogue_block(
    tmp_path: Path, mg5_path: Path
) -> None:
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text("""processes:
  X:
    label: X
    description: Example
    madgraph: {model: sm, generate: ["p p > z j"], run_card: {ickkw: 1, xqcut: 30, maxjetflavor: 5}}
    pythia:
      matching_defaults: {"JetMatching:merge": ""}
""")
    project = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    project.specify_jobs("X", [1])
    job = project.job("X", 1)
    MadGraphGeneration(job, n_events=5, program_paths={"madgraph": mg5_path}).run()
    with pytest.raises(
        ValueError,
        match=r"^`processes\.X\.pythia\.matching_defaults`.*JetMatching:merge",
    ):
        PythiaShower(job).prepare()
    with pytest.raises(ValueError, match=r"^`pythia_settings`.*JetMatching:merge"):
        PythiaShower(job, pythia_settings={"JetMatching:merge": " "})
    shower = PythiaShower(job, pythia_settings={"JetMatching:merge": True})
    shower.prepare()
    assert shower.resolved_pythia_settings["JetMatching:merge"] is True


def test_madspin_and_matching_checks_belong_to_different_tasks(
    tmp_path: Path, mg5_path: Path
) -> None:
    catalogue = tmp_path / "sample.yaml"
    catalogue.write_text("""processes:
  Generation:
    label: G
    description: No matching switch
    madgraph:
      model: sm
      generate: ["p p > z j"]
      run_card: {ICKKW: 1}
  Shower:
    label: S
    description: No decay card
    madgraph:
      model: sm
      generate: ["p p > z"]
      enable_madspin: true
""")
    project = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    for name in project.processes:
        project.specify_jobs(name, [1])
    generation = project.job("Generation", 1)
    task = MadGraphGeneration(
        generation, n_events=5, program_paths={"madgraph": mg5_path}
    )
    assert task.run_card == {"ickkw": 1}
    task.run()
    with pytest.raises(ValueError, match="JetMatching:merge"):
        PythiaShower(generation).prepare()
    shower = project.job("Shower", 1)
    assert PythiaShower(shower).pythia_settings == {}
    with pytest.raises(ValueError, match="Shower.*madgraph.madspin_card"):
        MadGraphGeneration(shower, n_events=5)
