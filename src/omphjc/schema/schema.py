"""Schemas: dataclasses that read and check their own fields.

A schema class states its fields with type annotations, like a dataclass.
An object of it can be read from a mapping, and unless the class turns the
check off, every value is checked against the type of its field when an
object is made. The default of a field may depend on the other fields
of the object (:func:`field`).
"""

import dataclasses
import inspect
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from dataclasses import MISSING
from functools import cache, reduce
from operator import or_
from pathlib import Path
from types import NoneType, UnionType
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    NamedTuple,
    TypeAlias,
    TypeGuard,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from omphjc.schema.mappings import (
    MappingKeys,
    MergedMapping,
    NestedMapping,
    Replace,
    is_complete,
    key_path,
    merge_mappings,
    place_subject,
)
from omphjc.schema.validators import Validator, run_validators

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


def _is_class(annotation: object) -> TypeGuard[type]:
    """On Python 3.10, even list[int] passes isinstance(annotation, type)."""
    return isinstance(annotation, type) and get_origin(annotation) is None


class _FieldType(NamedTuple):
    """The type of a field without ``None``, and whether the field may be ``None``."""

    value_type: Any
    may_be_none: bool

    def is_subclass_of(self, base: type) -> bool:
        """Do all non-None choices name a subclass of `base`?

        For example, ``FilePathField | DirectoryPathField`` matches
        ``PathField``. A ``list[PathField]`` matches neither field class.
        """
        kind = self.value_type
        choices = get_args(kind) if get_origin(kind) in (Union, UnionType) else (kind,)
        return all(_is_class(choice) and issubclass(choice, base) for choice in choices)

    def update_type(self, value: Any) -> Any:
        """Select a union member only when the update has one possible layout.

        A schema and a plain mapping both accept dictionaries. Leave the
        keys to the converter when the declaration permits both.
        """
        kind = self.value_type
        if get_origin(kind) not in (Union, UnionType):
            return kind
        mapping = isinstance(value, Mapping)
        if not mapping and not isinstance(value, (list, tuple)):
            return None

        def accepts(member: Any) -> bool:
            base = get_origin(member) or member
            if base in (Any, object):
                return True
            if mapping:
                return _is_class(base) and issubclass(base, (Schema, Mapping))
            return base in (list, tuple, Sequence)

        choices = [member for member in get_args(kind) if accepts(member)]
        return choices[0] if len(choices) == 1 else None

    def contains(self, *classes: type) -> bool:
        """Does this annotation name one of the classes or a subclass?

        Follow type arguments and the constructor fields of nested schemas.
        A recursive schema needs to be visited only once.
        """
        seen: set[type] = set()

        def visit(annotation: Any) -> bool:
            if _is_class(annotation):
                if issubclass(annotation, classes):
                    return True
                if issubclass(annotation, Schema) and annotation not in seen:
                    seen.add(annotation)
                    types = annotation.__schema_types__()
                    return any(
                        visit(types[item.name].value_type)
                        for item in dataclasses.fields(annotation)
                        if item.init
                    )
            return any(visit(arg) for arg in get_args(annotation))

        return visit(self.value_type)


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


class _ObjectDefault:
    """The default of a field whose default factory takes the object.

    The dataclass gives it to the field of a new object, and the object
    calls `factory` once its given fields are read. Until then the field is
    left unset, and a read of it finds this descriptor on the class, which
    refuses it, also where a base class gives the field a default of its
    own.
    """

    def __init__(self, factory: Callable[[Any], Any]) -> None:
        self.factory = factory
        self.name = ""

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = name

    def __get__(self, instance: object | None, owner: type) -> Any:
        if instance is None:
            raise AttributeError(self.name)
        raise TypeError(
            f'The field "{self.name}" of {owner.__name__} is read before its '
            "default factory has run. A default factory can read every field "
            "except one whose default factory is declared after its own."
        )

    def __repr__(self) -> str:
        return "<default from the object>"


def field(
    *,
    default: Any = MISSING,
    default_factory: Any = MISSING,
    converter: Callable[[Any, str], Any] | None = None,
    validators: Sequence[Validator[Any]] = (),
    comparator: Callable[[Any, Any], bool] | None = None,
    flatten: bool = False,
    merge: bool = False,
    integer_string_keys: bool = False,
    compare: bool = True,
    kw_only: bool = True,
    init: bool = True,
    repr: bool = True,
    metadata: Mapping[str, Any] | None = None,
) -> Any:
    """Declare a field of a schema that needs more than a type and a default.

    Parameters
    ----------
    default : optional
        The value of the field when none is given. It may be written as a
        file would write it, such as a string for a path, and is then read
        like a given value.
    default_factory : callable, optional
        A function that returns the default, for a list or a mapping. A
        function of one argument takes the object, for a default that depends
        on its other fields::

            class Sample(Schema):
                source: str
                title: str = field(default_factory=lambda sample: sample.source.upper())

            Sample(source="signal").title  # "SIGNAL"

        Ordinary arguments and complete replacements are read first.
        Object factories and fields that merge updates then run in field
        order. A factory may depend on an earlier merged field. Reading a
        later field that still needs its factory raises :class:`TypeError`.
    converter : callable or None, optional
        A function that reads the value in place of the reading by type
        (:func:`convert`). It takes the value and its place, a key path
        (:func:`key_path`) for messages, and returns the value of the field,
        or raises :class:`ValueError` for a value that it refuses. It returns
        a value that it made unchanged, since an object reads its values again
        when it is copied.
    validators : sequence of callables, optional
        Check the converted value in order, including values supplied by
        defaults. A nullable field skips these checks for ``None``. Each
        validator raises :class:`ValueError` with a message such as
        ``"must not be negative"``. For example, ``validators=[Range(0, 1)]``
        accepts a fraction including both endpoints. With `merge`, they check
        the merged mapping (:mod:`omphjc.schema.validators`).
    flatten : bool, optional
        Read a required schema's fields from the surrounding mapping in
        :meth:`Schema.from_dict` and :meth:`Schema.defaults_from_dict`::

            class Address(Schema):
                city: str
                country: str

            class Person(Schema):
                name: str
                address: Address = field(flatten=True)

            values = {"name": "Ada", "city": "London", "country": "UK"}
            person = Person.from_dict(values)
            person.address.city  # "London"

        This also accepts ``{"name": "Ada", "address": {"city": "London",
        "country": "UK"}}``. Choose one layout per field. Each key must
        have one owner. :meth:`Schema.to_dict` uses the flat layout by default.
        Constructors and records keep the nested object. A flattened field
        must name a single, non-nullable schema. Its child reads the keys,
        so the parent field cannot specify a custom converter.
    merge : bool, optional
        Update the mapping from `default_factory` recursively. An optional
        field with a null default starts from an empty mapping when updated.
        Pass :class:`~omphjc.schema.Replace` to discard inherited keys at
        any level. A whole replacement or a saved value skips the factory.
        A field without `merge=True` refuses a whole-field `Replace`.
        The object holds a read-only :class:`~omphjc.schema.MergedMapping`,
        so annotate the field as a ``Mapping``. Its ``|`` makes the same
        updates and matches keys exactly.
        A plain mapping in `dataclasses.replace` updates the defaults.
        Defaults, updates and replacements all group flat keys under
        their declared field. A custom converter receives the complete
        mapping, including extra keys. For a union, grouping requires
        exactly one alternative matching the input shape. For example,
        a mapping selects the schema in ``Person | str``. With
        ``Person | dict[str, str]`` the converter interprets it.
    integer_string_keys : bool, optional
        Match decimal strings to integers when merging and comparing
        records. Use this when a mapping can have both numeric and string
        keys. Without it, distinct keys that would convert to the same
        string are refused.
    comparator : callable or None, optional
        Compare the requested and recorded JSON values of this field. Return
        True when they are equivalent. The default compares JSON values,
        distinguishing booleans from numbers. For example, to ignore case
        when deciding whether to reuse a result::

            label: str = field(comparator=lambda a, b: a.casefold() == b.casefold())

        A comparator receives the whole field, including any nested values.
        It takes precedence over comparators inside the field. Both values
        must be present. This option leaves object equality and hashing alone.
    compare : bool, optional
        Whether the field counts when two objects are compared and hashed.
        Defaults to ``True``.
    kw_only : bool, optional
        Whether the field is given by keyword only. Defaults to ``True``; a
        field with ``False`` is given by position, before the others.
    init : bool, optional
        Whether the field is given when an object is made. A field with
        ``False`` holds what the object sets itself, after it is made: the
        schema neither reads nor checks it. Defaults to ``True``.
    repr : bool, optional
        Whether the field is shown when the object is printed. Defaults to
        ``True``.
    metadata : Mapping[str, Any] or None, optional
        What the code that uses the schema notes about the field, such as
        how a record keeps it. The schema does not read it.

    A field without `default` and `default_factory` is required.

    Returns
    -------
    dataclasses.Field
        The dataclass field.

    Raises
    ------
    TypeError
        If `merge` is used without a default factory, or `init` is ``False``
        for a merged field or a factory that takes the object, or if
        `comparator` is given and is not callable. A flattened field must
        be a required constructor argument without a converter.
    ValueError
        If both `default` and `default_factory` are given.
    """
    if comparator is not None and not callable(comparator):
        raise TypeError("comparator must be callable")
    if flatten and (
        not init or default is not MISSING or default_factory is not MISSING
    ):
        raise TypeError("flatten=True needs a required constructor field")
    if flatten and converter is not None:
        raise TypeError("A field with flatten=True cannot have a converter")
    options: dict[str, Any] = {
        "flatten": flatten,
        "comparator": comparator,
        "converter": converter,
        "validators": tuple(validators),
        "merge": merge,
        "keys": MappingKeys(integer_string_keys) if integer_string_keys else None,
    }
    takes_object = default_factory is not MISSING and _takes_object(default_factory)
    if takes_object or merge:
        if default_factory is MISSING:
            raise TypeError("merge=True needs a default factory for the mapping")
        if merge and not init:
            raise TypeError("merge=True requires a field with init=True")
        if not init:
            raise TypeError(
                "A field that an object is made without (init=False) cannot take "
                "its default from the object"
            )
        if default is not MISSING:
            raise ValueError("cannot specify both default and default_factory")
        factory = default_factory
        default = _ObjectDefault(factory if takes_object else lambda _: factory())
        default_factory = MISSING
    return dataclasses.field(
        default=default,
        default_factory=default_factory,
        compare=compare,
        kw_only=kw_only,
        init=init,
        repr=repr,
        metadata={**(metadata or {}), _OPTIONS_KEY: options},
    )


def _takes_object(factory: Callable[..., Any]) -> bool:
    """Return whether the default factory `factory` takes the object.

    It does when it has one parameter, which is positional and has no
    default, as pydantic decides for a factory that takes the data
    (``takes_validated_data_argument``,
    https://github.com/pydantic/pydantic/blob/v2.13.4/pydantic/_internal/_fields.py#L689).
    A function whose signature cannot be read, such as ``dict``, takes
    nothing.
    """
    try:
        parameters = list(inspect.signature(factory).parameters.values())
    except (TypeError, ValueError):
        return False
    return (
        len(parameters) == 1
        and parameters[0].kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        and parameters[0].default is inspect.Parameter.empty
    )


class Field(ABC):
    """The base class of a type that reads its own values.

    When the type of a field of a schema is a subclass of this class, the
    schema reads the field with :meth:`from_value` of that subclass. A
    subclass states `description`, how a message names what a file writes
    for it, such as ``"a string"``.
    """

    description: ClassVar[str]

    def to_value(self) -> Any:
        """Return the value for a configuration dictionary, by default this object."""
        return self

    @classmethod
    @abstractmethod
    def from_value(cls: type[_FieldT], value: Any, place: str) -> _FieldT | None:
        """Return the object of the class for `value`.

        Parameters
        ----------
        value
            The value as a file holds it, or an object of the class.
        place : str
            Where the value is in its file, as a key path (:func:`key_path`).

        Returns
        -------
        Field or None
            The object, or ``None`` when `value` is not what the class
            reads. The schema then refuses the value, naming `description`.
        """


def convert(
    value: Any,
    value_type: Any,
    place: str = "",
    *,
    check_types: bool = True,
    record: bool = False,
    flatten: bool | None = None,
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
    ``Path``                   a path, or a string, which becomes a path
    ``Any``                    any value
    ``tuple[X, ...]``          a list or a tuple of values of ``X``
    ``list[X]``                the same, given as a list
    ``Mapping[str, X]``        a mapping of names to values of ``X``
    a subclass of ``Schema``   an object of it, or a mapping of its fields
    a subclass of ``Field``    what its ``from_value`` reads, such as a path
    ``type[X]``                the class ``X`` or a subclass of it
    any other class            an object of the class
    ``X | None``               ``None``, or a value of ``X``
    =========================  ==========================================

    A value that is of the type already is returned as it is. A number too
    large for a float is refused.

    Parameters
    ----------
    value
        The value, as a file holds it or as a value of the type.
    value_type
        The type that the value must have.
    place : str, optional
        Where the value is in its file, as a key path (:func:`key_path`) such
        as ``"processes.HToBB.run_card"``. It is empty for a whole file.
    check_types : bool, optional
        Whether a value that is not of the type is refused. When false,
        such a value is returned as it is. Defaults to ``True``.
    record : bool, optional
        Read a complete saved value. Require every constructor field in
        nested schemas and preserve explicit nulls. By default a mapping
        supplies configuration values and may omit fields with defaults.
    flatten : bool or None, optional
        Select the input layout of marked fields in configuration values,
        including collection elements. See :meth:`Schema.from_dict`.
        Records always use complete nested values.

    Raises
    ------
    ValueError
        If `value` is not a value of the type and `check_types` is true.
        The message names `place`.
    TypeError
        If the table has no row for `value_type`.
    """
    # Schema fields and collection elements already have a resolved type.
    if not isinstance(value_type, _FieldType):
        value_type = _without_none(value_type)
    kind, nullable = value_type
    if kind is Any or (value is None and nullable):
        return value
    try:
        if kind in _SCALAR_TYPES:
            return _convert_scalar(value, kind, place)
        if _is_class(kind):
            return _convert_object(value, kind, place, record=record, flatten=flatten)

        origin, args = get_origin(kind), get_args(kind)
        if origin is type and len(args) == 1 and _is_class(args[0]):
            return _convert_class(value, args[0], place)
        if (origin is list and len(args) == 1) or (
            origin is tuple and len(args) == 2 and args[1] is Ellipsis
        ):
            return _convert_sequence(
                value,
                origin,
                args[0],
                place,
                check_types=check_types,
                record=record,
                flatten=flatten,
            )
        if origin in (Mapping, dict) and len(args) == 2 and args[0] is str:
            return _convert_mapping(
                value,
                args[1],
                place,
                check_types=check_types,
                record=record,
                flatten=flatten,
            )
    except _WrongTypeError as error:
        if check_types:
            raise ValueError(str(error)) from None
        return value
    raise TypeError(f"No rule reads the type {kind}. Give the field a converter.")


def _collection_args(annotation: Any, *origins: Any) -> tuple[Any, ...]:
    """Return the type arguments of an unambiguous collection declaration.

    A converter may accept a union such as a mapping or a string.
    Select the only alternative with a matching origin. Return an empty
    tuple if no alternative matches or the choice would be ambiguous.

    Examples
    --------
    >>> _collection_args(tuple[str, int], list, tuple)
    (<class 'str'>, <class 'int'>)
    >>> _collection_args(dict[str, float] | str, Mapping, dict)
    (<class 'str'>, <class 'float'>)
    >>> _collection_args(list[int] | list[str], list)
    ()
    >>> _collection_args(str, Mapping, dict)
    ()
    """
    if get_origin(annotation) in (Union, UnionType):
        choices = [t for t in get_args(annotation) if get_origin(t) in origins]
        return get_args(choices[0]) if len(choices) == 1 else ()
    return get_args(annotation) if get_origin(annotation) in origins else ()


def _sequence_element(annotation: Any, index: int) -> Any:
    """Return the type at `index` in a fixed tuple or uniform sequence."""
    args = _collection_args(annotation, list, tuple, Sequence)
    if len(args) > 1 and args[-1] is not Ellipsis:
        return args[index] if index < len(args) else None
    return args[0] if args else None


def comparison_keys(
    value_type: Any, key: str, inherited: MappingKeys | None
) -> MappingKeys | None:
    """Use the field's key rules throughout its mapping, up to the next schema."""
    if not _is_class(value_type) or not issubclass(value_type, Schema):
        return inherited
    item = value_type.__dataclass_fields__.get(key)
    if item is None:
        return None
    keys: MappingKeys | None = item.metadata.get(_OPTIONS_KEY, {}).get("keys")
    return keys


def comparison_rule(
    value_type: Any, key: str | int
) -> tuple[Any, Callable[[Any, Any], bool] | None]:
    """Return the nested schema type and comparator for a recorded member.

    A string selects a schema field or a mapping entry. An integer selects
    a sequence element. Undeclared keys use ordinary JSON comparison.

    Examples
    --------
    A field can compare labels without regard to case. A collection carries
    its element type so the same rule applies to each nested object.

    >>> class Cut(Schema):
    ...     label: str = field(comparator=lambda a, b: a.casefold() == b.casefold())
    >>> class Scan(Schema):
    ...     cuts: list[Cut]
    >>> collection, comparator = comparison_rule(Scan, "cuts")
    >>> collection == list[Cut] and comparator is None
    True
    >>> element, _ = comparison_rule(collection, 0)
    >>> element is Cut
    True
    >>> _, same_label = comparison_rule(element, "label")
    >>> same_label("Signal", "signal")
    True
    >>> comparison_rule(Scan, "seed")
    (None, None)
    """
    if value_type is None:
        return None, None
    if isinstance(key, str):
        if _is_class(value_type) and issubclass(value_type, Schema):
            field_type = value_type.__schema_types__().get(key)
            if field_type is None:
                return None, None
            item = value_type.__dataclass_fields__[key]
            options = item.metadata.get(_OPTIONS_KEY, {})
            nested = field_type.value_type if field_type.contains(Schema) else None
            return nested, options.get("comparator")
        args = _collection_args(value_type, Mapping, dict)
        child = args[1] if len(args) == 2 else None
    else:
        child = _sequence_element(value_type, key)
    return _without_none(child).value_type, None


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
    together in :meth:`validate`.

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

    The default of a field may depend on the other fields of the object,
    and a field declared with ``init=False`` holds what the object sets
    itself (:func:`field`).
    """

    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[Any]]]
    _check_types: ClassVar[bool] = True
    # A dunder name, so that no field shares it: a dataclass takes an attribute
    # of a base class as the default of a field of the same name.
    __schema_types__: ClassVar[Callable[[], dict[str, _FieldType]]]
    __schema_layout__: ClassVar[Callable[[], "_DictionaryLayout"]]

    def __init_subclass__(
        cls, *, check_types: bool | None = None, **kwargs: Any
    ) -> None:
        super().__init_subclass__(**kwargs)
        if check_types is not None:
            cls._check_types = check_types
        dataclasses.dataclass(frozen=True, kw_only=True)(cls)

        @cache
        def field_types() -> dict[str, _FieldType]:
            """Return the type of each field of the class, worked out once.

            The annotations are read when the class is first used, so that a
            field may name a class defined after it, with the names that
            :meth:`annotation_namespace` adds (:func:`_type_hints`). Each
            class keeps its own cache, which goes with the class.
            """
            hints = _type_hints(cls)
            return {
                class_field.name: _without_none(hints[class_field.name])
                for class_field in dataclasses.fields(cls)
            }

        cls.__schema_types__ = staticmethod(field_types)
        cls.__schema_layout__ = staticmethod(cache(lambda: _DictionaryLayout(cls)))

    def __post_init__(self) -> None:
        pending: dict[str, Any] = {}
        for class_field in dataclasses.fields(self):
            if not class_field.init:
                continue
            name = class_field.name
            value = getattr(self, name)
            merge = class_field.metadata.get(_OPTIONS_KEY, {}).get("merge")
            # Resolve the layout before deciding whether this value replaces
            # the default. Dictionary readers already grouped each layer.
            if isinstance(value, _GroupedUpdate):
                value = value.values
            elif merge and isinstance(value, Mapping):
                layout = type(self).__schema_layout__()
                value = layout.group_field(name, value, key_path("", name))
            if isinstance(value, _ObjectDefault):
                pending[name] = MISSING
            elif merge and value is not None and not is_complete(value):
                pending[name] = value
            else:
                value = _read_field(type(self), class_field, value, key_path("", name))
                object.__setattr__(self, name, value)
                continue
            object.__delattr__(self, name)

        for name, updates in pending.items():
            object.__setattr__(self, name, self._default_value(name, updates))
        self.validate()

    def default_value(self, name: str) -> Any:
        """Return the value that the field `name` takes when it is not given.

        A default factory that takes the object is given this object, so the
        value depends on its other fields as they are now. The value is read
        as a given value would be.

        Returns
        -------
        Any
            The default, or :data:`dataclasses.MISSING` for a required field.

        Raises
        ------
        ValueError
            If the field refuses the default, or the factory raises it.
        """
        return self._default_value(name, MISSING)

    def _default_value(self, name: str, updates: Any) -> Any:
        """Read the default after replacing any settings given by the caller."""
        class_field = self.__dataclass_fields__[name]
        if isinstance(class_field.default, _ObjectDefault):
            default = class_field.default.factory(self)
        elif _is_required(class_field):
            return MISSING
        else:
            default = _default_of(class_field)
        place = self._default_place(name)
        if class_field.metadata.get(_OPTIONS_KEY, {}).get("merge"):
            default = type(self).__schema_layout__().group_field(name, default, place)
        if updates is MISSING:
            return _read_field(type(self), class_field, default, place)
        if default is None and type(self).__schema_types__()[name].may_be_none:
            default = {}
        if not isinstance(default, Mapping):
            raise TypeError(f"Field {name!r} needs a mapping as its default")
        request = key_path("", name)
        if not isinstance(updates, Mapping):
            raise ValueError(_refusal(updates, request, "a mapping"))
        try:
            merged = _merge_field(class_field, default, updates, place=place)
            converted = _convert_field(type(self), class_field, merged, place)
        except ValueError:
            # Only a failed merge needs to distinguish the two sources.
            if place != request:
                explicit = _read_update(
                    type(self).__schema_layout__(), class_field, updates, request, None
                )
                self._validate_updates(name, explicit)
            raise
        return _validate_field(class_field, converted, merged, request)

    def _default_place(self, name: str) -> str:
        """Return the field path to use in errors about a default value."""
        return key_path("", name)

    def _validate_updates(self, name: str, updates: Mapping[Any, Any]) -> None:
        """Check explicit updates after a merge or conversion fails.

        The schema checks ordinary typed mappings itself. A converter may
        need the complete mapping, so only override this method if you can
        check an update on its own. Otherwise the original error is reported.
        """

    @classmethod
    def field_type(cls, name: str) -> Any:
        """Return the type of the field `name`, without ``None`` if it may be ``None``.

        Raises
        ------
        KeyError
            If the class has no field `name`.

        Examples
        --------
        >>> class Limits(Schema):
        ...     memory: int | None = None
        >>> Limits.field_type("memory")
        <class 'int'>
        """
        field_types = cls.__schema_types__()
        if name not in field_types:
            raise KeyError(f"{cls.__name__} has no field {name!r}")
        return field_types[name].value_type

    @classmethod
    def read_value(cls, name: str, value: Any, place: str) -> Any:
        """Return `value` read as the value of the field `name`, as an object reads it.

        It is for a caller that reads the values of an object from a file of
        its own, such as a record, and gives each with its place in the file
        (:func:`key_path`). Every nested object, including an element of a
        collection, must supply all constructor fields. Explicit nulls are kept.
        A custom converter receives the raw value after the schema checks
        the keys of the saved objects.

        Raises
        ------
        ValueError
            If the field refuses `value`. The message begins with `place`.
        KeyError
            If the class has no field `name` that an object is made with.
        """
        class_field = cls.__dataclass_fields__.get(name)
        if class_field is None or not class_field.init:
            raise KeyError(f"{cls.__name__} is made with no field {name!r}")
        return _read_field(cls, class_field, value, place, record=True)

    @classmethod
    def can_derive(cls, name: str) -> bool:
        """Return whether an object can add entries of its own to the field `name`.

        It can if the field is declared with ``merge=True`` and may not be
        ``None``, so that it always holds a mapping. :meth:`with_derived` adds
        the entries. A name that is no field of the class gives ``False``.

        Examples
        --------
        >>> class Job(Schema):
        ...     title: str
        ...     limits: Mapping[str, int] = field(default_factory=dict, merge=True)
        >>> Job.can_derive("limits"), Job.can_derive("title")
        (True, False)
        """
        class_field = cls.__dataclass_fields__.get(name)
        if class_field is None:
            return False
        merge = class_field.metadata.get(_OPTIONS_KEY, {}).get("merge", False)
        return bool(merge) and not cls.__schema_types__()[name].may_be_none

    @classmethod
    def with_derived(
        cls,
        name: str,
        given: Mapping[Any, Any],
        entries: Mapping[Any, Any],
        place: str,
        *,
        record: bool = False,
    ) -> MergedMapping[Any, Any]:
        """Return `given`, a value of the field `name`, with the `entries` it lacks.

        The object worked `entries` out, so a given entry with the same key
        wins, by the key rules of the field. The entries that are added are the
        :attr:`MergedMapping.derived` of the result. The field reads the completed
        mapping.

        Parameters
        ----------
        name : str
            A field that can take derived entries (:meth:`can_derive`).
        given : Mapping
            The mapping as it was given.
        entries : Mapping
            The entries to add, each with its whole value.
        place : str
            The key path of `entries` in error messages.
        record : bool, optional
            Whether `entries` come from a record, so that each nested object
            must hold all its fields.

        Raises
        ------
        TypeError
            If the field cannot take derived entries.
        ValueError
            If the field refuses the completed mapping, or
            `entries` holds one key twice.

        Examples
        --------
        >>> class Job(Schema):
        ...     limits: Mapping[str, int] = field(default_factory=dict, merge=True)
        >>> Job.with_derived("limits", {"time": 10}, {"time": 5, "memory": 4}, "limits")
        MergedMapping({'time': 10}, derived={'memory': 4})
        """
        if not cls.can_derive(name):
            raise TypeError(
                f"{cls.__name__} cannot derive entries of {name!r}, which is not a "
                "field declared with merge=True and a type without None"
            )
        class_field = cls.__dataclass_fields__[name]
        keys = class_field.metadata[_OPTIONS_KEY]["keys"] or MappingKeys()
        given_keys = keys.index(given, place)
        added = {
            key: entries[key]
            for identity, key in keys.index(entries, place).items()
            if identity not in given_keys
        }
        completed = MergedMapping(given, added)
        value = _read_field(cls, class_field, completed, place, record=record)
        derived = {key for key in value if keys.identity(key) not in given_keys}
        return MergedMapping.from_entries(value, derived)

    @classmethod
    def _from_record(
        cls: type[_SchemaT], values: Mapping[str, Any], place: str
    ) -> _SchemaT:
        """Reconstruct a complete value without applying current defaults."""
        _validate_keys(values, place, cls.__schema_layout__().names, set())
        fields = {
            key: cls.read_value(key, item, key_path(place, key))
            for key, item in values.items()
        }
        return cls._from_fields(fields, place)

    @classmethod
    def annotation_namespace(cls) -> Mapping[str, Any]:
        """Return the names that the annotations of the class use beyond its module.

        An annotation may name a class that the module of the schema imports
        only for type checking, to avoid an import cycle. A subclass then
        returns that class by its name, imported when the method is called,
        which is when an object of the class is first made::

            class Step(Schema):
                job: "Job"

                @classmethod
                def annotation_namespace(cls) -> Mapping[str, Any]:
                    from jobs import Job

                    return {**super().annotation_namespace(), "Job": Job}

        Only the method of the class itself is called, so a subclass keeps
        the names of its base classes as above. The base class adds no name.
        """
        return {}

    def validate(self) -> None:
        """Check the rules that several fields keep together.

        It runs whenever an object is made, after each field is checked. The
        base class has no rule.

        Raises
        ------
        ValueError
            If the fields break a rule.
        """

    def to_dict(self, *, flatten: bool | None = None) -> dict[str, Any]:
        """Return the constructor fields as a configuration dictionary.

        Parameters
        ----------
        flatten : bool or None, optional
            Expose the keys of fields marked ``flatten=True`` by default
            or when True. False keeps them nested. Unmarked fields always
            keep their names. The choice applies inside collections too.

        Returns
        -------
        dict
            A new dictionary. Sequences become lists, paths become strings
            and the value of a field with ``merge=True`` stays a
            :class:`MergedMapping`, so reading it adds no defaults.
            Fields with ``init=False`` are omitted.

        Notes
        -----
        Use this dictionary as Python configuration. ``json.dumps`` and
        ``yaml.safe_dump`` refuse a `MergedMapping`. Reading configuration also
        treats ``None`` as an omitted optional value. To preserve exact values, use
        ``JSONFile.as_json_value(obj)`` and ``convert(data, cls, record=True)``.

        Raises
        ------
        TypeError
            If flattening would give two fields the same key or recurse
            indefinitely.
        """
        return type(self).__schema_layout__().values_of(self, flatten)

    @classmethod
    def from_dict(
        cls: type[_SchemaT],
        values: Any,
        *,
        place: str = "",
        defaults: Mapping[str, Any] | None = None,
        given: Mapping[str, Any] | None = None,
        flatten: bool | None = None,
    ) -> _SchemaT:
        """Return the object that the mapping `values` describes.

        Explicit values override `defaults`, which override the defaults declared
        on the class. For lists and tuples, items in `defaults` come first.
        Mappings combine by key, recursively for fields with
        ``merge=True``. A null value counts as omitted for a nullable field
        with a default.

        A nested mapping inherits defaults for its own fields. Omitting a
        block leaves the field at its declared default, if any.

        Parameters
        ----------
        values : Mapping
            The fields of one object, as a file holds them.
        place : str, optional
            Where `values` is in its file, as a key path (:func:`key_path`).
            It is empty for a whole file.
        defaults : Mapping[str, Any] or None, optional
            Field defaults prepared by :meth:`defaults_from_dict`.
        given : Mapping[str, Any] or None, optional
            Constructor fields supplied by the caller. Give a flattened
            field as a whole object here. Its keys must then be absent
            from `values`.
        flatten : bool or None, optional
            By default, each field marked ``flatten=True`` accepts either
            flat keys or a nested mapping. Mixing them for one field is
            an error. True requires the flat form for marked fields,
            and False requires the nested form. Unmarked fields stay
            nested. See :meth:`to_dict`.

        Raises
        ------
        ValueError
            If `values` is not a mapping, lacks a required field, holds a
            key that is not a field, holds a value that is not of the type
            of its field, or breaks a rule of :meth:`validate`.
        TypeError
            If a flattened field is invalid or `given` names an unknown field.
        """
        fields = dict(given or {})
        defaults = defaults or {}
        layout = cls.__schema_layout__()
        layout.validate_keys(values, place, fields, flatten)
        own = _read_given(layout, values, place, flatten, defaults=defaults)
        for name, child, block, where in layout.blocks(values, place, flatten):
            if name not in fields:
                own[name] = (
                    block
                    if isinstance(block, child.cls)
                    else child.cls.from_dict(
                        block, place=where, defaults=defaults.get(name), flatten=flatten
                    )
                )
        for name, class_field in layout.direct.items():
            if name in fields:
                continue
            if name in own and name in defaults:
                own[name] = _merged(
                    class_field, defaults[name], own[name], key_path(place, name)
                )
            elif name in defaults and not (
                name in layout.nested and isinstance(defaults[name], Mapping)
            ):
                own[name] = defaults[name]
            elif name not in own and not isinstance(
                class_field.default, _ObjectDefault
            ):
                default = _default_of(class_field)
                where = key_path(place, name)
                own[name] = _read_field(cls, class_field, default, where)
        for name in layout.merged_schemas:
            if name in own:
                own[name] = _GroupedUpdate(own[name])
        return cls._from_fields({**fields, **own}, place)

    @classmethod
    def _from_fields(
        cls: type[_SchemaT], fields: Mapping[str, Any], place: str
    ) -> _SchemaT:
        """Name the whole block when a rule involving several fields fails."""
        try:
            return cls(**fields)
        except ValueError as error:
            if not place:
                raise
            raise ValueError(f"{place_subject(place)}: {error}") from None

    @classmethod
    def defaults_from_dict(
        cls, values: Any, *, place: str = "", flatten: bool | None = None
    ) -> dict[str, Any]:
        """Prepare reusable field defaults for :meth:`from_dict`.

        Supply defaults for optional fields, including those inside a
        required or optional block. Each entry still supplies its own
        required fields.

        A nested mapping applies when an entry supplies that block, even
        as an empty mapping. An existing schema instance supplies a complete
        value for an optional field.

        For example, a sample can inherit the detector's pileup setting
        while supplying its own card::

            class Detector(Schema):
                card: str
                pileup: int = 0

            class Sample(Schema):
                detector: Detector | None = None

            defaults = Sample.defaults_from_dict({"detector": {"pileup": 10}})
            entry = {"detector": {"card": "a.tcl"}}
            sample = Sample.from_dict(entry, defaults=defaults)
            sample.detector.pileup  # 10
            Sample.from_dict({}, defaults=defaults).detector  # None

        Parameters
        ----------
        values : Mapping
            Default values for one or more fields.
        place : str, optional
            Key path of the defaults in the source file, used in errors.
        flatten : bool or None, optional
            Select a layout as in :meth:`from_dict`. Defaults and entries
            may use different layouts for fields marked ``flatten=True``.

        Returns
        -------
        dict[str, Any]
            The supplied defaults keyed by field name. Pass this mapping
            as ``defaults=`` when constructing each object.

        Raises
        ------
        ValueError
            If `values` is not a mapping, holds a required field or a key
            that is not a field, or holds a value that is not of the type
            of its field.
        TypeError
            If a flattened field is invalid, recursive or has conflicting keys.
        """
        layout = cls.__schema_layout__()
        _validate_keys(values, place, set(), layout.accepted(flatten))
        for name in values:
            if name in layout.required_leaves:
                where = key_path(place, name)
                raise _LayoutError(
                    f"{place_subject(where)} must be supplied by each entry"
                )
        defaults = _read_given(layout, values, place, flatten, defaults=None)
        for name, child, block, where in layout.blocks(values, place, flatten):
            child_defaults = child.cls.defaults_from_dict(
                block, place=where, flatten=flatten
            )
            if child_defaults:
                defaults[name] = child_defaults
        return defaults


class _LayoutError(ValueError):
    """A dictionary breaks a structural rule, even with type checks off."""


class _DictionaryLayout:
    """The constructor fields and the dictionary keys that can supply them."""

    def __init__(
        self, cls: type[Schema], parents: tuple[type[Schema], ...] = ()
    ) -> None:
        self.cls = cls
        self.fields = [item for item in dataclasses.fields(cls) if item.init]
        self.names = {item.name for item in self.fields}
        self.direct: dict[str, dataclasses.Field[Any]] = {}
        self.nested: dict[str, type[Schema]] = {}
        self.children: dict[str, _DictionaryLayout] = {}
        self.required_leaves: set[str] = set()
        self.required: set[str] = set()
        self.keys = self.names.copy()
        self.wrappers: dict[str, set[str]] = {}
        self.structured: dict[str, tuple[_FieldType, bool]] = {}
        self.merged_schemas: set[str] = set()
        types = cls.__schema_types__()
        for item in self.fields:
            name = item.name
            options = item.metadata.get(_OPTIONS_KEY, {})
            declared = types[name]
            if not options.get("flatten"):
                self._add_direct(item, declared)
                continue
            child = declared.value_type
            if (
                declared.may_be_none
                or not _is_class(child)
                or not issubclass(child, Schema)
                or child is Schema
                or inspect.isabstract(child)
            ):
                raise TypeError(
                    f"{cls.__name__}.{name} must flatten a single concrete schema"
                )
            if child is cls or any(child is parent for parent in parents):
                raise TypeError(f"Cannot flatten recursive field {cls.__name__}.{name}")
            nested = _DictionaryLayout(child, (*parents, cls))
            overlap = nested.keys & self.keys
            if overlap:
                raise TypeError(
                    f"{cls.__name__} has conflicting input keys for {name!r}: {sorted(overlap)}"
                )
            self.children[name] = nested
            self.keys.update(nested.keys)
            self.required.update(nested.required)
            self.required_leaves.update(nested.required_leaves)
            # A wrapper supplies its child's required keys at the next level.
            self.wrappers[name] = nested.required
            self.wrappers.update(nested.wrappers)
        self.flat = self.keys - self.wrappers.keys()
        self.nested_required = (self.required & self.names) | self.children.keys()

    def _add_direct(self, item: dataclasses.Field[Any], declared: _FieldType) -> None:
        """Keep nested schema types lazy so recursive fields have a finite layout."""
        name = item.name
        self.direct[name] = item
        options = item.metadata.get(_OPTIONS_KEY, {})
        custom = options.get("converter") is not None
        merge = options.get("merge")
        kind = declared.value_type
        if not custom and not merge and _is_class(kind) and issubclass(kind, Schema):
            self.nested[name] = kind
        if _is_required(item):
            self.required.add(name)
            if name not in self.nested:
                self.required_leaves.add(name)
        if (merge or not custom) and declared.contains(Schema):
            self.structured[name] = declared, custom
            if merge:
                self.merged_schemas.add(name)

    def accepted(self, flatten: bool | None) -> set[str]:
        """Return the keys available at this level in the requested layout."""
        if flatten is None:
            return self.keys
        return self.flat if flatten else self.names

    def validate_keys(
        self, values: Any, place: str, given: Mapping[str, Any], flatten: bool | None
    ) -> None:
        """A supplied constructor field reserves all its dictionary keys."""
        required = self.nested_required if flatten is False else self.required
        allowed = self.accepted(flatten)
        if given:
            unknown = given.keys() - self.names
            if unknown:
                raise TypeError(
                    f"given has {_listed(unknown, 'an unknown field', 'unknown fields')}"
                )
            reserved = set(given)
            for name in given.keys() & self.children.keys():
                reserved.update(self.children[name].keys)
            required = required - reserved
            allowed = allowed - reserved
        if flatten is None and self.wrappers and isinstance(values, Mapping):
            for name in values.keys() & self.wrappers.keys():
                required = required - self.wrappers[name]
        _validate_keys(values, place, required, allowed)

    def blocks(
        self, values: Mapping[str, Any], place: str, flatten: bool | None
    ) -> Iterator[tuple[str, "_DictionaryLayout", Any, str]]:
        """Group each child's values and keep the location the caller used."""
        for name, child in self.children.items():
            keys = child.keys & values.keys()
            if name in values:
                if keys:
                    conflict = _listed(keys, "flat key", "flat keys")
                    raise _LayoutError(
                        f"{place_subject(place)} mixes `{name}` with {conflict}. "
                        f"Use one layout for `{name}`."
                    )
                where = key_path(place, name)
                _refuse_replacement(values[name], where)
                yield name, child, values[name], where
            elif flatten is not False:
                yield name, child, {key: values[key] for key in keys}, place

    def group_field(
        self,
        name: str,
        value: Any,
        place: str,
        flatten: bool | None = None,
        *,
        for_converter: bool = False,
    ) -> Any:
        """Group each source once, including defaults and direct constructor inputs."""
        if name not in self.structured:
            return value
        declared, custom = self.structured[name]
        return _group_update(
            value,
            declared,
            place,
            flatten,
            check_types=self.cls._check_types,
            for_converter=for_converter or custom,
        )

    def group_update(
        self,
        values: Mapping[str, Any],
        place: str,
        flatten: bool | None,
        *,
        for_converter: bool,
    ) -> Mapping[str, Any]:
        """Group a partial update without requiring keys supplied by other layers."""
        # A converter can define additional keys. The requested layout
        # still applies to every key the schema declares.
        allowed = self.accepted(flatten)
        if for_converter:
            allowed = allowed | (values.keys() - self.keys)
        _validate_keys(values, place, set(), allowed)
        result = {
            name: self.group_field(
                name, value, key_path(place, name), flatten, for_converter=for_converter
            )
            for name, value in values.items()
            if name in self.direct or name not in self.keys
        }
        for name, child, block, where in self.blocks(values, place, flatten):
            if block or name in values:
                if isinstance(block, Mapping):
                    block = child.group_update(
                        block, where, flatten, for_converter=for_converter
                    )
                result[name] = block
        return _as_layer(result, values)

    def values_of(self, instance: Schema, flatten: bool | None) -> dict[str, Any]:
        """Write constructor values in declaration order without losing a child key."""
        result = {}
        for item in self.fields:
            name = item.name
            value = getattr(instance, name)
            if flatten is not False and name in self.children:
                child = self.children[name]
                if type(value) is not child.cls:
                    raise TypeError(
                        f"Cannot flatten {type(value).__name__} as {child.cls.__name__}"
                    )
                result.update(child.values_of(value, flatten))
            else:
                result[name] = _dictionary_value(value, flatten)
        return result


def _as_layer(items: Mapping[Any, Any], source: Mapping[Any, Any]) -> Mapping[Any, Any]:
    """Return `items`, read from `source`, as a layer of the same kind."""
    if isinstance(source, MergedMapping):
        return MergedMapping.from_entries(items, source.derived)
    return Replace(items) if isinstance(source, Replace) else items


def _dictionary_value(value: Any, flatten: bool | None) -> Any:
    """Copy containers and use the requested layout for each schema in them."""
    if isinstance(value, Schema):
        return value.to_dict(flatten=flatten)
    if isinstance(value, Mapping):
        items = {key: _dictionary_value(item, flatten) for key, item in value.items()}
        return _as_layer(items, value)
    if isinstance(value, (tuple, list)):
        return [_dictionary_value(item, flatten) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Field):
        return value.to_value()
    return value


class _GroupedUpdate(NamedTuple):
    """Pass an already grouped mapping from `from_dict` to the constructor."""

    values: Mapping[str, Any]


def _group_update(
    value: Any,
    declared: _FieldType,
    place: str,
    flatten: bool | None,
    *,
    check_types: bool,
    for_converter: bool,
) -> Any:
    """Use constructor names for partial mappings before merging layers.

    Lists replace their previous values. Read their elements here unless
    a converter needs the original values.
    """

    def group(item: Any, element: _FieldType, where: str) -> Any:
        return _group_update(
            item,
            element,
            where,
            flatten,
            check_types=check_types,
            for_converter=for_converter,
        )

    kind = declared.update_type(value)
    if isinstance(value, Mapping):
        if _is_class(kind) and issubclass(kind, Schema):
            return kind.__schema_layout__().group_update(
                value, place, flatten, for_converter=for_converter
            )
        args = _collection_args(kind, Mapping, dict)
        if len(args) == 2:
            element = _without_none(args[1])
            items = {
                key: group(item, element, key_path(place, key))
                for key, item in value.items()
            }
            return _as_layer(items, value)
    origin = get_origin(kind)
    if origin in (list, tuple) or (for_converter and origin is Sequence):
        if not for_converter:
            return convert(
                value, declared, place, check_types=check_types, flatten=flatten
            )
        args = get_args(kind)
        if isinstance(value, (list, tuple)) and (
            len(args) == 1 or args[1:] == (Ellipsis,)
        ):
            element = _without_none(args[0])
            sequence = [
                group(item, element, f"{place}[{index}]")
                for index, item in enumerate(value)
            ]
            return tuple(sequence) if isinstance(value, tuple) else sequence
    return value


def _type_hints(schema_class: type[Schema]) -> dict[str, Any]:
    """Return the annotations of `schema_class` and its bases, evaluated.

    A name in the annotation of a class is looked up as :func:`get_type_hints`
    looks it up: in the module of the class, then among the attributes of the
    class itself. The names that :meth:`Schema.annotation_namespace` adds come
    before both.
    """
    added_names = dict(schema_class.annotation_namespace())
    if not added_names:
        return get_type_hints(schema_class)
    hints: dict[str, Any] = {}
    for base in reversed(schema_class.__mro__):
        annotations = inspect.get_annotations(base)
        if not annotations:
            continue
        module = sys.modules.get(base.__module__)
        names = {**vars(base), **(vars(module) if module else {})}
        # A class that holds only the annotations of `base`, so that
        # get_type_hints reads each of them with the names of `base`.
        own_annotations = type(
            base.__name__, (), {"__annotations__": dict(annotations)}
        )
        hints.update(get_type_hints(own_annotations, names, added_names))
    return hints


def _refuse_replacement(value: Any, place: str) -> None:
    if isinstance(value, Replace):
        raise _LayoutError(f"{place_subject(place)} requires merge=True to use Replace")


def _read_field(
    schema_class: type[Schema],
    class_field: dataclasses.Field[Any],
    value: Any,
    place: str,
    *,
    record: bool = False,
    flatten: bool | None = None,
) -> Any:
    """Read a complete value from a constructor, default or record."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    if not options.get("merge"):
        _refuse_replacement(value, place)
    if isinstance(value, Mapping):
        if options.get("keys"):
            value = _merge_field(class_field, value, place=place)
        else:
            _validate_as_written(class_field, value, place)
    if value is None and schema_class.__schema_types__()[class_field.name].may_be_none:
        return None
    converted = _convert_field(
        schema_class, class_field, value, place, record=record, flatten=flatten
    )
    return _validate_field(class_field, converted, value, place)


def _convert_field(
    schema_class: type[Schema],
    class_field: dataclasses.Field[Any],
    value: Any,
    place: str,
    *,
    record: bool = False,
    flatten: bool | None = None,
) -> Any:
    """Use the field's converter or its annotation to read a value."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    converter = options.get("converter")
    declared = schema_class.__schema_types__()[class_field.name]
    if converter is not None:
        if record and declared.contains(Schema):
            _validate_record_keys(value, declared, place, schema_class._check_types)
        return converter(value, place)
    return convert(
        value,
        declared,
        place,
        check_types=schema_class._check_types,
        record=record,
        flatten=flatten,
    )


def _validate_record_keys(
    value: Any, declared: _FieldType, place: str, check_types: bool
) -> None:
    """Check completeness without constructing objects before their converter.

    A converter can accept several layouts. Check only the one the saved
    value identifies unambiguously, including fields inside collections.
    """
    if value is None and declared.may_be_none:
        return
    kind = declared.update_type(value)
    if _is_class(kind) and issubclass(kind, Schema):
        if isinstance(value, kind) or (
            not check_types and not isinstance(value, Mapping)
        ):
            return
        _validate_keys(value, place, kind.__schema_layout__().names, set())
        types = kind.__schema_types__()
        for name, item in value.items():
            _validate_record_keys(
                item, types[name], key_path(place, name), kind._check_types
            )
    elif isinstance(value, Mapping):
        args = _collection_args(kind, Mapping, dict)
        if len(args) == 2:
            element = _without_none(args[1])
            for key, item in value.items():
                _validate_record_keys(item, element, key_path(place, key), check_types)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            element = _without_none(_sequence_element(kind, index))
            _validate_record_keys(item, element, f"{place}[{index}]", check_types)


def _validate_field(
    class_field: dataclasses.Field[Any], converted: Any, value: Any, place: str
) -> Any:
    """Validate a complete field and keep it complete when copied."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    if validators := options.get("validators"):
        run_validators(converted, validators, place=place, original=value)
    if options.get("merge"):
        if not isinstance(converted, Mapping):
            raise TypeError(f"Field {class_field.name!r} can only merge mappings")
        derived = value.derived if isinstance(value, MergedMapping) else ()
        return MergedMapping.from_entries(converted, derived)
    return converted


def _read_given(
    layout: _DictionaryLayout,
    values: Mapping[Any, Any],
    place: str,
    flatten: bool | None,
    *,
    defaults: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Read direct fields. None prepares defaults and a mapping applies them."""
    field_types = layout.cls.__schema_types__()
    given: dict[str, Any] = {}
    for name, item in layout.direct.items():
        if name not in values:
            continue
        value = values[name]
        if value is None and field_types[name].may_be_none and not _is_required(item):
            continue
        where = key_path(place, name)
        child = layout.nested.get(name)
        if child is not None:
            _refuse_replacement(value, where)
            if defaults is None and (isinstance(value, Mapping) or _is_required(item)):
                given[name] = child.defaults_from_dict(
                    value, place=where, flatten=flatten
                )
                continue
            child_defaults = defaults.get(name) if defaults else None
            if isinstance(value, Mapping) and isinstance(child_defaults, Mapping):
                value = child.from_dict(
                    value, place=where, defaults=child_defaults, flatten=flatten
                )
        if item.metadata.get(_OPTIONS_KEY, {}).get("merge"):
            given[name] = _read_update(layout, item, value, where, flatten)
        else:
            given[name] = _read_field(layout.cls, item, value, where, flatten=flatten)
    return given


def _read_update(
    layout: _DictionaryLayout,
    item: dataclasses.Field[Any],
    value: Any,
    place: str,
    flatten: bool | None,
) -> Any:
    """Check a mapping layer before another layer can hide a duplicate."""
    if not isinstance(value, Mapping):
        raise ValueError(_refusal(value, place, "a mapping"))
    layer = _merge_field(item, value, place=place)
    if item.name in layout.merged_schemas:
        return layout.group_field(item.name, layer, place, flatten)
    if item.metadata[_OPTIONS_KEY]["converter"] is None:
        kind = layout.cls.__schema_types__()[item.name]
        convert(layer, kind, place, check_types=layout.cls._check_types)
    return layer


def _validate_as_written(
    class_field: dataclasses.Field[Any], value: Mapping[Any, Any], place: str
) -> None:
    """Run the validators that check a mapping before its conversion."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    validators = [
        validator
        for validator in options.get("validators", ())
        if getattr(validator, "before_conversion", False)
    ]
    run_validators(value, validators, place=place, original=value)


def _is_required(class_field: dataclasses.Field[Any]) -> bool:
    return class_field.default is MISSING and class_field.default_factory is MISSING


def _default_of(class_field: dataclasses.Field[Any]) -> Any:
    """Return the default of a field, ``None`` for a field without one."""
    if class_field.default_factory is not MISSING:
        return class_field.default_factory()
    return None if class_field.default is MISSING else class_field.default


def _merge_field(
    class_field: dataclasses.Field[Any], *layers: Mapping[Any, Any], place: str
) -> Mapping[Any, Any]:
    """Apply the key rules declared on this field to each layer."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    keys = options.get("keys")
    merged = merge_mappings(
        *layers,
        integer_string_keys=keys.integer_strings if keys else False,
        max_depth=NestedMapping.max_depth if options.get("merge") else 1,
        place=place,
    )
    _validate_as_written(class_field, merged, place)
    return _as_layer(merged, layers[-1])


def _merged(
    class_field: dataclasses.Field[Any], default: Any, own: Any, place: str
) -> Any:
    """Combine the entry value with its field default."""
    if isinstance(default, Mapping) and isinstance(own, Mapping):
        return _merge_field(class_field, default, own, place=place)
    if isinstance(default, tuple) and isinstance(own, tuple):
        return default + own
    if isinstance(default, list) and isinstance(own, list):
        return default + own
    return own


def _without_none(value_type: Any) -> _FieldType:
    """Return ``X`` and true for the type ``X | None``, else the type and false."""
    if get_origin(value_type) not in (Union, UnionType):
        return _FieldType(value_type, False)
    members = get_args(value_type)
    others = [member for member in members if member is not NoneType]
    if len(others) == len(members):
        return _FieldType(value_type, False)
    return _FieldType(reduce(or_, others), True)


class _WrongTypeError(ValueError):
    """A value is not of the type of its field."""


def _convert_mapping(
    value: Any,
    item_type: Any,
    place: str,
    *,
    check_types: bool,
    record: bool,
    flatten: bool | None,
) -> dict[str, Any]:
    """Read the entries of a mapping, naming each key in any error."""
    if not isinstance(value, Mapping):
        raise _WrongTypeError(_refusal(value, place, "a mapping"))
    element = _without_none(item_type)
    result = {}
    for key, item in value.items():
        name = str(key)
        if name in result:
            raise ValueError(
                f"{place_subject(place)} has multiple keys that convert to {name!r}"
            )
        result[name] = convert(
            item,
            element,
            key_path(place, key),
            check_types=check_types,
            record=record,
            flatten=flatten,
        )
    return result


def _convert_sequence(
    value: Any,
    origin: type,
    item_type: Any,
    place: str,
    *,
    check_types: bool,
    record: bool,
    flatten: bool | None,
) -> Any:
    """Read a sequence, keeping the location of a bad nested field."""
    if isinstance(value, list | tuple):
        element = _without_none(item_type)
        try:
            return origin(
                convert(
                    item,
                    element,
                    f"{place}[{index}]",
                    check_types=check_types,
                    record=record,
                    flatten=flatten,
                )
                for index, item in enumerate(value)
            )
        except _LayoutError:
            raise
        except ValueError:
            if record or (check_types and element.contains(Schema)):
                raise
    scalar = _SCALAR_TYPES.get(item_type)
    expected = scalar.plural_description if scalar else "values"
    raise _WrongTypeError(_refusal(value, place, f"a list of {expected}")) from None


def _convert_class(value: Any, base_class: type, place: str) -> type:
    """Return `value` if it is `base_class` or a subclass of it."""
    if _is_class(value) and issubclass(value, base_class):
        return value
    expected = f"{base_class.__name__} or a subclass of it"
    raise _WrongTypeError(_refusal(value, place, expected))


def _convert_scalar(value: Any, value_type: Any, place: str) -> Any:
    """Return `value` if it is a single value of `value_type`."""
    scalar_type = _SCALAR_TYPES[value_type]
    is_accepted = isinstance(value, scalar_type.accepted_types)
    if isinstance(value, bool) and bool not in scalar_type.accepted_types:
        # Python counts true and false as integers; a number is neither.
        is_accepted = False
    if not is_accepted:
        raise _WrongTypeError(_refusal(value, place, scalar_type.description))
    if value_type is not float:
        return value
    try:
        return float(value)
    except OverflowError:
        expected = "a number within the range of a float"
        raise _WrongTypeError(_refusal(value, place, expected)) from None


def _convert_path(value: Any, place: str) -> Path:
    """Return `value`, a path or a string, as a path."""
    if isinstance(value, Path):
        return value
    if not isinstance(value, str):
        raise _WrongTypeError(_refusal(value, place, "a path"))
    return Path(value)


def _convert_object(
    value: Any, value_class: type, place: str, *, record: bool, flatten: bool | None
) -> Any:
    """Return `value` as an object of `value_class`, which is no scalar type."""
    if value_class is Path:
        return _convert_path(value, place)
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
    if record:
        return value_class._from_record(value, place)
    return value_class.from_dict(value, place=place, flatten=flatten)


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
        raise _LayoutError(f"{place_subject(place)} {', and '.join(faults)}")


# The wording of messages: where a value is, and what it must be.


def _refusal(value: Any, place: str, expected: str) -> str:
    """Return the message for a `value` at `place` that is not `expected`."""
    return f"{place_subject(place)} must be {expected}, got {value!r}"


def _listed(keys: Set[Any], singular: str, plural: str) -> str:
    """Name `keys` with `singular` for one key, or with `plural` for several.

    A string key is named as a key path, and any other key, such as the
    integer ``1`` of a YAML file, as Python writes it.
    """
    names = [
        place_subject(key_path("", key)) if isinstance(key, str) else repr(key)
        for key in sorted(keys, key=lambda key: (str(key), not isinstance(key, str)))
    ]
    if len(names) == 1:
        return f"{singular} {names[0]}"
    return f"{plural} {', '.join(names[:-1])} and {names[-1]}"
