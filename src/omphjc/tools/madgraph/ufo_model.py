"""UFOModel, the format of a UFO model directory.

A UFO model (Universal FeynRules Output, https://arxiv.org/abs/1108.2040) is
the directory of Python files from which MadGraph imports a physics model.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from omphjc.file_access import PathKind
from omphjc.filetree import HIDDEN_NAME_PATTERNS, tree_files
from omphjc.formats.binary_file import BinaryFile
from omphjc.formats.file_content import FileContent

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

    Hidden files, such as ``.DS_Store``, and the caches that an import of the
    model writes (:data:`IMPORT_CACHE_PATTERNS`) are not part of the model
    (:attr:`excluded_patterns`), so a model keeps its fingerprint when MadGraph
    imports it. Empty directories are left out too.

    Parameters
    ----------
    file_hashes : dict[str, str]
        The SHA-256 hash of each file, in hexadecimal. The key is the path of
        the file relative to the model directory, written with ``/``.
    """

    format_name: ClassVar[str] = "ufo_model"
    record_version: ClassVar[int] = 1
    path_kind: ClassVar[PathKind] = "directory"
    excluded_patterns: ClassVar[tuple[str, ...]] = (
        *HIDDEN_NAME_PATTERNS,
        *IMPORT_CACHE_PATTERNS,
    )

    file_hashes: dict[str, str]

    @classmethod
    def read(cls, path: Path) -> "UFOModel":
        """Return the content of the model directory at `path`.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a directory, or a folder or file of the model
            cannot be read, such as a symbolic link or a named pipe. The
            message names the entry that cannot be read.
        """
        file_hashes = {}
        for file_path in tree_files(path, cls.excluded_patterns):
            relative_path = file_path.relative_to(path).as_posix()
            file_hashes[relative_path] = BinaryFile.read(file_path).content_sha256
        return cls(file_hashes)

    def content_record(self) -> dict[str, str]:
        """Return the hash of each file by its relative path."""
        return self.file_hashes

    @classmethod
    def n_bytes(cls, path: Path) -> int:
        """Return the total size of the files of the model directory at `path`.

        The files are those that the fingerprint covers, so what is not part
        of the model is left out.
        """
        return sum(
            BinaryFile.n_bytes(file_path)
            for file_path in tree_files(path, cls.excluded_patterns)
        )
