from pathlib import Path

import click
import pytest

from omphjc.cli.formatting import (
    format_coloured,
    format_count,
    format_duration,
    format_fingerprint,
    format_job_line,
    format_printable,
    format_row,
    format_size,
    format_table,
    format_table_row,
    format_usage,
    format_wrapped,
)


def test_durations_change_unit_with_their_length() -> None:
    assert format_duration(0.0) == "0.0 s"
    assert format_duration(12.34) == "12.3 s"
    assert format_duration(65) == "1 min 05 s"
    assert format_duration(3599.4) == "59 min 59 s"
    assert format_duration(7620) == "2 h 07 min"


def test_sizes_use_binary_units() -> None:
    assert format_size(0) == "0 B"
    assert format_size(1023) == "1023 B"
    assert format_size(1024) == "1.0 KiB"
    assert format_size(3 * 2**20 + 2**19) == "3.5 MiB"
    assert format_size(2**30) == "1.0 GiB"
    assert format_size(2**41) == "2.0 TiB"


def test_a_fingerprint_is_named_and_shows_the_first_digits_of_its_hash() -> None:
    fingerprint = "lhe-v1:3f2a9c1e4b7d0000"
    assert format_fingerprint(fingerprint) == 'fingerprint "lhe-v1:3f2a9c1e..."'
    assert format_fingerprint("lhe-v1:3f2a9c1e") == 'fingerprint "lhe-v1:3f2a9c1e"'
    assert format_fingerprint("abc") == 'fingerprint "abc"'


def test_counts_take_the_plural() -> None:
    assert format_count(1, "folder") == "1 folder"
    assert format_count(0, "folder") == "0 folders"
    assert format_count(3, "folder") == "3 folders"


def test_usage_lists_what_was_recorded() -> None:
    assert format_usage({}) == "not recorded"
    assert format_usage({"wall_seconds": 1.5}) == "1.5 s wall"
    assert (
        format_usage(
            {"wall_seconds": 90, "cpu_seconds": 3600, "peak_memory_mib": 812.4}
        )
        == "1 min 30 s wall, 1 h 00 min CPU, 812 MiB peak"
    )


def test_a_row_puts_its_value_at_column_20() -> None:
    assert (
        format_row("log", "generate/run.log") == "  log               generate/run.log"
    )
    assert format_row("events", 100).index("100") == 20


def test_a_row_keeps_a_space_after_a_label_that_reaches_the_column() -> None:
    assert format_row("events requested from", "shower") == (
        "  events requested from shower"
    )
    assert format_row("particles requested from", "shower") == (
        "  particles requested from shower"
    )


def test_the_job_line_names_the_process_the_job_and_its_directory() -> None:
    assert (
        format_job_line("HToBB", 3, Path("runs/HToBB/job_3"))
        == "HToBB job 3: runs/HToBB/job_3"
    )


def test_a_table_gives_each_column_the_width_of_its_widest_cell() -> None:
    rows = [("models_dir", "models", "no such directory"), ("card", "/data/c.tcl", 3)]
    assert format_table(("key", "path", "reason"), rows) == [
        "key         path         reason",
        "----------  -----------  -----------------",
        "models_dir  models       no such directory",
        "card        /data/c.tcl  3",
    ]
    assert format_table(("key", "path"), []) == ["key  path", "---  ----"]
    assert format_table(("key",), [("card",)], indent=2) == [
        "  key",
        "  ----",
        "  card",
    ]


def test_a_table_shows_a_flag_as_yes_or_no() -> None:
    rows = [("card", True), ("models", False)]
    assert format_table(("key", "exists"), rows) == [
        "key     exists",
        "------  ------",
        "card    yes",
        "models  no",
    ]


def test_a_row_of_a_table_pads_each_cell_to_the_width_of_its_column() -> None:
    widths = [3, 6, 4]
    assert format_table_row(["1", "source", True], widths) == "1    source  yes"
    assert format_table_row(["2", "shower-pythia", ""], widths) == "2    shower-pythia"
    assert format_table_row(["3", "a\nb", "c"], widths, indent=2) == (
        "  3    a\\nb    c"
    )


def test_a_row_of_a_table_colours_the_text_of_a_cell_and_not_its_padding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    row = format_table_row(
        ["1", "stale", "late"], [3, 6, 4], colours=[None, "red", None]
    )
    assert row == f"1    {click.style('stale', fg='red')}   late"
    monkeypatch.setenv("NO_COLOR", "1")
    assert (
        format_table_row(["1", "stale"], [3, 6], colours=[None, "red"]) == "1    stale"
    )


def test_a_character_that_a_terminal_cannot_show_is_written_as_its_escape() -> None:
    assert format_printable("run\n\x00\udcff.dat") == "run\\n\\x00\\udcff.dat"
    assert format_printable("C:\\données\\card.dat") == "C:\\données\\card.dat"


def test_a_table_row_and_a_wrapped_line_hold_only_characters_a_terminal_shows() -> None:
    assert format_table(("path",), [("a\nb",)]) == ["path", "----", "a\\nb"]
    assert format_wrapped("See a\x00b.\nThen go on.") == ["See a\\x00b.\\nThen go on."]


def test_text_is_wrapped_to_the_terminal_and_indented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "24")
    text = "Restore these files, or start a new project."
    assert format_wrapped(text, indent=4) == [
        "    Restore these files,",
        "    or start a new",
        "    project.",
    ]


def test_a_wrapped_line_keeps_its_own_indent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "24")
    text = "  one two three four five six"
    assert format_wrapped(text, indent=2) == [
        "    one two three four",
        "    five six",
    ]


def test_wrapped_text_is_at_most_80_characters_wide_and_keeps_long_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    words = " ".join(["word"] * 30)
    assert max(len(line) for line in format_wrapped(words)) <= 80
    monkeypatch.setenv("COLUMNS", "20")
    path = "/data/runs/a-very-long-directory-name/config"
    assert format_wrapped(f"See {path} first.") == ["See", path, "first."]


def test_coloured_text_has_no_colour_under_no_color(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "")
    assert format_coloured("[fail]", "red") == click.style("[fail]", fg="red")
    monkeypatch.setenv("NO_COLOR", "1")
    assert format_coloured("[fail]", "red") == "[fail]"
