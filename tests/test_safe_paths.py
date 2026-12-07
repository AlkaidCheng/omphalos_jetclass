from pathlib import Path

import pytest

from omphjc.safe_paths import (
    NameRule,
    inside,
    lexical_path,
    normalize_path,
    remove_inside,
    require_file,
    require_name,
    require_no_links,
    working_directory,
)

UNSAFE_NAMES = [
    "",
    ".",
    "..",
    "../x",
    "/etc",
    "a/b",
    "a\\b",
    "my run",
    "-rf",
    ".hidden",
]


@pytest.mark.parametrize(
    "name", ["HToBB", "ZJetsToNuNu", "heft_c_mass", "run-2", "v1.2"]
)
def test_plain_names_are_accepted(name: str) -> None:
    assert require_name(name, NameRule.PLAIN) == name


@pytest.mark.parametrize("name", UNSAFE_NAMES)
def test_names_that_could_leave_a_directory_are_not_plain(name: str) -> None:
    message = (
        f'Invalid process name "{name}": use only letters, digits, "_", "." and '
        '"-", and start with a letter, a digit or "_".'
    )
    with pytest.raises(ValueError) as refusal:
        require_name(name, NameRule.PLAIN, what="process name")
    assert str(refusal.value) == message


@pytest.mark.parametrize(
    "name", ["card.tcl", "my card (v2).tcl", ".hidden", "-x", "run:1", "détecteur"]
)
def test_a_contained_name_may_hold_any_character_of_a_file_name(name: str) -> None:
    assert require_name(name, NameRule.CONTAINED) == name


@pytest.mark.parametrize(
    "name",
    ["", ".", "..", "...", " ", ". .", "a/b", "../x", "a\\b", "a\0b", "C:x", "d:"],
)
def test_names_that_could_leave_their_directory_are_not_contained(name: str) -> None:
    message = (
        f'Invalid file name "{name}": hold no "/", "\\" or NUL character, start '
        'with no drive such as "C:", and be more than dots and spaces.'
    )
    with pytest.raises(ValueError) as refusal:
        require_name(name, NameRule.CONTAINED, what="file name")
    assert str(refusal.value) == message


@pytest.mark.parametrize("name", ["dev", "hbb-2026_b", "0", "console"])
def test_portable_names_are_accepted(name: str) -> None:
    assert require_name(name, NameRule.PORTABLE) == name


@pytest.mark.parametrize(
    "name",
    ["Dev", "my.study", "runs/dev", "a b", "-dev", "_dev", "", "con", "com1", "lpt9"],
)
def test_names_that_are_not_portable_are_refused(name: str) -> None:
    message = (
        f'Invalid project name "{name}": use only lowercase letters, digits, "_" '
        'and "-", start with a letter or a digit, and avoid the names that Windows '
        'reserves for devices, such as "con".'
    )
    with pytest.raises(ValueError) as refusal:
        require_name(name, NameRule.PORTABLE, what="project name")
    assert str(refusal.value) == message


def test_normalize_path_expands_home_and_resolves_parents_and_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    expected = (tmp_path / "real").resolve()
    assert normalize_path("~/link/../real") == expected
    assert normalize_path(tmp_path / "link") == expected


def test_lexical_path_removes_parents_as_text_and_keeps_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert lexical_path(tmp_path / "link" / ".." / "x") == tmp_path / "x"
    assert lexical_path(tmp_path / "link") == tmp_path / "link"
    monkeypatch.chdir(tmp_path)
    assert lexical_path("link/card.dat") == tmp_path / "link" / "card.dat"


def test_a_filesystem_root_is_no_working_directory(tmp_path: Path) -> None:
    assert working_directory(tmp_path / "run") == (tmp_path / "run").resolve()
    for root in ("/", "/..", "//"):
        with pytest.raises(ValueError, match="filesystem root"):
            working_directory(root)


def test_inside_joins_plain_names_only(tmp_path: Path) -> None:
    assert inside(tmp_path, "models", "heft") == tmp_path / "models" / "heft"
    for name in UNSAFE_NAMES:
        with pytest.raises(ValueError, match="Invalid path component"):
            inside(tmp_path, "models", name)


def test_require_file_accepts_a_file_only(tmp_path: Path) -> None:
    events_path = tmp_path / "events.lhe"
    events_path.write_text("events")
    assert require_file(events_path, what="Event file") == events_path
    for path in (tmp_path / "missing.lhe", tmp_path):
        with pytest.raises(FileNotFoundError, match="Event file .* not found"):
            require_file(path, what="Event file")


@pytest.mark.parametrize(
    ("link_name", "problem"),
    [
        ("root", "leads through {link}, which is"),
        ("root/cards", "leads through {link}, which is"),
        ("root/cards/run.dat", "is"),
    ],
)
def test_require_no_links_refuses_a_link_on_the_way(
    tmp_path: Path, link_name: str, problem: str
) -> None:
    path = tmp_path / "root" / "cards" / "run.dat"
    assert require_no_links(tmp_path / "root", path) == path
    link_path = tmp_path / link_name
    link_path.parent.mkdir(parents=True, exist_ok=True)
    link_path.symlink_to(tmp_path / "elsewhere")
    message = (
        f"{path} {problem.format(link=link_path)} a symbolic link to "
        f"{tmp_path / 'elsewhere'}. Move the link away."
    )
    with pytest.raises(FileExistsError) as refusal:
        require_no_links(tmp_path / "root", path)
    assert str(refusal.value) == message
    assert require_no_links(link_path.parent, link_path.parent) == link_path.parent


@pytest.mark.parametrize("name", ["..", "cards/../.."])
def test_require_no_links_refuses_a_path_outside_the_root(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(ValueError, match="is not inside"):
        require_no_links(tmp_path, tmp_path / name)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    (root / "tree" / "branch").mkdir(parents=True)
    (root / "tree" / "branch" / "leaf.txt").write_text("leaf")
    (root / "file.txt").write_text("file")
    (tmp_path / "outside.txt").write_text("outside")
    return root


def test_files_and_trees_inside_the_root_are_removed(root: Path) -> None:
    remove_inside(root, [root / "tree", root / "file.txt", root / "missing"])
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("name", ["", ".", "..", "tree/../..", "/"])
def test_the_root_and_paths_outside_it_are_refused(root: Path, name: str) -> None:
    with pytest.raises(ValueError, match="not inside"):
        remove_inside(root, [root / "file.txt", root / name])
    assert (root / "file.txt").is_file()
    assert (root.parent / "outside.txt").is_file()


def test_symbolic_links_are_refused_and_their_targets_kept(root: Path) -> None:
    (root / "link").symlink_to(root.parent / "outside.txt")
    (root / "dir_link").symlink_to(root.parent)
    for link in ("link", "dir_link"):
        with pytest.raises(ValueError, match="symbolic link"):
            remove_inside(root, [root / link])
    assert (root.parent / "outside.txt").read_text() == "outside"


def test_a_path_through_a_linked_folder_outside_is_refused(root: Path) -> None:
    (root / "via").symlink_to(root.parent)
    with pytest.raises(ValueError, match="not inside"):
        remove_inside(root, [root / "via" / "outside.txt"])
    assert (root.parent / "outside.txt").is_file()


def test_links_inside_a_removed_tree_are_not_followed(root: Path) -> None:
    (root / "tree" / "link").symlink_to(root.parent / "outside.txt")
    remove_inside(root, [root / "tree"])
    assert (root.parent / "outside.txt").read_text() == "outside"
