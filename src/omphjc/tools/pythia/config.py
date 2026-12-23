"""Pythia defaults for a sample, before a shower selects its input events."""

from collections.abc import Mapping

from omphjc.schema import Scalar, Schema, field


class PythiaConfig(Schema):
    """The settings available to a shower of a sample.

    Both mappings inherit shared settings by name, ignoring case.
    The shower validates the settings it selects for its input events.

    Parameters
    ----------
    settings : mapping, optional
        Settings for every shower. These take precedence over matching
        defaults with the same name.
    matching_defaults : mapping, optional
        Additional defaults for MLM-matched events. The generation that
        supplied the events determines whether they apply.
    """

    settings: Mapping[str, Scalar] = field(
        default_factory=dict, merge=True, case_insensitive_keys=True
    )
    matching_defaults: Mapping[str, Scalar] = field(
        default_factory=dict, merge=True, case_insensitive_keys=True
    )
