"""TaskFile, a file that a task makes or reads, and TaskIO, the files of one task."""

import contextlib
import os
import re
import shutil
import stat
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Any

from omphjc.exceptions import UnreadableFileError
from omphjc.file_access import (
    PathKind,
    open_regular_file,
    reading,
    validate_path,
    validated_stat,
)
from omphjc.filetree import make_link, path_dependencies
from omphjc.formats.file_content import FileContent
from omphjc.jobs.identity import TaskIdentity
from omphjc.safe_paths import (
    BaseDirectories,
    NameRule,
    inside,
    lexical_path,
    normalize_path,
    relative_posix_path,
    require_name,
)

# A fingerprint, as FileContent.fingerprint writes it: lhe-v1:<hash>.
_FINGERPRINT_PATTERN = re.compile(r"[^:]+-v\d+:.+")


@dataclass(frozen=True)
class TaskFile:
    """A file that a task makes or reads.

    A task gives its outputs and its inputs as task files, by name
    (:attr:`Task.outputs <omphjc.jobs.task.Task.outputs>`,
    :attr:`Task.inputs <omphjc.jobs.task.Task.inputs>`). A program takes a
    file by its path, and Python code reads it with :meth:`load`::

        events = self.inputs["events"]
        events.path         # the file, for a program that reads it
        events.load()       # its content, as an object of its format class
        events.fingerprint  # the fingerprint of that content

    A field that is not known yet is ``None``. An output has no fingerprint
    and no size until a run makes it. The record of a task holds its files
    without a format: a file to read is taken from the outputs or the inputs
    of a task, which give its format. It holds each path relative to a
    directory that it names, its base (:attr:`Task.base_dirs
    <omphjc.jobs.task.Task.base_dirs>`).

    Parameters
    ----------
    task : str or None
        The name of the task that makes the file. It is ``None`` for a file
        that no task made, such as a card given by its path.
    path : Path
        Where the file is, as an absolute path. As :meth:`as_record` writes
        it and :meth:`from_record` reads it, the path is relative to the
        directory that `base` names. A directory, such as a UFO model, is a
        file of a format that reads directories.
    format : type[FileContent] or None, optional
        The class that reads the file.
    fingerprint : str or None, optional
        The fingerprint of the file's content in its format
        (:meth:`FileContent.fingerprint`).
    n_bytes : int or None, optional
        The size of the file in bytes when it was fingerprinted
        (:meth:`FileContent.n_bytes`). A job compares it with the file to tell
        whether the file has changed since.
    base : str or None, optional
        The name of the directory that `path` is relative to, such as
        ``"task"``, in a file as the record of a task holds it. It is
        ``None`` when `path` is absolute.
    output : str or None, optional
        The name of the file among the outputs of `task`
        (:meth:`Task.produces <omphjc.jobs.task.Task.produces>`), such as
        ``"events"``. It is ``None`` for a file that no task made.
    """

    task: str | None
    path: Path
    format: type[FileContent] | None = None
    fingerprint: str | None = None
    n_bytes: int | None = None
    base: str | None = None
    output: str | None = None

    def load(self) -> FileContent:
        """Read the file and return its content, an object of :attr:`format`.

        Raises
        ------
        ValueError
            If the file has no format.
        """
        return self._format_class().read(self.path)

    def fingerprinted(self) -> "TaskFile":
        """Return a copy with the fingerprint and the size of the file as it is now.

        The format class reads the file once.

        Raises
        ------
        ValueError
            If the file has no format.
        FileReadError
            If the format cannot read the file, such as a
            :class:`~omphjc.exceptions.MissingFileError` where nothing is.
        """
        format_class = self._format_class()
        return replace(
            self,
            fingerprint=format_class.read(self.path).fingerprint(),
            n_bytes=format_class.n_bytes(self.path),
        )

    def as_record(self) -> dict[str, Any]:
        """Return what ``task.json`` keeps of the file: base, path, size, fingerprint.

        The record of a task writes the names of the file's task and output
        beside these, and the task gives the format.

        Raises
        ------
        ValueError
            If the file names no base, or its path is absolute: a record
            holds each path relative to a base directory that it names
            (:meth:`relative_to`).
            Also if the file has no size or no fingerprint, as a file has
            until it is fingerprinted (:meth:`fingerprinted`).
            Also if a component of its path is a name that :meth:`from_record`
            refuses (:attr:`~omphjc.safe_paths.NameRule.CONTAINED`), such as
            ``aux.tcl``, so that no record is written that cannot be read back.
            Also if it names only one of its task and its output, which
            :meth:`from_record` refuses too.
        """
        if self.base is None or self.path.is_absolute():
            raise ValueError(
                "the record of a task holds each path relative to a base "
                f"directory that it names, got {self.path}"
            )
        path = relative_posix_path(self.path.as_posix(), rule=NameRule.CONTAINED)
        if self.n_bytes is None or self.fingerprint is None:
            raise ValueError(
                f"the record of {self.path} must hold its size and its "
                "fingerprint, which TaskFile.fingerprinted() gives, got "
                f"{self.n_bytes!r} and {self.fingerprint!r}"
            )
        self._validate_task_and_output(self.task, self.output, path)
        return {
            "base": self.base,
            "path": path.as_posix(),
            "n_bytes": self.n_bytes,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_record(
        cls, record: Mapping[str, Any], task: str | None, output: str | None
    ) -> "TaskFile":
        """Return the file that `record` holds, the output `output` of the task `task`.

        `task` and `output` are both ``None`` for a file that no task made.
        `record` is the file as :meth:`as_record` writes it, and its base and
        its path are kept as written (:meth:`resolved` makes the path full).

        Raises
        ------
        ValueError
            If the record holds no size or no fingerprint, a base that is not
            a plain name, or a path that leaves its base directory, such as
            one with ``..``, as a record edited by hand may. If only one of
            `task` and `output` is given, or either is not text.
        """
        written_base = record["base"]
        if not isinstance(written_base, str):
            raise ValueError(
                f"the record of a file must name its base as text, got {written_base!r}"
            )
        file_base = require_name(written_base, NameRule.PLAIN, what="base")
        written_path = record["path"]
        if not isinstance(written_path, str):
            raise ValueError(
                f"the record of a file must hold its path as text, got {written_path!r}"
            )
        path = relative_posix_path(written_path, rule=NameRule.CONTAINED)
        n_bytes = record["n_bytes"]
        fingerprint = record["fingerprint"]
        if isinstance(n_bytes, bool) or not isinstance(n_bytes, int) or n_bytes < 0:
            raise ValueError(
                f"the record of {path} must hold its size in bytes, got {n_bytes!r}"
            )
        if not (
            isinstance(fingerprint, str) and _FINGERPRINT_PATTERN.fullmatch(fingerprint)
        ):
            raise ValueError(
                f"the record of {path} must hold a fingerprint such as "
                f'"lhe-v1:<hash>", got {fingerprint!r}'
            )
        cls._validate_task_and_output(task, output, path)
        return cls(
            task=task,
            path=path,
            fingerprint=fingerprint,
            n_bytes=n_bytes,
            base=file_base,
            output=output,
        )

    def resolved(self, base_dirs: BaseDirectories) -> "TaskFile":
        """Return the file with its full path, made from its base and its path.

        Its base is the name of one of `base_dirs`. A file without a base is
        returned as it is.

        Raises
        ------
        ValueError
            If `base_dirs` has no base of that name.
        """
        if self.base is None:
            return self
        return replace(
            self, path=base_dirs.resolved_path(self.base, self.path), base=None
        )

    def relative_to(self, base_dirs: BaseDirectories) -> "TaskFile":
        """Return the file with its path relative to the nearest of `base_dirs`.

        The name of that directory becomes the base of the file.

        Raises
        ------
        ValueError
            If the file is in none of `base_dirs`.
        """
        file_base, path = base_dirs.relative_path(self.path)
        return replace(self, path=path, base=file_base)

    @staticmethod
    def _validate_task_and_output(task: object, output: object, path: Path) -> None:
        """Refuse a file at `path` that names one of its task and its output alone.

        A file that a task made names both, as text; any other file names
        neither.
        """
        names = (task, output)
        if names != (None, None) and not all(isinstance(name, str) for name in names):
            raise ValueError(
                f"the record of {path} must name both the task that made the file "
                f"and its output, or neither, got {task!r} and {output!r}"
            )

    def _format_class(self) -> type[FileContent]:
        """Return the format of the file, which must be known."""
        if self.format is None:
            raise ValueError(
                f"no format is given to read {self.path}; take the file from the "
                "outputs or the inputs of a task, which give its format"
            )
        return self.format


def _same_file(first: os.stat_result | None, second: os.stat_result | None) -> bool:
    """Compare file identities only when both entries exist."""
    return first is not None and second is not None and os.path.samestat(first, second)


class TaskIO:
    """The files that one task reads and makes.

    Each task holds its files in one container
    (:attr:`Task.files <omphjc.jobs.task.Task.files>`):

    - the inputs, the files that a run reads, once the task has found them
      (:meth:`set_inputs`);
    - the outputs, the files that every run makes, which the task declares
      when it is made (:meth:`declare_outputs`).

    The container places the inputs of a run, gives the record of each input,
    and checks and fingerprints the outputs.
    :meth:`Task.run <omphjc.jobs.task.Task.run>` orders these steps.

    Parameters
    ----------
    identity : TaskIdentity
        The identity of the task, which the messages name.
    base_dirs : BaseDirectories
        The base directories of the task
        (:attr:`Task.base_dirs <omphjc.jobs.task.Task.base_dirs>`). A run
        reads a file in the directory of the base ``"project"`` where it is,
        and a file from outside it in the directory of the base ``"task"``.
    placed_inputs_dir : str
        The folder of the task directory that holds the input files from
        outside the project, such as ``"inputs"``.
    """

    def __init__(
        self,
        identity: TaskIdentity,
        base_dirs: BaseDirectories,
        *,
        placed_inputs_dir: str,
    ) -> None:
        self._identity = identity
        self._base_dirs = base_dirs
        self._placed_inputs_dir = placed_inputs_dir
        self._inputs: dict[str, TaskFile] | None = None
        self._declared_outputs: dict[str, TaskFile] = {}
        self._outputs: dict[str, TaskFile] = {}

    @property
    def inputs(self) -> dict[str, TaskFile]:
        """The files that the task reads, by the name of the input.

        Raises
        ------
        RuntimeError
            If the inputs are not set (:meth:`set_inputs`).
        """
        if self._inputs is None:
            raise RuntimeError(
                f'The inputs of the task "{self._identity.name}" are not set. Call '
                "prepare() before reading them."
            )
        return dict(self._inputs)

    def set_inputs(self, inputs: Mapping[str, TaskFile]) -> None:
        """Hold `inputs` as the files that the task reads, by the name of the input."""
        self._inputs = dict(inputs)

    def clear_inputs(self) -> None:
        """Hold no inputs, as before the task found them."""
        self._inputs = None

    def validate_cleanup(
        self, inputs: Mapping[str, TaskFile], paths: tuple[str, ...]
    ) -> None:
        """Reject a run if removing or replacing a path would affect an input.

        Check every link and directory needed to reach the input. A link
        inside an artifact will disappear even if it leads outside the task.
        Keep file lookups local to this check so that a rerun sees changes.

        Parameters
        ----------
        inputs : Mapping[str, TaskFile]
            Files and directories selected for this run, keyed by input name.
        paths : tuple of str
            Paths the run removes or replaces, relative to the task directory.

        Raises
        ------
        ValueError
            If cleanup would remove an input, part of it or a path it needs.
        """
        if not inputs or not paths:
            return
        task_dir = self._base_dirs.get_dir("task")
        resolved_dir = normalize_path(task_dir)
        targets = [resolved_dir / relative_posix_path(name) for name in paths]

        @cache
        def status(path: Path) -> os.stat_result | None:
            # Cleanup removes an artifact link itself, leaving its target alone.
            return validated_stat(path, "any", required=False, follow_symlinks=False)

        def contains(directory: Path, path: Path) -> bool:
            """Compare the entry and its ancestors, even across mount points."""
            if path.is_relative_to(directory):
                return True
            entry = status(directory)
            if entry is None:
                return False
            if stat.S_ISDIR(entry.st_mode):
                # Two paths to the same directory can have different depths.
                return any(
                    _same_file(entry, status(ancestor))
                    for ancestor in (path, *path.parents)
                )
            # Removing a separate hard link leaves the input reachable.
            same_entry = entry.st_nlink == 1 or (
                directory.name.casefold() == path.name.casefold()
                and _same_file(status(directory.parent), status(path.parent))
            )
            return same_entry and _same_file(entry, status(path))

        for name, source in inputs.items():
            resolved, dependencies = path_dependencies(source.path)
            for target in targets:
                if (
                    contains(resolved, target)
                    or contains(target, resolved)
                    or any(contains(target, entry) for entry in dependencies)
                ):
                    raise ValueError(
                        f"The {name} input of {self._identity.name} at {source.path} "
                        f"overlaps {target}, which the run removes or replaces. "
                        "Use a copy outside the task directory."
                    )

    def place(self, inputs: Mapping[str, TaskFile], *, link: bool) -> None:
        """Copy or link into the task directory each input file from outside the project.

        `inputs` are the files that the task reads, by the name of the input.
        A file in the project is read where it is. A file outside it is
        copied, or linked when `link` is set, to
        ``<placed_inputs_dir>/<input name>/<file name>`` in the task
        directory. The container then holds `inputs` as its inputs, each
        where the run reads it, with the fingerprint and the size of the
        original.

        Raises
        ------
        FileReadError
            If the source is missing or no longer has the kind its format reads.
        FileExistsError
            If the destination of a copy is already occupied.
        ValueError
            If a link cannot be made, because something is already where it
            goes or the system cannot make a symbolic link.
        """
        placed_inputs = dict(inputs)
        for input_name, input_file in inputs.items():
            if self._base_dirs.contains("project", input_file.path):
                continue
            placed_path = self._placed_path(input_name, input_file)
            placed_path.parent.mkdir(parents=True, exist_ok=True)
            source = input_file.path
            kind: PathKind = input_file.format.path_kind if input_file.format else "any"
            if kind == "any":
                with reading(source):
                    kind = (
                        "directory" if stat.S_ISDIR(source.stat().st_mode) else "file"
                    )
            elif link or kind == "directory":
                # A file copy checks the source at open. Links and tree copies
                # need the check here in case the input changed after prepare().
                validate_path(source, kind)
            if link:
                make_link(
                    placed_path,
                    source,
                    remedy=f'Run the task "{self._identity.name}" without '
                    "--link-inputs (link_inputs=False) to copy its input "
                    f'"{input_name}" instead.',
                )
            elif kind == "directory":
                shutil.copytree(source, placed_path)
            else:
                with (
                    open_regular_file(source) as reader,
                    placed_path.open("xb") as writer,
                ):
                    shutil.copyfileobj(reader, writer)
            placed_inputs[input_name] = replace(input_file, path=placed_path)
        self._inputs = placed_inputs

    def recorded_inputs(self, inputs: Mapping[str, TaskFile]) -> dict[str, TaskFile]:
        """Return the files that the record of a run holds as its inputs.

        `inputs` are the files that the task reads, by the name of the input.
        Each is recorded where the run reads it (:meth:`place`), with the task
        that made it, its size and its fingerprint, and without its format,
        which ``task.json`` does not keep.

        Raises
        ------
        ValueError
            If a file has no fingerprint.
        """
        recorded_inputs = {}
        for input_name, input_file in inputs.items():
            if input_file.fingerprint is None:
                raise ValueError(
                    f'The {input_name} input of the task "{self._identity.name}" '
                    "has no fingerprint to record"
                )
            recorded_inputs[input_name] = replace(
                input_file,
                path=self._placed_path(input_name, input_file),
                format=None,
            )
        return recorded_inputs

    @property
    def outputs(self) -> dict[str, TaskFile]:
        """The files that every run of the task makes, by the name of the output.

        They are the outputs that the task declares, until the container
        keeps the outputs of a record (:meth:`keep_outputs`).
        """
        return dict(self._outputs)

    def declare_outputs(self, outputs: Mapping[str, TaskFile]) -> None:
        """Hold `outputs` as the files that every run of the task makes.

        The task declares them when it is made
        (:meth:`Task.produces <omphjc.jobs.task.Task.produces>`), each with
        its absolute path and its format, and with no size and no fingerprint.
        Each one is given its name (:attr:`TaskFile.output`). Each run is
        checked against them (:meth:`validate_outputs`).
        """
        named_outputs = {
            name: replace(output, output=name) for name, output in outputs.items()
        }
        self._declared_outputs = named_outputs
        self._outputs = dict(named_outputs)

    def recorded_outputs(
        self, record_outputs: Mapping[str, TaskFile]
    ) -> dict[str, TaskFile]:
        """Return the outputs of a record of the task, each with its format.

        `record_outputs` are the outputs that a record of the task holds
        (:attr:`TaskRecord.outputs <omphjc.jobs.task_record.TaskRecord.outputs>`),
        each with its path, its size and its fingerprint. The output that the
        task declares gives its format.
        """
        return {
            name: replace(record_outputs[name], format=output.format)
            for name, output in self._declared_outputs.items()
            if name in record_outputs
        }

    def keep_outputs(self, record_outputs: Mapping[str, TaskFile]) -> None:
        """Hold the outputs of a record of the task, each with its format.

        `record_outputs` are the outputs of a record whose latest run is done:
        the record of a run that has just ended, or of a result that is kept
        (:meth:`recorded_outputs`).
        """
        self._outputs = self.recorded_outputs(record_outputs)

    def validate_outputs(self) -> None:
        """Refuse a run that left out an output that the task declares.

        No file is read, so a run that left out an output is refused before
        any output is fingerprinted. An output whose path cannot be looked at
        is not one that was left out: it is refused when it is fingerprinted
        (:meth:`fingerprinted_outputs`).

        Raises
        ------
        FileNotFoundError
            If nothing is at the path of an output. The message names each one.
        """
        missing = []
        for name, output in self._declared_outputs.items():
            with contextlib.suppress(UnreadableFileError):
                if validate_path(output.path, "any", required=False) is None:
                    missing.append(f"{name} ({output.path})")
        if missing:
            outputs = "output" if len(missing) == 1 else "outputs"
            raise FileNotFoundError(
                f'The run of the task "{self._identity.name}" did not make its '
                f"{outputs} {', '.join(missing)}"
            )

    def fingerprinted_outputs(self) -> dict[str, TaskFile]:
        """Return the declared outputs, each fingerprinted as the run left it."""
        return {
            name: output.fingerprinted()
            for name, output in self._declared_outputs.items()
        }

    def validate_result(
        self,
        result_outputs: Mapping[str, TaskFile],
        outputs: Mapping[str, TaskFile],
    ) -> None:
        """Refuse a result that lacks one of `outputs`, the outputs of the task.

        `result_outputs` are the outputs of the result of a run
        (:attr:`RunResult.outputs <omphjc.jobs.task_record.RunResult.outputs>`).
        A class that carries out its run in its own way
        (:meth:`Task.run_protocol <omphjc.jobs.task.Task.run_protocol>`) makes
        its own result, which this checks against the outputs that the task
        gives (:attr:`Task.outputs <omphjc.jobs.task.Task.outputs>`).

        Raises
        ------
        ValueError
            If `result_outputs` has no output of a name in `outputs`.
        """
        for name in outputs:
            if name not in result_outputs:
                raise ValueError(
                    f"{self._identity.name} declares the output {name}, but its "
                    "run made none"
                )

    def _placed_path(self, input_name: str, input_file: TaskFile) -> Path:
        """Return where a run reads the file of the input `input_name`.

        A file in the project is read where it is. A file from outside it is
        read from ``<placed_inputs_dir>/<input name>/<file name>`` in the task
        directory.
        """
        if self._base_dirs.contains("project", input_file.path):
            return lexical_path(input_file.path)
        placed_dir = inside(
            self._base_dirs.get_dir("task"), self._placed_inputs_dir, input_name
        )
        return inside(placed_dir, input_file.path.name, rule=NameRule.CONTAINED)
