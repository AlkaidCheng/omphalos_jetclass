import re
from pathlib import Path

import pytest

from omphjc.exceptions import UnreadableFileError
from omphjc.safe_paths import (
    BaseDirectories,
    NameRule,
    inside,
    lexical_path,
    normalize_path,
    relative_posix_path,
    remove_files,
    remove_inside,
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
    "name", ["HToBB", "ZJetsToNuNu", "heft_c_mass", "run-2", "v1.2", "auxiliary"]
)
def test_plain_names_are_accepted(name: str) -> None:
    assert require_name(name, NameRule.PLAIN) == name


@pytest.mark.parametrize("name", UNSAFE_NAMES)
def test_names_that_could_leave_a_directory_are_not_plain(name: str) -> None:
    message = (
        f'Invalid process name "{name}": use only letters, digits, "_", "." and '
        '"-", start with a letter, a digit or "_", and avoid the names that Windows '
        'reserves for devices, such as "nul.txt".'
    )
    with pytest.raises(ValueError) as refusal:
        require_name(name, NameRule.PLAIN, what="process name")
    assert str(refusal.value) == message


@pytest.mark.parametrize(
    "name",
    [
        "card.tcl",
        "my card (v2).tcl",
        ".hidden",
        "-x",
        "run:1",
        "console:1",
        "détecteur",
        "null.txt",
        "com10",
        "a.nul",
    ],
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
        'with no drive such as "C:", be more than dots and spaces, and avoid the '
        'names that Windows reserves for devices, such as "nul.txt".'
    )
    with pytest.raises(ValueError) as refusal:
        require_name(name, NameRule.CONTAINED, what="file name")
    assert str(refusal.value) == message


@pytest.mark.parametrize(
    "name",
    [
        "nul",
        "NUL.txt",
        "nul .tar.gz",
        "nul:",
        "CON:foo",
        "Aux",
        "com1",
        "com0",
        "COM\u00b9",
        "lpt9.log",
        "conin$",
    ],
)
@pytest.mark.parametrize("rule", list(NameRule))
def test_a_name_that_windows_reserves_for_a_device_follows_no_rule(
    name: str, rule: NameRule
) -> None:
    with pytest.raises(ValueError, match=f'^Invalid name "{re.escape(name)}"'):
        require_name(name, rule)


@pytest.mark.parametrize("name", ["dev", "hbb-2026_b", "0", "console", "com10"])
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


def test_normalize_path_leaves_a_loop_of_links(tmp_path: Path) -> None:
    loop_path = tmp_path / "loop"
    loop_path.symlink_to(loop_path)
    expected = tmp_path.resolve() / "loop"
    assert normalize_path(loop_path) == expected
    assert normalize_path(loop_path / "task.json") == expected / "task.json"


def test_lexical_path_removes_parents_as_text_and_keeps_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert lexical_path(tmp_path / "link" / ".." / "x") == tmp_path / "x"
    assert lexical_path(tmp_path / "link") == tmp_path / "link"
    monkeypatch.chdir(tmp_path)
    assert lexical_path("link/card.dat") == tmp_path / "link" / "card.dat"


def test_a_path_is_written_relative_to_the_nearest_base_directory(
    tmp_path: Path,
) -> None:
    job_dir = tmp_path / "job"
    base_dirs = BaseDirectories(
        {"project": tmp_path, "job": job_dir, "task": job_dir / "x"}
    )
    assert base_dirs.names == ("project", "job", "task")
    assert base_dirs.get_dir("task") == job_dir / "x"
    assert base_dirs.relative_path(job_dir / "x" / "out") == ("task", Path("out"))
    assert base_dirs.relative_path(job_dir / "y" / "out") == ("job", Path("y/out"))
    assert base_dirs.relative_path(job_dir / "x" / ".." / "y") == ("job", Path("y"))
    assert base_dirs.relative_path(tmp_path / "config" / "card.dat") == (
        "project",
        Path("config/card.dat"),
    )
    assert base_dirs.resolved_path("job", "y/out") == job_dir / "y" / "out"
    twins = BaseDirectories({"first": tmp_path, "second": tmp_path})
    assert twins.relative_path(tmp_path / "out") == ("first", Path("out"))
    assert twins != BaseDirectories({"second": tmp_path, "first": tmp_path})


@pytest.mark.parametrize("base", UNSAFE_NAMES)
def test_the_name_of_a_base_is_a_plain_name(tmp_path: Path, base: str) -> None:
    refusal = f'^Invalid base "{re.escape(base)}": use only letters'
    with pytest.raises(ValueError, match=refusal):
        BaseDirectories({base: tmp_path})
    with pytest.raises(ValueError, match=refusal):
        BaseDirectories({}).with_dir(base, tmp_path)


def test_base_directories_compare_paths_as_written(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    (project_dir / "config").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (project_dir / "config" / "cards").symlink_to(tmp_path / "elsewhere")
    base_dirs = BaseDirectories({"project": project_dir})
    card_path = project_dir / "config" / "cards" / "card.dat"
    assert base_dirs.contains("project", card_path)
    assert not base_dirs.contains("project", tmp_path / "elsewhere" / "card.dat")
    assert base_dirs.relative_path(card_path) == (
        "project",
        Path("config/cards/card.dat"),
    )


@pytest.mark.parametrize(
    ("names", "known"),
    [
        ((), ""),
        (("project",), ', only "project"'),
        (("project", "job", "task"), ', only "project", "job" and "task"'),
    ],
)
def test_base_directories_refuse_a_base_they_do_not_have(
    tmp_path: Path, names: tuple[str, ...], known: str
) -> None:
    base_dirs = BaseDirectories({name: tmp_path / name for name in names})
    refusal = f'^there is no base directory named "scratch"{re.escape(known)}$'
    with pytest.raises(ValueError, match=refusal):
        base_dirs.get_dir("scratch")
    with pytest.raises(ValueError, match=refusal):
        base_dirs.resolved_path("scratch", "out")
    with pytest.raises(ValueError, match=refusal):
        base_dirs.contains("scratch", tmp_path)


def test_base_directories_refuse_a_path_outside_them(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    job_dir = tmp_path / "job"
    outside_path = tmp_path / "elsewhere" / "out"
    none = BaseDirectories({})
    refusal = f"{outside_path} is in none of the base directories"
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        none.relative_path(outside_path)
    two = none.with_dir("project", project_dir).with_dir("job", job_dir)
    refusal = (
        f"{outside_path} is in none of the base directories: "
        f'"project" ({project_dir}) and "job" ({job_dir})'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        two.relative_path(outside_path)


def test_with_dir_adds_a_base_of_a_new_name(tmp_path: Path) -> None:
    base_dirs = BaseDirectories({"project": tmp_path})
    extended = base_dirs.with_dir("cache", tmp_path / "cache")
    assert extended == BaseDirectories(
        {"project": tmp_path, "cache": tmp_path / "cache"}
    )
    assert base_dirs == BaseDirectories({"project": str(tmp_path)})
    assert base_dirs != extended
    assert repr(base_dirs) == f"BaseDirectories({{'project': {tmp_path!r}}})"
    refusal = f'there is a base directory named "project" already: {tmp_path}'
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        extended.with_dir("project", tmp_path / "other")
    assert BaseDirectories({}).names == ()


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


def test_a_relative_posix_path_holds_only_names_of_its_rule() -> None:
    assert relative_posix_path("cards/run.dat") == Path("cards", "run.dat")
    assert relative_posix_path("my cards/a b.dat", rule=NameRule.CONTAINED) == Path(
        "my cards", "a b.dat"
    )
    for path in ("", "/etc", "cards//run.dat", "cards/../x", "cards/"):
        with pytest.raises(ValueError, match="Invalid path component"):
            relative_posix_path(path, rule=NameRule.CONTAINED)
    with pytest.raises(ValueError, match='Invalid path component "a b.dat"'):
        relative_posix_path("cards/a b.dat")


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


def test_require_no_links_refuses_a_path_beside_the_root(tmp_path: Path) -> None:
    path = tmp_path / "other" / "file.txt"
    with pytest.raises(ValueError) as refusal:
        require_no_links(tmp_path / "root", path)
    assert str(refusal.value) == f"{path} is not inside {tmp_path / 'root'}"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    (root / "tree" / "branch").mkdir(parents=True)
    (root / "tree" / "branch" / "leaf.txt").write_text("leaf")
    (root / "file.txt").write_text("file")
    (tmp_path / "outside.txt").write_text("outside")
    return root


def test_remove_files_only_removes_the_named_regular_files(root: Path) -> None:
    link = root / "link"
    link.symlink_to(root.parent / "outside.txt")
    notes = root / "notes.txt"
    notes.write_text("keep")
    remove_files(root, [root / "file.txt", root / "missing", link, root / "tree"])
    assert not (root / "file.txt").exists()
    assert notes.read_text() == "keep"
    assert link.is_symlink() and link.read_text() == "outside"
    assert (root / "tree" / "branch" / "leaf.txt").read_text() == "leaf"


@pytest.mark.parametrize("name", ["", "..", "../outside.txt", "tree/branch/leaf.txt"])
def test_remove_files_checks_every_path_before_removal(root: Path, name: str) -> None:
    first = root / "file.txt"
    with pytest.raises(ValueError, match="not a direct child"):
        remove_files(root, iter([first, root / name]))
    assert first.is_file()
    assert (root.parent / "outside.txt").is_file()


def test_remove_files_distinguishes_a_missing_directory_from_a_file(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "logs"
    log = directory / "run.log"
    remove_files(directory, [log])
    directory.touch()
    with pytest.raises(UnreadableFileError, match="is not a directory"):
        remove_files(directory, [log])
    assert directory.is_file()


def test_remove_files_refuses_a_link_as_its_directory(root: Path) -> None:
    link = root / "link"
    link.symlink_to(root.parent, target_is_directory=True)
    with pytest.raises(UnreadableFileError, match="symbolic link"):
        remove_files(link, [link / "outside.txt"])
    assert (root.parent / "outside.txt").is_file()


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
