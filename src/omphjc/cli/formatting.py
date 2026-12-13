"""The text that the commands print, such as durations, byte sizes and report lines."""

import os
import shutil
import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path

import click

_SHOWN_HASH_DIGITS = 8
"""Digits of a fingerprint's hash that a report shows."""

_MAX_LINE_WIDTH = 80
"""Widest line of wrapped text: the widest of click's help text
(``click.formatting.HelpFormatter``, ``max_width=80``)."""


def format_usage(usage: Mapping[str, float]) -> str:
    """Return the wall time, CPU time and peak memory of a run in one line."""
    parts = []
    if "wall_seconds" in usage:
        parts.append(f"{format_duration(usage['wall_seconds'])} wall")
    if "cpu_seconds" in usage:
        parts.append(f"{format_duration(usage['cpu_seconds'])} CPU")
    if "peak_memory_mib" in usage:
        parts.append(f"{usage['peak_memory_mib']:.0f} MiB peak")
    return ", ".join(parts) if parts else "not recorded"


def format_duration(seconds: float) -> str:
    """Return `seconds` as ``12.3 s``, ``4 min 05 s`` or ``2 h 07 min``."""
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    if minutes < 60:
        return f"{minutes} min {rest:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"


def format_size(n_bytes: int) -> str:
    """Return `n_bytes` as ``512 B``, ``3.4 KiB``, ``1.2 GiB``."""
    if n_bytes < 1024:
        return f"{n_bytes} B"
    scaled = n_bytes / 1024
    for unit in ("KiB", "MiB", "GiB"):
        if scaled < 1024:
            return f"{scaled:.1f} {unit}"
        scaled /= 1024
    return f"{scaled:.1f} TiB"


def format_count(number: int, noun: str) -> str:
    """Return ``1 folder`` or ``3 folders``."""
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def format_fingerprint(fingerprint: str) -> str:
    """Return `fingerprint` as a report shows it, labelled, quoted and shortened.

    A hash longer than eight digits is cut to its first eight, as in
    ``fingerprint "lhe-v1:3f2a9c1e..."``.
    """
    prefix, separator, content_hash = fingerprint.partition(":")
    shown = fingerprint
    if len(content_hash) > _SHOWN_HASH_DIGITS:
        shown = f"{prefix}{separator}{content_hash[:_SHOWN_HASH_DIGITS]}..."
    return f'fingerprint "{shown}"'


def format_row(label: str, value: object) -> str:
    """Return one labelled line of a report, its value at column 20.

    A label that reaches the column is followed by one space.
    """
    return f"  {label:<17} {value}"


def format_flag(flag: bool) -> str:
    """Return ``yes`` or ``no``."""
    return "yes" if flag else "no"


def format_printable(text: str) -> str:
    """Return `text` with each character that a terminal cannot show as its escape.

    Such a character, such as a line break, a null character or the lone
    surrogate that stands for a byte of a file name that is not UTF-8, is
    written as in a Python string: ``\\n``, ``\\x00``, ``\\udcff``. Every other
    character is kept, so that a path is shown as it is spelled.
    """
    return "".join(
        (
            character
            if character.isprintable()
            else character.encode("unicode_escape").decode("ascii")
        )
        for character in text
    )


def format_table(
    header: Sequence[str], rows: Sequence[Sequence[object]], *, indent: int = 0
) -> list[str]:
    """Return a header, a rule under it and rows as lines.

    Each column is as wide as its widest cell, the rule is a line of dashes
    under each column, and each line is indented by `indent` spaces. A flag is
    shown as ``yes`` or ``no`` (:func:`format_flag`), and a character that a
    terminal cannot show as its escape (:func:`format_printable`), so that a
    row is one line.
    """
    cells = [[_format_cell(cell) for cell in row] for row in (header, *rows)]
    widths = [max(len(row[index]) for row in cells) for index in range(len(header))]
    rule = ["-" * width for width in widths]
    return [
        format_table_row(row, widths, indent=indent)
        for row in (cells[0], rule, *cells[1:])
    ]


def format_table_row(
    cells: Sequence[object],
    widths: Sequence[int],
    *,
    indent: int = 0,
    colours: Sequence[str | None] = (),
) -> str:
    """Return one line of a table whose columns have the widths `widths`.

    A report that prints its rows as it finds them gives its columns widths
    of its own, where :func:`format_table` takes those of the widest cells.
    Each cell is padded to the width of its column, and a cell wider than its
    column moves the cells after it to the right. Cells are shown as
    :func:`format_table` shows them.

    `colours` gives a colour for each cell, a colour name of ``click.style``
    or ``None`` (:func:`format_coloured`). The text of a cell is coloured
    and its padding is not, so the columns stay aligned.

    Examples
    --------
    >>> format_table_row(["1", "shower-pythia", "done"], [3, 17, 4])
    '1    shower-pythia      done'
    """
    padded_cells = []
    for cell, width, colour in zip(
        cells, widths, colours or [None] * len(cells), strict=True
    ):
        text = _format_cell(cell)
        padding = " " * (width - len(text))
        shown = text if colour is None else format_coloured(text, colour)
        padded_cells.append(shown + padding)
    return (" " * indent + "  ".join(padded_cells)).rstrip()


def _format_cell(cell: object) -> str:
    """Return `cell` as a table shows it: a flag as ``yes`` or ``no``, on one line."""
    return format_flag(cell) if isinstance(cell, bool) else format_printable(str(cell))


def format_wrapped(text: str, *, indent: int = 0) -> list[str]:
    """Return a line of text wrapped to the width of the terminal.

    `text` is wrapped to at most 80 characters, and each of its lines is
    indented by `indent` spaces and by the spaces that begin `text`. A word
    longer than a line, such as a long path, is kept whole. A character that a
    terminal cannot show, a line break included, is written as its escape
    (:func:`format_printable`), so `text` starts no line of its own.
    """
    width = min(shutil.get_terminal_size().columns, _MAX_LINE_WIDTH)
    line = format_printable(text)
    words = line.lstrip(" ")
    margin = " " * (indent + len(line) - len(words))
    return textwrap.wrap(
        words,
        width,
        initial_indent=margin,
        subsequent_indent=margin,
        break_long_words=False,
        break_on_hyphens=False,
    )


def format_coloured(text: str, colour: str) -> str:
    """Return `text` in `colour`, one of the colour names of ``click.style``.

    No colour is added when the environment variable ``NO_COLOR`` is set and not
    empty (https://no-color.org), and ``click.echo`` removes it when the output
    is not a terminal.
    """
    if os.environ.get("NO_COLOR"):
        return text
    return click.style(text, fg=colour)


def format_job_line(process: str, job_id: int, job_dir: Path) -> str:
    """Return the line naming a job and its directory that opens the job's report."""
    return f"{process} job {job_id}: {job_dir}"
