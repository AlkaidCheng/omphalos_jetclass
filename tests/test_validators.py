"""Reusable validators and their contract with schema fields."""

from typing import Any

import pytest

from omphjc.schema import Choice, Maximum, Minimum, Range, Schema, field
from omphjc.schema.validators import Validator, run_validators


@pytest.mark.parametrize("choices", [iter(()), {"x"}, {"x": 1}, bytearray(b"x"), 0])
def test_choice_needs_an_ordered_sequence(choices: Any) -> None:
    with pytest.raises(TypeError, match="sequence"):
        Choice(choices)


def test_choice_uses_the_same_equality_for_options_and_values() -> None:
    options = [1, 2]
    allowed = Choice(options)
    options.clear()
    allowed(1.0)
    assert allowed == Choice([1.0, 2])
    assert allowed != Choice([True, 2])
    with pytest.raises(ValueError, match="must be 1 or 2"):
        allowed(True)
    with pytest.raises(ValueError, match="must be True"):
        Choice([True])(1)


def test_number_choices_work_on_float_fields_and_defaults() -> None:
    class Model(Schema):
        rate: float = field(default=0, validators=[Choice([0, 1])])

    assert Model().rate == 0.0
    assert Model.from_dict({"rate": 1}).rate == 1.0
    with pytest.raises(ValueError, match=r"`sample\.rate` must be 0 or 1, got 0.5"):
        Model.from_dict({"rate": 0.5}, place="sample")


def test_optional_choice_sees_converted_value_and_reports_original() -> None:
    class Model(Schema):
        mode: str | None = field(
            default=None,
            converter=lambda value, place: value.lower(),
            validators=[Choice(["fast", "full", "debug"])],
        )

    assert Model().mode is None
    assert Model(mode="FAST").mode == "fast"
    with pytest.raises(
        ValueError, match="`mode` must be 'fast', 'full' or 'debug', got 'BAD'"
    ):
        Model(mode="BAD")


@pytest.mark.parametrize(
    ("rule", "allowed", "refused"),
    [
        (Minimum(1), [1, 1.5], [0, 0.5]),
        (Maximum(3), [3, 2.5], [4, 3.5]),
        (Range(1, 3), [1, 2, 3], [0, 4]),
        (Range(1, 1), [1.0], [0, 2]),
        (Minimum(2**60 + 1), [2**60 + 1], [2**60]),
    ],
)
def test_numeric_boundaries(
    rule: Validator[object], allowed: list[object], refused: list[object]
) -> None:
    for value in allowed:
        rule(value)
    for value in [*refused, True, "1", None, float("nan"), float("inf"), -float("inf")]:
        with pytest.raises(ValueError, match="finite number"):
            rule(value)


def test_invalid_bounds_fail_when_declared() -> None:
    with pytest.raises(ValueError, match="minimum"):
        Range(1, 0)
    for bad in [True, float("nan"), float("inf")]:
        for make in (Minimum, Maximum):
            with pytest.raises(ValueError, match="finite"):
                make(bad)
        with pytest.raises(ValueError, match="finite"):
            Range(0, bad)
        with pytest.raises(ValueError, match="finite"):
            Range(bad, 1)


def test_range_runs_on_converted_field_and_on_defaults() -> None:
    class Sample(Schema):
        fraction: float = field(default=2, validators=[Range(0, 1)])

    assert Sample(fraction=1).fraction == 1.0
    with pytest.raises(
        ValueError, match=r"`fraction` .*between 0 and 1 inclusive, got 2"
    ):
        Sample()


def test_runner_reports_the_original_at_the_first_failure() -> None:
    def unreachable(value: float) -> None:
        pytest.fail("validators must stop after the first failure")

    with pytest.raises(ValueError, match=r"`card\.PTJ` .*at most 10, got '2D1'"):
        run_validators(
            20.0,
            [Minimum(0), Maximum(10), unreachable],
            place="card.PTJ",
            original="2D1",
        )
