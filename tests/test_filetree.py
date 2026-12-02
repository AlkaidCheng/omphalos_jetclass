from pathlib import Path

import pytest

from omphjc.filetree import find_enclosing_dir, tree_files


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
