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
from collections.abc import Callable, Mapping, Sequence, Set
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

from omphjc.schema.mappings import MappingKeys, Replace, key_path, merge_mappings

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
    validators: Sequence[Callable[[Any], None]] = (),
    comparator: Callable[[Any, Any], bool] | None = None,
    merge: bool = False,
    case_insensitive_keys: bool = False,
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
        Rules that the value keeps beyond its type. Each takes the value of
        the field and raises :class:`ValueError` with what the value must
        be, such as ``"must not be negative"``.
    merge : bool, optional
        Update the mapping from `default_factory` recursively. An optional
        field with a null default starts from an empty mapping when updated.
        Pass :class:`~omphjc.schema.Replace` to discard inherited keys at
        any level. A whole replacement or a saved value skips the factory.
        A field without `merge=True` refuses a whole-field `Replace`.
        A plain mapping in `dataclasses.replace` updates the defaults.
        Converters and validators receive the complete mapping.
    case_insensitive_keys : bool, optional
        Match names without regard to case when merging and comparing
        records. Repeated names within a layer are invalid. The result
        keeps the last spelling of each key.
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
        `comparator` is given and is not callable.
    ValueError
        If both `default` and `default_factory` are given.
    """
    if comparator is not None and not callable(comparator):
        raise TypeError("comparator must be callable")
    options: dict[str, Any] = {
        "comparator": comparator,
        "converter": converter,
        "validators": tuple(validators),
        "merge": merge,
        "keys": (
            MappingKeys(case_insensitive_keys, integer_string_keys)
            if case_insensitive_keys or integer_string_keys
            else None
        ),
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
            return _convert_object(value, kind, place, record=record)

        origin, args = get_origin(kind), get_args(kind)
        if origin is type and len(args) == 1 and _is_class(args[0]):
            return _convert_class(value, args[0], place)
        if (origin is list and len(args) == 1) or (
            origin is tuple and len(args) == 2 and args[1] is Ellipsis
        ):
            return _convert_sequence(
                value, origin, args[0], place, check_types=check_types, record=record
            )
        if origin in (Mapping, dict) and len(args) == 2 and args[0] is str:
            return _convert_mapping(
                value, args[1], place, check_types=check_types, record=record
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
        args = _collection_args(value_type, list, tuple, Sequence)
        if len(args) > 1 and args[-1] is not Ellipsis:
            child = args[key] if key < len(args) else None
        else:
            child = args[0] if args else None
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

    def __post_init__(self) -> None:
        pending: dict[str, Any] = {}
        for class_field in dataclasses.fields(self):
            if not class_field.init:
                continue
            name = class_field.name
            value = getattr(self, name)
            merge = class_field.metadata.get(_OPTIONS_KEY, {}).get("merge")
            if isinstance(value, _ObjectDefault):
                pending[name] = MISSING
            elif merge and value is not None and not isinstance(value, Replace):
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
        place = key_path("", name)
        if updates is MISSING:
            return _read_field(type(self), class_field, default, place)
        if default is None and type(self).__schema_types__()[name].may_be_none:
            default = {}
        if not isinstance(default, Mapping):
            raise TypeError(f"Field {name!r} needs a mapping as its default")
        if not isinstance(updates, Mapping):
            raise ValueError(_refusal(updates, place, "a mapping"))
        merged = _merge_field(class_field, default, updates, place=place)
        converted = _convert_field(type(self), class_field, merged, place)
        return _validate_field(class_field, converted, merged, place)

    @classmethod
    def read_value(cls, name: str, value: Any, place: str) -> Any:
        """Return `value` read as the value of the field `name`, as an object reads it.

        It is for a caller that reads the values of an object from a file of
        its own, such as a record, and gives each with its place in the file
        (:func:`key_path`). Every nested object, including an element of a
        collection, must supply all constructor fields. Explicit nulls are kept.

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
    def _from_record(
        cls: type[_SchemaT], values: Mapping[str, Any], place: str
    ) -> _SchemaT:
        """Reconstruct a complete value without applying current defaults."""
        names = {item.name for item in dataclasses.fields(cls) if item.init}
        _validate_keys(values, place, names, set())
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
        mappings combine at the top level, recursively for fields declared
        with ``merge=True``, and a shared list comes first. An
        empty value counts as not given for a field that may be ``None``
        and has a default.

        Parameters
        ----------
        values : Mapping
            The fields of one object, as a file holds them.
        place : str, optional
            Where `values` is in its file, as a key path (:func:`key_path`).
            It is empty for a whole file.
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
        class_fields = [
            class_field
            for class_field in dataclasses.fields(cls)
            if class_field.init and class_field.name not in fields
        ]
        required = {
            class_field.name
            for class_field in class_fields
            if _is_required(class_field)
        }
        optional = {class_field.name for class_field in class_fields} - required
        _validate_keys(values, place, required, optional)
        own = _read_given(cls, class_fields, values, place)
        shared = shared or {}
        for class_field in class_fields:
            name = class_field.name
            if name in own and name in shared:
                fields[name] = _merged(
                    class_field, shared[name], own[name], key_path(place, name)
                )
            elif name in own:
                fields[name] = own[name]
            elif name in shared:
                fields[name] = shared[name]
            elif not isinstance(class_field.default, _ObjectDefault):
                default = _default_of(class_field)
                where = key_path(place, name)
                fields[name] = _read_field(cls, class_field, default, where)
        return cls._from_fields(fields, place)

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
        optional = [
            class_field
            for class_field in dataclasses.fields(cls)
            if class_field.init and not _is_required(class_field)
        ]
        _validate_keys(
            values, place, set(), {class_field.name for class_field in optional}
        )
        return _read_given(cls, optional, values, place)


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


def _read_field(
    schema_class: type[Schema],
    class_field: dataclasses.Field[Any],
    value: Any,
    place: str,
    *,
    record: bool = False,
) -> Any:
    """Read a complete value from a constructor, default or record."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    if isinstance(value, Replace) and not options.get("merge"):
        raise ValueError(f"{place_subject(place)} requires merge=True to use Replace")
    if isinstance(value, Mapping) and options.get("keys"):
        value = _merge_field(class_field, value, place=place)
    if value is None and schema_class.__schema_types__()[class_field.name].may_be_none:
        return None
    converted = _convert_field(schema_class, class_field, value, place, record=record)
    return _validate_field(class_field, converted, value, place)


def _convert_field(
    schema_class: type[Schema],
    class_field: dataclasses.Field[Any],
    value: Any,
    place: str,
    *,
    record: bool = False,
) -> Any:
    """Use the field's converter or its annotation to read a value."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    converter = options.get("converter")
    if converter is not None:
        return converter(value, place)
    return convert(
        value,
        schema_class.__schema_types__()[class_field.name],
        place,
        check_types=schema_class._check_types,
        record=record,
    )


def _validate_field(
    class_field: dataclasses.Field[Any], converted: Any, value: Any, place: str
) -> Any:
    """Validate a complete field and keep it complete when copied."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    for validator in options.get("validators", ()):
        try:
            validator(converted)
        except ValueError as error:
            raise ValueError(f"{place_subject(place)} {error}, got {value!r}") from None
    if options.get("merge"):
        if not isinstance(converted, Mapping):
            raise TypeError(f"Field {class_field.name!r} can only merge mappings")
        return Replace(converted)
    return converted


def _read_given(
    schema_class: type[Schema],
    class_fields: Sequence[dataclasses.Field[Any]],
    values: Mapping[Any, Any],
    place: str,
) -> dict[str, Any]:
    """Read the fields of `class_fields` that `values` gives.

    An empty value counts as not given for a field that may be ``None`` and
    has a default.
    """
    field_types = schema_class.__schema_types__()
    given = {}
    for class_field in class_fields:
        name = class_field.name
        if name not in values:
            continue
        may_be_none = field_types[name].may_be_none
        if values[name] is None and may_be_none and not _is_required(class_field):
            continue
        where = key_path(place, name)
        value = values[name]
        options = class_field.metadata.get(_OPTIONS_KEY, {})
        if not options.get("merge"):
            given[name] = _read_field(schema_class, class_field, value, where)
            continue
        if not isinstance(value, Mapping):
            raise ValueError(_refusal(value, where, "a mapping"))
        # Check each layer before another one can hide a duplicate. Keep
        # partial schemas and replacement markers intact until construction.
        layer = _merge_field(class_field, value, place=where)
        if options.get("converter") is None and not field_types[name].contains(Schema):
            convert(
                layer, field_types[name], where, check_types=schema_class._check_types
            )
        given[name] = layer
    return given


def _is_required(class_field: dataclasses.Field[Any]) -> bool:
    return class_field.default is MISSING and class_field.default_factory is MISSING


def _default_of(class_field: dataclasses.Field[Any]) -> Any:
    """Return the default of a field, ``None`` for a field without one."""
    if class_field.default_factory is not MISSING:
        return class_field.default_factory()
    return None if class_field.default is MISSING else class_field.default


def _merge_field(
    class_field: dataclasses.Field[Any], *layers: Mapping[Any, Any], place: str
) -> dict[Any, Any]:
    """Apply the key rules declared on this field to each layer."""
    options = class_field.metadata.get(_OPTIONS_KEY, {})
    keys = options.get("keys")
    return merge_mappings(
        *layers,
        case_insensitive_keys=keys.case_insensitive if keys else False,
        integer_string_keys=keys.integer_strings if keys else False,
        recursive=options.get("merge", False),
        place=place,
    )


def _merged(
    class_field: dataclasses.Field[Any], shared: Any, own: Any, place: str
) -> Any:
    """Return the value `own` on top of `shared`, which several objects share."""
    if isinstance(shared, Mapping) and isinstance(own, Mapping):
        return _merge_field(class_field, shared, own, place=place)
    if isinstance(shared, tuple) and isinstance(own, tuple):
        return shared + own
    if isinstance(shared, list) and isinstance(own, list):
        return shared + own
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
    value: Any, item_type: Any, place: str, *, check_types: bool, record: bool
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
            item, element, key_path(place, key), check_types=check_types, record=record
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
) -> Any:
    """Read a list or tuple, naming the failing element in a saved record."""
    if isinstance(value, list | tuple):
        element = _without_none(item_type)
        try:
            return origin(
                convert(
                    item,
                    element,
                    f"{place}[{index}]" if record else place,
                    check_types=check_types,
                    record=record,
                )
                for index, item in enumerate(value)
            )
        except ValueError:
            if record:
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


def _convert_object(value: Any, value_class: type, place: str, *, record: bool) -> Any:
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
    return value_class.from_dict(value, place=place)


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
        raise ValueError(f"{place_subject(place)} {', and '.join(faults)}")


# The wording of messages: where a value is, and what it must be.


def place_subject(place: str) -> str:
    """Return `place` as the subject of a message.

    The key path is written between backticks, and an empty place, the whole
    file, as "The file".
    """
    return f"`{place}`" if place else "The file"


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
