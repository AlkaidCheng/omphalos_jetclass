import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from omphjc.config_paths import config_dir
from omphjc.exceptions import MissingFileError, UnreadableFileError
from omphjc.tools.madgraph.ufo_model import UFOModel

FILES = {
    "particles.py": "particles\n",
    "restrict_ckm.dat": "ckm\n",
    "docs/notes.txt": "notes\n",
}


def write_model(model_dir: Path) -> Path:
    """Write the files of `FILES` into `model_dir` and return it."""
    for relative_path, text in FILES.items():
        path = model_dir / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return model_dir


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_a_model_directory_holds_the_hash_of_each_file(tmp_path: Path) -> None:
    model = UFOModel.read(write_model(tmp_path / "heft"))
    assert model == UFOModel(
        {relative_path: sha256(text) for relative_path, text in FILES.items()}
    )
    assert model.fingerprint().startswith("ufo_model-v1:")


def test_equal_files_give_the_same_fingerprint_in_any_directory(
    tmp_path: Path,
) -> None:
    first = UFOModel.read(write_model(tmp_path / "heft"))
    second = UFOModel.read(write_model(tmp_path / "elsewhere" / "copy"))
    assert first.fingerprint() == second.fingerprint()


def test_the_size_of_a_model_is_the_total_size_of_its_files(
    tmp_path: Path,
) -> None:
    model_dir = write_model(tmp_path / "heft")
    (model_dir / "py3_model.pkl").write_bytes(b"cache")
    total_size = sum(len(text.encode()) for text in FILES.values())
    assert UFOModel.n_bytes(model_dir) == total_size


def test_the_caches_of_an_import_and_hidden_files_are_left_out(
    tmp_path: Path,
) -> None:
    model_dir = write_model(tmp_path / "heft")
    before = UFOModel.read(model_dir)
    (model_dir / "py3_model.pkl").write_bytes(b"cache")
    (model_dir / "docs" / "model.pkl").write_bytes(b"cache")
    for cache_dir in (model_dir / "__pycache__", model_dir / "docs" / "__pycache__"):
        cache_dir.mkdir()
        (cache_dir / "particles.cpython-312.pyc").write_bytes(b"byte code")
    (model_dir / ".DS_Store").write_bytes(b"folder view")
    (model_dir / "docs" / ".notes.txt.swp").write_bytes(b"swap")
    assert UFOModel.read(model_dir) == before


@pytest.mark.parametrize("change", ["edit", "rename", "add", "remove"])
def test_a_changed_file_changes_the_fingerprint(tmp_path: Path, change: str) -> None:
    model_dir = write_model(tmp_path / "heft")
    before = UFOModel.read(model_dir).fingerprint()
    path = model_dir / "docs" / "notes.txt"
    if change == "edit":
        path.write_text("Notes\n", encoding="utf-8")
    elif change == "rename":
        path.rename(model_dir / "notes.txt")
    elif change == "add":
        (model_dir / "docs" / "more.txt").write_text("more\n", encoding="utf-8")
    else:
        path.unlink()
    assert UFOModel.read(model_dir).fingerprint() != before


def test_an_empty_directory_holds_no_file(tmp_path: Path) -> None:
    (tmp_path / "empty" / "docs").mkdir(parents=True)
    assert UFOModel.read(tmp_path / "empty") == UFOModel({})


@pytest.mark.parametrize("target", ["particles.py", "docs"])
def test_a_symbolic_link_in_the_directory_is_refused(
    tmp_path: Path, target: str
) -> None:
    model_dir = write_model(tmp_path / "heft")
    link_path = model_dir / "link"
    link_path.symlink_to(model_dir / target)
    message = (
        f"{link_path} is a symbolic link.\nReplace it with the file or directory "
        "that it points to."
    )
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        UFOModel.read(model_dir)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the system has no named pipe")
def test_a_named_pipe_in_the_directory_is_refused(tmp_path: Path) -> None:
    model_dir = write_model(tmp_path / "heft")
    pipe_path = model_dir / "docs" / "pipe"
    os.mkfifo(pipe_path)
    message = f"{pipe_path} is a named pipe"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        UFOModel.read(model_dir)


def test_a_link_to_a_model_directory_is_read_as_the_directory(
    tmp_path: Path,
) -> None:
    model_dir = write_model(tmp_path / "heft")
    (tmp_path / "link").symlink_to(model_dir)
    assert UFOModel.read(tmp_path / "link") == UFOModel.read(model_dir)


def test_a_path_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    file_path = write_model(tmp_path / "heft") / "particles.py"
    message = f"{file_path} is not a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        UFOModel.read(file_path)
    missing = f"{tmp_path / 'missing'} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(missing)}$"):
        UFOModel.read(tmp_path / "missing")


@pytest.mark.parametrize("model", ["heft", "heft_c_mass_jetclass"])
def test_an_included_model_holds_its_recorded_hashes(model: str) -> None:
    checksums = json.loads((config_dir() / "checksums.json").read_text())["files"]
    prefix = f"models/{model}/"
    expected = {
        path.removeprefix(prefix): file_hash
        for path, file_hash in checksums.items()
        if path.startswith(prefix)
    }
    assert expected
    assert UFOModel.read(config_dir() / "models" / model).file_hashes == expected
