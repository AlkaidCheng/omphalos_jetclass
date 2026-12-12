import dataclasses
import gc
import os
import re
import weakref
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import pytest

import omphjc.schema.schema as schema_module
from omphjc.exceptions import UnreadableFileError
from omphjc.file_access import PathStatus
from omphjc.schema import (
    DirectoryPathField,
    Field,
    FilePathField,
    PathField,
    Scalar,
    Schema,
    as_json_value,
    convert,
    field,
    key_path,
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
    with pytest.raises(TypeError, match="^Can't instantiate abstract class PathField"):
        convert("cards/run.dat", PathField, PLACE)


def test_a_path_field_names_its_location_without_reading_it(tmp_path: Path) -> None:
    (tmp_path / "cards").symlink_to("elsewhere")
    path_field = FilePathField("cards/../cards/missing.tcl")
    assert path_field.location(tmp_path) == tmp_path / "cards" / "missing.tcl"
    card_path = tmp_path / "data" / "card.tcl"
    assert FilePathField(str(card_path)).location(tmp_path / "cards") == card_path


def test_a_path_field_says_what_is_wrong_with_a_path(tmp_path: Path) -> None:
    (tmp_path / "card.tcl").touch()
    card = FilePathField("card.tcl")
    models = DirectoryPathField("models")
    card_status = PathStatus.observe(tmp_path / "card.tcl")
    assert card.problem(card_status) is None
    assert card.problem(PathStatus.observe(tmp_path)) == "is a directory"
    assert models.problem(card_status, required=False) == "is not a directory"
    missing = PathStatus.observe(tmp_path / "models")
    assert models.problem(missing) == "does not exist"
    assert models.problem(missing, required=False) is None
    under_a_file = PathStatus.observe(tmp_path / "card.tcl" / "models")
    assert models.problem(under_a_file, required=False) is None


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_path_field_in_a_directory_that_cannot_be_searched_is_refused(
    tmp_path: Path,
) -> None:
    card = FilePathField("locked/card.tcl")
    card_path = card.location(tmp_path)
    card_path.parent.mkdir()
    card_path.touch()
    card_path.parent.chmod(0)
    try:
        assert card.problem(PathStatus.observe(card_path), required=False) == (
            "cannot be read (Permission denied)"
        )
        with pytest.raises(UnreadableFileError) as refusal:
            card.resolved_path(tmp_path, required=False)
    finally:
        card_path.parent.chmod(0o755)
    assert str(refusal.value) == f"{card_path} cannot be read (Permission denied)"


def test_a_path_field_checks_its_own_kind(tmp_path: Path) -> None:
    class LinkPathField(PathField):
        kind: ClassVar[str] = "symbolic link"

        @staticmethod
        def matches_kind(status: PathStatus) -> bool:
            return status.path.is_symlink()

    link_path = tmp_path / "link"
    link_path.symlink_to("missing")
    assert LinkPathField("link").resolved_path(tmp_path) == link_path
    file_path = tmp_path / "ordinary"
    file_path.touch()
    with pytest.raises(FileNotFoundError) as refusal:
        LinkPathField("ordinary").resolved_path(tmp_path)
    assert str(refusal.value) == (
        f"'ordinary' names {file_path}, which is not a symbolic link"
    )


def test_a_subclass_that_narrows_the_kind_decides_it(tmp_path: Path) -> None:
    class DataPathField(FilePathField):
        kind: ClassVar[str] = "data file"

        @staticmethod
        def matches_kind(status: PathStatus) -> bool:
            return FilePathField.matches_kind(status) and status.path.suffix == ".dat"

    (tmp_path / "events.dat").touch()
    text_path = tmp_path / "events.txt"
    text_path.touch()
    assert DataPathField("events.dat").resolved_path(tmp_path) == (
        tmp_path / "events.dat"
    )
    text = DataPathField("events.txt")
    assert text.problem(PathStatus.observe(text_path)) == "is not a data file"
    assert text.problem(PathStatus.observe(tmp_path)) == "is a directory"
    with pytest.raises(FileNotFoundError) as refusal:
        text.resolved_path(tmp_path, required=False)
    assert (
        str(refusal.value)
        == f"'events.txt' names {text_path}, which is not a data file"
    )


def test_a_path_of_its_kind_is_looked_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    card_path = tmp_path / "card.tcl"
    card_path.touch()
    looks: list[Path] = []
    observe = PathStatus.observe

    def counted_observe(
        cls: type[PathStatus], path: Path, *, follow_symlinks: bool = True
    ) -> PathStatus:
        looks.append(path)
        return observe(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(PathStatus, "observe", classmethod(counted_observe))
    assert FilePathField("card.tcl").resolved_path(tmp_path) == card_path
    assert looks == [card_path]


def test_a_path_field_without_its_kind_or_its_check_cannot_be_made() -> None:
    class Kind(PathField):
        kind: ClassVar[str] = "socket"

    class Check(PathField):
        @staticmethod
        def matches_kind(status: PathStatus) -> bool:
            return status.path.is_socket()

    abstract = r"^Can't instantiate abstract class Kind\b.*\bmatches_kind\b"
    with pytest.raises(TypeError, match=abstract):
        Kind("x")
    no_kind = (
        "Check does not state its kind. Set its class attribute kind to a "
        'string, such as "file".'
    )
    with pytest.raises(TypeError, match=f"^{re.escape(no_kind)}$"):
        Check("x")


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
    }
    record = as_json_value(values)
    assert record == {
        "card": "cards/run_card.dat",
        "tags": ["signal", "boosted"],
        "tables": {"pdf": "tables/pdf"},
        "n_events": 1000,
    }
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


def test_validate_states_a_rule_of_several_fields() -> None:
    message = "Sample 'a' is enabled but has no tags"
    with pytest.raises(ValueError, match=f"^{message}$"):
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


def test_a_value_comes_from_the_mapping_then_the_shared_one_then_the_default() -> None:
    shared = Sample.shared_from_dict(
        {"count": 2, "enabled": True, "tags": ["x"], "card": "shared.dat"},
        place="common",
    )
    made = sample({"title": "t", "count": 3}, shared=shared)
    assert (made.count, made.enabled, made.weight) == (3, True, 1.0)
    assert made.tags == ("x",)
    assert made.card == FilePathField("shared.dat")
    own = sample({"title": "t", "card": "own.dat"}, shared=shared)
    assert own.card == FilePathField("own.dat")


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


def test_two_lists_are_joined_with_the_shared_one_first() -> None:
    class Cards(Schema):
        cards: list[Path] = field(default_factory=list)

    shared = Cards.shared_from_dict({"cards": ["common.card"]})
    made = Cards.from_dict({"cards": ["own.card"]}, shared=shared)
    assert made.cards == [Path("common.card"), Path("own.card")]
    assert shared["cards"] == [Path("common.card")]


def test_an_empty_value_counts_as_not_given_where_none_is_a_value() -> None:
    shared = Sample.shared_from_dict({"limit": 7})
    assert sample({"title": "t", "limit": None}, shared=shared).limit == 7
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
        ({"title": "t"}, "`common` has an unknown key `title`"),
        ({"name": "a"}, "`common` has an unknown key `name`"),
        ({"colour": 1}, "`common` has an unknown key `colour`"),
        ({"count": "many"}, "`common.count` must be an integer, got 'many'"),
        ("x", "`common` must be a mapping, got 'x'"),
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
    get_type_hints = schema_module.get_type_hints
    without_none = schema_module._without_none

    def recorded(cls: type) -> dict[str, Any]:
        read_classes.append(cls)
        return get_type_hints(cls)

    def recorded_split(value_type: Any) -> tuple[Any, bool]:
        split_types.append(value_type)
        return without_none(value_type)

    monkeypatch.setattr(schema_module, "get_type_hints", recorded)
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
