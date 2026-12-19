"""The banner MadGraph writes at the top of its event files.

The banner is the ``<header>`` of an LHE file. It holds:

- the MadGraph version,
- the process card and the run card as MadGraph used them,
- the parameter card,
- the generation summary (event count and integrated cross section),
- the MadSpin card, after MadSpin.

The event file continues with the ``<init>`` block. That block carries the
cross section and its statistical error for each subprocess.

MadGraph also stores the header alone as ``run_<n>_tag_<m>_banner.txt``.
"""

import math
import re
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from typing import overload

from omphjc.exceptions import InvalidFileError
from omphjc.file_access import open_decompressed_file
from omphjc.numeric import parse_number
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.run_card import RunCard
from omphjc.tools.madgraph.slha_card import SLHACard

# Blocks of the banner, captured without their tags.
_GENERATION_INFO_BLOCK_PATTERN = re.compile(
    r"<MGGenerationInfo>(.*?)</MGGenerationInfo>", re.S
)
_VERSION_BLOCK_PATTERN = re.compile(r"<MGVersion>(.*?)</MGVersion>", re.S)
_RUN_CARD_BLOCK_PATTERN = re.compile(r"<MGRunCard>(.*?)</MGRunCard>", re.S)
_INIT_BLOCK_PATTERN = re.compile(r"<init>(.*?)</init>", re.S)

# The cards in the header. MadGraph puts a card that contains "<" or "@" inside
# a CDATA section (Banner.write,
# https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/various/banner.py#L417-L420).
# The pattern matches a card with or without that section and captures only the
# card's own text.
_CARD = r"\s*(?:<!\[CDATA\[\s*)?(.*?)\s*(?:\]\]>\s*)?"
_PROC_CARD_BLOCK_PATTERN = re.compile(rf"<MG5ProcCard>{_CARD}</MG5ProcCard>", re.S)
_PARAM_CARD_BLOCK_PATTERN = re.compile(rf"<slha>{_CARD}</slha>", re.S)
_MADSPIN_BLOCK_PATTERN = re.compile(rf"<madspin>{_CARD}</madspin>", re.S)

# Values of the generation summary.
_N_EVENTS_PATTERN = re.compile(r"#\s*Number of Events\s*:\s*(\d+)")
_CROSS_SECTION_PATTERN = re.compile(r"#\s*Integrated weight \(pb\)\s*:\s*(\S+)")

# Layout of the <init> block (Les Houches Event File accord, section 2.1,
# https://arxiv.org/abs/hep-ph/0609017): one beam line
# "IDBMUP(2) EBMUP(2) PDFGUP(2) PDFSUP(2) IDWTUP NPRUP", then NPRUP lines
# "XSECUP XERRUP XMAXUP LPRUP".
_INIT_HEADER_FIELDS = 10
_NPRUP_FIELD = 9  # number of subprocess lines
_SUBPROCESS_FIELDS = 4
_XERRUP_FIELD = 1  # cross-section error, pb


@dataclass(frozen=True)
class Banner:
    """What MadGraph recorded about one event sample.

    Parameters
    ----------
    version : str
        MadGraph5_aMC@NLO version that produced the sample.
    n_events : int
        Number of unweighted events written.
    cross_section_pb : float
        Integrated cross section in pb, from the generation summary.
    cross_section_error_pb : float or None
        Statistical error of the cross section in pb. It is the sum in
        quadrature of the errors of the subprocesses in the ``<init>`` block.
        The value is ``None`` when the text has no ``<init>`` block.
    run_card : RunCard
        The run card as MadGraph used it.
    proc_card : ProcCard or None
        The process card, or ``None`` when the banner holds none.
    param_card : SLHACard or None
        The parameter card, or ``None`` when the banner holds none.
    madspin_card : MadSpinCard or None
        The MadSpin card, or ``None`` when MadSpin did not decay the events.
    """

    version: str
    n_events: int
    cross_section_pb: float
    cross_section_error_pb: float | None
    run_card: RunCard
    proc_card: ProcCard | None
    param_card: SLHACard | None
    madspin_card: MadSpinCard | None

    @property
    def uses_madspin(self) -> bool:
        """Whether MadSpin decayed the events."""
        return self.madspin_card is not None

    @property
    def seed(self) -> int:
        """The ``iseed`` MadGraph ran with.

        Raises
        ------
        ValueError
            If the run card holds no integer ``iseed``.
        """
        value = self.run_card.settings.get("iseed")
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"The run card holds no integer iseed: {value!r}")
        return value

    @classmethod
    def read(cls, path: Path) -> "Banner":
        """Read the banner of an LHE file (plain or gzipped) or of a banner file.

        Reading stops at the end of the ``<init>`` block or at the first event,
        so the size of the event file does not matter. A file whose name ends
        in ``.gz`` is read as gzip data, as MadGraph writes its event files.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        InvalidFileError
            If the gzip data of the file is not valid, or the banner lacks a
            part that MadGraph always writes (see :meth:`from_text`).
        """
        lines: list[str] = []
        with (
            open_decompressed_file(path) as byte_stream,
            TextIOWrapper(byte_stream, encoding="utf-8", errors="replace") as stream,
        ):
            for line in stream:
                lines.append(line)
                if line.startswith("</init>") or line.startswith("<event>"):
                    break
        try:
            return cls.from_text("".join(lines))
        except ValueError as error:
            problem = f"holds no valid MadGraph banner: {error}"
            raise InvalidFileError(path, problem) from None

    @classmethod
    def from_text(cls, text: str) -> "Banner":
        """Return the banner recorded in `text`.

        Raises
        ------
        ValueError
            If `text` lacks the generation summary, the event count or the
            weight of that summary, the version, or the run card. If its
            ``<init>`` block does not have the Les Houches layout, or a card
            that it holds is invalid.
        """
        summary = _capture(
            _GENERATION_INFO_BLOCK_PATTERN, text, missing="MGGenerationInfo block"
        )
        init = _capture(_INIT_BLOCK_PATTERN, text)
        proc_card = _capture(_PROC_CARD_BLOCK_PATTERN, text)
        param_card = _capture(_PARAM_CARD_BLOCK_PATTERN, text)
        madspin_card = _capture(_MADSPIN_BLOCK_PATTERN, text)
        return cls(
            version=_capture(
                _VERSION_BLOCK_PATTERN, text, missing="MGVersion block"
            ).strip(),
            n_events=int(_capture(_N_EVENTS_PATTERN, summary, missing="event count")),
            cross_section_pb=parse_number(
                _capture(_CROSS_SECTION_PATTERN, summary, missing="integrated weight"),
                what="integrated weight",
                fortran=True,
            ),
            cross_section_error_pb=None if init is None else _init_error(init),
            run_card=RunCard.from_embedded_text(
                _capture(_RUN_CARD_BLOCK_PATTERN, text, missing="MGRunCard block")
            ),
            proc_card=(
                None if proc_card is None else ProcCard.from_embedded_text(proc_card)
            ),
            param_card=(
                None if param_card is None else SLHACard.from_embedded_text(param_card)
            ),
            madspin_card=(
                None
                if madspin_card is None
                else MadSpinCard.from_embedded_text(madspin_card)
            ),
        )


@overload
def _capture(pattern: re.Pattern[str], text: str, *, missing: str) -> str: ...


@overload
def _capture(pattern: re.Pattern[str], text: str) -> str | None: ...


def _capture(
    pattern: re.Pattern[str], text: str, *, missing: str | None = None
) -> str | None:
    """Return the first group of `pattern` in `text`.

    Without a match, the result is ``None`` when `missing` is not given. When
    `missing` is given, a ``ValueError`` that names the `missing` part is
    raised.
    """
    match = pattern.search(text)
    if match is not None:
        return match.group(1)
    if missing is None:
        return None
    raise ValueError(f"the {missing} is missing")


def _init_error(block: str) -> float:
    """Return the cross-section error of an ``<init>`` block in pb.

    MadGraph's generation summary records the cross section without its
    error. The event file carries the error only in the ``<init>`` block, as
    the ``XERRUP`` value of each subprocess line.

    The errors of the subprocesses are summed in quadrature, with
    :func:`math.hypot`, so that an error whose square a float cannot hold is
    kept. The ``<generator>`` line that MadGraph appends to the block is
    skipped.

    A MadGraph block with one subprocess::

        2212 2212 6.500000e+03 6.500000e+03 0 0 247000 247000 -4 1
         1.052824299417E+00 2.398374998897E-03 1.052824299417E+00 1
        <generator name='MadGraph5_aMC@NLO' version='3.5.7'>please cite 1405.0301 </generator>

    Raises
    ------
    ValueError
        If the block does not have the Les Houches layout.
    """
    rows = [
        line.split()
        for line in block.strip().splitlines()
        if line.strip() and not line.lstrip().startswith("<")
    ]
    if not rows or len(rows[0]) < _INIT_HEADER_FIELDS:
        raise ValueError("the <init> block does not start with a beam line")
    n_subprocesses = int(rows[0][_NPRUP_FIELD])
    subprocesses = rows[1 : 1 + n_subprocesses]
    if n_subprocesses < 1 or len(subprocesses) < n_subprocesses:
        raise ValueError(
            f"the <init> block announces {n_subprocesses} subprocess lines "
            f"but holds {len(subprocesses)}"
        )
    if any(len(row) < _SUBPROCESS_FIELDS for row in subprocesses):
        raise ValueError("a subprocess line of the <init> block is incomplete")
    errors = (
        parse_number(row[_XERRUP_FIELD], what="subprocess error", fortran=True)
        for row in subprocesses
    )
    return math.hypot(*errors)
