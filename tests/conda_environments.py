"""Fake conda environments, for the tests of programs that conda installs."""

import json
from pathlib import Path


def install_program(environment_dir: Path, program_name: str) -> Path:
    """Put an executable ``bin/<program_name>`` in `environment_dir` and return it."""
    program_path = environment_dir / "bin" / program_name
    program_path.parent.mkdir(parents=True, exist_ok=True)
    program_path.write_text("#!/bin/sh\n")
    program_path.chmod(0o755)
    return program_path


def write_package_record(
    environment_dir: Path, name: str, version: str, files: list[str]
) -> Path:
    """Write conda's record of the package `name` in `environment_dir`.

    The record is named as conda names it, ``<name>-<version>-<build>.json``.
    """
    record_path = environment_dir / "conda-meta" / f"{name}-{version}-h0_0.json"
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"build": "h0_0", "name": name, "version": version, "files": files}
    record_path.write_text(json.dumps(record))
    return record_path
