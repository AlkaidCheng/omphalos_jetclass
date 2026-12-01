import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import pytest

from omphjc.schema import (
    DirectoryPathField,
    Field,
    FilePathField,
    PathField,
    PathKind,
    Scalar,
    Schema,
    convert,
    field,
)

BASE_DIR = Path("/data/config")
PLACE = "Sample 'a'"


def read_cuts(value: Any, place: str) -> dict[int, float]:
    """Read a mapping of integer codes to numbers; a code may be a string."""
    return {
        int(code): convert(cut, float, f"{place}: {code}")
        for code, cut in convert(value, Mapping[str, Any], place).items()
    }


def not_negative(value: float) -> None:
    if value < 0:
        raise ValueError("must not be negative")


class Detector(Schema):
    """A nested block."""

    card: FilePathField
    pileup: int = 0


class Sample(Schema):
    """A schema with a field of every kind."""

    name: str
    base_dir: Path = BASE_DIR

    title: str
    count: int = 1
    weight: float = field(default=1.0, validators=[not_negative])
    enabled: bool = False
    tags: tuple[str, ...] = ()
    options: Mapping[str, Scalar] = field(default_factory=dict)
    limit: int | None = None
    cuts: Mapping[int, float] = field(default_factory=dict, converter=read_cuts)
    data_dir: DirectoryPathField = field(default="data")
    card: FilePathField | None = None
    detector: Detector | None = None

    def validate(self) -> None:
        if self.enabled and not self.tags:
            raise ValueError(f"Sample {self.name!r} is enabled but has no tags")


def sample(values: dict[str, object], **options: Any) -> Sample:
    given = {"name": "a", "base_dir": BASE_DIR}
    return Sample.from_dict(values, place=PLACE, given=given, **options)


@pytest.mark.parametrize(
    ("value", "value_type", "converted"),
    [
        (True, bool, True),
        (7, int, 7),
        (2.5, float, 2.5),
        (2, float, 2.0),
        ("heft", str, "heft"),
        ("on", Scalar, "on"),
        (False, Scalar, False),
        (1.5, Scalar, 1.5),
        ({"a": [1]}, Any, {"a": [1]}),
        (None, int | None, None),
        (3, int | None, 3),
        (["a", "b"], tuple[str, ...], ("a", "b")),
        (("a", "b"), tuple[str, ...], ("a", "b")),
        ([], tuple[int, ...], ()),
        ({"A:b": 1, 2: "x"}, Mapping[str, Scalar], {"A:b": 1, "2": "x"}),
        ({"cuts": [1, 2.5]}, dict[str, tuple[float, ...]], {"cuts": (1.0, 2.5)}),
    ],
)
def test_a_value_is_read_as_its_type(
    value: object, value_type: Any, converted: object
) -> None:
    result = convert(value, value_type, PLACE)
    assert result == converted
    assert type(result) is type(converted)
    assert convert(result, value_type, PLACE) == converted


@pytest.mark.parametrize(
    ("value", "value_type", "expected"),
    [
        (1, bool, "true or false"),
        ("yes", bool, "true or false"),
        (True, int, "an integer"),
        (1.7, int, "an integer"),
        ("5", int, "an integer"),
        (False, float, "a number"),
        ("2.5", float, "a number"),
        (5, str, "a string"),
        (None, str, "a string"),
        ([1], Scalar, "true or false, a number or a string"),
        ("a", tuple[str, ...], "a list of strings"),
        (["a", 1], tuple[str, ...], "a list of strings"),
        ([1.5], tuple[int, ...], "a list of integers"),
        ([1], Mapping[str, Scalar], "a mapping"),
    ],
)
def test_a_value_of_another_type_is_refused_where_it_is(
    value: object, value_type: Any, expected: str
) -> None:
    with pytest.raises(ValueError) as caught:
        convert(value, value_type, "Process 'X': key")
    assert str(caught.value) == f"Process 'X': key must be {expected}, got {value!r}"


def test_a_value_of_a_mapping_is_named_after_its_key() -> None:
    with pytest.raises(ValueError) as caught:
        convert({"ptj": "high"}, Mapping[str, float], "Process 'X': run_card")
    assert (
        str(caught.value) == "Process 'X': run_card: ptj must be a number, got 'high'"
    )
    with pytest.raises(ValueError, match="^The file must be a mapping, got 5$"):
        convert(5, Mapping[str, float])


def test_a_path_is_kept_as_written_with_where_it_is() -> None:
    card = convert("cards/run.dat", FilePathField, PLACE)
    assert card == FilePathField(PLACE, "cards/run.dat")
    assert (card.kind, card.base_dir) == (PathKind.FILE, Path())
    assert convert(card, FilePathField, "x") is card
    for value in (5, DirectoryPathField(PLACE, "cards/run.dat")):
        with pytest.raises(ValueError, match="^Sample 'a' must be a string, got"):
            convert(value, FilePathField, PLACE)
    with pytest.raises(TypeError, match="^PathField is a base class"):
        convert("cards/run.dat", PathField, PLACE)


def test_a_path_takes_the_directory_of_the_schema_that_holds_it() -> None:
    made = sample({"title": "t", "card": "cards/run.dat"})
    assert made.card == FilePathField("Sample 'a': card", "cards/run.dat", BASE_DIR)
    assert made.data_dir.base_dir == BASE_DIR
    moved = dataclasses.replace(made, base_dir=Path("/other"), data_dir="tables")
    assert moved.card is not None and moved.card.base_dir == Path("/other")
    assert moved.data_dir == DirectoryPathField("data_dir", "tables", Path("/other"))
    assert made.card.base_dir == BASE_DIR
    assert Detector.from_dict({"card": "c.tcl"}).card.base_dir == Path()
    with pytest.raises(ValueError, match="^base_dir must be an absolute path, got"):
        dataclasses.replace(made, base_dir=Path("config"))


def test_a_path_in_a_list_a_mapping_or_a_nested_object_takes_it_too() -> None:
    class Holder(Schema):
        base_dir: Path
        cards: tuple[FilePathField, ...] = ()
        tables: Mapping[str, DirectoryPathField] = field(default_factory=dict)
        detector: Detector | None = None

    holder = Holder.from_dict(
        {
            "cards": ["a.dat", "b.dat"],
            "tables": {"pdf": "tables/pdf"},
            "detector": {"card": "c.tcl", "pileup": 50},
        },
        given={"base_dir": BASE_DIR},
    )
    assert [card.raw_path for card in holder.cards] == ["a.dat", "b.dat"]
    assert {card.base_dir for card in holder.cards} == {BASE_DIR}
    assert holder.tables["pdf"].base_dir == BASE_DIR
    assert holder.detector is not None and holder.detector.pileup == 50
    assert holder.detector.card.base_dir == BASE_DIR


def test_a_nested_object_with_a_directory_of_its_own_keeps_it() -> None:
    class Inner(Schema):
        base_dir: Path
        card: FilePathField

    class Outer(Schema):
        base_dir: Path
        inner: Inner

    inner = Inner(base_dir=Path("/inner"), card="c.tcl")  # type: ignore[arg-type]
    outer = Outer(base_dir=Path("/outer"), inner=inner)
    assert outer.inner.card.base_dir == Path("/inner")


def test_a_field_type_reads_itself_through_its_own_method() -> None:
    @dataclasses.dataclass(frozen=True)
    class Quantity(Field):
        description: ClassVar[str] = "a number and a unit, such as '5 GeV'"

        amount: float
        unit: str

        @classmethod
        def from_value(cls, value: Any, place: str) -> "Quantity | None":
            if isinstance(value, cls):
                return value
            if not isinstance(value, str) or len(value.split()) != 2:
                return None
            amount, unit = value.split()
            return cls(float(amount), unit)

    class Cut(Schema):
        threshold: Quantity
        window: Quantity | None = None
        steps: tuple[Quantity, ...] = ()

    cut = Cut.from_dict({"threshold": "5 GeV", "window": "1 TeV", "steps": ["2 GeV"]})
    assert cut.threshold == Quantity(5.0, "GeV")
    assert cut.window == Quantity(1.0, "TeV")
    assert cut.steps == (Quantity(2.0, "GeV"),)
    assert dataclasses.replace(cut, threshold="7 GeV").threshold.amount == 7.0
    message = "threshold must be a number and a unit, such as '5 GeV', got 5"
    with pytest.raises(ValueError, match=f"^{message}$"):
        Cut.from_dict({"threshold": 5})


def test_a_class_without_a_rule_of_its_own_takes_its_objects() -> None:
    assert convert(BASE_DIR, Path, PLACE) is BASE_DIR
    message = "Sample 'a' must be an object of Path, got 'config'"
    with pytest.raises(ValueError, match=f"^{message}$"):
        convert("config", Path, PLACE)


def test_a_type_without_a_rule_needs_a_converter() -> None:
    with pytest.raises(TypeError, match="No rule reads the type set"):
        convert([1], set[int], PLACE)

    class Unreadable(Schema):
        sizes: set[int] = field(default_factory=set)

    with pytest.raises(TypeError, match="No rule reads the type set"):
        Unreadable()


def test_a_mapping_without_the_optional_keys_gives_the_defaults() -> None:
    made = sample({"title": "t"})
    assert dataclasses.asdict(made) == {
        "name": "a",
        "base_dir": BASE_DIR,
        "title": "t",
        "count": 1,
        "weight": 1.0,
        "enabled": False,
        "tags": (),
        "options": {},
        "limit": None,
        "cuts": {},
        "data_dir": dataclasses.asdict(
            DirectoryPathField("Sample 'a': data_dir", "data", BASE_DIR)
        ),
        "card": None,
        "detector": None,
    }


def test_every_key_is_read_as_the_type_of_its_field() -> None:
    made = sample(
        {
            "title": "t",
            "count": 3,
            "weight": 2,
            "enabled": True,
            "tags": ["x", "y"],
            "options": {"A:b": "on", "n": 4},
            "limit": 5,
            "cuts": {"25": 450, 6: 1.5},
            "data_dir": "/elsewhere",
            "card": "cards/run.dat",
            "detector": {"card": "delphes.tcl"},
        }
    )
    assert (made.count, made.enabled, made.limit) == (3, True, 5)
    assert made.weight == 2.0 and type(made.weight) is float
    assert made.tags == ("x", "y")
    assert made.options == {"A:b": "on", "n": 4}
    assert made.cuts == {25: 450.0, 6: 1.5}
    assert made.data_dir.raw_path == "/elsewhere"
    assert made.card == FilePathField("Sample 'a': card", "cards/run.dat", BASE_DIR)
    assert made.detector == Detector(
        card=FilePathField("Sample 'a': detector: card", "delphes.tcl", BASE_DIR)
    )


def test_a_schema_is_a_frozen_dataclass() -> None:
    made = sample({"title": "t"})
    assert dataclasses.is_dataclass(made)
    names = [each.name for each in dataclasses.fields(made)]
    assert names[:3] == ["name", "base_dir", "title"]
    assert dataclasses.replace(made, count=5).count == 5
    with pytest.raises(dataclasses.FrozenInstanceError):
        made.count = 2  # type: ignore[misc]
    with pytest.raises(TypeError, match="positional"):
        Sample("a", "t")  # type: ignore[misc]
    with pytest.raises(TypeError, match="title"):
        Sample(name="a")  # type: ignore[call-arg]


def test_an_object_made_in_code_is_checked_and_converted_too() -> None:
    made = Sample(
        name="a",
        title="t",
        weight=2,
        tags=["x"],  # type: ignore[arg-type]
        card="cards/run.dat",  # type: ignore[arg-type]
        detector={"card": "c.tcl"},  # type: ignore[arg-type]
    )
    assert made.weight == 2.0 and type(made.weight) is float
    assert made.tags == ("x",)
    assert made.card == FilePathField("card", "cards/run.dat", BASE_DIR)
    assert made.data_dir == DirectoryPathField("data_dir", "data", BASE_DIR)
    assert made.detector is not None and made.detector.card.raw_path == "c.tcl"
    with pytest.raises(ValueError, match="^title must be a string, got 5$"):
        Sample(name="a", title=5)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="^count must be an integer, got '3'$"):
        dataclasses.replace(made, count="3")
    with pytest.raises(ValueError, match="^weight must not be negative, got -2$"):
        dataclasses.replace(made, weight=-2)


def test_two_objects_share_no_default_mapping() -> None:
    first, second = Sample(name="a", title="t"), Sample(name="b", title="t")
    assert first.options == second.options == {}
    assert first.options is not second.options


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ([], "Sample 'a' must be a mapping, got []"),
        ({}, "Sample 'a' lacks the required key 'title'"),
        ({"title": "t", "colour": 1}, "Sample 'a' has an unknown key 'colour'"),
        ({"title": "t", "name": "b"}, "Sample 'a' has an unknown key 'name'"),
        (
            {"colour": 1, "size": 2},
            "Sample 'a' lacks the required key 'title', and has unknown keys "
            "'colour' and 'size'",
        ),
        ({"title": 5}, "Sample 'a': title must be a string, got 5"),
        (
            {"title": "t", "count": True},
            "Sample 'a': count must be an integer, got True",
        ),
        (
            {"title": "t", "count": None},
            "Sample 'a': count must be an integer, got None",
        ),
        (
            {"title": "t", "tags": "x"},
            "Sample 'a': tags must be a list of strings, got 'x'",
        ),
        (
            {"title": "t", "options": {"n": [1]}},
            "Sample 'a': options: n must be true or false, a number or a string, "
            "got [1]",
        ),
        (
            {"title": "t", "weight": -1},
            "Sample 'a': weight must not be negative, got -1",
        ),
        (
            {"title": "t", "cuts": {"25": "high"}},
            "Sample 'a': cuts: 25 must be a number, got 'high'",
        ),
        ({"title": "t", "card": 5}, "Sample 'a': card must be a string, got 5"),
        (
            {"title": "t", "detector": {"pileup": 3}},
            "Sample 'a': detector lacks the required key 'card'",
        ),
        (
            {"title": "t", "detector": {"card": "c", "pileup": "high"}},
            "Sample 'a': detector: pileup must be an integer, got 'high'",
        ),
    ],
)
def test_a_mapping_that_does_not_fit_the_fields_is_refused(
    values: Any, message: str
) -> None:
    with pytest.raises(ValueError) as caught:
        sample(values)
    assert str(caught.value) == message


def test_the_whole_file_is_named_when_no_place_is_given() -> None:
    given = {"name": "a"}
    with pytest.raises(ValueError, match="^The file lacks the required key 'title'$"):
        Sample.from_dict({}, given=given)
    with pytest.raises(ValueError, match="^count must be an integer, got 'x'$"):
        Sample.from_dict({"title": "t", "count": "x"}, given=given)


def test_validate_states_a_rule_of_several_fields() -> None:
    message = "Sample 'a' is enabled but has no tags"
    with pytest.raises(ValueError, match=f"^{message}$"):
        sample({"title": "t", "enabled": True})
    made = sample({"title": "t", "enabled": True, "tags": ["x"]})
    with pytest.raises(ValueError, match=f"^{message}$"):
        dataclasses.replace(made, tags=())
    with pytest.raises(ValueError, match=f"^{message}$"):
        Sample(name="a", title="t", enabled=True)


def test_a_value_comes_from_the_mapping_then_the_shared_one_then_the_default() -> None:
    shared = Sample.shared_from_dict(
        {"count": 2, "enabled": True, "tags": ["x"], "card": "shared.dat"},
        place="common",
    )
    made = sample({"title": "t", "count": 3}, shared=shared)
    assert (made.count, made.enabled, made.weight) == (3, True, 1.0)
    assert made.tags == ("x",)
    assert made.card == FilePathField("common: card", "shared.dat", BASE_DIR)
    own = sample({"title": "t", "card": "own.dat"}, shared=shared)
    assert own.card is not None and own.card.name == "Sample 'a': card"


def test_lists_and_mappings_of_the_two_are_combined() -> None:
    shared = Sample.shared_from_dict(
        {"tags": ["x"], "options": {"a": 1, "b": 2}, "cuts": {"6": 1}}
    )
    made = sample(
        {"title": "t", "tags": ["y"], "options": {"b": 3}, "cuts": {"25": 2}},
        shared=shared,
    )
    assert made.tags == ("x", "y")
    assert made.options == {"a": 1, "b": 3}
    assert made.cuts == {6: 1.0, 25: 2.0}
    assert shared["options"] == {"a": 1, "b": 2}


def test_an_empty_value_counts_as_not_given_where_none_is_a_value() -> None:
    shared = Sample.shared_from_dict({"limit": 7})
    assert sample({"title": "t", "limit": None}, shared=shared).limit == 7
    assert sample({"title": "t", "limit": None}).limit is None
    with pytest.raises(ValueError, match="count must be an integer, got None$"):
        sample({"title": "t", "count": None})
    with pytest.raises(ValueError, match="data_dir must be a string, got None$"):
        sample({"title": "t", "data_dir": None})


def test_a_required_field_that_may_be_none_takes_an_empty_value() -> None:
    class Cut(Schema):
        threshold: float | None

    assert Cut.from_dict({"threshold": None}).threshold is None
    assert Cut.from_dict({"threshold": 2}).threshold == 2.0
    with pytest.raises(ValueError, match="lacks the required key 'threshold'"):
        Cut.from_dict({})


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"title": "t"}, "common has an unknown key 'title'"),
        ({"name": "a"}, "common has an unknown key 'name'"),
        ({"colour": 1}, "common has an unknown key 'colour'"),
        ({"count": "many"}, "common: count must be an integer, got 'many'"),
        ("x", "common must be a mapping, got 'x'"),
    ],
)
def test_a_shared_mapping_takes_only_the_fields_that_have_a_default(
    values: object, message: str
) -> None:
    with pytest.raises(ValueError) as caught:
        Sample.shared_from_dict(values, place="common")
    assert str(caught.value) == message


def test_a_subclass_adds_fields_to_those_of_its_base() -> None:
    class Weighted(Detector):
        scale: float = 1.0

    names = [each.name for each in dataclasses.fields(Weighted)]
    assert names == ["card", "pileup", "scale"]
    weighted = Weighted.from_dict({"card": "c.tcl", "scale": 2}, place="detector")
    assert (weighted.pileup, weighted.scale) == (0, 2.0)
    assert [each.name for each in dataclasses.fields(Detector)] == ["card", "pileup"]


class Loose(Schema, check_types=False):
    """A schema class that keeps a value that is not of the type of its field."""

    title: str
    count: int = 0
    weight: float = field(default=1.0, validators=[not_negative])
    tags: tuple[str, ...] = ()
    card: FilePathField | None = None
    detector: Detector | None = None


def test_a_class_may_turn_the_check_of_the_types_off() -> None:
    loose = Loose(title=5, count="3", tags="x")  # type: ignore[arg-type]
    assert (loose.title, loose.count, loose.tags) == (5, "3", "x")
    assert dataclasses.replace(loose, count=1.7).count == 1.7
    read = Loose.from_dict({"title": "t", "count": "many", "tags": ["a", 1]})
    assert (read.count, read.tags) == ("many", ("a", 1))


def test_a_class_without_the_check_still_reads_what_a_file_writes() -> None:
    read = Loose.from_dict(
        {
            "title": "t",
            "weight": 2,
            "tags": ["a", "b"],
            "card": "run.dat",
            "detector": {"card": "delphes.tcl"},
        }
    )
    assert read.weight == 2.0 and read.tags == ("a", "b")
    assert read.card == FilePathField("card", "run.dat")
    assert isinstance(read.detector, Detector)
    with pytest.raises(ValueError, match="^The file lacks the required key 'title'$"):
        Loose.from_dict({})
    with pytest.raises(ValueError, match="^The file has an unknown key 'colour'$"):
        Loose.from_dict({"title": "t", "colour": 1})
    with pytest.raises(ValueError, match="^weight must not be negative, got -1$"):
        Loose.from_dict({"title": "t", "weight": -1})
    with pytest.raises(ValueError, match="detector: pileup must be an integer"):
        Loose.from_dict({"title": "t", "detector": {"card": "c", "pileup": "x"}})


def test_a_subclass_keeps_the_option_of_its_base_unless_it_states_its_own() -> None:
    class StillLoose(Loose):
        extra: int = 0

    class Strict(Loose, check_types=True):
        extra: int = 0

    assert StillLoose(title="t", extra="1").extra == "1"  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="^extra must be an integer, got '1'$"):
        Strict(title="t", extra="1")  # type: ignore[arg-type]
    assert convert("3", int, check_types=False) == "3"
    assert convert(3, float, check_types=False) == 3.0
