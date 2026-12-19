from collections.abc import Mapping

import pytest

from omphjc.config_paths import config_dir
from omphjc.processes import ProcessSpec
from omphjc.tools.madgraph.madspin_card import MadSpinCard

REFERENCES_DIR = config_dir() / "references" / "jetclass"


def test_ttbar_card_decays_both_tops_hadronically(
    specs: Mapping[str, ProcessSpec],
) -> None:
    card = MadSpinCard.read(specs["TTBar"].resolved_path("madgraph.madspin_card"))
    assert card.options == {"max_weight_ps_point": 400}
    assert "t > w+ b, w+ > j j" in card.decays
    assert "t~ > w- b~, w- > j j" in card.decays


def test_layout_and_comments_do_not_change_the_configuration(
    specs: Mapping[str, ProcessSpec],
) -> None:
    text = specs["TTBarLep"].resolved_path("madgraph.madspin_card").read_text()
    reformatted = "\n".join(
        f"{line.strip()}   # note" if line.strip().startswith("decay") else line
        for line in text.splitlines()
    ).replace("decay t > w+ b, w+ > l+ vl", "decay   t  >  w+ b,  w+ > l+  vl")
    reference = MadSpinCard.from_text(text)
    rewritten = MadSpinCard.from_text(reformatted)
    assert rewritten.differences(reference) == []
    assert rewritten.fingerprint() == reference.fingerprint()
    assert reference.fingerprint().startswith("madspin_card-v2:")


def test_the_content_record_holds_each_setting_and_the_sorted_decay_chains() -> None:
    card = MadSpinCard.from_text(
        "set max_weight_ps_point 400\nimport model sm-no_b_mass\n"
        "define q = u d\ndecay w+ > q q\ndecay t > w+ b, w+ > q q\n"
    )
    assert card.content_record() == {
        "options": {"max_weight_ps_point": 400},
        "multiparticles": {"q": ["u", "d"]},
        "model": "sm-no_b_mass",
        "decays": ["t > w+ b, w+ > q q", "w+ > q q"],
    }


def test_changed_decay_and_option_are_reported() -> None:
    reference = MadSpinCard.from_text(
        "set max_weight_ps_point 400\ndecay t > w+ b, w+ > j j\nlaunch\n"
    )
    altered = MadSpinCard.from_text(
        "set max_weight_ps_point 100\ndecay t > w+ b, w+ > l+ vl\nlaunch\n"
    )
    items = [str(d) for d in altered.differences(reference)]
    assert items == [
        "option max_weight_ps_point: expected 400, got 100",
        "missing decay: t > w+ b, w+ > j j",
        "unexpected decay: t > w+ b, w+ > l+ vl",
    ]


def test_the_card_of_a_process_is_the_card_its_entry_names(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["TTBar"]
    card = MadSpinCard.from_config(spec.madgraph, base_dir=spec.base_dir)
    assert card == MadSpinCard.read(spec.resolved_path("madgraph.madspin_card"))


def test_a_process_without_madspin_has_no_card(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["HToBB"]
    assert MadSpinCard.from_config(spec.madgraph, base_dir=spec.base_dir) is None


def test_the_official_card_is_read_from_the_reference_directory() -> None:
    card = MadSpinCard.reference(REFERENCES_DIR / "TTBar")
    assert card is not None
    assert "t > w+ b, w+ > j j" in card.decays


def test_a_reference_directory_without_a_madspin_card_has_no_card() -> None:
    assert MadSpinCard.reference(REFERENCES_DIR / "HToBB") is None


def test_a_multiparticle_is_compared_by_its_members() -> None:
    reference = MadSpinCard.from_text("define q = u d\ndefine qb = q b\n")
    respelled = MadSpinCard.from_text("define QB=u d b  # quarks\ndefine q u d\n")
    assert respelled.differences(reference) == []
    assert respelled.fingerprint() == reference.fingerprint()


def test_a_changed_multiparticle_changes_the_card() -> None:
    reference = MadSpinCard.from_text("define q = u d\ndecay w+ > q q\n")
    altered = MadSpinCard.from_text("define q = u d s\ndecay w+ > q q\n")
    assert [str(d) for d in altered.differences(reference)] == [
        "define q: expected u d, got u d s"
    ]
    assert altered.fingerprint() != reference.fingerprint()


def test_the_last_imported_model_is_the_model_of_the_decays() -> None:
    card = MadSpinCard.from_text(
        "import model sm\nimport model  sm-no_b_mass  param_card.dat\n"
    )
    assert card.model == "sm-no_b_mass param_card.dat"
    without_model = MadSpinCard.from_text("import events.lhe\n")
    assert without_model.model is None
    assert [str(d) for d in card.differences(without_model)] == [
        "unexpected import model: sm-no_b_mass param_card.dat"
    ]


def test_a_definition_that_madgraph_refuses_is_an_error() -> None:
    with pytest.raises(ValueError, match='MadGraph cannot read "define q"'):
        MadSpinCard.from_text("define q\n")
