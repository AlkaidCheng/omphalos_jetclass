from dataclasses import asdict
from pathlib import Path

from omphjc.formats.file_record import FileRecord
from omphjc.runs import EVENTS_OUTPUT, RunResult


def test_a_result_reads_back_what_it_writes(tmp_path: Path) -> None:
    events = FileRecord(tmp_path / "events.lhe", 7, "lhe-v1:a")
    summary = FileRecord(tmp_path / "summary.txt", 3, "text-v1:abc")
    result = RunResult(
        outputs={EVENTS_OUTPUT: events, "summary": summary},
        metadata={"n_events": 1},
    )
    written = asdict(result)
    assert set(written["outputs"][EVENTS_OUTPUT]) == {"path", "n_bytes", "fingerprint"}
    assert RunResult.from_record(written, tmp_path) == result
