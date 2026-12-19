import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar

import pytest

from omphjc.comparison import Difference
from omphjc.exceptions import MissingFileError
from omphjc.processes import ProcessSpec
from omphjc.processes.input_card import InputCard


@dataclass(frozen=True)
class DefinitionsCard(InputCard):
    """A card with one multiparticle definition on each line.

    A process without definitions has no such card. The official card is the
    file ``definitions.dat``.
    """

    format_name: ClassVar[str] = "definitions_card"
    record_version: ClassVar[int] = 1
    reference_file_name: ClassVar[str] = "definitions.dat"

    definitions: tuple[str, ...]

    @classmethod
    def from_text(cls, text: str) -> "DefinitionsCard":
        return cls(definitions=tuple(line for line in text.splitlines() if line))

    def content_record(self) -> list[str]:
        return list(self.definitions)

    def differences(self, reference: "DefinitionsCard") -> list[Difference]:
        return Difference.between_collections(
            self.definitions, reference.definitions, item="definition"
        )

    @classmethod
    def from_process(cls, spec: ProcessSpec) -> "DefinitionsCard | None":
        definitions = spec.madgraph.process.define
        return cls(definitions=definitions) if definitions else None


@pytest.fixture
def spec(specs: Mapping[str, ProcessSpec], tmp_path: Path) -> ProcessSpec:
    """A process with two definitions and an empty directory of official cards."""
    mg = specs["HToBB"].madgraph
    return replace(
        specs["HToBB"],
        madgraph=replace(
            mg, process=replace(mg.process, define=("p = p b b~", "j = j b b~"))
        ),
        reference_cards=str(tmp_path),
    )


def test_each_item_starts_with_the_name_of_the_card(spec: ProcessSpec) -> None:
    assert spec.reference_cards is not None
    cards_dir = spec.resolved_path("reference_cards")
    (cards_dir / "definitions.dat").write_text("p = p b b~\nj = j\n", encoding="utf-8")
    assert [str(d) for d in DefinitionsCard.compare_with_reference(spec)] == [
        "missing definitions_card.definition: j = j",
        "unexpected definitions_card.definition: j = j b b~",
    ]


def test_a_card_equal_to_its_reference_gives_no_difference(spec: ProcessSpec) -> None:
    assert spec.reference_cards is not None
    cards_dir = spec.resolved_path("reference_cards")
    (cards_dir / "definitions.dat").write_text(
        "p = p b b~\nj = j b b~\n", encoding="utf-8"
    )
    assert DefinitionsCard.compare_with_reference(spec) == []


def _without_definitions(spec: ProcessSpec) -> ProcessSpec:
    mg = spec.madgraph
    return replace(spec, madgraph=replace(mg, process=replace(mg.process, define=())))


def test_a_card_of_the_reference_alone_is_missing(spec: ProcessSpec) -> None:
    assert spec.reference_cards is not None
    cards_dir = spec.resolved_path("reference_cards")
    (cards_dir / "definitions.dat").write_text("p = p b b~\n", encoding="utf-8")
    differences = DefinitionsCard.compare_with_reference(_without_definitions(spec))
    assert [str(d) for d in differences] == ["missing card: definitions_card"]


def test_a_card_of_the_process_alone_is_unexpected(spec: ProcessSpec) -> None:
    differences = DefinitionsCard.compare_with_reference(spec)
    assert [str(d) for d in differences] == ["unexpected card: definitions_card"]


def test_a_card_that_neither_side_has_gives_no_difference(spec: ProcessSpec) -> None:
    assert DefinitionsCard.compare_with_reference(_without_definitions(spec)) == []


def test_only_the_card_itself_may_be_absent_from_the_reference(
    tmp_path: Path,
) -> None:
    @dataclass(frozen=True)
    class IncludingCard(DefinitionsCard):
        """A card whose text names another file, which it reads."""

        @classmethod
        def from_text(cls, text: str) -> "IncludingCard":
            included = DefinitionsCard.read(tmp_path / text.strip())
            return cls(definitions=included.definitions)

    assert IncludingCard.reference(tmp_path) is None
    (tmp_path / "definitions.dat").write_text("included.dat\n", encoding="utf-8")
    message = f"{tmp_path / 'included.dat'} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        IncludingCard.reference(tmp_path)
    (tmp_path / "included.dat").write_text("p = p b b~\n", encoding="utf-8")
    assert IncludingCard.reference(tmp_path) == IncludingCard(("p = p b b~",))


def test_a_process_without_reference_cards_is_refused(spec: ProcessSpec) -> None:
    with pytest.raises(ValueError, match="no reference cards"):
        DefinitionsCard.compare_with_reference(replace(spec, reference_cards=None))
