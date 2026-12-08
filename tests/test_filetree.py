import errno
import os
import stat
from pathlib import Path

import pytest

from omphjc.filetree import (
    copy_read_only,
    find_enclosing_dir,
    finish_replacing_links,
    link_paths,
    replace_links_with_copies,
    tree_files,
    write_text_atomically,
)


def test_tree_files_lists_the_files_of_every_folder_sorted(tmp_path: Path) -> None:
    for name in ("b.txt", "a/z.txt", "a/deep/y.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    (tmp_path / "empty").mkdir()
    assert tree_files(tmp_path) == [
        tmp_path / "a" / "deep" / "y.txt",
        tmp_path / "a" / "z.txt",
        tmp_path / "b.txt",
    ]


@pytest.mark.parametrize("target", ["file.txt", "folder"])
def test_tree_files_refuses_a_symbolic_link(tmp_path: Path, target: str) -> None:
    (tmp_path / "tree" / "folder").mkdir(parents=True)
    (tmp_path / "tree" / "file.txt").write_text("text")
    link_path = tmp_path / "tree" / "link"
    link_path.symlink_to(tmp_path / "tree" / target)
    message = (
        f"{link_path} is a symbolic link. Replace it with the file or directory "
        "that it points to."
    )
    with pytest.raises(ValueError) as refusal:
        tree_files(tmp_path / "tree")
    assert str(refusal.value) == message


def test_tree_files_leaves_out_the_names_that_match_a_pattern(tmp_path: Path) -> None:
    for name in ("a.txt", ".DS_Store", "cache/a.pyc", "deep/.swap/b.txt", "deep/c.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    (tmp_path / ".link").symlink_to(tmp_path / "a.txt")
    assert tree_files(tmp_path, (".*", "cache")) == [
        tmp_path / "a.txt",
        tmp_path / "deep" / "c.txt",
    ]


def test_the_nearest_directory_above_a_path_that_holds_a_file_is_found(
    tmp_path: Path,
) -> None:
    deep_dir = tmp_path / "outer" / "inner" / "deep"
    deep_dir.mkdir(parents=True)
    (tmp_path / "outer" / "marker.json").write_text("{}")
    (deep_dir / "notes.txt").write_text("text")
    assert find_enclosing_dir(deep_dir, "marker.json") == tmp_path / "outer"
    assert find_enclosing_dir(deep_dir / "notes.txt", "marker.json") == (
        tmp_path / "outer"
    )
    assert find_enclosing_dir(tmp_path / "outer", "marker.json") == tmp_path / "outer"
    (tmp_path / "outer" / "inner" / "marker.json").write_text("{}")
    assert find_enclosing_dir(deep_dir, "marker.json") == tmp_path / "outer" / "inner"
    assert find_enclosing_dir(deep_dir, "no-such-marker.json") is None
    (deep_dir / "folder.json").mkdir()
    assert find_enclosing_dir(deep_dir, "folder.json") is None


def test_copy_read_only_keeps_an_equal_file_and_refuses_another(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "run.dat"
    source_path.write_text("run\n")
    copy_dir = tmp_path / "copies"
    copy_path = copy_read_only(source_path, copy_dir, "cards/run.dat")
    assert copy_path == copy_dir / "cards" / "run.dat"
    assert copy_path.read_text() == "run\n"
    assert not copy_path.stat().st_mode & stat.S_IWUSR
    assert copy_read_only(source_path, copy_dir, "cards/run.dat") == copy_path
    other_path = copy_dir / "other.dat"
    other_path.write_text("other\n")
    message = (
        f"{other_path} is already there and is not a copy of {source_path}. "
        "Move it away."
    )
    with pytest.raises(FileExistsError) as refusal:
        copy_read_only(source_path, copy_dir, "other.dat")
    assert str(refusal.value) == message
    assert other_path.read_text() == "other\n"


def test_copy_read_only_writes_nothing_through_a_link(tmp_path: Path) -> None:
    source_path = tmp_path / "run.dat"
    source_path.write_text("run\n")
    (tmp_path / "copies").mkdir()
    (tmp_path / "copies" / "cards").symlink_to(tmp_path)
    with pytest.raises(FileExistsError, match="Move the link away"):
        copy_read_only(source_path, tmp_path / "copies", "cards/run.dat")
    assert source_path.stat().st_mode & stat.S_IWUSR


def source_tree(source_dir: Path) -> Path:
    """Make a directory of cards beside a decay file, and return it."""
    for name in ("cards/run.dat", "cards/sub/top.dat", "cards/.DS_Store", "decay.dat"):
        (source_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (source_dir / name).write_text(f"{name}\n")
    return source_dir


def test_link_paths_links_each_path_that_no_other_path_holds(tmp_path: Path) -> None:
    source_dir = source_tree(tmp_path / "source")
    link_dir = tmp_path / "links"
    paths = ["cards", "cards/run.dat", "decay.dat", "decay.dat"]
    link_paths(source_dir, link_dir, paths)
    assert sorted(path.name for path in link_dir.iterdir()) == ["cards", "decay.dat"]
    assert (link_dir / "cards").readlink() == source_dir / "cards"
    assert (link_dir / "decay.dat").readlink() == source_dir / "decay.dat"
    link_paths(source_dir, link_dir, paths)
    (link_dir / "decay.dat").unlink()
    (link_dir / "decay.dat").write_text("not a link\n")
    message = (
        f"{link_dir / 'decay.dat'} is already there and is not a link to "
        f"{source_dir / 'decay.dat'}. Move it away."
    )
    with pytest.raises(FileExistsError) as refusal:
        link_paths(source_dir, link_dir, paths)
    assert str(refusal.value) == message


def test_link_paths_says_when_the_system_cannot_make_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path, target: Path, target_is_directory: bool = False) -> None:
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    source_dir = source_tree(tmp_path / "source")
    with pytest.raises(ValueError) as refusal:
        link_paths(source_dir, tmp_path / "links", ["decay.dat"])
    assert str(refusal.value) == (
        f"{tmp_path / 'links' / 'decay.dat'} cannot be made a symbolic link to "
        f"{source_dir / 'decay.dat'}: Operation not permitted. Copy the files in "
        "place of linking them."
    )


LINKED_FILES = ["cards/run.dat", "cards/sub/top.dat", "decay.dat"]


def linked_tree(tmp_path: Path) -> Path:
    """Link the cards and the decay file of a source tree, beside another link."""
    link_dir = tmp_path / "links"
    link_paths(source_tree(tmp_path / "source"), link_dir, ["cards", "decay.dat"])
    (link_dir / "other").symlink_to(tmp_path / "source" / "decay.dat")
    return link_dir


def test_replace_links_with_copies_copies_only_the_listed_files(
    tmp_path: Path,
) -> None:
    link_dir = linked_tree(tmp_path)
    assert replace_links_with_copies(link_dir, LINKED_FILES) == ["cards", "decay.dat"]
    assert tree_files(link_dir, ["other"]) == [link_dir / name for name in LINKED_FILES]
    for name in LINKED_FILES:
        assert (link_dir / name).read_text() == f"{name}\n"
        assert not (link_dir / name).stat().st_mode & stat.S_IWUSR
    assert sorted(path.name for path in link_dir.iterdir()) == [
        "cards",
        "decay.dat",
        "other",
    ]
    assert replace_links_with_copies(link_dir, LINKED_FILES) == []


def test_finish_replacing_links_finishes_a_directory_moved_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link_dir = linked_tree(tmp_path)
    rename = Path.rename

    def stop_before_the_copy_moves(self: Path, target: Path) -> Path:
        if self.name.endswith(".copy"):
            raise KeyboardInterrupt
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", stop_before_the_copy_moves)
    with pytest.raises(KeyboardInterrupt):
        replace_links_with_copies(link_dir, LINKED_FILES)
    monkeypatch.undo()
    assert not (link_dir / "cards").exists()
    assert finish_replacing_links(link_dir, LINKED_FILES) == ["cards"]
    assert finish_replacing_links(link_dir, LINKED_FILES) == []
    assert sorted(path.name for path in link_dir.iterdir()) == [
        "cards",
        "decay.dat",
        "other",
    ]
    assert replace_links_with_copies(link_dir, LINKED_FILES) == ["decay.dat"]


def test_an_atomic_write_replaces_the_file(tmp_path: Path) -> None:
    path = tmp_path / "record.json"
    write_text_atomically(path, "first")
    write_text_atomically(path, "second")
    assert path.read_text() == "second"
    assert list(tmp_path.iterdir()) == [path]


def test_a_failed_atomic_write_keeps_the_file_and_removes_its_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "record.json"
    path.write_text("first")
    with pytest.raises(UnicodeEncodeError):
        write_text_atomically(path, "\ud800")
    assert list(tmp_path.iterdir()) == [path]

    def refuse_replace(source: str, target: Path) -> None:
        raise PermissionError("replace refused")

    monkeypatch.setattr(os, "replace", refuse_replace)
    with pytest.raises(PermissionError, match="replace refused"):
        write_text_atomically(path, "second")
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_text() == "first"


def test_an_atomic_write_raises_its_own_error_when_its_temporary_file_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "record.json"
    path.write_text("first")

    def refuse_replace(source: str, target: Path) -> None:
        raise PermissionError("replace refused")

    def refuse_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("unlink refused")

    monkeypatch.setattr(os, "replace", refuse_replace)
    monkeypatch.setattr(Path, "unlink", refuse_unlink)
    with pytest.raises(PermissionError, match="replace refused"):
        write_text_atomically(path, "second")
    assert path.read_text() == "first"
