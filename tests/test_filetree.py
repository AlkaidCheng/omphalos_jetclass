from pathlib import Path

import pytest

from omphjc.filetree import tree_files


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
