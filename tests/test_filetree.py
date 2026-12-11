import errno
import os
import re
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from omphjc.exceptions import UnreadableFileError
from omphjc.filetree import (
    copy_read_only,
    describe_read_error,
    existence_problem,
    find_enclosing_dir,
    finish_replacing_links,
    is_executable_file,
    latest_change_ns,
    link_chain,
    link_paths,
    matching_paths,
    open_regular_file,
    replace_links_with_copies,
    tree_files,
    tree_size,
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


@pytest.mark.parametrize("target", ["file.txt", "folder", "missing"])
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


def test_the_latest_change_of_a_path_that_is_not_a_folder_is_its_own(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "file.txt"
    file_path.write_text("text")
    dangling_path = tmp_path / "dangling"
    dangling_path.symlink_to(tmp_path / "missing")
    (tmp_path / "folder").mkdir()
    folder_link_path = tmp_path / "folder_link"
    folder_link_path.symlink_to(tmp_path / "folder")
    (tmp_path / "folder" / "inner").mkdir()
    for path in (file_path, dangling_path, folder_link_path):
        assert latest_change_ns(path) == path.lstat().st_ctime_ns


def test_the_latest_change_of_a_folder_is_that_of_a_folder_in_it(
    tmp_path: Path,
) -> None:
    tree_dir = tmp_path / "tree"
    deep_dir = tree_dir / "a" / "deep"
    deep_dir.mkdir(parents=True)
    (tree_dir / "b").mkdir()
    (tree_dir / "file.txt").write_text("text")
    (tree_dir / "link").symlink_to(tmp_path / "outside")
    # A coarse clock can give quick changes the same time, so change the
    # deepest folder until its change is the latest.
    while deep_dir.lstat().st_ctime_ns <= tree_dir.lstat().st_ctime_ns:
        (deep_dir / "new.txt").touch()
        (deep_dir / "new.txt").unlink()
    (tmp_path / "outside" / "inner").mkdir(parents=True)
    assert latest_change_ns(tree_dir) == deep_dir.lstat().st_ctime_ns


def test_the_latest_change_looks_at_the_path_once_without_following_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file_path = tmp_path / "file.txt"
    file_path.write_text("text")
    dangling_path = tmp_path / "dangling"
    dangling_path.symlink_to(tmp_path / "missing")
    looks = []

    def counted_lstat(path: Path) -> os.stat_result:
        looks.append(("lstat", path))
        return os.lstat(path)

    def counted_stat(path: Path, **options: Any) -> os.stat_result:
        looks.append(("stat", path))
        return os.stat(path, **options)

    paths = [file_path, dangling_path, tmp_path]
    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", counted_lstat)
        patch.setattr(Path, "stat", counted_stat)
        for path in paths:
            latest_change_ns(path)
    assert looks == [("lstat", path) for path in paths]


def test_the_size_of_a_tree_counts_its_files_and_enters_no_link(tmp_path: Path) -> None:
    tree_dir = tmp_path / "tree"
    (tree_dir / "a").mkdir(parents=True)
    (tree_dir / "one.txt").write_bytes(b"x" * 3)
    (tree_dir / "a" / "two.txt").write_bytes(b"x" * 5)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "large.bin").write_bytes(b"x" * 1000)
    link_path = tree_dir / "link"
    link_path.symlink_to(tmp_path / "outside")
    assert tree_size(tree_dir) == 3 + 5 + link_path.lstat().st_size


def test_the_files_and_size_of_a_tree_are_read_through_a_link_to_it(
    tmp_path: Path,
) -> None:
    tree_dir = tmp_path / "tree"
    tree_dir.mkdir()
    (tree_dir / "card").write_bytes(b"data")
    link_path = tmp_path / "link"
    link_path.symlink_to(tree_dir, target_is_directory=True)
    assert tree_files(link_path) == [link_path / "card"]
    assert tree_size(link_path) == 4


@pytest.mark.parametrize("measure", [tree_files, tree_size])
def test_a_tree_is_refused_where_there_is_no_folder(
    tmp_path: Path, measure: Callable[[Path], object]
) -> None:
    file_path = tmp_path / "card"
    file_path.write_bytes(b"data")
    dangling_path = tmp_path / "dangling"
    dangling_path.symlink_to(tmp_path / "missing")
    with pytest.raises(NotADirectoryError):
        measure(file_path)
    with pytest.raises(FileNotFoundError):
        measure(dangling_path)


def test_the_paths_that_match_a_pattern_are_those_that_glob_finds(
    tmp_path: Path,
) -> None:
    for record_path in ["A/job_1/job.json", "A/job_10/job.json", "B/job_2/job.json"]:
        (tmp_path / record_path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / record_path).write_text("{}")
    (tmp_path / "A" / "job_3").mkdir()
    (tmp_path / "A" / "job_4").write_text("a file")
    (tmp_path / "notes.txt").write_text("a file")
    (tmp_path / "linked").symlink_to(tmp_path / "B", target_is_directory=True)
    (tmp_path / "A" / "job_5").symlink_to(tmp_path / "missing")
    pattern = "*/job_*/job.json"
    expected = sorted(tmp_path.glob(pattern))
    assert len(expected) == 4
    assert matching_paths(tmp_path, pattern) == expected
    assert matching_paths(tmp_path, "*/job_1*") == sorted(tmp_path.glob("*/job_1*"))
    assert matching_paths(tmp_path / "missing", pattern) == []
    assert matching_paths(tmp_path / "notes.txt", "*") == []


@pytest.mark.parametrize("pattern", ["", "/job.json", "**/job.json", "*/**/job.json"])
def test_a_pattern_that_is_not_relative_or_of_fixed_depth_is_refused(
    tmp_path: Path, pattern: str
) -> None:
    refusal = (
        f'Cannot match "{pattern}": a pattern is relative, names at least one '
        'level and has no "**" part.'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        matching_paths(tmp_path, pattern)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_directory_that_cannot_be_listed_or_searched_is_an_error(
    tmp_path: Path,
) -> None:
    record_path = tmp_path / "A" / "job_1" / "job.json"
    record_path.parent.mkdir(parents=True)
    record_path.write_text("{}")
    pattern = "*/job_*/job.json"
    record_path.parent.chmod(0)
    try:
        assert list(tmp_path.glob(pattern)) == []
        with pytest.raises(PermissionError) as unsearchable:
            matching_paths(tmp_path, pattern)
    finally:
        record_path.parent.chmod(0o755)
    assert unsearchable.value.filename == str(record_path)
    record_path.parent.parent.chmod(stat.S_IXUSR)
    try:
        assert matching_paths(tmp_path, "A/job_1/job.json") == [record_path]
        with pytest.raises(PermissionError) as unlisted:
            matching_paths(tmp_path, pattern)
    finally:
        record_path.parent.parent.chmod(0o755)
    assert unlisted.value.filename == str(record_path.parent.parent)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_of_several_directories_that_cannot_be_searched_the_first_is_named(
    tmp_path: Path,
) -> None:
    job_dirs = [tmp_path / "A" / f"job_{number:02d}" for number in range(20)]
    for job_dir in job_dirs:
        job_dir.mkdir(parents=True)
        job_dir.chmod(0)
    try:
        with pytest.raises(PermissionError) as unsearchable:
            matching_paths(tmp_path, "*/job_*/job.json")
    finally:
        for job_dir in job_dirs:
            job_dir.chmod(0o755)
    assert unsearchable.value.filename == str(job_dirs[0] / "job.json")


def test_a_match_that_is_a_link_to_nothing_is_an_error(tmp_path: Path) -> None:
    record_path = tmp_path / "A" / "job_1" / "job.json"
    record_path.parent.mkdir(parents=True)
    record_path.symlink_to(tmp_path / "missing.json")
    (tmp_path / "B").symlink_to(tmp_path / "missing")
    for pattern in ["*/job_*/job.json", "*/job_*/*.json"]:
        with pytest.raises(FileNotFoundError) as dangling:
            matching_paths(tmp_path, pattern)
        assert dangling.value.filename == str(record_path)
    record_path.unlink()
    assert matching_paths(tmp_path, "*/job_*/job.json") == []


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


def test_a_link_chain_holds_each_link_on_the_way_to_the_file(tmp_path: Path) -> None:
    file_path = tmp_path / "pkgs" / "bin" / "program"
    file_path.parent.mkdir(parents=True)
    file_path.write_text("")
    for name in ("bin", "lib"):
        (tmp_path / "env" / name).mkdir(parents=True)
    (tmp_path / "env" / "bin" / "program").symlink_to("../../pkgs/bin/program")
    (tmp_path / "path").mkdir()
    (tmp_path / "path" / "program").symlink_to(tmp_path / "env" / "bin" / "program")
    (tmp_path / "linked_env").symlink_to(tmp_path / "env")
    assert link_chain(tmp_path / "path" / "program") == [
        tmp_path / "path" / "program",
        tmp_path / "env" / "bin" / "program",
        file_path,
    ]
    assert link_chain(tmp_path / "linked_env" / "lib" / ".." / "bin" / "program") == [
        tmp_path / "env" / "bin" / "program",
        file_path,
    ]
    assert link_chain(file_path) == [file_path]


def test_a_link_chain_ends_at_a_missing_target_or_a_loop(tmp_path: Path) -> None:
    (tmp_path / "dangling").symlink_to("missing")
    assert link_chain(tmp_path / "dangling") == [
        tmp_path / "dangling",
        tmp_path / "missing",
    ]
    (tmp_path / "a").symlink_to("b")
    (tmp_path / "b").symlink_to("a")
    assert link_chain(tmp_path / "a") == [tmp_path / "a", tmp_path / "b"]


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


def test_copy_read_only_copies_the_bytes_it_is_given(tmp_path: Path) -> None:
    source_path = tmp_path / "run.dat"
    source_path.write_text("run\n")
    copy_dir = tmp_path / "copies"
    copy_path = copy_read_only(source_path, copy_dir, "run.dat", source_bytes=b"read\n")
    assert copy_path.read_bytes() == b"read\n"
    assert copy_read_only(source_path, copy_dir, "run.dat", source_bytes=b"read\n")
    with pytest.raises(FileExistsError, match="is not a copy of"):
        copy_read_only(source_path, copy_dir, "run.dat")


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


def test_a_read_error_is_said_of_the_file_that_it_kept_from_being_read(
    tmp_path: Path,
) -> None:
    missing_path = tmp_path / "missing.dat"
    missing = FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
    denied = PermissionError(errno.EACCES, "Permission denied")
    assert describe_read_error(missing_path, missing) == "does not exist"
    assert describe_read_error(tmp_path, denied) == "is not a file"
    assert describe_read_error(missing_path, denied) == (
        "cannot be read (Permission denied)"
    )


def test_a_read_that_fails_names_the_file(
    tmp_path: Path, fail_reads_of: Callable[[Path], str]
) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"ptj = 20\n")
    message = f"{file_path} cannot be read ({fail_reads_of(file_path)})"
    with open_regular_file(file_path) as stream:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            stream.read()
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            stream.read(4)


def test_only_a_regular_file_is_opened(tmp_path: Path) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"x")
    (tmp_path / "linked.dat").symlink_to(file_path)
    (tmp_path / "dangling.dat").symlink_to(tmp_path / "missing.dat")
    for path in (file_path, tmp_path / "linked.dat"):
        with open_regular_file(path) as stream:
            assert stream.read() == b"x"
    for path in (tmp_path / "missing.dat", tmp_path / "dangling.dat"):
        with pytest.raises(FileNotFoundError):
            open_regular_file(path)
    message = f"{tmp_path} is not a file"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        open_regular_file(tmp_path)


def test_what_keeps_a_path_from_being_found_is_said_of_it(tmp_path: Path) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_text("x")
    (tmp_path / "dangling.dat").symlink_to(tmp_path / "missing.dat")
    assert existence_problem(file_path) is None
    assert existence_problem(tmp_path) is None
    assert existence_problem(tmp_path / "missing.dat") == "does not exist"
    assert existence_problem(tmp_path / "dangling.dat") == "does not exist"
    assert existence_problem(file_path / "inside.dat") == "does not exist"
    invalid = existence_problem(tmp_path / "card\0.dat")
    # The reason is Python's, whose words differ between its versions.
    assert invalid is not None
    assert re.fullmatch(r"is not a valid path \(embedded null .+\)", invalid)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_file_in_a_directory_that_cannot_be_searched_cannot_be_opened(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "locked" / "card.dat"
    file_path.parent.mkdir()
    file_path.write_text("x")
    message = f"{file_path} cannot be read (Permission denied)"
    file_path.parent.chmod(0)
    try:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            open_regular_file(file_path)
        assert existence_problem(file_path) == "cannot be read (Permission denied)"
    finally:
        file_path.parent.chmod(0o755)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_is_refused_without_waiting_for_a_writer(tmp_path: Path) -> None:
    path = tmp_path / "card.dat"
    os.mkfifo(path)
    refusals: list[Exception] = []

    def open_pipe() -> None:
        try:
            open_regular_file(path)
        except Exception as error:
            refusals.append(error)

    opener = threading.Thread(target=open_pipe, daemon=True)
    opener.start()
    opener.join(timeout=10)
    if opener.is_alive():
        # Opening the pipe for writing and closing it ends the waiting open.
        os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
        pytest.fail(f"Opening {path} waited for a program to write to it")
    assert [str(refusal) for refusal in refusals] == [f"{path} is not a file"]


def test_a_regular_file_that_may_be_run_is_an_executable_file(tmp_path: Path) -> None:
    program_path = tmp_path / "writer"
    program_path.write_text("#!/bin/sh\n")
    program_path.chmod(0o755)
    assert is_executable_file(program_path)
    assert is_executable_file(str(program_path))


def test_a_directory_or_missing_path_is_not_an_executable_file(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    assert not is_executable_file(tmp_path / "bin")
    assert not is_executable_file(tmp_path / "missing")


@pytest.mark.skipif(os.name == "nt", reason="os.access ignores X_OK on Windows")
def test_a_file_that_may_not_be_run_is_not_an_executable_file(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("not a program\n")
    path.chmod(0o644)
    assert not is_executable_file(path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the system has no named pipe")
def test_a_named_pipe_is_not_an_executable_file(tmp_path: Path) -> None:
    pipe_path = tmp_path / "writer"
    os.mkfifo(pipe_path)
    pipe_path.chmod(0o755)
    assert not is_executable_file(pipe_path)
