from pathlib import Path

from settings_card import SettingsCard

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
