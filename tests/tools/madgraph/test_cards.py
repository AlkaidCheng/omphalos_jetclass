from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from omphjc.exceptions import MissingFileError
from omphjc.processes import ProcessSpec
from omphjc.tools.madgraph.cards import (
    launch_commands,
    model_import_target,
    proc_card_commands,
)
from omphjc.tools.madgraph.config import MadGraphConfig, MadGraphProcess
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.run_card import (
    DISABLED_DEFAULTS,
    TRACKED_PARAMETERS,
    RunCard,
    read_run_card,
)
from omphjc.validation.cards import (
    compare_all,
    compare_process,
)


def test_cards_can_be_built_without_a_catalogue(tmp_path: Path) -> None:
    config = MadGraphConfig(
        process=MadGraphProcess(model="sm", generate=("p p > z",)),
        run_card={"PTJ": "2d1"},
        madspin_card="decays.dat",
    )
    (tmp_path / "decays.dat").write_text("decay z > e+ e-\n", encoding="utf-8")
    assert RunCard.from_config(config).settings == {"ptj": 20.0}
    assert ProcCard.from_config(config, base_dir=tmp_path).commands == (
        "import model sm",
        "generate p p > z",
    )
    card = MadSpinCard.from_config(config, base_dir=tmp_path)
    assert card is not None and card.decays == {"z > e+ e-"}


def test_madspin_checks_only_the_selected_input(tmp_path: Path) -> None:
    config = MadGraphConfig(
        process=MadGraphProcess(model="sm", generate=("p p > z",)),
        madspin_card="absent.dat",
        enable_madspin=False,
    )
    assert MadSpinCard.from_config(config, base_dir=tmp_path) is None
    with pytest.raises(MissingFileError) as error:
        MadSpinCard.from_config(
            replace(config, enable_madspin=True), base_dir=tmp_path, place="study"
        )
    assert error.value.path == tmp_path / "absent.dat"
    assert error.value.subject == "`study.madspin_card`"


def test_a_process_without_reference_cards_is_refused(
    specs: Mapping[str, ProcessSpec],
) -> None:
    with pytest.raises(ValueError, match="no reference cards"):
        compare_process(replace(specs["HToBB"], reference_cards=None))


def test_only_numeric_settings_convert_quoted_numbers() -> None:
    card = {"PTJ": "1e-1", "run_tag": "00042", "pdlabel": "003", "other": "123"}
    assert read_run_card(card, "card") == {
        "ptj": 0.1,
        "run_tag": "00042",
        "pdlabel": "003",
        "other": "123",
    }


@pytest.mark.parametrize("value", ["{bad", "{1: 2}", {1: 2}, True, "not a number"])
def test_a_matching_switch_must_be_numeric(value: object) -> None:
    with pytest.raises(ValueError, match=r"`card\.ickkw` must be a number"):
        read_run_card({"ickkw": value}, "card")


def test_catalogue_matches_the_official_gridpack_cards() -> None:
    assert compare_all() == {}


def test_every_tracked_official_setting_is_pinned(
    specs: Mapping[str, ProcessSpec],
) -> None:
    for name, spec in specs.items():
        assert spec.reference_cards is not None
        cards_dir = spec.resolved_path("reference_cards")
        reference = RunCard.reference(cards_dir).settings
        expected = {
            key
            for key in TRACKED_PARAMETERS & reference.keys()
            if reference[key] != DISABLED_DEFAULTS.get(key)
        }
        assert expected <= spec.madgraph.run_card.keys(), name


def test_a_changed_cut_is_reported(specs: Mapping[str, ProcessSpec]) -> None:
    original = specs["HToBB"]
    mg = original.madgraph
    altered = replace(
        original, madgraph=replace(mg, run_card={**mg.run_card, "misset": 400.0})
    )
    differences = compare_process(altered)
    assert [d.item for d in differences] == ["run_card.misset"]
    assert differences[0].expected == "450.0"
    assert differences[0].actual == "400.0"


def test_a_missing_tracked_setting_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToWW2Q1L"]
    run_card = {
        key: value for key, value in original.madgraph.run_card.items() if key != "ptl"
    }
    altered = replace(original, madgraph=replace(original.madgraph, run_card=run_card))
    differences = compare_process(altered)
    assert [d.item for d in differences] == ["run_card.ptl"]
    assert differences[0].actual is None


def test_run_card_differences_come_in_the_order_of_the_setting_names(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToWW2Q1L"]
    changed = {"ptl": 5.0, "ebeam1": 7000.0, "pdlabel": "cteq6l1"}
    run_card = dict(reversed({**original.madgraph.run_card, **changed}.items()))
    altered = replace(original, madgraph=replace(original.madgraph, run_card=run_card))
    assert [d.item for d in compare_process(altered)] == [
        "run_card.ebeam1",
        "run_card.pdlabel",
        "run_card.ptl",
    ]


@pytest.mark.parametrize(
    ("key", "lines"),
    [("define", (" ",)), ("generate", ())],
)
def test_process_errors_name_the_catalogue_field(
    specs: Mapping[str, ProcessSpec], key: str, lines: tuple[str, ...]
) -> None:
    spec = specs["HToBB"]
    process = replace(spec.madgraph.process, **{key: lines})
    config = replace(spec.madgraph, process=process)
    with pytest.raises(ValueError) as error:
        ProcCard.from_config(
            config, base_dir=spec.base_dir, place=f"{spec.catalogue_key}.madgraph"
        )
    assert str(error.value).startswith(f"`processes.HToBB.madgraph.{key}` ")


@pytest.mark.parametrize("field", ["define", "generate"])
def test_a_process_entry_cannot_span_two_card_lines(field: str) -> None:
    lines = {"define": ("j = g u",), "generate": ("p p > z",)}
    lines[field] = ("p p > z\u2028add process p p > w+",)
    process = MadGraphProcess(model="sm", **lines)
    with pytest.raises(ValueError, match=field):
        proc_card_commands(process, output_dir=Path("out"))


@pytest.mark.parametrize(
    ("expressions", "expected"),
    [
        ((), 0),
        (("j j > z g, z > j j",), 0),
        (("p p > z j # one j",), 1),
        (("p p > z j#comment",), 1),
        (("p p > z j $ j",), 1),
        (("p p > z j$j",), 1),
        (("p p > z j $$ j",), 1),
        (("p p > t t~ j / j",), 1),
        (("p p > z j QCD>0",), 1),
        (("p p > z j@1",), 1),
        (("p p > z / j",), 0),
        (("p p > z j$$j",), 1),
        (("p p > t t~ j/j",), 1),
        (("p p > z j", "p p > z 2j @1"), 2),
        (("p p > z 2j j",), 3),
        (("p p > z j j @1", "p p > z j, z > j j"), 2),
    ],
)
def test_jet_count_takes_the_maximum_before_decays(
    expressions: tuple[str, ...], expected: int
) -> None:
    process = MadGraphProcess(model="sm", generate=expressions)
    assert process.jet_count == expected


def test_proc_card_commands_for_a_matched_process(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["ZJetsToNuNu"]
    commands = proc_card_commands(
        spec.madgraph.process,
        output_dir=Path("out"),
    )
    assert commands == [
        "import model sm",
        "define p = g u c d s u~ c~ d~ s~ b b~",
        "define j = g u c d s u~ c~ d~ s~ b b~",
        "generate p p > ve ve~ j @0",
        "add process p p > ve ve~ j j @1",
        "output out",
    ]


def test_a_model_with_a_folder_is_imported_by_its_path(
    specs: Mapping[str, ProcessSpec],
) -> None:
    heft_dir = Path("models/heft")
    assert (
        model_import_target(specs["HToWW4Q"].madgraph.process, heft_dir)
        == f"{heft_dir}-ckm"
    )
    assert model_import_target(specs["HToBB"].madgraph.process, heft_dir) == str(
        heft_dir
    )
    assert model_import_target(specs["TTBar"].madgraph.process, None) == "sm-ckm"


def test_another_process_definition_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToBB"]
    mg = original.madgraph
    altered = replace(
        original,
        madgraph=replace(
            mg, process=replace(mg.process, generate=("p p > ve ve~ h, h > c c~",))
        ),
    )
    assert [str(d) for d in compare_process(altered)] == [
        "proc_card.commands: expected import model heft | "
        "generate p p > ve ve~ h, h > b b~, got import model heft | "
        "generate p p > ve ve~ h, h > c c~"
    ]


def test_a_definition_is_compared_by_its_members(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToWW2Q1L"]
    assert original.madgraph.process.define[2:] == (
        "lep = l+ l-",
        "nu = vl vl~",
    )
    respelled = ("p = p b b~", "j = p", "lep = e+ mu+ l-", "nu = vl vl~")
    mg = original.madgraph
    process = replace(mg.process, define=respelled)
    changed = replace(original, madgraph=replace(mg, process=process))
    assert compare_process(changed) == []


def test_a_proton_without_a_flavour_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToCC"]
    without_charm = "p = g u d s u~ d~ s~ b b~"
    mg = original.madgraph
    process = replace(mg.process, define=(without_charm, *mg.process.define[1:]))
    altered = replace(original, madgraph=replace(mg, process=process))
    assert [str(d) for d in compare_process(altered)] == [
        "proc_card.define p: expected g u c d s u~ c~ d~ s~ b b~, "
        "got g u d s u~ d~ s~ b b~"
    ]


def test_launch_commands_switch_shower_and_detector_off(
    specs: Mapping[str, ProcessSpec],
) -> None:
    commands = launch_commands(
        process_dir=Path("TTBar"),
        n_events=1000,
        seed=7,
        run_card=specs["TTBar"].madgraph.run_card,
        madspin=True,
    )
    assert commands[:5] == [
        "launch TTBar",
        "shower=OFF",
        "detector=OFF",
        "madspin=ON",
        "done",
    ]
    assert commands[-4:] == [
        "set nevents 1000",
        "set iseed 7",
        "set python_seed 7",
        "done",
    ]
    assert "set pt_min_pdg {6: 450.0}" in commands
    assert "set use_syst False" in commands


def test_launch_commands_without_a_seed_let_madgraph_choose(
    specs: Mapping[str, ProcessSpec],
) -> None:
    commands = launch_commands(
        process_dir=Path("HToBB"),
        n_events=10,
        seed=None,
        run_card=specs["HToBB"].madgraph.run_card,
        madspin=False,
    )
    assert "set iseed 0" in commands
    assert "set python_seed -1" in commands
    assert "madspin=OFF" in commands and "madspin=ON" not in commands


@pytest.mark.parametrize(
    ("card", "problem"),
    [
        ({"ISEED": 3}, "job number"),
        ({" nevents": 10}, "setting name"),
        ({"ptj": "5\nset iseed 3"}, "one line"),
        ({"ptj": "5\u2028set iseed 3"}, "one line"),
        ({"ptj": ""}, "blank"),
        ({"ptj": "  "}, "blank"),
        ({"run_card": "default"}, "whole run card"),
        ({"RUN_CARD": "nevents 10"}, "whole run card"),
        ({"ptj": 1, "PTJ": 2}, "same key twice"),
    ],
)
def test_invalid_settings_are_refused_before_launch(
    card: dict[str, int | str], problem: str
) -> None:
    with pytest.raises(ValueError, match=problem):
        launch_commands(
            process_dir=Path("process"),
            n_events=4,
            seed=2,
            run_card=card,
            madspin=False,
        )


def test_launch_normalizes_setting_names_for_direct_callers() -> None:
    commands = launch_commands(
        process_dir=Path("process"),
        n_events=4,
        seed=2,
        run_card={"PTJ": 10},
        madspin=False,
    )
    assert "set ptj 10" in commands


def test_launch_commands_reject_a_non_positive_event_count(
    specs: Mapping[str, ProcessSpec],
) -> None:
    with pytest.raises(ValueError, match="positive"):
        launch_commands(
            process_dir=Path("x"), n_events=0, seed=1, run_card={}, madspin=False
        )


def test_a_tracked_cut_at_its_disabled_default_needs_no_entry(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["WToQQ"]
    assert spec.reference_cards is not None
    reference = RunCard.reference(spec.resolved_path("reference_cards"))
    assert reference.settings["pt_min_pdg"] == {}
    assert "pt_min_pdg" not in specs["WToQQ"].madgraph.run_card
    assert compare_process(specs["WToQQ"]) == []


def test_a_changed_decay_is_reported(
    specs: Mapping[str, ProcessSpec], tmp_path: Path
) -> None:
    original = specs["TTBar"]
    assert original.madgraph.madspin_card is not None
    hadronic = "decay t~ > w- b~, w- > j j"
    leptonic = "decay t~ > w- b~, w- > l- vl~"
    card_path = original.resolved_path("madgraph.madspin_card")
    text = card_path.read_text(encoding="utf-8")
    assert hadronic in text
    (tmp_path / "TTBar.dat").write_text(
        text.replace(hadronic, leptonic), encoding="utf-8"
    )
    altered = replace(
        original,
        madgraph=replace(original.madgraph, madspin_card=str(tmp_path / "TTBar.dat")),
    )
    assert sorted(str(d) for d in compare_process(altered)) == [
        f"missing madspin_card.decay: {hadronic.removeprefix('decay ')}",
        f"unexpected madspin_card.decay: {leptonic.removeprefix('decay ')}",
    ]


def test_a_madspin_card_that_only_one_side_has_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    without_card = replace(
        specs["TTBar"],
        madgraph=replace(specs["TTBar"].madgraph, madspin_card=None),
    )
    assert [str(d) for d in compare_process(without_card)] == [
        "missing card: madspin_card"
    ]
    switched_off = replace(
        specs["TTBar"],
        madgraph=replace(specs["TTBar"].madgraph, enable_madspin=False),
    )
    assert [str(d) for d in compare_process(switched_off)] == [
        "missing card: madspin_card"
    ]
    with_card = replace(
        specs["HToBB"],
        madgraph=replace(
            specs["HToBB"].madgraph,
            madspin_card=specs["TTBar"].madgraph.madspin_card,
        ),
    )
    assert [str(d) for d in compare_process(with_card)] == [
        "unexpected card: madspin_card"
    ]


def test_fortran_cuts_and_text_settings_keep_their_meaning() -> None:
    card = {"ptj": "1d-1", "pt_min_pdg": {"25": "4.5D2"}, "run_tag": "00042"}
    assert read_run_card(card, "card") == {
        "ptj": 0.1,
        "pt_min_pdg": {25: 450.0},
        "run_tag": "00042",
    }
    with pytest.raises(ValueError, match=r"card\.ptj"):
        read_run_card({"ptj": "high"}, "card")
