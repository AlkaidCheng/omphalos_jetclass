import copy
import dataclasses
import gc
import json
import pickle
import re
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, ClassVar

import pytest

import omphjc.schema.schema as schema_module
from omphjc.formats.json_file import JSONFile
from omphjc.schema import (
    CaseInsensitiveKeys,
    Choice,
    DirectoryPathField,
    Field,
    FilePathField,
    MergedMapping,
    NestedMapping,
    PathField,
    Replace,
    Scalar,
    Schema,
    convert,
    field,
    key_path,
    merge_mappings,
    place_subject,
)

BASE_DIR = Path("/data/config")
PLACE = "samples.a"


def read_cuts(value: Any, place: str) -> dict[int, float]:
    """Read a mapping of integer codes to numbers; a code may be a string."""
    return {
        int(code): convert(cut, float, key_path(place, code))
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
    return Sample.from_dict(values, place=PLACE, given={"name": "a"}, **options)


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
        (("a", "b"), list[str], ["a", "b"]),
        (["a.dat"], list[Path], [Path("a.dat")]),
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
        (10**400, float, "a number within the range of a float"),
        (5, str, "a string"),
        (None, str, "a string"),
        ([1], Scalar, "true or false, a number or a string"),
        ("a", tuple[str, ...], "a list of strings"),
        (["a", 1], tuple[str, ...], "a list of strings"),
        ([1.5], tuple[int, ...], "a list of integers"),
        ("a", list[str], "a list of strings"),
        ([1], Mapping[str, Scalar], "a mapping"),
    ],
)
def test_a_value_of_another_type_is_refused_where_it_is(
    value: object, value_type: Any, expected: str
) -> None:
    with pytest.raises(ValueError) as caught:
        convert(value, value_type, "processes.X.key")
    assert str(caught.value) == f"`processes.X.key` must be {expected}, got {value!r}"


def test_a_value_of_a_mapping_is_named_after_its_key() -> None:
    with pytest.raises(ValueError) as caught:
        convert({"ptj": "high"}, Mapping[str, float], "processes.X.run_card")
    assert (
        str(caught.value) == "`processes.X.run_card.ptj` must be a number, got 'high'"
    )
    with pytest.raises(ValueError, match="^The file must be a mapping, got 5$"):
        convert(5, Mapping[str, float])


@pytest.mark.parametrize(
    ("place", "key", "path"),
    [
        ("", "processes", "processes"),
        ("processes", "HToBB", "processes.HToBB"),
        ("processes", "my-process_2", "processes.my-process_2"),
        ("processes", "my process", 'processes."my process"'),
        ("run_card", "pt.min", 'run_card."pt.min"'),
        ("run_card", "", 'run_card.""'),
        ("pt_min_pdg", -25, "pt_min_pdg.-25"),
        ("pt_min_pdg", 2.5, 'pt_min_pdg."2.5"'),
        ("processes", "café", 'processes."café"'),
        ("run_card", 'say "hi"\\', 'run_card."say \\"hi\\"\\\\"'),
        ("run_card", "a\tb\nc", 'run_card."a\\tb\\nc"'),
        ("run_card", "a\x7fb", 'run_card."a\\u007fb"'),
    ],
)
def test_a_place_is_a_toml_key_path(place: str, key: object, path: str) -> None:
    assert key_path(place, key) == path
    assert place_subject(path) == f"`{path}`"


@pytest.mark.parametrize(
    "key", ["run.v2", "café", 'say "hi"\\', "a\tb\nc", "a\x00b", "a\x1fb", "a\x7fb"]
)
def test_toml_reads_a_key_path_as_its_key(key: str) -> None:
    tomllib = pytest.importorskip("tomllib")
    assert tomllib.loads(f"{key_path('table', key)} = 1") == {"table": {key: 1}}


def test_the_place_of_the_whole_file_is_named_as_the_file() -> None:
    assert place_subject("") == "The file"


def test_a_field_is_named_alike_when_an_object_is_made_and_when_it_is_read() -> None:
    class Accented(Schema):
        café: int

    with pytest.raises(ValueError) as made:
        Accented(café="x")  # type: ignore[arg-type]
    with pytest.raises(ValueError) as read:
        Accented.from_dict({"café": "x"})
    assert (
        str(made.value) == str(read.value) == "`\"café\"` must be an integer, got 'x'"
    )


def test_a_path_is_kept_as_written() -> None:
    card = convert("cards/run.dat", FilePathField, PLACE)
    assert card == FilePathField("cards/run.dat")
    assert card.kind == "file"
    assert not card.is_absolute
    assert DirectoryPathField("/data/models").is_absolute
    assert convert(card, FilePathField, "x") is card
    for value in (5, DirectoryPathField("cards/run.dat")):
        with pytest.raises(ValueError, match="^`samples.a` must be a string, got"):
            convert(value, FilePathField, PLACE)
    with pytest.raises(TypeError, match="^PathField does not state its kind"):
        convert("cards/run.dat", PathField, PLACE)


def test_a_path_field_names_its_location_without_reading_it(tmp_path: Path) -> None:
    (tmp_path / "cards").symlink_to("elsewhere")
    path_field = FilePathField("cards/../cards/missing.tcl")
    assert path_field.location(tmp_path) == tmp_path / "cards" / "missing.tcl"
    card_path = tmp_path / "data" / "card.tcl"
    assert FilePathField(str(card_path)).location(tmp_path / "cards") == card_path


def test_a_path_field_states_one_of_the_kinds_of_entry() -> None:
    class Unstated(PathField):
        pass

    class Socket(PathField):
        kind: ClassVar[str] = "socket"  # type: ignore[assignment]

    for field_class in (Unstated, Socket):
        message = (
            f"{field_class.__name__} does not state its kind. Set its class "
            "attribute kind to one of 'file', 'directory', 'any'."
        )
        with pytest.raises(TypeError, match=f"^{re.escape(message)}$"):
            field_class("x")


def test_a_path_is_read_in_a_list_a_mapping_and_a_nested_object() -> None:
    class Holder(Schema):
        cards: tuple[FilePathField, ...] = ()
        tables: Mapping[str, DirectoryPathField] = field(default_factory=dict)
        detector: Detector | None = None

    holder = Holder.from_dict(
        {
            "cards": ["a.dat", "b.dat"],
            "tables": {"pdf": "tables/pdf"},
            "detector": {"card": "c.tcl", "pileup": 50},
        }
    )
    assert holder.cards == (
        FilePathField("a.dat"),
        FilePathField("b.dat"),
    )
    assert holder.tables == {"pdf": DirectoryPathField("tables/pdf")}
    assert holder.detector == Detector(card=FilePathField("c.tcl"), pileup=50)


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
    message = "`threshold` must be a number and a unit, such as '5 GeV', got 5"
    with pytest.raises(ValueError, match=f"^{message}$"):
        Cut.from_dict({"threshold": 5})


def test_a_class_without_a_rule_of_its_own_takes_its_objects() -> None:
    class Beam:
        pass

    beam = Beam()
    assert convert(beam, Beam, PLACE) is beam
    message = "`samples.a` must be an object of Beam, got 'proton'"
    with pytest.raises(ValueError, match=f"^{message}$"):
        convert("proton", Beam, PLACE)


def test_a_path_is_read_from_a_path_or_a_string() -> None:
    assert convert(BASE_DIR, Path, PLACE) is BASE_DIR
    assert convert("config/run_card.dat", Path, PLACE) == Path("config/run_card.dat")
    assert convert(None, Path | None, PLACE) is None
    with pytest.raises(ValueError, match="^`samples.a` must be a path, got 3$"):
        convert(3, Path, PLACE)


def test_json_values_are_read_back_as_the_values_they_came_from() -> None:
    values = {
        "card": Path("cards/run_card.dat"),
        "tags": ("signal", "boosted"),
        "tables": {"pdf": Path("tables/pdf")},
        "n_events": 1000,
        "cuts": {6: 450.0},
        "flags": {True: "on", False: "off", None: "unset", 0.5: "half"},
    }
    record = JSONFile.as_json_value(values)
    assert record == {
        "card": "cards/run_card.dat",
        "tags": ["signal", "boosted"],
        "tables": {"pdf": "tables/pdf"},
        "n_events": 1000,
        "cuts": {"6": 450.0},
        "flags": {"true": "on", "false": "off", "null": "unset", "0.5": "half"},
    }
    assert json.loads(json.dumps(record)) == record
    assert convert(record["card"], Path) == values["card"]
    assert convert(record["tags"], tuple[str, ...]) == values["tags"]
    assert convert(record["tables"], Mapping[str, Path]) == values["tables"]


def test_a_class_field_takes_the_class_or_a_subclass_of_it() -> None:
    class Event:
        pass

    class Collision(Event):
        pass

    class Recipe(Schema):
        event_class: type[Event]
        fallback_class: type[Event] | None = None

    recipe = Recipe(event_class=Collision)
    assert recipe.event_class is Collision
    assert convert(Event, type[Event], PLACE) is Event
    assert Recipe.from_dict({"event_class": Event}).fallback_class is None
    message = "`samples.a` must be Event or a subclass of it"
    for value in (Path, Collision(), "Collision"):
        with pytest.raises(ValueError, match=f"^{message}, got {value!r}$"):
            convert(value, type[Event], PLACE)
    with pytest.raises(ValueError, match="^`event_class` must be Event or a subclass"):
        Recipe(event_class=Path)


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
        "title": "t",
        "count": 1,
        "weight": 1.0,
        "enabled": False,
        "tags": (),
        "options": {},
        "limit": None,
        "cuts": {},
        "data_dir": dataclasses.asdict(DirectoryPathField("data")),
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
    assert made.card == FilePathField("cards/run.dat")
    assert made.detector == Detector(card=FilePathField("delphes.tcl"))


def test_a_schema_is_a_frozen_dataclass() -> None:
    made = sample({"title": "t"})
    assert dataclasses.is_dataclass(made)
    assert [each.name for each in dataclasses.fields(made)][:2] == ["name", "title"]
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
    assert made.card == FilePathField("cards/run.dat")
    assert made.data_dir == DirectoryPathField("data")
    assert made.detector is not None and made.detector.card.raw_path == "c.tcl"
    with pytest.raises(ValueError, match="^`title` must be a string, got 5$"):
        Sample(name="a", title=5)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="^`count` must be an integer, got '3'$"):
        dataclasses.replace(made, count="3")
    with pytest.raises(ValueError, match="^`weight` must not be negative, got -2$"):
        dataclasses.replace(made, weight=-2)


def test_two_objects_share_no_default_mapping() -> None:
    first, second = Sample(name="a", title="t"), Sample(name="b", title="t")
    assert first.options == second.options == {}
    assert first.options is not second.options


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ([], "`samples.a` must be a mapping, got []"),
        ({}, "`samples.a` lacks the required key `title`"),
        ({"title": "t", "colour": 1}, "`samples.a` has an unknown key `colour`"),
        ({"title": "t", "name": "b"}, "`samples.a` has an unknown key `name`"),
        (
            {"colour": 1, "size": 2},
            "`samples.a` lacks the required key `title`, and has unknown keys "
            "`colour` and `size`",
        ),
        ({"title": 5}, "`samples.a.title` must be a string, got 5"),
        (
            {"title": "t", "count": True},
            "`samples.a.count` must be an integer, got True",
        ),
        (
            {"title": "t", "count": None},
            "`samples.a.count` must be an integer, got None",
        ),
        (
            {"title": "t", "tags": "x"},
            "`samples.a.tags` must be a list of strings, got 'x'",
        ),
        (
            {"title": "t", "options": {"n": [1]}},
            "`samples.a.options.n` must be true or false, a number or a string, "
            "got [1]",
        ),
        (
            {"title": "t", "weight": -1},
            "`samples.a.weight` must not be negative, got -1",
        ),
        (
            {"title": "t", "cuts": {"25": "high"}},
            "`samples.a.cuts.25` must be a number, got 'high'",
        ),
        ({"title": "t", "card": 5}, "`samples.a.card` must be a string, got 5"),
        (
            {"title": "t", "detector": {"pileup": 3}},
            "`samples.a.detector` lacks the required key `card`",
        ),
        (
            {"title": "t", "detector": {"card": "c", "pileup": "high"}},
            "`samples.a.detector.pileup` must be an integer, got 'high'",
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
    with pytest.raises(ValueError, match="^The file lacks the required key `title`$"):
        Sample.from_dict({}, given=given)
    with pytest.raises(ValueError, match="^`count` must be an integer, got 'x'$"):
        Sample.from_dict({"title": "t", "count": "x"}, given=given)


def test_choice_requires_a_nonempty_sequence_of_options() -> None:
    with pytest.raises(TypeError, match="sequence"):
        Choice("fast")
    with pytest.raises(ValueError, match="at least one"):
        Choice([])
    speed = Choice(["fast"])
    with pytest.raises(ValueError, match="must be 'fast'"):
        speed("f")


def test_choice_distinguishes_booleans_from_integer_options() -> None:
    class Switch(Schema):
        mode: Scalar = field(default=0, validators=[Choice([0, 1])])

    assert Switch().mode == 0
    assert Switch(mode=1).mode == 1
    with pytest.raises(ValueError, match=r"`sample\.mode` must be 0 or 1, got True"):
        Switch.from_dict({"mode": True}, place="sample")


def test_validate_states_a_rule_of_several_fields() -> None:
    message = "Sample 'a' is enabled but has no tags"
    with pytest.raises(ValueError, match=rf"^`samples\.a`: {message}$"):
        sample({"title": "t", "enabled": True})
    made = sample({"title": "t", "enabled": True, "tags": ["x"]})
    with pytest.raises(ValueError, match=f"^{message}$"):
        dataclasses.replace(made, tags=())
    with pytest.raises(ValueError, match=f"^{message}$"):
        Sample(name="a", title="t", enabled=True)


def test_a_field_left_out_of_comparison_does_not_tell_two_objects_apart() -> None:
    class Note(Schema):
        text: str
        author: str = field(default="", compare=False)

    assert Note(text="a", author="x") == Note(text="a", author="y")
    assert hash(Note(text="a", author="x")) == hash(Note(text="a", author="y"))
    assert Note(text="a") != Note(text="b")


def test_explicit_values_override_supplied_defaults_then_class_defaults() -> None:
    defaults = Sample.defaults_from_dict(
        {"count": 2, "enabled": True, "tags": ["x"], "card": "shared.dat"},
        place="common",
    )
    made = sample({"title": "t", "count": 3}, defaults=defaults)
    assert (made.count, made.enabled, made.weight) == (3, True, 1.0)
    assert made.tags == ("x",)
    assert made.card == FilePathField("shared.dat")
    own = sample({"title": "t", "card": "own.dat"}, defaults=defaults)
    assert own.card == FilePathField("own.dat")


def test_lists_and_mappings_of_the_two_are_combined() -> None:
    defaults = Sample.defaults_from_dict(
        {"tags": ["x"], "options": {"a": 1, "b": 2}, "cuts": {"6": 1}}
    )
    made = sample(
        {"title": "t", "tags": ["y"], "options": {"b": 3}, "cuts": {"25": 2}},
        defaults=defaults,
    )
    assert made.tags == ("x", "y")
    assert made.options == {"a": 1, "b": 3}
    assert made.cuts == {6: 1.0, 25: 2.0}
    assert defaults["options"] == {"a": 1, "b": 2}


def test_two_lists_are_joined_with_the_shared_one_first() -> None:
    class Cards(Schema):
        cards: list[Path] = field(default_factory=list)

    defaults = Cards.defaults_from_dict({"cards": ["common.card"]})
    made = Cards.from_dict({"cards": ["own.card"]}, defaults=defaults)
    assert made.cards == [Path("common.card"), Path("own.card")]
    assert defaults["cards"] == [Path("common.card")]


def test_an_empty_value_counts_as_not_given_where_none_is_a_value() -> None:
    defaults = Sample.defaults_from_dict({"limit": 7})
    assert sample({"title": "t", "limit": None}, defaults=defaults).limit == 7
    assert sample({"title": "t", "limit": None}).limit is None
    with pytest.raises(
        ValueError, match="^`samples.a.count` must be an integer, got None$"
    ):
        sample({"title": "t", "count": None})
    with pytest.raises(
        ValueError, match="^`samples.a.data_dir` must be a string, got None$"
    ):
        sample({"title": "t", "data_dir": None})


def test_a_required_field_that_may_be_none_takes_an_empty_value() -> None:
    class Cut(Schema):
        threshold: float | None

    assert Cut.from_dict({"threshold": None}).threshold is None
    assert Cut.from_dict({"threshold": 2}).threshold == 2.0
    with pytest.raises(ValueError, match="lacks the required key `threshold`"):
        Cut.from_dict({})


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"title": "t"}, "`common.title` must be supplied by each entry"),
        ({"name": "a"}, "`common.name` must be supplied by each entry"),
        ({"colour": 1}, "`common` has an unknown key `colour`"),
        ({"count": "many"}, "`common.count` must be an integer, got 'many'"),
        ("x", "`common` must be a mapping, got 'x'"),
    ],
)
def test_a_shared_mapping_takes_only_the_fields_that_have_a_default(
    values: object, message: str
) -> None:
    with pytest.raises(ValueError) as caught:
        Sample.defaults_from_dict(values, place="common")
    assert str(caught.value) == message


def test_a_subclass_adds_fields_to_those_of_its_base() -> None:
    class Weighted(Detector):
        scale: float = 1.0

    names = [each.name for each in dataclasses.fields(Weighted)]
    assert names == ["card", "pileup", "scale"]
    weighted = Weighted.from_dict({"card": "c.tcl", "scale": 2}, place="detector")
    assert (weighted.pileup, weighted.scale) == (0, 2.0)
    assert [each.name for each in dataclasses.fields(Detector)] == ["card", "pileup"]


class Order(Schema):
    """A schema whose fields name a class defined after it."""

    item: "Item"
    spare: "Item | None" = None


class Item(Schema):
    count: int = 0


def test_a_field_may_name_a_class_defined_after_its_schema() -> None:
    order = Order.from_dict({"item": {"count": 2}})
    assert (order.item, order.spare) == (Item(count=2), None)
    with pytest.raises(ValueError, match=r"^`item.count` must be an integer, got '2'$"):
        Order.from_dict({"item": {"count": "2"}})


def test_a_schema_class_works_out_the_types_of_its_fields_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_classes: list[type] = []
    split_types: list[Any] = []
    type_hints = schema_module._type_hints
    without_none = schema_module._without_none

    def recorded(cls: type[Schema]) -> dict[str, Any]:
        read_classes.append(cls)
        return type_hints(cls)

    def recorded_split(value_type: Any) -> tuple[Any, bool]:
        split_types.append(value_type)
        return without_none(value_type)

    monkeypatch.setattr(schema_module, "_type_hints", recorded)
    monkeypatch.setattr(schema_module, "_without_none", recorded_split)

    class Counted(Schema):
        count: int = 0

    class Labelled(Counted):
        label: str | None = None

    Counted(count=1)
    Counted.from_dict({"count": 2})
    assert Labelled.from_dict({"count": 3, "label": None}) == Labelled(count=3)
    with pytest.raises(ValueError, match=r"^`label` must be a string, got 4$"):
        Labelled(label=4)
    assert read_classes == [Counted, Labelled]
    assert split_types == [int, int, str | None]


def test_a_subclass_may_refuse_none_where_its_base_accepts_it() -> None:
    class Limit(Schema):
        value: float | None = None

    class RequiredLimit(Limit):
        value: float = 1.0

    assert Limit.from_dict({"value": None}).value is None
    with pytest.raises(ValueError, match=r"^`value` must be a number, got None$"):
        RequiredLimit.from_dict({"value": None})
    assert Limit.from_dict({"value": 2}).value == 2.0


class _SameName(type):
    """A metaclass under which two classes of one name are equal."""

    def __eq__(cls, other: object) -> bool:
        return isinstance(other, _SameName) and cls.__name__ == other.__name__

    def __hash__(cls) -> int:
        return hash(cls.__name__)


def test_a_schema_class_reads_the_types_of_its_own_fields() -> None:
    whole = _SameName("Box", (Schema,), {"__annotations__": {"value": int}})
    text = _SameName("Box", (Schema,), {"__annotations__": {"value": str}})
    assert whole == text
    assert whole.from_dict({"value": 1}).value == 1
    with pytest.raises(ValueError, match=r"^`value` must be a string, got 2$"):
        text.from_dict({"value": 2})


def test_the_field_types_of_a_schema_class_go_with_the_class() -> None:
    class Temporary(Schema):
        count: int = 0

    Temporary.from_dict({"count": 1})
    reference = weakref.ref(Temporary)
    del Temporary
    gc.collect()
    assert reference() is None


class Loose(Schema, check_types=False):
    """A schema class that keeps a value that is not of the type of its field."""

    title: str
    count: int = 0
    weight: float = field(default=1.0, validators=[not_negative])
    tags: tuple[str, ...] = ()
    card: FilePathField | None = None
    detector: Detector | None = None


def test_unknown_keys_that_read_alike_are_named_apart() -> None:
    values: dict[Any, Any] = {"title": "t", 1: "a", "1": "b"}
    with pytest.raises(ValueError, match="^The file has unknown keys `1` and 1$"):
        Loose.from_dict(values)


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
    assert read.card == FilePathField("run.dat")
    assert isinstance(read.detector, Detector)
    with pytest.raises(ValueError, match="^The file lacks the required key `title`$"):
        Loose.from_dict({})
    with pytest.raises(ValueError, match="^The file has an unknown key `colour`$"):
        Loose.from_dict({"title": "t", "colour": 1})
    with pytest.raises(ValueError, match="^`weight` must not be negative, got -1$"):
        Loose.from_dict({"title": "t", "weight": -1})
    with pytest.raises(ValueError, match="`detector.pileup` must be an integer"):
        Loose.from_dict({"title": "t", "detector": {"card": "c", "pileup": "x"}})


def test_a_subclass_keeps_the_option_of_its_base_unless_it_states_its_own() -> None:
    class StillLoose(Loose):
        extra: int = 0

    class Strict(Loose, check_types=True):
        extra: int = 0

    assert StillLoose(title="t", extra="1").extra == "1"  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="^`extra` must be an integer, got '1'$"):
        Strict(title="t", extra="1")  # type: ignore[arg-type]
    assert convert("3", int, check_types=False) == "3"
    assert convert(3, float, check_types=False) == 3.0


class Run(Schema):
    """A schema whose fields take their defaults from the object."""

    source: str
    title: str = field(default_factory=lambda run: run.source.upper())
    weight: float = field(default_factory=lambda run: len(run.source))
    label: str = field(default_factory=lambda run: f"{run.title} ({run.weight:g})")


def test_a_factory_of_one_argument_takes_the_object() -> None:
    run = Run(source="signal")
    assert (run.title, run.weight, run.label) == ("SIGNAL", 6.0, "SIGNAL (6)")
    assert isinstance(run.weight, float)
    assert Run(source="signal", title="given").label == "given (6)"
    assert Run.from_dict({"source": "bkg", "weight": 2}).weight == 2.0
    assert Run.from_dict({"source": "bkg"}).title == "BKG"
    assert Run.from_dict({"source": "bkg"}) == Run(source="bkg")


def test_a_factory_without_an_argument_takes_nothing() -> None:
    def default_tags(prefix: str = "tag") -> list[str]:
        return [prefix]

    class Plain(Schema):
        counts: dict[str, int] = field(default_factory=dict)
        names: list[str] = field(default_factory=list)
        tags: list[str] = field(default_factory=default_tags)

    assert Plain() == Plain(counts={}, names=[], tags=["tag"])


def test_a_factory_cannot_read_a_field_whose_factory_comes_after_it() -> None:
    class Flags(Schema):
        active: bool = field(default_factory=lambda flags: bool(flags.enabled))
        enabled: bool = field(default_factory=lambda flags: False)

    class Cycle(Schema):
        left: int = field(default_factory=lambda cycle: cycle.right)
        right: int = field(default_factory=lambda cycle: cycle.left)

    assert not Flags(enabled=False).active
    assert Cycle(left=3).right == 3
    message = 'The field "{}" of {} is read before its default factory has run'
    with pytest.raises(TypeError, match=message.format("enabled", "Flags")):
        Flags()
    with pytest.raises(TypeError, match=message.format("right", "Cycle")):
        Cycle.from_dict({})


def test_a_factory_cannot_read_the_default_of_a_base_class_in_place_of_its_own() -> (
    None
):
    class Parent(Schema):
        label: str = field(default_factory=lambda parent: f"title {parent.title}")
        title: str = "base"

    class Child(Parent):
        title: str = field(default_factory=lambda child: "child")

    assert Parent().label == "title base"
    with pytest.raises(TypeError, match='The field "title" of Child is read before'):
        Child()


def test_a_factory_runs_only_for_a_field_that_is_not_given() -> None:
    calls: list[str] = []

    class Named(Schema):
        title: str = field(default_factory=lambda named: named.make_title())
        name: str = field(converter=lambda value, place: value.strip())

        def make_title(self) -> str:
            calls.append(self.name)
            return self.name.upper()

    named = Named.from_dict({"name": " abc "})
    assert named.title == "ABC"
    assert Named(name="a", title="given").title == "given"
    assert (
        Named.from_dict({"name": "b"}, defaults={"title": "shared"}).title == "shared"
    )
    changed = dataclasses.replace(named, name="changed")
    assert (changed.title, calls) == ("ABC", ["abc"])
    assert changed.default_value("title") == "CHANGED"


def test_a_value_that_a_factory_gives_is_checked_as_a_given_one() -> None:
    class Wrong(Schema):
        count: int = field(default_factory=lambda wrong: "many")

    with pytest.raises(ValueError, match="^`count` must be an integer, got 'many'$"):
        Wrong()


def test_a_subclass_inherits_a_default_or_declares_the_field_again() -> None:
    class Inherited(Run):
        extra: int = 0

    class Replaced(Run):
        title: str = field(default_factory=lambda run: "replaced")

    assert Inherited(source="a").title == "A"
    assert Replaced(source="a").label == "replaced (1)"


def test_a_field_set_by_the_object_itself_cannot_take_its_default_from_it() -> None:
    with pytest.raises(TypeError, match="^A field that an object is made without "):

        class Unset(Schema):
            a: str = field(init=False, default_factory=lambda unset: "a")


def test_the_default_of_a_field_is_given_for_the_object_as_it_is() -> None:
    run = Run(source="signal", title="given", weight=1)
    assert run.default_value("title") == "SIGNAL"
    assert run.default_value("weight") == 6.0
    assert run.default_value("label") == "given (1)"
    assert run.default_value("source") is dataclasses.MISSING

    class Counted(Schema):
        count: int = 3
        names: list[str] = field(default_factory=list)

    assert (Counted().default_value("count"), Counted().default_value("names")) == (
        3,
        [],
    )


def test_a_field_may_be_positional_or_set_by_the_object_itself() -> None:
    class Owned(Schema):
        owner: str = field(kw_only=False, metadata={"recorded": False})
        size: int = 0
        cache: dict[str, int] = field(init=False, repr=False, compare=False)

        def __post_init__(self) -> None:
            super().__post_init__()
            object.__setattr__(self, "cache", {"size": self.size})

    owned = Owned("me", size=2)
    assert (owned.owner, owned.cache) == ("me", {"size": 2})
    assert repr(owned).endswith("Owned(owner='me', size=2)")
    assert dataclasses.fields(Owned)[0].metadata["recorded"] is False
    assert Owned.from_dict({"owner": "you"}).cache == {"size": 0}
    with pytest.raises(ValueError, match="^The file has an unknown key `cache`$"):
        Owned.from_dict({"owner": "you", "cache": {}})


class Packet(Schema):
    """A schema whose field is of a class defined in its body."""

    class Part(Schema):
        count: int

    part: "Part"


def test_an_annotation_may_name_a_class_defined_in_the_class() -> None:
    class Child(Packet):
        pass

    for packet_class in (Packet, Child):
        assert packet_class.from_dict({"part": {"count": 3}}).part.count == 3


class Crate(Schema):
    """A schema whose annotations name a class of its body and a class a method gives."""

    class Part(Schema):
        count: int

    part: "Part"
    code: "Code"  # type: ignore[name-defined]  # noqa: F821

    @classmethod
    def annotation_namespace(cls) -> Mapping[str, Any]:
        return {"Code": int}


def test_an_annotation_may_name_a_class_of_the_body_beside_a_name_a_method_gives() -> (
    None
):
    class Child(Crate):
        pass

    for crate_class in (Crate, Child):
        crate = crate_class.from_dict({"part": {"count": 2}, "code": 1})
        assert (crate.part.count, crate.code) == (2, 1)


@pytest.mark.parametrize("added_names", [{}, {"Code": int}])
def test_a_name_of_the_module_comes_before_an_attribute_of_the_class(
    added_names: dict[str, Any],
) -> None:
    class Counts(Schema):
        counts: "Mapping[str, int]" = field(default_factory=dict)

        @classmethod
        def annotation_namespace(cls) -> dict[str, Any]:
            return added_names

    class Shadowing(Counts):
        Mapping = "an attribute of the class"
        totals: "Mapping[str, int]" = field(default_factory=dict)

    shadowing = Shadowing.from_dict({"counts": {"a": 1}, "totals": {"b": 2}})
    assert (shadowing.counts, shadowing.totals) == ({"a": 1}, {"b": 2})


def test_a_schema_gives_the_type_of_a_field() -> None:
    class Limits(Schema):
        memory: int | None = None
        scales: Mapping[str, float] = field(default_factory=dict)
        cached: str = field(init=False, default="")

    assert Limits.field_type("memory") is int
    assert Limits.field_type("scales") == Mapping[str, float]
    assert Limits.field_type("cached") is str
    with pytest.raises(KeyError, match="Limits has no field 'time'"):
        Limits.field_type("time")


def test_a_value_is_read_as_the_field_reads_it_with_its_place() -> None:
    class Sample(Schema):
        width: int = field(validators=[not_negative])
        tags: tuple[str, ...] = ()
        label: str = field(init=False, default="")

    assert Sample.read_value("tags", ["a"], "samples.a.tags") == ("a",)
    with pytest.raises(ValueError, match=r"^`samples\.a\.width` must not be negative"):
        Sample.read_value("width", -1, "samples.a.width")
    for name in ("label", "height"):
        with pytest.raises(KeyError, match=f"Sample is made with no field '{name}'"):
            Sample.read_value(name, "x", name)


def test_an_annotation_may_name_a_class_that_a_method_gives() -> None:
    class Late(Schema):
        part: "_Part"  # type: ignore[name-defined]  # noqa: F821

        @classmethod
        def annotation_namespace(cls) -> Mapping[str, Any]:
            class _Part(Schema):
                size: int = 0

            return {"_Part": _Part}

    late = Late.from_dict({"part": {"size": 2}})
    assert late.part.size == 2


def test_convert_distinguishes_saved_values_from_configuration() -> None:
    class Cut(Schema):
        limit: float | None = 3.0

    values = {"signal": [{"limit": None}]}
    kind = dict[str, list[Cut]]
    assert convert(values, kind) == {"signal": [Cut()]}
    assert convert(values, kind, record=True) == {"signal": [Cut(limit=None)]}
    assert convert({"signal": [{}]}, kind) == {"signal": [Cut()]}
    with pytest.raises(ValueError, match=r"cuts\.signal\[0\].*limit"):
        convert({"signal": [{}]}, kind, "cuts", record=True)


def test_a_nested_record_keeps_nulls_and_omits_computed_state() -> None:
    class Cut(Schema):
        limit: int | None = 3
        codes: tuple[int, ...] = ()
        state: int = field(init=False, default=7)

    class SampleCut(Schema):
        cut: Cut

    cut = Cut(limit=None, codes=(1, 2))
    record = json.loads(json.dumps(JSONFile.as_json_value(SampleCut(cut=cut))))
    assert record == {"cut": {"limit": None, "codes": [1, 2]}}
    assert SampleCut.read_value("cut", record["cut"], "parameters.cut") == cut
    del record["cut"]["limit"]
    with pytest.raises(ValueError, match="parameters.cut.*required key .limit"):
        SampleCut.read_value("cut", record["cut"], "parameters.cut")


def test_a_nested_record_keeps_explicit_nulls_inside_collections() -> None:
    class Cut(Schema):
        limit: int | None = 3

    class Scan(Schema):
        regions: Mapping[str, list[tuple[Cut, ...]]]

    original = Scan(regions={"central": [(Cut(limit=None),)]})
    record = json.loads(json.dumps(JSONFile.as_json_value(original)))["regions"]
    assert Scan.read_value("regions", record, "parameters.regions") == original.regions
    del record["central"][0][0]["limit"]
    with pytest.raises(
        ValueError, match=r"parameters\.regions\.central\[0\]\[0\].*limit"
    ):
        Scan.read_value("regions", record, "parameters.regions")


class Selection(Schema):
    label: str
    tags: tuple[str, ...] = ()
    cuts: Mapping[str, Mapping[str, int]] = field(
        default_factory=dict, merge=True, validators=[CaseInsensitiveKeys()]
    )


class Analysis(Schema):
    name: str
    selection: Selection = field(flatten=True)
    enabled: bool = True


def test_flat_keys_make_a_nested_object_and_records_keep_the_nesting() -> None:
    values = {"name": "study", "label": "signal", "tags": ["jets"]}
    analysis = Analysis.from_dict(values)
    assert analysis == Analysis(
        name="study", selection=Selection(label="signal", tags=("jets",))
    )
    record = JSONFile.as_json_value(analysis)
    assert record == {
        "name": "study",
        "enabled": True,
        "selection": {"label": "signal", "tags": ["jets"], "cuts": {}},
    }
    assert convert(record, Analysis, record=True) == analysis
    assert Analysis.from_dict(record) == analysis
    assert analysis.to_dict(flatten=False) == record
    assert analysis.to_dict() == {**values, "enabled": True, "cuts": {}}
    with pytest.raises(ValueError, match="required key .selection."):
        convert(analysis.to_dict(), Analysis, record=True)
    with pytest.raises(ValueError, match="required keys.*cuts.*tags"):
        convert({**record, "selection": {"label": "signal"}}, Analysis, record=True)


def test_the_same_field_accepts_either_layout_and_exports_its_preference() -> None:
    class Address(Schema):
        city: str
        country: str = "UK"

    class Person(Schema):
        name: str
        address: Address = field(flatten=True)
        internal: int = field(default=7, init=False)

    flat = {"name": "Ada", "city": "London", "country": "UK"}
    nested = {"name": "Ada", "address": {"city": "London", "country": "UK"}}
    person = Person.from_dict({"name": "Ada", "address": {"city": "London"}})
    assert person == Person.from_dict({"name": "Ada", "city": "London"})
    assert Person.from_dict({"name": "Ada", "address": person.address}) == person
    assert person.to_dict() == person.to_dict(flatten=True) == flat
    assert person.to_dict(flatten=False) == nested
    for mode in (None, True, False):
        values = person.to_dict(flatten=mode)
        assert (
            Person.from_dict(values, flatten=mode) == Person.from_dict(values) == person
        )
    with pytest.raises(ValueError, match="unknown key .address."):
        Person.from_dict(nested, flatten=True)
    with pytest.raises(ValueError, match="unknown keys .city. and .country."):
        Person.from_dict(flat, flatten=False)
    with pytest.raises(ValueError, match="mixes.*address.*city"):
        Person.from_dict({**nested, "city": "London"})
    with pytest.raises(ValueError, match=r"people\.ada\.address\.city"):
        Person.from_dict({"name": "Ada", "address": {"city": 7}}, place="people.ada")


@pytest.mark.parametrize("mode", [None, True, False])
def test_unmarked_children_keep_their_names_in_every_layout(mode: bool | None) -> None:
    class Pair(Schema):
        left: Detector
        right: Detector

    pair = Pair(left=Detector(card="l.tcl"), right=Detector(card="r.tcl"))
    nested = {
        "left": {"card": "l.tcl", "pileup": 0},
        "right": {"card": "r.tcl", "pileup": 0},
    }
    assert pair.to_dict(flatten=mode) == nested
    assert Pair.from_dict(nested, flatten=mode) == pair
    with pytest.raises(ValueError, match="unknown key .pileup."):
        Pair.defaults_from_dict({"pileup": 7}, flatten=mode)


def test_a_strict_layout_reaches_only_marked_fields() -> None:
    class Study(Schema):
        analysis: Analysis

    defaults = Analysis.defaults_from_dict({"tags": ["shared"]}, flatten=True)
    nested = {"name": "a", "selection": {"label": "X"}}
    analysis = Analysis.from_dict(nested, defaults=defaults, flatten=False)
    assert analysis.selection.tags == ("shared",)
    study = Study(analysis=analysis)
    assert study.to_dict(flatten=True) == {"analysis": analysis.to_dict()}
    assert Study.from_dict(study.to_dict(), flatten=True) == study
    assert Study.from_dict(study.to_dict(flatten=False), flatten=False) == study
    with pytest.raises(ValueError, match="analysis.*selection"):
        Study.from_dict({"analysis": nested}, flatten=True)


@pytest.mark.parametrize("mode", [None, True, False])
def test_converters_own_the_input_to_their_fields(mode: bool | None) -> None:
    def detector(value: Any, place: str) -> Detector:
        return value if isinstance(value, Detector) else Detector(card=value["raw"])

    def detectors(value: Any, place: str) -> dict[str, Detector]:
        return {k: detector(v, place) for k, v in value.items()}

    class Setup(Schema):
        primary: Detector = field(converter=detector)
        extras: dict[str, Detector] = field(
            default_factory=lambda: {"d": Detector(card="d.tcl")},
            merge=True,
            converter=detectors,
        )

    raw = {
        "primary": {"raw": "a.tcl"},
        "extras": {"d": {"raw": "edited.tcl"}, "b": {"raw": "b.tcl"}},
    }
    setup = Setup.from_dict(raw, flatten=mode)
    assert setup == Setup(**raw)
    assert setup.primary == Detector(card="a.tcl")
    assert setup.extras == {
        "d": Detector(card="edited.tcl"),
        "b": Detector(card="b.tcl"),
    }


class AnalysisStore(Schema):
    """The converter receives each analysis after merging its partial updates."""

    analyses: Mapping[str, Analysis] = field(
        default_factory=lambda: {
            "a": Analysis(
                name="A", selection=Selection(label="signal", tags=("original",))
            )
        },
        merge=True,
        converter=lambda value, place: convert(value, Mapping[str, Analysis], place),
    )


def test_a_converter_receives_a_merged_child_under_its_field_name() -> None:
    update = {"a": {"label": "control"}}
    original = AnalysisStore()
    changed = AnalysisStore(analyses=update)
    assert changed == AnalysisStore.from_dict({"analyses": update})
    assert changed == dataclasses.replace(original, analyses=update)
    assert changed.analyses["a"].selection == Selection(
        label="control", tags=("original",)
    )
    assert original.analyses["a"].selection.label == "signal"
    assert update == {"a": {"label": "control"}}

    replaced = AnalysisStore.from_dict(
        {"analyses": {"a": Replace({"name": "B", "label": "other"})}}
    )
    assert replaced.analyses["a"].selection == Selection(label="other")
    assert AnalysisStore.from_dict(replaced.to_dict()) == replaced


@pytest.mark.parametrize("shared_mode", [None, True, False])
@pytest.mark.parametrize("local_mode", [None, True, False])
def test_converter_updates_can_use_different_layouts_in_each_layer(
    shared_mode: bool | None, local_mode: bool | None
) -> None:
    common = {"tags": ["shared"]}
    local = {"label": "control"}
    defaults = AnalysisStore.defaults_from_dict(
        {"analyses": {"a": {"selection": common} if shared_mode is False else common}},
        flatten=shared_mode,
    )
    store = AnalysisStore.from_dict(
        {"analyses": {"a": local if local_mode is True else {"selection": local}}},
        defaults=defaults,
        flatten=local_mode,
    )
    assert store.analyses["a"] == Analysis(
        name="A", selection=Selection(label="control", tags=("shared",))
    )


def test_a_merged_converter_keeps_custom_keys_alongside_flat_fields() -> None:
    def read(value: Any, place: str) -> dict[str, Analysis]:
        entries = {}
        for key, item in value.items():
            if isinstance(item, Analysis):
                entries[key] = item
                continue
            data = dict(item)
            if "alias" in data:
                data["name"] = data.pop("alias")
            entries[key] = Analysis.from_dict(data)
        return entries

    class Store(Schema):
        analyses: dict[str, Analysis] = field(
            default_factory=lambda: dict(AnalysisStore().analyses),
            converter=read,
            merge=True,
        )

    change = {"alias": "renamed", "label": "control"}
    store = Store.from_dict({"analyses": {"a": change, "b": change}}, flatten=True)
    assert store.analyses["a"].name == store.analyses["b"].name == "renamed"
    assert store.analyses["a"].selection == Selection(
        label="control", tags=("original",)
    )
    assert store.analyses["b"].selection == Selection(label="control")
    assert change == {"alias": "renamed", "label": "control"}


def test_a_converter_cannot_hide_a_wrong_or_mixed_layout() -> None:
    flat = {"name": "B", "label": "control"}
    nested = {"name": "B", "selection": {"label": "control"}}
    for key in ("a", "new"):
        with pytest.raises(ValueError, match=rf"analyses\.{key}.*unknown key .label."):
            AnalysisStore.from_dict({"analyses": {key: flat}}, flatten=False)
        with pytest.raises(
            ValueError, match=rf"analyses\.{key}.*unknown key .selection."
        ):
            AnalysisStore.from_dict({"analyses": {key: nested}}, flatten=True)
        with pytest.raises(
            ValueError, match=rf"analyses\.{key}.*mixes.*selection.*label"
        ):
            AnalysisStore.from_dict({"analyses": {key: {**flat, **nested}}})


def read_analyses(values: Any, place: str) -> dict[str, Analysis]:
    """Read an optional selection by its constructor name."""
    entries = {}
    for key, entry in values.items():
        if isinstance(entry, Analysis):
            entries[key] = entry
        else:
            selection = entry.get("selection", {"label": "default"})
            entries[key] = Analysis(name=entry["name"], selection=selection)
    return entries


def test_a_whole_replacement_groups_flat_keys_and_skips_the_factory() -> None:
    def unused() -> dict[str, Analysis]:
        raise AssertionError("A replacement must skip the default factory")

    class Store(Schema):
        analyses: dict[str, Analysis] = field(
            default_factory=unused, merge=True, converter=read_analyses
        )

    values = Replace({"a": {"name": "A", "label": "control"}})
    expected = Store.from_dict({"analyses": values})
    assert expected.analyses["a"].selection.label == "control"
    assert Store(analyses=values) == expected
    assert dataclasses.replace(expected, analyses=values) == expected
    assert Store.from_dict({}, given={"analyses": values}) == expected
    assert Store(**expected.to_dict()) == expected
    assert values == {"a": {"name": "A", "label": "control"}}


def test_a_flat_default_is_grouped_even_without_an_update() -> None:
    class Store(Schema):
        analyses: dict[str, Analysis] = field(
            default_factory=lambda: {"a": {"name": "A", "label": "signal"}},
            merge=True,
            converter=read_analyses,
        )

    store = Store()
    assert store.analyses["a"].selection.label == "signal"
    assert store.analyses == store.default_value("analyses")
    assert store == Store(analyses={}) == Store.from_dict({})


def test_a_whole_replacement_cannot_hide_a_mixed_layout() -> None:
    class Store(Schema):
        analyses: dict[str, Analysis] = field(
            default_factory=dict, merge=True, converter=read_analyses
        )

    mixed = {"name": "A", "label": "flat", "selection": {"label": "nested"}}
    with pytest.raises(ValueError, match=r"analyses\.a.*mixes.*selection.*label"):
        Store(analyses=Replace({"a": mixed}))


def test_a_mapping_selects_the_only_schema_in_a_union_with_text() -> None:
    def read(values: Any, place: str) -> dict[str, Analysis | str]:
        return {
            key: (
                entry
                if isinstance(entry, str)
                else convert(entry, Analysis, key_path(place, key))
            )
            for key, entry in values.items()
        }

    class Store(Schema):
        analyses: dict[str, Analysis | str] = field(
            default_factory=lambda: dict(AnalysisStore().analyses),
            merge=True,
            converter=read,
        )

    update = {"a": {"label": "control"}, "b": "all"}
    store = Store.from_dict({"analyses": update}, flatten=True)
    assert store == Store(analyses=update)
    assert store.analyses["a"] == Analysis(
        name="A", selection=Selection(label="control", tags=("original",))
    )
    assert store.analyses["b"] == "all"
    with pytest.raises(ValueError, match=r"analyses\.a.*label"):
        Store.from_dict({"analyses": update}, flatten=False)


def test_an_ambiguous_union_leaves_the_mapping_to_the_converter() -> None:
    class Store(Schema):
        entries: dict[str, Analysis | dict[str, str]] = field(
            default_factory=dict, merge=True, converter=lambda values, place: values
        )
        batches: dict[str, list[Analysis] | list[dict[str, str]]] = field(
            default_factory=dict, merge=True, converter=lambda values, place: values
        )

    literals = {"a": {"label": "literal"}}
    assert Store(entries=literals).entries == literals
    assert Store.from_dict({"entries": literals}, flatten=False).entries == literals
    batches = {"a": [literals["a"]]}
    assert Store.from_dict({"batches": batches}, flatten=False).batches == batches


@pytest.mark.parametrize("sequence", [list, tuple])
def test_a_sequence_selects_the_list_in_a_union_with_text(sequence: type) -> None:
    def read(values: Any, place: str) -> dict[str, list[Analysis] | str]:
        result: dict[str, list[Analysis] | str] = {}
        for key, batch in values.items():
            if isinstance(batch, str):
                result[key] = batch
            else:
                result[key] = [
                    item if isinstance(item, Analysis) else Analysis(**item)
                    for item in batch
                ]
        return result

    class Store(Schema):
        batches: dict[str, list[Analysis] | str] = field(
            default_factory=dict, merge=True, converter=read
        )

    rows = sequence([{"name": "A", "label": "signal"}])
    values = {"batches": {"a": rows, "b": "all"}}
    store = Store.from_dict(values, flatten=True)
    assert store.batches == {
        "a": [Analysis(name="A", selection=Selection(label="signal"))],
        "b": "all",
    }
    with pytest.raises(ValueError, match=r"batches\.a\[0\].*label"):
        Store.from_dict(values, flatten=False)


@pytest.mark.parametrize("sequence", [list, tuple])
def test_a_merged_converter_reads_the_elements_of_a_sequence(sequence: type) -> None:
    def read(value: Any, place: str) -> dict[str, tuple[Analysis, ...]]:
        assert type(value["a"]) is sequence
        assert value["a"][0]["selection"] == {"label": "control"}
        return convert(value, dict[str, tuple[Analysis, ...]], place)

    class Store(Schema):
        batches: dict[str, tuple[Analysis, ...]] = field(
            default_factory=dict, merge=True, converter=read
        )

    rows = sequence([{"name": "A", "label": "control"}])
    store = Store.from_dict({"batches": {"a": rows}}, flatten=True)
    assert store.batches["a"][0].selection.label == "control"
    with pytest.raises(ValueError, match=r"batches\.a\[0\].*label"):
        Store.from_dict({"batches": {"a": rows}}, flatten=False)


def test_a_flattened_child_reads_its_own_keys() -> None:
    with pytest.raises(TypeError, match="flatten=True.*converter"):
        field(flatten=True, converter=lambda value, place: value)


@pytest.mark.parametrize("mode", [None, True, False])
def test_layout_does_not_change_sequence_type_checks(mode: bool | None) -> None:
    class LooseGroup(Schema, check_types=False):
        runs: list[Detector]

    class Group(LooseGroup, check_types=True):
        pass

    raw = {"runs": [{"card": 123}]}
    assert LooseGroup.from_dict(raw, flatten=mode).runs == raw["runs"]
    with pytest.raises(ValueError, match=r"samples\.a\.runs\[0\]\.card"):
        Group.from_dict(raw, place=PLACE, flatten=mode)


def test_lenient_sequences_still_check_the_requested_keys() -> None:
    class LooseGroup(Schema, check_types=False):
        runs: list[Analysis]

    flat = {"name": "a", "label": "signal"}
    nested = {"name": "a", "selection": {"label": "signal"}}
    with pytest.raises(ValueError, match=r"runs\[0\].*selection"):
        LooseGroup.from_dict({"runs": [flat]}, flatten=False)
    with pytest.raises(ValueError, match=r"runs\[0\].*selection"):
        LooseGroup.from_dict({"runs": [nested]}, flatten=True)
    with pytest.raises(ValueError, match=r"runs\[0\].*mixes"):
        LooseGroup.from_dict({"runs": [{**flat, **nested}]})


def test_replace_requires_a_merge_field_in_every_layout() -> None:
    class Study(Schema):
        selection: Selection

    value = Replace({"label": "X"})
    for mode in (None, False):
        with pytest.raises(ValueError, match="selection.*merge=True"):
            Analysis.from_dict({"name": "s", "selection": value}, flatten=mode)
        with pytest.raises(ValueError, match="selection.*merge=True"):
            Study.from_dict({"selection": value}, flatten=mode)
        with pytest.raises(ValueError, match="selection.*merge=True"):
            Analysis.defaults_from_dict({"selection": Replace({})}, flatten=mode)


def test_flattening_cannot_overwrite_a_parent_key_from_a_subclass() -> None:
    class NamedSelection(Selection):
        name: str

    value = Analysis(name="study", selection=NamedSelection(name="other", label="x"))
    with pytest.raises(TypeError, match="Cannot flatten NamedSelection as Selection"):
        value.to_dict()


def test_dictionary_export_keeps_a_cleared_mapping_complete() -> None:
    class Options(Schema):
        limits: dict[str, int] = field(default_factory=lambda: {"time": 10}, merge=True)

    empty = Options(limits=Replace({}))
    assert Options.from_dict(empty.to_dict()) == empty
    assert empty.to_dict()["limits"] == {}
    record = json.loads(json.dumps(JSONFile.as_json_value(empty)))
    assert convert(record, Options, record=True) == empty

    class Cut(Schema):
        limit: int | None = 3

    cut = Cut(limit=None)
    assert Cut.from_dict(cut.to_dict()).limit == 3
    assert convert(JSONFile.as_json_value(cut), Cut, record=True) == cut


def test_grouped_fields_keep_their_layout_inside_collections() -> None:
    class Study(Schema):
        runs: list[Analysis]
        samples: dict[str, Analysis]

    value = Analysis.from_dict({"name": "a", "label": "signal", "tags": ["jets"]})
    study = Study(runs=[value], samples={"a": value})
    for mode in (None, True, False):
        values = study.to_dict(flatten=mode)
        assert (
            values["runs"][0] == values["samples"]["a"] == value.to_dict(flatten=mode)
        )
        assert Study.from_dict(values, flatten=mode) == study
        values["runs"][0]["name"] = "changed"
        assert study.runs[0].name == "a"
    with pytest.raises(ValueError, match="selection"):
        Study.from_dict(study.to_dict(), flatten=False)


@pytest.mark.parametrize("mode", [None, False])
def test_structured_defaults_share_only_optional_values(mode: bool | None) -> None:
    defaults = Analysis.defaults_from_dict(
        {"selection": {"tags": ["base"]}}, flatten=mode
    )
    values = {"name": "a", "selection": {"label": "s", "tags": ["local"]}}
    assert Analysis.from_dict(
        values, defaults=defaults, flatten=mode
    ).selection.tags == (
        "base",
        "local",
    )
    with pytest.raises(
        ValueError, match=r"`common\.selection\.label` must be supplied by each entry"
    ):
        Analysis.defaults_from_dict(
            {"selection": {"label": "s"}}, place="common", flatten=mode
        )
    with pytest.raises(ValueError, match="unknown key .selection."):
        Analysis.from_dict(
            values, given={"selection": Selection(label="s")}, flatten=mode
        )


def test_shared_and_local_values_can_choose_different_layouts() -> None:
    flat = Analysis.defaults_from_dict({"tags": ["common"]})
    nested = Analysis.defaults_from_dict({"selection": {"tags": ["common"]}})
    assert flat == nested
    own = {"label": "X", "tags": ["local"]}
    a = Analysis.from_dict({"name": "a", "selection": own}, defaults=flat)
    b = Analysis.from_dict({"name": "a", **own}, defaults=nested)
    assert a == b
    assert a.selection.tags == ("common", "local")
    with pytest.raises(ValueError, match="mixes.*selection.*tags"):
        Analysis.defaults_from_dict({"selection": {}, "tags": []})
    with pytest.raises(ValueError, match="selection.*must be a mapping"):
        Analysis.from_dict({"name": "a", "selection": None})


def test_flat_keys_share_only_optional_fields_and_keep_child_merge_rules() -> None:
    defaults = Analysis.defaults_from_dict(
        {"tags": ["common"], "cuts": {"Pt": {"low": 5, "high": 10}}, "enabled": False}
    )
    own = {"name": "study", "label": "X", "tags": ["local"], "cuts": {"Pt": {"low": 7}}}
    analysis = Analysis.from_dict(own, defaults=defaults)
    assert not analysis.enabled
    assert analysis.selection.tags == ("common", "local")
    assert analysis.selection.cuts == {"Pt": {"low": 7, "high": 10}}
    cleared = Analysis.from_dict(
        {**own, "cuts": {"Pt": Replace({})}}, defaults=defaults
    )
    assert cleared.selection.cuts == {"Pt": {}}
    other = Analysis.from_dict({"name": "next", "label": "Y"}, defaults=defaults)
    assert other.selection.cuts == {"Pt": {"low": 5, "high": 10}}
    with pytest.raises(
        ValueError, match=r"^`common\.label` must be supplied by each entry"
    ):
        Analysis.defaults_from_dict({"label": "X"}, place="common")


def test_flat_keys_keep_the_location_in_the_source_mapping() -> None:
    with pytest.raises(ValueError, match=r"^`samples\.a\.label` must be a string"):
        Analysis.from_dict({"name": "a", "label": 1}, place=PLACE)
    with pytest.raises(ValueError, match=r"^`common\.tags` must be a list"):
        Analysis.defaults_from_dict({"tags": "jets"}, place="common")
    with pytest.raises(ValueError) as error:
        Analysis.from_dict({"name": "a", "lable": "X"}, place=PLACE)
    assert str(error.value) == (
        "`samples.a` lacks the required key `label`, and has an unknown key `lable`"
    )


def test_given_fields_reserve_their_flat_keys() -> None:
    selection = Selection(label="X")
    given = {"selection": selection}
    assert Analysis.from_dict({"name": "a"}, given=given).selection is selection
    with pytest.raises(ValueError, match="unknown keys .label. and .tags."):
        Analysis.from_dict({"name": "a", "label": "Y", "tags": []}, given=given)


@pytest.mark.parametrize("key", ["label", "tags"])
def test_given_accepts_only_constructor_fields(key: str) -> None:
    with pytest.raises(TypeError, match=rf"^given has an unknown field `{key}`"):
        Analysis.from_dict({"name": "a"}, given={key: "X"})


def test_partial_updates_use_the_flat_keys_of_an_inherited_object() -> None:
    class Study(Schema):
        analysis: Analysis = field(flatten=True)

    study = Study.from_dict({"name": "a", "label": "signal", "tags": ["jets"]})

    class Plan(Schema):
        studies: dict[str, Study] = field(
            default_factory=lambda: {"a": study}, merge=True
        )

    update = {"a": {"enabled": False, "label": "control"}}
    plan = Plan(studies=update)
    assert plan == Plan.from_dict({"studies": update})
    defaults = Plan.defaults_from_dict({"studies": {"a": {"label": "selection"}}})
    local = {"studies": {"a": {"analysis": {"enabled": False}}}}
    combined = Plan.from_dict(local, defaults=defaults)
    assert combined.studies["a"].analysis.selection.label == "selection"
    assert not combined.studies["a"].analysis.enabled
    structured = {
        "a": {"analysis": {"enabled": False, "selection": {"label": "control"}}}
    }
    assert plan == Plan(studies=structured) == Plan.from_dict({"studies": structured})
    for mode in (None, True, False):
        assert Plan.from_dict(plan.to_dict(flatten=mode), flatten=mode) == plan
    with pytest.raises(ValueError, match="mixes.*analysis.*label"):
        Plan(studies={"a": {"analysis": {"name": "b"}, "label": "X"}})
    with pytest.raises(ValueError, match=r"studies\.a\.analysis.*merge=True"):
        Plan(studies={"a": {"analysis": Replace({"name": "b", "label": "Y"})}})
    assert plan.studies["a"].analysis == Analysis(
        name="a", enabled=False, selection=Selection(label="control", tags=("jets",))
    )
    assert study.analysis.selection.label == "signal"
    record = JSONFile.as_json_value(plan)
    assert record["studies"]["a"]["analysis"]["selection"]["label"] == "control"
    assert convert(record, Plan, record=True) == plan
    with pytest.raises(ValueError, match="required key .label."):
        Plan(studies={"a": Replace({"name": "replacement"})})


def test_a_merged_entry_keeps_the_requested_layout_in_its_collections() -> None:
    class Study(Schema):
        runs: list[Analysis]

    class Plan(Schema):
        studies: dict[str, Study] = field(default_factory=dict, merge=True)

    flat = {"studies": {"a": {"runs": [{"name": "a", "label": "signal"}]}}}
    plan = Plan.from_dict(flat)
    assert Plan.from_dict(plan.to_dict(flatten=False), flatten=False) == plan
    with pytest.raises(ValueError, match=r"studies\.a\.runs\[0\].*selection"):
        Plan.from_dict(flat, flatten=False)


def test_flattening_composes_and_supplies_an_empty_child_its_defaults() -> None:
    class Count(Schema):
        size: int = 2

    class Row(Schema):
        analysis: Analysis = field(flatten=True)
        count: Count = field(flatten=True)

    row = Row.from_dict({"label": "signal", "name": "a"})
    assert row.analysis.selection.label == "signal"
    assert row.count == Count(size=2)
    with pytest.raises(ValueError, match=r"^`samples\.a\.size` must be an integer"):
        Row.from_dict({"label": "signal", "name": "a", "size": "2"}, place=PLACE)


def test_a_flat_key_has_only_one_owner() -> None:
    class Conflict(Analysis):
        label: str

    class Pair(Schema):
        left: Selection = field(flatten=True)
        right: Selection = field(flatten=True)

    for cls in (Conflict, Pair):
        for mode in (None, True, False):
            with pytest.raises(TypeError, match="conflicting.*label"):
                cls.from_dict({}, flatten=mode)
            with pytest.raises(TypeError, match="conflicting.*label"):
                cls.defaults_from_dict({}, flatten=mode)


@pytest.mark.parametrize(
    "kind", [int, Selection | None, Selection | Analysis, list[Selection]]
)
def test_a_flat_field_needs_one_concrete_schema(kind: Any) -> None:
    class Invalid(Schema):
        choice: kind = field(flatten=True)

    with pytest.raises(TypeError, match="Invalid.choice.*concrete schema"):
        Invalid.from_dict({})


@pytest.mark.parametrize(
    "options", [{"default": None}, {"default_factory": dict}, {"init": False}]
)
def test_a_flat_field_is_required(options: dict[str, Any]) -> None:
    with pytest.raises(TypeError, match="required constructor field"):
        field(flatten=True, **options)


def test_a_cycle_of_flattened_fields_has_no_finite_input() -> None:
    class Node(Schema):
        child: "Node" = field(flatten=True)

        @classmethod
        def annotation_namespace(cls) -> Mapping[str, Any]:
            return {"Node": cls}

    with pytest.raises(TypeError, match="recursive field Node.child"):
        Node.from_dict({})


def test_a_required_block_inherits_defaults_but_still_needs_its_own_fields() -> None:
    class Setup(Schema):
        detector: Detector

    common = Setup.defaults_from_dict({"detector": {"pileup": 10}})
    values = {"detector": {"card": "a.tcl"}}
    assert Setup.from_dict(values, defaults=common).detector == Detector(
        card="a.tcl", pileup=10
    )
    with pytest.raises(ValueError, match=r"samples\.a.*required key `detector`"):
        Setup.from_dict({}, place=PLACE, defaults=common)
    with pytest.raises(ValueError, match=r"samples\.a\.detector.*required key `card`"):
        Setup.from_dict({"detector": {}}, place=PLACE, defaults=common)
    with pytest.raises(
        ValueError, match=r"`common\.detector\.card` must be supplied by each entry"
    ):
        Setup.defaults_from_dict({"detector": values["detector"]}, place="common")
    with pytest.raises(ValueError, match=r"common\.detector.*must be a mapping"):
        Setup.defaults_from_dict({"detector": Detector(card="a.tcl")}, place="common")


def test_shared_settings_apply_only_to_an_explicit_nested_mapping() -> None:
    class Options(Schema):
        limit: int = 1

    class Setup(Schema):
        options: Options | None = None

    defaults = Setup.defaults_from_dict({"options": {"limit": 5}})
    assert Setup.from_dict({}, defaults=defaults).options is None
    assert Setup.from_dict({"options": None}, defaults=defaults).options is None
    assert Setup.from_dict({"options": {}}, defaults=defaults).options == Options(
        limit=5
    )
    own = Options(limit=2)
    assert Setup.from_dict({"options": own}, defaults=defaults).options is own
    assert Setup.from_dict({}, defaults=defaults, given={"options": own}).options is own
    with pytest.raises(ValueError, match=r"common\.options\.limit.*integer"):
        Setup.defaults_from_dict({"options": {"limit": "bad"}}, place="common")


def test_shared_defaults_follow_nested_and_flattened_fields_in_both_directions() -> (
    None
):
    class Study(Schema):
        analysis: Analysis

    class Run(Schema):
        study: Study = field(flatten=True)

    common = Run.defaults_from_dict(
        {"analysis": {"tags": ["base"], "cuts": {"Pt": {"low": 1, "high": 5}}}},
        flatten=True,
    )
    local = {"label": "a", "tags": ["own"], "cuts": {"Pt": {"low": 2}}}
    entry = {"study": {"analysis": {"name": "A", "selection": local}}}
    run = Run.from_dict(entry, defaults=common, flatten=False)
    assert run.study.analysis.selection == Selection(
        label="a", tags=("base", "own"), cuts={"Pt": {"low": 2, "high": 5}}
    )
    local["cuts"] = {"Pt": Replace({})}
    assert Run.from_dict(entry, defaults=common).study.analysis.selection.cuts == {
        "Pt": {}
    }
    other = Run.from_dict({"analysis": {"name": "B", "label": "b"}}, defaults=common)
    assert other.study.analysis.selection.cuts == {"Pt": {"low": 1, "high": 5}}
    with pytest.raises(
        ValueError, match=r"`common\.analysis\.label` must be supplied by each entry"
    ):
        Run.defaults_from_dict({"analysis": {"label": "x"}}, place="common")
    with pytest.raises(ValueError, match=r"common\.analysis.*mixes"):
        Run.defaults_from_dict(
            {"analysis": {"tags": [], "selection": {}}}, place="common"
        )
    with pytest.raises(ValueError, match=r"common\.analysis.*merge=True"):
        Run.defaults_from_dict({"analysis": Replace({})}, place="common")


def test_a_parent_validator_sees_the_merged_child_at_its_input_path() -> None:
    def check(detector: Detector) -> None:
        if detector.pileup > 20:
            raise ValueError("allows at most 20 interactions")

    class Setup(Schema):
        detector: Detector = field(validators=[check])

    defaults = Setup.defaults_from_dict({"detector": {"pileup": 30}})
    with pytest.raises(ValueError, match=r"samples\.a\.detector.*at most 20"):
        Setup.from_dict({"detector": {"card": "a.tcl"}}, defaults=defaults, place=PLACE)


def test_recursive_defaults_stop_at_the_last_supplied_block() -> None:
    class Node(Schema):
        value: int = 0
        child: "Node | None" = None

        @classmethod
        def annotation_namespace(cls) -> Mapping[str, Any]:
            return {"Node": cls}

    defaults = Node.defaults_from_dict({"child": {"value": 1, "child": {"value": 2}}})
    assert Node.from_dict({"child": {}}, defaults=defaults) == Node(child=Node(value=1))
    assert Node.from_dict({"child": {"child": {}}}, defaults=defaults) == Node(
        child=Node(value=1, child=Node(value=2))
    )


def test_a_converter_owns_the_mapping_of_a_nested_field() -> None:
    def read(value: Any, place: str) -> Detector:
        if isinstance(value, Detector):
            return value
        return Detector(card=value["file"])

    class Setup(Schema):
        detector: Detector | None = field(default=None, converter=read)

    defaults = Setup.defaults_from_dict({"detector": {"file": "a.tcl"}})
    assert Setup.from_dict({}, defaults=defaults).detector == Detector(card="a.tcl")


def test_an_ordinary_nested_field_inherits_its_shared_value() -> None:
    class Setup(Schema):
        detector: Detector | None = None

    detector = Detector(card="events.tcl", pileup=10)
    defaults = Setup.defaults_from_dict({"detector": detector})
    assert Setup.from_dict({}, defaults=defaults).detector == detector
    own = Setup.from_dict({"detector": {"card": "own.tcl"}}, defaults=defaults)
    assert own.detector == Detector(card="own.tcl")


def test_a_record_names_the_element_whose_fields_disagree() -> None:
    class Bounds(Schema):
        low: int
        high: int

        def validate(self) -> None:
            if self.low > self.high:
                raise ValueError("low exceeds high")

    class Scan(Schema):
        ranges: list[Bounds]

    with pytest.raises(ValueError, match=r"parameters\.ranges\[0\].*low exceeds high"):
        Scan.read_value("ranges", [{"low": 4, "high": 1}], "parameters.ranges")


def test_a_collection_records_only_its_declared_schema() -> None:
    class Cut(Schema):
        limit: int

    class NamedCut(Cut):
        name: str

    class Selection(Schema):
        cuts: Mapping[str, tuple[Cut | None, ...]]

    cut = NamedCut(limit=3, name="tight")
    with pytest.raises(TypeError, match="Cannot record NamedCut as Cut"):
        JSONFile.as_json_value(Selection(cuts={"all": (None, cut)}))
    assert JSONFile.as_json_value(Selection(cuts={"all": (None, Cut(limit=3))})) == {
        "cuts": {"all": [None, {"limit": 3}]}
    }


def test_a_converter_receives_the_complete_saved_mapping() -> None:
    class Cut(Schema):
        limit: int | None = 5

    class Scan(Schema):
        cut: Cut = field(converter=lambda value, place: Cut(**value))
        cuts: list[Cut] = field(
            converter=lambda value, place: [Cut(**v) for v in value]
        )

    assert Scan.read_value("cut", {"limit": None}, "parameters.cut") == Cut(limit=None)
    assert Scan.read_value("cuts", [{"limit": 3}], "parameters.cuts") == [Cut(limit=3)]
    with pytest.raises(ValueError, match=r"parameters\.cut.*required key .limit"):
        Scan.read_value("cut", {}, "parameters.cut")
    with pytest.raises(ValueError, match=r"parameters\.cuts\[1\].*required key .limit"):
        Scan.read_value("cuts", [{"limit": 3}, {}], "parameters.cuts")


def test_saved_collections_check_only_unambiguous_schema_keys() -> None:
    class Request(Schema):
        selected: dict[str, tuple[Analysis | None, ...]] | str = field(
            converter=lambda value, place: value
        )
        free: Analysis | dict[str, str] = field(converter=lambda value, place: value)

    assert Request.read_value("selected", "auto", "selected") == "auto"
    assert Request.read_value("free", {"key": "value"}, "free") == {"key": "value"}
    value = {"sample": [None, {"name": "A", "enabled": True, "selection": {}}]}
    with pytest.raises(
        ValueError, match=r"selected\.sample\[1\]\.selection.*required keys"
    ):
        Request.read_value("selected", value, "selected")
    value["sample"][1]["selection"] = {"label": "signal", "tags": [], "cuts": {}}
    assert Request.read_value("selected", value, "selected") == value


def test_a_schema_converter_respects_the_field_type_policy_on_record_reads() -> None:
    class Loose(Schema, check_types=False):
        detector: Detector = field(converter=lambda value, place: value)

    assert Loose.read_value("detector", "legacy", "detector") == "legacy"
    with pytest.raises(ValueError, match="required key .pileup."):
        Loose.read_value("detector", {"card": "test.dat"}, "detector")


def test_a_converter_can_restore_a_tuple_and_a_choice_of_mapping_or_text() -> None:
    class Cut(Schema):
        limit: int

    class Selection(Schema):
        pair: tuple[str, Cut] = field(
            converter=lambda value, place: (value[0], convert(value[1], Cut, place))
        )
        cuts: Mapping[str, Cut] | str = field(
            converter=lambda value, place: (
                value
                if isinstance(value, str)
                else convert(value, Mapping[str, Cut], place)
            )
        )

    original = Selection(pair=("signal", Cut(limit=5)), cuts={"loose": Cut(limit=3)})
    record = json.loads(json.dumps(JSONFile.as_json_value(original)))
    assert Selection.read_value("pair", record["pair"], "pair") == original.pair
    assert Selection.read_value("cuts", record["cuts"], "cuts") == original.cuts
    with pytest.raises(ValueError, match=r"pair\[1\].*required key .limit"):
        Selection.read_value("pair", ["signal", {}], "pair")
    with pytest.raises(ValueError, match=r"cuts\.loose.*required key .limit"):
        Selection.read_value("cuts", {"loose": {}}, "cuts")


def test_merging_copies_nested_mappings_and_replaces_other_values() -> None:
    shared = {"a": {"b": {"c": 1}, "d": 2}, "items": [1]}
    changes = {"a": {"b": {"e": 3}}, "items": [2]}
    merged = merge_mappings(shared, changes, {"a": {"d": {"f": 4}}})
    assert merged == {"a": {"b": {"c": 1, "e": 3}, "d": {"f": 4}}, "items": [2]}
    merged["a"]["b"].clear()
    assert shared["a"]["b"] == {"c": 1}
    assert changes["a"]["b"] == {"e": 3}
    assert merge_mappings(shared, {"a": None}, {"a": {"k": 5}})["a"] == {"k": 5}


def test_merging_rejects_a_cycle_but_allows_a_shared_child() -> None:
    child: dict[str, Any] = {"x": 1}
    merged = merge_mappings({"a": child, "b": child})
    assert merged["a"] is not merged["b"]
    child["cycle"] = child
    with pytest.raises(ValueError, match="cyclic mapping"):
        merge_mappings(child)


def test_replacement_resets_one_level_and_later_layers_can_extend_it() -> None:
    original = {"limits": {"cpu": {"hard": 5, "soft": 3}, "ram": 10}}
    reset = {"limits": {"cpu": Replace({})}}
    result = merge_mappings(original, reset, {"limits": {"cpu": {"soft": 2}}})
    assert result == {"limits": {"cpu": {"soft": 2}, "ram": 10}}
    assert original["limits"]["cpu"] == {"hard": 5, "soft": 3}
    assert reset["limits"]["cpu"] == {}
    assert merge_mappings(original, Replace({})) == {}


def test_a_mapping_field_honours_nested_replacements_through_all_layers() -> None:
    class Worker(Schema):
        limits: dict[str, dict[str, int]] = field(
            default_factory=lambda: {"cpu": {"hard": 5, "soft": 3}, "ram": {"gb": 10}},
            merge=True,
        )

    defaults = Worker.defaults_from_dict({"limits": {"cpu": {"soft": 4}}})
    cleared = Worker.from_dict({"limits": {"cpu": Replace({})}}, defaults=defaults)
    assert cleared.limits == {"cpu": {}, "ram": {"gb": 10}}
    reset = Worker.defaults_from_dict({"limits": {"cpu": Replace({"hard": 6})}})
    worker = Worker.from_dict({"limits": {"cpu": {"extra": 2}}}, defaults=reset)
    assert worker.limits["cpu"] == {"hard": 6, "extra": 2}
    assert Worker(limits={"cpu": {}}).limits["cpu"] == {"hard": 5, "soft": 3}
    with pytest.raises(ValueError, match="limits.cpu.hard"):
        Worker(limits={"cpu": Replace({"hard": "many"})})


def test_only_opted_in_fields_merge_nested_defaults() -> None:
    class Worker(Schema):
        labels: dict[str, dict[str, int]] = field(default_factory=dict)

    defaults = Worker.defaults_from_dict({"labels": {"cpu": {"hard": 5}}})
    worker = Worker.from_dict({"labels": {"cpu": {"soft": 2}}}, defaults=defaults)
    assert worker.labels == {"cpu": {"soft": 2}}


def test_decimal_strings_match_integers_only_when_asked() -> None:
    assert merge_mappings({25: 1}, {"25": 2}) == {25: 1, "25": 2}
    assert merge_mappings({25: 1}, {"025": 2}, integer_string_keys=True) == {"025": 2}


def test_a_merge_matches_names_exactly() -> None:
    assert merge_mappings({"cpu": 1}, {"CPU": 2}) == {"cpu": 1, "CPU": 2}
    assert Replace({"cpu": 1}) | {"CPU": 2} == {"cpu": 1, "CPU": 2}


def test_names_that_differ_only_in_case_are_one_name() -> None:
    check = CaseInsensitiveKeys()
    check({})
    check({"cpu": {"hard": 1, "HARD": 2}, "ram": 1})
    check({True: 1, "true": 2, 25: 3, "25": 4})
    message = "must use one spelling for each name, but has 'cpu' and 'Cpu'"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        check({"cpu": 1, "ram": 2, "Cpu": 1})
    assert check == CaseInsensitiveKeys()


class Limits(Schema):
    values: Mapping[str, int] = field(
        default_factory=lambda: {"cpu": 3, "ram": 10},
        merge=True,
        validators=[CaseInsensitiveKeys()],
    )

    def _default_place(self, name: str) -> str:
        return f"shared.{name}"


def test_a_field_refuses_two_spellings_of_one_name() -> None:
    assert Limits(values={"cpu": 1}).values == {"cpu": 1, "ram": 10}
    assert Limits(values={"Disk": 1}).values == {"cpu": 3, "ram": 10, "Disk": 1}
    message = "`{}` must use one spelling for each name, but has {!r} and {!r}"
    for values, place, first, second in [
        ({"CPU": 1}, "shared.values", "cpu", "CPU"),
        ({"Disk": 1, "disk": 2}, "values", "Disk", "disk"),
        (Replace({"Disk": 1, "disk": 2}), "values", "Disk", "disk"),
        (Limits().values | {"CPU": 1}, "values", "cpu", "CPU"),
    ]:
        expected = re.escape(message.format(place, first, second))
        with pytest.raises(ValueError, match=f"^{expected}$"):
            Limits(values=values)


@pytest.mark.parametrize("merge", [True, False])
def test_two_spellings_are_refused_before_a_converter_changes_them(merge: bool) -> None:
    def read_limits(value: Any, place: str) -> dict[str, int]:
        if isinstance(value, str):
            return {name: 1 for name in value.split()}
        return {name.lower(): limit for name, limit in value.items()}

    class Worker(Schema):
        limits: Mapping[str, int] = field(
            default_factory=lambda: {"cpu": 3},
            converter=read_limits,
            merge=merge,
            validators=[CaseInsensitiveKeys()],
        )

    assert Worker(limits={"RAM": 1}).limits["ram"] == 1
    with pytest.raises(ValueError, match="'RAM' and 'Ram'"):
        Worker(limits={"RAM": 1, "Ram": 2})
    if merge:
        with pytest.raises(ValueError, match="'cpu' and 'CPU'"):
            Worker(limits={"CPU": 1})
    else:
        assert Worker(limits="cpu ram").limits == {"cpu": 1, "ram": 1}
        with pytest.raises(ValueError, match="'cpu' and 'CPU'"):
            Worker(limits="cpu CPU")


def test_two_spellings_are_reported_where_they_are_written() -> None:
    class Study(Schema):
        limits: Limits = field(default_factory=Limits)

    twice = {"limits": {"values": {"Disk": 1, "disk": 2}}}
    with pytest.raises(ValueError, match=r"^`common\.limits\.values` must use one"):
        Study.defaults_from_dict(twice, place="common")
    defaults = Study.defaults_from_dict({"limits": {"values": {"Disk": 1}}})
    with pytest.raises(ValueError, match=r"^`studies\.a\.limits\.values` must use one"):
        Study.from_dict(twice, defaults=defaults, place="studies.a")

    class Shared(Limits):
        values: Mapping[str, int] = field(
            default_factory=lambda: {"cpu": 3, "CPU": 4},
            merge=True,
            validators=[CaseInsensitiveKeys()],
        )

    for values in ({}, {"ram": 1}):
        with pytest.raises(ValueError, match=r"^`shared\.values` must use one"):
            Shared(values=values)
    assert Shared(values=Replace({"ram": 1})).values == {"ram": 1}


def test_a_shared_replacement_stays_complete_after_a_local_update() -> None:
    class Worker(Schema):
        limits: dict[str, int] = field(
            default_factory=lambda: {"cpu": 3, "ram": 10}, merge=True
        )

    defaults = Worker.defaults_from_dict({"limits": Replace({"cpu": 2})})
    assert Worker.from_dict({"limits": {"cpu": 1}}, defaults=defaults).limits == {
        "cpu": 1
    }


def test_validation_of_a_merged_field_names_the_request() -> None:
    def require_positive(bounds: dict[str, int]) -> None:
        if min(bounds.values()) < 1:
            raise ValueError("must be positive")

    class Worker(Schema):
        limits: dict[str, int] = field(
            default_factory=lambda: {"cpu": 5},
            merge=True,
            validators=[require_positive],
        )

        def _default_place(self, name: str) -> str:
            return f"catalogue.X.{name}"

    with pytest.raises(ValueError, match=r"^`limits` must be positive"):
        Worker(limits={"cpu": -1})


def test_a_mapping_factory_merges_before_validating_and_skips_saved_values() -> None:
    def require_low(values: dict[str, int]) -> None:
        if "low" not in values:
            raise ValueError("needs a lower bound")

    class Range(Schema):
        limits: dict[str, int] = field(
            default_factory=lambda task: {"low": task.start, "high": 10},
            merge=True,
            validators=[require_low],
        )
        start: int = 1

    class Scan(Schema):
        ranges: list[Range]

    change = Range(start=2, limits={"high": 12})
    assert change.limits == {"low": 2, "high": 12}
    assert Range.from_dict({"start": 2, "limits": {"high": 12}}) == change
    assert change.default_value("limits") == {"low": 2, "high": 10}
    exact = Range(limits=Replace({"low": 3}))
    assert exact.limits == {"low": 3}
    assert dataclasses.replace(exact, start=4).limits == {"low": 3}
    assert (
        Range.from_dict(
            {"limits": Replace({"low": 3})}, defaults={"limits": {"high": 5}}
        )
        == exact
    )
    with pytest.raises(ValueError, match="needs a lower bound"):
        Range(limits=Replace({"high": 12}))
    saved = [{"start": 2, "limits": {"low": 3}}]
    restored = Scan.read_value("ranges", saved, "parameters.ranges")
    assert restored[0].limits == {"low": 3}
    with pytest.raises(ValueError, match="needs a lower bound"):
        Range.read_value("limits", {}, "parameters.limits")


def test_replacing_a_mapping_skips_the_factory_and_still_checks_types() -> None:
    defaults = {"units": "s"}

    def labels_for_axis() -> dict[str, str]:
        assert defaults, "A complete mapping should skip the factory"
        return defaults.copy()

    class Axis(Schema):
        labels: dict[str, str] = field(default_factory=labels_for_axis, merge=True)

    assert Axis(labels={}).labels == defaults
    updated = Axis(labels={"name": "time"})
    assert updated.labels == {"units": "s", "name": "time"}
    defaults.clear()
    assert dataclasses.replace(updated).labels == updated.labels
    saved = Axis.read_value("labels", {}, "record.labels")
    assert Axis(labels=saved).labels == {}
    assert Axis(labels=Replace({})).labels == {}
    with pytest.raises(ValueError, match="labels"):
        Axis(labels=Replace({"units": 3}))


@pytest.mark.parametrize("key", [True, False, 1.0, 0.0])
def test_decimal_names_only_match_integers(key: bool | float) -> None:
    name = str(int(key))
    expected = {key: "number", name: "text"}
    assert merge_mappings(expected, integer_string_keys=True) == expected
    assert (
        merge_mappings({key: "number"}, {name: "text"}, integer_string_keys=True)
        == expected
    )


def test_a_partial_update_keeps_the_fields_of_a_nested_schema() -> None:
    class Cut(Schema):
        low: int
        high: int
        width: int = field(default=0, init=False)

    class Sample(Schema):
        cuts: dict[str, Cut] = field(
            default_factory=lambda: {"pt": Cut(low=5, high=9)}, merge=True
        )

    update = {"cuts": {"pt": {"high": 12}}}
    assert Sample.from_dict(update).cuts == {"pt": Cut(low=5, high=12)}
    assert Sample(**update).cuts == {"pt": Cut(low=5, high=12)}
    with pytest.raises(ValueError, match="low"):
        Sample(cuts={"pt": Replace({"high": 12})})


def test_a_null_default_accepts_an_update_without_changing_omitted_values() -> None:
    class Options(Schema):
        limits: dict[str, int] | None = field(default_factory=lambda: None, merge=True)

    assert Options().limits is None
    assert Options(limits=None).limits is None
    assert Options(limits={}).limits == {}
    assert Options.from_dict({"limits": {"time": 1}}).limits == {"time": 1}


def test_a_field_converter_receives_a_complete_mapping() -> None:
    calls = []

    def bounds(value: dict[str, int], place: str) -> dict[str, int]:
        calls.append(value)
        if value["low"] > value["high"]:
            raise ValueError("low exceeds high")
        return value

    class Range(Schema):
        limits: dict[str, int] = field(
            default_factory=lambda: {"low": 1}, converter=bounds, merge=True
        )

        def _default_place(self, name: str) -> str:
            return f"catalogue.X.{name}"

    assert Range.from_dict({"limits": {"high": 4}}).limits == {"low": 1, "high": 4}
    assert calls == [{"low": 1, "high": 4}]
    with pytest.raises(ValueError, match="low exceeds high"):
        Range(limits={"high": 0})
    assert calls[-1] == {"low": 1, "high": 0}


def test_a_merge_reports_the_full_key_path_of_the_bad_layer() -> None:
    class Options(Schema):
        settings: dict[str, Any] = field(
            default_factory=dict, merge=True, integer_string_keys=True
        )

    duplicate = {"settings": {"a.b": {25: 1, "25": 2}}}
    with pytest.raises(
        ValueError, match=r"^" + re.escape('`processes.X.settings."a.b"`')
    ):
        Options.from_dict({"settings": {}}, defaults=duplicate, place="processes.X")
    with pytest.raises(ValueError, match=re.escape('`common.settings."a.b"`')):
        Options.defaults_from_dict(duplicate, place="common")


def test_replacement_on_a_field_without_merge_is_explicitly_refused() -> None:
    class Options(Schema):
        settings: dict[str, int] = field(default_factory=dict)

    with pytest.raises(ValueError, match="settings.*merge=True"):
        Options.from_dict(
            {"settings": Replace({"c": 3})}, defaults={"settings": {"a": 1}}
        )


def test_string_key_conversion_cannot_silently_drop_a_value() -> None:
    class Options(Schema):
        cuts: dict[str, dict[str, int]] = field(
            default_factory=lambda: {"25": {"low": 1, "high": 5}}, merge=True
        )

    with pytest.raises(ValueError, match="cuts.*25"):
        Options(cuts={25: {"low": 3}})
    with pytest.raises(ValueError, match="cuts.*25"):
        Options(cuts={25: {"low": 3}, "25": {"high": 7}})

    class Codes(Schema):
        cuts: dict[str, dict[str, int]] = field(
            default_factory=lambda: {"25": {"low": 1, "high": 5}},
            merge=True,
            integer_string_keys=True,
        )

    assert Codes(cuts={25: {"low": 3}}).cuts == {"25": {"low": 3, "high": 5}}


def test_a_bad_typed_update_names_the_argument_without_a_converter() -> None:
    class Options(Schema):
        limits: dict[str, int] = field(default_factory=lambda: {"cpu": 4}, merge=True)

        def _default_place(self, name: str) -> str:
            return f"catalogue.X.{name}"

    with pytest.raises(ValueError, match=r"^`limits\.memory` must be an integer"):
        Options(limits={"memory": "bad"})


def test_update_can_correct_an_invalid_default_before_conversion() -> None:
    def read_limits(values: Any, place: str) -> dict[str, int]:
        return convert(values, dict[str, int], place)

    class Request(Schema):
        limits: dict[str, int] = field(
            default_factory=lambda: {"cpu": "bad", "memory": 4},
            converter=read_limits,
            merge=True,
        )

        def _default_place(self, name: str) -> str:
            return f"catalogue.{name}"

        def _validate_updates(self, name: str, updates: Mapping[str, Any]) -> None:
            read_limits(updates, name)

    assert Request(limits={"cpu": 2}).limits == {"cpu": 2, "memory": 4}
    with pytest.raises(ValueError, match=r"^`catalogue\.limits\.cpu`"):
        Request(limits={"memory": 8})
    with pytest.raises(ValueError, match=r"^`limits\.memory`"):
        Request(limits={"memory": "bad"})


def test_a_nested_mapping_is_updated_by_key_at_any_depth() -> None:
    limits = NestedMapping({"cpu": {"hard": {"day": 5, "night": 8}, "soft": 3}})
    changes = {"cpu": {"hard": {"day": 6}}, "ram": 10}
    updated = limits | changes
    assert updated == {"cpu": {"hard": {"day": 6, "night": 8}, "soft": 3}, "ram": 10}
    assert limits == {"cpu": {"hard": {"day": 5, "night": 8}, "soft": 3}}
    assert changes == {"cpu": {"hard": {"day": 6}}, "ram": 10}
    assert limits | {"cpu": Replace({"soft": 1})} == {"cpu": {"soft": 1}}
    assert limits | {"cpu": None} == {"cpu": None}
    assert repr(NestedMapping({"cpu": {"hard": 5}})) == "{'cpu': {'hard': 5}}"
    with pytest.raises(TypeError):
        _ = limits | 5  # type: ignore[operator]


@pytest.mark.parametrize(
    ("depth", "expected"),
    [
        (-1, {"a": {"b": {"x": 1, "y": 2}, "c": 3}, "d": 4}),
        (0, {"a": {"b": {"y": 2}}}),
        (1, {"a": {"b": {"y": 2}}, "d": 4}),
        (2, {"a": {"b": {"y": 2}, "c": 3}, "d": 4}),
        (3, {"a": {"b": {"x": 1, "y": 2}, "c": 3}, "d": 4}),
    ],
)
def test_a_merge_stops_at_its_maximum_depth(
    depth: int, expected: dict[str, Any]
) -> None:
    class Limited(NestedMapping[str, Any]):
        max_depth = depth

    first = {"a": {"b": {"x": 1}, "c": 3}, "d": 4}
    second = {"a": {"b": {"y": 2}}}
    assert merge_mappings(first, second, max_depth=depth) == expected
    updated = Limited(first) | second
    assert updated == expected
    assert isinstance(updated, Limited)


@pytest.mark.parametrize("depth", [0, 1])
def test_a_merge_takes_a_value_below_its_maximum_depth_as_it_is(depth: int) -> None:
    # The two spellings of one key would be refused in a mapping that is merged.
    limits = {"1": 5, 1: 6}
    merged = merge_mappings(
        {}, {"cpu": limits}, integer_string_keys=True, max_depth=depth
    )
    assert merged["cpu"] is limits


def test_the_result_of_an_update_holds_no_replacement() -> None:
    cleared = NestedMapping({"cpu": {"hard": 5, "soft": 3}}) | {
        "cpu": Replace({"soft": 4})
    }
    assert cleared == {"cpu": {"soft": 4}}
    assert type(cleared["cpu"]) is NestedMapping
    assert NestedMapping({"cpu": {"hard": 9}}) | cleared == {
        "cpu": {"hard": 9, "soft": 4}
    }


def test_a_nested_mapping_cannot_be_edited() -> None:
    cpu = {"hard": 5}
    limits: Any = NestedMapping({"cpu": cpu})
    cpu["hard"] = 6
    assert limits == {"cpu": {"hard": 5}}
    with pytest.raises(TypeError):
        limits["ram"] = 10
    with pytest.raises(TypeError):
        limits["cpu"]["hard"] = 10


@pytest.mark.parametrize("values", [False, 0, "", [], 5, [("cpu", 5)]])
@pytest.mark.parametrize("mapping_class", [NestedMapping, Replace])
def test_only_a_mapping_can_be_read_as_a_mapping(
    mapping_class: type[NestedMapping[Any, Any]], values: Any
) -> None:
    with pytest.raises(TypeError, match=f"^{mapping_class.__name__} needs a mapping"):
        mapping_class(values)
    assert mapping_class() == mapping_class(None) == mapping_class({}) == {}


@pytest.mark.parametrize(
    "duplicate",
    [
        copy.copy,
        copy.deepcopy,
        lambda value: pickle.loads(pickle.dumps(value)),
    ],
)
def test_a_copied_mapping_keeps_its_given_and_derived_entries(
    duplicate: Callable[[Any], Any],
) -> None:
    limits = MergedMapping({"cpu": {"hard": 5}}, derived={"ram": 10})
    copied = duplicate(limits)
    assert isinstance(copied, MergedMapping)
    assert (copied.given, copied.derived) == ({"cpu": {"hard": 5}}, {"ram": 10})
    assert copied == limits


def test_updating_a_held_mapping_agrees_with_the_constructor() -> None:
    class Worker(Schema):
        limits: Mapping[str, Any] = field(
            default_factory=lambda: {"cpu": {"hard": 5, "soft": 3}, "ram": 10},
            merge=True,
        )

    held = Worker().limits
    assert isinstance(held, MergedMapping)
    changes: list[dict[str, Any]] = [
        {"ram": 8},
        {"cpu": {"soft": 4}},
        {"cpu": Replace({"soft": 4})},
        {"cpu": Replace({})},
        {"disk": {"gb": 1}},
    ]
    for change in changes:
        updated = Worker(limits=held | change)
        assert updated == Worker(limits=change)
        assert dataclasses.replace(updated) == updated


def test_a_merged_mapping_holds_its_given_and_its_derived_entries() -> None:
    limits = MergedMapping({"time": 10}, derived={"memory": 4, "time": 5})
    assert limits == {"time": 10, "memory": 4}
    assert (limits.given, limits.derived) == ({"time": 10}, {"memory": 4})
    assert repr(limits) == "MergedMapping({'time': 10}, derived={'memory': 4})"
    assert repr(MergedMapping({"time": 10})) == "{'time': 10}"
    assert MergedMapping() == {}
    for name in ("given", "derived"):
        with pytest.raises(AttributeError):
            setattr(limits, name, {"time": 5})


def test_the_repr_of_a_merged_mapping_names_its_class() -> None:
    class Limits(MergedMapping[str, int]):
        pass

    limits = Limits({"time": 10}, derived={"memory": 4})
    assert repr(limits) == "Limits({'time': 10}, derived={'memory': 4})"
    assert repr(limits | {"time": 20}) == "Limits({'time': 20}, derived={'memory': 4})"


@pytest.mark.parametrize(
    ("change", "given", "derived"),
    [
        ({"time": 20}, {"time": 20}, {"memory": 4}),
        ({"memory": 8}, {"time": 10, "memory": 8}, {}),
        ({"disk": 1}, {"time": 10, "disk": 1}, {"memory": 4}),
        (Replace({"disk": 1}), {"disk": 1}, {}),
        (
            MergedMapping({"memory": 8}, {"disk": 1}),
            {"time": 10, "memory": 8},
            {"disk": 1},
        ),
        (MergedMapping(derived={"time": 5}), {}, {"time": 5, "memory": 4}),
    ],
)
def test_an_update_of_a_merged_mapping_changes_the_given_entries(
    change: Mapping[str, int], given: dict[str, int], derived: dict[str, int]
) -> None:
    limits = MergedMapping({"time": 10}, derived={"memory": 4})
    updated = limits | change
    assert (updated.given, updated.derived) == (given, derived)
    assert updated == {**derived, **given}
    assert (limits.given, limits.derived) == ({"time": 10}, {"memory": 4})
    with pytest.raises(TypeError):
        _ = limits | 5  # type: ignore[operator]


def test_changing_part_of_a_derived_mapping_drops_the_rest_of_it() -> None:
    limits = MergedMapping(
        {"ram": {"gb": 2, "swap": 1}}, derived={"cpu": {"hard": 5, "soft": 3}}
    )
    changed = limits | {"cpu": {"soft": 4}, "ram": {"swap": 0}}
    assert changed.given == {"cpu": {"soft": 4}, "ram": {"gb": 2, "swap": 0}}
    assert changed.derived == {}


def test_a_field_holds_no_replacement() -> None:
    class Worker(Schema):
        limits: Mapping[str, Any] = field(
            default_factory=lambda: {"cpu": {"hard": 5, "soft": 3}, "ram": 10},
            merge=True,
        )

    worker = Worker(limits={"cpu": Replace({"soft": 4})})
    assert type(worker.limits["cpu"]) is NestedMapping
    again = Worker(limits={"cpu": worker.limits["cpu"]})
    assert again.limits["cpu"] == {"hard": 5, "soft": 4}
    assert type(Worker(limits=Replace({"ram": 8})).limits) is MergedMapping


def test_a_merged_mapping_replaces_the_defaults_of_a_field() -> None:
    class Worker(Schema):
        limits: Mapping[str, int] = field(
            default_factory=lambda: {"time": 10, "memory": 4}, merge=True
        )

    limits = MergedMapping({"time": 20}, derived={"disk": 1})
    worker = Worker(limits=limits)
    for copied in (
        worker,
        dataclasses.replace(worker),
        Worker(**worker.to_dict()),
        Worker.from_dict(worker.to_dict()),
        Worker.from_dict(worker.to_dict(), defaults={"limits": {"memory": 8}}),
    ):
        assert isinstance(copied.limits, MergedMapping)
        assert copied.limits.given == {"time": 20}
        assert copied.limits.derived == {"disk": 1}
    assert merge_mappings({"memory": 4}, limits) == {"time": 20, "disk": 1}


def test_derived_entries_complete_a_field_under_the_given_ones() -> None:
    class Worker(Schema):
        limits: dict[str, float] = field(
            default_factory=lambda: {"time": 10}, merge=True
        )

    given = Worker(limits={"memory": 4}).limits
    assert isinstance(given, MergedMapping)
    limits = Worker.with_derived("limits", given, {"memory": 9, "disk": 1}, "limits")
    assert limits == {"disk": 1.0, "time": 10.0, "memory": 4.0}
    assert isinstance(limits["disk"], float)
    assert limits.derived == {"disk": 1}
    assert given.derived == {}
    copy = dataclasses.replace(Worker(), limits=limits)
    assert isinstance(copy.limits, MergedMapping)
    assert copy.limits.derived == {"disk": 1}
    with pytest.raises(ValueError, match=r"derived\.limits\.disk"):
        Worker.with_derived("limits", given, {"disk": "large"}, "derived.limits")


def test_only_a_merged_field_that_is_never_none_takes_derived_entries() -> None:
    class Worker(Schema):
        limits: Mapping[str, float] = field(default_factory=dict, merge=True)
        cuts: Mapping[str, float] | None = field(
            default_factory=lambda: None, merge=True
        )
        labels: Mapping[str, str] = field(default_factory=dict)
        ranks: Mapping[str, int] = dataclasses.field(default_factory=dict)
        title: str = ""

    assert Worker.can_derive("limits")
    for name in ("cuts", "labels", "ranks", "title", "colour"):
        assert not Worker.can_derive(name)
        with pytest.raises(TypeError, match=f"cannot derive entries of '{name}'"):
            Worker.with_derived(name, {}, {"a": 1}, name)
