"""Derive Pythia jet matching settings for an MLM-matched MadGraph sample."""

from collections.abc import Iterable, Mapping

from omphjc.numeric import require_number
from omphjc.schema import key_path, place_subject
from omphjc.tools.madgraph.config import MAXJETFLAVOR, XQCUT

MATCHING_SCALE_FACTOR = 1.5
"""``JetMatching:qCut`` as a multiple of the run card's ``xqcut``.

MadGraph applies this factor when the Pythia card leaves ``qCut`` at -1. The
rule is the line
``PY8_Card.MadGraphSet('JetMatching:qCut', 1.5*self.run_card['xqcut'])`` in
``setup_Pythia8RunAndCard``
(https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/madevent_interface.py#L4544).

The same line in MadGraph 3.1.1 gave the official ``qCut = 45`` for
``xqcut = 30``. A supplied ``JetMatching:qCut`` takes precedence.
"""

_Q_CUT = "JetMatching:qCut"
_N_JET_MAX = "JetMatching:nJetMax"
_N_Q_MATCH = "JetMatching:nQmatch"
DERIVED_MATCHING_SETTINGS = frozenset({_Q_CUT, _N_JET_MAX, _N_Q_MATCH})
"""Pythia settings that a shower can derive from the generation of its events."""


def derive_mlm_settings(
    run_card: Mapping[str, object],
    jet_count: int | None = None,
    *,
    supplied: Iterable[str] = (),
    place: str = "run_card",
) -> dict[str, int | float]:
    """Return only the Pythia matching settings still needed for MLM events.

    The caller has already checked that the generation requested MLM.
    Explicit Pythia settings take precedence, even when a MadGraph input
    would be missing or invalid.

    Parameters
    ----------
    run_card : mapping
        Read ``xqcut`` for the scale and ``maxjetflavor`` for the flavour limit.
    jet_count : int, optional
        Maximum number of matched jets. Only ``JetMatching:nJetMax`` needs it.
    supplied : iterable of str, optional
        Pythia setting names already chosen, ignoring case. A supplied name
        skips the corresponding MadGraph lookup.
    place : str, optional
        Key path of the run card in error messages.

    Raises
    ------
    ValueError
        If a required input is absent, ambiguous or invalid.

    Examples
    --------
    >>> derive_mlm_settings({"maxjetflavor": 5}, 2, supplied=["JetMatching:qCut"])
    {'JetMatching:nJetMax': 2, 'JetMatching:nQmatch': 5}
    """
    keys = {key.lower() for key in supplied}
    derived: dict[str, int | float] = {}
    if _Q_CUT.lower() not in keys:
        scale = MATCHING_SCALE_FACTOR * XQCUT.read(run_card, place=place)
        derived[_Q_CUT] = require_number(
            scale,
            what=f"Matching scale from {place_subject(key_path(place, XQCUT.name))}",
        )
    if _N_JET_MAX.lower() not in keys:
        if type(jet_count) is not int or jet_count < 0:
            raise ValueError(
                f"Cannot derive {_N_JET_MAX} for {place_subject(place)}. "
                f"Supply a nonnegative jet count or set {_N_JET_MAX} explicitly."
            )
        derived[_N_JET_MAX] = jet_count
    if _N_Q_MATCH.lower() not in keys:
        derived[_N_Q_MATCH] = MAXJETFLAVOR.read(run_card, place=place)
    return derived
