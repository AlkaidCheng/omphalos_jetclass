import copy
import dataclasses
import os
import pickle
import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from omphjc.config_paths import catalogue_path
from omphjc.exceptions import (
    FileReadError,
    InvalidFileError,
    MissingFileError,
    UnreadableFileError,
)
from omphjc.file_access import validate_path
from omphjc.processes import (
    CatalogueError,
    CatalogueFile,
    ProcessSpec,
    find_process,
    read_catalogue,
)
from omphjc.schema import DirectoryPathField, FilePathField, PathField, Schema, field
from omphjc.tasks import PythiaShower
from omphjc.tools.madgraph.cards import process_commands_from_config
from omphjc.tools.madgraph.process import (
    model_directory,
    read_process,
    split_model_name,
)
from omphjc.tools.madgraph.run_card import RunCard

JETCLASS_CLASSES = {
    "HToBB": "Hbb",
    "HToCC": "Hcc",
    "HToGG": "Hgg",
    "HToWW4Q": "H4q",
    "HToWW2Q1L": "Hqql",
    "TTBar": "Tbqq",
    "TTBarLep": "Tbl",
    "WToQQ": "Wqq",
    "ZToQQ": "Zqq",
    "ZJetsToNuNu": "QCD",
}

CATALOGUE_REMEDY = "Restore the {}, or change the path in the catalogue."


def _resolved_path(
    path_field: PathField, base_dir: Path, *, required: bool = True
) -> Path | None:
    """Return the path that `path_field` names under `base_dir`, checked as its kind."""
    return validate_path(
        path_field.location(base_dir), path_field.kind, required=required
    )


# One catalogue entry, without and with its process lines.
ENTRY_HEAD = "  X:\n    label: X\n    description: d\n    madgraph:\n      model: sm\n"
ENTRY = ENTRY_HEAD + "      generate: ['p p > z']\n"


def test_catalogue_covers_the_ten_jetclass_classes(
    specs: Mapping[str, ProcessSpec],
) -> None:
    assert {name: spec.label for name, spec in specs.items()} == JETCLASS_CLASSES
    assert list(specs) == list(JETCLASS_CLASSES)


def test_only_zjets_is_matched_and_only_tops_use_madspin(
    specs: Mapping[str, ProcessSpec],
) -> None:
    assert [name for name, spec in specs.items() if spec.madgraph.mlm_matched] == [
        "ZJetsToNuNu"
    ]
    assert [name for name, spec in specs.items() if spec.madgraph.uses_madspin] == [
        "TTBar",
        "TTBarLep",
    ]


def test_seed_offsets_follow_the_official_driver(
    specs: Mapping[str, ProcessSpec],
) -> None:
    offsets = {name: spec.seed_offset for name, spec in specs.items()}
    assert offsets["HToBB"] == 10_000_000
    assert offsets["HToWW2Q1L"] == 50_000_000
    assert all(offsets[name] == 0 for name in ("TTBar", "WToQQ", "ZJetsToNuNu"))
    assert len(set(offsets.values())) == 6


def test_common_settings_are_merged_into_every_process(
    specs: Mapping[str, ProcessSpec],
) -> None:
    five_flavours = "g u c d s u~ c~ d~ s~ b b~"
    for spec in specs.values():
        assert spec.madgraph.process.define[:2] == (
            f"p = {five_flavours}",
            f"j = {five_flavours}",
        )
        assert spec.madgraph.run_card["ebeam1"] == 6500.0
        assert spec.madgraph.run_card["pdlabel"] == "nn23lo1"
        assert spec.madgraph.run_card["maxjetflavor"] == 5
        assert spec.madgraph.run_card["use_syst"] is False
    assert specs["HToWW2Q1L"].madgraph.process.define[2:] == (
        "lep = l+ l-",
        "nu = vl vl~",
    )


def test_pdg_keyed_cuts_use_integer_keys(specs: Mapping[str, ProcessSpec]) -> None:
    assert specs["HToBB"].madgraph.run_card["pt_min_pdg"] == {25: 450.0}
    assert specs["TTBar"].madgraph.run_card["eta_max_pdg"] == {6: 2.5}


def test_model_name_splits_into_base_and_restriction(
    specs: Mapping[str, ProcessSpec],
) -> None:
    assert split_model_name(specs["HToWW4Q"].madgraph.process.model) == ("heft", "ckm")
    assert split_model_name(specs["HToCC"].madgraph.process.model)[1] == ""
    assert split_model_name(specs["ZJetsToNuNu"].madgraph.process.model) == ("sm", "")


def test_vendored_models_are_included_and_standard_models_are_not(
    specs: Mapping[str, ProcessSpec],
) -> None:
    for spec in specs.values():
        model_dir = model_directory(spec.madgraph, base_dir=spec.base_dir)
        base, _ = split_model_name(spec.madgraph.process.model)
        if base in {
            "heft",
            "heft_c_mass_jetclass",
        }:
            assert model_dir is not None, spec.name
            assert model_dir.name == base
            assert (model_dir / "__init__.py").is_file()
            assert (model_dir / "restrict_default.dat").is_file()
        else:
            assert model_dir is None, spec.name
    spec = specs["HToWW4Q"]
    heft = model_directory(spec.madgraph, base_dir=spec.base_dir)
    assert heft is not None and (heft / "restrict_ckm.dat").is_file()


def test_reference_cards_are_included_for_every_process(
    specs: Mapping[str, ProcessSpec],
) -> None:
    for name, spec in specs.items():
        assert spec.reference_cards is not None, name
        directory = spec.resolved_path("reference_cards")
        assert (directory / "run_card.dat").is_file()
        assert (directory / "proc_card_mg5.dat").is_file()
        assert (directory / f"run_{name}.mg5").is_file()
    config = catalogue_path().parent.resolve()
    ttbar = specs["TTBar"]
    assert ttbar.madgraph.madspin_card is not None and ttbar.reference_cards is not None
    assert ttbar.base_dir == config
    assert ttbar.madgraph.madspin_card.raw_path == "madspin/TTBar.dat"
    assert (
        ttbar.resolved_path("madgraph.madspin_card") == config / "madspin" / "TTBar.dat"
    )
    assert ttbar.resolved_path("reference_cards") == (
        config / "references" / "jetclass" / "TTBar"
    )


def test_unknown_process_lists_the_known_names(
    specs: Mapping[str, ProcessSpec],
) -> None:
    with pytest.raises(KeyError, match="HToBB"):
        find_process(specs, "HToTauTau")
    assert find_process(specs, "HToBB") is specs["HToBB"]
    two = {name: specs[name] for name in ("HToBB", "TTBar")}
    with pytest.raises(KeyError) as refusal:
        find_process(two, "HToTauTau")
    assert refusal.value.args == (
        "unknown process 'HToTauTau'; choose from HToBB, TTBar",
    )


def test_load_catalogue_rejects_missing_keys(tmp_path: Path) -> None:
    broken = tmp_path / "catalogue.yaml"
    broken.write_text(
        "processes:\n  X:\n    label: X\n    madgraph:\n      model: sm\n      generate: ['p p > z']\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="lacks the required key `description`"):
        read_catalogue(broken)


def test_load_catalogue_rejects_unknown_keys(tmp_path: Path) -> None:
    entry = (
        "processes:\n  X:\n    label: X\n    description: d\n    madgraph:\n      model: sm\n"
        "      generate: ['p p > z']\n      run_card: {}\n    seed_offset: 1\n"
    )
    typo = tmp_path / "typo.yaml"
    typo.write_text(entry + "    madspin_cards: decays.dat\n", encoding="utf-8")
    with pytest.raises(ValueError, match="has an unknown key `madspin_cards`"):
        read_catalogue(typo)


def test_a_missing_file_is_refused_where_it_is_used(tmp_path: Path) -> None:
    path = tmp_path / "missing.yaml"
    path.write_text(
        "common:\n  delphes:\n    detector_card: d.tcl\nprocesses:\n"
        + ENTRY
        + "      madspin_card: decays.dat\n",
        encoding="utf-8",
    )
    spec = read_catalogue(path)["X"]
    assert (
        spec.madgraph.madspin_card is not None
        and spec.delphes.detector_card is not None
    )
    refusal = (
        f"`processes.X.madgraph.madspin_card`: {tmp_path / 'decays.dat'} does not exist.\n"
        + CATALOGUE_REMEDY.format("file")
    )
    with pytest.raises(MissingFileError, match=f"^{re.escape(refusal)}$"):
        spec.resolved_path("madgraph.madspin_card")
    named = f"^`processes.X.delphes.detector_card`: {re.escape(str(tmp_path / 'd.tcl'))} does"
    with pytest.raises(MissingFileError, match=named):
        spec.resolved_path("delphes.detector_card")
    with pytest.raises(ValueError, match="^Process 'X' gives no reference_cards$"):
        spec.resolved_path("reference_cards")
    (tmp_path / "decays.dat").mkdir()
    wrong_kind = (
        f"`processes.X.madgraph.madspin_card`: {tmp_path / 'decays.dat'} is a directory.\n"
        + CATALOGUE_REMEDY.format("file")
    )
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(wrong_kind)}$"):
        spec.resolved_path("madgraph.madspin_card")


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_path_that_cannot_be_read_is_refused_without_a_remedy(
    tmp_path: Path,
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n  delphes:\n    detector_card: locked/d.tcl\nprocesses:\n" + ENTRY,
        encoding="utf-8",
    )
    card_path = tmp_path / "locked" / "d.tcl"
    card_path.parent.mkdir()
    card_path.touch()
    spec = read_catalogue(path)["X"]
    card_path.parent.chmod(0)
    try:
        with pytest.raises(UnreadableFileError) as refusal:
            spec.resolved_path("delphes.detector_card")
    finally:
        card_path.parent.chmod(0o755)
    assert str(refusal.value) == (
        f"`processes.X.delphes.detector_card`: {card_path} cannot be read (Permission denied)"
    )


def test_a_path_of_the_catalogue_is_looked_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n  delphes:\n    detector_card: d.tcl\nprocesses:\n" + ENTRY,
        encoding="utf-8",
    )
    card_path = tmp_path / "d.tcl"
    card_path.touch()
    spec = read_catalogue(path)["X"]
    looks: list[Path] = []
    stat = os.stat

    def counted_stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        looks.append(Path(path))
        return stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "stat", counted_stat)
    assert spec.resolved_path("delphes.detector_card") == card_path
    assert looks == [card_path]


def test_a_path_that_need_not_exist_gives_none_when_nothing_is_there(
    tmp_path: Path,
) -> None:
    (tmp_path / "models" / "heft").mkdir(parents=True)
    (tmp_path / "card.tcl").touch()
    model = DirectoryPathField("models/heft")
    assert _resolved_path(model, tmp_path, required=False) == (
        tmp_path / "models" / "heft"
    )
    card = FilePathField("card.tcl")
    assert _resolved_path(card, tmp_path, required=False) == tmp_path / "card.tcl"
    for absent in (
        replace(card, raw_path="missing.tcl"),
        DirectoryPathField("card.tcl/heft"),
    ):
        assert _resolved_path(absent, tmp_path, required=False) is None
    for named, problem in (
        (FilePathField(model.raw_path), "is a directory"),
        (DirectoryPathField(card.raw_path), "is not a directory"),
    ):
        refusal = f"{named.location(tmp_path)} {problem}"
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
            _resolved_path(named, tmp_path, required=False)


def test_a_relative_path_is_relative_to_the_directory_it_is_given(
    tmp_path: Path,
) -> None:
    card_path = tmp_path / "delphes" / "card.tcl"
    card_path.parent.mkdir()
    card_path.touch()
    relative = FilePathField("../delphes/card.tcl")
    assert _resolved_path(relative, tmp_path / "x") == card_path
    absolute = FilePathField(str(card_path))
    assert _resolved_path(absolute, tmp_path / "elsewhere") == card_path


def test_a_resolved_path_keeps_a_symbolic_link_on_its_way(tmp_path: Path) -> None:
    card_path = tmp_path / "elsewhere" / "delphes" / "card.tcl"
    card_path.parent.mkdir(parents=True)
    card_path.touch()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "delphes").symlink_to(card_path.parent, target_is_directory=True)
    (config_dir / "card.tcl").symlink_to(card_path)
    in_a_linked_folder = FilePathField("delphes/card.tcl")
    assert _resolved_path(in_a_linked_folder, config_dir) == (
        config_dir / "delphes" / "card.tcl"
    )
    folder = DirectoryPathField("delphes")
    assert _resolved_path(folder, config_dir) == config_dir / "delphes"
    for raw_path in ("card.tcl", "delphes/../card.tcl"):
        assert _resolved_path(FilePathField(raw_path), config_dir) == (
            config_dir / "card.tcl"
        )
    (config_dir / "broken.tcl").symlink_to(tmp_path / "nowhere.tcl")
    with pytest.raises(MissingFileError, match="broken.tcl does not exist$"):
        _resolved_path(FilePathField("broken.tcl"), config_dir)


def test_load_catalogue_rejects_duplicate_labels(tmp_path: Path) -> None:
    entry = (
        "  {name}:\n    label: Same\n    description: d\n    madgraph:\n      model: sm\n"
        "      generate: ['p p > z']\n      run_card: {{}}\n    seed_offset: 1\n"
    )
    path = tmp_path / "labels.yaml"
    path.write_text(
        "processes:\n" + entry.format(name="A") + entry.format(name="B"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"more than one process: \['Same'\]"):
        read_catalogue(path)


def test_a_file_that_is_not_yaml_is_refused_with_its_name(tmp_path: Path) -> None:
    path = tmp_path / "unclosed.yaml"
    path.write_text("processes: [unclosed\n", encoding="utf-8")
    message = (
        f"{path} is not a valid YAML file: expected ',' or ']', but got "
        "'<stream end>': line 2 column 1 (while parsing a flow sequence: line 1 "
        "column 12)"
    )
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        read_catalogue(path)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "The file must be a mapping, got None"),
        ("- X\n", "The file must be a mapping, got ['X']"),
        ("common: {}\n", "The file lacks the required key `processes`"),
        ("processes: [X]\n", "`processes` must be a mapping, got ['X']"),
        ("common: [a]\nprocesses:\n" + ENTRY, "`common` must be a mapping, got ['a']"),
        ("processes:\n  X: x\n", "`processes.X` must be a mapping, got 'x'"),
        (
            "common:\n  madgraph:\n    run_card: [a]\nprocesses:\n" + ENTRY,
            "`common.madgraph.run_card` must be a mapping, got ['a']",
        ),
        (
            "processes:\n" + ENTRY + "    pythia: x\n",
            "`processes.X.pythia` must be a mapping, got 'x'",
        ),
        (
            "common:\n  pythia: {}\nprocesses:\n" + ENTRY + "    pythia: null\n",
            "`processes.X.pythia` must be a mapping, got None",
        ),
        (
            "common:\n  delphes: {}\nprocesses:\n" + ENTRY + "    delphes: null\n",
            "`processes.X.delphes` must be a mapping, got None",
        ),
    ],
)
def test_a_file_of_the_wrong_shape_is_refused_with_its_name(
    tmp_path: Path, text: str, message: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(
        CatalogueError, match=re.escape(f"{path} is not a valid catalogue: {message}")
    ):
        read_catalogue(path)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("pythia: {'Tune:pp': 14}", "pythia.settings"),
        ("pythia_matching: {}", "pythia.matching_defaults"),
        ("delphes_card: d.tcl", "delphes.detector_card"),
    ],
)
@pytest.mark.parametrize("place", ["common", "processes.X"])
def test_old_tool_keys_are_refused_with_their_replacements(
    tmp_path: Path, old: str, new: str, place: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    text = "processes:\n" + ENTRY
    if place == "common":
        text = f"common:\n  {old}\n" + text
    else:
        text += f"    {old}\n"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(CatalogueError) as caught:
        read_catalogue(path)
    assert f"`{place}`" in caught.value.reason
    assert f"`{new}`" in caught.value.reason
    assert "source catalogue" in caught.value.reason
    assert "leave its copy unchanged" in caught.value.reason
    assert "initialize a new project" in caught.value.reason


@pytest.mark.parametrize("value", ["'p = g u d'", "[p = g u d, 1]", "{p: g}", "null"])
@pytest.mark.parametrize(
    ("template", "where"),
    [
        (
            "common:\n  madgraph:\n    define: {value}\nprocesses:\n" + ENTRY,
            "common",
        ),
        ("processes:\n" + ENTRY + "      define: {value}\n", "processes.X"),
    ],
)
def test_definitions_must_be_a_list_of_strings(
    tmp_path: Path, value: str, template: str, where: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(template.format(value=value), encoding="utf-8")
    message = f"{path} is not a valid catalogue: `{where}.madgraph.define` must be a list of strings"
    with pytest.raises(CatalogueError, match=re.escape(message)):
        read_catalogue(path)


def test_process_lines_must_be_a_list_of_strings(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "processes:\n" + ENTRY_HEAD + "      generate: p p > z\n", encoding="utf-8"
    )
    message = "`processes.X.madgraph.generate` must be a list of strings, got 'p p > z'"
    with pytest.raises(CatalogueError, match=re.escape(message)):
        read_catalogue(path)


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("commn:\n  definitions: []\nprocesses:\n" + ENTRY, "commn"),
        ("process:\n" + ENTRY, "process"),
    ],
)
def test_an_unknown_top_level_key_is_refused(
    tmp_path: Path, text: str, key: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(CatalogueError) as caught:
        read_catalogue(path)
    assert str(caught.value).startswith(f"{path} is not a valid catalogue: The file ")
    assert str(caught.value).endswith(f"has an unknown key `{key}`")


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (
            "    seed_offset: 1.7\n",
            "`processes.X.seed_offset` must be an integer, got 1.7",
        ),
        (
            "    seed_offset: true\n",
            "`processes.X.seed_offset` must be an integer, got True",
        ),
        (
            "    seed_offset: abc\n",
            "`processes.X.seed_offset` must be an integer, got 'abc'",
        ),
        (
            "    seed_offset: -1\n",
            "`processes.X.seed_offset` must be a finite number at least 0, got -1",
        ),
        (
            "      madspin_card: [a]\n",
            "`processes.X.madgraph.madspin_card` must be a string, got ['a']",
        ),
        (
            "    pythia:\n      settings: {'A:b': [1]}\n",
            '`processes.X.pythia.settings."A:b"` must be true or false, a number or a '
            "string, got [1]",
        ),
    ],
)
def test_a_value_of_the_wrong_type_is_refused_where_it_is(
    tmp_path: Path, lines: str, message: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text("processes:\n" + ENTRY + lines, encoding="utf-8")
    with pytest.raises(
        CatalogueError,
        match=f"^{re.escape(f'{path} is not a valid catalogue: {message}')}$",
    ):
        read_catalogue(path)


def test_a_label_and_the_models_dir_must_be_strings(tmp_path: Path) -> None:
    label = tmp_path / "label.yaml"
    label.write_text(
        "processes:\n  X:\n    label: [a, b]\n    description: d\n    madgraph:\n      model: sm\n"
        "      generate: ['p p > z']\n",
        encoding="utf-8",
    )
    with pytest.raises(
        CatalogueError, match=re.escape("`processes.X.label` must be a string")
    ):
        read_catalogue(label)
    models = tmp_path / "models.yaml"
    models.write_text(
        "common:\n  madgraph:\n    models_dir: 5\nprocesses:\n" + ENTRY,
        encoding="utf-8",
    )
    with pytest.raises(
        CatalogueError,
        match=re.escape("`common.madgraph.models_dir` must be a string, got 5"),
    ):
        read_catalogue(models)


def test_a_pdg_cut_takes_integer_codes_and_any_number(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "processes:\n" + ENTRY + "      run_card: {pt_min_pdg: {25: 450, '-6': 2.5}}\n",
        encoding="utf-8",
    )
    spec = read_catalogue(path)["X"]
    assert spec.madgraph.run_card["pt_min_pdg"] == {25: 450, "-6": 2.5}
    cuts = RunCard.from_config(spec.madgraph).settings["pt_min_pdg"]
    assert cuts == {25: 450.0, -6: 2.5}
    assert isinstance(cuts, dict) and all(type(cut) is float for cut in cuts.values())


def test_quoted_matching_numbers_agree_with_the_reference_and_shower(
    tmp_path: Path,
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "processes:\n"
        + ENTRY
        + '      run_card: {ickkw: "1", xqcut: "30", maxjetflavor: "5"}\n'
        + "    pythia:\n      matching_defaults: {'JetMatching:merge': on}\n",
        encoding="utf-8",
    )
    spec = read_catalogue(path)["X"]
    assert RunCard.from_config(spec.madgraph).settings == {
        "ickkw": 1,
        "xqcut": 30,
        "maxjetflavor": 5,
    }
    shower = PythiaShower.preview(spec, lhe_path=Path("events.lhe"), n_events=5, seed=1)
    assert shower.settings["JetMatching:merge"] == "on"
    assert shower.settings["JetMatching:qCut"] == "45"
    assert shower.settings["JetMatching:nQmatch"] == "5"


@pytest.mark.parametrize(
    ("run_card", "is_matched"),
    [
        ("{ickkw: 1}", True),
        ("{ickkw: 1.0}", True),
        ("{ICKKW: 1}", True),
        ('{ickkw: "1.0"}', True),
        ('{ickkw: "1d0"}', True),
        ("{ickkw: 0}", False),
        ("{}", False),
    ],
)
def test_a_process_is_matched_when_its_run_card_sets_ickkw_to_1(
    tmp_path: Path, run_card: str, is_matched: bool
) -> None:
    path = tmp_path / "catalogue.yaml"
    entry = ENTRY + f"      run_card: {run_card}\n"
    entry += "    pythia:\n      matching_defaults: {'JetMatching:merge': on}\n"
    path.write_text("processes:\n" + entry, encoding="utf-8")
    assert read_catalogue(path)["X"].madgraph.mlm_matched is is_matched


def test_the_delphes_card_is_named_once_for_every_process(
    specs: Mapping[str, ProcessSpec],
) -> None:
    config = catalogue_path().parent.resolve()
    cards = {spec.delphes.detector_card for spec in specs.values()}
    assert None not in cards
    assert {_resolved_path(named, config) for named in cards if named is not None} == {
        config / "delphes" / "delphes_card_JetClass.tcl"
    }


def test_load_catalogue_validates_the_common_block(tmp_path: Path) -> None:
    entry = (
        "processes:\n  X:\n    label: X\n    description: d\n    madgraph:\n      model: sm\n"
        "      generate: ['p p > z']\n      run_card: {}\n"
    )
    typo = tmp_path / "typo.yaml"
    typo.write_text("common:\n  delphes_cards: d.tcl\n" + entry, encoding="utf-8")
    with pytest.raises(ValueError, match="`common` has an unknown key `delphes_cards`"):
        read_catalogue(typo)
    bare = tmp_path / "bare.yaml"
    bare.write_text(entry, encoding="utf-8")
    assert read_catalogue(bare)["X"].delphes.detector_card is None


def test_an_entry_needs_only_its_physics(tmp_path: Path) -> None:
    path = tmp_path / "minimal.yaml"
    path.write_text(
        "common:\n  madgraph:\n    run_card: {ebeam1: 6800.0}\n"
        "processes:\n  Z:\n    label: Z\n    description: d\n    madgraph:\n      model: sm\n"
        "      generate: ['p p > z']\n",
        encoding="utf-8",
    )
    spec = read_catalogue(path)["Z"]
    assert spec.madgraph.run_card == {"ebeam1": 6800.0}
    assert spec.madgraph.process.define == ()
    assert (
        spec.seed_offset,
        spec.madgraph.mlm_matched,
        spec.madgraph.uses_madspin,
    ) == (
        0,
        False,
        False,
    )


def test_paths_may_be_absolute(tmp_path: Path) -> None:
    config = catalogue_path().parent
    path = tmp_path / "elsewhere" / "absolute.yaml"
    path.parent.mkdir()
    path.write_text(
        f"common:\n  madgraph:\n    models_dir: {config / 'models'}\n"
        f"  delphes:\n    detector_card: {config / 'delphes' / 'delphes_card_JetClass.tcl'}\n"
        "processes:\n  T:\n    label: T\n    description: d\n    madgraph:\n      model: heft\n"
        "      generate: ['p p > t t~']\n"
        f"      madspin_card: {config / 'madspin' / 'TTBar.dat'}\n"
        f"    reference_cards: {config / 'references' / 'jetclass' / 'TTBar'}\n",
        encoding="utf-8",
    )
    spec = read_catalogue(path)["T"]
    assert spec.base_dir == path.parent
    assert (
        model_directory(spec.madgraph, base_dir=spec.base_dir)
        == config / "models" / "heft"
    )
    keys = ("delphes.detector_card", "madgraph.madspin_card", "reference_cards")
    assert [spec.resolved_path(key) for key in keys] == [
        config / "delphes" / "delphes_card_JetClass.tcl",
        config / "madspin" / "TTBar.dat",
        config / "references" / "jetclass" / "TTBar",
    ]


@pytest.mark.parametrize("name", ["", ".", "..", "../x", "/etc", "a/b", "my run", "-x"])
def test_a_process_name_that_is_not_plain_is_rejected(
    specs: Mapping[str, ProcessSpec], name: str
) -> None:
    with pytest.raises(ValueError, match="^Invalid process name"):
        replace(specs["HToBB"], name=name)


@pytest.mark.parametrize("model", ["", "..", "../heft", "/abs/heft", "a/b", "a-b-c"])
def test_a_model_name_that_is_not_plain_is_rejected(
    specs: Mapping[str, ProcessSpec], model: str
) -> None:
    with pytest.raises(ValueError, match="model"):
        read_process(replace(specs["HToBB"].madgraph.process, model=model))


def test_a_model_name_is_refused_at_its_place() -> None:
    assert split_model_name("heft-ckm", "processes.X.madgraph.model") == ("heft", "ckm")
    refusal = "`processes.X.madgraph.model` must be a name of letters, digits and '_'"
    with pytest.raises(ValueError, match=re.escape(refusal)):
        split_model_name("a-b-c", "processes.X.madgraph.model")


@pytest.mark.parametrize("model", ["aux", "NUL-no_b_mass", "com1"])
def test_a_model_that_names_a_device_on_windows_is_rejected(
    specs: Mapping[str, ProcessSpec], model: str
) -> None:
    spec = specs["HToBB"]
    process = replace(spec.madgraph.process, model=model)
    with pytest.raises(ValueError, match=r"Invalid `process\.model`"):
        read_process(process)
    changed = replace(spec, madgraph=replace(spec.madgraph, process=process))
    with pytest.raises(
        ValueError, match=r"Invalid `processes\.HToBB\.madgraph\.model`"
    ):
        process_commands_from_config(
            changed.madgraph,
            base_dir=changed.base_dir,
            place=f"{changed.catalogue_key}.madgraph",
        )


ONE_PROCESS = (
    "processes:\n  X:\n    label: X\n    description: d\n    madgraph:\n      model: sm\n"
    "      generate: ['p p > z']\n"
)


def test_a_catalogue_file_keeps_its_fingerprint_through_comments_and_layout(
    tmp_path: Path,
) -> None:
    def fingerprint(text: str) -> str:
        path = tmp_path / "catalogue.yaml"
        path.write_text(text)
        return CatalogueFile.read(path).fingerprint()

    reflowed = (
        "# one process\nprocesses:\n"
        "  X: {label: X, description: d, madgraph: {model: sm, generate: ['p p > z']}}\n"
    )
    assert fingerprint(ONE_PROCESS) == fingerprint(reflowed)
    assert fingerprint(ONE_PROCESS) != fingerprint(ONE_PROCESS.replace("z", "w+"))
    assert fingerprint(ONE_PROCESS).startswith("catalogue-v1:")


def test_a_catalogue_file_has_one_fingerprint_in_any_directory(tmp_path: Path) -> None:
    first = tmp_path / "first" / "catalogue.yaml"
    second = tmp_path / "second" / "catalogue.yaml"
    for path in (first, second):
        path.parent.mkdir()
        path.write_text(ONE_PROCESS + "      madspin_card: a.dat\n")
    assert CatalogueFile.read(first).fingerprint() == (
        CatalogueFile.read(second).fingerprint()
    )


def test_a_catalogue_file_defines_the_processes_that_read_catalogue_returns() -> None:
    catalogue = CatalogueFile.read(catalogue_path())
    assert catalogue.processes(catalogue_path().parent.resolve()) == read_catalogue(
        catalogue_path()
    )


def edited_catalogue(directory: Path, old: str, new: str) -> Path:
    """Write the included catalogue to `directory` with `old` replaced by `new`."""
    text = catalogue_path().read_text(encoding="utf-8")
    assert text.count(old) == 1
    directory.mkdir()
    path = directory / "catalogue.yaml"
    path.write_text(text.replace(old, new), encoding="utf-8")
    return path


def test_the_keys_of_a_process_are_the_fields_of_its_class(
    specs: Mapping[str, ProcessSpec],
) -> None:
    members = {each.name: each for each in dataclasses.fields(ProcessSpec)}
    required = [
        name
        for name, each in members.items()
        if each.default is dataclasses.MISSING
        and each.default_factory is dataclasses.MISSING
    ]
    assert required == [
        "name",
        "base_dir",
        "label",
        "description",
    ]
    assert members["seed_offset"].default == 0
    assert members["madgraph"].default is None
    assert specs["TTBar"].madgraph.models_dir == DirectoryPathField("models")


def test_a_process_made_in_code_is_checked_like_one_read_from_a_file(
    specs: Mapping[str, ProcessSpec],
) -> None:
    spec = specs["HToBB"]
    with pytest.raises(ValueError, match="^`seed_offset` must be an integer, got 1.7$"):
        replace(spec, seed_offset=1.7)
    with pytest.raises(ValueError, match="^`define` must be a list of strings"):
        replace(spec.madgraph.process, define="p = g")
    card = replace(spec.delphes, detector_card="cards/own.tcl").detector_card
    assert card == FilePathField("cards/own.tcl")
    assert replace(spec, base_dir=Path("/elsewhere")).base_dir == Path("/elsewhere")
    with pytest.raises(ValueError, match="^`base_dir` must be an absolute path, got"):
        replace(spec, base_dir=Path("config"))


def test_the_models_directory_is_models_by_default(tmp_path: Path) -> None:
    path = edited_catalogue(tmp_path / "config", "    models_dir: models\n", "")
    spec = read_catalogue(path)["HToBB"]
    assert spec.base_dir == path.parent
    assert spec.madgraph.models_dir == DirectoryPathField("models")
    assert model_directory(spec.madgraph, base_dir=spec.base_dir) is None


def test_a_model_directory_that_is_a_file_is_refused(tmp_path: Path) -> None:
    path = edited_catalogue(tmp_path / "config", "    models_dir: models\n", "")
    spec = read_catalogue(path)["HToBB"]
    models_path = path.parent / "models"
    model_path = models_path / "heft"
    models_path.write_text("")
    assert model_directory(spec.madgraph, base_dir=spec.base_dir) is None
    models_path.unlink()
    models_path.mkdir()
    model_path.write_text("")
    a_file = (
        f"`processes.HToBB.madgraph.models_dir`: {model_path} is not a directory.\n"
        "Restore the model directory or supply a different model location."
    )
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(a_file)}$"):
        model_directory(
            spec.madgraph,
            base_dir=spec.base_dir,
            place=f"{spec.catalogue_key}.madgraph",
        )


def test_a_process_gives_its_own_path_in_place_of_the_common_one(
    tmp_path: Path,
) -> None:
    source = '    madgraph:\n      model: heft\n      generate:\n        - "p p > ve ve~ h, h > b b~"\n'
    own = "    delphes:\n      detector_card: delphes/own.tcl\n" + source.replace(
        "    madgraph:\n", "    madgraph:\n      models_dir: own_models\n"
    )
    specs = read_catalogue(edited_catalogue(tmp_path / "config", source, own))
    delphes_card = specs["HToBB"].delphes.detector_card
    assert delphes_card is not None
    assert delphes_card.raw_path == "delphes/own.tcl"
    assert specs["HToBB"].madgraph.models_dir.raw_path == "own_models"
    common_card = specs["HToCC"].delphes.detector_card
    assert common_card is not None
    assert common_card.raw_path == "delphes/delphes_card_JetClass.tcl"
    assert specs["HToCC"].madgraph.models_dir.raw_path == "models"


def test_a_path_of_the_common_block_is_the_path_of_every_process(
    tmp_path: Path,
) -> None:
    common = "common:\n  madgraph:\n    madspin_card: madspin/TTBar.dat\n"
    specs = read_catalogue(
        edited_catalogue(tmp_path / "config", "common:\n  madgraph:\n", common)
    )
    madspin_card = specs["HToBB"].madgraph.madspin_card
    assert madspin_card is not None
    assert madspin_card.raw_path == "madspin/TTBar.dat"
    assert specs["HToBB"].madgraph.uses_madspin
    own_card = specs["TTBarLep"].madgraph.madspin_card
    assert own_card is not None
    assert own_card.raw_path == "madspin/TTBarLep.dat"


def test_the_common_block_gives_any_key_that_has_a_default(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n"
        "  seed_offset: 5\n"
        "  pythia:\n    matching_defaults: {'JetMatching:merge': on, 'JetMatching:scheme': 1}\n"
        "processes:\n"
        + ENTRY
        + "    pythia:\n      matching_defaults: {'JetMatching:scheme': 2}\n"
        + ENTRY.replace("X", "Y")
        + "    seed_offset: 9\n",
        encoding="utf-8",
    )
    specs = read_catalogue(path)
    assert specs["X"].seed_offset == 5
    assert specs["X"].pythia.matching_defaults == {
        "JetMatching:merge": True,
        "JetMatching:scheme": 2,
    }
    assert specs["Y"].seed_offset == 9
    assert specs["Y"].pythia.matching_defaults["JetMatching:scheme"] == 1


def test_samples_without_a_generator_inherit_shower_and_detector_defaults(
    tmp_path: Path,
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n"
        "  madgraph: {run_card: {ptj: 20}}\n"
        "  pythia:\n"
        "    settings: {'Tune:pp': 14}\n"
        "    matching_defaults: {'JetMatching:merge': on}\n"
        "  delphes: {detector_card: detector.tcl}\n"
        "processes:\n"
        "  X: {label: X, description: external}\n"
        "  Y: {label: Y, description: external, pythia: {}, delphes: {}}\n",
        encoding="utf-8",
    )
    catalogue = CatalogueFile.read(path)
    fingerprint = catalogue.fingerprint()
    specs = catalogue.processes(tmp_path)
    assert catalogue.fingerprint() == fingerprint
    assert specs["X"].pythia == specs["Y"].pythia
    assert specs["X"].delphes == specs["Y"].delphes
    assert specs["X"].madgraph is None
    assert specs["X"].pythia.settings == {"Tune:pp": 14}
    assert specs["X"].pythia.matching_defaults == {"JetMatching:merge": True}
    assert specs["X"].path_fields() == {
        "delphes.detector_card": FilePathField("detector.tcl")
    }


def test_a_direct_process_spec_inherits_only_supplied_blocks(tmp_path: Path) -> None:
    defaults = ProcessSpec.defaults_from_dict(
        {"pythia": {"settings": {"Tune:pp": 14}}, "delphes": {"detector_card": "d.tcl"}}
    )
    entry = {"name": "X", "base_dir": tmp_path, "label": "X", "description": "external"}
    spec = ProcessSpec.from_dict({**entry, "pythia": {}}, defaults=defaults)
    assert spec.pythia.settings == {"Tune:pp": 14}
    assert spec.delphes.detector_card is None


@pytest.mark.parametrize("key", ["label", "description"])
def test_the_common_block_takes_no_required_key(tmp_path: Path, key: str) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(f"common:\n  {key}: x\nprocesses:\n" + ENTRY, encoding="utf-8")
    message = (
        f"{path} is not a valid catalogue: "
        f"`common.{key}` must be supplied by each entry"
    )
    with pytest.raises(CatalogueError, match=f"^{re.escape(message)}$"):
        read_catalogue(path)


def test_process_settings_replace_common_keys_by_name(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n"
        "  pythia:\n    settings: {'Check:epTolErr': 0.01, 'Next:x': 1}\n"
        "    matching_defaults: {'JetMatching:merge': on}\n"
        "processes:\n"
        + ENTRY
        + "    pythia:\n      settings: {'Check:epTolErr': 0.5}\n"
        "      matching_defaults: {'JetMatching:merge': off}\n",
        encoding="utf-8",
    )
    spec = read_catalogue(path)["X"]
    assert spec.pythia.settings == {"Check:epTolErr": 0.5, "Next:x": 1}
    assert spec.pythia.matching_defaults == {"JetMatching:merge": False}


@pytest.mark.parametrize("field_name", ["settings", "matching_defaults"])
def test_a_process_spells_a_pythia_setting_as_common_does(
    tmp_path: Path, field_name: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        f"common:\n  pythia:\n    {field_name}: {{'Tune:pp': 1}}\n"
        "processes:\n" + ENTRY + "    pythia:\n"
        f"      {field_name}: {{'tune:pp': 14}}\n",
        encoding="utf-8",
    )
    message = (
        f"`processes.X.pythia.{field_name}` must use one spelling for each name, "
        "but has 'Tune:pp' and 'tune:pp'"
    )
    with pytest.raises(CatalogueError, match=re.escape(message)):
        read_catalogue(path)


@pytest.mark.parametrize("field_name", ["settings", "matching_defaults"])
def test_pythia_refuses_duplicate_keys_before_a_process_can_override_them(
    tmp_path: Path, field_name: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n  pythia:\n"
        f"    {field_name}: {{'Tune:pp': 1, 'Tune:PP': 2}}\n"
        "processes:\n" + ENTRY + "    pythia:\n"
        f"      {field_name}: {{'tune:pp': 14}}\n",
        encoding="utf-8",
    )
    message = f"`common.pythia.{field_name}` must use one spelling for each name"
    with pytest.raises(CatalogueError, match=re.escape(message)):
        read_catalogue(path)


def test_a_matched_process_needs_the_merge_switch(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    matched = ENTRY + "      run_card: {ickkw: 1, xqcut: 30, maxjetflavor: 5}\n"
    path.write_text("processes:\n" + matched, encoding="utf-8")
    spec = read_catalogue(path)["X"]
    with pytest.raises(ValueError, match="JetMatching:merge"):
        PythiaShower.preview(spec, lhe_path=Path("events.lhe"), n_events=1, seed=None)
    for key in ("JetMatching:merge", "jetmatching:MERGE"):
        path.write_text(
            "processes:\n"
            + matched
            + f"    pythia:\n      matching_defaults: {{'{key}': on}}\n",
            encoding="utf-8",
        )
        cmnd = PythiaShower.preview(
            read_catalogue(path)["X"],
            lhe_path=Path("events.lhe"),
            n_events=1,
            seed=None,
        )
        assert cmnd.settings[key] == "on"


def test_null_card_and_empty_definitions_keep_the_common_values(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n  madgraph:\n    madspin_card: decays.dat\n    define: ['j = u u~']\n"
        "processes:\n"
        + ENTRY
        + "      madspin_card: null\n      define: []\n"
        + ENTRY.replace("X", "Y")
        + "      enable_madspin: false\n"
    )
    specs = read_catalogue(path)
    config = specs["X"].madgraph
    assert config.process.define == ("j = u u~",)
    assert config.madspin_card == FilePathField("decays.dat")
    assert config.uses_madspin
    assert not specs["Y"].madgraph.uses_madspin


def test_a_process_switches_madspin_off_and_keeps_its_card(tmp_path: Path) -> None:
    off = "      madspin_card: madspin/TTBar.dat\n      enable_madspin: false\n"
    specs = read_catalogue(
        edited_catalogue(
            tmp_path / "config", "      madspin_card: madspin/TTBar.dat\n", off
        )
    )
    ttbar = specs["TTBar"].madgraph
    assert ttbar.enable_madspin is False
    assert not ttbar.uses_madspin
    assert ttbar.madspin_card == FilePathField("madspin/TTBar.dat")
    leptonic = specs["TTBarLep"].madgraph
    assert leptonic.enable_madspin is None and leptonic.uses_madspin
    higgs = specs["HToBB"].madgraph
    assert higgs.enable_madspin is None and not higgs.uses_madspin


def test_a_madspin_switch_must_be_a_boolean(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"

    def read(lines: str) -> ProcessSpec:
        path.write_text("processes:\n" + ENTRY + lines, encoding="utf-8")
        return read_catalogue(path)["X"]

    with_card = read("      madspin_card: decays.dat\n      enable_madspin: true\n")
    assert with_card.madgraph.enable_madspin is True
    assert with_card.madgraph.uses_madspin
    assert not read("      enable_madspin: false\n").madgraph.uses_madspin
    assert read("      enable_madspin: true\n").madgraph.uses_madspin
    message = (
        f"{path} is not a valid catalogue: `processes.X.madgraph.enable_madspin` must be true or false, "
        "got 'maybe'"
    )
    with pytest.raises(CatalogueError, match=f"^{re.escape(message)}$"):
        read("      enable_madspin: maybe\n")


def test_the_common_block_switches_madspin_for_every_process(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "common:\n  madgraph:\n    madspin_card: decays.dat\n    enable_madspin: false\nprocesses:\n"
        + ENTRY
        + ENTRY.replace("X", "Y")
        + "      enable_madspin: true\n",
        encoding="utf-8",
    )
    specs = read_catalogue(path)
    assert not specs["X"].madgraph.uses_madspin
    assert specs["Y"].madgraph.uses_madspin


def test_madspin_is_switched_in_code_as_in_a_catalogue(
    specs: Mapping[str, ProcessSpec],
) -> None:
    config = specs["TTBar"].madgraph
    assert not replace(config, enable_madspin=False).uses_madspin
    assert not replace(config, madspin_card=None).uses_madspin


def test_a_process_names_the_file_or_directory_of_each_of_its_paths(
    specs: Mapping[str, ProcessSpec], tmp_path: Path
) -> None:
    ttbar = specs["TTBar"]
    config = catalogue_path().parent.resolve()
    assert ttbar.path_fields() == {
        "madgraph.models_dir": DirectoryPathField("models"),
        "madgraph.madspin_card": FilePathField("madspin/TTBar.dat"),
        "delphes.detector_card": FilePathField("delphes/delphes_card_JetClass.tcl"),
        "reference_cards": DirectoryPathField("references/jetclass/TTBar"),
    }
    assert {key: ttbar.resolved_path(key) for key in ttbar.path_fields()} == {
        "madgraph.models_dir": config / "models",
        "madgraph.madspin_card": config / "madspin" / "TTBar.dat",
        "delphes.detector_card": config / "delphes" / "delphes_card_JetClass.tcl",
        "reference_cards": config / "references" / "jetclass" / "TTBar",
    }
    assert "madgraph.madspin_card" not in specs["HToBB"].path_fields()


def test_only_the_models_directory_of_a_process_may_be_missing(
    specs: Mapping[str, ProcessSpec], tmp_path: Path
) -> None:
    elsewhere = replace(specs["TTBar"], base_dir=tmp_path)
    for key in elsewhere.path_fields():
        required = elsewhere.is_required_path(key)
        assert required is (key != "madgraph.models_dir")
        if required:
            with pytest.raises(MissingFileError, match=f"^`processes.TTBar.{key}`: "):
                elsewhere.resolved_path(key, required=required)
        else:
            assert elsewhere.resolved_path(key, required=required) is None


def test_the_refusal_of_a_catalogue_is_that_of_a_file_with_invalid_content(
    tmp_path: Path,
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text("processes: [X]\n", encoding="utf-8")
    with pytest.raises(CatalogueError) as refusal:
        read_catalogue(path)
    error = refusal.value
    assert isinstance(error, InvalidFileError)
    assert isinstance(error, FileReadError)
    assert error.path == path
    assert error.reason == "`processes` must be a mapping, got ['X']"
    assert str(error) == f"{path} is not a valid catalogue: {error.reason}"
    for duplicate in (pickle.loads(pickle.dumps(error)), copy.copy(error)):
        assert type(duplicate) is CatalogueError
        assert (duplicate.path, duplicate.reason, str(duplicate)) == (
            error.path,
            error.reason,
            str(error),
        )


def test_duplicate_pdg_codes_are_rejected_after_normalization(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "processes:\n" + ENTRY + "      run_card: {pt_min_pdg: {25: 1, '25': 2}}\n"
    )
    with pytest.raises(
        CatalogueError, match=r"madgraph\.run_card\.pt_min_pdg.*25 and '25'"
    ):
        read_catalogue(path)


def test_blank_process_line_is_refused_at_its_catalogue_key(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text("processes:\n" + ENTRY_HEAD + "      generate: ['  ']\n")
    spec = read_catalogue(path)["X"]
    with pytest.raises(ValueError, match=r"processes\.X\.madgraph\.generate.*nonempty"):
        process_commands_from_config(
            spec.madgraph,
            base_dir=spec.base_dir,
            place=f"{spec.catalogue_key}.madgraph",
        )


@pytest.mark.parametrize("key", ["model", "generate"])
@pytest.mark.parametrize("nested", [False, True])
def test_each_generation_supplies_its_model_and_expressions(
    tmp_path: Path, key: str, nested: bool
) -> None:
    path = tmp_path / "catalogue.yaml"
    block = f"process:\n      {key}: x" if nested else f"{key}: x"
    path.write_text(f"common:\n  madgraph:\n    {block}\nprocesses:\n" + ENTRY)
    prefix = "common.madgraph.process" if nested else "common.madgraph"
    message = f"`{prefix}.{key}` must be supplied by each entry"
    with pytest.raises(CatalogueError, match=re.escape(message)):
        read_catalogue(path)


@pytest.mark.parametrize("line", ["'   '", r'"p = g\ndefine j = g"'])
def test_each_definition_occupies_one_nonempty_line(tmp_path: Path, line: str) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text("processes:\n" + ENTRY + f"      define: [{line}]\n")
    spec = read_catalogue(path)["X"]
    with pytest.raises(ValueError, match=r"processes\.X\.madgraph\.define.*nonempty"):
        process_commands_from_config(
            spec.madgraph,
            base_dir=spec.base_dir,
            place=f"{spec.catalogue_key}.madgraph",
        )


def test_an_unknown_path_field_is_distinct_from_an_absent_card(
    specs: Mapping[str, ProcessSpec],
) -> None:
    sample = specs["HToBB"]
    for spec in (sample, replace(sample, madgraph=None)):
        assert not spec.is_required_path("madgraph.models_dir")
        assert spec.is_required_path("madgraph.madspin_card")
        with pytest.raises(ValueError, match="gives no madgraph.madspin_card"):
            spec.resolved_path("madgraph.madspin_card")
        for key in ("madgraph.typo", "madgraph.model", "label", "validate"):
            message = re.escape(f"Unknown catalogue path field {key!r}")
            with pytest.raises(ValueError, match=message):
                spec.resolved_path(key)
            with pytest.raises(ValueError, match=message):
                spec.is_required_path(key)


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (
            "      run_card: {pt_min_pdg: {2.5: 450}}\n",
            "`processes.X.madgraph.run_card.pt_min_pdg` must map PDG codes to numbers, "
            "got the key 2.5",
        ),
        (
            "      run_card: {pt_min_pdg: {25: high}}\n",
            "`processes.X.madgraph.run_card.pt_min_pdg.25` must be a number, got 'high'",
        ),
    ],
)
def test_only_the_reader_of_a_run_card_checks_its_settings(
    tmp_path: Path, lines: str, message: str
) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text("processes:\n" + ENTRY + lines, encoding="utf-8")
    spec = read_catalogue(path)["X"]
    with pytest.raises(ValueError, match=re.escape(message)):
        RunCard.from_config(spec.madgraph, place=f"{spec.catalogue_key}.madgraph")


class _Inputs(Schema):
    card: FilePathField | None = None
    child: "_Inputs | None" = None


def test_path_discovery_follows_only_the_blocks_a_process_supplies(
    specs: Mapping[str, ProcessSpec], tmp_path: Path
) -> None:
    class Sample(ProcessSpec):
        inputs: _Inputs | None = None

    sample = Sample(**vars(replace(specs["HToBB"], base_dir=tmp_path)))
    key = "inputs.child.card"
    assert key not in sample.path_fields()
    assert sample.is_required_path(key)
    with pytest.raises(ValueError, match="gives no inputs.child.card"):
        sample.resolved_path(key)
    with pytest.raises(ValueError, match="Unknown catalogue path field"):
        sample.is_required_path("inputs.child.typo")
    with pytest.raises(ValueError, match="Unknown catalogue path field"):
        sample.resolved_path("inputs.child.typo")

    (tmp_path / "nested.dat").touch()
    nested = replace(sample, inputs=_Inputs(child=_Inputs(card="nested.dat")))
    assert nested.path_fields()[key].raw_path == "nested.dat"
    assert nested.resolved_path(key) == tmp_path / "nested.dat"
    with pytest.raises(ValueError, match="Unknown catalogue path field"):
        nested.resolved_path("inputs.child.card.raw_path")


def test_discovery_includes_a_path_returned_by_a_converter(
    specs: Mapping[str, ProcessSpec], tmp_path: Path
) -> None:
    class Sample(ProcessSpec):
        cards: list[FilePathField] | None = None
        source: FilePathField | DirectoryPathField | None = field(
            default=None, converter=lambda value, place: FilePathField(value)
        )

    (tmp_path / "source.dat").touch()
    sample = Sample(
        **vars(replace(specs["HToBB"], base_dir=tmp_path)), source="source.dat"
    )
    assert sample.path_fields()["source"] == sample.source
    assert sample.is_required_path("source")
    assert sample.resolved_path("source") == tmp_path / "source.dat"
    missing = replace(sample, source=None)
    assert missing.is_required_path("source")
    with pytest.raises(ValueError, match="gives no source"):
        missing.resolved_path("source")
    with pytest.raises(ValueError, match="Unknown catalogue path field"):
        missing.resolved_path("cards")


def test_a_field_name_is_quoted_only_in_diagnostics(
    specs: Mapping[str, ProcessSpec], tmp_path: Path
) -> None:
    class Sample(ProcessSpec):
        entrée: FilePathField

    sample = Sample(
        **vars(replace(specs["HToBB"], base_dir=tmp_path)), entrée="card.dat"
    )
    assert sample.path_fields()["entrée"] == sample.entrée
    with pytest.raises(MissingFileError) as error:
        sample.resolved_path(key="entrée")
    assert 'processes.HToBB."entrée"' in str(error.value)


@pytest.mark.parametrize("nested_common", [False, True])
def test_madgraph_process_keys_accept_either_layout(
    tmp_path: Path, nested_common: bool
) -> None:
    catalogue = tmp_path / "sample.yaml"
    definitions = "define: ['p = g u u~']"
    if nested_common:
        definitions = "process: {" + definitions + "}"
    header = (
        f"common:\n  madgraph:\n    {definitions}\n"
        "processes:\n  X:\n    label: X\n    description: d\n    madgraph:\n"
    )
    process_yaml = "{model: sm, define: ['j = p'], generate: ['p p > z']}"
    catalogue.write_text(
        header + "      process: " + process_yaml + "\n      run_card: {ptj: 10}\n"
    )
    config = read_catalogue(catalogue)["X"].madgraph
    assert config.process.model == "sm"
    assert config.process.define == ("p = g u u~", "j = p")
    assert config.process.generate == ("p p > z",)
    flat = config.to_dict()
    nested = config.to_dict(flatten=False)
    assert flat["model"] == nested["process"]["model"] == "sm"
    assert flat["run_card"] == nested["run_card"] == {"ptj": 10}
    assert "process" not in flat and "model" not in nested
    assert type(config).from_dict(nested) == type(config).from_dict(flat) == config
    assert type(config).from_dict(flat, flatten=True) == config
    assert type(config).from_dict(nested, flatten=False) == config
    with pytest.raises(ValueError, match="unknown key .process."):
        type(config).from_dict(nested, flatten=True)

    catalogue.write_text(
        header
        + "      model: sm\n      define: ['j = p']\n      generate: ['p p > z']\n      run_card: {ptj: 10}\n"
    )
    assert read_catalogue(catalogue)["X"].madgraph == config
    catalogue.write_text(catalogue.read_text() + "      process: {model: sm}\n")
    with pytest.raises(
        CatalogueError, match=r"processes\.X\.madgraph.*mixes.*process.*model"
    ):
        read_catalogue(catalogue)


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("ickkw", -1),
        ("ickkw", 2),
        ("ickkw", "3d0"),
        ("ickkw", True),
        ("ickkw", "on"),
        ("ickkw", "1/1"),
        ("ickkw", "1\n"),
        ("ickkw", None),
        ("xqcut", "30\n"),
        ("xqcut", "nan"),
        ("maxjetflavor", 4.9),
    ],
)
def test_generation_and_shower_reject_the_same_bad_matching_value(
    specs: Mapping[str, ProcessSpec], setting: str, value: object
) -> None:
    spec = specs["ZJetsToNuNu"]
    card = {**spec.madgraph.run_card, setting: value}
    changed = replace(spec, madgraph=replace(spec.madgraph, run_card=card))
    place = re.escape(f"`processes.ZJetsToNuNu.madgraph.run_card.{setting}`")
    with pytest.raises(ValueError, match=place):
        RunCard.from_config(changed.madgraph, place=f"{changed.catalogue_key}.madgraph")
    with pytest.raises(ValueError, match=place):
        PythiaShower.preview(changed, lhe_path=Path("events.lhe"), n_events=5, seed=1)


def test_process_validation_precedes_model_lookup(tmp_path: Path) -> None:
    path = tmp_path / "catalogue.yaml"
    path.write_text(
        "processes:\n  X:\n    label: X\n    description: test\n"
        "    madgraph: {model: sm, generate: []}\n"
    )
    (tmp_path / "models").write_text("not a directory")
    spec = read_catalogue(path)["X"]
    with pytest.raises(ValueError, match=r"processes\.X\.madgraph\.generate"):
        process_commands_from_config(
            spec.madgraph,
            base_dir=spec.base_dir,
            place=f"{spec.catalogue_key}.madgraph",
        )
