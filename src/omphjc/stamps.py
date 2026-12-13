"""Stamp the directories omphjc works in, so that later runs can recognise them.

A stamp is a small JSON file, ``omphjc-stamp.json``. It certifies that omphjc
works in a directory. It names the owner of the directory, such as
``generate-madgraph``, and gives details, such as the process.

A stamp also seals the artifacts that a procedure leaves in the directory. An
artifact is a file or folder that the procedure made. The seal of an artifact
is the latest status-change time (``ctime``) found in it when the procedure
finished.

Adding, removing or renaming anything in a folder moves the ``ctime`` of that
folder forward, and no ordinary program can set it back. A later run therefore
reads the ``ctime`` of an artifact and of the folders in it. This tells the
run whether anything was added, removed or renamed since the seal, and no list
of files has to be kept.

Editing a file in place inside a folder changes the file alone, so the edit is
not detected. On Windows ``st_ctime`` is the creation time, so no change can
be seen there and no artifact counts as unchanged.

A later run clears the artifacts in this way:

- An artifact that was sealed and shows no such change is deleted.
- An artifact that the run cannot confirm as its own is moved into
  ``omphjc-set-aside/`` instead, with its contents. An example is an artifact
  left by a run that was killed before it could seal the directory.
- Nothing else in the directory is ever touched.

What was set aside stays until someone deletes it. :func:`set_aside_folders`
lists the folders, and :func:`clear_set_aside_folders` deletes those listed.

Stamps guard against mistakes, such as a mistyped path or a file that a user
left in the folder of a run. Anyone who can write to a directory can also edit
its stamp.
"""

import errno
import json
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omphjc import __version__
from omphjc.filetree import (
    CHANGES_MOVE_CTIME,
    latest_change_ns,
    tree_size,
    write_text_atomically,
)
from omphjc.formats.json_file import JSONFile
from omphjc.safe_paths import (
    inside,
    is_occupied,
    relative_posix_path,
    remove_inside,
)

STAMP_FILE = "omphjc-stamp.json"
SET_ASIDE_DIR = "omphjc-set-aside"
_PRODUCER = "omphjc"
COMPACT_UTC_FORMAT = "%Y%m%dT%H%M%SZ"
"""A UTC time as it is written in a name, such as ``20261027T153012Z``."""
# A folder _set_aside makes: the creation time, then the suffix tempfile.mkdtemp adds.
_SET_ASIDE_FOLDER = re.compile(r"([0-9]{8}T[0-9]{6}Z)-[A-Za-z0-9_]+")

# The errors that Path.exists() reads as a missing path, `_IGNORED_ERRNOS` and
# `_IGNORED_WINERRORS` of CPython 3.12:
# https://github.com/python/cpython/blob/v3.12.16/Lib/pathlib.py#L40-L54
_MISSING_PATH_ERRNOS = (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP)
_MISSING_PATH_WINERRORS = (21, 123, 1921)


class StampError(RuntimeError):
    """A directory lacks the stamp a procedure needs, or holds something else."""


@dataclass(frozen=True)
class Stamp:
    """What omphjc works on in a directory, and the artifacts it sealed there.

    Parameters
    ----------
    owner : str
        The name of what runs in the directory, for example
        ``"generate-madgraph"`` for a task.
    details : Mapping[str, str]
        Further facts about the use of the directory, for example
        ``{"process": "HToBB"}``.
    version : str
        Version of omphjc that stamped the directory.
    created : str
        When the directory was stamped, in ISO 8601 format (UTC).
    artifacts : Mapping[str, int]
        The sealed artifacts. A key is the POSIX path of an artifact relative
        to the directory. A value is the latest ``ctime`` found in the
        artifact at sealing, in nanoseconds.
    """

    owner: str
    details: Mapping[str, str]
    version: str
    created: str
    artifacts: Mapping[str, int]

    def as_record(self) -> dict[str, Any]:
        """Return the stamp as the JSON object that its file holds."""
        return {
            "producer": _PRODUCER,
            "owner": self.owner,
            "details": dict(self.details),
            "omphjc_version": self.version,
            "created": self.created,
            "artifacts": dict(self.artifacts),
        }

    @classmethod
    def from_record(cls, record: Any) -> "Stamp":
        """Return the stamp that `record`, read from a stamp file, describes.

        The stamp holds its own copies of the details and the artifacts.

        Raises
        ------
        ValueError
            If `record` is not the record of a stamp, as :meth:`as_record`
            gives it.
        """
        if not (
            isinstance(record, dict)
            and record.get("producer") == _PRODUCER
            and all(
                isinstance(record.get(key), str)
                for key in ("owner", "omphjc_version", "created")
            )
            and isinstance(record.get("details"), dict)
            and all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in record["details"].items()
            )
            and isinstance(record.get("artifacts"), dict)
            and all(
                isinstance(name, str)
                and isinstance(change, int)
                and not isinstance(change, bool)
                for name, change in record["artifacts"].items()
            )
        ):
            raise ValueError("not the record of an omphjc stamp")
        return cls(
            owner=record["owner"],
            details=dict(record["details"]),
            version=record["omphjc_version"],
            created=record["created"],
            artifacts=dict(record["artifacts"]),
        )


def write_stamp(
    directory: Path, owner: str, details: Mapping[str, str] | None = None
) -> Stamp:
    """Stamp `directory` as the directory of `owner`, with `details`.

    Raises
    ------
    FileExistsError
        If something is already at the stamp's place in `directory`.
    """
    stamp = Stamp(
        owner=owner,
        details=dict(details or {}),
        version=__version__,
        created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        artifacts={},
    )
    text = _stamp_text(stamp)
    # Exclusive creation fails on any existing path, a symbolic link included.
    with (directory / STAMP_FILE).open("x", encoding="utf-8") as stream:
        stream.write(text)
    return stamp


def read_stamp(directory: Path) -> Stamp | None:
    """Return the stamp of `directory`, ``None`` when it has none.

    A directory that cannot be reached, because it does not exist or its path
    goes through a loop of symbolic links, has no stamp either.

    Raises
    ------
    StampError
        If the stamp's place holds something other than a stamp omphjc wrote.
    OSError
        If the stamp's place cannot be looked at, as without permission.
    MissingFileError, UnreadableFileError
        If the stamp cannot be read, as without permission, or is removed or
        replaced by anything other than a regular file before it is opened.
    """
    path = directory / STAMP_FILE
    try:
        mode = path.lstat().st_mode
    except ValueError:
        # A path with a null byte, which names nothing.
        return None
    except OSError as error:
        if (
            error.errno in _MISSING_PATH_ERRNOS
            or getattr(error, "winerror", None) in _MISSING_PATH_WINERRORS
        ):
            return None
        raise
    # Only a regular file is a stamp: a symbolic link, even to a stamp, is not.
    # The read refuses a link as well, in case one took the stamp's place after
    # this look.
    if not stat.S_ISREG(mode):
        raise StampError(f"{path} is not an omphjc stamp")
    try:
        return Stamp.from_record(JSONFile.read(path, follow_symlinks=False).value)
    except ValueError:
        raise StampError(f"{path} is not an omphjc stamp") from None


def present_artifacts(directory: Path, artifacts: Iterable[str]) -> dict[str, Path]:
    """Return the path of each of `artifacts` that is present in `directory`.

    Each artifact is a POSIX path relative to `directory` whose components
    are plain names (:attr:`omphjc.safe_paths.NameRule.PLAIN`). A broken
    symbolic link counts as present.

    Raises
    ------
    ValueError
        If an artifact is not a relative path of plain names.
    """
    return {
        name: path
        for name in artifacts
        if is_occupied(path := directory / relative_posix_path(name))
    }


def seal(directory: Path, artifacts: Iterable[str]) -> Stamp:
    """Seal the `artifacts` that exist in the stamped `directory`.

    The stamp then records these artifacts only. Any other artifact that the
    stamp recorded is dropped from it.

    Each artifact is a POSIX path relative to `directory` whose components
    are plain names (:attr:`omphjc.safe_paths.NameRule.PLAIN`).

    Raises
    ------
    StampError
        If `directory` has no stamp, or something else is in its place.
    """
    stamp = read_stamp(directory)
    if stamp is None:
        raise StampError(f"{directory} has no omphjc stamp")
    sealed = replace(
        stamp,
        artifacts={
            name: latest_change_ns(path)
            for name, path in present_artifacts(directory, artifacts).items()
        },
    )
    _replace_stamp(directory, sealed)
    return sealed


def clear_artifacts(
    directory: Path,
    artifacts: Iterable[str],
    owner: str,
    *,
    details: Mapping[str, str] | None = None,
    unconfirmed: Iterable[str] = (),
    stamp_if_missing: bool = False,
) -> Path | None:
    """Clear the `artifacts` an earlier run left in `directory`, and nothing else.

    A directory that holds any of `artifacts` must carry the stamp of `owner`
    with `details`. An artifact that was sealed and shows no change since the
    seal is deleted.

    Any other artifact that is present is moved, with its contents, into a new
    folder under ``omphjc-set-aside/`` in `directory`. This applies to an
    artifact that:

    - is unsealed, for example because the earlier run was killed before it
      could seal the directory;
    - changed since it was sealed;
    - is a symbolic link;
    - is named in `unconfirmed`.

    On Windows a change cannot be seen, so every artifact that is present is
    moved into this folder.

    Everything is validated before anything is moved or deleted. The stamp drops
    the cleared artifacts from its record.

    Parameters
    ----------
    directory : Path
        The stamped directory.
    artifacts : iterable of str
        What a run makes in `directory`. Each artifact is a POSIX path
        relative to `directory` whose components are plain names
        (:attr:`omphjc.safe_paths.NameRule.PLAIN`).
    owner : str
        The owner the stamp must record.
    details : Mapping[str, str] or None, optional
        Details the stamp must record.
    unconfirmed : iterable of str, optional
        Artifacts to set aside even when they are sealed and unchanged, for
        example because they lack a sign that the caller expects.
    stamp_if_missing : bool, optional
        Stamp `directory` as the directory of `owner`, with `details`, when it
        holds neither a stamp nor any of `artifacts`. The stamp is created
        exclusively, as by :func:`write_stamp`.

    Returns
    -------
    Path or None
        The folder that holds the artifacts set aside, or ``None`` when no
        artifact was set aside.

    Raises
    ------
    StampError
        If `directory` is in one of these states:

        - it holds an artifact but carries no stamp;
        - its stamp records another owner or other details;
        - it holds something other than a stamp where the stamp belongs.

        Nothing is changed in that case.
    ValueError
        If an artifact is not a relative path of plain names.
    FileExistsError
        If, with `stamp_if_missing`, something takes the place of the stamp
        before the stamp is created.
    """
    present = present_artifacts(directory, artifacts)
    stamp = read_stamp(directory)
    if stamp is None:
        if present:
            raise StampError(
                f"{directory} holds {', '.join(present)} but has no omphjc stamp; "
                "nothing is changed"
            )
        if stamp_if_missing:
            write_stamp(directory, owner, details)
        return None
    _validate_stamp(stamp, directory, owner, details or {})
    unconfirmed_names = set(unconfirmed)
    confirmed = {
        name: path
        for name, path in present.items()
        if CHANGES_MOVE_CTIME
        and name not in unconfirmed_names
        and not path.is_symlink()
        and name in stamp.artifacts
        and latest_change_ns(path) <= stamp.artifacts[name]
    }
    to_set_aside = {
        name: path for name, path in present.items() if name not in confirmed
    }
    remove_inside(directory, confirmed.values())
    set_aside = _set_aside(directory, to_set_aside) if to_set_aside else None
    remaining = {
        name: change for name, change in stamp.artifacts.items() if name not in present
    }
    _replace_stamp(directory, replace(stamp, artifacts=remaining))
    return set_aside


def _validate_stamp(
    stamp: Stamp, directory: Path, owner: str, details: Mapping[str, str]
) -> None:
    if stamp.owner != owner:
        raise StampError(f"{directory} is owned by {stamp.owner}, not {owner}")
    for key, value in details.items():
        if stamp.details.get(key) != value:
            raise StampError(
                f"{directory} is used by omphjc for {key} "
                f"{stamp.details.get(key)!r}, not {value!r}"
            )


@dataclass(frozen=True)
class SetAsideFolder:
    """A folder of artifacts a clearing moved aside.

    Parameters
    ----------
    path : Path
        The folder, under ``omphjc-set-aside/``.
    created : datetime
        When the artifacts were set aside, in UTC, read from the folder's name.
    """

    path: Path
    created: datetime

    def size(self) -> int:
        """Return the bytes held by the files in the folder, walking it once.

        Symbolic links are not followed. The walk reads every file's metadata,
        so callers that only need to know the folders exist skip it.
        """
        return tree_size(self.path)


def set_aside_folders(directory: Path) -> list[SetAsideFolder]:
    """Return the folders set aside in `directory`, oldest first.

    A folder counts only when its name has the form that
    :func:`clear_artifacts` gives. Anything else under ``omphjc-set-aside/``
    is left out.
    """
    set_aside_dir = directory / SET_ASIDE_DIR
    if set_aside_dir.is_symlink() or not set_aside_dir.is_dir():
        return []
    found = []
    with os.scandir(set_aside_dir) as entries:
        for entry in entries:
            match = _SET_ASIDE_FOLDER.fullmatch(entry.name)
            if match is None or not entry.is_dir(follow_symlinks=False):
                continue
            created = datetime.strptime(match.group(1), COMPACT_UTC_FORMAT)
            found.append(
                SetAsideFolder(
                    path=Path(entry.path), created=created.replace(tzinfo=timezone.utc)
                )
            )
    return sorted(found, key=lambda folder: folder.path.name)


def clear_set_aside_folders(directory: Path, folders: Sequence[SetAsideFolder]) -> None:
    """Delete `folders`, which :func:`set_aside_folders` listed in `directory`.

    ``omphjc-set-aside/`` itself is deleted once it is empty.

    Raises
    ------
    StampError
        If `directory` has no stamp. Nothing is changed in that case.
    ValueError
        If a folder is not in ``omphjc-set-aside/`` of `directory`, or is a
        symbolic link. Nothing is changed in that case.
    """
    if not folders:
        return
    if read_stamp(directory) is None:
        raise StampError(
            f"{directory} holds {SET_ASIDE_DIR}/ but has no omphjc stamp; "
            "nothing is changed"
        )
    set_aside_dir = directory / SET_ASIDE_DIR
    remove_inside(set_aside_dir, [folder.path for folder in folders])
    if not any(set_aside_dir.iterdir()):
        set_aside_dir.rmdir()


def _set_aside(directory: Path, artifacts: Mapping[str, Path]) -> Path:
    """Move `artifacts` into a new folder under ``omphjc-set-aside/``; return it."""
    set_aside_dir = inside(directory, SET_ASIDE_DIR)
    set_aside_dir.mkdir(exist_ok=True)
    created = datetime.now(timezone.utc).strftime(COMPACT_UTC_FORMAT)
    folder = Path(tempfile.mkdtemp(dir=set_aside_dir, prefix=f"{created}-"))
    for name, path in artifacts.items():
        target_path = folder / name
        target_path.parent.mkdir(parents=True, exist_ok=True)
        os.rename(path, target_path)
    return folder


def _replace_stamp(directory: Path, stamp: Stamp) -> None:
    write_text_atomically(directory / STAMP_FILE, _stamp_text(stamp))


def _stamp_text(stamp: Stamp) -> str:
    return json.dumps(stamp.as_record(), indent=2) + "\n"
