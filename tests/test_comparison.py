from omphjc.comparison import Difference
from omphjc.schema import Schema, field


def test_mappings_differ_in_each_key_with_two_values() -> None:
    differences = Difference.between_mappings(
        {"ptj": 20, "etaj": 5, "iseed": 42}, {"ptj": 10, "etaj": 5, "nevents": 100}
    )
    assert [str(difference) for difference in differences] == [
        "unexpected iseed: 42",
        "missing nevents: 100",
        "ptj: expected 10, got 20",
    ]


def test_values_are_compared_and_written_by_the_given_functions() -> None:
    differences = Difference.between_mappings(
        {"mode": "ON", "cut": 2.5},
        {"mode": "on", "cut": 3.0},
        equal=lambda left, right: str(left).lower() == str(right).lower(),
        text=repr,
        name="option {}".format,
    )
    assert differences == [Difference("option cut", "3.0", "2.5")]


def test_collections_differ_in_each_member_that_one_alone_holds() -> None:
    differences = Difference.between_collections(
        ["b", "c", "d"], ["a", "b", "e"], item="letter"
    )
    assert [str(difference) for difference in differences] == [
        "missing letter: a",
        "missing letter: e",
        "unexpected letter: c",
        "unexpected letter: d",
    ]


def test_a_member_is_written_by_the_given_function() -> None:
    differences = Difference.between_collections(
        [("mass", 6, 173.0)],
        [("mass", 6, 172.5)],
        item="entry",
        text=lambda entry: " ".join(str(word) for word in entry),
    )
    assert differences == [
        Difference("entry", "mass 6 172.5", None),
        Difference("entry", None, "mass 6 173.0"),
    ]


def test_differences_are_formatted_one_a_line_after_an_indent_and_a_prefix() -> None:
    differences = [Difference("ptj", "10", "20"), Difference("seed", "1", None)]
    assert Difference.format_lines(differences) == (
        "ptj: expected 10, got 20\nmissing seed: 1"
    )
    assert Difference.format_lines(differences, indent=2, prefix="HToBB: ") == (
        "  HToBB: ptj: expected 10, got 20\n  HToBB: missing seed: 1"
    )
    assert Difference.format_lines([], indent=2) == ""


def test_equal_mappings_and_equal_collections_have_no_differences() -> None:
    assert Difference.between_mappings({"ptj": 20}, {"ptj": 20}) == []
    assert Difference.between_collections(["a", "b"], ["b", "a"], item="letter") == []


def test_nested_mappings_differ_by_the_dotted_path_of_each_value() -> None:
    differences = Difference.between_nested_mappings(
        {"n_events": 10, "overrides": {"a": 1, "b": 3, "c": 4}, "card": {"x.tcl": "h"}},
        {"n_events": 10, "overrides": {"a": 1, "b": 2}, "card": "h", "seed": 1},
    )
    assert [str(difference) for difference in differences] == [
        "card: expected h, got {'x.tcl': 'h'}",
        "overrides.b: expected 2, got 3",
        "unexpected overrides.c: 4",
        "missing seed: 1",
    ]


def test_nested_mappings_tell_a_boolean_from_a_number() -> None:
    differences = Difference.between_nested_mappings(
        {"run_card": {"use_syst": 1, "ptj": 20}},
        {"run_card": {"use_syst": True, "ptj": 20.0}},
    )
    assert [str(difference) for difference in differences] == [
        "run_card.use_syst: expected True, got 1"
    ]


def test_comparators_follow_nested_schema_fields_only() -> None:
    class Cut(Schema):
        label: str = field(comparator=lambda a, b: a.casefold() == b.casefold())
        limit: float

    class Scan(Schema):
        cuts: dict[str, list[Cut]]

    requested = {"cuts": {"a": [{"label": "PTJ", "limit": 10}]}, "label": "PTJ"}
    recorded = {"cuts": {"a": [{"label": "ptj", "limit": 5}]}, "label": "ptj"}
    assert Difference.between_nested_mappings(requested, recorded, schema=Scan) == [
        Difference("cuts.a[0].limit", "5", "10"),
        Difference("label", "ptj", "PTJ"),
    ]


def test_a_comparator_owns_the_whole_field_but_cannot_hide_missing_keys() -> None:
    def same_settings(a: dict[str, int], b: dict[str, int]) -> bool:
        return {k.lower(): v for k, v in a.items()} == {
            k.lower(): v for k, v in b.items()
        }

    class Sample(Schema):
        settings: dict[str, int] = field(comparator=same_settings)

    actual = {"settings": {"Tune:pp": 1}}
    compare = Difference.between_nested_mappings
    assert compare(actual, {"settings": {"tune:PP": 1}}, schema=Sample) == []
    assert compare(actual, {"settings": {"tune:PP": 2}}, schema=Sample) == [
        Difference("settings", "{'tune:PP': 2}", "{'Tune:pp': 1}")
    ]
    assert compare(actual, {}, schema=Sample) == [
        Difference("settings", None, "{'Tune:pp': 1}")
    ]


def test_parameter_lists_keep_their_whole_value_in_a_refusal() -> None:
    class Sample(Schema):
        channels: tuple[str, ...]

    assert Difference.between_nested_mappings(
        {"channels": ["b"]}, {"channels": ["a"]}, schema=Sample
    ) == [Difference("channels", "['a']", "['b']")]
