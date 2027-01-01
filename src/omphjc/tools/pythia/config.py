"""Pythia defaults for a sample, before a shower selects its input events."""

from collections.abc import Mapping

from omphjc.schema import CaseInsensitiveKeys, Scalar, Schema, field


class PythiaConfig(Schema):
    """The settings available to a shower of a sample.

    Both mappings inherit shared settings by name. Pythia ignores case in a
    name, so a sample must spell it as the shared settings do.
    The shower validates the settings it selects for its input events.

    Parameters
    ----------
    settings : mapping, optional
        Settings for every shower. These take precedence over matching
        defaults with the same name. A shower of events without matching
        refuses a setting that only matching uses.
    matching_defaults : mapping, optional
        Additional defaults for MLM-matched events. The generation that
        supplied the events determines whether they apply.
    """

    settings: Mapping[str, Scalar] = field(
        default_factory=dict, merge=True, validators=[CaseInsensitiveKeys()]
    )
    matching_defaults: Mapping[str, Scalar] = field(
        default_factory=dict, merge=True, validators=[CaseInsensitiveKeys()]
    )
