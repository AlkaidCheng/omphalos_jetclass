"""Translate a matched MadGraph sample without a job or catalogue."""

import pytest

from omphjc.adapters.madgraph_pythia import derive_mlm_settings


def test_derive_all_three_settings_from_the_generation() -> None:
    card = {"XQCUT": "3D1", "maxjetflavor": "5.0"}
    assert derive_mlm_settings(card, jet_count=2) == {
        "JetMatching:qCut": 45.0,
        "JetMatching:nJetMax": 2,
        "JetMatching:nQmatch": 5,
    }


def test_supplied_names_skip_unused_inputs_and_stay_out_of_the_result() -> None:
    supplied = ["jetmatching:QCUT", "JetMatching:njetmax"]
    card = {"xqcut": "unused", "MAXJETFLAVOR": 4}
    assert derive_mlm_settings(card, supplied=supplied) == {"JetMatching:nQmatch": 4}


def test_a_derived_scale_requires_an_unambiguous_cut() -> None:
    card = {"xqcut": 30, "XQCUT": 40, "maxjetflavor": 5}
    with pytest.raises(ValueError, match=r"`run_card`.*more than once.*xqcut, XQCUT"):
        derive_mlm_settings(card, jet_count=0)
    assert derive_mlm_settings(card, jet_count=0, supplied=["JetMatching:qCut"]) == {
        "JetMatching:nJetMax": 0,
        "JetMatching:nQmatch": 5,
    }


def test_a_malformed_flavour_retains_the_original_key_and_value() -> None:
    with pytest.raises(ValueError, match=r"`sample.run_card.MaxJetFlavor`.*'3.5'"):
        derive_mlm_settings(
            {"MaxJetFlavor": "3.5"},
            jet_count=1,
            supplied=["JetMatching:qCut"],
            place="sample.run_card",
        )


def test_a_missing_jet_count_identifies_the_source_and_the_setting() -> None:
    with pytest.raises(ValueError, match=r"JetMatching:nJetMax.*`generate.run_card`"):
        derive_mlm_settings({"xqcut": 30}, place="generate.run_card")
