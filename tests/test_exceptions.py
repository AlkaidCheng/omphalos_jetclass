import copy
import errno
import pickle
from pathlib import Path

import pytest

from omphjc.exceptions import (
    FileReadError,
    InvalidFileError,
    MissingFileError,
    UnreadableFileError,
)

CARD_PATH = Path("cards") / "run_card.dat"

READ_ERRORS = [
    MissingFileError(CARD_PATH, "does not exist"),
    UnreadableFileError(CARD_PATH, "is a directory"),
    InvalidFileError(CARD_PATH, "is not UTF-8 text"),
]
READ_ERROR_IDS = ["missing", "unreadable", "invalid"]

# The built-in classes that a caller catches, and those of each class of error.
BUILT_IN_CLASSES = (OSError, FileNotFoundError, ValueError)
BUILT_IN_CLASSES_OF = {
    MissingFileError: {OSError, FileNotFoundError},
    UnreadableFileError: {OSError},
    InvalidFileError: {ValueError},
}


@pytest.mark.parametrize("error", READ_ERRORS, ids=READ_ERROR_IDS)
def test_an_error_of_a_read_names_the_path_and_its_problem(
    error: FileReadError,
) -> None:
    assert isinstance(error, FileReadError)
    assert error.path == CARD_PATH
    assert str(error) == f"{CARD_PATH} {error.problem}"


@pytest.mark.parametrize("error", READ_ERRORS, ids=READ_ERROR_IDS)
def test_an_error_of_a_read_is_caught_by_its_built_in_classes(
    error: FileReadError,
) -> None:
    catching_classes = {
        built_in_class
        for built_in_class in BUILT_IN_CLASSES
        if isinstance(error, built_in_class)
    }
    assert catching_classes == BUILT_IN_CLASSES_OF[type(error)]


def test_a_missing_file_has_the_fields_of_a_file_not_found_error() -> None:
    error = MissingFileError(CARD_PATH, "does not exist")
    assert error.errno == errno.ENOENT
    assert error.strerror == "does not exist"
    assert error.filename == str(CARD_PATH)


def test_an_unreadable_file_has_the_fields_of_an_os_error() -> None:
    error = UnreadableFileError(CARD_PATH, "is a directory")
    assert error.errno is None
    assert error.strerror == "is a directory"
    assert error.filename == str(CARD_PATH)


@pytest.mark.parametrize("error", READ_ERRORS, ids=READ_ERROR_IDS)
def test_an_error_of_a_read_is_the_same_after_pickle_and_copy(
    error: FileReadError,
) -> None:
    for duplicate in (
        pickle.loads(pickle.dumps(error)),
        copy.copy(error),
        copy.deepcopy(error),
    ):
        assert type(duplicate) is type(error)
        assert (duplicate.path, duplicate.problem, str(duplicate)) == (
            error.path,
            error.problem,
            str(error),
        )
        if isinstance(error, OSError):
            assert isinstance(duplicate, OSError)
            assert (duplicate.errno, duplicate.strerror, duplicate.filename) == (
                error.errno,
                error.strerror,
                error.filename,
            )


@pytest.mark.parametrize("error", READ_ERRORS, ids=READ_ERROR_IDS)
def test_a_subject_and_a_remedy_are_added_to_a_copy_of_an_error(
    error: FileReadError,
) -> None:
    described = error.with_context(subject="`common.run_card`", remedy="Restore it.")
    assert type(described) is type(error)
    assert (error.subject, error.remedy) == (None, None)
    assert str(described) == (
        f"`common.run_card`: {CARD_PATH} {error.problem}.\nRestore it."
    )
    # What the code nearer the file gave is kept.
    again = described.with_context(subject="The card", remedy="Remove it.")
    assert str(again) == str(described)
    for duplicate in (pickle.loads(pickle.dumps(described)), copy.deepcopy(described)):
        assert type(duplicate) is type(error)
        assert str(duplicate) == str(described)
        assert (duplicate.subject, duplicate.remedy) == (
            described.subject,
            described.remedy,
        )


def test_a_read_that_the_system_refused_takes_no_remedy() -> None:
    error = UnreadableFileError(
        CARD_PATH, "cannot be read (Permission denied)", from_system=True
    )
    assert error.from_system
    described = error.with_context(subject="The card", remedy="Restore it.")
    assert described.remedy is None
    assert str(described) == (
        f"The card: {CARD_PATH} cannot be read (Permission denied)"
    )
    for duplicate in (pickle.loads(pickle.dumps(described)), copy.copy(described)):
        assert duplicate.from_system
        assert str(duplicate) == str(described)
    assert not UnreadableFileError(CARD_PATH, "is a directory").from_system
