"""Reading ROOT trees with uproot.

The module has these functions:

- :func:`open_tree` opens a tree after validating that it has the branches that
  a read takes.
- :func:`read_branches` reads the entries of a tree.
- :func:`iterate_branches` iterates over the entries of a tree.
- :func:`reading_root_file` refuses a file that is cut short, is not a ROOT file
  or holds a damaged ZLIB block.

uproot reads a file through the stream that
:func:`~omphjc.file_access.open_regular_file` gives, so a file that cannot be
read raises the errors of :mod:`omphjc.exceptions`.

Every uproot read in omphjc passes an entry count as its step size, never a
memory size. uproot 5.7 turns a memory size into an entry count by inflating
every basket of the selected branches. It then inflates the baskets again to
read them (``basket_uncompressed_bytes``,
https://github.com/scikit-hep/uproot5/blob/v5.7.4/src/uproot/behaviors/TBranch.py#L2697-L2709).

:func:`entries_per_step` makes the same conversion without reading a basket.
It reads the uncompressed size that each branch records.

uproot is imported when a tree is opened, so importing the module loads no
array library.
"""

import re
import zlib
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omphjc.exceptions import FileReadError, InvalidFileError
from omphjc.file_access import open_regular_file
from omphjc.numeric import require_number

if TYPE_CHECKING:
    import awkward as ak

# Memory sizes such as "100 MB" or "1 GiB", in the form uproot accepts
# (uproot._util.memory_size,
# https://github.com/scikit-hep/uproot5/blob/v5.7.4/src/uproot/_util.py) without
# its exponents and its units above tera, matched without regard to case. A sign
# is matched so that a negative size is refused as such.
_MEMORY_SIZE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*((?:[kmgt]i?)?b)\s*$", re.I
)
_UNIT_BYTES = {
    "B": 1,
    "KB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
    "KIB": 1024,
    "MIB": 1024**2,
    "GIB": 1024**3,
    "TIB": 1024**4,
}

# The errors of a file whose bytes uproot 5.7.4 cannot read: OSError for a file
# cut short
# (https://github.com/scikit-hep/uproot5/blob/v5.7.4/src/uproot/source/chunk.py#L399-L401),
# ValueError for bytes that are not a ROOT file, and zlib.error for a block
# that cannot be decompressed. ZLIB is ROOT's default compression
# (https://github.com/root-project/root/blob/v6-40-02/core/zip/inc/Compression.h#L53),
# which Delphes 3.5.1 keeps for its files
# (https://github.com/delphes/delphes/blob/3.5.1/readers/DelphesROOT.cpp#L112).
_READ_ERRORS = (OSError, ValueError, zlib.error)

# uproot names the file in a line of its own at the end of a message, as in
# "in file <path>" (src/uproot/source/chunk.py#L399-L401).
_FILE_LINE_PREFIXES = ("in file ", "for file path ")


@contextmanager
def open_tree(
    path: Path, tree_name: str, branch_names: Sequence[str] = ()
) -> Iterator[Any]:
    """Open tree `tree_name` of the ROOT file `path` until the context exits.

    Parameters
    ----------
    path : Path
        The ROOT file.
    tree_name : str
        The tree to open.
    branch_names : Sequence[str], optional
        Branches the tree must have.

    Yields
    ------
    uproot.TTree
        The tree.

    Raises
    ------
    TypeError
        If `branch_names` is a single string.
    MissingFileError
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a regular file or cannot be read.
    InvalidFileError
        If the file is cut short, is not a ROOT file or holds a damaged ZLIB
        block, has no TTree `tree_name`, or the tree lacks one of
        `branch_names`.
    """
    if isinstance(branch_names, str):
        raise TypeError(
            f"branch_names must be a sequence of names, not the string {branch_names!r}"
        )
    import uproot

    # The stack opens uproot's file inside reading_root_file and closes it after
    # the caller's block. The tree is yielded outside reading_root_file, so that
    # an error of the caller's block is not taken for one of the file.
    with open_regular_file(path) as stream, ExitStack() as open_files:
        with reading_root_file(path):
            file = open_files.enter_context(uproot.open(stream))
            if tree_name not in file:
                raise InvalidFileError(path, f'has no tree "{tree_name}"')
            tree = file[tree_name]
            if not isinstance(tree, uproot.TTree):
                class_name = file.classname_of(tree_name)
                problem = f'holds "{tree_name}" as a {class_name}, not a TTree'
                raise InvalidFileError(path, problem)
            missing = [f'"{name}"' for name in branch_names if name not in tree]
            if missing:
                problem = f'lacks {", ".join(missing)} in tree "{tree_name}"'
                raise InvalidFileError(path, problem)
        yield tree


@contextmanager
def reading_root_file(path: Path) -> Iterator[None]:
    """Refuse the ROOT file at `path` when its bytes are cut short or invalid.

    uproot reads the file inside this context. A file cut short, bytes that are
    not a ROOT file and a damaged ZLIB block raise an
    :class:`~omphjc.exceptions.InvalidFileError` that names the path and gives
    uproot's words on one line, such as "is not a valid ROOT file: not a ROOT
    file: first four bytes are b'not '". A
    :class:`~omphjc.exceptions.FileReadError`, raised by the stream that uproot
    reads, passes unchanged.
    """
    try:
        yield
    except FileReadError:
        raise
    except _READ_ERRORS as error:
        problem = f"is not a valid ROOT file: {_without_file_line(str(error))}"
        raise InvalidFileError(path, problem) from None


def _without_file_line(message: str) -> str:
    """Return uproot's `message` on one line, without the line that names the file."""
    lines = (line.strip() for line in message.splitlines())
    return " ".join(
        line for line in lines if line and not line.startswith(_FILE_LINE_PREFIXES)
    )


def read_branches(
    path: Path,
    tree_name: str,
    branch_names: Sequence[str],
    *,
    entry_start: int = 0,
    entry_stop: int | None = None,
) -> "ak.Array":
    """Return branches of tree `tree_name` at entries [entry_start, entry_stop).

    Parameters
    ----------
    path : Path
        The ROOT file.
    tree_name : str
        The tree to read.
    branch_names : Sequence[str]
        The branches to read.
    entry_start, entry_stop : int, int or None, optional
        The entries to read. ``None`` reads to the end of the tree.

    Returns
    -------
    ak.Array
        One record per entry, with a field per branch.

    Raises
    ------
    ValueError
        If `branch_names` is empty, or the range lies outside the entries of
        the tree.
    MissingFileError, UnreadableFileError, InvalidFileError
        For the reasons that :func:`open_tree` gives. An
        :class:`~omphjc.exceptions.InvalidFileError` also when the entries lie
        past the end of the file or in a damaged ZLIB block.
    """
    if not branch_names:
        raise ValueError("no branches to read")
    with open_tree(path, tree_name, branch_names) as tree:
        n_entries = int(tree.num_entries)
        stop = n_entries if entry_stop is None else entry_stop
        if not 0 <= entry_start <= stop <= n_entries:
            raise ValueError(
                f"entries [{entry_start}, {stop}) lie outside the {n_entries}"
                f" entries of tree {tree_name!r} in {path}"
            )
        with reading_root_file(path):
            return tree.arrays(
                list(branch_names), entry_start=entry_start, entry_stop=stop
            )


def iterate_branches(
    path: Path,
    tree_name: str,
    branch_names: Sequence[str],
    *,
    step_size: int | str,
) -> Iterator[tuple[int, "ak.Array"]]:
    """Yield branches of tree `tree_name` in steps of `step_size`.

    Parameters
    ----------
    path : Path
        The ROOT file.
    tree_name : str
        The tree to read.
    branch_names : Sequence[str]
        The branches to read.
    step_size : int or str
        Entries per step, or a memory size such as ``"100 MB"``.
        :func:`entries_per_step` takes the same values.

    Yields
    ------
    tuple[int, ak.Array]
        The first entry of a step and the arrays of the step. The arrays have
        the form that :func:`read_branches` returns.

    Raises
    ------
    ValueError
        If `branch_names` is empty, or for the reasons that
        :func:`entries_per_step` gives, once the iteration starts.
    MissingFileError, UnreadableFileError, InvalidFileError
        For the reasons that :func:`read_branches` gives, once the iteration
        starts.
    """
    if not branch_names:
        raise ValueError("no branches to read")
    with open_tree(path, tree_name, branch_names) as tree:
        step = entries_per_step(tree, branch_names, step_size)
        steps = tree.iterate(list(branch_names), step_size=step, report=True)
        # uproot reads the entries of a step when the step is asked for. An
        # error of the caller's loop never enters this generator.
        with reading_root_file(path):
            for arrays, report in steps:
                yield report.tree_entry_start, arrays


def entries_per_step(
    tree: Any, branch_names: Sequence[str], step_size: int | str
) -> int:
    """Return `step_size` as a number of entries of `tree`.

    Parameters
    ----------
    tree : uproot.TTree
        The tree to read.
    branch_names : Sequence[str]
        The branches the read takes.
    step_size : int or str
        Entries per step, or a memory size such as ``"100 MB"``. A number of
        entries is returned unchanged. A memory size is converted with the
        uncompressed bytes that the branches record (``fTotBytes``), and no
        basket is read.

    Returns
    -------
    int
        Entries per step, at least 1.

    Raises
    ------
    TypeError
        If `step_size` is neither an integer nor a string.
    ValueError
        If `step_size` is not positive or is a string that is not a memory
        size.
    """
    if not isinstance(step_size, str):
        return require_number(step_size, what="step_size", kind=int, positive=True)
    step_bytes = parse_memory_size(step_size)
    n_entries = int(tree.num_entries)
    total_bytes = sum(int(tree[name].member("fTotBytes")) for name in branch_names)
    if n_entries == 0 or total_bytes == 0:
        return max(n_entries, 1)
    return max(1, step_bytes * n_entries // total_bytes)


def parse_memory_size(text: str) -> int:
    """Return the bytes of a memory size such as ``"100 MB"`` or ``"1 GiB"``.

    The size is rounded to whole bytes, and a positive size is at least 1 byte.

    Raises
    ------
    ValueError
        If `text` is not a memory size, or its number is not positive.
    """
    match = _MEMORY_SIZE.match(text)
    if match is None:
        raise ValueError(f"not a memory size such as '100 MB': {text!r}")
    number, unit = match.groups()
    if float(number) <= 0:
        raise ValueError(f"a memory size must be positive, got {text!r}")
    return max(1, round(float(number) * _UNIT_BYTES[unit.upper()]))
