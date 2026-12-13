import json
import os
import re
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import omphjc
from omphjc.exceptions import UnreadableFileError
from omphjc.stamps import (
    SET_ASIDE_DIR,
    STAMP_FILE,
    SetAsideFolder,
    Stamp,
    StampError,
    clear_artifacts,
    clear_set_aside_folders,
    present_artifacts,
    read_stamp,
    seal,
    set_aside_folders,
    write_stamp,
)


@pytest.fixture
def run(tmp_path: Path) -> Path:
    """A stamped directory with two sealed artifacts and a file of the user's."""
    run = tmp_path / "run"
    (run / "output" / "Events" / "run_01").mkdir(parents=True)
    (run / "output" / "Events" / "run_01" / "events.lhe.gz").write_text("events")
    (run / "run.log").write_text("log")
    (run / "notes.txt").write_text("mine")
    write_stamp(run, "testing", {"process": "HToBB"})
    seal(run, ["output", "run.log", "missing"])
    return run


def test_a_stamp_records_its_owner_details_and_maker(tmp_path: Path) -> None:
    stamp = write_stamp(tmp_path, "testing", {"process": "HToBB"})
    assert read_stamp(tmp_path) == stamp
    assert stamp.details == {"process": "HToBB"}
    assert stamp.version == omphjc.__version__
    assert datetime.fromisoformat(stamp.created).tzinfo is not None
    assert json.loads((tmp_path / STAMP_FILE).read_text())["producer"] == "omphjc"


def test_a_stamp_is_never_written_over_anything(tmp_path: Path) -> None:
    write_stamp(tmp_path, "testing")
    with pytest.raises(FileExistsError):
        write_stamp(tmp_path, "other")
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("mine")
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / STAMP_FILE).symlink_to(elsewhere)
    with pytest.raises(FileExistsError):
        write_stamp(linked, "testing")
    assert elsewhere.read_text() == "mine"


def test_a_stamp_whose_details_json_cannot_write_is_not_created(
    tmp_path: Path,
) -> None:
    details: dict[str, Any] = {"process": {"HToBB"}}
    with pytest.raises(TypeError, match="not JSON serializable"):
        write_stamp(tmp_path, "testing", details)
    assert list(tmp_path.iterdir()) == []


def test_a_seal_that_cannot_replace_the_stamp_leaves_the_earlier_one_alone(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stamp = read_stamp(run)
    names = sorted(path.name for path in run.iterdir())

    def refuse_replace(source: str, target: Path) -> None:
        raise PermissionError("replace refused")

    monkeypatch.setattr(os, "replace", refuse_replace)
    with pytest.raises(PermissionError, match="replace refused"):
        seal(run, ["output"])
    assert read_stamp(run) == stamp
    assert sorted(path.name for path in run.iterdir()) == names


def test_a_stamp_file_written_before_is_read_as_it_is(tmp_path: Path) -> None:
    record = {
        "producer": "omphjc",
        "owner": "testing",
        "details": {"process": "HToBB"},
        "omphjc_version": "0.1.0",
        "created": "2026-01-01T00:00:00+00:00",
        "artifacts": {"before-epoch": -1, "at-epoch": 0},
    }
    (tmp_path / STAMP_FILE).write_text(json.dumps({**record, "extra": "ignored"}))
    stamp = read_stamp(tmp_path)
    assert stamp == Stamp(
        owner="testing",
        details={"process": "HToBB"},
        version="0.1.0",
        created="2026-01-01T00:00:00+00:00",
        artifacts={"before-epoch": -1, "at-epoch": 0},
    )
    assert stamp.as_record() == record


def test_a_stamp_holds_its_own_copy_of_its_record(tmp_path: Path) -> None:
    record = write_stamp(tmp_path, "testing", {"process": "HToBB"}).as_record()
    stamp = Stamp.from_record(record)
    record["details"]["process"] = "HToGG"
    record["artifacts"]["output"] = 0
    assert (stamp.details, stamp.artifacts) == ({"process": "HToBB"}, {})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("owner", 1),
        ("details", {"process": None}),
        ("details", {1: "HToBB"}),
        ("artifacts", {"output": True}),
        ("artifacts", {1: 0}),
    ],
)
def test_a_record_with_a_value_of_another_type_is_not_a_stamp(
    tmp_path: Path, field: str, value: object
) -> None:
    record = write_stamp(tmp_path, "testing").as_record()
    record[field] = value
    with pytest.raises(ValueError, match="^not the record of an omphjc stamp$"):
        Stamp.from_record(record)


def test_a_directory_without_a_stamp_has_none(tmp_path: Path) -> None:
    assert read_stamp(tmp_path) is None
    assert read_stamp(tmp_path / "missing") is None
    (tmp_path / "file").write_text("")
    assert read_stamp(tmp_path / "file") is None
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert read_stamp(loop) is None
    assert read_stamp(tmp_path / "\0") is None


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_stamp_place_that_cannot_be_looked_at_is_an_error(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        with pytest.raises(PermissionError):
            read_stamp(locked)
    finally:
        locked.chmod(0o700)


def test_a_directory_without_a_stamp_cannot_be_sealed(tmp_path: Path) -> None:
    with pytest.raises(StampError, match="has no omphjc stamp$"):
        seal(tmp_path, ["output"])


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"\xff",
        b"[]",
        b'{"producer": "someone else"}',
        b'{"producer": "omphjc", "owner": "testing", "details": {}, '
        b'"omphjc_version": "1", "created": "now", "artifacts": {"x": "late"}}',
    ],
)
def test_anything_else_in_a_stamps_place_is_refused(
    tmp_path: Path, content: bytes
) -> None:
    (tmp_path / STAMP_FILE).write_bytes(content)
    with pytest.raises(StampError, match="not an omphjc stamp"):
        read_stamp(tmp_path)


@pytest.mark.parametrize(
    "make",
    [
        lambda place, stamped: place.symlink_to(place.parent / "nowhere"),
        lambda place, stamped: place.symlink_to(stamped / STAMP_FILE),
        lambda place, stamped: place.mkdir(),
    ],
    ids=["dangling link", "link to a stamp", "folder"],
)
def test_a_link_or_a_folder_in_a_stamps_place_is_refused(
    run: Path, tmp_path: Path, make: Callable[[Path, Path], None]
) -> None:
    directory = tmp_path / "other"
    directory.mkdir()
    make(directory / STAMP_FILE, run)
    with pytest.raises(StampError, match="not an omphjc stamp"):
        read_stamp(directory)


def test_a_link_that_takes_a_stamps_place_after_the_look_is_refused(
    run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "other"
    directory.mkdir()
    place = directory / STAMP_FILE
    shutil.copy(run / STAMP_FILE, place)
    lstat = Path.lstat

    def look_then_replace(path: Path) -> os.stat_result:
        result = lstat(path)
        if path == place:
            place.unlink()
            place.symlink_to(run / STAMP_FILE)
        return result

    monkeypatch.setattr(Path, "lstat", look_then_replace)
    message = f"{place} is a symbolic link"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        read_stamp(directory)


def test_a_stamp_that_cannot_be_read_is_an_error(
    run: Path, fail_reads_of: Callable[[Path], str]
) -> None:
    place = run / STAMP_FILE
    message = f"{place} cannot be read ({fail_reads_of(place)})"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        read_stamp(run)


def test_a_seal_is_one_number_per_artifact_however_many_files(run: Path) -> None:
    for number in range(500):
        (run / "output" / f"file_{number}.dat").write_text("")
    stamp = seal(run, ["output", "run.log", "missing"])
    assert set(stamp.artifacts) == {"output", "run.log"}
    assert all(isinstance(change, int) for change in stamp.artifacts.values())


def test_sealed_unchanged_artifacts_are_deleted_and_nothing_else(run: Path) -> None:
    assert clear_artifacts(run, ["output", "run.log", "missing"], "testing") is None
    assert sorted(path.name for path in run.iterdir()) == ["notes.txt", STAMP_FILE]
    stamp = read_stamp(run)
    assert stamp is not None and stamp.artifacts == {}


@pytest.mark.parametrize(
    "change",
    [
        lambda run: (run / "output" / "Events" / "run_01" / "notes.txt").write_text(
            "x"
        ),
        lambda run: (run / "output" / "Events" / "run_01" / "events.lhe.gz").unlink(),
        lambda run: (run / "output" / "Events" / "run_01").rename(
            run / "output" / "Events" / "renamed"
        ),
    ],
)
def test_an_artifact_changed_after_sealing_is_set_aside_whole(
    run: Path, change: Callable[[Path], object]
) -> None:
    change(run)
    before = sorted(path.relative_to(run) for path in (run / "output").rglob("*"))
    folder = clear_artifacts(
        run, ["output", "run.log"], "testing", details={"process": "HToBB"}
    )
    assert folder is not None and folder.parent == run / SET_ASIDE_DIR
    moved = sorted(path.relative_to(folder) for path in (folder / "output").rglob("*"))
    assert moved == before
    assert not (run / "output").exists() and not (run / "run.log").exists()


def test_every_artifact_is_set_aside_where_changes_leave_ctime_alone(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("omphjc.stamps.CHANGES_MOVE_CTIME", False)
    folder = clear_artifacts(run, ["output", "run.log"], "testing")
    assert folder is not None
    assert sorted(path.name for path in folder.iterdir()) == ["output", "run.log"]


def test_unsealed_and_doubtful_artifacts_are_set_aside(run: Path) -> None:
    (run / "later").mkdir()
    (run / "later" / "partial.dat").write_text("partial")
    folder = clear_artifacts(
        run, ["output", "run.log", "later"], "testing", unconfirmed=["run.log"]
    )
    assert folder is not None
    assert (folder / "later" / "partial.dat").read_text() == "partial"
    assert (folder / "run.log").read_text() == "log"
    assert not (folder / "output").exists() and not (run / "output").exists()


def test_each_clearing_sets_aside_into_a_folder_of_its_own(run: Path) -> None:
    folders = set()
    for _ in range(2):
        (run / "later").mkdir()
        folders.add(clear_artifacts(run, ["later"], "testing"))
    assert len(folders) == 2 and None not in folders


def test_a_link_set_aside_is_moved_and_its_target_kept(
    run: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("mine")
    (run / "run.log").unlink()
    (run / "run.log").symlink_to(elsewhere)
    folder = clear_artifacts(run, ["run.log"], "testing")
    assert folder is not None and (folder / "run.log").is_symlink()
    assert elsewhere.read_text() == "mine"


def test_artifacts_in_a_directory_without_a_stamp_are_left_in_place(
    tmp_path: Path,
) -> None:
    (tmp_path / "output").mkdir()
    assert clear_artifacts(tmp_path, ["missing"], "testing") is None
    assert read_stamp(tmp_path) is None
    with pytest.raises(StampError, match="has no omphjc stamp"):
        clear_artifacts(tmp_path, ["output"], "testing", stamp_if_missing=True)
    assert (tmp_path / "output").is_dir()
    assert read_stamp(tmp_path) is None


def test_clearing_stamps_a_directory_that_holds_nothing_when_asked(
    tmp_path: Path,
) -> None:
    details = {"process": "HToBB"}
    assert (
        clear_artifacts(
            tmp_path, ["output"], "testing", details=details, stamp_if_missing=True
        )
        is None
    )
    stamp = read_stamp(tmp_path)
    assert stamp is not None
    assert (stamp.owner, stamp.details, stamp.artifacts) == ("testing", details, {})


def test_artifacts_of_another_owner_are_left_in_place(run: Path) -> None:
    with pytest.raises(StampError, match="is owned by testing, not other$"):
        clear_artifacts(run, ["output"], "other")
    with pytest.raises(StampError, match="process 'HToBB', not 'HToGG'"):
        clear_artifacts(run, ["output"], "testing", details={"process": "HToGG"})
    assert (run / "output").is_dir()
    assert not (run / SET_ASIDE_DIR).exists()


def test_an_artifact_name_must_stay_inside_the_directory(run: Path) -> None:
    for name in ("..", "../outside", "/etc", "output/../.."):
        with pytest.raises(ValueError):
            clear_artifacts(run, [name], "testing", details={"process": "HToBB"})


def test_the_artifacts_that_are_present_are_listed_with_their_paths(
    run: Path,
) -> None:
    (run / "broken").symlink_to(run / "nowhere")
    names = ["missing", "output/Events", "broken", "run.log"]
    assert present_artifacts(run, names) == {
        "output/Events": run / "output" / "Events",
        "broken": run / "broken",
        "run.log": run / "run.log",
    }
    assert present_artifacts(run / "absent", names) == {}
    with pytest.raises(ValueError):
        present_artifacts(run, ["../outside"])


def test_links_in_an_artifact_are_neither_followed_nor_their_targets_removed(
    run: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "theirs.txt").write_text("theirs")
    (run / "output" / "linked").symlink_to(outside)
    seal(run, ["output", "run.log"])
    (outside / "added.txt").write_text("theirs too")
    assert (
        clear_artifacts(run, ["output"], "testing", details={"process": "HToBB"})
        is None
    )
    assert not (run / "output").exists()
    assert sorted(path.name for path in outside.iterdir()) == [
        "added.txt",
        "theirs.txt",
    ]


def test_an_edit_in_place_inside_a_sealed_folder_is_not_detected(run: Path) -> None:
    (run / "output" / "Events" / "run_01" / "events.lhe.gz").write_text("edited")
    folder = clear_artifacts(run, ["output"], "testing", details={"process": "HToBB"})
    assert folder is None
    assert not (run / "output").exists()


def test_a_link_sealed_in_an_artifacts_place_is_set_aside(
    run: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("mine")
    (run / "run.log").unlink()
    (run / "run.log").symlink_to(elsewhere)
    seal(run, ["output", "run.log"])
    folder = clear_artifacts(run, ["run.log"], "testing", details={"process": "HToBB"})
    assert folder is not None and (folder / "run.log").is_symlink()
    assert elsewhere.read_text() == "mine"


def test_set_aside_folders_are_listed_oldest_first_with_their_size(
    run: Path,
) -> None:
    assert set_aside_folders(run) == []
    for text in ("first", "second!"):
        (run / "later").mkdir()
        (run / "later" / "file.txt").write_text(text)
        clear_artifacts(run, ["later"], "testing")
    (run / SET_ASIDE_DIR / "notes.txt").write_text("mine")
    (run / SET_ASIDE_DIR / "20200101T000000Z-link").symlink_to(run / "notes.txt")
    folders = set_aside_folders(run)
    assert sorted(folder.size() for folder in folders) == [5, 7]
    assert folders[0].created <= folders[1].created
    assert folders[0].created.tzinfo is not None
    assert all(folder.path.parent == run / SET_ASIDE_DIR for folder in folders)


def test_clearing_deletes_the_listed_set_aside_folders_and_nothing_else(
    run: Path,
) -> None:
    clear_set_aside_folders(run, [])
    for text in ("first", "second"):
        (run / "later").mkdir()
        (run / "later" / "file.txt").write_text(text)
        clear_artifacts(run, ["later"], "testing")
    stray = run / SET_ASIDE_DIR / "notes.txt"
    stray.write_text("mine")
    first, second = set_aside_folders(run)
    clear_set_aside_folders(run, [first])
    assert not first.path.exists() and second.path.is_dir()
    assert stray.read_text() == "mine" and set_aside_folders(run) == [second]
    stray.unlink()
    clear_set_aside_folders(run, [second])
    assert not (run / SET_ASIDE_DIR).exists()
    (run / "later").mkdir()
    with pytest.raises(ValueError, match="is not inside"):
        clear_set_aside_folders(run, [SetAsideFolder(run / "later", second.created)])
    assert (run / "later").is_dir()
    assert (run / "notes.txt").read_text() == "mine"


def test_clearing_set_aside_folders_needs_a_stamp_when_there_is_something_to_delete(
    tmp_path: Path,
) -> None:
    folder = tmp_path / SET_ASIDE_DIR / "20260101T000000Z-abc"
    folder.mkdir(parents=True)
    with pytest.raises(StampError, match="no omphjc stamp"):
        clear_set_aside_folders(tmp_path, set_aside_folders(tmp_path))
    assert folder.is_dir()
