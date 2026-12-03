from dataclasses import asdict
from pathlib import Path

from omphjc.events import EventFileRecord
from omphjc.formats.file_record import FileRecord
from omphjc.runs import EVENTS_OUTPUT, RunResult


def test_the_events_of_a_result_are_its_output_named_events(tmp_path: Path) -> None:
    events = EventFileRecord(tmp_path / "events.lhe", 7, "lhe-v1:a", 1)
    summary = FileRecord(tmp_path / "summary.txt", 3, "text-v1:abc")
    result = RunResult(outputs={EVENTS_OUTPUT: events, "summary": summary})
    assert result.events == events
    assert RunResult(outputs={"summary": summary}).events is None
    assert RunResult(outputs={EVENTS_OUTPUT: summary}).events is None


def test_a_result_reads_an_output_with_an_event_count_as_an_event_file(
    tmp_path: Path,
) -> None:
    events = EventFileRecord(tmp_path / "events.lhe", 7, "lhe-v1:a", 1)
    summary = FileRecord(tmp_path / "summary.txt", 3, "text-v1:abc")
    result = RunResult(outputs={EVENTS_OUTPUT: events, "summary": summary})
    written = asdict(result)
    assert set(written["outputs"][EVENTS_OUTPUT]) == {
        "path",
        "n_bytes",
        "fingerprint",
        "n_events",
    }
    read = RunResult.from_record(written, tmp_path)
    assert read == result
    assert type(read.outputs["summary"]) is FileRecord
