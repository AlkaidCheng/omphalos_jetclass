from collections.abc import Mapping
from dataclasses import replace
from itertools import product
from pathlib import Path

import pytest

from omphjc.processes import ProcessSpec
from omphjc.schema import Replace, Scalar
from omphjc.tasks import PythiaShower
from omphjc.tools.pythia.cmnd import (
    MADGRAPH_INTERFACE_PREFIXES,
    PYTHIA_SEED_LIMIT,
    PythiaCmnd,
    format_setting,
    matching_setting_names,
    read_flag,
)

DATA = Path(__file__).parents[2] / "data" / "pythia"
LHE = Path("events.lhe")

# Settings this package writes differently from MadGraph's interface on purpose.
RUN_CONTROL = {
    "main:numberofevents",  # MadGraph's -1 (whole file); DelphesPythia8 needs a count
    "main:subrun",  # subrun bookkeeping of MadGraph's own driver
    "beams:lhef",  # the input file name
    "random:setseed",  # the seed policy is the job's
    "random:seed",
}


def madgraph_card(name: str) -> PythiaCmnd:
    return PythiaCmnd.read(DATA / f"{name}_mg311_effective.cmd")


def _replace_settings(spec: ProcessSpec, settings: Mapping[str, Scalar]) -> ProcessSpec:
    return replace(spec, pythia=replace(spec.pythia, settings=settings))


@pytest.mark.parametrize(
    ("name", "unused"),
    # MadGraph writes etaJetMax for every process. Pythia uses it only for matching.
    [("HToBB", {"jetmatching:etajetmax"}), ("ZJetsToNuNu", set())],
)
def test_settings_equal_madgraph_effective_card(
    name: str, unused: set[str], specs: Mapping[str, ProcessSpec]
) -> None:
    cmnd = PythiaShower.preview(specs[name], lhe_path=LHE, n_events=1000, seed=None)
    ignore = RUN_CONTROL | MADGRAPH_INTERFACE_PREFIXES
    differences = cmnd.differences(madgraph_card(name), ignore=ignore)
    assert {difference.item.lower() for difference in differences} == unused


def test_only_run_control_and_interface_keys_differ_from_madgraph(
    specs: Mapping[str, ProcessSpec],
) -> None:
    cmnd = PythiaShower.preview(
        specs["ZJetsToNuNu"], lhe_path=LHE, n_events=1000, seed=None
    )
    differences = cmnd.differences(madgraph_card("ZJetsToNuNu"))
    assert {difference.item.lower() for difference in differences} == RUN_CONTROL | {
        "hepmcoutput:file",
        "hepmcoutput:scaling",
        "syscalc:fullcutvariation",
        "syscalc:qweed",
        "lhefinputs:nsubruns",
    }


def test_matched_process_gets_the_mlm_block(specs: Mapping[str, ProcessSpec]) -> None:
    for spec in specs.values():
        settings = PythiaShower.preview(
            spec, lhe_path=LHE, n_events=10, seed=None
        ).settings
        assert ("JetMatching:merge" in settings) == spec.madgraph.mlm_matched, spec.name
        assert settings["JetMatching:setMad"] == "off"
        assert settings["Check:epTolErr"] == "0.01"


def test_matching_values_follow_madgraph_rules(
    specs: Mapping[str, ProcessSpec],
) -> None:
    qcd = specs["ZJetsToNuNu"]
    settings = PythiaShower.preview(qcd, lhe_path=LHE, n_events=10, seed=None).settings
    assert settings["JetMatching:qCut"] == "45"
    assert settings["JetMatching:nJetMax"] == "2"
    assert settings["JetMatching:nQmatch"] == "5"
    assert settings["JetMatching:etaJetMax"] == "1000"
    assert settings["Beams:setProductionScalesFromLHEF"] == "on"


@pytest.mark.parametrize(
    ("key", "value"),
    [("maxjetflavor", float("inf")), ("xqcut", 1.7e308), ("xqcut", 10**400)],
    ids=["infinite-flavour", "scale-overflow", "integer-overflow"],
)
def test_non_finite_matching_values_are_refused(
    specs: Mapping[str, ProcessSpec], key: str, value: float
) -> None:
    spec = specs["ZJetsToNuNu"]
    card = {**spec.madgraph.run_card, key: value}
    spec = replace(spec, madgraph=replace(spec.madgraph, run_card=card))
    with pytest.raises(ValueError, match=f"{key}.*finite"):
        PythiaShower.preview(spec, lhe_path=LHE, n_events=10, seed=None)


def test_a_shower_ignores_invalid_run_card_values_it_does_not_use(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["ZJetsToNuNu"]
    card = {**spec.madgraph.run_card, "ptj": []}
    spec = replace(spec, madgraph=replace(spec.madgraph, run_card=card))
    cmnd = PythiaShower.preview(spec, lhe_path=LHE, n_events=10, seed=None)
    assert cmnd.settings["JetMatching:qCut"] == "45"


def test_unmatched_events_have_no_matching_settings(
    specs: Mapping[str, ProcessSpec],
) -> None:
    for spec in specs.values():
        if not spec.madgraph.mlm_matched:
            card = PythiaShower.preview(spec, lhe_path=LHE, n_events=10, seed=None)
            assert matching_setting_names(card.settings) == [], spec.name


@pytest.mark.parametrize("make", [dict, Replace])
@pytest.mark.parametrize(
    ("given", "named"),
    [
        ({"JetMatching:coneRadius": 0.8}, "use JetMatching:coneRadius."),
        ({"jetmatching:CONERADIUS": 0.8}, "use jetmatching:CONERADIUS."),
        (
            {"JetMatching:merge": False, "JetMatching:coneRadius": 0.8},
            "use JetMatching:coneRadius.",
        ),
        (
            {"JetMatching:qCut": 45, "JetMatching:merge": True},
            "use JetMatching:merge, JetMatching:qCut.",
        ),
        ({"JetMatching:doVeto": False}, "use JetMatching:doVeto."),
    ],
    ids=["cone", "any-case", "merge-off", "merge-on", "jet-veto"],
)
def test_events_without_matching_refuse_every_matching_setting(
    specs: Mapping[str, ProcessSpec], make: type, given: dict[str, Scalar], named: str
) -> None:
    with pytest.raises(
        ValueError, match=r"^`processes\.HToBB\.madgraph\.run_card` did not request"
    ) as error:
        PythiaShower.preview(
            specs["HToBB"], settings=make(given), lhe_path=LHE, n_events=10, seed=3
        )
    assert named in str(error.value)
    assert "`common` or in the process's entry" in str(error.value)
    is_on = given.get("JetMatching:merge", False)
    assert ("--set JetMatching:merge=off" in str(error.value)) is is_on


def test_a_matching_setting_of_the_catalogue_is_checked_like_a_given_one(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["HToBB"]
    changed = _replace_settings(
        spec, {**spec.pythia.settings, "JetMatching:etaJetMax": 1000.0}
    )
    with pytest.raises(ValueError, match="cannot use JetMatching:etaJetMax"):
        PythiaShower.preview(changed, lhe_path=LHE, n_events=10, seed=3)


def test_a_process_is_accepted_although_its_jets_cannot_be_counted(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["ZJetsToNuNu"]
    assert spec.madgraph is not None
    process = replace(spec.madgraph.process, generate=["p p > ve ve~ J"])
    changed = replace(spec, madgraph=replace(spec.madgraph, process=process))
    with pytest.raises(ValueError, match="Cannot derive JetMatching:nJetMax"):
        PythiaShower.preview(changed, lhe_path=LHE, n_events=10, seed=3)
    PythiaShower.validate_process(changed)


@pytest.mark.parametrize(
    "given",
    [
        {"JetMatching:merge": False},
        {"jetmatching:MERGE": "off"},
        Replace({"JetMatching:merge": False}),
        {"JetMatching:merge": False, "JetMatching:coneRadius": 0.8},
    ],
    ids=["update", "any-case", "replacement", "with-cone"],
)
def test_matched_events_need_the_matching_on(
    specs: Mapping[str, ProcessSpec], given: Mapping[str, Scalar]
) -> None:
    spec = specs["ZJetsToNuNu"]
    message = (
        r"^`processes\.ZJetsToNuNu\.madgraph\.run_card` requested MLM matching"
        r".*--set JetMatching:merge=on"
    )
    with pytest.raises(ValueError, match=message):
        PythiaShower.preview(spec, settings=given, lhe_path=LHE, n_events=10, seed=3)
    defaults = {**spec.pythia.matching_defaults, "JetMatching:merge": False}
    changed = replace(spec, pythia=replace(spec.pythia, matching_defaults=defaults))
    with pytest.raises(ValueError, match=message):
        PythiaShower.preview(changed, lhe_path=LHE, n_events=10, seed=3)


def test_a_sample_from_elsewhere_checks_only_that_the_matching_is_on(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = replace(specs["HToBB"], madgraph=None)
    run = {"lhe_path": LHE, "n_events": 10, "seed": 3}
    cone = {"JetMatching:coneRadius": 0.8}
    for given in (cone, {**cone, "JetMatching:merge": False}):
        with pytest.raises(
            ValueError, match="^Pythia ignores JetMatching:coneRadius while"
        ):
            PythiaShower.preview(spec, settings=given, **run)
    for given in (
        {},
        {"JetMatching:merge": False},
        {**cone, "JetMatching:merge": "on"},
    ):
        card = PythiaShower.preview(spec, settings=given, **run)
        assert given.keys() <= card.settings.keys()


@pytest.mark.parametrize(
    ("name", "settings"),
    [
        *product(["HToBB", "ZJetsToNuNu"], [None, {"Tune:pp": 5}]),
        ("HToBB", Replace({"JetMatching:merge": False})),
        ("ZJetsToNuNu", Replace({"JetMatching:merge": True})),
    ],
)
def test_the_run_card_of_the_events_never_replaces_the_matching_settings(
    specs: Mapping[str, ProcessSpec], name: str, settings: Mapping[str, Scalar] | None
) -> None:
    card = PythiaShower.preview(
        specs[name], settings=settings, lhe_path=LHE, n_events=10, seed=3
    )
    assert card.settings["JetMatching:setMad"] == "off"


@pytest.mark.parametrize("name", ["JetMatching:setMad", "jetmatching:setmad"])
@pytest.mark.parametrize(
    ("value", "text"), [(False, "off"), ("off", "off"), ("no", "no"), (0, "0")]
)
def test_settings_may_state_that_set_mad_is_off(
    specs: Mapping[str, ProcessSpec], name: str, value: Scalar, text: str
) -> None:
    card = PythiaShower.preview(
        specs["HToBB"],
        settings=Replace({name: value}),
        lhe_path=LHE,
        n_events=10,
        seed=3,
    )
    written = {
        key: value
        for key, value in card.settings.items()
        if key.lower() == "jetmatching:setmad"
    }
    assert written == {name: text}


@pytest.mark.parametrize("value", [True, "on", "Yes", "ok", 1])
def test_settings_cannot_turn_set_mad_on(
    specs: Mapping[str, ProcessSpec], value: Scalar
) -> None:
    changes = {"JetMatching:setMad": value}
    with pytest.raises(
        ValueError, match=r"^`settings` cannot turn 'JetMatching:setMad' on\."
    ):
        PythiaShower.preview(
            specs["HToBB"], settings=changes, lhe_path=LHE, n_events=10, seed=3
        )
    spec = _replace_settings(specs["HToBB"], changes)
    with pytest.raises(
        ValueError, match=r"^`processes\.HToBB\.pythia\.settings` cannot turn"
    ):
        PythiaShower.preview(spec, lhe_path=LHE, n_events=10, seed=3)


def test_shared_settings_come_from_the_catalogue_and_user_values_win(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["HToBB"]
    assert spec.pythia.settings == {
        "Beams:frameType": 4,
        "Check:epTolErr": 0.01,
        "JetMatching:setMad": False,
    }
    assert spec.pythia.matching_defaults["JetMatching:scheme"] == 1
    settings = PythiaShower.preview(
        spec,
        lhe_path=LHE,
        n_events=10,
        seed=None,
        settings={"Check:epTolErr": 0.1, "Main:timesAllowErrors": 100},
    ).settings
    assert settings["Check:epTolErr"] == "0.1"
    assert settings["Main:timesAllowErrors"] == "100"
    assert settings["Beams:frameType"] == "4"


def test_empty_settings_keep_defaults_unless_replaced(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["HToBB"]
    default = PythiaShower.preview(spec, lhe_path=LHE, n_events=10, seed=3)
    updated = PythiaShower.preview(spec, settings={}, lhe_path=LHE, n_events=10, seed=3)
    cleared = PythiaShower.preview(
        spec, settings=Replace({}), lhe_path=LHE, n_events=10, seed=3
    )
    assert updated.settings == default.settings
    assert "Beams:frameType" in updated.settings
    assert "Beams:frameType" not in cleared.settings
    assert cleared.settings["Random:seed"] == "3"


def test_replacing_settings_skips_invalid_defaults_but_checks_the_replacement(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = _replace_settings(specs["HToBB"], {"Random:seed": 42})
    card = PythiaShower.preview(
        spec, settings=Replace({"Tune:pp": 5}), lhe_path=LHE, n_events=10, seed=3
    )
    assert card.settings["Tune:pp"] == "5"
    assert card.settings["Random:seed"] == "3"
    with pytest.raises(ValueError, match="settings.*cannot set 'Main:subrun'"):
        PythiaShower.preview(
            spec,
            settings=Replace({"Main:subrun": 1}),
            lhe_path=LHE,
            n_events=10,
            seed=3,
        )


def test_replacing_settings_keeps_derived_matching_values(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["ZJetsToNuNu"]
    card = PythiaShower.preview(
        spec,
        settings=Replace({"JetMatching:scheme": 0}),
        lhe_path=LHE,
        n_events=10,
        seed=3,
    )
    assert card.settings["JetMatching:qCut"] == "45"
    assert card.settings["JetMatching:merge"] == "on"
    assert card.settings["JetMatching:scheme"] == "0"
    assert "Beams:frameType" not in card.settings


def test_resolved_settings_do_not_pick_up_new_defaults(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["HToBB"]
    saved = Replace({**spec.pythia.settings, "Tune:pp": 5})
    changed = _replace_settings(
        spec, {**spec.pythia.settings, "PartonLevel:MPI": False}
    )
    card = PythiaShower.preview(
        changed, settings=saved, lhe_path=LHE, n_events=10, seed=3
    )
    assert card.settings["Tune:pp"] == "5"
    assert "PartonLevel:MPI" not in card.settings


def test_preview_estimates_compact_jet_counts(specs: Mapping[str, ProcessSpec]) -> None:
    spec = specs["ZJetsToNuNu"]
    process = replace(spec.madgraph.process, generate=("p p > z 2j",))
    preview = replace(spec, madgraph=replace(spec.madgraph, process=process))
    card = PythiaShower.preview(preview, lhe_path=LHE, n_events=10, seed=None)
    assert card.settings["JetMatching:nJetMax"] == "2"


@pytest.mark.parametrize("jets", ["J", "2J", "10j"])
def test_preview_needs_a_count_only_for_automatic_matching(
    specs: Mapping[str, ProcessSpec], jets: str
) -> None:
    spec = specs["ZJetsToNuNu"]
    process = replace(spec.madgraph.process, generate=(f"p p > z {jets}",))
    preview = replace(spec, madgraph=replace(spec.madgraph, process=process))
    with pytest.raises(ValueError, match="JetMatching:nJetMax"):
        PythiaShower.preview(preview, lhe_path=LHE, n_events=10, seed=None)
    card = PythiaShower.preview(
        preview,
        lhe_path=LHE,
        n_events=10,
        seed=None,
        settings={"jetmatching:njetmax": 0},
    )
    assert card.settings["jetmatching:njetmax"] == "0"

    plain = specs["HToBB"]
    unmatched = replace(plain, madgraph=replace(plain.madgraph, process=process))
    card = PythiaShower.preview(unmatched, lhe_path=LHE, n_events=10, seed=None)
    assert "JetMatching:nJetMax" not in card.settings


@pytest.mark.parametrize("mapping", [dict, Replace])
def test_a_command_refuses_two_spellings_of_one_setting(
    specs: Mapping[str, ProcessSpec], mapping: type
) -> None:
    with pytest.raises(
        ValueError, match="^`settings` must use one spelling.*'Tune:pp' and 'tune:PP'$"
    ):
        PythiaShower.preview(
            specs["HToBB"],
            settings=mapping({"Tune:pp": 5, "tune:PP": 14}),
            lhe_path=LHE,
            n_events=10,
            seed=3,
        )


def test_settings_are_written_as_pythia_reads_them() -> None:
    assert [format_setting(v) for v in (True, False, 4, 1000.0, 0.01, "x")] == [
        "on",
        "off",
        "4",
        "1000",
        "0.01",
        "x",
    ]


def test_seed_policy(specs: Mapping[str, ProcessSpec]) -> None:
    spec = specs["HToBB"]
    unseeded = PythiaShower.preview(spec, lhe_path=LHE, n_events=10, seed=None).settings
    assert (unseeded["Random:setSeed"], unseeded["Random:seed"]) == ("on", "0")
    seeded = PythiaShower.preview(
        spec, lhe_path=LHE, n_events=10, seed=10000007
    ).settings
    assert seeded["Random:seed"] == "10000007"
    for bad in (0, -1, PYTHIA_SEED_LIMIT + 1):
        with pytest.raises(ValueError, match="seed"):
            PythiaShower.preview(spec, lhe_path=LHE, n_events=10, seed=bad)
    with pytest.raises(ValueError, match="n_events"):
        PythiaShower.preview(spec, lhe_path=LHE, n_events=0, seed=None)


def test_no_setting_belongs_to_madgraph_interface(
    specs: Mapping[str, ProcessSpec],
) -> None:
    for spec in specs.values():
        for key in PythiaShower.preview(
            spec, lhe_path=LHE, n_events=10, seed=1
        ).settings:
            assert not key.lower().startswith(tuple(MADGRAPH_INTERFACE_PREFIXES)), key


def test_formatted_file_reads_back_identically(
    specs: Mapping[str, ProcessSpec],
) -> None:
    for spec in specs.values():
        cmnd = PythiaShower.preview(spec, lhe_path=LHE, n_events=500, seed=3)
        text = cmnd.to_text(title=spec.name)
        assert text.startswith("! Pythia 8 settings for DelphesPythia8")
        assert PythiaCmnd.from_text(text) == cmnd


def test_parse_follows_pythia_reading_rules() -> None:
    text = (
        "! comment\n"
        "  # another comment\n"
        "Beams:frameType = 4\n"
        "beams:frametype = 5  ! last occurrence wins, case-insensitively\n"
        "JetMatching:qCut=4.5000000000e+01\n"
        "Merging:TMS\n"
        "\n"
    )
    assert PythiaCmnd.from_text(text).settings == {
        "beams:frametype": "5",
        "JetMatching:qCut": "4.5000000000e+01",
    }


def test_compare_reads_values_like_pythia() -> None:
    reference = PythiaCmnd(
        {"JetMatching:merge": "on", "JetMatching:qCut": "4.5000000000e+01"}
    )
    same = PythiaCmnd({"jetmatching:MERGE": "true", "JetMatching:qCut": "45"})
    assert same.differences(reference) == []
    assert same.content_record() == reference.content_record()
    differences = PythiaCmnd({"JetMatching:merge": "off"}).differences(reference)
    assert [str(d) for d in differences] == [
        "JetMatching:merge: expected on, got off",
        "missing JetMatching:qCut: 4.5000000000e+01",
    ]
    seeded = PythiaCmnd({**reference.settings, "Random:seed": "1"})
    assert [str(d) for d in seeded.differences(reference)] == [
        "unexpected Random:seed: 1"
    ]
    assert seeded.differences(reference, ignore={"random:"}) == []


def test_the_content_record_holds_the_values_pythia_reads() -> None:
    cmnd = PythiaCmnd.from_text("JetMatching:merge = on\nJetMatching:qCut = 45\n")
    assert cmnd.content_record() == {
        "jetmatching:merge": True,
        "jetmatching:qcut": 45.0,
    }
    assert cmnd.fingerprint().startswith("pythia_cmnd-v1:")


def test_every_setting_is_known_to_pythia(specs: Mapping[str, ProcessSpec]) -> None:
    pythia8 = pytest.importorskip("pythia8")
    pythia = pythia8.Pythia("", False)
    for spec in specs.values():
        settings = PythiaShower.preview(
            spec, lhe_path=LHE, n_events=10, seed=1
        ).settings
        for key, value in settings.items():
            assert pythia.readString(f"{key} = {value}"), (spec.name, key, value)


def test_catalogue_settings_override_the_derived_matching_values(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["ZJetsToNuNu"]
    tuned = _replace_settings(
        spec,
        {
            **spec.pythia.settings,
            "JetMatching:qCut": 60.0,
            "jetmatching:coneradius": 0.4,
        },
    )
    settings = PythiaShower.preview(tuned, lhe_path=LHE, n_events=10, seed=1).settings
    assert settings["JetMatching:qCut"] == "60"
    assert settings["jetmatching:coneradius"] == "0.4"
    assert "JetMatching:coneRadius" not in settings
    run = PythiaShower.preview(
        tuned,
        lhe_path=LHE,
        n_events=10,
        seed=1,
        settings={"JetMatching:qCut": 70},
    ).settings
    assert run["JetMatching:qCut"] == "70"
    with pytest.raises(ValueError, match="'JetMatching:qCut' and 'jetmatching:qcut'$"):
        PythiaShower.preview(
            tuned,
            lhe_path=LHE,
            n_events=10,
            seed=1,
            settings={"jetmatching:qcut": 70},
        )


def test_the_catalogue_cannot_set_run_controls(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["HToBB"]
    tuned = _replace_settings(spec, {**spec.pythia.settings, "Main:numberOfEvents": 5})
    with pytest.raises(
        ValueError, match=r"processes\.HToBB\.pythia\.settings.*Main:numberOfEvents"
    ):
        PythiaShower.preview(tuned, lhe_path=LHE, n_events=10, seed=None)


def test_explicit_matching_values_do_not_require_unused_run_card_keys(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["ZJetsToNuNu"]
    spec = replace(spec, madgraph=replace(spec.madgraph, run_card={"ickkw": 1}))
    settings = {"jetmatching:QCUT": 55, "JetMatching:nQmatch": 4}
    card = PythiaShower.preview(
        spec, settings=settings, lhe_path=LHE, n_events=10, seed=3
    )
    assert card.settings["jetmatching:QCUT"] == "55"
    assert card.settings["JetMatching:nQmatch"] == "4"
    assert card.settings["JetMatching:nJetMax"] == "2"


def test_a_shower_command_cannot_hide_another_setting_in_the_input_path(
    specs: Mapping[str, ProcessSpec],
) -> None:
    with pytest.raises(ValueError, match="Beams:LHEF.*one line"):
        PythiaShower.preview(
            specs["HToBB"],
            settings={},
            lhe_path=Path("events.lhe\nJetMatching:merge = off"),
            n_events=4,
            seed=2,
        )


def test_the_command_file_keeps_run_controls_separate_from_settings(
    specs: Mapping[str, ProcessSpec],
) -> None:
    with pytest.raises(ValueError, match="cannot set 'RANDOM:seed'"):
        PythiaShower.preview(
            specs["HToBB"],
            settings={"RANDOM:seed": 1},
            lhe_path=LHE,
            n_events=10,
            seed=3,
        )
    cmnd = PythiaShower.preview(
        specs["HToBB"],
        settings=Replace({"Tune:pp": 5}),
        lhe_path=LHE,
        n_events=10,
        seed=3,
    )
    assert cmnd.settings == {
        "Tune:pp": "5",
        "Main:numberOfEvents": "10",
        "JetMatching:setMad": "off",
        "Beams:LHEF": str(LHE),
        "Random:setSeed": "on",
        "Random:seed": "3",
    }


@pytest.mark.parametrize("name", ["Random::seed", "JetMatching::merge"])
def test_ambiguous_names_are_refused_before_merging(
    specs: Mapping[str, ProcessSpec], name: str
) -> None:
    spec = _replace_settings(specs["HToBB"], {name: 3})
    with pytest.raises(
        ValueError, match=rf"processes\.HToBB\.pythia\.settings.*{name}"
    ):
        PythiaShower.preview(
            spec, settings={name: 5}, lhe_path=LHE, n_events=10, seed=3
        )


@pytest.mark.parametrize("value", ["   ", "14\nRandom:seed = 3"])
def test_preview_checks_the_selected_value_of_a_setting(
    specs: Mapping[str, ProcessSpec], value: str
) -> None:
    spec = _replace_settings(specs["HToBB"], {"Tune:pp": value})
    with pytest.raises(
        ValueError, match=r"processes\.HToBB\.pythia\.settings.*Tune:pp"
    ):
        PythiaShower.preview(spec, lhe_path=LHE, n_events=1, seed=3)
    card = PythiaShower.preview(
        spec, settings={"Tune:pp": 5}, lhe_path=LHE, n_events=1, seed=3
    )
    assert card.settings["Tune:pp"] == "5"


@pytest.mark.parametrize("mapping", [dict, Replace])
def test_preview_rejects_a_nested_setting_before_writing_the_card(
    specs: Mapping[str, ProcessSpec], mapping: type[dict]
) -> None:
    settings = mapping({"Tune:pp": {"value": 5}})
    with pytest.raises(ValueError, match=r'`settings\."Tune:pp"` must be'):
        PythiaShower.preview(
            specs["HToBB"], settings=settings, lhe_path=LHE, n_events=10, seed=1
        )


def test_veto_and_card_reader_agree_on_the_first_value(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["ZJetsToNuNu"]
    settings = {"JetMatching:merge": "on=off"}
    card = PythiaShower.preview(
        spec, settings=settings, lhe_path=LHE, n_events=10, seed=1
    )
    assert read_flag(settings, "JetMatching:merge") is True
    parsed = PythiaCmnd.from_text(card.to_text(title=spec.name))
    assert parsed.settings["JetMatching:merge"] == "on"


@pytest.mark.parametrize(
    ("value", "enabled"),
    [
        (True, True),
        (False, False),
        (1.0, True),
        ("1.0", False),
        ("YES=off", True),
        ("Ok ! comment", True),
        ("unexpected", False),
    ],
)
def test_read_flag_uses_the_value_written_to_the_card(
    value: Scalar, enabled: bool
) -> None:
    settings = {"PartonLevel:MPI": value}
    assert read_flag(settings, "partonlevel:mpi") is enabled
    assert read_flag(settings, "PartonLevel:ISR") is None
    card = PythiaCmnd.from_settings(settings, lhe_path=LHE, n_events=1, seed=1)
    parsed = PythiaCmnd.from_text(card.to_text(title="shower"))
    assert read_flag(parsed.settings, "PartonLevel:MPI") is enabled


def test_read_flag_accepts_repeated_colons_in_an_external_card() -> None:
    card = PythiaCmnd.from_text("partonlevel::mpi = off")
    assert read_flag(card.settings, "PartonLevel:MPI") is False


def test_read_flag_refuses_ambiguous_names() -> None:
    with pytest.raises(ValueError, match="PartonLevel:MPI.*partonlevel:mpi"):
        read_flag(
            {"PartonLevel:MPI": True, "partonlevel:mpi": False}, "PartonLevel:MPI"
        )


@pytest.mark.parametrize("value", [" =", "on\noff"])
def test_read_flag_requires_one_value_on_one_line(value: str) -> None:
    with pytest.raises(ValueError, match="PartonLevel:MPI.*one line"):
        read_flag({"PartonLevel:MPI": value}, "PartonLevel:MPI")
