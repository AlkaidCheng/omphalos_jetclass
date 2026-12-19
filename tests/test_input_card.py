import re
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pytest

from omphjc.comparison import Difference
from omphjc.exceptions import MissingFileError
from omphjc.formats import InputCard


@dataclass(frozen=True)
class DefinitionsCard(InputCard):
    """A card with one multiparticle definition on each line.

    The reference is read from ``definitions.dat``.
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


@pytest.fixture
def card() -> DefinitionsCard:
    return DefinitionsCard(("p = p b b~", "j = j b b~"))


def test_each_item_starts_with_the_name_of_the_card(
    card: DefinitionsCard, tmp_path: Path
) -> None:
    (tmp_path / "definitions.dat").write_text("p = p b b~\nj = j\n", encoding="utf-8")
    differences = DefinitionsCard.compare_with_reference(card, tmp_path)
    assert [str(d) for d in differences] == [
        "missing definitions_card.definition: j = j",
        "unexpected definitions_card.definition: j = j b b~",
    ]


def test_a_card_equal_to_its_reference_gives_no_difference(
    card: DefinitionsCard, tmp_path: Path
) -> None:
    (tmp_path / "definitions.dat").write_text(
        "p = p b b~\nj = j b b~\n", encoding="utf-8"
    )
    assert DefinitionsCard.compare_with_reference(card, tmp_path) == []


def test_a_card_of_the_reference_alone_is_missing(tmp_path: Path) -> None:
    (tmp_path / "definitions.dat").write_text("p = p b b~\n", encoding="utf-8")
    differences = DefinitionsCard.compare_with_reference(None, tmp_path)
    assert [str(d) for d in differences] == ["missing card: definitions_card"]


def test_a_card_without_a_reference_is_unexpected(
    card: DefinitionsCard, tmp_path: Path
) -> None:
    differences = DefinitionsCard.compare_with_reference(card, tmp_path)
    assert [str(d) for d in differences] == ["unexpected card: definitions_card"]


def test_a_card_that_neither_side_has_gives_no_difference(tmp_path: Path) -> None:
    assert DefinitionsCard.compare_with_reference(None, tmp_path) == []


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
