"""Schemas: dataclasses that read and check their own fields.

A schema class states its fields with type annotations, like a dataclass.
An object of it can be read from a mapping, and unless the class turns the
check off, every value is checked against the type of its field when an
object is made.
"""

import dataclasses
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import MISSING
from functools import reduce
from operator import or_
from types import NoneType, UnionType
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    NamedTuple,
    TypeAlias,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

if TYPE_CHECKING:
    from typing_extensions import dataclass_transform
else:
    try:
        from typing import dataclass_transform
    except ImportError:  # Python 3.10 has no typing.dataclass_transform.

        def dataclass_transform(**_options: Any) -> Any:
            """Leave the class as it is: only a type checker reads the options."""
            return lambda cls: cls


Scalar: TypeAlias = bool | int | float | str
"""A single value: true or false, a number or a string."""

_SchemaT = TypeVar("_SchemaT", bound="Schema")
_FieldT = TypeVar("_FieldT", bound="Field")

_OPTIONS_KEY = "omphjc_schema"
_TYPES_ATTRIBUTE = "__schema_types__"


class _ScalarType(NamedTuple):
    """A type of single value: what it accepts and how a message names it."""

    accepted_types: tuple[type, ...]
    description: str
    plural_description: str


_SCALAR_TYPES: dict[Any, _ScalarType] = {
    bool: _ScalarType((bool,), "true or false", "true or false values"),
    int: _ScalarType((int,), "an integer", "integers"),
    float: _ScalarType((int, float), "a number", "numbers"),
    str: _ScalarType((str,), "a string", "strings"),
    Scalar: _ScalarType(
        (bool, int, float, str), "true or false, a number or a string", "single values"
    ),
}


def field(
    *,
    default: Any = MISSING,
    default_factory: Any = MISSING,
    converter: Callable[[Any, str], Any] | None = None,
    validators: Sequence[Callable[[Any], None]] = (),
) -> Any:
    """Declare a field of a schema that needs more than a type and a default.

    Parameters
    ----------
    default : optional
        The value of the field when none is given. It may be written as a
        file would write it, such as a string for a path, and is then read
        like a given value.
    default_factory : callable, optional
        A function that returns the default, for a list or a mapping.
    converter : callable or None, optional
        A function that reads the value in place of the reading by type
        (:func:`convert`). It takes the value and its place, for messages,
        and returns the value of the field. It returns a value that it made
        unchanged, since an object reads its values again when it is copied.
    validators : sequence of callables, optional
        Rules that the value keeps beyond its type. Each takes the value of
        the field and raises :class:`ValueError` with what the value must
        be, such as ``"must not be negative"``.

    A field without `default` and `default_factory` is required.

    Returns
    -------
    dataclasses.Field
        The dataclass field.
    """
    options = {"converter": converter, "validators": tuple(validators)}
    return dataclasses.field(
        default=default,
        default_factory=default_factory,
        metadata={_OPTIONS_KEY: options},
    )


class Field(ABC):
    """The base class of a type that reads its own values.

    When the type of a field of a schema is a subclass of this class, the
    schema reads the field with :meth:`from_value` of that subclass. A
    subclass states `description`, how a message names what a file writes
    for it, such as ``"a string"``.

    A value that needs something from the schema that holds it, such as the
    directory that a path resolves against, takes it in
    :meth:`schema_post_init`.
    """

    description: ClassVar[str]

    @classmethod
    @abstractmethod
    def from_value(cls: type[_FieldT], value: Any, place: str) -> _FieldT | None:
        """Return the object of the class for `value`.

        Parameters
        ----------
        value
            The value as a file holds it, or an object of the class.
        place : str
            Where the value is written, as a message names it.

        Returns
        -------
        Field or None
            The object, or ``None`` when `value` is not what the class
            reads. The schema then refuses the value, naming `description`.
        """

    def schema_post_init(self: _FieldT, schema: "Schema") -> _FieldT:
        """Return this value as `schema` holds it.

        A schema calls it for each of its field values when an object is
        made, once every field is read and before :meth:`Schema.validate`,
        and keeps what it returns. It reaches a value inside a list, a
        mapping or a nested object too. The base class returns the value as
        it is.

        Parameters
        ----------
        schema : Schema
            The object that holds the value.
        """
        return self


def convert(
    value: Any,
    value_type: Any,
    place: str = "",
    *,
    check_types: bool = True,
) -> Any:
    """Return `value` as a value of `value_type`, or refuse it.

    =========================  ==========================================
    Type                       Accepted value
    =========================  ==========================================
    ``bool``                   true or false
    ``int``                    an integer; true and false are not integers
    ``float``                  a number; an integer becomes a float
    ``str``                    a string
    ``Scalar``                 any single value
    ``Any``                    any value
    ``tuple[X, ...]``          a list or a tuple of values of ``X``
    ``Mapping[str, X]``        a mapping of names to values of ``X``
    a subclass of ``Schema``   an object of it, or a mapping of its fields
    a subclass of ``Field``    what its ``from_value`` reads, such as a path
    any other class            an object of the class
    ``X | None``               ``None``, or a value of ``X``
    =========================  ==========================================

    A value that is of the type already is returned as it is.

    Parameters
    ----------
    value
        The value, as a file holds it or as a value of the type.
    value_type
        The type that the value must have.
    place : str, optional
        Where the value is written, as a message names it, such as
        ``"Process 'HToBB': run_card"``. It is empty for a whole file.
    check_types : bool, optional
        Whether a value that is not of the type is refused. When false,
        such a value is returned as it is. Defaults to ``True``.

    Raises
    ------
    ValueError
        If `value` is not a value of the type and `check_types` is true.
        The message names `place`.
    TypeError
        If the table has no row for `value_type`.
    """
    value_type, allows_none = _without_none(value_type)
    if (value is None and allows_none) or value_type is Any:
        return value
    try:
        return _convert(value, value_type, place, check_types)
    except _WrongTypeError as error:
        if check_types:
            raise ValueError(str(error)) from None
        return value


@dataclass_transform(
    frozen_default=True, kw_only_default=True, field_specifiers=(field,)
)
class Schema:
    """The base class of a dataclass that checks and reads its own fields.

    A subclass states its fields with type annotations and becomes a frozen
    dataclass with keyword-only fields::

        class Sample(Schema):
            title: str
            weight: float = 1.0
            tags: tuple[str, ...] = ()
            options: Mapping[str, Scalar] = field(default_factory=dict)
            card: FilePathField | None = None
            detector: Detector | None = None

        sample = Sample.from_dict({"title": "signal", "weight": 2})
        sample.weight  # 2.0

    Every value is read as the type of its field (:func:`convert`) when an
    object is made, also by :func:`dataclasses.replace`: a value of another
    type is refused, and a value written as a file would write it is
    converted. :func:`field` gives a field a converter of its own, or rules
    beyond its type. A subclass states a rule that several fields keep
    together in :meth:`validate`. Once every field is read, each value of a
    :class:`Field` type is given the object (:meth:`Field.schema_post_init`).

    A mapping is the one form that an object is read from
    (:meth:`from_dict`). The code that knows the format of a file loads the
    file into a mapping first.

    The check of the types is an option of the class, on unless a subclass
    turns it off::

        class Loose(Schema, check_types=False):
            count: int = 0

        Loose(count="3").count  # "3"

    Such a class keeps a value that is not of the type of its field. It
    still makes nested objects and path fields from what a file writes,
    and still refuses a missing or an unknown key.
    """

    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[Any]]]
    _check_types: ClassVar[bool] = True

    def __init_subclass__(
        cls, *, check_types: bool | None = None, **kwargs: Any
    ) -> None:
        super().__init_subclass__(**kwargs)
        if check_types is not None:
            cls._check_types = check_types
        dataclasses.dataclass(frozen=True, kw_only=True)(cls)

    def __post_init__(self) -> None:
        for class_field in dataclasses.fields(self):
            name = class_field.name
            value = _read_field(type(self), class_field, getattr(self, name), name)
            object.__setattr__(self, name, value)
        for class_field in dataclasses.fields(self):
            name = class_field.name
            object.__setattr__(self, name, _post_init(getattr(self, name), self))
        self.validate()

    def validate(self) -> None:
        """Check the rules that several fields keep together.

        It runs whenever an object is made, after each field is checked and
        given the object. The base class has no rule.

        Raises
        ------
        ValueError
            If the fields break a rule.
        """

    @classmethod
    def from_dict(
        cls: type[_SchemaT],
        values: Any,
        *,
        place: str = "",
        shared: Mapping[str, Any] | None = None,
        given: Mapping[str, Any] | None = None,
    ) -> _SchemaT:
        """Return the object that the mapping `values` describes.

        Each field takes the first of these that exists: the value of
        `values`, the value of `shared`, its default. Where `values` and
        `shared` both give a list or a mapping, the two are combined: two
        mappings are merged key by key, and a shared list comes first. An
        empty value counts as not given for a field that may be ``None``
        and has a default.

        Parameters
        ----------
        values : Mapping
            The fields of one object, as a file holds them.
        place : str, optional
            Where `values` is written, as a message names it. It is empty
            for a whole file.
        shared : Mapping[str, Any] or None, optional
            The values that several objects share, as
            :meth:`shared_from_dict` returns them.
        given : Mapping[str, Any] or None, optional
            Fields that the caller gives, by name. `values` may not hold
            them.

        Raises
        ------
        ValueError
            If `values` is not a mapping, lacks a required field, holds a
            key that is not a field, holds a value that is not of the type
            of its field, or breaks a rule of :meth:`validate`.
        """
        fields = dict(given or {})
        members = [each for each in dataclasses.fields(cls) if each.name not in fields]
        required = {each.name for each in members if _is_required(each)}
        optional = {each.name for each in members} - required
        _validate_keys(values, place, required, optional)
        own = _read_given(cls, members, values, place)
        shared = shared or {}
        for member in members:
            name = member.name
            if name in own and name in shared:
                fields[name] = _merged(shared[name], own[name])
            elif name in own:
                fields[name] = own[name]
            elif name in shared:
                fields[name] = shared[name]
            else:
                default = _default_of(member)
                where = _child(place, name)
                fields[name] = _read_field(cls, member, default, where)
        return cls(**fields)

    @classmethod
    def shared_from_dict(cls, values: Any, *, place: str = "") -> dict[str, Any]:
        """Return the values of a mapping that several objects of the class share.

        Such a mapping may give every field that has a default. A required
        field is given by each object itself.

        Raises
        ------
        ValueError
            If `values` is not a mapping, holds a required field or a key
            that is not a field, or holds a value that is not of the type
            of its field.
        """
        optional = [each for each in dataclasses.fields(cls) if not _is_required(each)]
        _validate_keys(values, place, set(), {each.name for each in optional})
        return _read_given(cls, optional, values, place)


def _read_field(
    schema_class: type[Schema],
    class_field: dataclasses.Field[Any],
    value: Any,
    place: str,
) -> Any:
    """Return `value` as the value of `class_field`, checked against its rules."""
    value_type = _types(schema_class)[class_field.name]
    if value is None and _without_none(value_type)[1]:
        return None
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    converter = options.get("converter")
    if converter is not None:
        converted = converter(value, place)
    else:
        converted = convert(
            value, value_type, place, check_types=schema_class._check_types
        )
    for validator in options.get("validators", ()):
        try:
            validator(converted)
        except ValueError as error:
            raise ValueError(f"{_subject(place)} {error}, got {value!r}") from None
    return converted


def _read_given(
    schema_class: type[Schema],
    members: Sequence[dataclasses.Field[Any]],
    values: Mapping[Any, Any],
    place: str,
) -> dict[str, Any]:
    """Read the fields of `members` that `values` gives.

    An empty value counts as not given for a field that may be ``None`` and
    has a default.
    """
    types = _types(schema_class)
    given = {}
    for member in members:
        name = member.name
        if name not in values:
            continue
        may_be_none = _without_none(types[name])[1]
        if values[name] is None and may_be_none and not _is_required(member):
            continue
        where = _child(place, name)
        given[name] = _read_field(schema_class, member, values[name], where)
    return given


def _types(schema_class: type[Schema]) -> dict[str, Any]:
    """Return the type of each field of `schema_class`, kept on the class."""
    kept: dict[str, Any] | None = vars(schema_class).get(_TYPES_ATTRIBUTE)
    if kept is None:
        kept = get_type_hints(schema_class)
        setattr(schema_class, _TYPES_ATTRIBUTE, kept)
    return kept


def _is_required(class_field: dataclasses.Field[Any]) -> bool:
    return class_field.default is MISSING and class_field.default_factory is MISSING


def _default_of(class_field: dataclasses.Field[Any]) -> Any:
    """Return the default of a field, ``None`` for a field without one."""
    if class_field.default_factory is not MISSING:
        return class_field.default_factory()
    return None if class_field.default is MISSING else class_field.default


def _merged(shared: Any, own: Any) -> Any:
    """Return the value `own` on top of `shared`, which several objects share."""
    if isinstance(shared, Mapping) and isinstance(own, Mapping):
        return {**shared, **own}
    if isinstance(shared, tuple) and isinstance(own, tuple):
        return shared + own
    return own


def _without_none(value_type: Any) -> tuple[Any, bool]:
    """Return ``X`` and true for the type ``X | None``, else the type and false."""
    if get_origin(value_type) not in (Union, UnionType):
        return value_type, False
    members = get_args(value_type)
    others = [member for member in members if member is not NoneType]
    if len(others) == len(members):
        return value_type, False
    return reduce(or_, others), True


class _WrongTypeError(ValueError):
    """A value is not of the type of its field."""


def _convert(value: Any, value_type: Any, place: str, check_types: bool) -> Any:
    """Read `value` as `value_type`, which is not ``Any`` and holds no ``None``."""
    if value_type in _SCALAR_TYPES:
        return _convert_scalar(value, value_type, place)
    origin, arguments = get_origin(value_type), get_args(value_type)
    if origin is tuple and len(arguments) == 2 and arguments[1] is Ellipsis:
        return _convert_list(value, arguments[0], place, check_types)
    if origin in (Mapping, dict) and len(arguments) == 2 and arguments[0] is str:
        if not isinstance(value, Mapping):
            raise _WrongTypeError(_refusal(value, place, "a mapping"))
        return {
            str(key): convert(
                item, arguments[1], _child(place, key), check_types=check_types
            )
            for key, item in value.items()
        }
    if origin is None and isinstance(value_type, type):
        return _convert_object(value, value_type, place)
    raise TypeError(f"No rule reads the type {value_type}. Give the field a converter.")


def _convert_list(
    value: Any, item_type: Any, place: str, check_types: bool
) -> tuple[Any, ...]:
    """Return a list or a tuple of values of `item_type` as a tuple."""
    scalar_type = _SCALAR_TYPES.get(item_type)
    plural_description = scalar_type.plural_description if scalar_type else "values"
    refusal = _refusal(value, place, f"a list of {plural_description}")
    if not isinstance(value, list | tuple):
        raise _WrongTypeError(refusal)
    try:
        return tuple(
            convert(item, item_type, place, check_types=check_types) for item in value
        )
    except ValueError:
        raise _WrongTypeError(refusal) from None


def _convert_scalar(value: Any, value_type: Any, place: str) -> Any:
    """Return `value` if it is a single value of `value_type`."""
    scalar_type = _SCALAR_TYPES[value_type]
    is_accepted = isinstance(value, scalar_type.accepted_types)
    if isinstance(value, bool) and bool not in scalar_type.accepted_types:
        # Python counts true and false as integers; a number is neither.
        is_accepted = False
    if not is_accepted:
        raise _WrongTypeError(_refusal(value, place, scalar_type.description))
    return float(value) if value_type is float else value


def _convert_object(value: Any, value_class: type, place: str) -> Any:
    """Return `value` as an object of `value_class`, which is no scalar type."""
    if issubclass(value_class, Field):
        made = value_class.from_value(value, place)
        if made is None:
            raise _WrongTypeError(_refusal(value, place, value_class.description))
        return made
    if isinstance(value, value_class):
        return value
    if not issubclass(value_class, Schema):
        expected = f"an object of {value_class.__name__}"
        raise _WrongTypeError(_refusal(value, place, expected))
    if not isinstance(value, Mapping):
        raise _WrongTypeError(_refusal(value, place, "a mapping"))
    return value_class.from_dict(value, place=place)


def _post_init(value: Any, schema: Schema) -> Any:
    """Return `value` once each :class:`Field` value in it is given `schema`.

    A value in which nothing changes is returned as it is.
    """
    if isinstance(value, Field):
        return value.schema_post_init(schema)
    if isinstance(value, Schema):
        names = [each.name for each in dataclasses.fields(value)]
        held = {name: _post_init(getattr(value, name), schema) for name in names}
        changed = {
            name: new for name, new in held.items() if new is not getattr(value, name)
        }
        return dataclasses.replace(value, **changed) if changed else value
    if isinstance(value, tuple):
        items = tuple(_post_init(item, schema) for item in value)
        is_changed = any(new is not old for new, old in zip(items, value, strict=True))
        return items if is_changed else value
    if isinstance(value, Mapping):
        entries = {key: _post_init(item, schema) for key, item in value.items()}
        is_changed = any(entries[key] is not value[key] for key in entries)
        return entries if is_changed else value
    return value


def _validate_keys(
    values: Any, place: str, required: Set[str], optional: Set[str]
) -> None:
    """Refuse `values` unless it is a mapping with the right keys.

    Raises
    ------
    ValueError
        If `values` is not a mapping, lacks a key of `required`, or holds a
        key that neither `required` nor `optional` names. The message names
        every such key.
    """
    if not isinstance(values, Mapping):
        raise ValueError(_refusal(values, place, "a mapping"))
    missing = required - values.keys()
    unknown = values.keys() - required - optional
    faults = []
    if missing:
        faults.append(
            f"lacks {_listed(missing, 'the required key', 'the required keys')}"
        )
    if unknown:
        faults.append(f"has {_listed(unknown, 'an unknown key', 'unknown keys')}")
    if faults:
        raise ValueError(f"{_subject(place)} {', and '.join(faults)}")


# The wording of messages: where a value is, and what it must be.


def _subject(place: str) -> str:
    """Return `place` as the subject of a message, the whole file when empty."""
    return place or "The file"


def _child(place: str, key: object) -> str:
    """Return the place of the value under `key` of the mapping at `place`."""
    return f"{place}: {key}" if place else str(key)


def _refusal(value: Any, place: str, expected: str) -> str:
    """Return the message for a `value` at `place` that is not `expected`."""
    return f"{_subject(place)} must be {expected}, got {value!r}"


def _listed(keys: Set[Any], singular: str, plural: str) -> str:
    """Name `keys` with `singular` for one key, or with `plural` for several."""
    names = [repr(key) for key in sorted(keys, key=str)]
    if len(names) == 1:
        return f"{singular} {names[0]}"
    return f"{plural} {', '.join(names[:-1])} and {names[-1]}"
