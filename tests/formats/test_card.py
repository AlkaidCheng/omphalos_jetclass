import re
from pathlib import Path

import pytest
from settings_card import SettingsCard

from omphjc.exceptions import InvalidFileError
from omphjc.formats.card import Card
from omphjc.tools.delphes.card import DetectorCard, ParticlesCard
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.run_card import RunCard
from omphjc.tools.madgraph.slha_card import ParamCard
from omphjc.tools.pythia.cmnd import PythiaCmnd

TOOL_CARD_CLASSES = (
    ProcCard,
    RunCard,
    ParamCard,
    MadSpinCard,
    PythiaCmnd,
    ParticlesCard,
    DetectorCard,
)


def test_a_card_is_read_from_a_file_as_utf8_text(tmp_path: Path) -> None:
    path = tmp_path / "card.dat"
    path.write_text("label = caf\u00e9\n", encoding="utf-8")
    assert SettingsCard.read(path) == SettingsCard(settings={"label": "caf\u00e9"})


def test_each_card_of_a_tool_has_its_own_name_and_file_name() -> None:
    card_names = [card_class.card_name for card_class in TOOL_CARD_CLASSES]
    file_names = [card_class.file_name for card_class in TOOL_CARD_CLASSES]
    assert len(set(card_names)) == len(set(file_names)) == len(TOOL_CARD_CLASSES)
    for card_class in TOOL_CARD_CLASSES:
        assert card_class.description.endswith(".")


def test_each_card_of_a_tool_names_its_format_in_a_refusal() -> None:
    for card_class in TOOL_CARD_CLASSES:
        assert card_class.format_title != Card.format_title


def test_a_card_without_a_title_of_its_own_is_refused_as_a_card(
    tmp_path: Path,
) -> None:
    path = tmp_path / "card.dat"
    path.write_text("ptj = 20\nlabel\n")
    message = f'{path} is not a valid card: line 2: "label" is not a setting'
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        SettingsCard.read(path)


def test_a_card_inside_another_file_is_read_as_its_text() -> None:
    text = " 20 = ptj ! cut\n"
    card = RunCard.from_embedded_text(text)
    assert card.content_record() == RunCard.from_text(text).content_record()


@pytest.mark.parametrize(
    ("card_class", "text", "message"),
    [
        (
            RunCard,
            "{25: } = pt_min_pdg ! cut\n",
            "invalid run card: Malformed PDG mapping: '{25: }'",
        ),
        (SettingsCard, "label\n", 'invalid card: line 1: "label" is not a setting'),
    ],
    ids=["run-card", "card"],
)
def test_a_card_inside_another_file_is_named_in_a_refusal(
    card_class: type[Card], text: str, message: str
) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        card_class.from_embedded_text(text)


@pytest.mark.parametrize(
    ("card_class", "text", "problem"),
    [
        (
            RunCard,
            "  {25: } = pt_min_pdg ! cut\n",
            "is not a valid run card: Malformed PDG mapping: '{25: }'",
        ),
        (
            RunCard,
            "  {25: []} = pt_min_pdg ! cut\n",
            "is not a valid run card: Malformed PDG mapping: '{25: []}'",
        ),
        (
            ParamCard,
            "block mass\n  25 {1:\n",
            "is not a valid SLHA card: Malformed PDG mapping: '{1:'",
        ),
        (
            MadSpinCard,
            "define wpm =\n",
            'is not a valid MadSpin card: MadGraph cannot read "define wpm =": it '
            'needs a member after "="',
        ),
        (
            DetectorCard,
            "module FastJetFinder Broken {\n  set ParameterR\n",
            "is not a valid Delphes card: missing close-brace",
        ),
        (
            DetectorCard,
            'set ExecutionPath "{"\n',
            'is not a valid Delphes card: cannot read "ExecutionPath" as a Tcl list: '
            "unmatched open brace in list",
        ),
    ],
    ids=[
        "run-card",
        "run-card-cut",
        "param-card",
        "madspin-card",
        "detector-card",
        "detector-card-list",
    ],
)
def test_a_card_that_its_parser_refuses_is_invalid(
    card_class: type[Card], text: str, problem: str, tmp_path: Path
) -> None:
    path = tmp_path / card_class.file_name
    path.write_text(text)
    with pytest.raises(InvalidFileError, match=f"^{re.escape(f'{path} {problem}')}$"):
        card_class.read(path)
