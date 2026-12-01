from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from omphjc.processes import ProcessSpec
from omphjc.tools.madgraph.cards import (
    launch_commands,
    madspin_card_text,
    model_import_target,
    proc_card_commands,
)
from omphjc.tools.madgraph.run_card import (
    DISABLED_DEFAULTS,
    TRACKED_PARAMETERS,
    RunCard,
)
from omphjc.validation.cards import (
    compare_all,
    compare_process,
)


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
        assert expected <= spec.run_card.keys(), name


def test_a_changed_cut_is_reported(specs: Mapping[str, ProcessSpec]) -> None:
    original = specs["HToBB"]
    altered = ProcessSpec(
        **{**original.__dict__, "run_card": {**original.run_card, "misset": 400.0}}
    )
    differences = compare_process(altered)
    assert [d.item for d in differences] == ["run_card.misset"]
    assert differences[0].expected == "450.0"
    assert differences[0].actual == "400.0"


def test_a_missing_tracked_setting_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToWW2Q1L"]
    run_card = {key: value for key, value in original.run_card.items() if key != "ptl"}
    altered = ProcessSpec(**{**original.__dict__, "run_card": run_card})
    differences = compare_process(altered)
    assert [d.item for d in differences] == ["run_card.ptl"]
    assert differences[0].actual is None


def test_run_card_differences_come_in_the_order_of_the_setting_names(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToWW2Q1L"]
    changed = {"ptl": 5.0, "ebeam1": 7000.0, "pdlabel": "cteq6l1"}
    run_card = dict(reversed({**original.run_card, **changed}.items()))
    altered = ProcessSpec(**{**original.__dict__, "run_card": run_card})
    assert [d.item for d in compare_process(altered)] == [
        "run_card.ebeam1",
        "run_card.pdlabel",
        "run_card.ptl",
    ]


def test_proc_card_commands_for_a_matched_process(
    specs: Mapping[str, ProcessSpec],
) -> None:
    commands = proc_card_commands(specs["ZJetsToNuNu"], output_dir=Path("out"))
    assert commands == [
        "import model sm",
        "define p = g u c d s u~ c~ d~ s~ b b~",
        "define j = g u c d s u~ c~ d~ s~ b b~",
        "generate p p > ve ve~ j @0",
        "add process p p > ve ve~ j j @1",
        "output out",
    ]


def test_vendored_models_are_imported_by_path(
    specs: Mapping[str, ProcessSpec],
) -> None:
    ww, cc = specs["HToWW4Q"], specs["HToCC"]
    heft = ww.resolved_path("model_dir", required=False)
    assert heft is not None
    assert model_import_target(ww) == f"{heft}-ckm"
    assert model_import_target(cc) == str(cc.resolved_path("model_dir", required=False))
    assert model_import_target(specs["TTBar"]) == "sm-ckm"


def test_another_process_definition_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToBB"]
    altered = ProcessSpec(
        **{**original.__dict__, "processes": ("p p > ve ve~ h, h > c c~",)}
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
    assert original.definitions[2:] == ("lep = l+ l-", "nu = vl vl~")
    respelled = ("p = p b b~", "j = p", "lep = e+ mu+ l-", "nu = vl vl~")
    assert compare_process(replace(original, definitions=respelled)) == []


def test_a_proton_without_a_flavour_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    original = specs["HToCC"]
    without_charm = "p = g u d s u~ d~ s~ b b~"
    altered = replace(original, definitions=(without_charm, *original.definitions[1:]))
    assert [str(d) for d in compare_process(altered)] == [
        "proc_card.define p: expected g u c d s u~ c~ d~ s~ b b~, "
        "got g u d s u~ d~ s~ b b~"
    ]


def test_launch_commands_switch_shower_and_detector_off(
    specs: Mapping[str, ProcessSpec],
) -> None:
    commands = launch_commands(
        specs["TTBar"], process_dir=Path("TTBar"), n_events=1000, seed=7
    )
    assert commands[:5] == [
        "launch TTBar",
        "shower=OFF",
        "detector=OFF",
        "madspin=ON",
        "done",
    ]
    assert "set nevents 1000" in commands
    assert "set iseed 7" in commands
    assert commands[commands.index("set iseed 7") + 1] == "set python_seed 7"
    assert "set pt_min_pdg {6: 450.0}" in commands
    assert "set use_syst False" in commands
    assert commands[-1] == "done"


def test_launch_commands_without_a_seed_let_madgraph_choose(
    specs: Mapping[str, ProcessSpec],
) -> None:
    commands = launch_commands(
        specs["HToBB"], process_dir=Path("HToBB"), n_events=10, seed=None
    )
    assert "set iseed 0" in commands
    assert "set python_seed -1" in commands
    assert "madspin=OFF" in commands


def test_launch_commands_leave_madspin_off_for_a_process_that_switches_it_off(
    specs: Mapping[str, ProcessSpec],
) -> None:
    without_madspin = replace(specs["TTBar"], enable_madspin=False)
    commands = launch_commands(
        without_madspin, process_dir=Path("TTBar"), n_events=10, seed=1
    )
    assert "madspin=OFF" in commands and "madspin=ON" not in commands
    with pytest.raises(ValueError, match="does not use MadSpin"):
        madspin_card_text(without_madspin)


def test_launch_commands_reject_a_non_positive_event_count(
    specs: Mapping[str, ProcessSpec],
) -> None:
    with pytest.raises(ValueError, match="positive"):
        launch_commands(specs["HToBB"], process_dir=Path("x"), n_events=0, seed=1)


def test_madspin_card_text_is_the_named_card(specs: Mapping[str, ProcessSpec]) -> None:
    spec = specs["TTBarLep"]
    text = madspin_card_text(spec)
    assert spec.madspin_card is not None
    assert text == spec.resolved_path("madspin_card").read_text("utf-8")
    assert "decay t > w+ b, w+ > l+ vl" in text
    with pytest.raises(ValueError, match="does not use MadSpin"):
        madspin_card_text(specs["HToBB"])


def test_a_tracked_cut_at_its_disabled_default_needs_no_entry(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["WToQQ"]
    assert spec.reference_cards is not None
    reference = RunCard.reference(spec.resolved_path("reference_cards"))
    assert reference.settings["pt_min_pdg"] == {}
    assert "pt_min_pdg" not in specs["WToQQ"].run_card
    assert compare_process(specs["WToQQ"]) == []


def test_a_changed_decay_is_reported(
    specs: Mapping[str, ProcessSpec], tmp_path: Path
) -> None:
    original = specs["TTBar"]
    assert original.madspin_card is not None
    hadronic = "decay t~ > w- b~, w- > j j"
    leptonic = "decay t~ > w- b~, w- > l- vl~"
    card_path = original.resolved_path("madspin_card")
    text = card_path.read_text(encoding="utf-8")
    assert hadronic in text
    (tmp_path / "TTBar.dat").write_text(
        text.replace(hadronic, leptonic), encoding="utf-8"
    )
    altered = replace(original, madspin_card=str(tmp_path / "TTBar.dat"))
    assert sorted(str(d) for d in compare_process(altered)) == [
        f"missing madspin_card.decay: {hadronic.removeprefix('decay ')}",
        f"unexpected madspin_card.decay: {leptonic.removeprefix('decay ')}",
    ]


def test_a_madspin_card_that_only_one_side_has_is_reported(
    specs: Mapping[str, ProcessSpec],
) -> None:
    without_card = replace(specs["TTBar"], madspin_card=None)
    assert [str(d) for d in compare_process(without_card)] == [
        "missing card: madspin_card"
    ]
    switched_off = replace(specs["TTBar"], enable_madspin=False)
    assert [str(d) for d in compare_process(switched_off)] == [
        "missing card: madspin_card"
    ]
    with_card = replace(specs["HToBB"], madspin_card=specs["TTBar"].madspin_card)
    assert [str(d) for d in compare_process(with_card)] == [
        "unexpected card: madspin_card"
    ]
