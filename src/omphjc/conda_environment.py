"""A conda environment, the records of its packages and the versions they state."""

import contextlib
import glob
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from omphjc.filetree import link_chain
from omphjc.formats import JSONFile
from omphjc.programs import VersionSource

# conda keeps the record of each installed package in conda-meta of the
# environment, named as the package file without its extension,
# <name>-<version>-<build>.json, and passes over a record whose name, version and
# build are not those of its file name (PrefixData._get_json_fn and
# _load_single_record,
# https://github.com/conda/conda/blob/26.3.2/conda/core/prefix_data.py#L476-L496
# and https://github.com/conda/conda/blob/26.3.2/conda/core/prefix_data.py#L637-L645).
# The environment of a file is the nearest folder, from the file upwards, that
# holds conda-meta (which_prefix,
# https://github.com/conda/conda/blob/26.3.2/conda/cli/main_package.py#L289-L302).
_RECORDS_DIR = "conda-meta"
_RECORD_SUFFIX = ".json"

# The programs of an environment are in bin, and on Windows also in Library/bin,
# Library/usr/bin, Library/mingw-w64/bin and Scripts (_get_path_dirs,
# https://github.com/conda/conda/blob/26.3.2/conda/activate.py#L601-L642).
# With always_softlink, the files of an environment are symbolic links into the
# package cache, outside the environment (always_softlink,
# https://github.com/conda/conda/blob/26.3.2/conda/base/context.py#L1469-L1478).
# To find the package of a file, conda compares the file with each file of a
# record as the system compares paths: on Windows without case and with "/" read
# as "\" (which_package and paths_equal,
# https://github.com/conda/conda/blob/26.3.2/conda/cli/main_package.py#L267-L286
# and https://github.com/conda/conda/blob/26.3.2/conda/common/path/__init__.py#L109-L119).


@dataclass(frozen=True)
class CondaPackageRecord:
    """The record that conda keeps of a package installed in an environment.

    Parameters
    ----------
    name : str
        The name of the package, such as ``"delphes"``.
    version : str
        The version of the package, such as ``"3.5.1"``.
    build : str
        The build of the package, such as ``"h8af8532_3"``.
    files : tuple of str
        The files that the package installed, relative to the folder of the
        environment, such as ``"bin/DelphesROOT"``.
    """

    name: str
    version: str
    build: str
    files: tuple[str, ...]

    @classmethod
    def read(cls, path: Path) -> "CondaPackageRecord":
        """Return the record in the JSON file at `path`.

        Raises
        ------
        FileNotFoundError
            If no file is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        InvalidFileError
            If the file is not UTF-8 text or not JSON.
        ValueError
            If the record lacks the texts ``name``, ``version`` and ``build`` or
            the list of texts ``files``.
        """
        value = JSONFile.read(path).value
        entries = value if isinstance(value, dict) else {}
        name, version, build, files = (
            entries.get(key) for key in ("name", "version", "build", "files")
        )
        if not (
            isinstance(name, str)
            and isinstance(version, str)
            and isinstance(build, str)
            and isinstance(files, list)
            and all(isinstance(file, str) for file in files)
        ):
            raise ValueError(
                f"{path} is not the record of a conda package: it needs the texts "
                '"name", "version" and "build" and the list "files"'
            )
        return cls(name, version, build, tuple(files))

    @classmethod
    def find(cls, environment_dir: Path, name: str) -> "CondaPackageRecord | None":
        """Return the record of the package `name` in an environment, or ``None``.

        The record is looked for in the environment at `environment_dir`, and is
        ``None`` when the package is not installed there. As conda does, a record
        counts only when its file name, ``<name>-<version>-<build>.json``, agrees
        with its content. A record that cannot be read is passed over.
        """
        records_dir = environment_dir / _RECORDS_DIR
        pattern = f"{glob.escape(name)}-*{_RECORD_SUFFIX}"
        for record_path in sorted(records_dir.glob(pattern)):
            stem = record_path.name.removesuffix(_RECORD_SUFFIX)
            try:
                record = cls.read(record_path)
            except (OSError, ValueError):
                continue
            fields = [record.name, record.version, record.build]
            if record.name == name and stem.rsplit("-", 2) == fields:
                return record
        return None


@dataclass(frozen=True)
class CondaEnvironment:
    """A conda environment, which holds the record of each package installed in it.

    Parameters
    ----------
    environment_dir : Path
        The folder of the environment, the one that holds ``conda-meta``.

    Examples
    --------
    The environment in which the package ``delphes`` installed ``DelphesROOT``,
    and the versions of Delphes and Pythia 8 installed in it:

    >>> environment = CondaEnvironment.for_program(
    ...     Path("/opt/conda/envs/hep/bin/DelphesROOT"), ["delphes"]
    ... )
    >>> environment.environment_dir
    PosixPath('/opt/conda/envs/hep')
    >>> environment.package_record("delphes").version
    '3.5.1'
    >>> environment.package_record("pythia8").version
    '8.312'

    A program that no package of an environment lists, such as one built from
    source, has no environment:

    >>> CondaEnvironment.for_program(
    ...     Path("/usr/local/bin/DelphesROOT"), ["delphes"]
    ... ) is None
    True
    """

    environment_dir: Path

    @classmethod
    def for_program(
        cls, program_path: Path, package_names: Iterable[str]
    ) -> "CondaEnvironment | None":
        """Return the environment in which one of `package_names` installed a program.

        The program is looked for at `program_path`, then at each path that
        its symbolic links lead to in turn, such as a link on PATH that leads
        to a link of an environment. The environment of each path is found by
        :meth:`find_environment_dir`, so the program may be in ``bin`` or, on
        Windows, in ``Library/bin``, and is taken only when one of the packages
        lists the program among the files that it installed.

        Returns
        -------
        CondaEnvironment or None
            The environment, or ``None`` when none of the packages lists the
            program among the files that it installed.
        """
        names = list(package_names)
        for program_file in link_chain(program_path):
            environment_dir = cls.find_environment_dir(program_file)
            if environment_dir is not None and cls._is_installed_by(
                program_file, names, environment_dir
            ):
                return cls(environment_dir)
        return None

    @staticmethod
    def find_environment_dir(path: Path) -> Path | None:
        """Return the folder of the conda environment that holds `path`, or ``None``.

        The folder is the nearest one, from `path` upwards, that holds
        ``conda-meta``, as conda finds the environment of a file. A folder that
        cannot be searched is passed over.
        """
        for directory in (path, *path.parents):
            if os.path.isdir(directory / _RECORDS_DIR):
                return directory
        return None

    @staticmethod
    def _is_installed_by(
        program_file: Path, package_names: list[str], environment_dir: Path
    ) -> bool:
        """Tell whether one of `package_names` installed `program_file`.

        A package installed the program when its record in the environment at
        `environment_dir` lists it. A file of a record is the program when the
        two paths, compared without case and with "\\" read as "/", lead to the
        same file, so the filesystem decides whether a name in another case is
        the program.
        """
        installed_file = program_file.relative_to(environment_dir).as_posix()
        for name in package_names:
            record = CondaPackageRecord.find(environment_dir, name)
            if record is None:
                continue
            for file in record.files:
                posix_file = file.replace("\\", "/")
                if posix_file.casefold() != installed_file.casefold():
                    continue
                file_path = environment_dir.joinpath(*posix_file.split("/"))
                with contextlib.suppress(OSError):
                    if os.path.samefile(file_path, program_file):
                        return True
        return False

    def package_record(self, name: str) -> CondaPackageRecord | None:
        """Return the record of the package `name`, or ``None`` if none is installed."""
        return CondaPackageRecord.find(self.environment_dir, name)


@dataclass(frozen=True)
class CondaVersionSource(VersionSource):
    """The records of the conda environment in which a program was installed.

    The environment is the one in which one of the `packages` installed the
    program (:meth:`CondaEnvironment.for_program`), so a program that conda
    did not install takes no version from an environment it was put in.

    Parameters
    ----------
    packages : Mapping[str, str]
        The conda package of each software, by the name of the software, such
        as ``{"Delphes": "delphes", "Pythia 8": "pythia8"}``.

    Examples
    --------
    >>> source = CondaVersionSource({"Delphes": "delphes", "Pythia 8": "pythia8"})
    >>> source.read_versions(Path("/opt/conda/envs/hep/bin/DelphesPythia8"))
    {'Delphes': '3.5.1', 'Pythia 8': '8.312'}
    """

    packages: Mapping[str, str] = field(hash=False)

    def read_versions(self, program_path: Path) -> dict[str, str]:
        """Return the version of each package of the environment, by its software.

        A package that the environment does not hold is left out, and the
        mapping is empty when conda did not install the program.
        """
        environment = CondaEnvironment.for_program(program_path, self.packages.values())
        if environment is None:
            return {}
        records = {
            software: environment.package_record(package_name)
            for software, package_name in self.packages.items()
        }
        return {
            software: record.version
            for software, record in records.items()
            if record is not None
        }
