import errno
import os
import re
import stat
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from omphjc.exceptions import FileReadError, MissingFileError, UnreadableFileError
from omphjc.filetree import (
    copy_read_only,
    create_text_atomically,
    find_enclosing_dir,
    finish_replacing_links,
    latest_change_ns,
    link_chain,
    link_paths,
    make_missing_dirs,
    matching_paths,
    path_dependencies,
    remove_empty_dirs,
    replace_links_with_copies,
    tree_files,
    tree_size,
    validate_cleanup,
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
        f"{link_path} is a symbolic link.\nReplace it with the file or directory "
        "that it points to."
    )
    with pytest.raises(UnreadableFileError) as refusal:
        tree_files(tmp_path / "tree")
    assert str(refusal.value) == message


class _Listing:
    """What :func:`os.scandir` opens, giving `entries` and raising an error among them."""

    def __init__(self, entries: Iterable[object]) -> None:
        self._entries = iter(entries)

    def __enter__(self) -> "_Listing":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def __iter__(self) -> "_Listing":
        return self

    def __next__(self) -> object:
        entry = next(self._entries)
        if isinstance(entry, BaseException):
            raise entry
        return entry


def _entry(path: Path) -> MagicMock:
    """Return a stand-in for the :class:`os.DirEntry` of the file at `path`."""
    entry = MagicMock(path=str(path))
    entry.name = path.name
    entry.is_dir.return_value = False
    entry.is_symlink.return_value = False
    return entry


@pytest.mark.parametrize(
    ("error", "error_class", "problem"),
    [
        (
            OSError(errno.EIO, "Input/output error"),
            UnreadableFileError,
            "cannot be read (Input/output error)",
        ),
        (
            FileNotFoundError(errno.ENOENT, "No such file or directory"),
            MissingFileError,
            "does not exist",
        ),
    ],
)
def test_a_listing_that_fails_on_its_way_is_an_error_of_the_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: OSError,
    error_class: type[FileReadError],
    problem: str,
) -> None:
    tree_dir = tmp_path / "tree"
    tree_dir.mkdir()
    listing = [_entry(tree_dir / "file.txt"), error]
    monkeypatch.setattr(os, "scandir", lambda path: _Listing(listing))
    message = f"^{re.escape(f'{tree_dir} {problem}')}$"
    with pytest.raises(error_class, match=message):
        tree_files(tree_dir)
    # A pattern passes over a folder that is not there, not one that it has
    # begun to list.
    with pytest.raises(error_class, match=message):
        matching_paths(tmp_path, "tree/*")


@pytest.mark.parametrize(
    ("function", "failing_call"),
    [
        (tree_files, "is_dir"),
        (tree_files, "is_symlink"),
        (tree_size, "is_dir"),
        (tree_size, "stat"),
    ],
)
def test_a_failed_look_at_an_entry_is_an_error_of_the_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    function: Callable[[Path], object],
    failing_call: str,
) -> None:
    entry = _entry(tmp_path / "file.txt")
    getattr(entry, failing_call).side_effect = OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(os, "scandir", lambda path: _Listing([entry]))
    message = f"{tmp_path / 'file.txt'} cannot be read (Input/output error)"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        function(tmp_path)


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
    not_a_directory = f"{file_path} is not a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(not_a_directory)}$"):
        measure(file_path)
    for missing_path in (dangling_path, file_path / "tree"):
        missing = f"{missing_path} does not exist"
        with pytest.raises(MissingFileError, match=f"^{re.escape(missing)}$"):
            measure(missing_path)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
@pytest.mark.parametrize("measure", [tree_files, tree_size, latest_change_ns])
def test_a_tree_with_a_folder_that_cannot_be_read_is_refused(
    tmp_path: Path, measure: Callable[[Path], object]
) -> None:
    locked_dir = tmp_path / "tree" / "locked"
    locked_dir.mkdir(parents=True)
    locked_dir.chmod(0)
    try:
        with pytest.raises(UnreadableFileError) as refusal:
            measure(tmp_path / "tree")
    finally:
        locked_dir.chmod(0o755)
    assert str(refusal.value) == f"{locked_dir} cannot be read (Permission denied)"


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
        with pytest.raises(UnreadableFileError) as unsearchable:
            matching_paths(tmp_path, pattern)
    finally:
        record_path.parent.chmod(0o755)
    assert str(unsearchable.value) == (
        f"{record_path} cannot be read (Permission denied)"
    )
    assert unsearchable.value.from_system
    record_path.parent.parent.chmod(stat.S_IXUSR)
    try:
        assert matching_paths(tmp_path, "A/job_1/job.json") == [record_path]
        with pytest.raises(UnreadableFileError) as unlisted:
            matching_paths(tmp_path, pattern)
    finally:
        record_path.parent.parent.chmod(0o755)
    assert str(unlisted.value) == (
        f"{record_path.parent.parent} cannot be read (Permission denied)"
    )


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
        with pytest.raises(UnreadableFileError) as unsearchable:
            matching_paths(tmp_path, "*/job_*/job.json")
    finally:
        for job_dir in job_dirs:
            job_dir.chmod(0o755)
    assert unsearchable.value.path == job_dirs[0] / "job.json"


def test_a_match_that_is_a_link_to_nothing_is_an_error(tmp_path: Path) -> None:
    record_path = tmp_path / "A" / "job_1" / "job.json"
    record_path.parent.mkdir(parents=True)
    record_path.symlink_to(tmp_path / "missing.json")
    (tmp_path / "B").symlink_to(tmp_path / "missing")
    for pattern in ["*/job_*/job.json", "*/job_*/*.json"]:
        with pytest.raises(MissingFileError) as dangling:
            matching_paths(tmp_path, pattern)
        assert str(dangling.value) == f"{record_path} does not exist"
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


def test_the_nearest_directory_holds_an_entry_of_the_name_of_any_kind(
    tmp_path: Path,
) -> None:
    deep_dir = tmp_path / "outer" / "inner" / "deep"
    deep_dir.mkdir(parents=True)
    (tmp_path / "outer" / "marker.json").write_text("{}")
    # The nearest entry is found whatever it is, so that the code that reads
    # it says what is wrong with it; a file further up is not taken for it.
    (deep_dir / "marker.json").mkdir()
    assert find_enclosing_dir(deep_dir, "marker.json") == deep_dir
    (deep_dir / "marker.json").rmdir()
    (deep_dir / "marker.json").symlink_to(tmp_path / "missing.json")
    assert find_enclosing_dir(deep_dir, "marker.json") == deep_dir


def test_a_link_can_be_used_twice_on_the_way_to_a_file(tmp_path: Path) -> None:
    folder = tmp_path / "cards"
    folder.mkdir()
    card = folder / "input.dat"
    card.touch()
    link = tmp_path / "latest"
    link.symlink_to("cards", target_is_directory=True)
    resolved, dependencies = path_dependencies(link / ".." / "latest" / card.name)
    assert resolved == card.resolve()
    assert {tmp_path.resolve() / "latest", folder.resolve()} <= dependencies


def test_a_loop_in_an_input_directory_is_refused(tmp_path: Path) -> None:
    link = tmp_path / "latest"
    link.symlink_to("latest", target_is_directory=True)
    with pytest.raises(UnreadableFileError, match="symbolic link loop"):
        path_dependencies(link / "card.dat")


def test_cleanup_protects_both_an_input_link_and_its_target(tmp_path: Path) -> None:
    outside = tmp_path / "source"
    outside.touch()
    placed = tmp_path / "links" / "card"
    placed.parent.mkdir()
    placed.symlink_to(outside)
    old = tmp_path / "old" / "card"
    old.parent.mkdir()
    old.touch()
    alias = tmp_path / "alias"
    alias.symlink_to(old)
    targets = [old.parent, placed.parent]
    for path in (placed, alias, tmp_path):
        with pytest.raises(ValueError, match="overlaps"):
            validate_cleanup(inputs=[path], targets=targets)
    validate_cleanup(inputs=[outside], targets=targets)


def test_cleanup_follows_links_before_parent_references(tmp_path: Path) -> None:
    process = tmp_path / "process"
    events = process / "Events"
    events.mkdir(parents=True)
    card = tmp_path / "card.dat"
    card.touch()
    link = tmp_path / "latest"
    link.symlink_to(events, target_is_directory=True)
    source = link / ".." / ".." / card.name
    assert source.samefile(card)
    with pytest.raises(ValueError, match="overlaps"):
        validate_cleanup(inputs=[source], targets=[process])


def test_cleanup_respects_the_filesystems_case_rules(tmp_path: Path) -> None:
    process = tmp_path / "process"
    process.mkdir()
    card = process / "card.dat"
    card.touch()
    source = tmp_path / "Process" / card.name
    if source.exists():
        assert source.samefile(card)
        with pytest.raises(ValueError, match="overlaps"):
            validate_cleanup(inputs=[source], targets=[process])
    else:
        source.parent.mkdir()
        source.touch()
        validate_cleanup(inputs=[source], targets=[process])


@pytest.mark.parametrize(
    ("name", "alias"),
    [
        ("card.dat", "CARD.dat"),
        ("caf\u00e9.dat", "cafe\u0301.dat"),
        ("CAF\u00c9.dat", "cafe\u0301.dat"),
        ("a\u0345\u0300.dat", "a\u0300\u0345.dat"),
    ],
)
def test_cleanup_protects_equivalent_names_of_a_hard_link(
    tmp_path: Path, name: str, alias: str
) -> None:
    target = tmp_path / name
    target.touch()
    (tmp_path / "backup.dat").hardlink_to(target)
    source = tmp_path / alias
    if not source.exists():
        # Exercise the same conservative check on filesystems that distinguish
        # these spellings. Only equivalent names of the same file conflict.
        source.touch()
        validate_cleanup(inputs=[source], targets=[target])
        source.unlink()
        source.hardlink_to(target)
    assert source.samefile(target)
    with pytest.raises(ValueError, match="overlaps"):
        validate_cleanup(inputs=[source], targets=[target])


def test_cleanup_resolves_a_target_ending_in_a_parent_step(tmp_path: Path) -> None:
    card = tmp_path / "card.dat"
    card.touch()
    # The parent is targeted even if the intermediate directory is still missing.
    with pytest.raises(ValueError, match="overlaps"):
        validate_cleanup(inputs=iter([card]), targets=[tmp_path / "new" / ".."])


def test_cleanup_allows_a_separate_hard_link(tmp_path: Path) -> None:
    old = tmp_path / "card.dat"
    old.touch()
    source = tmp_path / "original.dat"
    source.hardlink_to(old)
    validate_cleanup(inputs=[source], targets=[old])


def test_cleanup_protects_a_link_but_does_not_follow_it_for_removal(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "source"
    outside.touch()
    old = tmp_path / "card.dat"
    old.symlink_to(outside)
    alias = tmp_path / "alias"
    alias.symlink_to(old)
    with pytest.raises(ValueError, match="overlaps"):
        validate_cleanup(inputs=[alias], targets=[old])
    validate_cleanup(inputs=[outside], targets=[old])


def test_cleanup_checks_every_input_against_a_generator_of_targets(
    tmp_path: Path,
) -> None:
    card = tmp_path / "card"
    card.touch()
    model = tmp_path / "model"
    model.mkdir()
    targets = iter([tmp_path / "old", model / "new.dat"])
    with pytest.raises(ValueError, match="model.*overlaps.*new.dat"):
        validate_cleanup(inputs={"card": card, "model": model}, targets=targets)


def test_cleanup_treats_a_relative_path_the_same_on_both_sides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    card = Path("~") / "card.dat"
    card.parent.mkdir()
    card.touch()
    with pytest.raises(ValueError, match="overlaps"):
        validate_cleanup(inputs=[card], targets=[card])


def test_cleanup_resolves_the_parent_of_a_missing_target(tmp_path: Path) -> None:
    model = tmp_path / "model"
    model.mkdir()
    link = tmp_path / "latest"
    link.symlink_to(model, target_is_directory=True)
    with pytest.raises(ValueError, match="overlaps"):
        validate_cleanup(inputs=[model], targets=[link / "new.dat"])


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


def test_a_created_file_is_complete_as_soon_as_it_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "record.json"
    link = os.link
    seen_before_the_link = []

    def look_then_link(source: Path, target: Path) -> None:
        seen_before_the_link.append((path.exists(), Path(source).read_text()))
        link(source, target)

    monkeypatch.setattr(os, "link", look_then_link)
    create_text_atomically(path, "content")
    assert seen_before_the_link == [(False, "content")]
    assert path.read_text() == "content"
    assert list(tmp_path.iterdir()) == [path]


def test_a_created_file_has_the_permissions_of_a_new_file(tmp_path: Path) -> None:
    path = tmp_path / "record.json"
    create_text_atomically(path, "content")
    new_path = tmp_path / "new.json"
    new_path.write_text("content")
    assert stat.S_IMODE(path.stat().st_mode) == stat.S_IMODE(new_path.stat().st_mode)


@pytest.mark.parametrize("occupant", ["a file", "a directory", "a link to nothing"])
def test_a_file_is_not_created_where_something_is(
    tmp_path: Path, occupant: str
) -> None:
    path = tmp_path / "record.json"
    if occupant == "a file":
        path.write_text("first")
    elif occupant == "a directory":
        path.mkdir()
    else:
        path.symlink_to(tmp_path / "missing")
    with pytest.raises(FileExistsError):
        create_text_atomically(path, "second")
    assert list(tmp_path.iterdir()) == [path]
    if occupant == "a file":
        assert path.read_text() == "first"


def test_a_failed_creation_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "record.json"
    with pytest.raises(UnicodeEncodeError):
        create_text_atomically(path, "\ud800")
    assert list(tmp_path.iterdir()) == []

    def refuse_link(source: Path, target: Path) -> None:
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "link", refuse_link)
    with pytest.raises(OSError, match="Operation not supported"):
        create_text_atomically(path, "content")
    assert list(tmp_path.iterdir()) == []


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


def test_the_missing_directories_of_a_path_are_made_and_removed_again(
    tmp_path: Path,
) -> None:
    (tmp_path / "a").mkdir()
    made_dirs = make_missing_dirs(tmp_path / "a" / "b" / "c", tmp_path)
    assert made_dirs == [tmp_path / "a" / "b", tmp_path / "a" / "b" / "c"]
    assert make_missing_dirs(tmp_path / "a" / "b" / "c", tmp_path) == []
    (tmp_path / "a" / "b" / "kept").write_text("")
    remove_empty_dirs(made_dirs)
    assert sorted(path.name for path in (tmp_path / "a" / "b").iterdir()) == ["kept"]
    (tmp_path / "a" / "b" / "kept").unlink()
    remove_empty_dirs(made_dirs)
    assert list((tmp_path / "a").iterdir()) == []
    made_dirs = make_missing_dirs(tmp_path / "a" / "b" / "c", tmp_path)
    remove_empty_dirs([*reversed(made_dirs), *reversed(made_dirs)])
    assert list((tmp_path / "a").iterdir()) == []
    with pytest.raises(ValueError):
        make_missing_dirs(tmp_path.parent / "elsewhere", tmp_path)


def test_directories_made_before_one_that_cannot_be_made_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "file").write_text("")
    with pytest.raises(OSError):
        make_missing_dirs(tmp_path / "file" / "b", tmp_path)
    make_dir = Path.mkdir

    def refuse_b(path: Path, *args: Any, **kwargs: Any) -> None:
        if path.name == "b":
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        make_dir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", refuse_b)
    with pytest.raises(PermissionError):
        make_missing_dirs(tmp_path / "a" / "b", tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["file"]


@pytest.mark.parametrize("entry", ["file", "link"])
def test_missing_directories_are_not_made_through_a_file_or_a_link(
    tmp_path: Path, entry: str
) -> None:
    (tmp_path / "base").mkdir()
    (tmp_path / "other").mkdir()
    if entry == "file":
        (tmp_path / "base" / "a").write_text("")
        problem = "is not a directory"
    else:
        (tmp_path / "base" / "a").symlink_to(tmp_path / "other")
        problem = "is a symbolic link"
    for path in (tmp_path / "base" / "a", tmp_path / "base" / "a" / "made"):
        with pytest.raises(UnreadableFileError, match=problem):
            make_missing_dirs(path, tmp_path / "base")
    assert list((tmp_path / "other").iterdir()) == []


def test_missing_directories_are_not_made_above_the_base_directory(
    tmp_path: Path,
) -> None:
    (tmp_path / "base").mkdir()
    with pytest.raises(ValueError, match="is not inside"):
        make_missing_dirs(tmp_path / "base" / ".." / "made", tmp_path / "base")
    assert not (tmp_path / "made").exists()


def test_missing_directories_are_made_again_when_one_disappears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_dir = Path.mkdir
    removals = 0

    def remove_a_before_making_b(path: Path, *args: Any, **kwargs: Any) -> None:
        nonlocal removals
        if path.name == "b" and removals < 2:
            removals += 1
            (tmp_path / "a").rmdir()
        make_dir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", remove_a_before_making_b)
    made_dirs = make_missing_dirs(tmp_path / "a" / "b", tmp_path)
    assert made_dirs == [tmp_path / "a", tmp_path / "a" / "b"]
    assert (tmp_path / "a" / "b").is_dir()
    with pytest.raises(FileNotFoundError):
        make_missing_dirs(tmp_path / "missing" / "a", tmp_path / "missing")


def test_missing_directories_are_made_again_when_one_disappears_once_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a").mkdir()
    make_dir = Path.mkdir
    removed = False

    def remove_a_once_it_is_found(path: Path, *args: Any, **kwargs: Any) -> None:
        nonlocal removed
        try:
            make_dir(path, *args, **kwargs)
        except FileExistsError:
            if path == tmp_path / "a" and not removed:
                removed = True
                path.rmdir()
            raise

    monkeypatch.setattr(Path, "mkdir", remove_a_once_it_is_found)
    made_dirs = make_missing_dirs(tmp_path / "a" / "b", tmp_path)
    assert removed
    assert made_dirs == [tmp_path / "a", tmp_path / "a" / "b"]
