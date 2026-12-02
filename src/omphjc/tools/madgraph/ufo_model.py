"""UFOModel, the format of a UFO model directory.

A UFO model (Universal FeynRules Output, https://arxiv.org/abs/1108.2040) is
the directory of Python files from which MadGraph imports a physics model.
"""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import ClassVar

from omphjc.formats.binary_file import BinaryFile
from omphjc.formats.file_content import FileContent
from omphjc.formats.file_record import FileRecord

# The names of the caches that an import of a model leaves in its directory, as
# glob patterns. MadGraph writes its cache of the model there, py3_model.pkl
# (import_full_model in models/import_ufo.py,
# https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/models/import_ufo.py#L454-L456),
# and Python writes the byte code of the model's modules to __pycache__
# (https://docs.python.org/3.12/tutorial/modules.html#compiled-python-files).
IMPORT_CACHE_PATTERNS = ("__pycache__", "*.pkl")


@dataclass(frozen=True)
class UFOModel(FileContent):
    """The files of a UFO model directory, each with the hash of its bytes.

    The caches that an import of the model writes
    (:data:`IMPORT_CACHE_PATTERNS`) are left out, so a model has the same
    fingerprint before and after MadGraph imports it. Empty directories are
    left out too.

    Parameters
    ----------
    file_hashes : dict[str, str]
        The SHA-256 hash of each file, in hexadecimal. The key is the path of
        the file relative to the model directory, written with ``/``.
    """

    format_name: ClassVar[str] = "ufo_model"
    record_version: ClassVar[int] = 1

    file_hashes: dict[str, str]

    @classmethod
    def read(cls, path: Path) -> "UFOModel":
        """Return the content of the model directory at `path`.

        Raises
        ------
        FileNotFoundError
            If `path` does not exist.
        NotADirectoryError
            If `path` is not a directory.
        ValueError
            If the directory holds a symbolic link.
        """
        file_hashes = {}
        for file_path in cls._content_files(path):
            relative_path = file_path.relative_to(path).as_posix()
            file_hashes[relative_path] = BinaryFile.read(file_path).content_sha256
        return cls(file_hashes)

    def content_record(self) -> dict[str, str]:
        """Return the hash of each file by its relative path."""
        return self.file_hashes

    @classmethod
    def record_file(cls, path: Path) -> FileRecord:
        """Return the record of the model directory at `path`.

        Its size is the total size of the files that the fingerprint covers,
        so the caches of an import are left out.
        """
        model = cls.read(path)
        n_bytes = sum((path / name).stat().st_size for name in model.file_hashes)
        return FileRecord(path, n_bytes, model.fingerprint())

    @classmethod
    def _content_files(cls, parent_dir: Path) -> Iterator[Path]:
        """Yield each file under `parent_dir`, without the caches of an import."""
        with os.scandir(parent_dir) as entries:
            for entry in entries:
                if any(fnmatch(entry.name, name) for name in IMPORT_CACHE_PATTERNS):
                    continue
                if entry.is_symlink():
                    raise ValueError(
                        f"{entry.path} is a symbolic link. Replace it with the file "
                        "or directory that it points to."
                    )
                if entry.is_dir():
                    yield from cls._content_files(Path(entry.path))
                else:
                    yield Path(entry.path)
