import re
from pathlib import Path
from types import MappingProxyType

import pytest

from omphjc.exceptions import UnreadableFileError
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.run_card import (
    CardValue,
    RunCard,
    format_value,
    is_written_as,
    parse_value,
    values_equal,
)

BANNER = Path(__file__).parents[2] / "data" / "madgraph" / "TTBar_banner.txt"

RUN_CARD_SNIPPET = """
#*********************************************************************
  tag_1     = run_tag ! name of the run
  10000     = nevents ! Number of unweighted events requested
  6500.0    = ebeam1  ! beam 1 total energy in GeV
  nn23lo1   = pdlabel ! PDF set
  230000    = lhaid   ! if pdlabel=lhapdf, this is the lhapdf number
  False     = use_syst ! Enable systematics studies
  {'6': 450.0} = pt_min_pdg ! pt cut for other particles (use pdg code)
  {}        = eta_min_pdg
  0.01      = drll # hidden_parameter
"""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("True", True),
        ("False", False),
        ("450", 450),
        ("-1", -1),
        ("450.0", 450.0),
        ("4.5D+2", 450.0),
        ("nn23lo1", "nn23lo1"),
        ("{25: 450.0}", {25: 450.0}),
        ("{'6': 2.5}", {6: 2.5}),
        ("{}", {}),
    ],
)
def test_parse_value(text: str, expected: CardValue) -> None:
    assert parse_value(text) == expected
    assert type(parse_value(text)) is type(expected)


@pytest.mark.parametrize("text", ["{25: }", "{25: []}", "{25: 'tight'}", "{[]: 1}"])
def test_parse_value_rejects_malformed_mapping(text: str) -> None:
    with pytest.raises(
        ValueError, match=f"^Malformed PDG mapping: {re.escape(repr(text))}$"
    ):
        parse_value(text)


def test_a_run_card_holds_its_settings_without_comments() -> None:
    settings = RunCard.from_text(RUN_CARD_SNIPPET).settings
    assert settings["nevents"] == 10000
    assert settings["ebeam1"] == 6500.0
    assert settings["pdlabel"] == "nn23lo1"
    assert settings["use_syst"] is False
    assert settings["pt_min_pdg"] == {6: 450.0}
    assert settings["eta_min_pdg"] == {}
    assert settings["drll"] == 0.01
    assert "run_tag" in settings


def test_a_value_with_an_equals_sign_belongs_to_the_name_after_the_last_one() -> None:
    card = RunCard.from_text(
        "  ['--mur=0.5,1,2', '--pdf=errorset'] = systematics_arguments ! a = b\n"
        "   = custom_fcts ! no value\n"
    )
    assert card.settings == {
        "systematics_arguments": "['--mur=0.5,1,2', '--pdf=errorset']",
        "custom_fcts": "",
    }


def test_the_set_commands_of_a_launch_script_change_the_card() -> None:
    card = RunCard(settings={"nevents": 10000, "ptj": 20.0})
    launched = card.with_set_commands(
        "launch TTBar\n\nset use_syst False\nset pt_min_pdg {6: 450.0}\n"
        "set nevents _NEVENTS_\nset nevents 5000  # the last value counts\n"
    )
    assert launched == RunCard(
        settings={
            "nevents": 5000,
            "ptj": 20.0,
            "use_syst": False,
            "pt_min_pdg": {6: 450.0},
        }
    )
    assert card.settings == {"nevents": 10000, "ptj": 20.0}


def test_layout_and_comments_do_not_change_the_fingerprint() -> None:
    card = RunCard.from_text("  42 = iseed ! random seed\n  20.0 = ptj\n")
    rewritten = RunCard.from_text("20.0=ptj # minimum jet pt\n\n42   =   iseed\n")
    assert rewritten.fingerprint() == card.fingerprint()
    assert card.fingerprint().startswith("run_card-v2:")
    assert rewritten.differences(card) == []


def test_run_card_differences_come_in_the_order_of_the_setting_names() -> None:
    reference = RunCard(settings={"ptl": 10.0, "misset": 450.0, "ebeam1": 6500})
    card = RunCard(settings={"xqcut": 30.0, "misset": 400.0, "ebeam1": 6500.0})
    assert [str(difference) for difference in card.differences(reference)] == [
        "misset: expected 450.0, got 400.0",
        "missing ptl: 10.0",
        "unexpected xqcut: 30.0",
    ]


@pytest.mark.parametrize(
    ("requested", "written"),
    [
        (True, True),
        (1, True),
        ("T", True),
        (".false.", False),
        ("off", False),
        (20, 20.0),
        ("2d1", 20.0),
        ("mz", 91.188),
        ("lead", 82),
        ("NN23LO1", "nn23lo1"),
        ("'nn23lo1'", "nn23lo1"),
        ({6: 100, 25: 50}, {25: 50.0, 6: 100.0}),
        ("{25: 50, 6: 100}", {6: 100.0, 25: 50.0}),
        ("25: 50", {25: 50.0}),
        ("{default: False}", "{'default': False}"),
        ("21, 1, 2", "[21, 1, 2]"),
        ("--mur=0.5, --pdf=errorset", "['--mur=0.5', '--pdf=errorset']"),
    ],
)
def test_a_value_may_be_written_in_another_form(
    requested: CardValue, written: CardValue
) -> None:
    assert is_written_as(requested, written)


@pytest.mark.parametrize(
    ("requested", "written"),
    [
        (True, False),
        (0, True),
        (30.0, 0.0),
        ("30", 0.0),
        ("lhapdf", "nn23lo1"),
        ({25: 450.0}, {}),
        ({25: 450.0}, {25: 400.0}),
        ("21, 1, 2", "[21, 1]"),
    ],
)
def test_another_value_is_not_the_requested_one(
    requested: CardValue, written: CardValue
) -> None:
    assert not is_written_as(requested, written)


def test_a_card_is_compared_with_the_settings_of_a_request() -> None:
    card = RunCard(settings={"SDE_strategy": 1, "drjj": 0.0, "ptj": 20.0, "etaj": 5.0})
    request = {"ptjj": 20.0, "ptj": 20, "drjj": 0.4, "sde_strategy": 1, "scale": "auto"}
    assert [str(change) for change in card.differences_from_request(request)] == [
        "run_card.drjj: expected 0.4, got 0.0",
        "missing run_card.ptjj: 20.0",
    ]


def test_the_banner_of_a_run_holds_the_settings_it_was_given() -> None:
    card = Banner.read(BANNER).run_card
    request = {
        "ebeam1": 6500,
        "use_syst": "F",
        "pt_min_pdg": {6: 450},
        "nevents": 10000,
        "iseed": 42,
    }
    assert card.differences_from_request(request) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, "True"),
        (False, "False"),
        (450, "450"),
        (450.0, "450.0"),
        ("nn23lo1", "nn23lo1"),
        ({25: 450.0}, "{25: 450.0}"),
        ({6: 2.5, 5: 1.0}, "{5: 1.0, 6: 2.5}"),
        (MappingProxyType({6: 2.5, 5: 1.0}), "{5: 1.0, 6: 2.5}"),
    ],
)
def test_format_value_round_trips_through_parse_value(
    value: CardValue, expected: str
) -> None:
    assert format_value(value) == expected
    assert values_equal(parse_value(expected), value)


def test_values_equal_distinguishes_booleans_from_numbers() -> None:
    assert values_equal(450, 450.0)
    assert values_equal({25: 450.0}, {25: 450})
    assert not values_equal(True, 1)
    assert not values_equal(0, False)
    assert not values_equal("nn23lo1", "cteq6l1")


@pytest.mark.parametrize("directory_name", ["run_card.dat", "run_TTBar.mg5"])
def test_a_reference_is_read_only_from_regular_files(
    directory_name: str, tmp_path: Path
) -> None:
    (tmp_path / "run_card.dat").write_text(RUN_CARD_SNIPPET)
    (tmp_path / "run_TTBar.mg5").write_text("set ptj 20\n")
    path = tmp_path / directory_name
    path.unlink()
    path.mkdir()
    message = f"{path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        RunCard.reference(tmp_path)


def test_a_directory_without_a_run_card_has_no_reference(tmp_path: Path) -> None:
    assert RunCard.reference(tmp_path) is None
    assert RunCard.reference(tmp_path / "missing") is None
